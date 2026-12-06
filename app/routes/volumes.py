from fastapi import APIRouter, Body

from services.applications import commands
from services.applications.lookup import find_application, find_container, find_volume
from services.applications.payload import volume_payload
from services.backups.payload import volume_backup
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
def delete_volume(project: str, application: str, volume: str):
  """The volume deleted, and the deletion of its backups queued."""
  Manager().request_volume_deletion(find_volume(find_application(project, application).id, volume).id)


@router.get("/{volume}/backups/")
def list_backups(project: str, application: str, volume: str):
  return Manager().volume_backup_list(find_volume(find_application(project, application).id, volume).id)


@router.post("/{volume}/backups/")
def back_up(project: str, application: str, volume: str, data: dict | None = Body(default=None)):
  """A backup of the volume from each of the application's containers, all of them stopped."""
  if data and (unknown := set(data) - {"note"}):
    raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}.")
  owner = find_application(project, application)
  return {"task_ids": Manager().request_backup(owner.id, [find_volume(owner.id, volume).id],
                                               note=(data or {}).get("note"))}


@router.get("/{volume}/backups/{backup}/download")
def download_backup(project: str, application: str, volume: str, backup: str):
  return Manager().backup_download_link(volume_backup(find_volume(find_application(project, application).id, volume).id, backup).id)


@router.put("/{volume}/backups/{backup}")
def update_backup(project: str, application: str, volume: str, backup: str, data: dict = Body(...)):
  """Queues updating or clearing the note of a completed volume backup."""
  if unknown := set(data) - {"note"}:
    raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}.")
  if "note" not in data:
    raise ValueError("note is required.")
  return {"task_id": Manager().request_backup_note(
      volume_backup(find_volume(find_application(project, application).id, volume).id, backup).id, data["note"])}


@router.delete("/{volume}/backups/{backup}")
def delete_backup(project: str, application: str, volume: str, backup: str):
  """Queues deletion of the backup's archive, then marks it deleted; one that was not completed is marked at once."""
  return {"task_id": Manager().request_backup_deletion(
      volume_backup(find_volume(find_application(project, application).id, volume).id, backup).id)}


@router.post("/{volume}/backups/{backup}/restore")
def restore_backup(project: str, application: str, volume: str, backup: str, data: dict = Body(...)):
  """The backup restored into a container of the application (`container`), into the volume named (`volume`,
  defaulting to this one). The backup belongs to this volume, or to `source` (`project`, `application`, `volume`)
  when given."""
  owner = find_application(project, application)
  own = find_volume(owner.id, volume)
  source = data.get("source")
  if source is None:
    source_volume = own
  else:
    if not isinstance(source, dict):
      raise ValueError("Specify the source volume's project, application and volume.")
    source_volume = find_volume(find_application(source.get("project"), source.get("application")).id, source.get("volume"))
  archived = volume_backup(source_volume.id, backup)
  target = find_volume(owner.id, data.get("volume")) if data.get("volume") else own
  return {"task_id": Manager().request_restore(find_container(owner.id, data.get("container")).id, archived.id, target.id)}
