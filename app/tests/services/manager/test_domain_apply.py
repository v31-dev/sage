import asyncio
import hashlib
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
import yaml

import config
from services.certs import Certs
from services.cloudflare import Cloudflare, blocking_records
from services.containers.decisions import ContainerView
from services.db.models import Application, Container, Domain, DomainCaller, Worker
from services.domains.config import DomainConfig, parse_route_listing, remove_unreadable_command, routes_command
from services.domains.decisions import RouteObservation
from services.domains.discovery import files_command
from services.domains.state import Domains
from services.manager.certificates import CertificatesMixin
from services.manager.discovery import DiscoveryMixin
from services.manager.domains import DomainsMixin
from services.manager.queue import SCOPES, TASK_NAMES, QueueMixin
from services.manager.workers import WorkersMixin
from services.tailscale import Tailscale
from services.updates import Updates, UpdateSource
from services.workers.rendering import control_scope
from services.workers.state import Workers
from tests.services.test_certs import write_certificate
from utils.cancel import check_cancelled
from utils.common import fill, utcnow
from utils.errors import Conflict
from utils.executor import active_executor
from utils.logging import TaskFailed
from utils.queue import TaskQueue

HOME = "/opt/sage"
DYNAMIC = f"{HOME}/traefik/dynamic"
MANAGED = f"{HOME}/traefik/certs/managed"
MANAGER = "https://manager.core.example.test"


class Hosts:
  """In-memory workers for control-plane reconciliation tests: supports unit stop, network listing, certs listing,
  route listing, discovery listing, file writes and removals."""

  def __init__(self):
    self.found, self.files, self.commands, self.fails, self.during = {}, {}, [], None, None
    self.networks, self.addresses = {}, {}
    self.listing_fails, self.while_listing = None, None

  def ssh(self, hostname):
    return self.found.get(hostname, "unobserved")

  def mismatch(self, hostname):
    return None

  def address(self, hostname):
    return self.addresses.get(hostname)

  async def stop_unit(self, hostname, unit):
    self.commands.append((hostname, f"stop {unit}"))
    if self.fails and self.fails in f"{hostname}:stop {unit}":
      raise Exception(f"Error stopping {unit} on {hostname}")

  async def exec_command(self, hostname, command, timeout=300, listing=False, unit=None):
    check_cancelled()
    self.commands.append((hostname, command))
    if self.fails and self.fails in f"{hostname}:{command}":
      raise Exception(f"Error executing command on {hostname}: exit code 1")
    if f"{HOME}/revisions" in command and "stamps=$(" in command:
      prefix = f"{HOME}/revisions/"
      return 0, [f"./{path.removeprefix(prefix)}:{content.strip()}"
                 for (host, path), content in sorted(self.files.items())
                 if host == hostname and path.startswith(prefix)]
    if "@config " in command and "sha256sum" in command:
      lines = []
      certs_yml = self.files.get((hostname, f"{DYNAMIC}/certs.yml"))
      if certs_yml is not None:
        lines.append(f"@config {hashlib.sha256(certs_yml.encode()).hexdigest()}")
      prefix = f"{MANAGED}/"
      for (host, path) in sorted(self.files):
        if host == hostname and path.startswith(prefix):
          lines.append(path.removeprefix(prefix))
      return 0, lines
    if command == routes_command(DYNAMIC):
      if self.while_listing:
        while_listing, self.while_listing = self.while_listing, None
        while_listing()
      if hostname == self.listing_fails:
        raise Exception(f"Error executing command on {hostname}: timed out")
      return 0, [f"{path}:{content.splitlines()[0] if content else ''}"
                 for (host, path), content in sorted(self.files.items())
                 if host == hostname and path.startswith(f"{DYNAMIC}/domain-")]
    if command == files_command(DYNAMIC):
      if hostname == self.listing_fails:
        raise Exception(f"Error executing command on {hostname}: timed out")
      files = sorted((path, content) for (host, path), content in self.files.items()
                     if host == hostname and path.startswith(f"{DYNAMIC}/_discovery-"))
      return 0, [f"{path}:{content.splitlines()[0] if content else ''}" for path, content in files] + [
          f"{path}:{line}" for path, content in files for line in content.splitlines() if "Sage-Endpoints: " in line]
    if command.startswith("ids=$(docker network ls"):
      return 0, list(self.networks.get(hostname, []))
    for (host, path), content in list(self.files.items()):
      if host == hostname and command == remove_unreadable_command(path):
        unreadable = "{{" in content or "\\ud83d" in content
        if unreadable:
          del self.files[(host, path)]
        return 0, ["removed"] if unreadable else []
    if command.startswith("rm -f ") or command.startswith("rm -rf "):
      tail = command.split(" -- ", 1)[-1] if " -- " in command else command.split(" ", 2)[-1]
      for path in tail.split():
        self.files.pop((hostname, path), None)
      return 0, []
    return 0, []

  async def sync_file(self, hostname, src, dst, keys=None, formatter=None, timeout=120, mode=0o644):
    self.commands.append((hostname, f"write {dst}"))
    if self.fails and self.fails in f"{hostname}:{dst}":
      raise Exception(f"Error writing {dst} on {hostname}")
    if self.during:
      during, self.during = self.during, None
      during()
    content = fill(src.read_text(), keys or {})
    self.files[(hostname, dst)] = content

  def route(self, hostname, domain):
    """The fingerprint the routing file's first line names, None without a file."""
    content = self.files.get((hostname, f"{DYNAMIC}/domain-{domain.id}.yml"))
    if content is None:
      return None
    return parse_route_listing([f"{DYNAMIC}/domain-{domain.id}.yml:{content.splitlines()[0]}"])[domain.id]

  def put(self, hostname, domain_id, fp):
    self.files[(hostname, f"{DYNAMIC}/domain-{domain_id}.yml")] = f"# sage-domain {domain_id} {fp}\nhttp: {{}}\n"

  def routes(self, hostname):
    return sorted(path.rsplit("/", 1)[1] for host, path in self.files if host == hostname and "/domain-" in path)

  def discovery(self, hostname):
    return {path.rsplit("/", 1)[1]: yaml.safe_load(content) for (host, path), content in self.files.items()
            if host == hostname and path.startswith(f"{DYNAMIC}/_discovery-")}

  def endpoints(self, hostname, name):
    http = self.discovery(hostname)[name]["http"]
    [middleware] = http["middlewares"].values()
    return middleware["headers"]["customResponseHeaders"]["Sage-Endpoints"]

  def proof(self, hostname, name):
    return self.files[(hostname, f"{DYNAMIC}/{name}")].splitlines()[0]


class Provider:
  """In-memory Cloudflare provider for DNS reconciliation tests."""

  def __init__(self):
    self.domain, self._tunnel_id = "example.test", "tunnel-platform"
    self.manager_hostname = "manager.core.example.test"
    self.zone, self.others, self.listed = {}, [], {}
    self.tunnel_statuses, self.tunnel_health, self.tunnels_listed_at, self.lock = {}, {}, None, threading.RLock()
    self.fails, self.listing_fails, self.calls, self.listings = None, (), [], 0

  worker_records = Cloudflare.worker_records
  get_tunnel_id = Cloudflare.get_tunnel_id
  _found = Cloudflare._found
  tunnel_down = Cloudflare.tunnel_down

  def worker_tunnel_name(self, hostname):
    return f"sage-{self.domain}-{hostname}"

  def tunnel(self, name):
    return self.tunnel_statuses.get(name)

  def get_dns_records(self, name=None):
    self.listings += 1
    if "zone" in self.listing_fails:
      raise Exception("zone listing failed")
    return [{"id": f"{comment}/{host}", "comment": comment, "name": host, "content": content, "type": "CNAME", "proxied": True}
            for comment, names in self.zone.items() for host, content in names.items()] + [dict(record) for record in self.others]

  def tunnels(self):
    if "tunnels" in self.listing_fails:
      raise Exception("tunnel listing failed")
    return dict(self.listed)

  def sync_dns_records(self, records, zone=None, **fields):
    self.calls.append((records, fields))
    if self.fails:
      raise Exception(self.fails)
    checked = self.get_dns_records() if zone is None else zone
    for comment, wanted in records.items():
      for name in wanted:
        if blocking_records(checked, name, fields.get("type", "CNAME"), comment):
          raise Conflict(f"{name} already has a blocking record.")
    for comment, wanted in records.items():
      self.others = [record for record in self.others if record["comment"] != comment]
      if fields.get("type", "CNAME") == "CNAME" and fields.get("proxied", True) is True:
        self.zone[comment] = dict(wanted)
      else:
        self.zone.pop(comment, None)
        for name, content in wanted.items():
          self.others.append({"id": f"{comment}/{name}", "comment": comment, "name": name, "content": content, **fields})

  def delete_record(self, record):
    if self.fails:
      raise Exception(self.fails)
    self.others = [held for held in self.others if held["id"] != record["id"]]

  def held(self):
    return sorted((record["comment"], record["name"], record["content"], record.get("type"), record.get("proxied"))
                  for record in self.get_dns_records())


class Manager(WorkersMixin, DomainsMixin, DiscoveryMixin, CertificatesMixin, QueueMixin):
  """The queue and the worker/domain/discovery/certificate parts of the Manager."""

  def __init__(self):
    self.pool = ThreadPoolExecutor(max_workers=2)
    self.available, self.ready, self.finished, self.converged = {}, {}, [], []
    self.cert_failures = {}
    self.started_at = utcnow()
    self.worker_state = SimpleNamespace(check=lambda: None, last={})
    self.queue_facts = self.domains_queue_facts()
    self._expired_holds = (frozenset(), frozenset())
    self._container_availability = {}
    self._worker_readiness = {}
    self._worker_workable = set()
    self._worker_tunnels_down = set()
    self.task_queue = TaskQueue(SCOPES, names=TASK_NAMES, executors={"main": self.pool},
                                save=lambda changes: [self.finished.append((task.name, status)) for task, status in changes
                                                      if status not in ("queued", "running")] and [],
                                notify=self._queue_changed)

  async def _sync_config_copy(self, hostname):
    return None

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
  provider.listed = {"sage-example.test-w1": {"id": "t1"}, "sage-example.test-w2": {"id": "t2"}}
  return provider


@pytest.fixture
def certs(data_dir, clock, register):
  clock.set(datetime.now(timezone.utc).replace(tzinfo=None))
  register(Updates, SimpleNamespace(changed=lambda source, key=None: None, publish=lambda feed, rows, key=None: None))
  return Certs()


@pytest.fixture
def manager(hosts, provider, certs, monkeypatch):
  monkeypatch.setattr(config, "WORKER_HOME_DIR", HOME)
  monkeypatch.setenv("DOMAIN", "example.test")
  manager = Manager()
  token = active_executor.set(manager.pool)
  yield manager
  active_executor.reset(token)
  manager.pool.shutdown(wait=False, cancel_futures=True)


@pytest.fixture
def workers(db, hosts):
  for hostname, subdomain, address in (("w1", "red", "100.64.0.2"), ("w2", "blue", "100.64.0.3")):
    Worker.create(hostname=hostname, subdomain=subdomain)
    hosts.found[hostname], hosts.addresses[hostname] = "reachable", address
    Workers().record_setup(hostname, "succeeded", address)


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


def dns_hash(domain):
  return DomainConfig.capture(Domain.get_by_id(domain.id), "example.test").dns_hash


def state(manager, domain):
  return manager.domain_states([Domain.get_by_id(domain.id)])[domain.id]


def queued(manager):
  return [(tuple(task["key"]), task["scopes"], task["params"], task["labels"], task["quiet"])
          for task in manager.task_queue.snapshot()["queued"]]


def conforming(hosts, provider, domain):
  """Its route and DNS as reconcilers would leave them."""
  snapshot = DomainConfig.capture(Domain.get_by_id(domain.id), "example.test")
  hosts.files[(snapshot.worker, f"{DYNAMIC}/{snapshot.filename}")] = snapshot.route()
  provider.zone[snapshot.dns_comment] = snapshot.dns_records({"id": "t1" if snapshot.worker == "w1" else "t2"})


class TestWorkerReconcileRequests:
  def test_a_change_takes_the_place_of_a_waiting_pass_and_a_pass_never_that_of_a_change(self, manager, workers):
    manager.request_worker_reconcile("w1", scheduled=True)
    manager.request_worker_reconcile("w1", scheduled=True)
    assert queued(manager) == [(("reconcile_worker", "w1"), [control_scope("w1")],
                                {"hostname": "w1"}, {"Worker": "w1"}, True)]
    manager.request_worker_reconcile("w1")
    manager.request_worker_reconcile("w1", scheduled=True)
    assert queued(manager) == [(("reconcile_worker", "w1"), [control_scope("w1")],
                                {"hostname": "w1"}, {"Worker": "w1"}, False)]

  async def test_wakeup_while_running_queues_follow_up_pass(self, manager, public, hosts):
    seen = []

    def again():
      manager.request_worker_reconcile("w1")
      manager.task_queue.dispatch_tick()
      seen.append(tuple(len(tasks) for tasks in manager.task_queue.snapshot().values()))

    hosts.during = again
    manager.request_worker_reconcile("w1")
    await manager.run()
    assert seen == [(1, 1)]
    assert len([c for c in hosts.commands if c == ("w1", "stop sage-worker")]) == 2


class TestWorkerReconcile:
  async def test_converges_networks_certs_routes_and_discovery_in_one_pass_and_skips_unchanged_on_repeat(
          self, manager, container, hosts, certs, provider):
    certs.set_workers({"w1": "red"})
    for cert in certs.inventory().values():
      write_certificate(cert.fullchain_path.parent, cert.names)
      certs.reload(cert)
    domain = Domain.create(name="shop", type="public", port=8080, container=container, service="shop")
    hosts.networks["w1"] = [f"sage-{container.id} {container.id} 172.21.0.0/16, sage-{container.id},"]
    hosts.put("w1", "0123456789abcdef", "0" * 64)
    hosts.files[("w1", f"{DYNAMIC}/_discovery-public-stale.yml")] = "http: {}\n"
    hosts.files[("w1", f"{MANAGED}/stale.pem")] = "old"
    Domains().record_dns(domain, dns_hash(domain), True)

    await manager.reconcile_worker("w1")

    assert any(f"docker network connect sage-{container.id} traefik" in cmd for _, cmd in hosts.commands)
    assert Workers().networks("w1") == {container.id: ("172.21.0.0/16",)}
    assert set(Workers().certificates("w1")) == {"worker", "discovery"}
    assert ("w1", f"{MANAGED}/stale.pem") not in hosts.files
    assert hosts.route("w1", domain) == fingerprint(domain)
    assert hosts.routes("w1") == [f"domain-{domain.id}.yml"]
    assert set(hosts.discovery("w1")) == {"_discovery-public-shop.yml"}
    assert hosts.endpoints("w1", "_discovery-public-shop.yml") == '"shop.example.test";online'
    assert state(manager, domain).view.status == "synced"

    # Second pass with no drift writes or deletes nothing.
    hosts.networks["w1"] = [f"sage-{container.id} {container.id} 172.21.0.0/16, sage-{container.id},traefik,"]
    hosts.commands.clear()
    await manager.reconcile_worker("w1")
    writes = [cmd for _, cmd in hosts.commands if cmd.startswith("write ") or cmd.startswith("rm ")]
    assert writes == []

  async def test_phase_failure_does_not_abort_remaining_phases(self, manager, container, hosts, certs, notices):
    certs.set_workers({"w1": "red"})
    for cert in certs.inventory().values():
      write_certificate(cert.fullchain_path.parent, cert.names)
      certs.reload(cert)
    domain = Domain.create(name="shop", type="public", port=8080, container=container, service="shop")
    hosts.fails = "w1:" + f"{DYNAMIC}/certs.yml"

    with pytest.raises(TaskFailed):
      await manager.reconcile_worker("w1")

    # Even though certs failed, routes and discovery still ran and converged.
    assert Workers().certificates("w1") is None
    assert hosts.route("w1", domain) == fingerprint(domain)
    assert set(hosts.discovery("w1")) == {"_discovery-public-shop.yml"}
    assert len(notices()) == 1

  async def test_route_write_failure_records_route_error_and_continues_to_other_domains(
          self, manager, container, hosts, notices):
    d1 = Domain.create(name="shop", type="public", port=8080, container=container)
    d2 = Domain.create(name="api", type="public", port=8081, container=container)
    hosts.fails = f"w1:{DYNAMIC}/domain-{d1.id}.yml"

    with pytest.raises(TaskFailed):
      await manager.reconcile_worker("w1")

    assert hosts.route("w1", d1) is None and hosts.route("w1", d2) == fingerprint(d2)
    view = state(manager, d1).view
    assert (view.status, view.reason) == ("error", "route")
    assert "Error writing" in view.error
    # Route write failure notifies /domains only (no duplicate /workers/w1 notice).
    assert [(level, link) for level, _, link in notices()] == [("error", f"{MANAGER}/domains")]

    # Next pass succeeds and clears the route error.
    hosts.fails = None
    await manager.reconcile_worker("w1")
    assert hosts.route("w1", d1) == fingerprint(d1)
    assert Domains().route_error(d1.id, "w1", fingerprint(d1)) is None

  @pytest.mark.parametrize("value", ["{{nonce}}", "hi \U0001f600", "caf\u00e9"])
  async def test_a_header_traefik_cannot_read_stops_only_its_own_domain(
          self, manager, container, project, hosts, notices, value):
    bad = Domain.create(name="shop", type="public", port=8080, container=container)
    other = Application.create(project=project, name="other", label="Other", image="x")
    good = Domain.create(name="api", type="public", port=8081, container=Container.create(application=other, worker="w1"))
    await manager.reconcile_worker("w1")
    last = hosts.files[("w1", f"{DYNAMIC}/domain-{bad.id}.yml")]

    Application.update(response_headers={"X-Note": value}).where(Application.id == container.application_id).execute()
    Domain.update(port=9000).where(Domain.id == good.id).execute()
    await manager.reconcile_worker("w1")

    assert hosts.files[("w1", f"{DYNAMIC}/domain-{bad.id}.yml")] == last
    assert hosts.route("w1", good) == fingerprint(good)
    view = state(manager, bad).view
    assert (view.status, view.reason) == ("error", "route") and "can't be sent" in view.error
    assert [(level, link) for level, _, link in notices()] == [("error", f"{MANAGER}/domains")]

    Application.update(response_headers={"X-Note": "fine"}).where(Application.id == container.application_id).execute()
    await manager.reconcile_worker("w1")
    assert hosts.route("w1", bad) == fingerprint(bad)
    assert Domains().route_error(bad.id, "w1", fingerprint(bad)) is None

  @pytest.mark.parametrize("env, said", [
      ("", "${app.V} in header X-V"), ("V=", "blank"), ("V=a\x07b", "can't be sent"),
      ("V={{nonce}}", "can't be sent"), ("V=caf\u00e9", "can't be sent"),
  ])
  async def test_a_header_whose_reference_gives_nothing_to_send_keeps_the_last_file(
          self, manager, public, hosts, notices, env, said):
    Application.update(response_headers={"X-V": "${app.V}"}, env="V=1").execute()
    await manager.reconcile_worker("w1")
    last = hosts.files[("w1", f"{DYNAMIC}/domain-{public.id}.yml")]
    assert '"X-V": "1"' in last

    Application.update(env=env).execute()
    await manager.reconcile_worker("w1")
    assert hosts.files[("w1", f"{DYNAMIC}/domain-{public.id}.yml")] == last
    view = state(manager, public).view
    assert (view.status, view.reason) == ("error", "route") and said in view.error
    assert len(notices()) == 1

    Application.update(env="V=1").execute()
    await manager.reconcile_worker("w1")
    assert state(manager, public).view.error is None

  @pytest.mark.parametrize("fails", [False, True])
  async def test_a_file_already_there_that_traefik_cannot_read_is_removed(self, manager, public, hosts, notices, fails):
    path = f"{DYNAMIC}/domain-{public.id}.yml"
    Application.update(response_headers={"X-Note": "{{nonce}}"}).execute()
    hosts.files[("w1", path)] = DomainConfig.capture(Domain.get_by_id(public.id), "example.test").route()
    if fails:
      hosts.fails = remove_unreadable_command(path)
      with pytest.raises(TaskFailed):
        await manager.reconcile_worker("w1")
    else:
      await manager.reconcile_worker("w1")
    assert (("w1", path) in hosts.files) is fails
    assert state(manager, public).view.status == "error"
    assert len(notices()) == (2 if fails else 1)

  async def test_route_write_failure_immediately_publishes_offline_in_same_pass_while_running(
          self, manager, container, hosts):
    domain = Domain.create(name="shop", type="public", port=8080, container=container, service="shop")
    Domains().record_dns(domain, dns_hash(domain), True)
    # Seed discovery with the endpoint previously online.
    hosts.files[("w1", f"{DYNAMIC}/_discovery-public-shop.yml")] = (
        "# sage-discovery 0123456789abcdef\nhttp:\n  middlewares:\n    x:\n      headers:\n"
        "        customResponseHeaders:\n          Sage-Endpoints: '\"shop.example.test\";online'\n")
    hosts.fails = f"w1:{DYNAMIC}/domain-{domain.id}.yml"

    manager.request_worker_reconcile("w1")
    await manager.run()

    # Even though reconcile_worker("w1") was running (syncing_since set) when discovery ran,
    # the recorded route error on w1 is NOT masked by syncing -> published online=?0 immediately!
    assert hosts.endpoints("w1", "_discovery-public-shop.yml") == '"shop.example.test";online=?0'
    assert manager.finished[-1] == ("apply_worker", "failed")

  async def test_failed_docker_network_connect_still_passes_listed_subnets_to_routes(
          self, manager, internal, project, hosts):
    app = Application.create(project=project, name="app", label="App", image="x")
    caller = Container.create(application=app, worker="w1")
    DomainCaller.create(domain=internal, application=app)
    hosts.networks["w1"] = [f"sage-{caller.id} {caller.id} 172.21.0.0/16, sage-{caller.id},"]
    hosts.fails = "docker network connect"

    with pytest.raises(TaskFailed):
      await manager.reconcile_worker("w1")

    assert Workers().networks("w1") == {caller.id: ("172.21.0.0/16",)}
    assert "ClientIP(`172.21.0.0/16`)" in hosts.files[("w1", f"{DYNAMIC}/domain-{internal.id}.yml")]

  async def test_adding_or_deleting_caller_container_on_w2_does_not_invalidate_w1_route_or_dns_proof(
          self, manager, internal, project, hosts):
    internal.service = "api"
    internal.save()
    app = Application.create(project=project, name="app", label="App", image="x")
    DomainCaller.create(domain=internal, application=app)
    Domains().record_dns(internal, dns_hash(internal), True)
    await manager.reconcile_worker("w1")
    w1_fp_before = hosts.route("w1", internal)
    assert state(manager, internal).view.status == "synced"
    assert hosts.endpoints("w1", "_discovery-internal-api.yml") == '"api.red.int.example.test";online'

    # Deploy a caller container on w2: w1's route fingerprint and DNS proof remain valid, and w1 stays online!
    remote = Container.create(application=app, worker="w2")
    manager.ready["w2"] = False
    assert fingerprint(internal) == w1_fp_before
    assert Domains().dns_conforms(internal.id, dns_hash(internal)) is True
    hosts.commands.clear()
    await manager.reconcile_worker("w1")
    assert not any(f"write {DYNAMIC}/domain-{internal.id}.yml" in cmd for _, cmd in hosts.commands)
    assert hosts.endpoints("w1", "_discovery-internal-api.yml") == '"api.red.int.example.test";online'

    # Delete the caller container on w2: w1 stays synced with zero rewrites!
    Container.delete().where(Container.id == remote.id).execute()
    assert state(manager, internal).view.status == "synced"

  @pytest.mark.parametrize("found, setup", [("unreachable", "succeeded"), ("unknown", "succeeded"), ("reachable", None),
                                            ("reachable", "refused"), ("reachable", "failed")])
  async def test_a_worker_not_reachable_and_set_up_is_not_written_to(self, manager, public, hosts, found, setup):
    hosts.found["w1"] = found
    Workers().record_setup("w1", setup)
    await manager.reconcile_worker("w1")
    assert hosts.commands == []

  async def test_domain_created_during_route_listing_is_not_removed_as_obsolete(self, manager, public, hosts):
    created = []

    def create():
      created.append(Domain.create(name="new", type="public", port=80, container=public.container))
      hosts.put("w1", created[0].id, "0" * 64)

    hosts.while_listing = create
    await manager.reconcile_worker("w1")
    assert f"domain-{created[0].id}.yml" in hosts.routes("w1")

  async def test_local_and_remote_callers_routes_converge_across_workers(self, manager, internal, project, hosts):
    app = Application.create(project=project, name="app", label="App", image="x")
    local, remote = (Container.create(application=app, worker=worker) for worker in ("w1", "w2"))
    DomainCaller.create(domain=internal, application=app)
    hosts.networks = {"w1": [f"sage-{local.id} {local.id} 172.21.0.0/16, sage-{local.id},traefik,"],
                      "w2": [f"sage-{remote.id} {remote.id} 172.31.0.0/16, sage-{remote.id},traefik,"]}
    manager.ready["w2"] = True
    Domains().record_dns(internal, dns_hash(internal), True)

    await manager.reconcile_worker("w1")
    await manager.reconcile_worker("w2")

    own = hosts.files[("w1", f"{DYNAMIC}/domain-{internal.id}.yml")]
    passthrough = hosts.files[("w2", f"{DYNAMIC}/domain-{internal.id}.yml")]
    assert "ClientIP(`172.21.0.0/16`)" in own and f'"domain_{internal.id}":' in own
    assert "ClientIP(`172.31.0.0/16`)" in passthrough and "100.64.0.2:443" in passthrough and '"passthrough": true' in passthrough
    assert state(manager, internal).view.status == "synced"


class TestStates:
  def test_already_synced_domain_does_not_flicker_to_syncing_when_unrelated_reconcile_runs(
          self, manager, public, internal, hosts, provider):
    Domains().record_route(public, "w1", RouteObservation("present", fingerprint(public)))
    Domains().record_dns(public, dns_hash(public), True)
    assert state(manager, public).view.status == "synced"
    assert state(manager, internal).view.status == "pending"

    manager.request_worker_reconcile("w1")
    manager.request_dns_reconcile()

    # public already conforms on both route and DNS -> stays synced (no flicker!).
    assert state(manager, public).view.status == "synced"
    # internal does not conform yet -> shows syncing!
    assert state(manager, internal).view.status == "syncing"

  def test_syncing_status_tracks_only_the_non_conforming_side(self, manager, public, hosts):
    Domains().record_route(public, "w1", RouteObservation("present", fingerprint(public)))
    # Route conforms, DNS is still unobserved: reconcile_worker alone must NOT mark it syncing.
    manager.request_worker_reconcile("w1")
    assert state(manager, public).view.status == "pending"
    # Queueing reconcile_dns marks it syncing because DNS is not conforming.
    manager.request_dns_reconcile()
    assert state(manager, public).view.status == "syncing"

  def test_queue_facts_notify_affected_domains_when_reconcile_starts_and_ends(self, manager, public, signals):
    signals.clear()
    manager.request_worker_reconcile("w1")
    assert (UpdateSource.DOMAINS, None) in signals and (UpdateSource.APPLICATION, "demo/web") in signals

  def test_reconcile_counts_by_key_not_params(self, manager, public, internal, application):
    other = Container.create(application=application, worker="w2")
    on_w2 = Domain.create(name="other", type="public", port=80, container=other)
    manager.available[other.id], manager.ready["w2"] = True, True

    async def noop(hostname):
      pass

    manager.add_task(task=noop, key=("reconcile_worker", "w1"), scopes={control_scope("w1")}, executor="main",
                     params={"hostname": "w2"})
    assert state(manager, public).view.status == "syncing" and state(manager, on_w2).view.status != "syncing"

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

  def test_the_domains_page_has_every_domain_and_every_container_one_can_link_to_with_its_state(
          self, manager, public, internal, application):
    other = Container.create(application=application, worker="w2")
    page = manager.domains_page()
    assert [domain["name"] for domain in page["domains"]] == ["api", "shop"]
    assert [(item["id"], item["worker"], item["view"]["headline"]) for item in page["containers"]] == [
        (public.container_id, {"hostname": "w1", "subdomain": "red"}, "active"),
        (other.id, {"hostname": "w2", "subdomain": "blue"}, "inactive")]
