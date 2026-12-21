import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from inspect import iscoroutinefunction
from threading import Lock
from typing import Callable

from utils.common import new_id, utcnow
from utils.executor import active_executor, run_in_executor_with_context
from utils.logging import TaskFailed, TaskLines, task_id, task_lines, task_times

logger = logging.getLogger(__name__)


def _is_ancestor_or_equal(a: str, b: str) -> bool:
  # True when scope `a` covers `b`: the same scope, or an ancestor of it in the ":"-delimited hierarchy.
  return b == a or b.startswith(a + ":")


# A task named in a request's `refused_by` or `cancels`: its name and the start of its key, e.g.
# `("deploy", ("lifecycle", container_id))`.
Named = tuple[str, tuple[str, ...]]


def _is_named(task: "QueuedTask", named: Named) -> bool:
  return task.name == named[0] and task.key[:len(named[1])] == named[1]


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
  after: str | None = None      # the id of the task it waits for, which was admitted with it ahead of it
  queued_at: datetime = field(default_factory=utcnow)
  started_at: datetime | None = None
  lines: TaskLines | None = None  # from its start: where its lines go


class Cancelled(Enum):
  """What `cancel_task` did with a task."""
  REMOVED = "removed"        # it was pending: removed, recorded as cancelled
  CANCELLING = "cancelling"  # a running coroutine: cancelled, recorded once it has ended, its scopes held until then
  KEPT = "kept"              # never cancelled: a running sync task, whose thread can't be stopped, or the restore
  UNKNOWN = "unknown"        # no task with the id is pending or running


class Outcome(Enum):
  ACCEPTED = "accepted"   # queued as a new task
  EXISTING = "existing"   # a pending or running task with its key does it
  BUSY = "busy"           # not queued (REVISE): a task with its key is running
  BLOCKED = "blocked"     # not queued: a task with a key it is refused by is pending or running
  WITHHELD = "withheld"   # not queued: another request added with it was busy or blocked
  REFUSED = "refused"     # not queued: the queue is stopping or restoring, or a restore while it is not running


@dataclass(frozen=True)
class Admission:
  """What `admit` decides for a new task. Accepted: `task` is what to queue at the end, once the `superseded` (those
  with its key, then those it cancels) are removed; `cancelling` are the running ones to cancel. Existing: `task` is the
  pending or running one with its key. Busy: `task` is the running one with its key.
  Blocked: `task` is the pending or running one `blocked_by` names. Refused: recorded as cancelled when `cancelled`."""
  outcome: Outcome
  task: QueuedTask | None = None
  superseded: tuple[QueuedTask, ...] = ()
  blocked_by: Named | None = None
  cancelling: tuple[QueuedTask, ...] = ()
  cancelled: bool = False


@dataclass(frozen=True)
class Added:
  """What add_task did with a request: the id of its task, of the task already doing it, of the running task that
  makes it busy, or of the task that blocks it with the entry of `refused_by` that names it (`blocked_by`); none when
  it was refused without a record."""
  outcome: Outcome
  task_id: str | None = None
  blocked_by: Named | None = None


def admit(state: QueueState, running: list[QueuedTask], queue: list[QueuedTask], new: QueuedTask,
          on_conflict: OnConflict, refused_by: tuple[Named, ...] = (), cancels: tuple[Named, ...] = ()) -> Admission:
  """Whether `new` is queued, done by a task with its key, or refused. A task with another key on a conflicting scope
  never stops it: it is queued and waits, unless `refused_by` names it. Accepted, it supersedes the pending tasks
  `cancels` names too, and cancels the running coroutine ones."""
  if state == QueueState.RESTORING:
    return Admission(Outcome.REFUSED)
  if state == QueueState.STOPPING:
    return Admission(Outcome.REFUSED, cancelled=True)

  for named in refused_by:
    blocking = next((task for task in (*running, *queue) if _is_named(task, named)), None)
    if blocking is not None:
      return Admission(Outcome.BLOCKED, blocking, blocked_by=named)

  if on_conflict == OnConflict.DEDUP:
    # A pending task starts later than a running one, so it is the one that does what was asked.
    existing = next((task for task in (*queue, *running) if task.key == new.key), None)
    if existing is not None:
      return Admission(Outcome.EXISTING, existing)

  if on_conflict == OnConflict.REVISE:
    current = next((task for task in running if task.key == new.key), None)
    if current is not None:
      return Admission(Outcome.BUSY, current)

  superseded = ()
  if on_conflict in (OnConflict.REPLACE, OnConflict.REVISE):
    superseded = tuple(task for task in queue if task.key == new.key)
  superseded += tuple(task for task in queue if task not in superseded and any(_is_named(task, named) for named in cancels))
  cancelling = tuple(task for task in running if iscoroutinefunction(task.task)
                     and any(_is_named(task, named) for named in cancels))
  return Admission(Outcome.ACCEPTED, new, superseded, cancelling=cancelling)


def next_to_start(state: QueueState, queue: list[QueuedTask], running: list[QueuedTask],
                  restore: QueuedTask | None = None) -> list[QueuedTask]:
  """The tasks to start now, in order: none unless running or restoring; the pending tasks whose scopes conflict with
  no running task and with no task queued before them, started or waiting; and the waiting `restore` once nothing
  runs or waits. A task whose `after` is pending or running waits and holds back nothing; once its `after` left the
  queue, it is a pending task like any other, at its own place."""
  if state not in (QueueState.RUNNING, QueueState.RESTORING):
    return []
  if restore is not None and not queue and not running:
    return [restore]
  taken = [task.scopes for task in running]
  present = {task.task_id for task in (*running, *queue)}
  starting = []
  for task in queue:
    if task.after is not None and task.after in present:
      continue
    if not any(_scopes_conflict(task.scopes, scopes) for scopes in taken):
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
    self._state = QueueState.RUNNING
    self._queue: list[QueuedTask] = []
    self._running: list[QueuedTask] = []
    self._restore: QueuedTask | None = None  # the restore until it starts
    self._handles: dict[str, asyncio.Task] = {}  # each running task's coroutine, by task id
    self._cancelling: set[str] = set()  # the running tasks a request cancelled
    self._restore_id: str | None = None  # the latest restore's id, which is never cancelled

  def add_task(self, **request) -> Added:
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
      high-frequency housekeeping (e.g. metrics) does not flood the record.
    - refused_by: tasks by name and the start of their key, e.g. `("delete", ("delete", container_id))`: while a task
      one names is pending or running, the request is blocked, with that task's id, and leaves no trace.
    - cancels: tasks by name and the start of their key, e.g. `("deploy", ("lifecycle", container_id))`: an accepted
      request supersedes the pending tasks one names, after those with its key, recorded as cancelled, and cancels the
      running ones, recorded as cancelled once they have ended; their scopes stay held until then, so what waits on
      them starts after. A sync task is left to finish, since its thread can't be stopped. A task none names is left,
      whatever its key or scopes.
    - after: with `add_tasks`, the task id of an earlier request of the same call that is accepted as a new task: this
      one doesn't start while that one is pending or running, holding back nothing meanwhile, and once that one left
      the queue, whatever its outcome (finished, failed, cancelled or superseded), it waits at its own place like any
      pending task. Anything else is a ValueError, and nothing is queued.
    """
    return self.add_tasks(request)[0]

  def add_tasks(self, *requests: dict) -> list[Added]:
    """Request several tasks together, each with `add_task`'s arguments, admitted all or none: each in turn against
    the queue as the ones before it leave it, and when one is busy or blocked none is queued, nothing is superseded
    or cancelled, and the others are withheld. Their answers, in order."""
    entries = [self._prepare(**request) for request in requests]
    for index, (new_task, *_) in enumerate(entries):
      if new_task.after is not None and new_task.after not in {earlier.task_id for earlier, *_ in entries[:index]}:
        raise ValueError(f"A task waits only for an earlier task added with it, not {new_task.after}.")
    handles, cancelled = {}, []
    with self._lock:
      queue, admissions = list(self._queue), []
      for new_task, on_conflict, refused_by, cancels in entries:
        admission = admit(self._state, self._running, queue, new_task, on_conflict, refused_by, cancels)
        if admission.outcome == Outcome.ACCEPTED:
          queue = [task for task in queue if task not in admission.superseded] + [admission.task]
        admissions.append(admission)
      outcomes = {new_task.task_id: admission.outcome for (new_task, *_), admission in zip(entries, admissions)}
      if any(new_task.after is not None and outcomes[new_task.after] == Outcome.EXISTING for new_task, *_ in entries):
        raise ValueError("A task waits only for a task accepted with it, not one already queued or running.")
      withheld = any(admission.outcome in (Outcome.BUSY, Outcome.BLOCKED) for admission in admissions)
      if not withheld:
        self._queue[:] = queue
        for (new_task, *_), admission in zip(entries, admissions):
          handles.update(self._mark_cancelling(admission.cancelling))
          cancelled += [new_task] if admission.cancelled else admission.superseded

    self._cancel_handles(handles)
    # Persist cancellations outside the lock: _record does a DB write, which must
    # stay off the critical section so the event loop never blocks on it.
    self._record_cancelled(cancelled)
    if not withheld and (cancelled or any(admission.outcome == Outcome.ACCEPTED for admission in admissions)):
      self._emit()
    answers = []
    for (new_task, *_), admission in zip(entries, admissions):
      if admission.outcome == Outcome.REFUSED:
        answers.append(Added(Outcome.REFUSED, new_task.task_id if admission.cancelled else None))
      elif withheld and admission.outcome not in (Outcome.BUSY, Outcome.BLOCKED):
        answers.append(Added(Outcome.WITHHELD))
      else:
        answers.append(Added(admission.outcome, admission.task.task_id, admission.blocked_by))
    return answers

  def _prepare(self, task: Callable, key: tuple[str, ...], scopes: frozenset[str], executor: str,
               name: str | None = None, params: dict | None = None, inputs: dict | None = None,
               labels: dict[str, str] | None = None, task_id: str | None = None,
               on_conflict: OnConflict = OnConflict.DEDUP, quiet: bool = False, refused_by: tuple[Named, ...] = (),
               cancels: tuple[Named, ...] = (), after: str | None = None
               ) -> tuple[QueuedTask, OnConflict, tuple[Named, ...], tuple[Named, ...]]:
    """The task `add_task`'s arguments ask for, validated, with its policy and the tasks it names."""
    key = tuple(key)
    new_task = QueuedTask(name=name or (key[0] if key else ""), key=key, scopes=frozenset(scopes), task=task,
                          executor=executor, params=params or {}, inputs=inputs or {}, labels=labels or {},
                          task_id=task_id or new_id(), quiet=quiet, after=after)
    self._validate(new_task)
    return (new_task, on_conflict, tuple((named, tuple(prefix)) for named, prefix in refused_by),
            tuple((named, tuple(prefix)) for named, prefix in cancels))

  def request_restore(self, task: Callable, name: str, executor: str, params: dict | None = None,
                      labels: dict[str, str] | None = None, task_id: str | None = None,
                      key: tuple[str, ...] | None = None) -> Added:
    """Request the platform restore: accepted only while running, else refused with no record. From then on the queue
    is restoring and refuses every other request; the tasks already queued start as usual, and the restore starts once
    nothing runs or waits. It runs as a task, with its id, lines and record, and ends the restoring state with
    `end_restore`, whatever its outcome. Its key names what it restores, its name alone when omitted; no admission
    compares it."""
    restore = QueuedTask(name=name, key=tuple(key) if key else (name,), scopes=frozenset(), task=task, executor=executor, params=params or {},
                         labels=labels or {}, task_id=task_id or new_id())
    self._validate(restore)
    with self._lock:
      if self._state != QueueState.RUNNING:
        return Added(Outcome.REFUSED)
      self._state, self._restore, self._restore_id = QueueState.RESTORING, restore, restore.task_id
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

  def cancel_task(self, task_id: str) -> Cancelled:
    """Cancel one task by its id: a pending one is removed and recorded as cancelled; a running coroutine is cancelled
    as `cancels` cancels it, recorded as cancelled once it has ended, its own cleanup included, and its scopes held
    until then; a running sync task and the restore are never cancelled. It only triggers, and returns at once, saying
    which of these it did."""
    handles = {}
    with self._lock:
      removed = next((task for task in self._queue if task.task_id == task_id), None)
      running = next((task for task in self._running if task.task_id == task_id), None)
      if removed is not None:
        self._queue.remove(removed)
        answer = Cancelled.REMOVED
      elif running is None:
        answer = Cancelled.KEPT if self._restore is not None and self._restore.task_id == task_id else Cancelled.UNKNOWN
      elif task_id == self._restore_id or not iscoroutinefunction(running.task):
        answer = Cancelled.KEPT
      else:
        handles = self._mark_cancelling([running])
        answer = Cancelled.CANCELLING
    self._cancel_handles(handles)
    if removed is not None:
      self._record_cancelled([removed])
      self._emit()
    return answer

  def _mark_cancelling(self, tasks) -> dict[str, asyncio.Task]:
    """The handles of the running coroutine `tasks` that no request cancelled yet, now recorded as being cancelled;
    call under the lock. A task already being cancelled is left to its cleanup, which a second cancel would cut off."""
    handles = {task.task_id: self._handles[task.task_id] for task in tasks if task.task_id not in self._cancelling}
    self._cancelling.update(handles)
    return handles

  @staticmethod
  def _cancel_handles(handles: dict[str, asyncio.Task]):
    # Behind the task's first step, queued when it was created under the lock, so it is cancelled inside run_task.
    for handle in handles.values():
      handle.get_loop().call_soon_threadsafe(handle.cancel)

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

  @property
  def restoring(self) -> bool:
    """True while a restore is waiting or running, even after `stop()` switches state to stopping."""
    with self._lock:
      return self._state == QueueState.RESTORING or any(task.task_id == self._restore_id for task in self._running)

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
        "after": task.after,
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
        task = replace(task, started_at=utcnow(), lines=TaskLines(task.task_id, task.quiet))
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

  def _record_cancelled(self, tasks: list[QueuedTask]):
    """Log and persist already-removed pending tasks as cancelled: a line in the log of the request that removed them,
    and in each one's own log unless it is quiet. Call this OUTSIDE the lock -- `_record` writes to the DB, which must
    not run inside the critical section. Callers (admission, cancel, stop()) remove the tasks from the queue under the
    lock, then hand them here."""
    for task in tasks:
      logger.info(f"Cancelled {task.name} {task.task_id}.")
      if not task.quiet:
        token = task_lines.set(TaskLines(task.task_id, quiet=False))
        try:
          logger.info(f"{task.name}: cancelled")
        finally:
          task_lines.reset(token)
        self._record(task, "cancelled")

  async def run_task(self, task: QueuedTask):
    token = task_id.set(task.task_id)
    times_token = task_times.set({"queued_at": task.queued_at, "started_at": task.started_at})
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
      task_times.reset(times_token)
      task_id.reset(token)
      with self._lock:
        self._running.remove(task)
        self._cancelling.discard(task.task_id)
      # Quiet housekeeping (metrics, observations) skips routine completion so
      # they don't flood the store; failures and cancellations always record.
      if status != "completed" or not task.quiet:
        self._record(task, status)
      self._emit()
