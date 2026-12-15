import json
import logging

import pytest

from services.backups.keys import metadata_key
from services.backups.metadata import (NOTE_MAX_LENGTH, BackupMetadata, decode_metadata, encode_metadata, note_from, validate_note,
                                       write_backup_metadata)


class TestValidateNote:
  def test_none_and_blank_normalize_to_none(self):
    assert validate_note(None) is None
    assert validate_note("") is None
    assert validate_note("   \n\t  ") is None

  def test_valid_single_line_text_is_trimmed(self):
    assert validate_note("  Before Postgres 17 upgrade  ") == "Before Postgres 17 upgrade"
    assert validate_note("a" * NOTE_MAX_LENGTH) == "a" * NOTE_MAX_LENGTH
    assert validate_note("Before café 🚀") == "Before café 🚀"

  @pytest.mark.parametrize("value, match", [
      (123, "Note must be text."),
      (["a"], "Note must be text."),
      ("line 1\nline 2", "Note must be a single line."),
      ("a\tb", "Note must be a single line."),
      ("a\x00b", "Note must be a single line."),
      ("x" * (NOTE_MAX_LENGTH + 1), f"at most {NOTE_MAX_LENGTH} characters"),
  ])
  def test_invalid_values_raise(self, value, match):
    with pytest.raises(ValueError, match=match):
      validate_note(value)


class TestNoteFrom:
  @pytest.mark.parametrize("body, note", [(None, None), ({}, None), ({"note": "Ready"}, "Ready"), ({"note": None}, None)])
  def test_an_optional_note_is_the_one_sent(self, body, note):
    assert note_from(body) == note

  def test_an_edit_needs_the_note_even_to_clear_it(self):
    assert note_from({"note": None}, required=True) is None
    with pytest.raises(ValueError, match="note is required."):
      note_from({}, required=True)

  @pytest.mark.parametrize("required", [False, True])
  def test_any_other_field_is_refused(self, required):
    with pytest.raises(ValueError, match="Unknown fields: extra, other."):
      note_from({"note": "x", "other": 1, "extra": 2}, required=required)


class TestCodec:
  def test_blank_encodes_to_none_and_note_encodes_as_plain_json(self):
    assert encode_metadata(None) is None
    assert encode_metadata("   ") is None
    raw = encode_metadata("  Before upgrade  ")
    assert json.loads(raw.decode("utf-8")) == {"note": "Before upgrade"}

  def test_decode_reads_note_defaults_missing_and_ignores_unknown_keys(self):
    assert decode_metadata(b'{"note": "Ready"}') == BackupMetadata(note="Ready")
    assert decode_metadata(b'{}') == BackupMetadata(note=None)
    assert decode_metadata(b'{"note": null}') == BackupMetadata(note=None)
    assert decode_metadata(b'{"note": "Ready", "volume": "data", "extra": 42}') == BackupMetadata(note="Ready")

  @pytest.mark.parametrize("raw", [
      b"not json",
      b"\xff\xfe",
      b"[]",
      b'"just a string"',
      b'{"note": 123}',
      b'{"note": "a\\nb"}',
      json.dumps({"note": "x" * (NOTE_MAX_LENGTH + 1)}).encode("utf-8"),
  ])
  def test_invalid_sidecar_logs_warning_and_falls_back_to_empty(self, raw, caplog):
    caplog.set_level(logging.WARNING)
    assert decode_metadata(raw, "archive.meta.json") == BackupMetadata(note=None)
    assert any(record.levelno == logging.WARNING for record in caplog.records)


class TestWriteBackupMetadata:
  async def test_no_note_writes_nothing(self):
    calls = []

    class FakeSession:
      async def put_object(self, *args, **kwargs):
        calls.append(("put", args, kwargs))

      async def delete_object(self, *args, **kwargs):
        calls.append(("delete", args, kwargs))

    await write_backup_metadata(FakeSession(), "base/a.db.enc", None)
    await write_backup_metadata(FakeSession(), "base/a.db.enc", "   ")
    assert calls == []

  async def test_writes_sidecar_beside_archive(self):
    written = {}

    class FakeSession:
      async def put_object(self, key, body, content_type="application/octet-stream", raw_path=False):
        written[key] = (body, content_type, raw_path)

    await write_backup_metadata(FakeSession(), "base/a.db.enc", "Before upgrade")
    assert written == {metadata_key("base/a.db.enc"): (b'{"note": "Before upgrade"}', "application/json", True)}

  async def test_sidecar_failure_rolls_back_archive_and_raises(self):
    deleted = []

    class FakeSession:
      async def put_object(self, *args, **kwargs):
        raise Exception("AccessDenied")

      async def delete_object(self, key, raw_path=False):
        deleted.append((key, raw_path))

    with pytest.raises(Exception, match="metadata upload failed: AccessDenied"):
      await write_backup_metadata(FakeSession(), "base/a.db.enc", "Before upgrade")
    assert deleted == [("base/a.db.enc", True)]

  async def test_rollback_failure_still_raises_metadata_error_and_warns(self, caplog):
    caplog.set_level(logging.WARNING)

    class FakeSession:
      async def put_object(self, *args, **kwargs):
        raise Exception("PutFailed")

      async def delete_object(self, *args, **kwargs):
        raise Exception("DeleteFailed")

    with pytest.raises(Exception, match="metadata upload failed: PutFailed"):
      await write_backup_metadata(FakeSession(), "base/a.db.enc", "Before upgrade")
    assert any("Could not remove base/a.db.enc" in record.message for record in caplog.records)
