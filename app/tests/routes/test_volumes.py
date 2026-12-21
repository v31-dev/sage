from types import SimpleNamespace

import pytest
from fastapi.encoders import jsonable_encoder

from services.applications.payload import volume_payload
from services.backups.download import download_link
from services.backups.payload import volume_backups
from services.db.models import Application, Backup, Container, Volume, Worker
from services.s3 import S3
from tests.services.backups.test_download import Session

URL = "/api/projects/demo/applications/web/volumes"


@pytest.fixture
def volume(application):
  return Volume.create(application=application, name="data", path="/data")


@pytest.fixture
def other(application):
  """Another application of the project, with a volume of the same name."""
  other = Application.create(project=application.project, name="api", label="Api")
  return Volume.create(application=other, name="data", path="/data")


def archive(volume, storage_id="s1"):
  return Backup.create(type="application", s3_path=f"base/backups/applications/{volume.id}/c1/20260102_030405_4444444444444444.tar.gz.enc",
                       storage_id=storage_id, source_volume_id=volume.id, source_volume_name=volume.name,
                       application=volume.application_id)


class TestVolumes:
  def test_a_volume_is_created_for_the_application_and_answered_with_its_payload(self, client, application):
    response = client.post(f"{URL}/", json={"name": "data", "path": "/data", "backup_schedule": {"every": "day", "hour": 3, "minute": 0},
                                            "backup_command": "pg_dump -f /data/db.sql", "restore_command": "psql -f /data/db.sql"})
    volume = Volume.get(Volume.application == application.id)
    assert response.json() == jsonable_encoder(volume_payload(volume))
    assert (volume.name, volume.path, volume.backup_schedule, volume.backup_command, volume.restore_command) == (
        "data", "/data", {"every": "day", "hour": 3, "minute": 0}, "pg_dump -f /data/db.sql", "psql -f /data/db.sql")

  def test_what_the_command_refuses_is_its_status(self, client, volume):
    assert client.post("/api/projects/demo/applications/missing/volumes/", json={"name": "x", "path": "/x"}).status_code == 404
    assert client.post(f"{URL}/", json={"name": "data", "path": "/other"}).status_code == 409
    assert client.post(f"{URL}/", json={"name": "logs", "path": "/logs", "backup_schedule": {"every": "minute"}}).status_code == 400
    assert client.post(f"{URL}/", json={"name": "logs", "path": "/logs", "restore_command": "psql"}).status_code == 400
    assert Volume.select().count() == 1

  def test_an_edit_is_written_and_answered_with_its_payload(self, client, volume):
    response = client.put(f"{URL}/data", json={"backup_schedule": {"every": "day", "hour": 3, "minute": 0}})
    assert response.json()["backup_schedule"] == Volume.get_by_id(volume.id).backup_schedule == {"every": "day", "hour": 3, "minute": 0}

  def test_a_volume_of_another_application_or_none_is_a_404(self, client, volume, other):
    assert client.put(f"{URL}/logs", json={"path": "/x"}).status_code == 404
    assert client.put("/api/projects/demo/applications/api/volumes/data", json={"path": "/moved"}).status_code == 200
    assert (Volume.get_by_id(volume.id).path, Volume.get_by_id(other.id).path) == ("/data", "/moved")

  def test_a_delete_asks_for_the_volumes_deletion_with_no_content(self, client, volume, manager):
    assert client.delete(f"{URL}/data").status_code == 204
    assert manager.called("request_volume_deletion") == [((volume.id,), {})]


class TestBackups:
  def test_the_list_is_this_volumes_backups(self, client, volume, other, register, manager):
    register(S3, SimpleNamespace(session=Session))
    manager.answers["volume_backup_list"] = lambda volume_id: volume_backups(volume_id, frozenset())
    own = archive(volume)
    archive(other)
    assert [backup["id"] for backup in client.get(f"{URL}/data/backups/").json()] == [own.id]

  def test_the_list_leaves_out_deleted_backups_and_says_each_ones_status(self, client, volume, register, manager):
    register(S3, SimpleNamespace(session=Session))
    manager.answers["volume_backup_list"] = lambda volume_id: volume_backups(volume_id, frozenset())
    failed = archive(volume)
    Backup.update(status="failed", reason="the worker can't be reached").where(Backup.id == failed.id).execute()
    deleted = archive(volume)
    Backup.update(deleted_at=deleted.created_at).where(Backup.id == deleted.id).execute()
    assert [(backup["id"], backup["status"], backup["reason"]) for backup in client.get(f"{URL}/data/backups/").json()] == [
        (failed.id, "failed", "the worker can't be reached")]

  def test_a_delete_asks_for_the_deletion_of_this_volumes_backup(self, client, volume, manager):
    backup = archive(volume)
    assert client.delete(f"{URL}/data/backups/{backup.id}").json() == {"task_id": "task-1"}
    assert manager.called("request_backup_deletion") == [((backup.id,), {})]

  def test_a_backup_asks_for_one_from_each_container_and_answers_the_tasks(self, client, application, volume, manager):
    manager.answers["request_backup"] = ["t1"]
    assert client.post(f"{URL}/data/backups/").json() == {"task_ids": ["t1"]}
    assert client.post(f"{URL}/data/backups/", json={"note": "Pre-fix"}).json() == {"task_ids": ["t1"]}
    assert manager.called("request_backup") == [
        ((application.id, [volume.id]), {"note": None}),
        ((application.id, [volume.id]), {"note": "Pre-fix"}),
    ]
    assert client.post(f"{URL}/data/backups/", json={"extra": 1}).status_code == 400

  def test_a_note_update_asks_for_it_and_rejects_bad_bodies(self, client, volume, manager):
    backup = archive(volume)
    assert client.put(f"{URL}/data/backups/{backup.id}", json={"note": "Fixed"}).json() == {"task_id": "task-1"}
    assert client.put(f"{URL}/data/backups/{backup.id}", json={"note": None}).json() == {"task_id": "task-2"}
    assert manager.called("request_backup_note") == [((backup.id, "Fixed"), {}), ((backup.id, None), {})]
    assert client.put(f"{URL}/data/backups/{backup.id}", json={}).status_code == 400
    assert client.put(f"{URL}/data/backups/{backup.id}", json={"note": "x", "extra": 1}).status_code == 400

  def test_a_download_is_a_link_to_this_volumes_backup(self, client, volume, register, manager):
    backup = archive(volume)
    store = Session(keys={backup.s3_path})
    register(S3, SimpleNamespace(session=lambda: store))
    manager.answers["backup_download_link"] = lambda backup_id: download_link(Backup.get_by_id(backup_id))
    response = client.get(f"{URL}/data/backups/{backup.id}/download")
    assert response.json()["url"] == "https://store.example.test/link"
    assert [link["s3_path"] for link in store.links] == [backup.s3_path]
    assert manager.called("backup_download_link") == [((backup.id,), {})]

  def test_a_backup_of_another_volume_or_the_platform_or_a_deleted_one_is_not_found_here(
          self, client, volume, other, register, manager):
    elsewhere = archive(other)
    platform = Backup.create(type="platform", s3_path="base/backups/platform/20260102_030405_4444444444444444.db.enc", storage_id="s1")
    store = Session(keys={elsewhere.s3_path, platform.s3_path})
    register(S3, SimpleNamespace(session=lambda: store))
    deleted = archive(volume)
    Backup.update(deleted_at=deleted.created_at).where(Backup.id == deleted.id).execute()
    for backup in (elsewhere, platform, deleted):
      assert client.get(f"{URL}/data/backups/{backup.id}/download").status_code == 404
      assert client.delete(f"{URL}/data/backups/{backup.id}").status_code == 404
      assert client.put(f"{URL}/data/backups/{backup.id}", json={"note": "x"}).status_code == 404
    assert store.links == [] and manager.calls == []


class TestRestore:
  @pytest.fixture
  def container(self, application, worker):
    return Container.create(application=application, worker=worker)

  def test_a_backup_is_restored_into_the_container_named_and_its_own_volume(self, client, volume, container, manager):
    backup = archive(volume)
    response = client.post(f"{URL}/data/backups/{backup.id}/restore", json={"container": container.id})
    assert response.json() == {"task_id": "task-1"}
    assert manager.called("request_restore") == [((container.id, backup.id, volume.id), {})]

  @pytest.mark.parametrize("target", [False, 0, {}, "", None, [], ["data"]])
  def test_an_invalid_target_does_not_queue_a_restore(self, client, volume, container, manager, target):
    response = client.post(f"{URL}/data/backups/{archive(volume).id}/restore", json={"container": container.id, "volume": target})
    assert response.status_code == 400
    assert manager.called("request_restore") == []

  def test_another_volume_of_the_application_can_be_named(self, client, application, volume, container, manager):
    logs = Volume.create(application=application, name="logs", path="/logs")
    backup = archive(volume)
    client.post(f"{URL}/data/backups/{backup.id}/restore", json={"container": container.id, "volume": "logs"})
    assert manager.called("request_restore") == [((container.id, backup.id, logs.id), {})]

  def test_a_backup_of_another_applications_volume_can_be_named_as_the_source(
          self, client, application, volume, other, container, manager):
    logs = Volume.create(application=application, name="logs", path="/logs")
    backup = archive(other)
    source = {"project": other.application.project_id, "application": other.application.name, "volume": other.name}
    assert client.post(f"{URL}/data/backups/{backup.id}/restore",
                       json={"container": container.id, "source": source}).json() == {"task_id": "task-1"}
    assert client.post(f"{URL}/data/backups/{backup.id}/restore",
                       json={"container": container.id, "volume": "logs", "source": source}).json() == {"task_id": "task-2"}
    assert manager.called("request_restore") == [((container.id, backup.id, volume.id), {}),
                                                 ((container.id, backup.id, logs.id), {})]

  def test_a_container_or_volume_not_of_the_application_or_none_is_a_404_and_asks_for_nothing(
          self, client, volume, other, container, manager):
    backup = archive(volume)
    elsewhere = Container.create(application=other.application, worker=Worker.create(hostname="w2", subdomain="blue"))
    for body in ({"container": elsewhere.id}, {}, {"container": container.id, "volume": "missing"},
                 {"container": container.id, "source": {"project": "missing", "application": "api", "volume": "data"}},
                 {"container": container.id, "source": {"project": "demo", "application": "api", "volume": "missing"}}):
      assert client.post(f"{URL}/data/backups/{backup.id}/restore", json=body).status_code == 404
    assert client.post(f"{URL}/data/backups/{backup.id}/restore",
                       json={"container": container.id, "source": "data"}).status_code == 400
    assert client.post(f"{URL}/data/backups/{archive(other).id}/restore", json={"container": container.id}).status_code == 404
    assert client.post(f"{URL}/missing/backups/{archive(other).id}/restore", json={
        "container": container.id,
        "volume": "data",
        "source": {"project": other.application.project_id, "application": other.application.name, "volume": other.name},
    }).status_code == 404
    assert manager.calls == []
