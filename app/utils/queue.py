import asyncio
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from inspect import iscoroutinefunction
from threading import Lock
from typing import Callable, Mapping

from utils.cancel import CancelToken, TaskCancelled, cancel_token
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
# What the queue has its owner store of its tasks: each with the status it takes.
Changes = list[tuple["QueuedTask", str]]


def _is_named(task: "QueuedTask", named: Named) -> bool:
  return task.name == named[0] and task.key[:len(named[1])] == named[1]


def _scope_conflict(a: str, b: str) -> bool:
  # Two scopes conflict when one covers the other: "worker:w1" conflicts with
  # "worker:w1:control" and with itself; "worker:w1:control" and
  # "worker:w1:workload:build" are siblings and do not conflict.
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


class Store(Enum):
  """What is stored of a task, by its name alone: never by who asks for it or how it is admitted. Where the queue says a
  task is recorded, its `Store` says whether it is."""
  REQUIRED = "required"        # every step: it is refused, or waits to start, while that can't be stored
  BEST_EFFORT = "best_effort"  # every step, but it runs all the same when that fails: corrective work, safe without a record
  FAILURE = "failure"          # only its end, and its lines, if it fails or is cancelled as it runs: what runs all the time


class QueueState(Enum):
  """Whether the dispatcher starts tasks. Paused is like one long task holding every
  scope: tasks still queue (admission is unchanged, so DEDUP/REPLACE keep recurring work
  to one pending copy) and start on resume. Restoring refuses every request: the tasks
  queued before the restore start as usual, and the restore once nothing runs or waits
  (see `request_restore`). Stopping is final: nothing new starts or queues. The state is in
  memory only, so a restart comes back running."""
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
  store: Store = Store.REQUIRED  # what is stored of it
  after: str | None = None      # the id of the task it waits for, which was admitted with it ahead of it
  queued_at: datetime = field(default_factory=utcnow)
  started_at: datetime | None = None
  lines: TaskLines | None = None  # from its start: where its lines go

  @property
  def quiet(self) -> bool:
    return self.store == Store.FAILURE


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
  the queue is restoring."""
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
  """Single-dispatcher operation queue with hierarchical scope locking.

  Scopes form a ":"-delimited hierarchy. A task holding a parent scope ("worker:w1")
  conflicts with every child ("worker:w1:workload:container:c1", "worker:w1:control"); siblings
  never conflict, so the containers of one worker are worked on in parallel while
  that worker's setup (holding the parent) excludes them all.

  The platform restore is an operation of its own (`request_restore`), outside
  admission and scopes: once requested, every other request is refused, and it
  starts alone once nothing runs or waits.

  What runs and waits is in memory; `save` stores each task as its `Store` says: a required one as it is accepted, starts
  and ends, so it is never lost without a trace. A stored task never comes back into the queue: one that is
  stored as not ended while the queue doesn't hold it was interrupted (`interrupt_lost`).

  Once a save failed (`save_error`), required tasks don't start until one succeeds, which `check_save` tries every minute:
  a try at every tick would block the event loop for SQLite's whole wait each time while another program holds the
  database's lock.

  Two locks, since producers call from FastAPI's sync-route threadpool while the dispatcher and the tasks run on the
  event loop. `_lock` guards the memory and nothing runs under it. `_admission`, always taken before `_lock`, is held
  from a decision about the waiting tasks, over its `save`, until memory follows, so what is stored and what is held
  agree (of a best-effort task, the row can be behind until a save succeeds): whatever adds, starts or removes a waiting task or changes the state takes it. A task that ends doesn't: it
  only leaves `_running`, which makes no decision wrong. Nothing awaits, publishes or calls a hook but `save` and `interrupt` under it.
  """

  def __init__(self, scopes: frozenset[str], executors: dict[str, ThreadPoolExecutor],
               save: Callable[[Changes], list] | None = None, interrupt: Callable[[set[str]], list] | None = None,
               notify: Callable[[list], None] | None = None, check: Callable[[], None] | None = None, names: Mapping[str, Store] | None = None):
    self._scopes = scopes
    self._executors = executors
    # The task names it takes, each with what is stored of it. Not given, it takes any, required.
    self._names = names
    # Stores the tasks at their statuses, all or none, and returns the rows of those that ended; raises when it can't.
    self._save = save or (lambda changes: [])
    # Stores every task not ended yet as interrupted, but those with the ids given, and returns their rows.
    self._interrupt = interrupt or (lambda held: [])
    # Called, outside the locks and on the thread that made the change, when the running or queued tasks, the queue
    # state or `save_error` changed or a task's end was stored, with the rows of the tasks that ended.
    self._notify = notify or (lambda ended: None)
    # Writes to where `save` does, changing nothing there; raises when it can't.
    self._check = check or (lambda: None)
    self.save_error: Exception | None = None  # why the last save failed, none once one succeeded

    self._admission = Lock()
    self._lock = Lock()
    self._state = QueueState.RUNNING
    self._queue: list[QueuedTask] = []
    self._running: list[QueuedTask] = []
    self._restore: QueuedTask | None = None  # the restore until it starts
    self._handles: set[asyncio.Task] = set()  # strong refs so GC never drops a running task
    self._tokens: dict[str, CancelToken] = {}  # each running task's cancel token, by task id
    self._cancelling: set[str] = set()  # the running tasks a request cancelled
    self._restore_id: str | None = None  # the latest restore's id, which is never cancelled

  def add_task(self, **request) -> Added:
    """Request a task: accepted (queued), existing (a pending or running task with the same key does it), busy (REVISE:
    a task with the same key is running), blocked (a task it is refused by is pending or running) or refused (the
    queue is stopping, recorded as cancelled; or restoring, with no record). Raises, with nothing queued or cancelled,
    when it can't be stored and a required task is among those it adds or supersedes.

    ### Parameters
    - task: the callable to run (sync or async).
    - key: what the request competes for, which DEDUP, REPLACE and REVISE compare: the operation's name, then its
      subject's ids and its intent, e.g. `("reconcile_worker", hostname)`; requests that take turns on one subject share
      one, e.g. a container's lifecycle requests `("lifecycle", container_id)`.
    - name: what the task does, shown and recorded; the key's first part when omitted.
    - scopes: scopes this task needs exclusive access to. A parent scope ("worker:w1")
      conflicts with all children ("worker:w1:control"); siblings never conflict. Each
      scope's root must be one of the roots passed to the constructor.
    - executor: name of the executor (key in the constructor's executors dict).
    - params: JSON-safe keyword arguments of `task` (ids and flags), recorded and shown.
    - inputs: keyword arguments of `task` that are never recorded or shown (a frozen
      snapshot, a storage session).
    - labels: what people call the task's subjects, e.g. `{"Application": "shop / web"}`,
      recorded and shown.
    - task_id: log-correlation id; generated here when omitted (scheduled work).
    - on_conflict: admission policy (see OnConflict).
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
    tokens, cancelled, ended = [], [], []
    with self._admitting():
      with self._lock:
        state, running, queue = self._state, list(self._running), list(self._queue)
      admissions = []
      for new_task, on_conflict, refused_by, cancels in entries:
        admission = admit(state, running, queue, new_task, on_conflict, refused_by, cancels)
        if admission.outcome == Outcome.ACCEPTED:
          queue = [task for task in queue if task not in admission.superseded] + [admission.task]
        admissions.append(admission)
      outcomes = {new_task.task_id: admission.outcome for (new_task, *_), admission in zip(entries, admissions)}
      if any(new_task.after is not None and outcomes[new_task.after] == Outcome.EXISTING for new_task, *_ in entries):
        raise ValueError("A task waits only for a task accepted with it, not one already queued or running.")
      withheld = any(admission.outcome in (Outcome.BUSY, Outcome.BLOCKED) for admission in admissions)
      if not withheld:
        accepted = [admission.task for admission in admissions if admission.outcome == Outcome.ACCEPTED]
        for (new_task, *_), admission in zip(entries, admissions):
          cancelled += [new_task] if admission.cancelled else admission.superseded
        # A task of this call that a later one of it supersedes is only stored as cancelled.
        ended = self._store([(task, "queued") for task in accepted if task not in cancelled]
                            + [(task, "cancelled") for task in cancelled])
        with self._lock:
          self._queue[:] = queue
          for admission in admissions:
            tokens.extend(self._mark_cancelling(admission.cancelling))

    for token in tokens:
      token.cancel()
    self._log_cancelled(cancelled)
    if not withheld and (cancelled or accepted):
      self._emit(ended)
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
               on_conflict: OnConflict = OnConflict.DEDUP, refused_by: tuple[Named, ...] = (),
               cancels: tuple[Named, ...] = (), after: str | None = None
               ) -> tuple[QueuedTask, OnConflict, tuple[Named, ...], tuple[Named, ...]]:
    """The task `add_task`'s arguments ask for, validated, with its policy and the tasks it names."""
    key = tuple(key)
    name = name or (key[0] if key else "")
    new_task = QueuedTask(name=name, key=key, scopes=frozenset(scopes), task=task,
                          executor=executor, params=params or {}, inputs=inputs or {}, labels=labels or {},
                          task_id=task_id or new_id(), store=self._store_of(name), after=after)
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
    compares it. Raises when it can't be stored, and the queue goes on running."""
    restore = QueuedTask(name=name, key=tuple(key) if key else (name,), scopes=frozenset(), task=task, executor=executor, params=params or {},
                         labels=labels or {}, task_id=task_id or new_id(), store=self._store_of(name))
    self._validate(restore)
    with self._admitting():
      if self._state != QueueState.RUNNING:
        return Added(Outcome.REFUSED)
      self._store([(restore, "queued")])
      with self._lock:
        self._state, self._restore, self._restore_id = QueueState.RESTORING, restore, restore.task_id
    logger.info("Restoring: every other request is refused, and the restore starts once the tasks queued before it "
                "have finished.")
    self._emit()
    return Added(Outcome.ACCEPTED, restore.task_id)

  def cancel_task(self, task_id: str) -> Cancelled:
    """Cancel one task by its id: a pending one is removed and recorded as cancelled; a running coroutine is cancelled
    as `cancels` cancels it, recorded as cancelled once it has ended (or completed if it finishes before noticing the
    cancel), its own cleanup included, and its scopes held until then; a running sync task and the restore are never
    cancelled. It only triggers, and returns at once, saying which of these it did. Raises, with the task left as it
    is, when a pending one's end can't be stored."""
    tokens, ended = [], []
    with self._admitting():
      with self._lock:
        removed = next((task for task in self._queue if task.task_id == task_id), None)
        running = next((task for task in self._running if task.task_id == task_id), None)
        if removed is not None:
          answer = Cancelled.REMOVED
        elif running is None:
          answer = Cancelled.KEPT if self._restore is not None and self._restore.task_id == task_id else Cancelled.UNKNOWN
        elif task_id == self._restore_id or not iscoroutinefunction(running.task):
          answer = Cancelled.KEPT
        else:
          tokens = self._mark_cancelling([running])
          answer = Cancelled.CANCELLING
      if removed is not None:
        ended = self._store([(removed, "cancelled")])
        with self._lock:
          self._queue.remove(removed)
    for token in tokens:
      token.cancel()
    if removed is not None:
      self._log_cancelled([removed])
      self._emit(ended)
    return answer

  def _mark_cancelling(self, tasks) -> list[CancelToken]:
    """The tokens of the running coroutine `tasks` that no request cancelled yet, now recorded as being cancelled;
    call under the lock. A task already being cancelled is left to its cleanup."""
    tokens = [self._tokens[task.task_id] for task in tasks
              if task.task_id not in self._cancelling and task.task_id in self._tokens]
    self._cancelling.update(task.task_id for task in tasks if task.task_id in self._tokens)
    return tokens

  def is_busy(self, scopes: frozenset[str]) -> bool:
    """True if any running or pending task conflicts with the given scopes."""
    scopes = frozenset(scopes)
    with self._lock:
      return any(_scopes_conflict(scopes, task.scopes) for task in (*self._running, *self._queue))

  def has_task(self, prefix: tuple[str, ...], running_only: bool = False) -> bool:
    """True if a task whose key starts with `prefix` is running, or pending unless `running_only`: `("reconcile_worker",
    hostname)` for that worker's reconciliation, `("backup_platform",)` for any platform backup."""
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
    with self._admission, self._lock:
      if self._state != QueueState.RUNNING:
        return
      self._state = QueueState.PAUSED
    logger.info("Paused: no new tasks start until resumed.")
    self._emit()

  def resume(self):
    with self._admission, self._lock:
      if self._state != QueueState.PAUSED:
        return
      self._state = QueueState.RUNNING
    logger.info("Resumed.")
    self._emit()

  def end_restore(self):
    """Leave the restoring state, called by the restore when it ends, whatever its outcome. Nothing waits behind it:
    every other request was refused while it waited and ran."""
    with self._admission, self._lock:
      if self._state != QueueState.RESTORING:
        return
      self._state = QueueState.RUNNING
    logger.info("Restore finished.")
    self._emit()

  def stop(self):
    """Stop for good when Sage exits: pending tasks (a waiting restore included) are dropped, and running ones (except a
    running platform restore, and a task past `finish_on_stop`) cooperatively cancelled. Those the stop cuts off stay
    stored as not ended, as after a kill, for `interrupt_lost` at the next start. A task added later is recorded as
    cancelled."""
    with self._admission, self._lock:
      self._state = QueueState.STOPPING
      dropped = self._pending()
      self._queue.clear()
      self._restore = None
      running_tokens = [self._tokens[task.task_id] for task in self._running
                        if task.task_id != self._restore_id and task.task_id in self._tokens]
    for token in running_tokens:
      token.cancel(shutdown=True)
    for task in dropped:
      logger.info(f"Interrupted {task.name} {task.task_id}, which had not started.")
    self._emit()

  def interrupt_lost(self) -> list[dict]:
    """Stores as interrupted every task stored as not ended that the queue doesn't hold, and returns their rows: at the
    start, all that the last run left, and later one whose end couldn't be stored. Nothing while restoring, when the
    database is replaced, or stopping, when the next start does it."""
    with self._admission:
      with self._lock:
        if self._state not in (QueueState.RUNNING, QueueState.PAUSED):
          return []
        held = {task.task_id for task in (*self._running, *self._queue)}
      ended = self._interrupt(held)
    if ended:
      logger.warning(f"{len(ended)} tasks were interrupted: how they ended is not known.")
      for row in ended:
        token = task_lines.set(TaskLines(row["task_id"], quiet=False))
        try:
          logger.warning(f"{row['name']}: interrupted {'while it ran' if row['started_at'] else 'before it started'}; "
                         "how it ended is not known")
        finally:
          task_lines.reset(token)
      self._emit(ended)
    return ended

  @contextmanager
  def _admitting(self):
    """The admission lock; a save that fails under it is told of once it is released."""
    try:
      with self._admission:
        yield
    except Exception:
      self._emit()
      raise

  def _try_save(self, save: Callable, *args):
    try:
      result = save(*args)
    except Exception as e:
      self.save_error = e
      raise
    self.save_error = None
    return result

  def check_save(self) -> bool:
    """Whether tasks can be stored now, tried by a write that changes nothing: it finds out while nothing else is saved, and
    lets the required tasks start again. Not tried, and False, while the restore replaces the database or once stopping."""
    with self._lock:
      if self._state == QueueState.STOPPING or any(task.task_id == self._restore_id for task in self._running):
        return False
    try:
      self._try_save(self._check)
    except Exception as e:
      logger.error(f"Tasks can't be stored, so required ones don't start: {e}")
    self._emit()
    return self.save_error is None

  def _store(self, changes: Changes) -> list:
    """Saves the tasks at their statuses, but those stored only if they fail, which `run_task` saves; the rows of those
    that ended. Raises when it can't, unless every one is best effort."""
    changes = [(task, status) for task, status in changes if task.store != Store.FAILURE]
    if not changes:
      return []
    try:
      return self._try_save(self._save, changes)
    except Exception as e:
      if any(task.store == Store.REQUIRED for task, _ in changes):
        raise
      logger.error(f"Could not store {', '.join(f'{task.name} {task.task_id} ({status})' for task, status in changes)}, "
                   f"which goes on: {e}")
      return []

  def _store_of(self, name: str) -> Store:
    if self._names is None:
      return Store.REQUIRED
    if name not in self._names:
      raise ValueError(f"Undeclared task name '{name}'")
    return self._names[name]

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
    if task.params.keys() & task.inputs.keys():
      raise ValueError(f"An argument is both a param and an input: {sorted(task.params.keys() & task.inputs.keys())}")
    try:
      json.dumps(task.params)
    except (TypeError, ValueError) as e:
      raise ValueError(f"Task params are recorded, so they must be JSON: {e}") from None
    if not all(isinstance(name, str) and isinstance(label, str) for name, label in task.labels.items()):
      raise ValueError(f"Task labels name each subject in text, not {task.labels!r}")

  def dispatch_tick(self) -> bool:
    """Start every pending task whose scopes conflict with no running task and no task queued before it, and the
    restore once nothing runs or waits. When it can't be stored, the required ones wait until a save succeeds and the others start.
    While a request is being admitted nothing does, rather than keep the event loop waiting. A waiting restore is given
    up then, since every request is refused until it ends: its row is left to `interrupt_lost`, the queue runs again,
    and True tells that what was refused meanwhile has to be asked again."""
    dropped = None
    if not self._admission.acquire(blocking=False):
      return False
    try:
      with self._lock:
        pending = next_to_start(self._state, self._queue, self._running, self._restore)
        restore = self._restore
      # A waiting restore is not held back but tried, and given up: it refuses every request until it ends.
      if self.save_error is not None and restore is None:
        pending = [task for task in pending if task.store != Store.REQUIRED]
      if not pending:
        return False
      loop = asyncio.get_running_loop()
      starting = [replace(task, started_at=utcnow(), lines=TaskLines(task.task_id, task.quiet)) for task in pending]
      try:
        self._store([(task, "running") for task in starting])
      except Exception as e:
        logger.error(f"Could not store the start of tasks, which wait until a save succeeds: {e}")
        with self._lock:
          if self._restore is not None:
            dropped, self._restore, self._state = self._restore, None, QueueState.RUNNING
        # Those left waiting go on holding back what conflicts with them.
        starting = [task for task in starting if task.store != Store.REQUIRED]
      waiting_tasks = {task.task_id: task for task in pending}
      with self._lock:
        for task in starting:
          waiting = waiting_tasks[task.task_id]
          if waiting is self._restore:
            self._restore = None
          else:
            self._queue.remove(waiting)
          token = CancelToken(loop)
          self._running.append(task)
          self._tokens[task.task_id] = token
          handle = asyncio.create_task(self.run_task(task, token))
          self._handles.add(handle)
          handle.add_done_callback(self._handles.discard)
    finally:
      self._admission.release()
    if dropped is not None:
      logger.error(f"Gave up {dropped.name} {dropped.task_id}, which could not start: ask for it again once the database can be "
                   "written. Requests are accepted again.")
    self._emit()
    return dropped is not None

  def _emit(self, ended: list | None = None):
    try:
      self._notify(ended or [])
    except Exception:
      logger.exception("The queue's change hook failed.")

  @staticmethod
  def _log_cancelled(tasks: list[QueuedTask]):
    """Log the pending tasks removed as cancelled: a line in the log of the request that removed them, and in each one's
    own log unless it is quiet."""
    for task in tasks:
      logger.info(f"Cancelled {task.name} {task.task_id}.")
      if not task.quiet:
        token = task_lines.set(TaskLines(task.task_id, quiet=False))
        try:
          logger.info(f"{task.name}: cancelled")
        finally:
          task_lines.reset(token)

  async def run_task(self, task: QueuedTask, token: CancelToken):
    task_id_token = task_id.set(task.task_id)
    times_token = task_times.set({"queued_at": task.queued_at, "started_at": task.started_at})
    lines_token = task_lines.set(task.lines)
    # Bind the task's pool so blocking offloads inside it (and the sync task
    # itself) flow to that executor without each call site naming it.
    executor_token = active_executor.set(self._executors[task.executor])
    cancel_var_token = cancel_token.set(token)
    # None when the exit cuts it off: how it would have ended isn't known, so it stays stored as not ended.
    status = "failed"
    try:
      token.check()
      logger.info(f"{task.name}: started")
      if iscoroutinefunction(task.task):
        await task.task(**task.params, **task.inputs)
      else:
        await run_in_executor_with_context(task.task, **task.params, **task.inputs)
      logger.info(f"{task.name}: completed")
      status = "completed"
    except TaskFailed:
      logger.error(f"{task.name}: failed")
    except TaskCancelled as cancelled:
      if cancelled.shutdown:
        logger.warning(f"{task.name}: interrupted by shutdown")
        status = None
      else:
        logger.info(f"{task.name}: cancelled")
        status = "cancelled"
    except asyncio.CancelledError:
      # Only an exit cuts a task off: any other is an error inside it, like one it raises.
      if self._state == QueueState.STOPPING:
        logger.warning(f"{task.name}: interrupted by shutdown")
        status = None
      else:
        logger.exception(f"{task.name}: failed")
      raise
    except Exception:
      logger.exception(f"{task.name}: failed")
    finally:
      if status in ("failed", "cancelled"):
        task.lines.release()
      cancel_token.reset(cancel_var_token)
      active_executor.reset(executor_token)
      task_lines.reset(lines_token)
      task_times.reset(times_token)
      task_id.reset(task_id_token)
      # Stored before it leaves the queue, or `interrupt_lost` would take it for lost in between.
      ended = []
      if status is not None and (status != "completed" or not task.quiet):
        try:
          ended = self._try_save(self._save, [(task, status)])
        except Exception as e:
          logger.error(f"Could not store the end of {task.name} {task.task_id} ({status}): {e}")
      with self._lock:
        self._running.remove(task)
        self._tokens.pop(task.task_id, None)
        self._cancelling.discard(task.task_id)
      self._emit(ended)
