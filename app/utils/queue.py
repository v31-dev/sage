import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from inspect import iscoroutinefunction
from threading import Lock
from typing import Callable

from utils.common import utcnow
from utils.executor import active_executor, run_in_executor_with_context
from utils.logging import TaskFailed, TaskLines, new_task_id, task_id, task_lines

logger = logging.getLogger(__name__)


def _is_ancestor_or_equal(a: str, b: str) -> bool:
  # True when scope `a` covers `b`: the same scope, or an ancestor of it in the ":"-delimited hierarchy.
  return b == a or b.startswith(a + ":")


def _scope_conflict(a: str, b: str) -> bool:
  # Two scopes conflict when one covers the other: "worker:w1" conflicts with
  # "worker:w1:stack" and with itself; "worker:w1:stack" and
  # "worker:w1:discovery" are siblings and do not conflict.
  return _is_ancestor_or_equal(a, b) or _is_ancestor_or_equal(b, a)


def _scopes_conflict(a: frozenset[str], b: frozenset[str]) -> bool:
  return any(_scope_conflict(sa, sb) for sa in a for sb in b)


class OnConflict(Enum):
  """How add_task admits a task when a task with the same key is pending or running.

  Admission decides whether a request queues a task. It is separate from mutual exclusion: the dispatcher always
  serializes conflicting scopes, so a queued task waits for its scopes to free. DEDUP, REPLACE and REVISE compare
  keys, never scopes; QUEUE ignores the key (every request runs).
  """
  DEDUP = "dedup"      # a pending or running task with the key is the request's task; else enqueue
  QUEUE = "queue"      # always enqueue
  REPLACE = "replace"  # supersede the pending tasks with the key (latest wins), then enqueue
  REVISE = "revise"    # busy while a task with the key runs; else supersede the pending ones and enqueue


class QueueState(Enum):
  """Whether the dispatcher starts tasks. Paused is like one long task holding every
  scope: tasks still queue (admission is unchanged, so DEDUP/REPLACE keep recurring work
  to one pending copy) and start on resume. Restoring refuses every request: the tasks
  queued before the restore start as usual, and the restore once nothing runs or waits
  (see `request_restore`). Stopping is final: nothing new starts or queues. In memory
  only, so a restart comes back running."""
  RUNNING = "running"
  PAUSED = "paused"
  RESTORING = "restoring"
  STOPPING = "stopping"


@dataclass(frozen=True)
class QueuedTask:
  name: str                     # what it does, shown and recorded
  key: tuple[str, ...]          # what its request competes for (see add_task)
  scopes: frozenset[str]
  task: Callable
  executor: str                 # key into TaskQueue executors
  params: dict = field(default_factory=dict)  # JSON-safe arguments of `task`, recorded and shown
  inputs: dict = field(default_factory=dict)  # arguments of `task` that are never recorded or shown
  labels: dict = field(default_factory=dict)  # what people call its subjects, as they were named when it was queued
  task_id: str | None = None
  quiet: bool = False           # recorded and its lines kept only on failure (housekeeping)
  held: bool = False            # queued, not to start until its request's `on_admit` returns
  on_withdrawn: Callable[[], None] | None = None  # called once if it leaves the queue without starting
  queued_at: datetime = field(default_factory=utcnow)
  started_at: datetime | None = None
  lines: TaskLines | None = None  # from its start: where its lines go, and what tells this run apart


class Outcome(Enum):
  ACCEPTED = "accepted"   # queued as a new task
  EXISTING = "existing"   # a pending or running task with its key does it
  BUSY = "busy"           # not queued (REVISE): a task with its key is running
  BLOCKED = "blocked"     # not queued: a task with a key it is refused by is pending or running
  REFUSED = "refused"     # not queued: the queue is stopping or restoring, or a restore while it is not running


@dataclass(frozen=True)
class Admission:
  """What `admit` decides for a new task. Accepted: `task` is what to queue at the end, once the `superseded` (those
  with its key, then those it clears) are removed. Existing: `task` is the pending or running one with its key, made
  visible when `reveal`; `cancelling` are the running ones to cancel. Busy: `task` is the running one with its key.
  Blocked: `task` is the pending or running one whose key starts with `blocked_by`. Refused: recorded as cancelled when
  `cancelled`."""
  outcome: Outcome
  task: QueuedTask | None = None
  superseded: tuple[QueuedTask, ...] = ()
  blocked_by: tuple[str, ...] | None = None
  cancelling: tuple[QueuedTask, ...] = ()
  reveal: bool = False
  cancelled: bool = False


@dataclass(frozen=True)
class Added:
  """What add_task did with a request: the id of its task, of the task already doing it, of the running task that
  makes it busy, or of the task that blocks it with the key prefix it was refused by (`blocked_by`); none when it was
  refused without a record."""
  outcome: Outcome
  task_id: str | None = None
  blocked_by: tuple[str, ...] | None = None


def admit(state: QueueState, running: list[QueuedTask], queue: list[QueuedTask], new: QueuedTask,
          on_conflict: OnConflict, refused_by: tuple[tuple[str, ...], ...] = (), clears: str | None = None,
          cancels: tuple[tuple[str, ...], ...] = ()) -> Admission:
  """Whether `new` is queued, done by a task with its key, or refused. A task with another key on a conflicting scope
  never stops it: it is queued and waits, unless its key starts with one of `refused_by`. Accepted, it supersedes the
  pending tasks holding `clears` or a scope below it too, and cancels the running coroutine tasks whose key starts with
  one of `cancels`. A visible request makes the task that does it visible."""
  if state == QueueState.RESTORING:
    return Admission(Outcome.REFUSED)
  if state == QueueState.STOPPING:
    return Admission(Outcome.REFUSED, cancelled=True)

  for prefix in refused_by:
    blocking = next((task for task in (*running, *queue) if task.key[:len(prefix)] == prefix), None)
    if blocking is not None:
      return Admission(Outcome.BLOCKED, blocking, blocked_by=prefix)

  if on_conflict == OnConflict.DEDUP:
    # A pending task starts later than a running one, so it is the one that does what was asked.
    existing = next((task for task in (*queue, *running) if task.key == new.key), None)
    if existing is not None:
      return Admission(Outcome.EXISTING, existing, reveal=existing.quiet and not new.quiet)

  if on_conflict == OnConflict.REVISE:
    current = next((task for task in running if task.key == new.key), None)
    if current is not None:
      return Admission(Outcome.BUSY, current)

  superseded = ()
  if on_conflict in (OnConflict.REPLACE, OnConflict.REVISE):
    superseded = tuple(task for task in queue if task.key == new.key)
    if not all(task.quiet for task in superseded):
      new = replace(new, quiet=False)
  if clears is not None:
    superseded += tuple(task for task in queue if task not in superseded
                        and any(_is_ancestor_or_equal(clears, held) for held in task.scopes))
  cancelling = tuple(task for task in running if iscoroutinefunction(task.task)
                     and any(task.key[:len(prefix)] == prefix for prefix in cancels))
  return Admission(Outcome.ACCEPTED, new, superseded, cancelling=cancelling)


def next_to_start(state: QueueState, queue: list[QueuedTask], running: list[QueuedTask],
                  restore: QueuedTask | None = None) -> list[QueuedTask]:
  """The tasks to start now, in order: none unless running or restoring; the pending tasks, but held ones, whose scopes
  conflict with no running task and with no task queued before them, started, waiting or held; and the waiting
  `restore` once nothing runs or waits."""
  if state not in (QueueState.RUNNING, QueueState.RESTORING):
    return []
  if restore is not None and not queue and not running:
    return [restore]
  taken = [task.scopes for task in running]
  starting = []
  for task in queue:
    if not task.held and not any(_scopes_conflict(task.scopes, scopes) for scopes in taken):
      starting.append(task)
    taken.append(task.scopes)
  return starting


class TaskQueue:
  """In-memory, single-dispatcher operation queue with hierarchical scope locking.

  Scopes form a ":"-delimited hierarchy. A task holding a parent scope ("worker:w1")
  conflicts with every child ("worker:w1:container:c1", "worker:w1:stack"); siblings
  never conflict, so the containers of one worker are worked on in parallel while
  that worker's setup (holding the parent) excludes them all.

  The platform restore is an operation of its own (`request_restore`), outside
  admission and scopes: once requested, every other request is refused, and it
  starts alone once nothing runs or waits.

  The dispatcher is the only place that starts tasks, so the single FIFO scan
  per tick is race-free. A threading.Lock guards the queue because producers may
  be called from FastAPI's sync-route threadpool, while the dispatcher and task
  coroutines run on the event loop.
  """

  def __init__(self, scopes: frozenset[str], executors: dict[str, ThreadPoolExecutor],
               record: Callable[["QueuedTask", str], None] | None = None,
               notify: Callable[[], None] | None = None, names: frozenset[str] | None = None):
    self._scopes = scopes
    self._executors = executors
    # The task names it takes, when declared.
    self._names = names
    # Persistence hook called with (task, status) at each terminal state
    # (completed/failed/cancelled) so the owner can log tasks to a store.
    # Running tasks are not recorded -- they live in memory. Best-effort.
    self._record = record or (lambda *_: None)
    # Called, outside the lock and on the thread that made the change, when the running or queued tasks or the
    # queue state changed or a terminal state was recorded. It says only that something changed.
    self._notify = notify or (lambda: None)

    self._lock = Lock()
    # Taken before `_lock`, never after it: requests with an `on_admit` are admitted one at a time.
    self._admitting = Lock()
    self._state = QueueState.RUNNING
    self._queue: list[QueuedTask] = []
    self._running: list[QueuedTask] = []
    self._restore: QueuedTask | None = None  # the restore until it starts
    self._handles: dict[str, asyncio.Task] = {}  # each running task's coroutine, by task id
    self._cancelling: set[str] = set()  # the running tasks a request cancelled

  def add_task(self, task: Callable, key: tuple[str, ...], scopes: frozenset[str], executor: str,
               name: str | None = None, params: dict | None = None, inputs: dict | None = None,
               labels: dict[str, str] | None = None, task_id: str | None = None,
               on_conflict: OnConflict = OnConflict.DEDUP, quiet: bool = False,
               on_admit: Callable[[], None] | None = None, on_withdrawn: Callable[[], None] | None = None,
               refused_by: tuple[tuple[str, ...], ...] = (), clears: str | None = None,
               cancels: tuple[tuple[str, ...], ...] = ()) -> Added:
    """Request a task: accepted (queued), existing (a pending or running task with the same key does it), busy (REVISE:
    a task with the same key is running), blocked (a task it is refused by is pending or running) or refused (the
    queue is stopping, recorded as cancelled; or restoring, with no record).

    ### Parameters
    - task: the callable to run (sync or async).
    - key: what the request competes for, which DEDUP, REPLACE and REVISE compare: the operation's name, then its
      subject's ids and its intent, e.g. `("apply_domain", domain_id)`; requests that take turns on one subject share
      one, e.g. a container's lifecycle requests `("lifecycle", container_id)`.
    - name: what the task does, shown and recorded; the key's first part when omitted.
    - scopes: scopes this task needs exclusive access to. A parent scope ("worker:w1")
      conflicts with all children ("worker:w1:stack"); siblings never conflict. Each
      scope's root must be one of the roots passed to the constructor.
    - executor: name of the executor (key in the constructor's executors dict).
    - params: JSON-safe keyword arguments of `task` (ids and flags), recorded and shown.
    - inputs: keyword arguments of `task` that are never recorded or shown (a frozen
      snapshot, a storage session).
    - labels: what people call the task's subjects, e.g. `{"Application": "shop / web"}`,
      recorded and shown.
    - task_id: log-correlation id; generated here when omitted (scheduled work).
    - on_conflict: admission policy (see OnConflict).
    - quiet: record this task and keep its lines only when it fails, so
      high-frequency housekeeping (e.g. metrics) does not flood the record. A
      visible request with the same key makes it visible.
    - on_admit: called once the request is accepted, outside the queue's lock, to write what must hold before the task
      can start. Until it returns the task is queued held: it keeps its place and is not started. When it raises, the
      task is withdrawn, recorded as cancelled, and the error is raised here. Requests with one are admitted one at a
      time, so their writes land in the order the queue admitted them; it must not request a task itself.
    - on_withdrawn: called once if the task leaves the queue before it starts: superseded, cleared, cancelled,
      withdrawn after its `on_admit` raised, or pending when the queue stops. It runs outside the queue's lock, after
      the cancellation is recorded, on the thread that removed the task; one that raises is logged. A request the
      queue doesn't take never calls it: its answer is the caller's to handle.
    - refused_by: key prefixes, e.g. `("delete", container_id)`: while a task whose key starts with one is pending or
      running, the request is blocked, with that task's id, and leaves no trace.
    - clears: a scope whose pending tasks, at it or below it, an accepted request supersedes, recorded as cancelled. A
      request that clears is admitted one at a time with those that have an `on_admit`, so it never clears a task
      whose `on_admit` is still running.
    - cancels: key prefixes: an accepted request cancels the running tasks whose key starts with one, recorded as
      cancelled once they have ended; their scopes stay held until then, so what waits on them starts after. A sync
      task is left to finish, since its thread can't be stopped.
    """
    key = tuple(key)
    new_task = QueuedTask(name=name or (key[0] if key else ""), key=key, scopes=frozenset(scopes), task=task,
                          executor=executor, params=params or {}, inputs=inputs or {}, labels=labels or {},
                          task_id=task_id or new_task_id(), quiet=quiet, held=on_admit is not None,
                          on_withdrawn=on_withdrawn)
    self._validate(new_task)
    if clears is not None and clears.split(":", 1)[0] not in self._scopes:
      raise ValueError(f"Unknown scope root in clears '{clears}'")
    refused_by = tuple(tuple(prefix) for prefix in refused_by)
    cancels = tuple(tuple(prefix) for prefix in cancels)
    handles = []
    with self._admitting if on_admit is not None or clears is not None else nullcontext():
      with self._lock:
        admission = admit(self._state, self._running, self._queue, new_task, on_conflict, refused_by, clears, cancels)
        if admission.outcome == Outcome.ACCEPTED:
          for superseded in admission.superseded:
            self._queue.remove(superseded)
          self._queue.append(admission.task)
          handles = [self._handles[task.task_id] for task in admission.cancelling]
          self._cancelling.update(task.task_id for task in admission.cancelling)
        elif admission.reveal:
          for tasks in (self._queue, self._running):
            tasks[:] = [replace(entry, quiet=False) if entry is admission.task else entry for entry in tasks]

      # Behind the task's first step, queued when it was created under the lock, so it is cancelled inside run_task.
      for handle in handles:
        handle.get_loop().call_soon_threadsafe(handle.cancel)
      # Persist cancellations outside the lock: _record does a DB write, which must
      # stay off the critical section so the event loop never blocks on it.
      cancelled = [new_task] if admission.cancelled else list(admission.superseded)
      self._record_cancelled(cancelled, withdrawn=not admission.cancelled)
      if admission.reveal and admission.task.lines is not None:
        admission.task.lines.release()
      if admission.outcome == Outcome.ACCEPTED or cancelled or admission.reveal:
        self._emit()
      if on_admit is not None and admission.outcome == Outcome.ACCEPTED:
        try:
          on_admit()
        except Exception:
          with self._lock:
            withdrawn = [entry for entry in self._queue if entry.task_id == new_task.task_id]
            self._queue[:] = [entry for entry in self._queue if entry.task_id != new_task.task_id]
          self._record_cancelled(withdrawn)
          if withdrawn:
            self._emit()
          raise
        with self._lock:
          self._queue[:] = [replace(entry, held=False) if entry.task_id == new_task.task_id else entry
                            for entry in self._queue]
    if admission.outcome == Outcome.REFUSED:
      return Added(Outcome.REFUSED, new_task.task_id if admission.cancelled else None)
    return Added(admission.outcome, admission.task.task_id, admission.blocked_by)

  def request_restore(self, task: Callable, name: str, executor: str, params: dict | None = None,
                      labels: dict[str, str] | None = None, task_id: str | None = None,
                      key: tuple[str, ...] | None = None) -> Added:
    """Request the platform restore: accepted only while running, else refused with no record. From then on the queue
    is restoring and refuses every other request; the tasks already queued start as usual, and the restore starts once
    nothing runs or waits. It runs as a task, with its id, lines and record, and ends the restoring state with
    `end_restore`, whatever its outcome. Its key names what it restores, its name alone when omitted; no admission
    compares it."""
    restore = QueuedTask(name=name, key=tuple(key) if key else (name,), scopes=frozenset(), task=task, executor=executor, params=params or {},
                         labels=labels or {}, task_id=task_id or new_task_id())
    self._validate(restore)
    with self._lock:
      if self._state != QueueState.RUNNING:
        return Added(Outcome.REFUSED)
      self._state, self._restore = QueueState.RESTORING, restore
    logger.info("Restoring: every other request is refused, and the restore starts once the tasks queued before it "
                "have finished.")
    self._emit()
    return Added(Outcome.ACCEPTED, restore.task_id)

  def cancel(self, key: tuple[str, ...] | None = None, name: str | None = None, scope: str | None = None) -> list[str]:
    """Cancel the pending tasks with `key`, named `name` and holding `scope` or a scope below it (each when given),
    recorded as cancelled; a running one is left to finish, and the restore is never cancelled. The ids of the tasks
    cancelled."""
    if key is None and scope is None:
      raise ValueError("A cancel names a key or a scope.")
    key = tuple(key) if key is not None else None
    kept, cancelled = [], []
    with self._lock:
      for task in self._queue:
        matched = ((key is None or task.key == key) and (name is None or task.name == name)
                   and (scope is None or any(_is_ancestor_or_equal(scope, held) for held in task.scopes)))
        (cancelled if matched else kept).append(task)
      self._queue[:] = kept
    self._record_cancelled(cancelled)
    if cancelled:
      self._emit()
    return [task.task_id for task in cancelled]

  def is_busy(self, scopes: frozenset[str]) -> bool:
    """True if any running or pending task conflicts with the given scopes."""
    scopes = frozenset(scopes)
    with self._lock:
      return any(_scopes_conflict(scopes, task.scopes) for task in (*self._running, *self._queue))

  def has_task(self, prefix: tuple[str, ...], running_only: bool = False) -> bool:
    """True if a task whose key starts with `prefix` is running, or pending unless `running_only`: `("apply_domain",
    domain_id)` for that domain's apply, `("backup_platform",)` for any platform backup."""
    prefix = tuple(prefix)
    with self._lock:
      tasks = self._running if running_only else (*self._running, *self._pending())
      return any(task.key[:len(prefix)] == prefix for task in tasks)

  @property
  def state(self) -> QueueState:
    return self._state

  def pause(self):
    """Start no new tasks until resume(); running tasks finish. No-op unless running."""
    with self._lock:
      if self._state != QueueState.RUNNING:
        return
      self._state = QueueState.PAUSED
    logger.info("Paused: no new tasks start until resumed.")
    self._emit()

  def resume(self):
    with self._lock:
      if self._state != QueueState.PAUSED:
        return
      self._state = QueueState.RUNNING
    logger.info("Resumed.")
    self._emit()

  def end_restore(self):
    """Leave the restoring state, called by the restore when it ends, whatever its outcome. Nothing waits behind it:
    every other request was refused while it waited and ran."""
    with self._lock:
      if self._state != QueueState.RESTORING:
        return
      self._state = QueueState.RUNNING
    logger.info("Restore finished.")
    self._emit()

  def stop(self):
    """Stop for good when Sage exits: pending tasks (a waiting restore included), and any added later, are recorded
    as cancelled instead of silently lost. Running tasks are left to finish."""
    with self._lock:
      self._state = QueueState.STOPPING
      cancelled = self._pending()
      self._queue.clear()
      self._restore = None
    self._record_cancelled(cancelled)
    self._emit()

  def snapshot(self) -> dict:
    """Point-in-time view of running and queued tasks, a waiting restore last among them."""
    with self._lock:
      return {
          "running": [self._task_dict(t, "running") for t in self._running],
          "queued": [self._task_dict(t, "queued") for t in self._pending()],
      }

  def _pending(self) -> list[QueuedTask]:
    """The tasks waiting to start, the restore last; call under the lock."""
    return [*self._queue, self._restore] if self._restore is not None else list(self._queue)

  @staticmethod
  def _task_dict(task: "QueuedTask", status: str) -> dict:
    return {
        "task_id": task.task_id,
        "name": task.name,
        "key": list(task.key),
        "labels": task.labels,
        "scopes": sorted(task.scopes),
        "params": task.params,
        "executor": task.executor,
        "quiet": task.quiet,
        "status": status,
        "queued_at": task.queued_at,
        "started_at": task.started_at,
    }

  def _validate(self, task: QueuedTask):
    # Fail fast on wiring mistakes. Scope roots are dynamic below the root
    # (e.g. "worker:w1"), so only the root segment is checked.
    if not task.key or not all(isinstance(part, str) and part for part in task.key):
      raise ValueError(f"A task key is a tuple of names, not {task.key!r}")
    for scope in task.scopes:
      root = scope.split(":", 1)[0]
      if root not in self._scopes:
        raise ValueError(f"Unknown scope root '{root}' (allowed: {sorted(self._scopes)})")
    if task.executor not in self._executors:
      raise ValueError(f"Unknown executor '{task.executor}' (allowed: {sorted(self._executors)})")
    if self._names is not None and task.name not in self._names:
      raise ValueError(f"Undeclared task name '{task.name}'")
    if task.params.keys() & task.inputs.keys():
      raise ValueError(f"An argument is both a param and an input: {sorted(task.params.keys() & task.inputs.keys())}")
    try:
      json.dumps(task.params)
    except (TypeError, ValueError) as e:
      raise ValueError(f"Task params are recorded, so they must be JSON: {e}") from None
    if not all(isinstance(name, str) and isinstance(label, str) for name, label in task.labels.items()):
      raise ValueError(f"Task labels name each subject in text, not {task.labels!r}")

  def dispatch_tick(self):
    """Start every pending task whose scopes conflict with no running task and no task queued before it, and the
    restore once nothing runs or waits."""
    with self._lock:
      starting = next_to_start(self._state, self._queue, self._running, self._restore)
      for task in starting:
        if task is self._restore:
          self._restore = None
        else:
          self._queue.remove(task)
        task = replace(task, started_at=utcnow(), lines=TaskLines(quiet=task.quiet))
        self._running.append(task)
        handle = self._handles[task.task_id] = asyncio.create_task(self.run_task(task))
        handle.add_done_callback(lambda _, task_id=task.task_id: self._handles.pop(task_id, None))
    if starting:
      self._emit()

  def _emit(self):
    try:
      self._notify()
    except Exception:
      logger.exception("The queue's change hook failed.")

  def _record_cancelled(self, tasks: list[QueuedTask], withdrawn: bool = True):
    """Log and persist already-removed pending tasks as cancelled, then call each one's `on_withdrawn`; with
    `withdrawn` False, a request refused before it was queued, only log and persist it. Call this
    OUTSIDE the lock -- `_record` and the hooks write to the DB, which must not run inside the
    critical section. Callers (admission, cancel, stop()) remove
    the tasks from the queue under the lock, then hand them here."""
    for task in tasks:
      logger.info(f"{task.name}: cancelled")
      if not task.quiet:
        self._record(task, "cancelled")
      if withdrawn and task.on_withdrawn is not None:
        try:
          task.on_withdrawn()
        except Exception:
          logger.exception(f"{task.name}: its withdrawal hook failed")

  async def run_task(self, task: QueuedTask):
    token = task_id.set(task.task_id)
    lines_token = task_lines.set(task.lines)
    # Bind the task's pool so blocking offloads inside it (and the sync task
    # itself) flow to that executor without each call site naming it.
    executor_token = active_executor.set(self._executors[task.executor])
    status = "failed"
    try:
      logger.info(f"{task.name}: started")
      if iscoroutinefunction(task.task):
        await task.task(**task.params, **task.inputs)
      else:
        await run_in_executor_with_context(task.task, **task.params, **task.inputs)
      logger.info(f"{task.name}: completed")
      status = "completed"
    except TaskFailed:
      logger.error(f"{task.name}: failed")
    except asyncio.CancelledError:
      with self._lock:
        asked = task.task_id in self._cancelling
      if not asked:
        logger.warning(f"{task.name}: failed (interrupted by shutdown)")
        raise
      logger.info(f"{task.name}: cancelled")
      status = "cancelled"
    except Exception:
      logger.exception(f"{task.name}: failed")
    finally:
      if status != "completed":
        task.lines.release()
      active_executor.reset(executor_token)
      task_lines.reset(lines_token)
      task_id.reset(token)
      with self._lock:
        # A visible request may have replaced this run's entry; its lines are what this run alone has.
        current = next(entry for entry in self._running if entry.lines is task.lines)
        self._running.remove(current)
        self._cancelling.discard(task.task_id)
      # Quiet housekeeping (metrics, observations) skips routine completion so
      # they don't flood the store; failures and cancellations always record.
      if status != "completed" or not current.quiet:
        self._record(current, status)
      self._emit()
