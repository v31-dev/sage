"""The backups as their pages show them: the platform's, each configured volume's, and those of volumes Sage no longer
knows; only those in the configured store, and none the user deleted; each with whether its archive is being deleted or
having its note saved."""
from services.backups.decisions import platform_restore_refusal
from services.backups.keys import platform_versions
from services.db import migrations
from services.db.models import Backup, Volume
from services.s3 import S3
from utils.errors import Conflict


def backup_payload(backup: Backup, deleting: bool, saving_note: bool = False) -> dict:
  release, schema_version = platform_versions(backup.s3_path) or (None, None)
  return {
      "id": backup.id,
      "type": backup.type,
      "s3_path": backup.s3_path,
      "storage_id": backup.storage_id,
      "source_project_name": backup.source_project_name,
      "source_application_name": backup.source_application_name,
      "source_volume_id": backup.source_volume_id,
      "source_volume_name": backup.source_volume_name,
      "container_id": backup.container_id,
      "worker_hostname": backup.worker_hostname,
      "slot_at": backup.slot_at,
      "automatic": backup.automatic,
      "method": backup.method,
      "size": backup.size,
      "status": backup.status,
      "deleting": deleting,
      "saving_note": saving_note,
      "note": backup.note,
      "reason": backup.reason,
      "created_at": backup.created_at,
      "updated_at": backup.updated_at,
      "release": release,
      "schema_version": schema_version,
      "restore_refusal": platform_restore_refusal(backup.s3_path, len(migrations.STEPS)) if backup.type == "platform" else None,
  }


def _configured_store() -> str | None:
  try:
    return S3().session().identity
  except Conflict:
    return None


def platform_backups(deleting: frozenset[tuple[str, str]],
                     saving_notes: frozenset[tuple[str, str]] = frozenset()) -> list[dict]:
  """The platform backups in the configured store, newest first."""
  return [backup_payload(backup, (backup.storage_id, backup.s3_path) in deleting,
                         (backup.storage_id, backup.s3_path) in saving_notes) for backup in
          Backup.select().where((Backup.type == "platform") & (Backup.storage_id == _configured_store())
                                & Backup.deleted_at.is_null())
          .order_by(Backup.created_at.desc(), Backup.id.desc())]


def volume_backups(volume_id: str, deleting: frozenset[tuple[str, str]],
                   saving_notes: frozenset[tuple[str, str]] = frozenset()) -> list[dict]:
  """The backups of the volume in the configured store, newest first, whatever its name was when each was taken."""
  return [backup_payload(backup, (backup.storage_id, backup.s3_path) in deleting,
                         (backup.storage_id, backup.s3_path) in saving_notes) for backup in
          Backup.select().where((Backup.type == "application") & (Backup.source_volume_id == volume_id)
                                & (Backup.storage_id == _configured_store()) & Backup.deleted_at.is_null())
          .order_by(Backup.created_at.desc(), Backup.id.desc())]


def unknown_volume_backups(deleting: frozenset[tuple[str, str]],
                           saving_notes: frozenset[tuple[str, str]] = frozenset()) -> list[dict]:
  """The volume backups in the configured store whose volume is not configured here, newest first."""
  known = Volume.select(Volume.id)
  return [backup_payload(backup, (backup.storage_id, backup.s3_path) in deleting,
                         (backup.storage_id, backup.s3_path) in saving_notes) for backup in
          Backup.select().where((Backup.type == "application") & (Backup.storage_id == _configured_store())
                                & Backup.deleted_at.is_null() & (Backup.source_volume_id.not_in(known)))
          .order_by(Backup.created_at.desc(), Backup.id.desc())]
