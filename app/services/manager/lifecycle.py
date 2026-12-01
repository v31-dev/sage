"""What the operations on a container share, its own lifecycle and the backups and restores of its volumes: their
admission, refusals and names, and the steps that begin and fail an operation and act on the runtime."""
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

import config
from services.containers import commands
from services.containers.decisions import RUNNING, TAKE_OVER, RuntimeReading, inherited_failure, lifecycle_refusal
from services.containers.placement import (LABEL_CONTAINER, LABEL_DEPLOYMENT, LABEL_GENERATION, LABEL_INSTANCE, labels_authority, placement_scope,
                                           placement_unit, runtime_name, stop_leftovers_command, stop_units_command)
from services.containers.record import Authority, Baseline, Operation, Settled, TargetRecord
from services.containers.targets import Containers
from services.db.models import Application, Container, Instance, Project
from services.domains.callers import allowing
from services.history import record_container_event
from services.logs import Logs
from services.notification import Notifications
from services.tailscale import CommandError, Tailscale, still_running
from services.workers.rendering import WORKER_UNIT
from utils.common import new_id, utcnow
from utils.errors import Conflict
from utils.executor import LOGS_EXECUTOR, run_in_executor_with_context
from utils.logging import TaskFailed, task_id
from utils.queue import Added, OnConflict, Outcome
from values.names import qualified_name

logger = logging.getLogger(__name__)

# Each request's slot, the start of its key, and its admission: a Deploy, and a manual backup (of a stopped container,
# or of a running one by its volumes' commands) or volume restore (into a stopped container, or in place), each in a
# slot of its own, where the latest waiting request wins and none is taken while one runs; a Stop and a Delete, which
# one asked meanwhile joins. A forced Delete's key adds "force".
REQUESTS = {"deploy": ("lifecycle", OnConflict.REVISE), "backup_stopped": ("maintenance", OnConflict.REVISE),
            "backup_live": ("maintenance", OnConflict.REVISE), "restore_stopped": ("maintenance", OnConflict.REVISE),
            "restore_live": ("maintenance", OnConflict.REVISE), "stop": ("stop", OnConflict.DEDUP),
            "delete": ("delete", OnConflict.DEDUP), "force_delete": ("delete", OnConflict.DEDUP)}
# The intent each request leaves on the container from its task's start until it reaches its outcome, so a restart
# resumes it; a resumed Delete is never forced.
INTENTS = {"deploy": "deploy", "stop": "stop", "delete": "delete", "force_delete": "delete"}
# The intents of the requests that outrank the container's others, and what the container is while one is pending.
BLOCKING = {"stop": "being stopped", "delete": "being deleted"}


@dataclass(frozen=True)
class Precedence:
  """How a request on a container stands to the container's other tasks, by task name: the pending or running ones
  that refuse it, and those it supersedes, removed while pending and cancelled while running."""
  refused_by: tuple[str, ...] = ()
  cancels: tuple[str, ...] = ()


# Every task that works on the container, which a Stop takes over.
_STOPPED = ("deploy", "backup_stopped", "backup_live", "restore_stopped", "restore_live", "backup_preserve",
            "backup_live_automatic", "recover", "reset", "read_record")
_OUTRANKED = Precedence(refused_by=("stop", "delete", "force_delete"))
# By task name: a Stop or a Delete outranks every other request on the container, a Delete outranks a Stop, and a
# forced Delete a Delete. A task named nowhere here is never refused or superseded by them.
PRECEDENCE = {
    "deploy": _OUTRANKED,
    "backup_stopped": _OUTRANKED,
    "backup_live": _OUTRANKED,
    "restore_stopped": _OUTRANKED,
    "restore_live": _OUTRANKED,
    "backup_preserve": _OUTRANKED,
    "backup_live_automatic": _OUTRANKED,
    "stop": Precedence(refused_by=("delete", "force_delete"), cancels=_STOPPED),
    "delete": Precedence(refused_by=("force_delete",), cancels=(*_STOPPED, "stop")),
    "force_delete": Precedence(cancels=(*_STOPPED, "stop", "delete")),
}


def precedence(name: str, container: Container) -> dict:
  """The admission arguments of the request `name` on the container, from `PRECEDENCE`: each task it names, with the
  start of that task's key on the container, its slot (`REQUESTS`) or else its name, then the container's id."""
  rule = PRECEDENCE[name]

  def tasks(names):
    return tuple((other, (REQUESTS[other][0] if other in REQUESTS else other, container.id)) for other in names)

  return {"refused_by": tasks(rule.refused_by), "cancels": tasks(rule.cancels)}


REFUSALS = {
    "unreachable": "its worker can't be reached",
    "invalid_record": "its state on its worker can't be read",
    "authority": "another Sage manages it",
    "interrupted": "its last action was cut off and it is being stopped",
    "store_changed": "the backup storage has changed",
    "not_deployed": "it was never deployed",
    "running": "it is running",
    "not_stopped": "it is not stopped",
    "not_running": "it is not running",
    "not_settled": "it is neither running nor stopped",
    "failed": "its last action failed",
    "unexpected_runtime": "it is not as its last action left it",
    "no_volumes": "none of these volumes exists any more",
    "no_backup": "the backup no longer exists",
}


# What people call each operation on a container, in log lines and markers.
NAMES = {"deploy": "Deploy", "stop": "Stop", "delete": "Delete", "force_delete": "Delete", "backup_stopped": "Backup",
         "backup_live": "Backup", "backup_preserve": "Automatic backup", "backup_live_automatic": "Automatic backup",
         "restore_stopped": "Restore", "restore_live": "Restore", "reset": "Reset"}


class Refused(Exception):
  """A pre-check of an operation that refuses it, with the refusal (one of REFUSALS)."""

  def __init__(self, refusal: str):
    super().__init__(refusal)
    self.refusal = refusal


class Rejected(TaskFailed):
  """An operation refused at its start, failing its task with what REFUSALS says of `refusal`."""

  def __init__(self, refusal: str):
    super().__init__(REFUSALS[refusal])
    self.refusal = refusal


async def mark(container: Container, text: str):
  """Writes into the container's application logs what Sage did to it, with the running task's id. A marker that
  cannot be written is a warning, never the action's failure."""
  task = task_id.get()
  name = qualified_name(container.application.project_id, container.application.name)
  try:
    await run_in_executor_with_context(
        Logs().write_marker, name, container.worker_id, f"{text} (task {task})" if task else text, executor=LOGS_EXECUTOR)
  except Exception:
    logger.warning(f"Could not mark '{text}' in the logs of {name}.", exc_info=True)


class LifecycleMixin:
  def lifecycle_container(self, container_id: str) -> Container:
    """The container, with its application and project, for a request on it."""
    container = (Container.select(Container, Application, Project).join(Application).join(Project)
                 .where(Container.id == container_id).first())
    if container is None:
      raise LookupError("Container not found.")
    return container

  def application_containers(self, application_id: int, name: str) -> list[Container]:
    """The application's containers, for the request `name` on all of them: refused when it has none, or while any of
    them refuses its own request (`request_refusal`)."""
    containers = list(Container.select(Container, Application, Project).join(Application).join(Project)
                      .where(Container.application == application_id).order_by(Container.worker))
    if not containers:
      raise ValueError("This application has no containers.")
    for container in containers:
      refusal = self.request_refusal(container, name)
      if refusal is not None:
        raise Conflict(f"A container of this application can't take this request: {refusal}.")
    return containers

  def request_refusal(self, container: Container, name: str) -> str | None:
    """Why the container refuses the request `name`, other than a Delete, now, in words: a request that outranks it
    is queued or running (`PRECEDENCE`), or is its intent, a Stop or Delete not done yet; and for all but a Stop, which takes old work over, one of its own operations
    runs (behind an automatic backup a request waits its turn) or Sage recovers it. None when it takes one, replacing
    a request of its own still waiting."""
    for blocker in PRECEDENCE[name].refused_by:
      if container.intent == INTENTS[blocker] or self.has_task((REQUESTS[blocker][0], container.id)):
        return f"it is {BLOCKING[INTENTS[blocker]]}"
    if name == "stop":
      return None
    if any(self.has_task((slot, container.id), running_only=True) for slot in ("lifecycle", "maintenance")):
      return "it is busy with another action"
    view = self.container_states([container])[container.id].view
    return REFUSALS[view.reason] if view.headline == "recovering" else None

  def lifecycle_request(self, container: Container, name: str, task, inputs: dict, params: dict | None = None,
                        scopes: tuple[str, ...] = (), labels: dict[str, str] | None = None, resume: bool = False,
                        intent: tuple[str, ...] = (), checked: bool = False) -> dict:
    """The arguments of `add_task` for the request `name` on the container, in its slot (`REQUESTS`), its key the slot, the container and
    `intent` (what of the container it asks, so that only a request for the same replaces a waiting one), standing to
    the others as `PRECEDENCE` says in the queue's own admission: a Stop or a Delete removes the container's queued requests it outranks and
    cancels its running ones as the queue takes it, and a request is refused while one that outranks it is pending or running. Any request
    but a Delete is refused first when the container refuses it (`request_refusal`), unless the caller `checked` that. One of `INTENTS` is recorded as
    the container's intent as its task starts, and cleared at its outcome; a Stop's or a Delete's (`TAKE_OVER`) only
    once it succeeds, so a failed one is asked again. A request `resume`d from its intent
    replaces nothing and cancels nothing: one queued or running with its key does it instead."""
    slot, on_conflict = REQUESTS[name]
    forced, intended = name == "force_delete", INTENTS.get(name)
    if resume:
      on_conflict = OnConflict.DEDUP
    scope = placement_scope(container.worker_id, container.id)
    if intended != "delete" and not resume and not checked and (refusal := self.request_refusal(container, name)) is not None:
      raise Conflict(f"{NAMES[name]} refused: {refusal}.")
    admission = precedence(name, container)
    if resume:
      admission.update(cancels=())
    if intended is not None:
      body = task

      # Only an outcome clears it: a cancelled coroutine leaves it, for the restart to resume or for the request that
      # cancelled it to replace as it starts.
      async def task(**arguments):
        commands.record_intent(container.id, intended)
        try:
          await body(**arguments)
        except Exception:
          if intended not in TAKE_OVER:
            commands.settle_intent(container.id, intended)
          raise
        commands.settle_intent(container.id, intended)

    return dict(
        task=task, key=(slot, container.id, *intent, *(("force",) if forced else ())), name=name, scopes={scope, *scopes},
        executor="main", params={"container_id": container.id, **(params or {})}, inputs=inputs,
        labels={**self.container_labels(container), **(labels or {})}, on_conflict=on_conflict, **admission)

  @staticmethod
  def container_labels(container: Container) -> dict[str, str]:
    """What people call a container task's subjects."""
    application = container.application
    return {"Application": f"{application.project.label} / {application.label}", "Worker": container.worker_id}

  @classmethod
  def container_notice(cls, container: Container) -> tuple[str, str]:
    """What a notice calls the container, "<project> / <application> on <worker>", and the path of its application's
    page."""
    labels, application = cls.container_labels(container), container.application
    return f"{labels['Application']} on {labels['Worker']}", f"/projects/{application.project_id}/{application.name}"

  @staticmethod
  def admitted_task_id(added: Added) -> str | None:
    """The id of the task that does the request, as `Added` has it; a Conflict when the container is busy or a request
    that outranks it (`BLOCKING`) refuses it."""
    if added.outcome == Outcome.BUSY:
      raise Conflict("This container is busy with another action.")
    if added.outcome == Outcome.BLOCKED:
      raise Conflict(f"This container is {BLOCKING[INTENTS[added.blocked_by[0]]]}.")
    return added.task_id

  @staticmethod
  def admitted_task_ids(answers: list[Added]) -> list[str]:
    """The ids of the tasks queued for a request on all of an application's containers, from the queue's answers to
    their requests added together; a Conflict when one of them is busy or a request that outranks it refuses it, and
    then none was queued."""
    for added in answers:
      refusal = ("it is busy with another action" if added.outcome == Outcome.BUSY else
                 f"it is {BLOCKING[INTENTS[added.blocked_by[0]]]}" if added.outcome == Outcome.BLOCKED else None)
      if refusal is not None:
        raise Conflict(f"A container of this application can't take this request: {refusal}.")
    return [added.task_id for added in answers if added.outcome == Outcome.ACCEPTED]

  async def begin_lifecycle(self, container_id: str, contract: str, input_hash: str | None = None, force: bool = False,
                            prepare=None) -> tuple[Container, TargetRecord | None] | None:
    """The container and the record that begins the operation on it, once its record was read and nothing refuses it;
    None when the container is gone. `prepare`, awaited with the container and its record under this Sage's current
    authority (None without one), checks what the operation itself needs, raising `Refused`, and gives the baseline
    it records. A refusal is recorded and fails the task (`Rejected`), with the record untouched. A forced operation on a worker
    that can't be asked begins with no record. One that takes old work over (`TAKE_OVER`) records the operation it
    interrupts as interrupted, and begins with the failure it inherits from it (`inherited_failure`) as its reason; a
    refusal of it sends a notice too, since it is asked again until it succeeds."""
    container = Container.get_or_none(Container.id == container_id)
    if container is None:
      logger.info(f"Container {container_id} was deleted before its {contract}; nothing to do.")
      return None
    instance = Instance.get()
    authority = Authority(instance.id, instance.state_generation, container.id)
    target = await Containers().read(container)
    refusal = lifecycle_refusal(target, authority, contract)
    if refusal == "unreachable" and force:
      record_container_event(container, contract, "admitted", reason={"worker": "unreachable"})
      return container, None
    kept = target.record if target.record is not None and target.record.authority == authority else None
    baseline = None
    if refusal is None and prepare is not None:
      try:
        baseline = await prepare(container, kept)
      except Refused as refused:
        refusal = refused.refusal
    if refusal is not None:
      record_container_event(container, contract, "rejected", reason={"refusal": refusal})
      logger.error(f"{NAMES[contract]} refused: {REFUSALS[refusal]}.")
      if contract in TAKE_OVER:
        name, page = self.container_notice(container)
        Notifications().notify(f"{NAMES[contract]} of {name} was refused: {REFUSALS[refusal]}.", "error", page,
                               (contract, container.id))
      raise Rejected(refusal)
    interrupted = kept.operation if kept is not None and kept.operation is not None and kept.operation.phase != "settled" else None
    if contract in TAKE_OVER and interrupted is not None:
      record_container_event(container, interrupted.contract, "interrupted", interrupted.id,
                             dedupe_key=f"{interrupted.id}:interrupted")
      logger.info(f"Takes over the interrupted {NAMES[interrupted.contract].lower()} ({interrupted.id}).")
    operation = Operation(new_id(), contract, "executing", utcnow(), input_hash=input_hash, baseline=baseline,
                          reason=inherited_failure(contract, interrupted), task_ref=task_id.get() or None)
    record_container_event(container, contract, "admitted", operation.id, dedupe_key=f"{operation.id}:admitted")
    logger.info(f"Begins operation {operation.id}.")
    return container, TargetRecord(authority, kept.applied if kept else None, kept.settled if kept else None, operation)

  async def fail_lifecycle(self, container: Container, record: TargetRecord, error: Exception):
    """After a failure of a begun operation: stops the container, settles the record stopped with the failure, or
    leaves it recovering when the stop is not verified, or with no stop when the failed command may still run, then
    fails the task."""
    operation, reason = record.operation, str(error) or type(error).__name__
    name, page = self.container_notice(container)
    Notifications().notify(f"{NAMES[operation.contract]} of {name} failed: {reason}", "error", page,
                           (operation.contract, container.id))
    failed = replace(record, operation=replace(operation, phase="recovering", outcome="failed", reason=reason))
    if not still_running(error):
      try:
        verified_at = await self.stop_runtime(container.worker_id, container.id)
        now = utcnow()
        failed = replace(record, settled=Settled(operation.id, "stopped", "failed", now, reason), operation=replace(
            operation, phase="settled", outcome="failed", reason=reason, finished_at=now, verified_on_worker_at=verified_at))
      except Exception as stop_error:
        logger.error(f"The container could not be stopped after the failure: {stop_error}")
    try:
      await Containers().write(container, failed)
    except Exception as write_error:
      logger.error(f"The failure could not be recorded on the worker: {write_error}")
    record_container_event(container, operation.contract, "failed", operation.id, reason={"error": reason},
                           dedupe_key=f"{operation.id}:failed")
    await mark(container, f"{NAMES[operation.contract]} failed: {reason}")
    self.request_domain_applies([*(domain.id for domain in container.domains), *allowing(container.application_id)])
    raise TaskFailed(reason)

  async def stop_leftovers(self, hostname: str, container_id: str | None = None):
    """Stops what the placement's earlier runtime commands and volume commands left running on the worker, or without
    a container what the stack's earlier starts and a removal's cleanup left; a `running` CommandError when that is
    not confirmed."""
    try:
      await Tailscale().exec_command(
          hostname, stop_units_command(WORKER_UNIT) if container_id is None else stop_leftovers_command(container_id),
          timeout=30)
    except Exception as error:
      raise CommandError(f"What earlier work on it left running could not be stopped: {error}", running=True) from error

  async def stop_runtime(self, hostname: str, container_id: str, options: str = "") -> datetime:
    """Stops the container's runtime on the worker (`options` for `docker compose down`); when the worker verified it
    stopped, on the worker's clock. Raises when it was not stopped."""
    await Tailscale().exec_command(hostname, f"docker compose -p {runtime_name(container_id)} down {options}".strip(),
                                   timeout=config.CONTAINER_DOWN_TIMEOUT_SECONDS, unit=placement_unit(container_id))
    reading, verified_at = await self.inspect_runtime(hostname, container_id)
    if reading.state in RUNNING:
      raise Exception(f"The container is still {reading.state} after it was stopped.")
    logger.info("Stopped; verified on the worker.")
    return verified_at

  async def quiesce_runtime(self, hostname: str, container_id: str):
    """Stops the container's runtime on the worker and keeps it, to be started again as it is. Raises when it was not
    stopped."""
    await Tailscale().exec_command(hostname, f"docker compose -p {runtime_name(container_id)} stop",
                                   timeout=config.CONTAINER_DOWN_TIMEOUT_SECONDS, unit=placement_unit(container_id))
    reading, _ = await self.inspect_runtime(hostname, container_id)
    if reading.state in RUNNING:
      raise Exception(f"The container is still {reading.state} after it was stopped.")
    logger.info("Paused for the backup.")

  async def resume_runtime(self, hostname: str, container_id: str, baseline: Baseline) -> datetime:
    """Brings the container back to the runtime `baseline` holds: started again as it was, the same Docker containers
    running the same deployment, or still stopped. When the worker verified it, on the worker's clock; raises when it
    is not that runtime."""
    if baseline.runtime == "running":
      await Tailscale().exec_command(hostname, f"docker compose -p {runtime_name(container_id)} start",
                                     timeout=config.CONTAINER_DOWN_TIMEOUT_SECONDS, unit=placement_unit(container_id))
    reading, verified_at = await self.inspect_runtime(hostname, container_id)
    if baseline.runtime == "stopped":
      if reading.state in RUNNING:
        raise Exception(f"The container is {reading.state}, though it was stopped before the backup.")
      logger.info("Left stopped, as it was.")
      return verified_at
    if reading.state != "running" or reading.deployment_id != baseline.deployment_id:
      raise Exception(f"The container is {reading.state} with deployment {reading.deployment_id} after it was started again, "
                      f"not running {baseline.deployment_id}.")
    if await self.runtime_ids(hostname, container_id) != baseline.docker_ids:
      raise Exception("Other Docker containers run than those stopped for the backup.")
    logger.info("Started again as before the backup.")
    return verified_at

  async def runtime_ids(self, hostname: str, container_id: str) -> tuple[str, ...]:
    """Docker's ids of the containers of the runtime that run, sorted."""
    _, lines = await Tailscale().exec_command(hostname, f"docker compose -p {runtime_name(container_id)} ps -q", timeout=30, listing=True)
    return tuple(sorted(line.strip() for line in lines if line.strip()))

  async def inspect_runtime(self, hostname: str, container_id: str) -> tuple[RuntimeReading, datetime]:
    """The runtime as Docker has it now (absent without one: its state, deployment and the authority its labels name),
    and the worker's time just before it looked, rounded up to the second so a report gathered before the look never
    counts as after it."""
    labels = (LABEL_DEPLOYMENT, LABEL_INSTANCE, LABEL_GENERATION, LABEL_CONTAINER)
    fields = "|".join(["{{.State.Status}}", *(f'{{{{index .Config.Labels "{label}"}}}}' for label in labels)])
    _, answer = await Tailscale().exec_command(
        hostname, f"date -u +%s; docker inspect --format '{fields}' {runtime_name(container_id)} 2>/dev/null || echo absent",
        timeout=30, listing=True)
    # Docker prints an empty line for a missing object before it fails.
    lines = [line for line in answer if line.strip()]
    parts = lines[1].strip().split("|") if len(lines) == 2 else []
    if len(lines) != 2 or not lines[0].strip().isdigit() or len(parts) not in (1, len(labels) + 1) or not parts[0]:
      raise Exception(f"Unexpected answer from the worker: {lines}")
    verified_at = datetime(1970, 1, 1) + timedelta(seconds=int(lines[0]) + 1)
    if parts == ["absent"]:
      return RuntimeReading("absent"), verified_at
    values = dict(zip(labels, (None if value in ("", "<no value>") else value for value in parts[1:])))
    return RuntimeReading(parts[0], values[LABEL_DEPLOYMENT], authority=labels_authority(values)), verified_at
