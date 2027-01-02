"""Builds of Git applications on build workers and the Deploys that run them by digest, against the real queue and a
worker whose commands run in a local shell (`test_containers.Worker`)."""
import asyncio
import base64
import json
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

import config
from services.applications.deploy_input import capture_deploy_config
from services.builds.commands import INTERRUPTED
from services.builds.decisions import build_hash
from services.containers.targets import Containers
from services.db.models import Application, Build, Container, Instance, Project, Task, Worker
from services.manager.backup_catalog import BackupCatalogMixin
from services.manager.lifecycle import Refused
from services.tailscale import Tailscale
from services.updates import Updates, UpdateSource
from services.worker_reports import HostReading, Snapshot, WorkerReports
from services.workers import commands as worker_commands
from services.workers.decisions import WorkerFacts, decide_worker, report_of
from services.workers.rendering import BUILD_UNIT, LOCAL_REGISTRY, build_scope
from services.workers.state import Workers
from tests.services.manager.test_containers import BUILT, MANAGER, NEW_BOOT_ID, SHA, Lifecycle
from tests.services.manager.test_containers import Worker as ShellWorker
from tests.services.manager.test_containers import (crash_after_outcome, deployed, events, intent, place, placement_file, report_memory,
                                                    report_runtime, restart, run_deploy, worker_record)
from utils.cancel import cancel_token, cancellable_sleep
from utils.common import utcnow
from utils.errors import Conflict
from utils.logging import TaskFailed, task_id
from utils.queue import Cancelled

pytestmark = pytest.mark.usefixtures("thread_connections", "in_task")

REGISTRY = "registry.red.int.example.test"
REPO = "https://github.com/user/api.git"


@pytest.fixture
def worker_host(register, tmp_path, monkeypatch):
  monkeypatch.setattr(config, "WORKER_HOME_DIR", str(tmp_path / "home"))
  monkeypatch.setattr(config, "WORKER_TMP_DIR", str(tmp_path / "home" / "tmp"))
  return register(Tailscale, ShellWorker(tmp_path))


@pytest.fixture
def manager():
  manager = Lifecycle()
  yield manager
  manager.pool.shutdown(wait=False, cancel_futures=True)


@pytest.fixture
def container(application, worker):
  return Container.create(application=application, worker=worker)


@pytest.fixture
def in_task():
  token = task_id.set("t1")
  yield
  task_id.reset(token)


@pytest.fixture
def builder(worker, worker_host):
  """w1 runs builds and is set up."""
  Worker.update(builds=True).where(Worker.hostname == "w1").execute()
  Workers().record_setup("w1", "succeeded", "100.64.0.2")
  return "w1"


@pytest.fixture
def git(application):
  Application.update(type="git", image=None, repo=f"{REPO}#main").where(Application.id == application.id).execute()
  return Application.get_by_id(application.id)


@pytest.fixture
def running(worker_host, container):
  """The container running its deployment d0, as its record says."""
  place(container, deployed(container))
  worker_host.run(container, "running d0")
  return "running d0"


async def drain(manager, seconds=30):
  """Start what can start until nothing runs or waits, failing after `seconds`."""
  deadline = time.monotonic() + seconds
  while True:
    manager.task_queue.dispatch_tick()
    snapshot = manager.task_queue.snapshot()
    if not snapshot["running"] and not snapshot["queued"]:
      return
    if time.monotonic() > deadline:
      raise AssertionError(f"still busy after {seconds}s: {snapshot}")
    await asyncio.sleep(0)


def build_of(task_id):
  return Build.get_or_none(Build.task_id == task_id)


def tag(application):
  return f"{application.id}:{SHA}-{build_hash(capture_deploy_config(application.id))}"


def queued(manager):
  return [(task["name"], task["key"], task["after"], task["params"]) for task in manager.task_queue.snapshot()["queued"]]


class TestDeploy:
  async def test_a_git_deploy_builds_on_its_build_worker_pushes_and_runs_the_image_by_digest(
          self, manager, worker_host, container, git, builder, notices):
    task = manager.request_deploy(container.id)
    [(name, key, waits, params), (deploy, deploy_key, after, deploy_params)] = queued(manager)
    assert (name, key, waits, params["hostname"]) == ("build", ["build", str(git.id)], None, "w1")
    assert (deploy, deploy_key, deploy_params) == ("deploy", ["lifecycle", container.id], {"container_id": container.id, "build": after})
    assert manager.task_queue.snapshot()["queued"][1]["task_id"] == task
    assert manager.task_queue.snapshot()["queued"][0]["task_id"] == after
    await drain(manager)

    build = build_of(after)
    assert (build.status, build.ref, build.sha, build.digest, build.worker_id, build.reason) == (
        "succeeded", "main", SHA, BUILT, "w1", None)
    arguments = (worker_host.state / "build-arguments").read_text().split()
    assert arguments[arguments.index("--tag") + 1] == f"{LOCAL_REGISTRY}/{tag(git)}"
    assert arguments[arguments.index("--cgroup-parent") + 1] == "/sage.slice/sage-apps.slice"
    assert "--push" in arguments and arguments[-1] == f"{REPO}#{SHA}"
    assert (worker_host.state / "ls-remote-arguments").read_text().split()[-4:] == [
        REPO, "refs/tags/main^{}", "refs/tags/main", "refs/heads/main"]
    image = f"{LOCAL_REGISTRY}/{tag(git)}@{BUILT}"
    assert (worker_host.state / "pulled").read_text().split() == [image]
    assert f'image: "{image}"' in placement_file(container, "docker-compose.yml").read_text()
    record = worker_record(container)
    assert (record.applied.image, record.applied.build, record.settled.runtime_goal) == (image, after, "running")
    assert events(container)[-1] == ("deploy", "succeeded", {
        "image": image, "build": after, "ref": "main", "commit": SHA, "version": f"main ({SHA[:7]})"})
    assert not any(Path(config.WORKER_TMP_DIR).glob("build-*"))
    assert [(level, content) for level, content, _ in notices()] == [("success", f"Demo / Web on w1 deployed main ({SHA[:7]}).")]

  async def test_a_deploy_on_another_worker_pulls_from_the_build_workers_registry_by_its_name(
          self, manager, worker_host, git, builder, application):
    other = Container.create(application=application, worker=Worker.create(hostname="w2", subdomain="blue"))
    manager.request_deploy(other.id)
    await drain(manager)
    image = f"{REGISTRY}/{tag(git)}@{BUILT}"
    assert (worker_host.state / "pulled").read_text().split() == [image]
    assert worker_record(other).applied.image == image

  async def test_an_image_its_registry_holds_already_is_not_built_again(self, manager, worker_host, container, git, builder):
    manager.request_deploy(container.id)
    await drain(manager)
    (worker_host.state / "build-arguments").unlink()
    manager.request_deploy(container.id)
    await drain(manager)
    builds = list(Build.select().order_by(Build.started_at))
    assert [(build.status, build.digest) for build in builds] == [("succeeded", BUILT), ("succeeded", BUILT)]
    assert not (worker_host.state / "build-arguments").exists()
    assert worker_record(container).applied.build == builds[1].task_id
    assert all(url.startswith(f"http://{LOCAL_REGISTRY}/v2/") for url in (worker_host.state / "curled").read_text().split())

  async def test_a_git_token_resolves_the_ref_from_a_private_env_and_every_secret_is_gone_after(
          self, manager, worker_host, container, git, builder):
    Application.update(build_secrets="GIT_AUTH_TOKEN=s3cr3t-t0ken\nNPM=abc").where(Application.id == git.id).execute()
    manager.request_deploy(container.id)
    await drain(manager)
    assert "s3cr3t-t0ken" not in (worker_host.state / "ls-remote-arguments").read_text()
    token = base64.b64encode(b"x-access-token:s3cr3t-t0ken").decode()
    assert (worker_host.state / "git-env").read_text() == (
        f"GIT_CONFIG_COUNT=1\nGIT_CONFIG_KEY_0=http.extraHeader\nGIT_CONFIG_VALUE_0=Authorization: basic {token}\n")
    assert [(worker_host.state / f"secret-{name}").read_text() for name in ("GIT_AUTH_TOKEN", "NPM")] == ["s3cr3t-t0ken", "abc"]
    assert not any(Path(config.WORKER_TMP_DIR).glob("build-*"))

  async def test_a_docker_auth_config_pulls_its_base_images_keeping_buildx_state_and_plugins_in_the_workers_folder(
          self, manager, worker_host, container, git, builder):
    Application.update(env='DOCKER_AUTH_CONFIG={"auths":{"ghcr.io":{"auth":"eA=="}}}').where(Application.id == git.id).execute()
    manager.request_deploy(container.id)
    await drain(manager)
    content, mode = (worker_host.state / "build-config").read_text().splitlines()
    assert (json.loads(content), mode) == (
        {"auths": {"ghcr.io": {"auth": "eA=="}}, "cliPluginsExtraDirs": ["/root/.docker/cli-plugins"]}, "600")
    assert (worker_host.state / "build-buildx-config").read_text() == "/root/.docker/buildx\n"
    assert not (worker_host.state / "pull-config").exists()
    assert not any(Path(config.WORKER_TMP_DIR).glob("build-*"))

  async def test_a_build_without_a_docker_auth_config_uses_the_workers_own_login(self, manager, worker_host, container, git,
                                                                                 builder):
    manager.request_deploy(container.id)
    await drain(manager)
    assert not (worker_host.state / "build-config").exists()

  async def test_a_build_with_null_plugin_folders_in_docker_auth_config_succeeds(self, manager, worker_host, container,
                                                                                 git, builder):
    Application.update(env='DOCKER_AUTH_CONFIG={"auths":{"ghcr.io":{"auth":"eA=="}},"cliPluginsExtraDirs":null}').where(
        Application.id == git.id).execute()
    manager.request_deploy(container.id)
    await drain(manager)
    [build] = Build.select()
    assert build.status == "succeeded"
    config_text, mode = (worker_host.state / "build-config").read_text().splitlines()
    assert (json.loads(config_text), mode) == (
        {"auths": {"ghcr.io": {"auth": "eA=="}}, "cliPluginsExtraDirs": ["/root/.docker/cli-plugins"]}, "600")


class TestFailures:
  async def test_a_rendering_failure_after_begin_build_settles_the_row_and_refuses_the_deploy(
          self, manager, worker_host, container, git, builder, running, notices, monkeypatch):
    from services.applications.deploy_input import capture_deploy_config

    bad = replace(capture_deploy_config(git.id), docker_auth_config='{"cliPluginsExtraDirs":123}')
    remote_calls = []
    real_exec = worker_host.exec_command

    async def tracked_exec(*args, **kwargs):
      remote_calls.append(args)
      return await real_exec(*args, **kwargs)

    monkeypatch.setattr(worker_host, "exec_command", tracked_exec)
    build_id = "b-render-fail"
    manager.add_tasks(
        manager.build_request(git, "w1", bad, build_id),
        manager.lifecycle_request(container, "deploy", manager.deploy_container, {"deploy": bad}, {"build": build_id},
                                  after=build_id))
    await drain(manager)
    build = build_of(build_id)
    assert build.status == "failed" and "cliPluginsExtraDirs" in build.reason
    assert Build.select().where(Build.status == "running").count() == 0
    assert not any("rm -rf" in cmd or "build" in cmd for _, cmd in remote_calls)
    assert (worker_record(container), worker_host.runtime(container), intent(container)) == (deployed(container), running, None)
    [(action, transition, reason)] = events(container)
    assert (action, transition, reason["refusal"]) == ("deploy", "rejected", "build_failed")
    assert len(notices()) == 1

  async def test_a_failed_build_is_noticed_once_and_its_deploys_are_refused_untouched_without_their_own(
          self, manager, worker_host, container, git, builder, running, notices):
    (worker_host.state / "build-fails").write_text("ERROR: failed to solve: failed to read dockerfile\n")
    manager.request_deploy(container.id)
    [(_, _, build_id, _)] = [entry for entry in queued(manager) if entry[0] == "deploy"]
    await drain(manager)
    build = build_of(build_id)
    assert build.status == "failed" and "failed to read dockerfile" in build.reason
    assert (worker_record(container), worker_host.runtime(container), intent(container)) == (deployed(container), running, None)
    [(action, transition, reason)] = events(container)
    assert (action, transition, reason["refusal"], "failed to read dockerfile" in reason["detail"]) == (
        "deploy", "rejected", "build_failed", True)
    [(level, content, link)] = notices()
    assert content.startswith("The image of Demo / Web could not be built on worker w1, so its Deploy was refused and its "
                              "containers were left as they were: ")
    assert (level, "failed to read dockerfile" in content, link) == (
        "error", True, f"{MANAGER}/applications/demo/web/builds?build={build_id}")
    assert not any(Path(config.WORKER_TMP_DIR).glob("build-*"))

  @pytest.mark.parametrize("printed", ['process "/bin/sh -c npm ci" did not complete successfully: exit code: 137', "Killed"])
  async def test_a_build_out_of_memory_says_so_with_the_workers_memory(
          self, manager, worker_host, container, git, builder, printed):
    report_memory(container, 2048)
    (worker_host.state / "build-fails").write_text(printed + "\n")
    manager.request_deploy(container.id)
    await drain(manager)
    [build] = Build.select()
    assert build.reason == ("it ran out of memory on worker w1, which has 2048 MB, 1536 MB of it for its applications and "
                            "their builds")

  @pytest.mark.parametrize("refs, said", [("", "The repository has no branch or tag main."), (None, "could not read Username"),
                                          ("no git", "git: not found")])
  async def test_a_ref_that_cannot_be_resolved_fails_the_build_before_it_builds(
          self, manager, worker_host, container, git, builder, refs, said):
    if refs is None:
      worker_host.flag("ls-remote-fails")
    elif refs == "no git":
      (worker_host.state.parent / "bin" / "git").write_text('#!/bin/sh\necho "sh: 1: git: not found"\nexit 127\n')
    else:
      (worker_host.state / "refs").write_text(refs)
    manager.request_deploy(container.id)
    await drain(manager)
    [build] = Build.select()
    assert build.status == "failed" and said in build.reason and build.sha is None
    assert not (worker_host.state / "build-arguments").exists()
    assert not any(Path(config.WORKER_TMP_DIR).glob("build-*"))

  async def test_leftover_build_units_are_stopped_first_and_when_they_cannot_be_the_build_fails_before_any_step(
          self, manager, worker_host, container, git, builder):
    worker_host.leave_unit(container.id, prefix=BUILD_UNIT)
    manager.request_deploy(container.id)
    await drain(manager)
    assert worker_host.units() == [] and (worker_host.state / "units-at-build").read_text() == ""
    worker_host.leave_unit(container.id, prefix=BUILD_UNIT)
    worker_host.flag("units-stay")
    (worker_host.state / "ls-remote-arguments").unlink()
    manager.request_deploy(container.id)
    await drain(manager)
    failed = Build.select().where(Build.status == "failed").get()
    assert "exit code 1" in failed.reason
    assert not (worker_host.state / "ls-remote-arguments").exists()

  async def test_a_failed_upload_of_the_build_script_removes_the_secrets_already_written(
          self, manager, worker_host, container, git, builder, monkeypatch):
    Application.update(build_secrets="NPM=abc").where(Application.id == git.id).execute()
    real = worker_host.sync_file

    async def script_upload_fails(hostname, src, dst, *arguments, **options):
      if dst.endswith("/build.sh"):
        raise Exception(f"Syncing file to {hostname} timed out: {dst}")
      return await real(hostname, src, dst, *arguments, **options)

    monkeypatch.setattr(worker_host, "sync_file", script_upload_fails)
    manager.request_deploy(container.id)
    await drain(manager)
    assert "Syncing file" in Build.get().reason
    assert not any(Path(config.WORKER_TMP_DIR).glob("build-*"))

  async def test_a_cancelled_build_records_it_and_its_deploy_is_refused_untouched(
          self, manager, worker_host, container, git, builder, running):
    worker_host.cancels_at = "build.sh"
    manager.request_deploy(container.id)
    await drain(manager)
    [build] = Build.select()
    assert (build.status, build.reason) == ("cancelled", "it was cancelled")
    assert (worker_record(container), worker_host.runtime(container)) == (deployed(container), running)
    assert events(container)[-1][2] == {"refusal": "build_failed", "detail": "it was cancelled"}

  async def test_a_build_interrupted_by_shutdown_records_interrupted_and_cleans_up_under_shield(
          self, manager, worker_host, container, git, builder, running):
    worker_host.cancels_at = "ls-remote"
    worker_host.cancels_shutdown = True
    manager.request_deploy(container.id)
    await drain(manager)
    [build] = Build.select()
    assert (build.status, build.reason) == ("interrupted", "Sage restarted while it ran")
    assert not any(Path(config.WORKER_TMP_DIR).glob("build-*"))

  async def test_a_pull_from_the_registry_that_fails_is_refused_with_a_notice(
          self, manager, worker_host, container, git, builder, running, notices):
    manager.request_deploy(container.id)
    worker_host.flag("pull-fails")
    await drain(manager)
    assert build_of(Build.get().task_id).status == "succeeded"
    assert (worker_record(container), worker_host.runtime(container)) == (deployed(container), running)
    assert events(container)[-1][2]["refusal"] == "pull_failed"
    [(level, content, _)] = notices()
    assert content.startswith("Deploy of Demo / Web on w1 was refused, so it was left as it was: its image could not be pulled")

  async def test_a_pull_from_a_build_worker_removed_meanwhile_is_refused(self, manager, worker_host, container):
    gone = Build(task_id="b1", application=container.application_id, worker="gone", sha=SHA, build_hash="h", digest=BUILT)
    with pytest.raises(Refused) as refused:
      await manager.pull_build(container, gone)
    assert (refused.value.refusal, refused.value.detail) == ("pull_failed", "its build worker gone was removed")
    assert not (worker_host.state / "pulled").exists()

  async def test_a_build_of_an_application_gone_does_nothing_and_on_a_worker_no_longer_building_fails(
          self, manager, worker_host, container, git, builder, notices):
    deploy = capture_deploy_config(git.id)
    manager.add_task(**manager.build_request(git, "w1", deploy, "b1"))
    worker_commands.update_worker("w1", {"builds": False})
    await drain(manager)
    assert build_of("b1") is None
    [(level, content, link)] = notices()
    assert (level, content.endswith(": worker w1 no longer runs builds"), link) == (
        "error", True, f"{MANAGER}/applications/demo/web/builds")


class TestPrepare:
  """The Deploy runs its build only when it succeeded with the Deploy's own inputs."""

  async def deploy(self, manager, container, build_id):
    await run_deploy(manager, container, capture_deploy_config(container.application_id), build_id)

  async def built(self, manager, container, git):
    manager.add_task(**manager.build_request(git, "w1", capture_deploy_config(git.id), "b1"))
    await drain(manager)
    return build_of("b1")

  async def test_a_build_gone_or_of_other_inputs_refuses_it_untouched_with_a_notice(
          self, manager, worker_host, container, git, builder, running, notices):
    await self.built(manager, container, git)
    Application.update(args="CHANGED=1").where(Application.id == git.id).execute()
    with pytest.raises(TaskFailed, match="no image of its inputs was built for it"):
      await self.deploy(manager, container, "b1")
    with pytest.raises(TaskFailed, match="no image of its inputs was built for it"):
      await self.deploy(manager, container, "gone")
    assert (worker_record(container), worker_host.runtime(container)) == (deployed(container), running)
    assert notices() == [(
        "error",
        "Deploy of Demo / Web on w1 was refused, so it was left as it was: no image of its inputs was built for it.",
        f"{MANAGER}/applications/demo/web")]
    assert not (worker_host.state / "pulled").exists()

  async def test_a_build_that_failed_before_recording_its_row_sends_no_second_notice_from_its_deploy(
          self, manager, worker_host, container, git, builder, running, notices):
    manager.request_deploy(container.id)
    build_id = manager.task_queue.snapshot()["queued"][0]["task_id"]
    worker_commands.update_worker("w1", {"builds": False})
    await drain(manager)
    assert build_of(build_id) is None
    assert events(container)[-1] == ("deploy", "rejected", {"refusal": "build_failed"})
    assert len(notices()) == 1 and "could not be built" in notices()[0][1]

  async def test_an_edit_outside_the_build_inputs_still_runs_the_build(self, manager, worker_host, container, git, builder):
    await self.built(manager, container, git)
    Application.update(env="OTHER=1", memory_limit_mb=64).where(Application.id == git.id).execute()
    await self.deploy(manager, container, "b1")
    assert worker_record(container).applied.build == "b1"

  async def test_an_interrupted_build_refuses_it_with_its_reason(self, manager, worker_host, container, git, builder):
    build = await self.built(manager, container, git)
    Build.update(status="interrupted", reason=INTERRUPTED).where(Build.task_id == build.task_id).execute()
    with pytest.raises(TaskFailed, match=f"its image could not be built: {INTERRUPTED}"):
      await self.deploy(manager, container, "b1")

  async def test_leftover_units_are_stopped_before_the_pull(self, manager, worker_host, container, git, builder):
    await self.built(manager, container, git)
    worker_host.leave_unit(container.id)
    await self.deploy(manager, container, "b1")
    assert worker_host.units() == []


class TestRequests:
  def test_a_git_deploy_without_a_build_worker_is_refused_before_anything_is_queued(self, manager, container, git, worker):
    with pytest.raises(ValueError, match="until a worker is enabled for builds"):
      manager.request_deploy(container.id)
    with pytest.raises(ValueError, match="until a worker is enabled for builds"):
      manager.request_deploy_all(git.id)
    assert manager.task_queue.snapshot()["queued"] == []

  def test_build_workers_none_online_refuse_it_with_a_conflict(self, manager, container, git, builder):
    Workers().record_setup("w1", None)
    with pytest.raises(Conflict, match="No worker enabled for builds is online"):
      manager.request_deploy(container.id)
    assert manager.task_queue.snapshot()["queued"] == []

  def test_a_target_that_builds_builds_else_the_least_busy_build_worker(self, manager, container, git, builder, application):
    for hostname, subdomain in (("w2", "blue"), ("w3", "green")):
      Worker.create(hostname=hostname, subdomain=subdomain, builds=True)
      Workers().record_setup(hostname, "succeeded")
    manager.request_deploy(container.id)
    assert queued(manager)[0][3]["hostname"] == "w1"
    other = Container.create(application=application, worker=Worker.create(hostname="w4", subdomain="grey"))
    for task in list(manager.task_queue.snapshot()["queued"]):
      manager.task_queue.cancel_task(task["task_id"])
    manager.add_task(task=manager.discover_builds, key=("discover_builds", "w2"), scopes={build_scope("w2")}, executor="main",
                     params={"hostname": "w2"})
    manager.request_deploy(other.id)
    assert [entry[3]["hostname"] for entry in queued(manager) if entry[0] == "build"] == ["w1"]

  def test_deploy_all_builds_once_and_each_deploy_waits_for_it(self, manager, git, builder, application):
    containers = [Container.create(application=application, worker=hostname) for hostname in ("w1", Worker.create(
        hostname="w2", subdomain="blue").hostname)]
    ids = manager.request_deploy_all(git.id)
    [(name, _, _, _), *deploys] = queued(manager)
    assert name == "build" and len(ids) == 2
    assert {after for _, _, after, _ in deploys} == {params["build"] for _, _, _, params in deploys}
    assert [key[1] for _, key, _, _ in deploys] == [container.id for container in containers]

  async def test_a_new_request_replaces_the_applications_build_queued_and_cancels_the_running_one(
          self, manager, worker_host, container, git, builder, application, monkeypatch):
    other = Container.create(application=application, worker=Worker.create(hostname="w2", subdomain="blue"))
    third = Container.create(application=application, worker=Worker.create(hostname="w3", subdomain="green"))
    release = hold_builds(worker_host, monkeypatch)
    manager.request_deploy(container.id)
    first = manager.task_queue.snapshot()["queued"][0]["task_id"]
    manager.task_queue.dispatch_tick()
    while build_of(first) is None or build_of(first).sha is None:
      await asyncio.sleep(0)
    manager.request_deploy(other.id)
    manager.request_deploy(third.id)
    assert [(name, key[1]) for name, key, _, _ in queued(manager)] == [
        ("deploy", container.id), ("deploy", other.id), ("build", str(git.id)), ("deploy", third.id)]
    release.set()
    await drain(manager)
    assert sorted(build.status for build in Build.select()) == ["cancelled", "succeeded"]
    assert build_of(first).status == "cancelled"
    assert events(container)[-1][2] == {"refusal": "build_failed", "detail": "it was cancelled"}
    assert events(other)[-1][2] == {"refusal": "build_failed", "detail": "it was cancelled"}
    assert worker_record(third).applied.build not in (None, first)

  def test_a_build_queued_or_running_shows_on_the_application_and_its_deploy_waits_for_it(self, manager, container, git, builder):
    assert manager.latest_build(git) is None
    manager.request_deploy(container.id)
    latest = manager.latest_build(git)
    assert latest is not None and latest["status"] == "queued"
    [queued_request] = manager.container_states([container])[container.id].queued
    assert (queued_request.operation, queued_request.after) == ("deploy", manager.task_queue.snapshot()["queued"][0]["task_id"])

  async def test_stop_all_cancels_the_applications_build_once_and_a_stop_of_one_does_not(
          self, manager, worker_host, container, git, builder, application):
    other = Container.create(application=application, worker=Worker.create(hostname="w2", subdomain="blue"))
    manager.request_deploy(container.id)
    manager.request_stop(other.id)
    assert [entry[0] for entry in queued(manager)] == ["build", "deploy", "stop"]
    manager.request_stop_all(git.id)
    assert [entry[0] for entry in queued(manager)] == ["stop", "stop"]

  async def test_stop_all_cancels_the_running_build(self, manager, worker_host, container, git, builder, monkeypatch):
    hold_builds(worker_host, monkeypatch)
    manager.request_deploy(container.id)
    manager.task_queue.dispatch_tick()
    while not Build.select().where(Build.sha.is_null(False)).exists():
      await asyncio.sleep(0)
    manager.request_stop_all(git.id)
    await drain(manager)
    assert Build.get().status == "cancelled" and not (worker_host.state / "build-arguments").exists()


class TestResume:
  async def test_a_deploy_records_its_build_with_its_intent_and_clears_both_at_its_outcome(
          self, manager, worker_host, container, git, builder):
    seen = []
    real = manager.pull_build

    async def pull(container_, build):
      row = Container.get_by_id(container.id)
      seen.append((row.intent, row.intent_params))
      return await real(container_, build)

    manager.pull_build = pull
    manager.request_deploy(container.id)
    [(_, _, build_id, _)] = [entry for entry in queued(manager) if entry[0] == "deploy"]
    await drain(manager)
    [(name, params)] = seen
    assert (name, params) == ("deploy", {"task": params["task"], "build": build_id,
                                         "inputs": capture_deploy_config(git.id).content_hash})
    row = Container.get_by_id(container.id)
    assert (row.intent, row.intent_params) == (None, None)

  async def test_a_resumed_deploy_runs_its_recorded_build_and_builds_nothing(self, manager, worker_host, container, git, builder):
    manager.request_deploy(container.id)
    await drain(manager)
    build_id = worker_record(container).applied.build
    intend(container, build_id)
    manager.request_deploy(container.id, resume=True)
    assert [(name, after, params.get("build")) for name, _, after, params in queued(manager)] == [("deploy", None, build_id)]
    await drain(manager)
    assert Build.select().count() == 1 and worker_record(container).applied.build == build_id

  @pytest.mark.parametrize("change", ["none", "gone", "different build inputs"])
  async def test_a_resume_without_a_build_of_its_inputs_is_not_deployable(self, manager, worker_host, container, git, builder, change):
    manager.request_deploy(container.id)
    await drain(manager)
    build_id = worker_record(container).applied.build
    intend(container, None if change == "none" else build_id)
    if change == "gone":
      Build.delete().execute()
    elif change == "different build inputs":
      Build.update(build_hash="f" * 64).execute()
    with pytest.raises(ValueError, match="no image of its current inputs was built for it"):
      manager.request_deploy(container.id, resume=True)
    assert manager.task_queue.snapshot()["queued"] == []

  async def test_a_resume_while_the_build_worker_is_offline_is_asked_again_later(self, manager, worker_host, container, git, builder):
    manager.request_deploy(container.id)
    await drain(manager)
    intend(container, worker_record(container).applied.build)
    Workers().record_setup("w1", None)
    with pytest.raises(Conflict, match="worker w1, which built its image, is not online"):
      manager.request_deploy(container.id, resume=True)

  async def test_a_deploy_done_before_a_crash_is_not_asked_again_though_its_build_worker_is_offline(
          self, manager, worker_host, container, git, builder, monkeypatch):
    manager.request_deploy(container.id)
    with crash_after_outcome(monkeypatch):
      await drain(manager)
    record = worker_record(container)
    assert intent(container) == "deploy"
    Workers().record_setup("w1", None)
    await restart(worker_host, container)
    assert (intent(container), worker_record(container), Build.select().count()) == (None, record, 1)

  @pytest.mark.parametrize("changed", [False, True])
  async def test_a_deploy_cut_off_runs_its_build_again_only_with_the_same_inputs(
          self, manager, worker_host, container, git, builder, notices, changed):
    worker_host.cancels_at, worker_host.cancels_shutdown = "up -d", True
    manager.request_deploy(container.id)
    await drain(manager)
    worker_host.cancels_at = None
    [build] = Build.select()
    if changed:
      Application.update(env="NEW=1").where(Application.id == git.id).execute()
    await restart(worker_host, container)
    record = worker_record(container)
    assert intent(container) is None and Build.select().count() == 1
    assert (record.applied.build if record.applied else None) == (None if changed else build.task_id)
    assert any("the application configuration changed" in content for _, content, _ in notices()) == changed

  async def test_a_deploy_cut_off_while_it_waits_after_its_build_runs_that_build(self, manager, worker_host, container, git, builder):
    manager.request_deploy(container.id)
    manager.task_queue.dispatch_tick()
    manager.pause_tasks()
    while manager.task_queue.snapshot()["running"]:
      await asyncio.sleep(0)
    [build] = Build.select()
    assert (build.status, [entry[0] for entry in queued(manager)]) == ("succeeded", ["deploy"])
    manager.stop_tasks()
    await restart(worker_host, container)
    assert (intent(container), worker_record(container).applied.build, Build.select().count()) == (None, build.task_id, 1)


@pytest.fixture
def other(git):
  return Container.create(application=git, worker=Worker.create(hostname="w2", subdomain="blue"))


class TestLostBuild:
  """Deploys whose build a restart cut off too."""

  @pytest.fixture
  def restarted(self, worker_host):
    """Starts a new Manager, and looks at the containers until it asks for what is still wanted of those that report."""
    managers = []

    async def start(*containers, looks=2):
      Containers().clear()
      manager = Lifecycle()
      managers.append(manager)
      manager.interrupt_lost_tasks()
      for look in range(looks):
        await self.look(manager, worker_host, *containers)
        if look < looks - 1:
          await drain(manager)
      return manager

    yield start
    for manager in managers:
      manager.pool.shutdown(wait=False, cancel_futures=True)

  @staticmethod
  async def look(manager, worker_host, *containers):
    for container in containers:
      report_runtime(worker_host, container)
    await manager.observe_containers()

  @staticmethod
  def names(manager):
    return [entry[0] for entry in queued(manager)]

  @staticmethod
  def waiting(manager, container):
    state = manager.container_states([Container.get_by_id(container.id)])[container.id]
    return [(request.operation, request.after) for request in state.queued]

  @pytest.mark.parametrize("at", ["queued", "running"])
  async def test_it_is_built_again_and_then_deployed(
          self, manager, worker_host, container, git, builder, running, notices, monkeypatch, at):
    with monkeypatch.context() as patch:
      hold_builds(worker_host, patch)
      manager.request_deploy(container.id)
      lost = manager.task_queue.snapshot()["queued"][0]["task_id"]
      if at == "running":
        await until_resolved(manager, lost)
      manager.stop_tasks()
      while manager.task_queue.snapshot()["running"]:
        await asyncio.sleep(0)
    assert Task.get_by_id(lost).finished_at is None
    await restart(worker_host, container)
    applied = worker_record(container).applied
    assert (intent(container), build_of(applied.build).status, applied.build != lost) == (None, "succeeded", True)
    assert [row.status for row in Build.select().order_by(Build.started_at)] == [*(["interrupted"] if at == "running" else []), "succeeded"]
    assert [level for level, _, _ in notices()] == ["success"]

  async def test_all_its_deploys_share_one_new_build_also_one_whose_worker_returns_later(
          self, manager, worker_host, container, other, git, builder, restarted):
    manager.request_deploy_all(git.id)
    manager.stop_tasks()
    manager = await restarted(container)
    [(name, _, _, _)] = queued(manager)
    [build_id] = [task["task_id"] for task in manager.task_queue.snapshot()["queued"]]
    assert name == "build" and self.waiting(manager, container) == self.waiting(manager, other) == [("deploy", build_id)]
    await self.look(manager, worker_host, container)
    await drain(manager)
    assert (self.waiting(manager, container), worker_record(container)) == ([("deploy", None)], None)
    for _ in range(2):
      await self.look(manager, worker_host, container)
      await drain(manager)
    assert worker_record(container).applied.build == build_id and intent(other) == "deploy"
    for _ in range(2):
      await self.look(manager, worker_host, container, other)
      await drain(manager)
    assert (worker_record(other).applied.build, intent(other), Build.select().count()) == (build_id, None, 1)

  async def test_it_waits_for_a_build_worker_to_be_online_and_is_shown_meanwhile(
          self, manager, worker_host, container, git, builder, running, notices, restarted):
    manager.request_deploy(container.id)
    manager.stop_tasks()
    Workers().record_setup("w1", None)
    manager = await restarted(container)
    assert (self.names(manager), intent(container), notices()) == ([], "deploy", [])
    assert self.waiting(manager, container) == [("deploy", None)]
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    await self.look(manager, worker_host, container)
    assert self.names(manager) == ["build"]

  async def test_the_container_is_started_after_a_reboot_while_its_deploy_waits_and_deployed_then(
          self, manager, worker_host, container, git, builder, running, notices):
    manager.request_deploy(container.id)
    manager.stop_tasks()
    Workers().record_setup("w1", None)
    worker_host.run(container, "exited d0")
    worker_host.boot_id = NEW_BOOT_ID
    await restart(worker_host, container)
    assert (worker_host.runtime(container), intent(container), notices()) == (running, "deploy", [])
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    await restart(worker_host, container)
    assert (intent(container), worker_record(container).applied.build) == (None, Build.get().task_id)

  async def test_without_a_worker_enabled_for_builds_it_is_told(
          self, manager, worker_host, container, git, builder, running, notices, restarted):
    manager.request_deploy(container.id)
    manager.stop_tasks()
    Worker.update(builds=False).execute()
    manager = await restarted(container)
    assert (self.names(manager), intent(container), worker_host.runtime(container)) == ([], None, running)
    [(level, content, _)] = notices()
    assert level == "error" and "until a worker is enabled for builds" in content

  async def test_with_other_inputs_it_is_told_and_not_built(
          self, manager, worker_host, container, git, builder, running, notices, restarted):
    manager.request_deploy(container.id)
    manager.stop_tasks()
    Application.update(env="NEW=1").where(Application.id == git.id).execute()
    manager = await restarted(container)
    assert (self.names(manager), intent(container)) == ([], None)
    assert "the application configuration changed" in notices()[0][1]

  async def test_a_new_build_cut_off_too_is_built_again(self, manager, worker_host, container, git, builder, restarted):
    manager.request_deploy(container.id)
    manager.stop_tasks()
    manager = await restarted(container)
    manager.stop_tasks()
    await restart(worker_host, container)
    assert (intent(container), worker_record(container).settled.result, Build.select().count()) == (None, "succeeded", 1)
    assert Task.select().where((Task.name == "build") & (Task.status == "interrupted")).count() == 2

  async def test_a_new_build_that_fails_is_told_once_and_refuses_the_deploy(
          self, manager, worker_host, container, git, builder, running, notices, restarted):
    manager.request_deploy(container.id)
    manager.stop_tasks()
    manager = await restarted(container)
    worker_host.flag("ls-remote-fails")
    await drain(manager)
    await self.look(manager, worker_host, container)
    await drain(manager)
    assert (intent(container), worker_host.runtime(container), Build.get().status) == (None, running, "failed")
    assert events(container)[-1][:2] == ("deploy", "rejected") and len(notices()) == 1

  async def test_a_new_build_cancelled_drops_the_deploy_with_a_notice(
          self, manager, worker_host, container, git, builder, running, notices, restarted):
    manager.request_deploy(container.id)
    manager.stop_tasks()
    manager = await restarted(container)
    manager.cancel_builds(git.id)
    await self.look(manager, worker_host, container)
    assert (self.names(manager), intent(container), worker_host.runtime(container)) == ([], None, running)
    [(level, content, _)] = notices()
    assert level == "error" and "its build was cancelled" in content

  async def test_a_stop_during_the_new_build_stops_its_container_and_the_build_goes_on_for_the_others(
          self, manager, worker_host, container, other, git, builder, restarted):
    manager.request_deploy_all(git.id)
    manager.stop_tasks()
    manager = await restarted(container, other)
    manager.request_stop(other.id)
    for _ in range(3):
      await drain(manager)
      await self.look(manager, worker_host, container, other)
    assert (worker_record(container).settled.runtime_goal, worker_record(other).settled.runtime_goal) == ("running", "stopped")
    assert Build.select().count() == 1

  async def test_it_never_cancels_another_build_of_the_application(
          self, manager, worker_host, container, other, git, builder, restarted):
    manager.request_deploy_all(git.id)
    manager.stop_tasks()
    manager = await restarted(looks=1)
    manager.request_deploy(container.id)
    before = queued(manager)
    params = Container.get_by_id(other.id).intent_params
    for _ in range(2):
      with pytest.raises(Conflict, match="its build was cut off"):
        manager.request_deploy(other.id, resume=True)
    assert (queued(manager), Container.get_by_id(other.id).intent_params) == (before, params)


def intend(container, build):
  """A Deploy of the application's inputs now with `build`, left in the container's intent."""
  params = {"task": "q1", "inputs": capture_deploy_config(container.application_id).content_hash}
  Container.update(intent="deploy", intent_params={**params, "build": build} if build else params).where(
      Container.id == container.id).execute()


class TestBuildWorkers:
  async def test_turning_builds_off_deletes_the_workers_builds(self, manager, worker_host, container, git, builder):
    manager.request_deploy(container.id)
    await drain(manager)
    assert worker_commands.update_worker("w1", {"builds": False}) == {"builds"}
    assert Build.select().count() == 0

  async def test_discovery_forgets_only_the_builds_a_registry_that_answers_says_are_gone(
          self, manager, worker_host, container, git, builder):
    manager.request_deploy(container.id)
    await drain(manager)
    [build] = Build.select()
    worker_host.flag("registry-down")
    await manager.discover_builds("w1")
    assert Build.select().count() == 1
    (worker_host.state / "registry-down").unlink()
    await manager.discover_builds("w1")
    assert Build.select().count() == 1
    for path in (worker_host.state / "registry" / str(git.id)).iterdir():
      path.unlink()
    worker_host.leave_unit(container.id, prefix=BUILD_UNIT)
    await manager.discover_builds("w1")
    assert Build.select().count() == 0 and worker_host.units() == []
    assert (worker_host.state / "curled").read_text().split()[-2:] == [
        f"http://{LOCAL_REGISTRY}/v2/", f"http://{LOCAL_REGISTRY}/v2/{git.id}/manifests/{build.digest}"]

  async def test_discovery_on_a_worker_without_builds_does_nothing(self, manager, worker_host, worker):
    await manager.discover_builds("w1")
    assert not (worker_host.state / "curled").exists()


def hold_builds(worker_host, monkeypatch) -> asyncio.Event:
  """Builds on the worker wait at their build script until the event is set or their cancel token fires."""
  real, release = worker_host.exec_command, asyncio.Event()

  async def held(hostname, command, **options):
    if command.endswith("/build.sh"):
      token = cancel_token.get()
      if token is None:
        await release.wait()
      else:
        token.check()
        wait_release = asyncio.create_task(release.wait())
        wait_cancel = asyncio.create_task(token.wait())
        done_tasks, pending = await asyncio.wait((wait_release, wait_cancel), return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
          task.cancel()
        token.check()
    return await real(hostname, command, **options)

  monkeypatch.setattr(worker_host, "exec_command", held)
  return release


async def until_resolved(manager, build_id):
  """Start what can start until the build resolved its ref, so it runs its build script."""
  manager.task_queue.dispatch_tick()
  while build_of(build_id) is None or build_of(build_id).sha is None:
    await asyncio.sleep(0)


class TestCancel:
  async def test_a_running_build_cancelled_by_its_id_is_recorded_cancelled_and_its_deploy_refused_without_a_notice(
          self, manager, worker_host, container, git, builder, running, notices, monkeypatch):
    hold_builds(worker_host, monkeypatch)
    manager.request_deploy(container.id)
    build_id = manager.task_queue.snapshot()["queued"][0]["task_id"]
    await until_resolved(manager, build_id)
    assert manager.cancel_build(git.id, build_id) == Cancelled.CANCELLING
    await drain(manager)
    assert (build_of(build_id).status, build_of(build_id).reason) == ("cancelled", "it was cancelled")
    assert not (worker_host.state / "build-arguments").exists()
    assert (worker_record(container), worker_host.runtime(container)) == (deployed(container), running)
    assert events(container)[-1] == ("deploy", "rejected", {"refusal": "build_failed", "detail": "it was cancelled"})
    assert notices() == []

  async def test_a_build_cancelled_while_it_removes_its_folder_after_finding_its_image_is_recorded_cancelled(
          self, manager, worker_host, container, git, builder, running, monkeypatch):
    manager.request_deploy(container.id)
    await drain(manager)
    applied = worker_record(container)
    real, removing = worker_host.exec_command, asyncio.Event()

    async def held(hostname, command, **options):
      if command.startswith("rm -rf ") and "/build-" in command and not removing.is_set():
        removing.set()
        await cancellable_sleep(60)
      return await real(hostname, command, **options)

    monkeypatch.setattr(worker_host, "exec_command", held)
    manager.request_deploy(container.id)
    build_id = manager.task_queue.snapshot()["queued"][0]["task_id"]
    while not removing.is_set():
      manager.task_queue.dispatch_tick()
      await asyncio.sleep(0)
    assert manager.cancel_build(git.id, build_id) == Cancelled.CANCELLING
    await drain(manager)
    assert (build_of(build_id).status, build_of(build_id).reason) == ("cancelled", "it was cancelled")
    assert events(container)[-1] == ("deploy", "rejected", {"refusal": "build_failed", "detail": "it was cancelled"})
    assert worker_record(container) == applied
    assert not any(Path(config.WORKER_TMP_DIR).glob("build-*"))

  async def test_a_build_cancelled_right_after_script_upload_cleans_up_its_run_dir(
          self, manager, worker_host, container, git, builder, running, monkeypatch):
    real_sync = worker_host.sync_file

    async def sync_then_cancel(hostname, src, dst, *args, **kwargs):
      await real_sync(hostname, src, dst, *args, **kwargs)
      if dst.endswith("/build.sh"):
        assert Path(dst).parent.exists()
        cancel_token.get().cancel()

    monkeypatch.setattr(worker_host, "sync_file", sync_then_cancel)
    manager.request_deploy(container.id)
    build_id = manager.task_queue.snapshot()["queued"][0]["task_id"]
    await drain(manager)
    assert (build_of(build_id).status, build_of(build_id).reason) == ("cancelled", "it was cancelled")
    assert not (worker_host.state / "build-arguments").exists()
    assert not any(Path(config.WORKER_TMP_DIR).glob("build-*"))

  async def test_a_queued_build_is_removed_and_its_deploy_refused(
          self, manager, worker_host, container, git, builder, running, notices):
    manager.request_deploy(container.id)
    build_id = manager.task_queue.snapshot()["queued"][0]["task_id"]
    assert manager.cancel_build(git.id, build_id) == Cancelled.REMOVED
    assert [name for name, *_ in queued(manager)] == ["deploy"]
    await drain(manager)
    assert build_of(build_id) is None
    assert events(container)[-1] == ("deploy", "rejected", {"refusal": "build_failed", "detail": "it was cancelled"})
    assert notices() == []

  async def test_cancelling_a_build_leaves_a_newer_one_of_its_application_alone(
          self, manager, worker_host, container, git, builder, monkeypatch):
    release = hold_builds(worker_host, monkeypatch)
    manager.request_deploy(container.id)
    first = manager.task_queue.snapshot()["queued"][0]["task_id"]
    await until_resolved(manager, first)
    manager.request_deploy(container.id)
    newer = next(task["task_id"] for task in manager.task_queue.snapshot()["queued"] if task["name"] == "build")
    assert manager.cancel_build(git.id, first) == Cancelled.CANCELLING
    release.set()
    await drain(manager)
    assert (build_of(first).status, build_of(newer).status) == ("cancelled", "succeeded")
    assert worker_record(container).applied.build == newer

  async def test_only_a_build_queued_or_running_for_that_application_is_cancelled(
          self, manager, worker_host, container, git, builder):
    deploy = manager.request_deploy(container.id)
    build_id = manager.task_queue.snapshot()["queued"][0]["task_id"]
    for app_id, asked in ((git.id, "nobody"), (git.id, deploy), (git.id + 1, build_id)):
      with pytest.raises(LookupError, match="This build is no longer in progress."):
        manager.cancel_build(app_id, asked)
    await drain(manager)
    with pytest.raises(LookupError):
      manager.cancel_build(git.id, build_id)
    assert build_of(build_id).status == "succeeded"


class Deleting(BackupCatalogMixin, Lifecycle):
  """The manager as an application's deletion reaches it."""


@pytest.fixture
def deleting():
  manager = Deleting()
  yield manager
  manager.pool.shutdown(wait=False, cancel_futures=True)


class TestApplicationDeletion:
  async def test_it_cancels_the_running_build_and_takes_its_rows(self, deleting, worker_host, git, builder, monkeypatch, notices):
    hold_builds(worker_host, monkeypatch)
    deploy = capture_deploy_config(git.id)
    deleting.add_task(**deleting.build_request(git, "w1", deploy, "b1"))
    await until_resolved(deleting, "b1")
    deleting.request_application_deletion(git.id)
    assert not Application.select().exists() and not Build.select().exists()
    await drain(deleting)
    assert not (worker_host.state / "build-arguments").exists() and not Build.select().exists()
    assert notices() == []

  async def test_it_removes_a_queued_build(self, deleting, worker_host, git, builder):
    deleting.add_task(**deleting.build_request(git, "w1", capture_deploy_config(git.id), "b1"))
    deleting.request_application_deletion(git.id)
    assert deleting.task_queue.snapshot() == {"running": [], "queued": []}
    assert not Application.select().exists()

  async def test_one_refused_for_its_containers_cancels_nothing(self, deleting, worker_host, container, git, builder):
    deleting.request_deploy(container.id)
    before = queued(deleting)
    with pytest.raises(Conflict, match="An application with containers can't be deleted."):
      deleting.request_application_deletion(git.id)
    assert queued(deleting) == before and Application.select().exists()


class TestApplicationBuilds:
  async def test_it_shows_the_applications_active_and_finished_builds_and_the_containers_deployed_build(
          self, manager, worker_host, container, git, builder):
    other = Application.create(project="demo", name="api", label="Api", type="git", repo="https://github.com/user/api.git")
    Build.create(task_id="other-b", application=other.id, worker="w1", ref="main", sha=SHA, digest=BUILT,
                 build_hash="h", status="succeeded", started_at=utcnow(), finished_at=utcnow())
    manager.request_deploy(container.id)
    await drain(manager)
    first = Build.get(Build.application == git.id)
    (worker_host.state / "build-fails").write_text("ERROR: failed to solve\n")
    Application.update(args="A=1").where(Application.id == git.id).execute()
    manager.request_deploy(container.id)
    await drain(manager)
    failed = Build.get((Build.application == git.id) & (Build.task_id != first.task_id))
    deploy = manager.request_deploy(container.id)
    queued_id = manager.task_queue.snapshot()["queued"][0]["task_id"]

    page = manager.application_builds("demo", "web")
    application = {"id": git.id, "name": "web", "label": "Web", "project": {"name": "demo", "label": "Demo"}}
    assert page["application"] == application
    [active] = page["active"]
    assert active == {"task_id": queued_id, "status": "queued", "worker": "w1", "ref": None, "sha": None,
                      "commit_url": None, "digest": None, "reason": None, "queued_at": active["queued_at"],
                      "started_at": None, "finished_at": None, "deploys": [{"task_id": deploy, "worker": "w1"}],
                      "deployed_on": []}
    assert [(build["task_id"], build["status"], build["sha"], build["digest"], build["commit_url"],
             build["deploys"], build["deployed_on"])
            for build in page["finished"]] == [
        (failed.task_id, "failed", SHA, None, f"https://github.com/user/api/commit/{SHA}", [], []),
        (first.task_id, "succeeded", SHA, BUILT, f"https://github.com/user/api/commit/{SHA}", [], ["w1"])]
    assert "failed to solve" in page["finished"][0]["reason"]
    manager.domain_payloads = lambda domains: []
    app_page = manager.application_page("demo", "web")
    assert app_page["latest_build"]["task_id"] == queued_id and app_page["latest_build"]["status"] == "queued"
    [placed] = app_page["containers"]
    assert placed["build"] == {"task_id": first.task_id, "ref": "main", "sha": SHA,
                               "commit_url": f"https://github.com/user/api/commit/{SHA}",
                               "finished_at": first.finished_at, "exists": True}
    manager.cancel_build(git.id, queued_id)
    assert manager.application_page("demo", "web")["latest_build"]["task_id"] == failed.task_id
    Build.delete().where(Build.task_id == first.task_id).execute()
    [placed] = manager.application_page("demo", "web")["containers"]
    assert placed["build"] == {"task_id": first.task_id, "ref": None, "sha": None,
                               "commit_url": None, "finished_at": None, "exists": False}

  async def test_a_running_build_shows_its_ref_and_commit_once_resolved(
          self, manager, worker_host, container, git, builder, monkeypatch):
    release = hold_builds(worker_host, monkeypatch)
    manager.request_deploy(container.id)
    build_id = manager.task_queue.snapshot()["queued"][0]["task_id"]
    await until_resolved(manager, build_id)
    [active] = manager.application_builds("demo", "web")["active"]
    assert (active["status"], active["ref"], active["sha"], active["commit_url"],
            active["started_at"] is not None) == ("running", "main", SHA, f"https://github.com/user/api/commit/{SHA}", True)
    assert manager.application_builds("demo", "web")["finished"] == []
    release.set()
    await drain(manager)

  def test_the_queue_tells_the_page_when_a_build_is_queued_starts_or_ends_and_nothing_else(
          self, manager, container, git, builder, signals):
    [active_fact, cleanup_fact] = manager.builds_queue_facts()
    active_fact.check()
    cleanup_fact.check()
    signals.clear()
    manager.request_build_discovery("w1")
    active_fact.check()
    cleanup_fact.check()
    assert (UpdateSource.APPLICATION, "demo/web") not in signals
    assert (UpdateSource.WORKER_ENTRY, "w1") not in signals
    manager.request_deploy(container.id)
    active_fact.check()
    assert signals.count((UpdateSource.APPLICATION, "demo/web")) == 1
    assert signals.count((UpdateSource.WORKER_ENTRY, "w1")) == 1
    active_fact.check()
    assert signals.count((UpdateSource.APPLICATION, "demo/web")) == 1
    manager.request_worker_registry_cleanup("w1")
    cleanup_fact.check()
    assert signals.count((UpdateSource.WORKER_ENTRY, "w1")) == 2

  async def test_worker_registry_lists_host_active_builds_stored_images_and_cleaning_state(
          self, manager, worker_host, container, git, builder):
    plain = Worker.create(hostname="w2", subdomain="blue", builds=False)
    assert manager.worker_registry(plain) is None

    manager.request_deploy(container.id)
    await drain(manager)
    first = Build.get()
    # A second deploy of the same commit produces another succeeded Build row with the same digest; the registry holds
    # one image, keeping the newest build and preserving deployed_on across rows sharing that digest.
    manager.request_deploy(container.id)
    await drain(manager)
    newest = Build.select().order_by(Build.finished_at.desc(), Build.task_id.desc()).first()
    assert newest.task_id != first.task_id and newest.digest == first.digest
    manager.request_deploy(container.id)
    queued_id = manager.task_queue.snapshot()["queued"][0]["task_id"]

    registry = manager.worker_registry(Worker.get_by_id("w1"))
    assert registry is not None
    assert registry["host"] == "registry.red.int.example.test"
    assert registry["cleaning"] is False
    assert [(item["task_id"], item["status"], item["application"]["name"]) for item in registry["active_builds"]] == [
        (queued_id, "queued", "web")]
    assert [(item["task_id"], item["digest"], item["deployed_on"], item["application"]["name"])
            for item in registry["images"]] == [(newest.task_id, BUILT, ["w1"], "web")]

    manager.request_worker_registry_cleanup("w1")
    assert manager.worker_registry(Worker.get_by_id("w1"))["cleaning"] is True

  def test_manual_registry_cleanup_validates_worker_builds_and_online_state(self, manager, worker, worker_host, builder):
    with pytest.raises(LookupError):
      manager.request_worker_registry_cleanup("missing")
    Worker.create(hostname="w2", subdomain="blue", builds=False)
    with pytest.raises(Conflict):
      manager.request_worker_registry_cleanup("w2")
    Workers().record_setup("w1", None)
    with pytest.raises(Conflict):
      manager.request_worker_registry_cleanup("w1")
    Workers().record_setup("w1", "succeeded")
    worker_host.reachable = False
    with pytest.raises(Conflict):
      manager.request_worker_registry_cleanup("w1")
    worker_host.reachable = True
    Worker.update(removing=True).where(Worker.hostname == "w1").execute()
    with pytest.raises(Conflict):
      manager.request_worker_registry_cleanup("w1")
    Worker.update(removing=False).where(Worker.hostname == "w1").execute()
    # A workable builder with degraded reports (not ready) is still accepted for cleanup.
    now = utcnow()
    WorkerReports().accept("w1", [Snapshot(
        at=now, host=HostReading(*([None] * 13)), containers={}, traefik_reachable=False)])
    report = report_of(WorkerReports().latest("w1"), now, builds=True)
    assert decide_worker(WorkerFacts("reachable", "succeeded", report, frozenset(), 0, "healthy")).status == "not ready"
    task_id = manager.request_worker_registry_cleanup("w1")
    assert task_id
    assert any(name == "clean_registry" and tuple(key) == ("clean_registry", "w1") for name, key, _, _ in queued(manager))

  async def test_stale_generation_target_record_hides_deployed_build_across_all_projections(
          self, manager, worker_host, container, git, builder, monkeypatch):
    monkeypatch.setattr(manager, "domain_payloads", lambda _domains: [], raising=False)
    manager.request_deploy(container.id)
    await drain(manager)
    build = Build.get()
    assert manager.application_builds("demo", "web")["finished"][0]["deployed_on"] == ["w1"]
    assert manager.worker_registry(Worker.get_by_id("w1"))["images"][0]["deployed_on"] == ["w1"]
    assert manager.container_payloads([container])[0]["build"]["task_id"] == build.task_id

    Instance.update(state_generation="0" * 16).execute()

    assert manager.application_builds("demo", "web")["finished"][0]["deployed_on"] == []
    assert manager.worker_registry(Worker.get_by_id("w1"))["images"][0]["deployed_on"] == []
    [payload] = manager.container_payloads([container])
    assert payload["build"] is None
    assert payload["target"]["record"]["applied"]["build"] == build.task_id

  async def test_runtime_verification_rejects_missing_or_stale_authority_with_matching_deployment(
          self, manager, worker_host, container, git, builder, monkeypatch):
    from services.containers.decisions import RuntimeReading
    from services.containers.record import Authority, Operation

    instance = Instance.get()
    stale = Authority(instance.id, "0" * 16, container.id)
    record = replace(deployed(container), operation=Operation("b1", "backup_preserve", "executing"))
    real_inspect = manager.inspect_runtime

    for bad_authority in (None, stale):
      async def bad_inspect(_host, _cid, auth=bad_authority):
        return RuntimeReading("running", "d0", authority=auth), datetime(2026, 1, 1), "boot-1"

      monkeypatch.setattr(manager, "inspect_runtime", bad_inspect)
      with pytest.raises(Exception, match="not running d0"):
        await manager.resume_runtime(container, record, "succeeded")

    async def stripped_inspect(host, cid):
      reading, verified_at, docker_start = await real_inspect(host, cid)
      return RuntimeReading(reading.state, reading.deployment_id, authority=None), verified_at, docker_start

    monkeypatch.setattr(manager, "inspect_runtime", stripped_inspect)
    manager.request_deploy(container.id)
    await drain(manager)
    assert worker_record(container).settled.result == "failed"

  async def test_editing_the_repository_keeps_existing_and_active_build_links_on_the_original_repo(
          self, manager, worker_host, container, git, builder, monkeypatch):
    monkeypatch.setattr(manager, "domain_payloads", lambda _domains: [], raising=False)
    old_repo = "https://github.com/user/old.git#main"
    new_repo = "https://github.com/user/new.git#main"
    expected_url = f"https://github.com/user/old/commit/{SHA}"
    Application.update(repo=old_repo).where(Application.id == git.id).execute()

    manager.request_deploy(container.id)
    await drain(manager)

    Application.update(args="VERSION=2").where(Application.id == git.id).execute()
    release = hold_builds(worker_host, monkeypatch)
    manager.add_task(**manager.build_request(git, "w1", capture_deploy_config(git.id), "b-active"))
    await until_resolved(manager, "b-active")

    Application.update(repo=new_repo).where(Application.id == git.id).execute()
    app_builds = manager.application_builds("demo", "web")
    registry = manager.worker_registry(Worker.get_by_id("w1"))
    [payload] = manager.container_payloads([container])

    assert app_builds["active"][0]["commit_url"] == expected_url
    assert app_builds["finished"][0]["commit_url"] == expected_url
    assert registry["active_builds"][0]["commit_url"] == expected_url
    assert registry["images"][0]["commit_url"] == expected_url
    assert payload["build"]["commit_url"] == expected_url

    release.set()
    await drain(manager)

  async def test_label_edits_notify_build_worker_with_a_queued_only_first_build(
          self, manager, worker_host, git, builder, monkeypatch):
    from services.applications.commands import patch_application, patch_project

    runner = Worker.create(hostname="w2", subdomain="blue", builds=False)
    Project.create(name="other", label="Other")
    other = Application.create(project="other", name="api", label="API", type="git",
                               repo="https://github.com/user/api.git#main", path="Dockerfile")
    Container.create(id="c-other", application=other, worker=runner)

    release = hold_builds(worker_host, monkeypatch)
    manager.add_task(**manager.build_request(git, "w1", capture_deploy_config(git.id), "b-running"))
    await until_resolved(manager, "b-running")
    manager.add_task(**manager.build_request(other, "w1", capture_deploy_config(other.id), "b-queued"))
    assert Build.select().where(Build.application == other.id).count() == 0

    signals = []
    monkeypatch.setattr(Updates(), "changed", lambda source, key=None: signals.append((source, key)))

    # Non-label edits do not push worker updates to a queued-only builder.
    changed = patch_application(other.id, {"description": "Backend API"})
    if "label" in changed:
      manager.build_labels_changed([other.id])
    updated, project_changed = patch_project("other", {"description": "Other project"})
    manager.project_edited(updated.name, project_changed)
    assert (UpdateSource.WORKER_CONTAINERS, "w1") not in signals

    # Application label edit notifies the queued-only builder and updates its registry payload.
    signals.clear()
    changed = patch_application(other.id, {"label": "Renamed API"})
    assert "label" in changed
    manager.build_labels_changed([other.id])
    assert (UpdateSource.WORKER_CONTAINERS, "w1") in signals
    active = {item["task_id"]: item for item in manager.worker_registry(Worker.get_by_id("w1"))["active_builds"]}
    assert active["b-queued"]["application"]["label"] == "Renamed API"

    # Project label edit notifies the queued-only builder and updates its registry payload.
    signals.clear()
    updated, changed = patch_project("other", {"label": "Renamed Other"})
    manager.project_edited(updated.name, changed)
    assert (UpdateSource.WORKER_CONTAINERS, "w1") in signals
    active = {item["task_id"]: item for item in manager.worker_registry(Worker.get_by_id("w1"))["active_builds"]}
    assert active["b-queued"]["application"]["project"]["label"] == "Renamed Other"

    release.set()
    await drain(manager)
