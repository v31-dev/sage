"""Where backups are kept in a store, under its base path: each archive named by when it was taken and its own opaque
id, a platform backup's under the platform's prefix with the release and schema version that took it, a volume
archive's under the opaque ids of its volume and of the placement it was taken from."""
import hashlib
import re
from datetime import datetime

from utils.common import OPAQUE_ID, new_id

BACKUP_TIMESTAMP_FORMAT = "%Y%m%d_%H%M%S"
BACKUPS_PREFIX = "backups"
PLATFORM_PREFIX = f"{BACKUPS_PREFIX}/platform"
APPLICATIONS_PREFIX = f"{BACKUPS_PREFIX}/applications"
PLATFORM_BACKUP_SUFFIX = ".db.enc"
# Ahead of it in the name of one Sage took by itself, which is kept for less time.
AUTOMATIC = "_auto"
WORKER_STORE = "worker:"
VOLUME_ARCHIVE_SUFFIX = ".v2.tar.gz.enc"
# Of the archives encrypted with ENCRYPTION_KEY itself rather than the volume key.
MAIN_KEY_ARCHIVE_SUFFIX = ".tar.gz.enc"
VOLUME_ARCHIVE_SUFFIXES = f"(?:{re.escape(VOLUME_ARCHIVE_SUFFIX)}|{re.escape(MAIN_KEY_ARCHIVE_SUFFIX)})"
METADATA_SUFFIX = ".meta.json"
ARCHIVE_NAME = rf"(\d{{8}}_\d{{6}})_{OPAQUE_ID}"
PLATFORM_VERSIONS = r"_(\d+\.\d+\.\d+)_(\d+)"
PLATFORM_ENDING = rf"{PLATFORM_VERSIONS}(?:{AUTOMATIC})?{re.escape(PLATFORM_BACKUP_SUFFIX)}"


def full_key(base_path: str, key: str) -> str:
  """The full key of `key` under `base_path`, with no leading slash when the base path is the bucket root."""
  return "/".join(part for part in (base_path.strip("/"), key.strip("/")) if part)


def store_scope() -> str:
  """The queue's scope of the backup store, over every archive and write."""
  return "backup"


def archive_write_scope(part: str) -> str:
  """The queue's scope of the archives written for `part` (a container's id, or `platform`)."""
  return f"{store_scope()}:write:{part}"


def archive_scope(s3_path: str) -> str:
  """The queue's scope of one archive by its path, shared by operations on it."""
  return f"{store_scope()}:archive:{hashlib.sha256(s3_path.encode()).hexdigest()[:16]}"


def archive_name(at: datetime) -> str:
  """A new archive's name, from when it was taken: unique even for archives taken in the same second."""
  return f"{at.strftime(BACKUP_TIMESTAMP_FORMAT)}_{new_id()}"


def platform_backup_key(name: str, release: str, schema: int, automatic: bool = False) -> str:
  """The key under the base path of the platform backup `name` (`archive_name`), taken by `release` at `schema`, its
  database's `user_version`, by Sage itself when `automatic`."""
  return f"{PLATFORM_PREFIX}/{name}_{release}_{schema}{AUTOMATIC if automatic else ''}{PLATFORM_BACKUP_SUFFIX}"


def worker_copy_name(at: datetime, digest: str, release: str, schema: int) -> str:
  """The file name of the copy of the platform's configuration on a worker: as an automatic platform backup's, with the
  start of its content's `digest` for an id, so that the name tells what the file holds."""
  name = f"{at.strftime(BACKUP_TIMESTAMP_FORMAT)}_{digest[:16]}"
  return platform_backup_key(name, release, schema, automatic=True).rsplit("/", 1)[-1]


def worker_store(hostname: str) -> str:
  """What stands for an S3 store's identity in the copy of the platform's configuration on that worker."""
  return f"{WORKER_STORE}{hostname}"


def store_worker(storage_id: str) -> str | None:
  """The worker whose copy `storage_id` stands for (`worker_store`); None when it is an S3 store's."""
  return storage_id.removeprefix(WORKER_STORE) if storage_id.startswith(WORKER_STORE) else None


def is_automatic(key: str) -> bool:
  """Whether the platform backup at `key` is one Sage took by itself."""
  return key.endswith(f"{AUTOMATIC}{PLATFORM_BACKUP_SUFFIX}")


def is_timestamp(value: str) -> bool:
  """Whether `value`, of the shape a name has it in, is a time there is."""
  try:
    datetime.strptime(value, BACKUP_TIMESTAMP_FORMAT)
  except ValueError:
    return False
  return True


def parse_platform_backup(key: str, base_path: str) -> tuple[str, str, int] | None:
  """The timestamp, release and schema version of a full platform backup key under `base_path`, or None for any other
  key."""
  match = re.fullmatch(rf"{re.escape(full_key(base_path, PLATFORM_PREFIX))}/{ARCHIVE_NAME}{PLATFORM_ENDING}", key)
  return (match[1], match[2], int(match[3])) if match and is_timestamp(match[1]) else None


def platform_versions(key: str) -> tuple[str, int] | None:
  """The release and schema version that took the platform backup at `key`; None for any other key."""
  match = re.fullmatch(rf"{ARCHIVE_NAME}{PLATFORM_ENDING}", key.strip("/").split("/")[-1])
  return (match[2], int(match[3])) if match else None


def timestamp_from_key(key: str) -> str | None:
  """When the platform backup or volume archive at `key` was taken, as named; None for any other key."""
  match = re.fullmatch(rf"{ARCHIVE_NAME}(?:{PLATFORM_ENDING}|"
                       rf"{VOLUME_ARCHIVE_SUFFIXES})", key.strip("/").split("/")[-1])
  return match[1] if match and is_timestamp(match[1]) else None


def time_of(key: str) -> datetime | None:
  """When the backup at `key` was taken, as `timestamp_from_key`."""
  timestamp = timestamp_from_key(key)
  return datetime.strptime(timestamp, BACKUP_TIMESTAMP_FORMAT) if timestamp else None


def taken_at(key: str) -> str:
  """When the backup at `key` was taken, from its key, as people read it."""
  timestamp = timestamp_from_key(key)
  return f"{datetime.strptime(timestamp, BACKUP_TIMESTAMP_FORMAT):%Y-%m-%d %H:%M} UTC" if timestamp else "an unknown time"


def is_expired_timestamp(timestamp_str: str, cutoff: datetime) -> bool:
  try:
    return datetime.strptime(timestamp_str, BACKUP_TIMESTAMP_FORMAT) < cutoff
  except Exception:
    return False


def metadata_key(archive_key: str) -> str:
  """The metadata sidecar key beside `archive_key`."""
  return f"{archive_key}{METADATA_SUFFIX}"


def is_metadata_key(key: str) -> bool:
  """Whether `key` is a backup metadata sidecar."""
  return key.endswith(METADATA_SUFFIX)


def archive_key_of(key: str) -> str:
  """The archive key `key` names, stripping its metadata suffix when present."""
  return key.removesuffix(METADATA_SUFFIX)


def is_expired_backup_key(key: str, base_path: str, cutoff: datetime, automatic_cutoff: datetime) -> bool:
  """Whether the backup at `key`, or the one its metadata is of, was taken before `cutoff`, or before `automatic_cutoff`
  when it is a platform backup Sage took by itself."""
  archive = archive_key_of(key)
  if parsed := parse_platform_backup(archive, base_path):
    timestamp_str = parsed[0]
    cutoff = automatic_cutoff if is_automatic(archive) else cutoff
  elif parsed := parse_volume_archive(archive, base_path):
    timestamp_str = parsed[2]
  else:
    return False
  return is_expired_timestamp(timestamp_str, cutoff)


def expired_backup_keys(keys: list[str], base_path: str, cutoff: datetime, automatic_cutoff: datetime, kept: int) -> set[str]:
  """Those of a store's `keys` past their time (`is_expired_backup_key`), but for the `kept` newest platform backups and the
  `kept` newest archives of each volume from each container, with their metadata."""
  groups: dict[tuple, list[tuple[str, str]]] = {}
  for key in keys:
    if parsed := parse_platform_backup(key, base_path):
      groups.setdefault((), []).append((parsed[0], key))
    elif parsed := parse_volume_archive(key, base_path):
      groups.setdefault(parsed[:2], []).append((parsed[2], key))
  newest = {key for group in groups.values() for _, key in sorted(group, reverse=True)[:kept]}
  return {key for key in keys if archive_key_of(key) not in newest and is_expired_backup_key(key, base_path, cutoff, automatic_cutoff)}


def volume_archive_key(volume_id: str, container_id: str, name: str) -> str:
  """The key under the base path of the archive `name` (`archive_name`)."""
  return f"{APPLICATIONS_PREFIX}/{volume_id}/{container_id}/{name}{VOLUME_ARCHIVE_SUFFIX}"


def under_main_key(key: str) -> bool:
  """Whether the volume archive at `key` was encrypted with ENCRYPTION_KEY itself."""
  return not key.endswith(VOLUME_ARCHIVE_SUFFIX)


def parse_volume_archive(key: str, base_path: str) -> tuple[str, str, str] | None:
  """The volume id, container id and timestamp of a full key under `base_path`, or None for any other key."""
  match = re.fullmatch(rf"{re.escape(full_key(base_path, APPLICATIONS_PREFIX))}/({OPAQUE_ID})/({OPAQUE_ID})/"
                       rf"{ARCHIVE_NAME}{VOLUME_ARCHIVE_SUFFIXES}", key)
  return (match[1], match[2], match[3]) if match and is_timestamp(match[3]) else None
