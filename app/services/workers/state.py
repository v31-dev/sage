"""Each worker's state as its pages show it, worked out from the facts its owners hold; the setup outcomes the
Manager's convergence leaves, the certificates the worker applied, and the stamps Sage keeps on the worker."""
import shlex
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

import config
from services.applications.updates import containers_changed
from services.base import Base
from services.certs import TEMPLATE_DIGEST, Certs
from services.cloudflare import Cloudflare
from services.db.models import Worker
from services.domains.updates import callers_observed
from services.tailscale import Tailscale, unclaimed
from services.updates import Updates, UpdateSource
from services.worker_reports import WorkerReports
from services.workers.decisions import WorkerFacts, WorkerReport, WorkerView, addressable, decide_worker, report_of, workable
from services.workers.rendering import applications_memory_mb
from utils.common import enter_dir_or_absent, utcnow


@dataclass(frozen=True)
class SetupRecord:
  """What a worker's last setup produced: its outcome and the mutable inputs it applied."""
  outcome: str
  address: str | None = None
  platform_tunnel: str | None = None
  subdomain: str | None = None
  builds: bool | None = None
  edge_subnets: tuple[str, ...] | None = None
  set_up_as: str | None = None


@dataclass(frozen=True)
class RestartCheck:
  docker_start: str
  checked_at: datetime
  required: bool | None


@dataclass(frozen=True)
class ConfigCopy:
  """The copy of the platform's configuration on a worker as the last pass left it: when it was taken (None for none), and why
  it isn't of the configuration as it is now (None when it is)."""
  taken_at: datetime | None
  error: str | None = None


@dataclass(frozen=True)
class KeptFolder:
  """A folder on a worker with the data of a container, or of one volume of a container, that Sage has no entry for and
  deletes only when asked, and what the Compose file there says, if anything: the application it was of, and where a
  volume was mounted, which is only there until the container's next Deploy."""
  container_id: str
  volume_id: str | None
  path: str
  application: str | None
  mount: str | None = None


class Workers(Base):
  """Each worker's setup outcome since the Manager started: succeeded, failed or refused (its machine is another Sage's
  or another worker's); None until a setup has run, and again once its SSH server stops answering, since it is set up
  again when it returns. And the stamps on the worker: one line each under `revisions/`, its owner
  (`<instance id> <domain> <hostname> <node id>`) and the fingerprint of the infrastructure applied. And the proofs of the certificates it applied, by role, from its `certs` stamp at its
  setup and from each distribution; none until one of them. And its applications' networks as its newest listing
  found them; none until one. And its edge network's subnets as its newest setup or repair saw them; none until one.
  And the copy of the platform's configuration there; none until a pass. And the folders kept there without an entry as
  the newest listing found them; None until one."""

  def __init__(self):
    super().__init__()
    self.observing_since = utcnow()
    self._restart_checks: dict[str, RestartCheck] = {}
    self._setups: dict[str, SetupRecord] = {}
    self._certificates: dict[str, dict[str, str]] = {}
    # By hostname: the newest listing of its applications' networks' subnets, by container id.
    self._networks: dict[str, dict[str, tuple[str, ...]]] = {}
    self._edge_subnets: dict[str, tuple[str, ...]] = {}
    self._config_copies: dict[str, ConfigCopy] = {}
    self._kept_folders: dict[str, tuple[KeptFolder, ...]] = {}

  async def read_revisions(self, hostname: str) -> dict[str, str]:
    """The worker's stamps by name; none when it has none yet."""
    # Only a successful parent listing can establish that a directory is missing.
    command = (f"set -e\n{enter_dir_or_absent(f'{config.WORKER_HOME_DIR}/revisions')}\n"
               'stamps=$(find . -mindepth 1 -maxdepth 1 -print)\n'
               'printf \'%s\\n\' "$stamps" | while IFS= read -r stamp; do\n'
               '  test -n "$stamp" || continue\n'
               '  value=$(cat "$stamp")\n'
               '  printf \'%s:%s\\n\' "$stamp" "$value"\n'
               'done')
    with unclaimed():
      _, lines = await Tailscale().exec_command(hostname, command, timeout=30, listing=True)
    revisions = {}
    for line in lines:
      path, separator, value = line.partition(":")
      name = path.rsplit("/", 1)[-1]
      if not separator or not value.strip() or name in revisions:
        raise ValueError(f"Invalid worker stamp: {name}")
      revisions[name] = value.strip()
    return revisions

  async def write_revision(self, hostname: str, name: str, value: str):
    await Tailscale().sync_file(hostname, config.TEMPLATES_DIR / "worker/file", f"{config.WORKER_HOME_DIR}/revisions/{name}",
                                {"CONTENT": value})

  async def clear_revision(self, hostname: str, name: str):
    """Removes a worker stamp before mutating the files it certifies."""
    await Tailscale().exec_command(hostname, f"rm -f -- {shlex.quote(f'{config.WORKER_HOME_DIR}/revisions/{name}')}", timeout=30)

  def restart_check(self, hostname: str, docker_start: str) -> RestartCheck | None:
    """A check belongs to one start of Docker, which includes the worker's boot id."""
    with self.lock:
      check = self._restart_checks.get(hostname)
    if check and check.docker_start == docker_start and utcnow() - check.checked_at < timedelta(hours=config.WORKER_RESTART_CHECK_HOURS):
      return check
    return None

  def record_restart_check(self, hostname: str, check: RestartCheck):
    with self.lock:
      self._restart_checks[hostname] = check

  def setup(self, hostname: str) -> str | None:
    with self.lock:
      return record.outcome if (record := self._setups.get(hostname)) is not None else None

  def setup_address(self, hostname: str) -> str | None:
    """The worker's address its last setup applied."""
    with self.lock:
      return record.address if (record := self._setups.get(hostname)) is not None else None

  def setup_platform_tunnel(self, hostname: str) -> str | None:
    """The platform tunnel id the worker's last setup applied."""
    with self.lock:
      return record.platform_tunnel if (record := self._setups.get(hostname)) is not None else None

  def setup_subdomain(self, hostname: str) -> str | None:
    """The worker's subdomain its last setup applied."""
    with self.lock:
      return record.subdomain if (record := self._setups.get(hostname)) is not None else None

  def setup_builds(self, hostname: str) -> bool | None:
    """Whether the worker ran builds as its last setup applied it."""
    with self.lock:
      return record.builds if (record := self._setups.get(hostname)) is not None else None

  def setup_edge_subnets(self, hostname: str) -> tuple[str, ...] | None:
    """The edge network's subnets the worker's last setup applied."""
    with self.lock:
      return record.edge_subnets if (record := self._setups.get(hostname)) is not None else None

  def set_up_as(self, hostname: str) -> str | None:
    """The worker its machine is set up as, when its last setup was refused for that."""
    with self.lock:
      return record.set_up_as if (record := self._setups.get(hostname)) is not None else None

  def record_setup(self, hostname: str, outcome: str | None, address: str | None = None,
                   platform_tunnel: str | None = None, subdomain: str | None = None,
                   builds: bool | None = None, edge_subnets: tuple[str, ...] | None = None, set_up_as: str | None = None):
    with self.lock:
      if outcome is None:
        self._setups.pop(hostname, None)
      else:
        self._setups[hostname] = SetupRecord(outcome, address, platform_tunnel, subdomain, builds,
                                             None if edge_subnets is None else tuple(edge_subnets), set_up_as)

  def edge_subnets(self, hostname: str) -> tuple[str, ...] | None:
    """The edge network's subnets as its newest setup or repair saw them; None until one."""
    with self.lock:
      return self._edge_subnets.get(hostname)

  def record_edge_subnets(self, hostname: str, subnets: tuple[str, ...]):
    with self.lock:
      self._edge_subnets[hostname] = tuple(subnets)

  def config_copy(self, hostname: str) -> ConfigCopy | None:
    with self.lock:
      return self._config_copies.get(hostname)

  def record_config_copy(self, hostname: str, copy: ConfigCopy):
    """Holds what the last pass left of the copy there, and tells the worker's page when it differs."""
    with self.lock:
      changed = self._config_copies.get(hostname) != copy
      self._config_copies[hostname] = copy
    if changed:
      Updates().changed(UpdateSource.WORKER_ENTRY, hostname)

  def kept_folders(self, hostname: str) -> tuple[KeptFolder, ...] | None:
    with self.lock:
      return self._kept_folders.get(hostname)

  def record_kept_folders(self, hostname: str, folders: tuple[KeptFolder, ...], held: tuple[KeptFolder, ...] | None):
    """Holds the folders a listing found, unless what was `held` as it began has changed since: it may have looked before a
    folder was deleted or its volume added back."""
    with self.lock:
      if self._kept_folders.get(hostname) != held:
        return
      self._kept_folders[hostname] = folders
    self._kept_folders_changed(hostname, held, folders)

  def drop_kept_folder(self, hostname: str, container_id: str, volume_id: str | None):
    """Drops a folder that is deleted, or whose volume is added back."""
    with self.lock:
      if (held := self._kept_folders.get(hostname)) is None:
        return
      left = tuple(folder for folder in held if (folder.container_id, folder.volume_id) != (container_id, volume_id))
      self._kept_folders[hostname] = left
    self._kept_folders_changed(hostname, held, left)

  def forget_kept_folders(self, hostname: str):
    """Drops what was found on the worker's earlier machine."""
    with self.lock:
      held = self._kept_folders.pop(hostname, None)
    self._kept_folders_changed(hostname, held, None)

  @staticmethod
  def _kept_folders_changed(hostname: str, before: tuple[KeptFolder, ...] | None, after: tuple[KeptFolder, ...] | None):
    """Tells the worker's page and those of the applications whose containers keep a volume when they differ."""
    if before != after:
      Updates().changed(UpdateSource.WORKER_ENTRY, hostname)
      containers_changed(folder.container_id for folder in set(before or ()) ^ set(after or ()))

  def ssh_observed(self, hostname: str, ssh: str, owned: bool = True):
    """Drops the worker's setup outcome once its SSH server stops answering (`unreachable`), since it is set up again
    when it returns, and a success once its machine isn't its own any more (`owned`), since its setup finds out why; any
    other answer keeps it."""
    if ssh == "unreachable" or (not owned and self.setup(hostname) == "succeeded"):
      self.record_setup(hostname, None)

  def certificates(self, hostname: str) -> dict[str, str] | None:
    with self.lock:
      return self._certificates.get(hostname)

  def record_certificates(self, hostname: str, proofs: dict[str, str]):
    with self.lock:
      self._certificates[hostname] = dict(proofs)

  def networks(self, hostname: str) -> dict[str, tuple[str, ...]] | None:
    """The subnets of each of the worker's applications' networks, by its container's id; None until a listing."""
    with self.lock:
      held = self._networks.get(hostname)
    return dict(held) if held is not None else None

  def record_networks(self, hostname: str, subnets: dict[str, tuple[str, ...]]):
    """Holds the latest listing of the worker's applications' networks; tells the pages of the Domains they concern
    when they changed."""
    with self.lock:
      held = self._networks.get(hostname)
      changed = held is None or held != subnets
      self._networks[hostname] = dict(subnets)
    if changed:
      callers_observed(hostname)

  def forget(self, hostname: str):
    """Drops what is held of the worker once it is removed."""
    with self.lock:
      self._setups.pop(hostname, None)
      self._certificates.pop(hostname, None)
      self._networks.pop(hostname, None)
      self._edge_subnets.pop(hostname, None)
      self._config_copies.pop(hostname, None)
      self._kept_folders.pop(hostname, None)
      self._restart_checks.pop(hostname, None)

  def retain(self, hostnames):
    """Drops what is held of every worker but `hostnames`, the rows there are."""
    kept = set(hostnames)
    with self.lock:
      for held in (self._setups, self._certificates, self._networks, self._edge_subnets, self._config_copies, self._kept_folders,
                   self._restart_checks):
        for hostname in held.keys() - kept:
          del held[hostname]

  def clear(self):
    """Drops what is held of every worker, as when the Manager starts: after a platform restore."""
    with self.lock:
      self.observing_since = utcnow()
      self._setups.clear()
      self._certificates.clear()
      self._networks.clear()
      self._edge_subnets.clear()
      self._config_copies.clear()
      self._kept_folders.clear()
      self._restart_checks.clear()


@dataclass(frozen=True)
class WorkerState:
  """The decided view with the facts it was decided from, the worker's address and path in the tailnet, its two
  certificates (`worker`, `discovery`): whether each covers the names it needs, whether the worker applied it, and its
  expiry and error; and its tunnel's health as known now (`Cloudflare.tunnel`). Certificates stay out of its readiness,
  and the tunnel decides only how it answers (`connectivity`)."""
  view: WorkerView
  ssh: str
  setup: str | None
  report: WorkerReport
  tasks: frozenset[str]
  address: str | None
  path: str | None
  certificates: dict
  tunnel: str | None
  removing: bool = False
  restart_required: bool | None = None

  @property
  def workable(self) -> bool:
    return workable(self.ssh, self.setup, self.removing)

  @property
  def addressable(self) -> bool:
    return addressable(self.ssh, self.address)


def sent_by_worker(hostname: str, node_id: str) -> bool:
  """Whether what arrived with that name and machine ID, as each setup has the worker's Telegraf and Vector send them, is
  from a configured worker's own machine."""
  try:
    worker = Worker.get_or_none(Worker.hostname == hostname)
  except ValueError:  # a name no worker can have
    return False
  return worker is not None and worker.node_id == node_id


def may_report(hostname: str, node_id: str) -> bool:
  """Whether the worker's report counts: from its own machine, and not while it is broken, since what a report says is
  acted on."""
  return sent_by_worker(hostname, node_id) and Tailscale().mismatch(hostname) is None


def is_workable(hostname: str) -> bool:
  """Whether Sage can act on the worker now (`workable`); not when it is no longer configured."""
  worker = Worker.get_or_none(Worker.hostname == hostname)
  return worker is not None and workable(Tailscale().ssh(hostname), Workers().setup(hostname), worker.removing)


def is_addressable(hostname: str) -> bool:
  """Whether the worker answers at an address in the tailnet now (`addressable`)."""
  return addressable(Tailscale().ssh(hostname), Tailscale().address(hostname))


def worker_state(hostname: str, subdomain: str, builds: bool, tasks: frozenset[str], removing: bool = False) -> WorkerState:
  """The worker's state now, given its subdomain, whether it runs builds, the worker tasks queued or running on it and
  its removal mark."""
  now = utcnow()
  ssh, setup = Tailscale().ssh(hostname), Workers().setup(hostname)
  tunnel = Cloudflare().tunnel(Cloudflare().worker_tunnel_name(hostname))
  received = WorkerReports().latest(hostname)
  report = report_of(received, now, builds)
  check = None
  if received and report.knowledge == "known" and received.snapshot.docker_start and workable(ssh, setup, removing):
    check = Workers().restart_check(hostname, received.snapshot.docker_start)
  view = decide_worker(WorkerFacts(ssh, setup, report, tasks, (now - WorkerReports().started).total_seconds(), tunnel,
                                   removing, Workers().set_up_as(hostname), Tailscale().mismatch(hostname)))
  address = Tailscale().address(hostname)
  return WorkerState(view, ssh, setup, report, tasks, address, Tailscale().path(address) if address else None,
                     Certs().worker_state(hostname, subdomain, Workers().certificates(hostname), TEMPLATE_DIGEST),
                     tunnel, removing, check.required if check else None)


def worker_payload(worker: Worker, state: WorkerState, tunnel_name: str, metrics: dict | None) -> dict:
  """The worker as its pages show it: its configuration, its decided state with the facts it was decided from (its SSH
  server, its setup, its report, the worker tasks under way), where it is in the tailnet, its certificates, its
  tunnel's health and name, and its newest minute of metrics."""
  return {
      "hostname": worker.hostname,
      "subdomain": worker.subdomain,
      "builds": worker.builds,
      "view": {**asdict(state.view), "ready": state.view.ready},
      "ssh": state.ssh,
      "setup": state.setup,
      "restart_required": state.restart_required,
      "report": asdict(state.report),
      "tasks": sorted(state.tasks),
      "address": state.address,
      "path": state.path,
      "certificates": state.certificates,
      "tunnel": state.tunnel,
      "tunnel_name": tunnel_name,
      "metrics": metrics,
      "memory": None if metrics is None or metrics.get("mem_total_mb") is None else {
          "total_mb": metrics["mem_total_mb"], "reserved_mb": config.WORKER_MEMORY_RESERVE_MB,
          "applications_mb": applications_memory_mb(metrics["mem_total_mb"])},
      "created_at": worker.created_at,
      "updated_at": worker.updated_at,
  }
