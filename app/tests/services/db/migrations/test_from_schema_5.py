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
from services.db.models import Application, Backup
from services.db.models import db as database

T = "2026-01-01 00:00:00"

ROWS = [
    f"INSERT INTO instance VALUES ('aaaaaaaaaaaaaaaa', '{T}', '{T}', 'bbbbbbbbbbbbbbbb')",
    f"INSERT INTO project VALUES ('shop', '{T}', '{T}', 'Shop', NULL, NULL, 2)",
    "INSERT INTO application (id, created_at, updated_at, project_id, name, label, description, type, image, repo, path, "
    "env, args, build_secrets, command, container_count, response_headers, health_check, memory_limit_mb, cpu_limit) "
    f"VALUES (3, '{T}', '{T}', 'shop', 'web', 'Web', NULL, 'docker', 'nginx', NULL, 'Dockerfile', NULL, NULL, NULL, "
    "'serve', 0, NULL, '{\"mode\": \"none\"}', 256, 0.5)",
    "INSERT INTO application (id, created_at, updated_at, project_id, name, label, description, type, image, repo, path, "
    "env, args, build_secrets, command, container_count, response_headers, health_check, memory_limit_mb, cpu_limit) "
    f"VALUES (4, '{T}', '{T}', 'shop', 'api', 'API', NULL, 'git', NULL, 'https://github.com/user/api.git', 'Dockerfile', "
    "NULL, NULL, NULL, NULL, 0, NULL, NULL, NULL, NULL)",
    "INSERT INTO backup (id, created_at, updated_at, type, s3_path, storage_id, source_volume_id, source_volume_name, "
    "container_id, worker_hostname, application_id, slot_at, automatic, status, reason, deleted_at) "
    f"VALUES ('bk1', '{T}', '{T}', 'platform', 'backups/platform/20260101_000000_bk1_0.2.2_5.db.enc', 'store1', "
    f"NULL, NULL, NULL, NULL, NULL, '{T}', 0, 'succeeded', NULL, NULL)",
]


@pytest.fixture
def migrated(data_dir, monkeypatch, caplog):
  """A database at version 5 with two applications, after this version's boot."""
  caplog.set_level(logging.INFO)
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    file.executescript((Path(__file__).parent / "schemas" / "schema_5.sql").read_text() + "PRAGMA user_version = 5;")
    for row in ROWS:
      file.execute(row)
    file.commit()
  Database()
  yield database
  database.close()


def test_every_application_comes_through_with_its_configuration_and_emergency_mode_off(migrated):
  assert [(row.id, row.name, row.command, row.health_check, row.memory_limit_mb, row.cpu_limit, row.emergency_mode)
          for row in Application.select().order_by(Application.id)] == [
      (3, "web", "serve", {"mode": "none"}, 256, 0.5, False), (4, "api", None, None, None, None, False)]


def test_every_backup_comes_through_with_empty_note(migrated):
  assert [(row.id, row.type, row.s3_path, row.status, row.note)
          for row in Backup.select().order_by(Backup.id)] == [
      ("bk1", "platform", "backups/platform/20260101_000000_bk1_0.2.2_5.db.enc", "succeeded", None)]


def test_the_run_says_what_changed_and_leaves_nothing_to_do(migrated):
  [run] = migration_runs()
  assert any("Emergency mode, off for every application" in line["message"] for line in run["lines"])
  assert any("note column" in line["message"] for line in run["lines"])
  assert not [line for line in run["lines"] if line["level"] == "CRITICAL"]
