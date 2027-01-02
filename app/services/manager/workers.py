"""Worker observation and each worker's state, with what tells its pages that it changed; the convergence of a
worker's stack with Sage and its repair; and adding, removing and rebooting a worker."""
import logging
import re
import shlex
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

from peewee import JOIN

import config
from services.backups.keys import time_of, worker_copy_name
from services.certs import TEMPLATE_DIGEST, Certs
from services.cloudflare import Cloudflare
from services.containers.placement import networks_command, remove_runtimes_command, runtime_owner
from services.containers.targets import Containers
from services.db import migrations
from services.db.database import Database
from services.db.models import Application, Container, Domain, Instance, Project, Worker
from services.domains.callers import called_names, caller_aliases
from services.domains.updates import domain_changed
from services.history import record_worker_event, worker_events
from services.metrics import Metrics
from services.notification import Notifications
from services.tailscale import CommandError, NotOwned, Tailscale, unclaimed
from services.updates import Fact, Updates, UpdateSource
from services.worker_reports import WorkerReports
from services.workers import commands
from services.workers.decisions import (TASKS, WorkerOwner, addressable, alias_changes, correction, dns_exceptions, edge_subnets, parse_aliases,
                                        parse_networks, reboot_outcome, repair_targets, split_stack, stack_services, status_change,
                                        stray_traefik_files, traefik_network_changes, worker_claim_refusal)
from services.workers.rendering import (BUILD_UNIT, CONFIG_COPY_DIR, DEFAULT_DNS_CONTAINER, FIREWALL_FILES, FIREWALL_UNIT, FIREWALL_UNIT_PATH,
                                        PRUNE_UNIT, REGISTRY_DIR, TRAEFIK_CONTAINER, WORKER_UNIT, InfraInputs, applications_memory_mb, build_scope,
                                        claim_command, control_scope, edge_network_command, firewall_fingerprint, infra_fingerprint, prune_command,
                                        remove_edge_network_command, render_firewall, render_infrastructure, tmp_cleanup_command, tmp_marker_command,
                                        traefik_files_command, worker_scope, workload_scope)
from services.workers.state import ConfigCopy, RestartCheck, Workers, WorkerState, is_addressable, is_workable, worker_payload, worker_state
from utils.archive import encrypt_file
from utils.cancel import cancellable_sleep, check_cancelled
from utils.common import enter_dir_or_absent, get_env, utcnow
from utils.errors import Conflict
from utils.executor import run_in_executor_with_context
from utils.logging import TaskFailed
from utils.queue import OnConflict

from .lifecycle import mark

logger = logging.getLogger(__name__)

NOT_READY = {
    "tailnet_unreachable": "its tunnel answers but SSH does not",
    "owned_elsewhere": "it belongs to another Sage",
    "other_worker": "it was set up as another worker",
    "not_reporting": "its reports are missing",
    "stack_down": "essential services are down",
    "traefik_down": "Traefik is unreachable",
    "traefik_unchecked": "Traefik could not be checked",
}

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
    return {**worker_payload(worker,
                             self.worker_states([hostname])[hostname],
                             Cloudflare().worker_tunnel_name(hostname),
                             Metrics().newest(hostname)),
            "containers": self.container_payloads(containers),
            "removal_refusal": commands.removal_refusal(worker),
            "registry": self.worker_registry(worker),
            "platform_backup": asdict(copy) if (copy := Workers().config_copy(hostname)) is not None else None,
            "kept_folders": self.kept_folders(hostname)}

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
    observed in (whatever it was checking in between) is recorded in its history (with a notice when it went offline or
    broke), and a notice is sent when one last observed so answers again."""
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
        if notice == "offline":
          Notifications().notify(f"Worker {hostname} is offline.", "error", f"/workers/{hostname}", ("connectivity", hostname))
        elif notice == "broken":
          fix = ("Repair it to use that machine, or give its own the name back" if after.view.reason == "replaced"
                 else "Give the machine its name back")
          Notifications().notify(f"Worker {hostname} is broken: {Tailscale().mismatch(hostname)}. Sage does nothing on it. {fix}.",
                                 "error", f"/workers/{hostname}", ("connectivity", hostname))
        if event is not None:
          record_worker_event(hostname, event, "observed", reason={"status": after.view.status, "reason": after.view.reason})
        if notice == "back":
          Notifications().notify(f"Worker {hostname} is back online.", "success", f"/workers/{hostname}",
                                 ("connectivity", hostname))
        if seen is not None:
          observed[hostname] = seen
      readiness = {hostname for hostname in affected if hostname in previous and hostname in current
                   and previous[hostname].view.ready != current[hostname].view.ready}
      self._workers_changed(affected)
      for domain in Domain.select().join(Container, JOIN.LEFT_OUTER).where(
              Container.worker.in_(readiness) | Domain.namespace_worker.in_(readiness)):
        domain_changed(domain)
      previous = current

    return Fact(self.worker_states, on_change=changed)

  def check_worker_state(self):
    """Checks `worker_state` and wakes routing/DNS if worker readiness, workable membership or the workers whose tunnel
    is down changed."""
    self.worker_state.check()
    current = self.worker_state.last
    readiness = {hostname: state.view.ready for hostname, state in current.items() if state.view.ready is not None}
    workable = {(hostname, state.address) for hostname, state in current.items() if state.workable}
    cloudflare = Cloudflare()
    tunnels_down = {hostname for hostname in current if cloudflare.tunnel_down(cloudflare.worker_tunnel_name(hostname))}
    if (readiness != self._worker_readiness or workable != self._worker_workable
            or tunnels_down != self._worker_tunnels_down):
      try:
        self.wake_routing()
      except Exception:
        logger.exception("Failed to wake routing after worker state change.")
        return
    self._worker_readiness, self._worker_workable, self._worker_tunnels_down = readiness, workable, tunnels_down

  def worker_reported(self, hostname: str):
    """A report from the worker arrived: its state may have changed."""
    self.check_worker_state()

  def request_worker_observation(self):
    """Queues the look at every worker's SSH server."""
    self.add_task(task=self.observe_workers, key=("observe_workers",), scopes=set(), executor="main")

  async def observe_workers(self):
    """Asks every configured worker's SSH server, tells the pages of the workers whose state changed, then asks for each
    worker's `correction`: its removal, its convergence or its stack's repair, and drops what is held of the workers no
    longer configured. A look that fails tells the pages of the workers whose state changed and fails."""
    hostnames = [worker.hostname for worker in Worker.select(Worker.hostname)]
    try:
      await Tailscale().observe_workers(hostnames)
    except Exception:
      self.check_worker_state()
      self.check_discovery_holds()
      raise
    for hostname in hostnames:
      Workers().ssh_observed(hostname, Tailscale().ssh(hostname), Tailscale().owned(hostname))
    self.check_worker_state()
    self.check_discovery_holds()
    now, platform_tunnel = monotonic(), Cloudflare().get_tunnel_id(required=False)
    workers = {worker.hostname: worker for worker in Worker.select(Worker.hostname, Worker.subdomain, Worker.builds)}
    for hostname, state in self.worker_state.last.items():
      if (worker := workers.get(hostname)) is None:
        continue
      # A failed setup already sends its own error with the cause.
      if state.view.status == "not ready" and state.view.reason in NOT_READY:
        reason = NOT_READY[state.view.reason]
        if state.view.detail:
          reason += f" ({state.view.detail})"
        Notifications().notify(f"Worker {hostname} is not ready: {reason}.", "error", f"/workers/{hostname}", ("readiness", hostname))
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
        targets = repair_targets(state.report.stack_down, state.view.reason, worker.builds)
        if "stack" in targets:
          self.request_stack_repair(hostname)
        if "registry" in targets:
          self.request_registry_repair(hostname)
    # Read again: a worker added during the look is kept, and what a write crossing a removal put back goes.
    configured = {worker.hostname for worker in Worker.select(Worker.hostname)}
    for held in (self.setup_failures, self.removal_failures, self.stack_repairs, self.cert_failures):
      for hostname in held.keys() - configured:
        held.pop(hostname, None)
    for owner in (Workers(), WorkerReports(), Metrics()):
      owner.retain(configured)
    await Tailscale().retain(configured)

  def request_resync(self, hostname: str) -> str:
    """Queues the worker's resync, which writes again everything Sage keeps on it; a LookupError when it is not
    configured, and a Conflict while it is being removed or can't be reached. The task's id."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None:
      raise LookupError("Worker not found.")
    if worker.removing:
      raise Conflict("A worker being removed can't be resynced.")
    if not is_addressable(hostname):
      raise Conflict("This worker can't be reached.")
    return self.add_task(task=self.resync_worker, key=("resync_worker", hostname), scopes={worker_scope(hostname)},
                         executor="main", params={"hostname": hostname}, labels={"Worker": hostname}).task_id

  async def resync_worker(self, hostname: str):
    """Forced convergence of the worker: writes its files and restarts its stack whatever its stamps say, and writes
    again its certificates, routes and discovery files. Returns quietly once its removal was asked for; notifies
    and fails when it can't be reached, or is another Sage's or another worker's machine."""
    refusal = await self.converge_worker(hostname, force=True)
    if refusal is None or refusal == "removed":
      return
    Notifications().notify(f"Worker {hostname} could not be resynced: {refusal}.", "error", f"/workers/{hostname}",
                           ("resync_worker", hostname))
    raise TaskFailed(refusal)

  def request_convergence(self, hostname: str, changed: bool = False) -> str | None:
    """Queues the convergence of the worker's stack with Sage. With `changed` (the worker's configuration changed), it
    runs after a convergence already running, which read the configuration before. The task's id, or None when
    refused."""
    return self.add_task(task=self.converge_worker, key=("converge_worker", hostname),
                         scopes={worker_scope(hostname)}, executor="main", params={"hostname": hostname},
                         labels={"Worker": hostname}, on_conflict=OnConflict.REPLACE if changed else OnConflict.DEDUP).task_id

  async def converge_worker(self, hostname: str, force: bool = False) -> str | None:
    """Brings the worker's stack in line with Sage: claims it, stops what earlier stack starts, placements'
    runtime commands and builds left running there, records its machine's ID when it has none yet, makes its tunnel
    and its `*.<subdomain>.int` record, and writes
    the stack's files and starts it when its infra stamp differs (or on force), else starts what is stopped; a service
    that is not essential and can't be started fails nothing, and is removed when the stack's files were written. It
    then installs the firewall of the applications' networks when its firewall stamp differs (or on force) and loads
    it, whatever the stamp says. Once set up, it asks for certificate renewal when its own or the shared discovery
    certificate does not cover its names, runs the worker's control reconciliation inline (Traefik networks,
    certificates, domain routes and discovery files; forced on resync so every file is written again whatever its stamp
    says), wakes other workable workers when its address changed, and requests global DNS reconciliation. Without
    builds, a former registry's storage is removed, best effort; with builds, once set up, the discovery of its builds
    is asked for. A machine that is another Sage's or another worker's is refused and left alone. Returns why it did nothing
    (`removed` once its removal was asked for), or None when it ran."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None or worker.removing:
      logger.info(f"Worker {hostname} is removed or being removed; nothing to do.")
      return "removed"
    address = Tailscale().address(hostname)
    if not addressable(Tailscale().ssh(hostname), address):
      logger.info(f"Worker {hostname} can't be reached; nothing to do.")
      return "it can't be reached"
    home, cloudflare, platform_tunnel = config.WORKER_HOME_DIR, Cloudflare(), None
    try:
      revisions = await Workers().read_revisions(hostname)
      instance_id = Instance.get().id
      refusal = worker_claim_refusal(revisions, instance_id, hostname, {other.hostname for other in Worker.select(Worker.hostname)})
      if refusal is not None:
        if Workers().setup(hostname) != "refused":
          record_worker_event(hostname, "ownership", "rejected", reason={"refusal": refusal.reason})
        logger.warning(f"Worker {hostname} is not set up: {refusal.reason}.")
        Workers().record_setup(hostname, "refused", address, cloudflare.get_tunnel_id(required=False),
                               subdomain=worker.subdomain, builds=worker.builds, set_up_as=refusal.set_up_as)
        self.setup_failures[hostname] = monotonic()
        return refusal.reason
      node_id = worker.node_id or Tailscale().node_id(hostname)
      if (read := revisions.get("owner", "")) != (stamp := WorkerOwner(instance_id, cloudflare.domain, hostname, node_id).stamp()):
        with unclaimed():
          await Tailscale().exec_command(hostname, claim_command(home, config.WORKER_TMP_DIR.rstrip("/"), read, stamp), timeout=30)
        logger.info("Claimed for this Sage.")
      await Tailscale().stop_worker_units(hostname)
      if worker.node_id is None:
        commands.record_machine(hostname, node_id)
      Workers().record_certificates(hostname, Certs.read_proofs(revisions.get("certs")))
      tunnel = await run_in_executor_with_context(cloudflare.create_tunnel, cloudflare.worker_tunnel_name(hostname))
      await run_in_executor_with_context(cloudflare.sync_worker_records, hostname, worker.subdomain, address)
      _, networks = await Tailscale().exec_command(hostname, edge_network_command(), timeout=30)
      subnets = edge_subnets(networks)
      Workers().record_edge_subnets(hostname, subnets)
      platform_tunnel = cloudflare.get_tunnel_id()
      inputs = InfraInputs(hostname, address, Tailscale().ip(), cloudflare.domain, platform_tunnel, tunnel, config.VERSION,
                           config.REPORT_INTERVAL_SECONDS, subnets, worker.subdomain, worker.builds, node_id)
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
          logger.warning(f"Removing {', '.join(non_essential)}, which could not be started: {error}")
          await Tailscale().exec_command(hostname, f"{compose} rm -sf {' '.join(non_essential)}", timeout=60, unit=WORKER_UNIT)
          failed = non_essential
        await Workers().write_revision(hostname, "infra", fingerprint)
        record_worker_event(hostname, "infrastructure", "succeeded", reason={"failed": failed} if failed else None)
      else:
        logger.info("Its stack is up to date.")
        await self._start_stack(hostname, stack_services(worker.builds))
      if not worker.builds:
        # Its registry is gone with its builds, which its rows went with; what it held is housekeeping.
        try:
          await Tailscale().exec_command(hostname, f"rm -rf {home}/{REGISTRY_DIR}", timeout=120, unit=WORKER_UNIT)
        except Exception as error:
          logger.warning(f"The storage of its former registry could not be removed; its next setup tries again: {error}")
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
      moved = Workers().setup_address(hostname) != address
      Workers().record_setup(hostname, "succeeded", address, platform_tunnel, subdomain=worker.subdomain,
                             builds=worker.builds, edge_subnets=inputs.edge_subnets)
      self.setup_failures.pop(hostname, None)
    except Exception as error:
      Workers().record_setup(hostname, "failed", address,
                             platform_tunnel if platform_tunnel is not None else cloudflare.get_tunnel_id(required=False),
                             subdomain=worker.subdomain, builds=worker.builds)
      self.setup_failures[hostname] = monotonic()
      record_worker_event(hostname, "infrastructure", "failed", reason={"error": str(error)})
      Notifications().notify("Worker {hostname} could not be set up: {error}", "error", f"/workers/{hostname}",
                             ("converge_worker", hostname), hostname=hostname, error=error)
      raise TaskFailed()
    finally:
      self.check_worker_state()

    if worker.builds:
      self.request_build_discovery(hostname)
    certificates = Certs().worker_state(hostname, worker.subdomain, Workers().certificates(hostname), TEMPLATE_DIGEST).values()
    if not all(state["covered"] for state in certificates):
      logger.info("Its certificates don't cover its names: renewal requested.")
      self.request_certificate_renewal()
    worker_failures, route_failures = await self._reconcile_worker_control(hostname, force=force, revisions=revisions)
    if moved:
      logger.info("Its address changed: other workers follow.")
      for other in Worker.select(Worker.hostname):
        if other.hostname != hostname and is_workable(other.hostname):
          self.request_worker_reconcile(other.hostname)
    self.request_dns_reconcile()
    if worker_failures:
      Notifications().notify(f"Worker {hostname} could not be fully reconciled: {'; '.join(worker_failures)}", "error",
                             f"/workers/{hostname}", ("reconcile_worker", hostname))
    if force and (worker_failures or route_failures):
      raise TaskFailed()
    logger.info(f"Set up at {address}.")

  def request_stack_repair(self, hostname: str):
    """Queues the start of whatever of the worker's non-build stack is stopped. It holds the control scope, so a
    deploy or registry cleanup on the worker does not delay it; convergence and reboot, holding the whole worker,
    exclude it."""
    self.add_task(task=self.repair_worker_stack, key=("repair_worker_stack", hostname), scopes={control_scope(hostname)},
                  executor="main", params={"hostname": hostname}, labels={"Worker": hostname})

  async def repair_worker_stack(self, hostname: str):
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None or not is_workable(hostname):
      logger.info(f"Worker {hostname} is not there to repair; nothing to do.")
      return
    await Tailscale().stop_unit(hostname, WORKER_UNIT)
    _, networks = await Tailscale().exec_command(hostname, edge_network_command(), timeout=30)
    subnets = edge_subnets(networks)
    Workers().record_edge_subnets(hostname, subnets)
    started, failed = await self._start_stack(hostname, stack_services(builds=False))
    if started or failed:
      record_worker_event(hostname, "repair", "succeeded", reason={"started": started, "failed": failed})
      outcome = "; ".join(f"{verb} {', '.join(names)}" for verb, names in (("restarted", started), ("could not restart", failed)) if names)
      Notifications().notify(f"Worker {hostname}: {outcome}.", "warning", f"/workers/{hostname}", ("repair_worker_stack", hostname))
    else:
      logger.info(f"Worker {hostname}'s stack has nothing to start.")
    self.request_worker_reconcile(hostname)
    # Its new subnet is what Traefik must trust: the worker's setup writes that.
    if subnets != Workers().setup_edge_subnets(hostname):
      logger.info(f"Worker {hostname}'s edge network subnet changed; its setup follows.")
      self.request_convergence(hostname)

  def request_registry_repair(self, hostname: str):
    """Queues the start of any stopped build-stack service (the registry) on a build worker. It holds the worker's
    build scope, so it serializes behind `clean_registry` and builds while stack repairs run independently."""
    self.add_task(task=self.repair_registry, key=("repair_registry", hostname), scopes={build_scope(hostname)},
                  executor="main", params={"hostname": hostname}, labels={"Worker": hostname})

  async def repair_registry(self, hostname: str):
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None or not worker.builds or not is_workable(hostname):
      logger.info(f"Worker {hostname} doesn't run builds or isn't online; nothing to repair.")
      return
    await Tailscale().stop_unit(hostname, BUILD_UNIT)
    started, failed = await self._start_stack(hostname, list(config.BUILD_STACK_SERVICES), unit=BUILD_UNIT)
    if started or failed:
      record_worker_event(hostname, "repair", "succeeded", reason={"started": started, "failed": failed})
      outcome = "; ".join(f"{verb} {', '.join(names)}" for verb, names in (("restarted", started), ("could not restart", failed)) if names)
      Notifications().notify(f"Worker {hostname}: {outcome}.", "warning", f"/workers/{hostname}", ("repair_registry", hostname))
    else:
      logger.info(f"Worker {hostname}'s registry has nothing to start.")

  def request_worker_reconcile(self, hostname: str | None = None, scheduled: bool = False):
    """Queues the per-worker control reconciler on `hostname` (if workable) or on every workable worker: the `scheduled`
    pass, or `apply_worker` for a change, which takes a waiting one's place and is never replaced by a pass."""
    hostnames = ([hostname] if is_workable(hostname) else []) if hostname is not None else [
        worker.hostname for worker in Worker.select(Worker.hostname) if is_workable(worker.hostname)]
    for name in hostnames:
      self.add_task(task=self.reconcile_worker, name="reconcile_worker" if scheduled else "apply_worker",
                    key=("reconcile_worker", name), scopes={control_scope(name)}, executor="main", params={"hostname": name},
                    labels={"Worker": name},
                    on_conflict=OnConflict.DEDUP if scheduled else OnConflict.REPLACE)

  async def reconcile_worker(self, hostname: str):
    """Runs one ordered control-plane reconciliation pass on `hostname`: Traefik networks, certificates, domain routes
    and discovery files."""
    if not is_workable(hostname):
      logger.info(f"Worker {hostname} is not there to reconcile; nothing to do.")
      return
    await Tailscale().stop_unit(hostname, WORKER_UNIT)
    worker_failures, route_failures = await self._reconcile_worker_control(hostname)
    await self._check_restart_required(hostname)
    if worker_failures:
      Notifications().notify(f"Worker {hostname} could not be reconciled: {'; '.join(worker_failures)}", "error",
                             f"/workers/{hostname}", ("reconcile_worker", hostname))
    if worker_failures or route_failures:
      raise TaskFailed()

  async def _check_restart_required(self, hostname: str):
    """Look for an update request on this boot. Only interpret absence on Debian-family machines."""
    received = WorkerReports().current(hostname)
    if not received or not (start := received.snapshot.docker_start) or Workers().restart_check(hostname, start):
      return
    command = ("if test -f /run/reboot-required; then echo required; "
               "elif test -f /etc/debian_version; then echo clear; else echo unknown; fi")
    required = None
    try:
      _, lines = await Tailscale().exec_command(hostname, command, timeout=10, listing=True)
      if lines in (["required"], ["clear"]):
        required = lines == ["required"]
    except Exception as error:
      logger.warning(f"Could not check whether {hostname} needs a restart: {error}")
    Workers().record_restart_check(hostname, RestartCheck(start, utcnow(), required))
    if required:
      Notifications().notify(f"Worker {hostname} needs a restart for system updates.", "warning", f"/workers/{hostname}",
                             ("restart_required", hostname), repeat_after=86400)
    self.check_worker_state()

  async def _reconcile_worker_control(self, hostname: str, force: bool = False,
                                      revisions: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
    """One ordered desired-vs-applied control pass on `hostname`: Traefik networks, certificates, domain routes,
    discovery files and the copy of the platform's configuration. Failures in one phase do not abort subsequent phases; returns `(worker_failures, route_failures)`
    so per-domain route write failures (already notified to `/domains`) do not emit a duplicate `/workers/<h>`
    notice."""
    worker_failures: list[str] = []
    route_failures: list[str] = []
    try:
      subnets, net_error = await self._attach_traefik(hostname)
      if net_error is not None:
        worker_failures.append(net_error)
      check_cancelled()
      if cert_error := await self._sync_worker_certificates(hostname, force=force, revisions=revisions):
        worker_failures.append(cert_error)
      check_cancelled()
      route_worker_failures, route_domain_failures = await self._sync_worker_routes(hostname, subnets, force=force)
      worker_failures.extend(route_worker_failures)
      route_failures.extend(route_domain_failures)
      check_cancelled()
      if discovery_error := await self._sync_worker_discovery(hostname, force=force):
        worker_failures.append(discovery_error)
      check_cancelled()
      if copy_error := await self._sync_config_copy(hostname):
        worker_failures.append(copy_error)
    finally:
      self.check_worker_state()
    return worker_failures, route_failures

  async def _sync_config_copy(self, hostname: str) -> str | None:
    """Writes the platform's configuration (`Database.snapshot`), encrypted, to the worker unless the copy there holds the
    same (`worker_copy_name`), then removes any other: what a lost Manager is restored from when no backup in S3 is as
    new. What is there then is kept for the worker's page (`Workers.record_config_copy`). Returns an error message on
    failure, or None."""
    folder = f"{config.WORKER_HOME_DIR}/{CONFIG_COPY_DIR}"
    before = Workers().config_copy(hostname)
    there = before.taken_at if before is not None else None
    try:
      with TemporaryDirectory(dir=config.TMP_DIR) as directory:
        plain, encrypted = Path(directory) / "platform.db", Path(directory) / "platform.db.enc"
        # Before the snapshot, or a slow worker's older copy would pass for the newest.
        taken = utcnow()
        await run_in_executor_with_context(Database().snapshot, plain)
        digest = await run_in_executor_with_context(Database.digest, plain)
        _, lines = await Tailscale().exec_command(
            hostname, f"(set -e\n{enter_dir_or_absent(folder)}\nfind . -mindepth 1 -maxdepth 1 -printf '%s %f\\n')", timeout=30, listing=True)
        present = {name: int(size) for size, _, name in (line.partition(" ") for line in lines if line.strip())}
        there = max((at for name, size in present.items() if size and (at := time_of(name))), default=None)
        # A power cut may leave a file just written empty.
        name = next((name for name, size in present.items() if size and time_of(name) and f"_{digest[:16]}_" in name), None)
        if name is None:
          name = worker_copy_name(taken, digest, config.VERSION, len(migrations.STEPS))
          await run_in_executor_with_context(encrypt_file, plain, encrypted)
          await Tailscale().sync_file(hostname, encrypted, f"{folder}/{name}", mode=0o600)
        there = time_of(name)
      if stale := [other for other in present if other != name]:
        # Only once this one is on the disk.
        await Tailscale().exec_command(
            hostname, f"sync {shlex.quote(f'{folder}/{name}')} {folder} && rm -rf -- "
            + " ".join(shlex.quote(f"{folder}/{other}") for other in stale), timeout=60)
    except Exception as error:
      reason = str(error) or type(error).__name__
      Workers().record_config_copy(hostname, ConfigCopy(there, reason))
      return f"platform backup: {reason}"
    Workers().record_config_copy(hostname, ConfigCopy(there))
    return None

  async def _attach_traefik(self, hostname: str) -> tuple[dict[str, tuple[str, ...]] | None, str | None]:
    """Attaches Traefik to the network of each of the worker's containers, under the names that application may call,
    attaches it again where those names changed, and removes the networks of containers gone, which their Compose
    project leaves while Traefik is on them. Returns `(subnets, error)`: once networks are listed, `subnets` is
    preserved even if a later inspect, connect, disconnect or removal fails."""
    try:
      _, listing = await Tailscale().exec_command(hostname, networks_command(), timeout=30, listing=True)
    except Exception as error:
      return None, f"Traefik networks: {error or type(error).__name__}"
    applications = {container.id: container.application_id
                    for container in Container.select(Container.id, Container.application).where(Container.worker == hostname)}
    networks = parse_networks(listing)
    subnets = {network.container_id: network.subnets for network in networks}
    Workers().record_networks(hostname, subnets)
    try:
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
      gone = "! docker network inspect {} >/dev/null 2>&1"

      def connect(name):
        return " ".join(["docker network connect", *(f"--alias {shlex.quote(alias)}" for alias in aliases.get(name, ())),
                         name, TRAEFIK_CONTAINER])

      changes = [f"{{ {connect(name)} || {gone.format(name)}; }}" for name in attach] + [
          f"{{ docker network disconnect {name} {TRAEFIK_CONTAINER} && {connect(name)} || {gone.format(name)}; }}"
          for name in again] + [
          f"{{ docker network disconnect -f {name} {TRAEFIK_CONTAINER} 2>/dev/null; "
          f"docker network rm {name} >/dev/null 2>&1 || {gone.format(name)}; }}" for name in remove]
      for command in changes:
        await Tailscale().exec_command(hostname, command, timeout=60, unit=WORKER_UNIT)
      if changes:
        logger.info(f"Traefik on {hostname} is attached to {len(attach)} more networks and again to {len(again)} whose "
                    f"names changed; {len(remove)} unused ones removed.")
      else:
        logger.info("Traefik's networks need no change.")
    except Exception as error:
      return subnets, f"Traefik networks: {error or type(error).__name__}"
    return subnets, None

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
      await Tailscale().stop_worker_units(hostname)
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
    those older than `WORKER_PRUNE_AFTER_HOURS`, once what earlier prune, placement and build commands left running is
    stopped. It holds the worker's workload scope, so no Deploy or build runs there meanwhile while routing, certs and
    stack repair stay free, and runs as a `sage-prune` unit, which a lost connection stops before its task ends."""
    for worker in Worker.select(Worker.hostname):
      if is_workable(worker.hostname):
        self.add_task(task=self.prune_worker, key=("prune_worker", worker.hostname),
                      scopes={workload_scope(worker.hostname)}, executor="main",
                      params={"hostname": worker.hostname}, labels={"Worker": worker.hostname})

  async def prune_worker(self, hostname: str):
    if not is_workable(hostname):
      logger.info(f"Worker {hostname} is not there to prune; nothing to do.")
      return
    try:
      await Tailscale().stop_workload_units(hostname)
      _, lines = await Tailscale().exec_command(hostname, prune_command(config.WORKER_PRUNE_AFTER_HOURS),
                                                timeout=config.WORKER_PRUNE_TIMEOUT_SECONDS, unit=PRUNE_UNIT, listing=True)
    except Exception as error:
      record_worker_event(hostname, "prune", "failed", reason={"error": str(error)})
      raise
    reclaimed = [" ".join(line.split()) for line in lines if line.strip().startswith("Total")]
    summary = "; ".join(reclaimed) or "nothing reclaimed"
    record_worker_event(hostname, "prune", "succeeded", reason={"reclaimed": summary})
    logger.info(f"Images and build cache pruned: {summary}.")

  def request_add_worker(self, host: str | None, subdomain: str | None) -> tuple[str, str]:
    """Adds the machine the tailnet listed at the last observation (`Tailscale.listed_peers`) with that name in
    Tailscale (any case) or IP as a worker of that name, with its subdomain: its row now, then a queued add that sets it
    up. Its hostname and the task's id. Refused while that listing isn't known, and for a machine that is a worker
    already."""
    host = str(host or "").strip()
    machines = Tailscale().listed_peers() if host else {}
    if machines is None:
      raise Conflict("The tailnet's machines aren't known yet.")
    query = host.lower()
    hostname = next((name for name, machine in machines.items() if query in (name, machine.ip)), None)
    if hostname is None:
      raise LookupError(f"No machine with the name or IP '{host}' in the tailnet.")
    if hostname == get_env("TS_NAME").lower():
      raise Conflict("A worker with the manager's name is not allowed.")
    commands.add_worker(hostname, subdomain, machines[hostname].node_id)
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
      refusal = await self.converge_worker(hostname)
    except TaskFailed:
      record_worker_event(hostname, "add", "failed", reason={"setup": "failed"})
      raise
    if refusal == "removed":
      return
    if refusal is not None:
      record_worker_event(hostname, "add", "failed", reason={"setup": Workers().setup(hostname) or "not reached"})
      Notifications().notify(f"Worker {hostname} is added but not set up: {refusal}.",
                             "error", f"/workers/{hostname}", ("add_worker", hostname))
      raise TaskFailed(refusal)
    record_worker_event(hostname, "add", "succeeded")
    Notifications().notify(f"Worker {hostname} added.", "success", f"/workers/{hostname}", ("add_worker", hostname))

  def request_repair(self, hostname: str) -> str:
    """Queues the worker's repair, which gives it the machine that has its name in Tailscale now in place of the one it
    had. The task's id. Refused when no other machine has the name, while the tailnet's machines aren't known, and for a
    machine that is a worker already."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None:
      raise LookupError("Worker not found.")
    if worker.removing:
      raise Conflict("A worker being removed can't be repaired.")
    machines = Tailscale().listed_peers()
    if machines is None:
      raise Conflict("The tailnet's machines aren't known yet.")
    machine = machines.get(hostname)
    if worker.node_id is None or (machine is not None and machine.node_id == worker.node_id):
      raise Conflict("This worker doesn't need a repair.")
    if machine is None:
      raise Conflict(f"No machine is called {hostname} in Tailscale.")
    commands.refuse_known_machine(machine.node_id)
    return self.add_task(task=self.repair_worker, key=("repair_worker", hostname), scopes={worker_scope(hostname)},
                         executor="main", params={"hostname": hostname, "node_id": machine.node_id},
                         labels={"Worker": hostname}).task_id

  async def repair_worker(self, hostname: str, node_id: str):
    """Gives the worker the machine with that ID in Tailscale and sets it up there. The machine is recorded here, holding
    the worker, so that no work begun on the earlier one goes on on this one. First its tunnel goes, whose token the
    earlier one has; and what was held of that one, its connection, its reports, its containers' records and the folders kept there, is dropped,
    so that nothing is decided from it. Once recorded, a setup that fails or is cut off is asked for again as any other
    is; before that the worker stays broken."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None or worker.removing:
      logger.info(f"Worker {hostname} is removed or being removed; nothing to do.")
      return
    record_worker_event(hostname, "ownership", "admitted")
    cloudflare = Cloudflare()
    try:
      await run_in_executor_with_context(cloudflare.delete_tunnel, cloudflare.worker_tunnel_name(hostname))
      commands.replace_machine(hostname, node_id)
    except Exception as error:
      record_worker_event(hostname, "ownership", "failed", reason={"error": str(error)})
      Notifications().notify(f"Worker {hostname} could not be repaired: {error}", "error", f"/workers/{hostname}",
                             ("repair_worker", hostname))
      raise TaskFailed()
    WorkerReports().forget(hostname)
    Workers().forget_kept_folders(hostname)
    for container in worker.containers:
      Containers().forget(container.id)
    await Tailscale().forget(hostname)
    await Tailscale().observe_worker(hostname)
    try:
      refusal = await self.converge_worker(hostname)
    except TaskFailed:
      record_worker_event(hostname, "ownership", "failed", reason={"setup": "failed"})
      raise
    if refusal == "removed":
      return
    if refusal is not None:
      record_worker_event(hostname, "ownership", "failed", reason={"setup": Workers().setup(hostname) or "not reached"})
      Notifications().notify(f"Worker {hostname} is not set up on its new machine: {refusal}.", "error", f"/workers/{hostname}",
                             ("repair_worker", hostname))
      raise TaskFailed(refusal)
    record_worker_event(hostname, "ownership", "succeeded")
    self.request_container_observation()
    Notifications().notify(f"Worker {hostname} is repaired: it is set up on its new machine.", "success",
                           f"/workers/{hostname}", ("repair_worker", hostname))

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
    """Removes the worker marked for removal: when it answers and its machine is its own (`owner_check`), the containers
    still on it, as a forced Delete leaves, its stack, its firewall and Sage's files on it; then its DNS records and its
    tunnel; then its row and what the sources hold of it. One that does not answer is removed from Sage only, and the VM has to be cleaned up by hand. A Cloudflare failure keeps it marked,
    and only the first of a run of them is noticed."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None or not worker.removing:
      logger.info(f"Worker {hostname} is already removed; nothing to do.")
      return
    record_worker_event(hostname, "remove", "admitted")
    home, cleaned, left = config.WORKER_HOME_DIR, False, []
    if await Tailscale().observe_worker(hostname):
      try:
        instance_id = Instance.get().id
        if await Workers().read_revisions(hostname):
          await Tailscale().stop_worker_units(hostname)
          await Tailscale().exec_command(
              hostname, f"{remove_runtimes_command(instance_id)} "
              f"&& docker compose -f {home}/docker-compose.yml down --remove-orphans && {remove_edge_network_command()} "
              f"&& (! test -e {FIREWALL_UNIT_PATH} || systemctl disable --now --quiet {FIREWALL_UNIT}) "
              f"&& rm -f {FIREWALL_UNIT_PATH} && systemctl daemon-reload && rm -rf {home} "
              f"&& systemctl revert {config.APPLICATIONS_SLICE} && tailscale set --snat-subnet-routes=true", timeout=120,
              unit=WORKER_UNIT)
          cleaned = True
          logger.info("Stopped its stack and removed Sage's files.")
        else:
          logger.info("Its machine has no stamps of Sage's: nothing to clean.")
      except NotOwned:
        left.append("its machine isn't set up as this worker, so Sage's files and containers there were left alone")
      except Exception as error:
        left.append(f"Sage's services on it could not be stopped ({error}): stop them and remove Sage's files by hand")
    elif (mismatch := Tailscale().mismatch(hostname)) is not None:
      left.append(f"{mismatch}, so nothing was touched on any: Sage's files on its own have to be removed by hand")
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
    self._reported_tunnels_down.discard(hostname)
    Workers().forget(hostname)
    WorkerReports().forget(hostname)
    Metrics().forget(hostname)
    await Tailscale().forget(hostname)
    for held in (self.setup_failures, self.stack_repairs, self.removal_failures, self.cert_failures):
      held.pop(hostname, None)
    record_worker_event(hostname, "remove", "succeeded", reason={"cleaned": cleaned})
    self.request_certificate_renewal()
    if left:
      Notifications().notify(f"Worker {hostname} is removed from Sage, but " + "; ".join(left) + ".", "warning", "/workers",
                             ("remove_worker", hostname))
    else:
      Notifications().notify(f"Worker {hostname} removed.", "success", "/workers", ("remove_worker", hostname))
    self.check_worker_state()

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
    await Tailscale().stop_worker_units(hostname)
    record_worker_event(hostname, "reboot", "admitted", reason={"boot_id": baseline})
    for container in list(worker.containers):
      await mark(container, "Worker rebooted by Sage")
    logger.info(f"Rebooting (boot id {baseline}).")
    await Tailscale().exec_command(
        hostname, "systemd-run --quiet --no-block --collect --unit=sage-worker-reboot /bin/sh -c 'sleep 2 && reboot'",
        timeout=30, unit=WORKER_UNIT)
    Workers().record_setup(hostname, None)
    deadline, outcome, booted_at = monotonic() + config.WORKER_REBOOT_LIMIT_SECONDS, "unknown", None
    while monotonic() < deadline:
      await cancellable_sleep(config.WORKER_REBOOT_POLL_SECONDS)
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
    read the configuration before. A new subdomain also renews its certificate and wakes routing."""
    self.request_convergence(hostname, changed=True)
    if "subdomain" in changed:
      self.request_certificate_renewal()
      self.wake_routing()

  async def _boot_id(self, hostname: str) -> str:
    _, lines = await Tailscale().exec_command(hostname, "cat /proc/sys/kernel/random/boot_id", timeout=10, listing=True)
    return lines[0].strip()

  async def _start_stack(self, hostname: str, services: Sequence[str], unit: str = WORKER_UNIT) -> tuple[list[str], list[str]]:
    """Recreates the services among `services` that are not running and leaves those that run alone: the essential ones
    first, whose failure raises, then the others, whose failure is logged. The services it started and those it could
    not."""
    compose = f"docker compose -f {config.WORKER_HOME_DIR}/docker-compose.yml"
    _, lines = await Tailscale().exec_command(hostname, f"{compose} ps --services --status running", timeout=60, listing=True)
    essential, non_essential = split_stack([service for service in services
                                            if service not in {line.strip() for line in lines}])
    started, failed = [], []
    if essential:
      await self._recreate(hostname, essential, unit=unit)
      started += essential
    if non_essential:
      try:
        await self._recreate(hostname, non_essential, unit=unit)
        started += non_essential
      except Exception as error:
        logger.warning(f"Could not start {', '.join(non_essential)}: {error}")
        failed += non_essential
    if started:
      logger.info(f"Started the stopped parts of its stack: {', '.join(started)}.")
    return started, failed

  async def _recreate(self, hostname: str, services: list[str], unit: str = WORKER_UNIT):
    """Replaces the containers of the stack's `services`: a container whose task containerd failed to clean up can't be
    started again, only replaced, and a new one reads the files and image as they are now."""
    await Tailscale().exec_command(
        hostname, f"docker compose -f {config.WORKER_HOME_DIR}/docker-compose.yml up -d --force-recreate --quiet-pull {' '.join(services)}",
        timeout=120, unit=unit)

  def request_worker_paths(self):
    """Queues the look at how each reachable worker is reached."""
    self.add_task(task=self.refresh_worker_paths, key=("refresh_worker_paths",), scopes=set(), executor="main")

  async def refresh_worker_paths(self):
    """Finds how each reachable worker is reached, direct or through a relay."""
    hostnames = [worker.hostname for worker in Worker.select(Worker.hostname)]
    await Tailscale().refresh_paths([Tailscale().address(hostname) for hostname in hostnames
                                     if is_addressable(hostname)])
    self.check_worker_state()

  def tunnels_fact(self) -> Fact:
    """Each tunnel's health as known now: the info topic is sent again when it changed."""
    return Fact(Cloudflare().tunnel_statuses, UpdateSource.TUNNELS)

  def request_tunnel_listing(self):
    """Queues the listing of the account's tunnels."""
    self.add_task(task=self.list_tunnels, key=("list_tunnels",), scopes=set(), executor="main")

  async def list_tunnels(self):
    """Lists the account's tunnels with their health, then tells the pages of the workers whose state changed and the
    info topic when the health known now changed, also when the listing failed and what was known has grown old."""
    cloudflare = Cloudflare()
    try:
      await run_in_executor_with_context(cloudflare.tunnels)
    finally:
      self.tunnel_state.check()
      self.check_worker_state()

    # DNS reconciliation refreshes the same Cloudflare cache between listings.
    for hostname, state in self.worker_state.last.items():
      if not state.view.ready:
        continue
      if cloudflare.tunnel_down(cloudflare.worker_tunnel_name(hostname)):
        Notifications().notify(f"Worker {hostname}'s Cloudflare tunnel is down.", "error", f"/workers/{hostname}", ("tunnel", hostname))
        self._reported_tunnels_down.add(hostname)
      elif hostname in self._reported_tunnels_down and state.tunnel in ("healthy", "degraded"):
        Notifications().notify(f"Worker {hostname}'s Cloudflare tunnel is connected again.", "success", f"/workers/{hostname}",
                               ("tunnel", hostname))
        self._reported_tunnels_down.remove(hostname)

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
