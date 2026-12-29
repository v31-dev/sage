import asyncio
import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from services.backups.catalog import CatalogRow, reconcile_catalog
from services.backups.commands import apply_catalog
from services.backups.keys import (APPLICATIONS_PREFIX, BACKUP_TIMESTAMP_FORMAT, archive_scope, archive_write_scope, full_key, metadata_key,
                                   store_scope, volume_archive_key)
from services.db.models import Backup, Task, Volume
from services.history import interrupt_tasks, save_tasks
from services.manager.backup_catalog import BackupCatalogMixin
from services.manager.builds import BuildsMixin
from services.manager.queue import SCOPES, TASK_NAMES, QueueMixin
from services.s3 import S3
from services.updates import UpdateSource
from utils.errors import Conflict
from utils.executor import active_executor
from utils.logging import TaskFailed
from utils.queue import TaskQueue

NOW = datetime(2026, 1, 20, 12)
VOLUME_META = '{"project": "demo", "application": "web", "volume": "data", "worker": "w1", "automatic": true, "method": "files"}'

MANAGER = "https://manager.core.example.test"


class Store:
  """A store as a folder: its objects are files under it, at their full keys; `fails` names a prefix whose listing or
  deletion fails."""

  def __init__(self, root: Path, identity: str):
    self.root, self.identity, self.fails = root, identity, None
    self.target = SimpleNamespace(endpoint="https://store.example.test", bucket=identity, path="base")

  def get_full_path(self, key):
    return full_key(self.target.path, key)

  def put(self, key, full=False, content: bytes | str = "archive"):
    path = self.root / (key if full else self.get_full_path(key))
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
      path.write_bytes(content)
    else:
      path.write_text(content)
    return str(path.relative_to(self.root))

  def key_exists(self, s3_path, raw_path=False) -> bool:
    key = s3_path.strip("/") if raw_path else self.get_full_path(s3_path)
    return (self.root / key).is_file()

  async def put_object(self, s3_path, body: bytes, content_type="application/octet-stream", raw_path=False):
    key = s3_path.strip("/") if raw_path else self.get_full_path(s3_path)
    if self.fails and key.startswith(self.get_full_path(self.fails)):
      raise Exception("AccessDenied")
    self.put(key, full=True, content=body)
    return key

  async def get_object(self, s3_path, raw_path=False) -> bytes | None:
    key = s3_path.strip("/") if raw_path else self.get_full_path(s3_path)
    if self.fails and key.startswith(self.get_full_path(self.fails)):
      raise Exception("AccessDenied")
    path = self.root / key
    return path.read_bytes() if path.is_file() else None

  async def delete_object(self, s3_path, raw_path=False):
    key = s3_path.strip("/") if raw_path else self.get_full_path(s3_path)
    if self.fails and key.startswith(self.get_full_path(self.fails)):
      raise Exception("AccessDenied")
    (self.root / key).unlink(missing_ok=True)

  def keys(self) -> set[str]:
    return {str(path.relative_to(self.root)) for path in self.root.rglob("*") if path.is_file()}

  def _under(self, prefix):
    if self.fails and prefix.startswith(self.get_full_path(self.fails)):
      raise Exception("AccessDenied")
    return sorted(key for key in self.keys() if key.startswith(prefix))

  async def list_objects(self, prefix):
    folder = self.get_full_path(prefix)
    return {key: (self.root / key).stat().st_size for key in self._under(f"{folder}/" if folder else "")}

  async def delete_key(self, s3_path, filter=None, raw_path=False):
    prefix = s3_path.strip("/") if raw_path else self.get_full_path(s3_path)
    if not raw_path and prefix:
      prefix = f"{prefix}/"
    deleted = [key for key in self._under(prefix) if filter is None or filter(key)]
    for key in deleted:
      (self.root / key).unlink()
    return deleted


class Manager(BackupCatalogMixin, BuildsMixin, QueueMixin):
  def __init__(self):
    self.pool, self.started_at = ThreadPoolExecutor(max_workers=1), NOW
    self.queue_facts = []
    self.config_copies = {}
    self.task_queue = TaskQueue(SCOPES, names=TASK_NAMES, executors={"main": self.pool},
                                notify=self._queue_changed)

  def container_states(self, containers):
    assert not containers, "its volumes are deleted only from applications without containers here"
    return {}

  async def run(self):
    for _ in range(500):
      if not (self.task_queue.snapshot()["running"] or self.task_queue.snapshot()["queued"]):
        return
      self.task_queue.dispatch_tick()
      await asyncio.sleep(0.01)


@pytest.fixture
def stores(tmp_path, register):
  """Two stores, A configured; `stores.configured` is the one S3 hands out, None for none."""
  stores = SimpleNamespace(a=Store(tmp_path / "a", "sa"), b=Store(tmp_path / "b", "sb"))
  stores.configured = stores.a

  def session():
    if stores.configured is None:
      raise Conflict("S3 is not configured.")
    return stores.configured

  register(S3, SimpleNamespace(session=session))
  return stores


@pytest.fixture
def manager(stores, clock):
  clock.set(NOW)
  manager = Manager()
  token = active_executor.set(manager.pool)
  yield manager
  active_executor.reset(token)
  manager.pool.shutdown(wait=False, cancel_futures=True)


@pytest.fixture
def volume(application):
  return Volume.create(application=application, name="data", path="/data")


def named(days_ago=0):
  """An archive's name, taken `days_ago` days before NOW."""
  return f"{(NOW - timedelta(days=days_ago)).strftime(BACKUP_TIMESTAMP_FORMAT)}_4444444444444444"


def archive_key(volume, days_ago=0, container="0123456789abcdef"):
  return volume_archive_key(volume.id, container, named(days_ago))


def row(store, key, volume=None, **fields):
  return Backup.create(s3_path=store.get_full_path(key), storage_id=store.identity, type="application" if volume else "platform",
                       source_volume_id=volume.id if volume else None, source_volume_name=volume.name if volume else None,
                       source_project_name=volume.application.project_id if volume else None,
                       source_application_name=volume.application.name if volume else None, **fields)


def catalog():
  return sorted((backup.storage_id, backup.s3_path, backup.type, backup.source_volume_name) for backup in Backup.select())


def queued(manager):
  return [(tuple(task["key"]), task["scopes"], task["params"], task["labels"], task["quiet"])
          for task in manager.task_queue.snapshot()["queued"]]


class TestDeletion:
  def test_the_row_stays_while_its_archives_deletion_holds_its_part_of_its_store(
          self, manager, stores, volume, db, signals):
    backup = row(stores.a, archive_key(volume), volume)
    manager.request_backup_deletion(backup.id)
    assert Backup.get_by_id(backup.id).s3_path == backup.s3_path and (UpdateSource.VOLUME_BACKUPS, volume.id) not in signals
    part = hashlib.sha256(backup.s3_path.encode()).hexdigest()[:16]
    assert queued(manager) == [(("delete_archive", "sa", backup.s3_path), [f"backup:archive:{part}"],
                                {"s3_path": backup.s3_path, "storage_id": "sa"}, {"Backup of": "data"}, False)]

  def test_a_platform_backup_is_named_so(self, manager, stores, db):
    manager.request_backup_deletion(row(stores.a, f"backups/platform/{named()}_0.2.0_1.db.enc").id)
    assert queued(manager)[0][3] == {"Backup of": "the platform"}

  def test_a_backup_not_listed_is_not_found(self, manager, db):
    with pytest.raises(LookupError):
      manager.request_backup_deletion("missing")

  def test_a_deleted_backup_is_not_found_again(self, manager, stores, volume):
    backup = row(stores.a, archive_key(volume), volume, deleted_at=NOW)
    with pytest.raises(LookupError):
      manager.request_backup_deletion(backup.id)
    assert queued(manager) == []

  @pytest.mark.parametrize("status", ["failed", "cancelled", "interrupted"])
  @pytest.mark.parametrize("left", [True, False])
  async def test_a_backup_that_was_not_completed_goes_with_any_archive_it_left(self, manager, stores, volume, status, left):
    backup = row(stores.a, archive_key(volume), volume, status=status)
    if left:
      stores.a.put(backup.s3_path, full=True)
      stores.a.put(metadata_key(backup.s3_path), full=True, content=VOLUME_META)
    assert manager.request_backup_deletion(backup.id)
    await manager.run()
    assert stores.a.keys() == set() and Backup.get_by_id(backup.id).deleted_at == NOW

  def test_a_backup_being_taken_cannot_be_deleted(self, manager, stores, volume):
    backup = row(stores.a, archive_key(volume), volume, status="running")
    with pytest.raises(Conflict, match="still being taken"):
      manager.request_backup_deletion(backup.id)
    assert Backup.get_by_id(backup.id).deleted_at is None
    assert queued(manager) == []

  async def test_exactly_its_archive_is_deleted(self, manager, stores, volume):
    key = stores.a.put(archive_key(volume))
    sibling = stores.a.put(key + ".old", full=True)
    backup = row(stores.a, archive_key(volume), volume)
    kept = row(stores.a, archive_key(volume, 1), volume)
    elsewhere = row(stores.b, archive_key(volume), volume)
    await manager.delete_archive(key, "sa")
    assert stores.a.keys() == {sibling}
    assert Backup.get_by_id(backup.id).deleted_at == NOW
    assert Backup.get_by_id(kept.id).deleted_at is None
    assert Backup.get_by_id(elsewhere.id).deleted_at is None

  async def test_a_slow_deletion_marks_the_row_only_once_its_archive_is_removed(self, manager, stores, volume, signals):
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    entered, release = asyncio.Event(), asyncio.Event()
    original = stores.a.delete_key

    async def delete_key(*args, **kwargs):
      entered.set()
      await release.wait()
      return await original(*args, **kwargs)

    stores.a.delete_key = delete_key
    manager.request_backup_deletion(backup.id)
    manager.task_queue.dispatch_tick()
    try:
      await asyncio.wait_for(entered.wait(), 5)
      assert Backup.get_by_id(backup.id).deleted_at is None
      assert (UpdateSource.VOLUME_BACKUPS, volume.id) not in signals
    finally:
      release.set()
      await manager.run()
    assert Backup.get_by_id(backup.id).deleted_at is not None
    assert signals == [(UpdateSource.VOLUME_BACKUPS, volume.id)]

  def test_a_cancelled_deletion_keeps_the_backup(self, manager, stores, volume):
    backup = row(stores.a, archive_key(volume), volume)
    manager.request_backup_deletion(backup.id)
    manager.task_queue.stop()
    assert Backup.get_by_id(backup.id).s3_path == backup.s3_path

  async def test_an_interruption_after_archive_removal_is_reconciled_by_discovery(self, manager, stores, volume):
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    original = stores.a.delete_key

    async def delete_key(*args, **kwargs):
      await original(*args, **kwargs)
      raise asyncio.CancelledError()

    stores.a.delete_key = delete_key
    with pytest.raises(asyncio.CancelledError):
      await manager.delete_archive(backup.s3_path, backup.storage_id)
    assert Backup.select().where(Backup.id == backup.id).exists()
    await manager.discover_backups("sa")
    assert not Backup.select().where(Backup.id == backup.id).exists()

  async def test_a_deletion_queued_before_the_store_changed_touches_neither_store(self, manager, stores, volume):
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    stores.b.put(backup.s3_path, full=True)
    manager.request_backup_deletion(backup.id)
    stores.configured = stores.b
    await manager.run()
    assert stores.a.keys() == {backup.s3_path} and stores.b.keys() == {backup.s3_path}
    assert Backup.get_by_id(backup.id).s3_path == backup.s3_path

  async def test_one_path_in_two_stores_is_two_deletions_and_a_repeat_in_one_store_is_absorbed(self, manager, stores, volume):
    key = archive_key(volume)
    stores.a.put(key)
    stores.b.put(key)
    entered, release = asyncio.Event(), asyncio.Event()
    original = stores.a.delete_key

    async def delete_key(*args, **kwargs):
      entered.set()
      await release.wait()
      return await original(*args, **kwargs)

    stores.a.delete_key = delete_key
    first = manager.request_backup_deletion(row(stores.a, key, volume).id)
    manager.task_queue.dispatch_tick()
    await entered.wait()
    assert manager.request_backup_deletion(row(stores.a, key, volume).id) == first
    stores.configured = stores.b
    assert manager.request_backup_deletion(row(stores.b, key, volume).id) != first
    release.set()
    await manager.run()
    assert stores.a.keys() == set() and stores.b.keys() == set()
    assert all(backup.deleted_at is not None for backup in Backup.select())

  async def test_a_deletion_that_fails_fails_the_task_and_says_which_backup(self, manager, stores, volume, notices):
    key = stores.a.put(archive_key(volume))
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.fails = "backups"
    with pytest.raises(TaskFailed):
      await manager.delete_archive(key, "sa")
    assert notices() == [("error", "The backup taken at 2026-01-20 12:00 UTC could not be deleted from S3: AccessDenied",
                          f"{MANAGER}/backups")]
    assert Backup.get_by_id(backup.id).s3_path == key

  async def test_a_confirmed_archive_deletion_marks_the_row_deleted_even_when_sidecar_removal_fails(
          self, manager, stores, notices):
    from services.s3 import DeletionFailed
    key = stores.a.put(f"backups/platform/{named()}_0.2.0_1.db.enc")
    sidecar = stores.a.put(metadata_key(key), full=True, content='{"note": "keep"}')
    backup = row(stores.a, key.removeprefix("base/"))

    async def delete_key(s3_path, filter=None, raw_path=False):
      (stores.a.root / key).unlink()
      raise DeletionFailed(f"Failed to delete {sidecar}: AccessDenied", [key])

    stores.a.delete_key = delete_key
    with pytest.raises(TaskFailed):
      await manager.delete_archive(key, "sa")
    assert Backup.get_by_id(backup.id).deleted_at is not None
    with pytest.raises(LookupError):
      manager.backup_download_link(backup.id)
    assert notices() == [(
        "error",
        f"The backup taken at 2026-01-20 12:00 UTC was deleted from S3, but its metadata could not be removed: "
        f"Failed to delete {sidecar}: AccessDenied",
        f"{MANAGER}/backups",
    )]

  async def test_a_sidecar_only_confirmed_deletion_keeps_the_row_active(self, manager, stores):
    from services.s3 import DeletionFailed
    key = stores.a.put(f"backups/platform/{named()}_0.2.0_1.db.enc")
    sidecar = stores.a.put(metadata_key(key), full=True, content='{"note": "keep"}')
    backup = row(stores.a, key.removeprefix("base/"))

    async def delete_key(s3_path, filter=None, raw_path=False):
      (stores.a.root / sidecar).unlink()
      raise DeletionFailed(f"Failed to delete {key}: AccessDenied", [sidecar])

    stores.a.delete_key = delete_key
    with pytest.raises(TaskFailed):
      await manager.delete_archive(key, "sa")
    assert Backup.get_by_id(backup.id).deleted_at is None


class TestBeingDeleted:
  async def test_an_archive_is_being_deleted_while_its_deletion_is_queued_or_running_and_not_after(
          self, manager, stores, volume):
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    entered, release = asyncio.Event(), asyncio.Event()
    original = stores.a.delete_key

    async def delete_key(*args, **kwargs):
      entered.set()
      await release.wait()
      return await original(*args, **kwargs)

    stores.a.delete_key = delete_key
    assert manager.deleting_archives() == frozenset()
    manager.request_backup_deletion(backup.id)
    manager.request_backup_discovery()
    assert manager.deleting_archives() == {("sa", backup.s3_path)}
    manager.task_queue.dispatch_tick()
    await asyncio.wait_for(entered.wait(), 5)
    assert manager.deleting_archives() == {("sa", backup.s3_path)}
    release.set()
    await manager.run()
    assert manager.deleting_archives() == frozenset()

  def test_the_lists_say_which_backups_are_being_deleted(self, manager, stores, volume):
    going, staying = row(stores.a, archive_key(volume), volume), row(stores.a, archive_key(volume, 1), volume)
    platform = row(stores.a, f"backups/platform/{named()}_0.2.0_1.db.enc")
    manager.request_backup_deletion(going.id)
    assert {backup["id"]: backup["deleting"] for backup in manager.volume_backup_list(volume.id)} == {
        going.id: True, staying.id: False}
    assert [(backup["id"], backup["deleting"]) for backup in manager.platform_backup_list()] == [(platform.id, False)]
    manager.request_backup_deletion(platform.id)
    assert [backup["deleting"] for backup in manager.platform_backup_list()] == [True]

  def test_a_download_is_refused_while_its_archive_is_being_deleted(self, manager, stores, volume, monkeypatch):
    monkeypatch.setattr("services.manager.backup_catalog.download_link", lambda backup: {"backup": backup.id})
    going, staying = row(stores.a, archive_key(volume), volume), row(stores.a, archive_key(volume, 1), volume)
    manager.request_backup_deletion(going.id)
    with pytest.raises(Conflict, match="^A backup that is being deleted can't be downloaded.$"):
      manager.backup_download_link(going.id)
    assert manager.backup_download_link(staying.id) == {"backup": staying.id}
    with pytest.raises(LookupError):
      manager.backup_download_link("missing")

  async def test_a_deletion_queued_or_ended_sends_again_the_lists_that_show_its_backup(self, manager, stores, application, signals):
    volume, other = (Volume.create(application=application, name=name, path=f"/{name}") for name in ("data", "logs"))
    backup = row(stores.a, archive_key(volume), volume)
    row(stores.b, archive_key(volume), other)
    stores.a.fails = "backups"
    manager.queue_facts = manager.backup_catalog_queue_facts()
    manager.request_backup_deletion(backup.id)
    assert signals == [(UpdateSource.VOLUME_BACKUPS, volume.id)]
    signals.clear()
    await manager.run()
    assert Backup.get_by_id(backup.id).deleted_at is None
    assert signals == [(UpdateSource.VOLUME_BACKUPS, volume.id)]

  def test_a_task_that_changes_no_deletion_sends_nothing(self, manager, stores, signals):
    manager.queue_facts = manager.backup_catalog_queue_facts()
    for fact in manager.queue_facts:
      fact.check()
    signals.clear()
    manager.request_backup_discovery()
    assert signals == []


class TestDiscovery:
  def test_a_catalog_plan_does_not_delete_a_replacement(self, stores, db):
    original = row(stores.a, f"backups/platform/{named()}_0.2.0_1.db.enc")
    plan = reconcile_catalog(stores.a.identity, "base", {}, {}, [
        CatalogRow(original.id, original.s3_path, original.storage_id, "succeeded", False, original.updated_at)], NOW)
    original.delete_instance()
    replacement = row(stores.a, f"backups/platform/{named(1)}_0.2.0_1.db.enc")
    assert replacement.id != original.id

    assert not apply_catalog(plan)

    assert Backup.get_by_id(replacement.id).s3_path == replacement.s3_path

  async def test_a_backup_an_earlier_run_left_unfinished_is_settled_and_one_being_taken_is_left(self, manager, stores, volume):
    earlier = NOW - timedelta(minutes=1)
    uploaded = row(stores.a, archive_key(volume), volume, status="running")
    stores.a.put(uploaded.s3_path, full=True)
    stores.a.put(metadata_key(uploaded.s3_path), full=True,
                 content='{"project": "demo", "application": "web", "volume": "data", "worker": "w1", "automatic": true, "method": "files"}')
    no_meta = row(stores.a, archive_key(volume, 3), volume, status="running")
    stores.a.put(no_meta.s3_path, full=True)
    lost = row(stores.a, archive_key(volume, 1), volume, status="running")
    Backup.update(updated_at=earlier).where(Backup.id.in_([uploaded.id, no_meta.id, lost.id])).execute()
    taking = row(stores.a, archive_key(volume, 2), volume, status="running")
    await manager.discover_backups("sa")
    assert [Backup.get_by_id(backup.id).status for backup in (uploaded, no_meta, lost, taking)] == [
        "succeeded", "corrupted", "interrupted", "running"]

  async def test_a_restart_cannot_confirm_a_backup_until_its_metadata_is_read(self, manager, stores, volume, monkeypatch, notices):
    backup = row(stores.a, archive_key(volume), volume, status="running")
    Backup.update(updated_at=NOW - timedelta(minutes=1)).where(Backup.id == backup.id).execute()
    stores.a.put(backup.s3_path, full=True)
    stores.a.put(metadata_key(backup.s3_path), full=True, content=VOLUME_META)

    async def unavailable(*args, **kwargs):
      raise TimeoutError()

    with monkeypatch.context() as patch:
      patch.setattr(stores.a, "get_object", unavailable)
      with pytest.raises(TaskFailed):
        await manager.discover_backups("sa")
    assert Backup.get_by_id(backup.id).status == "interrupted"
    assert "metadata" in notices()[-1][1]
    await manager.discover_backups("sa")
    assert Backup.get_by_id(backup.id).status == "succeeded"

  async def test_an_archive_left_after_a_failed_upload_is_visible_and_deletable(self, manager, stores, volume):
    backup = row(stores.a, archive_key(volume), volume, status="failed", reason="metadata upload failed")
    stores.a.put(backup.s3_path, full=True)
    await manager.discover_backups("sa")
    assert Backup.get_by_id(backup.id).status == "corrupted"
    manager.request_backup_deletion(backup.id)
    await manager.run()
    assert not stores.a.keys()

  async def test_a_deleted_backups_leftover_object_is_not_catalogued_again(self, manager, stores, volume):
    backup = row(stores.a, archive_key(volume), volume, deleted_at=NOW)
    stores.a.put(backup.s3_path, full=True)
    await manager.discover_backups("sa")
    assert [(entry.id, entry.deleted_at) for entry in Backup.select()] == [(backup.id, NOW)]

  def test_it_holds_its_store_and_nothing_is_queued_without_one(self, manager, stores, db):
    assert manager.request_backup_discovery() is not None
    assert queued(manager) == [(("discover_backups",), ["backup"], {"storage_id": "sa"}, {}, False)]
    stores.configured = None
    assert manager.request_backup_discovery() is None

  def test_a_users_request_without_a_store_is_refused(self, manager, stores, db):
    stores.configured = None
    with pytest.raises(Conflict, match="S3 is not configured."):
      manager.request_backup_discovery(required=True)
    assert queued(manager) == []

  async def test_the_table_comes_to_mirror_the_store(self, manager, stores, volume, signals):
    platform = stores.a.put(f"backups/platform/{named(1)}_0.2.0_1.db.enc")
    stores.a.put(metadata_key(platform), full=True, content="{}")
    archive = stores.a.put(archive_key(volume, 2))
    stores.a.put(metadata_key(archive), full=True, content=VOLUME_META)
    unknown = stores.a.put(volume_archive_key("fedcba9876543210", "0123456789abcdef", named()))
    stores.a.put(metadata_key(unknown), full=True,
                 content='{"project": "old", "application": "api", "volume": "uploads", "worker": "w2", "automatic": true, "method": "files"}')
    kept = row(stores.a, archive_key(volume, 3), volume)
    stores.a.put(kept.s3_path, full=True)
    stores.a.put(metadata_key(kept.s3_path), full=True, content=VOLUME_META)
    row(stores.a, archive_key(volume, 4), volume)
    row(stores.b, archive_key(volume, 5), volume)
    signals.clear()
    await manager.discover_backups("sa")
    assert catalog() == sorted([("sa", platform, "platform", None), ("sa", archive, "application", "data"),
                                ("sa", unknown, "application", "uploads"), ("sa", kept.s3_path, "application", "data")])
    added = Backup.get(Backup.s3_path == archive)
    assert (added.source_project_name, added.source_application_name, added.source_volume_id, added.created_at) == (
        "demo", "web", volume.id, NOW - timedelta(days=2))
    added_unknown = Backup.get(Backup.s3_path == unknown)
    assert (added_unknown.source_project_name, added_unknown.source_application_name, added_unknown.worker_hostname,
            added_unknown.status) == ("old", "api", "w2", "succeeded")
    assert signals.count((UpdateSource.BACKUPS, None)) == 1
    assert (UpdateSource.UNKNOWN_BACKUPS, None) in signals
    signals.clear()
    await manager.discover_backups("sa")
    assert signals == []

  async def test_discovery_preserves_a_backup_whose_deletion_is_queued(self, manager, stores, volume):
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    manager.request_backup_deletion(backup.id)
    await manager.discover_backups("sa")
    assert Backup.get_by_id(backup.id).s3_path == backup.s3_path

  async def test_discovery_after_queue_loss_keeps_the_same_backup_reference(self, manager, stores, volume):
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    manager.request_backup_deletion(backup.id)
    restarted = Manager()
    try:
      await restarted.discover_backups("sa")
      assert [(entry.id, entry.s3_path) for entry in Backup.select()] == [(backup.id, backup.s3_path)]
    finally:
      restarted.pool.shutdown(wait=False, cancel_futures=True)

  async def test_a_deletion_in_another_store_leaves_this_stores_archive_of_that_path_listed(self, manager, stores, volume):
    key = stores.a.put(archive_key(volume))
    manager.request_backup_deletion(row(stores.b, archive_key(volume), volume).id)
    await manager.discover_backups("sa")
    assert catalog() == [("sa", key, "application", None)]

  async def test_nothing_is_done_once_the_store_changed(self, manager, stores, volume):
    stores.a.put(archive_key(volume))
    stores.b.put(archive_key(volume, 1))
    stores.configured = stores.b
    await manager.discover_backups("sa")
    assert catalog() == []

  async def test_a_request_while_one_runs_gets_one_after_it(self, manager, stores, volume):
    release = asyncio.Event()
    original = stores.a.list_objects

    async def list_objects(prefix):
      await release.wait()
      return await original(prefix)

    stores.a.list_objects = list_objects
    manager.request_backup_discovery()
    manager.task_queue.dispatch_tick()
    manager.request_backup_discovery()
    assert [len(manager.task_queue.snapshot()[state]) for state in ("running", "queued")] == [1, 1]
    release.set()
    await manager.run()

  async def test_a_listing_that_fails_leaves_the_table_as_it_is(self, manager, stores, volume):
    row(stores.a, archive_key(volume), volume)
    stores.a.fails = "backups/applications"
    with pytest.raises(TaskFailed):
      await manager.discover_backups("sa")
    assert len(catalog()) == 1


class TestVolumeDeletion:
  @pytest.fixture
  def logs(self, application):
    return Volume.create(application=application, name="logs", path="/logs")

  def test_a_deleted_volumes_archives_are_queued_for_deletion_only_when_asked(self, manager, stores, volume, signals):
    kept = row(stores.a, archive_key(volume), volume, status="succeeded")
    row(stores.a, archive_key(volume, 1), volume, status="failed")
    signals.clear()
    manager.request_volume_deletion(volume.id)
    assert not Volume.select().exists() and queued(manager) == []
    assert [entry.id for entry in Backup.select()] == [kept.id]
    assert [item["id"] for item in manager.unknown_volume_backup_list()] == [kept.id]
    assert (UpdateSource.UNKNOWN_BACKUPS, None) in signals

  def test_a_deleted_volumes_archives_are_queued_for_deletion_holding_the_store(self, manager, stores, volume):
    manager.request_volume_deletion(volume.id, delete_backups=True)
    assert not Volume.select().exists()
    assert queued(manager) == [(("delete_volume_archives", "sa", volume.id), ["backup"],
                                {"volume_id": volume.id, "storage_id": "sa"}, {"Volume": "data"}, False)]

  def test_without_a_store_the_volume_is_deleted_and_nothing_is_queued(self, manager, stores, volume):
    stores.configured = None
    manager.request_volume_deletion(volume.id)
    assert not Volume.select().exists() and queued(manager) == []

  def test_a_refused_deletion_queues_nothing(self, manager, stores, volume):
    row(stores.a, archive_key(volume), volume, status="running")
    with pytest.raises(Conflict):
      manager.request_volume_deletion(volume.id)
    assert Volume.select().exists() and queued(manager) == []

  def test_a_deleted_application_keeps_backups_by_default_and_deletes_when_asked(self, manager, stores, volume, logs):
    kept = row(stores.a, archive_key(volume), volume, status="succeeded")
    row(stores.a, archive_key(logs), logs, status="failed")
    manager.request_application_deletion(volume.application_id)
    assert queued(manager) == []
    assert [item["id"] for item in manager.unknown_volume_backup_list()] == [kept.id]

  async def test_a_deleted_volumes_backups_show_as_being_deleted_until_their_archives_are_gone(
          self, manager, stores, volume, logs, signals):
    backup, kept = row(stores.a, archive_key(volume), volume), row(stores.a, archive_key(logs), logs)
    elsewhere = row(stores.b, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    manager.request_volume_deletion(volume.id, delete_backups=True)
    assert manager.deleting_archives() == {("sa", backup.s3_path)}
    assert [(item["id"], item["deleting"]) for item in manager.unknown_volume_backup_list()] == [(backup.id, True)]
    assert [item["deleting"] for item in manager.volume_backup_list(logs.id)] == [False]
    with pytest.raises(Conflict, match="being deleted"):
      manager.backup_download_link(backup.id)
    await manager.run()
    assert manager.deleting_archives() == frozenset() and manager.unknown_volume_backup_list() == []
    assert Backup.get_by_id(kept.id).deleted_at is None and Backup.get_by_id(elsewhere.id).deleted_at is None

  def test_a_deleted_application_queues_the_deletion_of_each_of_its_volumes_archives(self, manager, stores, volume, logs):
    manager.request_application_deletion(volume.application_id, delete_backups=True)
    assert sorted(key for key, *_ in queued(manager)) == sorted(
        ("delete_volume_archives", "sa", each.id) for each in (volume, logs))

  def test_a_refused_application_deletion_queues_nothing(self, manager, stores, volume, worker):
    from services.db.models import Container
    Container.create(application=volume.application_id, worker=worker)
    with pytest.raises(Conflict):
      manager.request_application_deletion(volume.application_id)
    assert Volume.select().exists() and queued(manager) == []

  async def test_exactly_its_archives_in_that_store_go_and_its_rows_there_are_marked_deleted(self, manager, stores, volume, logs):
    own = [row(stores.a, archive_key(volume, days), volume) for days in (0, 1)]
    for backup in own:
      stores.a.put(backup.s3_path, full=True)
    failed = row(stores.a, archive_key(volume, 2), volume, status="failed")
    other = row(stores.a, archive_key(logs), logs)
    stores.a.put(other.s3_path, full=True)
    elsewhere = row(stores.b, archive_key(volume), volume)
    stores.b.put(elsewhere.s3_path, full=True)
    await manager.delete_volume_archives(volume.id, "sa")
    assert stores.a.keys() == {other.s3_path} and stores.b.keys() == {elsewhere.s3_path}
    assert [Backup.get_by_id(backup.id).deleted_at for backup in (*own, failed, other, elsewhere)] == [NOW, NOW, NOW, None, None]

  async def test_a_failed_deletion_says_so_and_leaves_the_rows(self, manager, stores, volume, notices):
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    stores.a.fails = "backups"
    with pytest.raises(TaskFailed):
      await manager.delete_volume_archives(volume.id, "sa")
    assert notices() == [("error", "The backups of a deleted volume could not be removed from S3: AccessDenied", f"{MANAGER}/backups")]
    assert Backup.get_by_id(backup.id).deleted_at is None

  async def test_once_the_store_changed_it_touches_neither_store(self, manager, stores, volume):
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    stores.configured = stores.b
    await manager.delete_volume_archives(volume.id, "sa")
    assert stores.a.keys() == {backup.s3_path} and Backup.get_by_id(backup.id).deleted_at is None


class TestInterruptedDeletion:
  """A deletion of archives that a restart cut off, on a queue that stores its tasks."""

  @staticmethod
  def restart(manager, save=save_tasks):
    manager.task_queue = TaskQueue(SCOPES, names=TASK_NAMES, executors={"main": manager.pool}, save=save,
                                   interrupt=interrupt_tasks, notify=manager._queue_changed)

  @pytest.fixture
  def archive(self, manager, stores, volume):
    self.restart(manager)
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    return backup

  @pytest.mark.parametrize("of", ["backup", "volume"])
  async def test_it_is_done_by_a_new_task_after_the_restart_without_a_notice(self, manager, stores, volume, archive, notices, of):
    if of == "backup":
      manager.request_backup_deletion(archive.id)
    else:
      manager.request_volume_deletion(volume.id, delete_backups=True)
    [before] = queued(manager)
    [first] = Task.select()
    self.restart(manager)
    manager.interrupt_lost_tasks()
    assert queued(manager) == [before]
    await manager.run()
    assert stores.a.keys() == set() and Backup.get_by_id(archive.id).deleted_at is not None
    assert Task.get_by_id(first.task_id).status == "interrupted"
    assert [task.status for task in Task.select().where(Task.task_id != first.task_id)] == ["completed"]
    manager.interrupt_lost_tasks()
    assert queued(manager) == [] and notices() == []

  async def test_one_that_had_finished_is_done_twice_without_harm(self, manager, stores, archive, notices):
    manager.request_backup_deletion(archive.id)
    [first] = Task.select()
    await manager.run()
    Task.update(status="running", finished_at=None).where(Task.task_id == first.task_id).execute()
    self.restart(manager)
    manager.interrupt_lost_tasks()
    await manager.run()
    assert sorted(task.status for task in Task.select()) == ["completed", "interrupted"]
    assert Backup.get_by_id(archive.id).deleted_at is not None and notices() == []

  def test_one_that_can_not_be_asked_for_again_is_told(self, manager, archive, notices):
    def full(changes):
      raise RuntimeError("the disk is full")

    manager.request_backup_deletion(archive.id)
    self.restart(manager, save=full)
    manager.interrupt_lost_tasks()
    assert queued(manager) == []
    [(level, content, _)] = notices()
    assert level == "warning" and "Deletion of a backup (data)" in content

  def test_the_clearing_of_the_store_is_only_told(self, manager, stores, archive, notices):
    """Asked again it would delete the backups taken since."""
    target = stores.a.target
    manager.request_store_clear(target.endpoint, target.bucket, target.path)
    self.restart(manager)
    manager.interrupt_lost_tasks()
    assert queued(manager) == []
    assert "Deletion of all S3 backups" in notices()[0][1]


class TestClear:
  @pytest.mark.parametrize("change", [{"endpoint": "https://other.example.test"}, {"bucket": "sb"}, {"path": "other"}])
  def test_a_different_confirmed_store_queues_nothing(self, manager, stores, db, change):
    with pytest.raises(Conflict, match="store has changed"):
      manager.request_store_clear(**(vars(stores.a.target) | change))
    assert queued(manager) == []

  def test_it_is_queued_holding_the_store_and_refused_without_one(self, manager, stores, db):
    manager.request_store_clear("https://store.example.test", "sa", "/base/")
    assert queued(manager) == [(("clear_store", "sa"), ["backup"], {"storage_id": "sa"}, {}, False)]
    for task in list(manager.task_queue.snapshot()["queued"]):
      manager.task_queue.cancel_task(task["task_id"])
    stores.configured = None
    with pytest.raises(Conflict, match="S3 is not configured"):
      manager.request_store_clear("https://store.example.test", "sa", "/base/")
    assert queued(manager) == []

  @pytest.mark.parametrize("base", ["base", ""])
  async def test_only_the_backups_folder_goes_with_every_row_of_that_store(self, manager, stores, volume, notices, base):
    stores.a.target.path = base
    platform = f"backups/platform/{named()}_0.2.0_1.db.enc"
    stores.a.put(platform)
    archive = stores.a.put(archive_key(volume))
    kept = {stores.a.put("backups-old/x.enc"), stores.a.put("backups.txt"), stores.a.put(".sage-check"),
            stores.a.put("other/backups/x", full=True)}
    rows = [row(stores.a, archive_key(volume), volume), row(stores.a, archive_key(volume, 1), volume, status="failed"),
            row(stores.a, archive_key(volume, 2), volume, deleted_at=NOW), row(stores.a, platform)]
    elsewhere = row(stores.b, archive_key(volume), volume)
    assert archive in stores.a.keys() and len(rows) == 4
    await manager.clear_store("sa")
    assert stores.a.keys() == kept
    assert [backup.id for backup in Backup.select()] == [elsewhere.id]
    assert notices() == [("success", "S3 backups cleared.", f"{MANAGER}/backups")]

  async def test_a_failure_says_so_keeps_the_rows_and_asks_for_discovery(self, manager, stores, volume, notices):
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    stores.a.fails = "backups"
    with pytest.raises(TaskFailed):
      await manager.clear_store("sa")
    assert notices() == [("error", "The backups could not all be removed from S3: AccessDenied", f"{MANAGER}/backups")]
    assert Backup.get_by_id(backup.id).s3_path == backup.s3_path
    assert [key for key, *_ in queued(manager)] == [("discover_backups",)]

  async def test_once_the_store_changed_it_touches_neither_store(self, manager, stores, volume, notices):
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    stores.configured = stores.b
    await manager.clear_store("sa")
    assert stores.a.keys() == {backup.s3_path} and Backup.select().count() == 1 and notices() == []

  async def test_it_starts_only_after_a_backup_writing_to_the_store_ends(self, manager, stores, notices):
    archive = stores.a.put(f"backups/platform/{named()}_0.2.0_1.db.enc")
    release = asyncio.Event()
    manager.add_task(task=release.wait, key=("backup_platform",), scopes={archive_write_scope("platform")},
                     executor="main", params={})
    manager.task_queue.dispatch_tick()
    manager.request_store_clear("https://store.example.test", "sa", "/base/")
    for _ in range(3):
      manager.task_queue.dispatch_tick()
      await asyncio.sleep(0)
    assert [tuple(task["key"]) for task in manager.task_queue.snapshot()["running"]] == [("backup_platform",)]
    assert [tuple(task["key"]) for task in manager.task_queue.snapshot()["queued"]] == [("clear_store", "sa")]
    assert stores.a.keys() == {archive} and notices() == []
    release.set()
    await manager.run()
    assert stores.a.keys() == set() and notices() == [("success", "S3 backups cleared.", f"{MANAGER}/backups")]

  async def test_a_running_clear_holds_back_work_on_a_newly_selected_store(self, manager, stores, notices):
    entered, release = asyncio.Event(), asyncio.Event()
    original = stores.a.delete_key

    async def gated_delete(*args, **kwargs):
      entered.set()
      await release.wait()
      return await original(*args, **kwargs)

    stores.a.delete_key = gated_delete
    manager.request_store_clear("https://store.example.test", "sa", "/base/")
    manager.task_queue.dispatch_tick()
    await entered.wait()
    stores.configured = stores.b
    manager.request_backup_discovery()
    for _ in range(3):
      manager.task_queue.dispatch_tick()
      await asyncio.sleep(0)
    assert [tuple(task["key"]) for task in manager.task_queue.snapshot()["running"]] == [("clear_store", "sa")]
    assert [tuple(task["key"]) for task in manager.task_queue.snapshot()["queued"]] == [("discover_backups",)]
    release.set()
    await manager.run()


@pytest.fixture
def none_always_kept(monkeypatch):
  monkeypatch.setattr(config, "BACKUPS_ALWAYS_KEPT", 0)


class TestAlwaysKept:
  async def test_the_newest_of_the_platform_and_of_each_volume_from_each_container_stay_with_their_notes(self, manager, stores, volume):
    old, kept, gone = config.BACKUP_RETENTION_DAYS + 1, set(), set()
    for place in ("backups/platform", f"{APPLICATIONS_PREFIX}/{volume.id}/{'c' * 16}", f"{APPLICATIONS_PREFIX}/{volume.id}/{'d' * 16}",
                  f"{APPLICATIONS_PREFIX}/{'e' * 16}/{'c' * 16}"):
      for age in range(5):
        ending = "_0.2.0_1_auto.db.enc" if place == "backups/platform" else ".tar.gz.enc"
        key = stores.a.put(f"{place}/{named(old + age)}{ending}")
        sidecar = stores.a.put(metadata_key(key), full=True, content="{}" if place == "backups/platform" else VOLUME_META)
        (kept if age < 3 else gone).update({key, sidecar})
    await manager.prune_backups("sa")
    assert stores.a.keys() == kept and gone

  async def test_names_with_an_impossible_date_take_no_ones_place_and_hide_none(self, manager, stores, volume):
    odd = {stores.a.put(f"{key.rsplit('/', 1)[0]}/2025990{index}_000000_{'4' * 16}{ending}") for index in range(1, 4) for key, ending in (
        ("backups/platform/x", "_0.2.0_1.db.enc"), (archive_key(volume), ".tar.gz.enc"))}
    plat = stores.a.put(f"backups/platform/{named(config.BACKUP_RETENTION_DAYS + 1)}_0.2.0_1.db.enc")
    plat_meta = stores.a.put(metadata_key(plat), full=True, content="{}")
    vol = stores.a.put(archive_key(volume, config.BACKUP_RETENTION_DAYS + 1))
    vol_meta = stores.a.put(
        metadata_key(vol),
        full=True,
        content='{"project": "demo", "application": "web", "volume": "data", "worker": "w1", "automatic": true, "method": "files"}')
    kept = {plat, vol}
    await manager.discover_backups("sa")
    assert {entry[1] for entry in catalog()} == kept
    await manager.prune_backups("sa")
    assert stores.a.keys() == kept | {plat_meta, vol_meta} | odd

  async def test_corrupted_archives_are_not_protected_by_always_kept(self, manager, stores, volume):
    old = config.BACKUP_RETENTION_DAYS + 1
    no_meta = stores.a.put(f"backups/platform/{named(old)}_0.2.0_1.db.enc")
    bad_json = stores.a.put(f"backups/platform/{named(old + 1)}_0.2.0_1.db.enc")
    stores.a.put(metadata_key(bad_json), full=True, content="not-json")
    await manager.discover_backups("sa")
    assert {b.s3_path: b.status for b in Backup.select()} == {no_meta: "corrupted", bad_json: "corrupted"}
    await manager.prune_backups("sa")
    assert stores.a.keys() == set() and Backup.select().count() == 0

  async def test_retention_checks_the_store_even_without_discovery_and_spares_unverified_backups(
          self, manager, stores, volume, monkeypatch):
    for age in range(1, 5):
      key = stores.a.put(archive_key(volume, config.BACKUP_RETENTION_DAYS + age))
      stores.a.put(metadata_key(key), full=True, content=VOLUME_META if age == 4 else "bad")
    before = stores.a.keys()

    async def unavailable(*args, **kwargs):
      raise TimeoutError()

    with monkeypatch.context() as patch:
      patch.setattr(stores.a, "get_object", unavailable)
      with pytest.raises(TaskFailed):
        await manager.prune_backups("sa")
    assert stores.a.keys() == before
    await manager.prune_backups("sa")
    assert stores.a.keys() == {key, metadata_key(key)}

  async def test_recent_ones_leave_none_of_the_old(self, manager, stores, volume):
    recent = set()
    for age in (1, 2, 3, config.BACKUP_RETENTION_DAYS + 1):
      key = stores.a.put(archive_key(volume, age))
      sidecar = stores.a.put(metadata_key(key), full=True, content=VOLUME_META)
      if age <= 3:
        recent.update((key, sidecar))
    await manager.prune_backups("sa")
    assert stores.a.keys() == recent


@pytest.mark.usefixtures("none_always_kept")
class TestRetention:
  def test_it_is_visible_holds_its_store_and_is_not_queued_without_one(self, manager, stores, db):
    manager.request_backup_retention()
    assert queued(manager) == [(("prune_backups",), ["backup"], {"storage_id": "sa"}, {}, False)]
    stores.configured = None
    for task in list(manager.task_queue.snapshot()["queued"]):
      manager.task_queue.cancel_task(task["task_id"])
    manager.request_backup_retention()
    assert queued(manager) == []

  async def test_one_asked_for_while_one_runs_is_that_one(self, manager, stores, db):
    manager.request_backup_retention()
    manager.task_queue.dispatch_tick()
    manager.request_backup_retention()
    assert queued(manager) == []
    await manager.run()

  async def test_backups_past_the_retention_period_go_with_their_rows(self, manager, stores, volume):
    old = [row(stores.a, archive_key(volume, config.BACKUP_RETENTION_DAYS + 1), volume),
           row(stores.a, f"backups/platform/{named(config.BACKUP_RETENTION_DAYS + 2)}_0.2.0_1.db.enc")]
    recent = row(stores.a, archive_key(volume, config.BACKUP_RETENTION_DAYS - 1), volume)
    elsewhere = row(stores.b, archive_key(volume, config.BACKUP_RETENTION_DAYS + 1), volume)
    for backup in (*old, recent):
      stores.a.put(backup.s3_path, full=True)
    stores.b.put(elsewhere.s3_path, full=True)
    await manager.prune_backups("sa")
    assert stores.a.keys() == {recent.s3_path} and stores.b.keys() == {elsewhere.s3_path}
    assert catalog() == sorted([("sa", recent.s3_path, "application", "data"), ("sb", elsewhere.s3_path, "application", "data")])

  async def test_backups_outlast_the_retention_of_sages_own_data(self, manager, stores, volume):
    kept = {stores.a.put(key) for key in (archive_key(volume, config.RETENTION_DAYS + 1),
                                          f"backups/platform/{named(config.RETENTION_DAYS + 1)}_0.2.0_1.db.enc")}
    failed = row(stores.a, archive_key(volume), volume, status="failed", created_at=NOW - timedelta(days=config.RETENTION_DAYS + 1))
    await manager.prune_backups("sa")
    assert stores.a.keys() == kept
    assert Backup.get_or_none(Backup.id == failed.id) is not None

  async def test_discovery_retention_and_volume_cleanup_leave_copies_outside_archive_folders_alone(self, manager, stores, volume):
    old_platform = f"backups/platform/{named(config.BACKUP_RETENTION_DAYS + 2)}_0.2.0_1.db.enc"
    old_volume = archive_key(volume, config.BACKUP_RETENTION_DAYS + 2)
    copies = [
        old_platform.replace("/platform/", "/platform-copy/"),
        old_platform.replace("/platform/", "/platform/copy/"),
        old_volume.replace("/applications/", "/applications-copy/"),
        old_volume.replace("/applications/", "/applications/copy/"),
        old_volume.replace(f"/{volume.id}/", f"/{volume.id}-copy/"),
        old_volume.replace(f"/{volume.id}/", f"/{volume.id}/copy/"),
    ]
    kept = set()
    for copy in copies:
      kept.add(stores.a.put(copy))
      kept.add(stores.a.put(metadata_key(copy), content='{"note": "keep"}'))
    valid_platform = stores.a.put(old_platform)
    valid_volume = stores.a.put(old_volume)

    await manager.discover_backups("sa")
    assert catalog() == sorted([("sa", valid_platform, "platform", None), ("sa", valid_volume, "application", None)])

    await manager.prune_backups("sa")
    assert stores.a.keys() == kept
    assert catalog() == []

    fresh_volume = stores.a.put(archive_key(volume))
    stores.a.put(metadata_key(fresh_volume), full=True, content='{"note": "bye"}')
    await manager.delete_volume_archives(volume.id, "sa")
    assert stores.a.keys() == kept

  async def test_rows_of_that_age_holding_no_backup_go_and_the_others_stay(self, manager, stores, volume):
    old, recent = NOW - timedelta(days=config.BACKUP_RETENTION_DAYS + 1), NOW - timedelta(days=config.BACKUP_RETENTION_DAYS - 1)
    gone = [row(stores.a, archive_key(volume), volume, status="failed", created_at=old),
            row(stores.a, archive_key(volume), volume, created_at=old, deleted_at=old)]
    kept = [row(stores.a, archive_key(volume), volume, status="failed", created_at=recent),
            row(stores.a, archive_key(volume), volume, created_at=recent, deleted_at=recent),
            row(stores.a, archive_key(volume), volume, created_at=old),
            row(stores.b, archive_key(volume), volume, status="failed", created_at=old)]
    stores.a.put(archive_key(volume))
    await manager.prune_backups("sa")
    assert sorted(Backup.select(Backup.id).scalars()) == sorted(backup.id for backup in kept)
    assert not any(backup.id in Backup.select(Backup.id).scalars() for backup in gone)

  @pytest.mark.parametrize("failing", ["backups/platform", "backups/applications"])
  async def test_a_prefix_that_fails_still_lets_the_other_go_and_fails_the_task(self, manager, stores, volume, failing, notices):
    platform = row(stores.a, f"backups/platform/{named(config.BACKUP_RETENTION_DAYS + 1)}_0.2.0_1.db.enc")
    archive = row(stores.a, archive_key(volume, config.BACKUP_RETENTION_DAYS + 1), volume)
    for backup in (platform, archive):
      stores.a.put(backup.s3_path, full=True)
    stores.a.fails = failing
    with pytest.raises(TaskFailed):
      await manager.prune_backups("sa")
    assert notices() == [("error", f"Old backups could not all be removed from S3: {failing}: AccessDenied",
                          f"{MANAGER}/backups")]
    assert catalog() == [next(entry for entry in [("sa", platform.s3_path, "platform", None), ("sa", archive.s3_path, "application", "data")]
                              if failing.split("/")[1] in entry[1])]

  async def test_the_rows_of_what_a_failed_folder_deleted_before_its_failure_go_too(self, manager, stores, volume, notices):
    from services.s3 import DeletionFailed
    gone, left = (row(stores.a, archive_key(volume, config.BACKUP_RETENTION_DAYS + days), volume) for days in (1, 2))
    for backup in (gone, left):
      stores.a.put(backup.s3_path, full=True)

    async def delete_key(s3_path, filter=None, raw_path=False):
      if s3_path != APPLICATIONS_PREFIX:
        return []
      (stores.a.root / gone.s3_path).unlink()
      raise DeletionFailed(f"Failed to delete {left.s3_path}: AccessDenied", [gone.s3_path])
    stores.a.delete_key = delete_key
    with pytest.raises(TaskFailed):
      await manager.prune_backups("sa")
    assert catalog() == [("sa", left.s3_path, "application", "data")]

  async def test_a_platform_backup_sage_took_by_itself_goes_sooner(self, manager, stores, volume):
    days = config.AUTOMATIC_PLATFORM_BACKUP_RETENTION_DAYS
    old, kept, own = (stores.a.put(f"backups/platform/{named(age)}_0.2.0_1{ending}") for age, ending in (
        (days + 1, "_auto.db.enc"), (days - 1, "_auto.db.enc"), (days + 1, ".db.enc")))
    await manager.prune_backups("sa")
    assert stores.a.keys() == {kept, own} and old not in stores.a.keys()

  async def test_a_sage_with_nothing_configured_deletes_none(self, manager, stores, db):
    old = {stores.a.put(f"backups/platform/{named(config.BACKUP_RETENTION_DAYS + 1)}_0.2.0_1{ending}") for ending in ("_auto.db.enc", ".db.enc")}
    await manager.prune_backups("sa")
    assert stores.a.keys() == old

  async def test_nothing_is_done_once_the_store_changed(self, manager, stores, volume):
    old = row(stores.a, archive_key(volume, config.BACKUP_RETENTION_DAYS + 1), volume)
    stores.a.put(old.s3_path, full=True)
    stores.b.put(old.s3_path, full=True)
    stores.configured = stores.b
    await manager.prune_backups("sa")
    assert stores.a.keys() == {old.s3_path} and stores.b.keys() == {old.s3_path}


class TestScopes:
  async def test_a_discovery_running_holds_back_deletions_and_retention(self, manager, stores, volume):
    release = asyncio.Event()

    async def held():
      await release.wait()

    manager.add_task(task=held, key=("discover_backups",), scopes={store_scope()}, executor="main")
    manager.task_queue.dispatch_tick()
    here = row(stores.a, archive_key(volume), volume)
    there = row(stores.b, archive_key(volume, 1), volume)
    manager.request_backup_deletion(here.id)
    manager.request_backup_deletion(there.id)
    manager.request_backup_retention()
    manager.task_queue.dispatch_tick()
    assert sorted(task["key"][0] for task in manager.task_queue.snapshot()["queued"]) == [
        "delete_archive", "delete_archive", "prune_backups"]
    release.set()
    await manager.run()

  async def test_switching_stores_serializes_discovery_behind_an_in_flight_write(self, manager, stores, volume):
    entered, release = asyncio.Event(), asyncio.Event()

    async def write():
      entered.set()
      await release.wait()

    manager.add_task(task=write, key=("backup_platform",), scopes={archive_write_scope("platform")}, executor="main")
    manager.task_queue.dispatch_tick()
    await asyncio.wait_for(entered.wait(), 5)
    stores.configured = stores.b
    archive = stores.b.put(archive_key(volume))
    manager.request_backup_discovery()
    for _ in range(3):
      manager.task_queue.dispatch_tick()
      await asyncio.sleep(0)
    assert [tuple(task["key"]) for task in manager.task_queue.snapshot()["running"]] == [("backup_platform",)]
    assert [tuple(task["key"]) for task in manager.task_queue.snapshot()["queued"]] == [("discover_backups",)]
    assert catalog() == []
    release.set()
    await manager.run()
    assert catalog() == [("sb", archive, "application", None)]

  async def test_archive_operations_across_aliased_stores_serialize_on_shared_path(self, manager, stores, volume):
    key = archive_key(volume)
    backup_a = row(stores.a, key, volume)
    backup_b = row(stores.b, key, volume)
    stores.a.put(backup_a.s3_path, full=True)
    stores.b.put(backup_b.s3_path, full=True)
    stores.b.put(metadata_key(backup_b.s3_path), full=True, content=VOLUME_META)
    entered, release = asyncio.Event(), asyncio.Event()
    original_delete = stores.a.delete_key

    async def gated_delete(*args, **kwargs):
      entered.set()
      await release.wait()
      return await original_delete(*args, **kwargs)

    stores.a.delete_key = gated_delete
    manager.request_backup_deletion(backup_a.id)
    manager.task_queue.dispatch_tick()
    await asyncio.wait_for(entered.wait(), 5)
    stores.configured = stores.b
    manager.request_backup_note(backup_b.id, "Aliased note")
    for _ in range(3):
      manager.task_queue.dispatch_tick()
      await asyncio.sleep(0)
    expected_scope = [archive_scope(backup_a.s3_path)]
    assert [(task["name"], task["scopes"]) for task in manager.task_queue.snapshot()["running"]] == [
        ("delete_archive", expected_scope)]
    assert [(task["name"], task["scopes"]) for task in manager.task_queue.snapshot()["queued"]] == [
        ("update_backup_note", expected_scope)]
    release.set()
    await manager.run()
    assert Backup.get_by_id(backup_a.id).deleted_at is not None
    assert Backup.get_by_id(backup_b.id).note == "Aliased note"

  async def test_sibling_archive_writes_run_concurrently(self, manager):
    release = asyncio.Event()
    entered = {part: asyncio.Event() for part in ("c1", "c2", "platform")}

    async def write(part: str):
      entered[part].set()
      await release.wait()

    for name, part in (("backup", "c1"), ("backup", "c2"), ("backup_platform", "platform")):
      manager.add_task(task=write, name=name, key=(name, part), scopes={archive_write_scope(part)},
                       executor="main", params={"part": part})
    manager.task_queue.dispatch_tick()
    try:
      await asyncio.wait_for(asyncio.gather(*(event.wait() for event in entered.values())), 5)
      assert sorted(tuple(task["key"]) for task in manager.task_queue.snapshot()["running"]) == [
          ("backup", "c1"), ("backup", "c2"), ("backup_platform", "platform")]
      assert manager.task_queue.snapshot()["queued"] == []
    finally:
      release.set()
      await manager.run()


class TestMetadataAndNotes:
  async def test_delete_archive_removes_both_archive_and_sidecar(self, db, manager, stores):
    key = f"backups/platform/{named()}_0.2.0_1.db.enc"
    backup = row(stores.a, key)
    stores.a.put(backup.s3_path, full=True)
    stores.a.put(metadata_key(backup.s3_path), full=True, content='{"note": "Keep"}')
    other = stores.a.put(f"backups/platform/{named(1)}_0.2.0_1.db.enc")
    await manager.delete_archive(backup.s3_path, "sa")
    assert stores.a.keys() == {other}
    assert Backup.get_by_id(backup.id).deleted_at is not None

  async def test_prune_backups_removes_expired_sidecars_including_orphans_and_keeps_fresh(self, manager, stores, volume, none_always_kept):
    expired_plat = stores.a.put(f"backups/platform/{named(config.BACKUP_RETENTION_DAYS + 1)}_0.2.0_1.db.enc")
    stores.a.put(metadata_key(expired_plat), full=True, content='{"note": "Old"}')
    orphan_meta = stores.a.put(metadata_key(f"base/backups/platform/{named(config.BACKUP_RETENTION_DAYS + 2)}_0.2.0_1.db.enc"),
                               full=True, content='{"note": "Orphan"}')
    fresh_vol = stores.a.put(archive_key(volume, 1))
    fresh_meta = stores.a.put(metadata_key(fresh_vol), full=True, content='{"note": "Fresh"}')
    await manager.prune_backups("sa")
    assert stores.a.keys() == {fresh_vol, fresh_meta}
    assert orphan_meta not in stores.a.keys()

  async def test_discover_reads_updates_marks_corrupted_and_heals_sidecars(self, manager, stores, volume):
    plat = stores.a.put(f"backups/platform/{named()}_0.2.0_1.db.enc")
    stores.a.put(metadata_key(plat), full=True, content='{"note": "Platform note"}')
    vol = stores.a.put(archive_key(volume))
    stores.a.put(
        metadata_key(vol),
        full=True,
        content='{"project": "demo", "application": "web", "volume": "data", "worker": "w1", "automatic": true, "method": "files", "note": "Volume note", "future": 1}')
    corrupt = stores.a.put(f"backups/platform/{named(1)}_0.2.0_1.db.enc")
    stores.a.put(metadata_key(corrupt), full=True, content="not-json")
    unknown = stores.a.put(f"backups/applications/ffffffffffffffff/1111111111111111/{named()}.tar.gz.enc")
    stores.a.put(
        metadata_key(unknown),
        full=True,
        content='{"project": "gone", "application": "app", "volume": "v", "worker": "w9", "automatic": true, "method": "files", "note": "Kept"}')

    await manager.discover_backups("sa")
    assert {b.s3_path: (b.status, b.note) for b in Backup.select()} == {
        plat: ("succeeded", "Platform note"), vol: ("succeeded", "Volume note"),
        corrupt: ("corrupted", None), unknown: ("succeeded", "Kept")}

    # Deleting a sidecar marks the backup corrupted; fixing a corrupted sidecar heals it; a transient read failure preserves it.
    await stores.a.delete_object(metadata_key(plat), raw_path=True)
    stores.a.put(metadata_key(corrupt), full=True, content='{"note": "Recovered"}')
    original_get = stores.a.get_object

    async def flaky_get(path, raw_path=False):
      if path == metadata_key(vol):
        raise Exception("SlowDown")
      return await original_get(path, raw_path=raw_path)

    stores.a.get_object = flaky_get
    with pytest.raises(TaskFailed):
      await manager.discover_backups("sa")
    assert {b.s3_path: (b.status, b.note) for b in Backup.select()} == {
        plat: ("corrupted", None), vol: ("succeeded", "Volume note"),
        corrupt: ("succeeded", "Recovered"), unknown: ("succeeded", "Kept")}

    # Deleting a corrupted backup deletes its archive from S3.
    corrupted_row = Backup.get(Backup.s3_path == plat)
    assert manager.request_backup_deletion(corrupted_row.id) is not None
    await manager.run()
    assert plat not in stores.a.keys()

  async def test_request_and_update_backup_note_writes_clears_and_replaces(self, db, manager, stores, volume, monkeypatch):
    monkeypatch.setattr(manager.task_queue, "_save", save_tasks)
    key = f"backups/platform/{named()}_0.2.0_1.db.enc"
    backup = row(stores.a, key)
    stores.a.put(backup.s3_path, full=True)
    stores.a.put(metadata_key(backup.s3_path), full=True, content="{}")
    manager.request_backup_note(backup.id, "  First note  ")
    manager.request_backup_note(backup.id, "Latest note")
    queued = manager.task_queue.snapshot()["queued"]
    assert len(queued) == 1 and "note" not in queued[0]["params"]
    assert manager.platform_backup_list()[0]["saving_note"] is True
    await manager.run()
    assert Backup.get_by_id(backup.id).note == "Latest note"
    assert await stores.a.get_object(metadata_key(backup.s3_path), raw_path=True) == b'{"note": "Latest note"}'
    assert manager.platform_backup_list()[0]["saving_note"] is False

    manager.request_backup_note(backup.id, "   ")
    queued = manager.task_queue.snapshot()["queued"]
    assert len(queued) == 1 and "note" not in queued[0]["params"]
    await manager.run()
    assert Backup.get_by_id(backup.id).note is None
    assert await stores.a.get_object(metadata_key(backup.s3_path), raw_path=True) == b"{}"

    # Clearing a volume backup's note preserves its origin fields in `.meta.json`.
    vol_backup = Backup.create(
        s3_path=stores.a.put(archive_key(volume)), storage_id="sa", type="application",
        source_project_name="demo", source_application_name="web", source_volume_id=volume.id,
        source_volume_name="data", container_id="0123456789abcdef", worker_hostname="w1", status="succeeded", note="Old")
    stores.a.put(metadata_key(vol_backup.s3_path), full=True, content=VOLUME_META[:-1] + ', "note": "Old", "extra": 42}')
    manager.request_backup_note(vol_backup.id, None)
    await manager.run()
    assert await stores.a.get_object(metadata_key(vol_backup.s3_path), raw_path=True) == (
        b'{"extra": 42, "project": "demo", "application": "web", "volume": "data", "worker": "w1", "automatic": true, "method": "files"}')
    recorded = list(Task.select().where(Task.name == "update_backup_note"))
    assert len(recorded) == 4 and all("note" not in entry.params for entry in recorded)

  async def test_request_backup_note_refusals(self, db, manager, stores):
    key = f"backups/platform/{named()}_0.2.0_1.db.enc"
    backup = row(stores.a, key)
    stores.a.put(backup.s3_path, full=True)
    with pytest.raises(ValueError, match="single line"):
      manager.request_backup_note(backup.id, "a\nb")
    with pytest.raises(LookupError):
      manager.request_backup_note("missing", "ok")
    failed = row(stores.a, f"backups/platform/{named(1)}_0.2.0_1.db.enc", status="failed")
    with pytest.raises(Conflict, match="Only a completed backup"):
      manager.request_backup_note(failed.id, "ok")
    other_store = row(stores.b, f"backups/platform/{named(2)}_0.2.0_1.db.enc")
    with pytest.raises(Conflict, match="not in the S3 storage"):
      manager.request_backup_note(other_store.id, "ok")
    manager.request_backup_deletion(backup.id)
    with pytest.raises(Conflict, match="being deleted"):
      manager.request_backup_note(backup.id, "ok")

  async def test_update_backup_note_fails_when_archive_gone_or_store_changed_or_s3_fails(self, db, manager, stores, notices):
    key = f"backups/platform/{named()}_0.2.0_1.db.enc"
    backup = row(stores.a, key, note="old")
    with pytest.raises(TaskFailed):
      await manager.update_backup_note(backup.s3_path, "sa", "new")
    assert metadata_key(backup.s3_path) not in stores.a.keys()
    assert Backup.get_by_id(backup.id).note == "old"
    assert any("no longer in S3" in text for _, text, _ in notices())

    stores.a.put(backup.s3_path, full=True)
    stores.a.fails = "backups/platform"
    with pytest.raises(TaskFailed):
      await manager.update_backup_note(backup.s3_path, "sa", "new")
    assert Backup.get_by_id(backup.id).note == "old"

    stores.a.fails = None
    stores.configured = stores.b
    with pytest.raises(TaskFailed):
      await manager.update_backup_note(backup.s3_path, "sa", "new")
    assert Backup.get_by_id(backup.id).note == "old"

  async def test_saving_notes_queue_fact_notifies_lists_on_start_and_end(self, manager, stores, volume, signals):
    manager.queue_facts = manager.backup_catalog_queue_facts()
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    stores.a.put(metadata_key(backup.s3_path), full=True, content=VOLUME_META)
    signals.clear()
    manager.request_backup_note(backup.id, "Pinned")
    assert (UpdateSource.VOLUME_BACKUPS, volume.id) in signals and (UpdateSource.BACKUPS, None) not in signals
    signals.clear()
    await manager.run()
    assert (UpdateSource.VOLUME_BACKUPS, volume.id) in signals and (UpdateSource.BACKUPS, None) not in signals

  async def test_update_backup_note_holds_archive_scope_against_clear_and_delete(self, manager, stores, volume):
    backup = row(stores.a, archive_key(volume), volume)
    stores.a.put(backup.s3_path, full=True)
    stores.a.put(metadata_key(backup.s3_path), full=True, content=VOLUME_META)
    entered, release = asyncio.Event(), asyncio.Event()
    original_put = stores.a.put_object

    async def slow_put(*args, **kwargs):
      entered.set()
      await release.wait()
      return await original_put(*args, **kwargs)

    stores.a.put_object = slow_put
    manager.request_backup_note(backup.id, "Pinned")
    part = hashlib.sha256(backup.s3_path.encode()).hexdigest()[:16]
    assert queued(manager)[0][1] == [f"backup:archive:{part}"]
    manager.task_queue.dispatch_tick()
    try:
      await asyncio.wait_for(entered.wait(), 5)
      manager.request_backup_deletion(backup.id)
      manager.request_store_clear("https://store.example.test", "sa", "/base/")
      manager.task_queue.dispatch_tick()
      assert [task["name"] for task in manager.task_queue.snapshot()["running"]] == ["update_backup_note"]
      assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["delete_archive", "clear_store"]
    finally:
      release.set()
      await manager.run()
    assert stores.a.keys() == set() and Backup.select().count() == 0

  async def test_discover_catalogs_volume_deleted_during_sidecar_reads_as_unknown_and_ignores_store_switch(
          self, manager, stores, application, volume):
    plat = stores.a.put(f"backups/platform/{named()}_0.2.0_1.db.enc")
    stores.a.put(metadata_key(plat), full=True, content='{"note": "Platform note"}')
    vol = stores.a.put(archive_key(volume))
    stores.a.put(metadata_key(vol), full=True,
                 content='{"project": "demo", "application": "web", "volume": "data", "worker": "w1", "automatic": true, "method": "files"}')
    original_get = stores.a.get_object

    async def delete_app_during_get(path, raw_path=False):
      from services.db.models import Application
      if Application.select().where(Application.id == application.id).exists():
        manager.request_application_deletion(application.id)
      return await original_get(path, raw_path=raw_path)

    stores.a.get_object = delete_app_during_get
    await manager.discover_backups("sa")
    assert [item["s3_path"] for item in manager.unknown_volume_backup_list()] == [vol]

    Backup.delete().execute()

    async def switch_store_during_get(path, raw_path=False):
      stores.configured = stores.b
      return await original_get(path, raw_path=raw_path)

    stores.a.get_object = switch_store_during_get
    await manager.discover_backups("sa")
    assert Backup.select().count() == 0
