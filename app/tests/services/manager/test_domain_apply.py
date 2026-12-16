import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

import config
from services.cloudflare import Cloudflare
from services.containers.decisions import ContainerView
from services.db.models import Application, Container, Domain, DomainCaller, Worker
from services.domains.config import DomainConfig, parse_route_listing
from services.domains.decisions import ApplyOutcome, RouteObservation
from services.domains.state import Domains
from services.manager.domains import DomainsMixin
from services.manager.queue import SCOPES, TASK_NAMES, QueueMixin
from services.tailscale import Tailscale
from services.updates import UpdateSource
from services.workers.state import Workers
from utils.common import utcnow
from utils.executor import active_executor
from utils.queue import TaskQueue

HOME = "/opt/sage"
DYNAMIC = f"{HOME}/traefik/dynamic"

MANAGER = "https://manager.core.example.test"


class Hosts:
  """The workers as an apply sees them: each one's SSH fact, its files by path, the commands run on it, and a command
  that fails (`fails`, a part of `<hostname>:<command or path>`); `during` runs once, at the first write."""

  def __init__(self):
    self.found, self.files, self.commands, self.fails, self.during = {}, {}, [], None, None
    # Each worker's applications' networks as Docker lists them, and its tailnet address.
    self.networks, self.addresses = {}, {}

  def ssh(self, hostname):
    return self.found.get(hostname, "unobserved")

  def address(self, hostname):
    return self.addresses.get(hostname)

  async def exec_command(self, hostname, command, timeout=300, listing=False):
    self.commands.append((hostname, command))
    if self.fails and self.fails in f"{hostname}:{command}":
      raise Exception(f"Error executing command on {hostname}: exit code 1")
    if command.startswith("rm -f "):
      self.files.pop((hostname, command[len("rm -f "):]), None)
    if command.startswith("ids=$(docker network ls"):
      return 0, list(self.networks.get(hostname, []))
    return 0, []

  async def sync_file(self, hostname, src, dst, keys=None, formatter=None, timeout=120, mode=0o644):
    self.commands.append((hostname, f"write {dst}"))
    if self.fails and self.fails in f"{hostname}:{dst}":
      raise Exception(f"Error writing {dst} on {hostname}")
    if self.during:
      during, self.during = self.during, None
      during()
    self.files[(hostname, dst)] = keys["CONTENT"]

  def route(self, hostname, domain):
    """The domain id and fingerprint the routing file's first line names, None without a file."""
    content = self.files.get((hostname, f"{DYNAMIC}/domain-{domain.id}.yml"))
    if content is None:
      return None
    return parse_route_listing([f"{DYNAMIC}/domain-{domain.id}.yml:{content.splitlines()[0]}"])[domain.id]


class Provider:
  """Cloudflare as an apply uses it: the zone's records by comment, each worker's tunnel, and a failure (`fails`)."""

  def __init__(self):
    self.domain, self.zone, self.tunnels, self.fails, self.calls = "example.test", {}, {}, None, []
    self.manager_hostname = "manager.core.example.test"

  worker_records = Cloudflare.worker_records

  def worker_tunnel_name(self, hostname):
    return f"sage-{self.domain}-{hostname}"

  def find_tunnel(self, name):
    return self.tunnels.get(name)

  def sync_dns_records(self, records, zone=None, **fields):
    self.calls.append((records, fields))
    if self.fails:
      raise Exception(self.fails)
    for comment, wanted in records.items():
      self.zone[comment] = dict(wanted)


class Manager(DomainsMixin, QueueMixin):
  """The queue and the domains' part of the Manager; whether the containers serve (`available`) and the workers' readiness are what
  the test sets."""

  def __init__(self):
    self.pool = ThreadPoolExecutor(max_workers=2)
    self.available, self.ready, self.finished, self.discovered, self.traefik_networks = {}, {}, [], 0, []
    self.converged = []
    self.started_at = utcnow()
    self.queue_facts = self.domains_queue_facts()
    self.task_queue = TaskQueue(SCOPES, names=TASK_NAMES, executors={"main": self.pool},
                                record=lambda task, status: self.finished.append((task.name, status)),
                                notify=self._queue_changed)

  def request_discovery(self):
    self.discovered += 1

  def request_traefik_networks(self, hostname=None):
    self.traefik_networks.append(hostname)

  def request_convergence(self, hostname, force=False, changed=False):
    self.converged.append(hostname)

  def container_states(self, containers):
    return {container.id: SimpleNamespace(available=self.available.get(container.id), view=ContainerView(
        "active" if self.available.get(container.id) else "inactive", "current")) for container in containers}

  def worker_states(self, hostnames=None):
    return {hostname: SimpleNamespace(view=SimpleNamespace(ready=self.ready.get(hostname))) for hostname in hostnames}

  async def run(self):
    """Runs what is queued, and what that queues, to the end."""
    self.task_queue.dispatch_tick()
    while self.task_queue.snapshot()["running"] or self.task_queue.snapshot()["queued"]:
      await asyncio.sleep(0)
      self.task_queue.dispatch_tick()


@pytest.fixture
def hosts(register):
  return register(Tailscale, Hosts())


@pytest.fixture
def provider(register):
  provider = register(Cloudflare, Provider())
  provider.tunnels = {"sage-example.test-w1": {"id": "t1"}, "sage-example.test-w2": {"id": "t2"}}
  return provider


@pytest.fixture
def manager(hosts, provider, monkeypatch):
  monkeypatch.setattr(config, "WORKER_HOME_DIR", HOME)
  monkeypatch.setenv("DOMAIN", "example.test")
  manager = Manager()
  token = active_executor.set(manager.pool)
  yield manager
  active_executor.reset(token)
  manager.pool.shutdown(wait=False, cancel_futures=True)


@pytest.fixture
def workers(db, hosts):
  for hostname, subdomain in (("w1", "red"), ("w2", "blue")):
    Worker.create(hostname=hostname, subdomain=subdomain)
    hosts.found[hostname] = "reachable"
    Workers().record_setup(hostname, "succeeded", "100.64.0.2")


@pytest.fixture
def container(application, workers, manager):
  container = Container.create(application=application, worker="w1")
  manager.available[container.id], manager.ready["w1"] = True, True
  return container


@pytest.fixture
def public(container):
  return Domain.create(name="shop", type="public", port=8080, container=container)


@pytest.fixture
def internal(container):
  return Domain.create(name="api", type="internal", port=80, container=container, namespace_worker="w1")


def fingerprint(domain):
  return DomainConfig.capture(Domain.get_by_id(domain.id), "example.test").content_hash


def state(manager, domain):
  return manager.domain_states([Domain.get_by_id(domain.id)])[domain.id]


def queued(manager):
  return [(tuple(task["key"]), task["scopes"], task["params"], task["labels"], task["quiet"])
          for task in manager.task_queue.snapshot()["queued"]]


async def applied(manager, domain):
  manager.request_domain_applies([domain.id])
  await manager.run()
  return state(manager, domain)


class TestRequests:
  def test_a_linked_public_domain_holds_itself_and_its_route_on_its_worker(self, manager, public):
    manager.request_domain_applies([public.id])
    assert queued(manager) == [(
        ("apply_domain", public.id), sorted({f"domain:{public.id}", f"worker:w1:routing:{public.id}"}),
        {"domain_id": public.id, "worker": "w1", "workers": ["w1"]}, {"Domain": "shop.example.test"}, False)]

  def test_an_internal_domains_name_is_under_its_workers_subdomain(self, manager, internal):
    manager.request_domain_applies([internal.id])
    [(_, _, _, labels, _)] = queued(manager)
    assert labels == {"Domain": "api.red.int.example.test"}

  def test_the_latest_of_requests_waiting_is_the_one_kept(self, manager, public):
    manager.request_domain_applies([public.id])
    Domain.update(name="store").where(Domain.id == public.id).execute()
    manager.request_domain_applies([public.id])
    [(_, _, _, labels, _)] = queued(manager)
    assert labels == {"Domain": "store.example.test"}

  async def test_a_request_while_one_runs_waits_for_it_and_then_runs(self, manager, public, hosts):
    seen = []

    def again():
      manager.request_domain_applies([public.id])
      manager.task_queue.dispatch_tick()
      seen.append(tuple(len(tasks) for tasks in manager.task_queue.snapshot().values()))

    hosts.during = again
    await applied(manager, public)
    assert seen == [(1, 1)]
    assert [command for command in hosts.commands if command[1].startswith("write ")] == [
        ("w1", f"write {DYNAMIC}/domain-{public.id}.yml")] * 2

  def test_a_deleted_domain_is_not_requested(self, manager, public):
    Domain.delete().where(Domain.id == public.id).execute()
    manager.request_domain_applies([public.id])
    assert queued(manager) == []


class TestApply:
  async def test_a_domain_gets_its_route_and_its_name_points_at_its_workers_tunnel(self, manager, public, hosts, provider, caplog):
    caplog.set_level("INFO")
    view = (await applied(manager, public)).view
    steps = ["Writing its files on w1.", "Applied: its files and DNS."]
    assert [message for message in caplog.messages if message in steps] == steps
    assert hosts.route("w1", public) == fingerprint(public)
    assert provider.zone == {f"sage-domain-{public.id}": {"shop.example.test": "t1.cfargotunnel.com"}}
    assert provider.calls[0][1] == {"type": "CNAME", "proxied": True}
    assert (view.status, view.conforms) == ("synced", True)
    assert Domains().outcome(public.id) == ApplyOutcome(fingerprint(public), True)

  @pytest.mark.parametrize("available", [False, None])
  async def test_a_container_stopped_or_not_known_keeps_its_route_so_traefik_answers_for_it(self, manager, public, hosts, provider,
                                                                                            available):
    await applied(manager, public)
    Domain.update(port=9090).where(Domain.id == public.id).execute()
    manager.available[public.container_id] = available
    view = (await applied(manager, public)).view
    assert not any(command.startswith("rm ") for _, command in hosts.commands)
    assert hosts.route("w1", public) == fingerprint(public)
    assert provider.zone == {f"sage-domain-{public.id}": {"shop.example.test": "t1.cfargotunnel.com"}}
    assert (view.status, view.conforms) == ("synced", True)

  @pytest.mark.parametrize("found, setup", [("unreachable", "succeeded"), ("unknown", "succeeded"), ("reachable", None),
                                            ("reachable", "refused"), ("reachable", "failed")])
  async def test_a_worker_not_reachable_and_set_up_is_not_written_to(self, manager, public, hosts, provider, found, setup):
    hosts.found["w1"], manager.ready["w1"] = found, False
    Workers().record_setup("w1", setup)
    view = (await applied(manager, public)).view
    assert [command for command in hosts.commands if command[0] == "w1"] == []
    assert provider.zone == {f"sage-domain-{public.id}": {"shop.example.test": "t1.cfargotunnel.com"}}
    assert (view.status, view.reason) == ("pending", "worker_not_ready")
    assert Domains().outcome(public.id) is None

  async def test_an_internal_domain_has_no_public_name(self, manager, internal, hosts, provider):
    view = (await applied(manager, internal)).view
    assert hosts.route("w1", internal) == fingerprint(internal)
    assert provider.zone == {f"sage-domain-{internal.id}": {}}
    assert view.status == "synced"

  async def test_a_failed_route_write_is_the_routes_error_and_dns_is_not_touched(self, manager, public, hosts, provider, notices):
    hosts.fails = f"domain-{public.id}.yml"
    view = (await applied(manager, public)).view
    [(level, content, link)] = notices()
    assert (level, content.startswith("Domain shop.example.test: its routing could not be updated: Error writing"), link) == (
        "error", True, f"{MANAGER}/domains")
    assert provider.calls == []
    assert (view.status, view.reason) == ("error", "route")
    assert "Error writing" in view.error
    assert manager.finished == [("apply_domain", "failed")]

  async def test_a_dns_failure_after_the_route_keeps_what_the_route_did(self, manager, public, hosts, provider, notices):
    provider.fails = "rate limited"
    view = (await applied(manager, public)).view
    assert notices() == [("error", "Domain shop.example.test: its DNS records could not be updated: rate limited", f"{MANAGER}/domains")]
    assert hosts.route("w1", public) == fingerprint(public)
    assert Domains().route(public.id, "w1") == RouteObservation("present", fingerprint(public))
    assert (view.status, view.reason, view.error) == ("error", "dns", "rate limited")

  async def test_a_worker_without_a_tunnel_is_a_dns_error(self, manager, public, provider):
    provider.tunnels = {}
    view = (await applied(manager, public)).view
    assert (view.status, view.reason, view.error) == ("error", "dns", "Worker w1 has no tunnel.")

  async def test_a_failed_apply_is_not_tried_again_by_itself(self, manager, public, provider):
    provider.fails = "rate limited"
    await applied(manager, public)
    assert (manager.finished, queued(manager)) == ([("apply_domain", "failed")], [])

  async def test_each_apply_republishes_discovery_failed_ones_included(self, manager, public, provider):
    await applied(manager, public)
    provider.fails = "rate limited"
    await applied(manager, public)
    assert manager.discovered == 2

  async def test_a_success_after_a_failure_replaces_it(self, manager, public, provider):
    provider.fails = "rate limited"
    await applied(manager, public)
    provider.fails = None
    assert (await applied(manager, public)).view.status == "synced"

  async def test_an_edit_during_the_apply_is_applied_after_it_and_the_old_result_does_not_count(self, manager, public, hosts, caplog):
    caplog.set_level("INFO")
    hosts.during = lambda: Domain.update(port=9090).where(Domain.id == public.id).execute()
    first = fingerprint(public)
    manager.request_domain_applies([public.id])
    manager.task_queue.dispatch_tick()
    while manager.task_queue.snapshot()["running"]:
      await asyncio.sleep(0)
    assert Domains().outcome(public.id) == ApplyOutcome(first, True)
    assert state(manager, public).view.status == "syncing"
    await manager.run()
    assert hosts.route("w1", public) == fingerprint(public) != first
    assert state(manager, public).view.status == "synced"
    assert caplog.messages.count("Its configuration changed during the apply: another is requested.") == 1

  async def test_a_domain_moved_before_its_apply_ran_is_requested_again_with_its_new_worker(self, manager, public, hosts, application,
                                                                                            caplog):
    caplog.set_level("INFO")
    other = Container.create(application=application, worker="w2")
    manager.available[other.id], manager.ready["w2"] = True, True
    manager.request_domain_applies([public.id])
    Domain.update(container=other).where(Domain.id == public.id).execute()
    await manager.run()
    assert hosts.route("w1", public) is None and hosts.route("w2", public) == fingerprint(public)
    assert [hostname for hostname, _ in hosts.commands] == ["w2"]
    assert "Its workers changed since it was queued: applied again as it is now." in caplog.messages

  async def test_a_domain_renamed_before_its_apply_ran_gets_its_new_name_from_that_apply(self, manager, public, hosts, provider):
    manager.request_domain_applies([public.id])
    Domain.update(name="store").where(Domain.id == public.id).execute()
    await manager.run()
    assert provider.zone == {f"sage-domain-{public.id}": {"store.example.test": "t1.cfargotunnel.com"}}
    assert len(provider.calls) == 1 and hosts.route("w1", public) == fingerprint(Domain.get_by_id(public.id))

  async def test_a_domain_deleted_before_its_apply_ran_is_forgotten_and_nothing_is_touched(self, manager, public, hosts, provider):
    Domains().record_outcome(public, ApplyOutcome("f1", True))
    manager.request_domain_applies([public.id])
    Domain.delete().where(Domain.id == public.id).execute()
    await manager.run()
    assert (hosts.commands, provider.calls, Domains().outcome(public.id)) == ([], [], None)

  async def test_a_domain_deleted_during_its_apply_is_forgotten(self, manager, public, hosts):
    hosts.during = lambda: Domain.delete().where(Domain.id == public.id).execute()
    manager.request_domain_applies([public.id])
    await manager.run()
    assert (Domains().outcome(public.id), Domains().route(public.id, "w1")) == (None, RouteObservation("unobserved"))


class TestCallers:
  """An internal Domain on w1 allowing `app`, which has a container on w1 and one on w2."""

  @pytest.fixture
  def called(self, manager, internal, project, hosts):
    app = Application.create(project=project, name="app", label="App", image="x")
    local, remote = (Container.create(application=app, worker=worker) for worker in ("w1", "w2"))
    DomainCaller.create(domain=internal, application=app)
    hosts.networks = {"w1": [f"sage-{local.id} {local.id} 172.21.0.0/16, sage-{local.id},traefik,"],
                      "w2": [f"sage-{remote.id} {remote.id} 172.31.0.0/16, sage-{remote.id},traefik,"]}
    hosts.addresses["w1"] = "100.64.0.1"
    manager.ready["w2"] = True
    return SimpleNamespace(domain=internal, app=app, local=local, remote=remote)

  def file(self, hosts, worker, domain):
    return hosts.files.get((worker, f"{DYNAMIC}/domain-{domain.id}.yml"))

  def test_its_request_holds_its_file_on_each_callers_worker(self, manager, called):
    manager.request_domain_applies([called.domain.id])
    [(_, scopes, params, _, _)] = queued(manager)
    assert {f"worker:w1:routing:{called.domain.id}", f"worker:w2:routing:{called.domain.id}"} <= set(scopes)
    assert params["workers"] == ["w1", "w2"]

  async def test_its_route_with_the_local_callers_and_the_remote_callers_passthrough_are_written_and_synced(
          self, manager, called, hosts):
    view = (await applied(manager, called.domain)).view
    own, remote = self.file(hosts, "w1", called.domain), self.file(hosts, "w2", called.domain)
    assert "ClientIP(`172.21.0.0/16`)" in own and f"domain_{called.domain.id}:" in own
    assert "ClientIP(`172.31.0.0/16`)" in remote and "100.64.0.1:443" in remote and "passthrough: true" in remote
    assert (view.status, view.conforms) == ("synced", True)
    assert Workers().networks("w2") == {called.remote.id: ("172.31.0.0/16",)}

  async def test_a_remote_callers_file_waits_for_the_domains_worker_address_and_the_apply_is_not_a_success(
          self, manager, called, hosts, caplog):
    caplog.set_level("INFO")
    hosts.addresses.clear()
    state_after = await applied(manager, called.domain)
    assert "No file on w2 yet: w1's address isn't known." in caplog.messages
    assert "Applied: its files and DNS." not in caplog.messages
    assert self.file(hosts, "w2", called.domain) is None and self.file(hosts, "w1", called.domain) is not None
    assert state_after.view.status != "synced" and Domains().outcome(called.domain.id) is None

  async def test_a_caller_container_placed_after_the_request_has_the_apply_queued_again_over_its_worker(
          self, manager, internal, project, hosts):
    app = Application.create(project=project, name="app", label="App", image="x")
    DomainCaller.create(domain=internal, application=app)
    manager.request_domain_applies([internal.id])
    Container.create(application=app, worker="w2")
    manager.ready["w2"], hosts.addresses["w1"] = True, "100.64.0.1"
    await manager.run()
    assert {hostname for hostname, _ in hosts.commands} == {"w1", "w2"}
    assert self.file(hosts, "w2", internal) is not None

  @pytest.mark.parametrize("failing, step", [("w1", "write"), ("w2", "write"), ("w1", "networks"), ("w2", "networks")])
  async def test_a_failure_on_one_worker_still_writes_the_others_and_is_the_routes_error(
          self, manager, called, hosts, provider, notices, failing, step):
    await applied(manager, called.domain)
    DomainCaller.delete().where(DomainCaller.domain == called.domain.id).execute()
    other = Application.create(project=called.app.project, name="other", label="Other", image="x")
    DomainCaller.create(domain=called.domain, application=other)
    for worker in ("w1", "w2"):
      Container.create(application=other, worker=worker)
    before = {worker: self.file(hosts, worker, called.domain) for worker in ("w1", "w2")}
    hosts.fails = f"{failing}:{DYNAMIC}/domain-" if step == "write" else f"{failing}:ids=$(docker network ls"
    view = (await applied(manager, called.domain)).view
    [healthy] = {"w1", "w2"} - {failing}
    assert self.file(hosts, failing, called.domain) == before[failing]
    assert self.file(hosts, healthy, called.domain) != before[healthy]
    assert Domains().route(called.domain.id, healthy).fingerprint == hosts.route(healthy, called.domain)
    [(level, content, _)] = notices()
    assert level == "error" and content.startswith("Domain api.red.int.example.test: its routing could not be updated: ")
    assert (view.status, view.reason) == ("error", "route") and failing in view.error
    assert provider.calls[1:] == []

  async def test_a_container_no_longer_serving_keeps_its_file_on_every_worker(self, manager, called, hosts):
    await applied(manager, called.domain)
    manager.available[called.domain.container_id] = False
    await applied(manager, called.domain)
    assert self.file(hosts, "w1", called.domain) is not None and self.file(hosts, "w2", called.domain) is not None


class TestStates:
  def test_an_apply_queued_or_running_shows_the_domain_syncing_and_shows_it_again(self, manager, public, signals):
    assert state(manager, public).view.status == "pending"
    manager.request_domain_applies([public.id])
    assert state(manager, public).view.status == "syncing"
    assert (UpdateSource.DOMAINS, None) in signals and (UpdateSource.APPLICATION, "demo/web") in signals

  async def test_the_domains_end_shows_it_again(self, manager, public, signals):
    manager.request_domain_applies([public.id])
    signals.clear()
    await manager.run()
    assert (UpdateSource.DOMAINS, None) in signals and (UpdateSource.WORKER_CONTAINERS, "w1") in signals

  def test_each_domain_takes_its_own_containers_and_workers_facts(self, manager, public, internal, application):
    other = Container.create(application=application, worker="w2")
    moved = Domain.create(name="moved", type="public", port=80, container=other)
    manager.available[other.id], manager.ready["w2"] = None, True
    manager.ready["w1"] = False
    states = manager.domain_states(Domain.select())
    assert {domain_id: (each.facts.available, each.facts.worker_ready) for domain_id, each in states.items()} == {
        public.id: (True, False), internal.id: (True, False), moved.id: (None, True)}


class TestPayloads:
  def test_each_domain_is_given_in_the_order_asked_with_its_state_now(self, manager, public, internal):
    manager.ready["w1"] = False
    payloads = manager.domain_payloads([Domain.get_by_id(public.id), Domain.get_by_id(internal.id)])
    assert [(payload["id"], payload["address"]) for payload in payloads] == [
        (public.id, "https://shop.example.test"), (internal.id, "https://api.red.int.example.test")]
    assert [payload["view"]["reason"] for payload in payloads] == ["worker_not_ready", "worker_not_ready"]

  def test_an_apply_counts_for_the_domain_its_key_names_whatever_its_params_say(self, manager, public, internal):
    async def apply_domain(domain_id, worker, host):
      pass

    manager.add_task(task=apply_domain, key=("apply_domain", public.id), scopes={f"domain:{public.id}"}, executor="main",
                     params={"domain_id": internal.id, "worker": None, "host": None})
    assert state(manager, public).view.status == "syncing" and state(manager, internal).view.status != "syncing"

  def test_a_domain_whose_apply_is_queued_shows_it_syncing(self, manager, public):
    manager.request_domain_applies([public.id])
    [payload] = manager.domain_payloads([Domain.get_by_id(public.id)])
    assert payload["view"]["status"] == "syncing"

  def test_the_domains_page_has_every_domain_and_every_container_one_can_link_to_with_its_state(
          self, manager, public, internal, application):
    other = Container.create(application=application, worker="w2")
    page = manager.domains_page()
    assert [domain["name"] for domain in page["domains"]] == ["api", "shop"]
    assert [(item["id"], item["worker"], item["view"]["headline"]) for item in page["containers"]] == [
        (public.container_id, {"hostname": "w1", "subdomain": "red"}, "active"),
        (other.id, {"hostname": "w2", "subdomain": "blue"}, "inactive")]
