"""The daily housekeeping of the workers' images and the build workers' registries, against a worker whose commands run
in a local shell (`test_containers.Worker`), with Docker and the registries replaced."""
import os
import signal
import stat
import subprocess
import time
from datetime import timedelta
from unittest.mock import MagicMock

import pytest

import config
from services.builds.commands import begin_build, settle_build
from services.builds.rendering import collect_command
from services.certs import certificate_files_scope
from services.containers.placement import placement_scope
from services.db.database import Database
from services.db.models import Build, Worker
from services.logs import Logs
from services.manager.platform import PlatformMixin
from services.manager.workers import WorkersMixin
from services.metrics import Metrics
from services.tailscale import CommandError, Tailscale
from services.workers.rendering import (BUILD_UNIT, LOCAL_REGISTRY, PRUNE_UNIT, REGISTRY_GC_CONTAINER, WORKER_UNIT, build_scope, stack_scope,
                                        workload_scope)
from services.workers.state import Workers
from tests.services.manager.test_containers import Lifecycle
from tests.services.manager.test_containers import Worker as ShellWorker
from utils.queue import _scope_conflict

pytestmark = pytest.mark.usefixtures("thread_connections")

REGISTRY = "registry.red.int.example.test"
OLD, YOUNG, USED, UNNAMED = ("sha256:" + digit * 64 for digit in "1234")

DOCKER = """#!/bin/sh
# The worker's Docker as housekeeping uses it: what it prunes, and the registry's container stopped, collected and
# started, each in `registry-log`; `collect-fails` fails the collection.
state="$FAKE_DOCKER"
case "$1 $2" in
  "image prune") echo "image prune $*" >> "$state/pruned"; echo "Total reclaimed space: 1.2GB" ;;
  "builder prune") echo "builder prune $*" >> "$state/pruned"; printf 'Total:\\t300MB\\n' ;;
  "inspect -f") echo "registry:3.1.3" ;;
  "stop registry") echo stop >> "$state/registry-log" ;;
  "start registry")
    echo start >> "$state/registry-log"
    [ -e "$state/start-fails" ] && exit 1 ;;
  "run --rm")
    echo "collect $*" >> "$state/registry-log"
    touch "$state/gc-sage-registry-gc"
    if [ -e "$state/collect-sleep" ]; then
      echo $$ > "$state/collect-started"
      sleep 300
    fi
    rm -f "$state/gc-sage-registry-gc"
    if [ -e "$state/collect-exit" ]; then exit "$(cat "$state/collect-exit")"; fi
    [ -e "$state/collect-fails" ] && exit 1 ;;
  "ps -aq")
    [ -e "$state/gc-list-fails" ] && exit 1
    for gc in "$state"/gc-*; do
      [ -e "$gc" ] && echo "${gc##*/gc-}"
    done ;;
  "rm -f")
    shift 2
    echo "rm $*" >> "$state/rm-log"
    [ -e "$state/gc-stays" ] || for cid do rm -f "$state/gc-$cid"; done ;;
esac
exit 0
"""

CURL = """#!/bin/sh
# A registry under `reg/<repository>/<tag>`, each tag's file holding its digest: its catalog, a repository's tags, a
# tag's digest (`-I`) and the delete of a manifest by digest (`-X DELETE`), which takes every tag of it and is kept in
# `deleted`; a GET fails (`-f`) while `registry-down`. Each URL asked is kept in `curled`.
state="$FAKE_DOCKER"
for url; do :; done
echo "$url" >> "$state/curled"
path="${url#http*://*/v2/}"
case " $* " in
  *" -X DELETE "*)
    repository="${path%%/manifests/*}"; digest="${path##*/manifests/}"; code=404
    for tag in "$state/reg/$repository"/*; do
      [ -e "$tag" ] && [ "$(cat "$tag")" = "$digest" ] && { rm "$tag"; code=202; }
    done
    echo "$repository $digest" >> "$state/deleted"
    printf '%s' "$code" ;;
  *" -I "*)
    tag="$state/reg/${path%%/manifests/*}/${path##*/manifests/}"
    printf 'HTTP/2 200\\r\\n'; [ -e "$tag" ] && printf 'docker-content-digest: %s\\r\\n' "$(cat "$tag")"; printf '\\r\\n' ;;
  *)
    [ -e "$state/registry-down" ] && exit 22
    case "$path" in
      _catalog*) printf '{"repositories": [%s]}' "$(ls "$state/reg" | sed 's/.*/"&"/' | paste -sd, -)" ;;
      */tags/list*)
        repository="${path%%/tags/list*}"
        printf '{"name": "%s", "tags": [%s]}' "$repository" "$(ls "$state/reg/$repository" | sed 's/.*/"&"/' | paste -sd, -)" ;;
    esac ;;
esac
exit 0
"""


class Hosts(ShellWorker):
  """The shell worker, with each worker's containers' images (`images`) answered for `docker ps -a`, and a worker in
  `unlisted` failing it."""

  def __init__(self, root):
    super().__init__(root)
    for name, script in (("docker", DOCKER), ("curl", CURL)):
      (root / "bin" / name).write_text(script)
      (root / "bin" / name).chmod(stat.S_IRWXU)
    (self.state / "reg").mkdir()
    self.images = {}
    self.unlisted = set()
    self.units_run = []

  async def exec_command(self, hostname, command, timeout=300, unit=None, listing=False):
    self.units_run.append(unit)
    if command == "docker ps -a --format '{{.Image}}'":
      if hostname in self.unlisted:
        raise CommandError(f"Error executing command on {hostname}: no route")
      return 0, list(self.images.get(hostname, ()))
    return await super().exec_command(hostname, command, timeout=timeout, unit=unit, listing=listing)

  def leave_gc(self, container_id: str | None = None) -> str:
    cid = container_id or f"{len(self.gc_containers()):012x}"
    (self.state / f"gc-{cid}").touch()
    return cid

  def gc_containers(self) -> list[str]:
    return sorted(path.name.removeprefix("gc-") for path in self.state.glob("gc-*"))

  def hold(self, repository, tag, digest):
    (self.state / "reg" / repository).mkdir(exist_ok=True)
    (self.state / "reg" / repository / tag).write_text(digest)

  def held(self):
    return sorted(f"{path.parent.name}:{path.name}" for path in (self.state / "reg").glob("*/*"))

  def log(self, name):
    path = self.state / name
    return path.read_text().splitlines() if path.exists() else []


@pytest.fixture
def hosts(register, tmp_path, monkeypatch):
  monkeypatch.setattr(config, "WORKER_HOME_DIR", str(tmp_path / "home"))
  monkeypatch.setattr(config, "WORKER_TMP_DIR", str(tmp_path / "home" / "tmp"))
  return register(Tailscale, Hosts(tmp_path))


class Housekeeping(WorkersMixin, Lifecycle):
  pass


@pytest.fixture
def manager():
  manager = Housekeeping()
  yield manager
  manager.pool.shutdown(wait=False, cancel_futures=True)


@pytest.fixture
def builder(worker, hosts):
  """w1 runs builds and is set up."""
  Worker.update(builds=True).where(Worker.hostname == "w1").execute()
  Workers().record_setup("w1", "succeeded", "100.64.0.2")
  return "w1"


def built(application, task_id, digest, days_ago, clock, hostname="w1"):
  """A succeeded build of `digest` on `hostname` that started `days_ago` days ago."""
  clock.advance(timedelta(days=-days_ago))
  begin_build(task_id, application.id, hostname, "main", "h")
  settle_build(task_id, "succeeded", digest=digest)
  clock.advance(timedelta(days=days_ago))


class TestWorkerPrune:
  async def test_unused_images_and_build_cache_past_their_age_go_once_leftover_workload_units_are_stopped(
          self, manager, hosts, worker, caplog):
    caplog.set_level("INFO")
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    hosts.leave_unit("0f0f0f0f0f0f0f0f", prefix=WORKER_UNIT)
    hosts.leave_unit("0f0f0f0f0f0f0f0f", prefix=PRUNE_UNIT)
    hosts.leave_unit("0f0f0f0f0f0f0f0f")
    hosts.leave_unit("0f0f0f0f0f0f0f0f", prefix=BUILD_UNIT)
    await manager.prune_worker("w1")
    # Stack/worker unit is untouched; prune, placement and build units are stopped.
    assert hosts.units() == [WORKER_UNIT]
    assert hosts.log("pruned") == [f"image prune image prune -a -f --filter until={config.WORKER_PRUNE_AFTER_HOURS}h",
                                   f"builder prune builder prune -f --filter until={config.WORKER_PRUNE_AFTER_HOURS}h"]
    assert [unit for unit in hosts.units_run if unit] == [PRUNE_UNIT]
    assert "Images and build cache pruned: Total reclaimed space: 1.2GB; Total: 300MB." in caplog.messages

  @pytest.mark.parametrize("previous", [0, 2])
  async def test_a_delayed_prune_cannot_stop_a_later_restore(self, manager, hosts, builder, monkeypatch, previous):
    container_id = "0f0f0f0f0f0f0f0f"
    for _ in range(previous):
      hosts.leave_unit(container_id)
    execute = hosts.exec_command
    delayed = []

    async def lose_prune(hostname, command, **options):
      if "docker image prune" in command:
        delayed.append(command)
        raise CommandError("lost")
      return await execute(hostname, command, **options)

    monkeypatch.setattr(hosts, "exec_command", lose_prune)
    with pytest.raises(CommandError, match="lost"):
      await manager.prune_worker(builder)
    hosts.leave_unit(container_id)
    restore = hosts.units()[-1]
    await execute(builder, delayed[0])
    assert hosts.units() == [restore]

  @pytest.mark.parametrize("prefix", [PRUNE_UNIT, None, BUILD_UNIT], ids=["prune", "placement", "build"])
  async def test_nothing_is_pruned_while_a_leftover_unit_still_runs(self, manager, hosts, worker, prefix):
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    hosts.leave_unit("0f0f0f0f0f0f0f0f", prefix=prefix)
    hosts.flag("units-stay")
    with pytest.raises(CommandError):
      await manager.prune_worker("w1")
    assert hosts.log("pruned") == []

  async def test_a_worker_not_set_up_by_the_time_it_runs_is_left_alone(self, manager, hosts, worker):
    await manager.prune_worker("w1")
    assert hosts.units_run == []

  def test_each_worker_reachable_and_set_up_is_pruned_holding_its_workload_scope(self, manager, hosts, worker):
    Worker.create(hostname="w2", subdomain="blue")
    Workers().record_setup("w1", "succeeded", "100.64.0.2")
    manager.request_worker_prune()
    assert [(task["name"], task["scopes"]) for task in manager.task_snapshot()["queued"]] == [
        ("prune_worker", [workload_scope("w1")])]
    assert _scope_conflict(workload_scope("w1"), build_scope("w1"))
    assert _scope_conflict(workload_scope("w1"), placement_scope("w1", "c1"))
    assert not _scope_conflict(workload_scope("w1"), stack_scope("w1"))
    assert not _scope_conflict(workload_scope("w1"), certificate_files_scope("w1"))


class TestRegistryCleanup:
  @pytest.fixture
  def registry(self, hosts, builder, application, clock):
    """The registry holds an image built 15 days ago, one built 13 days ago, one built 30 days ago that a container on
    w2 uses, and one no build names."""
    for tag, digest, days_ago in (("old", OLD, 15), ("young", YOUNG, 13), ("used", USED, 30)):
      hosts.hold(str(application.id), f"{'a' * 40}-{tag.encode().hex()}", digest)
      built(application, f"b-{tag}", digest, days_ago, clock)
    hosts.hold(str(application.id), f"{'b' * 40}-00", UNNAMED)
    Worker.create(hostname="w2", subdomain="blue")
    Workers().record_setup("w2", "succeeded", "100.64.0.3")
    hosts.images = {"w1": ["traefik:v3.7.19"], "w2": [f"{REGISTRY}/{application.id}:{'a' * 40}-x@{USED}"]}
    return str(application.id)

  async def test_images_no_container_uses_past_retention_or_unnamed_go_with_their_builds_and_the_storage_is_collected(
          self, manager, hosts, registry):
    await manager.clean_registry("w1")
    assert sorted(line.split()[1] for line in hosts.log("deleted")) == sorted([OLD, UNNAMED])
    assert hosts.held() == sorted([f"{registry}:{'a' * 40}-{'used'.encode().hex()}",
                                   f"{registry}:{'a' * 40}-{'young'.encode().hex()}"])
    assert sorted(build.task_id for build in Build.select()) == ["b-used", "b-young"]
    assert hosts.log("curled") and all(url.startswith(f"http://{LOCAL_REGISTRY}/v2/") for url in hosts.log("curled"))
    log = hosts.log("registry-log")
    assert (log[0], log[1].startswith(f"collect run --rm --name {REGISTRY_GC_CONTAINER} --entrypoint registry"), log[2]) == (
        "stop", True, "start")
    assert "registry:3.1.3 garbage-collect /etc/distribution/config.yml --delete-untagged" in log[1]
    assert f"{config.WORKER_HOME_DIR}/registry:/var/lib/registry" in log[1]
    assert BUILD_UNIT in hosts.units_run and WORKER_UNIT not in hosts.units_run

  async def test_a_failed_delete_requests_build_discovery(self, manager, hosts, registry, monkeypatch):
    real_exec = hosts.exec_command

    async def fail_delete(hostname, command, timeout=300, unit=None, listing=False):
      if "-X DELETE" in command:
        assert unit == BUILD_UNIT and not listing
        raise CommandError("connection lost", transient=True)
      return await real_exec(hostname, command, timeout=timeout, unit=unit, listing=listing)

    monkeypatch.setattr(hosts, "exec_command", fail_delete)
    with pytest.raises(CommandError):
      await manager.clean_registry("w1")
    assert [(task["name"], task["scopes"]) for task in manager.task_snapshot()["queued"]] == [
        ("discover_builds", [build_scope("w1")])]

  async def test_leftover_build_units_are_stopped_first_leaving_stack_units_alone(self, manager, hosts, registry):
    hosts.leave_unit("0f0f0f0f0f0f0f0f", prefix=BUILD_UNIT)
    hosts.leave_unit("0f0f0f0f0f0f0f0f", prefix=WORKER_UNIT)
    hosts.leave_gc(REGISTRY_GC_CONTAINER)
    await manager.clean_registry("w1")
    assert hosts.units() == [WORKER_UNIT]
    assert hosts.gc_containers() == []

  @pytest.mark.parametrize("unknown", ["offline", "unlisted"])
  async def test_nothing_is_deleted_while_a_workers_containers_are_not_known(self, manager, hosts, registry, unknown):
    if unknown == "offline":
      Workers().record_setup("w2", None)
    else:
      hosts.unlisted.add("w2")
    await manager.clean_registry("w1")
    assert (hosts.log("deleted"), hosts.log("registry-log"), Build.select().count()) == ([], [], 3)

  async def test_a_worker_being_removed_is_not_waited_for(self, manager, hosts, registry):
    Worker.update(removing=True).where(Worker.hostname == "w2").execute()
    hosts.unlisted.add("w2")
    await manager.clean_registry("w1")
    assert sorted(line.split()[1] for line in hosts.log("deleted")) == sorted([OLD, UNNAMED, USED])

  async def test_with_nothing_to_delete_the_registry_is_left_running(self, manager, hosts, builder, application, clock):
    hosts.hold(str(application.id), f"{'a' * 40}-00", YOUNG)
    built(application, "b-young", YOUNG, 1, clock)
    await manager.clean_registry("w1")
    assert (hosts.log("deleted"), hosts.log("registry-log")) == ([], [])

  async def test_a_failed_collection_still_starts_the_registry_and_fails_the_task(self, manager, hosts, registry):
    hosts.flag("collect-fails")
    with pytest.raises(CommandError):
      await manager.clean_registry("w1")
    assert hosts.log("registry-log")[-1] == "start"
    assert sorted(build.task_id for build in Build.select()) == ["b-used", "b-young"]

  async def test_a_registry_that_does_not_answer_fails_the_task_and_deletes_nothing(self, manager, hosts, registry):
    hosts.flag("registry-down")
    with pytest.raises(CommandError):
      await manager.clean_registry("w1")
    assert (hosts.log("deleted"), Build.select().count()) == ([], 3)

  async def test_a_worker_that_no_longer_runs_builds_is_left_alone(self, manager, hosts, registry):
    Worker.update(builds=False).where(Worker.hostname == "w1").execute()
    await manager.clean_registry("w1")
    assert hosts.units_run == []

  def test_each_build_worker_reachable_and_set_up_is_cleaned_holding_only_its_build_lock(self, manager, hosts, builder):
    Worker.create(hostname="w2", subdomain="blue", builds=True)
    Worker.create(hostname="w3", subdomain="green")
    Workers().record_setup("w3", "succeeded", "100.64.0.4")
    manager.request_registry_cleanup()
    assert [(task["name"], sorted(task["scopes"])) for task in manager.task_snapshot()["queued"]] == [
        ("clean_registry", [build_scope("w1")])]
    assert not _scope_conflict(build_scope("w1"), stack_scope("w1"))

  def test_the_daily_cleanup_asks_for_both(self, manager, hosts, builder, register, monkeypatch):
    for service in (Metrics, Logs, Database):
      register(service, MagicMock())
    monkeypatch.setattr(manager, "request_backup_retention", lambda: None, raising=False)
    requested = []
    monkeypatch.setattr(manager, "add_task", lambda **request: requested.append(request["key"]))
    PlatformMixin.request_cleanup(manager)
    assert {("prune_worker", "w1"), ("clean_registry", "w1")} <= set(requested)


async def test_an_image_built_again_recently_is_kept_by_its_newest_build(manager, hosts, builder, application, clock):
  hosts.hold(str(application.id), f"{'a' * 40}-00", OLD)
  built(application, "b-first", OLD, 20, clock)
  built(application, "b-again", OLD, 2, clock)
  await manager.clean_registry("w1")
  assert (hosts.log("deleted"), Build.select().count()) == ([], 2)


class TestCollectCommand:
  def test_cleans_leftover_gc_container_before_running(self, hosts):
    hosts.leave_gc(REGISTRY_GC_CONTAINER)
    result = subprocess.run(["sh", "-c", collect_command("registry", "/opt/sage/registry")],
                            env=hosts.env, capture_output=True, text=True)
    assert result.returncode == 0
    assert hosts.log("rm-log") == [f"rm {REGISTRY_GC_CONTAINER}"]
    assert hosts.gc_containers() == []
    log = hosts.log("registry-log")
    assert (log[0], log[1].startswith(f"collect run --rm --name {REGISTRY_GC_CONTAINER}"), log[2]) == ("stop", True, "start")

  def test_handles_sigterm_by_removing_gc_and_restarting_registry(self, hosts):
    hosts.flag("collect-sleep")
    proc = subprocess.Popen(["sh", "-c", collect_command("registry", "/opt/sage/registry")],
                            env=hosts.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    started = hosts.state / "collect-started"
    try:
      deadline = time.monotonic() + 5
      while time.monotonic() < deadline and not started.exists():
        time.sleep(0.05)
      assert started.exists()
      proc.send_signal(signal.SIGTERM)
      assert proc.wait(timeout=5) != 0
      assert hosts.gc_containers() == []
      assert hosts.log("rm-log") == [f"rm {REGISTRY_GC_CONTAINER}", f"rm {REGISTRY_GC_CONTAINER}"]
      assert hosts.log("registry-log")[-1] == "start"
    finally:
      if proc.poll() is None:
        proc.kill()
        proc.wait()
      if started.exists():
        gc_pid = int(started.read_text().strip())
        try:
          os.kill(gc_pid, signal.SIGKILL)
        except ProcessLookupError:
          pass

  def test_preserves_gc_and_start_exit_codes(self, hosts):
    (hosts.state / "collect-exit").write_text("7")
    result = subprocess.run(["sh", "-c", collect_command("registry", "/opt/sage/registry")],
                            env=hosts.env, capture_output=True, text=True)
    assert result.returncode == 7
    assert hosts.log("registry-log")[-1] == "start"

    (hosts.state / "collect-exit").unlink()
    hosts.flag("start-fails")
    result = subprocess.run(["sh", "-c", collect_command("registry", "/opt/sage/registry")],
                            env=hosts.env, capture_output=True, text=True)
    assert result.returncode == 1
