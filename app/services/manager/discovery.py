"""Discovery's publication: each worker's discovery files, from the Domains with a service and what their owners hold."""
import logging
import shlex

import config
from services.cloudflare import Cloudflare
from services.db.models import Domain, Worker
from services.domains.discovery import discovery_files, discovery_services, endpoint_availability, files_command, parse_file_listing
from services.tailscale import Tailscale
from services.workers.decisions import discovery_member
from services.workers.state import Workers
from utils.common import get_env, utcnow

logger = logging.getLogger(__name__)


class DiscoveryMixin:
  def check_discovery_holds(self):
    """Wakes worker or DNS reconciliation when any service Domain or worker newly crosses `UNKNOWN_HOLD_SECONDS`."""
    try:
      expired_domains, expired_members = self._expired_discovery_holds()
    except Exception:
      logger.exception("Failed to check discovery holds.")
      return
    prev_domains, prev_members = self._expired_holds
    next_domains, next_members = expired_domains, expired_members
    if expired_domains - prev_domains:
      try:
        self.request_worker_reconcile()
      except Exception:
        logger.exception("Failed to wake worker reconciliation after discovery hold expiry.")
        next_domains = prev_domains
    if expired_members - prev_members:
      try:
        self.request_dns_reconcile()
      except Exception:
        logger.exception("Failed to wake DNS reconciliation after discovery hold expiry.")
        next_members = prev_members
    self._expired_holds = (next_domains, next_members)

  def _expired_discovery_holds(self) -> tuple[frozenset[str], frozenset[str]]:
    now, since = utcnow(), Workers().observing_since
    domains = list(Domain.select().where(Domain.service.is_null(False)))
    states = self.domain_states(domains) if domains else {}
    expired_domains = frozenset(
        domain.id for domain in domains
        if (state := states[domain.id]).config.host is not None
        and endpoint_availability(state, state.facts.syncing_since or since, since) is None
        and endpoint_availability(state, now, since) is False)
    since_start, cloudflare = (now - since).total_seconds(), Cloudflare()
    expired_members = frozenset(
        worker.hostname for worker in Worker.select(Worker.hostname, Worker.removing)
        if discovery_member(Tailscale().ssh(worker.hostname), cloudflare.tunnel(cloudflare.worker_tunnel_name(worker.hostname)),
                            Workers().setup(worker.hostname), Tailscale().address(worker.hostname), 0, worker.removing) is None
        and discovery_member(Tailscale().ssh(worker.hostname), cloudflare.tunnel(cloudflare.worker_tunnel_name(worker.hostname)),
                             Workers().setup(worker.hostname), Tailscale().address(worker.hostname), since_start, worker.removing) is False)
    return expired_domains, expired_members

  async def _sync_worker_discovery(self, hostname: str, force: bool = False) -> str | None:
    """Writes each of the worker's discovery files whose first line does not name the fingerprint its service gives
    now (every one, forced), then removes those of services no Domain has. A name whose availability is not known yet
    keeps what the worker's file publishes for it (`discovery_services`). Returns an error message on failure, or None."""
    domains = list(Domain.select().where(Domain.service.is_null(False)))
    states = self.domain_states(domains)
    dynamic = f"{config.WORKER_HOME_DIR}/traefik/dynamic"
    try:
      _, lines = await Tailscale().exec_command(hostname, files_command(dynamic), timeout=30, listing=True)
      present = parse_file_listing(lines)
      files = discovery_files(discovery_services(
          ((domain, states[domain.id]) for domain in domains),
          {host: online for file in present.values() for host, online in file.online.items()}, utcnow(), Workers().observing_since),
          get_env("DOMAIN"))
      written = [name for name, (fingerprint, _) in files.items()
                 if force or name not in present or present[name].proof != fingerprint]
      for name in written:
        await Tailscale().sync_file(hostname, config.TEMPLATES_DIR / "worker/file", f"{dynamic}/{name}", {"CONTENT": files[name][1]})
      if stale := sorted(present.keys() - files.keys()):
        await Tailscale().exec_command(hostname, "rm -f -- " + " ".join(shlex.quote(f"{dynamic}/{name}") for name in stale), timeout=30)
    except Exception as error:
      return f"discovery: {error or type(error).__name__}"
    logger.info(f"Discovery on {hostname}: {len(written)} file(s) written, {len(stale)} removed.")
    return None
