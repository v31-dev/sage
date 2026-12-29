import itertools
import subprocess
from datetime import datetime, timedelta

import pytest

import config
from services.tailscale import Mismatch
from services.worker_reports import ContainerReading, Received, Snapshot
from services.workers.decisions import (REPAIRED, SETUPS, SSH, STATUSES, TUNNELS, WorkerFacts, WorkerOwner, WorkerReport, addressable, alias_changes,
                                        cloudflare_drift, connectivity, correction, decide_worker, discovery_member, dns_exceptions, edge_subnets,
                                        parse_aliases, parse_networks, reboot_outcome, repair_targets, report_of, stack_services, status_change,
                                        stray_traefik_files, traefik_network_changes, workable, worker_claim_refusal, worker_owner)
from services.workers.rendering import NOT_OWNED, NOT_OWNED_STATUS, claim_command, owner_check_command, traefik_files_command

GOOD = WorkerReport("known", True)
LATE = config.REPORT_STARTUP_GRACE_SECONDS + 1
REASONS = {None, "renamed", "replaced", "unreachable", "ssh_unreachable", "tailnet_unreachable", "manager_offline", "unobserved", "owned_elsewhere",
           "other_worker", "setup_failed", "not_reporting", "stack_down", "traefik_down", "traefik_unchecked"}


def facts(ssh="reachable", setup="succeeded", report=GOOD, tasks=(), since=LATE, tunnel=None, set_up_as=None,
          mismatch=None):
  return WorkerFacts(ssh, setup, report, frozenset(tasks), since, tunnel, set_up_as=set_up_as, mismatch=mismatch)


SCENARIOS = {
    "a removal under way": (facts(tasks=["remove_worker", "add_worker"]), "removing", None),
    "an addition under way": (facts(ssh="unreachable", tasks=["add_worker", "reboot_worker"]), "adding", None),
    "a repair under way": (facts(ssh="unreachable", tasks=["repair_worker"], mismatch=Mismatch("replaced")), "repairing", None),
    "a reboot under way": (facts(ssh="unreachable", tasks=["reboot_worker"]), "rebooting", None),
    "its SSH server does not answer and its tunnel is not known": (facts(ssh="unreachable"), "offline", "ssh_unreachable"),
    "neither its SSH server nor its tunnel answers": (facts(ssh="unreachable", setup=None, tunnel="down"), "offline", "unreachable"),
    "its SSH server does not answer and its tunnel never connected": (facts(ssh="unreachable", tunnel="inactive"), "offline",
                                                                      "unreachable"),
    "only its tunnel answers": (facts(ssh="unreachable", setup=None, tunnel="healthy"), "not ready", "tailnet_unreachable"),
    "only its degraded tunnel answers": (facts(ssh="unreachable", tunnel="degraded"), "not ready", "tailnet_unreachable"),
    "the Manager is cut off from the tailnet": (facts(ssh="unknown"), "checking", "manager_offline"),
    "the Manager is cut off and the worker's tunnel is up": (facts(ssh="unknown", tunnel="healthy"), "checking", "manager_offline"),
    "the Manager is cut off and the worker's tunnel is down": (facts(ssh="unknown", tunnel="down"), "offline", "unreachable"),
    "a reboot under way while its tunnel is down": (facts(ssh="unknown", tunnel="down", tasks=["reboot_worker"]), "rebooting", None),
    "its machine renamed while its tunnel is up": (facts(ssh="unreachable", setup=None, tunnel="healthy", mismatch=Mismatch("renamed", "w9")),
                                                   "broken", "renamed"),
    "its name another machine's": (facts(ssh="unreachable", mismatch=Mismatch("replaced")), "broken", "replaced"),
    "a mismatch while the Manager is cut off": (facts(ssh="unknown", mismatch=Mismatch("replaced")), "checking", "manager_offline"),
    "a removal of a broken worker": (facts(ssh="unreachable", tasks=["remove_worker"], mismatch=Mismatch("replaced")), "removing", None),
    "nothing looked at yet": (facts(ssh="unobserved", setup=None, report=WorkerReport("unobserved"), since=0), "checking",
                              "unobserved"),
    "answering but not set up yet": (facts(setup=None), "checking", "unobserved"),
    "another Sage's worker": (facts(setup="refused"), "not ready", "owned_elsewhere"),
    "a machine set up as another worker": (facts(setup="refused", set_up_as="w9"), "not ready", "other_worker"),
    "a setup that failed while SSH answers": (facts(setup="failed"), "not ready", "setup_failed"),
    "no report yet, just after the Manager started": (facts(report=WorkerReport("unobserved"), since=5), "checking", "unobserved"),
    "no report after the startup grace": (facts(report=WorkerReport("unobserved")), "not ready", "not_reporting"),
    "reports stopped": (facts(report=WorkerReport("stale", True)), "not ready", "not_reporting"),
    "a service of its stack that is not essential down": (facts(report=WorkerReport("known", True, ("vector",))), "online", None),
    "an essential service of its stack down": (facts(report=WorkerReport("known", True, ("vector", "telegraf"))), "not ready", "stack_down"),
    "Traefik not answering": (facts(report=WorkerReport("known", False)), "not ready", "traefik_down"),
    "a report without the Traefik check": (facts(report=WorkerReport("known", None)), "not ready", "traefik_unchecked"),
    "set up, reporting, Traefik answering": (facts(), "online", None),
    "set up, reporting, Traefik answering, its tunnel down": (facts(tunnel="down"), "online", None),
}


@pytest.mark.parametrize("given, status, reason", SCENARIOS.values(), ids=SCENARIOS.keys())
def test_the_decision_tables(given, status, reason):
  view = decide_worker(given)
  assert (view.status, view.reason) == (status, reason)


@pytest.mark.parametrize("service", ["traefik", "telegraf", "cloudflared", "cloudflared-discovery"])
def test_each_essential_service_down_takes_the_worker_out_of_service(service):
  view = decide_worker(facts(report=WorkerReport("known", True, (service,))))
  assert (view.status, view.reason, view.detail) == ("not ready", "stack_down", service)


def test_a_stack_down_names_its_essential_services_only():
  report = WorkerReport("known", True, ("traefik", "vector", "telegraf", "cloudflared"))
  assert decide_worker(facts(report=report)).detail == "traefik, telegraf, cloudflared"


def test_a_service_that_is_not_essential_down_does_not_hide_the_other_reasons():
  assert [decide_worker(facts(report=WorkerReport(knowledge, traefik, ("vector",)))).reason
          for knowledge, traefik in (("known", False), ("known", None), ("stale", True))] == [
      "traefik_down", "traefik_unchecked", "not_reporting"]


@pytest.mark.parametrize("status, ready", [
    ("online", True), ("checking", None), ("not ready", False), ("offline", False), ("adding", False), ("removing", False),
    ("rebooting", False)])
def test_ready_is_known_except_while_checking(status, ready):
  from services.workers.decisions import WorkerView
  assert WorkerView(status).ready is ready


def every_report():
  yield WorkerReport("unobserved")
  for knowledge, traefik, down in itertools.product(("known", "stale"), (True, False, None), ((), ("vector",), ("telegraf",))):
    yield WorkerReport(knowledge, traefik, down)


def test_every_combination_of_facts_keeps_the_invariants():
  seen_statuses, seen_reasons = set(), set()
  task_sets = [frozenset(tasks) for size in range(4) for tasks in itertools.combinations(
      ("remove_worker", "add_worker", "repair_worker", "reboot_worker"), size)]
  setups = [*((setup, None) for setup in SETUPS), ("refused", "w9")]
  # Only an unreachable worker has a mismatch, or one the Manager no longer sees.
  answers = [*((ssh, None) for ssh in SSH), *((ssh, mismatch) for ssh in ("unreachable", "unknown")
                                              for mismatch in (Mismatch("renamed", "w9"), Mismatch("replaced")))]
  for (ssh, mismatch), tunnel, (setup, set_up_as), report, tasks, since, removing in itertools.product(
          answers, TUNNELS, setups, every_report(), task_sets, (0, LATE), (False, True)):
    given = WorkerFacts(ssh, setup, report, tasks, since, tunnel, removing, set_up_as, mismatch)
    view = decide_worker(given)
    seen_statuses.add(view.status)
    seen_reasons.add(view.reason)

    assert view.status in STATUSES and view.reason in REASONS, given
    assert (view.reason is None) == (view.status in ("removing", "adding", "repairing", "rebooting", "online")), given
    if removing:
      assert view.status == "removing", given
    elif tasks:
      expected = next(status for name, status in (("remove_worker", "removing"), ("add_worker", "adding"), ("repair_worker", "repairing"),
                                                  ("reboot_worker", "rebooting")) if name in tasks)
      assert view.status == expected, given
    elif ssh == "unreachable" and mismatch is not None:
      assert (view.status, view.reason) == ("broken", mismatch.reason), given
    elif ssh == "unreachable":
      assert view.status in ("offline", "not ready") and view.reason in ("unreachable", "ssh_unreachable", "tailnet_unreachable"), given
    if view.status == "online":
      assert not tasks and not removing and ssh == "reachable" and setup == "succeeded", given
      assert (report.knowledge, report.traefik_reachable) == ("known", True) and "telegraf" not in report.stack_down, given
    if view.status == "offline":
      assert not tasks and not removing and (ssh == "unreachable" and tunnel not in ("healthy", "degraded")
                                             or ssh == "unknown" and tunnel in ("down", "inactive")), given
    if view.reason == "ssh_unreachable":
      assert tunnel is None, given
    if view.status == "checking" and view.reason == "unobserved" and ssh == "reachable" and setup == "succeeded":
      assert report.knowledge == "unobserved" and since < config.REPORT_STARTUP_GRACE_SECONDS, given

  assert seen_statuses == set(STATUSES)
  assert seen_reasons == REASONS


NOW = datetime(2026, 1, 1, 12, 0, 0)


def received(arrived_seconds_ago=0, services=config.WORKER_STACK_SERVICES, traefik=True, stopped=()):
  containers = {name: ContainerReading(name=name, status="exited" if name in stopped else "running", image="img", labels={},
                                       exit_code=0, oom_killed=False, started_at=None, finished_at=None, health=None,
                                       cpu_percent=None, mem_bytes=None, net_rx_bytes=None, net_tx_bytes=None)
                for name in services}
  return Received(NOW - timedelta(seconds=arrived_seconds_ago), Snapshot(NOW, None, containers, traefik))


WITHOUT_BUILDS = [name for name in config.WORKER_STACK_SERVICES if name not in config.BUILD_STACK_SERVICES]


class TestReportOf:
  def test_no_report_is_unobserved(self):
    assert report_of(None, NOW, False) == WorkerReport("unobserved")

  def test_a_recent_report_with_the_whole_stack_running(self):
    running = tuple((name, "running") for name in WITHOUT_BUILDS)
    assert report_of(received(services=WITHOUT_BUILDS), NOW, False) == WorkerReport("known", True, (), running, len(running))

  def test_it_names_the_stack_services_missing_or_not_running_in_their_order(self):
    services = tuple(name for name in WITHOUT_BUILDS if name != "telegraf")
    assert report_of(received(services=services, stopped=("traefik",)), NOW, False).stack_down == ("traefik", "telegraf")

  def test_it_has_each_stack_services_status_and_counts_every_container_listed(self):
    services = (*(name for name in WITHOUT_BUILDS if name != "telegraf"), "sage-0123456789abcdef",
                "sage-fedcba9876543210")
    report = report_of(received(services=services, stopped=("traefik",)), NOW, False)
    assert dict(report.stack) == {**{name: "running" for name in WITHOUT_BUILDS}, "traefik": "exited",
                                  "telegraf": "missing"}
    assert [name for name, _ in report.stack] == WITHOUT_BUILDS
    assert report.containers == len(services)

  def test_an_old_report_is_stale_and_keeps_what_it_said(self):
    report = report_of(received(config.REPORT_STALE_SECONDS + 1, traefik=False), NOW, True)
    assert (report.knowledge, report.traefik_reachable, report.stack_down) == ("stale", False, ())

  def test_a_worker_without_builds_never_expects_the_registry(self):
    report = report_of(received(services=WITHOUT_BUILDS), NOW, False)
    assert "registry" not in dict(report.stack) and report.stack_down == ()
    assert "registry" not in dict(report_of(received(), NOW, False).stack)

  def test_a_worker_with_builds_expects_the_registry_as_a_service_of_its_stack(self):
    assert dict(report_of(received(), NOW, True).stack)["registry"] == "running"
    assert report_of(received(services=WITHOUT_BUILDS), NOW, True).stack_down == ("registry",)
    assert report_of(received(stopped=("registry",)), NOW, True).stack_down == ("registry",)


def test_the_stack_services_expected_follow_builds_in_the_tables_order():
  assert stack_services(True) == list(config.WORKER_STACK_SERVICES)
  assert stack_services(False) == WITHOUT_BUILDS
  assert "registry" in stack_services(True) and "registry" not in stack_services(False)


def test_the_registry_down_never_takes_a_worker_with_builds_out_of_service():
  report = report_of(received(stopped=("registry",)), NOW, True)
  view = decide_worker(facts(report=report))
  assert (view.status, view.reason) == ("online", None)
  assert correction(removing=False, ssh="reachable", setup="succeeded", address="100.64.0.2", setup_address="100.64.0.2",
                    reason=view.reason, ready=view.ready, stack_down=report.stack_down, silent_seconds=0,
                    since_setup_failure=None, since_removal_failure=None, since_stack_repair=None) == "repair"


@pytest.mark.parametrize("boot_id, ready, outcome", [
    (None, True, "unknown"),
    ("old", True, "old_boot"),
    ("new", False, "not_ready"),
    ("new", None, "not_ready"),
    ("new", True, "verified"),
])
def test_a_reboot_is_verified_only_by_a_new_boot_and_a_ready_worker(boot_id, ready, outcome):
  assert reboot_outcome("old", boot_id, ready) == outcome


@pytest.mark.parametrize("ssh, tunnel, setup, address, held, after", [
    ("reachable", None, "succeeded", "100.64.0.2", True, True),
    ("reachable", "down", "succeeded", "100.64.0.2", True, True),
    ("reachable", None, "succeeded", None, None, False),
    ("reachable", None, None, "100.64.0.2", None, False),
    ("unobserved", None, None, None, None, False),
    ("unknown", None, "succeeded", "100.64.0.2", None, None),
    ("unknown", "healthy", "succeeded", "100.64.0.2", None, None),
    ("unknown", None, None, None, None, None),
    ("unknown", "down", "succeeded", "100.64.0.2", False, False),
    ("unreachable", None, "succeeded", "100.64.0.2", False, False),
    ("unreachable", None, None, None, False, False),
    ("unreachable", "inactive", None, "100.64.0.2", False, False),
    ("unreachable", "healthy", None, "100.64.0.2", None, None),
    ("unreachable", "degraded", None, "100.64.0.2", None, None),
    ("reachable", None, "failed", "100.64.0.2", False, False),
    ("reachable", None, "refused", "100.64.0.2", False, False),
    ("unknown", None, "failed", "100.64.0.2", False, False),
])
def test_discovery_points_at_a_worker_reachable_and_set_up_and_leaves_one_not_known_or_answering_only_by_its_tunnel(
        ssh, tunnel, setup, address, held, after):
  hold = config.UNKNOWN_HOLD_SECONDS
  assert (discovery_member(ssh, tunnel, setup, address, hold - 1), discovery_member(ssh, tunnel, setup, address, hold)) == (
      held, after)


def test_discovery_leaves_out_a_worker_being_removed_whatever_else_is_known():
  assert {discovery_member(ssh, tunnel, setup, "100.64.0.2", since, removing=True)
          for ssh, tunnel, setup, since in itertools.product(SSH, TUNNELS, SETUPS, (0, config.UNKNOWN_HOLD_SECONDS))} == {False}


def corrected(**facts):
  return correction(**{"removing": False, "ssh": "reachable", "setup": "succeeded", "address": "100.64.0.2",
                       "setup_address": "100.64.0.2", "reason": None, "ready": True, "stack_down": (), "silent_seconds": 0,
                       "since_setup_failure": None, "since_removal_failure": None, "since_stack_repair": None,
                       "platform_tunnel": "t1", "setup_platform_tunnel": "t1", **facts})


def test_a_worker_set_up_at_its_address_and_ready_needs_nothing():
  assert corrected() is None


def test_a_worker_marked_for_removal_is_removed_once_its_ssh_answer_is_known_and_nothing_else_is_done():
  assert {ssh: {corrected(removing=True, ssh=ssh, setup=setup, setup_address=None, reason="stack_down")
                for setup in SETUPS} for ssh in SSH} == {
      "unobserved": {None}, "reachable": {"remove"}, "unreachable": {"remove"}, "unknown": {None}}


def test_a_failed_removal_is_tried_again_after_the_retry_time():
  retry = config.WORKER_SETUP_RETRY_SECONDS
  assert [corrected(removing=True, since_removal_failure=since) for since in (retry - 1, retry)] == [None, "remove"]


@pytest.mark.parametrize("ssh, address", [("unreachable", "100.64.0.2"), ("unobserved", "100.64.0.2"), ("unknown", "100.64.0.2"),
                                          ("reachable", None)])
def test_a_worker_not_addressable_is_left_alone(ssh, address):
  assert corrected(ssh=ssh, address=address, setup=None, setup_address=None, reason="stack_down") is None


@pytest.mark.parametrize("facts", [{"setup": None, "setup_address": None}, {"setup_address": "100.64.0.9"},
                                   {"setup_platform_tunnel": "t0"}, {"setup_platform_tunnel": None}],
                         ids=["not set up", "a new address", "a new platform tunnel", "no platform tunnel applied"])
def test_a_worker_not_set_up_or_at_a_new_address_or_platform_tunnel_is_converged_before_any_repair(facts):
  assert corrected(**facts, reason="stack_down") == "converge"


def test_an_unknown_platform_tunnel_triggers_no_convergence():
  assert corrected(platform_tunnel=None, setup_platform_tunnel="t1") is None
  assert corrected(setup="failed", since_setup_failure=0, platform_tunnel=None, setup_platform_tunnel=None) is None


@pytest.mark.parametrize("setup", ["failed", "refused"])
def test_a_failed_or_refused_setup_is_tried_again_after_the_retry_time(setup):
  retry = config.WORKER_SETUP_RETRY_SECONDS
  assert [corrected(setup=setup, since_setup_failure=since) for since in (None, retry - 1, retry)] == [
      "converge", None, "converge"]
  assert corrected(setup=setup, since_setup_failure=0, setup_platform_tunnel=None) == "converge"


@pytest.mark.parametrize("reason", REPAIRED)
def test_a_set_up_worker_not_ready_for_its_stack_gets_it_repaired_once_per_cooldown(reason):
  cooldown, silence = config.WORKER_STACK_REPAIR_COOLDOWN_SECONDS, config.WORKER_STACK_SILENCE_SECONDS + 1
  assert [corrected(reason=reason, silent_seconds=silence, since_stack_repair=since)
          for since in (None, cooldown - 1, cooldown)] == ["repair", None, "repair"]


def test_a_silent_worker_is_repaired_only_once_silent_past_the_limit():
  silence = config.WORKER_STACK_SILENCE_SECONDS
  assert [corrected(reason="not_reporting", silent_seconds=seconds) for seconds in (silence, silence + 1)] == [None, "repair"]


@pytest.mark.parametrize("reason", ["traefik_unchecked", "stale", "ssh_unreachable", "owned_elsewhere"])
def test_a_worker_not_ready_for_another_reason_gets_no_repair_whatever_of_its_stack_is_down(reason):
  assert corrected(reason=reason, ready=False, stack_down=("vector",), silent_seconds=config.WORKER_STACK_SILENCE_SECONDS + 1) is None


def test_a_ready_worker_with_a_service_of_its_stack_down_gets_it_repaired_once_per_cooldown():
  cooldown = config.WORKER_STACK_REPAIR_COOLDOWN_SECONDS
  assert [corrected(stack_down=("vector",), since_stack_repair=since) for since in (None, cooldown - 1, cooldown)] == [
      "repair", None, "repair"]


def test_a_ready_worker_with_its_whole_stack_running_gets_no_repair():
  assert corrected(stack_down=(), since_stack_repair=config.WORKER_STACK_REPAIR_COOLDOWN_SECONDS) is None


@pytest.mark.parametrize("stack_down, reason, builds, expected", [
    (("vector",), None, False, ("stack",)),
    (("vector",), None, True, ("stack",)),
    (("registry",), None, True, ("registry",)),
    (("registry",), None, False, ()),
    (("traefik", "registry"), "stack_down", True, ("stack", "registry")),
    ((), "traefik_down", True, ("stack",)),
    ((), "not_reporting", False, ("stack",)),
    ((), "not_reporting", True, ("stack", "registry")),
])
def test_repair_targets_split_non_build_stack_and_registry(stack_down, reason, builds, expected):
  assert repair_targets(stack_down, reason, builds) == expected


def test_a_worker_whose_readiness_is_not_known_gets_no_repair_for_a_service_down():
  assert corrected(reason="unobserved", ready=None, stack_down=("vector",)) is None


def test_a_service_down_is_repaired_only_once_the_workers_setup_succeeded():
  assert corrected(setup="failed", since_setup_failure=0, stack_down=("vector",)) is None


@pytest.mark.parametrize("overrides", [
    {"subdomain": "blue", "setup_subdomain": "red"},
    {"builds": True, "setup_builds": False},
    {"edge_subnets": ("172.25.0.0/16",), "setup_edge_subnets": ("172.22.0.0/16",)},
], ids=["subdomain", "builds", "edge-subnets"])
def test_a_set_up_worker_converges_when_its_config_or_edge_subnets_differ_from_what_setup_applied(overrides):
  assert corrected(**overrides) == "converge"


def test_matching_config_and_edge_subnets_ask_for_no_convergence():
  assert corrected(subdomain="red", setup_subdomain="red", builds=True, setup_builds=True,
                   edge_subnets=("172.22.0.0/16",), setup_edge_subnets=("172.22.0.0/16",)) is None


@pytest.mark.parametrize("ssh, connected, down, unknown", [
    ("reachable", "reachable", "reachable", "reachable"),
    ("unobserved", "unobserved", "unobserved", "unobserved"),
    ("unreachable", "tailnet_unreachable", "offline", "offline"),
    ("unknown", "unknown", "offline", "unknown"),
])
def test_a_worker_is_offline_only_when_neither_path_answers_or_its_ssh_server_does_not_and_its_tunnel_is_not_known(
        ssh, connected, down, unknown):
  assert [connectivity(ssh, tunnel) for tunnel in ("healthy", "degraded", "down", "inactive", None)] == [
      connected, connected, down, down, unknown]


def test_sage_acts_only_on_a_worker_reachable_set_up_since_the_manager_started_and_not_being_removed():
  assert {(ssh, setup, removing) for ssh, setup, removing in itertools.product(SSH, SETUPS, (False, True))
          if workable(ssh, setup, removing)} == {("reachable", "succeeded", False)}


def test_a_worker_is_addressable_only_reachable_and_with_an_address():
  assert {(ssh, address) for ssh, address in itertools.product(SSH, (None, "100.64.0.2")) if addressable(ssh, address)} == {
      ("reachable", "100.64.0.2")}


class TestEdgeSubnets:
  def test_each_subnet_is_kept_in_order_and_other_lines_are_left_out(self):
    listing = ["172.22.0.0/16", 'time="2026-11-18T10:00:00Z" level=warning msg="a warning"', "", " fd00:22::/64 "]
    assert edge_subnets(listing) == ("172.22.0.0/16", "fd00:22::/64")

  @pytest.mark.parametrize("listing", [[], [""], ["Error: No such network: sage_edge"], ["172.22.0.1/16"]],
                           ids=["empty", "blank", "an-error", "an-address-not-a-network"])
  def test_a_listing_without_a_subnet_is_refused(self, listing):
    with pytest.raises(ValueError):
      edge_subnets(listing)


class TestTraefikNetworkChanges:
  KEPT, RUNNING, GONE, EMPTY, ORPHAN = "1111111111111111", "2222222222222222", "3333333333333333", "4444444444444444", "5555555555555555"

  def network(self, container_id, *members, subnets="172.21.0.0/16,"):
    return f"sage-{container_id} {container_id} {subnets} {''.join(member + ',' for member in members)}"

  def test_traefik_joins_each_containers_network_and_leaves_the_networks_of_containers_gone_that_only_it_is_on(self):
    listing = [self.network(self.KEPT, "sage-" + self.KEPT, "traefik"), self.network(self.RUNNING, "sage-" + self.RUNNING),
               self.network(self.GONE, "traefik"), self.network(self.EMPTY), self.network(self.ORPHAN, "sage-" + self.ORPHAN)]
    assert traefik_network_changes(parse_networks(listing), {self.KEPT, self.RUNNING}) == (
        ("sage-" + self.RUNNING,), ("sage-" + self.GONE, "sage-" + self.EMPTY))

  def test_a_network_is_read_with_its_subnets_and_members(self):
    (network,) = parse_networks([self.network(self.KEPT, "traefik", "sage-" + self.KEPT, subnets="172.21.0.0/16,fd00:21::/64,")])
    assert (network.name, network.container_id, network.subnets, network.members) == (
        "sage-" + self.KEPT, self.KEPT, ("172.21.0.0/16", "fd00:21::/64"), frozenset({"traefik", "sage-" + self.KEPT}))

  @pytest.mark.parametrize("line", ['time="2026-11-23T10:00:00Z" level=warning msg="a warning"', "",
                                    "sage-1111111111111111", "sage-x;reboot 1111111111111111 172.21.0.0/16, traefik,",
                                    "sage-2222222222222222 1111111111111111 172.21.0.0/16, traefik,",
                                    "sage-shop shop 172.21.0.0/16, traefik,",
                                    "sage-1111111111111111 1111111111111111 172.21.0.1/16, traefik,",
                                    "sage-1111111111111111 1111111111111111 0.0.0.0/0;reboot, traefik,"],
                           ids=["a-warning", "blank", "no-id", "a-planted-name", "another-containers-name", "not-an-id",
                                "an-address-not-a-subnet", "a-planted-subnet"])
  def test_a_line_that_is_not_sages_network_of_its_container_is_left_out(self, line):
    assert parse_networks([line]) == ()


class TestAliasChanges:
  def network(self, name, *members):
    return parse_networks([f"sage-{name} {name} 172.21.0.0/16, {''.join(member + ',' for member in members)}"])[0]

  def test_traefiks_aliases_are_read_per_network(self):
    assert parse_aliases(["bridge ", "sage-1111111111111111 api.red.int.example.test,db.red.int.example.test", ""]) == {
        "bridge": frozenset(), "sage-1111111111111111": frozenset({"api.red.int.example.test", "db.red.int.example.test"})}

  def test_a_network_traefik_is_on_with_other_names_than_wanted_is_attached_again(self):
    same, other, joining, unowned = (self.network("1111111111111111", "traefik"), self.network("2222222222222222", "traefik"),
                                     self.network("3333333333333333"), self.network("4444444444444444", "traefik"))
    wanted = {same.name: ("a.test",), other.name: ("a.test", "b.test"), joining.name: ("a.test",)}
    current = {same.name: frozenset({"a.test"}), other.name: frozenset({"a.test"}), unowned.name: frozenset({"x.test"})}
    assert alias_changes((same, other, joining, unowned), wanted, current) == (other.name,)


class TestDnsExceptions:
  def resolvers(self, entries):
    return dns_exceptions(["nameserver 127.0.0.11", "options ndots:0", "", f"# ExtServers: [{entries}]",
                           "# Overrides: [nameservers]"])

  @pytest.mark.parametrize("entries", ["1.1.1.1 8.8.8.8", "host(127.0.0.53)", "2606:4700:4700::1111", ""],
                           ids=["public", "the-hosts-loopback-resolver", "public-ipv6", "none"])
  def test_a_resolver_dns_reaches_anyway_needs_no_exception(self, entries):
    assert self.resolvers(entries) == ()

  def test_each_private_resolver_is_kept_in_order_and_once(self):
    entries = "10.0.0.2 1.1.1.1 169.254.169.254 host(127.0.0.53) fd00::53 100.100.100.100 10.0.0.2"
    assert self.resolvers(entries) == ("10.0.0.2", "169.254.169.254", "fd00::53", "100.100.100.100")

  @pytest.mark.parametrize("lines", [[], ["nameserver 127.0.0.11"], ["# ExtServers: 1.1.1.1"],
                                     ["# ExtServers: [dns.example.test]"], ["# ExtServers: [1.1.1.1:53]"]],
                           ids=["empty", "no-line", "not-a-list", "a-name", "an-address-with-a-port"])
  def test_a_file_without_a_list_of_addresses_is_refused(self, lines):
    with pytest.raises(ValueError):
      dns_exceptions(lines)


class TestWorkerOwner:
  def test_the_stamp_is_read_as_it_was_written(self):
    owner = WorkerOwner("abc123", "example.test", "w1", "n1")
    assert (owner.stamp(), worker_owner({"owner": owner.stamp()})) == ("abc123 example.test w1 n1", owner)

  @pytest.mark.parametrize("stamp, owner", [("abc123 example.test", WorkerOwner("abc123", "example.test", "", "")),
                                            ("abc123 example.test w1", WorkerOwner("abc123", "example.test", "w1", "")),
                                            ("abc123", WorkerOwner("abc123", "", "", ""))])
  def test_a_shorter_stamp_still_names_the_instance(self, stamp, owner):
    assert worker_owner({"owner": stamp}) == owner

  @pytest.mark.parametrize("revisions", [{}, {"infra": "x"}, {"owner": ""}])
  def test_a_worker_without_a_stamp_has_no_owner(self, revisions):
    assert worker_owner(revisions) is None


@pytest.mark.parametrize("stamp, refusal, passes", [
    (None, None, False),
    ("me example.test w2", None, True),
    ("me example.test w2 n1", None, True),
    ("me old.test w2", None, True),
    ("me example.test", None, False),
    ("me example.test w1", ("it is set up as worker w1", "w1"), False),
    ("me example.test w1 n1", ("it is set up as worker w1", "w1"), False),
    ("me example.test gone", None, False),
    ("other other.test w2", ("it is managed by another Sage (other.test)", None), False),
    ("other", ("it is managed by another Sage (unknown domain)", None), False),
], ids=["nobody's", "its own", "its own with a machine", "its own under another domain", "names no worker", "a configured worker's", "a configured worker's with a machine", "a removed worker's",
        "another Sage's", "another Sage's without a domain"])
def test_whose_machine_may_be_set_up_as_w2_and_take_its_commands(tmp_path, stamp, refusal, passes):
  revisions = {} if stamp is None else {"owner": stamp}
  found = worker_claim_refusal(revisions, "me", "w2", {"w1", "w2"})
  assert (found and (found.reason, found.set_up_as)) == refusal
  (tmp_path / "revisions").mkdir()
  if stamp is not None:
    (tmp_path / "revisions" / "owner").write_text(stamp)
  for shell in ("sh", "bash"):
    ran = subprocess.run([shell, "-c", f"{owner_check_command(str(tmp_path), 'me', 'w2', None)}; echo ran"], capture_output=True, text=True)
    assert (ran.returncode, ran.stdout) == ((0, "ran\n") if passes else (NOT_OWNED_STATUS, f"{NOT_OWNED}\n"))
    assert bool(ran.stderr) is (stamp is None)


@pytest.mark.parametrize("stamp, recorded, passes", [
    ("me example.test w2 n1", "n1", True), ("me example.test w2 n1", "n2", False), ("me example.test w2 n1", None, True),
    ("me example.test w2", "n1", False)], ids=["its machine", "another machine", "none recorded", "none in the stamp"])
def test_the_check_on_the_machine_asks_for_the_recorded_one_too(tmp_path, stamp, recorded, passes):
  (tmp_path / "revisions").mkdir()
  (tmp_path / "revisions" / "owner").write_text(stamp)
  for shell in ("sh", "bash"):
    ran = subprocess.run([shell, "-c", f"{owner_check_command(str(tmp_path), 'me', 'w2', recorded)}; echo ran"], capture_output=True, text=True)
    assert (ran.returncode, ran.stdout) == ((0, "ran\n") if passes else (NOT_OWNED_STATUS, f"{NOT_OWNED}\n"))


@pytest.mark.parametrize("read, found, claimed", [
    ("", None, True), ("me x w2", "me x w2", True), ("me x", "me x", True), ("", "other x w9 n9", False), ("me x w2", "other x w9 n9", False),
    ("me x w2", None, False)], ids=["nobody's", "as read", "names no worker", "claimed since", "taken over since", "gone since"])
def test_a_claim_writes_only_over_the_stamp_that_was_read(tmp_path, read, found, claimed):
  owner = tmp_path / "home" / "revisions" / "owner"
  if found is not None:
    owner.parent.mkdir(parents=True)
    owner.write_text(found)
  ran = subprocess.run(["sh", "-c", claim_command(str(tmp_path / "home"), str(tmp_path / "home" / "tmp"), read, "me x w2 n1")],
                       capture_output=True, text=True)
  assert (ran.returncode == 0) is claimed
  assert (owner.read_text() if owner.exists() else None) == ("me x w2 n1" if claimed else found)
  assert list((tmp_path / "home" / "tmp").iterdir()) == []
  if claimed:
    assert oct(owner.stat().st_mode)[-3:] == "644"
  checked = subprocess.run(["sh", "-c", owner_check_command(str(tmp_path / "home"), "me", "w2", "n1")], capture_output=True)
  assert (checked.returncode == 0) is claimed


def test_what_an_older_version_left_in_traefiks_folders_is_stray_and_nothing_this_version_writes(tmp_path):
  dynamic, certs = tmp_path / "traefik/dynamic", tmp_path / "traefik/certs"
  (certs / "managed").mkdir(parents=True)
  dynamic.mkdir()
  (tmp_path / "traefik/traefik.yml").write_text("")
  current = ["config.yml", "certs.yml", "domain-0123456789abcdef.yml", "_discovery-public-api.yml",
             "_discovery-internal-api.yml"]
  old = ["shop-web-public-shop.yml", "shop-web-internal-web-eu.yml", "domain-shop.yml", "notes.txt", "_callers.yml"]
  for name in (*current, *old):
    (dynamic / name).write_text("")
  for name in ("fullchain.pem", "key.pem", "managed/worker-0123456789abcdef.pem"):
    (certs / name).write_text("")
  (dynamic / "old-folder").mkdir()

  listing = subprocess.run(["sh", "-c", traefik_files_command(str(tmp_path))], capture_output=True, text=True,
                           check=True).stdout.splitlines()
  stray = [*(f"traefik/dynamic/{name}" for name in (*old, "old-folder")), "traefik/certs/fullchain.pem", "traefik/certs/key.pem"]
  assert stray_traefik_files(listing, False) == sorted(stray)
  assert stray_traefik_files(listing, True) == sorted(stray)


def test_the_registrys_route_is_stray_only_on_a_worker_without_builds():
  listing = ["traefik/dynamic/config.yml", "traefik/dynamic/registry.yml", "traefik/certs/managed"]
  assert stray_traefik_files(listing, True) == []
  assert stray_traefik_files(listing, False) == ["traefik/dynamic/registry.yml"]
  assert stray_traefik_files(["traefik/registry.yml", "traefik/certs/registry.yml"], True) == ["traefik/certs/registry.yml"]


def test_a_worker_without_traefiks_folders_lists_nothing_and_a_line_outside_them_is_never_stray(tmp_path):
  listing = subprocess.run(["sh", "-c", traefik_files_command(str(tmp_path / "missing"))], capture_output=True, text=True,
                           check=True).stdout.splitlines()
  assert listing == []
  assert stray_traefik_files(["traefik/traefik.yml", "traefik", "..", "", "traefik/certs/managed"], True) == []


class TestCloudflareDrift:
  NAME, ADDRESS = "*.red.int.example.test", "100.64.0.2"
  RIGHT = {"name": NAME, "content": ADDRESS, "type": "A", "ttl": 60, "proxied": False}

  @pytest.mark.parametrize("tunnel_listed, records, wanted, drifted", [
      (True, [RIGHT], {NAME: ADDRESS}, ()),
      (False, [RIGHT], {NAME: ADDRESS}, ("tunnel",)),
      (True, [], {NAME: ADDRESS}, ("record",)),
      (True, [{**RIGHT, "content": "100.64.0.9"}], {NAME: ADDRESS}, ("record",)),
      (True, [{**RIGHT, "name": "*.blue.int.example.test"}], {NAME: ADDRESS}, ("record",)),
      (True, [{**RIGHT, "type": "CNAME"}], {NAME: ADDRESS}, ("record",)),
      (True, [RIGHT, {**RIGHT, "content": "100.64.0.9"}], {NAME: ADDRESS}, ("record",)),
      (True, [RIGHT, RIGHT], {NAME: ADDRESS}, ("record",)),
      (True, [], {}, ()),
      (True, [RIGHT], {}, ("record",)),
      (False, [], {NAME: ADDRESS}, ("tunnel", "record")),
  ], ids=["right", "tunnel gone", "record gone", "another address", "another name", "another type", "a second record",
          "a duplicate", "none wanted, none there", "one there, none wanted", "both"])
  def test_what_differs_from_what_the_setup_writes(self, tunnel_listed, records, wanted, drifted):
    assert cloudflare_drift(tunnel_listed, records, wanted) == drifted


@pytest.mark.parametrize("seen, status, ssh, prior_ssh, expected", [
    (None, "online", "reachable", None, (None, None, "online")),
    ("online", "online", "reachable", "reachable", (None, None, "online")),
    ("online", "not ready", "reachable", "reachable", ("readiness", None, "not ready")),
    ("not ready", "online", "reachable", "reachable", ("readiness", None, "online")),
    ("online", "offline", "unreachable", "reachable", ("connectivity", "offline", "offline")),
    ("offline", "checking", "reachable", "unreachable", (None, "back", "offline")),
    ("offline", "online", "reachable", "unreachable", ("connectivity", "back", "online")),
    ("offline", "online", "reachable", "reachable", ("connectivity", None, "online")),
    ("offline", "checking", "reachable", None, (None, None, "offline")),
    ("online", "rebooting", "unreachable", "reachable", (None, None, "online")),
    ("online", "broken", "unreachable", "reachable", ("connectivity", "broken", "broken")),
    (None, "broken", "unreachable", None, (None, "broken", "broken")),
    ("broken", "broken", "unreachable", "unreachable", (None, None, "broken")),
    ("offline", "broken", "unreachable", "unreachable", ("connectivity", "broken", "broken")),
    ("broken", "offline", "unreachable", "unreachable", ("connectivity", "offline", "offline")),
    ("broken", "checking", "reachable", "unreachable", (None, "back", "broken")),
], ids=["first seen", "unchanged", "not ready", "ready again", "offline", "answers again while checking", "back online",
        "online after a reachable state", "no state before", "a task's status", "broken", "found broken", "still broken",
        "offline, then broken", "broken, then offline", "no longer broken"])
def test_a_status_change_is_recorded_and_noticed_as_its_rules_say(seen, status, ssh, prior_ssh, expected):
  assert status_change(seen, status, ssh, prior_ssh) == expected
