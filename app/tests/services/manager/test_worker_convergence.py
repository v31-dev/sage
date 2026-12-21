import asyncio
import os
import shlex
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import config
from services.certs import Certs
from services.cloudflare import Cloudflare
from services.containers.placement import UNIT_PREFIX, list_volume_commands, networks_command, placement_scope, placement_unit
from services.db.models import Application, Container, Domain, DomainCaller, Instance, Project, Worker, WorkerEvent
from services.domains.config import routes_command
from services.manager.domains import DomainsMixin
from services.manager.lifecycle import LifecycleMixin
from services.manager.queue import SCOPES, TASK_NAMES, QueueMixin
from services.manager.workers import WorkersMixin
from services.tailscale import CommandError, Tailscale
from services.worker_reports import ContainerReading, HostReading, Snapshot, WorkerReports
from services.workers import commands
from services.workers.decisions import stack_services
from services.workers.rendering import (BUILD_UNIT, WORKER_UNIT, InfraInputs, firewall_fingerprint, infra_fingerprint, remove_edge_network_command,
                                        render_firewall, stack_scope, worker_network_unit, worker_scope)
from services.workers.state import Workers, is_workable
from tests.services.manager.test_containers import Worker as ShellWorker
from utils.common import list_units_command
from utils.executor import active_executor
from utils.logging import TaskFailed
from utils.queue import TaskQueue, _scope_conflict

HOME = "/opt/sage"


class Hosts:
  """The tailnet and the workers on it as convergence sees them: each worker's SSH fact and address, its files by path,
  the commands run on it, a command that fails (`fails`, a part of it) or fails while it may still run (`hangs`), the stack's
  services that run (`running`), the resolvers Docker recorded for its containers (`resolvers`, None for none recorded),
  its applications' networks (`networks`, a line each as Docker lists them) with Traefik's aliases on them
  (`traefik_aliases`), and the machines the tailnet listed (`listed`, hostname to address; None while not known)."""

  def __init__(self):
    self.found, self.addresses, self.files, self.fails, self.hangs = {}, {}, {}, None, None
    self.running, self.mem_total_kb = set(stack_services(False)), 979204
    self.edge_subnets, self.edge_network, self.resolvers = ["172.22.0.0/16"], True, "1.1.1.1 8.8.8.8"
    self.networks, self.traefik_aliases = [], []
    self.answering, self.boots, self.commands, self.forgotten, self.on_boot = set(), [], [], [], None
    self.listed, self.units = {}, {}

  def listed_peers(self):
    return None if self.listed is None else dict(self.listed)

  async def observe_workers(self, hostnames):
    pass

  async def retain(self, hostnames):
    for held in (self.found, self.addresses):
      for hostname in held.keys() - set(hostnames):
        del held[hostname]

  async def observe_worker(self, hostname):
    if hostname in self.answering:
      self.found[hostname] = "reachable"

  async def reachable(self, hostname):
    return hostname in self.answering

  async def forget(self, hostname):
    self.forgotten.append(hostname)

  def ssh(self, hostname):
    return self.found.get(hostname, "unobserved")

  def address(self, hostname):
    return self.addresses.get(hostname)

  def path(self, address):
    return None

  def ip(self):
    return "100.64.0.1"

  async def exec_command(self, hostname, command, timeout=300, unit=None, listing=False):
    self.commands.append(command)
    self.units[command] = unit
    if self.fails and self.fails in command:
      raise Exception(f"Error executing command on {hostname}: exit code 1")
    if self.hangs and self.hangs in command:
      raise CommandError(f"Error executing command on {hostname}: its connection was lost", running=unit is not None)
    if command == "cat /proc/sys/kernel/random/boot_id":
      boot = self.boots.pop(0) if len(self.boots) > 1 else self.boots[0]
      if self.on_boot:
        self.on_boot(boot)
      return 0, [boot]
    if command.startswith("rm -f "):
      for path in shlex.split(command)[2:]:
        if path != "--":
          self.files.pop(f"{hostname}:{path}", None)
      return 0, []
    if f"{HOME}/revisions" in command:
      prefix = f"{hostname}:{HOME}/revisions/"
      return 0, [f"{path[len(hostname) + 1:]}:{content}" for path, (content, _) in self.files.items() if path.startswith(prefix)]
    if command.startswith('cat "$(docker inspect -f '):
      return 0, ["nameserver 127.0.0.11", *([f"# ExtServers: [{self.resolvers}]"] if self.resolvers is not None else [])]
    if command.startswith("ids=$(docker network ls -q --filter label=sage.container)"):
      return 0, list(self.networks)
    if command.startswith("docker inspect -f '{{range $name, $network := .NetworkSettings.Networks}}"):
      return 0, list(self.traefik_aliases)
    if command.startswith("stat -c %g"):
      return 0, ["998"]
    if command.startswith("docker network inspect sage_edge >/dev/null 2>&1 || "):
      self.edge_network = True
      return 0, list(self.edge_subnets)
    if command.endswith(" /proc/meminfo"):
      return 0, [str(self.mem_total_kb)]
    if command == routes_command(f"{HOME}/traefik/dynamic"):
      prefix = f"{hostname}:{HOME}/traefik/dynamic/domain-"
      return 0, [f"{path[len(hostname) + 1:]}:{content.splitlines()[0]}" for path, (content, _) in self.files.items()
                 if path.startswith(prefix)]
    if command.startswith(f"cd {HOME} && find "):
      under = [path.split(f"{hostname}:{HOME}/", 1)[1] for path in self.files if path.startswith(f"{hostname}:{HOME}/")]
      return 0, sorted({"/".join(path.split("/")[:3]) for path in under
                        if path.startswith(("traefik/dynamic/", "traefik/certs/"))})
    if command.startswith("rm -rf -- "):
      for path in shlex.split(command)[3:]:
        for name in [name for name in self.files if name == f"{hostname}:{path}" or name.startswith(f"{hostname}:{path}/")]:
          del self.files[name]
    if command.endswith(" ps --services --status running"):
      return 0, ['time="2026-11-17T11:06:27Z" level=warning msg="a warning on stderr"', *sorted(self.running)]
    if " up -d --force-recreate --quiet-pull " in command:
      self.running |= set(command.split(" --quiet-pull ", 1)[1].split())
    if " rm -sf " in command:
      self.running -= set(command.split(" rm -sf ", 1)[1].split())
    return 0, []

  async def sync_file(self, hostname, src, dst, keys=None, formatter=None, timeout=120, mode=0o644):
    self.files[f"{hostname}:{dst}"] = (keys["CONTENT"], mode)

  def stack(self, hostname):
    """The stack's files on the worker, by path under its home."""
    return {path.split(f"{HOME}/", 1)[1]: file for path, file in self.files.items()
            if path.startswith(f"{hostname}:") and "/revisions/" not in path}

  def stamp(self, hostname, name):
    file = self.files.get(f"{hostname}:{HOME}/revisions/{name}")
    return file[0] if file else None


WORKER_PAGE, WORKERS_PAGE = "https://manager.core.example.test/workers/w1", "https://manager.core.example.test/workers"


class Provider:
  """Cloudflare as convergence uses it: the tunnels made and the worker records synced."""

  def __init__(self):
    self.domain, self._tunnel_id, self.records, self.tunnels = "example.test", "tunnel-platform", {}, []
    self.manager_hostname = "manager.core.example.test"

  get_tunnel_id = Cloudflare.get_tunnel_id
  _found = Cloudflare._found

  def tunnel(self, name):
    return None

  def worker_tunnel_name(self, hostname):
    return f"sage-{self.domain}-{hostname}"

  def create_tunnel(self, name):
    self.tunnels.append(name)
    return f"tunnel-{name}"

  def sync_worker_records(self, hostname, subdomain=None, ip=None):
    if subdomain is None and getattr(self, "keeps_records", False):
      raise Exception("the zone is locked")
    self.records[hostname] = (subdomain, ip)

  def get_tunnel_token(self, tunnel_id=None):
    return SimpleNamespace(token=f"token-{tunnel_id or self._tunnel_id}")

  def delete_tunnel(self, name):
    if getattr(self, "keeps_tunnels", False):
      raise Exception("the tunnel has connections")
    if name in self.tunnels:
      self.tunnels.remove(name)


class Catalog:
  """The certificates as worker setup sees them: whether each of the worker's covers its names (`covered`, by role),
  and whether the worker applied the current one, which is the proof `current` names for the role."""

  def __init__(self):
    self.covered = {"worker": True, "discovery": True}
    self.current = {"worker": "p1", "discovery": "p2"}

  def worker_state(self, hostname, subdomain, applied, template):
    return {role: {"covered": covered, "synced": covered and (applied or {}).get(role) == self.current[role]}
            for role, covered in self.covered.items()}


class Manager(WorkersMixin, DomainsMixin, LifecycleMixin, QueueMixin):
  def __init__(self):
    self.pool = ThreadPoolExecutor(max_workers=2)
    self.queue_facts = self.workers_queue_facts()
    self.worker_state = self.workers_state_fact()
    self.setup_failures, self.stack_repairs, self.removal_failures = {}, {}, {}
    self.applied, self.reconciled, self.discovered, self.renewals, self.distributions = [], 0, 0, 0, []
    self.forced, self.container_observations, self.build_discoveries = [], 0, []
    self.task_queue = TaskQueue(SCOPES, names=TASK_NAMES, executors={"main": self.pool}, record=lambda task, status: None, notify=self._queue_changed)

  def request_domain_applies(self, domain_ids):
    if ids := sorted(domain_ids):
      self.applied.append(ids)

  def request_domain_reconciliation(self):
    self.reconciled += 1

  def request_discovery(self, hostname=None, force=False):
    self.discovered += 1
    if force:
      self.forced.append(("discovery", hostname))

  def check_discovery_holds(self):
    pass

  def request_certificate_renewal(self):
    self.renewals += 1

  def request_certificate_distribution(self, hostname, force=False):
    if force:
      self.forced.append(("certificates", hostname))
    else:
      self.distributions.append(hostname)

  def request_container_observation(self):
    self.container_observations += 1

  def request_build_discovery(self, hostname):
    self.build_discoveries.append(hostname)


@pytest.fixture
def hosts(register, clock):
  return register(Tailscale, Hosts())


@pytest.fixture
def provider(register):
  return register(Cloudflare, Provider())


@pytest.fixture
def catalog(register):
  return register(Certs, Catalog())


@pytest.fixture
def manager(hosts, provider, catalog, monkeypatch):
  monkeypatch.setattr(config, "WORKER_HOME_DIR", HOME)
  manager = Manager()
  # The task bodies run here as the queue runs them, with their lane bound for what they offload.
  token = active_executor.set(manager.pool)
  yield manager
  active_executor.reset(token)
  manager.pool.shutdown(wait=False, cancel_futures=True)


@pytest.fixture
def worker(db, hosts):
  hosts.found["w1"], hosts.addresses["w1"] = "reachable", "100.64.0.2"
  return Worker.create(hostname="w1", subdomain="red")


@pytest.fixture
def monotonic(monkeypatch):
  import services.manager.workers as module
  clock = SimpleNamespace(now=1000.0)
  monkeypatch.setattr(module, "monotonic", lambda: clock.now)
  return clock


def fingerprint(address="100.64.0.2", edge_subnets=("172.22.0.0/16",), subdomain="red", builds=False):
  return infra_fingerprint(InfraInputs("w1", address, "100.64.0.1", "example.test", "tunnel-platform",
                                       "tunnel-sage-example.test-w1", config.VERSION, config.REPORT_INTERVAL_SECONDS,
                                       edge_subnets, subdomain, builds))


def events():
  return [(event.action, event.transition) for event in WorkerEvent.select().order_by(WorkerEvent.id)]


def requested(manager):
  return [(task["name"], task["key"], task["scopes"], task["quiet"]) for task in manager.task_queue.snapshot()["queued"]]


def report(hostname="w1", running=stack_services(False), at=datetime(2026, 1, 1, 9)):
  readings = {name: ContainerReading(name=name, status="running", image="", labels={}, exit_code=0, oom_killed=False, started_at=1,
                                     finished_at=None, health=None, cpu_percent=None, mem_bytes=None, net_rx_bytes=None,
                                     net_tx_bytes=None) for name in running}
  WorkerReports().accept(hostname, [Snapshot(at=at, host=HostReading(*([None] * 13)), containers=readings,
                                             traefik_reachable=True)])


class TestConvergence:
  async def test_a_new_worker_is_claimed_given_its_tunnel_and_record_and_its_stack_is_applied(
          self, manager, hosts, provider, worker, caplog):
    caplog.set_level("INFO")
    await manager.converge_worker("w1")
    assert hosts.stamp("w1", "owner") == f"{Instance.get().id} example.test"
    assert (provider.tunnels, provider.records) == (["sage-example.test-w1"], {"w1": ("red", "100.64.0.2")})
    stack = hosts.stack("w1")
    assert set(stack) == {"docker-compose.yml", ".env", "traefik/traefik.yml", "traefik/dynamic/config.yml",
                          "vector/config/vector.yml", "telegraf/telegraf.conf", "firewall/sage.nft",
                          "firewall/sage-firewall.service"}
    assert stack[".env"][1] == 0o600 and "TUNNEL_TOKEN=token-tunnel-sage-example.test-w1" in stack[".env"][0]
    assert "DOCKER_GID=998" in stack[".env"][0]
    assert hosts.stamp("w1", "infra") == fingerprint()
    assert hosts.stamp("w1", "firewall") == firewall_fingerprint(render_firewall((), HOME))
    assert (Workers().setup("w1"), Workers().setup_address("w1"), Workers().setup_platform_tunnel("w1")) == (
        "succeeded", "100.64.0.2", "tunnel-platform")
    assert events() == [("infrastructure", "admitted"), ("infrastructure", "succeeded")]
    assert WorkerEvent.get(action="infrastructure", transition="succeeded").reason is None
    steps = ["Claimed for this Sage.", "Its stack is out of date (changed): writing its files and restarting it.",
             "Firewall installed (changed).", "Set up at 100.64.0.2."]
    assert [message for message in caplog.messages if message in steps] == steps

  async def test_a_worker_whose_stamp_matches_only_gets_its_stack_started(self, manager, hosts, worker, caplog):
    caplog.set_level("INFO")
    await manager.converge_worker("w1")
    hosts.files = {path: file for path, file in hosts.files.items() if "/revisions/" in path}
    caplog.clear()
    await manager.converge_worker("w1")
    assert hosts.stack("w1") == {} and Workers().setup("w1") == "succeeded"
    assert "Claimed for this Sage." not in caplog.messages
    assert {"Its stack is up to date.", "Firewall up to date.", "Set up at 100.64.0.2."} <= set(caplog.messages)
    assert events() == [("infrastructure", "admitted"), ("infrastructure", "succeeded")]

  async def test_writing_the_stack_removes_what_an_older_version_left_in_traefiks_folders_before_it_starts(
          self, manager, hosts, worker):
    kept = ["traefik/dynamic/_discovery-internal-api.yml", "traefik/dynamic/_discovery-public-api.yml",
            "traefik/dynamic/certs.yml", "traefik/certs/managed/worker-0123456789abcdef.pem"]
    old = ["traefik/dynamic/shop-web-public-shop.yml", "traefik/certs/fullchain.pem", "traefik/certs/key.pem"]
    for path in (*kept, *old):
      hosts.files[f"w1:{HOME}/{path}"] = ("", 0o644)
    await manager.converge_worker("w1")
    assert set(kept) <= set(hosts.stack("w1")) and not set(old) & set(hosts.stack("w1"))
    removal = next(index for index, command in enumerate(hosts.commands) if command.startswith("rm -rf -- "))
    assert removal < next(index for index, command in enumerate(hosts.commands) if " up -d " in command)

  async def test_a_worker_whose_stamp_matches_keeps_what_is_in_traefiks_folders(self, manager, hosts, worker):
    await manager.converge_worker("w1")
    hosts.files[f"w1:{HOME}/traefik/dynamic/shop-web-public-shop.yml"] = ("", 0o644)
    await manager.converge_worker("w1")
    assert "traefik/dynamic/shop-web-public-shop.yml" in hosts.stack("w1")
    assert not any(command.startswith("rm -rf -- ") for command in hosts.commands)

  @pytest.mark.parametrize("force, mem_total_kb, limit", [(False, 979204, "444M"), (True, 979204, "444M"),
                                                          (False, 8 * 1024 * 1024, "7680M")])
  async def test_every_setup_caps_the_applications_slice_at_the_workers_memory_less_the_reserve(
          self, manager, hosts, worker, force, mem_total_kb, limit):
    await manager.converge_worker("w1")
    hosts.commands, hosts.mem_total_kb = [], mem_total_kb
    await manager.converge_worker("w1", force=force)
    assert [command for command in hosts.commands if command.startswith("systemctl set-property ")] == [
        f"systemctl set-property sage-apps.slice MemoryMax={limit}"]

  @pytest.mark.parametrize("force", [False, True])
  async def test_every_setup_turns_off_tailscales_masquerade_of_what_it_forwards(self, manager, hosts, worker, force):
    await manager.converge_worker("w1")
    hosts.commands = []
    await manager.converge_worker("w1", force=force)
    assert [command for command in hosts.commands if command.startswith("tailscale ")] == [
        "tailscale set --snat-subnet-routes=false"]

  @pytest.mark.parametrize("force", [False, True])
  async def test_every_setup_loads_the_firewall_again(self, manager, hosts, worker, force):
    await manager.converge_worker("w1")
    hosts.commands = []
    await manager.converge_worker("w1", force=force)
    assert [command for command in hosts.commands if command.startswith("systemctl restart ")] == [
        "systemctl restart sage-firewall.service"]

  async def test_a_private_resolver_gets_its_dns_through_and_a_new_one_installs_the_firewall_again(
          self, manager, hosts, worker):
    hosts.resolvers = "10.0.0.2 1.1.1.1"
    await manager.converge_worker("w1")
    assert hosts.stamp("w1", "firewall") == firewall_fingerprint(render_firewall(("10.0.0.2",), HOME))
    assert "elements = { 10.0.0.2 }" in hosts.stack("w1")["firewall/sage.nft"][0]
    hosts.files, hosts.resolvers = {path: file for path, file in hosts.files.items() if "/revisions/" in path}, "host(127.0.0.53)"
    await manager.converge_worker("w1")
    assert set(hosts.stack("w1")) == {"firewall/sage.nft", "firewall/sage-firewall.service"}
    assert hosts.stamp("w1", "firewall") == firewall_fingerprint(render_firewall((), HOME))

  @pytest.mark.parametrize("fails, resolvers", [("systemctl restart sage-firewall", "1.1.1.1"), (None, None)],
                           ids=["the-table-does-not-load", "docker-recorded-no-resolvers"])
  async def test_a_worker_whose_firewall_cannot_be_applied_is_not_set_up(self, manager, hosts, worker, notices, fails,
                                                                         resolvers):
    hosts.fails, hosts.resolvers = fails, resolvers
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert Workers().setup("w1") == "failed"

  async def test_force_applies_whatever_the_stamp_says(self, manager, hosts, worker, caplog):
    caplog.set_level("INFO")
    await manager.converge_worker("w1")
    hosts.files = {path: file for path, file in hosts.files.items() if "/revisions/" in path}
    caplog.clear()
    await manager.converge_worker("w1", force=True)
    assert len(hosts.stack("w1")) == 8
    assert {"Its stack is out of date (forced): writing its files and restarting it.", "Firewall installed (forced).",
            "Resync: its certificates, its Domains' routes and its discovery files are written again."} <= set(caplog.messages)
    assert [transition for _, transition in events()] == ["admitted", "succeeded"] * 2

  def test_the_resync_request_forces_its_convergence_and_an_unknown_worker_is_refused(self, manager, worker):
    manager.request_resync("w1")
    assert [(name, key) for name, key, *_ in requested(manager)] == [("converge_worker", ["converge_worker", "w1", "force"])]
    with pytest.raises(LookupError, match="Worker not found."):
      manager.request_resync("w2")

  async def test_a_resync_writes_again_its_certificates_its_domains_routes_and_its_discovery(
          self, manager, hosts, worker, application):
    hosts.files[f"w1:{HOME}/revisions/certs"] = ('{"discovery": "p2", "worker": "old"}', 0o644)
    here = Container.create(application=application, worker="w1")
    routed = sorted(Domain.create(name=name, type=type, port=80, container=container, namespace_worker=namespace).id
                    for name, type, container, namespace in (("shop", "public", here, None), ("api", "internal", here, "w1")))
    Worker.create(hostname="w2", subdomain="blue")
    Domain.create(name="other", type="public", port=80, container=Container.create(application=application, worker="w2"))
    await manager.converge_worker("w1", force=True)
    assert sorted(manager.forced) == [("certificates", "w1"), ("discovery", "w1")]
    assert (manager.applied, manager.distributions, manager.renewals) == ([routed], [], 0)

  async def test_a_resync_of_a_worker_not_covered_renews_and_still_writes_what_is_valid(self, manager, hosts, worker, catalog):
    catalog.covered["worker"] = False
    await manager.converge_worker("w1", force=True)
    assert manager.renewals == 1 and ("certificates", "w1") in manager.forced

  async def test_a_setup_that_is_not_a_resync_writes_nothing_again(self, manager, hosts, worker, application):
    Domain.create(name="shop", type="public", port=80, container=Container.create(application=application, worker="w1"))
    await manager.converge_worker("w1")
    assert (manager.forced, manager.applied) == ([], [])

  async def test_a_failed_resync_writes_nothing_else_again(self, manager, hosts, worker):
    hosts.fails = "up -d --wait"
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1", force=True)
    assert manager.forced == []

  async def test_a_new_address_applies_again(self, manager, hosts, worker):
    await manager.converge_worker("w1")
    hosts.addresses["w1"] = "100.64.0.9"
    await manager.converge_worker("w1")
    assert hosts.stamp("w1", "infra") == fingerprint("100.64.0.9") and "TS_IP=100.64.0.9" in hosts.stack("w1")[".env"][0]

  async def test_traefik_trusts_the_edge_networks_subnet_and_a_new_one_applies_again(self, manager, hosts, worker):
    await manager.converge_worker("w1")
    assert 'trustedIPs: ["172.22.0.0/16"]' in hosts.stack("w1")["traefik/traefik.yml"][0]
    hosts.files = {path: file for path, file in hosts.files.items() if "/revisions/" in path}
    hosts.edge_subnets = ['time="2026-11-18T10:00:00Z" level=warning msg="a warning on stderr"', "172.25.0.0/16"]
    await manager.converge_worker("w1")
    assert hosts.stamp("w1", "infra") == fingerprint(edge_subnets=("172.25.0.0/16",))
    assert 'trustedIPs: ["172.25.0.0/16"]' in hosts.stack("w1")["traefik/traefik.yml"][0]

  async def test_a_worker_without_an_edge_subnet_is_not_set_up(self, manager, hosts, worker):
    hosts.edge_subnets = []
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert (Workers().setup("w1"), hosts.stamp("w1", "infra"), hosts.stack("w1")) == ("failed", None, {})

  @pytest.mark.parametrize("problem", ["unreadable", "empty", "broken directory"])
  async def test_inconclusive_ownership_blocks_setup(self, manager, hosts, provider, worker, tmp_path, monkeypatch, problem):
    shell = ShellWorker(tmp_path)
    home = tmp_path / "home"
    monkeypatch.setattr(config, "WORKER_HOME_DIR", str(home))
    stamps = home / "revisions"
    stamps.mkdir(parents=True)
    (stamps / "infra").write_text("old")
    if problem == "broken directory":
      stamps.rename(home / "old")
      stamps.symlink_to(home / "missing")
    elif problem == "unreadable":
      (stamps / "owner").mkdir()
    else:
      (stamps / "owner").touch()

    async def read(hostname, command, timeout, listing=False, unit=None):
      if not listing:
        pytest.fail(f"Setup ran {command} without establishing ownership")
      return await shell.exec_command(hostname, command, timeout, listing=listing)

    monkeypatch.setattr(hosts, "exec_command", read)
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert (Workers().setup("w1"), hosts.files, provider.tunnels) == ("failed", {}, [])

  async def test_another_sages_worker_is_refused_and_left_as_it_is(self, manager, hosts, provider, worker):
    hosts.files[f"w1:{HOME}/revisions/owner"] = ("ffffffffffffffff other.test", 0o644)
    await manager.converge_worker("w1")
    await manager.converge_worker("w1")
    assert (hosts.stack("w1"), provider.tunnels, hosts.stamp("w1", "owner")) == ({}, [], "ffffffffffffffff other.test")
    assert Workers().setup("w1") == "refused" and Workers().setup_platform_tunnel("w1") == "tunnel-platform" and "w1" in manager.setup_failures
    assert events() == [("ownership", "rejected")]

  async def test_a_setup_that_fails_records_it_and_writes_no_stamp(self, manager, hosts, worker, notices):
    hosts.fails = "up -d --wait"
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert notices() == [("error", "Worker w1 could not be set up: Error executing command on w1: exit code 1", WORKER_PAGE)]
    assert (Workers().setup("w1"), Workers().setup_platform_tunnel("w1"), hosts.stamp("w1", "infra")) == (
        "failed", "tunnel-platform", None)
    assert "w1" in manager.setup_failures
    assert events() == [("infrastructure", "admitted"), ("infrastructure", "failed")]

  @pytest.mark.parametrize("fails", ["up -d --wait", "restart traefik", "restart telegraf"])
  async def test_an_essential_service_that_cannot_start_or_restart_fails_the_setup_before_the_others_are_touched(
          self, manager, hosts, worker, fails):
    hosts.fails = fails
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert (Workers().setup("w1"), hosts.stamp("w1", "infra")) == ("failed", None)
    assert events() == [("infrastructure", "admitted"), ("infrastructure", "failed")]
    assert not any(" vector" in command for command in hosts.commands)

  async def test_a_service_that_is_not_essential_and_cannot_start_is_removed_and_the_setup_still_succeeds(
          self, manager, hosts, worker, caplog):
    hosts.fails = "--force-recreate --quiet-pull vector"
    await manager.converge_worker("w1")
    assert (Workers().setup("w1"), hosts.stamp("w1", "infra")) == ("succeeded", fingerprint())
    assert hosts.running == set(stack_services(False)) - {"vector"}
    assert events() == [("infrastructure", "admitted"), ("infrastructure", "succeeded")]
    assert WorkerEvent.get(action="infrastructure", transition="succeeded").reason == {"failed": ["vector"]}
    assert [record.getMessage() for record in caplog.records if record.levelname == "WARNING"] == [
        "Removing vector, which could not be started: Error executing command on w1: exit code 1"]

  async def test_a_service_that_is_not_essential_whose_removal_fails_too_fails_the_setup(self, manager, hosts, worker):
    hosts.fails = " vector"
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert (Workers().setup("w1"), hosts.stamp("w1", "infra")) == ("failed", None)
    assert events() == [("infrastructure", "admitted"), ("infrastructure", "failed")]

  async def test_a_service_that_is_not_essential_whose_command_may_still_run_fails_the_setup_and_is_not_removed(
          self, manager, hosts, worker):
    hosts.hangs = "--force-recreate --quiet-pull vector"
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert (Workers().setup("w1"), hosts.stamp("w1", "infra")) == ("failed", None)
    assert not any(" rm -sf " in command for command in hosts.commands)

  async def test_a_service_that_is_not_essential_and_cannot_start_leaves_a_setup_of_a_stack_up_to_date_succeeded(
          self, manager, hosts, worker):
    await manager.converge_worker("w1")
    hosts.running -= {"vector"}
    hosts.fails = "--force-recreate --quiet-pull vector"
    await manager.converge_worker("w1")
    assert Workers().setup("w1") == "succeeded" and "vector" not in hosts.running

  async def test_a_success_clears_the_failure(self, manager, hosts, worker):
    manager.setup_failures["w1"] = 1.0
    await manager.converge_worker("w1")
    assert "w1" not in manager.setup_failures

  async def test_a_worker_that_does_not_answer_is_not_set_up(self, manager, hosts, worker):
    hosts.found["w1"] = "unreachable"
    await manager.converge_worker("w1")
    assert hosts.files == {} and Workers().setup("w1") is None
    assert manager.reconciled == 0

  async def test_once_it_is_set_up_the_pass_over_the_domains_is_asked_for(self, manager, hosts, worker):
    await manager.converge_worker("w1")
    assert manager.reconciled == 1

  async def test_a_worker_that_applied_the_current_certificates_asks_for_neither_renewal_nor_copy(self, manager, hosts, worker):
    hosts.files[f"w1:{HOME}/revisions/certs"] = ('{"discovery": "p2", "worker": "p1"}', 0o644)
    await manager.converge_worker("w1")
    assert Workers().certificates("w1") == {"discovery": "p2", "worker": "p1"}
    assert (manager.renewals, manager.distributions) == (0, [])

  @pytest.mark.parametrize("stamp", [None, '{"discovery": "p2", "worker": "old"}', "not json"])
  async def test_a_worker_that_did_not_apply_them_gets_its_copy(self, manager, hosts, worker, stamp):
    if stamp is not None:
      hosts.files[f"w1:{HOME}/revisions/certs"] = (stamp, 0o644)
    await manager.converge_worker("w1")
    assert (manager.renewals, manager.distributions) == (0, ["w1"])

  @pytest.mark.parametrize("role", ["worker", "discovery"])
  async def test_a_certificate_that_does_not_cover_its_names_is_renewed(self, manager, hosts, worker, catalog, role):
    catalog.covered[role] = False
    await manager.converge_worker("w1")
    assert (manager.renewals, manager.distributions) == (1, [])

  async def test_a_setup_that_fails_or_is_refused_asks_for_no_pass(self, manager, hosts, worker):
    hosts.fails = "up -d --wait"
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    hosts.fails, hosts.files = None, {f"w1:{HOME}/revisions/owner": ("ffffffffffffffff other.test", 0o644)}
    await manager.converge_worker("w1")
    assert manager.reconciled == 0


class TestRoutesLeftBehind:
  @pytest.fixture
  def routed(self, hosts, worker, application):
    """A Domain bound to w1 and one moved to w2, each with a routing file on w1, and the file of a Domain gone."""
    other = Worker.create(hostname="w2", subdomain="blue")
    here = Domain.create(name="shop", type="public", port=80, container=Container.create(application=application, worker=worker))
    moved = Domain.create(name="api", type="public", port=80, container=Container.create(application=application, worker=other))
    gone = "0123456789abcdef"
    for domain_id in (here.id, moved.id, gone):
      hosts.files[f"w1:{HOME}/traefik/dynamic/domain-{domain_id}.yml"] = (f"# sage-domain {domain_id} {'0' * 64}\n", 0o644)
    return here, moved, gone

  def left(self, hosts):
    return sorted(path.rsplit("/", 1)[1] for path in hosts.files if "/traefik/dynamic/domain-" in path)

  async def test_a_returning_worker_loses_the_routes_of_domains_gone_or_bound_elsewhere(self, manager, hosts, routed):
    here, _, _ = routed
    await manager.converge_worker("w1")
    assert self.left(hosts) == [f"domain-{here.id}.yml"]

  async def test_they_are_removed_before_the_stack_starts_in_one_command(self, manager, hosts, routed):
    _, moved, gone = routed
    await manager.converge_worker("w1")
    removal = next(index for index, command in enumerate(hosts.commands) if command.startswith("rm -f "))
    assert hosts.commands[removal] == "rm -f -- " + " ".join(
        f"{HOME}/traefik/dynamic/domain-{domain_id}.yml" for domain_id in sorted((moved.id, gone)))
    assert removal < next(index for index, command in enumerate(hosts.commands) if " up -d " in command)

  async def test_a_removal_that_fails_fails_the_setup(self, manager, hosts, routed):
    hosts.fails = "rm -f"
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert Workers().setup("w1") == "failed" and len(self.left(hosts)) == 3

  async def test_another_sages_worker_keeps_its_routes(self, manager, hosts, routed):
    hosts.files[f"w1:{HOME}/revisions/owner"] = ("ffffffffffffffff other.test", 0o644)
    await manager.converge_worker("w1")
    assert len(self.left(hosts)) == 3


class TestStackRepair:
  @pytest.mark.parametrize("stopped, recorded", [({"telegraf"}, [("repair", "succeeded")]), (set(), [])])
  async def test_a_repair_is_recorded_and_noticed_when_it_started_something(self, manager, hosts, worker, stopped, recorded, notices):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    hosts.running -= stopped
    await manager.repair_worker_stack("w1")
    assert events() == recorded
    assert notices() == [("warning", "Worker w1: restarted telegraf.", WORKER_PAGE)] * bool(stopped)

  async def test_a_repair_names_the_services_it_started_and_those_it_could_not(self, manager, hosts, worker, notices, caplog):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    hosts.running -= {"telegraf", "vector"}
    hosts.fails = "--force-recreate --quiet-pull vector"
    await manager.repair_worker_stack("w1")
    assert events() == [("repair", "succeeded")]
    assert WorkerEvent.get(action="repair").reason == {"started": ["telegraf"], "failed": ["vector"]}
    assert notices() == [("warning", "Worker w1: restarted telegraf; could not restart vector.", WORKER_PAGE)]
    assert hosts.running == set(stack_services(False)) - {"vector"}
    assert [record.getMessage() for record in caplog.records if record.name == "services.manager.workers" and record.levelname == "WARNING"] == [
        "Could not start vector: Error executing command on w1: exit code 1"]

  async def test_a_repair_succeeds_when_only_a_service_that_is_not_essential_could_not_be_started(self, manager, hosts, worker, notices):
    Workers().record_setup("w1", "succeeded", "100.64.0.2", edge_subnets=("172.22.0.0/16",))
    hosts.running -= {"vector"}
    hosts.fails = "--force-recreate --quiet-pull vector"
    await manager.repair_worker_stack("w1")
    assert events() == [("repair", "succeeded")]
    assert WorkerEvent.get(action="repair").reason == {"started": [], "failed": ["vector"]}
    assert notices() == [("warning", "Worker w1: could not restart vector.", WORKER_PAGE)]
    assert requested(manager) == [("sync_traefik_networks", ["sync_traefik_networks", "w1"], ["worker:w1:stack"], False)]

  async def test_a_repair_fails_when_an_essential_service_cannot_be_started_and_leaves_the_others_alone(
          self, manager, hosts, worker, notices):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    hosts.running -= {"telegraf", "vector"}
    hosts.fails = "--force-recreate --quiet-pull telegraf"
    with pytest.raises(Exception, match="exit code 1"):
      await manager.repair_worker_stack("w1")
    assert (events(), notices(), requested(manager)) == ([], [], [])
    assert not any(" vector" in command for command in hosts.commands)

  async def test_a_repair_starts_the_essential_services_before_the_others(self, manager, hosts, worker):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    hosts.running -= {"vector", "telegraf"}
    await manager.repair_worker_stack("w1")
    assert [command.split(" --quiet-pull ", 1)[1] for command in hosts.commands if " up -d " in command] == ["telegraf", "vector"]

  async def test_a_service_that_is_not_essential_whose_command_may_still_run_fails_the_repair(self, manager, hosts, worker, notices):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    hosts.running -= {"telegraf", "vector"}
    hosts.hangs = "--force-recreate --quiet-pull vector"
    with pytest.raises(CommandError) as error:
      await manager.repair_worker_stack("w1")
    assert error.value.running and (events(), notices(), requested(manager)) == ([], [], [])

  async def test_a_repair_recreates_only_the_services_that_are_not_running(self, manager, hosts, worker, caplog):
    caplog.set_level("INFO")
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    hosts.running -= {"telegraf", "cloudflared"}
    await manager.repair_worker_stack("w1")
    assert "Started the stopped parts of its stack: telegraf, cloudflared." in caplog.messages
    assert [command.split(" --quiet-pull ", 1)[1] for command in hosts.commands if " up -d " in command] == ["telegraf cloudflared"]
    assert hosts.running == set(stack_services(False))

  async def test_a_repair_that_had_to_create_the_edge_network_starts_the_stack_then_asks_for_the_workers_setup(
          self, manager, hosts, worker):
    Workers().record_setup("w1", "succeeded", "100.64.0.2", edge_subnets=("172.22.0.0/16",))
    hosts.running -= {"traefik", "cloudflared", "cloudflared-discovery"}
    hosts.edge_network = False
    hosts.edge_subnets = ["172.25.0.0/16"]
    await manager.repair_worker_stack("w1")
    assert hosts.edge_network and hosts.running == set(stack_services(False))
    assert Workers().setup("w1") == "succeeded"
    assert requested(manager) == [("sync_traefik_networks", ["sync_traefik_networks", "w1"], ["worker:w1:stack"], False),
                                  ("converge_worker", ["converge_worker", "w1"], ["worker:w1"], False)]

  async def test_a_repair_whose_edge_subnet_changed_still_converges_after_refusal_without_dropping_setup(
          self, manager, hosts, worker):
    Worker.create(hostname="w2", subdomain="w2")
    hosts.found["w2"], hosts.addresses["w2"] = "reachable", "100.64.0.3"
    Workers().record_setup("w1", "succeeded", "100.64.0.2", "tunnel-platform", subdomain="red", builds=False,
                           edge_subnets=("172.22.0.0/16",))
    Workers().record_setup("w2", "succeeded", "100.64.0.3", "tunnel-platform", subdomain="w2", builds=False,
                           edge_subnets=("172.22.0.0/16",))
    hosts.edge_network = False
    hosts.edge_subnets = ["172.25.0.0/16"]
    manager.add_restore(task=asyncio.sleep, name="restore_platform", executor="main", params={"delay": 0})
    await manager.repair_worker_stack("w1")
    assert (Workers().setup("w1"), Workers().setup("w2")) == ("succeeded", "succeeded")
    manager.end_restore()
    await manager.observe_workers()
    assert [name for name, key, *_ in requested(manager) if key == ["converge_worker", "w1"]] == ["converge_worker"]
    assert [name for name, key, *_ in requested(manager) if key == ["converge_worker", "w2"]] == []

  async def test_a_failed_repair_after_edge_network_subnet_change_still_converges_traefik(
          self, manager, hosts, worker):
    await manager.converge_worker("w1")
    assert '"172.22.0.0/16"' in hosts.stack("w1")["traefik/traefik.yml"][0]
    hosts.edge_network = False
    hosts.edge_subnets = ["172.25.0.0/16"]
    hosts.running -= {"traefik"}
    hosts.fails = "--force-recreate --quiet-pull traefik"
    with pytest.raises(Exception, match="exit code 1"):
      await manager.repair_worker_stack("w1")
    hosts.fails = None
    await manager.repair_worker_stack("w1")
    assert [name for name, *_ in requested(manager)] == ["sync_traefik_networks", "converge_worker"]
    manager.task_queue.cancel(scope="worker")
    await manager.observe_workers()
    assert requested(manager) == [("converge_worker", ["converge_worker", "w1"], ["worker:w1"], False)]
    await manager.converge_worker("w1")
    assert '"172.25.0.0/16"' in hosts.stack("w1")["traefik/traefik.yml"][0]

  async def test_a_repair_whose_edge_network_is_there_asks_for_no_setup(self, manager, hosts, worker):
    Workers().record_setup("w1", "succeeded", "100.64.0.2", edge_subnets=("172.22.0.0/16",))
    hosts.running -= {"traefik"}
    await manager.repair_worker_stack("w1")
    assert requested(manager) == [("sync_traefik_networks", ["sync_traefik_networks", "w1"], ["worker:w1:stack"], False)]

  async def test_a_repair_with_every_service_running_starts_nothing_and_records_nothing(self, manager, hosts, worker, notices, caplog):
    caplog.set_level("INFO")
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    await manager.repair_worker_stack("w1")
    assert not any(" up -d " in command for command in hosts.commands)
    assert (events(), notices()) == ([], [])
    assert "Worker w1's stack has nothing to start." in caplog.messages

  @pytest.mark.parametrize("found, setup", [("unreachable", "succeeded"), ("reachable", None), ("reachable", "failed")])
  async def test_a_worker_no_longer_reachable_and_set_up_by_the_time_it_runs_is_left_alone(
          self, manager, hosts, worker, found, setup, notices):
    hosts.found["w1"] = found
    Workers().record_setup("w1", setup)
    await manager.repair_worker_stack("w1")
    assert (hosts.commands, events(), notices()) == ([], [], [])


class TestTraefikNetworks:
  GONE = "0123456789abcdef"

  @pytest.fixture
  def placed(self, hosts, worker, application):
    """A container on w1 whose network Traefik is not on, and the network of a container gone that only Traefik is on."""
    container = Container.create(application=application, worker=worker)
    hosts.networks = [f"sage-{container.id} {container.id} 172.21.0.0/16, sage-{container.id},",
                      f"sage-{self.GONE} {self.GONE} 172.22.0.0/16, traefik,"]
    return container

  def changes(self, hosts):
    return [command for command in hosts.commands if "docker network connect " in command or "docker network rm " in command]

  async def test_setup_attaches_traefik_to_its_containers_networks_and_removes_those_of_containers_gone(
          self, manager, hosts, placed):
    await manager.converge_worker("w1")
    attached, removed = self.changes(hosts)
    assert f"docker network connect sage-{placed.id} traefik" in attached and hosts.units[attached] == worker_network_unit(placed.id)
    assert f"docker network rm sage-{self.GONE}" in removed and hosts.units[removed] == worker_network_unit(self.GONE)

  async def test_a_stack_repair_asks_for_the_check_once_the_stack_runs_and_changes_no_network_itself(self, manager, hosts, placed):
    Workers().record_setup("w1", "succeeded", "100.64.0.2", edge_subnets=("172.22.0.0/16",))
    hosts.running -= {"traefik"}
    await manager.repair_worker_stack("w1")
    assert any(" up -d " in command for command in hosts.commands) and self.changes(hosts) == []
    assert requested(manager) == [("sync_traefik_networks", ["sync_traefik_networks", "w1"], ["worker:w1:stack"], False)]

  @pytest.fixture
  def other(self, hosts, worker, application, placed):
    """A container of another application on w1 whose network Traefik is not on either."""
    container = Container.create(application=Application.create(project=application.project, name="pg", label="PG", image="postgres"),
                                 worker=worker)
    hosts.networks.append(f"sage-{container.id} {container.id} 172.23.0.0/16, sage-{container.id},")
    return container

  async def test_the_check_queues_the_change_of_every_network_due_holding_them(
          self, manager, hosts, placed, other, caplog):
    caplog.set_level("INFO")
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    await manager.sync_traefik_networks("w1")
    assert "3 networks wait for their containers: their change is requested." in caplog.messages
    assert self.changes(hosts) == []
    ((task,),) = [manager.task_queue.snapshot()["queued"]]
    assert (task["name"], task["key"], set(task["scopes"]), task["params"], task["quiet"]) == (
        "attach_traefik_networks", ["attach_traefik_networks", "w1"],
        {stack_scope("w1"), placement_scope("w1", placed.id), placement_scope("w1", other.id),
         placement_scope("w1", self.GONE)},
        {"hostname": "w1", "container_ids": sorted([placed.id, other.id, self.GONE])}, False)

  async def test_the_check_with_nothing_to_change_queues_nothing(self, manager, hosts, worker, application, caplog):
    caplog.set_level("INFO")
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    container = Container.create(application=application, worker=worker)
    hosts.networks = [f"sage-{container.id} {container.id} 172.21.0.0/16, sage-{container.id},traefik,"]
    await manager.sync_traefik_networks("w1")
    assert (self.changes(hosts), requested(manager)) == ([], [])
    assert "Traefik's networks need no change." in caplog.messages

  async def test_the_change_touches_only_the_networks_it_holds_and_asks_for_the_check_for_the_rest(
          self, manager, hosts, placed, other):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    await manager.attach_traefik_networks("w1", [placed.id])
    (attached,) = self.changes(hosts)
    assert f"docker network connect sage-{placed.id} traefik" in attached
    assert f"sage-{other.id}" not in attached and f"sage-{self.GONE}" not in attached
    assert hosts.units[attached] == worker_network_unit(placed.id)
    assert requested(manager) == [("sync_traefik_networks", ["sync_traefik_networks", "w1"], ["worker:w1:stack"], False)]

  async def test_each_network_change_runs_in_its_own_containers_network_unit(self, manager, hosts, placed, other):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    await manager.attach_traefik_networks("w1", [placed.id, other.id, self.GONE])
    by_unit = {hosts.units[command]: command for command in self.changes(hosts)}
    assert set(by_unit) == {worker_network_unit(placed.id), worker_network_unit(other.id), worker_network_unit(self.GONE)}
    assert f"docker network connect sage-{placed.id} traefik" in by_unit[worker_network_unit(placed.id)]
    assert f"docker network connect sage-{other.id} traefik" in by_unit[worker_network_unit(other.id)]
    assert f"docker network rm sage-{self.GONE}" in by_unit[worker_network_unit(self.GONE)]

  async def test_the_change_stops_the_leftovers_of_each_container_it_holds_before_touching_a_network(
          self, manager, hosts, placed, other):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    await manager.attach_traefik_networks("w1", [placed.id, other.id])
    first_network = next(index for index, command in enumerate(hosts.commands) if "docker network" in command
                         or command == networks_command())
    for container in (placed, other):
      assert list_units_command(f"{placement_unit(container.id)}-*.service") in hosts.commands[:first_network]
      assert list_units_command(f"{worker_network_unit(container.id)}-*.service") in hosts.commands[:first_network]
      assert list_volume_commands(container.id) in hosts.commands[:first_network]

  async def test_the_change_whose_container_leftovers_cannot_be_stopped_changes_no_network(self, manager, hosts, placed):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    hosts.fails = list_volume_commands(placed.id)
    with pytest.raises(CommandError) as error:
      await manager.attach_traefik_networks("w1", [placed.id])
    assert error.value.running and hosts.commands[-1] == list_volume_commands(placed.id)

  async def test_the_change_holding_every_network_due_asks_for_nothing_more(self, manager, hosts, placed, other):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    await manager.attach_traefik_networks("w1", [placed.id, other.id, self.GONE])
    assert requested(manager) == []

  async def test_the_change_on_a_worker_not_set_up_does_nothing(self, manager, hosts, placed):
    await manager.attach_traefik_networks("w1", [placed.id])
    assert hosts.commands == []

  async def test_the_change_never_runs_beside_a_delete_of_a_container_it_holds(self, manager, hosts, placed):
    """On the real queue, with the scopes the check requested: a Delete running holds the change back until it ends,
    and a change running holds a Delete back."""
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    await manager.sync_traefik_networks("w1")
    ((change,),) = [manager.task_queue.snapshot()["queued"]]
    for first in ("delete", "attach_traefik_networks"):
      started, release = [], asyncio.Event()
      queue = TaskQueue(SCOPES, {"main": manager.pool}, names=TASK_NAMES)

      def body(name):
        async def run(**_):
          started.append(name)
          await release.wait()
        return run

      requests = {"delete": (("delete", placed.id), {placement_scope("w1", placed.id)}),
                  "attach_traefik_networks": (tuple(change["key"]), set(change["scopes"]))}
      for name in (first, *(other for other in requests if other != first)):
        key, scopes = requests[name]
        queue.add_task(task=body(name), key=key, name=name, scopes=scopes, executor="main")
      queue.dispatch_tick()
      await asyncio.sleep(0)
      assert started == [first]
      release.set()
      for _ in range(5):
        await asyncio.sleep(0)
      queue.dispatch_tick()
      await asyncio.sleep(0)
      assert len(started) == 2

  async def test_the_change_never_runs_beside_orphan_cleanup_of_a_container_it_removes(self, manager, hosts, placed):
    """On the real queue, with the scopes the check requested: an orphan cleanup running holds the change back until it
    ends, and a change running holds the orphan cleanup back."""
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    await manager.sync_traefik_networks("w1")
    ((change,),) = [manager.task_queue.snapshot()["queued"]]
    for first in ("cleanup_orphan", "attach_traefik_networks"):
      started, release = [], asyncio.Event()
      queue = TaskQueue(SCOPES, {"main": manager.pool}, names=TASK_NAMES)

      def body(name):
        async def run(**_):
          started.append(name)
          await release.wait()
        return run

      requests = {"cleanup_orphan": (("cleanup_orphan", "w1", self.GONE), {placement_scope("w1", self.GONE)}),
                  "attach_traefik_networks": (tuple(change["key"]), set(change["scopes"]))}
      for name in (first, *(other for other in requests if other != first)):
        key, scopes = requests[name]
        queue.add_task(task=body(name), key=key, name=name, scopes=scopes, executor="main")
      queue.dispatch_tick()
      await asyncio.sleep(0)
      assert started == [first]
      release.set()
      for _ in range(5):
        await asyncio.sleep(0)
      queue.dispatch_tick()
      await asyncio.sleep(0)
      assert len(started) == 2

  async def test_with_nothing_to_change_nothing_is_run(self, manager, hosts, worker, application):
    container = Container.create(application=application, worker=worker)
    hosts.networks = [f"sage-{container.id} {container.id} 172.21.0.0/16, sage-{container.id},traefik,"]
    await manager.converge_worker("w1")
    assert self.changes(hosts) == []

  async def test_the_task_on_a_worker_not_set_up_does_nothing(self, manager, hosts, placed):
    await manager.sync_traefik_networks("w1")
    assert hosts.commands == []

  async def test_a_network_that_cannot_be_changed_fails_the_setup(self, manager, hosts, placed):
    hosts.fails = "docker network connect "
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert Workers().setup("w1") == "failed"

  async def test_traefik_joins_a_network_under_the_names_its_application_may_call(self, manager, hosts, placed):
    domain = Domain.create(name="api", type="internal", port=80, container=placed, namespace_worker="w1")
    DomainCaller.create(domain=domain, application=placed.application)
    await manager.converge_worker("w1")
    assert any(f"docker network connect --alias api.red.int.example.test sage-{placed.id} traefik" in command
               for command in self.changes(hosts))

  @pytest.mark.parametrize("aliases, again", [("", True), ("api.red.int.example.test", False)])
  async def test_traefik_on_a_network_with_other_names_is_attached_again_and_one_with_the_same_is_left(
          self, manager, hosts, placed, aliases, again):
    domain = Domain.create(name="api", type="internal", port=80, container=placed, namespace_worker="w1")
    DomainCaller.create(domain=domain, application=placed.application)
    hosts.networks = [f"sage-{placed.id} {placed.id} 172.21.0.0/16, sage-{placed.id},traefik,"]
    hosts.traefik_aliases = ["sage_default ", f"sage-{placed.id} {aliases}"]
    await manager.converge_worker("w1")
    attached_again = [command for command in self.changes(hosts) if f"docker network disconnect sage-{placed.id} traefik && " in command]
    assert bool(attached_again) == again

  def test_a_request_for_every_worker_queues_one_on_each_worker_set_up_and_reachable(self, manager, hosts, worker):
    Worker.create(hostname="w2", subdomain="blue")
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    manager.request_traefik_networks()
    assert [tuple(key) for name, key, _, _ in requested(manager) if name == "sync_traefik_networks"] == [
        ("sync_traefik_networks", "w1")]

  @pytest.fixture
  def asked(self, manager, monkeypatch):
    calls = []
    monkeypatch.setattr(manager, "request_traefik_networks", lambda hostname=None: calls.append(hostname))
    return calls

  async def test_a_setup_at_a_new_address_has_every_workers_callers_follow_it_and_one_at_the_same_does_not(
          self, manager, hosts, worker, asked):
    await manager.converge_worker("w1")
    assert asked == [None]
    await manager.converge_worker("w1")
    assert asked == [None]
    hosts.addresses["w1"] = "100.64.0.9"
    await manager.converge_worker("w1")
    assert asked == [None, None]

  def test_a_new_subdomain_has_every_workers_callers_follow_it(self, manager, worker, asked):
    manager.worker_edited("w1", {"subdomain"})
    assert asked == [None]

  def test_the_request_holds_the_stack_so_it_waits_for_repair_and_setup_and_for_no_container_and_a_second_replaces_it(
          self, manager, worker):
    manager.request_traefik_networks("w1")
    manager.request_traefik_networks("w1")
    ((name, key, scopes, quiet),) = requested(manager)
    assert (name, tuple(key), set(scopes), quiet) == ("sync_traefik_networks", ("sync_traefik_networks", "w1"), {stack_scope("w1")}, False)
    assert _scope_conflict(stack_scope("w1"), worker_scope("w1"))
    assert not _scope_conflict(stack_scope("w1"), placement_scope("w1", self.GONE))


LEFTOVERS = list_units_command(f"{WORKER_UNIT}-*.service")
PLACEMENT_LEFTOVERS = list_units_command(f"{UNIT_PREFIX}-*.service")
BUILD_LEFTOVERS = list_units_command(f"{BUILD_UNIT}-*.service")


class TestLeftovers:
  async def test_a_setup_whose_leftovers_cannot_be_stopped_fails_having_only_read_its_stamps(
          self, manager, hosts, provider, worker, notices):
    hosts.fails = LEFTOVERS
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert hosts.commands[1:] == [LEFTOVERS] and f"{HOME}/revisions" in hosts.commands[0]
    assert (hosts.stamp("w1", "owner"), hosts.stack("w1"), provider.tunnels, Workers().setup("w1")) == (None, {}, [], "failed")

  async def test_a_setup_stops_placement_leftovers_and_touches_no_network_when_that_fails(
          self, manager, hosts, provider, worker, notices):
    project = Project.create(name="shop", label="Shop")
    application = Application.create(project=project, name="web", label="Web", source="dockerhub", image="nginx:latest")
    container = Container.create(application=application, worker=worker)
    hosts.networks = [f"sage-{container.id} {container.id} 172.20.0.0/24 "]
    hosts.fails = PLACEMENT_LEFTOVERS
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert PLACEMENT_LEFTOVERS in hosts.commands
    assert not any("docker network connect" in command or "docker network disconnect" in command
                   or "docker network rm" in command for command in hosts.commands)
    assert Workers().setup("w1") == "failed"

  async def test_a_setup_stops_placement_and_build_leftovers_on_its_own_worker(self, manager, hosts, worker):
    await manager.converge_worker("w1")
    assert PLACEMENT_LEFTOVERS in hosts.commands and BUILD_LEFTOVERS in hosts.commands

  async def test_a_setup_whose_build_leftovers_cannot_be_stopped_fails_before_its_stack(self, manager, hosts, worker, notices):
    hosts.fails = BUILD_LEFTOVERS
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert hosts.commands[-1] == BUILD_LEFTOVERS and hosts.stack("w1") == {}

  async def test_a_removal_stops_worker_placement_and_build_leftovers_before_the_stack(self, manager, hosts, provider, worker):
    await manager.converge_worker("w1")
    hosts.answering.add("w1")
    hosts.commands.clear()
    commands.mark_removal("w1")
    await manager.remove_worker("w1")
    down = next(index for index, command in enumerate(hosts.commands) if "down --remove-orphans" in command)
    assert hosts.commands.index(LEFTOVERS) < down
    assert hosts.commands.index(PLACEMENT_LEFTOVERS) < down
    assert hosts.commands.index(BUILD_LEFTOVERS) < down

  @pytest.mark.parametrize("failing", [LEFTOVERS, PLACEMENT_LEFTOVERS, BUILD_LEFTOVERS],
                           ids=["worker", "placement", "build"])
  async def test_a_removal_whose_leftovers_cannot_be_stopped_cleans_nothing_and_leaves_it_to_do_by_hand(
          self, manager, hosts, provider, worker, notices, failing):
    await manager.converge_worker("w1")
    hosts.answering.add("w1")
    hosts.commands.clear()
    hosts.fails = failing
    commands.mark_removal("w1")
    await manager.remove_worker("w1")
    assert hosts.commands[-1] == failing and not any("down --remove-orphans" in command for command in hosts.commands)
    assert Worker.get_or_none(Worker.hostname == "w1") is None
    ((level, text, _),) = notices()
    assert level == "warning" and "Sage's services on it could not be stopped" in text and text.endswith("remove Sage's files by hand.")

  @pytest.mark.parametrize("task", ["repair_worker_stack", "sync_traefik_networks", "attach_traefik_networks"])
  async def test_a_stack_task_whose_leftovers_cannot_be_stopped_runs_nothing_else(self, manager, hosts, worker, task):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    hosts.running -= {"traefik"}
    hosts.fails = LEFTOVERS
    with pytest.raises(CommandError) as error:
      await getattr(manager, task)("w1", *([[]] if task == "attach_traefik_networks" else []))
    assert error.value.running and hosts.commands == [LEFTOVERS]

  @pytest.mark.parametrize("task", ["converge_worker", "remove_worker"])
  async def test_another_sages_worker_keeps_its_units(self, manager, hosts, provider, worker, task):
    hosts.answering.add("w1")
    hosts.files[f"w1:{HOME}/revisions/owner"] = ("ffffffffffffffff other.test", 0o644)
    if task == "remove_worker":
      commands.mark_removal("w1")
    await getattr(manager, task)("w1")
    assert not {LEFTOVERS, PLACEMENT_LEFTOVERS, BUILD_LEFTOVERS} & set(hosts.commands)


class TestTmpCleanup:
  def test_each_worker_reachable_and_set_up_gets_a_visible_cleanup_holding_the_whole_worker(self, manager, hosts, worker):
    Worker.create(hostname="w2", subdomain="blue")
    Worker.create(hostname="w3", subdomain="green")
    hosts.found["w2"], hosts.found["w3"] = "unreachable", "reachable"
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    Workers().record_setup("w3", "failed")
    manager.request_worker_tmp_cleanup()
    assert requested(manager) == [("cleanup_worker_tmp", ["cleanup_worker_tmp", "w1"], [worker_scope("w1")], False)]

  @pytest.mark.parametrize("found, setup", [("unreachable", "succeeded"), ("reachable", None), ("reachable", "failed")])
  async def test_a_worker_no_longer_reachable_and_set_up_by_the_time_it_runs_is_left_alone(self, manager, hosts, worker, found, setup):
    hosts.found["w1"] = found
    Workers().record_setup("w1", setup)
    await manager.cleanup_worker_tmp("w1")
    assert hosts.commands == []

  async def test_a_removed_worker_is_left_alone(self, manager, hosts, worker):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    worker.delete_instance()
    await manager.cleanup_worker_tmp("w1")
    assert hosts.commands == []

  @pytest.fixture
  def shell(self, hosts, worker, tmp_path, monkeypatch):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    shell = ShellWorker(tmp_path)
    monkeypatch.setattr(hosts, "exec_command", shell.exec_command)
    monkeypatch.setattr(config, "WORKER_TMP_DIR", str(tmp_path / "home" / "tmp"))
    return shell

  @pytest.mark.parametrize("left", ["worker", "placement", "build"])
  @pytest.mark.parametrize("stays", [False, True], ids=["stopped", "still running"])
  async def test_the_folders_entries_go_only_once_nothing_earlier_left_runs(
          self, manager, shell, tmp_path, stays, left, caplog):
    caplog.set_level("INFO")
    (tmp_path / "home" / "tmp" / "run").mkdir(parents=True)
    (tmp_path / "home" / "tmp" / "file.tmp").touch()
    prefix = {"worker": WORKER_UNIT, "placement": None, "build": BUILD_UNIT}[left]
    shell.leave_unit("0f0f0f0f0f0f0f0f", prefix=prefix)
    if stays:
      shell.flag("units-stay")
      with pytest.raises(CommandError):
        await manager.cleanup_worker_tmp("w1")
    else:
      await manager.cleanup_worker_tmp("w1")
    assert (sorted(path.name for path in (tmp_path / "home" / "tmp").iterdir()), bool(shell.units())) == (
        ["file.tmp", "run"] * stays, stays)
    assert ("Temp folder cleaned." in caplog.messages) is not stays

  async def test_a_delayed_cleanup_keeps_files_staged_after_its_marker(self, manager, hosts, shell, tmp_path, monkeypatch):
    tmp_dir = tmp_path / "home" / "tmp"
    (tmp_dir / "old").mkdir(parents=True)
    delayed = []
    real_exec = shell.exec_command

    async def lose_cleanup(hostname, command, **options):
      if options.get("unit") == WORKER_UNIT:
        delayed.append(command)
        raise CommandError("lost", running=True)
      return await real_exec(hostname, command, **options)

    monkeypatch.setattr(hosts, "exec_command", lose_cleanup)
    with pytest.raises(CommandError, match="lost"):
      await manager.cleanup_worker_tmp("w1")
    # Simulate time passing between marker creation and a later Deploy staging a file.
    (marker,) = [path for path in tmp_dir.iterdir() if path.name.startswith(".sage-tmp-cleanup.")]
    earlier = time.time() - 10
    os.utime(tmp_dir / "old", (earlier - 1, earlier - 1))
    os.utime(marker, (earlier, earlier))
    staged = tmp_dir / "deploy.yml.0a1b2c3d.tmp"
    staged.write_text("new")
    await real_exec("w1", delayed[0])
    assert [path.name for path in tmp_dir.iterdir()] == [staged.name]
    # A second replay after the marker is gone deletes nothing.
    with pytest.raises(CommandError):
      await real_exec("w1", delayed[0])
    assert [path.name for path in tmp_dir.iterdir()] == [staged.name]

  async def test_a_bad_marker_response_deletes_nothing(self, manager, hosts, shell, tmp_path, monkeypatch):
    tmp_dir = tmp_path / "home" / "tmp"
    (tmp_dir / "old").mkdir(parents=True)
    real_exec = shell.exec_command

    async def bad_marker(hostname, command, **options):
      if "mktemp" in command:
        return 0, ["/etc/passwd"]
      return await real_exec(hostname, command, **options)

    monkeypatch.setattr(hosts, "exec_command", bad_marker)
    with pytest.raises(CommandError, match="Unexpected temp marker"):
      await manager.cleanup_worker_tmp("w1")
    assert [path.name for path in tmp_dir.iterdir()] == ["old"]

  async def test_what_was_staged_after_it_started_stays(self, manager, shell, tmp_path):
    (tmp_path / "home" / "tmp" / "old").mkdir(parents=True)
    staged = tmp_path / "home" / "tmp" / "deploy.yml.0a1b2c3d.tmp"
    staged.touch()
    later = time.time() + 60
    os.utime(staged, (later, later))
    await manager.cleanup_worker_tmp("w1")
    assert [path.name for path in (tmp_path / "home" / "tmp").iterdir()] == [staged.name]

  async def test_it_runs_as_a_unit_of_the_stack_so_a_lost_connection_stops_it_before_its_task_ends(
          self, manager, hosts, shell, monkeypatch):
    units = []

    async def exec_command(hostname, command, timeout=300, unit=None, listing=False):
      units.append(unit)
      return await shell.exec_command(hostname, command, timeout=timeout, unit=unit, listing=listing)

    monkeypatch.setattr(hosts, "exec_command", exec_command)
    await manager.cleanup_worker_tmp("w1")
    assert [unit for unit in units if unit] == [WORKER_UNIT]

  async def test_a_folder_not_there_yet_is_no_failure(self, manager, shell, tmp_path):
    await manager.cleanup_worker_tmp("w1")
    assert list((tmp_path / "home" / "tmp").iterdir()) == []


class TestRequests:
  async def test_a_reachable_worker_not_set_up_is_converged_visibly_and_one_that_does_not_answer_is_not(
          self, manager, hosts, worker, monotonic):
    Worker.create(hostname="w2", subdomain="blue")
    hosts.found["w2"], hosts.addresses["w2"] = "unreachable", "100.64.0.3"
    await manager.observe_workers()
    assert requested(manager) == [("converge_worker", ["converge_worker", "w1"], ["worker:w1"], False)]

  async def test_a_failed_setup_is_tried_again_only_after_the_retry_time(self, manager, hosts, worker, monotonic):
    Workers().record_setup("w1", "failed", "100.64.0.2", "tunnel-platform", subdomain="red", builds=False)
    manager.setup_failures["w1"] = monotonic.now
    monotonic.now += config.WORKER_SETUP_RETRY_SECONDS - 1
    await manager.observe_workers()
    assert requested(manager) == []
    monotonic.now += 1
    await manager.observe_workers()
    assert [name for name, *_ in requested(manager)] == ["converge_worker"]

  async def test_a_worker_whose_address_changed_is_converged(self, manager, hosts, worker, monotonic):
    Workers().record_setup("w1", "succeeded", "100.64.0.2", "tunnel-platform")
    report()
    hosts.addresses["w1"] = "100.64.0.9"
    await manager.observe_workers()
    assert [name for name, *_ in requested(manager)] == ["converge_worker"]

  async def test_a_worker_whose_platform_tunnel_changed_is_converged_once_addressable(
          self, manager, hosts, provider, worker, monotonic):
    await manager.converge_worker("w1")
    manager.task_queue.cancel(scope="worker")
    report()
    provider._tunnel_id = "tunnel-recreated"
    hosts.found["w1"] = "unknown"
    await manager.observe_workers()
    assert requested(manager) == []
    hosts.found["w1"] = "reachable"
    await manager.observe_workers()
    assert requested(manager) == [("converge_worker", ["converge_worker", "w1"], ["worker:w1"], False)]
    manager.task_queue.cancel(scope="worker")
    await manager.converge_worker("w1")
    assert "DISCOVERY_TUNNEL_TOKEN=token-tunnel-recreated" in hosts.stack("w1")[".env"][0]
    assert Workers().setup_platform_tunnel("w1") == "tunnel-recreated"
    await manager.observe_workers()
    assert requested(manager) == []

  async def test_a_setup_that_failed_before_cloudflare_connected_is_converged_once_the_platform_tunnel_is_known(
          self, manager, hosts, provider, worker, monotonic, notices):
    provider._tunnel_id = None
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert (Workers().setup("w1"), Workers().setup_platform_tunnel("w1")) == ("failed", None)
    await manager.observe_workers()
    assert requested(manager) == []
    provider._tunnel_id = "tunnel-platform"
    await manager.observe_workers()
    assert requested(manager) == [("converge_worker", ["converge_worker", "w1"], ["worker:w1"], False)]

  @pytest.mark.parametrize("running", [("vector", "telegraf", "cloudflared", "cloudflared-discovery"),
                                       ("traefik", "telegraf", "cloudflared", "cloudflared-discovery")],
                           ids=["an essential service down", "a service that is not essential down"])
  async def test_a_set_up_worker_with_a_service_of_its_stack_down_gets_it_repaired_once_per_cooldown(
          self, manager, hosts, worker, monotonic, running):
    Workers().record_setup("w1", "succeeded", "100.64.0.2", "tunnel-platform", subdomain="red", builds=False)
    report(running=running)
    await manager.observe_workers()
    assert requested(manager) == [("repair_worker_stack", ["repair_worker_stack", "w1"], ["worker:w1:stack"], False)]
    manager.task_queue.cancel(scope="worker")
    monotonic.now += config.WORKER_STACK_REPAIR_COOLDOWN_SECONDS - 1
    await manager.observe_workers()
    assert requested(manager) == []
    monotonic.now += 1
    await manager.observe_workers()
    assert [name for name, *_ in requested(manager)] == ["repair_worker_stack"]

  async def test_a_worker_silent_for_less_than_a_minute_is_not_repaired(self, manager, hosts, worker, monotonic, clock):
    Workers().record_setup("w1", "succeeded", "100.64.0.2", "tunnel-platform", subdomain="red", builds=False)
    report()
    clock.advance(timedelta(seconds=config.REPORT_STALE_SECONDS + 1))
    await manager.observe_workers()
    assert requested(manager) == []
    clock.advance(timedelta(seconds=config.WORKER_STACK_SILENCE_SECONDS))
    await manager.observe_workers()
    assert [name for name, *_ in requested(manager)] == ["repair_worker_stack"]

  @pytest.mark.parametrize("changes", [{"builds": True}, {"subdomain": "blue"}], ids=["builds", "subdomain"])
  async def test_a_worker_edit_skipped_during_a_tailnet_outage_converges_after_reconnect(
          self, manager, hosts, worker, changes):
    await manager.converge_worker("w1")
    manager.task_queue.cancel(scope="worker")
    commands.update_worker("w1", changes)
    hosts.found["w1"] = "unknown"
    await manager.observe_workers()
    await manager.converge_worker("w1")
    assert Workers().setup("w1") == "succeeded"
    hosts.found["w1"] = "reachable"
    await manager.observe_workers()
    assert requested(manager) == [("converge_worker", ["converge_worker", "w1"], ["worker:w1"], False)]
    await manager.converge_worker("w1")
    manager.task_queue.cancel(scope="worker")
    await manager.observe_workers()
    assert requested(manager) == []

  def test_a_forced_convergence_is_a_task_of_its_own_whose_id_is_answered(self, manager, worker):
    manager.request_convergence("w1")
    task_id = manager.request_convergence("w1", force=True)
    assert [(task["key"], task["quiet"], task["task_id"] == task_id) for task in manager.task_queue.snapshot()["queued"]] == [
        (["converge_worker", "w1"], False, False), (["converge_worker", "w1", "force"], False, True)]


class TestAdd:
  def test_the_request_writes_the_row_of_the_hostname_the_tailnet_gives_and_queues_its_add(self, manager, hosts, db):
    hosts.listed["w7"] = "100.64.0.7"
    hostname, task_id = manager.request_add_worker(" 100.64.0.7 ", "red")
    assert (hostname, Worker.get_by_id("w7").subdomain) == ("w7", "red")
    assert [(task["name"], task["key"], task["scopes"], task["task_id"], task["quiet"]) for task in manager.task_queue.snapshot()["queued"]] == [
        ("add_worker", ["add_worker", "w7"], [worker_scope("w7")], task_id, False)]

  @pytest.mark.parametrize("host", [" W7 ", "w7"])
  def test_a_machine_is_found_by_its_hostname_in_any_case(self, manager, hosts, db, host):
    hosts.listed["w7"] = "100.64.0.7"
    assert manager.request_add_worker(host, "red")[0] == "w7"

  @pytest.mark.parametrize("host", ["w9", "100.64.0.9", "", None])
  def test_a_machine_the_tailnet_does_not_list_is_not_found_and_nothing_is_written(self, manager, hosts, db, host):
    hosts.listed["w1"] = "100.64.0.2"
    with pytest.raises(LookupError, match="No machine with hostname or IP"):
      manager.request_add_worker(host, "red")
    assert not Worker.select().exists() and requested(manager) == []

  @pytest.mark.parametrize("ts_name", ["manager", "Manager"])
  def test_the_managers_own_name_is_refused(self, manager, hosts, db, monkeypatch, ts_name):
    from utils.errors import Conflict
    monkeypatch.setenv("TS_NAME", ts_name)
    hosts.listed["manager"] = "100.64.0.9"
    with pytest.raises(Conflict, match="the manager's name"):
      manager.request_add_worker("100.64.0.9", "red")
    assert not Worker.select().exists() and requested(manager) == []

  def test_while_the_tailnets_machines_are_not_known_the_add_is_refused_and_nothing_is_written(self, manager, hosts, db):
    from utils.errors import Conflict
    hosts.listed = None
    with pytest.raises(Conflict, match="The tailnet's machines aren't known yet."):
      manager.request_add_worker("w7", "red")
    assert not Worker.select().exists() and requested(manager) == []

  def test_a_worker_already_added_is_refused(self, manager, hosts, worker):
    from utils.errors import Conflict
    hosts.listed["w1"] = "100.64.0.2"
    with pytest.raises(Conflict):
      manager.request_add_worker("w1", "green")
    assert requested(manager) == []

  async def test_the_add_looks_at_the_worker_it_has_not_observed_yet_and_is_its_first_setup(self, manager, hosts, worker, notices):
    hosts.found["w1"] = "unobserved"
    hosts.answering.add("w1")
    await manager.add_worker("w1")
    assert notices() == [("success", "Worker w1 added.", WORKER_PAGE)]
    assert Workers().setup("w1") == "succeeded"
    assert events() == [("add", "admitted"), ("infrastructure", "admitted"), ("infrastructure", "succeeded"), ("add", "succeeded")]

  @pytest.mark.parametrize("trouble, notice", [
      ("setup fails", "Worker w1 could not be set up: Error executing command on w1: exit code 1"),
      ("does not answer", "Worker w1 is added but not set up: it does not answer.")])
  async def test_a_worker_whose_first_setup_did_not_happen_is_kept_and_says_why_once(
          self, manager, hosts, worker, trouble, notice, notices):
    if trouble == "setup fails":
      hosts.answering.add("w1")
      hosts.fails = "up -d --wait"
    else:
      hosts.found["w1"] = "unobserved"
    with pytest.raises(TaskFailed):
      await manager.add_worker("w1")
    assert Worker.get_or_none(Worker.hostname == "w1") is not None
    assert events()[0] == ("add", "admitted") and events()[-1] == ("add", "failed")
    assert notices() == [("error", notice, WORKER_PAGE)]


class TestRemove:
  async def test_a_worker_that_answers_and_is_this_sages_is_cleaned_and_forgotten(self, manager, hosts, provider, worker, notices,
                                                                                  caplog):
    caplog.set_level("INFO")
    await manager.converge_worker("w1")
    hosts.answering.add("w1")
    manager.setup_failures["w1"] = 1.0
    report()
    commands.mark_removal("w1")
    await manager.remove_worker("w1")
    assert Worker.get_or_none(Worker.hostname == "w1") is None
    assert "Stopped its stack and removed Sage's files." in caplog.messages
    assert any(command.endswith(
        f"down --remove-orphans && {remove_edge_network_command()} && (! test -e /etc/systemd/system/sage-firewall.service "
        "|| systemctl disable --now --quiet sage-firewall.service) && rm -f /etc/systemd/system/sage-firewall.service "
        f"&& systemctl daemon-reload && rm -rf {HOME} && systemctl revert sage-apps.slice "
        "&& tailscale set --snat-subnet-routes=true") for command in hosts.commands)
    assert (provider.records["w1"], provider.tunnels, hosts.forgotten) == ((None, None), [], ["w1"])
    assert (Workers().setup("w1"), WorkerReports().latest("w1"), manager.setup_failures) == (None, None, {})
    assert events()[-2:] == [("remove", "admitted"), ("remove", "succeeded")]
    assert notices() == [("success", "Worker w1 removed.", WORKERS_PAGE)]

  async def test_a_removal_renews_the_certificates_so_its_leaf_is_retired_and_forgets_what_it_applied(
          self, manager, hosts, provider, worker):
    Workers().record_certificates("w1", {"worker": "p1"})
    commands.mark_removal("w1")
    await manager.remove_worker("w1")
    assert (manager.renewals, Workers().certificates("w1")) == (1, None)

  async def test_removing_a_worker_that_was_set_up_republishes_discovery_without_it(self, manager, hosts, provider, worker):
    await manager.converge_worker("w1")
    hosts.answering.add("w1")
    before = manager.discovered
    commands.mark_removal("w1")
    await manager.remove_worker("w1")
    assert manager.discovered == before + 1

  @pytest.mark.parametrize("trouble, notice", [
      ("another Sage's", ("success", "Worker w1 removed.")),
      ("does not answer", ("warning", "Worker w1 is removed from Sage, but it does not answer: anything on the VM, including the "
                                      "VM itself, has to be removed by hand."))])
  async def test_a_worker_it_cannot_clean_is_removed_from_sage_only(self, manager, hosts, provider, worker, trouble, notice, notices,
                                                                    caplog):
    caplog.set_level("INFO")
    if trouble == "another Sage's":
      hosts.answering.add("w1")
      hosts.files[f"w1:{HOME}/revisions/owner"] = ("ffffffffffffffff other.test", 0o644)
    commands.mark_removal("w1")
    await manager.remove_worker("w1")
    assert Worker.get_or_none(Worker.hostname == "w1") is None
    assert not any("rm -rf" in command for command in hosts.commands)
    assert notices() == [(*notice, WORKERS_PAGE)]
    assert ("Its files aren't this Sage's: left alone." in caplog.messages) is (trouble == "another Sage's")

  @pytest.mark.parametrize("keeps", ["keeps_tunnels", "keeps_records"])
  async def test_what_cloudflare_will_not_delete_keeps_the_worker_marked_and_known(self, manager, hosts, provider, worker, notices, keeps):
    await manager.converge_worker("w1")
    hosts.answering.add("w1")
    commands.mark_removal("w1")
    setattr(provider, keeps, True)
    with pytest.raises(TaskFailed):
      await manager.remove_worker("w1")
    assert Worker.get_by_id("w1").removing and events()[-1] == ("remove", "failed") and "w1" in manager.removal_failures
    assert (hosts.forgotten, Workers().setup("w1"), manager.renewals) == ([], "succeeded", 0)
    [(level, content, page)] = notices()
    assert (level, content.startswith("Worker w1 is not removed yet"), page) == ("error", True, WORKER_PAGE)

  async def test_only_the_first_of_a_run_of_failures_is_noticed(self, manager, hosts, provider, worker, notices, monotonic):
    commands.mark_removal("w1")
    provider.keeps_tunnels = True
    for _ in range(2):
      with pytest.raises(TaskFailed):
        await manager.remove_worker("w1")
      monotonic.now += 1
    assert [event for event in events() if event[0] == "remove"] == [("remove", "admitted"), ("remove", "failed"), ("remove", "admitted")]
    assert len(notices()) == 1 and manager.removal_failures["w1"] == monotonic.now - 1

  async def test_a_removal_tried_again_after_a_cloudflare_failure_ends_it(self, manager, hosts, provider, worker, notices):
    await manager.converge_worker("w1")
    hosts.answering.add("w1")
    commands.mark_removal("w1")
    provider.keeps_tunnels = True
    with pytest.raises(TaskFailed):
      await manager.remove_worker("w1")
    provider.keeps_tunnels = False
    await manager.remove_worker("w1")
    assert Worker.get_or_none(Worker.hostname == "w1") is None and provider.tunnels == []
    assert events()[-1] == ("remove", "succeeded") and notices()[-1] == ("success", "Worker w1 removed.", WORKERS_PAGE)

  async def test_a_worker_not_marked_is_left_alone(self, manager, hosts, provider, worker, notices):
    await manager.remove_worker("w1")
    assert Worker.get_or_none(Worker.hostname == "w1") is not None and (events(), notices()) == ([], [])

  def test_the_request_marks_the_worker_and_queues_a_visible_removal_holding_it(self, manager, worker):
    task_id = manager.request_remove_worker("w1")
    assert Worker.get_by_id("w1").removing
    assert [(task["name"], task["key"], task["scopes"], task["task_id"], task["quiet"]) for task in manager.task_queue.snapshot()["queued"]] == [
        ("remove_worker", ["remove_worker", "w1"], [worker_scope("w1")], task_id, False)]

  async def test_a_worker_with_a_container_is_refused_and_left_unmarked(self, manager, hosts, worker, application, notices):
    from services.db.models import Container
    Container.create(application=application, worker=worker)
    from utils.errors import Conflict
    with pytest.raises(Conflict, match="A worker with containers can't be removed."):
      manager.request_remove_worker("w1")
    assert not Worker.get_by_id("w1").removing and requested(manager) == [] and (events(), notices()) == ([], [])


class TestBeingRemoved:
  @pytest.mark.parametrize("found", ["reachable", "unreachable"])
  async def test_observation_asks_for_its_removal_once_its_answer_is_known_and_neither_sets_it_up_nor_repairs_it(
          self, manager, hosts, worker, monotonic, found):
    hosts.found["w1"] = found
    commands.mark_removal("w1")
    await manager.observe_workers()
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    report(running=("vector", "telegraf", "cloudflared", "cloudflared-discovery"))
    await manager.observe_workers()
    assert requested(manager) == [("remove_worker", ["remove_worker", "w1"], [worker_scope("w1")], False)]

  @pytest.mark.parametrize("found", ["unobserved", "unknown"])
  async def test_its_removal_waits_while_its_answer_is_not_known(self, manager, hosts, worker, monotonic, found):
    hosts.found["w1"] = found
    commands.mark_removal("w1")
    await manager.observe_workers()
    assert requested(manager) == []

  async def test_a_failed_removal_is_asked_for_again_only_after_the_retry_time(self, manager, hosts, provider, worker, monotonic):
    commands.mark_removal("w1")
    provider.keeps_tunnels = True
    with pytest.raises(TaskFailed):
      await manager.remove_worker("w1")
    monotonic.now += config.WORKER_SETUP_RETRY_SECONDS - 1
    await manager.observe_workers()
    assert requested(manager) == []
    monotonic.now += 1
    await manager.observe_workers()
    assert [name for name, *_ in requested(manager)] == ["remove_worker"]

  async def test_its_failure_time_goes_once_its_removal_ends_or_its_row_is_gone(self, manager, hosts, provider, worker, monotonic):
    Worker.create(hostname="w2", subdomain="blue")
    commands.mark_removal("w1")
    manager.removal_failures.update({"w1": monotonic.now, "w2": monotonic.now})
    await manager.remove_worker("w1")
    Worker.delete().where(Worker.hostname == "w2").execute()
    await manager.observe_workers()
    assert manager.removal_failures == {}

  async def test_its_setup_does_nothing(self, manager, hosts, worker):
    commands.mark_removal("w1")
    await manager.converge_worker("w1", force=True)
    assert (hosts.commands, events()) == ([], [])

  def test_its_status_is_removing_and_sage_does_not_act_on_it(self, manager, hosts, worker):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    report()
    commands.mark_removal("w1")
    state = manager.worker_states()["w1"]
    assert (state.view.status, state.workable, is_workable("w1")) == ("removing", False, False)

  def test_a_restart_or_a_new_subdomain_is_refused(self, manager, worker):
    from utils.errors import Conflict
    commands.mark_removal("w1")
    with pytest.raises(Conflict, match="A worker being removed can't be restarted."):
      manager.request_reboot("w1")
    with pytest.raises(Conflict, match="A worker being removed can't be changed."):
      commands.update_worker("w1", {"subdomain": "blue"})
    assert (requested(manager), Worker.get_by_id("w1").subdomain) == ([], "red")


@pytest.fixture
def ticking(monkeypatch):
  """The reboot's clock moves 60 s at each look, and its waits are instant."""
  import services.manager.workers as module
  clock = SimpleNamespace(now=0.0)

  def tick():
    clock.now += 60
    return clock.now

  monkeypatch.setattr(module, "monotonic", tick)
  monkeypatch.setattr(config, "WORKER_REBOOT_POLL_SECONDS", 0)
  return clock


class TestReboot:
  @staticmethod
  def booting(clock, report_after=None):
    """What happens at each look at the boot id: time passes, and a report arrives once the worker runs `report_after`."""
    def look(boot):
      clock.advance(timedelta(seconds=10))
      if boot == report_after:
        report(at=datetime(2026, 1, 1, 10))
    return look

  async def test_a_new_boot_set_up_again_and_reporting_after_it_is_verified(self, manager, hosts, worker, ticking, clock, notices,
                                                                            caplog):
    caplog.set_level("INFO")
    await manager.converge_worker("w1")
    hosts.answering.add("w1")
    report()
    hosts.boots = ["b1", "b1", "b2"]
    hosts.on_boot = self.booting(clock, report_after="b2")
    await manager.reboot_worker("w1")
    assert "(sleep 2 && reboot) </dev/null >/dev/null 2>&1 &" in hosts.commands
    assert Workers().setup("w1") == "succeeded"
    assert [event for event in events() if event[0] == "reboot"] == [("reboot", "admitted"), ("reboot", "verified")]
    assert notices()[-1] == ("success", "Worker w1 restarted.", WORKER_PAGE)
    assert manager.container_observations == 1
    stages = ["Rebooting (boot id b1).", "Booted again (boot id b2).", "Ready again on a report after the boot."]
    assert [message for message in caplog.messages if message in stages] == stages

  @pytest.mark.parametrize("boots, outcome, why", [(["b1"], "old_boot", "it did not restart"),
                                                   (["b1", "b2"], "not_ready", "it restarted but is not ready")],
                           ids=["it never rebooted", "no report after the new boot"])
  async def test_a_reboot_not_verified_in_time_fails_with_how_far_it_got(self, manager, hosts, worker, ticking, clock, boots,
                                                                         outcome, why, notices, caplog):
    caplog.set_level("INFO")
    await manager.converge_worker("w1")
    hosts.answering.add("w1")
    report()
    hosts.boots, hosts.on_boot = boots, self.booting(clock)
    with pytest.raises(TaskFailed):
      await manager.reboot_worker("w1")
    reboot = WorkerEvent.select().where(WorkerEvent.action == "reboot").order_by(WorkerEvent.id.desc()).first()
    assert (reboot.transition, reboot.reason) == ("failed", {"outcome": outcome})
    assert notices()[-1] == ("error", f"Worker w1's restart could not be confirmed in time: {why}.", WORKER_PAGE)
    assert manager.container_observations == 0
    assert caplog.messages.count("Booted again (boot id b2).") == (outcome == "not_ready")

  def test_the_request_queues_a_visible_reboot_of_its_worker_and_an_unknown_one_is_refused(self, manager, worker):
    manager.request_reboot("w1")
    [queued] = manager.task_queue.snapshot()["queued"]
    assert (queued["name"], queued["key"], queued["scopes"], queued["quiet"], queued["params"], queued["labels"]) == (
        "reboot_worker", ["reboot_worker", "w1"], ["worker:w1"], False, {"hostname": "w1"}, {"Worker": "w1"})
    with pytest.raises(LookupError):
      manager.request_reboot("w2")

  async def test_a_worker_not_set_up_is_not_rebooted(self, manager, hosts, worker, notices):
    with pytest.raises(TaskFailed):
      await manager.reboot_worker("w1")
    assert "(sleep 2 && reboot) </dev/null >/dev/null 2>&1 &" not in hosts.commands
    assert events() == [("reboot", "rejected")]
    assert notices() == [("error", "Worker w1 can't be restarted: it isn't online.", WORKER_PAGE)]


class TestSubdomain:
  def test_a_new_subdomain_converges_the_worker_so_its_record_moves(self, manager, worker):
    manager.worker_edited("w1", {"subdomain"})
    assert [name for name, *_ in requested(manager)] == ["converge_worker"]

  def test_builds_alone_converge_it_and_nothing_else(self, manager, worker, application):
    Domain.create(name="api", type="internal", port=80, container=Container.create(application=application, worker="w1"),
                  namespace_worker="w1")
    manager.worker_edited("w1", {"builds"})
    assert [name for name, *_ in requested(manager)] == ["converge_worker"]
    assert (manager.applied, manager.renewals) == ([], 0)

  async def test_a_change_during_a_running_setup_is_set_up_again_after_it(self, manager, hosts, provider, worker):
    inside, release = asyncio.Event(), asyncio.Event()
    original = hosts.exec_command

    async def exec_command(hostname, command, timeout=300, unit=None, listing=False):
      if command.startswith("stat -c %g") and not release.is_set():
        inside.set()
        await release.wait()
      return await original(hostname, command, timeout, unit)

    hosts.exec_command = exec_command
    manager.request_convergence("w1")
    manager.task_queue.dispatch_tick()
    await asyncio.wait_for(inside.wait(), 2)
    manager.request_convergence("w1")
    assert requested(manager) == []
    commands.update_worker("w1", {"subdomain": "blue"})
    manager.worker_edited("w1", {"subdomain"})
    manager.request_convergence("w1")
    assert [(name, key) for name, key, *_ in requested(manager)] == [("converge_worker", ["converge_worker", "w1"])]
    release.set()
    for _ in range(200):
      snapshot = manager.task_queue.snapshot()
      if not (snapshot["running"] or snapshot["queued"]):
        break
      manager.task_queue.dispatch_tick()
      await asyncio.sleep(0.01)
    assert provider.records["w1"] == ("blue", "100.64.0.2")

  def test_its_certificate_is_renewed_for_the_new_names_whether_or_not_it_answers(self, manager, worker):
    manager.worker_edited("w1", {"subdomain"})
    assert manager.renewals == 1

  def test_the_internal_and_tcp_domains_under_it_are_applied_again(self, manager, worker, application):
    on_it = Container.create(application=application, worker="w1")
    under = sorted(Domain.create(name=name, type=type, port=80, container=container, namespace_worker="w1").id
                   for name, type, container in (("api", "internal", on_it), ("db", "tcp", on_it)))
    Domain.create(name="shop", type="public", port=80, container=on_it)
    Worker.create(hostname="w2", subdomain="blue")
    Domain.create(name="api", type="internal", port=80, container=Container.create(application=application, worker="w2"),
                  namespace_worker="w2")
    manager.worker_edited("w1", {"subdomain"})
    assert manager.applied == [under]


class TestBuilds:
  @pytest.fixture
  def builder(self, worker):
    Worker.update(builds=True).where(Worker.hostname == "w1").execute()
    return Worker.get_by_id("w1")

  async def test_a_worker_with_builds_gets_its_registry_and_its_route_started_with_the_other_services_that_are_not_essential(
          self, manager, hosts, builder):
    await manager.converge_worker("w1")
    stack = hosts.stack("w1")
    assert "  registry:\n" in stack["docker-compose.yml"][0]
    assert "Host(`registry.red.int.example.test`)" in stack["traefik/dynamic/registry.yml"][0]
    assert hosts.stamp("w1", "infra") == fingerprint(builds=True)
    assert [command.split(" --quiet-pull ", 1)[1] for command in hosts.commands if "--force-recreate" in command] == [
        "vector registry"]
    assert "registry" in hosts.running and Workers().setup("w1") == "succeeded"
    assert manager.build_discoveries == ["w1"]
    assert f"rm -rf {HOME}/registry" not in hosts.commands

  async def test_turning_builds_on_or_off_rewrites_the_stack_and_off_removes_the_registry_and_its_route(
          self, manager, hosts, builder):
    await manager.converge_worker("w1")
    commands.update_worker("w1", {"builds": False})
    hosts.commands.clear()
    await manager.converge_worker("w1")
    stack = hosts.stack("w1")
    assert "registry" not in stack["docker-compose.yml"][0] and "traefik/dynamic/registry.yml" not in stack
    assert hosts.stamp("w1", "infra") == fingerprint()
    assert any(command.startswith("rm -rf -- ") and "traefik/dynamic/registry.yml" in command for command in hosts.commands)
    up = next(command for command in hosts.commands if " up -d --wait " in command)
    assert "--remove-orphans" in up and "registry" not in up
    assert [command.split(" --quiet-pull ", 1)[1] for command in hosts.commands if "--force-recreate" in command] == ["vector"]
    assert hosts.commands.index(f"rm -rf {HOME}/registry") > hosts.commands.index(up)
    assert manager.build_discoveries == ["w1"]

  async def test_a_registry_storage_that_cannot_be_removed_leaves_the_setup_succeeded(self, manager, hosts, worker):
    hosts.fails = f"rm -rf {HOME}/registry"
    await manager.converge_worker("w1")
    assert Workers().setup("w1") == "succeeded"

  async def test_a_registry_storage_removal_that_may_still_run_fails_the_setup(self, manager, hosts, worker):
    hosts.hangs = f"rm -rf {HOME}/registry"
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert Workers().setup("w1") == "failed"

  async def test_a_new_subdomain_moves_the_registrys_route(self, manager, hosts, builder):
    await manager.converge_worker("w1")
    commands.update_worker("w1", {"subdomain": "blue"})
    await manager.converge_worker("w1")
    assert "Host(`registry.blue.int.example.test`)" in hosts.stack("w1")["traefik/dynamic/registry.yml"][0]
    assert hosts.stamp("w1", "infra") == fingerprint(subdomain="blue", builds=True)

  async def test_a_registry_that_cannot_start_is_removed_with_vector_and_the_setup_still_succeeds(self, manager, hosts, builder):
    hosts.fails = "--force-recreate --quiet-pull vector registry"
    await manager.converge_worker("w1")
    assert Workers().setup("w1") == "succeeded"
    assert WorkerEvent.get(action="infrastructure", transition="succeeded").reason == {"failed": ["vector", "registry"]}
    assert not {"vector", "registry"} & hosts.running

  async def test_a_repair_starts_a_stopped_registry_on_a_worker_with_builds(self, manager, hosts, builder, notices):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    hosts.running -= {"registry"}
    await manager.repair_worker_stack("w1")
    assert "registry" in hosts.running
    assert notices() == [("warning", "Worker w1: restarted registry.", WORKER_PAGE)]

  async def test_a_repair_never_starts_a_registry_on_a_worker_without_builds(self, manager, hosts, worker, notices):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    await manager.repair_worker_stack("w1")
    assert "registry" not in hosts.running and not any("--force-recreate" in command for command in hosts.commands)
    assert (events(), notices()) == ([], [])

  async def test_a_stopped_registry_is_repaired_while_the_worker_stays_online(self, manager, hosts, builder, monotonic):
    hosts.running -= {"registry"}
    Workers().record_setup("w1", "succeeded", "100.64.0.2", "tunnel-platform", subdomain="red", builds=True)
    report(running=hosts.running)
    manager.worker_state.check()
    assert manager.worker_state.last["w1"].view.status == "online"
    await manager.observe_workers()
    assert [name for name, *_ in requested(manager)] == ["repair_worker_stack"]

  async def test_a_failed_subdomain_update_and_revert_still_rewrites_the_stack(self, manager, hosts, builder, notices):
    await manager.converge_worker("w1")
    assert "Host(`registry.red.int.example.test`)" in hosts.stack("w1")["traefik/dynamic/registry.yml"][0]
    commands.update_worker("w1", {"subdomain": "blue"})
    hosts.fails = "restart traefik"
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert hosts.stamp("w1", "infra") is None
    assert "Host(`registry.blue.int.example.test`)" in hosts.stack("w1")["traefik/dynamic/registry.yml"][0]
    hosts.fails = None
    commands.update_worker("w1", {"subdomain": "red"})
    await manager.converge_worker("w1")
    assert Workers().setup("w1") == "succeeded"
    assert "Host(`registry.red.int.example.test`)" in hosts.stack("w1")["traefik/dynamic/registry.yml"][0]
    assert hosts.stamp("w1", "infra") == fingerprint(subdomain="red", builds=True)

  async def test_a_failed_builds_change_and_revert_still_rewrites_the_compose_file(self, manager, hosts, builder, notices):
    await manager.converge_worker("w1")
    assert "registry:" in hosts.stack("w1")["docker-compose.yml"][0]
    commands.update_worker("w1", {"builds": False})
    hosts.fails = "restart traefik"
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert hosts.stamp("w1", "infra") is None
    assert "registry:" not in hosts.stack("w1")["docker-compose.yml"][0]
    hosts.fails = None
    commands.update_worker("w1", {"builds": True})
    await manager.converge_worker("w1")
    assert Workers().setup("w1") == "succeeded"
    assert "registry:" in hosts.stack("w1")["docker-compose.yml"][0]
    assert hosts.stamp("w1", "infra") == fingerprint(subdomain="red", builds=True)

  async def test_a_failed_firewall_update_and_revert_still_rewrites_the_firewall(self, manager, hosts, worker, notices):
    await manager.converge_worker("w1")
    old_table = hosts.stack("w1")["firewall/sage.nft"][0]
    hosts.resolvers = "10.0.0.2"
    hosts.fails = "systemctl daemon-reload"
    with pytest.raises(TaskFailed):
      await manager.converge_worker("w1")
    assert hosts.stamp("w1", "firewall") is None
    assert "10.0.0.2" in hosts.stack("w1")["firewall/sage.nft"][0]
    hosts.fails = None
    hosts.resolvers = "1.1.1.1 8.8.8.8"
    await manager.converge_worker("w1")
    assert Workers().setup("w1") == "succeeded"
    assert hosts.stack("w1")["firewall/sage.nft"][0] == old_table
    assert hosts.stamp("w1", "firewall") == firewall_fingerprint(render_firewall((), HOME))
