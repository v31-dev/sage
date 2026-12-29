import logging
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

from peewee import SQL, NodeList
from playhouse.shortcuts import model_to_dict

import config
from services.builds.commands import purge_builds
from services.containers.commands import follow_task
from services.containers.record import Operation
from services.db.database import HISTORY
from services.db.models import TASK_ENDED, TASK_OPEN, Container, ContainerEvent, Task, Worker, WorkerEvent
from services.db.writes import write
from services.updates import UpdateFeed, Updates
from utils.common import utcnow
from utils.db import like_literal, unwritable
from utils.logging import task_id, task_times
from utils.queue import QueuedTask
from values.names import qualified_name

logger = logging.getLogger(__name__)


def record_container_event(container: Container, action: str, transition: str, operation: Operation | None = None,
                           reason: dict | None = None, dedupe_key: str | None = None, task: str | None = None) -> bool:
  """Appends what happened to the container, with its `task` (`_event_task` when not given) and the operation it happened
  to, whose details it names under its own `reason`, and sends it to the container's events feed; False when an event
  with `dedupe_key` is already recorded, or an observed one can't be (`_append`)."""
  application = container.application
  details = operation.details if operation is not None else None
  recorded = _append(transition, ContainerEvent.insert(
      container=container.id, subject_id=container.id, action=action, transition=transition,
      operation_id=operation.id if operation is not None else None,
      reason={**details, **(reason or {})} if details else reason, task_id=task or _event_task(transition), dedupe_key=dedupe_key,
      application_name=qualified_name(application.project_id, application.name), worker_hostname=container.worker_id,
  ).on_conflict_ignore().returning(ContainerEvent))
  if recorded:
    Updates().publish(UpdateFeed.CONTAINER_EVENTS, _with_task_times(recorded, _running_task()), container.id)
  return bool(recorded)


def record_worker_event(hostname: str, action: str, transition: str, operation_id: str | None = None,
                        reason: dict | None = None, dedupe_key: str | None = None) -> bool:
  """Appends what happened to the worker, linked to its row when it has one, with its task (`_event_task`), and sends it
  to the worker's events feed; False when an event with `dedupe_key` is already recorded, or an observed one can't be
  (`_append`)."""
  recorded = _append(transition, WorkerEvent.insert(
      worker=Worker.select(Worker.hostname).where(Worker.hostname == hostname).scalar(), subject_id=hostname,
      action=action, transition=transition, operation_id=operation_id, reason=reason,
      task_id=_event_task(transition), dedupe_key=dedupe_key,
  ).on_conflict_ignore().returning(WorkerEvent))
  if recorded:
    Updates().publish(UpdateFeed.WORKER_EVENTS, _with_task_times(recorded, _running_task()), hostname)
  return bool(recorded)


def _append(transition: str, insert) -> list:
  """The event's row, none when it is already recorded. An observation the database can't take is left out: what was
  seen has changed all the same, and a check that failed for it would tell of it again."""
  try:
    return list(insert.execute())
  except Exception as error:
    if transition != "observed" or (message := unwritable(error)) is None:
      raise
    logger.error(f"An observed change is left out of the history: {message}")
    return []


def _event_task(transition: str) -> str | None:
  """The task an event is a step of: the running one, but none for an observation, which whatever task checked the
  state only happened to notice."""
  return None if transition == "observed" else task_id.get() or None


def _running_task() -> list[dict]:
  """The running task, with its times, as the queue lists it; none outside a task."""
  times = task_times.get()
  return [{"task_id": task_id.get(), **times}] if times is not None and task_id.get() else []


def _event_payload(event: ContainerEvent | WorkerEvent) -> dict:
  return {
      "id": event.id,
      "action": event.action,
      "transition": event.transition,
      "operation_id": event.operation_id,
      "reason": event.reason,
      "task_id": event.task_id,
      "created_at": event.created_at,
  }


def _with_task_times(events: list[ContainerEvent] | list[WorkerEvent], live_tasks: Iterable[dict]) -> list[dict]:
  """The events' payloads, each with its task's times: from `live_tasks` (the queue's running and queued tasks) while
  it has not finished, from the Task table once it has (no end for an interrupted one, whose end nobody knows), and none
  for an event without a task or once it is purged."""
  task_ids = {event.task_id for event in events if event.task_id}
  times = {task["task_id"]: {"queued_at": task["queued_at"], "started_at": task["started_at"], "finished_at": None}
           for task in live_tasks if task["task_id"] in task_ids}
  finished = task_ids - times.keys()
  if finished:
    rows = (Task.select(Task.task_id, Task.created_at, Task.started_at, Task.finished_at, Task.status)
            .where(Task.task_id.in_(finished)))
    times.update({row.task_id: {"queued_at": row.created_at, "started_at": row.started_at,
                                "finished_at": row.finished_at if row.status != "interrupted" else None} for row in rows})
  return [{**_event_payload(event), "task": times.get(event.task_id)} for event in events]


def container_events(container_id: str, live_tasks: Iterable[dict] = (), limit: int | None = None,
                     after_id: int = 0) -> list[dict]:
  """The newest `limit` (`LIST_MAX_ROWS` when not given) recorded events of `container_id` (after the event `after_id`,
  if given), newest first, each with its task's times."""
  rows = (ContainerEvent.select().where((ContainerEvent.container == container_id) & (ContainerEvent.id > after_id))
          .order_by(ContainerEvent.id.desc()).limit(config.LIST_MAX_ROWS if limit is None else limit))
  return _with_task_times(list(rows), live_tasks)


def worker_events(hostname: str, live_tasks: Iterable[dict] = (), limit: int | None = None,
                  after_id: int = 0) -> list[dict]:
  """The newest `limit` (`LIST_MAX_ROWS` when not given) recorded events of `hostname` (including before/after its
  row existed; after the event `after_id`, if given), newest first, each with its task's times."""
  rows = (WorkerEvent.select().where((WorkerEvent.subject_id == hostname) & (WorkerEvent.id > after_id))
          .order_by(WorkerEvent.id.desc()).limit(config.LIST_MAX_ROWS if limit is None else limit))
  return _with_task_times(list(rows), live_tasks)


def purge_history(days: int | None = None) -> int:
  """Deletes the history (container and worker events, notifications, ended tasks, and the builds that ended without an
  image) older than `days` (`RETENTION_DAYS` when not given), and returns how many rows."""
  days = config.RETENTION_DAYS if days is None else days
  before = utcnow() - timedelta(days=days)
  removed = sum(model.delete().where(model.created_at < before).execute() for model in HISTORY if model is not Task)
  removed += Task.delete().where((Task.created_at < before) & Task.finished_at.is_null(False)).execute() + purge_builds(before)
  logger.info(f"Removed {removed} history rows older than {days} days.")
  return removed


def save_tasks(changes: list[tuple[QueuedTask, str]]) -> list[dict]:
  """Stores each task at its status, with the intent of its container (`follow_task`), in one transaction, and returns
  the rows of those that ended by it. A row that ended never changes again, and one that is missing is added, whatever
  the status: an earlier step may not have been stored."""
  ended = []
  with write():
    for task, status in changes:
      now = utcnow()
      progress = {"status": status, "started_at": task.started_at, "finished_at": None if status in TASK_OPEN else now, "updated_at": now}
      rows = list(Task.insert(
          task_id=task.task_id, name=task.name, scopes=sorted(task.scopes), params=task.params, labels=task.labels,
          executor=task.executor, created_at=task.queued_at, **progress,
      ).on_conflict(conflict_target=[Task.task_id], update=progress, where=Task.finished_at.is_null()).returning(Task).execute())
      ended += [model_to_dict(row, recurse=False) for row in rows if row.finished_at is not None]
      follow_task(task, status)
  return ended


def interrupt_tasks(held: set[str]) -> list[dict]:
  """Ends every open task as interrupted, but those `held`, and returns their rows. Their end is now, when it was found."""
  # Read first: nearly every look finds none, and needn't take the write lock. One that ends meanwhile stays as it ended.
  lost = [task_id for (task_id,) in Task.select(Task.task_id).where(Task.finished_at.is_null()).tuples() if task_id not in held]
  if not lost:
    return []
  now = utcnow()
  with write():
    rows = (Task.update(status="interrupted", finished_at=now, updated_at=now)
            .where(Task.task_id.in_(lost) & Task.finished_at.is_null()).returning(Task).execute())
    return [model_to_dict(row, recurse=False) for row in rows]


def _naive_utc(value: datetime) -> datetime:
  """A time as the naive UTC the database keeps."""
  return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo is not None else value


def _in_scope(scope: str):
  """A task with a scope that matches `scope` or is one of its children (`app` matches `app:demo-web`), where `*`
  matches any characters and case does not matter (`app:test*` matches `app:test-nginx`)."""
  pattern = "%".join(like_literal(part) for part in scope.split("*"))
  return NodeList((SQL("EXISTS (SELECT 1 FROM json_each("), Task.scopes,
                   SQL(") WHERE value LIKE ? ESCAPE '\\' OR value LIKE ? ESCAPE '\\')", (pattern, f"{pattern}:%"))), glue="")


def _labelled(text: str):
  """A task with a label that holds `text`, in any case (`web` matches the application `shop / web`)."""
  return NodeList((SQL("EXISTS (SELECT 1 FROM json_each("), Task.labels,
                   SQL(") WHERE value LIKE ? ESCAPE '\\')", (f"%{like_literal(text)}%",))), glue="")


def task_history(name: str = "", scope: str = "", label: str = "", executor: str = "", status: str = "",
                 from_ts: datetime | None = None, to_ts: datetime | None = None,
                 limit: int | None = None) -> dict:
  """The ended tasks stored, newest finished first: the newest `limit` (`LIST_MAX_ROWS` when not
  given) and how many match. A name,
  an executor and a status match exactly, a scope as `_in_scope` says, a label as `_labelled` says, and a window
  holds a task active at any point in it, from queued to finished."""
  query = Task.select().where(Task.finished_at.is_null(False))
  if name:
    query = query.where(Task.name == name)
  if scope:
    query = query.where(_in_scope(scope))
  if label:
    query = query.where(_labelled(label))
  if executor:
    query = query.where(Task.executor == executor)
  if status:
    query = query.where(Task.status == status)
  if from_ts:
    query = query.where(Task.finished_at >= _naive_utc(from_ts))
  if to_ts:
    query = query.where(Task.created_at <= _naive_utc(to_ts))
  newest = query.order_by(Task.finished_at.desc(), Task.task_id.desc()).limit(config.LIST_MAX_ROWS if limit is None else limit)
  return {"tasks": list(newest.dicts()), "total": query.count()}


def task_history_filters(names: Iterable[str] = (), executors: Iterable[str] = ()) -> dict:
  """The choices of the history's filters: the `names` and `executors` given with those stored, and the statuses
  a task ends with."""
  def stored(field, given):
    return sorted({*given, *(value for (value,) in Task.select(field).distinct().tuples())})

  return {"names": stored(Task.name, names), "executors": stored(Task.executor, executors),
          "statuses": list(TASK_ENDED)}
