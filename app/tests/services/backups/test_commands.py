import ast
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import services.backups.commands as commands
from services.backups.catalog import CatalogPlan
from services.backups.commands import add_backups, apply_catalog, set_backup_note, settle_backups
from services.db.models import Backup, Volume
from services.updates import UpdateSource

APP = Path(__file__).parents[3]
WRITE = re.compile(r"\bBackup\.(create|insert|insert_many|update|delete|replace|bulk_create)\(")


SLOT = datetime(2026, 1, 2, 3, 4)
C1 = SimpleNamespace(id="c1", worker_id="w1")


class TestAdd:
  def test_a_slots_volume_backups_are_recorded_running_with_their_store_volume_application_and_container(
          self, application, signals):
    volumes = [Volume.create(application=application, name=name, path=f"/{name}") for name in ("data", "logs")]
    ids = add_backups("store-a", SLOT, True, ["app/k1", "app/k2"], volumes, C1)
    assert [(backup.type, backup.s3_path, backup.storage_id, backup.source_project_name, backup.source_application_name,
             backup.source_volume_id, backup.source_volume_name,
             backup.container_id, backup.worker_hostname, backup.slot_at, backup.automatic, backup.status)
            for backup in map(Backup.get_by_id, ids)] == [
        ("application", f"app/k{index + 1}", "store-a", application.project_id, application.name, volume.id, volume.name,
         "c1", "w1", SLOT, True, "running")
        for index, volume in enumerate(volumes)]
    assert sorted(signals) == sorted((UpdateSource.VOLUME_BACKUPS, volume.id) for volume in volumes)

  def test_the_platforms_backup_has_no_volume_application_or_container(self, db, signals):
    [backup_id] = add_backups("store-a", SLOT, False, ["platform/k1"], note="Before upgrade")
    backup = Backup.get_by_id(backup_id)
    assert (backup.type, backup.source_volume_id, backup.source_project_name, backup.source_application_name,
            backup.container_id, backup.status, backup.note) == (
        "platform", None, None, None, None, "running", "Before upgrade")
    assert signals == [(UpdateSource.BACKUPS, None)]


class TestNotes:
  def test_set_backup_note_updates_only_non_deleted_rows_in_that_store_and_notifies(self, application, signals):
    volume = Volume.create(application=application, name="data", path="/data")
    [active] = add_backups("store-a", SLOT, False, ["app/k1"], [volume], C1)
    [other_store] = add_backups("store-b", SLOT, False, ["app/k1"], [volume], C1)
    [deleted] = add_backups("store-a", SLOT, False, ["app/k1"], [volume], C1)
    Backup.update(deleted_at=SLOT).where(Backup.id == deleted).execute()
    signals.clear()

    assert set_backup_note("store-a", "app/k1", "Clean dump")
    assert Backup.get_by_id(active).note == "Clean dump"
    assert Backup.get_by_id(other_store).note is None
    assert Backup.get_by_id(deleted).note is None
    assert signals == [(UpdateSource.VOLUME_BACKUPS, volume.id)]

  def test_apply_catalog_updates_notes_and_notifies(self, application, signals):
    volume = Volume.create(application=application, name="data", path="/data")
    [backup_id] = add_backups("store-a", SLOT, False, ["app/k1"], [volume], C1, note="old")
    signals.clear()

    assert apply_catalog(CatalogPlan(updates={backup_id: {"note": "new"}}))
    assert Backup.get_by_id(backup_id).note == "new"
    assert signals == [(UpdateSource.VOLUME_BACKUPS, volume.id)]


class TestSettle:
  def test_only_a_backup_still_queued_or_running_is_settled(self, db, signals):
    ids = add_backups("store-a", SLOT, False, ["k1", "k2", "k3"])
    settle_backups(ids[:1], "running")
    settle_backups(ids[1:2], "succeeded")
    signals.clear()
    assert settle_backups(ids, "failed", "AccessDenied")
    assert [(row.status, row.reason) for row in map(Backup.get_by_id, ids)] == [
        ("failed", "AccessDenied"), ("succeeded", None), ("failed", "AccessDenied")]
    assert not settle_backups(ids, "cancelled") and signals == [(UpdateSource.BACKUPS, None)]


def test_only_these_commands_write_backup_rows_and_each_says_so():
  writers = [path.relative_to(APP).as_posix() for folder in ("services", "utils", "values")
             for path in (APP / folder).rglob("*.py") if WRITE.search(path.read_text())]
  assert writers == ["services/backups/commands.py"]
  source = Path(commands.__file__).read_text()
  functions = [node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)]
  assert [node.name for node in functions if "backups_changed(" not in ast.get_source_segment(source, node)] == []
