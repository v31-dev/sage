import logging
import os
import re
import sys
import threading
import uuid
from collections.abc import Callable, Iterable
from contextvars import ContextVar

from starlette.routing import compile_path

LOG_FORMAT = "[%(asctime)s] [%(levelname)-8s] [%(name)-19s] [%(task_id)s] %(message)s"
task_id = ContextVar("task_id", default="")


class TaskLines:
  """Where the lines of a queued task are written, under its id, in the order they were logged. A quiet task's are
  held until it fails, then written; dropped with it if it succeeds."""

  def __init__(self, task_id: str, quiet: bool):
    self.task_id = task_id
    self.quiet = quiet
    self.held: list[Callable[[], None]] = []
    self._lock = threading.Lock()

  def write(self, write: Callable[[], None]):
    with self._lock:
      if self.quiet:
        self.held.append(write)
      else:
        write()

  def release(self):
    """Write what was held, and every later line as it comes."""
    with self._lock:
      self.quiet = False
      held, self.held = self.held, []
      for write in held:
        write()


# The task whose log a line goes to: set while a queued task runs, and by the queue around the line of a task it removed
# before it started; a request's own lines are not a task's. `task_id` stays the task the code runs in.
task_lines: ContextVar[TaskLines | None] = ContextVar("task_lines", default=None)
# The running task's times beside its id: when it was queued and when it started.
task_times: ContextVar[dict | None] = ContextVar("task_times", default=None)


def new_task_id():
  return str(uuid.uuid4())[:8]


class TaskIdFilter(logging.Filter):
  """Gives each record the id of the task whose log it goes to, else of the task it is logged in, for the stdout
  format."""

  def filter(self, record):
    lines = task_lines.get()
    record.task_id = lines.task_id if lines is not None else task_id.get()
    return True


class TaskFailed(Exception):
  """Raise to mark a task as failed without printing a traceback."""
  pass


# The mark of a route whose requests the access log leaves out, one asked every few seconds or more:
# `@router.get(path, openapi_extra=NO_ACCESS_LOG)`.
NO_ACCESS_LOG = {"x-no-access-log": True}


def unlogged_paths(apps: Iterable, prefixes: Iterable[str] = ()) -> list[re.Pattern]:
  """The paths the access log leaves out: those of the routes of `apps` marked with `NO_ACCESS_LOG`, read from the
  apps' OpenAPI description (which lists the routes of every router they include), and those under each of
  `prefixes`."""
  marked = [path for app in apps for path, operations in app.openapi()["paths"].items()
            if any(operation.get("x-no-access-log") for operation in operations.values())]
  return ([compile_path(path)[0] for path in marked]
          + [re.compile(f"^{re.escape(prefix)}(/.*)?$") for prefix in prefixes])


class AccessLogFilter(logging.Filter):
  """Leaves out of uvicorn's access log the requests whose path is one of `paths`."""

  def __init__(self, paths: list[re.Pattern]):
    super().__init__()
    self.paths = paths

  def filter(self, record):
    # uvicorn's access line: the client, the method, the path with its query, the HTTP version and the status.
    if not isinstance(record.args, tuple) or len(record.args) < 3:
      return True
    path = str(record.args[2]).partition("?")[0]
    return not any(pattern.match(path) for pattern in self.paths)


def get_log_level() -> int:
  name = (os.getenv("LOG_LEVEL") or "INFO").strip().upper()
  return logging.getLevelNamesMapping().get(name, logging.INFO)


def setup_logger(unlogged: list[re.Pattern]):
  """Every line to stdout, with its task's id; the access log without the requests to the `unlogged` paths."""
  handler = logging.StreamHandler(sys.stdout)
  handler.setFormatter(logging.Formatter(LOG_FORMAT))
  # Filter on the handler runs once for every record it processes,
  # covering propagated child-logger records that bypass parent logger filters.
  handler.addFilter(TaskIdFilter())

  root_logger = logging.getLogger()
  root_logger.setLevel(get_log_level())
  root_logger.handlers.clear()
  root_logger.addHandler(handler)

  logging.getLogger("httpx").setLevel(logging.WARNING)
  logging.getLogger("asyncssh").setLevel(logging.WARNING)
  # APScheduler logs every job run at INFO; keep only warnings/errors (missed
  # runs, job exceptions) so the 1s dispatch tick doesn't flood the logs.
  logging.getLogger("apscheduler").setLevel(logging.WARNING)
  logging.getLogger("uvicorn.access").addFilter(AccessLogFilter(unlogged))
