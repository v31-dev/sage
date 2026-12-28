from datetime import datetime

import pytest

from services.backups.keys import (archive_key_of, archive_name, archive_scope, archive_write_scope, full_key, is_automatic, is_expired_backup_key,
                                   is_expired_timestamp, is_metadata_key, metadata_key, parse_platform_backup, parse_volume_archive,
                                   platform_backup_key, platform_versions, store_scope, taken_at, timestamp_from_key, under_main_key,
                                   volume_archive_key)
from utils.common import new_id
from utils.queue import _scope_conflict

VOLUME, CONTAINER, ARCHIVE = "1111111111111111", "2222222222222222", "4444444444444444"
NAME = f"20260102_030405_{ARCHIVE}"


@pytest.mark.parametrize("base, key, full", [
    ("base", "backups/platform", "base/backups/platform"),
    ("/a/b/", "/backups/x.enc/", "a/b/backups/x.enc"),
    ("/", "backups/platform", "backups/platform"),
    ("", "/backups/platform", "backups/platform"),
])
def test_a_full_key_joins_the_base_path_and_the_key_and_the_bucket_root_adds_no_slash(base, key, full):
  assert full_key(base, key) == full


class TestArchiveName:
  def test_two_taken_in_the_same_second_differ_and_each_parses_to_that_second(self):
    names = {archive_name(datetime(2026, 1, 2, 3, 4, 5)) for _ in range(2)}
    assert len(names) == 2
    assert {timestamp_from_key(f"backups/platform/{name}_0.2.0_1.db.enc") for name in names} == {"20260102_030405"}


class TestTimestampFromKey:
  @pytest.mark.parametrize("key", [
      f"backups/platform/{NAME}_0.2.0_1.db.enc",
      f"/backups/platform/{NAME}_0.2.0_1.db.enc/",
      f"base/backups/applications/{VOLUME}/{CONTAINER}/{NAME}.tar.gz.enc",
      f"base/backups/applications/{VOLUME}/{CONTAINER}/{NAME}.v2.tar.gz.enc",
  ])
  def test_finds_the_timestamp_in_an_archives_name(self, key):
    assert timestamp_from_key(key) == "20260102_030405"

  @pytest.mark.parametrize("key", [
      "backups/platform/notes.txt",
      "backups/platform/20260102_030405.db.enc",
      f"backups/platform/2026010_030405_{ARCHIVE}_0.2.0_1.db.enc",
      f"backups/platform/20260102-030405_{ARCHIVE}_0.2.0_1.db.enc",
      "backups/platform/20260102_030405_ABCDEF0123456789.db.enc",
      f"backups/platform/{NAME}.db",
      NAME,
      "",
  ], ids=["no timestamp", "no archive id", "short date", "dash", "not an id", "not encrypted", "no suffix", "empty"])
  def test_any_other_name_gives_none(self, key):
    assert timestamp_from_key(key) is None

  def test_only_the_last_path_component_counts(self):
    assert timestamp_from_key(f"backups/{NAME}.db.enc/readme.txt") is None


class TestTakenAt:
  def test_it_is_the_time_in_the_key_as_people_read_it_and_unknown_without_one(self):
    assert (taken_at(f"base/backups/platform/{NAME}_0.2.0_1.db.enc"), taken_at("base/backups/platform/latest.db.enc")) == (
        "2026-01-02 03:04 UTC", "an unknown time")


class TestIsExpired:
  cutoff = datetime(2026, 1, 10, 0, 0, 0)

  @pytest.mark.parametrize("timestamp, expired", [
      ("20260109_235959", True),
      ("20260110_000000", False),
      ("20260110_000001", False),
      ("20250101_000000", True),
  ])
  def test_timestamp_before_the_cutoff_is_expired(self, timestamp, expired):
    assert is_expired_timestamp(timestamp, self.cutoff) is expired

  @pytest.mark.parametrize("timestamp", ["", "garbage", "20261340_000000", "20260102"])
  def test_unparseable_timestamp_is_not_expired(self, timestamp):
    assert is_expired_timestamp(timestamp, self.cutoff) is False

  @pytest.mark.parametrize("base, key, expired", [
      ("base", f"base/backups/platform/20260101_000000_{ARCHIVE}_0.2.0_1.db.enc", True),
      ("base", f"base/backups/platform/20260101_000000_{ARCHIVE}_0.2.0_1.db.enc.meta.json", True),
      ("base", f"base/backups/platform/20260201_000000_{ARCHIVE}_0.2.0_1.db.enc", False),
      ("base", f"base/backups/platform/20260201_000000_{ARCHIVE}_0.2.0_1.db.enc.meta.json", False),
      ("base", f"base/backups/applications/{VOLUME}/{CONTAINER}/20260101_000000_{ARCHIVE}.tar.gz.enc", True),
      ("base", f"base/backups/applications/{VOLUME}/{CONTAINER}/20260101_000000_{ARCHIVE}.tar.gz.enc.meta.json", True),
      ("base", f"base/backups/applications/{VOLUME}/{CONTAINER}/20260201_000000_{ARCHIVE}.tar.gz.enc.meta.json", False),
      ("/", f"backups/platform/20260101_000000_{ARCHIVE}_0.2.0_1.db.enc", True),
      ("/", f"backups/applications/{VOLUME}/{CONTAINER}/20260101_000000_{ARCHIVE}.tar.gz.enc", True),
      ("base", f"base/backups/platform-copy/20260101_000000_{ARCHIVE}_0.2.0_1.db.enc", False),
      ("base", f"base/backups/platform-copy/20260101_000000_{ARCHIVE}_0.2.0_1.db.enc.meta.json", False),
      ("base", f"base/backups/platform/copy/20260101_000000_{ARCHIVE}_0.2.0_1.db.enc", False),
      ("base", f"base/backups/platform/copy/20260101_000000_{ARCHIVE}_0.2.0_1.db.enc.meta.json", False),
      ("base", f"base/backups/applications-copy/{VOLUME}/{CONTAINER}/20260101_000000_{ARCHIVE}.tar.gz.enc", False),
      ("base", f"base/backups/applications/copy/{VOLUME}/{CONTAINER}/20260101_000000_{ARCHIVE}.tar.gz.enc", False),
      ("base", f"base/backups/applications/{VOLUME}/{CONTAINER}/copy/20260101_000000_{ARCHIVE}.tar.gz.enc", False),
      ("base", f"base/backups/platform/20260101_000000_{ARCHIVE}.tar.gz.enc", False),
      ("base", f"base/backups/applications/{VOLUME}/{CONTAINER}/20260101_000000_{ARCHIVE}_0.2.0_1.db.enc", False),
      ("base", f"base/backups/platform/20260101_000000_{ARCHIVE}_0.2.0_1.db.enc.meta.json.meta.json", False),
      ("base", "base/backups/platform/20260101_000000.db.enc", False),
      ("base", "base/backups/platform/readme.txt", False),
      ("base", "base/backups/platform/readme.meta.json", False),
  ])
  def test_backup_key_is_judged_by_its_timestamp(self, base, key, expired):
    assert is_expired_backup_key(key, base, self.cutoff, self.cutoff) is expired

  @pytest.mark.parametrize("ending, expired", [("_auto.db.enc", True), ("_auto.db.enc.meta.json", True), (".db.enc", False)])
  def test_a_platform_backup_sage_took_by_itself_has_a_cutoff_of_its_own(self, ending, expired):
    key = f"base/backups/platform/20260201_000000_{ARCHIVE}_0.2.0_1{ending}"
    assert is_expired_backup_key(key, "base", self.cutoff, datetime(2026, 3, 1)) is expired


class TestMetadataKey:
  def test_sidecar_key_maps_to_its_archive_and_is_not_parsed_as_an_archive(self):
    platform = f"base/{platform_backup_key(NAME, '0.2.0', 3)}"
    volume = f"base/{volume_archive_key(VOLUME, CONTAINER, NAME)}"
    for archive in (platform, volume):
      sidecar = metadata_key(archive)
      assert is_metadata_key(sidecar) and not is_metadata_key(archive)
      assert archive_key_of(sidecar) == archive and archive_key_of(archive) == archive
      assert timestamp_from_key(sidecar) is None
      assert platform_versions(sidecar) is None
      assert parse_platform_backup(sidecar, "base") is None
      assert parse_volume_archive(sidecar, "base") is None


class TestPlatformBackupKey:
  def test_it_parses_back_under_a_base_path_and_under_the_bucket_root(self):
    key = platform_backup_key(NAME, "0.2.0", 3)
    assert parse_platform_backup(f"base/{key}", "/base/") == ("20260102_030405", "0.2.0", 3)
    assert parse_platform_backup(key, "/") == ("20260102_030405", "0.2.0", 3)
    assert parse_platform_backup(f"/{key}", "/") is None

  def test_one_sage_took_by_itself_says_so_and_parses_alike(self):
    key, automatic = platform_backup_key(NAME, "0.2.0", 3), platform_backup_key(NAME, "0.2.0", 3, automatic=True)
    assert (is_automatic(key), is_automatic(automatic)) == (False, True)
    assert parse_platform_backup(automatic, "/") == parse_platform_backup(key, "/")
    assert (platform_versions(automatic), timestamp_from_key(automatic)) == (("0.2.0", 3), "20260102_030405")

  @pytest.mark.parametrize("key", [
      f"other/backups/platform/{NAME}_0.2.0_3.db.enc",
      f"base/backups/platform-copy/{NAME}_0.2.0_3.db.enc",
      f"base/backups/platform/copy/{NAME}_0.2.0_3.db.enc",
      f"base/backups/applications/{VOLUME}/{CONTAINER}/{NAME}_0.2.0_3.db.enc",
      f"base/backups/platform/{NAME}.tar.gz.enc",
      f"base/backups/platform/{NAME}_0.2.0_3.db.enc.meta.json",
  ], ids=["another base path", "sibling folder", "nested folder", "applications prefix", "volume suffix", "sidecar"])
  def test_any_other_key_is_not_a_platform_backup(self, key):
    assert parse_platform_backup(key, "base") is None


class TestVolumeArchiveKey:
  def test_it_is_named_by_its_volume_placement_and_name_and_parses_back(self):
    volume, container = new_id(), new_id()
    key = volume_archive_key(volume, container, NAME)
    assert key == f"backups/applications/{volume}/{container}/{NAME}.v2.tar.gz.enc"
    assert parse_volume_archive(f"base/{key}", "/base/") == (volume, container, "20260102_030405")

  def test_one_made_with_the_encryption_key_itself_is_told_by_its_ending(self):
    key = volume_archive_key(VOLUME, CONTAINER, NAME)
    earlier = f"backups/applications/{VOLUME}/{CONTAINER}/{NAME}.tar.gz.enc"
    assert (under_main_key(key), under_main_key(earlier)) == (False, True)
    assert parse_volume_archive(earlier, "/") == parse_volume_archive(key, "/")
    assert parse_volume_archive(earlier.replace(".tar", ".v3.tar"), "/") is None

  def test_under_the_bucket_root_it_parses_back_without_a_leading_slash(self):
    key = volume_archive_key(VOLUME, CONTAINER, NAME)
    assert parse_volume_archive(key, "/") == (VOLUME, CONTAINER, "20260102_030405")
    assert parse_volume_archive(f"/{key}", "/") is None

  @pytest.mark.parametrize("key", [
      f"other/backups/applications/{VOLUME}/{CONTAINER}/{NAME}.tar.gz.enc",
      f"base/backups/platform/{VOLUME}/{CONTAINER}/{NAME}.tar.gz.enc",
      f"base/backups/applications/demo/web/w1/data/{NAME}.tar.gz.enc",
      f"base/backups/applications/{VOLUME}/{NAME}.tar.gz.enc",
      f"base/backups/applications/{VOLUME}/{CONTAINER}/{NAME}.tar.gz",
      f"base/backups/applications/{VOLUME}/{CONTAINER}/notes.tar.gz.enc",
      f"base/backups/applications/{VOLUME}/{CONTAINER}/20260102_030405.tar.gz.enc",
      f"base/backups/applications/ABCDEF0123456789/{CONTAINER}/{NAME}.tar.gz.enc",
  ], ids=["another base path", "the platform prefix", "a key by names", "no placement", "not encrypted", "no timestamp",
          "no archive id", "not an id"])
  def test_any_other_key_is_not_a_volume_archive(self, key):
    assert parse_volume_archive(key, "base") is None


def test_store_scope_covers_all_writes_and_archives_while_siblings_do_not_conflict():
  parts = [archive_write_scope(new_id()), archive_write_scope("platform"), archive_scope("base/backups/platform/a.db.enc"),
           archive_scope("base/backups/platform/b.db.enc")]
  assert store_scope() == "backup"
  assert all(_scope_conflict(store_scope(), part) for part in parts)
  assert not any(_scope_conflict(one, other) for index, one in enumerate(parts) for other in parts[index + 1:])
  assert archive_scope("base/backups/platform/a.db.enc") == archive_scope("base/backups/platform/a.db.enc")


class TestPlatformVersions:
  def test_a_platform_backups_key_names_the_release_and_schema_version_that_took_it(self):
    key = platform_backup_key(NAME, "0.2.0", 3)
    assert key == f"backups/platform/{NAME}_0.2.0_3.db.enc"
    assert (platform_versions(f"base/{key}"), timestamp_from_key(f"base/{key}")) == (("0.2.0", 3), "20260102_030405")

  @pytest.mark.parametrize("key", [
      f"backups/platform/{NAME}.db.enc",
      f"backups/platform/{NAME}_0.2_1.db.enc",
      f"backups/platform/{NAME}_0.2.0_.db.enc",
      "backups/platform/20260102_030405.db.enc",
      volume_archive_key(VOLUME, CONTAINER, NAME),
  ], ids=["without versions", "a short release", "no schema version", "0.1.3's form", "a volume archive"])
  def test_any_other_key_has_none_and_is_no_platform_backup(self, key):
    assert platform_versions(key) is None
    assert key.endswith(".tar.gz.enc") or timestamp_from_key(key) is None
