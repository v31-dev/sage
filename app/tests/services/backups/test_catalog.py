import itertools
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

from services.backups.catalog import CatalogPlan, CatalogRow, reconcile_catalog
from services.backups.keys import volume_archive_key
from services.backups.metadata import MISSING_METADATA, BackupMetadata, DecodedMetadata, classify_archives

CURRENT, OTHER = "aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"
VOLUME, GONE_VOLUME, CONTAINER = "1111111111111111", "2222222222222222", "3333333333333333"
PLATFORM = "base/backups/platform/20260102_030405_4444444444444444_0.2.0_1.db.enc"
ARCHIVE = f"base/{volume_archive_key(VOLUME, CONTAINER, '20260103_040506_5555555555555555')}"
STRANGER = f"base/{volume_archive_key(GONE_VOLUME, CONTAINER, '20260104_050607_6666666666666666')}"
STARTED = datetime(2026, 1, 10)
BEFORE, AFTER = STARTED - timedelta(minutes=1), STARTED + timedelta(minutes=1)
VOL_META = BackupMetadata(project="demo", application="web", volume="data", worker="w1", automatic=True, method="files")
STRANGER_META = BackupMetadata(project="old-proj", application="old-app", volume="uploads", worker="w2",
                               automatic=False, method="command", note="Keep")


def plan(platform=(), volume=(), rows=(), metadata=None):
  defaults = {PLATFORM: BackupMetadata(), ARCHIVE: VOL_META, STRANGER: STRANGER_META}
  archives = {key: DecodedMetadata(defaults[key]) if metadata is None else metadata.get(key)
              for key in set(platform) | set(volume)}
  return reconcile_catalog(CURRENT, "base", archives, dict.fromkeys(archives, 7), list(rows), STARTED)


def stored(backup_id, key, store=CURRENT, status="succeeded", deleted=False, updated_at=BEFORE, note=None, reason=None,
           source_project_name=None, source_application_name=None, source_volume_name=None, worker_hostname=None):
  return CatalogRow(backup_id, key, store, status, deleted, updated_at, note, reason, source_project_name,
                    source_application_name, source_volume_name, worker_hostname, size=7)


def test_a_listed_platform_backup_is_added_from_its_time():
  taken = datetime(2026, 1, 2, 3, 4, 5)
  assert plan(platform=[PLATFORM]) == CatalogPlan([dict(
      s3_path=PLATFORM, storage_id=CURRENT, type="platform", automatic=False, created_at=taken, slot_at=taken,
      status="succeeded", reason=None, note=None, size=7)])


def test_a_listed_volume_archive_is_added_with_its_metadata():
  taken = datetime(2026, 1, 3, 4, 5, 6)
  assert plan(volume=[ARCHIVE]).inserts == [dict(
      s3_path=ARCHIVE, storage_id=CURRENT, type="application", automatic=True, method="files", source_project_name="demo",
      source_application_name="web", source_volume_id=VOLUME, source_volume_name="data",
      container_id=CONTAINER, worker_hostname="w1", created_at=taken, slot_at=taken,
      status="succeeded", reason=None, note=None, size=7)]


def test_notes_and_metadata_are_inserted_and_reconciled_for_active_rows():
  result = plan(
      platform=[PLATFORM], volume=[ARCHIVE],
      rows=[stored("b1", PLATFORM, note="old")],
      metadata={PLATFORM: DecodedMetadata(BackupMetadata(note="new")),
                ARCHIVE: DecodedMetadata(replace(VOL_META, note="volume note"))})
  assert result.updates == {"b1": {"note": "new"}}
  assert result.inserts[0]["note"] == "volume note"


def test_a_recorded_backup_takes_how_it_was_taken_and_its_size_from_the_store():
  row = CatalogRow("b1", ARCHIVE, CURRENT, "succeeded", False, BEFORE, None, None, "demo", "web", "data", "w1")
  assert plan(volume=[ARCHIVE], rows=[row]).updates == {"b1": {"automatic": True, "method": "files", "size": 7}}


def test_missing_sidecar_marks_corrupted_and_fixing_it_heals_back_to_succeeded():
  corrupted = plan(platform=[PLATFORM], rows=[stored("b1", PLATFORM, note="old")],
                   metadata={PLATFORM: DecodedMetadata(None, MISSING_METADATA)})
  assert corrupted.updates == {"b1": {"status": "corrupted", "reason": MISSING_METADATA, "note": None}}
  healed = plan(platform=[PLATFORM], rows=[stored("b1", PLATFORM, status="corrupted", reason=MISSING_METADATA)],
                metadata={PLATFORM: DecodedMetadata(BackupMetadata(note="Fixed"))})
  assert healed.updates == {"b1": {"status": "succeeded", "reason": None, "note": "Fixed"}}
  # Unread sidecar (transient error) preserves existing row as-is.
  assert plan(platform=[PLATFORM], rows=[stored("b1", PLATFORM, note="old")], metadata={}).updates == {}


def test_listed_archives_reconcile_even_after_failure_unless_deleted():
  assert plan(platform=[PLATFORM], rows=[stored("b1", PLATFORM, status="running", note="stale")],
              metadata={PLATFORM: DecodedMetadata(BackupMetadata(note=None))}) == CatalogPlan(
      updates={"b1": {"status": "succeeded", "note": None}})
  assert plan(platform=[PLATFORM], rows=[stored("b1", PLATFORM, deleted=True, note="old")],
              metadata={PLATFORM: DecodedMetadata(BackupMetadata(note="new"))}).updates == {}
  assert plan(platform=[PLATFORM], rows=[stored("b1", PLATFORM, status="failed", note="old")],
              metadata={PLATFORM: DecodedMetadata(BackupMetadata(note="new"))}).updates == {"b1": {"status": "succeeded", "note": "new"}}


def test_an_archive_of_an_unknown_volume_is_added_with_its_origin_metadata():
  taken = datetime(2026, 1, 4, 5, 6, 7)
  result = plan(volume=[STRANGER], metadata={STRANGER: DecodedMetadata(STRANGER_META)})
  assert result == CatalogPlan(inserts=[dict(
      s3_path=STRANGER, storage_id=CURRENT, type="application", automatic=False, method="command",
      source_project_name="old-proj", source_application_name="old-app", source_volume_id=GONE_VOLUME,
      source_volume_name="uploads", container_id=CONTAINER, worker_hostname="w2",
      created_at=taken, slot_at=taken, status="succeeded", reason=None, note="Keep", size=7)])


def test_corrupted_new_archive_is_inserted_as_corrupted():
  result = plan(volume=[STRANGER], metadata={STRANGER: DecodedMetadata(None, MISSING_METADATA)})
  assert len(result.inserts) == 1
  assert result.inserts[0]["status"] == "corrupted"
  assert result.inserts[0]["reason"] == MISSING_METADATA
  assert result.inserts[0]["source_volume_id"] == GONE_VOLUME


async def test_keys_that_are_not_backups_are_skipped():
  store = SimpleNamespace(target=SimpleNamespace(path="base"))
  assert await classify_archives(store, {"base/backups/platform/readme.txt", "base/backups/applications/demo/web/w1/data/x.tar.gz.enc"}) == {}


async def test_archive_copies_outside_the_configured_folders_are_ignored_and_stray_rows_dropped():
  store = SimpleNamespace(target=SimpleNamespace(path="base"))
  sibling = PLATFORM.replace("/platform/", "/platform-copy/")
  archives = await classify_archives(store, {
      sibling, PLATFORM.replace("/platform/", "/platform/copy/"),
      ARCHIVE.replace("/applications/", "/applications-copy/"), ARCHIVE.replace("/applications/", "/applications/copy/")})
  assert archives == {}
  assert reconcile_catalog(CURRENT, "base", archives, {}, [stored("b1", sibling)], STARTED) == CatalogPlan(deletes=["b1"])


def test_a_recorded_backup_still_listed_stays():
  assert plan(platform=[PLATFORM], rows=[stored("b1", PLATFORM)]) == CatalogPlan()


def test_a_recorded_backup_whose_object_is_gone_is_dropped():
  assert plan(rows=[stored("b1", PLATFORM)]) == CatalogPlan(deletes=["b1"])
  assert plan(rows=[stored("b1", PLATFORM, status="corrupted", reason=MISSING_METADATA)]) == CatalogPlan(deletes=["b1"])


def test_a_backup_that_was_not_completed_stays_without_its_object():
  rows = [stored(f"b{index}", PLATFORM, status=status) for index, status in enumerate(("failed", "cancelled", "interrupted"))]
  assert plan(rows=rows) == CatalogPlan()


def test_a_deleted_backup_stays_and_its_leftover_object_is_not_added_again():
  assert plan(platform=[PLATFORM], rows=[stored("b1", PLATFORM, deleted=True)]) == CatalogPlan()
  assert plan(rows=[stored("b1", PLATFORM, deleted=True)]) == CatalogPlan()


def test_a_backup_an_earlier_run_left_unfinished_is_settled_by_its_object():
  assert plan(platform=[PLATFORM], rows=[stored("b1", PLATFORM, status="running")]) == CatalogPlan(
      updates={"b1": {"status": "succeeded"}})
  assert plan(rows=[stored("b1", PLATFORM, status="running")]) == CatalogPlan(
      updates={"b1": {"status": "interrupted"}})


def test_a_backup_this_run_is_taking_is_left_alone():
  assert plan(rows=[stored("b1", PLATFORM, status="running", updated_at=AFTER)]) == CatalogPlan()
  assert plan(platform=[PLATFORM], rows=[stored("b1", PLATFORM, status="running", updated_at=AFTER)]) == CatalogPlan()


def test_a_backup_of_another_store_is_dropped_even_where_the_same_key_is_listed_here():
  """Item 29: the same key in two stores is two backups; a row of the old store never stands for the new one's."""
  result = plan(platform=[PLATFORM], rows=[stored("b1", PLATFORM, OTHER)])
  assert result.deletes == ["b1"]
  assert [row["storage_id"] for row in result.inserts] == [CURRENT]


def test_a_backup_of_another_store_is_dropped_whatever_its_status():
  rows = [stored(status, PLATFORM, OTHER, status=status, deleted=status == "failed")
          for status in ("running", "succeeded", "failed", "cancelled", "interrupted", "corrupted")]
  rows.append(stored("running-after", PLATFORM, OTHER, status="running", updated_at=AFTER))
  assert sorted(plan(rows=rows).deletes) == sorted(row.id for row in rows)


def test_applying_any_plan_records_each_listed_backup_once_and_keeps_every_record_of_one_not_completed():
  listings = [PLATFORM, ARCHIVE, STRANGER]
  states = [None, ("succeeded", False), ("succeeded", True), ("failed", False), ("running", False)]
  for listed, held_states, store in itertools.product(
          itertools.product((False, True), repeat=3), itertools.product(states, repeat=3), (CURRENT, OTHER)):
    keys = {key for key, present in zip(listings, listed) if present}
    held = [stored(f"b{index}", key, CURRENT if index else store, *state)
            for index, (key, state) in enumerate(zip(listings, held_states)) if state is not None]
    result = plan(keys & {PLATFORM}, keys - {PLATFORM}, held)

    after = [(row.s3_path, result.updates.get(row.id, {}).get("status", row.status), row.deleted) for row in held
             if row.storage_id == CURRENT and row.id not in result.deletes]
    after += [(row["s3_path"], row["status"], False) for row in result.inserts]
    recorded = [key for key, _, _ in after]
    assert sorted(recorded) == sorted(set(recorded)), (keys, held)
    assert keys <= set(recorded), (keys, held)
    assert all(key in keys for key, status, deleted in after if status == "succeeded" and not deleted), (keys, held)
    assert not any(status == "running" for _, status, _ in after), (keys, held)
    assert all(row.id not in result.deletes for row in held
               if row.storage_id == CURRENT and (row.status != "succeeded" or row.deleted)), (keys, held)
    assert all(row.id in result.deletes for row in held if row.storage_id != CURRENT), (keys, held)
