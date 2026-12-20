from fastapi import APIRouter, Body

from services.applications import commands
from services.applications.lookup import find_application, find_file
from services.applications.payload import file_payload

router = APIRouter()


@router.post("/")
def create_file(project: str, application: str, data: dict = Body(...)):
  return file_payload(commands.create_file(find_application(project, application).id, data.get("path"),
                                           data.get("content", "")))


@router.put("/{file}")
def update_file(project: str, application: str, file: str, data: dict = Body(...)):
  return file_payload(commands.patch_file(find_file(find_application(project, application).id, file).id, data))


@router.delete("/{file}", status_code=204)
def delete_file(project: str, application: str, file: str):
  commands.delete_file(find_file(find_application(project, application).id, file).id)
