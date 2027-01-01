"""Each Domain's state as its pages show it, worked out from the facts its owners hold, and what Sage knows of each
Domain's artifacts since the Manager started."""
from dataclasses import asdict, dataclass
from datetime import datetime

from services.base import Base
from services.db.models import Application, Domain, DomainCaller, Project
from services.domains.callers import worker_fingerprints
from services.domains.config import DomainConfig, address
from services.domains.decisions import DomainFacts, DomainView, RouteObservation, WorkerRoute, decide_domain
from services.domains.updates import domain_changed


class Domains(Base):
  """By Domain id: what was last seen of its file on each worker it was looked for on, whether its DNS records
  conformed for the fingerprint they were compared with, and any per-worker route or DNS write errors for a
  fingerprint. Nothing until a reconciliation, since none of it is stored."""

  def __init__(self):
    super().__init__()
    self._routes: dict[str, dict[str, RouteObservation]] = {}
    self._dns: dict[str, tuple[str, bool]] = {}
    self._route_errors: dict[str, dict[str, tuple[str, str]]] = {}
    self._dns_errors: dict[str, tuple[str, str]] = {}

  def route_error(self, domain_id: str, worker: str, expected: str | None) -> str | None:
    """The route write error recorded for `(domain_id, worker)` when it matches `expected`, else None."""
    if expected is None:
      return None
    with self.lock:
      entry = self._route_errors.get(domain_id, {}).get(worker)
    return entry[1] if entry is not None and entry[0] == expected else None

  def dns_error(self, domain_id: str, dns_hash: str) -> str | None:
    """The DNS write error recorded for `domain_id` when it matches `dns_hash`, else None."""
    with self.lock:
      entry = self._dns_errors.get(domain_id)
    return entry[1] if entry is not None and entry[0] == dns_hash else None

  def route(self, domain_id: str, worker: str | None) -> RouteObservation:
    """What was last seen of its file on `worker`; unobserved until it was looked for there."""
    with self.lock:
      return self._routes.get(domain_id, {}).get(worker, RouteObservation("unobserved"))

  def dns_conforms(self, domain_id: str, dns_hash: str) -> bool | None:
    with self.lock:
      seen = self._dns.get(domain_id)
    return seen[1] if seen is not None and seen[0] == dns_hash else None

  def record_route_error(self, domain: Domain, worker: str, fingerprint: str, error: str):
    with self.lock:
      errors = self._route_errors.setdefault(domain.id, {})
      changed = errors.get(worker) != (fingerprint, error)
      errors[worker] = (fingerprint, error)
    if changed:
      domain_changed(domain)

  def record_dns_error(self, domain: Domain, fingerprint: str, error: str):
    with self.lock:
      changed = self._dns_errors.get(domain.id) != (fingerprint, error)
      self._dns_errors[domain.id] = (fingerprint, error)
    if changed:
      domain_changed(domain)

  def record_route(self, domain: Domain, worker: str, observation: RouteObservation, *, clear_error: bool = False):
    with self.lock:
      routes = self._routes.setdefault(domain.id, {})
      changed = routes.get(worker) != observation
      routes[worker] = observation
      if clear_error and domain.id in self._route_errors:
        if self._route_errors[domain.id].pop(worker, None) is not None:
          changed = True
        if not self._route_errors[domain.id]:
          del self._route_errors[domain.id]
    if changed:
      domain_changed(domain)

  def record_dns(self, domain: Domain, fingerprint: str, conforms: bool):
    with self.lock:
      changed = self._dns.get(domain.id) != (fingerprint, conforms)
      self._dns[domain.id] = (fingerprint, conforms)
      if conforms and self._dns_errors.pop(domain.id, None) is not None:
        changed = True
    if changed:
      domain_changed(domain)

  def clear(self):
    """Drops what is held of every domain, as when the Manager starts: after a platform restore."""
    self.retain(())

  def retain(self, domain_ids):
    """Drops what is held of every domain but `domain_ids`, the rows there are."""
    kept = set(domain_ids)
    with self.lock:
      for held in (self._routes, self._dns, self._route_errors, self._dns_errors):
        for domain_id in held.keys() - kept:
          del held[domain_id]


@dataclass(frozen=True)
class DomainState:
  """The decided view with the configuration and the facts it was decided from."""
  view: DomainView
  config: DomainConfig
  facts: DomainFacts


def domain_state(config: DomainConfig, available: bool | None, ready: dict[str, bool | None],
                 networks: dict[str, dict[str, tuple[str, ...]] | None], address: str | None,
                 syncing_since: datetime | None, tunnel_down: bool = False) -> DomainState:
  """The domain's state now, given its configuration, whether its container serves, whether each worker it has a file on
  is ready, their applications' networks, its own worker's address, when a reconciliation for it was queued and whether
  the tunnel its name is reached through is down."""
  fingerprint = config.content_hash
  domains = Domains()
  routes = tuple(WorkerRoute(worker, expected, domains.route(config.domain_id, worker), ready.get(worker),
                             domains.route_error(config.domain_id, worker, expected))
                 for worker, expected in worker_fingerprints(config, networks, address).items())
  facts = DomainFacts(fingerprint, ready.get(config.worker), routes,
                      domains.dns_conforms(config.domain_id, config.dns_hash),
                      domains.dns_error(config.domain_id, config.dns_hash),
                      syncing_since, available, tunnel_down)
  return DomainState(decide_domain(facts), config, facts)


def domain_payload(domain: Domain, state: DomainState, base_domain: str) -> dict:
  """The domain as its pages show it: its configuration, its full name and how it is reached, the worker its route goes
  to, its container with its application, the applications allowed to call it, and its decided state."""
  container = domain.container
  application = container.application
  return {
      "id": domain.id,
      "name": domain.name,
      "type": domain.type,
      "port": domain.port,
      "service": domain.service,
      "pool": domain.pool,
      "cors_origins": domain.cors_origins,
      "host": state.config.host,
      "address": address(domain, base_domain),
      "worker": state.config.worker,
      "container": {
          "id": container.id,
          "worker": container.worker_id,
          "application": {
              "name": application.name,
              "label": application.label,
              "project": {"name": application.project.name, "label": application.project.label},
          },
      },
      "callers": [{"id": caller.id, "name": caller.name, "label": caller.label,
                   "project": {"name": caller.project.name, "label": caller.project.label}}
                  for caller in Application.select(Application, Project).join(DomainCaller).switch(Application).join(Project)
                  .where(DomainCaller.domain == domain.id).order_by(Project.name, Application.name)],
      "view": asdict(state.view),
      "created_at": domain.created_at,
      "updated_at": domain.updated_at,
  }
