"""The Backup table as a mirror of the configured store: what to add, update and drop after listing it."""
from dataclasses import dataclass, field
from datetime import datetime

from services.backups.keys import BACKUP_TIMESTAMP_FORMAT, is_automatic, parse_platform_backup, parse_volume_archive
from services.backups.metadata import DecodedMetadata

UNFINISHED = ("running",)
ARCHIVED = ("succeeded", "corrupted")


@dataclass(frozen=True)
class CatalogRow:
  id: str
  s3_path: str
  storage_id: str
  status: str
  deleted: bool
  updated_at: datetime
  note: str | None = None
  reason: str | None = None
  source_project_name: str | None = None
  source_application_name: str | None = None
  source_volume_name: str | None = None
  worker_hostname: str | None = None
  automatic: bool = False
  method: str | None = None
  size: int | None = None


@dataclass(frozen=True)
class CatalogPlan:
  """Rows to insert, as Backup fields; rows to update, by id to changed fields; and ids to delete."""
  inserts: list[dict] = field(default_factory=list)
  updates: dict[str, dict] = field(default_factory=dict)
  deletes: list[str] = field(default_factory=list)


def reconcile_catalog(identity: str, base_path: str, archives: dict[str, DecodedMetadata | None],
                      sizes: dict[str, int], rows: list[CatalogRow], started_at: datetime) -> CatalogPlan:
  """Mirror every listed archive, with its listed size, even if a failed upload left it behind. A read failure (None) gives no
  evidence about its metadata. A running row from this process still belongs to its writer."""
  plan = CatalogPlan()
  recorded = set()
  for row in rows:
    if row.storage_id != identity:
      plan.deletes.append(row.id)
      continue
    recorded.add(row.s3_path)
    if row.deleted or (row.status in UNFINISHED and row.updated_at >= started_at):
      continue
    if row.s3_path not in archives and row.status in ARCHIVED:
      plan.deletes.append(row.id)
    elif (decoded := archives.get(row.s3_path)) is not None:
      desired = _archive_fields(decoded, sizes[row.s3_path])
      changes = {key: value for key, value in desired.items() if getattr(row, key) != value}
      if changes:
        plan.updates[row.id] = changes
    elif row.status in UNFINISHED:
      plan.updates[row.id] = {"status": "interrupted"}

  for key in sorted(archives.keys() - recorded):
    decoded = archives[key]
    if decoded is None:
      continue
    if platform := parse_platform_backup(key, base_path):
      timestamp = platform[0]
      fields = dict(type="platform", automatic=is_automatic(key))
    elif volume := parse_volume_archive(key, base_path):
      volume_id, container_id, timestamp = volume
      fields = dict(type="application", source_volume_id=volume_id, container_id=container_id)
    else:
      continue
    taken = datetime.strptime(timestamp, BACKUP_TIMESTAMP_FORMAT)
    plan.inserts.append(dict(s3_path=key, storage_id=identity, created_at=taken, slot_at=taken,
                             **fields, **_archive_fields(decoded, sizes[key])))
  return plan


def _archive_fields(decoded: DecodedMetadata, size: int) -> dict:
  meta = decoded.metadata
  if meta is None:
    return dict(status="corrupted", reason=decoded.error, note=None, size=size)
  fields = dict(status="succeeded", reason=None, note=meta.note, size=size)
  if meta.volume is not None:
    fields.update(source_project_name=meta.project, source_application_name=meta.application,
                  source_volume_name=meta.volume, worker_hostname=meta.worker, automatic=meta.automatic,
                  method=meta.method)
  return fields
