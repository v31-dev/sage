import asyncio
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from services import notification
from services.applications.deploy_input import capture_deploy_config
from services.containers.placement import placement_dir, placement_scope, record_path, runtime_name
from services.containers.record import Applied, Authority, Operation, Settled, TargetRead, TargetRecord, encode_record
from services.containers.rendering import deployment_hash
from services.containers.targets import Containers
from services.db.models import Application, Container, ContainerEvent, Domain, Instance, Project, Worker
from services.history import record_container_event
from services.manager.builds import BuildsMixin
from services.manager.containers import ContainersMixin
from services.manager.lifecycle import LifecycleMixin
from services.manager.queue import SCOPES, TASK_NAMES, QueueMixin
from services.metrics import Metrics
from services.tailscale import Tailscale
from services.updates import UpdateSource
from services.worker_reports import ContainerReading, HostReading, Snapshot, WorkerReports
from services.workers.state import KeptFolder, Workers
from tests.services.containers.test_placement import runtime_labels
from utils.errors import Conflict
from utils.queue import Store, TaskQueue

WORKER_CLOCK = datetime(2026, 1, 1, 9)


class WorkerHosts:
  """The workers: commands run in a local shell and synced files land in each worker's own directory under the test's,
  as SSH and SFTP would put them on that worker; a worker in `unreachable` cannot be asked."""

  def __init__(self, root: Path):
    self.root = root
    self.unreachable = set()
    self.commands = []
    self.observed = {}

  def ssh(self, hostname):
    """What the workers' observation found of the worker's SSH server."""
    return self.observed.get(hostname, "unobserved")

  def local(self, hostname, text):
    """`text` with the worker's home replaced by that worker's own directory here."""
    return text.replace(config.WORKER_HOME_DIR, str(self.root / hostname))

  async def exec_command(self, hostname, command, timeout=300, listing=False):
    self.commands.append((hostname, command))
    if hostname in self.unreachable:
      raise Exception(f"Error connecting to {hostname}: no route")
    result = subprocess.run(["sh", "-c", self.local(hostname, command)], capture_output=True, text=True, check=True)
    return result.returncode, result.stdout.splitlines()

  async def sync_file(self, hostname, src, dst, keys=None, formatter=None, timeout=120, mode=0o644):
    if hostname in self.unreachable:
      raise Exception(f"Error connecting to {hostname}: no route")
    content = Path(src).read_text()
    for key, value in (keys or {}).items():
      content = content.replace("${" + key + "}", str(value))
    path = Path(self.local(hostname, dst))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)


class Manager(ContainersMixin, BuildsMixin, LifecycleMixin, QueueMixin):
  def __init__(self):
    self.pool = ThreadPoolExecutor(max_workers=2)
    self.queue_facts = self.containers_queue_facts()
    self.container_state = self.containers_state_fact()
    self._container_availability = {}
    self.reconciled = 0
    self.dns_reconciled = 0
    self.finished = []
    self.task_queue = TaskQueue(SCOPES, names=TASK_NAMES | {"record_read": Store.REQUIRED}, executors={"main": self.pool},
                                save=self.store, notify=self._queue_changed)

  def store(self, changes):
    self.finished += [(task.name, status) for task, status in changes if status not in ("queued", "running")]
    return self._save_tasks(changes)

  def request_worker_reconcile(self, hostname=None, scheduled=False):
    self.reconciled += 1

  def request_dns_reconcile(self, scheduled=False):
    self.dns_reconciled += 1

  def domain_payloads(self, domains):
    return [{"id": domain.id, "name": domain.name} for domain in domains]

  async def run(self):
    self.task_queue.dispatch_tick()
    while self.task_queue.snapshot()["running"]:
      await asyncio.sleep(0)
      self.task_queue.dispatch_tick()


@pytest.fixture
def hosts(register, tmp_path, monkeypatch):
  monkeypatch.setattr(config, "WORKER_HOME_DIR", "/opt/sage-under-test")
  return register(Tailscale, WorkerHosts(tmp_path))


@pytest.fixture
def manager(hosts, clock):
  manager = Manager()
  yield manager
  manager.pool.shutdown(wait=False, cancel_futures=True)


@pytest.fixture
def containers(application, worker):
  second = Worker.create(hostname="w2", subdomain="blue")
  return [Container.create(application=application, worker=host) for host in (worker, second)]


def authority(container):
  instance = Instance.get()
  return Authority(instance.id, instance.state_generation, container.id)


async def deployed(container, docker_start="boot-1", deployment="d1"):
  """The container's record of a deploy of its application's current inputs, as its Deploy writes it."""
  at = datetime(2026, 1, 1, 11, 59)
  config_hash = deployment_hash(capture_deploy_config(container.application_id))
  await Containers().write(container, TargetRecord(
      authority(container), Applied(deployment, config_hash, at, "nginx"), Settled(deployment, "running", "succeeded", at, docker_start=docker_start),
      Operation(deployment, "deploy", "settled", finished_at=at, outcome="succeeded", verified_on_worker_at=WORKER_CLOCK)))


def report(container, state="running", deployment="d1", hostname=None, at=None, health=None, failing_streak=None, docker_start=None):
  """A report from the container's worker, gathered after the deploy was verified, listing its runtime."""
  reading = ContainerReading(
      name=runtime_name(container.id), status=state, image="nginx",
      labels=runtime_labels(authority(container), deployment, "demo-web"), exit_code=0, oom_killed=False, started_at=1,
      finished_at=None, health=health, cpu_percent=None, mem_bytes=None, net_rx_bytes=None, net_tx_bytes=None,
      failing_streak=failing_streak)
  snapshot = Snapshot(at=at or WORKER_CLOCK + timedelta(seconds=10), host=HostReading(*([None] * 13)),
                      containers={reading.name: reading}, traefik_reachable=True, docker_start=docker_start)
  return WorkerReports().accept(hostname or container.worker_id, [snapshot])


def view(manager, container):
  return manager.container_states([container])[container.id].view


def pages(*containers):
  return [signal for container in containers for signal in (
      (UpdateSource.APPLICATION, "demo/web"), (UpdateSource.WORKER_CONTAINERS, container.worker_id), (UpdateSource.DOMAINS, None))]


class TestStates:
  def test_a_container_whose_record_was_never_read_is_checking(self, manager, containers):
    assert view(manager, containers[0]).headline == "checking"

  async def test_a_container_running_the_deployment_its_record_committed_is_active_and_current(self, manager, containers):
    await deployed(containers[0])
    report(containers[0])
    state = manager.container_states([containers[0]])[containers[0].id]
    assert (state.view.headline, state.view.config, state.available) == ("active", "current", True)

  async def test_an_edit_of_its_inputs_makes_it_dirty_and_leaves_it_active(self, manager, containers, application):
    await deployed(containers[0])
    report(containers[0])
    Application.update(env="GREETING=hi").where(Application.id == application.id).execute()
    assert (view(manager, containers[0]).headline, view(manager, containers[0]).config) == ("active", "dirty")

  async def test_a_record_from_before_a_restore_is_an_error_of_its_own(self, manager, containers):
    await deployed(containers[0])
    report(containers[0])
    Instance.update(state_generation="9999999999999999").execute()
    assert (view(manager, containers[0]).headline, view(manager, containers[0]).reason) == ("error", "restored")

  async def test_a_worker_whose_ssh_server_stopped_answering_makes_its_container_an_error(self, manager, hosts, containers):
    await deployed(containers[0])
    report(containers[0])
    hosts.observed["w1"] = "unreachable"
    assert (view(manager, containers[0]).headline, view(manager, containers[0]).reason) == ("error", "unreachable")
    hosts.observed["w1"] = "reachable"
    assert view(manager, containers[0]).headline == "active"

  async def test_a_report_from_another_worker_says_nothing_of_it(self, manager, containers):
    await deployed(containers[0])
    report(containers[0], hostname="w2", at=WORKER_CLOCK + timedelta(hours=1))
    report(containers[0], state="exited")
    assert view(manager, containers[0]).reason == "unexpected_exit"

  async def test_the_operation_running_on_it_is_its_progress_and_no_other_containers(self, manager, containers):
    release = asyncio.Event()

    async def holds(container_id, deploy):
      await release.wait()

    manager.deploy_container = holds
    manager.request_deploy(containers[0].id)
    manager.task_queue.dispatch_tick()
    states = manager.container_states(containers)
    assert (states[containers[0].id].view.headline, states[containers[0].id].live) == ("deploying", "deploy")
    assert states[containers[1].id].live is None
    release.set()
    await manager.run()
    assert manager.container_states(containers)[containers[0].id].live is None


class TestPublication:
  def test_a_report_change_shows_its_containers_again_and_no_others(self, manager, containers, signals):
    manager.container_state.check()
    signals.clear()
    manager.containers_reported("w1", {runtime_name(containers[0].id), runtime_name(containers[1].id), "traefik",
                                       "sage-ffffffffffffffff"})
    assert signals == pages(containers[0])

  async def test_a_request_queued_starting_and_ending_shows_its_container_again_each_time(self, manager, containers, signals):
    release = asyncio.Event()

    async def holds(container_id):
      await release.wait()

    manager.stop_container = holds
    manager.container_state.check()
    signals.clear()
    manager.request_stop(containers[0].id)
    assert signals == pages(containers[0])
    manager.task_queue.dispatch_tick()
    assert signals == pages(containers[0]) * 2
    release.set()
    await manager.run()
    # Its end checks the containers' state as well, which sees it under way still.
    assert signals == pages(containers[0]) * 4

  def test_a_request_a_stop_clears_shows_its_container_again(self, manager, containers, signals):
    manager.request_deploy(containers[0].id)
    signals.clear()
    manager.request_stop(containers[0].id)
    assert signals == pages(containers[0])

  async def test_the_minutely_look_shows_again_only_the_containers_whose_state_changed(self, manager, containers, signals,
                                                                                       clock):
    await deployed(containers[0])
    report(containers[0])
    await manager.observe_containers()
    signals.clear()
    await manager.observe_containers()
    assert signals == []
    clock.advance(timedelta(seconds=config.REPORT_STALE_SECONDS + 1))
    await manager.observe_containers()
    assert signals == pages(containers[0])
    assert view(manager, containers[0]).headline == "checking"

  def test_the_minutely_look_is_quiet_and_holds_no_scope(self, manager):
    manager.request_container_observation()
    [task] = manager.task_queue.snapshot()["queued"]
    assert (task["key"], task["scopes"], task["quiet"]) == (["observe_containers"], [], True)


def queued(manager):
  return [(tuple(task["key"]), task["quiet"], task["scopes"]) for task in manager.task_queue.snapshot()["queued"]]


def on_worker(hostname, path):
  return Path(Tailscale().local(hostname, path))


def place(container, record):
  """A record on the container's worker that Sage does not hold yet."""
  path = on_worker(container.worker_id, record_path(config.WORKER_HOME_DIR, container.id))
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(encode_record(record))


class TestHealthChanges:
  def reported(self, manager, container, at, **reading):
    """A report gathered `at` seconds after the deploy was verified, as the report route hands it on."""
    report(container, at=WORKER_CLOCK + timedelta(seconds=at), **reading)
    manager.containers_reported(container.worker_id, {runtime_name(container.id)})

  def health_events(self, container):
    return [event.reason for event in ContainerEvent.select().where(
        (ContainerEvent.container == container.id) & (ContainerEvent.action == "health")).order_by(ContainerEvent.id)]

  async def test_turning_unhealthy_and_healthy_again_is_recorded_with_a_notice_each(self, manager, containers, notices):
    await deployed(containers[0])
    self.reported(manager, containers[0], 10, health="healthy")
    self.reported(manager, containers[0], 20, health="unhealthy", failing_streak=3)
    self.reported(manager, containers[0], 30, health="healthy")
    assert self.health_events(containers[0]) == [{"health": "unhealthy", "failing_streak": 3}, {"health": "healthy"}]
    assert [(level, text) for level, text, _ in notices()] == [
        ("error", "Demo / Web on w1 is unhealthy: its health check failed 3 times in a row."),
        ("success", "Demo / Web on w1 is healthy again.")]

  async def test_a_new_deployments_failed_checks_are_told_within_the_previous_window(self, manager, containers, notices):
    container = containers[0]
    await deployed(container)
    self.reported(manager, container, 10, health="healthy")
    self.reported(manager, container, 20, health="unhealthy")
    await deployed(container, deployment="d2")
    self.reported(manager, container, 30, health="unhealthy", deployment="d2")
    self.reported(manager, container, 40, health="healthy", deployment="d2")
    self.reported(manager, container, 50, health="unhealthy", deployment="d2")
    assert [level for level, _, _ in notices()] == ["error", "error", "success", "error"]

  @pytest.mark.parametrize("streak, said", [(1, "failed once."), (None, "failed.")])
  async def test_the_notice_says_how_many_checks_failed_in_a_row(self, manager, containers, notices, streak, said):
    await deployed(containers[0])
    self.reported(manager, containers[0], 10)
    self.reported(manager, containers[0], 20, health="unhealthy", failing_streak=streak)
    [(_, text, _)] = notices()
    assert text.endswith(f"its health check {said}")

  async def test_each_change_is_told_once_while_its_event_can_not_be_recorded(self, manager, containers, db, monkeypatch, caplog):
    sent = []
    monkeypatch.setattr(notification, "submit_with_context", lambda executor, func, notice: sent.append(notice.content))
    await deployed(containers[0])
    self.reported(manager, containers[0], 10, health="healthy")
    db.execute_sql("PRAGMA query_only = 1")
    for streak in (3, 4, 5):
      self.reported(manager, containers[0], streak * 10, health="unhealthy", failing_streak=streak)
    self.reported(manager, containers[0], 60, health="healthy")
    db.execute_sql("PRAGMA query_only = 0")
    manager.check_container_state()
    assert sent == ["Demo / Web on w1 is unhealthy: its health check failed 3 times in a row.", "Demo / Web on w1 is healthy again."]
    assert self.health_events(containers[0]) == []
    assert sum("left out of the history" in message for message in caplog.messages) == 2
    self.reported(manager, containers[0], 70, health="unhealthy", failing_streak=1)
    assert self.health_events(containers[0]) == [{"health": "unhealthy", "failing_streak": 1}]

  async def test_a_container_already_unhealthy_when_first_seen_records_nothing(self, manager, containers, notices):
    await deployed(containers[0])
    self.reported(manager, containers[0], 10, health="unhealthy", failing_streak=2)
    self.reported(manager, containers[0], 20, health="unhealthy", failing_streak=5)
    assert (self.health_events(containers[0]), notices()) == ([], [])

  async def test_nothing_is_recorded_while_a_deploy_runs_on_it(self, manager, containers, notices):
    await deployed(containers[0])
    self.reported(manager, containers[0], 10, health="healthy")
    release = asyncio.Event()

    async def holds(container_id, deploy):
      await release.wait()

    manager.deploy_container = holds
    manager.request_deploy(containers[0].id)
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    self.reported(manager, containers[0], 20, health="unhealthy", failing_streak=2)
    release.set()
    await manager.run()
    assert (self.health_events(containers[0]), notices()) == ([], [])

  @pytest.mark.parametrize("after", [{"state": "exited"}, {"deployment": "d9", "health": "healthy"}],
                           ids=["it exited", "another deployment runs"])
  async def test_leaving_unhealthy_other_than_by_turning_active_records_no_recovery(
          self, manager, containers, notices, after):
    await deployed(containers[0])
    self.reported(manager, containers[0], 10, health="healthy")
    self.reported(manager, containers[0], 20, health="unhealthy", failing_streak=1)
    self.reported(manager, containers[0], 30, **after)
    self.reported(manager, containers[0], 40, health="healthy")
    assert self.health_events(containers[0]) == [{"health": "unhealthy", "failing_streak": 1}]
    assert [level for level, _, _ in notices()] == ["error"]

  async def test_retrying_a_failed_recovery_event_sends_one_success(self, manager, containers, notices, monkeypatch):
    await deployed(containers[0])
    self.reported(manager, containers[0], 10, health="healthy")
    self.reported(manager, containers[0], 20, health="unhealthy", failing_streak=3)

    def fail(*args, **kwargs):
      raise RuntimeError("event insert failed")

    with monkeypatch.context() as patch:
      patch.setattr("services.manager.containers.record_container_event", fail)
      self.reported(manager, containers[0], 30, health="healthy")
    manager.container_state.check()
    assert [level for level, _, _ in notices()] == ["error", "success"]

  async def test_a_record_that_fails_is_made_at_the_next_check_with_one_notice(
          self, manager, containers, notices, monkeypatch):
    import services.manager.containers as module
    real, failures = module.record_container_event, []

    def fails_once(*args, **kwargs):
      if not failures:
        failures.append(True)
        raise RuntimeError("database is locked")
      return real(*args, **kwargs)

    monkeypatch.setattr(module, "record_container_event", fails_once)
    await deployed(containers[0])
    self.reported(manager, containers[0], 10, health="healthy")
    self.reported(manager, containers[0], 20, health="unhealthy", failing_streak=2)
    assert self.health_events(containers[0]) == []
    manager.container_state.check()
    assert self.health_events(containers[0]) == [{"health": "unhealthy", "failing_streak": 2}]
    assert [level for level, _, _ in notices()] == ["error"]


class TestDiscoveryRequests:
  async def test_container_state_fact_check_alone_enqueues_nothing(self, manager, containers):
    Domain.create(name="shop", type="public", port=80, container=containers[0], service="shop")
    await deployed(containers[0])
    report(containers[0])
    manager.container_state.check()
    assert (manager.reconciled, manager.dns_reconciled) == (0, 0)

  async def test_a_change_of_whether_it_serves_republishes_discovery_its_becoming_known_included(self, manager, containers, clock):
    Domain.create(name="shop", type="public", port=80, container=containers[0], service="shop")
    await deployed(containers[0])
    report(containers[0])
    manager.check_container_state()
    first = manager.reconciled
    report(containers[0], state="exited", at=WORKER_CLOCK + timedelta(seconds=20))
    manager.check_container_state()
    clock.advance(timedelta(seconds=config.REPORT_STALE_SECONDS + 1))
    manager.check_container_state()
    assert manager.container_state.last[containers[0].id].available is None
    report(containers[0], at=WORKER_CLOCK + timedelta(seconds=config.REPORT_STALE_SECONDS + 5))
    manager.check_container_state()
    assert (manager.reconciled - first, manager.dns_reconciled) == (3, 0)

  async def test_a_container_created_and_serving_between_two_checks_republishes_discovery(
          self, manager, containers, application):
    manager.check_container_state()
    first = manager.reconciled
    added = Container.create(application=application, worker=Worker.create(hostname="w3", subdomain="green"))
    Domain.create(name="shop", type="public", port=80, container=added, service="shop")
    await deployed(added)
    report(added)
    manager.check_container_state()
    assert manager.container_state.last[added.id].available is True
    assert (manager.reconciled - first, manager.dns_reconciled) == (1, 0)

  async def test_a_deploy_that_ends_serving_republishes_discovery_without_waiting_for_a_check(self, manager, containers):
    Domain.create(name="shop", type="public", port=80, container=containers[0], service="shop")
    manager.check_container_state()
    first = manager.reconciled

    async def deploy_container(container_id, **_):
      await deployed(containers[0])
      report(containers[0])

    manager.deploy_container = deploy_container
    manager.request_deploy(containers[0].id)
    await manager.run()
    assert manager.container_state.last[containers[0].id].available is True
    assert (manager.reconciled - first, manager.dns_reconciled) == (1, 0)

  async def test_a_container_turning_unhealthy_and_back_republishes_discovery(
          self, manager, containers):
    Domain.create(name="shop", type="public", port=80, container=containers[0], service="shop")
    await deployed(containers[0])
    report(containers[0])
    manager.check_container_state()
    first = manager.reconciled
    report(containers[0], health="unhealthy", at=WORKER_CLOCK + timedelta(seconds=20))
    manager.check_container_state()
    state = manager.container_state.last[containers[0].id]
    assert (state.view.reason, state.available) == ("unhealthy", False)
    report(containers[0], health="healthy", at=WORKER_CLOCK + timedelta(seconds=30))
    manager.check_container_state()
    assert (manager.reconciled - first, manager.dns_reconciled) == (2, 0)

  async def test_a_container_without_a_services_domain_republishes_nothing(self, manager, containers):
    Domain.create(name="shop", type="public", port=80, container=containers[0])
    await deployed(containers[0])
    report(containers[0])
    manager.check_container_state()
    report(containers[0], state="exited", at=WORKER_CLOCK + timedelta(seconds=20))
    manager.check_container_state()
    assert (manager.reconciled, manager.dns_reconciled) == (0, 0)

  async def test_a_raising_wakeup_does_not_fail_deploy_and_retries_at_the_next_check(
          self, manager, containers, monkeypatch):
    Domain.create(name="shop", type="public", port=80, container=containers[0], service="shop")
    manager.check_container_state()
    reconcile, raised = manager.request_worker_reconcile, []

    def raising_once(*args, **kwargs):
      if not raised:
        raised.append(True)
        raise RuntimeError("database is locked")
      return reconcile(*args, **kwargs)

    async def deploy_container(container_id, **_):
      await deployed(containers[0])
      report(containers[0])

    monkeypatch.setattr(manager, "request_worker_reconcile", raising_once)
    manager.deploy_container = deploy_container
    first = manager.reconciled
    manager.request_deploy(containers[0].id)
    await manager.run()
    assert raised and manager.finished == [("deploy", "completed")] and manager.reconciled == first
    manager.check_container_state()
    manager.check_container_state()
    assert manager.reconciled == first + 1


class TestReads:
  async def test_the_minutely_look_asks_once_for_the_record_of_a_container_never_read(self, manager, containers):
    await manager.observe_containers()
    assert queued(manager) == [(("read_record", container.id), True, [f"worker:{container.worker_id}:workload:container:{container.id}"])
                               for container in containers]
    await manager.run()
    assert {Containers().target(container.id).kind for container in containers} == {"absent"}
    await manager.observe_containers()
    assert queued(manager) == []

  async def test_a_record_whose_read_failed_is_read_again_only_while_the_worker_reports(self, manager, hosts, containers):
    hosts.unreachable.add("w1")
    await Containers().read(containers[0])
    await manager.observe_containers()
    assert ("read_record", containers[0].id) not in [key for key, _, _ in queued(manager)]
    report(containers[0])
    await manager.observe_containers()
    assert ("read_record", containers[0].id) in [key for key, _, _ in queued(manager)]

  async def test_a_container_with_an_operation_running_is_not_read_beside_it(self, manager, containers):
    release = asyncio.Event()

    async def holds(container_id):
      await release.wait()

    manager.stop_container = holds
    manager.request_stop(containers[0].id)
    manager.task_queue.dispatch_tick()
    await manager.observe_containers()
    assert [key for key, _, _ in queued(manager)] == [("read_record", containers[1].id)]
    release.set()
    await manager.run()

  async def test_a_read_holds_what_the_worker_has(self, manager, containers):
    record = TargetRecord(authority(containers[0]), settled=Settled("s1", "stopped", "succeeded", datetime(2026, 1, 1)))
    place(containers[0], record)
    await manager.read_record(containers[0].id)
    assert Containers().target(containers[0].id) == TargetRead("present", record)

  @pytest.mark.parametrize("placed, line", [
      (None, "Record read: absent."),
      ("settled", "Record read: present."),
      ("executing", "Record read: present, its deploy executing."),
  ])
  async def test_a_read_says_what_it_read(self, manager, containers, caplog, placed, line):
    caplog.set_level("INFO")
    if placed == "settled":
      placed = TargetRecord(authority(containers[0]), settled=Settled("s1", "stopped", "succeeded", datetime(2026, 1, 1)))
    elif placed == "executing":
      placed = TargetRecord(authority(containers[0]), operation=Operation("d1", "deploy", "executing"))
    if placed is not None:
      place(containers[0], placed)
    await manager.read_record(containers[0].id)
    assert line in caplog.messages

  async def test_a_read_of_a_worker_that_cannot_be_reached_says_so(self, manager, hosts, containers, caplog):
    caplog.set_level("INFO")
    hosts.unreachable.add("w1")
    await manager.read_record(containers[0].id)
    assert "Record read: unreachable." in caplog.messages

  async def test_a_container_deleted_before_its_read_is_nothing_to_do(self, manager, hosts, containers):
    container_id = containers[0].id
    containers[0].delete_instance()
    await manager.read_record(container_id)
    assert hosts.commands == []


class TestListings:
  async def test_a_listing_asks_for_a_read_only_of_the_containers_whose_record_differs(self, manager, containers, hosts):
    await deployed(containers[0])
    await Containers().read(containers[1])
    place(containers[1], TargetRecord(authority(containers[1])))
    same = Container.create(application=Application.create(project=containers[0].application.project, name="api",
                                                           label="API", image="nginx"), worker=containers[0].worker)
    await deployed(same)
    never_read = Container.create(application=Application.create(project=containers[0].application.project, name="db",
                                                                 label="DB", image="postgres"), worker=containers[0].worker)
    place(containers[0], TargetRecord(authority(containers[0]), settled=Settled("s9", "stopped", "succeeded", datetime(2026, 1, 1))))
    await manager.list_records("w1")
    assert sorted(key for key, _, _ in queued(manager)) == sorted([("read_record", containers[0].id), ("read_record", never_read.id)])
    await manager.list_records("w2")
    assert ("read_record", containers[1].id) in [key for key, _, _ in queued(manager)]

  async def test_a_listing_that_cannot_reach_the_worker_asks_for_nothing(self, manager, containers, hosts):
    hosts.unreachable.add("w1")
    await manager.list_records("w1")
    assert queued(manager) == []

  def test_listings_are_quiet_and_only_for_the_workers_that_report(self, manager, containers):
    report(containers[1])
    manager.request_record_listings()
    assert [(task["key"], task["quiet"], task["scopes"]) for task in manager.task_queue.snapshot()["queued"]] == [
        (["list_records", "w2"], True, [])]


class TestDiskMeasurement:
  @pytest.fixture
  def disk(self, register):
    """The metrics' side: what was recorded, and the workers dropped."""
    held = SimpleNamespace(recorded=[], dropped=[], due=True)
    register(Metrics, SimpleNamespace(record_disk=lambda *args: held.recorded.append(args), drop_disk=held.dropped.append,
                                      disk_due=lambda hostname: held.due))
    return held

  @pytest.fixture
  def answer(self, register):
    """What a worker answers, an exception to raise it."""
    lines = []

    async def exec_command(hostname, command, timeout, listing):
      if isinstance(lines[0], Exception):
        raise lines[0]
      return 0, lines
    register(Tailscale, SimpleNamespace(exec_command=exec_command))
    return lines

  def test_it_is_asked_of_the_workers_that_report_once_due_and_dropped_for_the_others(self, manager, containers, disk):
    report(containers[1])
    manager.request_disk_measurements()
    assert [(task["key"], task["scopes"]) for task in manager.task_queue.snapshot()["queued"]] == [(["measure_disk", "w2"], [])]
    assert disk.dropped == ["w1"]

  def test_it_is_not_asked_before_it_is_due(self, manager, containers, disk):
    report(containers[1])
    disk.due = False
    manager.request_disk_measurements()
    assert manager.task_queue.snapshot()["queued"] == []

  async def test_the_sizes_are_held_by_runtime_name_in_mib(self, manager, containers, disk, answer):
    answer.extend([containers[0].id, f"1536\t{containers[0].id}"])
    await manager.measure_disk("w1")
    assert disk.recorded == [("w1", {runtime_name(containers[0].id): 1.5})]

  @pytest.mark.parametrize("found", ["du: cannot read directory 'x': Input/output error", OSError("gone")], ids=["partial", "lost"])
  async def test_a_failure_holds_no_size_and_fails_the_task(self, manager, containers, disk, answer, found):
    answer.extend([found] if isinstance(found, Exception) else [containers[0].id, found, f"1536\t{containers[0].id}"])
    with pytest.raises(Exception):
      await manager.measure_disk("w1")
    assert disk.recorded == [("w1", {})]


def requested(manager):
  return [(task["name"], task["params"], task["quiet"]) for task in manager.task_queue.snapshot()["queued"]]


def scopes(manager, name):
  return [task["scopes"] for task in manager.task_queue.snapshot()["queued"] if task["name"] == name]


class TestCorrections:
  async def test_an_interrupted_operation_is_asked_to_be_recovered_at_each_look_until_it_settles(self, manager, containers):
    container = containers[0]
    place(container, TargetRecord(authority(container), operation=Operation("d9", "deploy", "executing")))
    await Containers().read(container)
    report(container)
    await manager.observe_containers()
    assert ("recover", {"container_id": container.id, "incident": "d9"}, False) in requested(manager)
    assert scopes(manager, "recover") == [[placement_scope("w1", container.id)]]
    for task in list(manager.task_queue.snapshot()["queued"]):
      manager.task_queue.cancel_task(task["task_id"])
    await manager.observe_containers()
    assert ("recover", {"container_id": container.id, "incident": "d9"}, False) in requested(manager)

  async def test_a_contradicting_runtime_is_reset_visibly(self, manager, containers):
    container = containers[0]
    await Containers().write(container, TargetRecord(authority(container), settled=Settled("s1", "stopped", "succeeded",
                                                                                           datetime(2026, 1, 1))))
    report(container)
    await manager.observe_containers()
    assert ("reset", {"container_id": container.id, "cause": "unexpected_running"}, False) in requested(manager)
    assert scopes(manager, "reset") == [[placement_scope("w1", container.id)]]

  async def test_a_deployed_container_exited_on_a_new_boot_is_started_and_a_crash_is_not(self, manager, containers):
    rebooted, crashed = containers
    await deployed(rebooted, docker_start="boot-1")
    await deployed(crashed, docker_start="boot-1")
    report(rebooted, state="exited", docker_start="boot-2")
    report(crashed, state="exited", docker_start="boot-1")
    await manager.observe_containers()
    assert requested(manager) == [("reboot_start", {"container_id": rebooted.id}, False)]
    assert scopes(manager, "reboot_start") == [[placement_scope("w1", rebooted.id)]]

  @pytest.mark.parametrize("intent_value, expected_task", [("deploy", "reboot_start"), ("stop", "stop"), ("delete", "delete")])
  async def test_a_pending_stop_or_delete_takes_precedence_over_a_reboot_start_and_a_deploy_follows_it(
          self, manager, containers, intent_value, expected_task):
    container = containers[0]
    await deployed(container, docker_start="boot-1")
    await Containers().read(containers[1])
    intend(container, intent_value, asked_deploy(container) if intent_value == "deploy" else None)
    report(container, state="exited", docker_start="boot-2")
    await manager.observe_containers()
    assert [name for name, _, _ in requested(manager)] == [expected_task]

  async def test_a_queued_deploy_or_stop_suppresses_a_reboot_start(self, manager, containers):
    first, second = containers
    await deployed(first, docker_start="boot-1")
    await deployed(second, docker_start="boot-1")
    manager.request_deploy(first.id)
    manager.request_stop(second.id)
    report(first, state="exited", docker_start="boot-2")
    report(second, state="exited", docker_start="boot-2")
    await manager.observe_containers()
    assert sorted(name for name, _, _ in requested(manager)) == ["deploy", "stop"]


ORPHAN = "0f0f0f0f0f0f0f0f"


def reported_runtime(hostname, container_id, labels):
  reading = ContainerReading(
      name=runtime_name(container_id), status="running", image="nginx", labels=labels, exit_code=0, oom_killed=False,
      started_at=1, finished_at=None, health=None, cpu_percent=None, mem_bytes=None, net_rx_bytes=None, net_tx_bytes=None)
  WorkerReports().accept(hostname, [Snapshot(at=WORKER_CLOCK + timedelta(seconds=10), host=HostReading(*([None] * 13)),
                                             containers={reading.name: reading}, traefik_reachable=True)])


def cleanups(manager):
  return [(task["params"], task["labels"], task["quiet"]) for task in manager.task_queue.snapshot()["queued"]
          if task["name"] == "cleanup_orphan"]


def intend(container, intent, params=None):
  Container.update(intent=intent, intent_params=params).where(Container.id == container.id).execute()


def asked_deploy(container):
  """The params a Deploy of the application's inputs now leaves with the container's intent."""
  return {"task": "q1", "inputs": capture_deploy_config(container.application_id).content_hash}


def lifecycle_requests(manager):
  return [(task["name"], task["key"][1]) for task in manager.task_queue.snapshot()["queued"]
          if task["key"][0] in ("lifecycle", "maintenance", "stop", "delete")]


class TestResume:
  async def test_a_request_cut_off_is_asked_again_as_the_users_once_its_worker_reports(self, manager, containers):
    for container in containers:
      await deployed(container)
      intend(container, "stop")
    report(containers[0])
    await manager.observe_containers()
    assert queued(manager) == [(("stop", containers[0].id), False, [placement_scope("w1", containers[0].id)])]
    assert lifecycle_requests(manager) == [("stop", containers[0].id)]
    await manager.observe_containers()
    assert lifecycle_requests(manager) == [("stop", containers[0].id)]

  async def test_a_resume_the_queue_refuses_is_left_and_the_look_goes_on(self, manager, containers, monkeypatch):
    request_stop = manager.request_stop

    def refused_for_the_first(container_id, resume=False):
      if container_id == containers[0].id:
        raise Conflict("This container can't take this request: it is being deleted.")
      return request_stop(container_id, resume=resume)

    for container in containers:
      await deployed(container)
      intend(container, "stop")
      report(container)
    monkeypatch.setattr(manager, "request_stop", refused_for_the_first)
    await manager.observe_containers()
    assert lifecycle_requests(manager) == [("stop", containers[1].id)]
    assert Container.get_by_id(containers[0].id).intent == "stop"

  @pytest.mark.parametrize("operation", ["stop", "delete"])
  async def test_a_stop_or_delete_not_done_yet_is_asked_again_before_any_correction_and_shown(
          self, manager, containers, operation):
    container = containers[0]
    place(container, TargetRecord(authority(container), operation=Operation("d9", "deploy", "executing")))
    await Containers().read(container)
    report(container)
    intend(container, operation)
    assert view(manager, Container.get_by_id(container.id)).headline == {"stop": "stopping", "delete": "deleting"}[operation]
    await manager.observe_containers()
    assert lifecycle_requests(manager) == [(operation, container.id)]
    assert ("recover", container.id) not in [key for key, _, _ in queued(manager)]

  async def test_a_stop_not_done_yet_waits_for_its_worker_to_report(self, manager, containers):
    await deployed(containers[0])
    intend(containers[0], "stop")
    await manager.observe_containers()
    assert lifecycle_requests(manager) == []

  async def test_it_waits_for_the_recovery_of_an_operation_the_restart_cut_off(self, manager, containers):
    container = containers[0]
    place(container, TargetRecord(authority(container), operation=Operation("d9", "deploy", "executing")))
    await Containers().read(container)
    report(container)
    intend(container, "deploy", asked_deploy(container))
    await manager.observe_containers()
    assert ("recover", container.id) in [key for key, _, _ in queued(manager)] and lifecycle_requests(manager) == []

  async def test_a_request_asked_since_is_left_to_do_it(self, manager, containers):
    container = containers[0]
    await deployed(container)
    report(container)
    intend(container, "deploy", asked_deploy(container))
    manager.request_stop(container.id)
    await manager.observe_containers()
    with pytest.raises(Conflict, match="^This container can't take this request: it is being stopped.$"):
      manager.request_deploy(container.id, resume=True)
    assert lifecycle_requests(manager) == [("stop", container.id)]

  def test_a_delete_asked_again_cancels_nothing(self, manager, containers):
    container = containers[0]
    manager.request_stop(container.id)
    manager.request_delete(container.id, resume=True)
    assert lifecycle_requests(manager) == [("stop", container.id), ("delete", container.id)]

  async def test_a_deploy_that_can_no_longer_be_deployed_is_not_asked_and_its_intent_goes(self, manager, containers, notices):
    container = containers[0]
    await deployed(container)
    report(container)
    Application.update(image="").execute()
    intend(container, "deploy", asked_deploy(container))
    await manager.observe_containers()
    assert lifecycle_requests(manager) == [] and Container.get_by_id(container.id).intent is None
    [(kind, content, _)] = notices()
    assert (kind, content.startswith("Demo / Web on w1: the deploy interrupted when Sage restarted was not resumed")) == ("error", True)


class TestOrphans:
  @pytest.mark.parametrize("labelled, found", [("ours", True), ("another Sage's", False), ("unlabelled", False)])
  async def test_a_reported_runtime_no_container_owns_is_an_orphan_when_it_is_labelled_as_this_sages(
          self, manager, containers, labelled, found):
    labels = {"ours": runtime_labels(Authority(Instance.get().id, Instance.get().state_generation, ORPHAN), "d1", "demo-web"),
              "another Sage's": runtime_labels(Authority("ffffffffffffffff", "1111111111111111", ORPHAN), "d1", "demo-web"),
              "unlabelled": {}}[labelled]
    reported_runtime("w1", ORPHAN, labels)
    await manager.observe_containers()
    assert cleanups(manager) == ([({"hostname": "w1", "container_id": ORPHAN},
                                   {"Worker": "w1", "Container": ORPHAN, "Application": "demo-web"}, False)] if found else [])
    assert scopes(manager, "cleanup_orphan") == ([[placement_scope("w1", ORPHAN)]] if found else [])

  async def test_a_reported_runtime_of_a_container_is_not_an_orphan(self, manager, containers):
    report(containers[0])
    await manager.observe_containers()
    assert cleanups(manager) == []

  async def test_a_reported_runtime_of_another_workers_container_is_not_an_orphan(self, manager, containers):
    reported_runtime("w1", containers[1].id, runtime_labels(authority(containers[1]), "d1", "demo-web"))
    await manager.observe_containers()
    assert cleanups(manager) == []

  async def test_a_listing_asks_to_remove_this_sages_orphans_but_those_from_before_a_platform_restore(self, manager, containers, caplog):
    caplog.set_level("INFO")
    for orphan, authority_ in (("0f0f0f0f0f0f0f0f", Authority(Instance.get().id, Instance.get().state_generation, "0f0f0f0f0f0f0f0f")),
                               ("0b0b0b0b0b0b0b0b", Authority(Instance.get().id, "1111111111111111", "0b0b0b0b0b0b0b0b")),
                               ("0e0e0e0e0e0e0e0e", Authority("ffffffffffffffff", "1111111111111111", "0e0e0e0e0e0e0e0e"))):
      place(SimpleNamespace(id=orphan, worker_id="w1"), TargetRecord(authority_))
    on_worker("w1", placement_dir(config.WORKER_HOME_DIR, "0d0d0d0d0d0d0d0d")).mkdir(parents=True)
    on_worker("w1", placement_dir(config.WORKER_HOME_DIR, containers[0].id)).mkdir(parents=True)
    on_worker("w2", placement_dir(config.WORKER_HOME_DIR, "0c0c0c0c0c0c0c0c")).mkdir(parents=True)
    on_worker("w1", placement_dir(config.WORKER_HOME_DIR, containers[1].id)).mkdir(parents=True)
    await manager.list_records("w1")
    assert sorted(params["container_id"] for params, _, _ in cleanups(manager)) == sorted(
        ["0d0d0d0d0d0d0d0d", "0f0f0f0f0f0f0f0f"])
    assert "6 placements on w1: 1 to read again, 3 orphans, 1 of them kept." in caplog.messages


class TestKeptFolderDeletion:
  async def test_the_applications_page_is_told_as_a_volume_is_found_its_deletion_queued_and_ended(
          self, manager, containers, hosts, signals):
    application, page = containers[0].application_id, (UpdateSource.APPLICATION, "demo/web")
    hosts.observed["w1"] = "reachable"
    Workers().record_setup("w1", "succeeded")
    signals.clear()
    Workers().record_kept_folders("w1", (KeptFolder(containers[0].id, "0123456789abcdef", "/data", "demo-web"),), None)
    assert signals.count(page) == 1
    [task] = manager.request_kept_volume_deletion(application, "0123456789abcdef", [containers[0].id])
    assert signals.count(page) == 2 and manager.kept_volumes(application)[0]["deleting"] is True
    manager.cancel_task(task)
    assert signals.count(page) == 3 and manager.kept_volumes(application)[0]["deleting"] is False

  async def test_the_workers_page_is_told_as_a_deletion_is_queued_and_ended(self, manager, containers, hosts, signals):
    hosts.observed["w1"] = "reachable"
    Workers().record_setup("w1", "succeeded")
    Workers().record_kept_folders("w1", (KeptFolder(ORPHAN, None, "/data", "demo-web"),), None)
    signals.clear()
    task = manager.request_kept_folder_deletion("w1", ORPHAN)
    assert signals.count((UpdateSource.WORKER_ENTRY, "w1")) == 1 and manager.kept_folders("w1")[0]["deleting"] is True
    manager.cancel_task(task)
    assert signals.count((UpdateSource.WORKER_ENTRY, "w1")) == 2 and manager.kept_folders("w1")[0]["deleting"] is False


class TestQueuedRequests:
  @pytest.mark.parametrize("operation", ["deploy", "stop", "delete"])
  def test_a_request_waiting_its_turn_is_in_the_payload(self, manager, containers, operation):
    task_id = getattr(manager, f"request_{operation}")(containers[0].id)
    [payload, other] = manager.container_payloads(containers)
    assert (payload["queued"], payload["live"], other["queued"]) == ([{"operation": operation, "task_id": task_id, "after": None}], None, [])

  def test_a_deploy_waiting_its_turn_leaves_the_view_as_it_is(self, manager, containers):
    before = view(manager, containers[0])
    manager.request_deploy(containers[0].id)
    assert view(manager, Container.get_by_id(containers[0].id)) == before

  def test_the_requests_that_show_progress_are_in_their_turn(self, manager, containers):
    async def automatic(container_id):
      pass

    container = containers[0]
    manager.request_deploy(container.id)
    manager.add_task(task=automatic, key=("backup_automatic", container.id), scopes={f"worker:w1:workload:container:{container.id}"},
                     executor="main", params={"container_id": container.id})
    manager.add_task(task=automatic, key=("record_read", container.id), scopes=set(), executor="main",
                     params={"container_id": container.id})
    queued = manager.container_states([container])[container.id].queued
    assert [request.operation for request in queued] == ["deploy", "backup_automatic"]

  def test_a_request_counts_for_the_container_its_key_names_whatever_its_params_say(self, manager, containers):
    async def automatic(container_id):
      pass

    first, second = containers
    manager.add_task(task=automatic, key=("backup_automatic", first.id), scopes={f"worker:w1:workload:container:{first.id}"},
                     executor="main", params={"container_id": second.id})
    states = manager.container_states(containers)
    assert ([request.operation for request in states[first.id].queued], states[second.id].queued) == (["backup_automatic"], ())

  async def test_a_request_that_starts_leaves_the_queued_ones_and_is_the_live_operation(self, manager, containers):
    release = asyncio.Event()

    async def holds(container_id):
      await release.wait()

    manager.stop_container = holds
    manager.request_stop(containers[0].id)
    manager.task_queue.dispatch_tick()
    state = manager.container_states([containers[0]])[containers[0].id]
    assert (state.live, state.queued) == ("stop", ())
    release.set()
    await manager.run()


class TestPayloads:
  async def test_an_applications_page_has_its_containers_by_worker_with_their_domains_and_states(
          self, manager, containers, application):
    first, second = containers
    await deployed(first)
    report(first)
    Domain.create(name="shop", type="public", port=80, container=second)
    Domain.create(name="api", type="internal", port=80, container=second, namespace_worker="w2")
    Domain.create(name="www", type="public", port=80, container=first)
    for transition in ("admitted", "succeeded"):
      record_container_event(first, "deploy", transition, Operation("d1", "deploy", "executing"))

    page = manager.application_page("demo", "web")
    assert [container["id"] for container in page["containers"]] == [first.id, second.id]
    assert [[domain["name"] for domain in container["domains"]] for container in page["containers"]] == [["www"], ["api", "shop"]]
    assert all("events" not in container for container in page["containers"])
    assert [container["view"]["headline"] for container in page["containers"]] == ["active", "checking"]
    assert page["active_count"] == 1

  def test_an_application_that_is_not_there_is_a_lookup_error(self, manager, containers):
    with pytest.raises(LookupError):
      manager.application_page("demo", "nothing")
    with pytest.raises(LookupError):
      manager.application_page("nothing", "web")

  async def test_the_operation_running_on_a_container_is_in_its_payload(self, manager, containers):
    release = asyncio.Event()

    async def holds(container_id):
      await release.wait()

    manager.stop_container = holds
    manager.request_stop(containers[0].id)
    manager.task_queue.dispatch_tick()
    [payload] = manager.container_payloads([containers[0]])
    assert (payload["live"], payload["view"]["headline"]) == ("stop", "stopping")
    release.set()
    await manager.run()

  @pytest.mark.parametrize("request_name, force, headline", [
      ("request_stop", None, "stopping"), ("request_delete", False, "deleting"), ("request_delete", True, "deleting")])
  async def test_a_stop_or_delete_still_queued_is_shown(
          self, manager, containers, request_name, force, headline):
    await deployed(containers[0])
    report(containers[0])
    getattr(manager, request_name)(containers[0].id, **({} if force is None else {"force": force}))
    assert view(manager, Container.get_by_id(containers[0].id)).headline == headline

  async def test_a_delete_queued_behind_a_stop_not_done_yet_is_shown(self, manager, containers):
    await deployed(containers[0])
    report(containers[0])
    intend(containers[0], "stop")
    manager.request_delete(containers[0].id)
    assert view(manager, Container.get_by_id(containers[0].id)).headline == "deleting"

  def test_an_applications_graphs_are_each_containers_series_by_worker_asked_by_its_runtime_name(
          self, manager, containers, register):
    asked = []
    register(Metrics, SimpleNamespace(query_container_period=lambda hostname, name, period: asked.append((hostname, name, period))
                                      or [{"name": name}]))
    register(WorkerReports, SimpleNamespace(
        memory_limit=lambda hostname, name: 512 if (hostname, name) == ("w1", runtime_name(containers[0].id)) else None))
    graphs = manager.application_graphs("demo", "web", "24h")
    assert [item["mem_limit_bytes"] for item in graphs] == [512, None]
    assert [(item["container"], item["hostname"]) for item in graphs] == [(containers[0].id, "w1"), (containers[1].id, "w2")]
    assert asked == [("w1", runtime_name(containers[0].id), "24h"), ("w2", runtime_name(containers[1].id), "24h")]
    with pytest.raises(LookupError):
      manager.application_graphs("demo", "nothing", "1h")

  async def test_a_projects_page_has_its_applications_by_name_with_how_many_of_their_containers_are_active(
          self, manager, containers, application):
    Application.create(project=application.project, name="api", label="Api")
    Application.create(project=Project.create(name="other", label="Other"), name="admin", label="Admin")
    await deployed(containers[0])
    report(containers[0])
    page = manager.project_page("demo")
    assert page["name"] == "demo"
    assert [(item["name"], item["active_count"]) for item in page["applications"]] == [("api", 0), ("web", 1)]
    with pytest.raises(LookupError):
      manager.project_page("nothing")

  async def test_the_projects_pages_are_every_project_by_name_each_with_only_its_own_applications(
          self, manager, containers, application, worker):
    panel = Application.create(project=Project.create(name="admin", label="Admin"), name="panel", label="Panel")
    Container.create(application=panel, worker=worker)
    Project.create(name="zeta", label="Zeta")
    await deployed(containers[0])
    report(containers[0])
    assert [(page["name"], [(item["name"], item["active_count"]) for item in page["applications"]])
            for page in manager.project_pages()] == [("admin", [("panel", 0)]), ("demo", [("web", 1)]), ("zeta", [])]
