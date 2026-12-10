"""The real TaskQueue under simulated load: container deploys, stops and reconciliations, host-wide worker changes,
domain syncs, certificate work, backups, restores, pauses and shutdowns, with random delays and failures. A task body
is a coroutine or a function that waits, fails, or blocks in its lane's thread; the checks are the queue's promises:
conflicting scopes never overlap, each request's outcome and the queue afterwards match a model written apart from the
queue, nothing is lost or run twice, and every task is recorded once, a quiet one only when it fails."""
import asyncio
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from utils.executor import active_executor, run_in_executor_with_context
from utils.logging import TaskFailed, task_id
from utils.queue import Cancelled, OnConflict, Outcome, QueueState, TaskQueue

# Worker counts of the lanes in utils.executor.LANES.
POOLS = {"main": 6, "common": 1}
ROOTS = frozenset({"worker", "domain", "certificate", "backup", "discovery", "settings", "metrics"})
GATE = object()    # a blocking call that ends when the test opens the thread gate


def conflict(first, second):
  """Two sets of scopes conflict when a scope of one equals, or is the parent of, a scope of the other."""
  return any(a == b or a.startswith(b + ":") or b.startswith(a + ":") for a in first for b in second)


def lane_of(scopes):
  """Every task that holds a scope runs on main; common runs housekeeping that holds none."""
  return "main" if scopes else "common"


def container(index, workers=3):
  return f"worker:w{index % workers}:container:c{index}"


def is_named(name, key, named):
  """Whether `named`, an entry of a request's `refused_by` or `cancels`, names a task of `name` and `key`."""
  return name == named[0] and tuple(key)[:len(named[1])] == tuple(named[1])


def lifecycle(sim, label, index, name, **options):
  """A user's Deploy or Stop: one lifecycle slot per container."""
  return sim.add(label, container(index), key=("lifecycle", f"c{index}"), name=name, on_conflict=OnConflict.REVISE,
                 **options)


class Job:
  """One request of the simulation. `hold` waits for `release()`, `delay` sleeps, `block` blocks in a thread of the
  lane (for a sync job the job itself runs there), `fail` raises, `during` runs just before the end, and `cleanup` makes
  a cancelled job wait for `end_cleanup()` before it ends. A `restore` is the platform restore, on the platform lane."""

  def __init__(self, sim, label, key, scopes, *, on_conflict, quiet, name=None, restore=False, hold=False, delay=0.0,
               block=None, fail=None, sync=False, during=None, cleanup=False):
    self.sim = sim
    self.label = label
    self.key = key
    self.name = name or key[0]
    self.scopes = frozenset(scopes)
    self.on_conflict = on_conflict
    self.quiet = quiet
    self.restore = restore
    self.hold = hold
    self.delay = delay
    self.block = block
    self.fail = fail
    self.during = during
    self.lane = "main" if restore else lane_of(self.scopes)
    self.gate = asyncio.Event()
    self.cleanup = asyncio.Event() if cleanup else None
    self.cleaning = self.cleaned = False
    self.runs = 0
    self.added = None
    self.cancelled = False      # its pending task was cancelled by request
    self.targeted = False       # running when an accepted request named it in `cancels`
    self.superseded = False     # pending when an accepted request named it in `cancels`
    self.task = self.run_sync if sync else self.run

  @property
  def outcome(self):
    return self.added.outcome

  def release(self):
    self.gate.set()

  def end_cleanup(self):
    self.cleanup.set()

  def raise_if_failing(self):
    if self.fail == "task":
      raise TaskFailed()
    if self.fail == "error":
      raise RuntimeError(f"{self.label} broke")

  async def run(self, label=None):
    self.sim.begin(self)
    try:
      if self.hold:
        await self.gate.wait()
      if self.delay:
        await asyncio.sleep(self.delay)
      if self.block is not None:
        await run_in_executor_with_context(self.sim.block_in_thread, self.lane, self.block)
      if self.during:
        self.during(self)
      self.raise_if_failing()
    except asyncio.CancelledError:
      if self.cleanup is not None:
        self.cleaning = True
        await self.cleanup.wait()
        self.cleaned = True
      raise
    finally:
      self.sim.finish(self)

  def run_sync(self, label=None):
    self.sim.begin(self)
    try:
      if self.block is not None:
        self.sim.block_in_thread(self.lane, self.block)
      if self.during:
        self.during(self)
      self.raise_if_failing()
    finally:
      self.sim.finish(self)


class Sim:
  def __init__(self):
    self.pools = {lane: ThreadPoolExecutor(max_workers=size, thread_name_prefix=f"sim-{lane}")
                  for lane, size in POOLS.items()}
    self.notified = 0
    self.queue = TaskQueue(ROOTS, self.pools, record=self.record, notify=self.notify)
    self.lock = threading.Lock()
    self.thread_gate = threading.Event()
    self.jobs = {}
    self.recorded = []          # (label, status) in the order recorded
    self.trace = []             # ("start" | "end", label) in the order the bodies ran
    self.active = {}            # label -> scopes of the bodies running now
    self.violations = []
    self.concurrent_max = 0
    self.in_thread = dict.fromkeys(POOLS, 0)
    self.max_in_thread = dict.fromkeys(POOLS, 0)
    self.verify_admission = True
    self.seen_key = None
    self.seen_notified = 0
    self.lists = []             # the jobs of each request of several, added together

  # --- what the bodies report

  def begin(self, job):
    with self.lock:
      for other, scopes in self.active.items():
        if conflict(job.scopes, scopes) or job.restore or self.jobs[other].restore:
          self.violations.append(f"{job.label} started while {other} was running")
      self.active[job.label] = job.scopes
      self.concurrent_max = max(self.concurrent_max, len(self.active))
      job.runs += 1
      self.trace.append(("start", job.label))

  def finish(self, job):
    with self.lock:
      self.active.pop(job.label, None)
      self.trace.append(("end", job.label))

  def block_in_thread(self, lane, seconds):
    with self.lock:
      self.in_thread[lane] += 1
      self.max_in_thread[lane] = max(self.max_in_thread[lane], self.in_thread[lane])
    try:
      if seconds is GATE:
        self.thread_gate.wait(timeout=10)
      else:
        time.sleep(seconds)
    finally:
      with self.lock:
        self.in_thread[lane] -= 1

  def notify(self):
    self.notified += 1

  def record(self, task, status):
    with self.lock:
      self.recorded.append((task.params["label"], status))

  # --- driving it

  def add(self, label, *scopes, **options):
    if not options.get("restore"):
      return self.add_together((label, scopes, options))[0]
    if "during" not in options:
      options["during"] = lambda job: self.queue.end_restore()
    before = self.before()
    job = self.job(label, scopes, **options)
    job.added = self.queue.request_restore(task=job.task, name=job.name, executor=job.lane, params={"label": label},
                                           labels={"Job": label}, task_id=label)
    if before:
      self.check_admission([job], before)
    return job

  def add_together(self, *requests):
    """Requests added in one call, each (label, scopes, options), as a bulk request does."""
    before = self.before()
    jobs = [self.job(label, scopes, **options) for label, scopes, options in requests]
    answers = self.queue.add_tasks(*(dict(
        task=job.task, key=job.key, name=job.name, scopes=set(job.scopes), executor=job.lane, params={"label": job.label},
        labels={"Job": job.label}, task_id=job.label, on_conflict=job.on_conflict, quiet=job.quiet,
        refused_by=job.refused_by, cancels=job.cancels, after=job.after) for job in jobs))
    for job, added in zip(jobs, answers):
      job.added = added
    if len(jobs) > 1:
      with self.lock:
        self.lists.append(jobs)
    if before:
      self.check_admission(jobs, before)
    return jobs

  def before(self):
    if not self.verify_admission:
      return None
    snapshot = self.queue.snapshot()
    return snapshot["running"], snapshot["queued"], self.queue.state

  def job(self, label, scopes, key=None, name=None, on_conflict=OnConflict.DEDUP, quiet=False, refused_by=(),
          cancels=(), after=None, **options):
    job = Job(self, label, key or (label,), scopes, on_conflict=on_conflict, quiet=quiet, name=name, **options)
    job.after = after
    job.refused_by, job.cancels = (tuple((named, tuple(prefix)) for named, prefix in entries)
                                   for entries in (refused_by, cancels))
    with self.lock:
      self.jobs[label] = job
    return job

  def cancel(self, key=None, name=None, scope=None):
    """Cancel pending tasks, checked against the model: the pending ones with the key, the name and a scope at or below
    `scope` (each when given) go, except the restore, and nothing else changes."""
    before = self.queue.snapshot() if self.verify_admission else None
    notified = self.notified
    cancelled = self.queue.cancel(key, name, scope)
    for label in cancelled:
      self.jobs[label].cancelled = True
    if before:
      expected = [entry["task_id"] for entry in before["queued"]
                  if (key is None or tuple(entry["key"]) == tuple(key)) and (name is None or entry["name"] == name)
                  and (scope is None or any(scope == held or held.startswith(scope + ":") for held in entry["scopes"]))
                  and not self.jobs[entry["task_id"]].restore]
      assert cancelled == expected, f"cancelling {key} {name} {scope} cancelled {cancelled}, the model says {expected}"
      after = self.queue.snapshot()
      assert [entry["task_id"] for entry in after["queued"]] == [
          entry["task_id"] for entry in before["queued"] if entry["task_id"] not in expected]
      assert after["running"] == before["running"]
      assert (self.notified > notified) == bool(cancelled), f"the cancel announced {self.notified - notified}"
    return cancelled

  def cancel_task(self, label):
    """Cancel one task by its id, checked against the model: a pending one goes and nothing else changes, a running
    one stays listed as running, and the answer says which it was."""
    before = self.queue.snapshot()
    job = self.jobs.get(label)
    answer = self.queue.cancel_task(label)
    after = self.queue.snapshot()
    queued, running = ([entry["task_id"] for entry in before[part]] for part in ("queued", "running"))
    if answer == Cancelled.REMOVED:
      job.cancelled = True
      assert [entry["task_id"] for entry in after["queued"]] == [task_id for task_id in queued if task_id != label]
    else:
      if answer == Cancelled.CANCELLING:
        job.targeted = True
      assert after["queued"] == before["queued"]
    assert after["running"] == before["running"]
    expected = (Cancelled.UNKNOWN if label not in queued + running
                else Cancelled.KEPT if job.restore or job.task != job.run
                else Cancelled.REMOVED if label in queued
                else Cancelled.CANCELLING)
    assert answer == expected, f"cancelling {label} answered {answer}, the model says {expected}"
    return answer

  def perform(self, label, scopes, options):
    """A request from `random_operation`: a cancel, or a task to add."""
    options = dict(options)
    if "cancel" in options:
      return self.cancel(**options["cancel"])
    return self.add(label, *scopes, **options)

  def check_admission(self, jobs, before):
    """The queue's answers and its queue afterwards against a model written apart from the queue's own code: each
    request in turn against the queue the ones before it leave, and none of them applied when one is busy or
    blocked."""
    running, queued, state = before
    running_quiet = {entry["task_id"]: entry["quiet"] for entry in running}
    queue = [(entry["task_id"], tuple(entry["key"]), set(entry["scopes"]), entry["quiet"]) for entry in queued]
    unchanged = (list(queue), dict(running_quiet))
    expected, effects = [], []   # effects: (job, attribute, value), set once the requests are applied
    for job in jobs:
      def same(entry_key):
        return entry_key == tuple(job.key)

      blocking = [(named, entry_id) for named in job.refused_by
                  for entry_id, entry_name, entry_key in [
                      *((entry["task_id"], entry["name"], entry["key"]) for entry in running),
                      *((entry_id, self.jobs[entry_id].name, entry_key) for entry_id, entry_key, _, _ in queue)]
                  if is_named(entry_name, entry_key, named)]
      outcome, task_id_ = Outcome.ACCEPTED, job.label
      if job.restore:
        if state == QueueState.RUNNING:
          queue.append((job.label, tuple(job.key), set(), False))
        else:
          outcome, task_id_ = Outcome.REFUSED, None
      elif state == QueueState.RESTORING:
        outcome, task_id_ = Outcome.REFUSED, None
      elif state == QueueState.STOPPING:
        outcome = Outcome.REFUSED
      elif blocking:
        outcome, task_id_ = Outcome.BLOCKED, blocking[0][1]
      elif job.on_conflict == OnConflict.DEDUP and (
              any(same(key) for _, key, _, _ in queue) or any(same(tuple(entry["key"])) for entry in running)):
        outcome = Outcome.EXISTING
        task_id_ = next(entry_id for entry_id, key, _, _ in [
            *queue, *((entry["task_id"], tuple(entry["key"]), None, None) for entry in running)] if same(key))
      elif job.on_conflict == OnConflict.REVISE and any(same(tuple(entry["key"])) for entry in running):
        outcome = Outcome.BUSY
        task_id_ = next(entry["task_id"] for entry in running if same(tuple(entry["key"])))
      else:
        if job.on_conflict in (OnConflict.REPLACE, OnConflict.REVISE):
          queue = [entry for entry in queue if not same(entry[1])]
        for entry in running:
          other = self.jobs[entry["task_id"]]
          if other.task == other.run and any(is_named(entry["name"], entry["key"], named) for named in job.cancels):
            effects.append((other, "targeted", True))
        cleared = [entry for entry in queue
                   if any(is_named(self.jobs[entry[0]].name, entry[1], named) for named in job.cancels)]
        for entry in cleared:
          effects += [(self.jobs[entry[0]], "cancelled", True), (self.jobs[entry[0]], "superseded", True)]
        queue = [entry for entry in queue if entry not in cleared]
        queue.append((job.label, tuple(job.key), set(job.scopes), job.quiet))
      expected.append((outcome, task_id_))
    if any(outcome in (Outcome.BUSY, Outcome.BLOCKED) for outcome, _ in expected):
      expected = [(outcome, task_id_) if outcome in (Outcome.BUSY, Outcome.BLOCKED) else (Outcome.WITHHELD, None)
                  for outcome, task_id_ in expected]
      queue, running_quiet = unchanged
    else:
      for job, attribute, value in effects:
        setattr(job, attribute, value)

    for job, (outcome, task_id_) in zip(jobs, expected):
      assert (job.outcome, job.added.task_id) == (outcome, task_id_), (
          f"{job.label}: {job.added}, the model says {outcome} {task_id_}")
    labels = [job.label for job in jobs]
    snapshot = self.queue.snapshot()
    actual_queue = [(entry["task_id"], entry["quiet"]) for entry in snapshot["queued"]]
    assert actual_queue == [(label, quiet) for label, _, _, quiet in queue], (
        f"{labels}: the queue is {actual_queue}, the model says {queue}")
    actual_running = {entry["task_id"]: entry["quiet"] for entry in snapshot["running"]}
    assert actual_running == running_quiet, f"{labels}: running {actual_running}, the model says {running_quiet}"

  def expected_starts(self):
    """What a dispatch tick starts, from the queue as it is now, by a model written apart from the queue's own."""
    snapshot = self.queue.snapshot()
    state = self.queue.state
    if state not in (QueueState.RUNNING, QueueState.RESTORING):
      return []
    pending = [entry for entry in snapshot["queued"] if not self.jobs[entry["task_id"]].restore]
    restores = [entry["task_id"] for entry in snapshot["queued"] if self.jobs[entry["task_id"]].restore]
    if restores and not pending and not snapshot["running"]:
      return restores
    held = [set(entry["scopes"]) for entry in snapshot["running"]]
    waiting = {entry["task_id"] for entry in snapshot["running"] + snapshot["queued"]}
    starts = []
    for entry in pending:
      scopes = set(entry["scopes"])
      after = self.jobs[entry["task_id"]].after
      if (after is None or after not in waiting) and not any(conflict(scopes, other) for other in held):
        starts.append(entry["task_id"])
      held.append(scopes)
    return starts

  def entries(self):
    snapshot = self.queue.snapshot()
    return snapshot["running"] + snapshot["queued"]

  def running(self):
    return [entry["params"]["label"] for entry in self.queue.snapshot()["running"]]

  def queued(self):
    return [entry["params"]["label"] for entry in self.queue.snapshot()["queued"]]

  def starts(self):
    return [label for kind, label in self.trace if kind == "start"]

  async def settle(self, rounds=10):
    for _ in range(rounds):
      self.queue.dispatch_tick()
      await asyncio.sleep(0)

  async def until(self, condition, timeout=30):
    deadline = time.monotonic() + timeout
    while True:
      self.queue.dispatch_tick()
      if condition():
        return
      if time.monotonic() > deadline:
        raise AssertionError(f"timed out: running={self.running()} queued={self.queued()} state={self.queue.state}")
      await asyncio.sleep(0.002)

  async def drain(self, timeout=30):
    await self.until(lambda: not self.entries(), timeout)

  async def run_ticker(self, stop, every=0.001):
    """The scheduler's one-second dispatch tick, sped up, checking each tick against the model of dispatch."""
    while not stop.is_set():
      before = self.running()
      expected = self.expected_starts() if self.verify_admission else None
      self.queue.dispatch_tick()
      snapshot = self.queue.snapshot()
      after = [entry["params"]["label"] for entry in snapshot["running"]]
      if after[:len(before)] != before:
        self.violations.append(f"the running tasks {before} became {after}")
      if expected is not None and after[len(before):] != expected:
        self.violations.append(f"a tick started {after[len(before):]}, the model says {expected}")
      self.check_snapshot(snapshot)
      key = (tuple(after), tuple(entry["params"]["label"] for entry in snapshot["queued"]), self.queue.state)
      if self.verify_admission and key != self.seen_key and self.seen_key is not None and self.notified == self.seen_notified:
        self.violations.append(f"the queue went from {self.seen_key} to {key} without a change being announced")
      self.seen_key, self.seen_notified = key, self.notified
      await asyncio.sleep(every)

  def check_snapshot(self, snapshot):
    running = snapshot["running"]
    for index, first in enumerate(running):
      for second in running[index + 1:]:
        if (conflict(first["scopes"], second["scopes"]) or self.jobs[first["task_id"]].restore
                or self.jobs[second["task_id"]].restore):
          self.violations.append(f"{first['task_id']} and {second['task_id']} are both running")
    labels = [entry["task_id"] for entry in running + snapshot["queued"]]
    if len(labels) != len(set(labels)):
      self.violations.append(f"a task is listed twice: {labels}")
    for entry in running + snapshot["queued"]:
      job = self.jobs[entry["task_id"]]
      if (entry["name"], tuple(entry["key"]), entry["labels"]) != (job.name, tuple(job.key), {"Job": job.label}):
        self.violations.append(f"{job.label} is listed as {entry['name']} {entry['key']} {entry['labels']}")

  def verify(self):
    """Every promise at once, once the queue is idle."""
    assert self.violations == []
    for jobs in self.lists:
      outcomes = [job.outcome for job in jobs]
      others = [outcome for outcome in outcomes if outcome not in (Outcome.BUSY, Outcome.BLOCKED)]
      withheld = len(others) < len(outcomes)
      assert all((outcome == Outcome.WITHHELD) == withheld for outcome in others), (
          f"{[job.label for job in jobs]} were admitted in part: {outcomes}")
    assert self.queue.snapshot() == {"running": [], "queued": []}
    assert self.queue.state == QueueState.RUNNING
    assert self.active == {}
    statuses = {}
    for label, status in self.recorded:
      statuses.setdefault(label, []).append(status)
    assert set(statuses) <= set(self.jobs), "a task nobody added was recorded"
    for label, job in self.jobs.items():
      recorded = statuses.get(label, [])
      assert job.runs <= 1, f"{label} ran {job.runs} times"
      if job.outcome in (Outcome.EXISTING, Outcome.BUSY, Outcome.BLOCKED):
        assert job.runs == 0 and recorded == [], f"{label} was {job.outcome.value} with {job.added.task_id} but left a trace"
        if job.outcome == Outcome.BLOCKED:
          named, blocking = job.added.blocked_by, self.jobs[job.added.task_id]
          assert named in job.refused_by and is_named(blocking.name, blocking.key, named), (
              f"{label} was blocked by {job.added.task_id}, whose key it is not refused by")
        else:
          assert self.jobs[job.added.task_id].key == job.key, f"{label} was given a task with another key"
        continue
      if job.outcome == Outcome.WITHHELD:
        assert job.runs == 0 and recorded == [], f"{label} was withheld but left a trace"
        continue
      if job.outcome == Outcome.REFUSED:
        assert job.runs == 0, f"{label} was refused but ran"
        expected = ["cancelled"] if job.added.task_id and not job.quiet else []
        assert recorded == expected, f"{label} was refused and recorded {recorded}"
        continue
      if job.runs == 1:
        ending = "failed" if job.fail else "completed"
      else:
        assert self.superseded_later(job) or job.cancelled, f"{label} was accepted and never ran"
        ending = "cancelled"
      expected = [["failed"]] if ending == "failed" else [[] if job.quiet else [ending]]
      # Without the admission model, a running coroutine whose key an accepted request named in `cancels` may have been
      # cancelled by it.
      if job.runs == 1 and (job.targeted or not self.verify_admission and job.task == job.run and any(
              other.outcome == Outcome.ACCEPTED and any(is_named(job.name, job.key, named) for named in other.cancels)
              for other in self.jobs.values())):
        expected.append(["cancelled"])
      assert recorded in expected, f"{label}: recorded {recorded}, expected one of {expected}"

  def superseded_later(self, job):
    """A pending task is replaced by a later accepted REPLACE or REVISE with the same key, or superseded by an accepted
    request that names it in `cancels`, whatever admitted it."""
    return any(other.outcome == Outcome.ACCEPTED and other is not job and (
        (other.on_conflict in (OnConflict.REPLACE, OnConflict.REVISE) and other.key == job.key)
        or any(is_named(job.name, job.key, named) for named in other.cancels))
        for other in self.jobs.values())

  async def close(self):
    self.thread_gate.set()
    for job in list(self.jobs.values()):
      job.release()
    self.queue.resume()
    try:
      await self.drain(timeout=5)
    except AssertionError:
      pass
    for pool in self.pools.values():
      pool.shutdown(wait=False, cancel_futures=True)


@pytest.fixture
async def sim():
  sim = Sim()
  yield sim
  await sim.close()


# --- container operations

class TestContainerOperations:
  async def test_containers_deploy_in_parallel(self, sim):
    jobs = [sim.add(f"deploy#{i}", container(i), key=("deploy", f"c{i}"), hold=True) for i in range(10)]
    await sim.settle()
    assert len(sim.running()) == 10 and sim.queued() == []
    for job in jobs:
      job.release()
    await sim.drain()
    sim.verify()
    assert sim.concurrent_max == 10

  async def test_operations_on_one_container_run_one_at_a_time_in_the_order_added(self, sim):
    jobs = [sim.add(f"op#{i}", container(1), key=("op", "c1"), on_conflict=OnConflict.QUEUE, hold=True)
            for i in range(6)]
    for job in jobs:
      await sim.settle()
      assert sim.running() == [job.label]
      job.release()
    await sim.drain()
    sim.verify()
    assert sim.starts() == [job.label for job in jobs]

  async def test_a_lifecycle_request_while_one_runs_is_busy_and_accepted_after_it(self, sim):
    first = lifecycle(sim, "deploy#1", 1, "deploy", hold=True)
    await sim.settle()
    for label, name in (("deploy#2", "deploy"), ("stop#1", "stop")):
      busy = lifecycle(sim, label, 1, name)
      assert (busy.outcome, busy.added.task_id) == (Outcome.BUSY, "deploy#1")
    assert sim.queued() == []
    first.release()
    await sim.drain()
    assert lifecycle(sim, "stop#2", 1, "stop").outcome == Outcome.ACCEPTED
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["deploy#1", "stop#2"]

  async def test_the_latest_lifecycle_request_replaces_the_pending_one_while_maintenance_holds_the_container(self, sim):
    backup = sim.add("backup", container(1), key=("backup", "c1"), hold=True)
    await sim.settle()
    for label, name in (("deploy#1", "deploy"), ("stop#1", "stop"), ("deploy#2", "deploy")):
      assert lifecycle(sim, label, 1, name).outcome == Outcome.ACCEPTED
      assert sim.queued() == [label]
    backup.release()
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["backup", "deploy#2"]
    assert sorted(sim.recorded) == [("backup", "completed"), ("deploy#1", "cancelled"), ("deploy#2", "completed"),
                                    ("stop#1", "cancelled")]

  async def test_a_pending_lifecycle_request_is_cancelled_and_a_running_one_is_not(self, sim):
    running = lifecycle(sim, "deploy#1", 1, "deploy", hold=True)
    backup = sim.add("backup", container(2), key=("backup", "c2"), hold=True)
    await sim.settle()
    pending = lifecycle(sim, "stop#2", 2, "stop")
    assert sim.cancel(("lifecycle", "c1")) == []
    assert sim.cancel(("lifecycle", "c2")) == ["stop#2"]
    assert sim.cancel(("lifecycle", "c2")) == []
    assert sim.running() == ["deploy#1", "backup"] and sim.queued() == []
    running.release()
    backup.release()
    await sim.drain()
    sim.verify()
    assert pending.runs == 0 and ("stop#2", "cancelled") in sim.recorded

  async def test_a_delete_supersedes_the_containers_queued_tasks_it_names_and_waits_for_the_running_one(self, sim):
    running = lifecycle(sim, "deploy#1", 1, "deploy", hold=True)
    await sim.settle()
    backup = sim.add("backup", container(1), key=("backup", "c1"))
    other = lifecycle(sim, "deploy#2", 2, "deploy", hold=True)
    delete = sim.perform("delete", [container(1)], dict(key=("delete", "c1"), name="delete",
                                                        on_conflict=OnConflict.REPLACE, cancels=[("backup", ("backup", "c1"))]))
    assert (backup.cancelled, other.cancelled, delete.outcome) == (True, False, Outcome.ACCEPTED)
    await sim.settle()
    assert sim.queued() == ["delete"]
    running.release()
    other.release()
    await sim.drain()
    sim.verify()
    assert sim.trace.index(("start", "delete")) > sim.trace.index(("end", "deploy#1"))

  async def test_a_host_wide_change_waits_for_the_hosts_containers_and_holds_them_back_but_not_another_hosts(self, sim):
    a = sim.add("deploy-a", "worker:w1:container:ca", hold=True)
    b = sim.add("deploy-b", "worker:w1:container:cb", hold=True)
    await sim.settle()
    setup = sim.add("setup-w1", "worker:w1", key=("setup", "w1"), hold=True)
    await sim.settle()
    assert sim.queued() == ["setup-w1"]
    a.release()
    await sim.settle()
    assert sim.queued() == ["setup-w1"]
    b.release()
    await sim.settle()
    assert sim.running() == ["setup-w1"]
    late = sim.add("deploy-c", "worker:w1:container:cc")
    other = sim.add("deploy-d", "worker:w2:container:cd")
    await sim.settle()
    assert sim.queued() == ["deploy-c"] and other.runs == 1
    setup.release()
    await sim.drain()
    sim.verify()
    assert sim.starts().index("deploy-c") > sim.starts().index("setup-w1")
    assert late.runs == 1

  async def test_a_failing_deploy_frees_its_container_and_leaves_the_others_alone(self, sim):
    lifecycle(sim, "deploy-a", 1, "deploy", fail="error")
    sim.add("backup-a", container(1), key=("backup", "c1"))
    lifecycle(sim, "deploy-b", 2, "deploy", fail="task")
    lifecycle(sim, "deploy-c", 3, "deploy")
    await sim.drain()
    sim.verify()
    assert sorted(sim.recorded) == [("backup-a", "completed"), ("deploy-a", "failed"), ("deploy-b", "failed"),
                                    ("deploy-c", "completed")]
    assert sim.trace.index(("start", "backup-a")) > sim.trace.index(("end", "deploy-a"))

  async def test_blocking_work_of_many_deploys_is_limited_by_the_size_of_the_lane(self, sim):
    for index in range(10):
      sim.add(f"deploy#{index}", container(index), block=GATE)
    await sim.until(lambda: sim.in_thread["main"] == POOLS["main"])
    await asyncio.sleep(0.05)
    assert sim.in_thread["main"] == POOLS["main"]
    assert len(sim.running()) == 10
    sim.thread_gate.set()
    await sim.drain()
    sim.verify()
    assert sim.max_in_thread["main"] == POOLS["main"]

  async def test_a_task_that_adds_another_does_not_wait_for_it(self, sim):
    def add_children(job):
      sim.add("child-same", container(1), on_conflict=OnConflict.QUEUE)
      sim.add("child-other", container(2))

    parent = sim.add("parent", container(1), hold=True, during=add_children)
    await sim.settle()
    parent.release()
    await sim.drain()
    sim.verify()
    assert sim.trace.index(("end", "parent")) < sim.trace.index(("start", "child-same"))


# --- reconciliations

class TestReconciliations:
  def reconcile(self, sim, label, index, quiet=True, **options):
    return sim.add(label, container(index), key=("reconcile", f"c{index}"), on_conflict=OnConflict.REPLACE,
                   quiet=quiet, **options)

  async def test_requests_during_a_deploy_become_one_that_runs_after_it(self, sim):
    deploy = sim.add("deploy", container(1), hold=True)
    await sim.settle()
    requests = [self.reconcile(sim, f"reconcile#{i}", 1) for i in range(5)]
    assert sim.queued() == ["reconcile#4"]
    assert all(request.outcome == Outcome.ACCEPTED for request in requests)
    deploy.release()
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["deploy", "reconcile#4"]

  async def test_a_request_while_one_runs_keeps_exactly_one_more_run(self, sim):
    first = self.reconcile(sim, "reconcile#1", 1, hold=True)
    await sim.settle()
    self.reconcile(sim, "reconcile#2", 1)
    self.reconcile(sim, "reconcile#3", 1)
    assert sim.running() == ["reconcile#1"] and sim.queued() == ["reconcile#3"]
    first.release()
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["reconcile#1", "reconcile#3"]

  async def test_the_requests_of_different_containers_do_not_replace_each_other(self, sim):
    sim.add("deploy-1", container(1), hold=True)
    sim.add("deploy-2", container(2), hold=True)
    await sim.settle()
    for round_ in range(3):
      self.reconcile(sim, f"reconcile-1#{round_}", 1)
      self.reconcile(sim, f"reconcile-2#{round_}", 2)
    assert sorted(sim.queued()) == ["reconcile-1#2", "reconcile-2#2"]

  async def test_a_deploy_holds_up_only_its_own_container(self, sim):
    sim.add("deploy-1", container(1), hold=True)
    await sim.settle()
    self.reconcile(sim, "reconcile-1", 1)
    self.reconcile(sim, "reconcile-2", 2)
    await sim.until(lambda: "reconcile-2" in sim.starts())
    assert sim.queued() == ["reconcile-1"]

  async def test_a_failing_reconciliation_is_recorded_and_the_next_request_still_runs(self, sim):
    self.reconcile(sim, "reconcile#1", 1, fail="error")
    await sim.drain()
    self.reconcile(sim, "reconcile#2", 1)
    await sim.drain()
    sim.verify()
    assert sim.recorded == [("reconcile#1", "failed")]
    assert sim.starts() == ["reconcile#1", "reconcile#2"]

  async def test_a_flood_of_requests_never_leaves_more_than_one_waiting_per_container(self, sim):
    deploys = [sim.add(f"deploy-{index}", container(index), hold=True) for index in range(6)]
    await sim.settle()
    for request in range(120):
      for index in range(6):
        self.reconcile(sim, f"reconcile-{index}#{request}", index)
      assert len(sim.queued()) == 6
    for deploy in deploys:
      deploy.release()
    await sim.drain()
    sim.verify()
    assert sorted(label for label in sim.starts() if label.startswith("reconcile")) == [
        f"reconcile-{index}#119" for index in range(6)]

  async def test_a_quiet_request_replacing_a_users_pending_one_stays_quiet(self, sim):
    deploy = sim.add("deploy", container(1), hold=True)
    await sim.settle()
    self.reconcile(sim, "background", 1)
    self.reconcile(sim, "user", 1, quiet=False)
    self.reconcile(sim, "background#2", 1)
    deploy.release()
    await sim.drain()
    sim.verify()
    assert sorted(sim.recorded) == [("deploy", "completed"), ("user", "cancelled")]

  async def test_a_visible_request_joining_a_running_quiet_task_leaves_it_quiet(self, sim):
    background = sim.add("background", "worker:observations", key=("observe",), quiet=True, hold=True)
    await sim.settle()
    user = sim.add("user", "worker:observations", key=("observe",))
    assert (user.outcome, user.added.task_id) == (Outcome.EXISTING, "background")
    background.release()
    await sim.drain()
    sim.verify()
    assert sim.recorded == []


# --- keys across scopes

class TestKeysAcrossScopes:
  def sync(self, sim, label, worker, **options):
    return sim.add(label, "domain:id:d1", f"worker:{worker}:routing:api", key=("sync_domain", "d1"),
                   on_conflict=OnConflict.REPLACE, quiet=True, **options)

  async def test_a_domain_sync_after_a_move_replaces_the_pending_one_for_the_old_worker(self, sim):
    sim.add("observe", "domain:id:d1", hold=True)
    await sim.settle()
    old = self.sync(sim, "sync-w1", "w1")
    new = self.sync(sim, "sync-w2", "w2")
    assert sim.queued() == ["sync-w2"] and (old.outcome, new.outcome) == (Outcome.ACCEPTED, Outcome.ACCEPTED)
    sim.jobs["observe"].release()
    await sim.drain()
    sim.verify()
    assert old.runs == 0 and new.runs == 1

  async def test_the_successor_on_another_worker_waits_for_the_running_sync_through_the_domain(self, sim):
    running = self.sync(sim, "sync-w1", "w1", hold=True)
    await sim.settle()
    self.sync(sim, "sync-w2", "w2")
    await sim.settle()
    assert sim.running() == ["sync-w1"] and sim.queued() == ["sync-w2"]
    running.release()
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["sync-w1", "sync-w2"]

  async def test_different_keys_on_the_same_scopes_both_queue(self, sim):
    sim.add("hold", container(1), hold=True)
    await sim.settle()
    deploy = lifecycle(sim, "deploy", 1, "deploy")
    backup = sim.add("backup", container(1), key=("backup", "c1"))
    assert (deploy.outcome, backup.outcome) == (Outcome.ACCEPTED, Outcome.ACCEPTED)
    sim.jobs["hold"].release()
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["hold", "deploy", "backup"]


# --- broad work

class TestBroadWork:
  async def test_certificate_renewal_runs_beside_containers_and_distribution_waits_only_for_it(self, sim):
    renewal = sim.add("renew", "certificate", hold=True)
    deploy = sim.add("deploy", "worker:w1:container:c1", hold=True)
    await sim.settle()
    sim.add("distribute-w1", "certificate", "worker:w1:tls", key=("distribute", "w1"))
    await sim.settle()
    assert sorted(sim.running()) == ["deploy", "renew"] and sim.queued() == ["distribute-w1"]
    renewal.release()
    await sim.settle()
    assert "distribute-w1" in sim.starts()
    deploy.release()
    await sim.drain()
    sim.verify()

  async def test_a_host_wide_change_starts_once_the_work_queued_before_it_ends_and_holds_back_the_hosts_later_work(self, sim):
    first = sim.add("deploy#0", "worker:w1:container:c0", hold=True)
    await sim.settle()
    reboot = sim.add("reboot", "worker:w1", key=("reboot", "w1"), hold=True)
    for index in range(1, 4):
      sim.add(f"deploy#{index}", f"worker:w1:container:c{index}")
    elsewhere = sim.add("elsewhere", "worker:w2:container:c9", hold=True)
    await sim.settle()
    assert sim.running() == ["deploy#0", "elsewhere"]
    first.release()
    await sim.settle()
    assert sim.running() == ["elsewhere", "reboot"] and sim.queued() == ["deploy#1", "deploy#2", "deploy#3"]
    reboot.release()
    elsewhere.release()
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["deploy#0", "elsewhere", "reboot", "deploy#1", "deploy#2", "deploy#3"]

  async def test_certificate_work_never_overlaps_and_keeps_its_order(self, sim):
    jobs = [sim.add(f"certificate#{i}", "certificate", key=("certificate", f"{i}"), on_conflict=OnConflict.QUEUE,
                    delay=0.003) for i in range(8)]
    await sim.drain()
    sim.verify()
    assert sim.starts() == [job.label for job in jobs]

  async def test_a_worker_observation_that_is_still_running_is_not_started_twice(self, sim):
    first = sim.add("observe#1", "worker:observations", key=("observe",), quiet=True, hold=True)
    await sim.settle()
    for index in range(2, 6):
      assert sim.add(f"observe#{index}", "worker:observations", key=("observe",), quiet=True).outcome == Outcome.EXISTING
    first.release()
    await sim.drain()
    sim.verify()

  async def test_settings_checks_and_metrics_go_on_beside_a_host_wide_change(self, sim):
    setup = sim.add("setup", "worker:w1", hold=True)
    await sim.settle()
    sim.add("check", "settings:s3", quiet=True, hold=True)
    sim.add("collect", "metrics:manager", quiet=True, hold=True)
    await sim.settle()
    assert sorted(sim.running()) == ["check", "collect", "setup"]
    setup.release()
    sim.jobs["check"].release()
    sim.jobs["collect"].release()
    await sim.drain()
    sim.verify()


# --- a task after another

def build(sim, label, worker, application="a1", **options):
  """An application's build on a build worker's build lock: the latest replaces a pending one and cancels a running
  one."""
  return label, [f"worker:{worker}:build"], dict(key=("build", application), name="build", on_conflict=OnConflict.REPLACE,
                                                 cancels=[("build", ("build", application))], **options)


def deploy_after(label, index, after, **options):
  return label, [container(index)], dict(key=("lifecycle", f"c{index}"), name="deploy", on_conflict=OnConflict.REVISE,
                                         after=after, **options)


class TestAfter:
  async def test_a_task_waits_while_its_build_runs_and_starts_when_it_finishes(self, sim):
    first, deploy = sim.add_together(build(sim, "build", "w0", hold=True), deploy_after("deploy", 1, "build"))
    await sim.settle()
    assert sim.running() == ["build"] and sim.queued() == ["deploy"]
    assert [entry["after"] for entry in sim.queue.snapshot()["queued"]] == ["build"]
    first.release()
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["build", "deploy"]

  @pytest.mark.parametrize("fail", ["task", "error"])
  async def test_a_failed_build_releases_its_tasks(self, sim, fail):
    first, deploy = sim.add_together(build(sim, "build", "w0", hold=True, fail=fail), deploy_after("deploy", 1, "build"))
    await sim.settle()
    first.release()
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["build", "deploy"] and ("build", "failed") in sim.recorded

  async def test_a_running_build_cancelled_releases_its_tasks_and_cancelling_it_cancels_none_of_them(self, sim):
    sim.add_together(build(sim, "build", "w0", hold=True), deploy_after("deploy#1", 1, "build"),
                     deploy_after("deploy#2", 2, "build", hold=True))
    await sim.settle()
    stop = sim.add("stop", container(3), key=("stop", "c3"), cancels=[("build", ("build", "a1"))])
    assert sim.jobs["build"].targeted
    await sim.until(lambda: "deploy#2" in sim.running())
    sim.jobs["deploy#2"].release()
    await sim.drain()
    sim.verify()
    assert stop.outcome == Outcome.ACCEPTED
    assert ("build", "cancelled") in sim.recorded
    assert {("deploy#1", "completed"), ("deploy#2", "completed")} <= set(sim.recorded)

  async def test_a_running_build_named_by_several_requests_is_cancelled_once(self, sim):
    first, = sim.add_together(build(sim, "build", "w0", hold=True))
    await sim.settle()
    cancelled = []
    handle = sim.queue._handles["build"]
    original = handle.cancel
    handle.cancel = lambda *args: cancelled.append(1) or original(*args)
    sim.add_together(*((f"stop#{index}", [container(index)], dict(key=("stop", f"c{index}"),
                                                                  cancels=[("build", ("build", "a1"))]))
                       for index in range(3)))
    await sim.drain()
    sim.verify()
    assert cancelled == [1] and sim.recorded.count(("build", "cancelled")) == 1

  async def test_a_pending_build_superseded_releases_its_tasks_behind_the_new_one(self, sim):
    busy = sim.add("busy", "worker:w0:build", hold=True)
    await sim.settle()
    sim.add_together(build(sim, "build#1", "w0"), deploy_after("deploy#1", 1, "build#1", hold=True))
    await sim.settle()
    assert sim.queued() == ["build#1", "deploy#1"]
    sim.add_together(build(sim, "build#2", "w0"), deploy_after("deploy#2", 2, "build#2"))
    await sim.until(lambda: "deploy#1" in sim.running())
    assert sim.queued() == ["build#2", "deploy#2"] and ("build#1", "cancelled") in sim.recorded
    busy.release()
    sim.jobs["deploy#1"].release()
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["busy", "deploy#1", "build#2", "deploy#2"]

  async def test_a_waiting_task_holds_its_turn_on_its_scopes(self, sim):
    first, deploy = sim.add_together(build(sim, "build", "w0", hold=True), deploy_after("deploy", 1, "build"))
    later = sim.add("later", container(1), key=("later", "c1"))
    elsewhere = sim.add("elsewhere", container(2), key=("elsewhere", "c2"), hold=True)
    await sim.settle()
    assert sim.running() == ["build", "elsewhere"] and sim.queued() == ["deploy", "later"]
    first.release()
    elsewhere.release()
    await sim.drain()
    sim.verify()
    assert sim.starts().index("deploy") < sim.starts().index("later")

  async def test_no_deadlock_with_host_wide_tasks_between_two_build_workers(self, sim):
    """Deploys on w0 and w1 each wait for a build on the other worker, and each worker's host-wide task waits behind
    the Deploy on it: the builds hold only their build locks, ahead of everything that waits on them."""
    builds = []
    for worker, target, index in (("w0", "w1", 1), ("w1", "w0", 0)):
      jobs = sim.add_together(build(sim, f"build-{worker}", worker, application=worker, hold=True),
                              (f"deploy-{target}", [f"worker:{target}:container:c{index}"],
                               dict(key=("lifecycle", f"c{index}"), name="deploy", on_conflict=OnConflict.REVISE,
                                    after=f"build-{worker}")))
      builds.append(jobs[0])
    converges = [sim.add(f"converge-{worker}", f"worker:{worker}", key=("converge", worker)) for worker in ("w0", "w1")]
    await sim.settle()
    assert sorted(sim.running()) == ["build-w0", "build-w1"]
    assert sim.queued() == ["deploy-w1", "deploy-w0", "converge-w0", "converge-w1"]
    for job in builds:
      job.release()
    await sim.drain()
    sim.verify()
    assert all(job.runs == 1 for job in converges)
    starts = sim.starts()
    for worker in ("w0", "w1"):
      assert starts.index(f"deploy-{worker}") < starts.index(f"converge-{worker}")

  async def test_a_busy_deploy_withholds_the_build_added_with_it(self, sim):
    running = lifecycle(sim, "deploy#0", 1, "deploy", hold=True)
    old, = sim.add_together(build(sim, "build#0", "w0", hold=True))
    await sim.settle()
    new, deploy = sim.add_together(build(sim, "build#1", "w0"), deploy_after("deploy#1", 1, "build#1"))
    assert (new.outcome, deploy.outcome) == (Outcome.WITHHELD, Outcome.BUSY)
    assert not old.targeted and sim.running() == ["deploy#0", "build#0"] and sim.queued() == []
    running.release()
    old.release()
    await sim.drain()
    sim.verify()

  async def test_after_names_an_earlier_task_accepted_with_it_or_nothing_is_queued(self, sim):
    with pytest.raises(ValueError, match="earlier task added with it"):
      sim.add_together(deploy_after("deploy#1", 1, "build#1"), build(sim, "build#1", "w0"))
    with pytest.raises(ValueError, match="earlier task added with it"):
      sim.add_together(deploy_after("deploy#2", 2, "elsewhere"))
    first = sim.add("check", "settings:s3", key=("check",), hold=True)
    await sim.settle()
    with pytest.raises(ValueError, match="not one already queued or running"):
      sim.add_together(("check#2", ["settings:s3"], dict(key=("check",))), deploy_after("deploy#3", 3, "check#2"))
    assert sim.queued() == [] and sim.running() == ["check"]
    first.release()
    await sim.drain()
    sim.verify_admission = False
    for label in ("deploy#1", "build#1", "deploy#2", "check#2", "deploy#3"):
      sim.jobs.pop(label)
    sim.verify()


class TestCancelTask:
  async def test_a_pending_task_is_removed_recorded_once_and_what_waits_for_it_starts(self, sim):
    busy = sim.add("busy", "worker:w0:build", hold=True)
    await sim.settle()
    sim.add_together(build(sim, "build", "w0"), deploy_after("deploy", 1, "build"))
    assert sim.cancel_task("build") == Cancelled.REMOVED
    assert sim.cancel_task("build") == Cancelled.UNKNOWN
    await sim.until(lambda: "deploy" in sim.starts())
    busy.release()
    await sim.drain()
    sim.verify()
    assert sim.recorded.count(("build", "cancelled")) == 1 and sim.jobs["build"].runs == 0

  async def test_a_running_coroutine_holds_its_scopes_through_its_cleanup_and_is_recorded_cancelled_once(self, sim):
    first, deploy = sim.add_together(build(sim, "build", "w0", hold=True, cleanup=True),
                                     deploy_after("deploy", 1, "build"))
    behind = sim.add("behind", "worker:w0:build", key=("discover", "w0"))
    await sim.settle()
    assert sim.cancel_task("build") == Cancelled.CANCELLING
    await sim.until(lambda: first.cleaning)
    assert sim.cancel_task("build") == Cancelled.CANCELLING, "a second cancel leaves it to its cleanup"
    await sim.settle()
    assert sim.running() == ["build"] and sim.queued() == ["deploy", "behind"]
    first.end_cleanup()
    await sim.drain()
    sim.verify()
    assert first.cleaned and sim.recorded.count(("build", "cancelled")) == 1
    assert sim.starts()[0] == "build" and {"deploy", "behind"} <= set(sim.starts())
    assert sim.cancel_task("build") == Cancelled.UNKNOWN

  async def test_a_running_sync_task_runs_on(self, sim):
    job = sim.add("sync", container(1), sync=True, block=GATE)
    await sim.until(lambda: sim.running() == ["sync"])
    assert sim.cancel_task("sync") == Cancelled.KEPT
    sim.thread_gate.set()
    await sim.drain()
    sim.verify()
    assert job.runs == 1 and sim.recorded == [("sync", "completed")]

  async def test_the_restore_is_never_cancelled_waiting_or_running(self, sim):
    running = sim.add("running", container(1), hold=True)
    await sim.settle()
    restore = sim.add("restore", restore=True, hold=True)
    assert sim.cancel_task("restore") == Cancelled.KEPT
    running.release()
    await sim.until(lambda: sim.running() == ["restore"])
    assert sim.cancel_task("restore") == Cancelled.KEPT
    restore.release()
    await sim.drain()
    sim.verify()
    assert sim.recorded == [("running", "completed"), ("restore", "completed")]

  async def test_an_unknown_id_changes_nothing(self, sim):
    job = sim.add("deploy", container(1), hold=True)
    await sim.settle()
    notified = sim.notified
    assert sim.queue.cancel_task("nobody") == Cancelled.UNKNOWN and sim.notified == notified
    job.release()
    await sim.drain()
    sim.verify()


# --- restore

class TestRestore:
  async def test_the_tasks_queued_before_a_restore_finish_first_and_every_later_request_is_refused(self, sim):
    deploy = sim.add("deploy-a", container(1), hold=True)
    check = sim.add("check", "settings:s3", hold=True)
    collect = sim.add("collect", "metrics:w1", hold=True)
    await sim.settle()
    sim.add("reconcile-a", container(1), on_conflict=OnConflict.REPLACE, quiet=True)
    backup = sim.add("backup", "backup:store:s1:object:k1", hold=True)
    restore = sim.add("restore", restore=True, hold=True)
    assert sim.queue.state == QueueState.RESTORING
    refused = [sim.add("deploy-b", container(2)), sim.add("restore#2", key=("restore",), restore=True),
               sim.add("reconcile-a#2", container(1), key=("reconcile-a",), on_conflict=OnConflict.REPLACE, quiet=True)]
    assert [job.outcome for job in refused] == [Outcome.REFUSED] * 3
    await sim.settle()
    assert sorted(sim.running()) == ["backup", "check", "collect", "deploy-a"], "a task queued before it starts as usual"
    for job in (deploy, check, backup):
      job.release()
    await sim.settle()
    assert (sim.running(), sim.queued()) == (["collect"], ["restore"]), "the restore waits for every earlier task"
    collect.release()
    await sim.settle()
    assert (sim.running(), sim.queued()) == (["restore"], [])
    assert sim.add("deploy-c", container(3)).outcome == Outcome.REFUSED
    restore.release()
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["deploy-a", "check", "collect", "backup", "reconcile-a", "restore"]
    assert sorted(sim.recorded) == [("backup", "completed"), ("check", "completed"), ("collect", "completed"),
                                    ("deploy-a", "completed"), ("restore", "completed")]

  async def test_what_a_running_task_requests_while_restoring_is_refused(self, sim):
    parent = sim.add("parent", container(1), hold=True,
                     during=lambda job: sim.add("child", container(1), on_conflict=OnConflict.QUEUE))
    await sim.settle()
    sim.add("restore", restore=True)
    parent.release()
    await sim.drain()
    sim.verify()
    assert sim.jobs["child"].outcome == Outcome.REFUSED
    assert sim.starts() == ["parent", "restore"]

  async def test_a_restore_waits_for_a_running_task_that_holds_no_scope(self, sim):
    unscoped = sim.add("unscoped", hold=True)
    await sim.settle()
    restore = sim.add("restore", restore=True)
    await sim.settle()
    assert sim.running() == ["unscoped"] and restore.runs == 0
    unscoped.release()
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["unscoped", "restore"]

  @pytest.mark.parametrize("fail", [None, "task", "error"])
  async def test_the_queue_runs_as_usual_after_a_restore_that_succeeded_or_failed(self, sim, fail):
    sim.add("restore", restore=True, fail=fail)
    await sim.drain()
    assert sim.queue.state == QueueState.RUNNING
    assert sim.add("deploy-c", container(3)).outcome == Outcome.ACCEPTED
    await sim.drain()
    sim.verify()
    assert sim.recorded == [("restore", "failed" if fail else "completed"), ("deploy-c", "completed")]


# --- pause and stop

class TestPauseAndStop:
  async def test_a_recurring_task_added_for_a_whole_pause_runs_once_after_it(self, sim):
    sim.queue.pause()
    outcomes = [sim.add(f"observe#{i}", "worker:observations", key=("observe",), quiet=True).outcome
                for i in range(100)]
    assert outcomes.count(Outcome.ACCEPTED) == 1
    await sim.settle()
    assert sim.running() == [] and sim.queued() == ["observe#0"]
    sim.queue.resume()
    await sim.drain()
    sim.verify()
    assert sim.starts() == ["observe#0"]

  async def test_running_tasks_finish_during_a_pause_and_nothing_new_starts(self, sim):
    running = sim.add("deploy-a", container(1), hold=True)
    await sim.settle()
    sim.queue.pause()
    waiting = sim.add("deploy-b", container(2))
    running.release()
    await sim.settle()
    assert sim.running() == [] and waiting.runs == 0
    assert ("deploy-a", "completed") in sim.recorded
    sim.queue.resume()
    await sim.drain()
    sim.verify()

  async def test_stopping_cancels_the_waiting_lets_the_running_finish_and_refuses_what_they_add(self, sim):
    parent = sim.add("parent", container(1), hold=True,
                     during=lambda job: sim.add("child", container(1), on_conflict=OnConflict.QUEUE))
    await sim.settle()
    sim.add("waiting", container(1), on_conflict=OnConflict.QUEUE)
    sim.queue.stop()
    assert sim.recorded == [("waiting", "cancelled")]
    parent.release()
    await sim.until(lambda: not sim.running())
    assert sorted(sim.recorded) == [("child", "cancelled"), ("parent", "completed"), ("waiting", "cancelled")]
    assert sim.jobs["child"].outcome == Outcome.REFUSED
    assert sim.queue.state == QueueState.STOPPING
    assert sim.violations == []


class TestShutdownOfTheLoop:
  async def test_running_tasks_cancelled_by_the_loop_are_recorded_failed_and_free_their_scopes(self, sim):
    jobs = [sim.add(f"deploy#{index}", container(index), hold=True) for index in range(5)]
    sim.add("queued-behind", container(0), on_conflict=OnConflict.QUEUE)
    await sim.settle()
    assert len(sim.running()) == 5
    handles = list(sim.queue._handles.values())
    for handle in handles:
      handle.cancel()
    await asyncio.gather(*handles, return_exceptions=True)
    assert sorted(label for label, status in sim.recorded if status == "failed") == sorted(job.label for job in jobs)
    assert sim.running() == []
    sim.queue.dispatch_tick()
    await sim.settle()
    assert "queued-behind" in sim.starts(), "the cancelled tasks kept their scopes"


# --- lanes

class TestLanes:
  @pytest.mark.parametrize("sync", [False, True], ids=["offloaded from a coroutine", "a function"])
  @pytest.mark.parametrize("lane, scopes, size", [
      ("common", [None] * 6, 1),
      ("main", [container(index) for index in range(12)], 6),
  ])
  async def test_blocking_work_never_exceeds_the_lane_however_many_scopes_are_free(self, sim, sync, lane, scopes, size):
    for index, scope in enumerate(scopes):
      sim.add(f"job#{index}", *([scope] if scope else []), block=0.03, sync=sync)
    await sim.drain()
    sim.verify()
    assert sim.max_in_thread[lane] == size

  async def test_coroutines_are_not_limited_by_the_size_of_their_lane(self, sim):
    jobs = [sim.add(f"job#{index}", f"settings:k{index}", hold=True) for index in range(40)]
    await sim.settle()
    assert len(sim.running()) == 40
    for job in jobs:
      job.release()
    await sim.drain()
    sim.verify()

  async def test_each_task_runs_with_its_own_id_and_lane_however_they_interleave(self, sim):
    seen = {}

    def look(job):
      seen[job.label] = (task_id.get(), active_executor.get())

    rng = random.Random(7)
    scopes = [container(1), container(2), "settings:x", "metrics", "certificate", None]
    for index in range(60):
      scope = rng.choice(scopes)
      sim.add(f"job#{index}", *([scope] if scope else []), on_conflict=OnConflict.QUEUE, delay=rng.uniform(0, 0.01),
              block=rng.choice([None, 0.001]), during=look)
    await sim.drain()
    sim.verify()
    assert len(seen) == 60
    for label, (current, pool) in seen.items():
      assert current == label
      assert pool is sim.pools[sim.jobs[label].lane]


# --- brute force

CONTAINERS = range(8)
# The containers of each application, for a request on all of them.
APPLICATIONS = [(0, 1, 2), (3, 4), (5, 6, 7)]


def random_operation(rng, index):
  """One request the way the manager makes it: (label, scopes, options)."""
  number = rng.choice(CONTAINERS)
  placement = container(number)
  kind = rng.choices(
      ["deploy", "stop", "cancel", "delete", "reconcile", "user-reconcile", "observe", "setup", "certificate", "backup",
       "check", "flush", "delete-archive", "domain"],
      weights=[20, 8, 3, 3, 24, 4, 6, 4, 3, 4, 5, 6, 5, 6])[0]
  options = dict(delay=rng.uniform(0, 0.012), fail=rng.choices([None, "task", "error"], [90, 5, 5])[0],
                 block=rng.choice([None, None, rng.uniform(0, 0.006)]), sync=rng.random() < 0.2)
  label = f"{kind}#{index}"
  if kind in ("deploy", "stop"):
    return label, [placement], dict(key=("lifecycle", f"c{number}"), name=kind, on_conflict=OnConflict.REVISE,
                                    refused_by=[("delete", ("delete", f"c{number}"))], **options)
  if kind == "cancel":
    operation = rng.choice(["deploy", "stop", "delete"])
    return label, [], dict(cancel=dict(key=("delete" if operation == "delete" else "lifecycle", f"c{number}"), name=operation))
  if kind == "delete":
    return label, [placement], dict(key=("delete", f"c{number}"), name="delete", on_conflict=OnConflict.REPLACE,
                                    cancels=[(name, (slot, f"c{number}")) for name, slot in (
                                        ("deploy", "lifecycle"), ("stop", "lifecycle"), ("reconcile", "reconcile"),
                                        ("backup", "backup"))],
                                    **options)
  if kind in ("reconcile", "user-reconcile"):
    return label, [placement], dict(key=("reconcile", f"c{number}"), on_conflict=OnConflict.REPLACE,
                                    quiet=kind == "reconcile", **options)
  if kind == "observe":
    return label, ["worker:observations"], dict(key=("observe",), quiet=rng.random() < 0.8, **options)
  if kind == "setup":
    host = f"w{rng.randrange(3)}"
    return label, [f"worker:{host}"], dict(key=("setup", host), quiet=True, **options)
  if kind == "certificate":
    return label, ["certificate"], dict(key=("renew",), on_conflict=OnConflict.REPLACE, **options)
  if kind == "backup":
    return label, [placement, f"backup:store:s1:object:{index}"], dict(key=("backup", f"c{number}"), **options)
  if kind == "check":
    section = rng.choice("abc")
    return label, [f"settings:{section}"], dict(key=("check", section), on_conflict=OnConflict.REPLACE,
                                                quiet=rng.random() < 0.7, **options)
  if kind == "flush":
    return label, ["metrics"], dict(key=("flush_metrics",), quiet=True, **options)
  if kind == "delete-archive":
    return label, [f"backup:store:s1:object:{rng.randrange(4)}"], dict(key=(label,), on_conflict=OnConflict.QUEUE,
                                                                       **options)
  domain = f"d{rng.randrange(3)}"
  return label, [f"domain:id:{domain}", f"worker:w{rng.randrange(3)}:routing:{domain}"], dict(
      key=("sync_domain", domain), on_conflict=OnConflict.REPLACE, quiet=True, **options)


SEEDS = range(12)

KEYS = [("deploy", "c1"), ("deploy", "c2"), ("reconcile", "c1"), ("sync_domain", "d1"), ("check", "s3"), ("renew",)]
# Each key's task by its name, a prefix shared by two keys, and an entry whose name no task with that key has.
NAMED = [*((key[0], key) for key in KEYS), ("deploy", ("deploy",)), ("check", ("deploy", "c1"))]
SCOPE_CHOICES = ["worker", "worker:w1", "worker:w1:container:c1", "worker:w1:container:c2", "worker:w2:container:c3",
                 "domain:id:d1", "certificate", "settings:s3", "metrics", "backup:store:s1"]


def random_precedence(rng):
  """What refuses a request and what it supersedes, from the keys the storms use."""
  return dict(refused_by=rng.sample(NAMED, rng.choice([0, 0, 0, 1, 2])),
              cancels=rng.sample(NAMED, rng.choice([0, 0, 0, 0, 1])))


def random_scopes(rng):
  if rng.random() < 0.03:
    return []
  return rng.sample(SCOPE_CHOICES, rng.choice([1, 1, 1, 2]))


class TestAdmission:
  """Every request against the model: its outcome and task, and the exact queue afterwards."""

  @pytest.mark.parametrize("seed", range(8))
  async def test_a_storm_of_requests_while_nothing_runs(self, sim, seed):
    rng = random.Random(seed)
    sim.queue.pause()
    for index in range(600):
      if rng.random() < 0.05:
        sim.cancel(**rng.choice([dict(key=rng.choice([*KEYS, ("restore",)])), dict(scope=rng.choice(SCOPE_CHOICES)),
                                 dict(key=rng.choice(KEYS), name=rng.choice(["deploy", "reconcile", "check"]))]))
        continue
      restore = rng.random() < 0.03
      scopes = [] if restore else random_scopes(rng)
      sim.add(f"op#{index}", *scopes, key=("restore",) if restore else rng.choice(KEYS),
              on_conflict=rng.choice(list(OnConflict)), quiet=rng.random() < 0.4, restore=restore,
              **({} if restore else random_precedence(rng)))
    sim.queue.resume()
    stop = asyncio.Event()
    ticker = asyncio.create_task(sim.run_ticker(stop))
    await sim.drain()
    stop.set()
    await ticker
    sim.verify()
    assert any(job.outcome == Outcome.BLOCKED for job in sim.jobs.values()), "no request was ever blocked"
    assert any(job.superseded for job in sim.jobs.values()), "nothing pending was ever superseded"

  @pytest.mark.parametrize("seed", range(8))
  async def test_a_storm_of_requests_while_tasks_start_and_end(self, sim, seed):
    rng = random.Random(seed)
    stop = asyncio.Event()
    ticker = asyncio.create_task(sim.run_ticker(stop))
    for index in range(500):
      if rng.random() < 0.05:
        sim.cancel(**rng.choice([dict(key=rng.choice(KEYS)), dict(scope=rng.choice(SCOPE_CHOICES))]))
        continue
      sim.add(f"op#{index}", *random_scopes(rng), key=rng.choice(KEYS), on_conflict=rng.choice(list(OnConflict)),
              quiet=rng.random() < 0.4, delay=rng.uniform(0, 0.006),
              fail=rng.choice([None, None, None, "error"]), **random_precedence(rng))
      await asyncio.sleep(rng.uniform(0, 0.002))
    await sim.drain()
    stop.set()
    await ticker
    sim.verify()
    assert any(job.outcome == Outcome.BLOCKED for job in sim.jobs.values()), "no request was ever blocked"
    assert any((label, "cancelled") in sim.recorded and job.runs == 1 for label, job in sim.jobs.items()), (
        "no running task was ever cancelled")

  @pytest.mark.parametrize("seed", range(8))
  async def test_a_storm_of_requests_some_added_together_while_tasks_start_and_end(self, sim, seed):
    rng = random.Random(seed)
    stop = asyncio.Event()
    ticker = asyncio.create_task(sim.run_ticker(stop))
    for index in range(400):
      requests = [(f"op#{index}.{part}", random_scopes(rng), dict(
          key=rng.choice(KEYS), on_conflict=rng.choice(list(OnConflict)), quiet=rng.random() < 0.4,
          delay=rng.uniform(0, 0.006), fail=rng.choice([None, None, None, "error"]), **random_precedence(rng)))
          for part in range(rng.choice([1, 2, 2, 3]))]
      # Later requests may wait for the first, unless it could be absorbed by a task with its key.
      if requests[0][2]["on_conflict"] != OnConflict.DEDUP:
        for _, _, options in requests[1:]:
          if rng.random() < 0.5:
            options["after"] = requests[0][0]
      sim.add_together(*requests)
      await asyncio.sleep(rng.uniform(0, 0.002))
    await sim.drain()
    stop.set()
    await ticker
    sim.verify()
    assert any(any(job.outcome == Outcome.WITHHELD for job in jobs) for jobs in sim.lists), "no list was withheld"
    assert any(all(job.outcome == Outcome.ACCEPTED for job in jobs) for jobs in sim.lists), "no list was accepted"

  async def test_the_requests_after_a_stop_are_all_refused(self, sim):
    sim.queue.stop()
    rng = random.Random(1)
    for index in range(50):
      job = sim.add(f"late#{index}", rng.choice(SCOPE_CHOICES), key=rng.choice(KEYS),
                    on_conflict=rng.choice(list(OnConflict)), quiet=rng.random() < 0.4)
      assert job.outcome == Outcome.REFUSED
    assert sim.queued() == []
    assert sorted(label for label, status in sim.recorded if status == "cancelled") == sorted(
        f"late#{index}" for index in range(50) if not sim.jobs[f"late#{index}"].quiet)


class TestBruteForce:
  @pytest.mark.parametrize("seed", SEEDS)
  async def test_container_domain_and_broad_work_crossing_at_random(self, sim, seed):
    rng = random.Random(seed)
    stop = asyncio.Event()
    ticker = asyncio.create_task(sim.run_ticker(stop))
    for index in range(140):
      label, scopes, options = random_operation(rng, index)
      sim.perform(label, scopes, options)
      await asyncio.sleep(rng.uniform(0, 0.004))
    await sim.drain()
    stop.set()
    await ticker
    sim.verify()
    assert sim.concurrent_max >= 3, "the workload never ran in parallel"
    for lane, size in POOLS.items():
      assert sim.max_in_thread[lane] <= size

  @pytest.mark.parametrize("policy", [OnConflict.DEDUP, OnConflict.REPLACE, OnConflict.REVISE])
  async def test_threads_racing_to_add_the_same_task_leave_exactly_one(self, sim, eager_threads, policy):
    sim.verify_admission = False
    sim.queue.pause()
    threads, rounds = 8, 150
    barrier = threading.Barrier(threads)

    def race(number):
      for round_ in range(rounds):
        barrier.wait()
        sim.add(f"round{round_}-t{number}", container(round_ % 5), key=("race", f"{round_}"), on_conflict=policy)

    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=threads) as producers:
      await asyncio.gather(*(loop.run_in_executor(producers, race, number) for number in range(threads)))
    pending = sim.queued()
    assert len(pending) == rounds, f"{len(pending)} pending for {rounds} different tasks"
    assert len({label.split("-")[0] for label in pending}) == rounds
    accepted = [job for job in sim.jobs.values() if job.outcome == Outcome.ACCEPTED]
    assert len(accepted) == (rounds if policy == OnConflict.DEDUP else rounds * threads)
    if policy == OnConflict.DEDUP:
      for job in sim.jobs.values():
        assert job.added.task_id in pending and sim.jobs[job.added.task_id].key == job.key
    sim.queue.resume()
    await sim.drain()
    sim.verify()

  @pytest.mark.parametrize("seed", range(4))
  async def test_threads_joining_quiet_work_with_visible_requests_leave_it_quiet(self, sim, eager_threads, seed):
    sim.verify_admission = False
    stop = asyncio.Event()
    ticker = asyncio.create_task(sim.run_ticker(stop))
    threads, per_thread = 6, 60

    def produce(number):
      rng = random.Random(seed * 100 + number)
      for index in range(per_thread):
        sim.add(f"t{number}-observe#{index}", "worker:observations", key=("observe",), quiet=rng.random() < 0.7,
                block=rng.choice([None, rng.uniform(0, 0.002)]), sync=rng.random() < 0.3)
        time.sleep(rng.uniform(0, 0.001))

    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=threads) as producers:
      await asyncio.gather(*(loop.run_in_executor(producers, produce, number) for number in range(threads)))
    await sim.drain()
    stop.set()
    await ticker
    sim.verify()
    assert any(job.outcome == Outcome.EXISTING and not job.quiet and sim.jobs[job.added.task_id].quiet
               for job in sim.jobs.values()), "no visible request ever joined a quiet task"

  @pytest.mark.parametrize("seed", range(4))
  async def test_threads_requesting_and_cancelling_lifecycles_leave_one_pending_request_per_container(
          self, sim, eager_threads, seed):
    sim.verify_admission = False
    stop = asyncio.Event()
    ticker = asyncio.create_task(sim.run_ticker(stop))
    threads, per_thread = 6, 60
    crowded = []

    def produce(number):
      rng = random.Random(seed * 100 + number)
      for index in range(per_thread):
        placement = rng.randrange(3)
        if rng.random() < 0.2:
          sim.cancel(key=("lifecycle", f"c{placement}"))
        else:
          name = rng.choice(["deploy", "stop"])
          lifecycle(sim, f"t{number}-{name}#{index}", placement, name, delay=rng.uniform(0, 0.004),
                    sync=rng.random() < 0.2)
        pending = [entry["key"] for entry in sim.queue.snapshot()["queued"]]
        if any(pending.count(key) > 1 for key in pending):
          crowded.append(pending)
        time.sleep(rng.uniform(0, 0.001))

    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=threads) as producers:
      await asyncio.gather(*(loop.run_in_executor(producers, produce, number) for number in range(threads)))
    await sim.drain()
    stop.set()
    await ticker
    sim.verify()
    assert crowded == []
    assert any(job.outcome == Outcome.BUSY for job in sim.jobs.values()), "no request found its container busy"
    assert any(job.cancelled for job in sim.jobs.values()), "no cancel found a pending request"

  @pytest.mark.parametrize("seed", range(4))
  async def test_threads_adding_while_the_loop_dispatches(self, sim, eager_threads, seed):
    sim.verify_admission = False
    stop = asyncio.Event()
    ticker = asyncio.create_task(sim.run_ticker(stop))
    threads, per_thread = 6, 50
    added = []

    def produce(number):
      rng = random.Random(seed * 100 + number)
      for index in range(per_thread):
        label, scopes, options = random_operation(rng, number * per_thread + index)
        sim.perform(f"t{number}-{label}", scopes, options)
        if "cancel" not in options:
          added.append(label)
        time.sleep(rng.uniform(0, 0.002))

    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=threads) as producers:
      await asyncio.gather(*(loop.run_in_executor(producers, produce, number) for number in range(threads)))
    await sim.drain()
    stop.set()
    await ticker
    assert len(sim.jobs) == len(added)
    sim.verify()

  @pytest.mark.parametrize("seed", range(4))
  async def test_threads_adding_bulk_requests_beside_single_ones_admit_each_whole_or_not_at_all(
          self, sim, eager_threads, seed):
    sim.verify_admission = False
    stop = asyncio.Event()
    ticker = asyncio.create_task(sim.run_ticker(stop))
    threads, per_thread = 6, 50

    def produce(number):
      rng = random.Random(seed * 100 + number)
      for index in range(per_thread):
        label, scopes, options = random_operation(rng, number * per_thread + index)
        if rng.random() < 0.3:
          name = rng.choice(["deploy", "stop"])
          sim.add_together(*(
              (f"t{number}-{name}-all#{index}.c{placement}", [container(placement)], dict(
                  key=("lifecycle", f"c{placement}"), name=name, on_conflict=OnConflict.REVISE,
                  refused_by=[("delete", ("delete", f"c{placement}"))], delay=rng.uniform(0, 0.004)))
              for placement in rng.choice(APPLICATIONS)))
        else:
          sim.perform(f"t{number}-{label}", scopes, options)
        time.sleep(rng.uniform(0, 0.002))

    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=threads) as producers:
      await asyncio.gather(*(loop.run_in_executor(producers, produce, number) for number in range(threads)))
    await sim.drain()
    stop.set()
    await ticker
    sim.verify()
    assert any(any(job.outcome == Outcome.WITHHELD for job in jobs) for jobs in sim.lists), "no bulk request was refused"

  @pytest.mark.parametrize("seed", range(6))
  async def test_operations_on_one_container_keep_the_order_they_were_added_in(self, sim, seed):
    rng = random.Random(seed)
    stop = asyncio.Event()
    ticker = asyncio.create_task(sim.run_ticker(stop))
    added = {number: [] for number in range(4)}
    for index in range(120):
      number = rng.choice(list(added))
      label = f"op#{index}"
      sim.add(label, container(number), on_conflict=OnConflict.QUEUE, delay=rng.uniform(0, 0.008),
              fail=rng.choice([None, None, None, "error"]))
      added[number].append(label)
      await asyncio.sleep(rng.uniform(0, 0.002))
    await sim.drain()
    stop.set()
    await ticker
    sim.verify()
    starts = sim.starts()
    for labels in added.values():
      assert [label for label in starts if label in set(labels)] == labels

  @pytest.mark.parametrize("seed", range(6))
  async def test_a_restore_in_the_middle_of_the_storm(self, sim, seed):
    rng = random.Random(seed)
    stop = asyncio.Event()
    ticker = asyncio.create_task(sim.run_ticker(stop))
    others_started_during = []

    def end(job):
      during = [label for kind, label in sim.trace[sim.trace.index(("start", "restore")) + 1:] if kind == "start"]
      others_started_during.extend(during)
      sim.queue.end_restore()

    restore_at = rng.randrange(40, 100)
    for index in range(140):
      label, scopes, options = random_operation(rng, index)
      sim.perform(label, scopes, options)
      if index == restore_at:
        sim.add("restore", restore=True, delay=0.02, during=end, fail=rng.choice([None, "task"]))
        sim.cancel(key=("restore",))
      await asyncio.sleep(rng.uniform(0, 0.003))
    await sim.drain()
    stop.set()
    await ticker
    sim.verify()
    assert sim.jobs["restore"].runs == 1
    assert others_started_during == [], "something started while the restore ran"
    labels = list(sim.jobs)
    before = set(labels[:labels.index("restore")])
    started_after = {label for kind, label in sim.trace[sim.trace.index(("start", "restore")):] if kind == "start"}
    assert not before & started_after, "a task queued before the restore started after it"
    assert any(sim.jobs[label].outcome == Outcome.REFUSED for label in labels[labels.index("restore") + 1:]), (
        "no request came while restoring")

  @pytest.mark.parametrize("seed", range(6))
  async def test_pausing_and_resuming_at_random(self, sim, seed):
    rng = random.Random(seed)
    stop = asyncio.Event()
    ticker = asyncio.create_task(sim.run_ticker(stop))
    for index in range(140):
      label, scopes, options = random_operation(rng, index)
      sim.perform(label, scopes, options)
      if rng.random() < 0.08:
        sim.queue.pause()
      elif rng.random() < 0.25:
        sim.queue.resume()
      await asyncio.sleep(rng.uniform(0, 0.003))
    sim.queue.resume()
    await sim.drain()
    stop.set()
    await ticker
    sim.verify()

  @pytest.mark.parametrize("seed", range(4))
  async def test_reconciliations_cannot_pile_up_behind_deploys_that_cross(self, sim, seed):
    rng = random.Random(seed)
    stop = asyncio.Event()
    ticker = asyncio.create_task(sim.run_ticker(stop))
    waiting_most = 0
    for index in range(200):
      number = rng.choice(CONTAINERS)
      if rng.random() < 0.15:
        lifecycle(sim, f"deploy#{index}", number, "deploy", delay=rng.uniform(0.01, 0.04))
      sim.add(f"reconcile#{index}", container(number), key=("reconcile", f"c{number}"),
              on_conflict=OnConflict.REPLACE, quiet=True, delay=rng.uniform(0, 0.006))
      pending = [entry for entry in sim.queue.snapshot()["queued"] if entry["name"] == "reconcile"]
      assert len(pending) <= len(CONTAINERS), "more than one reconciliation waits for a container"
      waiting_most = max(waiting_most, len(pending))
      await asyncio.sleep(rng.uniform(0, 0.003))
    await sim.drain()
    stop.set()
    await ticker
    sim.verify()
    assert waiting_most >= 1, "the reconciliations never had to wait"
