import asyncio

import pytest

from services.applications import commands as application_commands
from services.cloudflare import cloudflare_scope
from services.db.models import Application, Container, Domain, Worker
from services.domains import commands
from services.domains.decisions import RouteObservation
from services.domains.state import Domains
from services.workers.state import Workers
from tests.services.manager.test_domain_apply import (DYNAMIC, HOME, Hosts, Manager, Provider, certs, conforming, container, dns_hash, fingerprint,
                                                      hosts, internal, manager, provider, public, queued, state, workers)
from utils.cancel import CancelToken, TaskCancelled, cancel_token
from utils.logging import TaskFailed

GONE = "0123456789abcdef"

__all__ = ["DYNAMIC", "HOME", "Hosts", "Manager", "Provider", "certs", "container", "hosts", "internal", "manager", "provider",
           "public", "workers"]


class TestDnsReconcileRequests:
  def test_a_change_takes_the_place_of_a_waiting_pass_and_a_pass_never_that_of_a_change(self, manager):
    manager.request_dns_reconcile(scheduled=True)
    manager.request_dns_reconcile(scheduled=True)
    assert queued(manager) == [(("reconcile_dns",), [cloudflare_scope()], {}, {}, True)]
    manager.request_dns_reconcile()
    manager.request_dns_reconcile(scheduled=True)
    assert queued(manager) == [(("reconcile_dns",), [cloudflare_scope()], {}, {}, False)]


class TestWakeups:
  def test_create_edit_and_delete_wake_routing(self, manager, public):
    manager.domain_created(public.id)
    assert {key for key, *_ in queued(manager)} == {("reconcile_worker", "w1"), ("reconcile_worker", "w2"), ("reconcile_dns",)}

    for task in list(manager.task_queue.snapshot()["queued"]):
      manager.task_queue.cancel_task(task["task_id"])
    commands.patch_domain(public.id, {"port": 9090})
    manager.domain_edited(public.id)
    assert {key for key, *_ in queued(manager)} == {("reconcile_worker", "w1"), ("reconcile_worker", "w2"), ("reconcile_dns",)}

    for task in list(manager.task_queue.snapshot()["queued"]):
      manager.task_queue.cancel_task(task["task_id"])
    manager.domain_deleted()
    assert {key for key, *_ in queued(manager)} == {("reconcile_worker", "w1"), ("reconcile_worker", "w2"), ("reconcile_dns",)}

  async def test_application_edit_wakes_routing_when_route_fields_change_and_domains_converge(
          self, manager, public, internal, application, hosts, provider):
    other_application = Application.create(project=application.project, name="api", label="API", image="nginx")
    other = Domain.create(name="other", type="public", port=80,
                          container=Container.create(application=other_application, worker="w2"))
    manager.available[other.container_id] = True
    for domain in (public, internal, other):
      conforming(hosts, provider, domain)
    manager.application_edited(application.id, application_commands.patch_application(
        application.id, {"label": "Web 2", "image": "redis"}))
    assert queued(manager) == []
    manager.application_edited(application.id, application_commands.patch_application(
        application.id, {"response_headers": {"X-App": "v1"}}))
    assert {key for key, *_ in queued(manager)} == {("reconcile_worker", "w1")}
    for domain in (public, internal):
      Domains().record_dns(domain, dns_hash(domain), True)
    await manager.run()
    for domain in (public, internal):
      assert hosts.route("w1", domain) == fingerprint(domain)
      assert '"X-App": "v1"' in hosts.files[("w1", f"{DYNAMIC}/domain-{domain.id}.yml")]
      fresh = Domain.get_by_id(domain.id)
      assert manager.domain_states([fresh])[domain.id].view.status == "synced"
    assert '"X-App"' not in hosts.files[("w2", f"{DYNAMIC}/domain-{other.id}.yml")]

  async def test_an_env_edit_applies_again_only_the_routes_whose_headers_refer_to_env_values(
          self, manager, public, application, hosts):
    other_application = Application.create(project=application.project, name="api", label="API", image="nginx",
                                           response_headers={"X-App": "v1"})
    Domain.create(name="other", type="public", port=80, container=Container.create(application=other_application, worker="w2"))
    def sent(): return hosts.files[("w1", f"{DYNAMIC}/domain-{public.id}.yml")]

    manager.application_edited(application.id, application_commands.patch_application(application.id, {"env": "V=1"}))
    manager.env_edited()
    assert queued(manager) == []

    manager.application_edited(application.id, application_commands.patch_application(
        application.id, {"response_headers": {"X-V": "${app.V} ${project.P} ${global.G}"}, "env": "V=2"}))
    application_commands.patch_project("demo", {"env": "P=3"})
    application_commands.patch_global_env({"env": "G=4"})
    await manager.run()
    assert '"X-V": "2 3 4"' in sent()

    manager.application_edited(application.id, application_commands.patch_application(application.id, {"env": "V=5"}))
    assert {key for key, *_ in queued(manager)} == {("reconcile_worker", "w1")}
    await manager.run()
    assert '"X-V": "5 3 4"' in sent()

    application_commands.patch_project("demo", {"env": "P=4"})
    manager.env_edited("demo")
    assert {key for key, *_ in queued(manager)} == {("reconcile_worker", "w1")}
    await manager.run()
    assert '"X-V": "5 4 4"' in sent()

    application_commands.patch_global_env({"env": "G=6"})
    manager.env_edited()
    assert {key for key, *_ in queued(manager)} == {("reconcile_worker", "w1")}
    await manager.run()
    assert '"X-V": "5 4 6"' in sent()


class TestDnsReconcile:
  async def test_lists_zone_once_syncs_drifted_cname_and_discovery_and_does_not_wake_workers_on_noop(
          self, manager, public, internal, hosts, provider):
    await manager.reconcile_dns()
    assert provider.listings == 1
    assert provider.zone[f"sage-domain-{public.id}"] == {"shop.example.test": "t1.cfargotunnel.com"}
    assert provider.zone["sage-tunnel"] == {"discovery.example.test": "tunnel-platform.cfargotunnel.com"}
    assert Domains().dns_conforms(public.id, dns_hash(public)) is True
    assert Domains().dns_conforms(internal.id, dns_hash(internal)) is True
    # DNS changed on first pass -> woke worker reconcilers.
    assert {key for key, *_ in queued(manager)} == {("reconcile_worker", "w1"), ("reconcile_worker", "w2")}
    for task in list(manager.task_queue.snapshot()["queued"]):
      manager.task_queue.cancel_task(task["task_id"])

    # Second pass with no DNS drift: does NOT write domain CNAMEs and does NOT wake worker reconcilers!
    provider.calls.clear()
    await manager.reconcile_dns()
    assert not any(f"sage-domain-{public.id}" in records for records, _ in provider.calls)
    assert queued(manager) == []

  async def test_orphaned_domain_dns_records_are_removed_and_non_sage_records_kept(self, manager, public, hosts, provider):
    conforming(hosts, provider, public)
    provider.zone[f"sage-domain-{GONE}"] = {"gone.example.test": "t1.cfargotunnel.com"}
    provider.others = [{"id": "w", "comment": "sage-worker-w1", "name": "*.red.int.example.test", "content": "100.64.0.2",
                        "type": "A", "proxied": False},
                       {"id": "u", "comment": None, "name": "www.example.test", "content": "example.org", "type": "CNAME",
                        "proxied": True}]
    await manager.reconcile_dns()
    assert provider.zone[f"sage-domain-{GONE}"] == {}
    assert any(r["name"] == "www.example.test" for r in provider.others)

  async def test_missing_worker_tunnel_records_dns_error_and_fails(self, manager, public, hosts, provider, notices):
    provider.listed = {}
    with pytest.raises(TaskFailed):
      await manager.reconcile_dns()
    assert Domains().dns_conforms(public.id, dns_hash(public)) is False
    view = state(manager, public).view
    assert (view.status, view.reason, view.error) == ("error", "dns", "Worker w1 has no tunnel.")
    assert len(notices()) == 1

  async def test_dns_write_failure_records_error_and_clears_on_next_success(self, manager, public, hosts, provider, notices):
    provider.fails = "rate limited"
    with pytest.raises(TaskFailed):
      await manager.reconcile_dns()
    view = state(manager, public).view
    assert (view.status, view.reason, view.error) == ("error", "dns", "rate limited")

    provider.fails = None
    await manager.reconcile_dns()
    assert Domains().dns_conforms(public.id, dns_hash(public)) is True
    assert Domains().dns_error(public.id, dns_hash(public)) is None

  async def test_reusing_a_public_name_after_delete_succeeds_in_one_pass(self, manager, container, hosts, provider):
    # Previous domain GONE owned shop.example.test and was deleted; new domain reuses shop.example.test.
    provider.zone[f"sage-domain-{GONE}"] = {"shop.example.test": "t2.cfargotunnel.com"}
    reused = Domain.create(name="shop", type="public", port=8080, container=container)
    await manager.reconcile_dns()
    assert provider.zone[f"sage-domain-{GONE}"] == {}
    assert provider.zone[f"sage-domain-{reused.id}"] == {"shop.example.test": "t1.cfargotunnel.com"}
    assert Domains().dns_conforms(reused.id, dns_hash(reused)) is True

  async def test_reusing_a_public_name_after_rename_succeeds_in_one_pass(self, manager, container, hosts, provider):
    # Existing domain d1 owned shop.example.test and was renamed to old-shop; d2 now claims shop.example.test.
    d1 = Domain.create(name="old-shop", type="public", port=8080, container=container)
    provider.zone[f"sage-domain-{d1.id}"] = {"shop.example.test": "t1.cfargotunnel.com"}
    d2 = Domain.create(name="shop", type="public", port=8081, container=container)
    await manager.reconcile_dns()
    assert provider.zone[f"sage-domain-{d1.id}"] == {"old-shop.example.test": "t1.cfargotunnel.com"}
    assert provider.zone[f"sage-domain-{d2.id}"] == {"shop.example.test": "t1.cfargotunnel.com"}
    assert Domains().dns_conforms(d1.id, dns_hash(d1)) is True
    assert Domains().dns_conforms(d2.id, dns_hash(d2)) is True

  async def test_worker_becoming_workable_mid_reconcile_dns_is_not_falsely_flagged_drifted(
          self, manager, workers, hosts, provider):
    # w1 is workable and has its records; w2 is NOT workable before listing, and becomes workable during get_dns_records
    # (after the zone/tunnels snapshot was taken, without its records in the stale snapshot).
    provider.others = [{"id": "r-w1", "comment": "sage-worker-w1", "name": "*.red.int.example.test",
                        "content": hosts.addresses["w1"], "type": "A", "proxied": False}]
    Workers().record_setup("w2", None)
    del provider.listed["sage-example.test-w2"]
    original = provider.get_dns_records

    def become_workable(name=None):
      Workers().record_setup("w2", "succeeded", hosts.addresses["w2"])
      return original(name)

    provider.get_dns_records = become_workable
    await manager.reconcile_dns()
    assert manager.converged == []

  async def test_non_workable_workers_are_marked_unreachable(self, manager, public, hosts, provider):
    Domains().record_route(public, "w1", RouteObservation("present", fingerprint(public)))
    hosts.found["w1"] = "unreachable"
    await manager.reconcile_dns()
    assert Domains().route(public.id, "w1") == RouteObservation("unreachable")

  @pytest.mark.parametrize("failing", ["zone", "tunnels"])
  async def test_zone_or_tunnel_listing_failure_preserves_prior_dns_state_and_fails(
          self, manager, public, hosts, provider, failing):
    conforming(hosts, provider, public)
    Domains().record_dns(public, dns_hash(public), True)
    provider.zone[f"sage-domain-{public.id}"] = {}
    provider.listing_fails = (failing,)
    with pytest.raises(TaskFailed):
      await manager.reconcile_dns()
    assert Domains().dns_conforms(public.id, dns_hash(public)) is True

  async def test_deleted_domains_are_forgotten_from_memory(self, manager, public, hosts, provider):
    gone = Domain.create(name="gone", type="public", port=80, container=public.container)
    for domain in (public, gone):
      Domains().record_route(domain, "w1", RouteObservation("present", "f1"))
    Domain.delete().where(Domain.id == gone.id).execute()
    await manager.reconcile_dns()
    assert Domains().route(gone.id, "w1") == RouteObservation("unobserved")
    assert Domains().route(public.id, "w1") == RouteObservation("present", "f1")

  @staticmethod
  def worker_record(hostname, subdomain, content):
    return {"id": f"r-{hostname}-{subdomain}", "comment": f"sage-worker-{hostname}", "name": f"*.{subdomain}.int.example.test",
            "content": content, "type": "A", "proxied": False}

  async def test_a_subdomain_taken_over_from_an_offline_worker_leads_to_its_new_worker_only(self, manager, workers, hosts, provider):
    # w2 went offline with `blue`, which w1 has now: neither setup removes w2's record.
    Workers().record_setup("w2", None)
    Worker.update(subdomain="old").where(Worker.hostname == "w2").execute()
    Worker.update(subdomain="blue").where(Worker.hostname == "w1").execute()
    mine = self.worker_record("w1", "blue", hosts.addresses["w1"])
    user = {"id": "u", "comment": "mine", "name": "*.blue.int.example.test", "content": "10.0.0.1", "type": "A", "proxied": False}
    provider.others = [self.worker_record("w2", "blue", "100.64.0.3"), mine, user]
    await manager.reconcile_dns()
    assert [record for record in provider.others if record["name"] == "*.blue.int.example.test"] == [mine, user]
    assert manager.converged == []

  async def test_a_workers_record_stays_while_no_other_worker_has_its_name(self, manager, workers, hosts, provider):
    # Given up by w2 but not taken; and that of a worker Sage doesn't know, as after a platform restore.
    Workers().record_setup("w2", None)
    Worker.update(subdomain="old").where(Worker.hostname == "w2").execute()
    kept = [self.worker_record("w1", "red", hosts.addresses["w1"]), self.worker_record("w2", "blue", "100.64.0.3"),
            self.worker_record("w9", "green", "100.64.0.9")]
    provider.others = list(kept)
    await manager.reconcile_dns()
    assert [record for record in provider.others if record["comment"].startswith("sage-worker-")] == kept

  async def test_a_record_of_a_worker_sage_no_longer_knows_goes_once_another_has_its_name(self, manager, workers, hosts, provider):
    provider.others = [self.worker_record("w1", "red", hosts.addresses["w1"]), self.worker_record("w9", "red", "100.64.0.9"),
                       self.worker_record("w2", "blue", hosts.addresses["w2"])]
    await manager.reconcile_dns()
    assert not any(record["comment"] == "sage-worker-w9" for record in provider.others)

  async def test_a_record_that_could_not_be_removed_is_told(self, manager, workers, hosts, provider, notices, monkeypatch):
    def fails(record):
      raise Exception("rate limited")

    monkeypatch.setattr(provider, "delete_record", fails)
    provider.others = [self.worker_record("w1", "red", hosts.addresses["w1"]), self.worker_record("w9", "red", "100.64.0.9")]
    with pytest.raises(TaskFailed):
      await manager.reconcile_dns()
    [(_, text, _)] = notices()
    assert "*.red.int.example.test still leads to worker w9 too: rate limited" in text

  async def test_worker_cloudflare_drift_queues_worker_convergence(self, manager, workers, hosts, provider):
    provider.others = [{"id": f"r-{hostname}", "comment": f"sage-worker-{hostname}", "name": f"*.{subdomain}.int.example.test",
                        "content": hosts.addresses[hostname], "type": "A", "proxied": False}
                       for hostname, subdomain in (("w1", "red"), ("w2", "blue"))]
    await manager.reconcile_dns()
    assert manager.converged == []

    hosts.addresses["w2"] = "100.64.0.9"
    await manager.reconcile_dns()
    assert manager.converged == ["w2"]

    manager.converged.clear()
    del provider.listed["sage-example.test-w1"]
    await manager.reconcile_dns()
    assert sorted(manager.converged) == ["w1", "w2"]

  async def test_cancellation_raises_task_cancelled(self, manager, public, hosts, provider):
    token = CancelToken(asyncio.get_running_loop())
    original = provider.get_dns_records

    def cancel_on_list(name=None):
      token.cancel(shutdown=True)
      return original(name)

    provider.get_dns_records = cancel_on_list
    var = cancel_token.set(token)
    try:
      with pytest.raises(TaskCancelled) as info:
        await manager.reconcile_dns()
      assert info.value.shutdown is True
    finally:
      cancel_token.reset(var)
