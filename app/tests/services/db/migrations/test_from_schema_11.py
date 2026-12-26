import contextlib
import os
import sqlite3
from pathlib import Path

import config
from services.db import encryption
from services.db.database import Database
from services.db.models import Worker
from services.db.models import db as database

T = "2026-01-01 00:00:00"


def test_workers_are_kept_without_a_machine(data_dir, monkeypatch):
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    file.executescript((Path(__file__).parent / "schemas" / "schema_11.sql").read_text() + "PRAGMA user_version = 11;")
    for name in ("w1", "w2"):
      file.execute("INSERT INTO worker VALUES (?, ?, ?, ?, 0, 1)", (name, T, T, name))
    file.commit()
  Database()
  try:
    assert [(worker.hostname, worker.subdomain, worker.builds, worker.node_id) for worker in Worker.select().order_by(Worker.hostname)] == [
        ("w1", "w1", True, None), ("w2", "w2", True, None)]
  finally:
    database.close()
