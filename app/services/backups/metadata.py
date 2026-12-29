"""Backup metadata sidecar codec: plain JSON stored beside every archive as `<archive_key>.meta.json`."""
import asyncio
import json
import logging
from dataclasses import dataclass, field

from services.applications.rules import backs_up_live
from services.backups.keys import metadata_key, parse_platform_backup, parse_volume_archive

logger = logging.getLogger(__name__)

NOTE_MAX_LENGTH = 500
LABEL_MAX_LENGTH = 255
MISSING_METADATA = "Missing metadata file."
# How a volume was archived: its files with the container stopped, or by its backup command in the running container.
METHODS = ("files", "command")
# Metadata files read at once: fewer than the main lane's threads, which other tasks share.
METADATA_READS = 3


@dataclass(frozen=True)
class BackupMetadata:
  note: str | None = None
  project: str | None = None
  application: str | None = None
  volume: str | None = None
  worker: str | None = None
  automatic: bool | None = None
  method: str | None = None
  extra: dict = field(default_factory=dict)


@dataclass(frozen=True)
class DecodedMetadata:
  metadata: BackupMetadata | None
  error: str | None = None


def backup_method(backup_command: str | None) -> str:
  """How a volume with this backup command is archived (`METHODS`)."""
  return "command" if backs_up_live(backup_command) else "files"


def validate_note(value) -> str | None:
  """Trimmed single-line note up to `NOTE_MAX_LENGTH` characters, or None when blank."""
  if value is None:
    return None
  if not isinstance(value, str):
    raise ValueError("Note must be text.")
  cleaned = value.strip()
  if not cleaned:
    return None
  try:
    cleaned.encode("utf-8")
  except UnicodeEncodeError:
    raise ValueError("Note must be UTF-8 text.") from None
  if any(ord(char) < 32 or ord(char) == 127 for char in cleaned):
    raise ValueError("Note must be a single line.")
  if len(cleaned) > NOTE_MAX_LENGTH:
    raise ValueError(f"Note must be at most {NOTE_MAX_LENGTH} characters.")
  return cleaned


def _validate_label(value) -> str:
  """Non-empty single-line metadata label."""
  if not isinstance(value, str):
    raise ValueError("Metadata field must be text.")
  cleaned = value.strip()
  if not cleaned:
    raise ValueError("Metadata field is blank.")
  try:
    cleaned.encode("utf-8")
  except UnicodeEncodeError:
    raise ValueError("Metadata field must be UTF-8 text.") from None
  if any(ord(char) < 32 or ord(char) == 127 for char in cleaned) or len(cleaned) > LABEL_MAX_LENGTH:
    raise ValueError("Metadata field is invalid.")
  return cleaned


def note_from(body: dict | None, required: bool = False) -> str | None:
  """The note a request's body sends, its only field; `required` when the request edits it (None clears it)."""
  body = body or {}
  if unknown := set(body) - {"note"}:
    raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}.")
  if required and "note" not in body:
    raise ValueError("note is required.")
  return body.get("note")


def encode_metadata(metadata: BackupMetadata) -> bytes:
  """UTF-8 JSON bytes for the sidecar: always a JSON object (`{}` when no fields are set)."""
  data = metadata.extra.copy()
  for name in ("project", "application", "volume", "worker"):
    value = getattr(metadata, name)
    if value is not None:
      data[name] = _validate_label(value)
  for name in ("automatic", "method"):
    if (value := getattr(metadata, name)) is not None:
      data[name] = value
  cleaned = validate_note(metadata.note)
  if cleaned is not None:
    data["note"] = cleaned
  return json.dumps(data, ensure_ascii=False).encode("utf-8")


def decode_metadata(raw: bytes, *, is_volume: bool = False, source: str = "") -> DecodedMetadata:
  """Parse a sidecar strictly: invalid JSON, an invalid note, or missing/invalid required fields on a volume backup
  mark it corrupted (`error` set)."""
  label = f" {source}" if source else ""
  try:
    data = json.loads(raw.decode("utf-8"))
  except (ValueError, RecursionError) as error:
    logger.warning(f"Unreadable backup metadata{label}: {error}")
    return DecodedMetadata(None, "Metadata file is unreadable.")
  if not isinstance(data, dict):
    logger.warning(f"Invalid backup metadata{label}: expected a JSON object.")
    return DecodedMetadata(None, "Metadata file is unreadable.")
  try:
    note = validate_note(data.pop("note", None))
  except ValueError as error:
    logger.warning(f"Invalid note in backup metadata{label}: {error}")
    return DecodedMetadata(None, "Metadata file has an invalid note.")
  if is_volume:
    try:
      project = _validate_label(data.pop("project", None))
      application = _validate_label(data.pop("application", None))
      volume = _validate_label(data.pop("volume", None))
      worker = _validate_label(data.pop("worker", None))
      automatic, method = data.pop("automatic", None), data.pop("method", None)
      if not isinstance(automatic, bool) or method not in METHODS:
        raise ValueError("Its automatic or method field is missing or invalid.")
    except ValueError as error:
      logger.warning(f"Incomplete volume backup metadata{label}: {error}")
      return DecodedMetadata(None, "Metadata file is missing required fields.")
    return DecodedMetadata(BackupMetadata(
        note=note, project=project, application=application, volume=volume, worker=worker, automatic=automatic, method=method,
        extra=data))
  return DecodedMetadata(BackupMetadata(note=note, extra=data))


async def read_metadata(session, key: str, *, is_volume: bool) -> DecodedMetadata:
  sidecar = metadata_key(key)
  raw = await session.get_object(sidecar, raw_path=True)
  if raw is None:
    return DecodedMetadata(None, MISSING_METADATA)
  return decode_metadata(raw, is_volume=is_volume, source=sidecar)


async def classify_archives(session, keys: set[str]) -> dict[str, DecodedMetadata | None]:
  """Only recognized archives. Missing or invalid metadata is corruption, a failed read is unknown."""
  result = {}
  pending = []
  for key in keys:
    is_volume = parse_volume_archive(key, session.target.path) is not None
    if not is_volume and not parse_platform_backup(key, session.target.path):
      continue
    if metadata_key(key) in keys:
      pending.append((key, is_volume))
    else:
      result[key] = DecodedMetadata(None, MISSING_METADATA)

  async def read():
    while pending:
      key, is_volume = pending.pop()
      try:
        result[key] = await read_metadata(session, key, is_volume=is_volume)
      except Exception as error:
        logger.warning(f"Could not read backup metadata for {key}: {error}")
        result[key] = None

  await asyncio.gather(*(read() for _ in range(min(METADATA_READS, len(pending)))))
  return result


async def write_backup_metadata(session, archive_key: str, metadata: BackupMetadata):
  """Write the archive's sidecar; on failure, best-effort delete the archive so archive and sidecar stay one unit."""
  try:
    body = encode_metadata(metadata)
    await session.put_object(metadata_key(archive_key), body, content_type="application/json", raw_path=True)
  except Exception as error:
    try:
      await session.delete_object(archive_key, raw_path=True)
    except Exception as cleanup_error:
      logger.warning(f"Could not remove {archive_key} after its metadata upload failed: {cleanup_error}")
    raise Exception(f"metadata upload failed: {error}") from error
