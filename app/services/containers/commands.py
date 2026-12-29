"""A container's writes on its lifecycle: its intent, what was last asked of it and isn't done yet, which follows the
task that does it."""
from services.applications.updates import container_changed
from services.containers.decisions import INTENTS, TAKE_OVER
from services.db.models import Container
from services.db.writes import write
from utils.common import utcnow
from utils.queue import QueuedTask


def follow_task(task: QueuedTask, status: str):
  """Keeps the intent in step with the `task` stored at `status`, in the same transaction: a Deploy, Stop or Delete sets
  it as it is accepted, over any before it, and its end clears it, a Stop's or a Delete's (`TAKE_OVER`) only once it
  completed, so a failed one is asked again. An interruption stores no end, so what was asked stands. Any other task,
  or a container gone, changes nothing."""
  intent = INTENTS.get(task.name)
  if intent is None:
    return
  container_id = task.params["container_id"]
  if status == "queued":
    params = {"task": task.task_id}
    if intent == "deploy":
      params["inputs"] = task.inputs["deploy"].content_hash
      if "build" in task.params:
        params["build"] = task.params["build"]
    Container.update(intent=intent, intent_params=params, updated_at=utcnow()).where(Container.id == container_id).execute()
  elif status == "completed" or (status in ("failed", "cancelled") and intent not in TAKE_OVER):
    container = Container.get_or_none(Container.id == container_id)
    if container is not None and (container.intent_params or {}).get("task") == task.task_id:
      _clear_intent(container)


def settle_intent(container: Container):
  """Clears the container's intent while it is still the one `container` was read with."""
  with write():
    current = Container.get_or_none(Container.id == container.id)
    if current is None or (current.intent, current.intent_params) != (container.intent, container.intent_params):
      return
    _clear_intent(current)
  container_changed(container)


def waiting_for_build(application_id: int, build_id: str) -> list[Container]:
  """The application's containers whose Deploy, asked and not done yet, runs the image of the build `build_id`."""
  return [container for container in
          Container.select().where((Container.application == application_id) & (Container.intent == "deploy"))
          if container.intent_params.get("build") == build_id]


def replace_build(application_id: int, lost: str, build_id: str):
  """Has every Deploy that waits for the build `lost` wait for `build_id` instead."""
  with write():
    containers = waiting_for_build(application_id, lost)
    for container in containers:
      Container.update(intent_params={**container.intent_params, "build": build_id}, updated_at=utcnow()).where(
          Container.id == container.id).execute()
  for container in containers:
    container_changed(container)


def _clear_intent(container: Container):
  Container.update(intent=None, intent_params=None, updated_at=utcnow()).where(Container.id == container.id).execute()
