"""Builds of Git applications' images on build workers, for their Deploys: which worker builds, the build task on its
worker's build lock, and the discovery of the builds whose images a registry no longer holds."""
import logging
from collections.abc import Iterable
from datetime import timedelta

from peewee import fn

import config
from services.applications.deploy_input import DeployConfig
from services.applications.lookup import find_application
from services.applications.updates import applications_changed
from services.builds import commands
from services.builds.decisions import (build_context, build_failure, build_hash, build_tag, build_worker, manifest_answer, parse_catalog,
                                       parse_digests, parse_repo, parse_tags, pushed_digest, resolved_sha, unused_digests, used_digests, vanished)
from services.builds.payload import active_builds, application_reference, finished_build, queued_build, registry_active_builds, registry_images
from services.builds.rendering import (catalog_command, collect_command, delete_command, digests_command, ls_remote_command, manifest_command,
                                       probe_command, registry_url, render_build, render_run_files, tags_command)
from services.containers.commands import replace_build, waiting_for_build
from services.containers.decisions import applied_build
from services.containers.record import Authority
from services.containers.targets import Containers
from services.db.models import Application, Build, Container, Instance, Project, Worker
from services.history import record_worker_event
from services.notification import Notifications
from services.tailscale import Tailscale
from services.updates import Fact, Updates, UpdateSource
from services.worker_reports import WorkerReports
from services.workers.rendering import BUILD_UNIT, LOCAL_REGISTRY, REGISTRY_CONTAINER, REGISTRY_DIR, build_scope, registry_host
from services.workers.state import is_workable
from utils.cancel import TaskCancelled, shield_cancel
from utils.common import get_env, new_id, utcnow
from utils.errors import Conflict
from utils.logging import TaskFailed, task_id
from utils.queue import Cancelled, OnConflict, Outcome

logger = logging.getLogger(__name__)


class BuildsMixin:
  def builds_queue_facts(self) -> list[Fact]:
    """The builds queued or running per application and registry cleanups per worker: each affected application's
    pages and build worker's page are shown again whenever they change."""
    previous_active = {}
    previous_cleanups = frozenset()

    def active_changed(current):
      nonlocal previous_active
      changed_ids = {app_id for app_id in set(current) | set(previous_active)
                     if current.get(app_id) != previous_active.get(app_id)}
      applications_changed(changed_ids)
      affected_workers = {build["worker"] for app_id in changed_ids
                          for build in (*current.get(app_id, ()), *previous_active.get(app_id, ()))
                          if build["worker"]}
      for hostname in affected_workers:
        Updates().changed(UpdateSource.WORKER_ENTRY, hostname)
      previous_active = current

    def active_by_app():
      grouped = {}
      for build in active_builds(self.task_snapshot()):
        grouped.setdefault(build["application_id"], []).append(build)
      return grouped

    def cleanups():
      snapshot = self.task_snapshot()
      return frozenset(task["key"][1] for task in (*snapshot["running"], *snapshot["queued"])
                       if task["name"] == "clean_registry" and len(task["key"]) > 1)

    def cleanups_changed(current):
      nonlocal previous_cleanups
      for hostname in current ^ previous_cleanups:
        Updates().changed(UpdateSource.WORKER_ENTRY, hostname)
      previous_cleanups = current

    return [Fact(active_by_app, on_change=active_changed), Fact(cleanups, on_change=cleanups_changed)]

  def latest_build(self, application: Application) -> dict | None:
    """The application's active build (running first, else queued), or its newest finished build; None for non-Git
    applications or before any build has run."""
    if application.type != "git":
      return None
    active = [build for build in active_builds(self.task_snapshot()) if build["application_id"] == application.id]
    if active:
      row = Build.get_or_none(Build.task_id == active[0]["task_id"])
      return queued_build(active[0], row)
    newest_first = (Build.started_at.desc(), Build.task_id.desc())
    row = (Build.select().where((Build.application == application.id) & (Build.status != "running"))
           .order_by(*newest_first).first())
    return finished_build(row) if row else None

  def application_builds(self, project: str, name: str) -> dict:
    """The application's builds: those running and queued in their turn, each with the Deploys waiting on it, and
    those that ended, newest first, as many as a list holds, with the workers whose containers currently run each;
    a LookupError when there is no such application."""
    application = find_application(project, name)
    active = [build for build in active_builds(self.task_snapshot()) if build["application_id"] == application.id]
    rows = {row.task_id: row for row in Build.select().where(Build.task_id.in_([build["task_id"] for build in active]))}
    instance = Instance.get()
    deployed_on = {}
    for container in (Container.select(Container.id, Container.worker)
                      .where(Container.application == application.id).order_by(Container.worker)):
      build_id = applied_build(Containers().target(container.id), Authority(instance.id, instance.state_generation, container.id))
      if build_id:
        deployed_on.setdefault(build_id, []).append(container.worker_id)
    newest_first = (Build.started_at.desc(), Build.task_id.desc())
    finished = (Build.select().where((Build.application == application.id) & (Build.status != "running"))
                .order_by(*newest_first).limit(config.LIST_MAX_ROWS))
    return {
        "application": application_reference(application),
        "active": [queued_build(build, rows.get(build["task_id"])) for build in active],
        "finished": [finished_build(row, deployed_on.get(row.task_id, ())) for row in finished],
    }

  def build_labels_changed(self, application_ids: Iterable[int]):
    """Notifies build workers whose registry currently lists a queued or running build of any application in
    `application_ids`, so label edits reach queued builds that have no Build row yet."""
    ids = set(application_ids)
    if not ids:
      return
    workers = {build["worker"] for build in active_builds(self.task_snapshot())
               if build["application_id"] in ids and build["worker"]}
    for hostname in sorted(workers):
      Updates().changed(UpdateSource.WORKER_CONTAINERS, hostname)

  def project_edited(self, project: str, changed: set[str]):
    """After a project's edit changed these fields: notifies build workers listing queued builds of its
    applications when the project's label changed."""
    if "label" not in changed:
      return
    self.build_labels_changed(app.id for app in Application.select(Application.id).where(Application.project == project))

  def worker_registry(self, worker: Worker) -> dict | None:
    """The build worker's registry as its Worker page shows it: its internal address, whether cleanup is queued or
    running, active builds on this worker, and succeeded builds currently held in its registry with where each is
    deployed. None for a worker not enabled for builds."""
    if not worker.builds:
      return None
    snapshot = self.task_snapshot()
    cleaning = any(task["name"] == "clean_registry" and tuple(task["key"]) == ("clean_registry", worker.hostname)
                   for task in (*snapshot["running"], *snapshot["queued"]))
    active = [build for build in active_builds(snapshot) if build["worker"] == worker.hostname]
    active_rows = {row.task_id: row for row in Build.select().where(
        Build.task_id.in_([build["task_id"] for build in active]))} if active else {}
    active_apps = {app.id: app for app in Application.select(Application, Project).join(Project).where(
        Application.id.in_({build["application_id"] for build in active}))} if active else {}
    stored = list(Build.select(Build, Application, Project).join(Application).join(Project)
                  .where((Build.worker == worker.hostname) & (Build.status == "succeeded"))
                  .order_by(Build.finished_at.desc(), Build.task_id.desc()))
    containers = (Container.select(Container.id, Container.worker).where(
        Container.application.in_({row.application_id for row in stored})).order_by(Container.worker)) if stored else ()
    instance = Instance.get()
    applied = [(container.worker_id, build_id) for container in containers
               if (build_id := applied_build(Containers().target(container.id),
                                             Authority(instance.id, instance.state_generation, container.id)))]
    return {"host": registry_host(worker.subdomain, get_env("DOMAIN")), "cleaning": cleaning,
            "active_builds": registry_active_builds(active, active_rows, active_apps),
            "images": registry_images(stored, applied, config.LIST_MAX_ROWS)}

  def cancel_build(self, application_id: int, build_id: str) -> Cancelled:
    """Cancels the build of `application_id` queued or running as the task `build_id`, never another of it or of another
    application: removed while queued, else its running unit stopped by its own cleanup, which records it cancelled. A
    LookupError when no build of that application and id is queued or running."""
    key = ("build", str(application_id))
    snapshot = self.task_snapshot()
    if not any(task["task_id"] == build_id and task["name"] == "build" and tuple(task["key"]) == key
               for task in (*snapshot["running"], *snapshot["queued"])):
      raise LookupError("This build is no longer in progress.")
    cancelled = self.cancel_task(build_id)
    if cancelled == Cancelled.UNKNOWN:
      raise LookupError("This build is no longer in progress.")
    return cancelled

  def cancel_builds(self, application_id: int):
    """Cancels the application's builds: those queued are removed, the running one is cancelled."""
    snapshot = self.task_snapshot()
    for task in (*snapshot["running"], *snapshot["queued"]):
      if task["name"] == "build" and tuple(task["key"]) == ("build", str(application_id)):
        self.cancel_task(task["task_id"])

  def online_build_workers(self) -> tuple[list[str], set[str]]:
    """The workers enabled for builds, by hostname, and those of them online now: reachable and set up."""
    enabled = [worker.hostname for worker in Worker.select(Worker.hostname).where(Worker.builds & ~Worker.removing)
               .order_by(Worker.hostname)]
    return enabled, {hostname for hostname in enabled if is_workable(hostname)}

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

  def request_build_again(self, application: Application, lost: str, deploy: DeployConfig):
    """Queues a new build in place of `lost`, which a restart cut off, and has every Deploy that waits for that one wait
    for the new one. Nothing while another build of the application is queued or running, which it must not cancel. Raises
    as `choose_build_worker` does."""
    build_id = new_id()
    hostname = self.choose_build_worker([container.worker_id for container in waiting_for_build(application.id, lost)])
    added = self.add_task(**{**self.build_request(application, hostname, deploy, build_id),
                             "on_conflict": OnConflict.DEDUP, "cancels": ()})
    if added.outcome == Outcome.ACCEPTED:
      # After it is queued: cut off in between, the lost build is still the one to ask again.
      replace_build(application.id, lost, build_id)
      logger.info(f"Builds {application.project.label} / {application.label} again: build {lost} was cut off.")

  async def build_application(self, application_id: int, hostname: str, deploy: DeployConfig):
    """Builds the application's image from its frozen inputs on its build worker and pushes it to that worker's
    registry, recording the build as it starts and ends: once what earlier builds there left running is stopped, its
    ref is resolved to a commit, and an image of that commit and these inputs already in the registry ends it. Nothing
    is done once the application is gone; a worker no longer enabled for builds or set up fails it. A failure is noticed
    once, for the Deploys it holds back, which are refused."""
    url, ref, folder = parse_repo(deploy.repo)
    hash_, build_id = build_hash(deploy), task_id.get()
    refusal = commands.begin_build(build_id, application_id, hostname, ref, hash_, url) if is_workable(hostname) else "offline"
    if refusal == "application":
      logger.info(f"Application {application_id} was deleted before its build; nothing to do.")
      return
    if refusal is not None:
      self._build_failed(application_id, hostname, f"worker {hostname} {'is not online' if refusal == 'offline' else 'no longer runs builds'}")
    # The folder holds the secrets written so far until the build script, which removes it as it ends, takes it over.
    run, left = f"{config.WORKER_TMP_DIR}/build-{new_id()}", False
    try:
      files = render_run_files(deploy)
      await Tailscale().stop_unit(hostname, BUILD_UNIT)
      left = True
      for file in files:
        await Tailscale().sync_file(hostname, config.TEMPLATES_DIR / "worker/file", f"{run}/{file.path}",
                                    {"CONTENT": file.content}, mode=file.mode)
      _, listing = await Tailscale().exec_command(
          hostname, ls_remote_command(url, ref, run, any(file.path == "git.env" for file in files)),
          timeout=config.GIT_RESOLVE_TIMEOUT_SECONDS, unit=BUILD_UNIT, listing=True)
      sha = resolved_sha(ref, listing)
      commands.resolve_build(build_id, sha)
      tag = build_tag(application_id, sha, hash_)
      repository, reference = tag.split(":")
      _, answer = await Tailscale().exec_command(hostname, manifest_command(registry_url(repository, reference)),
                                                 timeout=config.REGISTRY_CHECK_TIMEOUT_SECONDS, listing=True)
      status, digest = manifest_answer(answer)
      if status == 200 and digest is not None:
        logger.info(f"{tag} is already built, as {digest}.")
      else:
        logger.info(f"Building {sha} ({ref or 'default branch'}) as {tag}.")
        await Tailscale().sync_file(hostname, config.TEMPLATES_DIR / "worker/application/build.sh", f"{run}/build.sh",
                                    {"RUN_DIR": run}, mode=0o700,
                                    # After the keys are filled, so a placeholder in an argument is never filled.
                                    formatter=lambda text: text.replace("${BUILD_COMMAND}", render_build(
                                        deploy, build_context(url, sha, folder), f"{LOCAL_REGISTRY}/{tag}", run)))
        _, lines = await Tailscale().exec_command(hostname, f"{run}/build.sh", timeout=config.BUILD_TIMEOUT_SECONDS,
                                                  unit=BUILD_UNIT)
        left = False
        digest = pushed_digest(lines)
        logger.info(f"Built and pushed {tag} as {digest}.")
      if left:
        await self._remove_run(hostname, run)
        left = False
      # After every await, so a cancel always reaches the handler below while the row is running.
      commands.settle_build(build_id, "succeeded", digest=digest)
    except TaskCancelled as cancelled:
      if cancelled.shutdown:
        commands.settle_build(build_id, "interrupted", commands.INTERRUPTED)
      else:
        commands.settle_build(build_id, "cancelled", commands.CANCELLED)
      raise
    except Exception as error:
      received = WorkerReports().current(hostname)
      memory = received.snapshot.host.mem_total if received is not None else None
      reason = build_failure(str(error) or type(error).__name__, hostname, memory // 2**20 if memory is not None else None,
                             config.WORKER_MEMORY_RESERVE_MB)
      commands.settle_build(build_id, "failed", reason)
      self._build_failed(application_id, hostname, reason, build_id)
    finally:
      if left:
        with shield_cancel():
          await self._remove_run(hostname, run)

  @staticmethod
  async def _remove_run(hostname: str, run: str):
    """Removes the build's folder; a failure is logged, and the daily temp cleanup removes it."""
    try:
      await Tailscale().exec_command(hostname, f"rm -rf {run}", timeout=30)
    except Exception as error:
      logger.warning(f"The build's folder {run} could not be removed; the daily temp cleanup removes it: {error}")

  def _build_failed(self, application_id: int, hostname: str, reason: str, build_id: str | None = None):
    """Notices the build's failure, for the Deploys waiting on it, which are refused, and fails its task."""
    application = Application.select(Application, Project).join(Project).where(Application.id == application_id).first()
    if application is not None:
      page = f"/applications/{application.project_id}/{application.name}/builds"
      if build_id:
        page = f"{page}?build={build_id}"
      Notifications().notify(
          f"The image of {application.project.label} / {application.label} could not be built on worker {hostname}, so "
          f"its Deploy was refused and its containers were left as they were: {reason}", "error",
          page, ("build", str(application_id)))
    raise TaskFailed(reason)

  def request_build_discovery(self, hostname: str):
    """Queues the look at which of the worker's builds its registry no longer holds, under its build lock."""
    self.add_task(task=self.discover_builds, key=("discover_builds", hostname), scopes={build_scope(hostname)},
                  executor="main", params={"hostname": hostname}, labels={"Worker": hostname})

  async def discover_builds(self, hostname: str):
    """Deletes the worker's succeeded builds whose image its registry, asked on the worker's loopback, says for certain
    it no longer holds (`vanished`), once what earlier builds there left running is stopped. A worker that no longer runs
    builds or isn't set up is left alone, and an answer that proves nothing keeps every row until the next look."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None or not worker.builds or not is_workable(hostname):
      logger.info(f"Worker {hostname} doesn't run builds or isn't online; nothing to discover.")
      return
    builds = {build.task_id: build for build in Build.select().where((Build.worker == hostname) & (Build.status == "succeeded"))}
    await Tailscale().stop_unit(hostname, BUILD_UNIT)
    if not builds:
      logger.info("No build to look for.")
      return
    manifests = {build_id: registry_url(str(build.application_id), build.digest) for build_id, build in builds.items()}
    probe = registry_url()
    _, lines = await Tailscale().exec_command(hostname, probe_command([probe, *manifests.values()]),
                                              timeout=config.REGISTRY_CHECK_TIMEOUT_SECONDS + 20 * len(manifests), listing=True)
    answers = {url: code for code, _, url in (line.strip().partition(" ") for line in lines) if url}
    gone = vanished(answers, probe, manifests)
    forgotten = commands.forget_builds(hostname, gone)
    logger.info(f"{len(builds)} builds looked for in its registry: {forgotten} no longer there"
                + ("" if answers.get(probe) == "200" else f"; the registry answered {answers.get(probe, 'nothing')}, so all are kept") + ".")

  def _queue_registry_cleanup(self, hostname: str):
    return self.add_task(task=self.clean_registry, key=("clean_registry", hostname),
                         scopes={build_scope(hostname)}, executor="main",
                         params={"hostname": hostname}, labels={"Worker": hostname})

  def request_worker_registry_cleanup(self, hostname: str) -> str:
    """Queues cleanup of a single build worker's registry after checking it exists, runs builds, and is online."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None:
      raise LookupError("Worker not found.")
    if not worker.builds:
      raise Conflict("This worker is not enabled for builds.")
    if not is_workable(hostname):
      raise Conflict("This worker is not online.")
    return self._queue_registry_cleanup(hostname).task_id

  def request_registry_cleanup(self):
    """Queues, for each worker that runs builds and is reachable and set up, the cleanup of its registry, holding its
    build lock, so no build pushes and no registry repair restarts the registry meanwhile."""
    for worker in Worker.select(Worker.hostname).where(Worker.builds):
      if is_workable(worker.hostname):
        self._queue_registry_cleanup(worker.hostname)

  async def clean_registry(self, hostname: str):
    """Deletes from the worker's registry the images no container on any worker uses whose newest build is older than
    `RETENTION_DAYS` or that no build names (`unused_digests`), with their builds' rows, then collects the storage they
    held with the registry stopped. Nothing is deleted while a worker's containers can't be listed, and a worker that no
    longer runs builds or isn't set up is left alone."""
    worker = Worker.get_or_none(Worker.hostname == hostname)
    if worker is None or not worker.builds or not is_workable(hostname):
      logger.info(f"Worker {hostname} doesn't run builds or isn't online; nothing to clean up.")
      return
    try:
      await Tailscale().stop_unit(hostname, BUILD_UNIT)
      in_use = set()
      for other in list(Worker.select(Worker.hostname).where(~Worker.removing)):
        if not is_workable(other.hostname):
          logger.info(f"Worker {other.hostname} isn't online, so which images its containers use isn't known; nothing is "
                      "deleted until the next cleanup.")
          record_worker_event(hostname, "registry_cleanup", "rejected",
                              reason={"worker": other.hostname, "detail": "worker is not online"})
          return
        try:
          _, lines = await Tailscale().exec_command(other.hostname, "docker ps -a --format '{{.Image}}'", timeout=30,
                                                    listing=True)
        except Exception as error:
          logger.warning(f"The containers on {other.hostname} could not be listed, so nothing is deleted until the next "
                         f"cleanup: {error}")
          record_worker_event(hostname, "registry_cleanup", "rejected",
                              reason={"worker": other.hostname, "error": str(error)})
          return
        in_use |= used_digests(lines)
      _, catalog = await Tailscale().exec_command(hostname, catalog_command(),
                                                  timeout=config.REGISTRY_CHECK_TIMEOUT_SECONDS, listing=True)
      repositories = parse_catalog("".join(catalog))
      tags = parse_tags((await Tailscale().exec_command(
          hostname, tags_command(repositories), timeout=config.REGISTRY_CHECK_TIMEOUT_SECONDS + 20 * len(repositories),
          listing=True))[1]) if repositories else {}
      manifests = [registry_url(repository, tag) for repository, listed in tags.items() for tag in listed]
      digests = parse_digests((await Tailscale().exec_command(
          hostname, digests_command(manifests), timeout=config.REGISTRY_CHECK_TIMEOUT_SECONDS + 20 * len(manifests),
          listing=True))[1]) if manifests else {}
      held = {}
      for url, digest in digests.items():
        held.setdefault(digest, set()).add(url.split("/v2/", 1)[1].split("/manifests/", 1)[0])
      newest = {digest: started for digest, started in Build.select(Build.digest, fn.MAX(Build.started_at))
                .where((Build.worker == hostname) & Build.digest.in_(list(held))).group_by(Build.digest).tuples()}
      unused = unused_digests(held, in_use, newest, utcnow(), timedelta(days=config.RETENTION_DAYS))
      if not unused:
        logger.info(f"{len(held)} images in its registry, none to delete.")
        record_worker_event(hostname, "registry_cleanup", "succeeded", reason={"deleted": 0, "kept": len(held)})
        return
      deletes = [registry_url(repository, digest) for digest in sorted(unused) for repository in sorted(held[digest])]
      try:
        _, lines = await Tailscale().exec_command(
            hostname, delete_command(deletes),
            timeout=config.REGISTRY_CHECK_TIMEOUT_SECONDS + 20 * len(deletes), unit=BUILD_UNIT)
      except Exception:
        self.request_build_discovery(hostname)
        raise
      answers = {url: code for code, _, url in (line.strip().partition(" ") for line in lines) if url}
      deleted = {digest for digest in unused
                 if all(answers.get(registry_url(repository, digest)) in ("202", "404") for repository in held[digest])}
      forgotten = commands.forget_digests(hostname, deleted)
      logger.info(f"{len(deleted)} of {len(held)} images deleted from its registry, with {forgotten} builds"
                  + (f"; {len(unused - deleted)} could not be deleted" if unused - deleted else "") + ".")
      if deleted:
        await Tailscale().exec_command(hostname, collect_command(REGISTRY_CONTAINER, f"{config.WORKER_HOME_DIR}/{REGISTRY_DIR}"),
                                       timeout=config.REGISTRY_COLLECT_TIMEOUT_SECONDS, unit=BUILD_UNIT)
        logger.info("The registry's storage is collected.")
      record_worker_event(hostname, "registry_cleanup", "succeeded",
                          reason={"deleted": len(deleted), "kept": len(held) - len(deleted)})
    except Exception as error:
      record_worker_event(hostname, "registry_cleanup", "failed", reason={"error": str(error)})
      raise
