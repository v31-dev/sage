"""Container lifecycle requests and the operations they queue: Deploy, Stop and Delete of one container, Deploy all
and Stop all of an application's containers; the recovery of an operation that never settled; and each container's
state, with what tells its pages that it changed."""
import logging
import re
from collections import Counter
from dataclasses import replace

import config
from services.applications.commands import detach_container
from services.applications.deploy_input import DeployConfig, capture_deploy_config
from services.applications.lookup import find_application
from services.applications.payload import application_payload, application_summary, project_payload
from services.applications.updates import container_changed
from services.backups.commands import cancel_unfinished_backups
from services.builds.commands import CANCELLED, INTERRUPTED
from services.builds.decisions import build_hash, build_outcome, build_tag
from services.builds.payload import active_builds, deployed_build
from services.containers.commands import settle_intent
from services.containers.decisions import (PROGRESS, Runtime, correction, cpu_limit_refusal, deploy_completed, deploy_details, health_change,
                                           outranked, reconciliation, recovery_incident, restore_incident, runs_deployment)
from services.containers.placement import (LABEL_APPLICATION, labels_authority, parse_placements, placement_dir, placement_scope, placement_unit,
                                           placements_command, records_command, runtime_name, runtime_owner, volume_dir)
from services.containers.record import Applied, Authority, Operation, Settled, TargetRead, TargetRecord, parse_record_listing
from services.containers.rendering import deployment_hash, docker_config, pinned_image, pull_command, render_placement
from services.containers.state import ContainerState, QueuedRequest, container_payload, container_state
from services.containers.targets import Containers
from services.db.models import Application, Build, Container, Domain, File, Instance, Project, Task, Volume, Worker
from services.history import record_container_event
from services.metrics import Metrics
from services.notification import Notifications
from services.tailscale import Tailscale
from services.updates import Fact
from services.worker_reports import WorkerReports
from services.workers.rendering import LOCAL_REGISTRY, registry_host
from services.workers.state import is_workable
from utils.cancel import finish_on_stop
from utils.common import OPAQUE_ID, get_env, new_id, utcnow
from utils.errors import Conflict
from utils.logging import TaskFailed, task_id

from .lifecycle import NAMES, REFUSALS, REQUESTS, Refused, mark, precedence

logger = logging.getLogger(__name__)

# Why a reset stopped a container, as its log marker says it.
RESETS = {
    "restored": "Sage's settings were restored from a backup",
    "unexpected_running": "it ran after it was stopped",
    "unexpected_deployment": "it ran a deployment it was not deployed with",
    "no_record": "it was running without Sage having started it",
}

OTHER_RESTORE = "This is no longer the container's incomplete restore."


class ContainersMixin:
  def container_states(self, containers) -> dict[str, ContainerState]:
    """The state of each of `containers` now, by id, each application's inputs read once."""
    snapshot = self.task_snapshot()
    live, queued = self._container_tasks(snapshot)
    building = frozenset(build["task_id"] for build in active_builds(snapshot))
    instance = Instance.get()
    hashes, states = {}, {}
    for container in containers:
      if container.application_id not in hashes:
        try:
          hashes[container.application_id] = deployment_hash(capture_deploy_config(container.application_id))
        except LookupError:
          hashes[container.application_id] = None
      states[container.id] = container_state(container, instance, live.get(container.id), queued.get(container.id, ()),
                                             hashes[container.application_id], building)
    return states

  def container_payloads(self, containers) -> list[dict]:
    """The payload of each of `containers`, in their order, with its domains' payloads and its deployed build."""
    containers = list(containers)
    states = self.container_states(containers)
    ids = [container.id for container in containers]
    domains = list(Domain.select().where(Domain.container.in_(ids)).order_by(Domain.type, Domain.name))
    linked = {}
    for domain, payload in zip(domains, self.domain_payloads(domains)):
      linked.setdefault(domain.container_id, []).append(payload)
    build_ids = {state.applied_build for state in states.values() if state.applied_build}
    builds = {row.task_id: row for row in Build.select().where(Build.task_id.in_(build_ids))} if build_ids else {}
    return [container_payload(
        container, states[container.id], linked.get(container.id, []),
        deployed_build(build_id := states[container.id].applied_build, builds.get(build_id)))
        for container in containers]

  def application_page(self, project: str, name: str) -> dict:
    """The application's payload with its containers'; a LookupError when there is none."""
    application = find_application(project, name)
    containers = (Container.select(Container, Application, Project, Worker).join(Application).join(Project)
                  .switch(Container).join(Worker).where(Container.application == application.id).order_by(Container.worker))
    return {**application_payload(application, list(application.volumes.order_by(Volume.name)), list(application.files.order_by(File.path)),
                                  self.container_payloads(containers)),
            "latest_build": self.latest_build(application)}

  def project_pages(self, project: str | None = None) -> list[dict]:
    """Each project's payload with its applications' summaries, both by name; only `project`'s when given."""
    projects = Project.select().order_by(Project.name)
    applications = Application.select().order_by(Application.name)
    containers = Container.select(Container, Application, Project).join(Application).join(Project)
    if project is not None:
      projects = projects.where(Project.name == project)
      applications = applications.where(Application.project == project)
      containers = containers.where(Application.project == project)
    containers = list(containers)
    states = self.container_states(containers)
    active = Counter(container.application_id for container in containers if states[container.id].view.headline == "active")
    summaries = {}
    for application in applications:
      summaries.setdefault(application.project_id, []).append(application_summary(application, active[application.id]))
    return [{**project_payload(row), "applications": summaries.get(row.name, [])} for row in projects]

  def project_page(self, project: str) -> dict:
    """The project's payload with its applications' summaries, by name; a LookupError when there is none."""
    pages = self.project_pages(project)
    if not pages:
      raise LookupError("Project not found.")
    return pages[0]

  def application_graphs(self, project: str, name: str, period: str) -> list[dict]:
    """The series of each of the application's containers over `period`, by worker; a LookupError when there is none."""
    application = find_application(project, name)
    return [{"container": container.id, "hostname": container.worker_id,
             "metrics": Metrics().query_container_period(container.worker_id, runtime_name(container.id), period)}
            for container in Container.select().where(Container.application == application.id).order_by(Container.worker)]

  def containers_queue_facts(self) -> list[Fact]:
    """The operations running on containers and the requests queued on them: a container whose operation starts or
    ends, or whose requests are queued, start or are cancelled, is shown again."""
    previous = frozenset()

    def changed(current):
      nonlocal previous
      affected = {container_id for container_id, *_ in current ^ previous}
      for container in Container.select().where(Container.id.in_(affected)):
        container_changed(container)
      previous = current

    def tasks():
      live, queued = self._container_tasks(self.task_snapshot())
      return frozenset((container_id, live.get(container_id), queued.get(container_id, ()))
                       for container_id in live.keys() | queued.keys())

    return [Fact(tasks, on_change=changed)]

  def containers_state_fact(self) -> Fact:
    """Every container's state, checked once a minute, at each report that changed a container and at the end of each
    container operation: a container whose state changed is shown again, and its health turning unhealthy or healthy
    again (`health_change`) is recorded in its history with a notice."""
    previous, seen = {}, {}

    def changed(current):
      nonlocal previous
      affected = {container_id for container_id in current.keys() | previous.keys()
                  if current.get(container_id) != previous.get(container_id)}
      for container_id in affected - current.keys():
        seen.pop(container_id, None)
      for container in Container.select().where(Container.id.in_(affected & current.keys())):
        state = current[container.id]
        change, now = health_change(seen.get(container.id), state.view, state.runtime)
        if change is not None:
          label, page = self.container_notice(container)
          streak = {None: "", 0: "", 1: " once"}.get(state.runtime.reading.failing_streak,
                                                     f" {state.runtime.reading.failing_streak} times in a row")
          if change == "unhealthy":
            Notifications().notify(f"{label} is unhealthy: its health check failed{streak}.", "error", page,
                                   ("health", container.id))
            reason = {"health": "unhealthy", "failing_streak": state.runtime.reading.failing_streak}
          else:
            Notifications().notify(f"{label} is healthy again.", "success", page, ("health", container.id))
            reason = {"health": "healthy"}
          record_container_event(container, "health", "observed", reason=reason)
        seen[container.id] = now
      for container in Container.select().where(Container.id.in_(affected)):
        container_changed(container)
      previous = current

    return Fact(lambda: self.container_states(Container.select()), on_change=changed)

  def check_container_state(self):
    """Checks `container_state` and wakes worker reconciliation if any container with a service Domain changed availability."""
    self.container_state.check()
    availability = {container_id: state.available for container_id, state in self.container_state.last.items()}
    changed = {container_id for container_id, avail in availability.items()
               if self._container_availability.get(container_id) != avail}
    try:
      if changed and Domain.select().where(Domain.container.in_(changed) & Domain.service.is_null(False)).exists():
        self.request_worker_reconcile()
    except Exception:
      logger.exception("Failed to wake worker reconciliation after container state change.")
      return
    self._container_availability = availability

  def containers_reported(self, hostname: str, names):
    """A report from the worker changed these runtimes: their containers are shown again, and the containers' state is
    checked, so a change of their status is acted on at once."""
    ids = {runtime_owner(name) for name in names} - {None}
    for container in Container.select().where(Container.id.in_(ids) & (Container.worker == hostname)):
      container_changed(container)
    self.check_container_state()

  def request_container_observation(self):
    """Queues the minutely look at every container's state."""
    self.add_task(task=self.observe_containers, key=("observe_containers",), scopes=set(), executor="main")

  async def observe_containers(self):
    """Tells the pages of the containers whose state changed, then asks for what reconciliation does about each. A
    container on a worker that reports, with an intent and no request of its own queued or running, has that request
    asked again: one a restart cut off, once it needs nothing of reconciliation, or a Stop or Delete that hasn't
    succeeded yet, before any correction, since it takes the record over. A Deploy that already reached its outcome
    (`deploy_completed`) only has its intent cleared, whatever its inputs are now, and its outcome recorded if the exit
    came first (`record_completed_deploy`); one that can't be resumed
    (`resumable_deploy`) has it cleared with a notice."""
    self.check_container_state()
    instance = Instance.get()
    containers = {container.id: container for container in
                  Container.select(Container, Application, Project).join(Application).join(Project)}
    reporting = {}
    for container_id, state in self.container_state.last.items():
      container = containers.get(container_id)
      if container is None:
        continue
      if container.worker_id not in reporting:
        reporting[container.worker_id] = WorkerReports().current(container.worker_id)
      received = reporting[container.worker_id]
      authority = Authority(instance.id, instance.state_generation, container.id)
      asked = container.intent is not None and any(self.has_task((slot, container.id)) for slot, _ in REQUESTS.values())
      if container.intent == "deploy" and not asked and deploy_completed(state.target, authority, container.intent_params["task"]):
        self.record_completed_deploy(container, state.target.record.operation)
        settle_intent(container)
        container.intent = container.intent_params = None
        logger.info(f"The Deploy of container {container.id} had reached its outcome when Sage restarted; not asked again.")
      found = reconciliation(correction(state.target, state.runtime, state.live, authority, received is not None,
                                        received.snapshot.docker_start if received is not None else None,
                                        received.snapshot.at if received is not None else None),
                             container.intent, received is not None)
      if found is None:
        continue
      if found.kind == "resume":
        if not asked:
          resume = {"deploy": self.request_deploy, "stop": self.request_stop, "delete": self.request_delete}[container.intent]
          try:
            resume(container.id, resume=True)
            logger.info(f"Asked again for the {NAMES[container.intent]} of container {container.id}, not done yet.")
          except ValueError as refusal:
            settle_intent(container)
            name, page = self.container_notice(container)
            Notifications().notify(f"{name}: the {NAMES[container.intent].lower()} interrupted when Sage restarted was not resumed: "
                                   f"{refusal}", "error", page, (container.intent, container.id))
          except Conflict as refusal:
            logger.info(f"The {NAMES[container.intent]} of container {container.id} was not asked again: {refusal}")
      elif found.kind == "read":
        self.request_record_read(container)
      elif found.kind == "reset":
        self.request_reset(container, found.cause)
      elif found.kind == "reboot_start":
        self.request_reboot_start(container)
      elif found.kind == "record_crash":
        self.request_crash_record(container, found.cause)
      else:
        self.request_recovery(container, recovery_incident(state.target, instance.id))

    # Runtimes of this Sage's that no container owns any more, on the workers that report.
    placed = {}
    for container in containers.values():
      placed.setdefault(container.worker_id, set()).add(container.id)
    for worker in Worker.select():
      received = WorkerReports().current(worker.hostname)
      for name, reading in (received.snapshot.containers.items() if received is not None else ()):
        orphan, owner = runtime_owner(name), labels_authority(reading.labels)
        if orphan and orphan not in placed.get(worker.hostname, ()) and owner is not None and owner.instance_id == instance.id:
          self.request_orphan_cleanup(worker.hostname, orphan, reading.labels.get(LABEL_APPLICATION))

  def request_recovery(self, container: Container, incident: str):
    """Queues the recovery of the operation `incident` on the container, or of its unreadable record."""
    self.add_task(task=self.recover_container, key=("recover", container.id),
                  scopes={placement_scope(container.worker_id, container.id)}, executor="main",
                  params={"container_id": container.id, "incident": incident}, labels=self.container_labels(container))

  def request_reset(self, container: Container, cause: str):
    """Queues the reset of a container whose runtime contradicts its record."""
    self.add_task(task=self.reset_container, key=("reset", container.id),
                  scopes={placement_scope(container.worker_id, container.id)}, executor="main",
                  params={"container_id": container.id, "cause": cause}, labels=self.container_labels(container))

  def request_reboot_start(self, container: Container):
    """Queues the start of a container whose worker or its Docker restarted since its deployment ran."""
    self.add_task(task=self.reboot_start, key=("reboot_start", container.id),
                  scopes={placement_scope(container.worker_id, container.id)}, executor="main",
                  params={"container_id": container.id}, labels=self.container_labels(container),
                  **precedence("reboot_start", container))

  def request_crash_record(self, container: Container, cause: str):
    """Queues the record of a container that ended by itself."""
    self.add_task(task=self.record_crash, key=("record_crash", container.id),
                  scopes={placement_scope(container.worker_id, container.id)}, executor="main",
                  params={"container_id": container.id, "cause": cause}, labels=self.container_labels(container))

  async def record_crash(self, container_id: str, cause: str):
    """Settles a container that ended by itself failed with its `cause`, so that it stays down whatever restarts, until the
    user deploys, stops or deletes it. It is still meant to run, so its scheduled backups fail and say so. Nothing when its record or its runtime, read again now, no
    longer says so. The container itself is left as it is."""
    container = Container.get_or_none(Container.id == container_id)
    if container is None:
      logger.info(f"Container {container_id} was deleted before its crash was recorded; nothing to do.")
      return
    instance = Instance.get()
    authority = Authority(instance.id, instance.state_generation, container.id)
    target = await Containers().read(container)
    reading, _, docker_start = await self.inspect_runtime(container.worker_id, container.id)
    record = target.record if target.kind == "present" else None
    settled = record.settled if record is not None and record.authority == authority else None
    if (
        settled is None or (
            settled.runtime_goal,
            settled.result) != (
            "running",
            "succeeded") or settled.docker_start != docker_start or record.applied is None or recovery_incident(
            target,
            instance.id) is not None or reading.state not in (
            "exited",
            "dead") or not runs_deployment(
            reading,
            authority,
            record.applied.deployment_id)):
      logger.info(f"Container {container.id} is no longer as when it ended; nothing to record.")
      return
    try:
      await Containers().write(container, replace(
          record, settled=Settled(task_id.get(), "running", "failed", utcnow(), cause, docker_start)))
    except Exception as error:
      logger.error(f"That it ended could not be recorded on its worker: {error}")
      raise TaskFailed()
    record_container_event(container, "health", "observed", reason={"health": "exited", "cause": cause})
    await mark(container, f"Ended by itself: {cause}. It stays down until it is deployed")

  async def recover_container(self, container_id: str, incident: str):
    """Recovers from an operation on the container that never settled, or from its unreadable record, once no task
    owns it. An automatic backup under this Sage's current authority has the container brought back once more
    (`resume_runtime`), its last intentional outcome kept. When that fails, and for anything else, what runtime commands
    left running is stopped, then the container, and the record is settled stopped and failed. A stop that fails leaves
    the record as it was, to be recovered again. Nothing is done when the record no longer shows that incident. An
    unreadable record may have held the outcome of the Deploy still in its intent, so that Deploy is not asked again,
    unless it is still queued."""
    container = Container.get_or_none(Container.id == container_id)
    if container is None:
      logger.info(f"Container {container_id} was deleted before its recovery; nothing to do.")
      return
    instance = Instance.get()
    authority = Authority(instance.id, instance.state_generation, container.id)
    target = await Containers().read(container)
    record = target.record if target.kind == "present" else None
    operation = record.operation if record is not None else None
    if recovery_incident(target, instance.id) != incident:
      logger.info(f"Container {container.id} no longer needs the recovery of {incident}; nothing to do.")
      return
    logger.info("Found its record unreadable; recovering." if operation is None else
                f"Found an unsettled {NAMES[operation.contract].lower()} ({operation.id}); recovering.")
    kept = record if record is not None and record.authority == authority else None
    if operation is None:
      operation = Operation(task_id.get(), "reset", "recovering", outcome="interrupted",
                            reason="its worker record could not be read. A new Deploy is required")
    record_container_event(container, operation.contract, "interrupted", operation,
                           dedupe_key=f"{operation.id}:interrupted")
    reason = operation.reason or f"its {NAMES[operation.contract].lower()} was interrupted"
    if operation.contract == "backup_preserve" and kept is not None and kept.settled is not None and kept.settled.result == "succeeded":
      try:
        resumed = await self.resume_runtime(container, record, "interrupted")
      except Exception as error:
        reason = f"it could not be brought back after its automatic backup: {error}"
        logger.warning(f"Stopping it, since {reason}")
      else:
        await Containers().write(container, resumed)
        record_container_event(container, operation.contract, "recovered", operation, dedupe_key=f"{operation.id}:recovered")
        await mark(container, "Back as it was before an interrupted backup")
        logger.info("Back as it was before the interrupted backup.")
        return
    try:
      await Tailscale().stop_unit(container.worker_id, placement_unit(container.id))
      verified_at = await self.stop_runtime(container.worker_id, container.id)
    except Exception as error:
      record_container_event(container, operation.contract, "recovery_failed", operation, reason={"error": str(error)})
      logger.error(f"The recovery could not stop the container: {error}")
      raise TaskFailed()
    now = utcnow()
    # One still queued never ran, so the record held no outcome of it.
    if record is None and container.intent == "deploy" and not self.has_task((REQUESTS["deploy"][0], container.id)):
      settle_intent(container)
    await Containers().write(container, TargetRecord(
        authority, kept.applied if kept else None, Settled(operation.id, "stopped", "failed", now, reason),
        replace(operation, phase="settled", outcome=operation.outcome or "interrupted", finished_at=now,
                verified_on_worker_at=verified_at)))
    record_container_event(container, operation.contract, "recovered", operation, dedupe_key=f"{operation.id}:recovered")
    await mark(container, "Stopped and settled after an interrupted operation")
    name, page = self.container_notice(container)
    Notifications().notify(f"{name} was stopped: {reason}.", "warning", page, ("recover", container.id))

  async def reset_container(self, container_id: str, cause: str):
    """Stops what earlier work on a container whose runtime contradicts its record left running and the container,
    once its record and its runtime, read again now, still call for it, and records the cause as its failure."""
    container = Container.get_or_none(Container.id == container_id)
    if container is None:
      logger.info(f"Container {container_id} was deleted before its reset; nothing to do.")
      return
    instance = Instance.get()
    authority = Authority(instance.id, instance.state_generation, container.id)
    target = await Containers().read(container)
    reading, _, _ = await self.inspect_runtime(container.worker_id, container.id)
    found = correction(target, Runtime("known", reading), None, authority, True)
    if found is None or found.kind != "reset":
      logger.info(f"Container {container.id} no longer needs a reset; nothing to do.")
      return
    logger.info(f"Its runtime contradicts its record: {RESETS[found.cause]}; stopping it.")
    kept = target.record if target.record is not None and target.record.authority == authority else None
    operation = Operation(task_id.get(), "reset", "executing")
    record = TargetRecord(authority, kept.applied if kept else None, kept.settled if kept else None, operation)
    record_container_event(container, "reset", "admitted", operation, reason={"cause": found.cause},
                           dedupe_key=f"{operation.id}:admitted")
    try:
      await Tailscale().stop_unit(container.worker_id, placement_unit(container.id))
    except Exception as error:
      await self.fail_lifecycle(container, record, error, write_record=False)
    try:
      await Containers().write(container, record)
      verified_at = await self.stop_runtime(container.worker_id, container.id)
      now = utcnow()
      await Containers().write(container, replace(
          record, settled=Settled(operation.id, "stopped", "failed", now, RESETS[found.cause]),
          operation=replace(operation, phase="settled", outcome="succeeded", reason=found.cause, finished_at=now,
                            verified_on_worker_at=verified_at)))
    except Exception as error:
      await self.fail_lifecycle(container, record, error)
    record_container_event(container, "reset", "succeeded", operation, reason={"cause": found.cause},
                           dedupe_key=f"{operation.id}:succeeded")
    await mark(container, f"Stopped: {RESETS[found.cause]}")
    name, page = self.container_notice(container)
    Notifications().notify(f"{name} was stopped: {RESETS[found.cause]}.", "warning", page, ("reset", container.id))

  async def reboot_start(self, container_id: str):
    """Starts a container whose worker or its Docker restarted since its settled running outcome, keeping its applied deployment,
    once its record and runtime, read again now, still call for it. Its record is written only once it runs, since
    starting it again is harmless: one cut off leaves the record calling for it still, and one that runs by then is only
    recorded. A start that fails stops the container; one that can't be recorded leaves it running, and fails with a
    notice to be done again."""
    container = Container.get_or_none(Container.id == container_id)
    if container is None:
      logger.info(f"Container {container_id} was deleted before its start after a restart; nothing to do.")
      return
    instance = Instance.get()
    authority = Authority(instance.id, instance.state_generation, container.id)
    target = await Containers().read(container)
    if target.kind != "present":
      logger.info(f"Container {container.id}'s record is {target.kind}; nothing to start.")
      return
    reading, verified_at, docker_start = await self.inspect_runtime(container.worker_id, container.id)
    found = correction(target, Runtime("known", reading), None, authority, True, docker_start)
    if found is None or found.kind != "reboot_start":
      logger.info(f"Container {container.id} no longer needs a start after a restart; nothing to do.")
      return
    record = target.record
    operation = Operation(task_id.get(), "reboot_start", "executing")
    starts = reading.state != "running"
    if starts:
      record_container_event(container, "reboot_start", "admitted", operation, reason={"docker_start": docker_start},
                             dedupe_key=f"{operation.id}:admitted")
      logger.info(f"The worker or its Docker restarted ({record.settled.docker_start} -> {docker_start}); starting deployment "
                  f"{record.applied.deployment_id}.")
      try:
        await Tailscale().stop_unit(container.worker_id, placement_unit(container.id))
      except Exception as error:
        await self.fail_lifecycle(container, replace(record, operation=operation), error, write_record=False)
      try:
        await Tailscale().exec_command(
            container.worker_id, f"docker compose -p {runtime_name(container.id)} start",
            timeout=config.CONTAINER_DOWN_TIMEOUT_SECONDS, unit=placement_unit(container.id))
        reading, verified_at, docker_start = await self.inspect_runtime(container.worker_id, container.id)
        if reading.state != "running":
          raise Exception(f"The container is {reading.state} after it was started.")
        if not runs_deployment(reading, authority, record.applied.deployment_id):
          raise Exception(f"The container runs deployment {reading.deployment_id}, not {record.applied.deployment_id}.")
      except Exception as error:
        await self.fail_lifecycle(container, replace(record, operation=operation), error)
    logger.info(f"Running deployment {record.applied.deployment_id} on Docker {docker_start}, verified.")
    self.request_worker_reconcile(container.worker_id)
    now = utcnow()
    try:
      await Containers().write(container, replace(
          record, settled=Settled(operation.id, "running", "succeeded", now, docker_start=docker_start),
          operation=replace(operation, phase="settled", outcome="succeeded", finished_at=now,
                            verified_on_worker_at=verified_at)))
    except Exception as error:
      reason = f"it runs, but that could not be recorded on its worker: {error}"
      record_container_event(container, "reboot_start", "failed", operation, reason={"error": reason},
                             dedupe_key=f"{operation.id}:failed")
      name, page = self.container_notice(container)
      Notifications().notify(f"{name} runs again, but that could not be recorded on its worker. "
                             f"Sage tries again until it is: {error}", "warning", page, ("reboot_start", container.id))
      raise TaskFailed(reason)
    if starts:
      record_container_event(container, "reboot_start", "succeeded", operation, reason={"docker_start": docker_start},
                             dedupe_key=f"{operation.id}:succeeded")
      await mark(container, "Started after its worker or Docker restarted")
    else:
      record_container_event(container, "health", "observed", reason={"health": "running"})
      await mark(container, "Found running, and recorded so")
    self.check_container_state()

  def request_record_read(self, container: Container):
    """Queues a read of the container's record from its worker, under its scope so it never crosses a write."""
    self.add_task(
        task=self.read_record, key=("read_record", container.id), scopes={placement_scope(container.worker_id, container.id)},
        executor="main", params={"container_id": container.id}, labels=self.container_labels(container))

  async def read_record(self, container_id: str):
    container = Container.get_or_none(Container.id == container_id)
    if container is None:
      logger.info(f"Container {container_id} was deleted before its record was read; nothing to do.")
      return
    read = await Containers().read(container)
    operation = read.record.operation if read.kind == "present" else None
    logger.info(f"Record read: {read.kind}" + (
        f", its {NAMES[operation.contract].lower()} {operation.phase}." if operation is not None else "."))

  def request_record_listings(self):
    """Queues, for each worker that reports, a listing of the container records on it."""
    for worker in Worker.select():
      if WorkerReports().current(worker.hostname) is not None:
        self.add_task(task=self.list_records, key=("list_records", worker.hostname), scopes=set(), executor="main",
                      params={"hostname": worker.hostname}, labels={"Worker": worker.hostname})

  async def list_records(self, hostname: str):
    """Lists every container record on the worker and asks for a read of each container whose listed record is not
    the one held; the listing itself never replaces what the `Containers` owner holds, since it is taken outside the
    containers' scopes."""
    try:
      _, lines = await Tailscale().exec_command(hostname, placements_command(config.WORKER_HOME_DIR), timeout=30, listing=True)
      directories, listed = parse_placements(lines)
    except Exception as error:
      logger.warning(f"Could not list the container placements on {hostname}: {error}")
      return
    placed, reads = set(), 0
    for container in (Container.select(Container, Application, Project).join(Application).join(Project)
                      .where(Container.worker == hostname)):
      placed.add(container.id)
      if listed.get(container.id, TargetRead("absent")) != Containers().target(container.id):
        self.request_record_read(container)
        reads += 1
    instance_id = Instance.get().id
    orphans = {container_id for container_id in (directories | listed.keys()) - placed
               if listed.get(container_id, TargetRead("absent")).record is None
               or listed[container_id].record.authority.instance_id == instance_id}
    logger.info(f"{len(directories | listed.keys())} placements on {hostname}: {reads} to read again, {len(orphans)} orphans.")
    for container_id in orphans:
      self.request_orphan_cleanup(hostname, container_id)

  def request_orphan_cleanup(self, hostname: str, container_id: str, application: str | None = None):
    """Queues the removal of what this Sage left on the worker for a container it has no row for."""
    self.add_task(task=self.cleanup_orphan, key=("cleanup_orphan", hostname, container_id),
                  scopes={placement_scope(hostname, container_id)}, executor="main",
                  params={"hostname": hostname, "container_id": container_id},
                  labels={"Worker": hostname, "Container": container_id, **({"Application": application} if application else {})})

  async def cleanup_orphan(self, hostname: str, container_id: str):
    """Removes what this Sage left on the worker for a container it has no row for: its runtime and its placement,
    volume data included, after what its runtime commands left running, which is stopped whatever is found. Nothing is
    done while the row is there, once the worker's row is gone, or when its record or runtime is another Sage's, and
    nothing but that stop when nothing of it is left (what asked for it saw the worker before the container's Delete
    ended)."""
    if not Worker.select().where(Worker.hostname == hostname).exists():
      logger.info(f"Worker {hostname} is no longer configured; nothing to clean up.")
      return
    if Container.select().where((Container.id == container_id) & (Container.worker == hostname)).exists():
      logger.info(f"Container {container_id} is on {hostname} again; nothing to clean up.")
      return
    instance_id = Instance.get().id
    _, lines = await Tailscale().exec_command(hostname, records_command(config.WORKER_HOME_DIR, container_id), timeout=30, listing=True)
    target = parse_record_listing(lines).get(container_id, TargetRead("absent"))
    reading, _, _ = await self.inspect_runtime(hostname, container_id)
    if any(authority is not None and authority.instance_id != instance_id
           for authority in (target.record.authority if target.record else None, reading.authority)):
      logger.info(f"The placement of {container_id} on {hostname} is another Sage's; it is left alone.")
      return
    left = target.kind != "absent" or reading.state != "absent"
    directory = placement_dir(config.WORKER_HOME_DIR, container_id)
    logger.info(f"Removing the runtime and placement of {container_id} on {hostname}, volume data included.")
    try:
      await Tailscale().stop_unit(hostname, placement_unit(container_id))
      if left:
        await self.stop_runtime(hostname, container_id, "--volumes --remove-orphans")
      _, removed = await Tailscale().exec_command(
          hostname, f"if [ -d {directory} ]; then rm -rf {directory} && echo removed; fi",
          timeout=30, unit=placement_unit(container_id))
    except Exception as error:
      logger.error(f"The orphan {container_id} on {hostname} could not be removed: {error}")
      raise TaskFailed()
    self.request_worker_reconcile(hostname)
    if not left and not removed:
      logger.info(f"Nothing of container {container_id} is left on {hostname}; nothing to clean up.")
      return
    Notifications().notify(f"Removed a leftover container from worker {hostname}.", "warning", f"/workers/{hostname}",
                           ("cleanup_orphan", hostname, container_id))

  @staticmethod
  def _container_tasks(snapshot: dict) -> tuple[dict[str, str], dict[str, tuple[QueuedRequest, ...]]]:
    """By container id, from one `snapshot` of the queue: the operation running on each container that shows its progress,
    and the requests of that kind queued on it in their turn."""
    live = {task["key"][1]: task["name"] for task in snapshot["running"] if task["name"] in PROGRESS}
    queued = {}
    for task in snapshot["queued"]:
      if task["name"] in PROGRESS:
        container_id = task["key"][1]
        queued[container_id] = (*queued.get(container_id, ()), QueuedRequest(task["name"], task["task_id"], task["after"]))
    return live, queued

  def request_deploy(self, container_id: str, resume: bool = False) -> str:
    """Queues a Deploy of the container with its application's inputs as they are now (`resume`: from its intent, when
    it can be, `resumable_deploy`); the task's id. A Git application's is queued after its image's build, admitted with
    it on a build worker (`choose_build_worker`); resumed, it runs the build its intent recorded."""
    container = self.lifecycle_container(container_id)
    deploy = capture_deploy_config(container.application_id)
    if resume:
      params = self.resumable_deploy(container, deploy)
      return self.admitted_task_id(self.add_task(**self.deploy_request(
          container, deploy, params.get("build"), resume=True)))
    deploy.check_deployable()
    if deploy.type != "git":
      return self.admitted_task_id(self.add_task(**self.deploy_request(container, deploy)))
    build_id = new_id()
    request = self.deploy_request(container, deploy, build_id, after=build_id)
    hostname = self.choose_build_worker([container.worker_id])
    return self.admitted_task_id(self.add_tasks(self.build_request(container.application, hostname, deploy, build_id), request)[1])

  def deploy_request(self, container: Container, deploy: DeployConfig, build: str | None = None, **admission) -> dict:
    """The arguments of `add_task` for a Deploy of the container with `deploy`, a Git application's running `build`
    (`lifecycle_request`, which takes `admission`)."""
    return self.lifecycle_request(container, "deploy", self.deploy_container, {"deploy": deploy},
                                  {"build": build} if build is not None else {}, **admission)

  def resumable_deploy(self, container: Container, deploy: DeployConfig) -> dict:
    """The params of the container's intent, whose Deploy may be resumed with `deploy`, its application's inputs now: a
    ValueError when they aren't the ones it was asked with, and a Conflict when a Stop or a Delete was accepted since. A Git
    application's build has to have ended (`_check_resumed_build`)."""
    if refusal := outranked("deploy", container.intent):
      raise Conflict(f"This container can't take this request: {REFUSALS[refusal]}.")
    params = container.intent_params
    if params["inputs"] != deploy.content_hash:
      raise ValueError("the application configuration changed. A new Deploy is required.")
    deploy.check_deployable()
    if deploy.type == "git":
      self._check_resumed_build(container.application, params.get("build"), deploy)
    return params

  def _check_resumed_build(self, application: Application, build_id: str | None, deploy: DeployConfig):
    """Whether a Deploy may be resumed with its build. One a restart cut off is asked again, once for all the Deploys
    that wait for it. A Conflict while it isn't done, or while the worker whose registry holds its image isn't online; a
    ValueError when it was cancelled or its image is gone. One that failed told so itself, and refuses the Deploy as
    it starts."""
    if any(build["task_id"] == build_id for build in active_builds(self.task_snapshot())):
      raise Conflict("its build is not done yet")
    build, task = Build.get_or_none(Build.task_id == build_id), Task.get_or_none(Task.task_id == build_id)
    outcome = build_outcome(build.status if build is not None else None, task.status if task is not None else None)
    if outcome == "interrupted":
      self.request_build_again(application, build_id, deploy)
      raise Conflict("its build was cut off and has to be done again")
    if outcome == "cancelled":
      raise ValueError("its build was cancelled")
    if outcome == "gone" or (outcome == "succeeded" and build.build_hash != build_hash(deploy)):
      raise ValueError("no image of its current inputs was built for it")
    if outcome == "succeeded" and not is_workable(build.worker_id):
      raise Conflict(f"worker {build.worker_id}, which built its image, is not online")

  def request_stop(self, container_id: str, resume: bool = False) -> str:
    """Queues a Stop of the container (`resume`: from its intent); the task's id."""
    return self.admitted_task_id(self.add_task(**self.lifecycle_request(
        self.lifecycle_container(container_id), "stop", self.stop_container, {}, resume=resume)))

  def request_acknowledge_restore(self, container_id: str, incident: str) -> str:
    """Queues a Stop of the container that also acknowledges its volume restore `incident`, which may be incomplete; the
    task's id. Refused unless it is the one shown. A Stop already waiting doesn't stand in for it, and one asked again
    from the container's intent acknowledges nothing."""
    container = self.lifecycle_container(container_id)
    if self.container_states([container])[container.id].restore_incident != incident:
      raise Conflict(OTHER_RESTORE)
    return self.admitted_task_id(self.add_task(**self.lifecycle_request(
        container, "stop", self.stop_container, {}, {"acknowledge": incident}, intent=("acknowledge", incident))))

  def request_deploy_all(self, application_id: int) -> list[str]:
    """Queues a Deploy of each of the application's containers, all with its inputs as they are now, together: all or
    none; the ids of the tasks queued."""
    containers = self.application_containers(application_id, "deploy")
    deploy = capture_deploy_config(application_id)
    deploy.check_deployable()
    if deploy.type != "git":
      return self.admitted_task_ids(self.add_tasks(*(
          self.deploy_request(container, deploy, checked=True) for container in containers)))
    build_id = new_id()
    hostname = self.choose_build_worker([container.worker_id for container in containers])
    return self.admitted_task_ids(self.add_tasks(self.build_request(containers[0].application, hostname, deploy, build_id), *(
        self.deploy_request(container, deploy, build_id, checked=True, after=build_id) for container in containers))[1:])

  def request_stop_all(self, application_id: int) -> list[str]:
    """Queues a Stop of each of the application's containers, together: all or none, cancelling the application's
    build queued or running; the ids of the tasks queued."""
    requests = [self.lifecycle_request(container, "stop", self.stop_container, {}, checked=True)
                for container in self.application_containers(application_id, "stop")]
    build = ("build", ("build", str(application_id)))
    return self.admitted_task_ids(self.add_tasks(*({**request, "cancels": (*request["cancels"], build)} for request in requests)))

  def request_delete(self, container_id: str, force: bool = False, resume: bool = False) -> str:
    """Queues a Delete of the container, after cancelling its queued tasks (`resume`: from its intent, cancelling
    nothing); with `force`, a worker that can't be reached is left as it is. The task's id."""
    return self.admitted_task_id(self.add_task(**self.lifecycle_request(
        self.lifecycle_container(container_id), "force_delete" if force else "delete", self.delete_container, {},
        {"force": force}, resume=resume)))

  async def deploy_container(self, container_id: str, deploy: DeployConfig, build: str | None = None):
    """Gets the deployment's image while the container still runs, then stops it, writes the deployment's files,
    starts it and verifies it runs this deployment: a stop of Sage lets that finish. Refused when a volume of its
    input was deleted since its request, when its CPU limit is more than its worker's CPUs in the worker's current
    report (Docker would refuse it after the stop; without a current report Docker decides), or for a Git application
    unless its `build` succeeded with these inputs (its failure noticed by the build); then, once what earlier work on
    it left running is stopped, when its image can't be pulled: a Git application's from its build worker's registry,
    by the digest its build pushed."""
    volume_ids = [volume_id for volume_id, _ in deploy.volumes]
    image = None

    async def prepare(container: Container, kept) -> dict[str, str | bool]:
      nonlocal image
      if Volume.select().where((Volume.application == container.application_id)
                               & Volume.id.in_(volume_ids)).count() != len(volume_ids):
        raise Refused("volume_deleted")
      received = WorkerReports().current(container.worker_id)
      if refusal := cpu_limit_refusal(deploy.cpu_limit, received.snapshot.host.cores if received is not None else None):
        raise Refused(refusal)
      built = None
      if deploy.type == "git":
        built = Build.get_or_none(Build.task_id == build) if build else None
        task = Task.get_or_none(Task.task_id == build) if build else None
        outcome = build_outcome(built.status if built is not None else None, task.status if task is not None else None)
        if outcome == "failed":
          raise Refused("build_failed", built.reason if built is not None else None, notify=False)
        if outcome == "cancelled":
          raise Refused("build_failed", (built.reason if built is not None else None) or CANCELLED, notify=False)
        if outcome == "interrupted":
          raise Refused("build_failed", (built.reason if built is not None else None) or INTERRUPTED)
        if outcome != "succeeded" or built is None or built.build_hash != build_hash(deploy):
          raise Refused("build_missing")
      image = await (self.pull_build(container, built) if built is not None else self.pull_image(container, deploy))
      return (deploy_details(image, deploy.image, build, built.ref, built.sha, emergency_mode=deploy.emergency_mode)
              if built is not None else deploy_details(image, deploy.image, emergency_mode=deploy.emergency_mode))

    begun = await self.begin_lifecycle(container_id, "deploy", prepare=prepare)
    if begun is None:
      return
    container, record = begun
    operation, host, home = record.operation, container.worker_id, config.WORKER_HOME_DIR
    directory = placement_dir(home, container.id)
    unit = placement_unit(container.id)
    if deploy.emergency_mode:
      logger.info("Deploys in Emergency mode: `sleep` runs in place of the application, with no health check.")
    try:
      files = render_placement(deploy, record.authority, operation.id, home, image)
      finish_on_stop()
      await self.begin_effects(container, record)
    except Exception as error:
      await self.fail_lifecycle(container, record, error, write_record=False)
    try:
      await self.stop_runtime(container.worker_id, container.id)

      await Tailscale().exec_command(host, f"rm -rf {directory}/secrets {directory}/files", timeout=30, unit=unit)
      for file in files:
        await Tailscale().sync_file(host, config.TEMPLATES_DIR / "worker/file", f"{directory}/{file.path}",
                                    {"CONTENT": file.content}, mode=file.mode)
      _, present = await Tailscale().exec_command(
          host, f"mkdir -p {directory}/volumes && ls -1 {directory}/volumes", timeout=30, unit=unit, listing=True)
      # A volume configured since the request may hold a restore made while this Deploy waited on its build.
      configured = {volume.id for volume in Volume.select(Volume.id).where(Volume.application == container.application_id)}
      # Only Sage's own volume names, so a directory planted on the worker can't put text into the command.
      pruned = [name for name in present if re.fullmatch(OPAQUE_ID, name) and name not in configured | set(volume_ids)]
      logger.info(f"Volume folders kept for {', '.join(path for _, path in deploy.volumes) or 'none'}; "
                  f"removed: {', '.join(pruned) or 'none'}.")
      changes = [f"mkdir -p {volume_dir(home, container.id, volume_id)}" for volume_id in volume_ids]
      changes.extend(f"rm -rf {directory}/volumes/{name}" for name in pruned)
      if changes:
        await Tailscale().exec_command(host, " && ".join(changes), timeout=60, unit=unit)

      await Tailscale().exec_command(
          host, f"docker compose -f {directory}/docker-compose.yml up -d --wait --remove-orphans",
          timeout=config.CONTAINER_UP_TIMEOUT_SECONDS, unit=unit)
      reading, verified_at, docker_start = await self.inspect_runtime(container.worker_id, container.id)
      if reading.state != "running":
        raise Exception(f"The container is {reading.state} after the deploy.")
      if not runs_deployment(reading, record.authority, operation.id):
        raise Exception(f"The container runs deployment {reading.deployment_id}, not {operation.id}.")
      logger.info(f"Running deployment {operation.id}, verified.")
      now = utcnow()
      await Containers().write(container, replace(
          record, applied=Applied(operation.id, deployment_hash(deploy), now, image, deploy.emergency_mode, build),
          settled=Settled(operation.id, "running", "succeeded", now, docker_start=docker_start),
          operation=replace(operation, phase="settled", outcome="succeeded", finished_at=now,
                            verified_on_worker_at=verified_at)))
    except Exception as error:
      await self.fail_lifecycle(container, record, error)
    record_container_event(container, "deploy", "succeeded", operation, dedupe_key=f"{operation.id}:succeeded")
    await mark(container, "Deployed in Emergency mode" if deploy.emergency_mode else "Deployed")
    self.request_worker_reconcile(container.worker_id)
    self.notify_deployed(container, operation)

  async def pull_build(self, container: Container, build: Build) -> str:
    """Pulls the image the Git application's `build` pushed on the container's worker as one of its placement's units,
    from its build worker's registry, by its digest: on that worker's loopback when it is the container's worker, else
    at that worker's subdomain now. Refused (`pull_failed`) with what failed, or when that worker was removed."""
    if build.worker_id == container.worker_id:
      registry = LOCAL_REGISTRY
    elif (build_worker := Worker.get_or_none(Worker.hostname == build.worker_id)) is not None:
      registry = registry_host(build_worker.subdomain, get_env("DOMAIN"))
    else:
      raise Refused("pull_failed", f"its build worker {build.worker_id} was removed")
    image = f"{registry}/{build_tag(build.application_id, build.sha, build.build_hash)}@{build.digest}"
    try:
      await Tailscale().exec_command(container.worker_id, pull_command(image), timeout=config.PULL_TIMEOUT_SECONDS,
                                     unit=placement_unit(container.id))
    except Exception as error:
      raise Refused("pull_failed", str(error) or type(error).__name__) from error
    logger.info(f"Pulled {image}.")
    return image

  async def pull_image(self, container: Container, deploy: DeployConfig) -> str:
    """Pulls the Docker application's image on the container's worker as one of its placement's units, with its
    `DOCKER_AUTH_CONFIG` when it has one (in a private folder the pull removes; the daily temp cleanup removes one a
    lost connection left): the image by the digest this pull got, so it runs what it records whatever another pull of
    its tag gets meanwhile. Refused (`pull_failed`) with what failed."""
    try:
      folder = None
      if deploy.docker_auth_config is not None:
        folder = f"{config.WORKER_TMP_DIR}/pull-{new_id()}"
        await Tailscale().sync_file(container.worker_id, config.TEMPLATES_DIR / "worker/file", f"{folder}/config.json",
                                    {"CONTENT": docker_config(deploy.docker_auth_config)}, mode=0o600)
      _, lines = await Tailscale().exec_command(
          container.worker_id, pull_command(deploy.image, folder), timeout=config.PULL_TIMEOUT_SECONDS,
          unit=placement_unit(container.id))
      image = pinned_image(deploy.image, lines)
    except Exception as error:
      raise Refused("pull_failed", str(error) or type(error).__name__) from error
    logger.info(f"Pulled {image}.")
    return image

  @staticmethod
  async def _announce(container: Container, record):
    """Writes the record that a Stop or a Delete begins, which takes the container's names out of discovery before it
    stops. Without it they go on: the container's intent has them asked again however they are cut off, and a Delete may
    be what frees a full disk."""
    try:
      await Containers().write(container, record)
    except Exception as error:
      logger.warning(f"Goes on, though that it began could not be recorded on the worker: {error}")

  async def stop_container(self, container_id: str, acknowledge: str | None = None):
    """Stops what earlier work on the container left running and the container, verifies nothing of it runs, and
    settles it stopped. When that can't be recorded, it fails with a notice that says so, and is asked again. A volume
    restore that may be incomplete stays so, and its notice says it, unless it is the one the operator has it
    `acknowledge`. Its backups still running were cut off by it and are cancelled first, even when it is refused."""
    cancel_unfinished_backups(container_id)
    begun = await self.begin_lifecycle(container_id, "stop")
    if begun is None:
      return
    container, record = begun
    operation = record.operation
    name, page = self.container_notice(container)
    await self._announce(container, record)
    try:
      verified_at = await self.stop_runtime(container.worker_id, container.id)
    except Exception as error:
      await self.fail_lifecycle(container, record, error)
    now = utcnow()
    incident = restore_incident(Containers().target(container.id), record.authority)
    acknowledged = incident is not None and incident == acknowledge
    try:
      await Containers().write(container, replace(
          record, settled=Settled(operation.id, "stopped", "succeeded", now),
          operation=replace(operation, phase="settled", outcome="succeeded", finished_at=now,
                            verified_on_worker_at=verified_at)))
      if acknowledged:
        await Containers().clear_incident(container)
    except Exception as error:
      reason = f"it is stopped, but recording that on its worker could not be finished: {error}"
      left = " Its incomplete volume restore is still to be acknowledged." if acknowledged else ""
      record_container_event(container, "stop", "failed", operation, reason={"error": reason}, dedupe_key=f"{operation.id}:failed")
      Notifications().notify(f"{name} is stopped, but recording that on its worker could not be finished. Sage tries again until "
                             f"it is.{left} The error: {error}", "warning", page, ("stop", container.id))
      raise TaskFailed(reason)
    record_container_event(container, "stop", "succeeded", operation, dedupe_key=f"{operation.id}:succeeded",
                           reason={"acknowledged_restore": acknowledge} if acknowledged else None)
    await mark(container, "Stopped, and its incomplete restore acknowledged" if acknowledged else "Stopped")
    self.request_worker_reconcile(container.worker_id)
    if acknowledged:
      Notifications().notify(f"{name} stopped, and its incomplete volume restore acknowledged.", "success", page, ("stop", container.id))
    elif incident is not None:
      Notifications().notify(f"{name} stopped. Its last volume restore may be incomplete and is still to be acknowledged.",
                             "warning", page, ("stop", container.id))
    else:
      Notifications().notify(f"{name} stopped.", "success", page, ("stop", container.id))

  async def delete_container(self, container_id: str, force: bool = False):
    """Stops what earlier work on the container left running and the container, and removes its placement from the
    worker, then its row. With `force`, a worker that can't be reached is left as it is and only the row goes. Its
    backups still running were cut off by it and are cancelled first, even when it is refused."""
    cancel_unfinished_backups(container_id)
    begun = await self.begin_lifecycle(container_id, "delete", force=force)
    if begun is None:
      return
    container, record = begun
    name, page = self.container_notice(container)
    if record is None:
      logger.info("Worker can't be reached: only the row goes.")
      record_container_event(container, "delete", "succeeded", reason={"worker": "not cleaned up"})
      await mark(container, "Removed from Sage; the worker was not cleaned up")
    else:
      operation = record.operation
      await self._announce(container, record)
      try:
        await self.stop_runtime(container.worker_id, container.id, "--volumes --remove-orphans")
      except Exception as error:
        await self.fail_lifecycle(container, record, error)
      try:
        await Tailscale().exec_command(
            container.worker_id, f"rm -rf {placement_dir(config.WORKER_HOME_DIR, container.id)}",
            timeout=30, unit=placement_unit(container.id))
      except Exception as error:
        self.request_worker_reconcile(container.worker_id)
        await self.fail_lifecycle(container, record, error, write_record=False)
      record_container_event(container, "delete", "succeeded", operation, dedupe_key=f"{operation.id}:succeeded")
      await mark(container, "Removed from this worker")
    domains = detach_container(container.id)
    Containers().forget(container.id)
    if domains:
      self.wake_routing()
    else:
      self.request_worker_reconcile(container.worker_id)
    if record is None:
      Notifications().notify(f"{name} deleted from Sage. Its worker could not be reached: the container and its volumes' "
                             "data are deleted there once it is back online.",
                             "warning", page, ("delete", container.id))
    else:
      Notifications().notify(f"{name} deleted.", "success", page, ("delete", container.id))
    logger.info(f"Container {container.id} deleted with its {len(domains)} domains.")
