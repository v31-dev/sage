from services.applications.updates import applications_changed
from services.db.models import Build, Worker
from services.db.writes import get, merged, save_changes, trim, write
from services.domains.updates import domain_changed, domains_changed
from services.updates import Updates, UpdateSource
from utils.errors import Conflict

WORKER_FIELDS = ("subdomain", "builds")


def refuse_known_machine(node_id: str | None):
  """Refuses a machine that is a worker already, under whatever name; each command that records one asks in its
  transaction."""
  if node_id is not None and (worker := Worker.get_or_none(Worker.node_id == node_id)) is not None:
    raise Conflict(f"This machine is already worker {worker.hostname}.")


def add_worker(hostname: str, subdomain: str | None, node_id: str | None = None) -> Worker:
  """Adds the worker, on the machine with that ID in Tailscale; the worker list is told."""
  hostname, subdomain = trim(hostname), trim(subdomain) or None
  if not hostname:
    raise ValueError("hostname is required.")
  if subdomain is None:
    raise ValueError("A worker without a subdomain is not allowed.")
  with write():
    if Worker.select().where(Worker.hostname == hostname).exists():
      raise Conflict(f"Worker {hostname} is already added.")
    refuse_known_machine(node_id)
    if Worker.select().where(Worker.subdomain == subdomain).exists():
      raise Conflict(f"A worker with subdomain {subdomain} already exists.")
    worker = Worker.create(hostname=hostname, subdomain=subdomain, node_id=node_id)
  Updates().changed(UpdateSource.WORKER_LIST)
  return worker


def record_machine(hostname: str, node_id: str):
  """Records the ID in Tailscale of the worker's machine, unless one is recorded already."""
  with write():
    worker = get(Worker, Worker.hostname == hostname)
    if worker.node_id is None:
      refuse_known_machine(node_id)
      worker.node_id = node_id
      worker.save()


def replace_machine(hostname: str, node_id: str):
  """Gives the worker another machine, by its ID in Tailscale; its pages are told."""
  with write():
    worker = get(Worker, Worker.hostname == hostname)
    if worker.removing:
      raise Conflict("A worker being removed can't be repaired.")
    refuse_known_machine(node_id)
    worker.node_id = node_id
    worker.save()
  Updates().changed(UpdateSource.WORKER_ENTRY, hostname)


def update_worker(hostname: str, fields: dict) -> set[str]:
  """Changes what is sent of its subdomain and whether it runs builds; the names of the fields it changed. Builds turned
  off take its builds' rows with them, since its registry goes. The worker's pages are told, and those of its internal
  and TCP names when its subdomain, which they are under, changed."""
  if "subdomain" in fields and not trim(fields["subdomain"]):
    raise ValueError("A worker without a subdomain is not allowed.")
  if "builds" in fields and not isinstance(fields["builds"], bool):
    raise ValueError("Builds are either on or off.")
  with write():
    worker = get(Worker, Worker.hostname == hostname)
    if worker.removing:
      raise Conflict("A worker being removed can't be changed.")
    config = merged(worker, fields, WORKER_FIELDS)
    if (config["subdomain"] != worker.subdomain
            and Worker.select().where((Worker.subdomain == config["subdomain"]) & (Worker.hostname != hostname)).exists()):
      raise Conflict(f"A worker with subdomain {config['subdomain']} already exists.")
    changed = save_changes(worker, config)
    affected = ({row.application_id for row in Build.select(Build.application).where(Build.worker == hostname)}
                if "builds" in changed and not worker.builds else set())
    forgotten = Build.delete().where(Build.worker == hostname).execute() if affected else 0
    domains = list(worker.domains) if "subdomain" in changed else None
  if changed:
    Updates().changed(UpdateSource.WORKER_LIST)
    Updates().changed(UpdateSource.WORKER_ENTRY, hostname)
  if forgotten:
    applications_changed(affected)
  if domains is not None:
    for domain in domains:
      domain_changed(domain)
    domains_changed()
  return changed


def removal_refusal(worker: Worker) -> str | None:
  """Why the worker can't be removed now: it has containers."""
  if worker.containers.exists():
    return "A worker with containers can't be removed."
  return None


def mark_removal(hostname: str):
  """Marks the worker for removal, refused while it has containers. Its pages are told."""
  with write():
    worker = get(Worker, Worker.hostname == hostname)
    refusal = removal_refusal(worker)
    if refusal is not None:
      raise Conflict(refusal)
    if worker.removing:
      return
    worker.removing = True
    worker.save()
  Updates().changed(UpdateSource.WORKER_LIST)
  Updates().changed(UpdateSource.WORKER_ENTRY, hostname)


def remove_worker(hostname: str):
  """Deletes the worker's row, once its removal (`mark_removal`) has cleaned up after it. Tells the applications whose
  builds went with its registry."""
  with write():
    worker = get(Worker, Worker.hostname == hostname)
    affected = {row.application_id for row in Build.select(Build.application).where(Build.worker == hostname)}
    worker.delete_instance()
  applications_changed(affected)
