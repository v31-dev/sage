"""Builds of Git applications' images on build workers, for their Deploys: which worker builds, the build task on its
worker's build lock, and the discovery of the builds whose images a registry no longer holds."""
import asyncio
import logging
from datetime import timedelta

from peewee import fn

import config
from services.applications.deploy_input import DeployConfig
from services.applications.updates import application_changed
from services.builds import commands
from services.builds.decisions import (build_context, build_hash, build_tag, build_worker, manifest_answer, parse_catalog, parse_digests, parse_repo,
                                       parse_tags, pushed_digest, resolved_sha, unused_digests, used_digests, vanished)
from services.builds.payload import active_builds, finished_build, queued_build, registry_payload, registry_status
from services.builds.rendering import (catalog_command, collect_command, delete_command, digests_command, ls_remote_command, manifest_command,
                                       probe_command, registry_url, render_build, render_run_files, tags_command)
from services.containers.decisions import build_failure
from services.db.models import Application, Build, Project, Worker
from services.notification import Notifications
from services.tailscale import Tailscale
from services.updates import Fact, UpdateSource
from services.worker_reports import WorkerReports
from services.workers.decisions import report_of, workable
from services.workers.rendering import BUILD_UNIT, REGISTRY_CONTAINER, REGISTRY_DIR, WORKER_UNIT, build_scope, registry_host, stack_scope
from services.workers.state import Workers, is_workable
from utils.common import get_env, new_id, utcnow
from utils.errors import Conflict
from utils.logging import TaskFailed, task_id
from utils.queue import Cancelled, OnConflict

logger = logging.getLogger(__name__)


class BuildsMixin:
  def builds_queue_facts(self) -> list[Fact]:
    """The applications with a build queued or running: the page of one whose build is queued or ends is shown
    again."""
    previous = frozenset()

    def changed(current):
      nonlocal previous
      for application in (Application.select(Application, Project).join(Project)
                          .where(Application.id.in_([int(key) for key in current ^ previous]))):
        application_changed(application)
      previous = current

    def building():
      snapshot = self.task_snapshot()
      return frozenset(task["key"][1] for task in (*snapshot["running"], *snapshot["queued"]) if task["name"] == "build")

    return [Fact(building, on_change=changed), Fact(lambda: active_builds(self.task_snapshot()), UpdateSource.BUILDS)]

  def builds_page(self) -> dict:
    """Each worker that runs builds with its registry: its name, whether it runs, and the images its builds pushed
    there; the builds running and queued, in their turn, each with the Deploys waiting on it; and the builds that
    ended, newest first, as many as a list holds."""
    active = active_builds(self.task_snapshot())
    rows = {row.task_id: row for row in Build.select().where(Build.task_id.in_([build["task_id"] for build in active]))}
    applications = {application.id: application for application in Application.select(Application, Project).join(Project)
                    .where(Application.id.in_([build["application_id"] for build in active]))}
    newest_first = (Build.started_at.desc(), Build.task_id.desc())
    finished = (Build.select(Build, Application, Project).join(Application).join(Project)
                .where(Build.status != "running").order_by(*newest_first).limit(config.LIST_MAX_ROWS))
    succeeded = {}
    for row in (Build.select(Build, Application, Project).join(Application).join(Project)
                .where(Build.status == "succeeded").order_by(*newest_first)):
      succeeded.setdefault(row.worker_id, []).append(row)
    now, domain = utcnow(), get_env("DOMAIN")
    return {
        "registries": [registry_payload(worker.hostname, registry_host(worker.subdomain, domain),
                                        registry_status(report_of(WorkerReports().latest(worker.hostname), now, True)),
                                        succeeded.get(worker.hostname, ()))
                       for worker in Worker.select().where(Worker.builds).order_by(Worker.hostname)],
        "active": [queued_build(build, rows.get(build["task_id"]), applications.get(build["application_id"]))
                   for build in active],
        "finished": [finished_build(row) for row in finished],
    }

  def cancel_build(self, task_id: str) -> Cancelled:
    """Cancels the build queued or running as the task `task_id`, never another of its application: removed while
    queued, else its running unit stopped by its own cleanup, which records it cancelled. A LookupError when no build
    of that id is queued or running."""
    snapshot = self.task_snapshot()
    if not any(task["task_id"] == task_id and task["name"] == "build" for task in (*snapshot["running"], *snapshot["queued"])):
      raise LookupError("This build is no longer queued or running.")
    cancelled = self.cancel_task(task_id)
    if cancelled == Cancelled.UNKNOWN:
      raise LookupError("This build is no longer queued or running.")
    return cancelled

  def cancel_builds(self, application_id: int):
    """Cancels the application's builds: those queued are removed, the running one is cancelled."""
    snapshot = self.task_snapshot()
    for task in (*snapshot["running"], *snapshot["queued"]):
      if task["name"] == "build" and tuple(task["key"]) == ("build", str(application_id)):
        self.cancel_task(task["task_id"])

  def is_building(self, application_id: int) -> bool:
    """Whether a build of the application is queued or running."""
    return self.has_task(("build", str(application_id)))

  def online_build_workers(self) -> tuple[list[str], set[str]]:
    """The workers enabled for builds, by hostname, and those of them online now: reachable and set up."""
    enabled = [worker.hostname for worker in Worker.select(Worker.hostname).where(Worker.builds & ~Worker.removing)
               .order_by(Worker.hostname)]
    return enabled, {hostname for hostname in enabled if workable(Tailscale().ssh(hostname), Workers().setup(hostname))}

  def choose_build_worker(self, targets: list[str]) -> str:
    """The worker that builds for a Deploy of `targets` (`build_worker`), by what is known now. A ValueError when no
    worker is enabled for builds, a Conflict when none of them is online."""
    enabled, online = self.online_build_workers()
    if not enabled:
      raise ValueError("A Git application can't be deployed until a worker is enabled for builds.")
    snapshot = self.task_snapshot()
    load = {hostname: sum(build_scope(hostname) in task["scopes"] for task in (*snapshot["running"], *snapshot["queued"]))
            for hostname in enabled}
    chosen = build_worker(enabled, online, targets, load)
    if chosen is None:
      raise Conflict("No worker enabled for builds is online.")
    return chosen

  def build_request(self, application: Application, hostname: str, deploy: DeployConfig, build_id: str) -> dict:
    """The arguments of `add_tasks` for the application's build on `hostname` with the frozen `deploy`, as the task
    `build_id`: it replaces the application's build queued and cancels the one running, whatever they build."""
    key = ("build", str(application.id))
    return dict(task=self.build_application, key=key, name="build", scopes={build_scope(hostname)}, executor="main",
                params={"application_id": application.id, "hostname": hostname}, inputs={"deploy": deploy},
                labels={"Application": f"{application.project.label} / {application.label}", "Worker": hostname},
                task_id=build_id, on_conflict=OnConflict.REPLACE, cancels=(("build", key),))

  async def build_application(self, application_id: int, hostname: str, deploy: DeployConfig):
    """Builds the application's image from its frozen inputs on its build worker and pushes it to that worker's
    registry, recording the build as it starts and ends: once what earlier builds there left running is stopped, its
    ref is resolved to a commit, and an image of that commit and these inputs already in the registry ends it. Nothing
    is done once the application is gone; a worker no longer enabled for builds or set up fails it. A failure is noticed
    once, for the Deploys it holds back, which are refused."""
    url, ref, folder = parse_repo(deploy.repo)
    hash_, build_id = build_hash(deploy), task_id.get()
    refusal = commands.begin_build(build_id, application_id, hostname, ref, hash_) if is_workable(hostname) else "offline"
    if refusal == "application":
      logger.info(f"Application {application_id} was deleted before its build; nothing to do.")
      return
    if refusal is not None:
      self._build_failed(application_id, hostname, f"worker {hostname} {'is not online' if refusal == 'offline' else 'no longer runs builds'}")
    worker, address = Worker.get(Worker.hostname == hostname), Workers().setup_address(hostname)
    # The folder holds the secrets written so far until the build script, which removes it as it ends, takes it over.
    run, left = f"{config.WORKER_TMP_DIR}/build-{new_id()}", True
    files = render_run_files(deploy)
    try:
      await self.stop_build_leftovers(hostname)
      for file in files:
        await Tailscale().sync_file(hostname, config.TEMPLATES_DIR / "worker/file", f"{run}/{file.path}",
                                    {"CONTENT": file.content}, mode=file.mode)
      _, listing = await Tailscale().exec_command(
          hostname, ls_remote_command(url, ref, run, any(file.path == "git.env" for file in files)),
          timeout=config.GIT_RESOLVE_TIMEOUT_SECONDS, unit=BUILD_UNIT, listing=True)
      sha = resolved_sha(ref, listing)
      commands.resolve_build(build_id, sha)
      registry, tag = registry_host(worker.subdomain, get_env("DOMAIN")), build_tag(application_id, sha, hash_)
      repository, reference = tag.split(":")
      _, answer = await Tailscale().exec_command(hostname, manifest_command(registry_url(registry, repository, reference), address),
                                                 timeout=config.REGISTRY_CHECK_TIMEOUT_SECONDS, listing=True)
      status, digest = manifest_answer(answer)
      if status == 200 and digest is not None:
        logger.info(f"{registry}/{tag} is already built, as {digest}.")
      else:
        logger.info(f"Building {sha} ({ref or 'default branch'}) as {registry}/{tag}.")
        await Tailscale().sync_file(hostname, config.TEMPLATES_DIR / "worker/application/build.sh", f"{run}/build.sh",
                                    {"RUN_DIR": run}, mode=0o700,
                                    # After the keys are filled, so a placeholder in an argument is never filled.
                                    formatter=lambda text: text.replace("${BUILD_COMMAND}", render_build(
                                        deploy, build_context(url, sha, folder), f"{registry}/{tag}", run)))
        left = False
        _, lines = await Tailscale().exec_command(hostname, f"{run}/build.sh", timeout=config.BUILD_TIMEOUT_SECONDS,
                                                  unit=BUILD_UNIT)
        digest = pushed_digest(lines)
        logger.info(f"Built and pushed {registry}/{tag} as {digest}.")
      if left:
        await self._remove_run(hostname, run)
        left = False
      # After every await, so a cancel always reaches the handler below while the row is running.
      commands.settle_build(build_id, "succeeded", digest=digest)
    except asyncio.CancelledError:
      commands.settle_build(build_id, "cancelled", commands.CANCELLED)
      raise
    except Exception as error:
      received = WorkerReports().current(hostname)
      memory = received.snapshot.host.mem_total if received is not None else None
      reason = build_failure(str(error) or type(error).__name__, hostname, memory // 2**20 if memory is not None else None,
                             config.WORKER_MEMORY_RESERVE_MB)
      commands.settle_build(build_id, "failed", reason)
      self._build_failed(application_id, hostname, reason)
    finally:
      if left:
        await self._remove_run(hostname, run)

  @staticmethod
  async def _remove_run(hostname: str, run: str):
    """Removes the build's folder; a failure is logged, and the daily temp cleanup removes it."""
    try:
      await Tailscale().exec_command(hostname, f"rm -rf {run}", timeout=30)
    except Exception as error:
      logger.warning(f"The build's folder {run} could not be removed; the daily temp cleanup removes it: {error}")

  def _build_failed(self, application_id: int, hostname: str, reason: str):
    """Notices the build's failure, for the Deploys waiting on it, which are refused, and fails its task."""
    application = Application.select(Application, Project).join(Project).where(Application.id == application_id).first()
    if application is not None:
      Notifications().notify(
          f"The image of {application.project.label} / {application.label} could not be built on worker {hostname}, so "
          f"its Deploy was refused and its containers were left as they were: {reason}", "error",
          f"/projects/{application.project_id}/{application.name}", ("build", str(application_id)))
    raise TaskFailed(reason)

  def request_build_discovery(self, hostname: str):
    """Queues the look at which of the worker's builds its registry no longer holds, under its build lock."""
    self.add_task(task=self.discover_builds, key=("discover_builds", hostname), scopes={build_scope(hostname)},
                  executor="main", params={"hostname": hostname}, labels={"Worker": hostname})

  async def discover_builds(self, hostname: str):
    """Deletes the worker's succeeded builds whose image its registry, asked through its name, says for certain it no
    longer holds (`vanished`), once what earlier builds there left running is stopped. A worker that no longer runs
    builds or isn't set up is left alone, and an answer that proves nothing keeps every row until the next look."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None or not worker.builds or not is_workable(hostname):
      logger.info(f"Worker {hostname} doesn't run builds or isn't online; nothing to discover.")
      return
    address = Workers().setup_address(hostname)
    builds = {build.task_id: build for build in Build.select().where((Build.worker == hostname) & (Build.status == "succeeded"))}
    await self.stop_build_leftovers(hostname)
    if not builds:
      logger.info("No build to look for.")
      return
    registry = registry_host(worker.subdomain, get_env("DOMAIN"))
    manifests = {build_id: registry_url(registry, str(build.application_id), build.digest) for build_id, build in builds.items()}
    probe = registry_url(registry)
    _, lines = await Tailscale().exec_command(hostname, probe_command([probe, *manifests.values()], address),
                                              timeout=config.REGISTRY_CHECK_TIMEOUT_SECONDS + 20 * len(manifests), listing=True)
    answers = {url: code for code, _, url in (line.strip().partition(" ") for line in lines) if url}
    gone = vanished(answers, probe, manifests)
    forgotten = commands.forget_builds(hostname, gone)
    logger.info(f"{len(builds)} builds looked for in {registry}: {forgotten} no longer there"
                + ("" if answers.get(probe) == "200" else f"; the registry answered {answers.get(probe, 'nothing')}, so all are kept") + ".")

  def request_registry_cleanup(self):
    """Queues, for each worker that runs builds and is reachable and set up, the cleanup of its registry, holding its
    build lock and its stack, so no build pushes and no stack repair starts the registry meanwhile."""
    for worker in Worker.select(Worker.hostname).where(Worker.builds):
      if is_workable(worker.hostname):
        self.add_task(task=self.clean_registry, key=("clean_registry", worker.hostname),
                      scopes={build_scope(worker.hostname), stack_scope(worker.hostname)}, executor="main",
                      params={"hostname": worker.hostname}, labels={"Worker": worker.hostname})

  async def clean_registry(self, hostname: str):
    """Deletes from the worker's registry the images no container on any worker uses whose newest build is older than
    `RETENTION_DAYS` or that no build names (`unused_digests`), with their builds' rows, then collects the storage they
    held with the registry stopped. Nothing is deleted while a worker's containers can't be listed, and a worker that no
    longer runs builds or isn't set up is left alone."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None or not worker.builds or not is_workable(hostname):
      logger.info(f"Worker {hostname} doesn't run builds or isn't online; nothing to clean up.")
      return
    address = Workers().setup_address(hostname)
    await self.stop_build_leftovers(hostname)
    await self.stop_leftovers(hostname)
    in_use = set()
    for other in Worker.select(Worker.hostname).where(~Worker.removing):
      if not is_workable(other.hostname):
        logger.info(f"Worker {other.hostname} isn't online, so which images its containers use isn't known; nothing is "
                    "deleted until the next cleanup.")
        return
      try:
        _, lines = await Tailscale().exec_command(other.hostname, "docker ps -a --format '{{.Image}}'", timeout=30,
                                                  listing=True)
      except Exception as error:
        logger.warning(f"The containers on {other.hostname} could not be listed, so nothing is deleted until the next "
                       f"cleanup: {error}")
        return
      in_use |= used_digests(lines)
    registry = registry_host(worker.subdomain, get_env("DOMAIN"))
    _, catalog = await Tailscale().exec_command(hostname, catalog_command(registry, address),
                                                timeout=config.REGISTRY_CHECK_TIMEOUT_SECONDS, listing=True)
    repositories = parse_catalog("".join(catalog))
    tags = parse_tags((await Tailscale().exec_command(
        hostname, tags_command(registry, repositories, address), timeout=config.REGISTRY_CHECK_TIMEOUT_SECONDS + 20 * len(repositories),
        listing=True))[1]) if repositories else {}
    manifests = [registry_url(registry, repository, tag) for repository, listed in tags.items() for tag in listed]
    digests = parse_digests((await Tailscale().exec_command(
        hostname, digests_command(manifests, address), timeout=config.REGISTRY_CHECK_TIMEOUT_SECONDS + 20 * len(manifests),
        listing=True))[1]) if manifests else {}
    held = {}
    for url, digest in digests.items():
      held.setdefault(digest, set()).add(url.split("/v2/", 1)[1].split("/manifests/", 1)[0])
    newest = {digest: started for digest, started in Build.select(Build.digest, fn.MAX(Build.started_at))
              .where((Build.worker == hostname) & Build.digest.in_(list(held))).group_by(Build.digest).tuples()}
    unused = unused_digests(held, in_use, newest, utcnow(), timedelta(days=config.RETENTION_DAYS))
    if not unused:
      logger.info(f"{len(held)} images in {registry}, none to delete.")
      return
    deletes = [registry_url(registry, repository, digest) for digest in sorted(unused) for repository in sorted(held[digest])]
    _, lines = await Tailscale().exec_command(hostname, delete_command(deletes, address),
                                              timeout=config.REGISTRY_CHECK_TIMEOUT_SECONDS + 20 * len(deletes), listing=True)
    answers = {url: code for code, _, url in (line.strip().partition(" ") for line in lines) if url}
    deleted = {digest for digest in unused
               if all(answers.get(registry_url(registry, repository, digest)) in ("202", "404") for repository in held[digest])}
    forgotten = commands.forget_digests(hostname, deleted)
    logger.info(f"{len(deleted)} of {len(held)} images deleted from {registry}, with {forgotten} builds"
                + (f"; {len(unused - deleted)} could not be deleted" if unused - deleted else "") + ".")
    if deleted:
      await Tailscale().exec_command(hostname, collect_command(REGISTRY_CONTAINER, f"{config.WORKER_HOME_DIR}/{REGISTRY_DIR}"),
                                     timeout=config.REGISTRY_COLLECT_TIMEOUT_SECONDS, unit=WORKER_UNIT)
      logger.info("The registry's storage is collected.")
