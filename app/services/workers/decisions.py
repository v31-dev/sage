"""A worker's status, decided from the facts its owners hold: whether its SSH server answers, whether its tunnel is
connected, how its setup went, what its newest report says, which of its tasks are queued or running, and whether its
removal was asked for."""
import ipaddress
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

import config
from services.containers.placement import runtime_name
from services.domains import discovery
from services.domains.config import domain_artifact_owner
from services.tailscale import Mismatch
from services.worker_reports import Received, is_current
from services.workers.rendering import PRIVATE_RANGES, REGISTRY_ROUTE, TRAEFIK_CONTAINER, TRAEFIK_FOLDERS
from utils.common import OPAQUE_ID

STATUSES = ("removing", "adding", "repairing", "rebooting", "checking", "broken", "offline", "not ready", "online")
SSH = ("unobserved", "reachable", "unreachable", "unknown")
# Cloudflare's tunnel statuses, with None while it is not known.
TUNNELS = (None, "healthy", "degraded", "down", "inactive")
SETUPS = (None, "succeeded", "failed", "refused")
TASKS = {"remove_worker": "removing", "add_worker": "adding", "repair_worker": "repairing", "reboot_worker": "rebooting"}
# The statuses between which a worker's observed changes are recorded in its history: what its tasks show is theirs,
# and checking says nothing is known yet.
OBSERVED = ("broken", "offline", "not ready", "online")
# Those in which Sage has no contact with the worker, each with a notice.
LOST = ("broken", "offline")


@dataclass(frozen=True)
class WorkerReport:
  """How much is known of the worker from its reports, and what the newest says of its stack and of Traefik: every
  service of its stack that does not run, essential or not, each service's status (`missing` when it is not listed),
  and how many containers it lists."""
  knowledge: str
  traefik_reachable: bool | None = None
  stack_down: tuple[str, ...] = ()
  stack: tuple[tuple[str, str], ...] = ()
  containers: int | None = None


@dataclass(frozen=True)
class WorkerFacts:
  """`ssh` is unknown while the Manager itself is cut off from the tailnet; `setup` is None until a setup has run
  since the Manager started, and refused when its machine is another Sage's or another worker's; `tunnel` is its
  tunnel's status, None while it is not known; `removing` is its row's removal mark; `set_up_as` is the worker its
  machine is set up as, when its setup was refused for that; `mismatch`
  is why its machine isn't in the tailnet under its name."""
  ssh: str
  setup: str | None
  report: WorkerReport
  tasks: frozenset[str] = frozenset()
  seconds_since_start: float = 0
  tunnel: str | None = None
  removing: bool = False
  set_up_as: str | None = None
  mismatch: Mismatch | None = None


@dataclass(frozen=True)
class WorkerView:
  status: str
  reason: str | None = None
  detail: str | None = None

  @property
  def ready(self) -> bool | None:
    """Whether its containers can be reached; None while that is not known yet."""
    return None if self.status == "checking" else self.status == "online"


def stack_services(builds: bool) -> list[str]:
  """The services of the stack expected on a worker, in the table's order: those for builds only where `builds` says
  it runs them."""
  return [name for name in config.WORKER_STACK_SERVICES if builds or name not in config.BUILD_STACK_SERVICES]


def split_stack(services: Sequence[str]) -> tuple[list[str], list[str]]:
  """The services of the worker's stack among `services`, in their order, split into the essential ones, whose
  readiness the worker depends on, and the others."""
  essential = [name for name in services if config.WORKER_STACK_SERVICES[name]]
  return essential, [name for name in services if name not in essential]


def report_of(received: Received | None, now: datetime, builds: bool) -> WorkerReport:
  """What the newest report says of the services of the stack expected on a worker that runs builds or not."""
  if received is None:
    return WorkerReport("unobserved")
  snapshot = received.snapshot
  stack = tuple((name, snapshot.containers[name].status if name in snapshot.containers else "missing")
                for name in stack_services(builds))
  return WorkerReport("known" if is_current(received.arrived_at, now) else "stale", snapshot.traefik_reachable,
                      tuple(name for name, status in stack if status != "running"), stack, len(snapshot.containers))


def connectivity(ssh: str, tunnel: str | None) -> str:
  """How the worker answers: reachable or unobserved as its SSH server says; offline when neither the tailnet nor its
  tunnel answers, or its SSH server does not answer and its tunnel is not known; tailnet_unreachable when only its
  tunnel is connected; unknown while the Manager is cut off from the tailnet and its tunnel is not known to be down."""
  if ssh in ("reachable", "unobserved"):
    return ssh
  if ssh == "unreachable":
    return "tailnet_unreachable" if tunnel in ("healthy", "degraded") else "offline"
  return "offline" if tunnel in ("down", "inactive") else "unknown"


def decide_worker(facts: WorkerFacts) -> WorkerView:
  """The status, in precedence order: its removal, a task under way, whether its machine is there under its name
  (broken when not, unless the Manager is cut off from the tailnet), how it answers (`connectivity`), how its setup
  went, then what its reports say, where only an essential service of its stack being down makes it not ready. A worker
  that has not reported yet is checking during REPORT_STARTUP_GRACE_SECONDS after the Manager starts and not ready after
  it: the grace never makes it ready."""
  if facts.removing:
    return WorkerView("removing")
  task = next((TASKS[name] for name in TASKS if name in facts.tasks), None)
  if task is not None:
    return WorkerView(task)
  if facts.mismatch is not None and facts.ssh != "unknown":
    return WorkerView("broken", facts.mismatch.reason, facts.mismatch.name)
  answers = connectivity(facts.ssh, facts.tunnel)
  if answers == "offline":
    return WorkerView("offline", "ssh_unreachable" if facts.tunnel is None else "unreachable")
  if answers == "tailnet_unreachable":
    return WorkerView("not ready", "tailnet_unreachable")
  if answers == "unknown":
    return WorkerView("checking", "manager_offline")
  if answers == "unobserved" or facts.setup is None:
    return WorkerView("checking", "unobserved")
  if facts.setup == "refused":
    return WorkerView("not ready", "owned_elsewhere" if facts.set_up_as is None else "other_worker", facts.set_up_as)
  if facts.setup == "failed":
    return WorkerView("not ready", "setup_failed")
  report = facts.report
  if report.knowledge == "unobserved":
    if facts.seconds_since_start < config.REPORT_STARTUP_GRACE_SECONDS:
      return WorkerView("checking", "unobserved")
    return WorkerView("not ready", "not_reporting")
  if report.knowledge == "stale":
    return WorkerView("not ready", "not_reporting")
  if essential_down := split_stack(report.stack_down)[0]:
    return WorkerView("not ready", "stack_down", ", ".join(essential_down))
  if report.traefik_reachable is not True:
    return WorkerView("not ready", "traefik_down" if report.traefik_reachable is False else "traefik_unchecked")
  return WorkerView("online")


def workable(ssh: str, setup: str | None, removing: bool = False) -> bool:
  """Whether Sage can act on the worker: its SSH server answers, it was set up since the Manager started and its
  removal was not asked for."""
  return ssh == "reachable" and setup == "succeeded" and not removing


def cloudflare_drift(tunnel_listed: bool, records: list[dict], wanted: dict[str, str]) -> tuple[str, ...]:
  """What of the worker's own artifacts in Cloudflare differs from what its setup writes: `tunnel` when its tunnel is
  not listed, `record` when its records (those of its comment in the zone) are not exactly `wanted`, name to address,
  as A records. Empty when both are right."""
  drifted = () if tunnel_listed else ("tunnel",)
  if len(records) != len(wanted) or not all(
          record.get("type") == "A" and record["name"] in wanted and record.get("content") == wanted[record["name"]]
          for record in records):
    drifted += ("record",)
  return drifted


def addressable(ssh: str, address: str | None) -> bool:
  """Whether the worker answers at an address in the tailnet."""
  return ssh == "reachable" and address is not None


def discovery_member(ssh: str, tunnel: str | None, setup: str | None, address: str | None,
                     seconds_since_start: float, removing: bool = False) -> bool | None:
  """Whether `discovery.int.<domain>` points at the worker: yes while it is reachable, set up
  and has an address; no once its removal was asked for, it is offline (`connectivity`) or its setup failed or was
  refused. None while that is
  left as it is: while the Manager is cut off from the tailnet or only the worker's tunnel answers, and otherwise (not
  observed, or not set up since the start) for UNKNOWN_HOLD_SECONDS after startup or platform restore, then no."""
  answers = connectivity(ssh, tunnel)
  if removing or answers == "offline" or setup in ("failed", "refused"):
    return False
  if workable(ssh, setup) and address:
    return True
  return None if answers in ("unknown", "tailnet_unreachable") or seconds_since_start < config.UNKNOWN_HOLD_SECONDS else False


# Why a worker set up but not ready gets its stack started: an essential service of it is down, Traefik does not answer,
# or it is silent (for longer than WORKER_STACK_SILENCE_SECONDS).
REPAIRED = ("stack_down", "traefik_down", "not_reporting")
CORRECTIONS = ("remove", "converge", "repair")


def correction(removing: bool, ssh: str, setup: str | None, address: str | None, setup_address: str | None,
               reason: str | None, ready: bool | None, stack_down: Sequence[str], silent_seconds: float,
               since_setup_failure: float | None, since_removal_failure: float | None, since_stack_repair: float | None,
               platform_tunnel: str | None = None, setup_platform_tunnel: str | None = None,
               subdomain: str | None = None, setup_subdomain: str | None = None,
               builds: bool | None = None, setup_builds: bool | None = None,
               edge_subnets: tuple[str, ...] | None = None,
               setup_edge_subnets: tuple[str, ...] | None = None) -> str | None:
  """What observation asks for the worker, one of CORRECTIONS or None, given the address, platform tunnel id,
  configuration and edge subnets its last setup applied, whether it is ready, the services of its stack its newest
  report lists as not running, the seconds since it last reported and since the Manager's last failed setup, failed
  removal and stack repair of it (None when none). A worker marked for removal is removed once its SSH server's answer
  is known, WORKER_SETUP_RETRY_SECONDS after a failed removal, and nothing else is done to it. Else an addressable
  worker is converged when not set up since the Manager started or since it came back, when its address, platform
  tunnel, subdomain, builds flag or observed edge subnets changed, or WORKER_SETUP_RETRY_SECONDS after a failed or
  refused setup; and a worker set up gets the stack repaired when it is not ready because of its stack, or is ready
  with a service of it not running, once per WORKER_STACK_REPAIR_COOLDOWN_SECONDS."""
  if removing:
    if ssh in ("reachable", "unreachable") and (
            since_removal_failure is None or since_removal_failure >= config.WORKER_SETUP_RETRY_SECONDS):
      return "remove"
    return None
  if not addressable(ssh, address):
    return None
  if (setup is None or setup_address != address
          or (platform_tunnel is not None and setup_platform_tunnel != platform_tunnel)
          or (subdomain is not None and setup_subdomain != subdomain)
          or (builds is not None and setup_builds != builds)
          or (setup == "succeeded" and edge_subnets is not None and setup_edge_subnets != edge_subnets)
          or (setup != "succeeded" and (since_setup_failure is None or since_setup_failure >= config.WORKER_SETUP_RETRY_SECONDS))):
    return "converge"
  if (setup == "succeeded"
          and ((reason in REPAIRED and (reason != "not_reporting" or silent_seconds > config.WORKER_STACK_SILENCE_SECONDS))
               or (ready and stack_down))
          and (since_stack_repair is None or since_stack_repair >= config.WORKER_STACK_REPAIR_COOLDOWN_SECONDS)):
    return "repair"
  return None


def repair_targets(stack_down: Sequence[str], reason: str | None, builds: bool) -> tuple[str, ...]:
  """Which stack repairs are due when `correction` asks for a repair: `stack` for non-build services (or an unreachable
  Traefik / silent worker), and `registry` for build-stack services on a build worker."""
  targets = []
  if any(service not in config.BUILD_STACK_SERVICES for service in stack_down) or reason in ("traefik_down", "not_reporting"):
    targets.append("stack")
  if builds and (any(service in config.BUILD_STACK_SERVICES for service in stack_down) or reason == "not_reporting"):
    targets.append("registry")
  return tuple(targets)


def reboot_outcome(baseline_boot_id: str, boot_id: str | None, ready: bool | None) -> str:
  """What a requested reboot has achieved: verified once the worker runs a new boot and is ready; old_boot while it
  still runs the one from before the request; not_ready on a new boot that is not ready; unknown while the boot
  could not be read."""
  if boot_id is None:
    return "unknown"
  if boot_id == baseline_boot_id:
    return "old_boot"
  return "verified" if ready is True else "not_ready"


def stray_traefik_files(listing: list[str], builds: bool) -> list[str]:
  """The entries of a listing of `TRAEFIK_FOLDERS` (`rendering.traefik_files_command`) in none of the forms this
  version writes there for a worker that runs builds or not: the stack's `config.yml`, the registry's route on a worker
  that runs builds, the certificates' `certs.yml` and `managed` folder, the Domains' routing files and the discovery
  files. What an older version or an earlier setup left, removed when the stack is written."""
  dynamic, certs = TRAEFIK_FOLDERS
  stack_files = ("config.yml", "certs.yml", *((REGISTRY_ROUTE,) if builds else ()))

  def stray(path: str) -> bool:
    folder, _, name = path.rpartition("/")
    if folder == certs:
      return name != "managed"
    return folder == dynamic and not (name in stack_files or domain_artifact_owner("file", name)
                                      or (name.startswith(discovery.PREFIX) and name.endswith(discovery.SUFFIX)))
  return sorted(path for path in (line.strip() for line in listing) if stray(path))


def edge_subnets(listing: list[str]) -> tuple[str, ...]:
  """The edge network's subnets from `rendering.edge_network_command`'s listing, in order; any other line (Docker's
  warnings) is left out. Raises when there is none."""
  subnets = []
  for line in listing:
    try:
      subnets.append(str(ipaddress.ip_network(line.strip())))
    except ValueError:
      continue
  if not subnets:
    raise ValueError("Docker listed no subnet for the edge network.")
  return tuple(subnets)


@dataclass(frozen=True)
class AppNetwork:
  """An application's network on a worker as Docker lists it: its name, its container's id, its subnets and the
  containers on it."""
  name: str
  container_id: str
  subnets: tuple[str, ...]
  members: frozenset[str]


def parse_networks(listing: list[str]) -> tuple[AppNetwork, ...]:
  """The applications' networks from a listing of a line per network: its name, its container's id, its subnets and
  its members, each list comma-separated. A line naming anything but Sage's network of its container, or a subnet
  that isn't one, is left out."""
  networks = []
  for line in listing:
    fields = line.split(" ", 3)
    if len(fields) < 3 or not re.fullmatch(OPAQUE_ID, fields[1]) or fields[0] != runtime_name(fields[1]):
      continue
    try:
      subnets = tuple(str(ipaddress.ip_network(subnet)) for subnet in fields[2].split(",") if subnet)
    except ValueError:
      continue
    members = frozenset(member for member in (fields[3] if len(fields) > 3 else "").strip().split(",") if member)
    networks.append(AppNetwork(fields[0], fields[1], subnets, members))
  return tuple(networks)


def traefik_network_changes(networks: tuple[AppNetwork, ...], containers: set[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
  """The applications' networks to attach Traefik to and those to remove, given the ids of the worker's containers in
  the database: Traefik joins the network of each of those containers, and a network of a container gone that only
  Traefik is on goes."""
  attach, remove = [], []
  for network in networks:
    if network.container_id in containers:
      if TRAEFIK_CONTAINER not in network.members:
        attach.append(network.name)
    elif network.members <= {TRAEFIK_CONTAINER}:
      remove.append(network.name)
  return tuple(attach), tuple(remove)


def parse_aliases(lines: list[str]) -> dict[str, frozenset[str]]:
  """Traefik's aliases on each of its networks, from a line per network: its name, then its aliases comma-separated."""
  aliases = {}
  for line in lines:
    network, _, names = line.strip().partition(" ")
    if network:
      aliases[network] = frozenset(name for name in names.split(",") if name)
  return aliases


def alias_changes(networks: tuple[AppNetwork, ...], wanted: dict[str, tuple[str, ...]],
                  current: dict[str, frozenset[str]]) -> tuple[str, ...]:
  """The applications' networks Traefik is on with other aliases than `wanted`, to attach again with those."""
  return tuple(network.name for network in networks if TRAEFIK_CONTAINER in network.members and network.name in wanted
               and frozenset(wanted[network.name]) != current.get(network.name, frozenset()))


def dns_exceptions(resolv_conf: list[str]) -> tuple[str, ...]:
  """The resolvers of the `# ExtServers:` line Docker writes in a container's `resolv.conf` that the firewall lets DNS
  reach: those in `rendering.PRIVATE_RANGES`, in order and once each. A `host(…)` entry needs none, since Docker
  forwards it from the host's own network. Raises when the line is missing or names anything but addresses."""
  for line in resolv_conf:
    if not line.startswith("# ExtServers:"):
      continue
    entries = line.removeprefix("# ExtServers:").strip()
    if not (entries.startswith("[") and entries.endswith("]")):
      raise ValueError(f"Docker's resolvers are not a list: {line}")
    private, found = [ipaddress.ip_network(network) for network in PRIVATE_RANGES], []
    for entry in entries[1:-1].split():
      if entry.startswith("host(") and entry.endswith(")"):
        continue
      address = ipaddress.ip_address(entry)
      if any(address in network for network in private) and str(address) not in found:
        found.append(str(address))
    return tuple(found)
  raise ValueError("Docker recorded no resolvers in the container's resolv.conf.")


@dataclass(frozen=True)
class WorkerOwner:
  """Whose a machine is, as its owner stamp says: the Sage that set it up, by its instance id and domain, which of its
  workers it is, and the ID in Tailscale it was set up under (each of the last two empty in a stamp without it)."""
  instance_id: str
  domain: str
  hostname: str
  node_id: str

  def stamp(self) -> str:
    return f"{self.instance_id} {self.domain} {self.hostname} {self.node_id}"


def worker_owner(revisions: dict) -> WorkerOwner | None:
  """Whose the machine is, from its owner stamp; None when it has none."""
  instance_id, domain, hostname, node_id = (*revisions.get("owner", "").split(" "), "", "", "")[:4]
  return WorkerOwner(instance_id, domain, hostname, node_id) if instance_id else None


@dataclass(frozen=True)
class ClaimRefusal:
  """Why a machine may not be set up as a worker, and the worker it is set up as when that is why."""
  reason: str
  set_up_as: str | None = None


def worker_claim_refusal(revisions: dict, instance_id: str, hostname: str, configured: set[str]) -> ClaimRefusal | None:
  """Why this Sage may not set the machine up as the worker `hostname`: its owner stamp names another instance, or
  another of the `configured` workers, whose data it holds. None when it is unowned, this worker's or a worker's that is
  no longer configured, or when its stamp names no worker."""
  owner = worker_owner(revisions)
  if owner is None:
    return None
  if owner.instance_id != instance_id:
    return ClaimRefusal(f"it is managed by another Sage ({owner.domain or 'unknown domain'})")
  if owner.hostname != hostname and owner.hostname in configured:
    return ClaimRefusal(f"it is set up as worker {owner.hostname}", owner.hostname)
  return None


def may_clean(revisions: dict, instance_id: str, hostname: str) -> bool:
  """Whether removing the worker `hostname` may clean its machine: its owner stamp names this Sage, and this worker or
  none."""
  owner = worker_owner(revisions)
  return owner is not None and owner.instance_id == instance_id and owner.hostname in ("", hostname)


def status_change(seen: str | None, status: str, ssh: str, prior_ssh: str | None) -> tuple[str | None, str | None, str | None]:
  """What the worker's history and notices say of its status, given the status it was last observed in (`seen`), its
  status now, and what its SSH server was found to be now and at its state before (None when it had none); with the
  status observed now. The history records `connectivity` when contact is lost (`LOST`), changes from one such
  status to another or is back, and `readiness` between not ready and online; a status that is not observed
  (`OBSERVED`) records nothing and keeps what was seen. The notice is `offline` when it goes offline, `broken` when it
  breaks, also as the first status seen, since it may have while Sage was down, and `back` when one last observed
  without contact is reachable again after a state that was not."""
  event = None
  if status in OBSERVED and seen is not None and seen != status:
    event = "connectivity" if seen in LOST or status in LOST else "readiness"
  if event is not None and status == "offline":
    notice = "offline"
  elif status == "broken" and seen != "broken":
    notice = "broken"
  elif seen in LOST and ssh == "reachable" and prior_ssh is not None and prior_ssh != "reachable":
    notice = "back"
  else:
    notice = None
  return event, notice, status if status in OBSERVED else seen
