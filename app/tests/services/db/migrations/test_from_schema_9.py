import contextlib
import logging
import os
import sqlite3
from pathlib import Path

import pytest

import config
from services.db import encryption
from services.db.database import Database
from services.db.migration_log import migration_runs
from services.db.models import Application, File, GlobalEnv, Project
from services.db.models import db as database

T = "2026-01-01 00:00:00"


@pytest.fixture
def migrated(data_dir, monkeypatch, caplog):
  """A database at version 9 after this version's boot: an application of a project with an env, one with build args
  of a project without, and one with no env anywhere."""
  caplog.set_level(logging.INFO)
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    file.executescript((Path(__file__).parent / "schemas" / "schema_9.sql").read_text() + "PRAGMA user_version = 9;")
    for name, env, count in (("demo", "P=1", 1), ("plain", None, 2)):
      file.execute("INSERT INTO project VALUES (?, ?, ?, ?, NULL, ?, ?)",
                   (name, T, T, name.title(), env and encryption.encrypt(env), count))
    for application_id, project, name, args in ((1, "demo", "web", None), (2, "plain", "api", "A=${P}"),
                                                (3, "plain", "web", None)):
      file.execute("INSERT INTO application VALUES (?, ?, ?, ?, ?, 'App', NULL, 'docker', 'nginx', NULL, "
                   "'Dockerfile', NULL, ?, NULL, 'run ${P}', 0, NULL, NULL, NULL, NULL, 0)",
                   (application_id, T, T, project, name, args and encryption.encrypt(args)))
    file.commit()
  Database()
  yield database
  database.close()


def test_the_global_env_gets_its_one_empty_row_files_their_empty_table_and_every_env_is_left_as_it_was(migrated):
  assert [(row.id, row.env) for row in GlobalEnv.select()] == [(1, None)]
  assert not File.select().exists()
  assert Project.get_by_id("demo").env == "P=1"


def test_each_application_with_any_env_is_an_action_to_rewrite_its_references(migrated):
  [run] = migration_runs()
  actions = [line["message"] for line in run["lines"] if line["level"] == "CRITICAL"]
  assert [next(name for name in ("demo-web", "plain-api", "plain-web") if f"[{name}]" in action) for action in actions] == [
      "demo-web", "plain-api"]
  assert all("${project.KEY}" in action and "${app.KEY}" in action for action in actions)
  assert Application.get_by_id(1).command == "run ${P}"
