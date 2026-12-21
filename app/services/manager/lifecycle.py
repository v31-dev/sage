"""What the operations on a container share, its own lifecycle and the backups and restores of its volumes: their
admission, refusals and names, and the steps that begin and fail an operation and act on the runtime."""
import logging
import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

import config
from services.containers import commands
from services.containers.decisions import (BLOCKING, INTENTS, PRECEDENCE, RUNNING, TAKE_OVER, RuntimeReading, container_refusal, inherited_failure,
                                           lifecycle_refusal, runs_deployment)
from services.containers.placement import (COMMAND_MARKER_PREFIX, LABEL_CONTAINER, LABEL_DEPLOYMENT, LABEL_GENERATION, LABEL_INSTANCE, UNIT_PREFIX,
                                           labels_authority, list_volume_commands, placement_scope, placement_unit, runtime_name,
                                           stop_volume_commands)
from services.containers.record import Authority, Baseline, Operation, Settled, TargetRecord
from services.containers.targets import Containers
from services.db.models import Application, Container, Instance, Project
from services.domains.callers import allowing
from services.history import record_container_event
from services.logs import Logs
from services.notification import Notifications
from services.tailscale import CommandError, Tailscale, still_running
from services.workers.rendering import BUILD_UNIT, WORKER_UNIT, list_registry_gc_command, stop_registry_gc_command, worker_network_unit
from utils.common import OPAQUE_ID, list_units_command, new_id, stop_unit_command, utcnow
from utils.errors import Conflict
from utils.executor import LOGS_EXECUTOR, run_in_executor_with_context
from utils.logging import TaskFailed, task_id
from utils.queue import Added, OnConflict, Outcome
from values.names import qualified_name

logger = logging.getLogger(__name__)

# Each request's slot, the start of its key, and its admission: a Deploy, and a manual backup or volume restore, of
# whichever kind its volumes are as its task starts, each in a slot of its own, where the latest waiting request wins
# and none is taken while one runs; a Stop and a Delete, which one asked meanwhile joins. A forced Delete's key adds
# "force".
REQUESTS = {"deploy": ("lifecycle", OnConflict.REVISE), "backup": ("maintenance", OnConflict.REVISE),
            "restore": ("maintenance", OnConflict.REVISE), "stop": ("stop", OnConflict.DEDUP),
            "delete": ("delete", OnConflict.DEDUP), "force_delete": ("delete", OnConflict.DEDUP)}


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
    "mixed_volumes": "some of these volumes have a backup command and others don't",
    "being_deployed": "it is being deployed",
    "being_stopped": "it is being stopped",
    "being_deleted": "it is being deleted",
    "busy": "it is busy with another action",
    "volume_deleted": "a volume it was requested with was deleted",
    "cpu_limit": "its CPU limit is more than its worker has",
    "emergency": "it is in Emergency mode",
    "leftovers": "what earlier work on it left running could not be stopped",
    "build_failed": "its image could not be built",
    "build_missing": "no image of its inputs was built for it",
    "pull_failed": "its image could not be pulled",
}


# What people call each request and operation on a container, in log lines and markers.
NAMES = {"deploy": "Deploy", "stop": "Stop", "delete": "Delete", "force_delete": "Delete", "backup": "Backup",
         "backup_stopped": "Backup", "backup_live": "Backup", "backup_automatic": "Automatic backup",
         "backup_preserve": "Automatic backup", "backup_live_automatic": "Automatic backup", "restore": "Restore",
         "restore_stopped": "Restore", "restore_live": "Restore", "reset": "Reset", "reboot_start": "Start after reboot"}


class Refused(Exception):
  """A pre-check of an operation that refuses it, with the refusal (one of REFUSALS) and what failed, if anything,
  which a notice tells unless what failed already told it (`notify`)."""

  def __init__(self, refusal: str, detail: str | None = None, notify: bool = True):
    super().__init__(refusal)
    self.refusal = refusal
    self.detail = detail
    self.notify = notify


@dataclass(frozen=True)
class Prepared:
  """What an operation's `prepare` gives `begin_lifecycle`: the baseline the operation records, and its details, which
  each of its events names."""
  baseline: Baseline | None = None
  details: dict[str, str | bool] | None = None


class Rejected(TaskFailed):
  """An operation refused at its start, failing its task with what REFUSALS says of `refusal`, and `detail`."""

  def __init__(self, refusal: str, detail: str | None = None):
    super().__init__(REFUSALS[refusal] + (f": {detail}" if detail else ""))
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
    """Why the container refuses the request `name`, other than a Delete, now, in words (`container_refusal`, from
    its state read once). None when it takes one, replacing a request of its own still waiting."""
    state = self.container_states([container])[container.id]
    refusal = container_refusal(name, container.intent, state.live, tuple(request.operation for request in state.queued),
                                state.view)
    return REFUSALS[refusal] if refusal is not None else None

  def lifecycle_request(self, container: Container, name: str, task, inputs: dict, params: dict | None = None,
                        scopes: tuple[str, ...] = (), labels: dict[str, str] | None = None, resume: bool = False,
                        intent: tuple[str, ...] = (), checked: bool = False, after: str | None = None,
                        intent_params: dict | None = None) -> dict:
    """The arguments of `add_task` for the request `name` on the container, in its slot (`REQUESTS`), its key the slot, the container and
    `intent` (what of the container it asks, so that only a request for the same replaces a waiting one), standing to
    the others as `PRECEDENCE` says in the queue's own admission: a Stop or a Delete removes the container's queued requests it outranks and
    cancels its running ones as the queue takes it, and a request is refused while one that outranks it is pending or running. Any request
    but a Delete is refused first when the container refuses it (`request_refusal`), unless the caller `checked` that. One of `INTENTS` is recorded as
    the container's intent as its task starts, with `intent_params` (what its resume needs), and cleared at its outcome;
    a Stop's or a Delete's (`TAKE_OVER`) only once it succeeds, so a failed one is asked again. A request `resume`d from
    its intent replaces nothing and cancels nothing: one queued or running with its key does it instead. `after`: the
    task it waits for, added with it (`TaskQueue.add_task`)."""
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
    body = task

    # Only an outcome clears the intent: a cancelled coroutine leaves it, for the restart to resume or for the request
    # that cancelled it to replace as it starts. Its end checks the containers' state, so whether it serves reaches
    # discovery at once rather than at the next report or minutely check.
    async def task(**arguments):
      container_id = arguments["container_id"]
      if intended is not None:
        commands.record_intent(container_id, intended, intent_params)
      try:
        await body(**arguments)
      except Exception:
        if intended is not None and intended not in TAKE_OVER:
          commands.settle_intent(container_id, intended)
        raise
      else:
        if intended is not None:
          commands.settle_intent(container_id, intended)
      finally:
        self.container_state.check()

    return dict(
        task=task, key=(slot, container.id, *intent, *(("force",) if forced else ())), name=name, scopes={scope, *scopes},
        executor="main", params={"container_id": container.id, **(params or {})}, inputs=inputs,
        labels={**self.container_labels(container), **(labels or {})}, on_conflict=on_conflict, after=after, **admission)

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
    that outranks it refuses it."""
    refusal = ("busy" if added.outcome == Outcome.BUSY else
               BLOCKING[INTENTS[added.blocked_by[0]]] if added.outcome == Outcome.BLOCKED else None)
    if refusal is not None:
      raise Conflict(f"This container can't take this request: {REFUSALS[refusal]}.")
    return added.task_id

  @staticmethod
  def admitted_task_ids(answers: list[Added]) -> list[str]:
    """The ids of the tasks queued for a request on all of an application's containers, from the queue's answers to
    their requests added together; a Conflict when one of them is busy or a request that outranks it refuses it, and
    then none was queued."""
    for added in answers:
      refusal = ("busy" if added.outcome == Outcome.BUSY else
                 BLOCKING[INTENTS[added.blocked_by[0]]] if added.outcome == Outcome.BLOCKED else None)
      if refusal is not None:
        raise Conflict(f"A container of this application can't take this request: {REFUSALS[refusal]}.")
    return [added.task_id for added in answers if added.outcome == Outcome.ACCEPTED]

  async def begin_lifecycle(self, container_id: str, contract: str, input_hash: str | None = None, force: bool = False,
                            prepare=None) -> tuple[Container, TargetRecord | None] | None:
    """The container and the record that begins the operation on it, once its record was read and nothing refuses it;
    None when the container is gone. `prepare`, awaited with the container and its record under this Sage's current
    authority (None without one), checks what the operation itself needs, raising `Refused`, and gives what it records
    (`Prepared`). A refusal is recorded and fails the task (`Rejected`), with the record untouched; one with a detail, what
    failed in `prepare`, sends a notice with it unless that was noticed already. A forced operation on a worker that can't be asked begins with no
    record. One that takes old work over (`TAKE_OVER`) records the operation it interrupts as interrupted, and begins
    with the failure it inherits from it (`inherited_failure`) as its reason; a refusal of it sends a notice too, since
    it is asked again until it succeeds."""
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
    prepared, detail = Prepared(), None
    notify = True
    if refusal is None and prepare is not None:
      try:
        prepared = await prepare(container, kept) or Prepared()
      except Refused as refused:
        refusal, detail, notify = refused.refusal, refused.detail, refused.notify
    if refusal is not None:
      record_container_event(container, contract, "rejected",
                             reason={"refusal": refusal, **({"detail": detail} if detail else {})})
      logger.error(f"{NAMES[contract]} refused: {REFUSALS[refusal]}" + (f": {detail}" if detail else "."))
      name, page = self.container_notice(container)
      if detail and notify:
        Notifications().notify(f"{NAMES[contract]} of {name} was refused, so it was left as it was: {REFUSALS[refusal]}: "
                               f"{detail}", "error", page, (contract, container.id))
      elif contract in TAKE_OVER:
        Notifications().notify(f"{NAMES[contract]} of {name} was refused: {REFUSALS[refusal]}.", "error", page,
                               (contract, container.id))
      raise Rejected(refusal, detail)
    interrupted = kept.operation if kept is not None and kept.operation is not None and kept.operation.phase != "settled" else None
    if contract in TAKE_OVER and interrupted is not None:
      record_container_event(container, interrupted.contract, "interrupted", interrupted,
                             dedupe_key=f"{interrupted.id}:interrupted")
      logger.info(f"Takes over the interrupted {NAMES[interrupted.contract].lower()} ({interrupted.id}).")
    operation = Operation(new_id(), contract, "executing", utcnow(), input_hash=input_hash,
                          baseline=prepared.baseline, reason=inherited_failure(contract, interrupted),
                          task_ref=task_id.get() or None, details=prepared.details)
    record_container_event(container, contract, "admitted", operation, dedupe_key=f"{operation.id}:admitted")
    logger.info(f"Begins operation {operation.id}.")
    return container, TargetRecord(authority, kept.applied if kept else None, kept.settled if kept else None, operation)

  async def fail_lifecycle(self, container: Container, record: TargetRecord, error: Exception, *, write_record: bool = True):
    """After a failure of a begun operation: stops the container, settles the record stopped with the failure, or
    leaves it recovering when the stop is not verified, or with no stop when the failed command may still run, then
    fails the task. With `write_record=False`, leave the runtime and record alone because cleanup was
    unconfirmed or the placement directory may still be disappearing."""
    operation, reason = record.operation, str(error) or type(error).__name__
    name, page = self.container_notice(container)
    Notifications().notify(f"{NAMES[operation.contract]} of {name} failed: {reason}", "error", page,
                           (operation.contract, container.id))
    if write_record:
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
    record_container_event(container, operation.contract, "failed", operation, reason={"error": reason},
                           dedupe_key=f"{operation.id}:failed")
    await mark(container, f"{NAMES[operation.contract]} failed: {reason}")
    if write_record:
      self.request_domain_applies(allowing(container.application_id))
    raise TaskFailed(reason)

  async def leftover_stop_command(self, hostname: str, prefix: str) -> str | None:
    """Freeze the targets while the queue scope is held. A delayed stop must never select a later task's units."""
    pattern = f"{prefix}-*.service"
    _, lines = await Tailscale().exec_command(hostname, list_units_command(pattern), timeout=30, listing=True)
    suffix = (f"{OPAQUE_ID}-{OPAQUE_ID}" if prefix == UNIT_PREFIX else
              rf"(?:{OPAQUE_ID}|network-{OPAQUE_ID}-{OPAQUE_ID})" if prefix == WORKER_UNIT else OPAQUE_ID)
    names = []
    for line in lines:
      fields = line.split()
      if not fields or not re.fullmatch(rf"{re.escape(prefix)}-{suffix}\.service", fields[0]):
        raise CommandError(f"Unexpected unit listing on {hostname}: {line}")
      names.append(fields[0])
    return stop_unit_command(*names, verify=pattern) if names else None

  async def stop_units(self, hostname: str, prefix: str):
    if command := await self.leftover_stop_command(hostname, prefix):
      await Tailscale().exec_command(hostname, command, timeout=30)

  async def stop_volume_leftovers(self, hostname: str, container_id: str):
    """Freeze the marked processes while the placement scope is held, kill only those exact markers and verify none
    remain."""
    _, lines = await Tailscale().exec_command(hostname, list_volume_commands(container_id), timeout=30, listing=True)
    if not lines:
      return
    markers = []
    for line in lines:
      marker = line.strip()
      if not re.fullmatch(rf"{COMMAND_MARKER_PREFIX}(?:{OPAQUE_ID}|1)", marker):
        raise CommandError(f"Unexpected volume command listing on {hostname}: {line}")
      markers.append(marker)
    await Tailscale().exec_command(hostname, stop_volume_commands(container_id, *sorted(set(markers))), timeout=30)

  async def stop_registry_gc_leftovers(self, hostname: str):
    """Freeze any leftover registry GC container ids while the stack scope is held, remove only those exact ids and
    verify none remain."""
    _, lines = await Tailscale().exec_command(hostname, list_registry_gc_command(), timeout=30, listing=True)
    if not lines:
      return
    container_ids = []
    for line in lines:
      container_id = line.strip()
      if not re.fullmatch(r"[0-9a-f]{12,64}", container_id):
        raise CommandError(f"Unexpected registry GC container listing on {hostname}: {line}")
      container_ids.append(container_id)
    await Tailscale().exec_command(hostname, stop_registry_gc_command(*sorted(set(container_ids))), timeout=30)

  async def stop_stack_leftovers(self, hostname: str):
    await self.stop_units(hostname, WORKER_UNIT)
    await self.stop_registry_gc_leftovers(hostname)

  async def stop_leftovers(self, hostname: str, container_id: str | None = None):
    """Stops what the placement's earlier runtime commands, Traefik network attachments and volume commands left running
    on the worker, or without a container what the stack's earlier starts, network attachments, registry collection and
    a removal's cleanup left; a `running` CommandError when that is not confirmed."""
    try:
      if container_id is None:
        await self.stop_stack_leftovers(hostname)
      else:
        await self.stop_units(hostname, placement_unit(container_id))
        await self.stop_units(hostname, worker_network_unit(container_id))
        await self.stop_volume_leftovers(hostname, container_id)
    except Exception as error:
      raise CommandError(f"What earlier work on it left running could not be stopped: {error}", running=True) from error

  async def stop_build_leftovers(self, hostname: str):
    """Stops what earlier builds on the worker left running; a `running` CommandError when that is not confirmed."""
    try:
      await self.stop_units(hostname, BUILD_UNIT)
    except Exception as error:
      raise CommandError(f"What earlier builds left running could not be stopped: {error}", running=True) from error

  async def stop_worker_leftovers(self, hostname: str):
    """Stops what earlier stack, placement and build commands left running on the worker; a `running` CommandError
    when that is not confirmed."""
    try:
      await self.stop_stack_leftovers(hostname)
      for prefix in (UNIT_PREFIX, BUILD_UNIT):
        await self.stop_units(hostname, prefix)
    except Exception as error:
      raise CommandError(f"What earlier work on it left running could not be stopped: {error}", running=True) from error

  async def stop_runtime(self, hostname: str, container_id: str, options: str = "") -> datetime:
    """Stops the container's runtime on the worker (`options` for `docker compose down`); when the worker verified it
    stopped, on the worker's clock. Raises when it was not stopped."""
    await Tailscale().exec_command(hostname, f"docker compose -p {runtime_name(container_id)} down {options}".strip(),
                                   timeout=config.CONTAINER_DOWN_TIMEOUT_SECONDS, unit=placement_unit(container_id))
    reading, verified_at, _ = await self.inspect_runtime(hostname, container_id)
    if reading.state in RUNNING:
      raise Exception(f"The container is still {reading.state} after it was stopped.")
    logger.info("Stopped; verified on the worker.")
    return verified_at

  async def quiesce_runtime(self, hostname: str, container_id: str):
    """Stops the container's runtime on the worker and keeps it, to be started again as it is. Raises when it was not
    stopped."""
    await Tailscale().exec_command(hostname, f"docker compose -p {runtime_name(container_id)} stop",
                                   timeout=config.CONTAINER_DOWN_TIMEOUT_SECONDS, unit=placement_unit(container_id))
    reading, _, _ = await self.inspect_runtime(hostname, container_id)
    if reading.state in RUNNING:
      raise Exception(f"The container is still {reading.state} after it was stopped.")
    logger.info("Paused for the backup.")

  async def resume_runtime(self, hostname: str, container_id: str, baseline: Baseline, expected: Authority) -> tuple[datetime, str]:
    """Brings the container back to the runtime `baseline` holds: started again as it was, the same Docker containers
    running the same deployment, or still stopped. When the worker verified it, on the worker's clock, and the worker's
    boot id; raises when it is not that runtime."""
    if baseline.runtime == "running":
      await Tailscale().exec_command(hostname, f"docker compose -p {runtime_name(container_id)} start",
                                     timeout=config.CONTAINER_DOWN_TIMEOUT_SECONDS, unit=placement_unit(container_id))
    reading, verified_at, boot_id = await self.inspect_runtime(hostname, container_id)
    if baseline.runtime == "stopped":
      if reading.state in RUNNING:
        raise Exception(f"The container is {reading.state}, though it was stopped before the backup.")
      logger.info("Left stopped, as it was.")
      return verified_at, boot_id
    if reading.state != "running" or not runs_deployment(reading, expected, baseline.deployment_id):
      raise Exception(f"The container is {reading.state} with deployment {reading.deployment_id} after it was started again, "
                      f"not running {baseline.deployment_id}.")
    if await self.runtime_ids(hostname, container_id) != baseline.docker_ids:
      raise Exception("Other Docker containers run than those stopped for the backup.")
    logger.info("Started again as before the backup.")
    return verified_at, boot_id

  async def runtime_ids(self, hostname: str, container_id: str) -> tuple[str, ...]:
    """Docker's ids of the containers of the runtime that run, sorted."""
    _, lines = await Tailscale().exec_command(hostname, f"docker compose -p {runtime_name(container_id)} ps -q", timeout=30, listing=True)
    return tuple(sorted(line.strip() for line in lines if line.strip()))

  async def inspect_runtime(self, hostname: str, container_id: str) -> tuple[RuntimeReading, datetime, str]:
    """The runtime as Docker has it now (absent without one: its state, deployment and the authority its labels name),
    the worker's time just before it looked (rounded up to the second so a report gathered before the look never counts
    as after it), and the worker's boot id."""
    labels = (LABEL_DEPLOYMENT, LABEL_INSTANCE, LABEL_GENERATION, LABEL_CONTAINER)
    name = runtime_name(container_id)
    fields = "|".join(["{{.Names}}", "{{.State}}", *(f'{{{{.Label "{label}"}}}}' for label in labels)])
    _, lines = await Tailscale().exec_command(
        hostname, f"date -u +%s && cat /proc/sys/kernel/random/boot_id && docker ps -a --filter name={name} --format '{fields}'",
        timeout=30, listing=True)
    if len(lines) < 2 or not lines[0].strip().isdigit() or not lines[1].strip():
      raise Exception(f"Unexpected answer from the worker: {lines}")
    verified_at, boot_id = datetime(1970, 1, 1) + timedelta(seconds=int(lines[0]) + 1), lines[1].strip()
    # Docker's name filter also matches substrings. Only a successful listing can establish absence.
    reading = RuntimeReading("absent")
    for line in lines[2:]:
      parts = line.strip().split("|")
      if len(parts) != len(labels) + 2 or not parts[0] or not parts[1]:
        raise Exception(f"Unexpected answer from the worker: {lines}")
      if name in parts[0].split(","):
        values = dict(zip(labels, (value or None for value in parts[2:])))
        reading = RuntimeReading(parts[1], values[LABEL_DEPLOYMENT], authority=labels_authority(values))
    return reading, verified_at, boot_id
