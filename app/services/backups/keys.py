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
VOLUME_ARCHIVE_SUFFIX = ".tar.gz.enc"
METADATA_SUFFIX = ".meta.json"
ARCHIVE_NAME = rf"(\d{{8}}_\d{{6}})_{OPAQUE_ID}"
PLATFORM_VERSIONS = r"_(\d+\.\d+\.\d+)_(\d+)"


def full_key(base_path: str, key: str) -> str:
  """The full key of `key` under `base_path`, with no leading slash when the base path is the bucket root."""
  return "/".join(part for part in (base_path.strip("/"), key.strip("/")) if part)


def store_scope(storage_id: str) -> str:
  """The queue's scope of the store, over every archive in it."""
  return f"backup:store:{storage_id}"


def archive_write_scope(storage_id: str, part: str) -> str:
  """The queue's scope of the archives written for `part` (a container's id, or `platform`)."""
  return f"{store_scope(storage_id)}:write:{part}"


def archive_scope(storage_id: str, s3_path: str) -> str:
  """The queue's scope of one archive in its store, which a restore from it and its deletion share."""
  return f"{store_scope(storage_id)}:archive:{hashlib.sha256(s3_path.encode()).hexdigest()[:16]}"


def archive_name(at: datetime) -> str:
  """A new archive's name, from when it was taken: unique even for archives taken in the same second."""
  return f"{at.strftime(BACKUP_TIMESTAMP_FORMAT)}_{new_id()}"


def platform_backup_key(name: str, release: str, schema: int) -> str:
  """The key under the base path of the platform backup `name` (`archive_name`), taken by `release` at `schema`, its
  database's `user_version`."""
  return f"{PLATFORM_PREFIX}/{name}_{release}_{schema}{PLATFORM_BACKUP_SUFFIX}"


def parse_platform_backup(key: str, base_path: str) -> tuple[str, str, int] | None:
  """The timestamp, release and schema version of a full platform backup key under `base_path`, or None for any other
  key."""
  match = re.fullmatch(rf"{re.escape(full_key(base_path, PLATFORM_PREFIX))}/{ARCHIVE_NAME}{PLATFORM_VERSIONS}"
                       rf"{re.escape(PLATFORM_BACKUP_SUFFIX)}", key)
  return (match[1], match[2], int(match[3])) if match else None


def platform_versions(key: str) -> tuple[str, int] | None:
  """The release and schema version that took the platform backup at `key`; None for any other key."""
  match = re.fullmatch(rf"{ARCHIVE_NAME}{PLATFORM_VERSIONS}{re.escape(PLATFORM_BACKUP_SUFFIX)}", key.strip("/").split("/")[-1])
  return (match[2], int(match[3])) if match else None


def timestamp_from_key(key: str) -> str | None:
  """When the platform backup or volume archive at `key` was taken, as named; None for any other key."""
  match = re.fullmatch(rf"{ARCHIVE_NAME}(?:{PLATFORM_VERSIONS}{re.escape(PLATFORM_BACKUP_SUFFIX)}|"
                       rf"{re.escape(VOLUME_ARCHIVE_SUFFIX)})", key.strip("/").split("/")[-1])
  return match[1] if match else None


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


def is_expired_backup_key(key: str, base_path: str, cutoff: datetime) -> bool:
  archive = archive_key_of(key)
  if parsed := parse_platform_backup(archive, base_path):
    timestamp_str = parsed[0]
  elif parsed := parse_volume_archive(archive, base_path):
    timestamp_str = parsed[2]
  else:
    return False
  return is_expired_timestamp(timestamp_str, cutoff)


def volume_archive_key(volume_id: str, container_id: str, name: str) -> str:
  """The key under the base path of the archive `name` (`archive_name`)."""
  return f"{APPLICATIONS_PREFIX}/{volume_id}/{container_id}/{name}{VOLUME_ARCHIVE_SUFFIX}"


def parse_volume_archive(key: str, base_path: str) -> tuple[str, str, str] | None:
  """The volume id, container id and timestamp of a full key under `base_path`, or None for any other key."""
  match = re.fullmatch(rf"{re.escape(full_key(base_path, APPLICATIONS_PREFIX))}/({OPAQUE_ID})/({OPAQUE_ID})/"
                       rf"{ARCHIVE_NAME}{re.escape(VOLUME_ARCHIVE_SUFFIX)}", key)
  return (match[1], match[2], match[3]) if match else None
