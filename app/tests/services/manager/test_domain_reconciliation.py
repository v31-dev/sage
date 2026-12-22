import asyncio
from types import SimpleNamespace

import pytest

import config
from services.applications import commands as application_commands
from services.cloudflare import Cloudflare
from services.db.models import Application, Container, Domain, DomainCaller, Worker
from services.domains import commands
from services.domains.callers import worker_fingerprints
from services.domains.config import DomainConfig, routes_command
from services.domains.decisions import ApplyOutcome, RouteObservation
from services.domains.state import Domains
from services.tailscale import Tailscale
from services.workers.state import Workers
from tests.services.manager.test_domain_apply import DYNAMIC, HOME, Hosts, Manager, Provider, fingerprint, queued, state
from utils.cancel import CancelToken, TaskCancelled, cancel_token, check_cancelled
from utils.executor import active_executor
from utils.logging import TaskFailed

GONE = "0123456789abcdef"

MANAGER = "https://manager.core.example.test"


class ListedHosts(Hosts):
  """The workers as the pass sees them too: their routing files listed by first line, several removed in one command,
  a listing that fails (`listing_fails`, a hostname) and `while_listing`, run once, as the first listing is taken."""

  def __init__(self):
    super().__init__()
    self.listing_fails, self.while_listing = None, None

  async def exec_command(self, hostname, command, timeout=300, listing=False):
    check_cancelled()
    if command.startswith(routes_command(DYNAMIC)):
      self.commands.append((hostname, "list"))
      if self.while_listing:
        while_listing, self.while_listing = self.while_listing, None
        while_listing()
      if hostname == self.listing_fails:
        raise Exception(f"Error executing command on {hostname}: timed out")
      return 0, [*(f"{path}:{content.splitlines()[0]}" for (host, path), content in sorted(self.files.items())
                   if host == hostname and path.startswith(f"{DYNAMIC}/domain-")), *self.networks.get(hostname, [])]
    if command.startswith("rm -f ") and " " in command[len("rm -f "):]:
      self.commands.append((hostname, command))
      if self.fails and self.fails in command:
        raise Exception(f"Error executing command on {hostname}: exit code 1")
      for path in command[len("rm -f "):].removeprefix("-- ").split():
        self.files.pop((hostname, path), None)
      return 0, []
    return await super().exec_command(hostname, command, timeout)

  def put(self, hostname, domain_id, fingerprint):
    self.files[(hostname, f"{DYNAMIC}/domain-{domain_id}.yml")] = f"# sage-domain {domain_id} {fingerprint}\nhttp: {{}}\n"

  def routes(self, hostname):
    return sorted(path.rsplit("/", 1)[1] for host, path in self.files if host == hostname and "/domain-" in path)


class Zone(Provider):
  """Cloudflare as the pass lists it: the records apply wrote, as proxied CNAMEs, plus `others` as they are, and the
  account's tunnels by name (`listed`); `listing_fails` names what can't be listed (`zone`, `tunnels`)."""

  def __init__(self):
    super().__init__()
    del self.tunnels
    self.listed, self.others, self.listing_fails = {}, [], ()

  def find_tunnel(self, name):
    return self.listed.get(name)

  def get_dns_records(self, name=None):
    if "zone" in self.listing_fails:
      raise Exception("zone listing failed")
    return [{"id": f"{comment}/{host}", "comment": comment, "name": host, "content": content, "type": "CNAME", "proxied": True}
            for comment, names in self.zone.items() for host, content in names.items()] + [dict(record) for record in self.others]

  def tunnels(self):
    if "tunnels" in self.listing_fails:
      raise Exception("tunnel listing failed")
    return dict(self.listed)

  def sync_dns_records(self, records, zone=None, **fields):
    super().sync_dns_records(records, zone, **fields)
    self.others = [record for record in self.others if record["comment"] not in records]


@pytest.fixture
def hosts(register):
  return register(Tailscale, ListedHosts())


@pytest.fixture
def provider(register):
  provider = register(Cloudflare, Zone())
  provider.listed = {"sage-example.test-w1": {"id": "t1"}, "sage-example.test-w2": {"id": "t2"}}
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


def conforming(hosts, provider, domain):
  """Its route and DNS as its apply would leave them, as a restarted Manager finds them."""
  snapshot = DomainConfig.capture(Domain.get_by_id(domain.id), "example.test")
  hosts.files[("w1", f"{DYNAMIC}/{snapshot.filename}")] = snapshot.route()
  provider.zone[snapshot.dns_comment] = snapshot.dns_records({"id": "t1"})


def applies(manager):
  return sorted(params["domain_id"] for key, _, params, _, _ in queued(manager) if key[0] == "apply_domain")


def writes(hosts):
  return [command for command in hosts.commands if command[1] != "list"]


class TestRequest:
  def test_the_pass_holds_every_domain_visibly(self, manager):
    manager.request_domain_reconciliation()
    assert queued(manager) == [(("reconcile_domains",), ["domain"], {}, {}, False)]

  async def test_a_request_while_one_runs_gets_a_pass_after_it(self, manager, public, hosts):
    seen = []

    def again():
      manager.request_domain_reconciliation()
      manager.task_queue.dispatch_tick()
      seen.append(tuple(len(tasks) for tasks in manager.task_queue.snapshot().values()))

    hosts.while_listing = again
    manager.request_domain_reconciliation()
    await manager.run()
    assert seen == [(1, 1)]
    assert [command for command in hosts.commands if command == ("w1", "list")] == [("w1", "list")] * 2

  async def test_an_apply_requested_while_it_runs_waits_for_it(self, manager, public, hosts):
    seen = []

    def apply():
      manager.request_domain_applies([public.id])
      manager.task_queue.dispatch_tick()
      seen.append([task["name"] for task in manager.task_queue.snapshot()["running"]])

    hosts.while_listing = apply
    manager.request_domain_reconciliation()
    await manager.run()
    assert seen == [["reconcile_domains"]]
    assert hosts.route("w1", public) == fingerprint(public)


class TestEdit:

  async def test_an_edit_in_place_rewrites_its_route_and_removes_nothing(self, manager, public, hosts, provider):
    conforming(hosts, provider, public)
    commands.patch_domain(public.id, {"port": 9090})
    manager.domain_edited(public.id)
    await manager.run()
    assert hosts.route("w1", public) == fingerprint(public)
    assert [command for command in writes(hosts) if "rm -f" in command[1]] == []

  def test_an_edit_has_every_workers_callers_follow_it(self, manager, public):
    manager.domain_edited(public.id)
    assert manager.traefik_networks == [None]


class TestCreateAndDelete:
  def test_a_new_domain_is_applied_and_every_workers_callers_follow_it(self, manager, public):
    manager.domain_created(public.id)
    assert (applies(manager), manager.traefik_networks) == ([public.id], [None])

  def test_a_deleted_domain_is_withdrawn_by_the_pass_and_every_workers_callers_follow_it(self, manager):
    manager.domain_deleted()
    assert [key for key, *_ in queued(manager)] == [("reconcile_domains",)]
    assert manager.traefik_networks == [None]


class TestApplicationEdit:
  async def test_its_headers_reach_the_routes_of_its_domains_and_no_other(self, manager, public, internal, application,
                                                                          hosts, provider):
    other_application = Application.create(project=application.project, name="api", label="API", image="nginx")
    other = Domain.create(name="other", type="public", port=80,
                          container=Container.create(application=other_application, worker="w1"))
    manager.available[other.container_id] = True
    for domain in (public, internal, other):
      conforming(hosts, provider, domain)
    manager.application_edited(application.id, application_commands.patch_application(
        application.id, {"label": "Web 2", "image": "redis"}))
    assert applies(manager) == []
    manager.application_edited(application.id, application_commands.patch_application(
        application.id, {"response_headers": {"X-App": "v1"}}))
    assert applies(manager) == sorted([public.id, internal.id])
    await manager.run()
    for domain in (public, internal):
      assert hosts.route("w1", domain) == fingerprint(domain)
      assert '"X-App": "v1"' in hosts.files[("w1", f"{DYNAMIC}/domain-{domain.id}.yml")]
    assert '"X-App"' not in hosts.files[("w1", f"{DYNAMIC}/domain-{other.id}.yml")]


class TestObservation:
  async def test_after_a_restart_conforming_artifacts_show_it_synced_and_nothing_is_applied(
          self, manager, public, internal, hosts, provider):
    for domain in (public, internal):
      conforming(hosts, provider, domain)
    await manager.reconcile_domains()
    assert {domain.id: state(manager, domain).view.status for domain in (public, internal)} == {
        public.id: "synced", internal.id: "synced"}
    assert (applies(manager), writes(hosts), provider.calls) == ([], [], [])
    assert Domains().route(public.id, "w1") == RouteObservation("present", fingerprint(public))
    assert Domains().dns_conforms(public.id, fingerprint(public)) is True

  @pytest.mark.parametrize("route", ["missing", "older", "not its own"])
  async def test_a_route_that_is_not_the_current_one_is_applied_again(self, manager, public, hosts, provider, route):
    conforming(hosts, provider, public)
    if route == "missing":
      hosts.files.clear()
    elif route == "older":
      hosts.put("w1", public.id, "0" * 64)
    else:
      hosts.files[("w1", f"{DYNAMIC}/domain-{public.id}.yml")] = f"# sage-domain {GONE} {fingerprint(public)}\n"
    await manager.reconcile_domains()
    seen = {"missing": RouteObservation("absent"), "older": RouteObservation("present", "0" * 64),
            "not its own": RouteObservation("present", None)}[route]
    assert (Domains().route(public.id, "w1"), applies(manager)) == (seen, [public.id])
    await manager.run()
    assert hosts.route("w1", public) == fingerprint(public) and state(manager, public).view.status == "synced"

  @pytest.mark.parametrize("available", [False, None])
  async def test_a_stopped_or_unknown_containers_current_route_conforms_and_is_left(self, manager, public, hosts, provider,
                                                                                    available):
    conforming(hosts, provider, public)
    manager.available[public.container_id] = available
    await manager.reconcile_domains()
    assert (applies(manager), writes(hosts)) == ([], [])
    assert hosts.route("w1", public) == fingerprint(public) and state(manager, public).view.status == "synced"

  @pytest.mark.parametrize("available", [False, None])
  async def test_a_stopped_or_unknown_containers_older_route_is_applied_again(self, manager, public, hosts, provider, available):
    conforming(hosts, provider, public)
    hosts.put("w1", public.id, "0" * 64)
    manager.available[public.container_id] = available
    await manager.reconcile_domains()
    assert applies(manager) == [public.id]

  @pytest.mark.parametrize("record", [
      {"name": "shop.example.test", "content": "t2.cfargotunnel.com", "type": "CNAME", "proxied": True},
      {"name": "shop.example.test", "content": "t1.cfargotunnel.com", "type": "CNAME", "proxied": False},
      {"name": "shop.example.test", "content": "100.64.0.2", "type": "A", "proxied": False},
      {"name": "old.example.test", "content": "t1.cfargotunnel.com", "type": "CNAME", "proxied": True},
      None])
  async def test_dns_records_that_are_not_what_its_configuration_gives_are_applied_again(
          self, manager, public, hosts, provider, record):
    conforming(hosts, provider, public)
    comment = f"sage-domain-{public.id}"
    provider.zone.pop(comment)
    if record is not None:
      provider.others.append({"id": "r1", "comment": comment, **record})
    await manager.reconcile_domains()
    assert Domains().dns_conforms(public.id, fingerprint(public)) is False and applies(manager) == [public.id]
    await manager.run()
    assert provider.get_dns_records() == [{"id": f"{comment}/shop.example.test", "comment": comment, "name": "shop.example.test",
                                           "content": "t1.cfargotunnel.com", "type": "CNAME", "proxied": True}]

  async def test_a_public_name_whose_worker_has_no_tunnel_does_not_conform(self, manager, public, hosts, provider):
    conforming(hosts, provider, public)
    provider.listed = {}
    await manager.reconcile_domains()
    assert Domains().dns_conforms(public.id, fingerprint(public)) is False and applies(manager) == [public.id]

  async def test_a_failed_apply_is_tried_again_by_the_pass(self, manager, public, hosts, provider, caplog):
    caplog.set_level("INFO")
    conforming(hosts, provider, public)
    hosts.found["w1"] = "unreachable"
    Domains().record_outcome(public, ApplyOutcome(fingerprint(public), False, "dns", "rate limited"))
    assert state(manager, public).view.status == "error"
    await manager.reconcile_domains()
    assert applies(manager) == [public.id]
    assert "Applying again: shop.example.test (error)." in caplog.messages

  async def test_an_apply_queued_already_is_not_requested_again(self, manager, public, hosts, provider):
    manager.request_domain_applies([public.id])
    [before] = manager.task_queue.snapshot()["queued"]
    await manager.reconcile_domains()
    assert [task["task_id"] for task in manager.task_queue.snapshot()["queued"]] == [before["task_id"]]

  @pytest.mark.parametrize("found, setup", [("unreachable", "succeeded"), ("unknown", "succeeded"), ("reachable", None),
                                            ("reachable", "refused"), ("reachable", "failed")])
  async def test_a_worker_not_reachable_and_set_up_is_not_looked_at(self, manager, public, hosts, provider, found, setup):
    conforming(hosts, provider, public)
    hosts.put("w1", GONE, "0" * 64)
    Domains().record_route(public, "w1", RouteObservation("present", fingerprint(public)))
    hosts.found["w1"] = found
    Workers().record_setup("w1", setup)
    await manager.reconcile_domains()
    assert [command for command in hosts.commands if command[0] == "w1"] == []
    assert hosts.routes("w1") == sorted([f"domain-{public.id}.yml", f"domain-{GONE}.yml"])
    assert Domains().route(public.id, "w1") == RouteObservation("unreachable")

  async def test_a_failed_listing_fails_the_pass_after_the_rest_of_it(self, manager, public, hosts, provider, application, notices):
    moved = Domain.create(name="moved", type="public", port=80,
                          container=Container.create(application=application, worker="w2"))
    hosts.put("w2", GONE, "0" * 64)
    hosts.listing_fails = "w1"
    with pytest.raises(TaskFailed):
      await manager.reconcile_domains()
    assert Domains().route(public.id, "w1") == RouteObservation("unreachable")
    [(level, content, link)] = notices()
    assert (level, content.startswith("The domains could not all be checked: the routing files on w1 could not be listed"), link) == (
        "error", True, f"{MANAGER}/domains")
    assert (hosts.routes("w2"), Domains().route(moved.id, "w2")) == ([], RouteObservation("absent"))
    assert applies(manager) == sorted([public.id, moved.id])

  @pytest.mark.parametrize("failing", ["zone", "tunnels"])
  async def test_without_the_zone_or_the_tunnels_dns_is_not_judged_and_the_pass_fails(
          self, manager, public, hosts, provider, failing):
    conforming(hosts, provider, public)
    Domains().record_dns(public, fingerprint(public), True)
    provider.zone[f"sage-domain-{public.id}"] = {}
    provider.listing_fails = (failing,)
    with pytest.raises(TaskFailed):
      await manager.reconcile_domains()
    assert Domains().dns_conforms(public.id, fingerprint(public)) is True
    assert (state(manager, public).view.status, applies(manager)) == ("synced", [])

  async def test_each_pass_republishes_discovery_failed_ones_included(self, manager, public, hosts, provider):
    await manager.reconcile_domains()
    hosts.listing_fails = "w1"
    with pytest.raises(TaskFailed):
      await manager.reconcile_domains()
    assert manager.discovered == 2

  async def test_the_facts_held_of_domains_gone_are_dropped(self, manager, public, hosts, provider):
    gone = Domain.create(name="gone", type="public", port=80, container=public.container)
    for domain in (public, gone):
      Domains().record_outcome(domain, ApplyOutcome("f1", True))
    Domain.delete().where(Domain.id == gone.id).execute()
    await manager.reconcile_domains()
    assert (Domains().outcome(gone.id), Domains().outcome(public.id)) == (None, ApplyOutcome("f1", True))


class TestCallers:
  """An internal Domain on w1 allowing `app`, which has a container on w2, and a third worker w3 set up."""

  @pytest.fixture
  def called(self, manager, internal, project, hosts, provider):
    app = Application.create(project=project, name="app", label="App", image="x")
    remote = Container.create(application=app, worker="w2")
    DomainCaller.create(domain=internal, application=app)
    Worker.create(hostname="w3", subdomain="green")
    for hostname in ("w2", "w3"):
      hosts.found[hostname], manager.ready[hostname] = "reachable", True
      Workers().record_setup(hostname, "succeeded", "100.64.0.3")
    hosts.networks = {"w2": [f"sage-{remote.id} {remote.id} 172.31.0.0/16, sage-{remote.id},traefik,"]}
    hosts.addresses["w1"] = "100.64.0.1"
    conforming(hosts, provider, internal)
    snapshot = DomainConfig.capture(Domain.get_by_id(internal.id), "example.test")
    expected = worker_fingerprints(snapshot, {"w2": {remote.id: ("172.31.0.0/16",)}}, "100.64.0.1")["w2"]
    return SimpleNamespace(domain=internal, remote=remote, expected=expected)

  async def test_the_pass_records_each_workers_networks_and_sees_the_domain_synced_by_its_file_on_a_callers_worker(
          self, manager, called, hosts):
    hosts.put("w2", called.domain.id, called.expected)
    await manager.reconcile_domains()
    assert Workers().networks("w2") == {called.remote.id: ("172.31.0.0/16",)}
    assert Domains().route(called.domain.id, "w2") == RouteObservation("present", called.expected)
    assert (state(manager, called.domain).view.status, applies(manager)) == ("synced", [])

  async def test_a_callers_worker_without_the_file_or_with_another_has_the_domain_applied(self, manager, called, hosts):
    await manager.reconcile_domains()
    assert applies(manager) == [called.domain.id]

  async def test_a_file_on_a_worker_neither_its_own_nor_a_callers_is_removed_and_a_callers_is_kept(self, manager, called, hosts):
    hosts.put("w2", called.domain.id, called.expected)
    hosts.put("w3", called.domain.id, called.expected)
    await manager.reconcile_domains()
    assert (hosts.routes("w2"), hosts.routes("w3")) == ([f"domain-{called.domain.id}.yml"], [])

  async def test_each_pass_asks_for_traefiks_networks_on_every_worker(self, manager, called):
    await manager.reconcile_domains()
    assert manager.traefik_networks == [None]


class TestWorkerArtifacts:
  """The pass sets up again each worker it works on whose own tunnel or `*.<subdomain>.int` record drifted."""

  @pytest.fixture
  def right(self, manager, workers, hosts, provider):
    hosts.addresses = {"w1": "100.64.0.2", "w2": "100.64.0.3"}
    provider.others = [{"id": f"r-{hostname}", "comment": f"sage-worker-{hostname}", "name": f"*.{subdomain}.int.example.test",
                        "content": hosts.addresses[hostname], "type": "A", "proxied": False}
                       for hostname, subdomain in (("w1", "red"), ("w2", "blue"))]
    return provider

  async def test_workers_whose_tunnel_and_record_are_right_are_left_alone(self, manager, right):
    await manager.reconcile_domains()
    assert manager.converged == []

  async def test_a_worker_whose_record_drifted_is_set_up_again_and_no_other(self, manager, right, hosts):
    hosts.addresses["w2"] = "100.64.0.9"
    await manager.reconcile_domains()
    assert manager.converged == ["w2"]

  async def test_a_worker_whose_tunnel_is_gone_is_set_up_again(self, manager, right):
    del right.listed["sage-example.test-w1"]
    await manager.reconcile_domains()
    assert manager.converged == ["w1"]

  async def test_a_worker_the_pass_does_not_work_on_is_not_checked(self, manager, right):
    right.others = []
    Workers().record_setup("w2", "failed", "100.64.0.3")
    await manager.reconcile_domains()
    assert manager.converged == ["w1"]

  @pytest.mark.parametrize("listing", ["zone", "tunnels"])
  async def test_while_a_listing_fails_no_worker_is_set_up_again(self, manager, right, listing):
    right.others, right.listing_fails = [], (listing,)
    with pytest.raises(TaskFailed):
      await manager.reconcile_domains()
    assert manager.converged == []


class TestCleanup:
  async def test_routes_of_domains_gone_or_bound_to_another_worker_are_removed_in_one_command(
          self, manager, public, hosts, provider, application):
    moved = Domain.create(name="moved", type="public", port=80,
                          container=Container.create(application=application, worker="w2"))
    for hostname, domain_id in (("w1", public.id), ("w1", moved.id), ("w1", GONE), ("w2", moved.id)):
      hosts.put(hostname, domain_id, "0" * 64)
    await manager.reconcile_domains()
    assert (hosts.routes("w1"), hosts.routes("w2")) == ([f"domain-{public.id}.yml"], [f"domain-{moved.id}.yml"])
    assert writes(hosts) == [("w1", "rm -f -- " + " ".join(f"{DYNAMIC}/domain-{domain_id}.yml" for domain_id in sorted((moved.id, GONE))))]

  async def test_a_route_is_never_removed_for_its_containers_state(self, manager, public, hosts, provider):
    conforming(hosts, provider, public)
    manager.available[public.container_id] = False
    await manager.reconcile_domains()
    assert writes(hosts) == [] and hosts.routes("w1") == [f"domain-{public.id}.yml"]

  async def test_a_domain_created_while_the_workers_are_listed_is_not_taken_for_one_gone(self, manager, public, hosts, provider):
    created = []

    def create():
      created.append(Domain.create(name="new", type="public", port=80, container=public.container))
      hosts.put("w1", created[0].id, "0" * 64)

    hosts.while_listing = create
    await manager.reconcile_domains()
    assert f"domain-{created[0].id}.yml" in hosts.routes("w1")

  async def test_a_removal_that_fails_on_one_worker_fails_the_pass_and_the_others_go_on(self, manager, public, hosts, provider):
    for hostname in ("w1", "w2"):
      hosts.put(hostname, GONE, "0" * 64)
      hosts.put(hostname, "fedcba9876543210", "0" * 64)
    original = hosts.exec_command

    async def exec_command(hostname, command, timeout=300, listing=False):
      if hostname == "w1" and command.startswith("rm -f "):
        raise Exception("Error executing command on w1: exit code 1")
      return await original(hostname, command, timeout)

    hosts.exec_command = exec_command
    with pytest.raises(TaskFailed):
      await manager.reconcile_domains()
    assert (len(hosts.routes("w1")), hosts.routes("w2")) == (2, [])

  async def test_the_dns_records_of_domains_gone_are_removed_and_no_others(self, manager, public, hosts, provider):
    conforming(hosts, provider, public)
    provider.zone[f"sage-domain-{GONE}"] = {"gone.example.test": "t1.cfargotunnel.com"}
    provider.others = [{"id": "w", "comment": "sage-worker-w1", "name": "*.red.int.example.test", "content": "100.64.0.2",
                        "type": "A", "proxied": False},
                       {"id": "u", "comment": None, "name": "www.example.test", "content": "example.org", "type": "CNAME",
                        "proxied": True}]
    await manager.reconcile_domains()
    assert provider.calls == [({f"sage-domain-{GONE}": {}}, {})]
    assert (provider.zone[f"sage-domain-{GONE}"], len(provider.others)) == ({}, 2)

  async def test_a_failed_dns_removal_fails_the_pass(self, manager, public, hosts, provider):
    provider.zone[f"sage-domain-{GONE}"] = {"gone.example.test": "t1.cfargotunnel.com"}
    provider.fails = "rate limited"
    with pytest.raises(TaskFailed):
      await manager.reconcile_domains()

  @pytest.mark.parametrize("stage", ["listing", "removal"])
  async def test_cancellation_during_either_gather_raises_task_cancelled(self, manager, public, hosts, provider, stage):
    hosts.put("w1", GONE, "0" * 64)
    token = CancelToken(asyncio.get_running_loop())
    original = hosts.exec_command

    async def exec_and_cancel(hostname, command, timeout=300, listing=False):
      if stage == "listing" and command.startswith(routes_command(DYNAMIC)):
        token.cancel(shutdown=True)
        check_cancelled()
      if stage == "removal" and command.startswith("rm -f "):
        token.cancel(shutdown=True)
        check_cancelled()
      return await original(hostname, command, timeout, listing=listing)

    hosts.exec_command = exec_and_cancel
    var = cancel_token.set(token)
    try:
      with pytest.raises(TaskCancelled) as info:
        await manager.reconcile_domains()
      assert info.value.shutdown is True
    finally:
      cancel_token.reset(var)
