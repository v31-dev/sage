from fastapi import APIRouter, Body

from services.applications import commands
from services.applications.payload import global_env_payload
from services.manager import Manager

router = APIRouter()


@router.get("/")
def get_global_env():
  return global_env_payload()


@router.put("/")
def update_global_env(data: dict = Body(...)):
  global_env, changed = commands.patch_global_env(data)
  if changed:
    Manager().env_edited()
  return global_env_payload(global_env)
