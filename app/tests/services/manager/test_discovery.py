import asyncio
from datetime import timedelta

import pytest

import config
from services.db.models import Container, Domain, Worker
from services.domains.decisions import RouteObservation
from services.domains.state import Domains
from services.workers.state import Workers
from tests.services.manager.test_domain_apply import (DYNAMIC, HOME, MANAGER, Hosts, Manager, Provider, certs, dns_hash, fingerprint, hosts, manager,
                                                      provider, queued, workers)
from utils.common import utcnow
from utils.logging import TaskFailed

__all__ = ["DYNAMIC", "HOME", "Hosts", "Manager", "Provider", "certs", "hosts", "manager", "provider", "workers"]


@pytest.fixture
def shop(application, workers, manager):
  """A public `shop` service with a name on each worker, both synced."""
  domains = []
  for hostname, name in (("w1", "a"), ("w2", "b")):
    container = Container.create(application=application, worker=hostname)
    manager.available[container.id], manager.ready[hostname] = True, True
    domain = Domain.create(name=name, type="public", port=80, container=container, service="shop")
    mark_synced(domain, hostname)
    domains.append(domain)
  return domains


def mark_synced(domain, hostname=None):
  Domains().record_route(domain, hostname or domain.container.worker_id, RouteObservation("present", fingerprint(domain)))
  Domains().record_dns(domain, dns_hash(domain), True)


def discovery_writes(hosts, hostname):
  return [cmd for host, cmd in hosts.commands
          if host == hostname and (cmd.startswith(f"write {DYNAMIC}/_discovery-") or "_discovery-" in cmd and cmd.startswith("rm "))]


class TestPublication:
  async def test_a_worker_held_by_its_setup_waits_and_the_others_do_not(self, manager, hosts, shop):
    release = asyncio.Event()

    async def converge_worker(hostname):
      await release.wait()

    manager.add_task(task=converge_worker, key=("converge_worker", "w1"), scopes={"worker:w1"}, executor="main",
                     params={"hostname": "w1"})
    manager.task_queue.dispatch_tick()
    manager.wake_routing()
    manager.task_queue.dispatch_tick()
    while not hosts.discovery("w2"):
      await asyncio.sleep(0)
    assert [tuple(task["key"]) for task in manager.task_queue.snapshot()["queued"]] == [("reconcile_worker", "w1")]
    release.set()
    await manager.run()
    assert set(hosts.discovery("w1")) == {"_discovery-public-shop.yml"}

  async def test_every_service_is_written_with_its_names_and_its_proof_in_its_first_line(self, manager, hosts, shop):
    await manager.reconcile_worker("w1")
    assert hosts.endpoints("w1", "_discovery-public-shop.yml") == '"a.example.test";online, "b.example.test";online'
    assert hosts.proof("w1", "_discovery-public-shop.yml").startswith("# sage-discovery ")
    assert discovery_writes(hosts, "w1") == [f"write {DYNAMIC}/_discovery-public-shop.yml"]

  async def test_a_name_that_can_not_be_used_is_listed_offline(self, manager, hosts, shop):
    manager.ready["w2"] = False
    await manager.reconcile_worker("w1")
    assert hosts.endpoints("w1", "_discovery-public-shop.yml") == '"a.example.test";online, "b.example.test";online=?0'

  @pytest.mark.parametrize("listed, online", [
      (None, True), ({"w2": "healthy"}, True), ({"w2": "degraded"}, True), ({"w2": "down"}, False), ({"w2": "inactive"}, False),
      ({}, False)], ids=["never listed", "healthy", "degraded", "down", "inactive", "deleted"])
  async def test_a_public_name_is_offline_only_while_its_workers_tunnel_is_known_to_be_down(
          self, manager, hosts, provider, shop, listed, online):
    if listed is not None:
      provider.tunnels_listed_at = utcnow()
      provider.tunnel_health = {f"sage-example.test-{hostname}": health for hostname, health in ({"w1": "healthy"} | listed).items()}
    await manager.reconcile_worker("w1")
    assert hosts.endpoints("w1", "_discovery-public-shop.yml") == (
        f'"a.example.test";online, "b.example.test";{"online" if online else "online=?0"}')

  @pytest.mark.parametrize("type", ["internal", "tcp"])
  async def test_a_name_reached_over_the_tailnet_stays_online_while_its_workers_tunnel_is_down(
          self, manager, hosts, provider, shop, type):
    domain = Domain.create(name="db", type=type, port=80, container=shop[1].container, namespace_worker="w2", service="db")
    await manager.reconcile_worker("w2")
    Domains().record_dns(domain, dns_hash(domain), True)
    provider.tunnel_health, provider.tunnels_listed_at = {"sage-example.test-w2": "down"}, utcnow()
    await manager.reconcile_worker("w1")
    assert hosts.endpoints("w1", "_discovery-internal-db.yml") == '"db.blue.int.example.test";online'

  async def test_a_name_without_a_service_is_not_listed(self, manager, hosts, shop):
    Domain.create(name="d", type="public", port=80, container=shop[0].container)
    await manager.reconcile_worker("w1")
    assert set(hosts.discovery("w1")) == {"_discovery-public-shop.yml"}
    assert hosts.endpoints("w1", "_discovery-public-shop.yml") == '"a.example.test";online, "b.example.test";online'

  async def test_nothing_is_written_while_every_files_proof_is_current(self, manager, hosts, shop):
    await manager.reconcile_worker("w1")
    hosts.commands.clear()
    await manager.reconcile_worker("w1")
    assert discovery_writes(hosts, "w1") == []

  async def test_a_forced_reconcile_writes_discovery_though_current(self, manager, hosts, shop):
    await manager.reconcile_worker("w1")
    hosts.commands.clear()
    await manager._reconcile_worker_control("w1", force=True)
    assert discovery_writes(hosts, "w1") == [f"write {DYNAMIC}/_discovery-public-shop.yml"]

  async def test_a_change_of_availability_rewrites_the_file_with_its_new_proof(self, manager, hosts, shop):
    await manager.reconcile_worker("w1")
    before = hosts.proof("w1", "_discovery-public-shop.yml")
    manager.available[shop[1].container_id] = False
    await manager.reconcile_worker("w1")
    assert hosts.endpoints("w1", "_discovery-public-shop.yml") == '"a.example.test";online, "b.example.test";online=?0'
    assert hosts.proof("w1", "_discovery-public-shop.yml") != before

  async def test_a_stale_service_is_removed_after_the_new_ones_are_written(self, manager, hosts, shop):
    for name in ("_discovery-public-old.yml", "_discovery-internal-gone.yml"):
      hosts.files[("w1", f"{DYNAMIC}/{name}")] = "http: {}\n"
    await manager.reconcile_worker("w1")
    assert set(hosts.discovery("w1")) == {"_discovery-public-shop.yml"}
    assert discovery_writes(hosts, "w1") == [
        f"write {DYNAMIC}/_discovery-public-shop.yml",
        f"rm -f -- {DYNAMIC}/_discovery-internal-gone.yml {DYNAMIC}/_discovery-public-old.yml"]

  async def test_a_failed_discovery_write_fails_reconcile(self, manager, hosts, shop, notices):
    hosts.fails = "_discovery-public-shop.yml"
    with pytest.raises(TaskFailed):
      await manager.reconcile_worker("w1")
    assert hosts.discovery("w1") == {}
    [(level, content, link)] = notices()
    assert (level, "Error writing" in content, link) == ("error", True, f"{MANAGER}/workers/w1")


class TestNotKnownYet:
  async def test_a_name_not_known_yet_keeps_its_published_availability_while_a_known_one_changes(self, manager, hosts, shop):
    await manager.reconcile_worker("w1")
    manager.available[shop[1].container_id] = None
    manager.available[shop[0].container_id] = False
    await manager.reconcile_worker("w1")
    assert hosts.endpoints("w1", "_discovery-public-shop.yml") == '"a.example.test";online=?0, "b.example.test";online'

  async def test_a_name_not_known_is_offline_once_the_manager_has_run_for_the_hold(self, clock, manager, hosts, shop):
    await manager.reconcile_worker("w1")
    manager.ready["w2"] = None
    clock.advance(timedelta(seconds=config.UNKNOWN_HOLD_SECONDS - 1))
    await manager.reconcile_worker("w1")
    assert hosts.endpoints("w1", "_discovery-public-shop.yml") == '"a.example.test";online, "b.example.test";online'
    clock.advance(timedelta(seconds=1))
    await manager.reconcile_worker("w1")
    assert hosts.endpoints("w1", "_discovery-public-shop.yml") == '"a.example.test";online, "b.example.test";online=?0'


class TestDiscoveryDns:
  async def test_internal_name_points_at_workable_workers_and_public_at_platform_tunnel(
          self, manager, hosts, provider, workers):
    manager.ready["w2"] = False
    Worker.create(hostname="w3", subdomain="green")
    hosts.found["w3"], hosts.addresses["w3"] = "unreachable", "100.64.0.4"
    provider.others = [
        {"comment": "sage-discovery-w3", "name": "discovery.int.example.test", "content": "100.64.0.4", "type": "A", "proxied": False},
        {"comment": "sage-discovery-gone", "name": "discovery.int.example.test", "content": "100.64.0.9", "type": "A", "proxied": False},
        {"comment": "sage-worker-w1", "name": "*.red.int.example.test", "content": "100.64.0.2", "type": "A", "proxied": False},
        {"comment": "sage-tunnel", "name": "old.example.test", "content": "x.cfargotunnel.com", "type": "CNAME", "proxied": True}]
    await manager.reconcile_dns()
    assert provider.listings == 1
    assert provider.held() == [
        ("sage-discovery-w1", "discovery.int.example.test", "100.64.0.2", "A", False),
        ("sage-discovery-w2", "discovery.int.example.test", "100.64.0.3", "A", False),
        ("sage-tunnel", "discovery.example.test", "tunnel-platform.cfargotunnel.com", "CNAME", True),
        ("sage-worker-w1", "*.red.int.example.test", "100.64.0.2", "A", False)]

  @pytest.mark.parametrize("found, setup, kept", [
      ("unobserved", None, True), ("unknown", "succeeded", True), ("reachable", None, True),
      ("unreachable", None, False), ("reachable", "failed", False), ("reachable", "refused", False)])
  async def test_a_worker_known_to_be_out_loses_its_record_and_one_not_known_yet_keeps_it(
          self, manager, hosts, provider, workers, found, setup, kept):
    provider.others = [{"comment": "sage-discovery-w2", "name": "discovery.int.example.test", "content": "100.64.0.9",
                        "type": "A", "proxied": False}]
    hosts.found["w2"] = found
    Workers().record_setup("w2", setup)
    await manager.reconcile_dns()
    assert [content for comment, _, content, *_ in provider.held() if comment == "sage-discovery-w2"] == (
        ["100.64.0.9"] if kept else [])

  @pytest.mark.parametrize("found, tunnel, kept", [("unreachable", "healthy", True), ("unreachable", "down", False),
                                                   ("unknown", "healthy", True), ("unknown", "down", False)])
  async def test_a_worker_answering_only_through_its_tunnel_keeps_its_record(
          self, clock, manager, hosts, provider, workers, found, tunnel, kept):
    provider.others = [{"comment": "sage-discovery-w2", "name": "discovery.int.example.test", "content": "100.64.0.9",
                        "type": "A", "proxied": False}]
    hosts.found["w2"], provider.tunnel_statuses["sage-example.test-w2"] = found, tunnel
    Workers().record_setup("w2", None if found == "unreachable" else "succeeded")
    clock.advance(timedelta(seconds=config.UNKNOWN_HOLD_SECONDS))
    await manager.reconcile_dns()
    assert [content for comment, _, content, *_ in provider.held() if comment == "sage-discovery-w2"] == (
        ["100.64.0.9"] if kept else [])

  async def test_platform_restore_renews_the_hold_for_unknown_workers(self, clock, manager, hosts, provider, workers):
    await manager.reconcile_dns()
    before = provider.held()
    assert any(comment == "sage-discovery-w1" for comment, *_ in before)
    clock.advance(timedelta(hours=1))
    Workers().clear()
    clock.advance(timedelta(seconds=config.UNKNOWN_HOLD_SECONDS - 1))
    await manager.reconcile_dns()
    assert provider.held() == before
    clock.advance(timedelta(seconds=1))
    await manager.reconcile_dns()
    assert not any(comment == "sage-discovery-w1" for comment, *_ in provider.held())


class TestHoldExpiry:
  async def test_an_unknown_domain_hold_expiring_republishes_discovery_once(self, clock, manager, hosts, shop):
    await manager.reconcile_worker("w1")
    assert hosts.endpoints("w1", "_discovery-public-shop.yml") == '"a.example.test";online, "b.example.test";online'
    manager.ready["w1"] = None
    manager.check_discovery_holds()
    assert queued(manager) == []
    clock.advance(timedelta(seconds=config.UNKNOWN_HOLD_SECONDS - 1))
    manager.check_discovery_holds()
    assert queued(manager) == []
    clock.advance(timedelta(seconds=1))
    manager.check_discovery_holds()
    assert sorted(key for key, *_ in queued(manager)) == [("reconcile_worker", "w1"), ("reconcile_worker", "w2")]
    await manager.run()
    assert hosts.endpoints("w1", "_discovery-public-shop.yml") == '"a.example.test";online=?0, "b.example.test";online'
    manager.check_discovery_holds()
    assert queued(manager) == []

  @pytest.mark.parametrize("found, setup, tunnel, expires", [
      ("unobserved", None, None, True), ("reachable", None, None, True),
      ("unknown", "succeeded", None, False), ("unreachable", None, "healthy", False)])
  def test_dns_membership_hold_expiry_requests_dns_reconcile(
          self, clock, manager, hosts, provider, workers, found, setup, tunnel, expires):
    hosts.found["w2"] = found
    Workers().record_setup("w2", setup)
    if tunnel is not None:
      provider.tunnel_statuses["sage-example.test-w2"] = tunnel
    manager.check_discovery_holds()
    assert queued(manager) == []
    clock.advance(timedelta(seconds=config.UNKNOWN_HOLD_SECONDS))
    manager.check_discovery_holds()
    assert [key for key, *_ in queued(manager)] == ([("reconcile_dns",)] if expires else [])
    if expires:
      for task in list(manager.task_queue.snapshot()["queued"]):
        manager.task_queue.cancel_task(task["task_id"])
      manager.check_discovery_holds()
      assert queued(manager) == []

  def test_a_failed_hold_expiry_request_is_retried_at_the_next_check(self, clock, manager, hosts, shop, monkeypatch):
    manager.ready["w1"] = None
    calls, request = [], manager.request_worker_reconcile

    def failing_once(*args, **kwargs):
      calls.append(True)
      if len(calls) == 1:
        raise RuntimeError("database is locked")
      return request(*args, **kwargs)

    monkeypatch.setattr(manager, "request_worker_reconcile", failing_once)
    clock.advance(timedelta(seconds=config.UNKNOWN_HOLD_SECONDS))
    manager.check_discovery_holds()
    assert len(calls) == 1 and queued(manager) == []
    manager.check_discovery_holds()
    assert len(calls) == 2 and any(key == ("reconcile_worker", "w1") for key, *_ in queued(manager))
    manager.check_discovery_holds()
    assert len(calls) == 2
