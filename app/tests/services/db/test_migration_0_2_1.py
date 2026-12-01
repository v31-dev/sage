import contextlib
import logging
import os
import sqlite3

import pytest

import config
from services.db import encryption, migrations, migrator
from services.db.database import Database
from services.db.migration_log import migration_runs
from services.db.models import Backup
from services.db.models import db as database

T = "2026-01-01 00:00:00"


def backup(id, status):
  return (f"INSERT INTO backup VALUES ('{id}', '{T}', '{T}', 'platform', 'base/backups/platform/{id}.db.enc', 's1', NULL, "
          f"NULL, NULL, NULL, NULL, '{T}', 1, '{status}', NULL, NULL)")


ROWS = [
    f"INSERT INTO instance VALUES ('aaaaaaaaaaaaaaaa', '{T}', '{T}', 'bbbbbbbbbbbbbbbb')",
    backup("b1", "queued"), backup("b2", "running"), backup("b3", "succeeded"), backup("b4", "cancelled"),
]


@pytest.fixture
def migrated(data_dir, monkeypatch, caplog):
  """A database of 0.2.x with backups in each state, after this version's boot."""
  caplog.set_level(logging.INFO)
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])
  setting = next(statement for statement in migrator.statements(migrations.BASELINE)
                 if statement.startswith('CREATE TABLE "setting"'))
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    file.executescript("".join(migrations.SCHEMA_0_2.values()) + setting + ";\nPRAGMA user_version = 1;")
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
    database.execute_sql(backup("b5", "queued"))
