"""A container's status, decided from the facts its owners hold: the record on its worker, what the worker reports
of its runtime and the operation running on it."""
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timezone

import config
from services.applications.rules import backs_up_live
from services.containers.record import Applied, Authority, Settled, TargetRead

HEADLINES = ("active", "emergency", "inactive", "deploying", "starting", "stopping", "deleting", "backup", "restoring", "recovering", "error",
             "checking")
CONFIG = ("current", "dirty", "not_deployed", "unknown")
KNOWLEDGE = ("unobserved", "known", "stale", "unreachable")
PROGRESS = {"deploy": "deploying", "reboot_start": "starting", "stop": "stopping", "delete": "deleting", "force_delete": "deleting",
            "backup": "backup", "backup_automatic": "backup", "restore": "restoring"}
RUNNING = ("running", "paused", "restarting")
# The views of a container running its deployment, healthy or not, and of one stopped as its record says: what a
# maintenance operation that needs it running or stopped takes.
RUNNING_VIEWS = (("active", None), ("error", "unhealthy"))
STOPPED_VIEWS = (("inactive", None),)
# The views (headline and reason) each container may have for a manual backup or restore, by the rules it follows,
# with the refusal of any other. Live contracts let `emergency` through so `maintenance_refusal` gives its reason.
ADMITTED = {"backup_stopped": (STOPPED_VIEWS, "not_stopped"), "restore_stopped": (STOPPED_VIEWS, "not_stopped"),
            "backup_live": (RUNNING_VIEWS + (("emergency", None),), "not_running"),
            "restore_live": (RUNNING_VIEWS + STOPPED_VIEWS + (("emergency", None),), "not_settled")}


@dataclass(frozen=True)
class RuntimeReading:
  """Docker's state of the container (`absent` when the worker has none), the authority and deployment its labels
  name, its health with the checks failed in a row, and how it last exited, and when, in nanoseconds on the worker's clock."""
  state: str
  deployment_id: str | None = None
  health: str | None = None
  exit_code: int | None = None
  oom_killed: bool = False
  authority: Authority | None = None
  failing_streak: int | None = None
  finished_at: int | None = None


@dataclass(frozen=True)
class Runtime:
  """How much is known of the runtime now, with the last reading, which is current only when `knowledge` is known."""
  knowledge: str
  reading: RuntimeReading | None = None

  def __post_init__(self):
    if self.knowledge == "known" and self.reading is None:
      raise ValueError("A known runtime has a reading.")


@dataclass(frozen=True)
class ContainerFacts:
  expected: Authority
  target: TargetRead
  runtime: Runtime
  live: str | None = None
  desired_hash: str | None = None
  intent: str | None = None
  queued: tuple[str, ...] = ()  # the names of the requests waiting their turn on it


@dataclass(frozen=True)
class ContainerView:
  headline: str
  config: str
  reason: str | None = None
  detail: str | None = None


# The operations that never wait for old work: they stop what it left running and take its record over.
TAKE_OVER = ("stop", "delete")
# The intent each request leaves on the container from its acceptance until it reaches its outcome, so a restart
# resumes it; a resumed Delete is never forced.
INTENTS = {"deploy": "deploy", "stop": "stop", "delete": "delete", "force_delete": "delete"}
# The intents of the requests that outrank another on the container, and the refusal of a request while one is pending.
BLOCKING = {"deploy": "being_deployed", "stop": "being_stopped", "delete": "being_deleted"}
# The container's own operations, each in its slot: while one runs, every request but a Stop is refused (behind an
# automatic backup a request waits its turn).
BUSY = ("deploy", "backup", "restore")


@dataclass(frozen=True)
class Precedence:
  """How a request on a container stands to the container's other tasks, by task name: the pending or running ones
  that refuse it, and those it supersedes, removed while pending and cancelled while running."""
  refused_by: tuple[str, ...] = ()
  cancels: tuple[str, ...] = ()


# Every task that works on the container, which a Stop takes over.
_STOPPED = ("deploy", "backup", "restore", "backup_automatic", "recover", "reset", "reboot_start", "record_crash", "read_record")
_OUTRANKED = Precedence(refused_by=("stop", "delete", "force_delete"))
# By task name: a Stop or a Delete outranks every other request on the container, a Delete outranks a Stop, a forced
# Delete a Delete, and a Deploy a start after reboot, which would start the deployment it replaces. A task named nowhere
# here is never refused or superseded by them.
PRECEDENCE = {
    "deploy": _OUTRANKED,
    "backup": _OUTRANKED,
    "restore": _OUTRANKED,
    "backup_automatic": _OUTRANKED,
    "reboot_start": Precedence(refused_by=("deploy", *_OUTRANKED.refused_by)),
    "stop": Precedence(refused_by=("delete", "force_delete"), cancels=_STOPPED),
    "delete": Precedence(refused_by=("force_delete",), cancels=(*_STOPPED, "stop")),
    "force_delete": Precedence(cancels=(*_STOPPED, "stop", "delete")),
}


def outranked(name: str, intent: str | None, asked: tuple[str | None, ...] = ()) -> str | None:
  """The refusal (one of `BLOCKING`'s) of the request `name` on the container by a request that outranks it
  (`PRECEDENCE`): one queued or running on it (`asked`, by task name), or its intent, a Stop or a Delete not done yet.
  None when none does."""
  for blocker in PRECEDENCE[name].refused_by:
    if intent == INTENTS[blocker] or blocker in asked:
      return BLOCKING[INTENTS[blocker]]
  return None


def container_refusal(name: str, intent: str | None, live: str | None, queued: tuple[str, ...],
                      view: ContainerView, incident: str | None = None) -> str | None:
  """Why the container refuses the request `name`, other than a Delete, given its intent, the task running on it, the
  requests queued on it, its decided view and its `restore_incident`: a request that outranks it (`outranked`); and
  for all but a Stop, which takes old work over, that incident, one of its own operations runs (`busy`) or it is
  recovering (the view's reason). None when it takes one."""
  refusal = outranked(name, intent, (live, *queued))
  if refusal is not None or name == "stop":
    return refusal
  if incident is not None:
    return "restore_incomplete"
  if live in BUSY:
    return "busy"
  return view.reason if view.headline == "recovering" else None


def lifecycle_refusal(target: TargetRead, expected: Authority, contract: str) -> str | None:
  """Why a lifecycle operation may not begin, from the read of the container's record just taken: its worker cannot
  be asked, or the record is another Sage's; and for all but those that take old work over (`TAKE_OVER`), the record
  cannot be read, its operation never settled or its last volume restore may be incomplete. A record of this Sage from
  an earlier state generation whose operation settled does not stop it otherwise."""
  if target.kind in ("unobserved", "unreachable"):
    return "unreachable"
  record = target.record
  if record is not None and record.authority.instance_id != expected.instance_id:
    return "authority"
  if contract in TAKE_OVER:
    return None
  if target.kind == "invalid":
    return "invalid_record"
  if record is not None and record.operation is not None and record.operation.phase != "settled":
    return "interrupted"
  return "restore_incomplete" if restore_incident(target, expected) is not None else None


def restore_incident(target: TargetRead, expected: Authority) -> str | None:
  """The volume restore that may have left the container's data incomplete, until it is acknowledged: whatever became of
  the record beside it, and whatever its state generation, since a platform restore repairs no volume. None on a
  placement that another Sage's record owns."""
  if target.record is not None and target.record.authority.instance_id != expected.instance_id:
    return None
  return target.incident


def deploy_completed(target: TargetRead, expected: Authority, asked: str) -> bool:
  """Whether the Deploy `asked`, by its task's id, already succeeded or failed, by this Sage's current record of the
  container: it is the deployment applied last, or the last operation, with its outcome. An interrupted one reached none."""
  record = target.record
  if record is None or record.authority != expected:
    return False
  if record.applied is not None and record.applied.deployment_id == asked:
    return True
  return record.operation is not None and record.operation.id == asked and record.operation.outcome in ("succeeded", "failed")


def stopped_by_intent(target: TargetRead, expected: Authority) -> bool:
  """Whether the read of the container's record says it is meant to be stopped: no record, or this Sage's current one
  whose last intentional outcome stopped it, or that has none, with no operation unsettled."""
  if target.kind == "absent":
    return True
  record = target.record
  if target.kind != "present" or record.authority != expected:
    return False
  return ((record.settled is None or record.settled.runtime_goal == "stopped")
          and (record.operation is None or record.operation.phase == "settled"))


def emergency_by_intent(target: TargetRead, expected: Authority) -> bool:
  """Whether the read of the container's record says it is meant to run in Emergency mode: this Sage's current
  record, whose last intentional outcome, a success, runs a deployment applied in it."""
  record = target.record
  return (target.kind == "present" and record.authority == expected and record.settled is not None
          and record.settled.runtime_goal == "running" and record.settled.result == "succeeded"
          and record.applied is not None and record.applied.emergency_mode)


def applied_build(target: TargetRead, expected: Authority) -> str | None:
  """The build id the container applied under `expected` authority; None without a matching record or applied build."""
  record = target.record
  if target.kind != "present" or record is None or record.authority != expected or record.applied is None:
    return None
  return record.applied.build


def runs_deployment(reading: RuntimeReading | None, expected: Authority, deployment_id: str | None) -> bool:
  """Whether `reading` is a deployment under `expected` authority with id `deployment_id`."""
  return (reading is not None and deployment_id is not None
          and reading.authority == expected and reading.deployment_id == deployment_id)


def maintenance_refusal(contract: str, settled: Settled | None, applied: Applied | None,
                        reading: RuntimeReading | None, expected: Authority) -> str | None:
  """Why a backup or a volume restore may not begin on a container, from its last intentional outcome under this
  Sage's current authority and its runtime (None when not known): a backup of volumes as they are needs it stopped by an
  outcome that succeeded, and a restore too, though one never deployed can receive data before its first Deploy; a
  backup by its volumes' commands, or one that pauses it, needs it running by an outcome that succeeded, running the deployment it
  applied; a restore in place keeps the runtime it finds, so it needs that outcome to have succeeded and the runtime to
  agree with it, though one never deployed can receive data too. None of those that need it running takes one running in Emergency mode, where the application doesn't run."""
  running = reading is not None and reading.state in RUNNING
  if contract in ("restore_stopped", "restore_live") and settled is None:
    return "running" if running else None
  if settled is None:
    return "not_deployed"
  if contract == "backup_live" and (settled.runtime_goal != "running" or not running):
    return "not_running"
  if contract in ("backup_stopped", "restore_stopped") and (settled.runtime_goal != "stopped" or running):
    return "running"
  if settled.result != "succeeded":
    return "failed"
  if contract in ("backup_stopped", "restore_stopped"):
    return None
  if settled.runtime_goal == "running" and applied is not None and applied.emergency_mode:
    return "emergency"
  if settled.runtime_goal == "running":
    agrees = running and applied is not None and runs_deployment(reading, expected, applied.deployment_id)
  else:
    agrees = reading is not None and not running
  return None if agrees else "unexpected_runtime"


def restore_rule(backup_command: str | None, restore_command: str | None) -> str:
  """The rules of `maintenance_refusal` and `ADMITTED` a restore into a volume with these commands follows: into a
  stopped container without a backup command; in place with one, and with a restore command the container running, as
  a backup by commands needs it."""
  if not backs_up_live(backup_command):
    return "restore_stopped"
  return "backup_live" if restore_command else "restore_live"


def volume_deletion_refusal(containers: Iterable[tuple[ContainerView, tuple, str | None]]) -> str | None:
  """An incomplete restore takes precedence across the application. Otherwise every container must be inactive
  with nothing queued, since a queued Deploy mounts the volumes it was requested with."""
  blocked = False
  for view, queued, incident in containers:
    if incident is not None:
      return "Volumes can't be deleted while a container has an unacknowledged restore."
    if view.headline != "inactive" or queued:
      blocked = True
  if blocked:
    return "A volume can be deleted only while every container of its application is stopped."
  return None


def maintenance_admission(contract: str, view: ContainerView, settled: Settled | None, applied: Applied | None,
                          reading: RuntimeReading | None, expected: Authority) -> str | None:
  """Why a manual backup or a restore under the rules `contract` names may not be requested of a container: `ADMITTED`'s
  refusal unless its view is one they take (inactive: its record this Sage's, its runtime current and stopped), then
  what `maintenance_refusal` gives from its record and runtime. An incomplete restore refuses each as itself."""
  if view.reason == "restore_incomplete":
    return view.reason
  views, refused = ADMITTED[contract]
  if (view.headline, view.reason) not in views:
    return refused
  return maintenance_refusal(contract, settled, applied, reading, expected)


@dataclass(frozen=True)
class Correction:
  """What reconciliation does about a container: `read` its record, `recover` from an operation that never settled,
  `reset` a runtime that contradicts its record, `reboot_start` a deployed container after its worker or its Docker
  restarted, `record_crash` of one that ended by itself (its cause, how), or
  `resume` the request of its intent (`reconciliation`), with the cause: for `resume`, the intent."""
  kind: str
  cause: str | None = None


def recovery_incident(target: TargetRead, instance_id: str) -> str | None:
  """What the container's record, as read, needs recovering from: `unreadable`, or the id of an operation of this
  Sage's instance that never settled; None when nothing."""
  if target.kind == "invalid":
    return "unreadable"
  operation = target.record.operation if target.kind == "present" and target.record is not None else None
  if operation is not None and target.record.authority.instance_id == instance_id and operation.phase != "settled":
    return operation.id
  return None


def docker_restarted(settled: str, now: str | None) -> bool:
  """Whether a worker's Docker started again, by itself or with the worker, between two of its starts (`name_docker_start`). One
  whose process isn't known on either side tells only of the worker's boot."""
  if now is None:
    return False
  (boot, _, pid), (boot_now, _, pid_now) = settled.partition(":"), now.partition(":")
  return boot != boot_now or bool(pid and pid_now and pid != pid_now)


def crash(settled: Settled, reading: RuntimeReading, docker_start: str | None, at: datetime | None) -> str | None:
  """How a container that should run ended by itself, given when its worker reported it (`at`): it has been exited for
  `CRASH_SETTLE_SECONDS` under the same Docker process it was left running on. None otherwise, also where that process
  isn't known, since Docker may have stopped it."""
  if (reading.state not in ("exited", "dead") or docker_start is None or ":" not in docker_start or settled.docker_start != docker_start
          or at is None or reading.finished_at is None or reading.finished_at <= 0):
    return None
  if at.replace(tzinfo=timezone.utc).timestamp() - reading.finished_at / 1e9 < config.CRASH_SETTLE_SECONDS:
    return None
  return f"it exited with code {reading.exit_code}{', out of memory' if reading.oom_killed else ''}"


def keeps_leftover(target: TargetRead, state_generation: str) -> bool:
  """Whether the data of this Sage's container without a row stays on its worker: when its record is from before the last
  platform restore, or can't be read, the restored database may just not know it. One without a record is what a removal
  that was cut off left, since a record is written before anything else."""
  return target.kind == "invalid" or (target.record is not None and target.record.authority.state_generation != state_generation)


def correction(target: TargetRead, runtime: Runtime, live: str | None, expected: Authority,
               reporting: bool, docker_start: str | None = None, at: datetime | None = None) -> Correction | None:
  """What to do about a container no operation is running on, from its record as last read, its runtime, whether its
  worker reports, and the current start of the worker's Docker (`name_docker_start`) with when it was reported. A record never
  read is read; one whose read failed is read again
  while the worker reports, and only then is anything else done. Only a current runtime counts, and another Sage's
  record or runtime is left alone: a reset stops a runtime that contradicts its record, and a reboot start starts a
  settled running deployment whose worker or Docker has restarted since, or records the start of one that runs
  already: with the old one, a later crash would count as that restart. One that ended by itself (`crash`) is recorded, so
  that no later restart starts it, and one recorded so that runs again, started by hand, is recorded as running."""
  if live is not None:
    return None
  if target.kind == "unobserved":
    return Correction("read")
  if not reporting:
    return None
  if target.kind == "unreachable":
    return Correction("read")
  if (incident := recovery_incident(target, expected.instance_id)) is not None:
    return Correction("recover", "unreadable" if incident == "unreadable" else "interrupted")
  record = target.record
  reading = runtime.reading if runtime.knowledge == "known" else None
  running = reading is not None and reading.state in RUNNING
  ours = reading is not None and reading.authority is not None and reading.authority.instance_id == expected.instance_id
  if record is None:
    return Correction("reset", "no_record") if running and ours else None
  if record.authority.instance_id != expected.instance_id:
    return None
  if record.authority != expected:
    return Correction("reset", "restored")
  settled = record.settled
  deployed = (settled is not None and settled.runtime_goal == "running" and settled.result == "succeeded"
              and record.applied is not None)
  rebooted = deployed and docker_restarted(settled.docker_start or "", docker_start)
  if not (running and ours):
    if (deployed and reading is not None and runs_deployment(reading, expected, record.applied.deployment_id)
            and (cause := crash(settled, reading, docker_start, at)) is not None):
      return Correction("record_crash", cause)
    if rebooted and reading is not None and not running and reading.authority in (None, expected):
      return Correction("reboot_start", "docker_restarted")
    return None
  if reading.authority != expected:
    return Correction("reset", "restored")
  if settled is None or settled.runtime_goal == "stopped":
    return Correction("reset", "unexpected_running")
  if record.applied is None or not runs_deployment(reading, expected, record.applied.deployment_id):
    return Correction("reset", "unexpected_deployment")
  if reading.state != "running":
    return None
  if settled.result == "failed":
    return Correction("reboot_start", "runs_again")
  return Correction("reboot_start", "docker_restarted") if rebooted else None


def reconciliation(found: Correction | None, intent: str | None, reporting: bool) -> Correction | None:
  """What reconciliation does about a container, given its `correction` and its intent: `resume` asks that intent's
  request again (its cause) when no correction is due, or when it is a Stop or a Delete, which takes the record over;
  nothing while its worker does not report. Otherwise the correction: a Deploy still wanted may have to wait, for its
  build say, so the container is started after a reboot meanwhile."""
  if intent is not None and (found is None or intent in TAKE_OVER):
    return Correction("resume", intent) if reporting else None
  return found


def decide_container(facts: ContainerFacts) -> ContainerView:
  """The headline and the configuration comparison. The headline is decided in precedence order: a record or a
  current runtime of another authority (this Sage's before a restore, or another Sage's), a live operation's progress,
  a Stop or Delete asked and not done yet (queued, or from the intent: cut off or failed, to be asked again), a
  record Sage recovers before any other operation on it (unreadable, or an operation that never settled), a volume
  restore that may be incomplete until it is acknowledged, a known failure, too little evidence, then the committed
  goal against the current runtime and its health. A container running its deployment and reported unhealthy is in
  error until it is reported otherwise. One running a deployment
  applied in Emergency mode, `sleep` in place of the application, is `emergency`: it has no health check."""
  record, runtime = facts.target.record, facts.runtime
  foreign = record is not None and record.authority != facts.expected
  others = [authority for authority in (record.authority if record is not None else None,
                                        runtime.reading.authority if runtime.knowledge == "known" else None)
            if authority not in (None, facts.expected)]
  if record is None or foreign:
    config = "not_deployed" if facts.target.kind == "absent" else "unknown"
  elif record.applied is None:
    config = "not_deployed"
  elif facts.desired_hash is None:
    config = "unknown"
  else:
    config = "current" if record.applied.config_hash == facts.desired_hash else "dirty"

  def view(headline, reason=None, detail=None):
    return ContainerView(headline, config, reason, detail)

  if others:
    # This Sage's own record or runtime from before a restore, or another Sage's.
    restored = all((authority.instance_id, authority.container_id) == (facts.expected.instance_id, facts.expected.container_id)
                   for authority in others)
    return view("error", "restored" if restored else "authority")
  if facts.live in PROGRESS:
    return view(PROGRESS[facts.live])
  asked = {PROGRESS[name] for name in (facts.intent, *facts.queued) if name in (*TAKE_OVER, "force_delete")}
  if asked:
    return view("deleting" if "deleting" in asked else "stopping")
  if facts.target.kind == "invalid":
    return view("recovering", "invalid_record")
  operation = record.operation if record else None
  if operation is not None and operation.phase != "settled" and facts.live is None:
    return view("recovering", "backup_interrupted" if operation.contract == "backup_preserve" else "interrupted")
  settled = record.settled if record else None
  if (incident := restore_incident(facts.target, facts.expected)) is not None:
    detail = settled.reason if settled is not None and settled.operation_id == incident else None
    return view("error", "restore_incomplete", detail)
  if settled is not None and settled.result == "failed":
    return view("error", "failed", settled.reason)
  if runtime.knowledge == "unreachable":
    return view("error", "unreachable")
  if (record is None and facts.target.kind != "absent") or runtime.knowledge != "known":
    return view("checking")
  reading = runtime.reading
  if settled is None or settled.runtime_goal == "stopped":
    return view("error", "unexpected_running", reading.state) if reading.state in RUNNING else view("inactive")
  if reading.state != "running":
    return view("error", "unexpected_exit", reading.state)
  if record.applied is None or not runs_deployment(reading, facts.expected, record.applied.deployment_id):
    return view("error", "unexpected_deployment", reading.deployment_id)
  if record.applied.emergency_mode:
    return view("emergency")
  if reading.health == "unhealthy":
    return view("error", "unhealthy")
  return view("active")


def health_change(seen: tuple[bool, str | None] | None, view: ContainerView,
                  runtime: Runtime) -> tuple[str | None, tuple[bool, str | None] | None]:
  """What the container's history records of its health, given what was seen of it last (whether its view was
  unhealthy, and the deployment it ran) and its view now; with what is seen now. `unhealthy` when its view turns
  unhealthy from another known view or on a new deployment, `healthy` when it turns active from unhealthy running the same deployment, None
  otherwise. A view that isn't known (checking, its worker unreachable) changes nothing, and the first known view is
  only seen, so a container already unhealthy when the manager starts records nothing."""
  if view.headline == "checking" or view.reason == "unreachable":
    return None, seen
  now = (view.reason == "unhealthy", runtime.reading.deployment_id if runtime.reading is not None else None)
  if seen is None:
    return None, now
  if now[0] and now != seen:
    return "unhealthy", now
  if seen[0] and view.headline == "active" and now[1] == seen[1]:
    return "healthy", now
  return None, now


def cpu_limit_refusal(cpu_limit: float | None, cores: int | None) -> str | None:
  """Why a Deploy may not begin for its CPU limit: more than the worker's CPUs (Docker would refuse it after the stop).
  None without a limit, or while the worker's CPUs aren't known, which leaves it to Docker."""
  return "cpu_limit" if cpu_limit is not None and cores is not None and cpu_limit > cores else None


def available(facts: ContainerFacts) -> bool | None:
  """Whether the container serves what is routed to it: running its deployment by its record and runtime, not reported
  unhealthy and not in Emergency mode, whatever operation runs on it or is asked of it, since an operation records
  that it began before it stops the container. None while that is not known: too little evidence, or its worker can't
  be reached."""
  view = decide_container(replace(facts, live=None, intent=None, queued=()))
  return None if view.headline == "checking" or view.reason == "unreachable" else view.headline == "active"


def deploy_details(image: str, requested: str | None, build: str | None = None, ref: str = "",
                   commit: str | None = None, *, emergency_mode: bool = False) -> dict[str, str | bool]:
  """What a Deploy names in its events and its notice: the image it pulled, by its digest, its version, and
  `emergency_mode` only when it runs `sleep` in place of the application. For a Git application, by its `build`'s
  task id, the `ref` that build asked for (empty for the default branch) and the `commit` it built, which the version
  shortens; else the tag the `requested` image names (`latest` when it names none, nothing when it is pinned by a
  digest) and the short digest."""
  mode = {"emergency_mode": True} if emergency_mode else {}
  if build is not None:
    return {"image": image, "build": build, **({"ref": ref} if ref else {}), "commit": commit,
            "version": f"{ref or 'default branch'} ({commit[:7]})", **mode}
  name, _, pinned = (requested or "").partition("@")
  tag = name.rsplit("/", 1)[-1].partition(":")[2] or (None if pinned else "latest")
  digest = image.partition("@")[2].removeprefix("sha256:")[:12]
  return {"image": image, "version": f"{tag} ({digest})" if tag else digest, **mode}
