from types import SimpleNamespace

import pytest

from services.backups.download import download_link
from services.backups.payload import platform_backups
from services.db.models import Backup, Volume
from services.s3 import S3
from tests.services.backups.test_download import Session

URL = "/api/backups"
PLATFORM_KEY = "base/backups/platform/20260102_030405_4444444444444444.db.enc"


@pytest.fixture
def platform(db):
  return Backup.create(type="platform", s3_path=PLATFORM_KEY, storage_id="s1")


@pytest.fixture
def archive(application):
  volume = Volume.create(application=application, name="data", path="/data")
  return Backup.create(type="application", s3_path=f"base/backups/applications/{volume.id}/c1/20260102_030405_4444444444444444.tar.gz.enc",
                       storage_id="s1", source_volume_id=volume.id, source_volume_name="data", application=application)


@pytest.fixture
def store(register, archive):
  store = Session(keys={PLATFORM_KEY, archive.s3_path})
  register(S3, SimpleNamespace(session=lambda: store))
  return store


class TestReads:
  def test_the_list_is_the_platforms_backups_only(self, client, platform, archive, store, manager):
    manager.answers["platform_backup_list"] = lambda: platform_backups(frozenset())
    assert [backup["id"] for backup in client.get(f"{URL}/").json()] == [platform.id]

  def test_the_status_is_the_managers(self, client, manager):
    client.get(f"{URL}/platform_backup_status")
    assert manager.called("backup_status") == [((), {})]


class TestBackupAndDiscovery:
  def test_backup_passes_optional_note_and_rejects_unknown_fields(self, client, store, manager):
    manager.answers["request_platform_backup"] = "t1"
    assert client.post(f"{URL}/").json() == {"task_id": "t1"}
    assert client.post(f"{URL}/", json={"note": "Before upgrade"}).json() == {"task_id": "t1"}
    assert manager.called("request_platform_backup") == [((), {"note": None}), ((), {"note": "Before upgrade"})]
    assert client.post(f"{URL}/", json={"extra": 1}).status_code == 400

  def test_discover_answers_its_task(self, client, store, manager):
    manager.answers["request_backup_discovery"] = "t1"
    assert client.post(f"{URL}/discover").json() == {"task_id": "t1"}
    assert manager.called("request_backup_discovery") == [((), {"required": True})]

  def test_the_look_on_workers_answers_its_task(self, client, manager):
    manager.answers["request_config_copy_discovery"] = "t1"
    assert client.post(f"{URL}/discover/workers").json() == {"task_id": "t1"}


class TestClear:
  def test_clear_requires_the_confirmed_store(self, client, manager):
    target = {"endpoint": "https://store.example.test", "bucket": "sage", "path": "/"}
    assert client.post(f"{URL}/clear").status_code == 422
    for data in ({}, {"bucket": "sage", "endpoint": target["endpoint"]}, target | {"path": None}, target | {"extra": "x"}):
      assert client.post(f"{URL}/clear", json=data).status_code == 400
    assert manager.calls == []
    assert client.post(f"{URL}/clear", json=target).json() == {"task_id": "task-1"}
    assert manager.called("request_store_clear") == [((), target)]


class TestOneBackup:
  @pytest.mark.parametrize("method, suffix", [("GET", "/download"), ("DELETE", "")])
  def test_an_old_reference_cannot_select_a_replacement(self, client, platform, manager, method, suffix):
    platform.delete_instance()
    replacement = Backup.create(type="platform", s3_path="new", storage_id="s1")
    assert replacement.id != platform.id

    assert client.request(method, f"{URL}/{platform.id}{suffix}").status_code == 404
    assert manager.calls == []

  def test_a_download_is_a_link_to_the_platform_backup(self, client, platform, store, manager):
    manager.answers["backup_download_link"] = lambda backup_id: download_link(Backup.get_by_id(backup_id))
    assert client.get(f"{URL}/{platform.id}/download").json()["url"] == "https://store.example.test/link"
    assert [link["s3_path"] for link in store.links] == [PLATFORM_KEY]
    assert manager.called("backup_download_link") == [((platform.id,), {})]

  def test_a_delete_asks_for_the_backups_deletion(self, client, platform, manager):
    assert client.delete(f"{URL}/{platform.id}").json() == {"task_id": "task-1"}
    assert manager.called("request_backup_deletion") == [((platform.id,), {})]

  def test_a_restore_asks_for_the_backup_named(self, client, platform, manager):
    assert client.post(f"{URL}/{platform.id}/restore").json() == {"task_id": "task-1"}
    assert manager.called("request_platform_restore") == [((platform.id,), {})]

  def test_a_note_update_asks_for_it_and_rejects_bad_bodies(self, client, platform, manager):
    assert client.put(f"{URL}/{platform.id}", json={"note": "Ready"}).json() == {"task_id": "task-1"}
    assert client.put(f"{URL}/{platform.id}", json={"note": None}).json() == {"task_id": "task-2"}
    assert manager.called("request_backup_note") == [((platform.id, "Ready"), {}), ((platform.id, None), {})]
    assert client.put(f"{URL}/{platform.id}", json={}).status_code == 400
    assert client.put(f"{URL}/{platform.id}", json={"note": "x", "extra": 1}).status_code == 400

  def test_a_volumes_backup_or_none_is_not_found_here_and_asks_for_nothing(self, client, archive, store, manager):
    for backup in (archive.id, "missing"):
      assert client.delete(f"{URL}/{backup}").status_code == 404
      assert client.get(f"{URL}/{backup}/download").status_code == 404
      assert client.put(f"{URL}/{backup}", json={"note": "x"}).status_code == 404
    assert manager.calls == [] and store.links == []
    assert Backup.select().count() == 1
