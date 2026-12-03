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
from services.db.models import ContainerEvent, Volume
from services.db.models import db as database

T = "2026-01-01 00:00:00"


def application(id, name):
  return ("INSERT INTO application (id, created_at, updated_at, project_id, name, label, description, type, image, repo, "
          f"path, env, args, build_secrets, command, container_count) VALUES ({id}, '{T}', '{T}', 'shop', '{name}', "
          f"'{name}', NULL, 'docker', 'nginx', NULL, 'Dockerfile', NULL, NULL, NULL, NULL, 0)")


def volume(id, name, cron, application_id):
  return f"INSERT INTO volume VALUES ('{id}', '{T}', '{T}', '{name}', '/{name}', {cron and repr(cron) or 'NULL'}, {application_id})"


ROWS = [
    f"INSERT INTO instance VALUES ('aaaaaaaaaaaaaaaa', '{T}', '{T}', 'bbbbbbbbbbbbbbbb')",
    f"INSERT INTO project VALUES ('shop', '{T}', '{T}', 'Shop', NULL, NULL, 2)",
    application(3, "web"), application(4, "db"),
    volume("v1", "files", "0 3 * * *", 3), volume("v2", "cache", None, 3), volume("v3", "data", "*/30 * * * 1-5", 4),
    volume("v4", "assets", "15 */6 * * *", 3),
    f"INSERT INTO container_event VALUES (7, '{T}', '{T}', 'c1', 'o1', 'succeeded', NULL, 't1', 'o1:succeeded', NULL, "
    "'backup_preserve', 'shop-db', 'w1')",
]


@pytest.fixture
def migrated(data_dir, monkeypatch, caplog):
  """A database at version 3 with volumes with and without a backup cron, after this version's boot."""
  caplog.set_level(logging.INFO)
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    file.executescript((Path(__file__).parent / "schemas" / "schema_3.sql").read_text() + "PRAGMA user_version = 3;")
    for row in ROWS:
      file.execute(row)
    file.commit()
  Database()
  yield database
  database.close()


def test_every_volume_comes_through_with_no_schedule_and_no_commands(migrated):
  assert [(row.id, row.name, row.path, row.application_id, row.backup_schedule, row.backup_command, row.restore_command)
          for row in Volume.select().order_by(Volume.id)] == [
      ("v1", "files", "/files", 3, None, None, None), ("v2", "cache", "/cache", 3, None, None, None),
      ("v3", "data", "/data", 4, None, None, None), ("v4", "assets", "/assets", 3, None, None, None)]


def test_the_containers_history_comes_through_and_takes_a_backup_of_a_running_container(migrated):
  assert [(row.id, row.subject_id, row.action, row.transition, row.dedupe_key, row.application_name) for row in ContainerEvent.select()] == [
      (7, "c1", "backup_preserve", "succeeded", "o1:succeeded", "shop-db")]
  ContainerEvent.create(subject_id="c1", transition="admitted", action="backup_live", application_name="shop-db", worker_hostname="w1")


def test_each_cleared_schedule_is_an_action_to_choose_one_again_by_application_and_volume(migrated):
  [run] = migration_runs()
  assert [line["message"] for line in run["lines"] if line["level"] == "CRITICAL"] == [
      "Sage - The backup schedule [*/30 * * * 1-5] of volume [data] of [shop-db] was cleared by this upgrade, which "
      "offers set schedules instead of a cron. Choose a schedule again on the volume's card, on its application's page.",
      "Sage - The backup schedule [15 */6 * * *] of volume [assets] of [shop-web] was cleared by this upgrade, which "
      "offers set schedules instead of a cron. Choose a schedule again on the volume's card, on its application's page.",
      "Sage - The backup schedule [0 3 * * *] of volume [files] of [shop-web] was cleared by this upgrade, which "
      "offers set schedules instead of a cron. Choose a schedule again on the volume's card, on its application's page."]


def test_the_run_names_each_volume_it_cleared(migrated):
  [run] = migration_runs()
  assert [line["message"] for line in run["lines"] if line["message"].startswith("Cleared the backup schedule")] == [
      "Cleared the backup schedule [*/30 * * * 1-5] of volume [data] ([v3]) of [shop-db]: this version offers set "
      "schedules instead of a cron.",
      "Cleared the backup schedule [15 */6 * * *] of volume [assets] ([v4]) of [shop-web]: this version offers set "
      "schedules instead of a cron.",
      "Cleared the backup schedule [0 3 * * *] of volume [files] ([v1]) of [shop-web]: this version offers set "
      "schedules instead of a cron."]
