import itertools
from dataclasses import replace
from datetime import datetime

import pytest

from services.containers.decisions import (CONFIG, HEADLINES, KNOWLEDGE, RUNNING, ContainerFacts, ContainerView, Correction, Runtime, RuntimeReading,
                                           acknowledgement_refusal, applied_build, available, container_refusal, correction, cpu_limit_refusal,
                                           decide_container, deploy_details, emergency_by_intent, health_change, lifecycle_refusal,
                                           maintenance_admission, maintenance_refusal, outranked, reconciliation, recovery_incident, restore_incident,
                                           restore_rule, runs_deployment, stopped_by_intent, volume_deletion_refusal)
from services.containers.record import CONTRACTS, PHASES, READS, Applied, Authority, Operation, Settled, TargetRead, TargetRecord

AT = datetime(2026, 1, 1, 12)
OURS = Authority("instance1", "generation1", "container1")
RESTORED = Authority("instance1", "generation2", "container1")
FOREIGN = Authority("instance2", "generation1", "container1")
APPLIED = Applied("d1", "h1", AT)
EMERGENCY = Applied("d1", "h1", AT, emergency_mode=True)
RUNNING_OK = Settled("d1", "running", "succeeded", AT)
RUNNING_BOOT = Settled("d1", "running", "succeeded", AT, boot_id="boot-1")
STOPPED_OK = Settled("s1", "stopped", "succeeded", AT)
FAILED = Settled("d2", "stopped", "failed", AT, "pull: timeout")
PROGRESS = {"deploy": "deploying", "reboot_start": "starting", "stop": "stopping", "delete": "deleting", "force_delete": "deleting",
            "backup": "backup", "backup_automatic": "backup", "restore": "restoring",
            "acknowledge_restore": "checking"}
REASONS = {None, "authority", "restored", "invalid_record", "interrupted", "backup_interrupted", "failed", "restore_incomplete", "unreachable",
           "unexpected_running", "unexpected_exit", "unexpected_deployment", "unhealthy"}


def record(**fields):
  return TargetRecord(**{"authority": OURS, **fields})


def present(**fields):
  return TargetRead("present", record(**fields))


def known(state="running", deployment="d1", authority=OURS, **fields):
  return Runtime("known", RuntimeReading(state, deployment, authority=authority, **fields))


def decide(target, runtime, live=None, desired="h1", intent=None, queued=()):
  return decide_container(ContainerFacts(OURS, target, runtime, live, desired, intent, queued))


DEPLOYED = present(applied=APPLIED, settled=RUNNING_OK)
IN_EMERGENCY = present(applied=EMERGENCY, settled=RUNNING_OK)

SCENARIOS = {
    "freshly loaded, nothing read yet": (TargetRead("unobserved"), Runtime("unobserved"), None, "h1", "checking", "unknown", None),
    "new placement, no record and no runtime": (TargetRead("absent"), known("absent", None), None, "h1", "inactive", "not_deployed", None),
    "a live deploy": (DEPLOYED, known("exited"), "deploy", "h1", "deploying", "current", None),
    "a live reboot start": (DEPLOYED, known("exited"), "reboot_start", "h1", "starting", "current", None),
    "a successful deploy running": (DEPLOYED, known(), None, "h1", "active", "current", None),
    "running with saved config drift": (DEPLOYED, known(), None, "h2", "active", "dirty", None),
    "another container still runs its own older deployment": (
        present(applied=Applied("d0", "h0", AT), settled=Settled("d0", "running", "succeeded", AT)), known(deployment="d0"), None, "h1",
        "active", "dirty", None),
    "a started deploy failed": (present(applied=APPLIED, settled=FAILED), known("exited"), None, "h1", "error", "current", "failed"),
    "a stop after the failed deploy succeeded": (present(applied=APPLIED, settled=STOPPED_OK), known("exited"), None, "h1", "inactive",
                                                 "current", None),
    "a manual backup or volume restore from stopped": (present(settled=STOPPED_OK), known("absent", None), None, "h1", "inactive",
                                                       "not_deployed", None),
    "an automatic backup cut off by a restart": (
        present(applied=APPLIED, settled=RUNNING_OK, operation=Operation("b1", "backup_preserve", "executing", AT)), known("exited"), None,
        "h1", "checking", "current", "backup_interrupted"),
    "a deploy cut off by a restart": (present(applied=APPLIED, settled=RUNNING_OK, operation=Operation("d3", "deploy", "executing", AT)),
                                      known(), None, "h1", "recovering", "current", "interrupted"),
    "a live operation that owns its unfinished record": (
        present(applied=APPLIED, settled=RUNNING_OK, operation=Operation("d3", "deploy", "executing", AT)), known("exited"), "deploy", "h1",
        "deploying", "current", None),
    "a deployed container that exited by itself": (DEPLOYED, known("exited", exit_code=137, oom_killed=True), None, "h1", "error",
                                                   "current", "unexpected_exit"),
    "a deployed container that is gone": (DEPLOYED, known("absent", None), None, "h1", "error", "current", "unexpected_exit"),
    "a deployed container that is paused": (DEPLOYED, known("paused"), None, "h1", "error", "current", "unexpected_exit"),
    "a stopped container found running": (present(applied=APPLIED, settled=STOPPED_OK), known(), None, "h1", "error", "current",
                                          "unexpected_running"),
    "an unhealthy deployed container": (DEPLOYED, known(health="unhealthy"), None, "h1", "error", "current", "unhealthy"),
    "a deployed container starting its health check": (DEPLOYED, known(health="starting"), None, "h1", "active", "current", None),
    "an unreachable worker": (DEPLOYED, Runtime("unreachable", RuntimeReading("running", "d1")), None, "h1", "error", "current",
                              "unreachable"),
    "a stale report from a reachable worker": (DEPLOYED, Runtime("stale", RuntimeReading("running", "d1")), None, "h1", "checking",
                                               "current", None),
    "no record but its runtime runs": (TargetRead("absent"), known(deployment=None), None, "h1", "error", "not_deployed",
                                       "unexpected_running"),
    "an unreadable record": (TargetRead("invalid"), known(), None, "h1", "recovering", "unknown", "invalid_record"),
    "a record from before a restore": (TargetRead("present", TargetRecord(RESTORED, APPLIED, RUNNING_OK)), known(), None, "h1",
                                       "error", "unknown", "restored"),
    "a live deploy over a record from before a restore": (TargetRead("present", TargetRecord(RESTORED, APPLIED, RUNNING_OK)), known(),
                                                          "deploy", "h1", "error", "unknown", "restored"),
    "a runtime from before a restore still running": (DEPLOYED, known(authority=RESTORED), None, "h1", "error", "current",
                                                      "restored"),
    "a live deploy while the runtime from before a restore still runs": (DEPLOYED, known(authority=RESTORED), "deploy", "h1",
                                                                         "error", "current", "restored"),
    "another Sage's record": (TargetRead("present", TargetRecord(FOREIGN, APPLIED, RUNNING_OK)), known(), None, "h1",
                              "error", "unknown", "authority"),
    "another Sage's runtime under this Sage's record from before a restore": (
        TargetRead("present", TargetRecord(RESTORED, APPLIED, RUNNING_OK)), known(authority=FOREIGN), None, "h1",
        "error", "unknown", "authority"),
    "a stale reading of a foreign runtime": (DEPLOYED, Runtime("stale", RuntimeReading("running", "d1", authority=RESTORED)), None,
                                             "h1", "checking", "current", None),
    "another deployment running than the applied one": (DEPLOYED, known(deployment="d0"), None, "h1", "error", "current",
                                                        "unexpected_deployment"),
    "a running container without authority labels": (DEPLOYED, known(authority=None), None, "h1", "error", "current",
                                                     "unexpected_deployment"),
    "a reset after a failure": (present(applied=APPLIED, settled=FAILED, operation=Operation("r1", "reset", "executing", AT)),
                                known("exited"), "reset", "h1", "error", "current", "failed"),
    "a live delete": (DEPLOYED, known(), "delete", "h1", "deleting", "current", None),
    "a live forced delete": (DEPLOYED, known(), "force_delete", "h1", "deleting", "current", None),
    "the record kept while its worker cannot be read": (TargetRead("unreachable", DEPLOYED.record), known(), None, "h1", "active",
                                                        "current", None),
    "no record yet and the worker cannot be read": (TargetRead("unreachable"), known(), None, "h1", "checking", "unknown", None),
    "no saved fingerprint": (DEPLOYED, known(), None, None, "active", "unknown", None),
    "running a deployment applied in Emergency mode": (IN_EMERGENCY, known(), None, "h1", "emergency", "current", None),
    "in Emergency mode, its health not counted": (IN_EMERGENCY, known(health="unhealthy"), None, "h1", "emergency", "current",
                                                  None),
    "stopped after Emergency mode": (present(applied=EMERGENCY, settled=STOPPED_OK), known("exited"), None, "h1", "inactive",
                                     "current", None),
    "exited in Emergency mode": (IN_EMERGENCY, known("exited"), None, "h1", "error", "current", "unexpected_exit"),
}


@pytest.mark.parametrize("target, runtime, live, desired, headline, config, reason", SCENARIOS.values(), ids=SCENARIOS.keys())
def test_the_decision_tables(target, runtime, live, desired, headline, config, reason):
  view = decide(target, runtime, live, desired)
  assert (view.headline, view.config, view.reason) == (headline, config, reason)


def test_an_error_keeps_its_detail():
  assert decide(present(applied=APPLIED, settled=FAILED), known("exited")).detail == "pull: timeout"
  assert decide(DEPLOYED, known("exited")).detail == "exited"


def test_a_known_runtime_needs_a_reading():
  with pytest.raises(ValueError, match="A known runtime has a reading."):
    Runtime("known")


def every_record():
  operations = [(None, None)] + [(Operation("o1", contract, phase, AT), None) for contract, phase in itertools.product(CONTRACTS, PHASES)]
  operations += [(Operation("o1", "stop", phase, AT), "r1") for phase in ("executing", "settled")]
  for authority, applied, settled, (operation, incident) in itertools.product(
          (OURS, RESTORED, FOREIGN), (None, APPLIED, EMERGENCY),
          (None, RUNNING_OK, RUNNING_BOOT, STOPPED_OK, FAILED, Settled("d2", "running", "failed", AT)), operations):
    yield TargetRecord(authority, applied, settled, operation, incident)


def every_target():
  for kind in ("unobserved", "absent", "invalid", "unreachable"):
    yield TargetRead(kind)
  for each in every_record():
    yield TargetRead("present", each)
    yield TargetRead("unreachable", each)


def every_runtime():
  for state, deployment, authority in itertools.product(("running", "exited", "absent", "paused", "restarting"), ("d1", "d0"),
                                                        (OURS, RESTORED, FOREIGN, None)):
    yield known(state, deployment, authority)
  yield known(health="unhealthy")
  yield known("exited", health="unhealthy")
  yield Runtime("stale", RuntimeReading("running", "d1"))
  yield Runtime("unreachable", RuntimeReading("running", "d1"))
  yield Runtime("unreachable")
  yield Runtime("unobserved")


def expected_config(target, desired):
  """The comparison, worked out on its own: only a readable record of this authority proves what was applied."""
  if target.record is None:
    return "not_deployed" if target.kind == "absent" else "unknown"
  if target.record.authority != OURS:
    return "unknown"
  if target.record.applied is None:
    return "not_deployed"
  return "unknown" if desired is None else ("current" if target.record.applied.config_hash == desired else "dirty")


def check_invariants(target, runtime, live, intent, queued) -> ContainerView:
  """The container's view from these facts, once every invariant of it is checked."""
  view = decide(target, runtime, live, intent=intent, queued=queued)
  record = target.record
  others = {authority for authority in (record.authority if record else None,
                                        runtime.reading.authority if runtime.knowledge == "known" else None)} - {None, OURS}
  orphaned = record is not None and record.operation is not None and record.operation.phase != "settled" and live is None
  settled = record.settled if record else None
  facts = (target, runtime, live, intent, queued)
  asked = {intent, *queued}
  pending = bool(asked & {"stop", "delete", "force_delete"})

  assert view.headline in HEADLINES and view.config in CONFIG and view.reason in REASONS, facts
  unoccupied = decide(target, runtime)
  unknown = unoccupied.headline == "checking" or unoccupied.reason == "unreachable"
  assert available(ContainerFacts(OURS, target, runtime, live, "h1", intent, queued)) is (
      None if unknown else unoccupied.headline == "active"), facts
  assert (view.reason is not None) == (view.headline in ("error", "recovering")) or view.reason == "backup_interrupted", facts
  recovers = not others and live not in PROGRESS and not pending and (
      target.kind == "invalid" or (orphaned and record.operation.contract != "backup_preserve"))
  assert (view.headline == "recovering") == recovers, facts
  if others:
    assert (view.headline, view.reason) == ("error", "authority" if FOREIGN in others else "restored"), facts
  elif live in PROGRESS:
    assert (view.headline, view.reason) == (PROGRESS[live], None), facts
  elif pending:
    assert (view.headline, view.reason) == ("deleting" if asked & {"delete", "force_delete"} else "stopping", None), facts
  elif target.kind != "invalid" and not orphaned and record is not None and record.restore_incident is not None:
    assert (view.headline, view.reason) == ("error", "restore_incomplete"), facts
  elif target.kind != "invalid" and not orphaned and settled is not None and settled.result == "failed":
    assert (view.headline, view.reason) == ("error", "failed"), facts
  elif target.kind != "invalid" and not orphaned and runtime.knowledge == "unreachable":
    assert (view.headline, view.reason) == ("error", "unreachable"), facts
  if view.headline in ("active", "emergency"):
    assert not others and live not in PROGRESS and not pending and not orphaned and settled in (RUNNING_OK, RUNNING_BOOT), facts
    assert runtime.knowledge == "known" and runtime.reading.state == "running", facts
    assert runtime.reading.authority == OURS and runtime.reading.deployment_id == record.applied.deployment_id, facts
    assert record.applied.emergency_mode is (view.headline == "emergency"), facts
  if view.headline == "active":
    assert runtime.reading.health != "unhealthy", facts
  if view.reason == "unhealthy":
    assert runtime.knowledge == "known" and runtime.reading.health == "unhealthy", facts
    assert decide(target, replace(runtime, reading=replace(runtime.reading, health="healthy")), live, intent=intent,
                  queued=queued) == replace(view, headline="active", reason=None), facts
  if view.headline == "inactive":
    assert runtime.knowledge == "known" and runtime.reading.state not in ("running", "paused", "restarting"), facts
    assert settled is None or settled == STOPPED_OK, facts
  if view.headline == "checking" and view.reason is None and live != "acknowledge_restore":
    assert runtime.knowledge in ("unobserved", "stale") or (record is None and target.kind != "absent"), facts

  assert view.config == expected_config(target, "h1"), facts
  redone = [decide(target, runtime, live, "h2", intent, queued), decide(target, runtime, live, None, intent, queued)]
  assert all((other.headline, other.reason) == (view.headline, view.reason) for other in redone), facts
  if runtime.reading is not None and view.reason != "unhealthy":
    unhealthy = decide(target, replace(runtime, reading=replace(runtime.reading, health="unhealthy")), live, intent=intent,
                       queued=queued)
    assert (unhealthy.headline, unhealthy.reason) == (
        ("error", "unhealthy") if view.headline == "active" else (view.headline, view.reason)), facts
  return view


# `decide_container` settles a container's occupancy (its live operation, and a Stop or Delete asked by intent or
# queued) before it looks at the record, and past that consults occupancy only as whether an operation is live
# (`facts.live is None`, for an operation that never settled); the configuration comparison ignores it. So instead of
# the full product of every target, runtime, live operation, intent and queued request (46.8 million combinations,
# about 11 minutes), the invariants are checked twice: every target and runtime under each occupancy that reaches the
# record decision (OCCUPANCIES), and every occupancy against one target and runtime per outcome of the record decision
# (`representatives`). What this gives up: a particular record is no longer checked under a live operation that shows
# progress, a Stop or Delete asked, or a live operation other than OCCUPANCIES' one that shows none. That holds only while `decide_container` keeps that layering: if it
# starts to read a live operation, an intent or a queued request inside the record decision, go back to the full
# product (sharded with pytest-xdist if it is too slow).
LIVE = (None, *sorted({*CONTRACTS, *PROGRESS}))
INTENTS = (None, "deploy", "stop", "delete")
QUEUED = ((), ("deploy",), ("backup",), ("stop",), ("delete",), ("force_delete",))
# No operation; a live one that shows no progress (only `live is None` reads it); and requests `decide_container`
# ignores, so that it is seen to ignore them whatever the record.
OCCUPANCIES = ((None, None, ()), ("reset", None, ()), (None, "deploy", ("backup",)))


def representatives():
  """A target and runtime for each outcome of the record decision with no occupancy, telling apart operations that
  never settled by their contract, since a live operation sends those on to the rest of the decision."""
  chosen = {}
  for target, runtime in itertools.product(every_target(), every_runtime()):
    view, record = decide(target, runtime), target.record
    unsettled = record.operation.contract if record and record.operation and record.operation.phase != "settled" else None
    chosen.setdefault((view.headline, view.reason, unsettled), (target, runtime))
  return list(chosen.values())


def test_every_target_and_runtime_keeps_the_invariants():
  seen_reasons = set()
  for target, runtime, (live, intent, queued) in itertools.product(every_target(), every_runtime(), OCCUPANCIES):
    seen_reasons.add(check_invariants(target, runtime, live, intent, queued).reason)
  assert seen_reasons == REASONS
  assert set(KNOWLEDGE) == {runtime.knowledge for runtime in every_runtime()}
  assert set(READS) == {target.kind for target in every_target()}


def test_every_occupancy_keeps_the_invariants():
  seen_headlines, seen_reasons = set(), set()
  for (target, runtime), live, intent, queued in itertools.product(representatives(), LIVE, INTENTS, QUEUED):
    view = check_invariants(target, runtime, live, intent, queued)
    seen_headlines.add(view.headline)
    seen_reasons.add(view.reason)
  assert seen_headlines == set(HEADLINES)
  assert seen_reasons == REASONS


@pytest.mark.parametrize("target, runtime, live, expected", [
    (DEPLOYED, known(), None, True),
    (DEPLOYED, known(), "deploy", True),
    (present(applied=APPLIED, settled=RUNNING_OK, operation=Operation("d3", "deploy", "executing", AT)), known(), "deploy", False),
    (present(applied=APPLIED, settled=STOPPED_OK), known("exited"), None, False),
    (present(applied=APPLIED, settled=FAILED), known("exited"), None, False),
    (DEPLOYED, known("exited"), None, False),
    (DEPLOYED, Runtime("unreachable", known().reading), None, None),
    (DEPLOYED, Runtime("stale", known().reading), None, None),
    (TargetRead("unobserved"), Runtime("unobserved"), None, None),
    (DEPLOYED, known(health="unhealthy"), None, False),
    (IN_EMERGENCY, known(), None, False),
], ids=["active", "a deploy before it records that it began", "a deploy that began", "stopped", "failed", "exited",
        "its worker unreachable", "its report stale", "never read", "unhealthy", "in emergency mode"])
@pytest.mark.parametrize("intent, queued", [(None, ()), ("stop", ()), ("delete", ()), (None, ("stop",)), (None, ("force_delete",))])
def test_a_container_serves_by_its_record_and_runtime_whatever_is_asked_of_it(target, runtime, live, expected, intent, queued):
  assert available(ContainerFacts(OURS, target, runtime, live, "h1", intent, queued)) is expected


@pytest.mark.parametrize("runtime, expected", [
    (known(), True), (known(health="healthy"), True), (known(health="starting"), True), (known(health="unhealthy"), False),
    (known("exited"), False), (Runtime("unreachable", known(health="unhealthy").reading), None),
    (Runtime("stale", known().reading), None),
], ids=["no check", "healthy", "starting", "unhealthy", "exited", "its worker unreachable", "its report stale"])
def test_a_container_serves_only_while_running_and_not_unhealthy(runtime, expected):
  assert available(ContainerFacts(OURS, DEPLOYED, runtime, None, "h1")) is expected


class TestLifecycleRefusal:
  """Whether a lifecycle operation may begin, from the read of the record just taken, over every read kind, authority,
  operation phase and operation."""

  def deploy_expected(self, target):
    if target.kind in ("unobserved", "unreachable"):
      return "unreachable"
    if target.kind == "invalid":
      return "invalid_record"
    if target.record is None:
      return None
    if target.record.authority.instance_id != OURS.instance_id:
      return "authority"
    operation = target.record.operation
    return "interrupted" if operation is not None and operation.phase != "settled" else None

  def test_every_read(self):
    records = [None, *(TargetRecord(authority, APPLIED, RUNNING_OK, operation) for authority in (OURS, RESTORED, FOREIGN)
                       for operation in (None, *(Operation("o1", "deploy", phase, AT) for phase in PHASES)))]
    seen = set()
    for kind in READS:
      for kept in records:
        target = TargetRead(kind, kept if kind in ("present", "unreachable") else None)
        if kind == "present" and kept is None:
          continue
        deploy = lifecycle_refusal(target, OURS, "deploy")
        assert deploy == self.deploy_expected(target), target
        # A Stop and a Delete never wait for old work: refused only when Deploy is refused for the worker or the owner.
        for contract in ("stop", "delete"):
          assert lifecycle_refusal(target, OURS, contract) == (deploy if deploy in ("unreachable", "authority") else None)
        seen.add(deploy)
    assert seen == {None, "unreachable", "invalid_record", "authority", "interrupted"}

  def test_a_settled_record_from_before_a_restore_does_not_refuse(self):
    settled = Operation("o1", "deploy", "settled", AT, AT, outcome="succeeded", verified_on_worker_at=AT)
    assert lifecycle_refusal(TargetRead("present", TargetRecord(RESTORED, APPLIED, RUNNING_OK, settled)), OURS, "deploy") is None


UNSETTLED = Operation("d3", "deploy", "executing", AT)


@pytest.mark.parametrize("target, incident", [
    (TargetRead("invalid"), "unreadable"),
    (present(applied=APPLIED, settled=RUNNING_OK, operation=UNSETTLED), "d3"),
    (TargetRead("present", TargetRecord(RESTORED, operation=UNSETTLED)), "d3"),
    (present(applied=APPLIED, settled=RUNNING_OK), None),
    (TargetRead("present", TargetRecord(FOREIGN, operation=UNSETTLED)), None),
    (TargetRead("unreachable", present(operation=UNSETTLED).record), None),
    (TargetRead("absent"), None),
], ids=["unreadable", "unsettled", "unsettled before a restore", "settled", "another Sage's", "unreachable", "absent"])
def test_the_incident_to_recover_from_is_an_unreadable_record_or_an_unsettled_operation_of_this_sage(target, incident):
  assert recovery_incident(target, OURS.instance_id) == incident


CORRECTIONS = {
    "never read": (TargetRead("unobserved"), Runtime("unobserved"), False, Correction("read")),
    "a read that failed, the worker reporting": (TargetRead("unreachable", DEPLOYED.record), known(), True, Correction("read")),
    "a read that failed, the worker silent": (TargetRead("unreachable", DEPLOYED.record), Runtime("stale"), False, None),
    "unreadable": (TargetRead("invalid"), known(), True, Correction("recover", "unreadable")),
    "a deploy that never settled": (present(applied=APPLIED, settled=RUNNING_OK, operation=UNSETTLED), known(), True,
                                    Correction("recover", "interrupted")),
    "a deploy from before a restore that never settled": (TargetRead("present", TargetRecord(RESTORED, operation=UNSETTLED)),
                                                          known(), True, Correction("recover", "interrupted")),
    "an automatic backup that never settled": (
        present(applied=APPLIED, settled=RUNNING_OK, operation=Operation("b1", "backup_preserve", "executing", AT)),
        known("exited"), True, Correction("recover", "interrupted")),
    "another Sage's record": (TargetRead("present", TargetRecord(FOREIGN, APPLIED, RUNNING_OK)), known(authority=FOREIGN),
                              True, None),
    "a record from before a restore": (TargetRead("present", TargetRecord(RESTORED, APPLIED, RUNNING_OK)),
                                       known(authority=RESTORED), True, Correction("reset", "restored")),
    "a runtime from before a restore under a current record": (DEPLOYED, known(authority=RESTORED), True,
                                                               Correction("reset", "restored")),
    "running after a stop": (present(applied=APPLIED, settled=STOPPED_OK), known(), True,
                             Correction("reset", "unexpected_running")),
    "running with no outcome": (present(), known(), True, Correction("reset", "unexpected_running")),
    "running another deployment": (DEPLOYED, known(deployment="d0"), True, Correction("reset", "unexpected_deployment")),
    "running its deployment": (DEPLOYED, known(), True, None),
    "exited after its deployment": (DEPLOYED, known("exited"), True, None),
    "running without a record": (TargetRead("absent"), known(deployment="d0"), True, Correction("reset", "no_record")),
    "another Sage's runtime without a record": (TargetRead("absent"), known(authority=FOREIGN), True, None),
    "a stale runtime after a stop": (present(applied=APPLIED, settled=STOPPED_OK), Runtime("stale", RuntimeReading("running", "d1", authority=OURS)),
                                     True, None),
}


@pytest.mark.parametrize("target, runtime, reporting, expected", CORRECTIONS.values(), ids=CORRECTIONS.keys())
def test_the_correction_table(target, runtime, reporting, expected):
  assert correction(target, runtime, None, OURS, reporting) == expected


DEPLOYED_BOOT = present(applied=APPLIED, settled=RUNNING_BOOT)
REBOOT_CORRECTIONS = {
    "exited after worker reboot": (DEPLOYED_BOOT, known("exited"), "boot-2", Correction("reboot_start", "worker_reboot")),
    "absent after worker reboot": (DEPLOYED_BOOT, known("absent", None, None), "boot-2", Correction("reboot_start", "worker_reboot")),
    "exited in Emergency mode after worker reboot": (present(applied=EMERGENCY, settled=RUNNING_BOOT), known("exited"), "boot-2",
                                                     Correction("reboot_start", "worker_reboot")),
    "exited on same boot (crash)": (DEPLOYED_BOOT, known("exited"), "boot-1", None),
    "running on another boot": (DEPLOYED_BOOT, known("running"), "boot-2", None),
    "exited without a settled boot id": (DEPLOYED, known("exited"), "boot-2", None),
    "exited without a reported boot id": (DEPLOYED_BOOT, known("exited"), None, None),
    "stopped after worker reboot": (present(applied=APPLIED, settled=STOPPED_OK), known("exited"), "boot-2", None),
    "failed after worker reboot": (present(applied=APPLIED, settled=FAILED), known("exited"), "boot-2", None),
    "stale runtime after worker reboot": (DEPLOYED_BOOT, Runtime("stale", RuntimeReading("exited", "d1", authority=OURS)), "boot-2", None),
    "foreign exited runtime after worker reboot": (DEPLOYED_BOOT, known("exited", authority=FOREIGN), "boot-2", None),
    "restored record after worker reboot": (TargetRead("present", TargetRecord(RESTORED, APPLIED, RUNNING_BOOT)),
                                            known("exited", authority=RESTORED), "boot-2", Correction("reset", "restored")),
}


@pytest.mark.parametrize("target, runtime, boot_id, expected", REBOOT_CORRECTIONS.values(), ids=REBOOT_CORRECTIONS.keys())
def test_the_reboot_correction_table(target, runtime, boot_id, expected):
  assert correction(target, runtime, None, OURS, True, boot_id) == expected


READ, RECOVER, RESET, REBOOT = (Correction("read"), Correction("recover", "interrupted"), Correction("reset", "restored"),
                                Correction("reboot_start", "worker_reboot"))


@pytest.mark.parametrize("found, intent, reporting, expected", [
    (None, None, True, None),
    (READ, None, True, READ),
    (REBOOT, None, True, REBOOT),
    (None, "deploy", True, Correction("resume", "deploy")),
    (None, "deploy", False, None),
    (READ, "deploy", True, READ),
    (RECOVER, "deploy", True, RECOVER),
    (RESET, "deploy", True, RESET),
    (REBOOT, "deploy", True, Correction("resume", "deploy")),
    (RESET, "stop", True, Correction("resume", "stop")),
    (REBOOT, "stop", True, Correction("resume", "stop")),
    (READ, "delete", True, Correction("resume", "delete")),
    (READ, "stop", False, None),
])
def test_the_reconciliation_table(found, intent, reporting, expected):
  assert reconciliation(found, intent, reporting) == expected


def test_every_combination_of_facts_gets_the_correction_its_rules_give():
  seen = set()
  for target, runtime, live, reporting, boot_id in itertools.product(
          every_target(), every_runtime(), (None, *CONTRACTS), (True, False), (None, "boot-1", "boot-2")):
    result = correction(target, runtime, live, OURS, reporting, boot_id)
    seen.add(result)
    record = target.record if target.kind == "present" else None
    reading = runtime.reading if runtime.knowledge == "known" else None
    labelled_ours = reading is not None and reading.authority is not None and reading.authority.instance_id == OURS.instance_id
    unsettled = record is not None and record.operation is not None and record.operation.phase != "settled"
    facts = (target, runtime, live, reporting, boot_id)

    if live is not None:
      assert result is None, facts
    elif target.kind == "unobserved":
      assert result == Correction("read"), facts
    elif not reporting:
      assert result is None, facts
    elif target.kind == "unreachable":
      assert result == Correction("read"), facts
    elif record is not None and record.authority.instance_id != OURS.instance_id:
      assert result is None, facts
    elif target.kind == "invalid" or unsettled:
      assert result is not None and result.kind == "recover", facts
    elif record is not None and record.authority != OURS:
      assert result == Correction("reset", "restored"), facts
    elif not (reading is not None and reading.state in RUNNING and labelled_ours):
      rebooted = (record is not None and reading is not None and reading.state not in RUNNING
                  and reading.authority in (None, OURS) and record.settled is not None
                  and record.settled.runtime_goal == "running" and record.settled.result == "succeeded"
                  and record.applied is not None and record.settled.boot_id is not None and boot_id is not None
                  and record.settled.boot_id != boot_id)
      assert result == (Correction("reboot_start", "worker_reboot") if rebooted else None), facts
    else:
      agrees = (record is not None and reading.authority == OURS and record.settled is not None
                and record.settled.runtime_goal == "running" and record.applied is not None
                and reading.deployment_id == record.applied.deployment_id)
      assert (result is None) == agrees and (result is None or result.kind == "reset"), facts
  assert {result.kind for result in seen if result} == {"read", "recover", "reset", "reboot_start"}
  assert {result.cause for result in seen if result and result.kind == "reset"} == {
      "restored", "unexpected_running", "unexpected_deployment", "no_record"}


MAINTENANCE = {
    "a manual backup of a stopped container": ("backup_stopped", STOPPED_OK, APPLIED, RuntimeReading("absent"), None),
    "a manual backup after a failure that left it stopped": ("backup_stopped", FAILED, APPLIED, RuntimeReading("exited"), "failed"),
    "a manual backup of a running container": ("backup_stopped", RUNNING_OK, APPLIED, RuntimeReading("running", "d1"), "running"),
    "a manual backup of one stopped by its record that runs": ("backup_stopped", STOPPED_OK, APPLIED, RuntimeReading("running", "d1"),
                                                               "running"),
    "a manual backup of one never deployed": ("backup_stopped", None, None, RuntimeReading("absent"), "not_deployed"),
    "an automatic backup of one running its deployment": ("backup_preserve", RUNNING_OK, APPLIED, RuntimeReading("running", "d1", authority=OURS), None),
    "an automatic backup of one stopped": ("backup_preserve", STOPPED_OK, APPLIED, RuntimeReading("absent"), None),
    "an automatic backup after a failure": ("backup_preserve", FAILED, APPLIED, RuntimeReading("exited"), "failed"),
    "an automatic backup of one that exited": ("backup_preserve", RUNNING_OK, APPLIED, RuntimeReading("exited", "d1", authority=OURS), "unexpected_runtime"),
    "an automatic backup of one running another deployment": ("backup_preserve", RUNNING_OK, APPLIED, RuntimeReading("running", "d0", authority=OURS),
                                                              "unexpected_runtime"),
    "an automatic backup of one running without authority": ("backup_preserve", RUNNING_OK, APPLIED, RuntimeReading("running", "d1"),
                                                             "unexpected_runtime"),
    "an automatic backup of one running stale authority": ("backup_preserve", RUNNING_OK, APPLIED, RuntimeReading("running", "d1", authority=RESTORED),
                                                           "unexpected_runtime"),
    "an automatic backup of one stopped that runs": ("backup_preserve", STOPPED_OK, APPLIED, RuntimeReading("running", "d1", authority=OURS),
                                                     "unexpected_runtime"),
    "an automatic backup whose runtime is not known": ("backup_preserve", STOPPED_OK, APPLIED, None, "unexpected_runtime"),
    "an automatic backup of one never deployed": ("backup_preserve", None, None, RuntimeReading("absent"), "not_deployed"),
    "a backup by commands of one running its deployment": ("backup_live", RUNNING_OK, APPLIED, RuntimeReading("running", "d1", authority=OURS), None),
    "a backup by commands of one stopped": ("backup_live", STOPPED_OK, APPLIED, RuntimeReading("absent"), "not_running"),
    "a backup by commands of one that exited": ("backup_live", RUNNING_OK, APPLIED, RuntimeReading("exited", "d1", authority=OURS), "not_running"),
    "a backup by commands of one stopped that runs": ("backup_live", STOPPED_OK, APPLIED, RuntimeReading("running", "d1", authority=OURS),
                                                      "not_running"),
    "a backup by commands after a deploy that failed": ("backup_live", Settled("d1", "running", "failed", AT), APPLIED,
                                                        RuntimeReading("running", "d1", authority=OURS), "failed"),
    "a backup by commands of one running another deployment": ("backup_live", RUNNING_OK, APPLIED, RuntimeReading("running", "d0", authority=OURS),
                                                               "unexpected_runtime"),
    "a backup by commands whose runtime is not known": ("backup_live", RUNNING_OK, APPLIED, None, "not_running"),
    "a backup by commands of one never deployed": ("backup_live", None, None, RuntimeReading("running", "d1", authority=OURS), "not_deployed"),
    "a restore into a stopped container": ("restore_stopped", STOPPED_OK, APPLIED, RuntimeReading("absent"), None),
    "a restore into one never deployed": ("restore_stopped", None, None, RuntimeReading("absent"), None),
    "a restore after a failure that left it stopped": ("restore_stopped", FAILED, APPLIED, RuntimeReading("exited"), "failed"),
    "a restore into a running container": ("restore_stopped", RUNNING_OK, APPLIED, RuntimeReading("running", "d1", authority=OURS), "running"),
    "a restore into one never deployed that runs": ("restore_stopped", None, None, RuntimeReading("running", "d1", authority=OURS), "running"),
    "a restore in place into a running container": ("restore_live", RUNNING_OK, APPLIED, RuntimeReading("running", "d1", authority=OURS), None),
    "a restore in place into a stopped container": ("restore_live", STOPPED_OK, APPLIED, RuntimeReading("absent"), None),
    "a restore in place into one never deployed": ("restore_live", None, None, RuntimeReading("absent"), None),
    "a restore in place into one never deployed that runs": ("restore_live", None, None, RuntimeReading("running", "d1", authority=OURS), "running"),
    "a restore in place after a failure": ("restore_live", FAILED, APPLIED, RuntimeReading("exited"), "failed"),
    "a restore in place into one that exited": ("restore_live", RUNNING_OK, APPLIED, RuntimeReading("exited", "d1", authority=OURS),
                                                "unexpected_runtime"),
    "a restore in place into one running another deployment": ("restore_live", RUNNING_OK, APPLIED,
                                                               RuntimeReading("running", "d0", authority=OURS), "unexpected_runtime"),
    "a backup by commands of one in Emergency mode": ("backup_live", RUNNING_OK, EMERGENCY, RuntimeReading("running", "d1", authority=OURS),
                                                      "emergency"),
    "an automatic backup of one in Emergency mode": ("backup_preserve", RUNNING_OK, EMERGENCY, RuntimeReading("running", "d1", authority=OURS),
                                                     "emergency"),
    "a restore in place into one in Emergency mode": ("restore_live", RUNNING_OK, EMERGENCY, RuntimeReading("running", "d1", authority=OURS),
                                                      "emergency"),
    "a backup of one stopped after Emergency mode": ("backup_stopped", STOPPED_OK, EMERGENCY, RuntimeReading("absent"), None),
    "a restore in place into one stopped after Emergency mode": ("restore_live", STOPPED_OK, EMERGENCY, RuntimeReading("absent"),
                                                                 None),
}


@pytest.mark.parametrize("contract, settled, applied, reading, expected", MAINTENANCE.values(), ids=MAINTENANCE.keys())
def test_the_backup_refusal_table(contract, settled, applied, reading, expected):
  assert maintenance_refusal(contract, settled, applied, reading, OURS) == expected


@pytest.mark.parametrize("backup_command, restore_command, rule", [
    (None, None, "restore_stopped"), ("", "restore", "restore_stopped"), ("dump", None, "restore_live"), ("dump", "load", "backup_live")])
def test_a_restore_follows_the_rules_its_volumes_commands_give(backup_command, restore_command, rule):
  assert restore_rule(backup_command, restore_command) == rule


@pytest.mark.parametrize("contract, view, expected", [
    ("backup_stopped", ContainerView("inactive", "current"), None),
    ("backup_stopped", ContainerView("active", "current"), "not_stopped"),
    ("restore_stopped", ContainerView("error", "current", "failed"), "not_stopped"),
    ("backup_live", ContainerView("error", "current", "unhealthy"), None),
    ("backup_live", ContainerView("inactive", "current"), "not_running"),
    ("restore_live", ContainerView("inactive", "current"), None),
    ("restore_live", ContainerView("checking", "unknown"), "not_settled"),
], ids=["stopped", "running for a stopped backup", "failed for a stopped restore", "unhealthy for a backup by commands",
        "stopped for a backup by commands", "stopped for a restore in place", "checking for a restore in place"])
def test_a_request_takes_only_the_views_its_rules_admit(contract, view, expected):
  settled, reading = (
      (RUNNING_OK, RuntimeReading("running", "d1", authority=OURS)) if view.headline in ("active", "error")
      else (STOPPED_OK, RuntimeReading("absent")))
  assert maintenance_admission(contract, view, settled, APPLIED, reading, OURS) == expected


def test_an_admitted_view_still_gets_the_refusal_of_its_record_and_runtime():
  assert maintenance_admission("backup_live", ContainerView("emergency", "current"), RUNNING_OK, EMERGENCY,
                               RuntimeReading("running", "d1", authority=OURS), OURS) == "emergency"


def test_every_combination_gets_the_backup_refusal_its_rules_give():
  readings = [None, *(RuntimeReading(state, deployment, authority=authority)
                      for state in ("absent", "exited", "created", *RUNNING)
                      for deployment in (None, "d0", "d1")
                      for authority in (None, OURS, RESTORED, FOREIGN))]
  for contract, settled, applied, reading in itertools.product(
          ("backup_stopped", "backup_live", "backup_preserve", "restore_stopped", "restore_live"),
          (None, RUNNING_OK, STOPPED_OK, FAILED, Settled("d1", "running", "failed", AT)),
          (None, APPLIED, EMERGENCY), readings):
    result = maintenance_refusal(contract, settled, applied, reading, OURS)
    emergency = applied is not None and applied.emergency_mode
    running = reading is not None and reading.state in RUNNING
    facts = (contract, settled, applied, reading)
    if contract in ("restore_stopped", "restore_live") and settled is None:
      assert result == ("running" if running else None), facts
    elif settled is None:
      assert result == "not_deployed", facts
    elif contract == "backup_live" and (settled.runtime_goal == "stopped" or not running):
      assert result == "not_running", facts
    elif contract == "backup_live":
      kept = applied is not None and reading.authority == OURS and reading.deployment_id == applied.deployment_id
      assert result == ("failed" if settled.result == "failed" else "emergency" if emergency
                        else None if kept else "unexpected_runtime"), facts
    elif contract not in ("backup_preserve", "restore_live") and (settled.runtime_goal == "running" or running):
      assert result == "running", facts
    elif contract not in ("backup_preserve", "restore_live"):
      assert result == ("failed" if settled.result == "failed" else None), facts
    elif settled.result == "failed":
      assert result == "failed", facts
    elif settled.runtime_goal == "running" and emergency:
      assert result == "emergency", facts
    else:
      kept = (running and applied is not None and reading.authority == OURS and reading.deployment_id == applied.deployment_id
              if settled.runtime_goal == "running"
              else reading is not None and not running)
      assert result == (None if kept else "unexpected_runtime"), facts


def test_applied_build_and_runs_deployment_require_matching_authority():
  built = Applied("d1", "h1", AT, build="b1")
  assert applied_build(TargetRead("present", TargetRecord(OURS, built, RUNNING_OK)), OURS) == "b1"
  assert applied_build(TargetRead("present", TargetRecord(RESTORED, built, RUNNING_OK)), OURS) is None
  assert applied_build(TargetRead("present", TargetRecord(FOREIGN, built, RUNNING_OK)), OURS) is None
  assert applied_build(TargetRead("unreachable", TargetRecord(OURS, built, RUNNING_OK)), OURS) is None
  assert applied_build(TargetRead("absent"), OURS) is None

  assert runs_deployment(RuntimeReading("running", "d1", authority=OURS), OURS, "d1") is True
  assert runs_deployment(RuntimeReading("running", "d1", authority=None), OURS, "d1") is False
  assert runs_deployment(RuntimeReading("running", "d1", authority=RESTORED), OURS, "d1") is False
  assert runs_deployment(RuntimeReading("running", "d1", authority=FOREIGN), OURS, "d1") is False
  assert runs_deployment(RuntimeReading("running", "d0", authority=OURS), OURS, "d1") is False
  assert runs_deployment(None, OURS, "d1") is False


INTERRUPTED = Operation("d3", "deploy", "executing", AT)
STOPPED_BY_INTENT = {
    "no record": (TargetRead("absent"), True),
    "stopped by an outcome that succeeded": (present(applied=APPLIED, settled=STOPPED_OK), True),
    "stopped by a failure": (present(applied=APPLIED, settled=FAILED), True),
    "a record with no outcome yet": (present(), True),
    "running by its last outcome": (present(applied=APPLIED, settled=RUNNING_OK), False),
    "stopped with an operation unsettled": (present(applied=APPLIED, settled=STOPPED_OK, operation=INTERRUPTED), False),
    "stopped by a record of before a restore": (TargetRead("present", record(authority=RESTORED, settled=STOPPED_OK)), False),
    "stopped by another Sage's record": (TargetRead("present", record(authority=FOREIGN, settled=STOPPED_OK)), False),
    "a record that can't be read": (TargetRead("invalid"), False),
    "a worker that can't be asked": (TargetRead("unreachable", record(settled=STOPPED_OK)), False),
    "a record never read": (TargetRead("unobserved"), False),
}


@pytest.mark.parametrize("target, expected", STOPPED_BY_INTENT.values(), ids=STOPPED_BY_INTENT.keys())
def test_a_container_is_meant_to_be_stopped_only_by_its_own_current_record_or_none(target, expected):
  assert stopped_by_intent(target, OURS) is expected


EMERGENCY_BY_INTENT = {
    "running in Emergency mode by its last outcome": (IN_EMERGENCY, True),
    "running out of Emergency mode": (DEPLOYED, False),
    "stopped after Emergency mode": (present(applied=EMERGENCY, settled=STOPPED_OK), False),
    "a deploy in Emergency mode that failed": (present(applied=EMERGENCY, settled=Settled("d2", "running", "failed", AT)), False),
    "a record of before a restore": (TargetRead("present", record(authority=RESTORED, applied=EMERGENCY, settled=RUNNING_OK)),
                                     False),
    "another Sage's record": (TargetRead("present", record(authority=FOREIGN, applied=EMERGENCY, settled=RUNNING_OK)), False),
    "a worker that can't be asked": (TargetRead("unreachable", IN_EMERGENCY.record), False),
    "no record": (TargetRead("absent"), False),
}


@pytest.mark.parametrize("target, expected", EMERGENCY_BY_INTENT.values(), ids=EMERGENCY_BY_INTENT.keys())
def test_a_container_is_meant_to_run_in_emergency_mode_only_by_its_own_current_record(target, expected):
  assert emergency_by_intent(target, OURS) is expected


class TestIncompleteRestore:
  STOP = Operation("s1", "stop", "settled", AT, AT, outcome="succeeded", verified_on_worker_at=AT)
  FIELDS = {"applied": APPLIED, "settled": STOPPED_OK, "operation": STOP, "restore_incident": "r1"}
  TARGET = present(**FIELDS)
  STOPPED = known("absent", None, None)

  @pytest.mark.parametrize("operation_id, reason, expected", [
      ("r1", "disk full", "disk full"),
      ("s1", "its stop was interrupted", None),
      ("s2", "it ran after it was stopped", None),
  ])
  def test_only_the_incidents_own_failure_explains_the_warning(self, operation_id, reason, expected):
    settled = Settled(operation_id, "stopped", "failed", AT, reason)
    view = decide(present(settled=settled, restore_incident="r1"), self.STOPPED)
    assert (view.reason, view.detail) == ("restore_incomplete", expected)

  def test_it_refuses_all_but_a_stop_and_a_delete_whatever_the_state_generation(self):
    for target in (self.TARGET, TargetRead("present", TargetRecord(RESTORED, **self.FIELDS))):
      assert restore_incident(target, OURS) == "r1"
      for contract in CONTRACTS:
        assert lifecycle_refusal(target, OURS, contract) == (None if contract in ("stop", "delete") else "restore_incomplete")
    assert restore_incident(TargetRead("present", TargetRecord(FOREIGN, **self.FIELDS)), OURS) is None

  @pytest.mark.parametrize("runtime", [STOPPED, known("running"), Runtime("stale"), Runtime("unreachable")])
  def test_it_is_shown_over_a_stop_that_succeeded_and_refuses_each_request(self, runtime):
    view = decide(self.TARGET, runtime)
    assert (view.headline, view.reason) == ("error", "restore_incomplete")
    for contract in ("backup_stopped", "restore_stopped", "backup_live", "restore_live"):
      assert maintenance_admission(contract, view, STOPPED_OK, APPLIED, runtime.reading, OURS) == "restore_incomplete"
    for name in ("deploy", "backup", "restore", "stop"):
      assert container_refusal(name, None, None, (), view, "r1") == (None if name == "stop" else "restore_incomplete")

  @pytest.mark.parametrize("target, runtime, asked, refusal", [
      (TARGET, STOPPED, {}, None),
      (TARGET, known("exited"), {}, None),
      (present(applied=APPLIED, settled=FAILED, operation=STOP), STOPPED, {}, "This container has no incomplete restore to acknowledge."),
      (TARGET, STOPPED, {"intent": "deploy"}, "Another action on this container is running or waiting."),
      (TARGET, STOPPED, {"live": "stop"}, "Another action on this container is running or waiting."),
      (TARGET, STOPPED, {"queued": ("deploy",)}, "Another action on this container is running or waiting."),
      (TargetRead("unreachable", TARGET.record), STOPPED, {}, "This container's worker can't be reached."),
      (TARGET, Runtime("unreachable"), {}, "This container's worker can't be reached."),
      (TargetRead("present", TargetRecord(RESTORED, **FIELDS)), STOPPED, {}, "Sage is still recovering this container."),
      (present(**{**FIELDS, "operation": Operation("s2", "stop", "executing", AT)}), STOPPED, {}, "Sage is still recovering this container."),
      (TARGET, Runtime("stale", STOPPED.reading), {}, "Sage is still checking whether this container is stopped."),
      (TARGET, known("exited", authority=FOREIGN), {}, "This container's runtime on its worker is not from this Sage's current state."),
      (TARGET, known("running"), {}, "This container is still running."),
      (TARGET, known("restarting"), {}, "This container is still running."),
  ])
  def test_it_is_acknowledged_only_settled_and_known_stopped_with_nothing_else_asked(self, target, runtime, asked, refusal):
    assert acknowledgement_refusal(target, runtime, OURS, **asked) == refusal


class TestContainerRefusal:
  IDLE = ContainerView("inactive", "current")
  RECOVERING = ContainerView("recovering", "current", "interrupted")

  @pytest.mark.parametrize("name, intent, live, queued, view, expected", [
      ("deploy", None, None, (), IDLE, None),
      ("deploy", "stop", None, (), IDLE, "being_stopped"),
      ("deploy", "delete", None, (), IDLE, "being_deleted"),
      ("backup", None, "stop", (), IDLE, "being_stopped"),
      ("restore", None, None, ("force_delete",), IDLE, "being_deleted"),
      ("stop", "stop", None, (), IDLE, None),
      ("stop", None, None, ("delete",), IDLE, "being_deleted"),
      ("stop", "delete", None, (), IDLE, "being_deleted"),
      ("stop", None, "deploy", (), RECOVERING, None),
      ("deploy", None, "deploy", (), IDLE, "busy"),
      ("deploy", None, "acknowledge_restore", (), IDLE, "busy"),
      ("backup", None, "restore", (), IDLE, "busy"),
      ("backup", None, "deploy", (), IDLE, "busy"),
      ("restore", None, "backup", (), IDLE, "busy"),
      ("deploy", None, "backup_automatic", (), IDLE, None),
      ("deploy", None, "reboot_start", (), IDLE, None),
      ("deploy", None, None, ("deploy",), IDLE, None),
      ("deploy", None, None, (), RECOVERING, "interrupted"),
      ("deploy", "deploy", None, (), ContainerView("error", "current", "failed"), None),
  ])
  def test_the_refusal_table(self, name, intent, live, queued, view, expected):
    assert container_refusal(name, intent, live, queued, view) == expected

  @pytest.mark.parametrize("name, outranking", [("backup_automatic", ("stop", "delete")), ("reboot_start", ("deploy", "stop", "delete"))])
  @pytest.mark.parametrize("intent", [None, "deploy", "stop", "delete"])
  def test_background_container_work_is_outranked_by_a_pending_stop_or_delete_and_a_start_after_reboot_by_a_deploy(
          self, name, outranking, intent):
    assert (outranked(name, intent) is not None) is (intent in outranking)


ACTIVE, UNHEALTHY = ContainerView("active", "current"), ContainerView("error", "current", "unhealthy")


@pytest.mark.parametrize("seen, view, runtime, change, now", [
    (None, ACTIVE, known(), None, (False, "d1")),
    (None, UNHEALTHY, known(health="unhealthy"), None, (True, "d1")),
    ((False, "d1"), UNHEALTHY, known(health="unhealthy"), "unhealthy", (True, "d1")),
    ((True, "d1"), UNHEALTHY, known(health="unhealthy"), None, (True, "d1")),
    ((True, "d1"), ACTIVE, known(health="healthy"), "healthy", (False, "d1")),
    ((True, "d1"), ACTIVE, known(deployment="d2"), None, (False, "d2")),
    ((True, "d1"), ContainerView("deploying", "current"), known(health="starting"), None, (False, "d1")),
    ((True, "d1"), ContainerView("error", "current", "unexpected_exit"), known("exited"), None, (False, "d1")),
    ((True, "d1"), ContainerView("checking", "current"), Runtime("stale", known().reading), None, (True, "d1")),
    ((False, "d1"), ContainerView("error", "current", "unreachable"), Runtime("unreachable"), None, (False, "d1")),
    (None, ContainerView("checking", "unknown"), Runtime("unobserved"), None, None),
], ids=["first seen active", "first seen unhealthy", "turns unhealthy", "stays unhealthy", "turns healthy",
        "another deployment", "a deploy", "an exit", "not known", "its worker unreachable", "never seen"])
def test_the_health_changes_recorded(seen, view, runtime, change, now):
  assert health_change(seen, view, runtime) == (change, now)


@pytest.mark.parametrize("cpu_limit, cores, refusal", [
    (None, 2, None), (2.0, 2, None), (2.1, 2, "cpu_limit"), (64.0, None, None)])
def test_a_cpu_limit_over_the_workers_cpus_refuses_a_deploy(cpu_limit, cores, refusal):
  assert cpu_limit_refusal(cpu_limit, cores) == refusal


@pytest.mark.parametrize("containers, refused", [
    ([], False),
    ([(ContainerView("inactive", "current"), ())], False),
    ([(ContainerView("inactive", "not_deployed"), ()), (ContainerView("inactive", "dirty"), ())], False),
    ([(ContainerView("inactive", "current"), ()), (ContainerView("active", "current"), ())], True),
    ([(ContainerView("inactive", "current"), ("deploy",))], True),
    ([(ContainerView("error", "current", "failed"), ())], True),
])
def test_a_volume_is_deleted_only_while_every_container_is_stopped_with_nothing_queued(containers, refused):
  assert (volume_deletion_refusal((view, queued, None) for view, queued in containers) is not None) == refused


DIGEST = "sha256:" + "3f2a9c1b7d4e" + "0" * 52
SHA = "a1b2c3d" + "0" * 33


@pytest.mark.parametrize("requested, version", [
    ("ghcr.io/org/app:v1.2", "v1.2 (3f2a9c1b7d4e)"),
    ("nginx", "latest (3f2a9c1b7d4e)"),
    ("registry.example.test:5000/app", "latest (3f2a9c1b7d4e)"),
    ("registry.example.test:5000/app:2", "2 (3f2a9c1b7d4e)"),
    ("nginx:1.27@sha256:" + "9" * 64, "1.27 (3f2a9c1b7d4e)"),
    ("nginx@sha256:" + "9" * 64, "3f2a9c1b7d4e"),
], ids=["a tag", "no tag", "a registry port and no tag", "a registry port and a tag", "a tag and a digest", "only a digest"])
def test_a_docker_deploy_names_its_tag_and_short_digest(requested, version):
  image = f"{requested.partition('@')[0]}@{DIGEST}"
  assert deploy_details(image, requested) == {"image": image, "version": version}


@pytest.mark.parametrize("ref, details", [
    ("main", {"ref": "main", "version": "main (a1b2c3d)"}),
    ("", {"version": "default branch (a1b2c3d)"}),
], ids=["a ref", "the default branch"])
def test_a_git_deploy_names_its_ref_and_short_commit(ref, details):
  image = f"127.0.0.1:5000/1:{SHA}-{'b' * 64}@{DIGEST}"
  assert deploy_details(image, None, "build1", ref, SHA) == {"image": image, "build": "build1", "commit": SHA, **details}


def test_a_deploy_in_emergency_mode_names_it_and_one_out_of_it_does_not():
  image, built = f"nginx@{DIGEST}", f"127.0.0.1:5000/1:{SHA}-{'b' * 64}@{DIGEST}"
  assert deploy_details(image, "nginx", emergency_mode=True) == {**deploy_details(image, "nginx"), "emergency_mode": True}
  assert deploy_details(built, None, "build1", "", SHA, emergency_mode=True) == {
      **deploy_details(built, None, "build1", "", SHA), "emergency_mode": True}
  assert "emergency_mode" not in deploy_details(image, "nginx", emergency_mode=False)
