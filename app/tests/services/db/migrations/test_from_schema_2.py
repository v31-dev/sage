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
from services.db.models import Backup
from services.db.models import db as database

T = "2026-01-01 00:00:00"


def backup(id, status):
  return ("INSERT INTO backup (id, created_at, updated_at, type, s3_path, storage_id, source_volume_id, "
          "source_volume_name, container_id, worker_hostname, application_id, slot_at, automatic, status, reason, "
          f"deleted_at) VALUES ('{id}', '{T}', '{T}', 'platform', 'base/backups/platform/{id}.db.enc', 's1', NULL, "
          f"NULL, NULL, NULL, NULL, '{T}', 1, '{status}', NULL, NULL)")


ROWS = [
    f"INSERT INTO instance VALUES ('aaaaaaaaaaaaaaaa', '{T}', '{T}', 'bbbbbbbbbbbbbbbb')",
    backup("b1", "queued"), backup("b2", "running"), backup("b3", "succeeded"), backup("b4", "cancelled"),
]


@pytest.fixture
def migrated(data_dir, monkeypatch, caplog):
  """A 0.2.1 database with backups in each state, after this version's boot."""
  caplog.set_level(logging.INFO)
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    file.executescript((Path(__file__).parent / "schemas" / "schema_2.sql").read_text() + "PRAGMA user_version = 2;")
    for row in ROWS:
      file.execute(row)
    file.commit()
  Database()
  yield database
  database.close()


def test_a_queued_backup_is_interrupted_and_the_others_come_through_unchanged(migrated):
  assert [(row.id, row.status) for row in Backup.select().order_by(Backup.id)] == [
      ("b1", "interrupted"), ("b2", "running"), ("b3", "succeeded"), ("b4", "cancelled")]


def test_the_run_names_the_backup_it_interrupted(migrated):
  [run] = migration_runs()
  assert [line["message"] for line in run["lines"] if "[b1]" in line["message"]] == [
      "The backup [b1] at [base/backups/platform/b1.db.enc] was queued and never started: it is interrupted."]
  assert not [line for line in run["lines"] if "[b2]" in line["message"] or "[b3]" in line["message"]]


def test_a_backup_can_no_longer_be_recorded_queued(migrated):
  with pytest.raises(Exception, match="CHECK constraint failed"):
    database.execute_sql(
        "INSERT INTO backup (id, created_at, updated_at, type, s3_path, storage_id, slot_at, automatic, status) "
        f"VALUES ('b5', '{T}', '{T}', 'platform', 'base/backups/platform/b5.db.enc', 's1', '{T}', 1, 'queued')")
