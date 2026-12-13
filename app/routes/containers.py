from typing import Annotated

from fastapi import APIRouter, Body, Query

import config
from services.applications import commands
from services.applications.lookup import find_application, find_container
from services.history import container_events
from services.manager import Manager

router = APIRouter()


@router.post("/")
def create_container(project: str, application: str, data: dict = Body(...)):
  container = commands.attach_container(find_application(project, application).id, data.get("worker"))
  return Manager().container_payloads([container])[0]


@router.delete("/{container}")
def delete_container(project: str, application: str, container: str, force: bool = False):
  find_container(find_application(project, application).id, container)
  return {"task_id": Manager().request_delete(container, force)}


@router.post("/{container}/deploy")
def deploy_container(project: str, application: str, container: str):
  find_container(find_application(project, application).id, container)
  return {"task_id": Manager().request_deploy(container)}


@router.post("/{container}/stop")
def stop_container(project: str, application: str, container: str):
  find_container(find_application(project, application).id, container)
  return {"task_id": Manager().request_stop(container)}


@router.get("/{container}/events")
def get_container_events(project: str, application: str, container: str,
                         limit: Annotated[int, Query(ge=1, le=config.LIST_MAX_ROWS)] = config.LIST_MAX_ROWS):
  """The newest `limit` recorded events of the container."""
  find_container(find_application(project, application).id, container)
  return container_events(container, limit)
