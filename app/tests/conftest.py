import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from peewee import SqliteDatabase

# TZ puts the suite away from UTC (+5:30), so a time read from the local clock fails a test.
os.environ.update(
    TZ="Asia/Kolkata",
    ENCRYPTION_KEY=Fernet.generate_key().decode(),
    DOMAIN="example.test",
    CLOUDFLARE_API_TOKEN="test-token",
    TS_NAME="manager",
    ENV="development",
)
time.tzset()


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
  """A known bug keeps the run red until it is fixed: an expected failure, whether set by a
  marker or by pytest.xfail(), is reported as a failure. pytest leaves a failure out of the
  exit code while the report has `wasxfail`, so that is removed. A skip is only for a tool the
  host lacks, so it is conditional and says why: an unconditional `skip` marker, or a
  `pytest.skip()` without a reason, fails too."""
  report = yield
  if hasattr(report, "wasxfail"):
    reason = report.wasxfail
    del report.wasxfail
    report.outcome = "failed"
    report.longrepr = f"{item.nodeid}: xfail is not allowed, fix the bug instead ({reason or 'no reason given'})."
  elif report.skipped and item.get_closest_marker("skip") is not None:
    report.outcome = "failed"
    report.longrepr = f"{item.nodeid}: an unconditional skip is not allowed; skip only for a missing tool (skipif)."
  elif (report.skipped and call.excinfo is not None and call.excinfo.errisinstance(pytest.skip.Exception)
        and not str(call.excinfo.value.msg).strip()):
    report.outcome = "failed"
    report.longrepr = f"{item.nodeid}: a skip must say which tool is missing."
  return report


@pytest.fixture(autouse=True)
def _reset_singletons():
  from services.base import Singleton
  Singleton._instances.clear()
  Singleton._locks.clear()
  yield
  Singleton._instances.clear()
  Singleton._locks.clear()


@pytest.fixture(autouse=True)
def tailnet_address(monkeypatch):
  """What `tailscale ip -4` prints for the real `Tailscale`, which runs it when built (`stdout`); other commands run as
  they are."""
  answer, run = SimpleNamespace(stdout="100.64.0.1\n"), subprocess.run

  def fake(command, *args, **kwargs):
    if command == ["tailscale", "ip", "-4"]:
      return subprocess.CompletedProcess(command, 0, answer.stdout, "")
    return run(command, *args, **kwargs)

  monkeypatch.setattr(subprocess, "run", fake)
  return answer


@pytest.fixture
def eager_threads():
  """Threads switch as often as they can, which is what exposes a missing lock."""
  interval = sys.getswitchinterval()
  sys.setswitchinterval(1e-6)
  yield
  sys.setswitchinterval(interval)


class Clock:
  """The frozen utcnow(): `clock.set(datetime(2026, 1, 1, 12))`, `clock.advance(timedelta(minutes=1))`."""

  def __init__(self):
    self.current = datetime(2026, 1, 1, 12, 0, 0)

  def set(self, value: datetime):
    self.current = value

  def advance(self, delta: timedelta):
    self.current += delta


@pytest.fixture
def clock(monkeypatch):
  """Freezes `utils.common.utcnow()` at 2026-01-01 12:00 UTC until the test moves it."""
  from utils import common
  frozen = Clock()

  class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
      assert tz is timezone.utc, "utcnow() reads the clock in UTC"
      return frozen.current.replace(tzinfo=timezone.utc)

  monkeypatch.setattr(common, "datetime", FrozenDatetime)
  return frozen


@pytest.fixture
def machine_timezone(monkeypatch):
  """Runs the test in another time zone: `machine_timezone("Asia/Kolkata")`."""

  def use(name: str):
    monkeypatch.setenv("TZ", name)
    time.tzset()

  yield use
  monkeypatch.undo()
  time.tzset()


@pytest.fixture
def register():
  """Put a fake where a service singleton would be built: `register(Cloudflare, fake)`."""
  from services.base import Singleton

  def _register(cls, fake):
    Singleton._instances[cls] = fake
    return fake

  return _register


class Signals:
  def __init__(self):
    self.signals, self.published = [], []

  def changed(self, source, key=None):
    self.signals.append((source, key))

  def publish(self, feed, rows, key=None):
    self.published.append((feed, rows, key))


@pytest.fixture
def signals(register):
  """What was published to the update hub, as (source, key) pairs in order."""
  from services.updates import Updates
  return register(Updates, Signals()).signals


@pytest.fixture
def notices(db):
  """The notices recorded so far, oldest first, as (type, content, link)."""
  from services.db.models import Notification
  return lambda: [(row.type, row.content, row.link) for row in Notification.select().order_by(Notification.id)]


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
  import config
  monkeypatch.setattr(config, "DATA_DIR", tmp_path)
  monkeypatch.setattr(config, "DB_PATH", tmp_path / "data.db")
  monkeypatch.setattr(config, "TMP_DIR", tmp_path / "tmp")
  config.TMP_DIR.mkdir()
  return tmp_path


@pytest.fixture
def db(data_dir, monkeypatch):
  from services.db import encryption
  from services.db.database import Database
  from services.db.models import db as database
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])
  Database()
  yield database
  database.close()


@pytest.fixture
def thread_connections(db, monkeypatch):
  """Closes the connections the app's worker threads open, to the database and to the log files. Each test client
  starts its own short-lived threads, and Python 3.13 and later warn about a connection left to garbage collection."""
  from utils.executor import NOTIFICATIONS_EXECUTOR
  opened = []
  connect = SqliteDatabase._connect

  def tracked(database):
    database.connect_params["check_same_thread"] = False
    connection = connect(database)
    opened.append(connection)
    return connection

  monkeypatch.setattr(SqliteDatabase, "_connect", tracked)
  yield
  # A queue write failure records its notice on the notification thread, which can still be using SQLite.
  NOTIFICATIONS_EXECUTOR.submit(lambda: None).result()
  for connection in opened:
    connection.close()


@pytest.fixture
def project(db):
  from services.db.models import Project
  return Project.create(name="demo", label="Demo")


@pytest.fixture
def application(project):
  from services.db.models import Application
  return Application.create(project=project, name="web", label="Web", image="nginx")


@pytest.fixture
def worker(db):
  from services.db.models import Worker
  return Worker.create(hostname="w1", subdomain="red")
