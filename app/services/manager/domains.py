"""Domain routing reconciliation on each worker, global Cloudflare DNS reconciliation (domain CNAMEs, discovery DNS,
orphan cleanup and worker Cloudflare drift), and each Domain's state with what tells its pages that it changed."""
import asyncio
import logging
import shlex
from datetime import datetime

import config
from services.cloudflare import WORKER_RECORDS, Cloudflare, cloudflare_scope, taken_over
from services.containers.state import container_reference
from services.db.models import Application, Container, Domain, Project, Worker
from services.domains.callers import domain_file, worker_fingerprints
from services.domains.config import (DomainConfig, domain_artifact_name, domain_artifact_owner, parse_route_listing, remove_unreadable_command,
                                     routes_command)
from services.domains.decisions import RouteObservation, dns_conforms
from services.domains.state import Domains, DomainState, domain_payload, domain_state
from services.domains.updates import domain_changed
from services.notification import Notifications
from services.tailscale import Tailscale
from services.updates import Fact
from services.workers.decisions import cloudflare_drift, discovery_member
from services.workers.state import Workers, is_workable
from utils.cancel import check_cancelled
from utils.common import get_env, utcnow
from utils.executor import run_in_executor_with_context
from utils.logging import TaskFailed
from utils.queue import OnConflict
from values.headers import refers_to_env
from values.routing import unreadable

logger = logging.getLogger(__name__)


def capture(domain: Domain) -> DomainConfig:
  return DomainConfig.capture(domain, get_env("DOMAIN"))


class DomainsMixin:
  def domain_states(self, domains) -> dict[str, DomainState]:
    """The state of each of `domains` now, by id, their containers' and workers' states worked out once."""
    configs = {domain.id: capture(domain) for domain in domains}
    containers = self.container_states(Container.select().where(
        Container.id.in_({snapshot.container_id for snapshot in configs.values()})))
    hostnames = list({worker for snapshot in configs.values() for worker in snapshot.workers})
    workers = self.worker_states(hostnames)
    ready = {hostname: workers[hostname].view.ready for hostname in hostnames}
    networks = {hostname: Workers().networks(hostname) for hostname in hostnames}
    reconciling_workers, reconciling_dns = self._reconciling_tasks()
    cloudflare, states = Cloudflare(), {}
    for domain_id, snapshot in configs.items():
      address = Tailscale().address(snapshot.worker)
      expected = worker_fingerprints(snapshot, networks, address)
      candidates = []
      for hostname in snapshot.workers:
        if hostname in reconciling_workers:
          obs = Domains().route(domain_id, hostname)
          exp = expected.get(hostname)
          if not (obs.kind == "present" and exp is not None and obs.fingerprint == exp):
            candidates.append(reconciling_workers[hostname])
      if reconciling_dns is not None and Domains().dns_conforms(domain_id, snapshot.dns_hash) is not True:
        candidates.append(reconciling_dns)
      syncing_since = min(candidates) if candidates else None
      tunnel_down = snapshot.type == "public" and cloudflare.tunnel_down(cloudflare.worker_tunnel_name(snapshot.worker))
      states[domain_id] = domain_state(snapshot, containers[snapshot.container_id].available, ready, networks,
                                       address, syncing_since, tunnel_down)
    return states

  def domain_payloads(self, domains) -> list[dict]:
    """The payload of each of `domains`, in their order."""
    domains = list(domains)
    states = self.domain_states(domains)
    return [domain_payload(domain, states[domain.id], get_env("DOMAIN")) for domain in domains]

  def domains_page(self) -> dict:
    """Every domain's payload, by type and name, and every container one can be linked to, by application and worker,
    with its state."""
    containers = list(Container.select(Container, Application, Project, Worker).join(Application).join(Project)
                      .switch(Container).join(Worker).order_by(Project.name, Application.name, Container.worker))
    states = self.container_states(containers)
    return {"domains": self.domain_payloads(Domain.select().order_by(Domain.type, Domain.name)),
            "containers": [container_reference(container, states[container.id]) for container in containers]}

  def domains_queue_facts(self) -> list[Fact]:
    """Worker and DNS reconciliations queued or running: domains affected when one starts or ends are shown again."""
    previous = (frozenset(), False)

    def changed(current):
      nonlocal previous
      workers_changed = current[0] ^ previous[0]
      dns_changed = current[1] != previous[1]
      if dns_changed:
        for domain in Domain.select():
          domain_changed(domain)
      elif workers_changed:
        for domain in Domain.select():
          if workers_changed.intersection(capture(domain).workers):
            domain_changed(domain)
      previous = current

    def active():
      workers, dns = self._reconciling_tasks()
      return frozenset(workers), dns is not None

    return [Fact(active, on_change=changed)]

  def wake_routing(self):
    """Wakes all workable workers' control reconcilers and the global DNS reconciler."""
    self.request_worker_reconcile()
    self.request_dns_reconcile()

  def domain_created(self, domain_id: str):
    """After the domain's creation (its command): workers and DNS converge to it."""
    self.wake_routing()

  def domain_deleted(self):
    """After a domain's deletion (its command): workers and DNS withdraw what it left behind."""
    self.wake_routing()

  def domain_edited(self, domain_id: str):
    """After the domain's edit (its command): workers and DNS converge to its new configuration."""
    self.wake_routing()

  def application_edited(self, application_id: int, changed: set[str]):
    """After an application's edit changed these fields (its command): its routes are applied again when its response
    headers changed, or the env they refer to."""
    if "response_headers" in changed:
      self._wake_routes([application_id])
    elif "env" in changed:
      application = Application.get_or_none(Application.id == application_id)
      if application is not None and refers_to_env(application.response_headers):
        self._wake_routes([application_id])

  def env_edited(self, project: str | None = None):
    """After an edit of a project's env or the global one (`project` None): applies again the routes of the
    applications that can read it whose response headers refer to env values."""
    query = Application.select() if project is None else Application.select().where(Application.project == project)
    self._wake_routes([application.id for application in query if refers_to_env(application.response_headers)])

  def _wake_routes(self, application_ids: list[int]):
    """Wakes the workers with a routing file of the applications' HTTP domains: headers are part of no DNS record and
    TCP names send none."""
    if not application_ids:
      return
    domains = list(Domain.select().join(Container).where(
        Container.application.in_(application_ids) & (Domain.type != "tcp")))
    for hostname in sorted({worker for domain in domains for worker in capture(domain).workers}):
      self.request_worker_reconcile(hostname)

  async def _sync_worker_routes(self, hostname: str, subnets: dict[str, tuple[str, ...]] | None,
                                force: bool = False) -> tuple[list[str], list[str]]:
    """Lists `domain-*.yml` headers on `hostname` before reading `Domain` rows, removes obsolete files, writes drifted
    or missing routes for every Domain targeting `hostname`, and records route observations and errors. Returns
    `(worker_failures, route_failures)` so per-domain route write failures (already notified to `/domains`) do not emit
    a duplicate `/workers/<h>` notice. A file Traefik couldn't read, or whose headers' references can't be filled in, is
    never written: only its Domain is in error, its last file stays, and the pass itself hasn't failed."""
    home = config.WORKER_HOME_DIR
    dynamic = f"{home}/traefik/dynamic"
    worker_failures, route_failures = [], []
    try:
      _, lines = await Tailscale().exec_command(hostname, routes_command(dynamic), timeout=30, listing=True)
      listed = parse_route_listing(lines)
    except Exception as error:
      return [f"routing files could not be listed: {error or type(error).__name__}"], []

    domains = {domain.id: domain for domain in Domain.select()}
    configs = {domain_id: capture(domain) for domain_id, domain in domains.items()}
    try:
      await self.remove_obsolete_routes(hostname, listed, configs)
    except Exception as error:
      worker_failures.append(f"obsolete routing files could not be removed: {error or type(error).__name__}")

    written_count = 0
    for domain_id, snapshot in configs.items():
      if hostname not in snapshot.workers:
        continue
      domain = domains[domain_id]
      if subnets is None and any(caller[0] == hostname for caller in snapshot.callers):
        Domains().record_route(domain, hostname, RouteObservation("present", listed[domain_id])
                               if domain_id in listed else RouteObservation("absent"))
        continue
      rendered = domain_file(snapshot, hostname, subnets or {}, Tailscale().address(snapshot.worker))
      if rendered is None:
        Domains().record_route(domain, hostname, RouteObservation("present", listed[domain_id])
                               if domain_id in listed else RouteObservation("absent"))
        continue
      written, content = rendered
      refusal = snapshot.refusal if hostname == snapshot.worker else None
      if refusal is None and (found := unreadable(content)):
        refusal = f"its response headers or allowed origins contain {found!r}, which can't be sent"
      if refusal is not None:
        try:
          await self._refuse_route(domain, snapshot, hostname, written, refusal, domain_id in listed)
        except Exception as error:
          worker_failures.append(f"the routing file of {snapshot.host or domain.name}, which can stop Traefik from loading any "
                                 f"other, could not be removed: {error or type(error).__name__}")
        continue
      if force or listed.get(domain_id) != written:
        try:
          await Tailscale().sync_file(hostname, config.TEMPLATES_DIR / "worker/file", f"{dynamic}/{snapshot.filename}",
                                      {"CONTENT": content})
        except Exception as error:
          reason = str(error) or type(error).__name__
          Domains().record_route_error(domain, hostname, written, reason)
          Notifications().notify(f"Domain {snapshot.host or domain.name}: its routing could not be updated on {hostname}: {reason}",
                                 "error", "/domains", ("reconcile_worker", hostname, domain_id))
          route_failures.append(f"route {snapshot.host or domain.name}: {reason}")
          continue
        written_count += 1
      Domains().record_route(domain, hostname, RouteObservation("present", written), clear_error=True)
    logger.info(f"Routes on {hostname}: {written_count} file(s) written.")
    return worker_failures, route_failures

  async def _refuse_route(self, domain: Domain, snapshot: DomainConfig, hostname: str, fingerprint: str, reason: str,
                          present: bool):
    """Records and tells that the Domain's file can't be written, with why, and removes the one there if
    Traefik can't read it either, which would stop every other Domain's from being loaded. Raises when that fails."""
    name = snapshot.host or domain.name
    Domains().record_route(domain, hostname, RouteObservation("present" if present else "absent"))
    Domains().record_route_error(domain, hostname, fingerprint, reason)
    Notifications().notify(f"Domain {name}: its routing was not updated on {hostname}: {reason}.", "error", "/domains",
                           ("reconcile_worker", hostname, snapshot.domain_id))
    if present:
      _, lines = await Tailscale().exec_command(hostname, remove_unreadable_command(
          f"{config.WORKER_HOME_DIR}/traefik/dynamic/{snapshot.filename}"), timeout=30, listing=True)
      if "removed" in lines:
        Domains().record_route(domain, hostname, RouteObservation("absent"))
        logger.warning(f"Removed the routing file of {name} from {hostname}: Traefik can't read it.")

  def request_dns_reconcile(self, scheduled: bool = False):
    """Queues the global Cloudflare DNS reconciliation for domains, discovery and worker drift: the `scheduled` pass, or
    `apply_dns` for a change, which takes a waiting one's place and is never replaced by a pass."""
    self.add_task(task=self.reconcile_dns, name="reconcile_dns" if scheduled else "apply_dns", key=("reconcile_dns",),
                  scopes={cloudflare_scope()}, executor="main",
                  on_conflict=OnConflict.DEDUP if scheduled else OnConflict.REPLACE)

  async def reconcile_dns(self):
    """Lists the Cloudflare zone and tunnels once, removes orphaned domain DNS records, syncs drifted public domain
    CNAMEs, syncs discovery DNS records (`discovery.int.<domain>` and `discovery.<domain>`), removes a worker's record at
    a name that is another worker's now, and checks each workable worker for Cloudflare drift. Wakes worker reconciliation if any domain DNS changed."""
    cloudflare, failures = Cloudflare(), []
    subdomains = {worker.hostname: worker.subdomain
                  for worker in Worker.select(Worker.hostname, Worker.subdomain) if is_workable(worker.hostname)}
    zone, tunnels = await asyncio.gather(
        run_in_executor_with_context(cloudflare.get_dns_records),
        run_in_executor_with_context(cloudflare.tunnels),
        return_exceptions=True,
    )
    check_cancelled()
    for name, listed in (("the DNS zone", zone), ("the tunnels", tunnels)):
      if isinstance(listed, Exception):
        failures.append(f"{name} could not be listed: {listed}")

    domains = {domain.id: domain for domain in Domain.select()}
    configs = {domain_id: capture(domain) for domain_id, domain in domains.items()}
    for domain_id, snapshot in configs.items():
      domain = domains[domain_id]
      for hostname in snapshot.workers:
        if not is_workable(hostname):
          Domains().record_route(domain, hostname, RouteObservation("unreachable"))

    dns_changed = False
    if not isinstance(zone, Exception):
      current_zone = list(zone)
      orphaned = {record["comment"] for record in current_zone
                  if (owner := domain_artifact_owner("dns", record.get("comment") or "")) and owner not in configs}
      if orphaned:
        try:
          await run_in_executor_with_context(cloudflare.sync_dns_records, dict.fromkeys(orphaned, {}), zone=current_zone)
        except Exception as error:
          failures.append(f"the DNS records of deleted domains could not be removed: {error}")
        else:
          current_zone = [record for record in current_zone if record.get("comment") not in orphaned]

      if not isinstance(tunnels, Exception):
        wanted_by_domain: dict[str, dict[str, str]] = {}
        for domain_id, snapshot in configs.items():
          domain = domains[domain_id]
          try:
            wanted_by_domain[domain_id] = snapshot.dns_records(tunnels.get(cloudflare.worker_tunnel_name(snapshot.worker)))
          except ValueError as error:
            reason = str(error)
            Domains().record_dns_error(domain, snapshot.dns_hash, reason)
            Domains().record_dns(domain, snapshot.dns_hash, False)
            failures.append(f"{snapshot.host or domain.name}: {reason}")

        # Remove stale names from renamed or public->internal/tcp domains before creating/updating new names so reusing
        # a freed public name succeeds in a single pass.
        stale_failed: set[str] = set()
        for domain_id, wanted in wanted_by_domain.items():
          snapshot = configs[domain_id]
          existing = [record for record in current_zone if record.get("comment") == snapshot.dns_comment]
          stale = [record for record in existing if record["name"] not in wanted]
          if not stale:
            continue
          kept = {record["name"]: record["content"] for record in existing if record["name"] in wanted}
          try:
            await run_in_executor_with_context(cloudflare.sync_dns_records, {snapshot.dns_comment: kept},
                                               zone=current_zone, type="CNAME", proxied=True)
          except Exception as error:
            domain = domains[domain_id]
            reason = str(error) or type(error).__name__
            Domains().record_dns_error(domain, snapshot.dns_hash, reason)
            Domains().record_dns(domain, snapshot.dns_hash, False)
            failures.append(f"{snapshot.host or domain.name}: {reason}")
            stale_failed.add(domain_id)
          else:
            stale_names = {record["name"] for record in stale}
            current_zone = [record for record in current_zone
                            if not (record.get("comment") == snapshot.dns_comment and record["name"] in stale_names)]
            dns_changed = True

        for domain_id, wanted in wanted_by_domain.items():
          if domain_id in stale_failed:
            continue
          domain, snapshot = domains[domain_id], configs[domain_id]
          records = [record for record in current_zone if record.get("comment") == snapshot.dns_comment]
          was_conforms = Domains().dns_conforms(domain_id, snapshot.dns_hash)
          if dns_conforms(records, wanted):
            Domains().record_dns(domain, snapshot.dns_hash, True)
            if domain.service is not None and was_conforms is not True:
              dns_changed = True
          else:
            try:
              await run_in_executor_with_context(cloudflare.sync_dns_records, {snapshot.dns_comment: wanted},
                                                 zone=current_zone, type="CNAME", proxied=True)
            except Exception as error:
              reason = str(error) or type(error).__name__
              Domains().record_dns_error(domain, snapshot.dns_hash, reason)
              Domains().record_dns(domain, snapshot.dns_hash, False)
              failures.append(f"{snapshot.host or domain.name}: {reason}")
            else:
              current_zone = [record for record in current_zone if record.get("comment") != snapshot.dns_comment] + [
                  {"name": name, "content": content, "comment": snapshot.dns_comment, "type": "CNAME", "proxied": True}
                  for name, content in wanted.items()]
              Domains().record_dns(domain, snapshot.dns_hash, True)
              dns_changed = True

      since_start = (utcnow() - Workers().observing_since).total_seconds()
      members = {worker.hostname: discovery_member(Tailscale().ssh(worker.hostname),
                                                   cloudflare.tunnel(cloudflare.worker_tunnel_name(worker.hostname)),
                                                   Workers().setup(worker.hostname), Tailscale().address(worker.hostname),
                                                   since_start, worker.removing)
                 for worker in Worker.select(Worker.hostname, Worker.removing)}
      try:
        internal = {comment: {} for record in current_zone
                    if (comment := record.get("comment") or "").startswith("sage-discovery-")
                    and members.get(comment.removeprefix("sage-discovery-"), False) is False}
        internal.update({f"sage-discovery-{hostname}": {f"discovery.int.{cloudflare.domain}": Tailscale().address(hostname)}
                         for hostname, member in members.items() if member})
        await run_in_executor_with_context(cloudflare.sync_dns_records, internal, zone=current_zone, type="A", proxied=False)
        await run_in_executor_with_context(
            cloudflare.sync_dns_records,
            {"sage-tunnel": {f"discovery.{cloudflare.domain}": f"{cloudflare.get_tunnel_id()}.cfargotunnel.com"}},
            zone=current_zone, type="CNAME", proxied=True)
      except Exception as error:
        failures.append(f"service discovery DNS could not be updated: {error}")

      # The workers are read after the zone was listed, so that a record written for a newer subdomain isn't taken for one
      # of an older.
      names = {name: comment for worker in Worker.select(Worker.hostname, Worker.subdomain)
               for comment, records in cloudflare.worker_records(worker.hostname, worker.subdomain).items() for name in records}
      for record in taken_over(current_zone, names):
        try:
          await run_in_executor_with_context(cloudflare.delete_record, record)
        except Exception as error:
          failures.append(f"{record['name']} still leads to worker {record['comment'].removeprefix(WORKER_RECORDS)} too: {error}")
        else:
          current_zone.remove(record)

      if not isinstance(tunnels, Exception):
        for hostname, subdomain in subdomains.items():
          [(comment, wanted)] = cloudflare.worker_records(hostname, subdomain, Tailscale().address(hostname)).items()
          if drifted := cloudflare_drift(cloudflare.worker_tunnel_name(hostname) in tunnels,
                                         [record for record in current_zone if record.get("comment") == comment], wanted):
            logger.warning(f"Worker {hostname}: Cloudflare no longer has its {' and '.join(drifted)} as its setup wrote them; "
                           "setting it up again.")
            self.request_convergence(hostname)

    Domains().retain(configs.keys())
    if dns_changed:
      self.request_worker_reconcile()
    if failures:
      Notifications().notify("DNS reconciliation could not complete: " + "; ".join(failures), "error", "/domains",
                             ("reconcile_dns",))
      raise TaskFailed()
    logger.info(f"DNS reconciled for {len(configs)} domain(s).")

  async def remove_obsolete_routes(self, hostname: str, listed, configs: dict[str, DomainConfig]):
    """Removes, in one command, the Domains' files on the worker among `listed` (Domain ids) whose Domain is gone or has
    no file there: neither its own worker nor one with a container of an application it allows."""
    obsolete = sorted(domain_id for domain_id in listed if domain_id not in configs or hostname not in configs[domain_id].workers)
    if obsolete:
      await Tailscale().exec_command(hostname, "rm -f -- " + " ".join(
          shlex.quote(f"{config.WORKER_HOME_DIR}/traefik/dynamic/{domain_artifact_name('file', domain_id)}")
          for domain_id in obsolete), timeout=30)
      logger.info(f"Removed the routing files of {len(obsolete)} domain(s) gone or moved from {hostname}.")

  def _reconciling_tasks(self) -> tuple[dict[str, datetime], datetime | None]:
    """Queued or running worker reconciliations (hostname -> earliest queued_at) and DNS reconciliation (earliest
    queued_at, or None)."""
    snapshot = self.task_snapshot()
    workers: dict[str, datetime] = {}
    dns: datetime | None = None
    for task in (*snapshot["running"], *snapshot["queued"]):
      kind = task["key"][0]
      if kind == "reconcile_worker":
        hostname = task["key"][1]
        workers[hostname] = min(workers.get(hostname, task["queued_at"]), task["queued_at"])
      elif kind == "reconcile_dns":
        dns = task["queued_at"] if dns is None else min(dns, task["queued_at"])
    return workers, dns
