from fastapi import APIRouter, Body

from services.applications import commands
from services.applications.payload import global_env_payload

router = APIRouter()


@router.get("/")
def get_global_env():
  return global_env_payload()


@router.put("/")
def update_global_env(data: dict = Body(...)):
  return global_env_payload(commands.patch_global_env(data))
