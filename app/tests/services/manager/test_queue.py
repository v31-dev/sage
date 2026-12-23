
import threading
from types import SimpleNamespace

import pytest
from peewee import OperationalError

from services.history import save_tasks, task_history
from services.manager.lifecycle import REQUESTS
from services.manager.queue import SCOPES, TASK_NAMES, QueueMixin
from services.notification import Notifications
from services.updates import Fact, UpdateFeed, Updates, UpdateSource
from tests.conftest import Signals
from utils.executor import LANES, NOTIFICATIONS_EXECUTOR
from utils.queue import Outcome, QueuedTask, Store, TaskQueue


@pytest.fixture
def hub(register):
  return register(Updates, Signals())


class TestQueueFacts:
  class Queue(QueueMixin):
    """What the queue holds that topics show, which the tests change."""

    def __init__(self):
      self.snapshot = {"running": [], "queued": []}
      self.state = "running"
      self.queue_facts = self.tasks_queue_facts()

    def task_snapshot(self):
      return {name: list(tasks) for name, tasks in self.snapshot.items()}

    def task_state(self):
      return self.state

  @pytest.fixture
  def queue(self, hub):
    queue = self.Queue()
    queue._queue_changed([])
    hub.signals.clear()
    return queue

  def test_the_queue_shows_its_tasks_and_its_state(self):
    queue = self.Queue()
    queue.state = "paused"
    queue.snapshot["running"].append({"task_id": "t1"})
    values = {fact._source: fact._compute() for fact in queue.tasks_queue_facts()}
    assert values == {UpdateSource.TASKS: {"running": [{"task_id": "t1"}], "queued": []},
                      UpdateSource.QUEUE_STATE: "paused"}

  def test_both_are_shown_the_first_time(self, hub):
    self.Queue()._queue_changed([])
    assert sorted(source for source, _ in hub.signals) == [UpdateSource.QUEUE_STATE, UpdateSource.TASKS]

  def test_a_change_that_nothing_shows_is_not_a_change(self, queue, hub):
    queue._queue_changed([])
    assert hub.signals == []

  def test_a_task_that_starts_and_ends_changes_the_tasks_only(self, queue, hub):
    queue.snapshot["running"].append({"task_id": "t1", "name": "deploy"})
    queue._queue_changed([])
    queue.snapshot["running"].clear()
    queue._queue_changed([])
    assert hub.signals == [(UpdateSource.TASKS, None), (UpdateSource.TASKS, None)]

  def test_the_state_changing_changes_the_state_only(self, queue, hub):
    queue.state = "paused"
    queue._queue_changed([])
    assert hub.signals == [(UpdateSource.QUEUE_STATE, None)]

  def test_every_fact_the_queue_is_given_is_checked(self, queue, hub):
    seen = []
    queue.queue_facts.append(Fact(lambda: seen.append("checked") or len(seen), UpdateSource.RESTORING))
    queue._queue_changed([])
    assert seen == ["checked"]
    assert hub.signals == [(UpdateSource.RESTORING, None)]

  def test_a_fact_whose_callback_raises_leaves_the_ones_after_it_checked(self, queue, hub):
    def fail(value):
      raise RuntimeError("database is locked")

    queue.queue_facts[:0] = [Fact(lambda: 1, on_change=fail)]
    queue.state = "paused"
    queue._queue_changed([])
    assert hub.signals == [(UpdateSource.QUEUE_STATE, None)]


def finished(**fields):
  return QueuedTask(**{"name": "deploy", "key": ("lifecycle", "c1"), "scopes": frozenset({"worker:w1:container:c1"}),
                       "task": lambda: None, "params": {"container_id": "c1"}, "executor": "main", "task_id": "t-1", **fields})


class TestHistoryFilters:
  def test_the_choices_are_every_declared_name_and_lane_with_those_stored_and_the_statuses(self, db, hub):
    save_tasks([(finished(name="sync_workers", executor="retired"), "completed")])
    save_tasks([(finished(task_id="t-2"), "failed")])
    assert QueueMixin().task_history_filters() == {
        "names": sorted({*TASK_NAMES, "sync_workers"}), "executors": sorted({*LANES, "retired"}),
        "statuses": ["completed", "failed", "cancelled", "interrupted"]}


class TestEndedTasks:
  def test_the_rows_of_ended_tasks_go_to_the_history_feed_as_the_history_returns_them(self, db, hub):
    queue = TestQueueFacts.Queue()
    queue._queue_changed(save_tasks([(finished(), "failed")]))
    [(feed, rows, _)] = hub.published
    assert (feed, rows) == (UpdateFeed.TASK_HISTORY, task_history()["tasks"])

  def test_a_change_that_ends_no_task_publishes_nothing(self, db, hub):
    TestQueueFacts.Queue()._queue_changed(save_tasks([(finished(), "running")]))
    assert hub.published == []


@pytest.mark.parametrize("given_up", [True, False])
def test_a_restore_given_up_is_followed_by_what_runs_at_startup(given_up):
  manager, asked = QueueMixin(), []
  manager.task_queue = SimpleNamespace(dispatch_tick=lambda: given_up)
  manager.request_startup = lambda: asked.append("startup")
  manager.dispatch_tick()
  assert asked == (["startup"] if given_up else [])


class TestStores:
  """What is stored of each task, by its name."""

  def test_what_a_user_asks_for_and_what_runs_once_is_required(self):
    for name in (*REQUESTS, "build", "backup_automatic", "backup_platform", "restore_platform", "delete_archive", "clear_store",
                 "add_worker", "remove_worker", "reboot_worker", "test_s3"):
      assert TASK_NAMES[name] == Store.REQUIRED, name

  def test_only_corrective_work_runs_without_a_record(self):
    assert {
        name for name,
        store in TASK_NAMES.items() if store == Store.BEST_EFFORT} == {
        "apply_worker",
        "apply_dns",
        "cleanup_orphan",
        "repair_worker_stack",
        "repair_registry",
        "clean_registry",
        "cleanup_worker_tmp",
        "prune_worker",
        "renew_certificates",
        "prune_backups",
        "metrics_cleanup",
        "logs_cleanup",
        "purge_history",
        "safety_copies_cleanup"}

  def test_only_what_runs_every_few_minutes_is_stored_if_it_fails(self):
    assert {name for name, store in TASK_NAMES.items() if store == Store.FAILURE and not name.startswith("check_")} == {
        "observe_workers", "refresh_worker_paths", "list_tunnels", "connect_cloudflare", "reconcile_worker", "reconcile_dns",
        "observe_containers", "list_records", "read_record", "flush_metrics"}


class TestUnwritableDatabase:
  TEXT = ("Sage can't write to its database: it is read-only. Until it can, changes are refused, and tasks such as Deploys and "
          "scheduled backups don't start.")

  @pytest.fixture
  def told(self, register):
    """The notices sent, each with the thread it was sent on."""
    told = []
    register(Notifications, SimpleNamespace(
        notify=lambda *args, **kwargs: told.append((args, kwargs, threading.current_thread().name))))
    return told

  @pytest.fixture
  def queue(self, db, told):
    manager = QueueMixin()
    manager.task_queue = TaskQueue(SCOPES, LANES, save=manager._save_tasks, names=TASK_NAMES)
    return manager.task_queue

  @staticmethod
  def add(queue, name="deploy"):
    return queue.add_task(task=lambda: None, key=(name,), scopes=set(), executor="main")

  @staticmethod
  def sent():
    """Waits for what was handed to the notifications' thread."""
    NOTIFICATIONS_EXECUTOR.submit(lambda: None).result()

  def test_a_request_that_can_not_be_stored_is_refused_and_told(self, db, queue, told):
    db.execute_sql("PRAGMA query_only = 1")
    with pytest.raises(OperationalError):
      self.add(queue)
    self.sent()
    [(args, kwargs, thread)] = told
    assert (args, kwargs) == ((self.TEXT, "error"), {"key": ("database",)})
    assert thread.startswith("sage-notifications")

  async def test_a_start_that_can_not_be_stored_is_told(self, db, queue, told):
    self.add(queue)
    db.execute_sql("PRAGMA query_only = 1")
    queue.dispatch_tick()
    self.sent()
    assert [args[0] for args, *_ in told] == [self.TEXT]
    assert len(queue.snapshot()["queued"]) == 1

  def test_best_effort_work_goes_on_and_is_told(self, db, queue, told):
    db.execute_sql("PRAGMA query_only = 1")
    assert self.add(queue, "purge_history").outcome == Outcome.ACCEPTED
    self.sent()
    assert [args[0] for args, *_ in told] == [self.TEXT]

  def test_another_error_is_raised_and_not_told(self, db, queue, told, monkeypatch):
    def broken(changes):
      raise KeyError("a mistake")
    monkeypatch.setattr("services.manager.queue.save_tasks", broken)
    with pytest.raises(KeyError):
      self.add(queue)
    self.sent()
    assert told == []
