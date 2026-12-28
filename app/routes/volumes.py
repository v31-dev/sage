from fastapi import APIRouter, Body

from services.applications import commands
from services.applications.lookup import find_application, find_container, find_volume, selected_name
from services.applications.payload import volume_payload
from services.backups.metadata import note_from
from services.manager import Manager

router = APIRouter()


@router.post("/")
def create_volume(project: str, application: str, data: dict = Body(...)):
  return volume_payload(commands.create_volume(find_application(project, application).id, data.get("name"),
                                               data.get("path"), data.get("backup_schedule"), data.get("backup_command"),
                                               data.get("restore_command")))


@router.put("/{volume}")
def update_volume(project: str, application: str, volume: str, data: dict = Body(...)):
  return volume_payload(commands.patch_volume(find_volume(find_application(project, application).id, volume).id, data))


@router.delete("/{volume}", status_code=204)
def delete_volume(project: str, application: str, volume: str, delete_backups: bool = False):
  """The volume deleted, and optionally the deletion of its backups queued."""
  Manager().request_volume_deletion(find_volume(find_application(project, application).id, volume).id,
                                    delete_backups=delete_backups)


@router.get("/{volume}/backups/")
def list_backups(project: str, application: str, volume: str):
  return Manager().volume_backup_list(find_volume(find_application(project, application).id, volume).id)


@router.post("/{volume}/backups/")
def back_up(project: str, application: str, volume: str, data: dict | None = Body(default=None)):
  """A backup of the volume from each of the application's containers, all of them stopped."""
  owner = find_application(project, application)
  return {"task_ids": Manager().request_backup(owner.id, [find_volume(owner.id, volume).id], note=note_from(data))}


@router.post("/{volume}/backups/{backup}/restore")
def restore_backup(project: str, application: str, volume: str, backup: str, data: dict = Body(...)):
  """Any volume backup (of this volume, another application's, or an unknown volume) restored into a container of the
  application (`container`), into the volume named (`volume`, defaulting to this one)."""
  owner = find_application(project, application)
  target_name = selected_name(data, "volume", volume)
  own = find_volume(owner.id, volume)
  target = own if target_name == volume else find_volume(owner.id, target_name)
  return {"task_id": Manager().request_restore(find_container(owner.id, data.get("container")).id, backup, target.id)}
