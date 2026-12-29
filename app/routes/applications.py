from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Query

import config
from routes.containers import router as containers_router
from routes.files import router as files_router
from routes.volumes import router as volumes_router
from services.applications import commands
from services.applications.lookup import find_application, selected_name
from services.applications.payload import volume_payload
from services.applications.transfer import application_export
from services.logs import Logs
from services.manager import Manager
from services.metrics.series import PERIODS
from utils.logging import NO_ACCESS_LOG
from values.names import qualified_name

router = APIRouter()


@router.post("/")
def create_application(project: str, data: dict = Body(...)):
  source = {field: data[field] for field in commands.SOURCE_FIELDS if field in data}
  application = commands.create_application(project, data.get("label"), data.get("description"), source)
  return Manager().application_page(project, application.name)


@router.post("/import")
def import_application(project: str, data: dict = Body(...)):
  """A new application of the project from an export file (`file`), named from `label`."""
  application = commands.import_application(project, data.get("label"), data.get("file"))
  return Manager().application_page(project, application.name)


@router.get("/{application}")
def get_application(project: str, application: str):
  return Manager().application_page(project, application)


@router.get("/{application}/builds")
def get_application_builds(project: str, application: str):
  """The application's builds: queued, running and finished."""
  return Manager().application_builds(project, application)


@router.post("/{application}/builds/{task_id}/cancel")
def cancel_build(project: str, application: str, task_id: str):
  """Cancels the build queued or running as that task: `removed` while it was queued, `cancelling` while it runs."""
  return {"outcome": Manager().cancel_build(find_application(project, application).id, task_id).value}


@router.get("/{application}/logs", openapi_extra=NO_ACCESS_LOG)  # what the logs view loads
def get_application_logs(project: str, application: str, hostname: str = "", search: str = "",
                         from_ts: datetime | None = None, to_ts: datetime | None = None, after_id: int = 0,
                         limit: Annotated[int, Query(ge=1, le=config.LIST_MAX_ROWS)] = config.LIST_MAX_ROWS):
  """The application's lines from its containers: the newest `limit` that match (after the line `after_id`, if
  given), and whether there were more."""
  find_application(project, application)
  return Logs().query_application_lines(qualified_name(project, application), hostname=hostname, search=search,
                                        from_ts=from_ts, to_ts=to_ts, after_id=after_id, limit=limit)


@router.get("/{application}/export")
def export_application(project: str, application: str):
  return application_export(project, application)


@router.post("/{application}/clone")
def clone_application(project: str, application: str, data: dict = Body(...)):
  """A new application named from `label`, a copy of this one in the project `project`, or this one's when none is."""
  clone = commands.clone_application(project, application, selected_name(data, "project", project), data.get("label"))
  return Manager().application_page(clone.project_id, clone.name)


@router.put("/{application}")
def update_application(project: str, application: str, data: dict = Body(...)):
  application_id = find_application(project, application).id
  if changed := commands.patch_application(application_id, data):
    Manager().application_edited(application_id, changed)
    if "label" in changed:
      Manager().build_labels_changed([application_id])
  return Manager().application_page(project, application)


@router.delete("/{application}", status_code=204)
def delete_application(project: str, application: str, delete_backups: bool = False):
  """The application deleted, and optionally the deletion of its volumes' backups queued."""
  Manager().request_application_deletion(find_application(project, application).id, delete_backups=delete_backups)


@router.post("/{application}/deploy")
def deploy_all(project: str, application: str):
  return {"task_ids": Manager().request_deploy_all(find_application(project, application).id)}


@router.post("/{application}/stop")
def stop_all(project: str, application: str):
  return {"task_ids": Manager().request_stop_all(find_application(project, application).id)}


@router.post("/{application}/kept-volumes/{volume_id}")
async def add_back_volume(project: str, application: str, volume_id: str, data: dict = Body(...)):
  """A volume Sage has no entry for, whose data the application's containers keep, added to it again."""
  # On the event loop with no await, so that adding a volume back and deleting it never overlap.
  return volume_payload(Manager().add_back_volume(find_application(project, application).id, volume_id, data))


@router.delete("/{application}/kept-volumes/{volume_id}")
async def delete_kept_volume(project: str, application: str, volume_id: str, container: Annotated[list[str], Query()]):
  """Deletes the data of a volume Sage has no entry for from each of the application's containers that keeps it: those
  that the user confirmed (`container`)."""
  # On the event loop with no await, so that adding a volume back and deleting it never overlap.
  return {"task_ids": Manager().request_kept_volume_deletion(find_application(project, application).id, volume_id, container)}


@router.get("/{application}/metrics", openapi_extra=NO_ACCESS_LOG)  # the graphs poll it every minute
def get_metrics(project: str, application: str, period: Literal[tuple(PERIODS)] = "1h"):
  return Manager().application_graphs(project, application, period)


router.include_router(containers_router, prefix="/{application}/containers")
router.include_router(volumes_router, prefix="/{application}/volumes")
router.include_router(files_router, prefix="/{application}/files")
