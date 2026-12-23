import contextlib
import os
import sqlite3
from pathlib import Path

import config
from services.db import encryption
from services.db.database import Database
from services.db.models import Build, Container, Task
from services.db.models import db as database

T = "2026-01-01 00:00:00"


def test_builds_get_no_repo_only_unfinished_deploys_lose_their_intent_and_tasks_are_kept(data_dir, monkeypatch, caplog):
  caplog.set_level("INFO")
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
    for name, intent, params in (("c1", "deploy", None), ("c2", "deploy", '{"build":"b1"}'), ("c3", "stop", None), ("c4", "delete", None),
                                 ("c5", None, None)):
      file.execute("INSERT INTO worker VALUES (?, ?, ?, ?, 0, 1)", (name, T, T, name))
      file.execute("INSERT INTO container VALUES (?, ?, ?, 1, ?, ?, ?)", (name, T, T, name, intent, params))
    file.execute("INSERT INTO task VALUES ('t1', ?, ?, 'deploy', '[\"worker:w1\"]', '{}', '{\"Worker\":\"w1\"}', 'main', "
                 "'failed', NULL, ?)", (T, T, T))
    file.commit()
  Database()
  try:
    row = Build.get_by_id("b1")
    assert row.repo is None and row.sha == "a" * 40
    assert {container.id: (container.intent, container.intent_params) for container in Container.select()} == {
        "c1": (None, None), "c2": (None, None), "c3": ("stop", None), "c4": ("delete", None), "c5": (None, None)}
    task = Task.get()
    assert (task.task_id, task.status, task.scopes, task.labels, task.started_at) == ("t1", "failed", ["worker:w1"], {"Worker": "w1"}, None)
    Task.create(task_id="t2", name="deploy", executor="main", status="queued")
    assert "Deploys not finished yet, cleared: 2. They need a new Deploy." in caplog.messages
  finally:
    database.close()
