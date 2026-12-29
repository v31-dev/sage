from datetime import datetime
from types import SimpleNamespace

import pytest

from services.backups.payload import platform_backups, unknown_volume_backups, volume_backups
from services.db.models import Backup, Volume
from services.s3 import S3
from utils.errors import Conflict


@pytest.fixture(autouse=True)
def store(register):
  """The configured store, `store.identity`; None for none."""
  store = SimpleNamespace(identity="store-a")

  def session():
    if store.identity is None:
      raise Conflict("S3 is not configured.")
    return SimpleNamespace(identity=store.identity)

  register(S3, SimpleNamespace(session=session))
  return store


def backup(created_at, storage_id="store-a", **fields):
  return Backup.create(s3_path=f"k{created_at.day}", storage_id=storage_id, created_at=created_at, **fields)


def test_the_platforms_backups_are_listed_newest_first_without_the_volumes(application):
  old, new = backup(datetime(2026, 1, 1), type="platform"), backup(datetime(2026, 1, 3), type="platform")
  backup(datetime(2026, 1, 2), type="application", source_volume_id="v1", source_project_name=application.project_id,
         source_application_name=application.name)
  assert [item["id"] for item in platform_backups(frozenset())] == [new.id, old.id]


@pytest.mark.parametrize("kind", ["platform", "application"])
def test_backup_order_uses_timestamps_with_a_stable_tie_breaker(application, kind):
  fields = {"type": kind, "source_project_name": application.project_id, "source_application_name": application.name,
            "source_volume_id": "v1"}
  backup(datetime(2026, 1, 1), id="ffffffffffffffff", **fields)
  backup(datetime(2026, 1, 2), id="1111111111111111", **fields)
  backup(datetime(2026, 1, 2), id="2222222222222222", **fields)

  items = platform_backups(frozenset()) if kind == "platform" else volume_backups("v1", frozenset())

  assert [item["id"] for item in items] == ["2222222222222222", "1111111111111111", "ffffffffffffffff"]


def test_a_volumes_backups_are_found_by_its_id_whatever_it_was_named(application):
  volume = Volume.create(application=application, name="data", path="/data")
  before_rename = backup(datetime(2026, 1, 1), type="application", source_volume_id=volume.id, source_volume_name="old",
                         source_project_name=application.project_id, source_application_name=application.name)
  after = backup(datetime(2026, 1, 2), type="application", source_volume_id=volume.id, source_volume_name="data",
                 source_project_name=application.project_id, source_application_name=application.name)
  backup(datetime(2026, 1, 3), type="application", source_volume_id="another", source_volume_name="data",
         source_project_name=application.project_id, source_application_name=application.name)
  items = volume_backups(volume.id, frozenset())
  assert [(item["id"], item["source_volume_name"]) for item in items] == [(after.id, "data"), (before_rename.id, "old")]
  assert items[0]["storage_id"] == "store-a"
  assert (items[0]["source_project_name"], items[0]["source_application_name"]) == (application.project_id, application.name)


def test_unknown_volume_backups_lists_only_unconfigured_volumes(application):
  volume = Volume.create(application=application, name="data", path="/data")
  backup(datetime(2026, 1, 1), type="application", source_volume_id=volume.id, source_volume_name="data")
  unknown = backup(datetime(2026, 1, 2), type="application", source_volume_id="gone", source_volume_name="old",
                   source_project_name="p1", source_application_name="a1")
  backup(datetime(2026, 1, 3), type="platform")
  assert [item["id"] for item in unknown_volume_backups(frozenset())] == [unknown.id]


def test_only_the_configured_stores_backups_are_listed_and_none_without_a_store(application, store):
  volume = Volume.create(application=application, name="data", path="/data")
  here = [backup(datetime(2026, 1, 1), type="platform"),
          backup(datetime(2026, 1, 2), type="application", source_volume_id=volume.id)]
  backup(datetime(2026, 1, 3), "store-b", type="platform")
  backup(datetime(2026, 1, 4), "store-b", type="application", source_volume_id=volume.id)
  assert [item["id"] for item in (*platform_backups(frozenset()), *volume_backups(volume.id, frozenset()))] == [backup.id for backup in here]
  store.identity = None
  assert platform_backups(frozenset()) == [] and volume_backups(volume.id, frozenset()) == []


def test_a_platform_backup_shows_the_release_that_took_it_and_whether_it_restores(application):
  from services.db import migrations
  path = "base/backups/platform/20260102_030405_4444444444444444_{}_{}.db.enc"
  ours = Backup.create(type="platform", storage_id="store-a", s3_path=path.format("0.2.0", len(migrations.STEPS)))
  later = Backup.create(type="platform", storage_id="store-a", s3_path=path.format("9.0.0", len(migrations.STEPS) + 1))
  shown = {backup["id"]: (backup["release"], backup["schema_version"], backup["restore_refusal"]) for backup in platform_backups(frozenset())}
  assert shown == {ours.id: ("0.2.0", len(migrations.STEPS), None),
                   later.id: ("9.0.0", len(migrations.STEPS) + 1, "A backup from a later version of Sage can't be restored.")}


def test_backups_show_their_note_and_saving_note_state(application):
  volume = Volume.create(application=application, name="data", path="/data")
  backup(datetime(2026, 1, 1), type="platform", note="Before upgrade")
  vol = backup(datetime(2026, 1, 2), type="application", source_volume_id=volume.id, note="Clean")
  saving = frozenset({("store-a", vol.s3_path)})
  [plat_item] = platform_backups(frozenset(), saving)
  [vol_item] = volume_backups(volume.id, frozenset(), saving)
  assert (plat_item["note"], plat_item["saving_note"]) == ("Before upgrade", False)
  assert (vol_item["note"], vol_item["saving_note"]) == ("Clean", True)
