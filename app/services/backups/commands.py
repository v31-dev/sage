"""The Backup table's writes: the backups of a slot recorded and settled, backups deleted by the user and a catalog
plan applied."""
from collections.abc import Callable
from datetime import datetime

from services.backups.catalog import ARCHIVED, UNFINISHED, CatalogPlan
from services.backups.metadata import backup_method
from services.backups.updates import backups_changed
from services.db.models import Backup, Container, Volume
from services.db.writes import write
from utils.common import new_id, utcnow


def add_backups(storage_id: str, slot_at: datetime, automatic: bool, keys: list[str],
                volumes: list[Volume] | None = None, container: Container | None = None,
                note: str | None = None) -> list[str]:
  """Records the backups of one slot as running, in the store `storage_id`, each at its key: one of each of `volumes`
  from the container, with its project, application and worker, or the platform's when no volumes are given. Their ids,
  in that order."""
  ids = [new_id() for _ in keys]
  with write():
    for index, (backup_id, key) in enumerate(zip(ids, keys)):
      volume = volumes[index] if volumes else None
      application = volume.application if volume is not None else None
      Backup.create(id=backup_id, s3_path=key, storage_id=storage_id, type="application" if volume else "platform",
                    source_project_name=application.project_id if application is not None else None,
                    source_application_name=application.name if application is not None else None,
                    source_volume_id=volume and volume.id, source_volume_name=volume and volume.name,
                    container_id=container and container.id,
                    worker_hostname=container and container.worker_id, slot_at=slot_at, automatic=automatic,
                    method=backup_method(volume.backup_command) if volume is not None else None, status="running", note=note)
  backups_changed([volume.id for volume in volumes] if volumes else [None])
  return ids


def settle_backups(backup_ids: list[str], status: str, reason: str | None = None, size: int | None = None) -> bool:
  """Sets the status of those of the backups still running, with its reason and its archive's size; whether any was."""
  now = utcnow()
  with write():
    volume_ids = list(Backup.select(Backup.source_volume_id).where(Backup.id.in_(backup_ids)).scalars())
    settled = Backup.update(status=status, reason=reason, size=size, updated_at=now).where(
        Backup.id.in_(backup_ids) & Backup.status.in_(UNFINISHED)).execute()
  if settled:
    backups_changed(volume_ids)
  return bool(settled)


def cancel_unfinished_backups(container_id: str) -> bool:
  """Settles cancelled the container's backups still running, manual and automatic; whether any was."""
  with write():
    rows = list(Backup.select(Backup.id, Backup.source_volume_id).where(
        (Backup.container_id == container_id) & Backup.status.in_(UNFINISHED)))
    if rows:
      Backup.update(status="cancelled", updated_at=utcnow()).where(Backup.id.in_([row.id for row in rows])).execute()
  if rows:
    backups_changed(row.source_volume_id for row in rows)
  return bool(rows)


def mark_deleted(backup_ids: list[str]) -> bool:
  """Marks the backups deleted, those not deleted yet; whether any was."""
  now = utcnow()
  with write():
    volume_ids = list(Backup.select(Backup.source_volume_id).where(Backup.id.in_(backup_ids)).scalars())
    marked = Backup.update(deleted_at=now, updated_at=now).where(
        Backup.id.in_(backup_ids) & Backup.deleted_at.is_null()).execute()
  if marked:
    backups_changed(volume_ids)
  return bool(marked)


def drop_unarchived_backups(volume_ids: list[str]) -> bool:
  """Deletes Backup rows of `volume_ids` that have no archive in S3 (failed, cancelled, interrupted), keeping archived
  ones so they remain visible as unknown-volume backups."""
  if not volume_ids:
    return False
  with write():
    deleted = Backup.delete().where(
        Backup.source_volume_id.in_(volume_ids) & Backup.status.not_in(ARCHIVED)).execute()
  backups_changed(volume_ids)
  return bool(deleted)


def set_backup_note(storage_id: str, s3_path: str, note: str | None) -> bool:
  """Sets the note of the non-deleted backups for that archive in that store; whether any row was updated."""
  now = utcnow()
  with write():
    where = (Backup.storage_id == storage_id) & (Backup.s3_path == s3_path) & Backup.deleted_at.is_null()
    volume_ids = list(Backup.select(Backup.source_volume_id).where(where).scalars())
    updated = Backup.update(note=note, updated_at=now).where(where).execute()
  if updated:
    backups_changed(volume_ids)
  return bool(updated)


def apply_catalog(plan: CatalogPlan | Callable[[], CatalogPlan]) -> bool:
  """Adds, updates and drops the rows of `plan` (built inside the transaction when callable) in one transaction;
  whether anything changed."""
  now, updated = utcnow(), 0
  with write():
    built = plan() if callable(plan) else plan
    volume_ids = [insert.get("source_volume_id") for insert in built.inserts] + list(Backup.select(
        Backup.source_volume_id).where(Backup.id.in_([*built.updates, *built.deletes])).scalars())
    if built.inserts:
      # One insert takes its columns from the first row, and a platform or corrupted backup lacks some.
      fields = sorted({name for insert in built.inserts for name in insert})
      missing = dict.fromkeys(fields) | {"automatic": False}
      Backup.insert_many([missing | insert for insert in built.inserts]).execute()
    for backup_id, changes in built.updates.items():
      updated += Backup.update(**changes, updated_at=now).where(Backup.id == backup_id).execute()
    deleted = Backup.delete().where(Backup.id.in_(built.deletes)).execute() if built.deletes else 0
  changed = bool(built.inserts) or bool(updated) or bool(deleted)
  if changed:
    backups_changed(volume_ids)
  return changed
