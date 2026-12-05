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
from services.db.models import Application, ContainerEvent
from services.db.models import db as database

T = "2026-01-01 00:00:00"

ROWS = [
    f"INSERT INTO instance VALUES ('aaaaaaaaaaaaaaaa', '{T}', '{T}', 'bbbbbbbbbbbbbbbb')",
    f"INSERT INTO project VALUES ('shop', '{T}', '{T}', 'Shop', NULL, NULL, 2)",
    "INSERT INTO application (id, created_at, updated_at, project_id, name, label, description, type, image, repo, path, "
    f"env, args, build_secrets, command, container_count, response_headers) VALUES (3, '{T}', '{T}', 'shop', 'web', "
    "'Web', NULL, 'docker', 'nginx', NULL, 'Dockerfile', NULL, NULL, NULL, 'serve', 0, '{\"X-App\": \"v1\"}')",
    "INSERT INTO application (id, created_at, updated_at, project_id, name, label, description, type, image, repo, path, "
    f"env, args, build_secrets, command, container_count, response_headers) VALUES (4, '{T}', '{T}', 'shop', 'api', "
    "'API', NULL, 'git', NULL, 'https://github.com/user/api.git', 'Dockerfile', NULL, NULL, NULL, NULL, 0, NULL)",
    f"INSERT INTO container_event VALUES (7, '{T}', '{T}', 'c1', 'o1', 'succeeded', NULL, 't1', 'o1:succeeded', NULL, "
    "'backup_live', 'shop-web', 'w1')",
]


@pytest.fixture
def migrated(data_dir, monkeypatch, caplog):
  """A database at version 4 with two applications, after this version's boot."""
  caplog.set_level(logging.INFO)
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    file.executescript((Path(__file__).parent / "schemas" / "schema_4.sql").read_text() + "PRAGMA user_version = 4;")
    for row in ROWS:
      file.execute(row)
    file.commit()
  Database()
  yield database
  database.close()


def test_every_application_comes_through_running_its_images_own_health_check_with_no_limits(migrated):
  assert [(row.id, row.name, row.type, row.command, row.response_headers, row.health_check, row.memory_limit_mb,
           row.cpu_limit) for row in Application.select().order_by(Application.id)] == [
      (3, "web", "docker", "serve", {"X-App": "v1"}, None, None, None), (4, "api", "git", None, None, None, None, None)]


def test_the_run_says_what_changed_and_leaves_nothing_to_do(migrated):
  [run] = migration_runs()
  messages = [line["message"] for line in run["lines"]]
  assert any("every application runs its image's own" in message for message in messages)
  assert not [line for line in run["lines"] if line["level"] == "CRITICAL"]


def test_the_containers_history_comes_through_and_takes_their_health(migrated):
  assert [(row.id, row.subject_id, row.action, row.transition, row.dedupe_key, row.application_name)
          for row in ContainerEvent.select()] == [(7, "c1", "backup_live", "succeeded", "o1:succeeded", "shop-web")]
  ContainerEvent.create(subject_id="c1", transition="observed", action="health", reason={"health": "unhealthy"},
                        application_name="shop-web", worker_hostname="w1")
