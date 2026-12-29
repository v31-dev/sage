from typing import Annotated

from fastapi import APIRouter, Body, Query

from routes.applications import router as applications_router
from services.applications import commands
from services.applications.payload import project_payload
from services.applications.transfer import project_export
from services.manager import Manager

router = APIRouter()


@router.get("/")
def list_projects():
  return Manager().project_pages()


@router.post("/")
def create_project(data: dict = Body(...)):
  return project_payload(commands.create_project(data.get("label"), data.get("description")))


@router.post("/import")
def import_project(data: dict = Body(...)):
  """A new project from an export file (`file`), named from `label`."""
  return project_payload(commands.import_project(data.get("label"), data.get("file")))


@router.post("/{project}/clone")
def clone_project(project: str, data: dict = Body(...)):
  """A new project named from `label`, a copy of this one with the applications named (`applications`), or all of
  them when none is."""
  return project_payload(commands.clone_project(project, data.get("label"), data.get("applications", [])))


@router.get("/{project}")
def get_project(project: str):
  return Manager().project_page(project)


@router.put("/{project}")
def update_project(project: str, data: dict = Body(...)):
  updated, changed = commands.patch_project(project, data)
  if changed:
    Manager().project_edited(updated.name, changed)
    if "env" in changed:
      Manager().env_edited(updated.name)
  return project_payload(updated)


@router.get("/{project}/export")
def export_project(project: str, applications: Annotated[list[str] | None, Query()] = None):
  """The project's export file, with the applications named, or all of them when none is."""
  return project_export(project, applications or [])


@router.delete("/{project}", status_code=204)
def delete_project(project: str):
  commands.delete_project(project)


router.include_router(applications_router, prefix="/{project}/applications")
