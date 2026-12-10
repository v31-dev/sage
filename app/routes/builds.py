from fastapi import APIRouter

from services.manager import Manager

router = APIRouter()


@router.get("/")
def get_builds():
  """Each build worker's registry and its images, and the builds queued, running and finished."""
  return Manager().builds_page()


@router.post("/{task_id}/cancel")
def cancel_build(task_id: str):
  """Cancels the build queued or running as that task: `removed` while it was queued, `cancelling` while it runs."""
  return {"outcome": Manager().cancel_build(task_id).value}
