"""A container's writes on its lifecycle: the intent of the request asked of it, which a restart resumes until the
request reaches its outcome."""
from services.db.models import Container
from services.db.writes import write
from utils.common import utcnow


def record_intent(container_id: str, intent: str, params: dict | None = None):
  """Records `intent` as what was asked of the container, with what its resume needs (`params`); a container gone is
  left as it is."""
  with write():
    Container.update(intent=intent, intent_params=params, updated_at=utcnow()).where(Container.id == container_id).execute()


def holds_intent(container_id: str, intent: str, params: dict | None = None) -> bool:
  """Whether the container's intent is still `intent` with these `params`, which tell a Deploy from any other."""
  container = Container.get_or_none(Container.id == container_id)
  return container is not None and (container.intent, container.intent_params) == (intent, params)


def settle_intent(container_id: str, intent: str, params: dict | None = None):
  """Clears the container's intent, with its params, while it is still that one (`holds_intent`); another request's
  intent, or a container gone, is left as it is."""
  with write():
    if holds_intent(container_id, intent, params):
      Container.update(intent=None, intent_params=None, updated_at=utcnow()).where(Container.id == container_id).execute()
