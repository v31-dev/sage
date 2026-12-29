from typing import Annotated, Literal

from fastapi import APIRouter, Body, Query

import config
from services.manager import Manager
from services.metrics.series import PERIODS
from services.workers import commands
from utils.logging import NO_ACCESS_LOG

router = APIRouter()


@router.get("/")
def list_workers():
  return Manager().worker_list()


@router.post("/")
def add_worker(data: dict = Body(...)):
  """Adds the machine of the tailnet given by its name in Tailscale or its IP (`host`) as a worker with its `subdomain`."""
  hostname, task_id = Manager().request_add_worker(data.get("host"), data.get("subdomain"))
  return {"task_id": task_id, "hostname": hostname}


@router.get("/{hostname}")
def get_worker(hostname: str):
  return Manager().worker_page(hostname)


@router.put("/{hostname}")
def update_worker(hostname: str, data: dict = Body(...)):
  """Changes what is sent of the worker's `subdomain` and whether it runs `builds`."""
  if changed := commands.update_worker(hostname, data):
    Manager().worker_edited(hostname, changed)
  return Manager().worker_page(hostname)


@router.delete("/{hostname}")
def remove_worker(hostname: str):
  return {"task_id": Manager().request_remove_worker(hostname)}


@router.post("/{hostname}/reboot")
def reboot_worker(hostname: str):
  return {"task_id": Manager().request_reboot(hostname)}


@router.post("/{hostname}/repair")
def repair_worker(hostname: str):
  """Uses the machine that has the worker's name in Tailscale now in place of the one it had."""
  return {"task_id": Manager().request_repair(hostname)}


@router.post("/{hostname}/resync")
def resync_worker(hostname: str):
  """The worker's forced setup, which writes again everything Sage keeps on it."""
  return {"task_id": Manager().request_resync(hostname)}


@router.get("/{hostname}/events")
def get_worker_events(hostname: str, after_id: int = 0,
                      limit: Annotated[int, Query(ge=1, le=config.LIST_MAX_ROWS)] = config.LIST_MAX_ROWS):
  """The newest `limit` recorded events of the worker (after the event `after_id`, if given)."""
  return Manager().worker_events(hostname, limit, after_id)


@router.post("/{hostname}/registry/cleanup")
def clean_worker_registry(hostname: str):
  """Queues cleanup of unused images and storage in a build worker's registry."""
  return {"task_id": Manager().request_worker_registry_cleanup(hostname)}


@router.delete("/{hostname}/kept-folders/{container_id}")
def delete_kept_folder(hostname: str, container_id: str):
  """Deletes the data kept on the worker of a container Sage has no entry for."""
  return {"task_id": Manager().request_kept_folder_deletion(hostname, container_id)}


@router.get("/{hostname}/metrics", openapi_extra=NO_ACCESS_LOG)  # the graphs poll it every minute
def get_metrics(hostname: str, period: Literal[tuple(PERIODS)] = "1h"):
  """The graphs of a worker, or of the manager under its own name."""
  return Manager().worker_graphs(hostname, period)
