import asyncio
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

import config
from services import notification
from services.certs import Certs
from services.cloudflare import Cloudflare, CloudflareError
from services.containers.placement import runtime_name
from services.db.models import Application, Container, Domain, Project, Worker, WorkerEvent
from services.history import record_worker_event
from services.manager.queue import SCOPES, TASK_NAMES, QueueMixin
from services.manager.workers import WorkersMixin
from services.metrics import Metrics
from services.notification import Notifications
from services.tailscale import Mismatch, Tailscale
from services.updates import UpdateSource
from services.worker_reports import ContainerReading, HostReading, Snapshot, WorkerReports
from services.workers.decisions import WorkerView
from services.workers.state import ConfigCopy, Workers
from tests.services.test_cloudflare import ACCOUNT, TUNNELS, Api, fail, ok
from utils.common import utcnow
from utils.executor import active_executor
from utils.queue import TaskQueue


class Tailnet:
  """The workers' observation: `answers` is what each worker's SSH server will be found to be at the next observation,
  `addresses` each worker's address, `mismatches` why its machine isn't there, `not_owned` those whose machine's stamp isn't theirs; the paths asked for are kept. With `failure`, the observation finds the answers
  and then raises it; `during` runs while it looks."""

  def __init__(self):
    self.answers, self.addresses, self.found, self.pinged, self.failure, self.during = {}, {}, {}, [], None, None
    self.mismatches, self.not_owned = {}, set()

  async def observe_workers(self, hostnames):
    self.found = {hostname: self.answers.get(hostname, "unobserved") for hostname in hostnames}
    if self.during is not None:
      self.during()
    if self.failure is not None:
      raise self.failure

  async def retain(self, hostnames):
    for held in (self.found, self.addresses):
      for hostname in held.keys() - set(hostnames):
        del held[hostname]

  def ssh(self, hostname):
    return self.found.get(hostname, "unobserved")

  def address(self, hostname):
    return self.addresses.get(hostname)

  def mismatch(self, hostname):
    return self.mismatches.get(hostname)

  def owned(self, hostname):
    return hostname not in self.not_owned

  def ip(self):
    return "100.64.0.1"

  def path(self, address):
    return None

  async def refresh_paths(self, addresses):
    self.pinged.append(sorted(addresses))


class Manager(WorkersMixin, QueueMixin):
  def __init__(self):
    self.pool = ThreadPoolExecutor(max_workers=2)
    self.queue_facts = self.workers_queue_facts()
    self.worker_state = self.workers_state_fact()
    self.tunnel_state = self.tunnels_fact()
    self.setup_failures, self.stack_repairs, self.removal_failures, self.cert_failures = {}, {}, {}, {}
    self._worker_readiness = {}
    self._worker_workable = set()
    self._worker_tunnels_down = set()
    self._reported_tunnels_down = set()
    self.woke = 0
    self.task_queue = TaskQueue(SCOPES, names=TASK_NAMES, executors={"main": self.pool}, notify=self._queue_changed)

  def wake_routing(self):
    self.woke += 1

  def check_discovery_holds(self):
    pass

  def container_payloads(self, containers):
    return [{"id": container.id} for container in containers]

  def kept_folders(self, hostname):
    return None

  def worker_registry(self, worker):
    return None if not worker.builds else {"host": f"registry.{worker.subdomain}.int.example.test", "cleaning": False,
                                           "active_builds": [], "images": []}


@pytest.fixture
def certificates(register):
  """What the certificates give each worker's state, which a test can change."""
  shown = {}
  register(Certs, SimpleNamespace(worker_state=lambda hostname, subdomain, applied, template: dict(shown.get(hostname, {}))))
  return shown


@pytest.fixture
def tailnet(register, clock, certificates):
  return register(Tailscale, Tailnet())


@pytest.fixture
def manager(tailnet):
  manager = Manager()
  yield manager
  manager.pool.shutdown(wait=False, cancel_futures=True)


@pytest.fixture
def workers(db):
  return [Worker.create(hostname=hostname, subdomain=subdomain) for hostname, subdomain in (("w1", "red"), ("w2", "blue"))]


def ready(hostname):
  """A worker set up and reporting a working stack."""
  Workers().record_setup(hostname, "succeeded")
  readings = {name: ContainerReading(name=name, status="running", image="", labels={}, exit_code=0, oom_killed=False, started_at=1,
                                     finished_at=None, health=None, cpu_percent=None, mem_bytes=None, net_rx_bytes=None,
                                     net_tx_bytes=None) for name in config.WORKER_STACK_SERVICES}
  WorkerReports().accept(hostname, [Snapshot(at=datetime(2026, 1, 1, 9), host=HostReading(*([None] * 13)), containers=readings,
                                             traefik_reachable=True)])


def pages(*hostnames):
  return [(UpdateSource.WORKER_LIST, None), *((UpdateSource.WORKER_ENTRY, hostname) for hostname in hostnames)]


def events():
  return [(event.subject_id, event.action, event.transition, event.reason) for event in WorkerEvent.select().order_by(WorkerEvent.id)]


class TestObservation:
  async def test_the_workers_found_are_shown_with_what_was_found(self, manager, tailnet, workers):
    tailnet.answers = {"w1": "reachable", "w2": "unreachable"}
    ready("w1")
    await manager.observe_workers()
    states = manager.worker_states()
    assert (states["w1"].view.status, states["w2"].view.status) == ("online", "offline")

  async def test_a_worker_whose_ssh_server_stopped_answering_is_set_up_again_when_it_returns(self, manager, tailnet, workers):
    ready("w1")
    tailnet.answers = {"w1": "unreachable"}
    await manager.observe_workers()
    assert Workers().setup("w1") is None
    tailnet.answers = {"w1": "reachable"}
    await manager.observe_workers()
    assert (manager.worker_states()["w1"].view.status, manager.worker_states()["w1"].view.reason) == ("checking", "unobserved")

  async def test_what_writes_crossing_a_removal_put_back_goes_at_the_next_look(self, manager, tailnet, workers):
    for hostname in ("w1", "w9"):
      ready(hostname)
      Workers().record_networks(hostname, {"c1": ("10.0.0.0/24",)})
      Metrics().ingest(hostname, [Snapshot(at=datetime(2026, 1, 1, 9), host=HostReading(*([None] * 13)), containers={},
                                           traefik_reachable=True)])
      tailnet.addresses[hostname] = "100.64.0.2"
      manager.setup_failures[hostname] = manager.removal_failures[hostname] = manager.stack_repairs[hostname] = 0.0

    def held(hostname):
      return (Workers().setup(hostname) is not None, Workers().networks(hostname) is not None,
              WorkerReports().latest(hostname) is not None, hostname in Metrics()._workers, tailnet.address(hostname) is not None,
              *(hostname in failures for failures in (manager.setup_failures, manager.removal_failures, manager.stack_repairs)))

    tailnet.answers = {"w1": "reachable"}
    await manager.observe_workers()
    assert held("w1") == (True,) * 8
    assert held("w9") == (False,) * 8

  async def test_a_worker_added_during_the_look_keeps_what_is_held_of_it(self, manager, tailnet, workers):
    def add():
      Worker.create(hostname="w3", subdomain="green")
      ready("w3")
      manager.setup_failures["w3"] = 0.0

    tailnet.during = add
    await manager.observe_workers()
    assert (Workers().setup("w3"), WorkerReports().latest("w3") is not None, "w3" in manager.setup_failures) == ("succeeded", True, True)

  async def test_paths_are_asked_only_of_reachable_workers_with_an_address(self, manager, tailnet, workers):
    tailnet.answers = {"w1": "reachable", "w2": "unreachable"}
    tailnet.addresses = {"w1": "100.64.0.2", "w2": "100.64.0.3"}
    await manager.observe_workers()
    await manager.refresh_worker_paths()
    assert tailnet.pinged == [["100.64.0.2"]]

  @pytest.mark.parametrize("request_name, key", [("request_worker_observation", ["observe_workers"]),
                                                 ("request_worker_paths", ["refresh_worker_paths"]),
                                                 ("request_tunnel_listing", ["list_tunnels"])])
  def test_observation_tasks_are_quiet_and_hold_no_scope(self, manager, request_name, key):
    getattr(manager, request_name)()
    [task] = manager.task_queue.snapshot()["queued"]
    assert (task["key"], task["scopes"], task["quiet"]) == (key, [], True)

  def test_the_tunnel_listing_runs_on_main(self, manager):
    manager.request_tunnel_listing()
    [task] = manager.task_queue.snapshot()["queued"]
    assert task["executor"] == "main"


class TestTunnelListing:
  @pytest.fixture
  def account(self, register, clock, manager, workers):
    """The account's tunnels as Cloudflare lists them, with what the pages were told so far already sent."""
    api = Api()
    cloudflare = register(Cloudflare, Cloudflare())
    cloudflare.http.close()
    cloudflare.http = httpx.Client(base_url="https://cloudflare.test", transport=httpx.MockTransport(api.handle))
    cloudflare._zone_id, cloudflare._account_id = "zone1", ACCOUNT
    token = active_executor.set(manager.pool)
    manager.tunnel_state.check()
    manager.worker_state.check()
    yield api
    active_executor.reset(token)
    cloudflare.http.close()

  async def test_a_listing_tells_the_info_topic_and_the_workers_whose_tunnel_changed_once(self, manager, account, signals):
    signals.clear()
    account.on("GET", TUNNELS, ok([{"id": "t1", "name": "sage-example.test-w1", "status": "healthy"}]))
    await manager.list_tunnels()
    assert sorted(signals) == sorted([(UpdateSource.TUNNELS, None), *pages("w1")])
    signals.clear()
    await manager.list_tunnels()
    assert signals == []

  async def test_a_ready_workers_tunnel_is_down_until_a_listing_confirms_contact(self, manager, account, tailnet, notices):
    ready("w1")
    tailnet.found["w1"] = "reachable"
    tunnel = {"id": "t1", "name": "sage-example.test-w1"}
    account.on("GET", TUNNELS, ok([{**tunnel, "status": "down"}]))
    await manager.list_tunnels()
    account.on("GET", TUNNELS, ok([]))
    await manager.list_tunnels()
    account.on("GET", TUNNELS, fail(403, "Authentication error"))
    with pytest.raises(CloudflareError):
      await manager.list_tunnels()
    assert [text for _, text, _ in notices()] == ["Worker w1's Cloudflare tunnel is down."]
    account.on("GET", TUNNELS, ok([{**tunnel, "status": "healthy"}]))
    Cloudflare().tunnels()  # DNS reconciliation sees the recovery before the next listing.
    await manager.list_tunnels()
    await manager.list_tunnels()
    account.on("GET", TUNNELS, ok([{**tunnel, "status": "down"}]))
    await manager.list_tunnels()
    assert [level for level, _, _ in notices()] == ["error", "success", "error"]

  async def test_a_failed_listing_fails_and_tells_the_pages_once_what_was_known_has_grown_old(
          self, manager, account, signals, clock):
    account.on("GET", TUNNELS, ok([{"id": "t1", "name": "sage-example.test-w1", "status": "healthy"}]))
    await manager.list_tunnels()
    account.on("GET", TUNNELS, fail(403, "Authentication error"))
    clock.advance(timedelta(seconds=config.TUNNEL_LISTING_STALE_SECONDS))
    signals.clear()
    with pytest.raises(CloudflareError):
      await manager.list_tunnels()
    assert signals == []
    clock.advance(timedelta(seconds=1))
    with pytest.raises(CloudflareError):
      await manager.list_tunnels()
    assert sorted(signals) == sorted([(UpdateSource.TUNNELS, None), *pages("w1")])


class TestPublication:
  async def test_only_the_workers_whose_state_changed_are_shown_again(self, manager, tailnet, workers, signals):
    tailnet.answers = {"w1": "reachable", "w2": "reachable"}
    ready("w1")
    ready("w2")
    await manager.observe_workers()
    signals.clear()
    await manager.observe_workers()
    assert signals == []
    tailnet.answers["w2"] = "unreachable"
    await manager.observe_workers()
    assert signals == pages("w2")

  async def test_an_observation_that_fails_still_shows_the_workers_whose_state_changed_and_fails(
          self, manager, tailnet, workers, signals):
    tailnet.answers = {"w1": "reachable", "w2": "reachable"}
    await manager.observe_workers()
    signals.clear()
    tailnet.answers, tailnet.failure = {"w1": "unknown", "w2": "unknown"}, Exception("Tailscale status timed out")
    with pytest.raises(Exception, match="timed out"):
      await manager.observe_workers()
    assert sorted(signals) == sorted(pages("w1", "w2"))

  async def test_a_worker_whose_readiness_changed_shows_the_domains_routed_to_it_again(
          self, manager, tailnet, workers, application, signals):
    on_w2 = Container.create(application=application, worker="w2")
    Domain.create(name="shop", type="public", port=80, container=on_w2)
    Domain.create(name="api", type="internal", port=80, container=on_w2, namespace_worker="w2")
    Domain.create(name="other", type="internal", port=80, container=Container.create(application=application, worker="w1"),
                  namespace_worker="w1")
    tailnet.answers = {"w1": "reachable", "w2": "reachable"}
    ready("w1")
    ready("w2")
    await manager.observe_workers()
    signals.clear()
    tailnet.answers["w2"] = "unreachable"
    await manager.observe_workers()
    assert signals[:2] == pages("w2")
    assert sorted(signals[2:]) == sorted([(UpdateSource.DOMAINS, None), (UpdateSource.APPLICATION, "demo/web"),
                                          (UpdateSource.WORKER_CONTAINERS, "w2")] * 2)

  async def test_a_change_of_its_certificates_shows_its_worker_again(self, manager, tailnet, workers, signals, certificates):
    await manager.observe_workers()
    signals.clear()
    certificates["w1"] = {"worker": {"covered": True, "synced": True}}
    manager.worker_state.check()
    assert signals == pages("w1")

  async def test_a_report_shows_its_worker_again_when_its_state_changed(self, manager, tailnet, workers, signals):
    tailnet.answers = {"w1": "reachable"}
    Workers().record_setup("w1", "succeeded")
    await manager.observe_workers()
    signals.clear()
    ready("w1")
    manager.worker_reported("w1")
    assert signals == pages("w1")

  def test_a_worker_task_counts_for_the_worker_its_key_names_whatever_its_params_say(self, manager, tailnet, workers):
    async def reboot_worker(hostname):
      pass

    manager.add_task(task=reboot_worker, key=("reboot_worker", "w1"), scopes={"worker:w1"}, executor="main", params={"hostname": "w2"})
    states = manager.worker_states()
    assert (states["w1"].view.status, states["w2"].tasks) == ("rebooting", frozenset())

  async def test_a_worker_task_queued_and_ended_shows_its_worker(self, manager, tailnet, workers, signals):
    release = asyncio.Event()

    async def reboot_worker(hostname):
      await release.wait()

    manager.add_task(task=reboot_worker, key=("reboot_worker", "w1"), scopes={"worker:w1"}, executor="main", params={"hostname": "w1"})
    assert signals == pages("w1")
    assert manager.worker_states()["w1"].view.status == "rebooting"
    manager.task_queue.dispatch_tick()
    release.set()
    while manager.task_queue.snapshot()["running"]:
      await asyncio.sleep(0)
    assert signals == pages("w1") * 2


class TestDiscoveryRequests:
  async def test_worker_state_fact_check_alone_enqueues_nothing(self, manager, tailnet, workers):
    tailnet.answers, tailnet.addresses = {"w1": "reachable"}, {"w1": "100.64.0.2"}
    ready("w1")
    manager.worker_state.check()
    assert manager.woke == 0

  async def test_a_worker_becoming_reachable_and_set_up_ready_or_unreachable_wakes_routing(self, manager, tailnet, workers):
    tailnet.answers, tailnet.addresses = {"w1": "reachable"}, {"w1": "100.64.0.2"}
    await manager.observe_workers()
    assert manager.woke == 0
    Workers().record_setup("w1", "succeeded")
    manager.worker_reported("w1")
    ready("w1")
    manager.worker_reported("w1")
    tailnet.answers["w1"] = "unreachable"
    await manager.observe_workers()
    assert manager.woke == 3

  async def test_a_checking_worker_becoming_not_ready_after_the_grace_wakes_routing(
          self, clock, manager, tailnet, workers):
    tailnet.answers, tailnet.addresses = {"w1": "reachable"}, {"w1": "100.64.0.2"}
    Workers().record_setup("w1", "succeeded")
    await manager.observe_workers()
    assert (manager.worker_states()["w1"].view.ready, manager.woke) == (None, 1)
    clock.advance(timedelta(seconds=config.REPORT_STARTUP_GRACE_SECONDS))
    await manager.observe_workers()
    assert (manager.worker_states()["w1"].view.ready, manager.woke) == (False, 2)
    await manager.observe_workers()
    assert manager.woke == 2

  async def test_a_new_address_wakes_routing_and_a_check_that_changes_neither_set_does_not(self, manager, tailnet, workers):
    tailnet.answers, tailnet.addresses = {"w1": "reachable"}, {"w1": "100.64.0.2"}
    ready("w1")
    await manager.observe_workers()
    before = manager.woke
    await manager.observe_workers()
    assert manager.woke == before
    tailnet.addresses["w1"] = "100.64.0.9"
    await manager.observe_workers()
    assert manager.woke == before + 1

  async def test_a_wakeup_that_raised_does_not_fail_observe_and_retries_at_the_next_check_once(
          self, manager, tailnet, workers, monkeypatch):
    wake_routing, raised = manager.wake_routing, []

    def raising_once():
      if not raised:
        raised.append(True)
        raise RuntimeError("database is locked")
      wake_routing()

    tailnet.answers, tailnet.addresses = {"w1": "reachable"}, {"w1": "100.64.0.2"}
    ready("w1")
    await manager.observe_workers()
    monkeypatch.setattr(manager, "wake_routing", raising_once)
    tailnet.addresses["w1"] = "100.64.0.9"
    before = manager.woke
    await manager.observe_workers()
    assert raised and manager.woke == before
    await manager.observe_workers()
    await manager.observe_workers()
    assert manager.woke == before + 1


class TestEvents:
  async def test_observed_changes_between_offline_not_ready_and_online_are_recorded_once_each(
          self, manager, tailnet, workers, notices):
    tailnet.answers = {"w1": "reachable"}
    ready("w1")
    await manager.observe_workers()
    await manager.observe_workers()
    tailnet.answers = {"w1": "unreachable"}
    await manager.observe_workers()
    tailnet.answers = {"w1": "reachable"}
    Workers().record_setup("w1", "failed")
    await manager.observe_workers()
    assert [(subject, action, reason) for subject, action, _, reason in events()] == [
        ("w1", "connectivity", {"status": "offline", "reason": "ssh_unreachable"}),
        ("w1", "connectivity", {"status": "not ready", "reason": "setup_failed"})]
    assert {transition for _, _, transition, _ in events()} == {"observed"}
    assert notices() == [("error", "Worker w1 is offline.", "https://manager.core.example.test/workers/w1"),
                         ("success", "Worker w1 is back online.", "https://manager.core.example.test/workers/w1")]

  async def test_a_notice_that_fails_is_retried_without_recording_the_change_twice(
          self, manager, tailnet, workers, notices, monkeypatch):
    notify, failures = Notifications.notify, [OSError("database is locked")]

    def flaky(self, *args, **kwargs):
      if failures:
        raise failures.pop()
      return notify(self, *args, **kwargs)

    tailnet.answers = {"w1": "reachable"}
    ready("w1")
    await manager.observe_workers()
    monkeypatch.setattr(Notifications, "notify", flaky)
    tailnet.answers = {"w1": "unreachable"}
    for _ in range(3):
      await manager.observe_workers()
    assert [(action, reason["status"]) for _, action, _, reason in events()] == [("connectivity", "offline")]
    assert notices() == [("error", "Worker w1 is offline.", "https://manager.core.example.test/workers/w1")]

  async def test_retrying_a_failed_recovery_event_sends_one_success(self, manager, tailnet, workers, notices, monkeypatch):
    tailnet.answers = {"w1": "reachable"}
    ready("w1")
    await manager.observe_workers()
    tailnet.answers = {"w1": "unreachable"}
    await manager.observe_workers()
    tailnet.answers = {"w1": "reachable"}

    Workers().record_setup("w1", "succeeded")

    def fail(*args, **kwargs):
      raise RuntimeError("event insert failed")

    with monkeypatch.context() as patch:
      patch.setattr("services.manager.workers.record_worker_event", fail)
      await manager.observe_workers()
    await manager.observe_workers()
    assert [reason["status"] for _, _, _, reason in events()] == ["offline", "online"]
    assert [level for level, _, _ in notices()] == ["error", "success"]

  async def test_each_change_is_told_once_while_its_event_can_not_be_recorded(self, manager, tailnet, workers, db, monkeypatch):
    sent = []
    monkeypatch.setattr(notification, "submit_with_context", lambda executor, func, notice: sent.append(notice.content))
    tailnet.answers = {"w1": "reachable"}
    ready("w1")
    await manager.observe_workers()
    db.execute_sql("PRAGMA query_only = 1")
    tailnet.answers = {"w1": "unreachable"}
    for _ in range(3):
      await manager.observe_workers()
    # It comes back not ready, so its event is due in the same step as its notice.
    Workers().record_setup("w1", "failed")
    tailnet.answers = {"w1": "reachable"}
    for _ in range(3):
      await manager.observe_workers()
    db.execute_sql("PRAGMA query_only = 0")
    await manager.observe_workers()
    assert (sent, events()) == (["Worker w1 is offline.", "Worker w1 is back online."], [])

  @pytest.mark.parametrize("found", ["unreachable", "unknown"], ids=["not over the tailnet", "manager cut off"])
  async def test_a_worker_whose_tunnel_still_answers_is_not_offline_until_its_tunnel_is_down_too(
          self, manager, tailnet, workers, notices, found):
    cloudflare = Cloudflare()
    cloudflare.tunnel_health, cloudflare.tunnels_listed_at = {"sage-example.test-w1": "healthy"}, utcnow()
    tailnet.answers = {"w1": "reachable"}
    ready("w1")
    await manager.observe_workers()
    tailnet.answers = {"w1": found}
    await manager.observe_workers()
    readiness = [("error", "Worker w1 is not ready: its tunnel answers but SSH does not.", "https://manager.core.example.test/workers/w1")]
    assert notices() == (readiness if found == "unreachable" else [])
    cloudflare.tunnel_health = {"sage-example.test-w1": "down"}
    await manager.observe_workers()
    assert manager.worker_state.last["w1"].view == WorkerView("offline", "unreachable")
    assert notices()[-1] == ("error", "Worker w1 is offline.", "https://manager.core.example.test/workers/w1")

  async def test_routing_is_woken_when_a_tunnel_goes_down_and_when_it_is_back_and_not_while_it_can_not_be_listed(
          self, manager, tailnet, workers, clock, monkeypatch):
    cloudflare, name, health = Cloudflare(), "sage-example.test-w1", "healthy"

    def listing(*args, **kwargs):
      if health is None:
        raise RuntimeError("not listed")
      own = [] if health == "deleted" else [{"name": name, "status": health}]
      return [*own, {"name": "sage-example.test-w2", "status": "healthy"}, {"name": "someone-elses", "status": "down"}]

    async def run_here(func, *args):
      return func(*args)

    monkeypatch.setattr(cloudflare, "list_all", listing)
    monkeypatch.setattr(cloudflare, "_account_id", "account")
    monkeypatch.setattr("services.manager.workers.run_in_executor_with_context", run_here)
    tailnet.answers = {"w1": "reachable"}
    await manager.observe_workers()
    woken, down = [], []
    for health in ("healthy", "down", "deleted", None, "healthy", "deleted"):
      before = manager.woke
      if health is None:
        clock.advance(timedelta(seconds=config.TUNNEL_LISTING_STALE_SECONDS + 1))
        with pytest.raises(RuntimeError):
          await manager.list_tunnels()
        assert cloudflare.tunnel(name) is None
      else:
        await manager.list_tunnels()
      woken.append(manager.woke - before)
      down.append(cloudflare.tunnel_down(name))
    assert (woken, down) == ([0, 1, 0, 0, 1, 1], [False, True, True, True, False, True])

  async def test_a_change_across_checking_is_recorded_from_the_last_status_observed(self, manager, tailnet, workers, notices):
    tailnet.answers = {"w1": "reachable"}
    ready("w1")
    await manager.observe_workers()
    tailnet.answers = {"w1": "unknown"}
    await manager.observe_workers()
    tailnet.answers = {"w1": "reachable"}
    await manager.observe_workers()
    assert events() == []
    tailnet.answers = {"w1": "unknown"}
    await manager.observe_workers()
    Workers().record_setup("w1", "failed")
    tailnet.answers = {"w1": "reachable"}
    await manager.observe_workers()
    assert [(action, reason) for _, action, _, reason in events()] == [
        ("readiness", {"status": "not ready", "reason": "setup_failed"})]
    assert notices() == []

  async def test_a_worker_back_from_offline_is_recorded_online_once_it_is_set_up_again(self, manager, tailnet, workers, notices):
    tailnet.answers = {"w1": "reachable"}
    ready("w1")
    await manager.observe_workers()
    tailnet.answers = {"w1": "unreachable"}
    await manager.observe_workers()
    tailnet.answers = {"w1": "reachable"}
    await manager.observe_workers()
    assert manager.worker_state.last["w1"].view.status == "checking"
    ready("w1")
    manager.worker_reported("w1")
    assert [(action, reason["status"]) for _, action, _, reason in events()] == [
        ("connectivity", "offline"), ("connectivity", "online")]

  async def test_a_worker_removed_and_added_again_starts_with_no_status_observed(self, manager, tailnet, workers, notices):
    tailnet.answers = {"w1": "reachable"}
    ready("w1")
    await manager.observe_workers()
    Worker.delete().where(Worker.hostname == "w1").execute()
    manager.worker_state.check()
    Worker.create(hostname="w1", subdomain="red")
    tailnet.answers = {"w1": "unreachable"}
    await manager.observe_workers()
    assert (events(), notices()) == ([], [])

  async def test_a_worker_that_answers_again_says_so_once_while_it_is_set_up_again(self, manager, tailnet, workers, notices):
    tailnet.answers = {"w1": "reachable"}
    ready("w1")
    await manager.observe_workers()
    tailnet.answers = {"w1": "unreachable"}
    await manager.observe_workers()
    tailnet.answers = {"w1": "reachable"}
    await manager.observe_workers()
    ready("w1")
    manager.worker_reported("w1")
    assert manager.worker_state.last["w1"].view.status == "online"
    assert [content for _, content, _ in notices()] == ["Worker w1 is offline.", "Worker w1 is back online."]

  async def test_a_worker_offline_when_first_observed_or_unknown_to_the_manager_sends_nothing(self, manager, tailnet, workers, notices):
    tailnet.answers = {"w1": "unreachable"}
    await manager.observe_workers()
    tailnet.answers = {"w1": "unknown"}
    await manager.observe_workers()
    assert notices() == []

  async def test_a_worker_first_seen_or_only_checked_records_nothing(self, manager, tailnet, workers, notices):
    tailnet.answers = {"w1": "reachable"}
    await manager.observe_workers()
    ready("w1")
    await manager.observe_workers()
    assert events() == [] and notices() == []

  @pytest.mark.parametrize("mismatch, reason, why", [
      (Mismatch("renamed", "w9"), "renamed",
       "its machine is now called w9 in Tailscale. Sage does nothing on it. Give the machine its name back."),
      (Mismatch("replaced"), "replaced",
       "another machine now has its name in Tailscale. Sage does nothing on it. Repair it to use that machine, or give its own the name back.")])
  async def test_a_worker_that_breaks_and_one_that_is_right_again_are_told_once(self, manager, tailnet, workers, notices, mismatch, reason, why):
    tailnet.answers = {"w1": "reachable"}
    ready("w1")
    await manager.observe_workers()
    tailnet.answers, tailnet.mismatches = {"w1": "unreachable"}, {"w1": mismatch}
    await manager.observe_workers()
    await manager.observe_workers()
    assert manager.worker_states(["w1"])["w1"].view == WorkerView("broken", reason, mismatch.name)
    assert events() == [("w1", "connectivity", "observed", {"status": "broken", "reason": reason})]
    [(level, text, _)] = notices()
    assert (level, text) == ("error", f"Worker w1 is broken: {why}")
    tailnet.answers, tailnet.mismatches = {"w1": "reachable"}, {}
    await manager.observe_workers()
    assert [text for _, text, _ in notices()][1:] == ["Worker w1 is back online."]

  async def test_a_change_without_going_offline_is_recorded_as_readiness(self, manager, tailnet, workers, notices):
    tailnet.answers = {"w1": "reachable"}
    ready("w1")
    await manager.observe_workers()
    Workers().record_setup("w1", "refused")
    manager.worker_reported("w1")
    assert events() == [("w1", "readiness", "observed", {"status": "not ready", "reason": "owned_elsewhere"})]
    assert notices() == []

  @pytest.mark.parametrize("failing", ["w1", "w2"])
  async def test_a_change_whose_event_write_raised_is_recorded_and_noticed_at_the_next_check_and_once(
          self, manager, tailnet, workers, notices, monkeypatch, failing):
    raised = []

    def raising_once(hostname, *arguments, **fields):
      if hostname == failing and not raised:
        raised.append(hostname)
        raise RuntimeError("database is locked")
      return record_worker_event(hostname, *arguments, **fields)

    monkeypatch.setattr("services.manager.workers.record_worker_event", raising_once)
    tailnet.answers = {"w1": "reachable", "w2": "reachable"}
    ready("w1")
    ready("w2")
    await manager.observe_workers()
    tailnet.answers = {"w1": "unreachable", "w2": "unreachable"}
    await manager.observe_workers()
    assert raised == [failing]
    await manager.observe_workers()
    await manager.observe_workers()
    tailnet.answers = {"w1": "reachable", "w2": "reachable"}
    await manager.observe_workers()
    assert sorted((subject, reason["status"]) for subject, _, _, reason in events()) == [("w1", "offline"), ("w2", "offline")]
    assert sorted(content for _, content, _ in notices()) == [
        "Worker w1 is back online.", "Worker w1 is offline.", "Worker w2 is back online.", "Worker w2 is offline."]


@pytest.fixture
def metrics(register):
  """What Metrics holds: each worker's newest minute, and each host's graphs."""
  held = SimpleNamespace(newest={}, graphs={})
  register(Metrics, SimpleNamespace(newest=lambda hostname: held.newest.get(hostname),
                                    query_period=lambda hostname, period: held.graphs[hostname]))
  return held


def series(name):
  return [{"ts": "2026-01-01T09:00:00Z", "name": name, "cpu_pct": 1.0}]


class TestRestartCheck:
  async def test_request_on_this_boot_expires_and_a_new_boot_is_checked_at_once(
          self, manager, workers, metrics, tailnet, clock, signals, tmp_path, notices):
    ready("w1")
    tailnet.found["w1"] = "reachable"
    snapshot = WorkerReports().latest("w1").snapshot

    def report(start):
      WorkerReports().accept("w1", [replace(snapshot, at=utcnow(), docker_start=start)])
      manager.worker_reported("w1")

    async def check(hostname, command, **kwargs):
      local = command.replace("/run/", f"{tmp_path}/").replace("/etc/", f"{tmp_path}/")
      return 0, subprocess.check_output(["sh", "-c", local], text=True).splitlines()

    tailnet.exec_command = check
    report("boot:1")
    signals.clear()
    marker = tmp_path / "reboot-required"
    marker.touch()
    await manager._check_restart_required("w1")
    assert manager.worker_page("w1")["restart_required"] is True
    assert manager.worker_page("w1")["view"]["ready"]
    assert signals == pages("w1")
    assert notices() == [("warning", "Worker w1 needs a restart for system updates.", "https://manager.core.example.test/workers/w1")]

    marker.unlink()
    (tmp_path / "debian_version").touch()
    clock.advance(timedelta(hours=11))
    report("boot:1")
    await manager._check_restart_required("w1")
    assert manager.worker_page("w1")["restart_required"] is True
    clock.advance(timedelta(hours=1))
    report("boot:1")
    assert manager.worker_page("w1")["restart_required"] is None
    await manager._check_restart_required("w1")
    assert manager.worker_page("w1")["restart_required"] is False

    clock.advance(timedelta(seconds=1))
    report("new:1")
    assert manager.worker_page("w1")["restart_required"] is None
    marker.touch()
    await manager._check_restart_required("w1")
    assert manager.worker_page("w1")["restart_required"] is True
    clock.advance(timedelta(seconds=config.REPORT_STALE_SECONDS + 1))
    assert manager.worker_page("w1")["restart_required"] is None

  @pytest.mark.parametrize("answer", [None, ["unknown"], [], ["clear", "required"]])
  async def test_an_inconclusive_check_stays_unknown_without_repeated_probes(
          self, manager, workers, metrics, tailnet, answer):
    ready("w1")
    tailnet.found["w1"] = "reachable"
    snapshot = WorkerReports().latest("w1").snapshot
    WorkerReports().accept("w1", [replace(snapshot, at=utcnow(), docker_start="boot:1")])
    attempts = []

    async def check(hostname, command, **kwargs):
      attempts.append(hostname)
      if answer is None:
        raise TimeoutError()
      return 0, answer

    tailnet.exec_command = check
    await manager._check_restart_required("w1")
    await manager._check_restart_required("w1")
    assert attempts == ["w1"]
    assert manager.worker_page("w1")["restart_required"] is None
    assert manager.worker_page("w1")["view"]["ready"]


class TestPayloads:
  def test_the_list_is_every_configured_worker_by_hostname_with_its_state_tunnel_and_newest_minute(
          self, manager, tailnet, workers, metrics):
    Worker.create(hostname="a0", subdomain="green")
    tailnet.addresses["w2"] = "100.64.0.3"
    metrics.newest["w2"] = {"cpu_pct": 5.0}
    payloads = manager.worker_list()
    assert [(payload["hostname"], payload["address"], payload["metrics"]) for payload in payloads] == [
        ("a0", None, None), ("w1", None, None), ("w2", "100.64.0.3", {"cpu_pct": 5.0})]
    assert payloads[1]["tunnel_name"] == "sage-example.test-w1"
    assert payloads[1]["view"]["status"] == "checking"

  def test_a_workers_page_has_its_containers_by_application(self, manager, workers, metrics, application):
    other = Application.create(project=Project.create(name="alpha", label="Alpha"), name="api", label="Api")
    placed = [Container.create(application=application, worker="w1"), Container.create(application=other, worker="w1")]
    Container.create(application=application, worker="w2")
    page = manager.worker_page("w1")
    assert page["hostname"] == "w1"
    assert page["containers"] == [{"id": placed[1].id}, {"id": placed[0].id}]

  def test_a_workers_page_has_its_platform_backup_once_looked_at(self, manager, workers, metrics):
    assert manager.worker_page("w1")["platform_backup"] is None
    taken = datetime(2026, 1, 1)
    Workers().record_config_copy("w1", ConfigCopy(taken, "exit code 1"))
    assert manager.worker_page("w1")["platform_backup"] == {"taken_at": taken, "error": "exit code 1"}
    Workers().clear()
    assert manager.worker_page("w1")["platform_backup"] is None

  def test_a_workers_page_says_why_it_cant_be_removed_now(self, manager, workers, metrics, application):
    assert manager.worker_page("w1")["removal_refusal"] is None
    Container.create(application=application, worker="w1")
    assert manager.worker_page("w1")["removal_refusal"] == "A worker with containers can't be removed."

  def test_a_worker_that_is_not_configured_has_no_page_graphs_or_events(self, manager, workers, metrics):
    with pytest.raises(LookupError):
      manager.worker_page("nobody")
    with pytest.raises(LookupError):
      manager.worker_graphs("nobody", "1h")
    with pytest.raises(LookupError):
      manager.worker_events("nobody", 10)
    assert manager.worker_events("w1", 10) == []

  def test_a_placements_series_is_named_by_its_application_and_a_stack_services_by_its_own_name(
          self, manager, tailnet, workers, metrics, application):
    container = Container.create(application=application, worker="w1")
    gone = "sage-0123456789abcdef"
    tailnet.addresses["w1"] = "100.64.0.2"
    metrics.graphs["w1"] = {"host": [], "meta": {"cpu_cores": 4},
                            "containers": [series(runtime_name(container.id)), series("traefik"), series(gone)]}
    graphs = manager.worker_graphs("w1", "1h")
    assert [(item["name"], item["label"]) for item in graphs["containers"]] == [
        (runtime_name(container.id), "Demo / Web"), ("traefik", "traefik"), (gone, gone)]
    assert graphs["containers"][1]["points"] == series("traefik")
    assert graphs["meta"] == {"cpu_cores": 4, "ip": "100.64.0.2"}

  def test_the_managers_own_graphs_have_its_own_address(self, manager, metrics):
    metrics.graphs["manager"] = {"host": [], "meta": {}, "containers": []}
    assert manager.worker_graphs("manager", "1h")["meta"] == {"ip": "100.64.0.1"}
