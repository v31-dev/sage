"""Worker observation and each worker's state, with what tells its pages that it changed; the convergence of a
worker's stack with Sage and its repair; and adding, removing and rebooting a worker."""
import asyncio
import logging
import re
import shlex
from time import monotonic

from peewee import JOIN

import config
from services.certs import TEMPLATE_DIGEST, Certs
from services.cloudflare import Cloudflare
from services.containers.placement import networks_command, placement_scope, runtime_owner
from services.db.models import Application, Container, Domain, Instance, Project, Worker
from services.domains.callers import called_names, caller_aliases
from services.domains.config import parse_route_listing, routes_command
from services.domains.updates import domain_changed
from services.history import record_worker_event, worker_events
from services.metrics import Metrics
from services.notification import Notifications
from services.tailscale import CommandError, Tailscale, still_running
from services.updates import Fact, Updates, UpdateSource
from services.worker_reports import WorkerReports
from services.workers import commands
from services.workers.decisions import (TASKS, addressable, alias_changes, correction, dns_exceptions, edge_subnets, parse_aliases, parse_networks,
                                        reboot_outcome, split_stack, stack_services, status_change, stray_traefik_files, traefik_network_changes,
                                        worker_claim_refusal, worker_owner)
from services.workers.rendering import (DEFAULT_DNS_CONTAINER, FIREWALL_FILES, FIREWALL_UNIT, FIREWALL_UNIT_PATH, REGISTRY_DIR, TRAEFIK_CONTAINER,
                                        WORKER_UNIT, InfraInputs, applications_memory_mb, edge_network_command, firewall_fingerprint,
                                        infra_fingerprint, prune_command, remove_edge_network_command, render_firewall, render_infrastructure,
                                        stack_scope, tmp_cleanup_command, tmp_marker_command, traefik_files_command, worker_network_unit,
                                        worker_scope)
from services.workers.state import Workers, WorkerState, is_addressable, is_workable, worker_payload, worker_state
from utils.common import get_env, utcnow
from utils.errors import Conflict
from utils.executor import run_in_executor_with_context
from utils.logging import TaskFailed
from utils.queue import OnConflict

from .domains import capture
from .lifecycle import mark

logger = logging.getLogger(__name__)

# Why a reboot was not confirmed in time, by how far it got.
REBOOT_FAILURES = {"old_boot": "it did not restart", "not_ready": "it restarted but is not ready",
                   "unknown": "it did not answer"}


class WorkersMixin:
  def worker_states(self, hostnames: list[str] | None = None) -> dict[str, WorkerState]:
    """The state of each worker now (every configured one unless named), by hostname."""
    tasks = self._worker_tasks()
    workers = Worker.select(Worker.hostname, Worker.subdomain, Worker.builds, Worker.removing)
    if hostnames is not None:
      workers = workers.where(Worker.hostname.in_(hostnames))
    return {worker.hostname: worker_state(worker.hostname, worker.subdomain, worker.builds,
                                          frozenset(tasks.get(worker.hostname, ())), worker.removing)
            for worker in workers}

  def worker_list(self) -> list[dict]:
    """Every configured worker's payload, by hostname."""
    workers = list(Worker.select().order_by(Worker.hostname))
    states = self.worker_states([worker.hostname for worker in workers])
    return [worker_payload(worker, states[worker.hostname], Cloudflare().worker_tunnel_name(worker.hostname),
                           Metrics().newest(worker.hostname)) for worker in workers]

  def worker_page(self, hostname: str) -> dict:
    """The worker's payload with its containers' payloads, by application, and why it can't be removed now (None when
    it can); a LookupError when it is not configured."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None:
      raise LookupError("Worker not found.")
    containers = (Container.select(Container, Application, Project, Worker).join(Application).join(Project)
                  .switch(Container).join(Worker).where(Container.worker == hostname).order_by(Project.name, Application.name))
    return {**worker_payload(worker, self.worker_states([hostname])[hostname], Cloudflare().worker_tunnel_name(hostname),
                             Metrics().newest(hostname)),
            "containers": self.container_payloads(containers), "removal_refusal": commands.removal_refusal(worker),
            "registry": self.worker_registry(worker)}

  def worker_events(self, hostname: str, limit: int, after_id: int = 0) -> list[dict]:
    """The worker's newest `limit` events (after the event `after_id`, if given), each with its task's times, running
    and queued tasks included; a LookupError when it is not configured."""
    if Worker.get_or_none(Worker.hostname == hostname) is None:
      raise LookupError("Worker not found.")
    return worker_events(hostname, self._live_tasks(), limit, after_id)

  def worker_graphs(self, hostname: str, period: str) -> dict:
    """The graphs of a worker, or of the manager itself, over `period`: the host's series, each container's series with
    the name people know it by (a placement's application, a stack service's own name), and the host's size and
    address. A LookupError for any other host."""
    if hostname == get_env("TS_NAME"):
      ip = Tailscale().ip()
    elif Worker.get_or_none(Worker.hostname == hostname) is not None:
      ip = Tailscale().address(hostname)
    else:
      raise LookupError("Worker not found.")
    graphs = Metrics().query_period(hostname, period)
    names = [points[0]["name"] for points in graphs["containers"]]
    labels = {container.id: f"{container.application.project.label} / {container.application.label}"
              for container in Container.select(Container, Application, Project).join(Application).join(Project)
              .where(Container.id.in_({runtime_owner(name) for name in names} - {None}))}
    return {"host": graphs["host"], "meta": {**graphs["meta"], "ip": ip},
            "containers": [{"name": name, "label": labels.get(runtime_owner(name), name), "points": points}
                           for name, points in zip(names, graphs["containers"])]}

  def workers_queue_facts(self) -> list[Fact]:
    """The worker tasks queued or running: a worker whose task is queued, starts or ends is shown again."""
    previous = frozenset()

    def changed(current):
      nonlocal previous
      affected = {hostname for hostname, _ in current ^ previous}
      self._workers_changed(affected)
      previous = current

    return [Fact(lambda: frozenset((hostname, name) for hostname, names in self._worker_tasks().items() for name in names),
                 on_change=changed)]

  def workers_state_fact(self) -> Fact:
    """Every worker's state, checked at each observation and report: a worker whose state changed is shown again, with
    the domains routed to it when its readiness changed, a change of its observed status from the last one it was
    observed in (whatever it was checking in between) is recorded in its history (with a notice when it went offline), a
    notice is sent when one last observed offline answers again, and discovery is published again when a worker's
    readiness (its becoming known included), or those reachable and set up, changed."""
    previous, observed = {}, {}

    def changed(current):
      nonlocal previous
      affected = {hostname for hostname in current.keys() | previous.keys() if current.get(hostname) != previous.get(hostname)}
      for hostname in affected:
        prior, after = previous.get(hostname), current.get(hostname)
        if after is None:
          observed.pop(hostname, None)
          continue
        event, notice, seen = status_change(observed.get(hostname), after.view.status, after.ssh,
                                            prior.ssh if prior is not None else None)
        # The notice first: a repeat within its window is only logged, so a call that raises after it can run again.
        if notice == "offline":
          Notifications().notify(f"Worker {hostname} is offline.", "error", f"/workers/{hostname}", ("connectivity", hostname))
        elif notice == "back":
          Notifications().notify(f"Worker {hostname} is back online.", "success", f"/workers/{hostname}",
                                 ("connectivity", hostname))
        if event is not None:
          record_worker_event(hostname, event, "observed", reason={"status": after.view.status, "reason": after.view.reason})
        if seen is not None:
          observed[hostname] = seen
      readiness = {hostname for hostname in affected if hostname in previous and hostname in current
                   and previous[hostname].view.ready != current[hostname].view.ready}
      published = [({hostname: state.view.ready for hostname, state in states.items() if state.view.ready is not None},
                    {(hostname, state.address) for hostname, state in states.items()
                     if state.workable}) for states in (previous, current)]
      self._workers_changed(affected)
      for domain in Domain.select().join(Container, JOIN.LEFT_OUTER).where(
              Container.worker.in_(readiness) | Domain.namespace_worker.in_(readiness)):
        domain_changed(domain)
      if published[0] != published[1]:
        self.request_discovery()
      previous = current

    return Fact(self.worker_states, on_change=changed)

  def worker_reported(self, hostname: str):
    """A report from the worker arrived: its state may have changed."""
    self.worker_state.check()

  def request_worker_observation(self):
    """Queues the look at every worker's SSH server."""
    self.add_task(task=self.observe_workers, key=("observe_workers",), scopes=set(), executor="main", quiet=True)

  async def observe_workers(self):
    """Asks every configured worker's SSH server, tells the pages of the workers whose state changed, then asks for each
    worker's `correction`: its removal, its convergence or its stack's repair, and drops what is held of the workers no
    longer configured. A look that fails tells the pages of the workers whose state changed and fails."""
    hostnames = [worker.hostname for worker in Worker.select(Worker.hostname)]
    try:
      await Tailscale().observe_workers(hostnames)
    except Exception:
      self.worker_state.check()
      self.check_discovery_holds()
      raise
    for hostname in hostnames:
      Workers().ssh_observed(hostname, Tailscale().ssh(hostname))
    self.worker_state.check()
    self.check_discovery_holds()
    now, platform_tunnel = monotonic(), Cloudflare().get_tunnel_id(required=False)
    workers = {worker.hostname: worker for worker in Worker.select(Worker.hostname, Worker.subdomain, Worker.builds)}
    for hostname, state in self.worker_state.last.items():
      if (worker := workers.get(hostname)) is None:
        continue
      since_setup_failure, since_removal_failure, since_stack_repair = (
          None if (at := held.get(hostname)) is None else now - at
          for held in (self.setup_failures, self.removal_failures, self.stack_repairs))
      wanted = correction(removing=state.removing, ssh=state.ssh, setup=state.setup, address=state.address,
                          setup_address=Workers().setup_address(hostname), reason=state.view.reason,
                          ready=state.view.ready, stack_down=state.report.stack_down,
                          silent_seconds=WorkerReports().silent_for(hostname), since_setup_failure=since_setup_failure,
                          since_removal_failure=since_removal_failure, since_stack_repair=since_stack_repair,
                          platform_tunnel=platform_tunnel, setup_platform_tunnel=Workers().setup_platform_tunnel(hostname),
                          subdomain=worker.subdomain, setup_subdomain=Workers().setup_subdomain(hostname),
                          builds=worker.builds, setup_builds=Workers().setup_builds(hostname),
                          edge_subnets=Workers().edge_subnets(hostname),
                          setup_edge_subnets=Workers().setup_edge_subnets(hostname))
      if wanted == "remove":
        self.request_removal(hostname)
      elif wanted == "converge":
        self.request_convergence(hostname)
      elif wanted == "repair":
        self.stack_repairs[hostname] = now
        self.request_stack_repair(hostname)
    # Read again: a worker added during the look is kept, and what a write crossing a removal put back goes.
    configured = {worker.hostname for worker in Worker.select(Worker.hostname)}
    for held in (self.setup_failures, self.removal_failures, self.stack_repairs):
      for hostname in held.keys() - configured:
        held.pop(hostname, None)
    for owner in (Workers(), WorkerReports(), Metrics()):
      owner.retain(configured)
    await Tailscale().retain(configured)

  def request_resync(self, hostname: str) -> str:
    """Queues the worker's resync (`request_convergence` with `force`); a LookupError when it is not configured. The
    task's id."""
    if Worker.get_or_none(Worker.hostname == hostname) is None:
      raise LookupError("Worker not found.")
    return self.request_convergence(hostname, force=True)

  def request_convergence(self, hostname: str, force: bool = False, changed: bool = False) -> str | None:
    """Queues the convergence of the worker's stack with Sage; with `force` (the worker's resync), as a visible task
    of its own, its files are written and its stack restarted whatever its infra stamp says, and everything else Sage
    keeps on it is written again: its certificates, its Domains' routes and its discovery files. With `changed` (the
    worker's configuration changed), it runs after a convergence already running, which read the configuration before.
    The task's id, or None when refused."""
    return self.add_task(task=self.converge_worker, key=("converge_worker", hostname, *(("force",) if force else ())),
                         scopes={worker_scope(hostname)}, executor="main", params={"hostname": hostname, "force": force},
                         labels={"Worker": hostname}, on_conflict=OnConflict.REPLACE if changed else OnConflict.DEDUP).task_id

  async def converge_worker(self, hostname: str, force: bool = False):
    """Brings the worker's stack in line with Sage: claims it once what earlier stack starts, placements' runtime
    commands and builds left running there is stopped, removes the routing files there of Domains gone or bound
    to another worker, makes its tunnel and its `*.<subdomain>.int` record, and writes the stack's files and starts it
    when its infra stamp differs (or on force), else starts what is stopped; a service that is not essential and can't be
    started fails nothing, and is removed when the stack's files were written. It then installs the firewall of the
    applications' networks when its firewall stamp differs (or on force) and loads it, whatever the stamp says. It asks for the certificates' renewal when
    its own or the shared discovery certificate does not cover its names, else for their copy to it when it did not
    apply the current ones (its `certs` stamp), and once it is set up for the pass over the Domains' artifacts;
    forced, for its certificates, the routes of the Domains routed to it and its discovery files to be written again
    whatever their stamps say. Without builds, a former registry's storage is removed, best effort; with builds, once
    set up, the discovery of its builds is asked for. Another Sage's worker is refused and left alone."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    address = Tailscale().address(hostname)
    if worker is None or worker.removing or not addressable(Tailscale().ssh(hostname), address):
      logger.info(f"Worker {hostname} is not there to set up, or is being removed; nothing to do.")
      return
    home, cloudflare, platform_tunnel = config.WORKER_HOME_DIR, Cloudflare(), None
    try:
      revisions = await Workers().read_revisions(hostname)
      instance_id = Instance.get().id
      refusal = worker_claim_refusal(revisions, instance_id)
      if refusal is not None:
        if Workers().setup(hostname) != "refused":
          record_worker_event(hostname, "ownership", "rejected", reason={"refusal": refusal})
        logger.warning(f"Worker {hostname} is not set up: {refusal}.")
        Workers().record_setup(hostname, "refused", address, cloudflare.get_tunnel_id(required=False),
                               subdomain=worker.subdomain, builds=worker.builds)
        self.setup_failures[hostname] = monotonic()
        return
      await self.stop_worker_leftovers(hostname)
      if revisions.get("owner") != f"{instance_id} {cloudflare.domain}":
        await Workers().write_revision(hostname, "owner", f"{instance_id} {cloudflare.domain}")
        logger.info("Claimed for this Sage.")
      Workers().record_certificates(hostname, Certs.read_proofs(revisions.get("certs")))
      _, lines = await Tailscale().exec_command(hostname, routes_command(f"{home}/traefik/dynamic"), timeout=30, listing=True)
      await self.remove_obsolete_routes(hostname, parse_route_listing(lines), {domain.id: capture(domain) for domain in Domain.select()})
      tunnel = await run_in_executor_with_context(cloudflare.create_tunnel, cloudflare.worker_tunnel_name(hostname))
      await run_in_executor_with_context(cloudflare.sync_worker_records, hostname, worker.subdomain, address)
      _, networks = await Tailscale().exec_command(hostname, edge_network_command(), timeout=30)
      subnets = edge_subnets(networks)
      Workers().record_edge_subnets(hostname, subnets)
      platform_tunnel = cloudflare.get_tunnel_id()
      inputs = InfraInputs(hostname, address, Tailscale().ip(), cloudflare.domain, platform_tunnel, tunnel, config.VERSION,
                           config.REPORT_INTERVAL_SECONDS, subnets, worker.subdomain, worker.builds)
      fingerprint = infra_fingerprint(inputs)
      if force or revisions.get("infra") != fingerprint:
        logger.info(f"Its stack is out of date ({'forced' if force else 'changed'}): writing its files and restarting it.")
        record_worker_event(hostname, "infrastructure", "admitted", reason={"force": force})
        tunnel_token = (await run_in_executor_with_context(cloudflare.get_tunnel_token, tunnel)).token
        discovery_token = (await run_in_executor_with_context(cloudflare.get_tunnel_token, platform_tunnel)).token
        _, group = await Tailscale().exec_command(hostname, "stat -c %g /var/run/docker.sock", timeout=30, listing=True)
        await Workers().clear_revision(hostname, "infra")
        for file in render_infrastructure(inputs, tunnel_token, discovery_token, group[-1].strip(), home):
          await Tailscale().sync_file(hostname, config.TEMPLATES_DIR / "worker/file", f"{home}/{file.path}",
                                      {"CONTENT": file.content}, mode=file.mode)
        _, listing = await Tailscale().exec_command(hostname, traefik_files_command(home), timeout=30, listing=True)
        if stray := stray_traefik_files(listing, worker.builds):
          await Tailscale().exec_command(hostname, "rm -rf -- " + " ".join(shlex.quote(f"{home}/{path}") for path in stray),
                                         timeout=30)
          logger.info(f"Removed from {hostname} what this version doesn't write in Traefik's folders: {', '.join(stray)}.")
        compose = f"docker compose -f {home}/docker-compose.yml"
        essential, non_essential = split_stack(stack_services(worker.builds))
        await Tailscale().exec_command(
            hostname, f"{compose} up -d --wait --remove-orphans --quiet-pull --quiet-build {' '.join(essential)}",
            timeout=300, unit=WORKER_UNIT)
        # Each reads its configuration only when it starts.
        for service in ("traefik", "telegraf"):
          await Tailscale().exec_command(hostname, f"{compose} restart {service}", timeout=60, unit=WORKER_UNIT)
        failed = []
        try:
          await self._recreate(hostname, non_essential)
        except Exception as error:
          if still_running(error):
            raise
          logger.warning(f"Removing {', '.join(non_essential)}, which could not be started: {error}")
          await Tailscale().exec_command(hostname, f"{compose} rm -sf {' '.join(non_essential)}", timeout=60, unit=WORKER_UNIT)
          failed = non_essential
        await Workers().write_revision(hostname, "infra", fingerprint)
        record_worker_event(hostname, "infrastructure", "succeeded", reason={"failed": failed} if failed else None)
      else:
        logger.info("Its stack is up to date.")
        await self._start_stack(hostname, worker.builds)
      if not worker.builds:
        # Its registry is gone with its builds, which its rows went with; what it held is housekeeping.
        try:
          await Tailscale().exec_command(hostname, f"rm -rf {home}/{REGISTRY_DIR}", timeout=120, unit=WORKER_UNIT)
        except Exception as error:
          if still_running(error):
            raise
          logger.warning(f"The storage of its former registry could not be removed; its next setup tries again: {error}")
      await self._attach_traefik(hostname)
      _, resolv_conf = await Tailscale().exec_command(
          hostname, f"cat \"$(docker inspect -f '{{{{.ResolvConfPath}}}}' {DEFAULT_DNS_CONTAINER})\"", timeout=30, listing=True)
      firewall = render_firewall(dns_exceptions(resolv_conf), home)
      if force or revisions.get("firewall") != firewall_fingerprint(firewall):
        await Workers().clear_revision(hostname, "firewall")
        for file in firewall:
          await Tailscale().sync_file(hostname, config.TEMPLATES_DIR / "worker/file", f"{home}/{file.path}",
                                      {"CONTENT": file.content}, mode=file.mode)
        await Tailscale().exec_command(hostname, f"install -m 0644 {home}/{FIREWALL_FILES[1]} {FIREWALL_UNIT_PATH} "
                                       f"&& systemctl daemon-reload && systemctl enable --quiet {FIREWALL_UNIT}", timeout=30)
        await Workers().write_revision(hostname, "firewall", firewall_fingerprint(firewall))
        logger.info(f"Firewall installed ({'forced' if force else 'changed'}).")
      else:
        logger.info("Firewall up to date.")
      # Loaded again at every setup, so that a table deleted by hand comes back.
      await Tailscale().exec_command(hostname, f"systemctl restart {FIREWALL_UNIT}", timeout=30)
      _, total = await Tailscale().exec_command(hostname, "awk '/^MemTotal:/ {print $2}' /proc/meminfo", timeout=10, listing=True)
      await Tailscale().exec_command(hostname, f"systemctl set-property {config.APPLICATIONS_SLICE} "
                                     f"MemoryMax={applications_memory_mb(int(total[-1]) // 1024)}M", timeout=30)
      # Tailscale masquerades what it forwards from the tailnet, so Traefik would see the bridge's address as every
      # internal client.
      await Tailscale().exec_command(hostname, "tailscale set --snat-subnet-routes=false", timeout=30)
      certificates = Certs().worker_state(hostname, worker.subdomain, Workers().certificates(hostname), TEMPLATE_DIGEST).values()
      if not all(state["covered"] for state in certificates):
        logger.info("Its certificates don't cover its names: renewal requested.")
        self.request_certificate_renewal()
      elif not force and not all(state["synced"] for state in certificates):
        logger.info("Its certificates aren't copied yet: their copy requested.")
        self.request_certificate_distribution(hostname)
      moved = Workers().setup_address(hostname) != address
      Workers().record_setup(hostname, "succeeded", address, platform_tunnel, subdomain=worker.subdomain,
                             builds=worker.builds, edge_subnets=inputs.edge_subnets)
      self.setup_failures.pop(hostname, None)
      if worker.builds:
        self.request_build_discovery(hostname)
      if moved:
        logger.info("Its address changed: Traefik's networks on every worker follow.")
        self.request_traefik_networks()
      self.request_domain_reconciliation()
      if force:
        logger.info("Resync: its certificates, its Domains' routes and its discovery files are written again.")
        self.request_certificate_distribution(hostname, force=True)
        self.request_domain_applies(domain.id for domain in Domain.select(Domain.id).join(Container, JOIN.LEFT_OUTER).where(
            (Container.worker == hostname) | (Domain.namespace_worker == hostname)))
        self.request_discovery(hostname, force=True)
      logger.info(f"Set up at {address}.")
    except Exception as error:
      Workers().record_setup(hostname, "failed", address,
                             platform_tunnel if platform_tunnel is not None else cloudflare.get_tunnel_id(required=False),
                             subdomain=worker.subdomain, builds=worker.builds)
      self.setup_failures[hostname] = monotonic()
      record_worker_event(hostname, "infrastructure", "failed", reason={"error": str(error)})
      Notifications().notify(f"Worker {hostname} could not be set up: {error}", "error", f"/workers/{hostname}",
                             ("converge_worker", hostname))
      raise TaskFailed()
    finally:
      self.worker_state.check()

  def request_stack_repair(self, hostname: str):
    """Queues the start of whatever of the worker's stack is stopped. It holds the stack's own scope, so a deploy on the
    worker does not delay it; convergence and reboot, holding the whole worker, exclude it."""
    self.add_task(task=self.repair_worker_stack, key=("repair_worker_stack", hostname), scopes={stack_scope(hostname)},
                  executor="main", params={"hostname": hostname}, labels={"Worker": hostname})

  async def repair_worker_stack(self, hostname: str):
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None or not is_workable(hostname):
      logger.info(f"Worker {hostname} is not there to repair; nothing to do.")
      return
    await self.stop_leftovers(hostname)
    _, networks = await Tailscale().exec_command(hostname, edge_network_command(), timeout=30)
    subnets = edge_subnets(networks)
    Workers().record_edge_subnets(hostname, subnets)
    started, failed = await self._start_stack(hostname, worker.builds)
    if started or failed:
      record_worker_event(hostname, "repair", "succeeded", reason={"started": started, "failed": failed})
      outcome = "; ".join(f"{verb} {', '.join(names)}" for verb, names in (("restarted", started), ("could not restart", failed)) if names)
      Notifications().notify(f"Worker {hostname}: {outcome}.", "warning", f"/workers/{hostname}", ("repair_worker_stack", hostname))
    else:
      logger.info(f"Worker {hostname}'s stack has nothing to start.")
    self.request_traefik_networks(hostname)
    # Its new subnet is what Traefik must trust: the worker's setup writes that.
    if subnets != Workers().setup_edge_subnets(hostname):
      logger.info(f"Worker {hostname}'s edge network subnet changed; its setup follows.")
      self.request_convergence(hostname)

  def request_traefik_networks(self, hostname: str | None = None):
    """Queues the check of Traefik's attachment to the applications' networks on `hostname` or on every worker reachable
    and set up: a change to what a name allows, to its name or to a worker's address reaches the callers on every
    worker. It holds the stack's scope, as everything that recreates Traefik does, and none of a container's, so it
    waits for neither a deploy nor a delete; one requested while one runs follows it. What it can't change without a
    container's scope it requests as `attach_traefik_networks`."""
    hostnames = [hostname] if hostname is not None else [worker.hostname for worker in Worker.select(Worker.hostname)
                                                         if is_workable(worker.hostname)]
    for name in hostnames:
      self.add_task(task=self.sync_traefik_networks, key=("sync_traefik_networks", name), scopes={stack_scope(name)},
                    executor="main", params={"hostname": name}, labels={"Worker": name},
                    on_conflict=OnConflict.REPLACE)

  async def sync_traefik_networks(self, hostname: str):
    if not is_workable(hostname):
      logger.info(f"Worker {hostname} is not there to attach Traefik on; nothing to do.")
      return
    await self.stop_leftovers(hostname)
    if due := await self._attach_traefik(hostname, held=set()):
      logger.info(f"{len(due)} networks wait for their containers: their change is requested.")
      self.add_task(task=self.attach_traefik_networks, key=("attach_traefik_networks", hostname),
                    scopes={stack_scope(hostname), *(placement_scope(hostname, container_id) for container_id in due)},
                    executor="main", params={"hostname": hostname, "container_ids": sorted(due)}, labels={"Worker": hostname},
                    on_conflict=OnConflict.REPLACE)

  async def attach_traefik_networks(self, hostname: str, container_ids: list[str]):
    """Changes Traefik's attachment to the networks of `container_ids`, holding their scopes, so that no Deploy, Stop,
    Delete or orphan cleanup of theirs, and nothing their earlier work left running, runs Compose on a network while
    Traefik joins or removes it. Changes due on others since the check have it run again."""
    if not is_workable(hostname):
      logger.info(f"Worker {hostname} is not there to attach Traefik on; nothing to do.")
      return
    await self.stop_leftovers(hostname)
    for container_id in container_ids:
      await self.stop_leftovers(hostname, container_id)
    if await self._attach_traefik(hostname, held=set(container_ids)):
      self.request_traefik_networks(hostname)

  async def _attach_traefik(self, hostname: str, held: set[str] | None = None) -> set[str]:
    """Attaches Traefik to the network of each of the worker's containers in `held` (each one when None), under the
    names that application may call, attaches it again where those names changed, and removes the networks of
    containers gone in `held` (each one when None), which their Compose project leaves while Traefik is on them. A
    network that went meanwhile is not a failure. The ids of the containers outside `held` whose networks it left
    unchanged."""
    listed_at = utcnow()
    _, listing = await Tailscale().exec_command(hostname, networks_command(), timeout=30, listing=True)
    applications = {container.id: container.application_id
                    for container in Container.select(Container.id, Container.application).where(Container.worker == hostname)}
    networks = parse_networks(listing)
    Workers().record_networks(hostname, {network.container_id: network.subnets for network in networks}, listed_at)
    owners = {network.name: applications[network.container_id] for network in networks if network.container_id in applications}
    names = called_names(get_env("DOMAIN"))
    addresses = {name.worker: Tailscale().address(name.worker) for name in names}

    aliases = caller_aliases(names, hostname, owners, addresses)
    attach, remove = traefik_network_changes(networks, set(applications))
    current = {}
    if any(TRAEFIK_CONTAINER in network.members for network in networks):
      _, lines = await Tailscale().exec_command(
          hostname, f"docker inspect -f '{{{{range $name, $network := .NetworkSettings.Networks}}}}{{{{$name}}}} "
          f"{{{{join $network.Aliases \",\"}}}}{{{{println}}}}{{{{end}}}}' {TRAEFIK_CONTAINER}", timeout=30, listing=True)
      current = parse_aliases(lines)
    again = alias_changes(networks, aliases, current)
    containers = {network.name: network.container_id for network in networks}
    due = {containers[name] for name in (*attach, *again, *remove) if held is not None and containers[name] not in held}
    attach = [name for name in attach if containers[name] not in due]
    again = [name for name in again if containers[name] not in due]
    remove = [name for name in remove if containers[name] not in due]
    gone = "! docker network inspect {} >/dev/null 2>&1"

    def connect(name):
      return " ".join(["docker network connect", *(f"--alias {shlex.quote(alias)}" for alias in aliases.get(name, ())),
                       name, TRAEFIK_CONTAINER])

    changes = [(containers[name], f"{{ {connect(name)} || {gone.format(name)}; }}") for name in attach] + [
        (containers[name], f"{{ docker network disconnect {name} {TRAEFIK_CONTAINER} && {connect(name)} || {gone.format(name)}; }}")
        for name in again] + [
        (containers[name], f"{{ docker network disconnect -f {name} {TRAEFIK_CONTAINER} 2>/dev/null; "
         f"docker network rm {name} >/dev/null 2>&1 || {gone.format(name)}; }}") for name in remove]
    for container_id, command in changes:
      await Tailscale().exec_command(hostname, command, timeout=60, unit=worker_network_unit(container_id))
    if changes:
      logger.info(f"Traefik on {hostname} is attached to {len(attach)} more networks and again to {len(again)} whose "
                  f"names changed; {len(remove)} unused ones removed.")
    elif not due:
      logger.info("Traefik's networks need no change.")
    return due

  def request_worker_tmp_cleanup(self):
    """Queues, for each worker reachable and set up, the removal of what its temp folder (`WORKER_TMP_DIR`) held when
    the cleanup started, once what earlier worker, placement and build commands left running is stopped. It holds the
    whole worker, so no work of this Sage writes there meanwhile; it creates its timestamp marker before launching the
    `sage-worker` cleanup unit, which a lost connection stops before its task ends so later work is left alone — unless
    that stop can't be confirmed, which fails the task as possibly still running (bounded by its 120 + 5 s timeout)."""
    for worker in Worker.select(Worker.hostname):
      if is_workable(worker.hostname):
        self.add_task(task=self.cleanup_worker_tmp, key=("cleanup_worker_tmp", worker.hostname),
                      scopes={worker_scope(worker.hostname)}, executor="main", params={"hostname": worker.hostname},
                      labels={"Worker": worker.hostname})

  async def cleanup_worker_tmp(self, hostname: str):
    if not is_workable(hostname):
      logger.info(f"Worker {hostname} is not there to clean up; nothing to do.")
      return
    try:
      await self.stop_worker_leftovers(hostname)
      tmp_dir = config.WORKER_TMP_DIR.rstrip("/")
      _, lines = await Tailscale().exec_command(hostname, tmp_marker_command(tmp_dir), timeout=30)
      marker = lines[-1].strip() if lines else ""
      if not re.fullmatch(rf"{re.escape(tmp_dir)}/\.sage-tmp-cleanup\.[A-Za-z0-9]+", marker):
        raise CommandError(f"Unexpected temp marker on {hostname}: {lines}")
      await Tailscale().exec_command(
          hostname, tmp_cleanup_command(tmp_dir, marker),
          timeout=120, unit=WORKER_UNIT)
    except Exception as error:
      record_worker_event(hostname, "tmp_cleanup", "failed", reason={"error": str(error)})
      raise
    record_worker_event(hostname, "tmp_cleanup", "succeeded")
    logger.info("Temp folder cleaned.")

  def request_worker_prune(self):
    """Queues, for each worker reachable and set up, the removal of the images no container uses and the build cache,
    those older than `WORKER_PRUNE_AFTER_HOURS`, once what earlier worker, placement and build commands left running is
    stopped. It holds the whole worker, so no Deploy pulls an image there meanwhile, and runs as a `sage-worker` unit,
    which a lost connection stops before its task ends."""
    for worker in Worker.select(Worker.hostname):
      if is_workable(worker.hostname):
        self.add_task(task=self.prune_worker, key=("prune_worker", worker.hostname), scopes={worker_scope(worker.hostname)},
                      executor="main", params={"hostname": worker.hostname}, labels={"Worker": worker.hostname})

  async def prune_worker(self, hostname: str):
    if not is_workable(hostname):
      logger.info(f"Worker {hostname} is not there to prune; nothing to do.")
      return
    try:
      await self.stop_worker_leftovers(hostname)
      _, lines = await Tailscale().exec_command(hostname, prune_command(config.WORKER_PRUNE_AFTER_HOURS),
                                                timeout=config.WORKER_PRUNE_TIMEOUT_SECONDS, unit=WORKER_UNIT, listing=True)
    except Exception as error:
      record_worker_event(hostname, "prune", "failed", reason={"error": str(error)})
      raise
    reclaimed = [" ".join(line.split()) for line in lines if line.strip().startswith("Total")]
    summary = "; ".join(reclaimed) or "nothing reclaimed"
    record_worker_event(hostname, "prune", "succeeded", reason={"reclaimed": summary})
    logger.info(f"Images and build cache pruned: {summary}.")

  def request_add_worker(self, host: str | None, subdomain: str | None) -> tuple[str, str]:
    """Adds the machine the tailnet listed at the last observation (`Tailscale.listed_peers`) with that hostname (any
    case) or Tailscale IP as a worker, named by its hostname in lowercase, with its subdomain: its row now, then a
    queued add that sets it up. Its hostname and the task's id. Refused while that listing isn't known."""
    host = str(host or "").strip()
    machines = Tailscale().listed_peers() if host else {}
    if machines is None:
      raise Conflict("The tailnet's machines aren't known yet.")
    query = host.lower()
    hostname = next((name for name, ip in machines.items() if query in (name, ip)), None)
    if hostname is None:
      raise LookupError(f"No machine with hostname or IP '{host}' in the tailnet.")
    if hostname == get_env("TS_NAME").lower():
      raise Conflict("A worker with the manager's name is not allowed.")
    commands.add_worker(hostname, subdomain)
    return hostname, self.add_task(task=self.add_worker, key=("add_worker", hostname), scopes={worker_scope(hostname)},
                                   executor="main", params={"hostname": hostname}, labels={"Worker": hostname}).task_id

  async def add_worker(self, hostname: str):
    """Sets a worker just added up: its first convergence is part of the add. A worker whose first setup fails stays,
    and is set up again as any other is."""
    if Worker.get_or_none(Worker.hostname == hostname) is None:
      logger.info(f"Worker {hostname} was removed before it was set up; nothing to do.")
      return
    record_worker_event(hostname, "add", "admitted")
    await Tailscale().observe_worker(hostname)
    try:
      await self.converge_worker(hostname)
    except TaskFailed:
      record_worker_event(hostname, "add", "failed", reason={"setup": "failed"})
      raise
    if Workers().setup(hostname) != "succeeded":
      record_worker_event(hostname, "add", "failed", reason={"setup": Workers().setup(hostname) or "not reached"})
      Notifications().notify(f"Worker {hostname} is added but not set up: "
                             f"{'it belongs to another Sage' if Workers().setup(hostname) == 'refused' else 'it does not answer'}.",
                             "error", f"/workers/{hostname}", ("add_worker", hostname))
      raise TaskFailed()
    record_worker_event(hostname, "add", "succeeded")
    Notifications().notify(f"Worker {hostname} added.", "success", f"/workers/{hostname}", ("add_worker", hostname))

  def request_remove_worker(self, hostname: str) -> str:
    """Marks the worker for removal and queues it; refused while it has containers or internal domains. The task's
    id."""
    commands.mark_removal(hostname)
    return self.request_removal(hostname)

  def request_removal(self, hostname: str) -> str:
    """Queues the removal of a worker marked for it: the user's request, or observation's after a restart or a failure.
    The task's id."""
    return self.add_task(task=self.remove_worker, key=("remove_worker", hostname), scopes={worker_scope(hostname)},
                         executor="main", params={"hostname": hostname}, labels={"Worker": hostname}).task_id

  async def remove_worker(self, hostname: str):
    """Removes the worker marked for removal: when it answers and is this Sage's, its stack, its firewall and Sage's
    files on it; then its DNS records and its tunnel; then its row and what the sources hold of it. One that does not
    answer is removed from Sage only, and the VM has to be cleaned up by hand. A Cloudflare failure keeps it marked,
    and only the first of a run of them is noticed."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None or not worker.removing:
      logger.info(f"Worker {hostname} is already removed; nothing to do.")
      return
    record_worker_event(hostname, "remove", "admitted")
    home, cleaned, left = config.WORKER_HOME_DIR, False, []
    if await Tailscale().reachable(hostname):
      try:
        owner = worker_owner(await Workers().read_revisions(hostname))
        if owner is not None and owner[0] == Instance.get().id:
          await self.stop_worker_leftovers(hostname)
          await Tailscale().exec_command(
              hostname, f"docker compose -f {home}/docker-compose.yml down --remove-orphans && {remove_edge_network_command()} "
              f"&& (! test -e {FIREWALL_UNIT_PATH} || systemctl disable --now --quiet {FIREWALL_UNIT}) "
              f"&& rm -f {FIREWALL_UNIT_PATH} && systemctl daemon-reload && rm -rf {home} "
              f"&& systemctl revert {config.APPLICATIONS_SLICE} && tailscale set --snat-subnet-routes=true", timeout=120,
              unit=WORKER_UNIT)
          cleaned = True
          logger.info("Stopped its stack and removed Sage's files.")
        else:
          logger.info("Its files aren't this Sage's: left alone.")
      except Exception as error:
        left.append(f"Sage's services on it could not be stopped ({error}): stop them and remove Sage's files by hand")
    else:
      left.append("it does not answer: anything on the VM, including the VM itself, has to be removed by hand")
    cloudflare = Cloudflare()
    try:
      await run_in_executor_with_context(cloudflare.sync_worker_records, hostname)
      await run_in_executor_with_context(cloudflare.delete_tunnel, cloudflare.worker_tunnel_name(hostname))
    except Exception as error:
      if hostname in self.removal_failures:
        logger.error(f"Worker {hostname} is still not removed: its Cloudflare settings could not be deleted ({error}).")
      else:
        record_worker_event(hostname, "remove", "failed", reason={"error": str(error)})
        Notifications().notify(f"Worker {hostname} is not removed yet: its Cloudflare settings could not be deleted "
                               f"({error}). Sage tries again in a few minutes.", "error", f"/workers/{hostname}",
                               ("remove_worker", hostname))
      self.removal_failures[hostname] = monotonic()
      raise TaskFailed()
    commands.remove_worker(hostname)
    Workers().forget(hostname)
    WorkerReports().forget(hostname)
    Metrics().forget(hostname)
    await Tailscale().forget(hostname)
    for held in (self.setup_failures, self.stack_repairs, self.removal_failures):
      held.pop(hostname, None)
    record_worker_event(hostname, "remove", "succeeded", reason={"cleaned": cleaned})
    self.request_certificate_renewal()
    if left:
      Notifications().notify(f"Worker {hostname} is removed from Sage, but " + "; ".join(left) + ".", "warning", "/workers",
                             ("remove_worker", hostname))
    else:
      Notifications().notify(f"Worker {hostname} removed.", "success", "/workers", ("remove_worker", hostname))
    self.worker_state.check()

  def request_reboot(self, hostname: str) -> str:
    """Queues the worker's reboot; refused while it is being removed. The task's id."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None:
      raise LookupError("Worker not found.")
    if worker.removing:
      raise Conflict("A worker being removed can't be restarted.")
    return self.add_task(task=self.reboot_worker, key=("reboot_worker", hostname), scopes={worker_scope(hostname)},
                         executor="main", params={"hostname": hostname}, labels={"Worker": hostname}).task_id

  async def reboot_worker(self, hostname: str):
    """Reboots the worker and waits, holding it, until a new boot of it is set up again and ready on a report that arrived
    after that boot was seen: verified, or failed once WORKER_REBOOT_LIMIT_SECONDS have passed, saying how far it got
    (old_boot, not_ready, unknown). A later return is ordinary observation."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None:
      return
    if not is_workable(hostname):
      record_worker_event(hostname, "reboot", "rejected", reason={"ssh": Tailscale().ssh(hostname), "setup": Workers().setup(hostname)})
      Notifications().notify(f"Worker {hostname} can't be restarted: it isn't online.", "error",
                             f"/workers/{hostname}", ("reboot_worker", hostname))
      raise TaskFailed()
    baseline = await self._boot_id(hostname)
    record_worker_event(hostname, "reboot", "admitted", reason={"boot_id": baseline})
    for container in list(worker.containers):
      await mark(container, "Worker rebooted by Sage")
    logger.info(f"Rebooting (boot id {baseline}).")
    await Tailscale().exec_command(hostname, "(sleep 2 && reboot) </dev/null >/dev/null 2>&1 &", timeout=30)
    Workers().record_setup(hostname, None)
    deadline, outcome, booted_at = monotonic() + config.WORKER_REBOOT_LIMIT_SECONDS, "unknown", None
    while monotonic() < deadline:
      await asyncio.sleep(config.WORKER_REBOOT_POLL_SECONDS)
      try:
        boot = await self._boot_id(hostname)
      except Exception:
        boot = None
      if boot is not None and boot != baseline:
        if booted_at is None:
          booted_at = utcnow()
          logger.info(f"Booted again (boot id {boot}).")
        if Workers().setup(hostname) != "succeeded":
          await Tailscale().observe_worker(hostname)
          try:
            await self.converge_worker(hostname)
          except TaskFailed:
            pass
      received = WorkerReports().latest(hostname)
      reported = booted_at is not None and received is not None and received.arrived_at >= booted_at
      ready = worker_state(hostname, worker.subdomain, worker.builds, frozenset(), worker.removing).view.ready
      outcome = reboot_outcome(baseline, boot, ready and reported)
      if outcome == "verified":
        logger.info("Ready again on a report after the boot.")
        break
    if outcome != "verified":
      record_worker_event(hostname, "reboot", "failed", reason={"outcome": outcome})
      Notifications().notify(f"Worker {hostname}'s restart could not be confirmed in time: {REBOOT_FAILURES[outcome]}.", "error",
                             f"/workers/{hostname}", ("reboot_worker", hostname))
      raise TaskFailed()
    record_worker_event(hostname, "reboot", "verified")
    Notifications().notify(f"Worker {hostname} restarted.", "success", f"/workers/{hostname}", ("reboot_worker", hostname))
    self.request_container_observation()

  def worker_edited(self, hostname: str, changed: set[str]):
    """After the worker's edit changed these fields (its command): it converges after any convergence running, which
    read the configuration before. A new subdomain also moves its `*.<subdomain>.int` record with that convergence,
    its internal and TCP domains, whose names are under it, are applied again, its certificate is renewed for the new
    names, and every worker's callers follow them."""
    self.request_convergence(hostname, changed=True)
    if "subdomain" in changed:
      self.request_domain_applies(domain.id for domain in Domain.select(Domain.id).where(Domain.namespace_worker == hostname))
      self.request_certificate_renewal()
      self.request_traefik_networks()

  async def _boot_id(self, hostname: str) -> str:
    _, lines = await Tailscale().exec_command(hostname, "cat /proc/sys/kernel/random/boot_id", timeout=10, listing=True)
    return lines[0].strip()

  async def _start_stack(self, hostname: str, builds: bool) -> tuple[list[str], list[str]]:
    """Recreates the services of the worker's stack (`stack_services`, given whether it runs builds) that are not
    running and leaves those that run alone: the essential ones first, whose failure raises, then the others, whose
    failure is logged. The services it started and those it could not."""
    compose = f"docker compose -f {config.WORKER_HOME_DIR}/docker-compose.yml"
    _, lines = await Tailscale().exec_command(hostname, f"{compose} ps --services --status running", timeout=60, listing=True)
    essential, non_essential = split_stack([service for service in stack_services(builds)
                                            if service not in {line.strip() for line in lines}])
    started, failed = [], []
    if essential:
      await self._recreate(hostname, essential)
      started += essential
    if non_essential:
      try:
        await self._recreate(hostname, non_essential)
        started += non_essential
      except Exception as error:
        if still_running(error):
          raise
        logger.warning(f"Could not start {', '.join(non_essential)}: {error}")
        failed += non_essential
    if started:
      logger.info(f"Started the stopped parts of its stack: {', '.join(started)}.")
    return started, failed

  async def _recreate(self, hostname: str, services: list[str]):
    """Replaces the containers of the stack's `services`: a container whose task containerd failed to clean up can't be
    started again, only replaced, and a new one reads the files and image as they are now."""
    await Tailscale().exec_command(
        hostname, f"docker compose -f {config.WORKER_HOME_DIR}/docker-compose.yml up -d --force-recreate --quiet-pull {' '.join(services)}",
        timeout=120, unit=WORKER_UNIT)

  def request_worker_paths(self):
    """Queues the look at how each reachable worker is reached."""
    self.add_task(task=self.refresh_worker_paths, key=("refresh_worker_paths",), scopes=set(), executor="main", quiet=True)

  async def refresh_worker_paths(self):
    """Finds how each reachable worker is reached, direct or through a relay."""
    hostnames = [worker.hostname for worker in Worker.select(Worker.hostname)]
    await Tailscale().refresh_paths([Tailscale().address(hostname) for hostname in hostnames
                                     if is_addressable(hostname)])
    self.worker_state.check()

  def tunnels_fact(self) -> Fact:
    """Each tunnel's health as known now: the info topic is sent again when it changed."""
    return Fact(Cloudflare().tunnel_statuses, UpdateSource.TUNNELS)

  def request_tunnel_listing(self):
    """Queues the listing of the account's tunnels."""
    self.add_task(task=self.list_tunnels, key=("list_tunnels",), scopes=set(), executor="main", quiet=True)

  async def list_tunnels(self):
    """Lists the account's tunnels with their health, then tells the pages of the workers whose state changed and the
    info topic when the health known now changed, also when the listing failed and what was known has grown old."""
    try:
      await run_in_executor_with_context(Cloudflare().tunnels)
    finally:
      self.tunnel_state.check()
      self.worker_state.check()

  def _worker_tasks(self) -> dict[str, set[str]]:
    """The worker tasks queued or running on each worker, by hostname."""
    snapshot = self.task_snapshot()
    tasks = {}
    for task in (*snapshot["running"], *snapshot["queued"]):
      if task["name"] in TASKS:
        tasks.setdefault(task["key"][1], set()).add(task["name"])
    return tasks

  def _workers_changed(self, hostnames):
    if hostnames:
      Updates().changed(UpdateSource.WORKER_LIST)
    for hostname in hostnames:
      Updates().changed(UpdateSource.WORKER_ENTRY, hostname)
