import contextlib
import os
import sqlite3
from pathlib import Path

import config
from services.db import encryption
from services.db.database import Database
from services.db.models import Application, Backup
from services.db.models import db as database

T = "2026-01-01 00:00:00"


def test_catalog_keeps_backups_independent_of_their_application_and_accepts_corruption(data_dir, monkeypatch):
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    file.executescript((Path(__file__).parent / "schemas" / "schema_12.sql").read_text() + "PRAGMA user_version = 12;")
    file.execute(f"INSERT INTO project (name, label, created_at, updated_at, application_count) VALUES ('demo', 'Demo', '{T}', '{T}', 1)")
    file.execute(
        f"INSERT INTO application (id, project_id, name, label, type, path, container_count, emergency_mode, created_at, updated_at) "
        f"VALUES (7, 'demo', 'web', 'Web', 'docker', 'Dockerfile', 0, 0, '{T}', '{T}')")
    file.execute(
        f"INSERT INTO backup (id, created_at, updated_at, type, s3_path, storage_id, source_volume_id, source_volume_name, "
        f"container_id, worker_hostname, application_id, slot_at, automatic, status, reason, note, deleted_at) VALUES "
        f"('b1', '{T}', '{T}', 'application', 'k1', 's1', 'v1', 'data', 'c1', 'w1', 7, '{T}', 0, 'succeeded', NULL, 'hi', NULL)")
    file.execute(
        f"INSERT INTO backup (id, created_at, updated_at, type, s3_path, storage_id, source_volume_id, source_volume_name, "
        f"container_id, worker_hostname, application_id, slot_at, automatic, status, reason, note, deleted_at) VALUES "
        f"('b2', '{T}', '{T}', 'platform', 'k2', 's1', NULL, NULL, NULL, NULL, NULL, '{T}', 1, 'succeeded', NULL, NULL, NULL)")
    file.commit()
  Database()
  try:
    Application.delete().execute()
    volume, platform = Backup.select().order_by(Backup.id)
    assert (volume.id, volume.s3_path, volume.storage_id, volume.status, volume.note) == ("b1", "k1", "s1", "succeeded", "hi")
    assert (volume.source_volume_id, volume.source_volume_name, volume.container_id, volume.worker_hostname) == ("v1", "data", "c1", "w1")
    assert (volume.source_project_name, volume.source_application_name) == (None, None)
    assert (platform.id, platform.s3_path, platform.storage_id, platform.status, platform.automatic) == ("b2", "k2", "s1", "succeeded", True)
    corrupted = Backup.create(type="platform", s3_path="k3", storage_id="s1", status="corrupted", reason="Missing metadata file.")
    assert Backup.get_by_id(corrupted.id).status == "corrupted"
  finally:
    database.close()
