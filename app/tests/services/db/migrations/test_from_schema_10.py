import contextlib
import os
import sqlite3
from pathlib import Path

import config
from services.db import encryption
from services.db.database import Database
from services.db.models import Build
from services.db.models import db as database

T = "2026-01-01 00:00:00"


def test_preexisting_builds_migrate_with_null_repo(data_dir, monkeypatch):
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    file.executescript((Path(__file__).parent / "schemas" / "schema_10.sql").read_text() + "PRAGMA user_version = 10;")
    file.execute("INSERT INTO project VALUES ('demo', ?, ?, 'Demo', NULL, NULL, 1)", (T, T))
    file.execute("INSERT INTO worker VALUES ('w1', ?, ?, 'sub', 0, 1)", (T, T))
    file.execute("INSERT INTO application VALUES (1, ?, ?, 'demo', 'web', 'Web', NULL, 'git', NULL, "
                 "'https://github.com/user/repo.git', 'Dockerfile', NULL, NULL, NULL, NULL, 0, NULL, NULL, NULL, NULL, 0)",
                 (T, T))
    file.execute("INSERT INTO build VALUES ('b1', ?, ?, 1, 'w1', 'main', ?, 'sha256:x', 'h', 'succeeded', NULL, ?, ?)",
                 (T, T, "a" * 40, T, T))
    file.commit()
  Database()
  try:
    row = Build.get_by_id("b1")
    assert row.repo is None and row.sha == "a" * 40
  finally:
    database.close()
