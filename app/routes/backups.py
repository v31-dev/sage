from fastapi import APIRouter

from services.backups.payload import platform_backup
from services.manager import Manager
from services.s3 import S3

router = APIRouter()


@router.get("/")
def list_backups():
  return Manager().platform_backup_list()


@router.get("/platform_backup_status")
def get_status():
  return Manager().backup_status()


@router.post("/")
def back_up():
  """A platform backup into the configured store."""
  S3().session()  # a Conflict without S3, where the request alone skips quietly, as the schedule's does
  return {"task_id": Manager().request_platform_backup()}


@router.post("/discover")
def discover_backups():
  """Lists the backups in the configured store that the table does not hold yet, and drops those gone from it."""
  S3().session()  # a Conflict without S3, where the request alone skips quietly, as the schedule's does
  return {"task_id": Manager().request_backup_discovery()}


@router.post("/clear")
def clear_backups():
  """Deletes every backup from the configured store, then their rows."""
  return {"task_id": Manager().request_store_clear()}


@router.get("/{backup}/download")
def download_backup(backup: str):
  return Manager().backup_download_link(platform_backup(backup).id)


@router.delete("/{backup}")
def delete_backup(backup: str):
  """Queues deletion of the backup's archive, then marks it deleted; one that was not completed is marked at once."""
  return {"task_id": Manager().request_backup_deletion(platform_backup(backup).id)}


@router.post("/{backup}/restore")
def restore_backup(backup: str):
  return {"task_id": Manager().request_platform_restore(backup)}
