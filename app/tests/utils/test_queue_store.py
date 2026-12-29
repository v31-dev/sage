"""The queue and what is stored of its tasks, together: the real `TaskQueue` over the real history table, with requests
from several threads, saves that fail and exits at any moment."""
import asyncio
import logging
import random
import sqlite3
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

import config
from services.db.models import Task, db
from services.history import interrupt_tasks, save_tasks
from utils.common import new_id
from utils.logging import task_id, task_lines
from utils.queue import Cancelled, OnConflict, Outcome, QueueState, Store, TaskQueue

ENDED = ("completed", "failed", "cancelled", "interrupted")


class NotSaved(Exception):
  pass


class Stored:
  """A queue whose saves reach the database, unless `before` or `after` raises around one."""

  def __init__(self):
    self.pool = ThreadPoolExecutor(max_workers=2)
    self.before = self.after = lambda changes: None
    self.told, self.errors = [], []
    self.check = lambda: None
    self.names = {"restore": Store.REQUIRED}
    self.queue = self.boot()

  def boot(self):
    """A queue as a start of Sage finds it: empty, over the rows the last one left."""
    return TaskQueue(frozenset({"app"}), {"app": self.pool}, save=self.save, interrupt=interrupt_tasks, notify=self.notify,
                     check=lambda: self.check(), names=self.names)

  def notify(self, ended):
    self.told.extend(ended)
    self.errors.append(self.queue.save_error)

  def save(self, changes):
    self.before(changes)
    rows = save_tasks(changes)
    self.after(changes)
    return rows

  def add(self, task, key="work", scope="app:a", store=Store.REQUIRED, **options):
    self.names.setdefault(key, store)
    return self.queue.add_task(task=task, key=(key,), scopes={scope}, executor="app", **options)

  async def run(self):
    self.queue.dispatch_tick()
    while self.queue.snapshot()["running"]:
      await asyncio.sleep(0)
      self.queue.dispatch_tick()

  @staticmethod
  def rows():
    return {row.task_id: row.status for row in Task.select()}


def fails(*statuses):
  def fail(changes):
    if any(status in statuses for _, status in changes):
      raise NotSaved("the disk is full")
  return fail


@pytest.fixture
def stored(thread_connections):
  held = Stored()
  yield held
  held.pool.shutdown()


async def done():
  pass


class TestSaves:
  async def test_a_task_is_stored_as_it_is_accepted_before_it_starts_and_as_it_ends(self, stored):
    seen = []

    async def look():
      seen.append(stored.rows())

    stored.add(look, task_id="t1")
    assert (stored.rows(), stored.told) == ({"t1": "queued"}, [])
    await stored.run()
    assert (seen, stored.rows()) == ([{"t1": "running"}], {"t1": "completed"})
    assert [(row["task_id"], row["status"]) for row in stored.told] == [("t1", "completed")]

  async def test_a_quiet_task_is_stored_only_if_it_fails(self, stored):
    async def breaks():
      raise RuntimeError("broke")

    stored.add(done, key="good", task_id="replaced", store=Store.FAILURE)
    stored.add(done, key="good", task_id="cancelled", on_conflict=OnConflict.REPLACE)
    stored.queue.cancel_task("cancelled")
    stored.add(done, key="good", task_id="good")
    stored.add(breaks, key="bad", scope="app:b", task_id="bad", store=Store.FAILURE)
    assert stored.rows() == {}
    await stored.run()
    assert stored.rows() == {"bad": "failed"}

  @pytest.mark.parametrize("store", [Store.BEST_EFFORT, Store.FAILURE])
  async def test_only_required_tasks_wait_while_nothing_can_be_stored(self, stored, store):
    ran = []

    async def upkeep():
      ran.append(task_id.get())

    stored.add(done, key="backup", scope="app:a", task_id="backup")
    stored.before = fails("queued", "running", "completed")
    stored.add(upkeep, key="free", scope="app:b", task_id="free", store=store)
    stored.add(upkeep, key="behind", scope="app:a", task_id="behind", store=store)
    for _ in range(3):
      stored.queue.dispatch_tick()
      while stored.queue.snapshot()["running"]:
        await asyncio.sleep(0)
    assert (ran, stored.rows()) == (["free"], {"backup": "queued"})
    stored.before = lambda changes: None
    assert stored.queue.check_save()
    await stored.run()
    assert (ran, stored.rows()["backup"]) == (["free", "behind"], "completed")

  @pytest.mark.parametrize("missed", [("queued",), ("running",), ("queued", "running")])
  async def test_the_row_of_a_best_effort_task_catches_up_with_the_next_save(self, stored, missed):
    stored.before = fails(*missed)
    stored.add(done, task_id="t1", store=Store.BEST_EFFORT)
    assert stored.queue.interrupt_lost() == []
    await stored.run()
    assert stored.rows() == {"t1": "completed"}
    assert Task.get().started_at is not None

  async def test_a_best_effort_task_whose_cancel_is_not_stored_is_gone_and_found_interrupted(self, stored):
    stored.add(done, task_id="t1", store=Store.BEST_EFFORT)
    stored.before = fails("cancelled")
    assert stored.queue.cancel_task("t1") == Cancelled.REMOVED
    assert (stored.queue.snapshot()["queued"], stored.rows()) == ([], {"t1": "queued"})
    assert [row["task_id"] for row in stored.queue.interrupt_lost()] == ["t1"]

  def test_a_best_effort_request_that_supersedes_a_required_task_has_to_be_stored(self, stored):
    stored.add(done, key="backup", task_id="backup")
    stored.before = fails("cancelled")
    with pytest.raises(NotSaved):
      stored.add(done, key="upkeep", store=Store.BEST_EFFORT, cancels=(("backup", ("backup",)),))
    assert [task["task_id"] for task in stored.queue.snapshot()["queued"]] == ["backup"]

  def test_a_request_and_the_task_it_replaces_are_stored_together(self, stored):
    stored.add(done, task_id="t1")
    stored.add(done, task_id="t2", on_conflict=OnConflict.REPLACE)
    assert stored.rows() == {"t1": "cancelled", "t2": "queued"}

  def test_a_task_replaced_within_its_own_call_is_only_cancelled(self, stored):
    request = {"task": done, "key": ("work",), "scopes": {"app:a"}, "executor": "app", "on_conflict": OnConflict.REPLACE}
    stored.names["work"] = Store.REQUIRED
    stored.queue.add_tasks({**request, "task_id": "t1"}, {**request, "task_id": "t2"})
    assert stored.rows() == {"t1": "cancelled", "t2": "queued"}

  @pytest.mark.parametrize("point", ["before", "after"])
  async def test_a_request_that_is_not_stored_queues_and_cancels_nothing(self, stored, point):
    stored.add(done, task_id="t1")
    if point == "before":
      stored.before = fails("queued")
      with pytest.raises(NotSaved):
        stored.add(done, task_id="t2", on_conflict=OnConflict.REPLACE)
      assert stored.rows() == {"t1": "queued"}
    else:
      stored.after = fails("queued")
      with pytest.raises(NotSaved):
        stored.add(done, key="other", task_id="t2")
      assert [row["task_id"] for row in stored.queue.interrupt_lost()] == ["t2"]
    assert [task["task_id"] for task in stored.queue.snapshot()["queued"]] == ["t1"]
    stored.before = stored.after = lambda changes: None
    stored.queue.check_save()
    await stored.run()
    assert stored.rows()["t1"] == "completed"

  async def test_a_start_that_is_not_stored_is_tried_again_only_once_something_can_be(self, stored):
    tries = []

    def fail(changes):
      tries.append([status for _, status in changes])
      raise NotSaved("the database is locked")

    def locked():
      raise NotSaved("the database is locked")

    stored.add(done, task_id="t1")
    stored.before, stored.check = fail, locked
    for _ in range(5):
      stored.queue.dispatch_tick()
    assert not stored.queue.check_save()
    stored.queue.dispatch_tick()
    assert tries == [["running"]]
    # A full disk may take a small write and refuse the next.
    stored.check = lambda: None
    assert stored.queue.check_save()
    for _ in range(5):
      stored.queue.dispatch_tick()
    assert tries == [["running"]] * 2
    snapshot = stored.queue.snapshot()
    assert ([task["task_id"] for task in snapshot["queued"]], snapshot["running"], stored.rows()) == (["t1"], [], {"t1": "queued"})
    stored.before = lambda changes: None
    assert stored.queue.check_save()
    await stored.run()
    assert stored.rows() == {"t1": "completed"}

  @pytest.mark.parametrize("store", list(Store))
  async def test_a_save_that_succeeds_lets_a_waiting_start_go(self, stored, store):
    stored.add(done, task_id="t1")
    stored.before = fails("running")
    stored.queue.dispatch_tick()
    stored.before = lambda changes: None
    stored.add(done, key="other", scope="app:b", store=store)
    await stored.run()
    # A task stored only if it fails saves nothing as it is asked for, so it shows nothing about the database.
    assert stored.rows()["t1"] == ("queued" if store == Store.FAILURE else "completed")

  @pytest.mark.parametrize("step", ["request", "restore", "cancel", "start", "end", "best effort", "check"])
  async def test_each_failed_save_is_told_and_so_is_the_next_that_succeeds(self, stored, step):
    if step in ("cancel", "start", "end"):
      stored.add(done, task_id="t1")
    stored.before = fails(*({"queued", "cancelled", "completed"} if step == "end" else {"queued", "cancelled", "running"}))
    if step == "request":
      with pytest.raises(NotSaved):
        stored.add(done)
    elif step == "restore":
      with pytest.raises(NotSaved):
        stored.queue.request_restore(done, "restore", "app")
    elif step == "cancel":
      with pytest.raises(NotSaved):
        stored.queue.cancel_task("t1")
    elif step == "best effort":
      stored.add(done, key="upkeep", store=Store.BEST_EFFORT)
    elif step == "check":
      stored.check = lambda: stored.before([(None, "queued")])
      assert not stored.queue.check_save()
    else:
      await stored.run()
    assert isinstance(stored.queue.save_error, NotSaved)
    assert stored.errors[-1] is stored.queue.save_error
    stored.before = lambda changes: None
    assert stored.queue.check_save()
    assert stored.queue.save_error is None and stored.errors[-1] is None

  async def test_a_task_whose_end_is_not_stored_frees_its_scope_and_is_found_interrupted(self, stored):
    stored.add(done, task_id="t1")
    stored.before = fails("completed")
    await stored.run()
    assert stored.rows() == {"t1": "running"}
    stored.before = lambda changes: None
    stored.add(done, task_id="t2")
    await stored.run()
    assert [row["task_id"] for row in stored.queue.interrupt_lost()] == ["t1"]
    assert stored.rows() == {"t1": "interrupted", "t2": "completed"}

  def test_a_waiting_task_whose_cancel_is_not_stored_is_kept(self, stored):
    stored.add(done, task_id="t1")
    stored.before = fails("cancelled")
    with pytest.raises(NotSaved):
      stored.queue.cancel_task("t1")
    assert [task["task_id"] for task in stored.queue.snapshot()["queued"]] == ["t1"]
    stored.before = lambda changes: None
    assert stored.queue.cancel_task("t1") == Cancelled.REMOVED
    assert stored.rows() == {"t1": "cancelled"}

  def test_a_row_that_ended_never_changes(self, stored):
    stored.add(done, task_id="t1")
    [task] = stored.queue._queue
    save_tasks([(task, "cancelled")])
    ended = Task.get().finished_at
    for status in ("queued", "running", "completed"):
      assert save_tasks([(task, status)]) == []
    assert (stored.rows(), Task.get().finished_at) == ({"t1": "cancelled"}, ended)


class TestInterrupted:
  def test_a_start_interrupts_every_task_the_last_run_left_and_no_ended_one(self, stored):
    stored.add(done, task_id="t1")
    stored.add(done, task_id="t2", on_conflict=OnConflict.REPLACE)
    stored.queue = stored.boot()
    assert [row["task_id"] for row in stored.queue.interrupt_lost()] == ["t2"]
    assert stored.rows() == {"t1": "cancelled", "t2": "interrupted"}
    assert stored.queue.snapshot() == {"running": [], "queued": []}

  async def test_an_interrupted_task_says_so_in_its_own_log(self, stored):
    lines = []

    class Capture(logging.Handler):
      def emit(self, record):
        if (task := task_lines.get()) is not None:
          lines.append((task.task_id, record.getMessage()))

    stored.add(asyncio.Event().wait, key="running", task_id="running")
    stored.add(done, key="waiting", scope="app:a", task_id="waiting")
    stored.queue.dispatch_tick()
    stored.queue = stored.boot()
    logging.getLogger().addHandler(handler := Capture())
    try:
      stored.queue.interrupt_lost()
    finally:
      logging.getLogger().removeHandler(handler)
    assert sorted(lines) == [("running", "running: interrupted while it ran; how it ended is not known"),
                             ("waiting", "waiting: interrupted before it started; how it ended is not known")]

  def test_a_look_that_finds_none_lost_does_not_wait_for_another_writer(self, stored):
    stored.add(done, task_id="t1")
    with closing(sqlite3.connect(config.DB_PATH, isolation_level=None)) as other:
      other.execute("BEGIN IMMEDIATE")
      db.execute_sql("PRAGMA busy_timeout=0")
      assert stored.queue.interrupt_lost() == []

  async def test_what_the_queue_holds_is_never_interrupted(self, stored):
    release = asyncio.Event()
    stored.add(release.wait, key="running", task_id="running")
    stored.add(done, key="waiting", task_id="waiting")
    stored.queue.dispatch_tick()
    stored.queue.pause()
    assert stored.queue.interrupt_lost() == []
    stored.queue.resume()
    release.set()
    await stored.run()
    assert stored.rows() == {"running": "completed", "waiting": "completed"}

  @pytest.mark.parametrize("point", ["before", "after"])
  async def test_a_task_is_not_interrupted_while_its_end_is_being_stored(self, stored, point):
    found = []

    def look(changes):
      if changes[0][1] == "completed":
        found.extend(stored.queue.interrupt_lost())

    setattr(stored, point, look)
    stored.add(done, task_id="t1")
    await stored.run()
    assert (found, stored.rows()) == ([], {"t1": "completed"})

  async def test_a_stop_leaves_what_it_cuts_off_to_the_next_start(self, stored):
    async def hangs():
      from utils.cancel import cancellable_sleep
      await cancellable_sleep(3600)

    stored.add(hangs, key="running", task_id="running")
    stored.add(done, key="waiting", task_id="waiting")
    stored.queue.dispatch_tick()
    await asyncio.sleep(0)
    stored.queue.stop()
    while stored.queue.snapshot()["running"]:
      await asyncio.sleep(0)
    assert stored.queue.interrupt_lost() == []
    assert stored.rows() == {"running": "running", "waiting": "queued"}
    assert sorted(row["task_id"] for row in stored.boot().interrupt_lost()) == ["running", "waiting"]

  @pytest.mark.parametrize("stopping, row", [(False, {"t1": "failed"}), (True, {"t1": "running"})])
  async def test_a_cancellation_inside_a_task_is_its_failure_unless_sage_is_stopping(self, stored, stopping, row):
    reached, go = asyncio.Event(), asyncio.Event()

    async def broken():
      reached.set()
      await go.wait()
      raise asyncio.CancelledError()

    stored.add(broken, task_id="t1")
    stored.queue.dispatch_tick()
    await reached.wait()
    if stopping:
      stored.queue.stop()
    go.set()
    while stored.queue.snapshot()["running"]:
      await asyncio.sleep(0)
    assert stored.rows() == row


class TestRestore:
  async def test_a_restore_whose_row_is_gone_is_stored_as_it_ends(self, stored):
    async def restore():
      assert stored.queue.interrupt_lost() == []
      Task.delete().execute()
      stored.queue.end_restore()

    stored.queue.request_restore(restore, "restore", "app", task_id="r1")
    assert stored.rows() == {"r1": "queued"}
    await stored.run()
    assert stored.rows() == {"r1": "completed"}

  def test_a_restore_that_is_not_stored_leaves_the_queue_running(self, stored):
    stored.before = fails("queued")
    with pytest.raises(NotSaved):
      stored.queue.request_restore(done, "restore", "app")
    assert (stored.queue.state, stored.queue.restoring) == (QueueState.RUNNING, False)

  @pytest.mark.parametrize("ahead", [None, Store.REQUIRED, Store.BEST_EFFORT])
  async def test_a_restore_that_can_not_start_is_given_up_and_requests_are_accepted_again(self, stored, ahead):
    ran = []

    async def before():
      ran.append(task_id.get())

    if ahead is not None:
      stored.add(before, key="before", task_id="before", store=ahead)
    stored.queue.request_restore(before, "restore", "app", task_id="r1")
    stored.before = fails("running", "completed")
    given_up = []
    for _ in range(3):
      given_up.append(stored.queue.dispatch_tick())
      while stored.queue.snapshot()["running"]:
        await asyncio.sleep(0)
    assert given_up.count(True) == 1
    assert (stored.queue.state, stored.queue.restoring) == (QueueState.RUNNING, False)
    assert ran == (["before"] if ahead == Store.BEST_EFFORT else [])
    stored.before = lambda changes: None
    assert stored.add(done, key="after", scope="app:b", task_id="after").outcome == Outcome.ACCEPTED
    await stored.run()
    assert "r1" in [row["task_id"] for row in stored.queue.interrupt_lost()]
    assert "r1" not in ran and stored.rows()["r1"] == "interrupted" and stored.rows()["after"] == "completed"
    assert stored.rows().get("before") == {None: None, Store.REQUIRED: "completed", Store.BEST_EFFORT: "interrupted"}[ahead]

  async def test_a_restore_requested_before_a_save_failed_is_not_held_back_but_given_up(self, stored):
    stored.add(done, key="before", task_id="before")
    stored.queue.request_restore(done, "restore", "app", task_id="r1")
    stored.before = fails("running", "completed")
    stored.check = lambda: stored.before([(None, "running")])
    assert not stored.queue.check_save()
    assert stored.queue.dispatch_tick() is True
    assert stored.queue.state == QueueState.RUNNING

  async def test_the_database_is_not_tried_while_a_restore_runs_or_once_stopping(self, stored):
    release, tried = asyncio.Event(), []
    stored.check = lambda: tried.append(True)

    async def restore():
      await release.wait()
      stored.queue.end_restore()

    stored.queue.request_restore(restore, "restore", "app", task_id="r1")
    assert stored.queue.check_save()
    stored.queue.dispatch_tick()
    assert not stored.queue.check_save()
    release.set()
    await stored.run()
    assert stored.queue.check_save()
    stored.queue.stop()
    assert not stored.queue.check_save()
    assert len(tried) == 2

  async def test_a_running_restore_is_never_given_up(self, stored):
    release = asyncio.Event()

    async def restore():
      await release.wait()
      stored.queue.end_restore()

    stored.queue.request_restore(restore, "restore", "app", task_id="r1")
    assert stored.queue.dispatch_tick() is False
    stored.before = fails("queued", "running")
    assert (stored.queue.dispatch_tick(), stored.queue.state) == (False, QueueState.RESTORING)
    release.set()
    await stored.run()
    assert stored.rows() == {"r1": "completed"}


class TestAtOnce:
  async def test_a_tick_during_an_admission_returns_at_once_and_starts_nothing(self, stored):
    stored.add(done, key="waiting", task_id="waiting")
    saving, release = threading.Event(), threading.Event()

    def hold(changes):
      if threading.current_thread() is not threading.main_thread():
        saving.set()
        release.wait(5)

    stored.before = hold
    adding = asyncio.get_running_loop().run_in_executor(
        stored.pool, lambda: stored.add(done, task_id="replacing", key="waiting", on_conflict=OnConflict.REPLACE))
    while not saving.is_set():
      await asyncio.sleep(0)
    stored.queue.dispatch_tick()
    assert (stored.queue.snapshot()["running"], stored.rows()) == ([], {"waiting": "queued"})
    release.set()
    assert (await adding).outcome == Outcome.ACCEPTED
    await stored.run()
    assert stored.rows() == {"waiting": "cancelled", "replacing": "completed"}

  @pytest.mark.parametrize("seed", range(12))
  async def test_requests_cancels_checks_and_failing_saves_at_random(self, stored, seed, eager_threads):
    """Threads request, replace and cancel while the loop starts tasks, looks for lost ones and has saves fail before or
    after they are committed. Nothing runs twice, unstored or after its end, and each row ends as its task did: one is
    interrupted only when a save of its own failed."""
    chance, lock = random.Random(seed), threading.Lock()
    runs, finished, refused, accepted, unsaved, wrong = Counter(), {}, set(), set(), set(), []
    stored.names.update({"k0": Store.BEST_EFFORT, "k1": Store.REQUIRED, "k2": Store.REQUIRED, "k3": Store.REQUIRED})
    upkeep = set()  # the best-effort ones

    def draw():
      with lock:
        return chance.random()

    def maybe_fail(changes):
      if draw() < 0.04:
        with lock:
          unsaved.update(task.task_id for task, _ in changes)
        raise NotSaved("the database is locked")

    def maybe_fail_late(changes):
      # A waiting task's cancel that is committed is never reported as failed: SQLite undoes a commit that fails.
      if not any(status == "cancelled" and task.started_at is None for task, status in changes):
        maybe_fail(changes)

    stored.before, stored.after = maybe_fail, maybe_fail_late

    async def work():
      me = task_id.get()
      runs[me] += 1
      row = Task.get_or_none(Task.task_id == me)
      if (row and row.status) != "running" and not (me in upkeep and me in unsaved):
        wrong.append(f"{me} ran while stored as {row and row.status}")
      for _ in range(int(draw() * 4)):
        await asyncio.sleep(0)
      if draw() < 0.2:
        finished[me] = "failed"
        raise RuntimeError("broke")
      finished[me] = "completed"

    def produce():
      try:
        for _ in range(25):
          new, key = new_id(), f"k{int(draw() * 4)}"
          if key == "k0":
            upkeep.add(new)
          try:
            added = stored.add(work, key=key, scope=f"app:{int(draw() * 3)}", task_id=new,
                               on_conflict=OnConflict.REPLACE if draw() < 0.5 else OnConflict.QUEUE)
            assert added.outcome == Outcome.ACCEPTED
            with lock:
              accepted.add(new)
            if draw() < 0.15:
              stored.queue.cancel_task(new)
          except NotSaved:
            if new not in accepted:
              refused.add(new)
      finally:
        db.close()

    with ThreadPoolExecutor(max_workers=5) as producers:
      producing = [producers.submit(produce) for _ in range(5)]
      while not all(future.done() for future in producing):
        stored.queue.dispatch_tick()
        if draw() < 0.3:
          stored.queue.interrupt_lost()
        if draw() < 0.3:
          stored.queue.check_save()
        await asyncio.sleep(0.0005)
    for future in producing:
      future.result()

    if seed % 3 == 0:
      # An exit at this moment: the queue is gone, and a new one starts over its rows.
      held = {task["task_id"] for tasks in stored.queue.snapshot().values() for task in tasks}
      stored.queue.stop()
      while stored.queue.snapshot()["running"]:
        await asyncio.sleep(0)
      stored.queue = stored.boot()
    else:
      held = set()
      stored.before = stored.after = lambda changes: None
      stored.queue.check_save()
      await stored.run()
      assert stored.queue.snapshot() == {"running": [], "queued": []}
    stored.before = stored.after = lambda changes: None
    stored.queue.interrupt_lost()

    rows = stored.rows()
    assert wrong == [] and set(runs.values()) <= {1}
    assert not refused & runs.keys() and not refused & upkeep
    assert accepted - (upkeep & unsaved) <= rows.keys()
    for each, status in rows.items():
      assert status in ENDED
      if status in ("completed", "failed"):
        assert finished.get(each) == status
      elif status == "cancelled":
        assert each not in finished or each in unsaved
      else:
        assert each in unsaved | held, f"{each} is interrupted, though every save of it succeeded"
