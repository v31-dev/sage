
import asyncio
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from peewee import OperationalError

from services.db.models import Task
from services.history import interrupt_tasks, save_tasks, task_history
from services.manager.lifecycle import REQUESTS
from services.manager.queue import NAMED, ONE_TIME, SCOPES, TASK_NAMES, QueueMixin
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
      self.problem = None
      self.queue_facts = self.tasks_queue_facts()

    def task_snapshot(self):
      return {name: list(tasks) for name, tasks in self.snapshot.items()}

    def task_state(self):
      return self.state

    def database_problem(self):
      return self.problem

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
                      UpdateSource.QUEUE_STATE: "paused", UpdateSource.DATABASE: None}

  def test_each_is_shown_the_first_time(self, hub):
    self.Queue()._queue_changed([])
    assert sorted(source for source, _ in hub.signals) == [UpdateSource.DATABASE, UpdateSource.QUEUE_STATE, UpdateSource.TASKS]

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


class TestInterrupted:
  """The notice of the tasks found interrupted."""

  @pytest.fixture
  def manager(self, db, hub, monkeypatch):
    monkeypatch.setattr(Notifications, "dispatch", lambda self, notification: None)
    manager = QueueMixin()
    manager.task_queue = TaskQueue(SCOPES, names=TASK_NAMES, executors={"main": None}, save=save_tasks, interrupt=interrupt_tasks)
    return manager

  @staticmethod
  def leave(name, task_id, started=True, labels=None):
    save_tasks([(finished(name=name, task_id=task_id, labels=labels or {}), "queued")])
    if started:
      Task.update(status="running", started_at=Task.created_at).where(Task.task_id == task_id).execute()

  def test_what_is_asked_for_again_is_not_told(self, manager, notices):
    names = ("stop", "build", "add_worker", "discover_backups", "recover", "prune_worker")
    for name in names:
      self.leave(name, name)
    assert len(manager.interrupt_lost_tasks()) == len(names)
    assert notices() == []

  def test_one_time_actions_are_told_once_and_together_by_what_they_act_on(self, manager, notices):
    self.leave("restore", "t1", labels={"Application": "shop / web", "Worker": "w1"})
    self.leave("clear_store", "t2", started=False)
    self.leave("prune_worker", "t3")
    manager.interrupt_lost_tasks()
    manager.interrupt_lost_tasks()
    [(type, content, _)] = notices()
    assert type == "warning"
    assert content.startswith("Interrupted, and may not have finished: ")
    assert "Restore (shop / web, w1)" in content and "Deletion of all S3 backups" in content and "prune" not in content

  def test_a_schedules_backup_is_told_only_once_it_started(self, manager, notices):
    """One that had not is asked for again at the start (`request_backup_catch_up`)."""
    for name in ("backup_automatic", "backup_platform_automatic"):
      self.leave(name, f"{name}-waiting", started=False)
    manager.interrupt_lost_tasks()
    assert notices() == []
    self.leave("backup_platform", "asked", started=False)
    self.leave("backup_automatic", "ran")
    manager.interrupt_lost_tasks()
    [(_, content, _)] = notices()
    assert "Platform backup" in content and "Automatic backup" in content

  def test_only_the_first_are_named(self, manager, notices):
    for index in range(NAMED + 2):
      self.leave("reboot_worker", f"t{index}", labels={"Worker": f"w{index}"})
    manager.interrupt_lost_tasks()
    [(_, content, _)] = notices()
    assert content.count("Worker restart") == NAMED and "and 2 more" in content

  def test_its_link_shows_what_was_found_then_and_nothing_found_before_or_since(self, manager, notices):
    self.leave("restore", "then")
    manager.interrupt_lost_tasks()
    link = notices()[0][2]
    path, _, query = link.partition("?")
    found = Task.get_by_id("then").finished_at
    for task_id, hours in (("before", -1), ("since", 1)):
      self.leave("restore", task_id)
      at = found + timedelta(hours=hours)
      Task.update(status="interrupted", created_at=at, finished_at=at).where(Task.task_id == task_id).execute()
    values = dict(part.split("=") for part in query.split("&"))
    assert path.endswith("/tasks")
    shown = task_history(status=values["status"], from_ts=datetime.fromisoformat(values["from"]),
                         to_ts=datetime.fromisoformat(values["to"]))
    assert [task["task_id"] for task in shown["tasks"]] == ["then"]

  def test_the_queue_says_which_tasks_a_restart_drops(self, manager):
    names = ("backup", "clear_store", "backup_automatic", "delete_archive", "delete_volume_archives", "deploy", "prune_worker")
    for name in names:
      manager.add_task(task=lambda: None, key=(name,), scopes=set(), executor="main",
                       params={"container_id": "c1"}, inputs={"deploy": SimpleNamespace(content_hash="h")})
    assert [task["name"] for task in manager.task_snapshot()["queued"] if task["dropped_by_restart"]] == ["backup", "clear_store"]

  def test_every_stored_task_is_a_one_time_action_or_left_out_on_purpose(self):
    """A new one that nothing asks for again belongs in `ONE_TIME`, or its loss is silent."""
    assert {name for name, store in TASK_NAMES.items() if store == Store.REQUIRED} - ONE_TIME.keys() == {
        # From the container's intent, or its record and runtime.
        "deploy", "stop", "delete", "force_delete", "build", "recover", "reset", "reboot_start",
        # From the worker's row, or its observation.
        "add_worker", "remove_worker", "converge_worker", "discover_builds",
        # By a start.
        "discover_backups", "refresh_latest_release",
        # Not worth a notice.
        "send_summary_notification", "test_notifications", "test_s3", "discover_config_copies"}

  def test_every_one_is_a_task_stored_as_it_is_accepted(self):
    assert {TASK_NAMES[name] for name in ONE_TIME} == {Store.REQUIRED}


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
                 "add_worker", "repair_worker", "remove_worker", "reboot_worker", "resync_worker", "test_s3"):
      assert TASK_NAMES[name] == Store.REQUIRED, name

  def test_only_corrective_work_runs_without_a_record(self):
    assert {
        name for name,
        store in TASK_NAMES.items() if store == Store.BEST_EFFORT} == {
        "apply_worker",
        "apply_dns",
        "record_crash", "cleanup_orphan",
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
        "observe_containers", "list_records", "measure_disk", "read_record", "flush_metrics", "send_heartbeat"}


class TestUnwritableDatabase:
  TEXT = ("Sage can't write to its database: it is read-only. Until it can, changes may be refused, and tasks such as Deploys and "
          "scheduled backups don't start.")

  @pytest.fixture
  def told(self, register):
    """The notices sent, each with the thread it was sent on."""
    told = []
    register(Notifications, SimpleNamespace(
        notify=lambda *args, **kwargs: told.append((args, kwargs, threading.current_thread().name))))
    return told

  @pytest.fixture
  def manager(self, db, told, hub):
    manager = QueueMixin()
    manager.task_queue = TaskQueue(SCOPES, LANES, save=manager._save_tasks, interrupt=interrupt_tasks,
                                   notify=manager._queue_changed, check=manager._check_database, names=TASK_NAMES)
    manager.queue_facts = manager.tasks_queue_facts()
    return manager

  @pytest.fixture
  def queue(self, manager):
    return manager.task_queue

  @staticmethod
  def add(queue, name="build"):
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

  @pytest.mark.parametrize("name", ["build", "purge_history"])
  async def test_a_start_that_can_not_be_stored_is_told(self, db, queue, told, name):
    self.add(queue, name)
    db.execute_sql("PRAGMA query_only = 1")
    queue.dispatch_tick()
    self.sent()
    assert told and {args[0] for args, *_ in told} == {self.TEXT}
    assert len(queue.snapshot()["queued"]) == (name == "build")
    while queue.snapshot()["running"]:
      await asyncio.sleep(0.01)
    self.sent()

  def test_best_effort_work_goes_on_and_is_told(self, db, queue, told):
    db.execute_sql("PRAGMA query_only = 1")
    assert self.add(queue, "purge_history").outcome == Outcome.ACCEPTED
    self.sent()
    assert [args[0] for args, *_ in told] == [self.TEXT]

  def test_an_idle_sage_finds_out_shows_it_and_shows_when_it_is_over(self, db, manager, told, hub):
    manager.check_stored_tasks()
    assert (manager.database_problem(), told) == (None, [])
    hub.signals.clear()
    db.execute_sql("PRAGMA query_only = 1")
    manager.check_stored_tasks()
    manager.check_stored_tasks()
    self.sent()
    assert manager.database_problem() == "Sage can't write to its database: it is read-only."
    assert {args[0] for args, *_ in told} == {self.TEXT}
    db.execute_sql("PRAGMA query_only = 0")
    manager.check_stored_tasks()
    assert manager.database_problem() is None
    assert hub.signals == [(UpdateSource.DATABASE, None)] * 2

  def test_the_look_at_the_database_changes_nothing_in_it(self, db, manager):
    db.execute_sql("PRAGMA user_version = 7")
    before = list(db.connection().iterdump())
    manager.check_stored_tasks()
    assert list(db.connection().iterdump()) == before
    assert db.execute_sql("PRAGMA user_version").fetchone() == (7,)

  def test_another_error_holds_back_tasks_too_so_it_is_shown_and_told_without_its_text(self, db, manager, queue, told, monkeypatch):
    def broken(changes):
      raise KeyError("a mistake")
    monkeypatch.setattr("services.manager.queue.save_tasks", broken)
    with pytest.raises(KeyError):
      self.add(queue)
    self.sent()
    assert manager.database_problem() == "Sage can't store its tasks: its log says why."
    [(args, kwargs, _)] = told
    assert args == ("Sage can't store its tasks: its log says why. Until it can, changes may be refused, and tasks such as Deploys "
                    "and scheduled backups don't start.", "error")
