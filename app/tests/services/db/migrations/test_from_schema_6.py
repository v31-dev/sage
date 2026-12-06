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
from services.db.models import ContainerEvent
from services.db.models import db as database

T = "2026-01-01 00:00:00"

ROWS = [
    f"INSERT INTO instance VALUES ('aaaaaaaaaaaaaaaa', '{T}', '{T}', 'bbbbbbbbbbbbbbbb')",
    f"INSERT INTO project VALUES ('shop', '{T}', '{T}', 'Shop', NULL, NULL, 0)",
    f"INSERT INTO container_event VALUES (7, '{T}', '{T}', 'c1', 'o1', 'observed', '{{\"health\": \"unhealthy\"}}', "
    "'t1', 'o1:observed', NULL, 'health', 'shop-web', 'w1')",
]


@pytest.fixture
def migrated(data_dir, monkeypatch, caplog):
  """A database at version 6 with a container event, after this version's boot."""
  caplog.set_level(logging.INFO)
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    file.executescript((Path(__file__).parent / "schemas" / "schema_6.sql").read_text() + "PRAGMA user_version = 6;")
    for row in ROWS:
      file.execute(row)
    file.commit()
  Database()
  yield database
  database.close()


def test_the_containers_history_comes_through_and_takes_reboot_starts(migrated):
  assert [(row.id, row.subject_id, row.action, row.transition, row.dedupe_key, row.application_name)
          for row in ContainerEvent.select()] == [(7, "c1", "health", "observed", "o1:observed", "shop-web")]
  ContainerEvent.create(subject_id="c1", transition="succeeded", action="reboot_start", reason={"boot_id": "boot-2"},
                        application_name="shop-web", worker_hostname="w1")


def test_the_run_says_what_changed_and_leaves_nothing_to_do(migrated):
  [run] = migration_runs()
  assert any("starts after a worker reboot" in line["message"] for line in run["lines"])
  assert not [line for line in run["lines"] if line["level"] == "CRITICAL"]
