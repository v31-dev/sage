import asyncio
import contextlib
import logging
import shutil
import sqlite3
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from services.backups.commands import add_backups, settle_backups
from services.backups.keys import archive_scope, is_automatic, metadata_key, taken_at, worker_copy_name
from services.certs import Certs
from services.cloudflare import Cloudflare
from services.containers.record import TargetRead
from services.containers.targets import Containers
from services.db import migrations
from services.db.database import Database
from services.db.migration_log import record
from services.db.models import Application, Backup, Build, ContainerEvent, Instance, Notification, Task, Worker, WorkerEvent, db
from services.domains.state import Domains
from services.history import interrupt_tasks, save_tasks
from services.logs import Logs
from services.manager.backup_catalog import BackupCatalogMixin
from services.manager.platform import PlatformMixin
from services.manager.queue import SCOPES, TASK_NAMES, QueueMixin
from services.manager.settings import SettingsMixin
from services.metrics import Metrics
from services.notification import Notifications
from services.releases import Releases
from services.s3 import S3
from services.settings import Settings
from services.tailscale import CommandError, Machine, Tailscale, owner_check
from services.updates import UpdateSource
from services.worker_reports import WorkerReports
from services.workers.state import Workers
from utils.archive import decrypt_file, encrypt_file
from utils.common import get_env, utcnow
from utils.errors import Conflict
from utils.executor import active_executor
from utils.logging import TaskFailed
from utils.queue import Outcome
from utils.queue import Store as Stored
from utils.queue import TaskQueue
from utils.retry import retry_async

STORE_A = {"access_key": "a", "secret_key": "a", "bucket": "a", "endpoint": "https://a.example.test", "path": "base"}
STORE_B = {**STORE_A, "bucket": "b"}


class Store:
  """A store as a folder: an upload copies the file to its key, a download copies it back; `fails` fails both."""

  def __init__(self, root: Path, identity: str):
    self.root, self.identity, self.fails, self.meta_fails = root, identity, None, None

  def get_full_path(self, key):
    return f"base/{key.strip('/')}"

  async def upload_to_key(self, file_path, s3_path):
    if self.fails:
      raise Exception(self.fails)
    key = f"{self.get_full_path(s3_path)}/{Path(file_path).name}"
    (self.root / key).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(file_path, self.root / key)
    return key

  async def put_object(self, s3_path, body: bytes, content_type="application/octet-stream", raw_path=False):
    if self.meta_fails or self.fails:
      raise Exception(self.meta_fails or self.fails)
    key = s3_path.strip("/") if raw_path else self.get_full_path(s3_path)
    (self.root / key).parent.mkdir(parents=True, exist_ok=True)
    (self.root / key).write_bytes(body)
    return key

  async def object_size(self, s3_key):
    return (self.root / s3_key).stat().st_size

  async def delete_object(self, s3_path, raw_path=False):
    key = s3_path.strip("/") if raw_path else self.get_full_path(s3_path)
    (self.root / key).unlink(missing_ok=True)

  async def download_key(self, s3_path, local_path, raw_path=False):
    if self.fails:
      raise Exception(self.fails)
    shutil.copy(self.root / s3_path, local_path)

  async def delete_key(self, s3_path, filter=None, raw_path=False):
    prefix = s3_path.strip("/") if raw_path else self.get_full_path(s3_path)
    removed = [key for key in sorted(self.keys()) if key.startswith(prefix) and (filter is None or filter(key))]
    for key in removed:
      (self.root / key).unlink()
    return removed

  def keys(self) -> set[str]:
    return {str(path.relative_to(self.root)) for path in self.root.rglob("*") if path.is_file()}


class Manager(PlatformMixin, QueueMixin):
  """The platform's part of the Manager, with the catalog's archives being deleted; what it requests of the other
  parts is recorded."""
  deleting_archives = BackupCatalogMixin.deleting_archives
  saving_notes = BackupCatalogMixin.saving_notes
  platform_backup_list = BackupCatalogMixin.platform_backup_list

  def __init__(self):
    self.pool, self.started_at = ThreadPoolExecutor(max_workers=1), datetime(2000, 1, 1)
    self.queue_facts = []
    self.requested = []
    self.last_platform_backup = None
    self.config_copies = {}
    self.setup_failures, self.stack_repairs, self.removal_failures, self.cert_failures = {"w1": 1.0}, {"w1": 1.0}, {"w1": 1.0}, {"w1": "err"}
    self._expired_holds = (frozenset({"d1"}), frozenset({"w1"}))
    self._container_availability = {"c1": True}
    self._worker_readiness = {"w1": True}
    self._worker_workable = {("w1", "100.64.0.2")}
    self._worker_tunnels_down = {"w1"}
    self._reported_tunnels_down = {"w1"}
    self.task_queue = TaskQueue(SCOPES, {lane: self.pool for lane in ("main", "common")},
                                notify=self._queue_changed,
                                names=TASK_NAMES | dict.fromkeys(("held", "later", "old"), Stored.REQUIRED))

  def __getattr__(self, name):
    if name.startswith("request_"):
      return lambda: self.requested.append(name)
    raise AttributeError(name)

  async def run(self):
    for _ in range(500):
      if not (self.task_queue.snapshot()["running"] or self.task_queue.snapshot()["queued"]):
        return
      self.task_queue.dispatch_tick()
      await asyncio.sleep(0.01)


@pytest.fixture
def stores(tmp_path, register):
  stores = SimpleNamespace(a=Store(tmp_path / "a", "sa"), b=Store(tmp_path / "b", "sb"))
  stores.configured = stores.a

  def session():
    if stores.configured is None:
      raise Conflict("S3 is not configured.")
    return stores.configured

  register(S3, SimpleNamespace(session=session, install=lambda values, revision: stores.installed.append(values)))
  stores.installed = []
  return stores


@pytest.fixture
def manager(db, stores, register):
  notices = []
  register(
      Notifications,
      SimpleNamespace(
          install=lambda values,
          revision: None,
          notify=lambda message,
          type="info",
          link=None,
          key=None: notices.append(
              (message,
               type,
               link))))
  manager = Manager()
  manager.notices = notices
  manager.fetched = []
  register(Releases, SimpleNamespace(refresh=lambda: manager.fetched.append(True)))
  token = active_executor.set(manager.pool)
  yield manager
  active_executor.reset(token)
  manager.pool.shutdown(wait=False, cancel_futures=True)


pytestmark = pytest.mark.usefixtures("thread_connections")


def tables(path):
  with contextlib.closing(sqlite3.connect(path)) as copy:
    return {table: copy.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            for (table,) in copy.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


async def take(manager, storage_id="sa", slot=None):
  """A platform backup taken as the queue runs its task: a user's asked now, or the schedule's for `slot`."""
  timing = {"slot": slot.isoformat()} if slot else {"requested_at": utcnow().isoformat()}
  await manager.backup_platform(storage_id=storage_id, **timing)


class TestBackup:
  def test_a_users_holds_its_part_of_the_store_with_nothing_recorded_and_is_refused_without_one(self, manager, stores, clock):
    manager.request_platform_backup()
    [task] = manager.task_queue.snapshot()["queued"]
    assert (tuple(task["key"]), task["scopes"], task["params"], task["quiet"]) == (
        ("backup_platform",), ["backup:write:platform"], {"storage_id": "sa", "requested_at": clock.current.isoformat()}, False)
    assert Backup.select().count() == 0
    stores.configured = None
    with pytest.raises(Conflict, match="S3 is not configured."):
      manager.request_platform_backup()
    assert len(manager.task_queue.snapshot()["queued"]) == 1

  def test_the_schedules_is_skipped_quietly_without_a_store(self, manager, stores, clock):
    stores.configured = None
    assert manager.request_platform_backup(clock.current) is None and manager.task_queue.snapshot()["queued"] == []

  def test_the_schedules_names_its_slot_and_never_replaces_a_users(self, manager, stores, clock):
    slot = clock.current.replace(second=0, microsecond=0).isoformat()
    user = manager.request_platform_backup()
    for _ in range(2):
      manager.request_platform_backup(clock.current)
    assert [(tuple(task["key"]), task["params"]) for task in manager.task_queue.snapshot()["queued"]] == [
        (("backup_platform",), {"storage_id": "sa", "requested_at": clock.current.isoformat()}),
        (("backup_platform", slot), {"storage_id": "sa", "slot": slot})]
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["backup_platform", "backup_platform_automatic"]
    assert manager.task_queue.snapshot()["queued"][0]["task_id"] == user

  def test_a_users_replaces_the_one_waiting(self, manager, stores):
    first = manager.request_platform_backup()
    second = manager.request_platform_backup()
    assert [task["task_id"] for task in manager.task_queue.snapshot()["queued"]] == [second] != [first]

  def test_the_catch_up_asks_for_each_schedules_most_recent_slot_before_the_start(self, manager, stores):
    manager.started_at, asked = datetime(2026, 1, 2, 9, 30), []
    manager.request_automatic_backups = lambda now, since_start=False: asked.append(since_start)
    manager.request_backup_catch_up("0 */12 * * *")
    [task] = manager.task_queue.snapshot()["queued"]
    assert asked == [True] and task["params"]["slot"] == "2026-01-02T00:00:00"

  async def test_its_backup_is_recorded_by_its_task_naming_this_release_and_the_databases_version(
          self, manager, stores, monkeypatch, clock):
    monkeypatch.setattr(config, "VERSION", "1.2.3")
    await take(manager)
    [row] = Backup.select()
    assert (row.type, row.storage_id, row.status, row.slot_at, row.automatic) == ("platform", "sa", "succeeded", clock.current, False)
    assert row.s3_path.startswith("base/backups/platform/") and row.s3_path.endswith(f"_1.2.3_{len(migrations.STEPS)}.db.enc")

  @pytest.mark.parametrize("automatic, status, deleted", [
      (False, "succeeded", False), (False, "failed", False), (True, "interrupted", False), (True, "cancelled", False),
      (True, "succeeded", True)])
  async def test_the_schedules_skips_a_slot_any_backup_within_five_minutes_holds(
          self, manager, stores, clock, automatic, status, deleted):
    slot = clock.current.replace(second=0, microsecond=0)
    [held] = add_backups("sa", slot - timedelta(minutes=4), automatic, ["base/backups/platform/m.db.enc"])
    Backup.update(status=status, deleted_at=utcnow() if deleted else None).where(Backup.id == held).execute()
    await take(manager, slot=slot)
    assert [row.id for row in Backup.select()] == [held] and stores.a.keys() == set() and manager.notices == []

  async def test_the_schedules_takes_its_slot_when_only_backups_further_away_or_in_another_store_are_there(
          self, manager, stores, clock, worker):
    slot = clock.current.replace(second=0, microsecond=0)
    settle_backups(add_backups("sa", slot - timedelta(minutes=6), True, ["base/backups/platform/m.db.enc"]), "succeeded")
    settle_backups(add_backups("sb", slot, True, ["base/backups/platform/n.db.enc"]), "succeeded")
    await take(manager, slot=slot)
    assert [(row.slot_at, row.automatic, row.status) for row in Backup.select().where(
        (Backup.storage_id == "sa") & (Backup.slot_at == slot))] == [(slot, True, "succeeded")]

  async def test_the_schedules_is_taken_when_something_changed_or_the_newest_is_a_day_old(self, manager, stores, clock, worker):
    async def slots(hours):
      clock.advance(timedelta(hours=hours))
      await take(manager, slot=clock.current)
      return Backup.select().where(Backup.status == "succeeded").count()

    assert await slots(3) == 1
    # What a backup leaves out is no change.
    for content in ("a", "b"):
      Notification.create(content=content)
    WorkerEvent.create(worker=worker, subject_id="w1", action="add", transition="admitted")
    assert await slots(3) == 1
    Worker.update(subdomain="blue").execute()
    assert await slots(3) == 2
    assert [await slots(hours) for hours in (3, 18, 4)] == [2, 2, 3]
    # Deleted by the user, so there is none to rely on; and a Manager that starts anew knows of none it wrote.
    Backup.update(deleted_at=utcnow()).execute()
    assert await slots(3) == 4
    manager.last_platform_backup = None
    assert await slots(3) == 5

  async def test_one_deleted_is_no_reason_to_skip_though_an_older_one_is_there(self, manager, stores, clock, worker):
    await take(manager, slot=clock.current)
    Worker.update(subdomain="blue").execute()
    clock.advance(timedelta(hours=3))
    await take(manager, slot=clock.current)
    Backup.update(deleted_at=utcnow()).where(Backup.slot_at == clock.current).execute()
    clock.advance(timedelta(hours=3))
    await take(manager, slot=clock.current)
    assert Backup.select().where(Backup.slot_at == clock.current).count() == 1

  async def test_the_schedules_name_says_so_and_only_a_users_is_told_of(self, manager, stores, clock, worker):
    await take(manager, slot=clock.current)
    [row] = Backup.select()
    assert row.s3_path.endswith("_auto.db.enc") and is_automatic(row.s3_path) and manager.notices == []

  async def test_a_sage_with_nothing_configured_takes_none_by_itself(self, manager, stores, clock):
    await take(manager, slot=clock.current)
    assert Backup.select().count() == 0 and stores.a.keys() == set()
    await take(manager)
    assert Backup.select().count() == 1

  @pytest.mark.parametrize("damage", [lambda path: path.write_bytes(path.read_bytes()[:-1] + b"x"), lambda path: path.unlink()],
                           ids=["altered", "not there"])
  async def test_one_that_does_not_come_back_from_the_store_fails_and_is_not_left_there(self, manager, stores, worker, monkeypatch, damage):
    upload = stores.a.upload_to_key

    async def damaging(file_path, s3_path):
      key = await upload(file_path, s3_path)
      damage(stores.a.root / key)
      return key

    monkeypatch.setattr(stores.a, "upload_to_key", damaging)
    with pytest.raises(TaskFailed, match="could not be read back from S3"):
      await take(manager)
    assert [row.status for row in Backup.select()] == ["failed"] and stores.a.keys() == set()
    assert manager.last_platform_backup is None

  async def test_the_schedules_queued_behind_a_users_finds_its_slot_taken_by_it(self, manager, stores, clock):
    manager.request_platform_backup()
    manager.request_platform_backup(clock.current)
    await manager.run()
    assert [(row.automatic, row.status) for row in Backup.select()] == [(False, "succeeded")]

  async def test_one_asked_as_another_is_admitted_leaves_one_completed_backup_and_nothing_cancelled(self, manager, stores):
    add_task, crossed = manager.task_queue.add_task, []

    def crossing(**arguments):
      manager.task_queue.add_task = add_task
      added = add_task(**arguments)
      crossed.append(manager.request_platform_backup())
      return added

    manager.task_queue.add_task = crossing
    manager.request_platform_backup()
    [task] = manager.task_queue.snapshot()["queued"]
    assert task["task_id"] == crossed[0]
    await manager.run()
    assert [row.status for row in Backup.select()] == ["succeeded"]

  async def test_one_asked_as_the_last_one_starts_is_taken_after_it(self, manager, stores):
    manager.request_platform_backup()
    manager.task_queue.dispatch_tick()
    manager.request_platform_backup()
    await manager.run()
    assert [row.status for row in Backup.select()] == ["succeeded"] * 2

  def test_one_the_queue_does_not_take_queues_nothing(self, manager, stores, monkeypatch):
    manager.task_queue.stop()
    monkeypatch.setattr(manager, "task_state", lambda: "running")
    assert manager.request_platform_backup() is not None and manager.task_queue.snapshot()["queued"] == []

  @pytest.mark.parametrize("hold", [
      lambda queue: queue.pause(), lambda queue: queue.stop(),
      lambda queue: queue.request_restore(task=lambda: None, name="restore_platform", executor="main")],
      ids=["paused", "stopping", "restoring"])
  def test_none_is_recorded_or_queued_while_the_queue_is_not_running(self, manager, stores, clock, hold):
    hold(manager.task_queue)
    before = manager.task_queue.snapshot()
    assert manager.request_platform_backup(clock.current) is None
    assert Backup.select().count() == 0 and manager.task_queue.snapshot() == before

  async def test_the_configuration_is_uploaded_encrypted_and_recorded_by_the_key_uploaded(
          self, manager, stores, worker, tmp_path):
    Notification.create(content="Deployed.")
    await take(manager)
    [row] = Backup.select()
    assert (row.storage_id, row.type, row.status, row.note, row.s3_path.startswith("base/backups/platform/")) == (
        "sa", "platform", "succeeded", None, True)
    assert stores.a.keys() == {row.s3_path, metadata_key(row.s3_path)}
    decrypt_file(stores.a.root / row.s3_path, tmp_path / "plain.db")
    held = tables(tmp_path / "plain.db")
    assert (held["worker"], held["notification"], held["backup"]) == (1, 0, 0)
    assert manager.notices == [("Platform backup created.", "success", "/backups")]

  async def test_a_note_writes_a_sidecar_and_sidecar_failure_rolls_back_the_archive(self, manager, stores, monkeypatch):
    monkeypatch.setattr(manager.task_queue, "_save", save_tasks)
    manager.request_platform_backup(note="Before release")
    queued = manager.task_queue.snapshot()["queued"]
    assert len(queued) == 1 and "note" not in queued[0]["params"]
    await manager.run()
    [row] = Backup.select()
    assert (row.status, row.note) == ("succeeded", "Before release")
    assert stores.a.keys() == {row.s3_path, metadata_key(row.s3_path)}
    assert (stores.a.root / metadata_key(row.s3_path)).read_bytes() == b'{"note": "Before release"}'
    assert "note" not in Task.select().where(Task.name == "backup_platform").get().params

    stores.a.meta_fails = "QuotaExceeded"
    manager.notices.clear()
    with pytest.raises(TaskFailed, match="QuotaExceeded"):
      await manager.backup_platform("sa", requested_at=utcnow().isoformat(), note="Rollback me")
    failed = Backup.select().where(Backup.status == "failed").get()
    assert failed.s3_path not in stores.a.keys()
    assert metadata_key(failed.s3_path) not in stores.a.keys()
    assert any("QuotaExceeded" in text for text, level, _ in manager.notices if level == "error")

  async def test_it_is_refused_with_nothing_recorded_once_the_store_changed_and_a_failed_upload_fails_it(self, manager, stores):
    stores.configured = stores.b
    with pytest.raises(TaskFailed, match="the backup storage has changed"):
      await take(manager)
    assert Backup.select().count() == 0
    stores.configured, stores.a.fails = stores.a, "AccessDenied"
    with pytest.raises(TaskFailed):
      await take(manager)
    assert [(row.status, row.reason) for row in Backup.select()] == [("failed", "AccessDenied")]
    assert manager.notices == [("The platform backup failed: AccessDenied", "error", "/backups")]

  async def test_its_copies_are_made_in_the_managers_temp_folder_and_gone_after(self, manager, stores, monkeypatch):
    snapshot, made = Database().snapshot, []
    monkeypatch.setattr(Database(), "snapshot", lambda path: made.append(path) or snapshot(path))
    await take(manager)
    assert [path.parent.parent for path in made] == [config.TMP_DIR] and list(config.TMP_DIR.iterdir()) == []

  async def test_two_taken_in_the_same_second_are_two_backups(self, manager, stores, clock):
    await take(manager)
    await take(manager)
    paths = [row.s3_path for row in Backup.select()]
    assert len(set(paths)) == 2 and stores.a.keys() == set(paths) | {metadata_key(path) for path in paths}

  async def test_deleting_one_while_the_next_uploads_in_the_same_second_leaves_the_next(self, stores, register, clock):
    class Catalog(Manager, BackupCatalogMixin):
      pass

    register(Notifications, SimpleNamespace(notify=lambda *notice: None))
    manager, uploading, release = Catalog(), asyncio.Event(), asyncio.Event()
    upload = stores.a.upload_to_key

    async def held(file_path, s3_path):
      key = await upload(file_path, s3_path)
      if Backup.select().where(Backup.status == "succeeded").count():
        uploading.set()
        await release.wait()
      return key

    stores.a.upload_to_key = held
    token = active_executor.set(manager.pool)
    try:
      manager.request_platform_backup()
      await manager.run()
      [first] = Backup.select()
      manager.request_platform_backup()
      manager.task_queue.dispatch_tick()
      await asyncio.wait_for(uploading.wait(), 5)
      manager.request_backup_deletion(first.id)
      for _ in range(500):
        manager.task_queue.dispatch_tick()
        if [task["name"] for task in manager.task_queue.snapshot()["running"]] == ["backup_platform"]:
          break
        await asyncio.sleep(0.01)
      assert first.s3_path not in stores.a.keys()
      release.set()
      await manager.run()
    finally:
      active_executor.reset(token)
      manager.pool.shutdown(wait=False, cancel_futures=True)
    [second] = Backup.select().where(Backup.deleted_at.is_null())
    assert stores.a.keys() == {second.s3_path, metadata_key(second.s3_path)}


class TestRestoreRequest:
  def test_an_old_reference_cannot_restore_a_replacement(self, manager, stores):
    first = Backup.create(s3_path="old", storage_id="sa", type="platform")
    first.delete_instance()
    second = Backup.create(s3_path="new", storage_id="sa", type="platform")
    assert second.id != first.id

    with pytest.raises(LookupError):
      manager.request_platform_restore(first.id)
    assert manager.task_state() == "running" and manager.task_snapshot() == {"running": [], "queued": []}

  def test_only_a_platform_backup_of_the_configured_store_is_restored(self, manager, stores):
    with pytest.raises(LookupError):
      manager.request_platform_restore("missing")
    archive = Backup.create(s3_path="base/backups/applications/x", storage_id="sa", type="application")
    with pytest.raises(ValueError):
      manager.request_platform_restore(archive.id)
    elsewhere = Backup.create(s3_path="base/backups/platform/x.db.enc", storage_id="sb", type="platform")
    with pytest.raises(Conflict):
      manager.request_platform_restore(elsewhere.id)
    failed = Backup.create(s3_path="base/backups/platform/y.db.enc", storage_id="sa", type="platform", status="failed")
    with pytest.raises(Conflict, match="Only a completed backup"):
      manager.request_platform_restore(failed.id)
    deleted = Backup.create(s3_path="base/backups/platform/z.db.enc", storage_id="sa", type="platform", deleted_at=utcnow())
    with pytest.raises(LookupError):
      manager.request_platform_restore(deleted.id)

  def test_a_backup_being_deleted_is_refused_before_anything_is_queued(self, manager, stores):
    backup = Backup.create(s3_path="base/backups/platform/20260101_030000_4444444444444444_0.2.0_1.db.enc", storage_id="sa",
                           type="platform")
    manager.add_task(task=asyncio.sleep, key=("delete_archive", "sa", backup.s3_path),
                     scopes={archive_scope(backup.s3_path)}, executor="main", params={"delay": 0})
    with pytest.raises(Conflict, match="^A backup that is being deleted can't be restored.$"):
      manager.request_platform_restore(backup.id)
    assert manager.task_state() == "running"
    assert [task["name"] for task in manager.task_snapshot()["queued"]] == ["delete_archive"]

  def test_a_backup_a_later_sage_took_is_refused_before_anything_is_queued(self, manager, stores):
    later = Backup.create(s3_path=f"base/backups/platform/20260101_030000_4444444444444444_9.0.0_{len(migrations.STEPS) + 1}.db.enc",
                          storage_id="sa", type="platform")
    with pytest.raises(Conflict, match="A backup from a later version of Sage can't be restored."):
      manager.request_platform_restore(later.id)
    assert manager.task_state() == "running" and manager.task_snapshot() == {"running": [], "queued": []}

  def test_it_waits_as_the_restore_and_names_its_backup_while_restoring(self, manager, stores):
    backup = Backup.create(s3_path="base/backups/platform/20260101_030000_4444444444444444_0.2.0_1.db.enc", storage_id="sa", type="platform")
    manager.request_platform_restore(backup.id)
    [task] = manager.task_queue.snapshot()["queued"]
    assert (task["name"], task["key"], task["scopes"], task["executor"], task["params"]) == (
        "restore_platform", ["restore_platform", backup.s3_path], [], "main", {"s3_path": backup.s3_path, "storage_id": "sa"})
    assert (manager.task_state(), manager.restoring_from()) == ("restoring", "2026-01-01T03:00:00")

  def test_the_backup_being_restored_is_the_one_its_key_names_whatever_its_params_say(self, manager, stores):
    manager.add_restore(task=manager.restore_platform, name="restore_platform", executor="main",
                        key=("restore_platform", "base/backups/platform/20260101_030000_4444444444444444_0.2.0_1.db.enc"),
                        params={"s3_path": "base/backups/platform/20250101_030000_4444444444444444_0.2.0_1.db.enc", "storage_id": "sa"})
    assert manager.restoring_from() == "2026-01-01T03:00:00"

  def test_every_other_request_is_refused_while_it_waits(self, manager, stores):
    backup = Backup.create(s3_path="base/backups/platform/20260101_030000_4444444444444444_0.2.0_1.db.enc", storage_id="sa", type="platform")
    manager.request_platform_restore(backup.id)
    assert manager.add_task(task=asyncio.sleep, key=("later",), scopes=set(), executor="main").outcome == Outcome.REFUSED
    with pytest.raises(Conflict, match="not running"):
      manager.request_platform_restore(backup.id)
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["restore_platform"]


class TestRestore:
  @pytest.fixture
  async def backup(self, manager, stores, worker):
    """A platform backup taken with store A's settings saved, then the live configuration changed: another worker, store
    B's settings, a notification, memory of the old configuration."""
    Settings().set("s3", STORE_A)
    await take(manager)
    row = Backup.get()
    Worker.create(hostname="w2", subdomain="blue")
    Settings().set("s3", STORE_B)
    Notification.create(content="Added w2.")
    Containers()._reads["c"] = TargetRead("absent")
    Workers().record_setup("w1", "succeeded")
    WorkerReports()._history["w1"] = [object()]
    Metrics().record_disk("w1", {"sage-c": 9.0})
    for hostname, address in (("w1", "100.64.0.8"), ("w2", "100.64.0.9")):
      Tailscale()._ssh[hostname], Tailscale()._machines[hostname] = "reachable", Machine(address, f"node-{hostname}")
    container = SimpleNamespace(worker_id="w1", application=SimpleNamespace(name="web", project_id="demo"))
    Domains().record_dns_error(SimpleNamespace(id="d1", container=container), "f", "boom")
    return row

  async def test_it_restores_the_configuration_as_a_restart_would_find_it(self, manager, stores, backup, signals, caplog):
    caplog.set_level("INFO")
    generation, ran = Instance.get().state_generation, []

    async def waiting():
      ran.append(Worker.select().count())

    manager.add_task(task=waiting, key=("old",), scopes=set(), executor="main")
    manager.request_platform_restore(backup.id)
    await manager.run()
    assert [worker.hostname for worker in Worker.select()] == ["w1"]
    assert Notification.select().count() == 0 and Instance.get().state_generation != generation
    assert Settings().get("s3") == STORE_B and stores.installed[-1] == STORE_B
    assert (Containers().target("c"), Workers().setup("w1"), Domains().dns_error("d1", "f")) == (TargetRead("unobserved"), None, None)
    assert (Tailscale().ssh("w2"), Tailscale().address("w2")) == ("unobserved", None)
    assert (Tailscale().ssh("w1"), Tailscale().address("w1"), WorkerReports().latest("w1")) == ("unobserved", None, None)
    assert Metrics().disk_due("w1")
    assert (manager.setup_failures, manager.stack_repairs, manager.removal_failures, manager.cert_failures) == ({}, {}, {}, {})
    assert (manager._expired_holds, manager._container_availability, manager._worker_readiness, manager._worker_workable,
            manager._worker_tunnels_down) == ((frozenset(), frozenset()), {}, {}, set(), set())
    assert manager.task_state() == "running" and manager.task_queue.snapshot()["queued"] == []
    assert sorted(manager.requested) == STARTUP and manager.fetched == [True]
    assert ran == [2], "the task queued before the restore ran first, on the configuration it was queued against"
    assert manager.notices[-1] == (f"Platform restored from the backup taken at {taken_at(backup.s3_path)}.", "success", "/backups")
    steps = [message for message in caplog.messages if message.startswith(("Downloaded and decrypted", "Installed it", "Settings and memory"))]
    assert steps[0] == f"Downloaded and decrypted the backup taken at {taken_at(backup.s3_path)}."
    assert steps[1].startswith("Installed it (migration run ") and steps[1].endswith(").")
    assert steps[2:] == ["Settings and memory reloaded."]

  async def test_it_leaves_no_build(self, manager, stores, worker, application):
    Settings().set("s3", STORE_A)
    Build.create(task_id="b1", application=application, worker="w1", ref="", build_hash="h", status="succeeded",
                 started_at=utcnow(), digest="sha256:x")
    await take(manager)
    manager.request_platform_restore(Backup.get().id)
    await manager.run()
    assert Build.select().count() == 0 and Application.select().count() == 1

  async def test_the_current_configuration_is_backed_up_first_so_that_there_is_a_way_back(self, manager, stores, backup, tmp_path):
    held = stores.a.keys()
    manager.request_platform_restore(backup.id)
    await manager.run()
    assert [worker.hostname for worker in Worker.select()] == ["w1"]
    archive, note = sorted(stores.a.keys() - held)
    assert is_automatic(archive) and note == metadata_key(archive)
    assert (stores.a.root / note).read_bytes() == b'{"note": "Before a platform restore"}'
    decrypt_file(stores.a.root / archive, tmp_path / "before.db")
    assert tables(tmp_path / "before.db")["worker"] == 2

  async def test_without_that_backup_nothing_is_restored(self, manager, stores, backup, monkeypatch):
    async def fails(file_path, s3_path):
      raise Exception("QuotaExceeded")

    monkeypatch.setattr(stores.a, "upload_to_key", fails)
    manager.request_platform_restore(backup.id)
    await manager.run()
    assert Worker.select().count() == 2
    assert "failed; nothing changed: QuotaExceeded" in manager.notices[-1][0]

  async def test_a_new_sage_has_nothing_to_back_up_first(self, manager, stores, worker):
    Settings().set("s3", STORE_A)
    await take(manager)
    held, row = stores.a.keys(), Backup.get()
    worker.delete_instance()
    manager.request_platform_restore(row.id)
    await manager.run()
    assert Worker.select().count() == 1 and stores.a.keys() == held

  async def test_no_task_from_before_it_is_left_but_its_own(self, manager, stores):
    """A deletion whose end could not be stored would be asked again, on a volume the restore may have brought back."""
    Settings().set("s3", STORE_A)
    await take(manager)
    manager.task_queue = TaskQueue(SCOPES, {"main": manager.pool}, names=TASK_NAMES, save=save_tasks, interrupt=interrupt_tasks,
                                   notify=manager._queue_changed)
    Task.create(task_id="d1", name="delete_volume_archives", executor="main", status="running", started_at=utcnow(),
                params={"volume_id": "v1", "storage_id": "sa"})
    rows, real = [], manager.end_restore
    manager.end_restore = lambda: rows.extend(Task.select(Task.task_id, Task.status).tuples()) or real()
    restore = manager.request_platform_restore(Backup.get().id)
    await manager.run()
    assert rows == [(restore, "running")]
    assert manager.interrupt_lost_tasks() == []
    assert Task.get_by_id(restore).status == "completed" and Task.get_or_none(Task.task_id == "d1") is None

  async def test_a_cleanup_error_after_install_still_finalizes_the_restore(
          self, manager, stores, worker, application, monkeypatch):
    Settings().set("s3", STORE_A)
    Build.create(task_id="b1", application=application, worker="w1", ref="", build_hash="h", status="running", started_at=utcnow())
    await take(manager)
    row = Backup.get()
    Worker.create(hostname="w2", subdomain="blue")
    Settings().set("s3", STORE_B)
    Workers().record_setup("w1", "succeeded")

    import os

    real_os_unlink = os.unlink

    def failing_os_unlink(path, *args, **kwargs):
      if Path(path).is_relative_to(config.TMP_DIR):
        raise OSError("temp busy")
      return real_os_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", failing_os_unlink)
    manager.request_platform_restore(row.id)
    await manager.run()
    assert [w.hostname for w in Worker.select()] == ["w1"]
    assert Settings().get("s3") == STORE_B and Workers().setup("w1") is None
    assert manager.task_state() == "running"
    assert manager.notices[-1] == (f"Platform restored from the backup taken at {taken_at(row.s3_path)}.", "success", "/backups")

  async def test_a_failed_download_changes_nothing_and_reconciles(self, manager, stores, backup, caplog):
    caplog.set_level("INFO")
    manager.request_platform_restore(backup.id)
    stores.a.fails = "AccessDenied"
    await manager.run()
    assert not any(message.startswith(("Downloaded and decrypted", "Installed it")) for message in caplog.messages)
    assert sorted(worker.hostname for worker in Worker.select()) == ["w1", "w2"] and Settings().get("s3") == STORE_B
    assert Workers().setup("w1") == "succeeded"
    assert sorted(manager.requested) == STARTUP and manager.fetched == [True]
    assert manager.task_state() == "running"
    assert manager.notices[-1] == (f"The platform restore from the backup taken at {taken_at(backup.s3_path)} failed; nothing changed: "
                                   "AccessDenied", "error", "/backups")

  async def test_a_restore_refused_once_the_store_changed_changes_nothing_and_reconciles(self, manager, stores, backup):
    (stores.b.root / backup.s3_path).parent.mkdir(parents=True)
    shutil.copy(stores.a.root / backup.s3_path, stores.b.root / backup.s3_path)
    stores.configured = stores.b
    with pytest.raises(TaskFailed):
      await manager.restore_platform(backup.s3_path, "sa")
    assert Worker.select().count() == 2 and Workers().setup("w1") == "succeeded"
    assert sorted(manager.requested) == STARTUP
    assert queued(manager) == [(("refresh_latest_release",), [], "main", False)]

  async def test_the_history_starts_empty(self, manager, stores, worker, application):
    from services.db.models import Container
    Settings().set("s3", STORE_A)
    await take(manager)
    row = Backup.get()
    container = Container.create(application=application, worker=worker)
    ContainerEvent.create(container=container, subject_id=container.id, action="deploy", transition="admitted",
                          application_name="demo-web", worker_hostname="w1")
    manager.request_platform_restore(row.id)
    await manager.run()
    assert (ContainerEvent.select().count(), Notification.select().count(), Backup.select().count()) == (0, 0, 0)

  async def test_one_with_nothing_to_migrate_does_not_tell_of_the_starts_migration_again(self, manager, stores, backup):
    record("boot", "boot", "migrated", [], [{"where": "Sage", "command": None, "why": "x"}])
    manager.request_platform_restore(backup.id)
    await manager.run()
    assert manager.notices[-1] == (f"Platform restored from the backup taken at {taken_at(backup.s3_path)}.", "success", "/backups")


class Tailnet:
  """The tailnet's machines, each a folder in place of `WORKER_HOME_DIR`, where commands run in a real shell; `asleep`
  don't answer, and `lost` lose their connection that many times."""

  def __init__(self, root):
    self.root, self.names, self.asleep, self.lost, self.listed, self.checked = root, [], set(), {}, True, []

  def add(self, name, stamp=None):
    self.names.append(name)
    home = self.root / name
    (home / "revisions").mkdir(parents=True)
    if stamp is not None:
      (home / "revisions" / "owner").write_text(stamp)
    return home

  def listed_peers(self):
    return {name: Machine(name, f"node-{name}") for name in self.names} if self.listed else None

  async def answers(self, address):
    return address not in self.asleep

  async def clear(self):
    pass

  async def exec_command(self, hostname, command, timeout=300, unit=None, listing=False):
    self.checked.append(owner_check(hostname) is not None)
    if self.lost.get(hostname):
      self.lost[hostname] -= 1
      raise CommandError("its connection closed before it ended", transient=True)
    ran = subprocess.run(["sh", "-c", command.replace(config.WORKER_HOME_DIR, str(self.root / hostname))],
                         capture_output=True, text=True)
    if ran.returncode:
      raise CommandError(f"exit code {ran.returncode}")
    return 0, ran.stdout.splitlines()


class TestConfigCopies:
  """A lost Sage, restored from the copy of its configuration on a worker."""

  @pytest.fixture
  def tailnet(self, tmp_path, register, monkeypatch):
    async def at_once(delay):
      pass

    monkeypatch.setattr("services.manager.platform.retry_async", partial(retry_async, sleep=at_once))
    return register(Tailscale, Tailnet(tmp_path / "tailnet"))

  @pytest.fixture
  def lost(self, manager, stores, worker, tailnet, tmp_path):
    """The copy on w1, from a Sage with S3 set, which is then lost: a new one has nothing configured and no S3."""
    Settings().set("s3", STORE_A)
    home = tailnet.add("w1", f"old {get_env('DOMAIN')} w1 node-w1")
    copy = home / "backup" / worker_copy_name(datetime(2026, 1, 1, 12), "ab" * 32, "0.3.0", len(migrations.STEPS))
    copy.parent.mkdir()
    Database().snapshot(tmp_path / "plain.db")
    encrypt_file(tmp_path / "plain.db", copy)
    worker.delete_instance()
    Settings().set("s3", dict.fromkeys(STORE_A))
    stores.configured = None
    return copy

  async def look(self, manager):
    manager.request_config_copy_discovery()
    await manager.run()
    return manager.platform_backup_list()

  async def test_it_lists_those_of_this_domain_newest_first_with_the_ones_in_s3(self, manager, stores, tailnet, lost, signals):
    newer = worker_copy_name(datetime(2026, 1, 2), "cd" * 32, "0.3.0", len(migrations.STEPS))
    for name, stamp in (("w2", f"old {get_env('DOMAIN')} w2 node-w2\n"), ("dev", "x dev.example.test dev node-dev"), ("bare", None)):
      home = tailnet.add(name, stamp)
      (home / "backup").mkdir()
      (home / "backup" / newer).write_bytes(b"")
      (home / "backup" / "notes.txt").write_bytes(b"")
    tailnet.add("laptop")
    stores.configured = stores.a
    Backup.create(s3_path="base/backups/platform/20260101_180000_4444444444444444_0.3.0_1.db.enc", storage_id="sa", type="platform",
                  created_at=datetime(2026, 1, 1, 18))
    listed = await self.look(manager)
    assert [(backup["worker_hostname"], backup["created_at"], backup["restore_refusal"]) for backup in listed] == [
        ("w2", datetime(2026, 1, 2), None), (None, datetime(2026, 1, 1, 18), None), ("w1", datetime(2026, 1, 1, 12), None)]
    assert Backup.select().count() == 1 and (UpdateSource.BACKUPS, None) in signals
    assert manager.notices[-1] == ("Found 2 backups on 2 workers.", "success", "/backups")
    assert not any(tailnet.checked)

  async def test_a_machine_that_cannot_be_read_leaves_the_others_and_a_lost_connection_is_tried_again(self, manager, tailnet, lost):
    for name in ("asleep", "gone"):
      tailnet.add(name, f"old {get_env('DOMAIN')} {name} node")
    tailnet.asleep, tailnet.lost = {"asleep"}, {"gone": 9, "w1": 2}
    assert [backup["worker_hostname"] for backup in await self.look(manager)] == ["w1"]

  async def test_a_name_with_an_impossible_date_is_left_out_alone(self, manager, tailnet, lost):
    home = tailnet.add("w2", f"old {get_env('DOMAIN')} w2 node-w2")
    (home / "backup").mkdir()
    for folder in (home / "backup", lost.parent):
      (folder / lost.name.replace("20260101", "20261340")).write_bytes(b"")
    assert [backup["worker_hostname"] for backup in await self.look(manager)] == ["w1"]

  async def test_a_look_replaces_what_the_one_before_found(self, manager, tailnet, lost):
    assert len(await self.look(manager)) == 1
    lost.unlink()
    assert await self.look(manager) == []
    assert manager.notices[-1] == ("No backups found on the workers that can be reached.", "warning", "/backups")

  async def test_one_restores_the_configuration_with_its_s3_settings_and_no_s3_here(self, manager, tailnet, lost):
    [copy] = await self.look(manager)
    manager.request_platform_restore(copy["id"])
    assert manager.restoring_from() == "2026-01-01T12:00:00"
    await manager.run()
    assert [worker.hostname for worker in Worker.select()] == ["w1"]
    assert Settings().get("s3") == STORE_A
    assert manager.notices[-1] == ("Platform restored from the backup taken at 2026-01-01 12:00 UTC.", "success", "/backups")
    assert manager.config_copies == {} and sorted(manager.requested) == STARTUP

  async def test_the_s3_settings_set_here_are_kept(self, manager, tailnet, lost):
    Settings().set("s3", STORE_B)
    [copy] = await self.look(manager)
    manager.request_platform_restore(copy["id"])
    await manager.run()
    assert Worker.select().count() == 1 and Settings().get("s3") == STORE_B

  @pytest.mark.parametrize("damage", [lambda copy: copy.unlink(), lambda copy: copy.write_bytes(copy.read_bytes()[:-9])])
  async def test_one_gone_or_damaged_since_changes_nothing(self, manager, tailnet, lost, damage):
    [copy] = await self.look(manager)
    damage(lost)
    manager.request_platform_restore(copy["id"])
    await manager.run()
    assert Worker.select().count() == 0 and "failed; nothing changed" in manager.notices[-1][0]
    assert manager.task_state() == "running"

  async def test_it_is_only_for_a_sage_with_nothing_configured(self, manager, tailnet, lost):
    [copy] = await self.look(manager)
    Worker.create(hostname="w9", subdomain="blue")
    assert manager.platform_backup_list() == [] and manager.backup_status()["configured"]
    for refused in (manager.request_config_copy_discovery, lambda: manager.request_platform_restore(copy["id"])):
      with pytest.raises(Conflict, match="Only a Sage without workers and projects"):
        refused()
    with pytest.raises(TaskFailed):
      await manager.restore_platform(copy["s3_path"], copy["storage_id"])
    assert "nothing changed: something was configured meanwhile" in manager.notices[-1][0]
    assert [worker.hostname for worker in Worker.select()] == ["w9"]

  async def test_one_of_a_later_release_is_listed_and_refused(self, manager, tailnet, lost):
    lost.rename(lost.with_name(worker_copy_name(datetime(2026, 1, 1), "ab" * 32, "9.0.0", len(migrations.STEPS) + 1)))
    [copy] = await self.look(manager)
    assert copy["restore_refusal"] == "A backup from a later version of Sage can't be restored."
    with pytest.raises(Conflict, match="later version"):
      manager.request_platform_restore(copy["id"])

  def test_the_look_is_refused_while_the_machines_are_not_known(self, manager, tailnet):
    tailnet.listed = False
    with pytest.raises(Conflict, match="aren't known yet"):
      manager.request_config_copy_discovery()


class TestMigrationNotice:
  def test_a_run_that_left_steps_says_how_many_and_links_to_its_log(self, manager):
    record("r1", "boot", "migrated", [], [{"where": "Sage", "command": None, "why": "x"}] * 3)
    manager.notify_migration("r1")
    assert manager.notices == [(f"This start of Sage brought its data up to v{config.VERSION}. It left 3 steps to do by hand.",
                                "warning", "/upgrade?migration=r1")]

  def test_a_restores_run_that_left_none_says_so(self, manager):
    record("r1", "restore", "recreated", [])
    manager.notify_migration("r1")
    assert manager.notices == [(f"The platform restore brought its data up to v{config.VERSION}.", "info",
                                "/upgrade?migration=r1")]

  def test_a_run_this_process_did_not_record_last_is_not_told(self, manager):
    record("r1", "boot", "migrated", [])
    manager.notify_migration("r2")
    record("r2", "restore", "migrated", [])
    manager.notify_migration("r1")
    assert manager.notices == []


class TestFacts:
  async def test_the_backup_status_follows_a_running_platform_backup_and_a_discovery_and_a_clear_queued(self, manager):
    assert manager.backup_status() == {"platform_backup_in_progress": False, "discovery_in_progress": False,
                                       "worker_discovery_in_progress": False, "clear_in_progress": False, "configured": False}
    manager.add_task(task=asyncio.sleep, key=("backup_platform",), scopes=set(), executor="main", params={"delay": 0})
    manager.add_task(task=asyncio.sleep, key=("discover_backups",), scopes={"backup"}, executor="main",
                     params={"delay": 0})
    manager.add_task(task=asyncio.sleep, key=("clear_store", "sa"), scopes={"backup"}, executor="main",
                     params={"delay": 0})
    assert manager.backup_status() == {"platform_backup_in_progress": False, "discovery_in_progress": True,
                                       "worker_discovery_in_progress": False, "clear_in_progress": True, "configured": False}
    manager.task_queue.dispatch_tick()
    assert manager.backup_status()["platform_backup_in_progress"] is True
    await manager.run()

  def test_nothing_is_being_restored_outside_a_restore_or_from_a_key_without_a_time(self, manager, stores):
    assert manager.restoring_from() is None
    backup = Backup.create(s3_path="base/backups/platform/latest.db.enc", storage_id="sa", type="platform")
    manager.request_platform_restore(backup.id)
    assert (manager.task_state(), manager.restoring_from()) == ("restoring", None)

  def test_a_restore_is_refused_while_sage_is_stopping(self, manager, stores):
    backup = Backup.create(s3_path="base/backups/platform/20260101_030000_4444444444444444_0.2.0_1.db.enc", storage_id="sa", type="platform")
    manager.stop_tasks()
    with pytest.raises(Conflict, match="not running"):
      manager.request_platform_restore(backup.id)

  def test_its_facts_are_the_restore_and_the_backup_status(self, manager):
    facts = manager.platform_queue_facts()
    assert [fact._compute() for fact in facts] == [None, manager.backup_status()]


STARTUP = sorted(["request_worker_observation", "request_worker_paths", "request_tunnel_listing", "request_container_observation",
                  "request_certificate_renewal", "request_dns_reconcile", "request_backup_discovery",
                  "request_settings_checks"])


def queued(manager):
  return [(tuple(task["key"]), task["scopes"], task["executor"], task["quiet"]) for task in manager.task_queue.snapshot()["queued"]]


class TestStartup:
  def test_startup_requests_what_runs_when_sage_starts_and_checks_for_a_release_visibly(self, manager):
    manager.request_startup()
    assert sorted(manager.requested) == STARTUP
    assert queued(manager) == [(("refresh_latest_release",), [], "main", False)]

  def test_a_release_check_asked_for_while_one_is_queued_is_that_one(self, manager):
    queued_id = manager.request_release_check()
    assert manager.request_release_check() == queued_id
    assert queued(manager) == [(("refresh_latest_release",), [], "main", False)]

  async def test_a_release_check_asked_for_while_one_runs_is_that_one(self, manager, register):
    register(Releases, SimpleNamespace(refresh=lambda: None))
    running_id = manager.request_release_check()
    manager.task_queue.dispatch_tick()
    assert manager.request_release_check() == running_id
    assert queued(manager) == []
    await manager.run()


class TestMetricsFlush:
  @pytest.fixture
  def flushed(self, register):
    flushed = []
    register(Metrics, SimpleNamespace(flush=lambda: flushed.append(True)))
    return flushed

  @staticmethod
  async def holding():
    await asyncio.sleep(0.05)

  def test_it_is_one_quiet_task_on_the_metrics_lane(self, manager, flushed):
    manager.request_metrics_flush()
    manager.request_metrics_flush()
    assert queued(manager) == [(("flush_metrics",), ["metrics"], "main", True)]

  async def test_it_waits_while_the_daily_metrics_cleanup_runs(self, manager, flushed):
    manager.add_task(task=self.holding, key=("metrics_cleanup",), scopes={"metrics"}, executor="main")
    manager.task_queue.dispatch_tick()
    manager.request_metrics_flush()
    manager.task_queue.dispatch_tick()
    assert [name for (name,), *_ in queued(manager)] == ["flush_metrics"]
    await manager.run()
    assert flushed == [True]

  async def test_it_runs_while_other_work_holds_its_scopes(self, manager, flushed):
    manager.add_task(task=self.holding, key=("held",), scopes={"worker", "cloudflare", "backup", "settings"}, executor="main")
    manager.task_queue.dispatch_tick()
    manager.request_metrics_flush()
    manager.task_queue.dispatch_tick()
    assert queued(manager) == []
    await manager.run()
    assert flushed == [True]


class TestCleanup:
  @pytest.fixture
  def cleaned(self, register):
    cleaned = []
    register(Metrics, SimpleNamespace(cleanup=lambda: cleaned.append("metrics")))
    register(Logs, SimpleNamespace(cleanup=lambda: cleaned.append("logs")))
    return cleaned

  def test_each_part_is_a_visible_task_of_its_own_and_the_store_is_asked_to_prune(self, manager, cleaned):
    manager.request_cleanup()
    manager.request_cleanup()
    assert sorted(queued(manager)) == [(("logs_cleanup",), [], "common", False), (("metrics_cleanup",), ["metrics"], "main", False),
                                       (("purge_history",), [], "common", False), (("safety_copies_cleanup",), [], "common", False)]
    assert sorted(manager.requested) == sorted(["request_worker_tmp_cleanup", "request_worker_prune", "request_registry_cleanup",
                                                "request_backup_retention"] * 2)

  async def test_a_cleanup_asked_for_while_one_runs_queues_none_of_its_parts(self, manager, cleaned):
    manager.request_cleanup()
    manager.task_queue.dispatch_tick()
    manager.request_cleanup()
    assert queued(manager) == []
    await manager.run()

  async def test_every_part_runs_while_the_database_refuses_writes(self, manager, cleaned, monkeypatch):
    def refuses(changes):
      raise RuntimeError("database or disk is full")

    monkeypatch.setattr(manager.task_queue, "_save", refuses)
    manager.request_cleanup()
    await manager.run()
    assert cleaned == ["metrics", "logs"] and "request_backup_retention" in manager.requested

  async def test_the_tasks_run_while_other_work_holds_its_scopes(self, manager, cleaned, clock):
    Notification.create(content="Deployed.")
    clock.advance(timedelta(days=15))

    async def holding():
      await asyncio.sleep(0.05)

    manager.add_task(task=holding, key=("held",), scopes={"worker", "cloudflare", "backup", "settings"}, executor="main")
    manager.task_queue.dispatch_tick()
    manager.request_cleanup()
    manager.task_queue.dispatch_tick()
    assert {task["name"] for task in manager.task_queue.snapshot()["running"]} >= {"held", "metrics_cleanup"}
    await manager.run()
    assert cleaned == ["metrics", "logs"] and Notification.select().count() == 0


class TestInfo:
  class Shown(PlatformMixin, SettingsMixin, QueueMixin):
    """The platform's and the settings' parts of the Manager, with the real settings status."""

    def __init__(self):
      self.version, self.started_at = "1.0.0", datetime(2026, 1, 1, 9)
      self.task_queue = TaskQueue(SCOPES, names=TASK_NAMES | dict.fromkeys(("held", "later", "old"), Stored.REQUIRED), executors={})

  @pytest.fixture
  def shown(self, db, register):
    register(Tailscale, SimpleNamespace(ip=lambda: "100.64.0.1"))
    register(Releases, SimpleNamespace(latest_version="9.9.9"))
    register(Certs, SimpleNamespace(status=lambda: []))
    register(
        Cloudflare,
        SimpleNamespace(
            get_account_id=lambda required=True: "a1",
            get_tunnel_id=lambda required=True: "t1", connection=lambda: None,
            tunnel_name="sage-example.test",
            tunnel_status="healthy"))
    Settings()
    return self.Shown()

  def test_it_is_what_every_page_shows_of_the_manager(self, shown):
    info = shown.info()
    assert {key: value for key, value in info.items() if key != "settings"} == {
        "version": "1.0.0", "latest_version": "9.9.9", "domain": "example.test", "name": "manager", "ip": "100.64.0.1",
        "start_time": "2026-01-01T09:00:00", "state": "running", "restoring_from": None, "database": None,
        "migration": None}
    assert set(info["settings"]) == {"tailscale", "cloudflare", "s3", "notifications"}

  def test_it_shows_the_latest_migration_run_of_this_process(self, shown, data_dir):
    record("r1", "boot", "migrated", [], [{"where": "Sage", "command": None, "why": "x"}])
    assert shown.info()["migration"] == {"run": "r1", "trigger": "boot", "release": config.VERSION, "outcome": "migrated",
                                         "actions": 1}

  def test_it_reads_no_database(self, shown, monkeypatch):
    def refuse(*args, **kwargs):
      raise AssertionError("The info read the database.")

    monkeypatch.setattr(db, "execute_sql", refuse)
    assert shown.info()["settings"]["s3"]["state"] == "not_configured"

  def test_a_settings_status_that_cannot_be_built_is_none_and_logged(self, shown, monkeypatch, caplog):
    def fails():
      raise RuntimeError("no status")

    monkeypatch.setattr(shown, "settings_status", fails)
    with caplog.at_level(logging.ERROR):
      assert shown.info()["settings"] is None
    assert "Could not build the settings status." in caplog.text
