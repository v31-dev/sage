"""A container's state as its pages show it, worked out from the facts its owners hold."""
from dataclasses import asdict, dataclass

from services.containers.decisions import (ContainerFacts, ContainerView, Runtime, acknowledgement_refusal, applied_build, available,
                                           decide_container, restore_incident)
from services.containers.placement import placement_scope, shell_command
from services.containers.record import Authority, TargetRead
from services.containers.runtime import runtime_of
from services.containers.targets import Containers
from services.db.models import Container, Instance
from services.tailscale import Tailscale
from services.worker_reports import WorkerReports
from utils.common import utcnow


@dataclass(frozen=True)
class QueuedRequest:
  """A request waiting on the container: its operation, its task (for one to be asked again, the task a restart cut off)
  and the task it waits for (a Deploy's build)."""
  operation: str
  task_id: str
  after: str | None = None


@dataclass(frozen=True)
class ContainerState:
  """The decided view with the facts it was decided from: the record as last read, the runtime and the live
  operation's name; whether it serves what is routed to it; the requests queued on it, which leave the view as it
  is; and the volume restore that may be incomplete, none while one runs, with why it may not be acknowledged now."""
  view: ContainerView
  target: TargetRead
  runtime: Runtime
  live: str | None
  available: bool | None
  queued: tuple[QueuedRequest, ...] = ()
  applied_build: str | None = None
  restore_incident: str | None = None
  restore_acknowledgement_refusal: str | None = None


def container_state(container: Container, instance: Instance, live: str | None, queued: tuple[QueuedRequest, ...],
                    desired_hash: str | None, building: frozenset[str] = frozenset()) -> ContainerState:
  """The container's state now, given the operation running on it, the requests queued on it, the fingerprint of its
  application's current inputs and the builds queued or running (`building`, by id). A Deploy a restart cut off that
  isn't queued again yet (its intent) waits like a queued one."""
  if container.intent == "deploy" and live != "deploy" and all(request.operation != "deploy" for request in queued):
    build = container.intent_params.get("build")
    queued = (*queued, QueuedRequest("deploy", container.intent_params["task"], build if build in building else None))
  target = Containers().target(container.id)
  reachable = {"reachable": True, "unreachable": False}.get(Tailscale().ssh(container.worker_id))
  runtime = runtime_of(WorkerReports().latest(container.worker_id), container.id, target.record, utcnow(), reachable)
  expected = Authority(instance.id, instance.state_generation, container.id)
  asked = tuple(request.operation for request in queued)
  facts = ContainerFacts(expected, target, runtime, live, desired_hash, container.intent, asked)
  return ContainerState(decide_container(facts), target, runtime, live, available(facts), queued,
                        applied_build(target, expected), None if live == "restore" else restore_incident(target, expected),
                        acknowledgement_refusal(target, runtime, expected, container.intent, live, asked))


def container_reference(container: Container, state: ContainerState) -> dict:
  """The container as a list of containers shows it: its worker, its application and its decided state."""
  application = container.application
  return {
      "id": container.id,
      "worker": {"hostname": container.worker.hostname, "subdomain": container.worker.subdomain},
      "application": {
          "name": application.name,
          "label": application.label,
          "project": {"name": application.project.name, "label": application.project.label},
      },
      "view": asdict(state.view),
  }


def container_payload(container: Container, state: ContainerState, domains: list[dict],
                      build: dict | None = None) -> dict:
  """The container as its pages show it: its reference, the facts its state was decided from (its record as last read,
  its runtime, the operation running on it, whether it serves), the requests queued on it in
  their turn, its incomplete volume restore with why it may not be acknowledged now, the payloads of its domains, the
  command for a shell in it, and the build it runs."""
  return {
      **container_reference(container, state),
      "target": asdict(state.target),
      "runtime": asdict(state.runtime),
      "live": state.live,
      "available": state.available,
      "queued": [asdict(request) for request in state.queued],
      "restore_incident": state.restore_incident,
      "restore_acknowledgement_refusal": state.restore_acknowledgement_refusal,
      "domains": domains,
      "scope": placement_scope(container.worker_id, container.id),
      "shell_command": shell_command(container.worker_id, container.id),
      "build": build,
      "created_at": container.created_at,
      "updated_at": container.updated_at,
  }
