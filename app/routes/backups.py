from fastapi import APIRouter, Body

from services.backups.metadata import note_from
from services.backups.payload import platform_backup
from services.manager import Manager
from utils.api import CHANGES
from utils.errors import Conflict

router = APIRouter()


@router.get("/")
def list_backups():
  return Manager().platform_backup_list()


@router.get("/platform_backup_status")
def get_status():
  return Manager().backup_status()


@router.post("/")
def back_up(data: dict | None = Body(default=None)):
  """A platform backup into the configured store."""
  return {"task_id": Manager().request_platform_backup(note=note_from(data))}


@router.post("/discover")
def discover_backups():
  """Lists the backups in the configured store that the table does not hold yet, and drops those gone from it."""
  return {"task_id": Manager().request_backup_discovery(required=True)}


@router.post("/discover/workers")
def discover_config_copies():
  """Looks on the tailnet's machines for the copies of the platform's configuration a Sage keeps on its workers."""
  return {"task_id": Manager().request_config_copy_discovery()}


@router.post("/clear")
def clear_backups(data: dict = Body(...)):
  """Deletes every backup from the confirmed store, then their rows."""
  if data.keys() != {"endpoint", "bucket", "path"} or not all(isinstance(value, str) for value in data.values()):
    raise ValueError("The S3 endpoint, bucket and base path are required.")
  return {"task_id": Manager().request_store_clear(**data)}


@router.get("/{backup}/download")
def download_backup(backup: str):
  return Manager().backup_download_link(platform_backup(backup).id)


@router.put("/{backup}")
def update_backup(backup: str, data: dict = Body(...)):
  """Queues updating or clearing the note of a completed platform backup."""
  return {"task_id": Manager().request_backup_note(platform_backup(backup).id, note_from(data, required=True))}


@router.delete("/{backup}")
def delete_backup(backup: str):
  """Queues deletion of the backup's archive, then marks it deleted; one that was not completed is marked at once."""
  return {"task_id": Manager().request_backup_deletion(platform_backup(backup).id)}


@router.post("/{backup}/restore")
async def restore_backup(backup: str):
  # On the event loop with no await before `add_restore`, so no other change can slip in between the check and restoring.
  if CHANGES.count > 1:
    raise Conflict("Another change is in progress.")
  return {"task_id": Manager().request_platform_restore(backup)}
