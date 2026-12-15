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
from services.db.models import WorkerEvent
from services.db.models import db as database

T = "2026-01-01 00:00:00"

ROWS = [
    f"INSERT INTO instance VALUES ('aaaaaaaaaaaaaaaa', '{T}', '{T}', 'bbbbbbbbbbbbbbbb')",
    f"INSERT INTO worker VALUES ('w1', '{T}', '{T}', 'red', 0, 0)",
    f"INSERT INTO worker_event VALUES (7, '{T}', '{T}', 'w1', NULL, 'succeeded', NULL, 't1', NULL, 'w1', 'reboot')",
]


@pytest.fixture
def migrated(data_dir, monkeypatch, caplog):
  """A database at version 8 with a worker event, after this version's boot."""
  caplog.set_level(logging.INFO)
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    file.executescript((Path(__file__).parent / "schemas" / "schema_8.sql").read_text() + "PRAGMA user_version = 8;")
    for row in ROWS:
      file.execute(row)
    file.commit()
  Database()
  yield database
  database.close()


def test_the_workers_history_comes_through_and_takes_housekeeping_and_certificates(migrated):
  assert [(row.id, row.subject_id, row.action, row.transition, row.task_id)
          for row in WorkerEvent.select()] == [(7, "w1", "reboot", "succeeded", "t1")]
  for action in ("registry_cleanup", "prune", "tmp_cleanup", "certificates"):
    WorkerEvent.create(worker="w1", subject_id="w1", transition="succeeded", action=action)


def test_the_run_says_what_changed_and_leaves_nothing_to_do(migrated):
  [run] = migration_runs()
  assert any("registry cleanup" in line["message"] for line in run["lines"])
  assert not [line for line in run["lines"] if line["level"] == "CRITICAL"]
