"""Backup metadata sidecar codec: plain JSON stored beside an archive as `<archive_key>.meta.json`."""
import json
import logging
from dataclasses import dataclass

from services.backups.keys import metadata_key

logger = logging.getLogger(__name__)

NOTE_MAX_LENGTH = 500


@dataclass(frozen=True)
class BackupMetadata:
  note: str | None = None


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


def note_from(body: dict | None, required: bool = False) -> str | None:
  """The note a request's body sends, its only field; `required` when the request edits it (None clears it)."""
  body = body or {}
  if unknown := set(body) - {"note"}:
    raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}.")
  if required and "note" not in body:
    raise ValueError("note is required.")
  return body.get("note")


def encode_metadata(note: str | None) -> bytes | None:
  """UTF-8 JSON bytes for the sidecar, or None when no metadata field is set."""
  cleaned = validate_note(note)
  if cleaned is None:
    return None
  return json.dumps({"note": cleaned}, ensure_ascii=False).encode("utf-8")


def decode_metadata(raw: bytes, source: str = "") -> BackupMetadata:
  """Parse a sidecar semi-strictly: missing keys default to None, unknown keys are ignored, and invalid content logs a
  warning and yields empty metadata so the archive stays a valid backup."""
  label = f" {source}" if source else ""
  try:
    data = json.loads(raw.decode("utf-8"))
  except (UnicodeDecodeError, json.JSONDecodeError) as error:
    logger.warning(f"Ignoring unreadable backup metadata{label}: {error}")
    return BackupMetadata()
  if not isinstance(data, dict):
    logger.warning(f"Ignoring backup metadata{label}: expected a JSON object.")
    return BackupMetadata()
  try:
    note = validate_note(data.get("note"))
  except ValueError as error:
    logger.warning(f"Ignoring invalid note in backup metadata{label}: {error}")
    return BackupMetadata()
  return BackupMetadata(note=note)


async def write_backup_metadata(session, archive_key: str, note: str | None):
  """Write the archive's sidecar when metadata is present; on failure, best-effort delete the archive so archive and
  sidecar stay one unit."""
  body = encode_metadata(note)
  if body is None:
    return
  try:
    await session.put_object(metadata_key(archive_key), body, content_type="application/json", raw_path=True)
  except Exception as error:
    try:
      await session.delete_object(archive_key, raw_path=True)
    except Exception as cleanup_error:
      logger.warning(f"Could not remove {archive_key} after its metadata upload failed: {cleanup_error}")
    raise Exception(f"metadata upload failed: {error}") from error
