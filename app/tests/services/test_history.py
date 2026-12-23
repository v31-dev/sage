from datetime import datetime, timedelta

import pytest
from peewee import OperationalError

import config
from services.builds.commands import begin_build, settle_build
from services.containers.record import Operation
from services.db.models import Build, Container, ContainerEvent, Notification, Task, Worker, WorkerEvent
from services.history import (container_events, purge_history, record_container_event, record_worker_event, save_tasks, task_history,
                              task_history_filters, worker_events)
from services.updates import UpdateFeed, Updates
from utils.logging import task_id, task_times
from utils.queue import QueuedTask


def record_task(task, status):
  [row] = save_tasks([(task, status)])
  return row


@pytest.fixture
def container(application, worker):
  return Container.create(application=application, worker=worker)


def operation(operation_id, details=None):
  return Operation(operation_id, "deploy", "executing", datetime(2026, 1, 1), input_hash="a" * 64, details=details)


@pytest.fixture
def published(monkeypatch):
  """The rows the test sends to feeds, with the feed and its key, in order."""
  sent = []
  monkeypatch.setattr(Updates(), "publish", lambda feed, rows, key=None: sent.append((feed, rows, key)))
  return sent


@pytest.fixture
def in_task():
  """Runs the test as task `t1`."""
  token = task_id.set("t1")
  yield
  task_id.reset(token)


class TestContainerEvents:
  def test_an_event_records_the_running_task_and_what_the_container_was(self, container, in_task):
    assert record_container_event(container, "deploy", "admitted", operation("op1")) is True

    event = ContainerEvent.get()
    assert (event.container_id, event.subject_id, event.application_name, event.worker_hostname) == (
        container.id, container.id, "demo-web", "w1")
    assert (event.action, event.transition, event.operation_id, event.task_id) == ("deploy", "admitted", "op1", "t1")

  def test_outside_a_task_it_has_none(self, container):
    record_container_event(container, "stop", "succeeded")
    assert ContainerEvent.get().task_id is None

  def test_a_repeated_dedupe_key_is_recorded_once(self, container):
    assert record_container_event(container, "deploy", "succeeded", dedupe_key="op1:succeeded") is True
    assert record_container_event(container, "deploy", "succeeded", dedupe_key="op1:succeeded") is False
    assert ContainerEvent.select().count() == 1

  def test_a_reason_is_kept_as_structured_data(self, container):
    record_container_event(container, "deploy", "failed", reason={"phase": "pull", "error": "timeout"})
    assert ContainerEvent.get().reason == {"phase": "pull", "error": "timeout"}

  def test_an_event_names_its_operations_details_under_its_own_reason(self, container):
    details = {"image": "nginx@sha256:" + "ab" * 32, "version": "latest (abababababab)"}
    record_container_event(container, "deploy", "admitted", operation("op1", details))
    record_container_event(container, "deploy", "failed", operation("op1", details), reason={"error": "timeout"})
    assert [event.reason for event in ContainerEvent.select().order_by(ContainerEvent.id)] == [
        details, {**details, "error": "timeout"}]

  def test_reading_container_events_returns_newest_first_with_limit(self, container, in_task):
    record_container_event(container, "deploy", "admitted", operation("op1"))
    record_container_event(container, "deploy", "succeeded", operation("op1"))
    record_container_event(container, "stop", "succeeded", operation("op2"))

    listed = container_events(container.id, limit=2)
    assert [(event["action"], event["transition"], event["operation_id"], event["task_id"]) for event in listed] == [
        ("stop", "succeeded", "op2", "t1"), ("deploy", "succeeded", "op1", "t1")]

  def test_reading_without_a_limit_takes_the_configured_one(self, container, monkeypatch):
    monkeypatch.setattr(config, "LIST_MAX_ROWS", 1)
    record_container_event(container, "deploy", "succeeded")
    record_container_event(container, "stop", "succeeded")
    assert [event["action"] for event in container_events(container.id)] == ["stop"]


class TestEventTaskTimes:
  def test_each_event_carries_its_task_times_from_the_queue_or_the_history(self, container, clock):
    for task, transition in (("t-done", "succeeded"), ("t-live", "admitted"), ("t-gone", "succeeded"),
                             (None, "observed")):
      token = task_id.set(task)
      record_container_event(container, "deploy", transition)
      task_id.reset(token)
    queued = datetime(2026, 1, 1, 11, 0)
    record_task(finished("t-done", queued_at=queued, started_at=queued + timedelta(seconds=2)), "completed")
    live = {"task_id": "t-live", "queued_at": queued, "started_at": None}

    times = {event["task_id"]: event["task"] for event in container_events(container.id, [live])}

    assert times == {
        None: None,
        "t-gone": None,
        "t-live": {"queued_at": queued, "started_at": None, "finished_at": None},
        "t-done": {"queued_at": queued, "started_at": queued + timedelta(seconds=2),
                   "finished_at": datetime(2026, 1, 1, 12, 0)},
    }

  def test_an_interrupted_task_has_no_end(self, container, in_task, clock):
    record_container_event(container, "deploy", "admitted")
    queued = datetime(2026, 1, 1, 11, 0)
    record_task(finished("t1", queued_at=queued, started_at=queued), "interrupted")
    assert container_events(container.id)[0]["task"] == {"queued_at": queued, "started_at": queued, "finished_at": None}

  def test_a_task_still_in_the_queue_takes_its_times_from_there(self, worker, in_task):
    record_worker_event("w1", "reboot", "admitted")
    queued = datetime(2026, 1, 1, 11, 0)
    live = {"task_id": "t1", "queued_at": queued, "started_at": queued}

    assert worker_events("w1", [live])[0]["task"] == {"queued_at": queued, "started_at": queued, "finished_at": None}


class TestEventFeeds:
  def test_a_recorded_event_is_sent_to_its_containers_or_workers_feed_with_its_running_tasks_times_once(
          self, container, worker, published):
    times = {"queued_at": datetime(2026, 1, 1, 11, 58), "started_at": datetime(2026, 1, 1, 11, 59)}
    token, times_token = task_id.set("t1"), task_times.set(times)
    try:
      for _ in range(2):
        record_container_event(container, "deploy", "succeeded", operation("op1"), reason={"cause": "pull"},
                               dedupe_key="op1:succeeded")
        record_worker_event("w1", "reboot", "succeeded", dedupe_key="op2:succeeded")
    finally:
      task_times.reset(times_token)
      task_id.reset(token)

    [(feed, [row], key), (worker_feed, [worker_row], worker_key)] = published
    assert (feed, key, worker_feed, worker_key) == (UpdateFeed.CONTAINER_EVENTS, container.id, UpdateFeed.WORKER_EVENTS, "w1")
    assert row == container_events(container.id, [{"task_id": "t1", **times}])[0]
    assert (row["id"], row["action"], row["operation_id"], row["reason"], row["task"]) == (
        ContainerEvent.get().id, "deploy", "op1", {"cause": "pull"}, {**times, "finished_at": None})
    assert (worker_row["id"], worker_row["task"]) == (WorkerEvent.get().id, {**times, "finished_at": None})

  def test_an_observation_belongs_to_no_task_even_one_running(self, container, worker, published):
    token, times_token = task_id.set("t1"), task_times.set({"queued_at": datetime(2026, 1, 1), "started_at": datetime(2026, 1, 1)})
    try:
      record_container_event(container, "health", "observed", reason={"health": "unhealthy"})
      record_worker_event("w1", "readiness", "observed", reason={"status": "online"})
      record_worker_event("w1", "infrastructure", "succeeded")
    finally:
      task_times.reset(times_token)
      task_id.reset(token)
    assert [(rows[0]["task_id"], rows[0]["task"] is None) for _, rows, _ in published] == [
        (None, True), (None, True), ("t1", False)]
    assert (ContainerEvent.get().task_id, [event.task_id for event in WorkerEvent.select().order_by(WorkerEvent.id)]) == (
        None, [None, "t1"])

  def test_an_event_outside_a_task_is_sent_without_times(self, container, published):
    record_container_event(container, "health", "observed", reason={"health": "unhealthy"})
    [(_, [row], _)] = published
    assert (row["task_id"], row["task"]) == (None, None)


class TestUnwritableDatabase:
  @pytest.fixture(params=["container", "worker"])
  def record(self, request, container, worker, db):
    db.execute_sql("PRAGMA query_only = 1")
    if request.param == "container":
      return lambda transition: record_container_event(container, "health", transition)
    return lambda transition: record_worker_event(worker.hostname, "readiness", transition)

  def test_an_observation_is_left_out_with_a_line_in_the_log(self, record, published, caplog):
    assert record("observed") is False
    assert published == []
    assert caplog.messages == ["An observed change is left out of the history: Sage can't write to its database: it is read-only."]

  def test_an_event_of_an_operation_is_an_error(self, record):
    with pytest.raises(OperationalError, match="readonly"):
      record("admitted")

  def test_another_error_of_an_observation_is_an_error(self, container, db):
    db.drop_tables([ContainerEvent], safe=False)
    with pytest.raises(OperationalError, match="no such table"):
      record_container_event(container, "health", "observed")


class TestReadingAfter:
  def test_the_events_after_one_are_the_newer_ones_newest_first(self, container, worker):
    for transition in ("admitted", "succeeded", "failed"):
      record_container_event(container, "deploy", transition)
      record_worker_event("w1", "reboot", transition)
    first_container, first_worker = ContainerEvent.select().first().id, WorkerEvent.select().first().id
    assert [event["transition"] for event in container_events(container.id, after_id=first_container)] == ["failed", "succeeded"]
    assert [event["transition"] for event in worker_events("w1", after_id=first_worker)] == ["failed", "succeeded"]


class TestWorkerEvents:
  def test_an_event_of_a_worker_is_linked_to_its_row(self, worker):
    record_worker_event("w1", "reboot", "admitted", operation_id="op1")
    assert (WorkerEvent.get().worker_id, WorkerEvent.get().subject_id, WorkerEvent.get().operation_id) == ("w1", "w1", "op1")

  def test_an_event_of_a_hostname_that_is_no_worker_keeps_only_its_name(self, db):
    assert record_worker_event("w9", "add", "rejected", reason={"owner": "another Sage"}) is True
    assert (WorkerEvent.get().worker_id, WorkerEvent.get().subject_id, WorkerEvent.get().reason) == (
        None, "w9", {"owner": "another Sage"})

  def test_a_repeated_dedupe_key_is_recorded_once(self, worker):
    record_worker_event("w1", "connectivity", "observed", dedupe_key="w1:offline:1")
    assert record_worker_event("w1", "connectivity", "observed", dedupe_key="w1:offline:1") is False
    assert WorkerEvent.select().count() == 1

  def test_reading_worker_events_returns_newest_first_including_pre_row_history(self, db, in_task):
    record_worker_event("w1", "add", "rejected", reason={"owner": "other"})
    Worker.create(hostname="w1", subdomain="red")
    record_worker_event("w1", "infrastructure", "succeeded", operation_id="op1")
    record_worker_event("w1", "reboot", "succeeded", operation_id="op2")

    listed = worker_events("w1", limit=2)
    assert [(event["action"], event["transition"], event["task_id"]) for event in listed] == [
        ("reboot", "succeeded", "t1"), ("infrastructure", "succeeded", "t1")]
    assert [event["action"] for event in worker_events("w1")] == ["reboot", "infrastructure", "add"]


def test_purging_deletes_the_history_older_than_its_days_and_keeps_the_rest(container, application, worker, clock):
  Worker.update(builds=True).execute()
  for build_id in ("b-failed", "b-succeeded", "b-running"):
    begin_build(build_id, application.id, "w1", "main", "h")
  settle_build("b-failed", "failed", "it failed")
  settle_build("b-succeeded", "succeeded", digest="sha256:x")
  record_container_event(container, "deploy", "succeeded")
  record_worker_event("w1", "reboot", "succeeded")
  Notification.create(content="Deployed.")
  record_task(finished("t-old"), "completed")
  record_task(finished("t-interrupted"), "interrupted")
  open_task("t-queued", "queued")
  open_task("t-running", "running")
  clock.advance(timedelta(days=14))
  record_container_event(container, "stop", "succeeded")
  record_worker_event("w1", "repair", "succeeded")
  Notification.create(content="Stopped.")
  record_task(finished("t-new"), "completed")
  begin_build("b-new", application.id, "w1", "main", "h")
  settle_build("b-new", "cancelled", "it was cancelled")
  clock.advance(timedelta(seconds=1))

  assert purge_history(14) == 6

  assert sorted(build.task_id for build in Build.select()) == ["b-new", "b-running", "b-succeeded"]

  assert [event.action for event in ContainerEvent.select()] == ["stop"]
  assert [event.action for event in WorkerEvent.select()] == ["repair"]
  assert [notification.content for notification in Notification.select()] == ["Stopped."]
  assert sorted(task.task_id for task in Task.select()) == ["t-new", "t-queued", "t-running"]


def test_purging_without_days_keeps_the_configured_retention(container, clock, monkeypatch):
  monkeypatch.setattr(config, "RETENTION_DAYS", 1)
  record_container_event(container, "deploy", "succeeded")
  clock.advance(timedelta(days=2))
  record_container_event(container, "stop", "succeeded")
  assert purge_history() == 1
  assert [event.action for event in ContainerEvent.select()] == ["stop"]


def open_task(task_id_, status):
  Task.create(task_id=task_id_, name="deploy", scopes=["worker:w1"], labels={}, executor="app", status=status)


def finished(task_id_="t1", key=("lifecycle", "c1"), labels=None, scopes=("worker:w1:container:c1",), name="deploy",
             **fields):
  return QueuedTask(name=name, key=key, scopes=frozenset(scopes), task=lambda: None, executor="app", task_id=task_id_,
                    params={"container_id": "c1"}, inputs={"snapshot": {"secret": "s"}},
                    labels={"Application": "shop / web", "Worker": "w1"} if labels is None else labels, **fields)


class TestTaskRecords:
  def test_a_finished_task_keeps_what_identifies_it_and_what_people_call_it_but_not_its_inputs(self, db, clock):
    task = finished(queued_at=datetime(2026, 1, 1, 11, 58), started_at=datetime(2026, 1, 1, 11, 59))
    row = record_task(task, "completed")

    stored = Task.get()
    assert (stored.task_id, stored.name, stored.scopes, stored.params, stored.labels, stored.executor, stored.status) == (
        "t1", "deploy", ["worker:w1:container:c1"], {"container_id": "c1"},
        {"Application": "shop / web", "Worker": "w1"}, "app", "completed")
    assert (stored.created_at, stored.started_at, stored.finished_at) == (
        datetime(2026, 1, 1, 11, 58), datetime(2026, 1, 1, 11, 59), datetime(2026, 1, 1, 12, 0))
    assert row["task_id"] == "t1" and "secret" not in str(row)

  def test_a_task_cancelled_before_it_started_has_no_start(self, db):
    record_task(finished(), "cancelled")
    assert Task.get().started_at is None


class TestTaskHistory:
  @pytest.fixture
  def tasks(self, db, clock):
    for index, (labels, scopes) in enumerate([
        ({"Application": "shop / web", "Worker": "w1"}, ["worker:w1:container:c1"]),
        ({"Application": "shop / api", "Worker": "w2"}, ["worker:w2:container:c2"]),
        ({"Domain": "100%_off.example.com"}, ["domain:id:d1"]),
        ({}, ["certificate"]),
    ]):
      record_task(finished(f"t{index}", labels=labels, scopes=scopes), "completed")
      clock.advance(timedelta(minutes=1))
    Task.insert(task_id="old", name="deploy", scopes=["worker:w1"], params={}, executor="app", status="failed",
                finished_at=clock.current).execute()

  def ids(self, **filters):
    return sorted(task["task_id"] for task in task_history(**filters)["tasks"])

  @pytest.mark.parametrize("label, expected", [
      ("web", ["t0"]), ("SHOP", ["t0", "t1"]), ("w2", ["t1"]), ("100%_off", ["t2"]), ("100%x", []), ("_", ["t2"]),
      ("Application", [])])
  def test_a_label_matches_any_label_holding_the_text_in_any_case(self, tasks, label, expected):
    assert self.ids(label=label) == expected

  def test_a_scope_still_matches_itself_and_its_children(self, tasks):
    assert self.ids(scope="worker:w1") == ["old", "t0"]
    assert self.ids(scope="worker:w*") == ["old", "t0", "t1"]

  def test_filters_combine(self, tasks):
    assert self.ids(label="shop", scope="worker:w2") == ["t1"]

  def test_the_newest_finished_come_first_with_how_many_match(self, tasks):
    result = task_history(label="shop", limit=1)
    assert ([task["task_id"] for task in result["tasks"]], result["total"]) == (["t1"], 2)

  def test_only_ended_tasks_are_listed_and_counted(self, tasks):
    open_task("t-queued", "queued")
    open_task("t-running", "running")
    record_task(finished("t-interrupted", scopes=["worker:w1"]), "interrupted")
    result = task_history(scope="worker:w1")
    assert (sorted(task["task_id"] for task in result["tasks"]), result["total"]) == (["old", "t-interrupted", "t0"], 3)
    assert self.ids(status="interrupted") == ["t-interrupted"]
    assert self.ids(status="running") == []

  def test_the_filters_offer_the_stored_names_and_executors(self, tasks):
    assert task_history_filters() == {"names": ["deploy"], "executors": ["app"],
                                      "statuses": ["completed", "failed", "cancelled", "interrupted"]}

  def test_the_filters_offer_the_given_names_and_executors_with_the_stored_ones_once_each(self, tasks):
    assert task_history_filters(["stop", "deploy"], {"platform": None, "app": None}) == {
        "names": ["deploy", "stop"], "executors": ["app", "platform"],
        "statuses": ["completed", "failed", "cancelled", "interrupted"]}
