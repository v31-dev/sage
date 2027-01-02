import asyncio
import contextlib
import itertools
import json
import os
import stat
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from services.applications.commands import delete_volume
from services.applications.commands import patch_application as commands_patch
from services.applications.commands import patch_global_env
from services.applications.deploy_input import capture_deploy_config
from services.backups.commands import add_backups, settle_backups
from services.containers import commands
from services.containers.decisions import deploy_completed
from services.containers.placement import (UNIT_PREFIX, incident_path, placement_dir, placement_scope, placement_unit, record_path, runtime_name,
                                           volume_dir)
from services.containers.record import Applied, Authority, Operation, Settled, TargetRead, TargetRecord, decode_record, encode_record
from services.containers.rendering import deployment_hash
from services.containers.targets import Containers
from services.db.models import Application, Backup, BaseModel, Container, ContainerEvent, Domain, File, Instance, Task, Volume
from services.history import interrupt_tasks
from services.logs import Logs
from services.manager import lifecycle as lifecycle_module
from services.manager.builds import BuildsMixin
from services.manager.containers import ContainersMixin
from services.manager.lifecycle import NAMES, LifecycleMixin, mark
from services.manager.queue import SCOPES, TASK_NAMES, QueueMixin
from services.notification import Notifications
from services.tailscale import EX_TEMPFAIL, CommandError, Tailscale
from services.updates import UpdateSource
from services.worker_reports import ContainerReading, HostReading, Snapshot, WorkerReports
from services.workers.rendering import BUILD_UNIT, PRUNE_UNIT, WORKER_UNIT, workload_scope
from services.workers.state import KeptFolder, Workers
from tests.services.containers.test_placement import runtime_labels
from utils.cancel import TaskCancelled, cancellable_sleep, check_cancelled
from utils.common import stop_unit_command
from utils.errors import Conflict
from utils.logging import TaskFailed, task_id
from utils.queue import TaskQueue

# The worker's clock in the tests: 2026-01-01 12:00:00 UTC.
WORKER_CLOCK = 1767268800
WORKER_BOOT_ID = "00000000-0000-0000-0000-000000000001"
VERIFIED = datetime(2026, 1, 1, 12, 0, 1)
PULLED = "sha256:" + "ab" * 32
BUILT = "sha256:" + "cd" * 32
SHA = "5" * 40

DOCKER = """#!/bin/sh
# The worker's Docker: one runtime file per Compose project under $FAKE_DOCKER, and flags there that make it fail. A
# command exec'd in a running one runs here with the environment it is given; the host process ids of a container's processes are in `processes-<name>`.
# A pull prints `PULLED`'s digest, and one from a build worker's registry fails unless the registry holds it. A pull or
# a build given a DOCKER_CONFIG keeps its config.json and that file's mode (`pull-config`, `build-config`), and a build its
# BUILDX_CONFIG. A build keeps its arguments, its secrets and the units active as it runs, pushes its
# image as `BUILT` into `registry/<repository>/<tag>` and writes its metadata file; `build-fails` holds what a failed
# build prints.
state="$FAKE_DOCKER"
for last; do :; done
case "$1 $2 $4" in
  "pull "*)
    echo "$2" >> "$state/pulled"
    [ -n "$DOCKER_CONFIG" ] && { { cat "$DOCKER_CONFIG/config.json"; echo; } > "$state/pull-config"; stat -c %a "$DOCKER_CONFIG/config.json" >> "$state/pull-config"; }
    [ -e "$state/pull-fails" ] && { echo "Error response from daemon: manifest unknown"; exit 1; }
    case "$2" in
      *.int.*/*@sha256:*|127.0.0.1:5000/*@sha256:*)
        name="${2#*/}"
        [ -e "$state/registry/${name%%:*}/${2##*@}" ] || { echo "Error response from daemon: manifest unknown"; exit 1; } ;;
    esac
    echo "Pulling from $2"
    echo "Digest: PULLED"
    ;;
  "buildx build"*)
    echo "$@" > "$state/build-arguments"
    [ -n "$DOCKER_CONFIG" ] && { { cat "$DOCKER_CONFIG/config.json"; echo; } > "$state/build-config"; stat -c %a "$DOCKER_CONFIG/config.json" >> "$state/build-config"; echo "$BUILDX_CONFIG" > "$state/build-buildx-config"; }
    ls "$state" | grep '^unit-' > "$state/units-at-build"
    previous=
    for argument; do
      [ "$previous" = "--tag" ] && tag="$argument"
      [ "$previous" = "--metadata-file" ] && metadata="$argument"
      [ "$previous" = "--secret" ] && cp "${argument#*,src=}" "$state/secret-$(echo "${argument%%,*}" | cut -d= -f2)"
      previous="$argument"
    done
    [ -e "$state/build-fails" ] && { cat "$state/build-fails"; exit 1; }
    name="${tag#*/}"
    mkdir -p "$state/registry/${name%%:*}"
    echo BUILT > "$state/registry/${name%%:*}/${name#*:}"
    touch "$state/registry/${name%%:*}/BUILT"
    printf '{\n  "containerimage.digest": "BUILT",\n  "image.name": "%s"\n}\n' "$tag" > "$metadata"
    ;;
  "compose -p stop")
    [ -e "$state/stop-fails" ] && { echo "stop failed"; exit 1; }
    [ -e "$state/runtime-$3" ] && sed -i 's/^running|/exited|/' "$state/runtime-$3"
    ;;
  "compose -p start")
    [ -e "$state/start-fails" ] && { echo "start failed"; exit 1; }
    [ -e "$state/runtime-$3" ] && sed -i 's/^exited|/running|/' "$state/runtime-$3"
    ;;
  "compose -p "*)
    [ -e "$state/down-fails" ] && { echo "down failed"; exit 1; }
    [ -e "$state/down-is-ignored" ] || rm -f "$state/runtime-$3"
    ;;
  "compose -f "*)
    file="$3"
    name=$(sed -n 's/^name: //p' "$file")
    label() { sed -n "s/^ *sage.$1: \\"\\(.*\\)\\"$/\\1/p" "$file" | head -n 1; }
    deployment=$(label deployment)
    [ -e "$state/runs-another" ] && deployment=another
    labels="$deployment|$(label instance)|$(label generation)|$(label container)"
    echo "running|$labels" > "$state/runtime-$name"
    [ -e "$state/up-fails" ] && { echo "pull access denied"; exit 1; }
    [ -e "$state/exits" ] && echo "exited|$labels" > "$state/runtime-$name"
    ;;
  "ps -a "*)
    if [ -e "$state/daemon-down" ] || { [ -e "$state/fail-when-paused" ] && grep -qs '^exited|' "$state"/runtime-*; }; then
      echo "Cannot connect to Docker" >&2
      exit 1
    fi
    for file in "$state"/runtime-*; do
      [ -f "$file" ] || continue
      printf '%s|' "${file##*/runtime-}"
      case "$last" in
        '{{.Names}}|{{.State}}') cut -d '|' -f1 "$file" ;;
        *) cat "$file" ;;
      esac
    done
    ;;
  exec*)
    grep -qs '^running|' "$state/runtime-$5" || { echo "Error response from daemon: container $5 is not running"; exit 1; }
    exec env "$4" sh -s
    ;;
  top*)
    [ -e "$state/top-fails" ] && { echo "Error response from daemon: top failed" >&2; exit 1; }
    grep -qs '^running|' "$state/runtime-$2" || { echo "Error response from daemon: container $2 is not running" >&2; exit 1; }
    echo PID
    cat "$state/processes-$2" 2>/dev/null
    ;;
esac
exit 0
"""

CURL = """#!/bin/sh
# The registries' answers to `curl -I`: what `registry/` holds (a tag's file holds its digest), none while
# `registry-down`; with `-w` only the status, else the status line and the digest. Each URL asked is kept in `curled`.
state="$FAKE_DOCKER"
for url; do :; done
echo "$url" >> "$state/curled"
path="${url#http*://*/v2/}"
digest=
if [ -e "$state/registry-down" ]; then
  code=502
elif [ -z "$path" ]; then
  code=200
elif [ -e "$state/registry/${path%%/manifests/*}/${path##*/manifests/}" ]; then
  code=200
  digest=$(cat "$state/registry/${path%%/manifests/*}/${path##*/manifests/}")
  [ -n "$digest" ] || digest="${path##*/manifests/}"
else
  code=404
fi
case " $* " in
  *" -w "*) printf '%s' "$code" ;;
  *) printf 'HTTP/2 %s\r\n' "$code"; [ -n "$digest" ] && printf 'docker-content-digest: %s\r\n' "$digest"; printf '\r\n' ;;
esac
exit 0
"""

GIT = """#!/bin/sh
# The worker's git: `ls-remote` keeps its arguments and the config its env gives it, and prints `refs` (by default the
# default branch at `SHA`), or fails with `ls-remote-fails`.
state="$FAKE_DOCKER"
shift
echo "$@" > "$state/ls-remote-arguments"
[ -n "$GIT_CONFIG_COUNT" ] && printf 'GIT_CONFIG_COUNT=%s\nGIT_CONFIG_KEY_0=%s\nGIT_CONFIG_VALUE_0=%s\n' \
  "$GIT_CONFIG_COUNT" "$GIT_CONFIG_KEY_0" "$GIT_CONFIG_VALUE_0" > "$state/git-env"
[ -e "$state/ls-remote-fails" ] && { echo "fatal: could not read Username: terminal prompts disabled"; exit 128; }
cat "$state/refs" 2>/dev/null || printf 'SHA\tHEAD\nSHA\trefs/heads/main\n'
"""

SYSTEMCTL = """#!/bin/sh
# The worker's systemd: a file `unit-<name>` under $FAKE_DOCKER for each active unit; `units-stay` keeps them active
# through a stop.
state="$FAKE_DOCKER"
case "$1" in
  stop)
    shift
    [ -e "$state/units-stay" ] || for name do rm -f "$state"/unit-${name%.service}; done ;;
  reset-failed)
    ;;
  list-units)
    shift
    [ -e "$state/list-fails" ] && exit 1
    for arg do
      case "$arg" in --*) continue ;; esac
      for unit in "$state"/unit-${arg%.service}; do
        [ -e "$unit" ] && echo "${unit##*/unit-}.service loaded active running"
      done
    done ;;
esac
exit 0
"""


class Worker:
  """A worker whose commands run in a local shell over the test's directory, with Docker and the clock replaced, and
  whose synced files land there, as SSH and SFTP would put them."""

  def __init__(self, root: Path):
    self.state = root / "docker"
    self.state.mkdir()
    binaries = root / "bin"
    binaries.mkdir()
    docker = DOCKER.replace("PULLED", PULLED).replace("BUILT", BUILT).replace("SHA", SHA)
    for name, script in (("docker", docker), ("git", GIT.replace("SHA", SHA)), ("systemctl", SYSTEMCTL), ("curl", CURL),
                         ("date", f"#!/bin/sh\necho {WORKER_CLOCK}\n")):
      (binaries / name).write_text(script)
      (binaries / name).chmod(stat.S_IRWXU)
    self.env = {**os.environ, "PATH": f"{binaries}:{os.environ['PATH']}", "FAKE_DOCKER": str(self.state)}
    self.reachable, self.withholds = True, None
    self.breaks_at = None
    self.records_fail = False
    self.loses = None
    self.cancels_at = None
    self.cancels_shutdown = False
    self.boot_id = WORKER_BOOT_ID
    self.docker_pid = None

  def flag(self, *names):
    for name in names:
      (self.state / name).touch()

  def runtime(self, container) -> str | None:
    """The runtime's state and deployment, "running d1"; None without one."""
    path = self.state / f"runtime-{runtime_name(container.id)}"
    return " ".join(path.read_text().strip().split("|")[:2]) if path.exists() else None

  def run(self, container, state, labelled=None):
    """A runtime of the container, "running d1", labelled as `labelled` (this Sage's current authority by default)."""
    authority = labelled or authority_of(container)
    status, deployment = state.split()
    (self.state / f"runtime-{runtime_name(container.id)}").write_text(
        "|".join([status, deployment, authority.instance_id, authority.state_generation, authority.container_id]) + "\n")

  def leave_unit(self, container_id, prefix=None):
    """A unit of the placement's runtime commands (or of `prefix`'s), left active."""
    (self.state / f"unit-{prefix or placement_unit(container_id)}").touch()

  def units(self) -> list[str]:
    return sorted(path.name.removeprefix("unit-") for path in self.state.glob("unit-*"))

  def ssh(self, hostname):
    return "reachable" if self.reachable else "unreachable"

  def withheld(self, hostname):
    return self.withholds

  def answer(self, what):
    if self.breaks_at is not None and self.breaks_at in what:
      self.reachable = False
    if not self.reachable:
      raise CommandError("Error connecting to w1: no route", transient=True)

  async def stop_unit(self, hostname, unit):
    await self.exec_command(hostname, stop_unit_command(f"{unit}.service"), timeout=30)

  async def stop_worker_units(self, hostname):
    await self.exec_command(
        hostname,
        stop_unit_command(f"{WORKER_UNIT}.service", f"{PRUNE_UNIT}.service", f"{BUILD_UNIT}.service", f"{UNIT_PREFIX}-*.service"),
        timeout=30)

  async def stop_workload_units(self, hostname):
    await self.exec_command(
        hostname,
        stop_unit_command(f"{PRUNE_UNIT}.service", f"{BUILD_UNIT}.service", f"{UNIT_PREFIX}-*.service"),
        timeout=30)

  async def exec_command(self, hostname, command, timeout=300, unit=None, listing=False):
    """Runs the command; a tracked one holding `loses` instead loses its connection, its unit not stopped."""
    check_cancelled()
    self.answer(command)
    if self.cancels_at is not None and self.cancels_at in command:
      raise TaskCancelled(shutdown=self.cancels_shutdown)
    if unit is not None and self.loses is not None and self.loses in command:
      raise CommandError(f"Error executing command on {hostname}: gone It may still be running.")
    if "/proc/sys/kernel/random/boot_id" in command:
      boot = self.state / "boot_id"
      boot.write_text(f"{self.boot_id}\n" if self.boot_id else "")
      command = command.replace("/proc/sys/kernel/random/boot_id", str(boot))
      pid = self.state / "docker.pid"
      pid.unlink(missing_ok=True)
      if self.docker_pid:
        pid.write_text(self.docker_pid)
      command = command.replace("/run/docker.pid", str(pid))
    result = subprocess.run(["sh", "-c", command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=self.env)
    if result.returncode:
      raise CommandError(f"Error executing command on {hostname}: exit code {result.returncode}\n{result.stdout}",
                         transient=result.returncode == EX_TEMPFAIL)
    return result.returncode, result.stdout.splitlines()

  async def sync_file(self, hostname, src, dst, keys=None, formatter=None, timeout=120, mode=0o644):
    check_cancelled()
    self.answer(dst)
    if self.records_fail and dst.endswith("record.json"):
      raise Exception(f"Syncing file to {hostname} timed out after {timeout}s: {dst}")
    content = Path(src).read_text()
    for key, value in (keys or {}).items():
      content = content.replace("${" + key + "}", str(value))
    if formatter:
      content = formatter(content)
    # Written aside and renamed over `dst`, as the real copy is, so a read-only file is replaced too.
    temporary = Path(f"{dst}.tmp")
    temporary.parent.mkdir(parents=True, exist_ok=True)
    temporary.write_text(content)
    temporary.chmod(mode)
    temporary.replace(dst)


class Lifecycle(ContainersMixin, BuildsMixin, LifecycleMixin, QueueMixin):
  def __init__(self):
    self.pool = ThreadPoolExecutor(max_workers=2)
    self.queue_facts = []
    self._container_availability = {}
    self._worker_readiness = {}
    self._worker_workable = set()
    self._worker_tunnels_down = set()
    self.reconciled_workers, self.woke_routing = [], 0
    self.task_queue = TaskQueue(SCOPES, names=TASK_NAMES, executors={"main": self.pool}, notify=self._queue_changed,
                                save=self._save_tasks, interrupt=interrupt_tasks)
    self.container_state = self.containers_state_fact()

  def request_worker_reconcile(self, hostname=None, scheduled=False):
    self.reconciled_workers.append(hostname)

  def wake_routing(self):
    self.woke_routing += 1

  async def run(self, seconds=30):
    """Start what can start and wait until nothing is running, failing after `seconds`."""
    deadline = time.monotonic() + seconds
    self.task_queue.dispatch_tick()
    while self.task_queue.snapshot()["running"]:
      if time.monotonic() > deadline:
        raise AssertionError(f"still running after {seconds}s: {self.task_queue.snapshot()['running']}")
      await asyncio.sleep(0)
      self.task_queue.dispatch_tick()


@pytest.fixture
def worker_host(register, tmp_path, monkeypatch):
  monkeypatch.setattr(config, "WORKER_HOME_DIR", str(tmp_path / "home"))
  monkeypatch.setattr(config, "WORKER_TMP_DIR", str(tmp_path / "home" / "tmp"))
  return register(Tailscale, Worker(tmp_path))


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


def authority(container, generation=None):
  instance = Instance.get()
  return Authority(instance.id, generation or instance.state_generation, container.id)


authority_of = authority


def worker_record(container) -> TargetRecord | None:
  path = Path(record_path(config.WORKER_HOME_DIR, container.id))
  return decode_record(path.read_text()) if path.exists() else None


def worker_incident(container) -> str | None:
  path = Path(incident_path(config.WORKER_HOME_DIR, container.id))
  return path.read_text().strip() if path.exists() else None


def place_incident(container, incident: str):
  path = Path(incident_path(config.WORKER_HOME_DIR, container.id))
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(f"{incident}\n")


def place(container, record: TargetRecord | str):
  path = Path(record_path(config.WORKER_HOME_DIR, container.id))
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(record if isinstance(record, str) else encode_record(record))


def placement_file(container, name) -> Path:
  return Path(placement_dir(config.WORKER_HOME_DIR, container.id)) / name


def events(container):
  return [(event.action, event.transition, event.reason) for event in ContainerEvent.select().order_by(ContainerEvent.id)
          if event.subject_id == container.id]


def deployed(container, at=VERIFIED, docker_start=WORKER_BOOT_ID):
  """A record of a deploy that succeeded."""
  return TargetRecord(
      authority(container),
      Applied(
          "d0",
          "a" * 64,
          at,
          "nginx"),
      Settled(
          "d0",
          "running",
          "succeeded",
          at,
          docker_start=docker_start),
      Operation(
          "d0",
          "deploy",
          "settled",
          finished_at=at,
          outcome="succeeded",
          verified_on_worker_at=at))


async def deploy(manager, container):
  await run_deploy(manager, container, capture_deploy_config(container.application_id))


async def run_deploy(manager, container, requested, build=None):
  """Runs the body of a Deploy of `requested`."""
  await manager.deploy_container(container.id, requested, build)


pytestmark = pytest.mark.usefixtures("thread_connections", "in_task")

MANAGER = "https://manager.core.example.test"
PAGE = f"{MANAGER}/applications/demo/web"


class TestDeploy:
  async def test_a_deploy_commits_what_it_verified_runs(self, manager, worker_host, container, notices):
    await deploy(manager, container)
    assert notices() == [("success", "Demo / Web on w1 deployed latest (abababababab).", PAGE)]

    record = worker_record(container)
    operation = record.operation
    assert (record.authority, operation.contract, operation.phase, operation.outcome) == (
        authority(container), "deploy", "settled", "succeeded")
    assert record.applied.deployment_id == operation.id
    assert record.applied.config_hash == deployment_hash(capture_deploy_config(container.application_id))
    assert (record.settled.operation_id, record.settled.runtime_goal, record.settled.result, record.settled.docker_start) == (
        operation.id, "running", "succeeded", WORKER_BOOT_ID)
    assert operation.verified_on_worker_at == VERIFIED
    assert worker_host.runtime(container) == f"running {operation.id}"
    assert Containers().target(container.id) == TargetRead("present", record)
    details = {"image": f"nginx@{PULLED}", "version": f"latest ({PULLED.removeprefix('sha256:')[:12]})"}
    assert operation.details == details
    assert events(container) == [("deploy", "admitted", details), ("deploy", "succeeded", details)]

  async def test_a_deploy_writes_the_env_file_private_and_the_compose_file(self, manager, worker_host, container, application):
    Application.update(env="GREETING=hi").where(Application.id == application.id).execute()
    await deploy(manager, container)
    env = placement_file(container, ".env")
    assert (env.read_text(), stat.S_IMODE(env.stat().st_mode)) == ('GREETING="hi"', 0o600)
    assert f'sage.deployment: "{worker_record(container).operation.id}"' in placement_file(container, "docker-compose.yml").read_text()

  async def test_a_deploy_keeps_the_folder_of_a_volume_configured_since_its_request_and_prunes_a_deleted_ones(
          self, manager, worker_host, container, application):
    old = Volume.create(application=application, name="old", path="/old")
    await deploy(manager, container)
    old.delete_instance()
    requested = capture_deploy_config(application.id)
    added = Volume.create(application=application, name="data", path="/data")
    restored = Path(volume_dir(config.WORKER_HOME_DIR, container.id, added.id)) / "restored"
    deleted = Path(volume_dir(config.WORKER_HOME_DIR, container.id, old.id))
    for path in (restored, deleted / "old"):
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_text("data\n")
    await run_deploy(manager, container, requested)
    assert (restored.read_text(), deleted.exists()) == ("data\n", False)

  async def test_a_deploy_in_emergency_mode_records_it_and_shows_the_container_in_it_not_routed(
          self, manager, worker_host, container, application):
    Application.update(emergency_mode=True).where(Application.id == application.id).execute()
    await deploy(manager, container)
    assert worker_record(container).applied.emergency_mode is True
    assert 'entrypoint: ["sleep", "infinity"]' in placement_file(container, "docker-compose.yml").read_text()
    state = manager.container_states([container])[container.id]
    assert (state.view.headline, state.available) == ("emergency", False)
    Application.update(emergency_mode=False).where(Application.id == application.id).execute()
    await deploy(manager, container)
    assert worker_record(container).applied.emergency_mode is False

  async def test_a_deploy_in_emergency_mode_names_it_in_its_events_notice_and_logs_and_the_next_one_out_of_it_does_not(
          self, manager, worker_host, container, application, notices, caplog):
    caplog.set_level("INFO")
    Application.update(emergency_mode=True).where(Application.id == application.id).execute()
    await deploy(manager, container)
    Application.update(emergency_mode=False).where(Application.id == application.id).execute()
    task_id.set("t2")
    await deploy(manager, container)
    assert [(transition, reason.get("emergency_mode")) for _, transition, reason in events(container)] == [
        ("admitted", True), ("succeeded", True), ("admitted", None), ("succeeded", None)]
    assert [content for _, content, _ in notices()] == [
        "Demo / Web on w1 deployed latest (abababababab) in Emergency mode.", "Demo / Web on w1 deployed latest (abababababab)."]
    assert [line["message"] for line in Logs().query_application_lines("demo-web")["lines"]] == [
        "Deployed in Emergency mode (task t1)", "Deployed (task t2)"]
    assert caplog.messages.count("Deploys in Emergency mode: `sleep` runs in place of the application, with no health check.") == 1

  async def test_a_deploy_writes_its_files_filled_in_and_read_only_and_drops_those_deleted_since(
          self, manager, worker_host, container, application):
    Application.update(env="PORT=8080").where(Application.id == application.id).execute()
    kept = File.create(application=application, path="/etc/app.conf", content="port ${app.PORT}\n")
    dropped = File.create(application=application, path="/etc/old.conf", content="old")
    await deploy(manager, container)
    files = placement_file(container, "files")
    assert ((files / kept.id).read_text(), stat.S_IMODE((files / kept.id).stat().st_mode)) == ("port 8080\n", 0o444)
    assert f"files/{kept.id}:/etc/app.conf:ro" in placement_file(container, "docker-compose.yml").read_text()

    dropped.delete_instance()
    await deploy(manager, container)
    assert sorted(path.name for path in files.iterdir()) == [kept.id]

  async def test_cancelled_file_cleanup_cannot_remove_a_later_deploys_files(
          self, manager, worker_host, container, application, monkeypatch):
    file = File.create(application=application, path="/etc/app.conf", content="new")
    delayed = asyncio.get_running_loop().create_future()
    execute = worker_host.exec_command

    async def hold_cleanup(hostname, command, **options):
      if "/secrets " in command and not delayed.done():
        unit = options.get("unit")
        if unit:
          worker_host.leave_unit(container.id, prefix=unit)
        delayed.set_result((command, unit))
        await cancellable_sleep(60)
      return await execute(hostname, command, **options)

    monkeypatch.setattr(worker_host, "exec_command", hold_cleanup)
    manager.request_deploy(container.id)
    manager.task_queue.dispatch_tick()
    command, unit = await asyncio.wait_for(delayed, 5)
    manager.request_stop(container.id)
    await manager.run()
    assert worker_record(container).operation.contract == "stop"
    manager.request_deploy(container.id)
    await manager.run()
    record = worker_record(container)
    assert (record.operation.contract, record.operation.outcome) == ("deploy", "succeeded")
    # A remote command can resume after cancellation unless its unit was stopped.
    if not unit or worker_host.units():
      await execute(container.worker_id, command)
    assert placement_file(container, f"files/{file.id}").read_text() == "new"

  async def test_a_redeploy_replaces_the_running_deployment(self, manager, worker_host, container):
    await deploy(manager, container)
    first = worker_record(container).operation.id
    task_id.set("t2")
    await deploy(manager, container)
    second = worker_record(container).operation.id
    assert first != second and worker_host.runtime(container) == f"running {second}"

  async def test_a_deploy_prunes_the_deleted_volumes_the_last_one_mounted_and_keeps_the_others(
          self, manager, worker_host, container, application, caplog):
    caplog.set_level("INFO")
    volume, deleted = (Volume.create(application=application, name=name, path=f"/{name}") for name in ("data", "old"))
    await deploy(manager, container)
    volumes = placement_file(container, "volumes")
    for name in ("0123456789abcdef", "planted"):
      (volumes / name).mkdir()
    deleted.delete_instance()
    await deploy(manager, container)
    assert sorted(path.name for path in volumes.iterdir()) == sorted([volume.id, "0123456789abcdef", "planted"])
    assert (f"Volume folders kept for /data; removed: {deleted.id}; kept without an entry: 0123456789abcdef."
            in caplog.messages)
    assert f"Running deployment {worker_record(container).operation.id}, verified." in caplog.messages

  async def test_a_deleted_volume_that_a_deploy_fails_to_prune_is_left_to_the_next(self, manager, worker_host, container, application):
    deleted = Volume.create(application=application, name="old", path="/old")
    await deploy(manager, container)
    folder = placement_file(container, f"volumes/{deleted.id}")
    deleted.delete_instance()
    worker_host.loses = "mv -T"
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    assert folder.exists()
    worker_host.loses = None
    await deploy(manager, container)
    assert not folder.exists()

  async def test_a_deploy_fails_when_it_cannot_prune_one_of_several_deleted_volumes(self, manager, worker_host, container, application):
    deleted = [Volume.create(application=application, name=name, path=f"/{name}") for name in ("one", "two")]
    await deploy(manager, container)
    first, second = sorted(placement_file(container, f"volumes/{volume.id}") for volume in deleted)
    for volume in deleted:
      volume.delete_instance()
    mv = worker_host.state.parent / "bin" / "mv"
    mv.write_text(f'#!/bin/sh\nif [ "$2" = "{first}" ]; then exit 1; fi\nexec /bin/mv "$@"\n')
    mv.chmod(0o700)
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    assert first.exists() and first.name in placement_file(container, "docker-compose.yml").read_text()
    mv.unlink()
    await deploy(manager, container)
    assert not first.exists() and not second.exists()

  async def test_a_deploy_does_not_prune_a_mounted_volume_that_is_configured_but_not_in_its_request(
          self, manager, worker_host, container, application):
    volume = Volume.create(application=application, name="data", path="/data")
    await deploy(manager, container)
    data = placement_file(container, f"volumes/{volume.id}/data")
    data.write_text("x")
    Volume.delete_by_id(volume.id)
    requested = capture_deploy_config(application.id)
    Volume.create(id=volume.id, application=application, name="data", path="/data")
    await run_deploy(manager, container, requested)
    assert data.read_text() == "x"

  async def test_a_volume_a_platform_restore_took_from_the_configuration_keeps_its_data_through_every_later_deploy(
          self, manager, worker_host, container, application):
    unknown = Volume.create(application=application, name="new", path="/new")
    await deploy(manager, container)
    data = placement_file(container, f"volumes/{unknown.id}/data")
    data.write_text("x")
    unknown.delete_instance()
    Instance.update(state_generation="1111111111111111").execute()
    for _ in range(2):
      await deploy(manager, container)
      assert worker_record(container).operation.outcome == "succeeded" and data.read_text() == "x"

  async def test_a_docker_deploy_runs_and_records_the_image_by_the_digest_its_pull_got(self, manager, worker_host, container):
    await deploy(manager, container)
    assert worker_record(container).applied.image == f"nginx@{PULLED}"
    assert f'image: "nginx@{PULLED}"' in placement_file(container, "docker-compose.yml").read_text()
    assert not (worker_host.state / "build-arguments").exists()

  async def test_a_docker_auth_config_pulls_with_a_private_config_removed_after_and_never_reaches_the_container(
          self, manager, worker_host, container, application):
    auth = '{"auths":{"ghcr.io":{"auth":"dXNlcjp0b2tlbg=="}}}'
    patch_global_env({"env": f"REGISTRY={auth}"})
    commands_patch(application.id, {"env": "A=1\nDOCKER_AUTH_CONFIG=${global.REGISTRY}\nGIT_AUTH_TOKEN=t0ken"})
    await deploy(manager, container)
    content, mode = (worker_host.state / "pull-config").read_text().splitlines()
    assert (json.loads(content), mode) == (json.loads(auth), "600")
    assert not any(Path(config.WORKER_TMP_DIR).glob("pull-*"))
    assert placement_file(container, ".env").read_text() == 'A="1"'

  async def test_a_pull_without_a_docker_auth_config_uses_the_workers_own_login(self, manager, worker_host, container):
    await deploy(manager, container)
    assert not (worker_host.state / "pull-config").exists()

  async def test_a_deploy_that_fails_again_is_noticed_again_only_after_one_succeeded_between(
          self, manager, worker_host, container, notices):
    place(container, deployed(container))
    for fails in (True, True, False, True):
      if fails:
        worker_host.flag("up-fails")
      else:
        (worker_host.state / "up-fails").unlink()
      with pytest.raises(TaskFailed) if fails else contextlib.nullcontext():
        await deploy(manager, container)
    assert [(level, content.split(":")[0]) for level, content, _ in notices()] == [
        ("error", "Deploy of Demo / Web on w1 failed"), ("success", "Demo / Web on w1 deployed latest (abababababab)."),
        ("error", "Deploy of Demo / Web on w1 failed")]

  async def test_a_deploy_whose_start_fails_leaves_it_stopped_with_the_failure(self, manager, worker_host, container, notices):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    worker_host.flag("up-fails")
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    [(level, content, link)] = notices()
    assert (level, content.startswith("Deploy of Demo / Web on w1 failed: "), "pull access denied" in content, link) == (
        "error", True, True, PAGE)

    record = worker_record(container)
    assert worker_host.runtime(container) is None
    assert record.applied == deployed(container).applied
    assert record.settled.docker_start is None
    assert (record.settled.runtime_goal, record.settled.result) == ("stopped", "failed")
    assert "pull access denied" in record.settled.reason
    assert (record.operation.phase, record.operation.outcome, record.operation.verified_on_worker_at) == (
        "settled", "failed", VERIFIED)
    [admitted, failed] = events(container)
    assert (admitted, failed[:2]) == (("deploy", "admitted", record.operation.details), ("deploy", "failed"))
    assert failed[2] == {**record.operation.details, "error": record.settled.reason}

  @pytest.mark.parametrize("flag, detail", [("runs-another", "runs deployment another"), ("exits", "is exited")])
  async def test_a_deploy_that_does_not_run_its_deployment_has_failed(self, manager, worker_host, container, flag, detail):
    worker_host.flag(flag)
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    record = worker_record(container)
    assert detail in record.settled.reason and record.settled.result == "failed" and record.applied is None
    assert worker_host.runtime(container) is None

  async def test_a_deploy_cannot_replace_files_when_stop_verification_fails(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    worker_host.flag("daemon-down")
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    assert worker_host.runtime(container) is None
    assert not placement_file(container, ".env").exists() and not placement_file(container, "docker-compose.yml").exists()
    assert worker_record(container).operation.phase == "recovering"

  async def test_a_deploy_whose_stop_fails_changes_no_file_and_is_left_recovering(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    worker_host.flag("down-fails")
    with pytest.raises(TaskFailed):
      await deploy(manager, container)

    record = worker_record(container)
    assert not placement_file(container, ".env").exists() and not placement_file(container, "docker-compose.yml").exists()
    assert (record.operation.phase, record.operation.outcome) == ("recovering", "failed")
    assert record.settled == deployed(container).settled
    assert worker_host.runtime(container) == "running d0"

  async def test_a_failed_deploy_that_cannot_be_stopped_is_left_recovering(self, manager, worker_host, container):
    worker_host.flag("up-fails", "down-is-ignored")
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    record = worker_record(container)
    assert (record.operation.phase, record.operation.outcome, record.settled) == ("recovering", "failed", None)
    assert worker_host.runtime(container) == f"running {record.operation.id}"

  async def test_a_worker_lost_during_the_deploy_leaves_its_record_executing_for_recovery(
          self, manager, worker_host, container):
    worker_host.breaks_at = "up -d"
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    record = worker_record(container)
    assert (record.operation.phase, record.operation.outcome) == ("executing", None)
    assert Containers().target(container.id) == TargetRead("present", record)
    assert [(action, transition) for action, transition, _ in events(container)] == [("deploy", "admitted"), ("deploy", "failed")]

  async def test_a_deploy_whose_first_record_cannot_be_written_leaves_the_old_version_running(
          self, manager, worker_host, container, notices):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    before = worker_record(container)
    worker_host.records_fail = True
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    assert worker_host.runtime(container) == "running d0" and worker_record(container) == before
    [(level, text, _)] = notices()
    assert level == "error" and text.startswith("Deploy of Demo / Web on w1 failed: nothing was changed, since its record")
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["read_record"]
    assert [(action, transition) for action, transition, _ in events(container)] == [("deploy", "admitted"), ("deploy", "failed")]

  async def test_a_deploy_whose_rendering_fails_leaves_the_old_version_running(
          self, manager, worker_host, container, notices):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    before = worker_record(container)
    bad = replace(capture_deploy_config(container.application_id), command='sh -c "unclosed')
    with pytest.raises(TaskFailed):
      await run_deploy(manager, container, bad)
    assert worker_host.runtime(container) == "running d0" and worker_record(container) == before
    [(level, text, _)] = notices()
    assert level == "error" and "No closing quotation" in text
    assert [(action, transition) for action, transition, _ in events(container)] == [("deploy", "admitted"), ("deploy", "failed")]

  async def test_a_deploy_marks_the_application_logs(self, manager, worker_host, container, application):
    await deploy(manager, container)
    assert [line["message"] for line in Logs().query_application_lines("demo-web")["lines"]] == [
        "Deployed (task t1)"]

  async def test_a_failed_runtime_lookup_does_not_confirm_absence(self, manager, worker_host, container):
    worker_host.flag("daemon-down")
    with pytest.raises(CommandError):
      await manager.inspect_runtime(container.worker_id, container.id)

  async def test_a_similarly_named_runtime_is_not_the_target(self, manager, worker_host, container):
    (worker_host.state / f"runtime-{runtime_name(container.id)}-other").write_text("running|d0|||\n")
    reading, _, _ = await manager.inspect_runtime(container.worker_id, container.id)
    assert reading.state == "absent"

  async def test_inspect_runtime_reads_the_workers_boot_id_and_refuses_an_answer_without_one(self, manager, worker_host, container):
    reading, verified_at, docker_start = await manager.inspect_runtime(container.worker_id, container.id)
    assert (reading.state, verified_at, docker_start) == ("absent", VERIFIED, WORKER_BOOT_ID)
    worker_host.boot_id = ""
    with pytest.raises(Exception, match="Unexpected answer from the worker"):
      await manager.inspect_runtime(container.worker_id, container.id)


class TestFullDisk:
  """A Stop and a Delete on a worker that can't take the container's record."""

  async def test_a_stop_stops_the_container_says_so_and_settles_once_it_can_be_recorded(
          self, manager, worker_host, container, notices):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    before = worker_record(container)
    worker_host.records_fail = True
    with pytest.raises(TaskFailed, match="^it is stopped, but recording that on its worker could not be finished"):
      await manager.stop_container(container.id)
    assert worker_host.runtime(container) is None and worker_record(container) == before
    [(level, text, _)] = notices()
    assert level == "warning" and text.startswith("Demo / Web on w1 is stopped, but recording that on its worker could not be finished.")
    assert "acknowledged" not in text
    assert [(action, transition) for action, transition, _ in events(container)] == [("stop", "admitted"), ("stop", "failed")]
    worker_host.records_fail = False
    await manager.stop_container(container.id)
    settled = worker_record(container).settled
    assert (settled.runtime_goal, settled.result) == ("stopped", "succeeded")
    assert notices()[-1][:2] == ("success", "Demo / Web on w1 stopped.")

  async def test_a_stop_that_cannot_be_recorded_keeps_its_intent(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    await Containers().read(container)
    worker_host.records_fail = True
    manager.request_stop(container.id)
    await manager.run()
    assert Container.get_by_id(container.id).intent == "stop"

  async def test_a_delete_removes_the_container_its_files_and_its_row(self, manager, worker_host, container, notices):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    directory = Path(placement_dir(config.WORKER_HOME_DIR, container.id))
    (directory / "volumes").mkdir()
    (directory / "volumes" / "data").write_text("x")
    worker_host.records_fail = True
    await manager.delete_container(container.id)
    assert worker_host.runtime(container) is None and not directory.exists()
    assert Container.get_or_none(Container.id == container.id) is None
    assert notices()[-1][:2] == ("success", "Demo / Web on w1 deleted.")

  async def test_a_delete_whose_container_cannot_be_stopped_keeps_its_files_and_its_row(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    worker_host.records_fail = True
    worker_host.flag("down-fails")
    with pytest.raises(TaskFailed):
      await manager.delete_container(container.id)
    assert Path(placement_dir(config.WORKER_HOME_DIR, container.id)).exists()
    assert Container.get_or_none(Container.id == container.id) is not None


def report_memory(container, megabytes):
  WorkerReports().accept(container.worker_id, [Snapshot(
      at=VERIFIED, host=replace(HostReading(*([None] * 13)), mem_total=megabytes * 2**20), containers={},
      traefik_reachable=True)])


class TestImageRefusals:
  """The image is pulled before the container is stopped: one that can't be is a refusal, which leaves the record and
  the running container as they were and says why (a Git application's build is `test_builds`)."""

  @pytest.fixture
  def running(self, worker_host, container):
    """The container running its deployment d0, as its record says."""
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    return "running d0"

  async def test_an_image_that_cannot_be_got_refuses_the_deploy_untouched_with_a_notice_and_clears_its_intent(
          self, manager, worker_host, container, application, notices, running):
    worker_host.flag("pull-fails")
    manager.request_deploy(container.id)
    await manager.run()

    assert (worker_record(container), worker_host.runtime(container), intent(container)) == (
        deployed(container), running, None)
    [(action, transition, reason)] = events(container)
    assert (action, transition, reason["refusal"], "manifest unknown" in reason["detail"]) == (
        "deploy", "rejected", "pull_failed", True)
    [(level, content, link)] = notices()
    assert content.startswith("Deploy of Demo / Web on w1 was refused, so it was left as it was: its image could not be pulled: ")
    assert (level, "manifest unknown" in content, link) == ("error", True, PAGE)

  async def test_a_pull_that_names_no_digest_is_refused(self, manager, worker_host, container, running, monkeypatch):
    real = worker_host.exec_command

    async def silent_pull(hostname, command, **options):
      if command.startswith("docker pull"):
        return 0, ["Status: Downloaded newer image for nginx"]
      return await real(hostname, command, **options)

    monkeypatch.setattr(worker_host, "exec_command", silent_pull)
    with pytest.raises(TaskFailed, match="its image could not be pulled: The pull did not say which image it got"):
      await deploy(manager, container)
    assert worker_record(container) == deployed(container)

  async def test_leftover_units_are_stopped_before_the_image_is_got(self, manager, worker_host, container, application):
    worker_host.leave_unit(container.id)
    await deploy(manager, container)
    assert worker_host.units() == []

  @pytest.mark.parametrize("failure", ["units-stay", "list-fails"])
  async def test_unconfirmed_cleanup_refuses_deploy_before_any_pull(
          self, manager, worker_host, container, application, notices, running, failure):
    worker_host.leave_unit(container.id)
    worker_host.flag(failure)
    with pytest.raises(TaskFailed, match="what earlier work on it left running could not be stopped"):
      await deploy(manager, container)
    assert (worker_record(container), worker_host.runtime(container)) == (deployed(container), running)
    assert not (worker_host.state / "pulled").exists()
    assert events(container)[0][2]["refusal"] == "leftovers"
    assert [level for level, _, _ in notices()] == ["error"]

  async def test_a_deploy_refused_without_detail_notifies_before_recording_its_event(
          self, manager, worker_host, container, application, notices, running, monkeypatch):
    Application.update(cpu_limit=8).where(Application.id == application.id).execute()
    WorkerReports().accept(container.worker_id, [Snapshot(
        at=VERIFIED, host=replace(HostReading(*([None] * 13)), cores=2), containers={}, traefik_reachable=True)])
    order = []
    real_record = lifecycle_module.record_container_event
    real_notify = Notifications.notify

    def spy_notify(self, *args, **kwargs):
      order.append("notify")
      return real_notify(self, *args, **kwargs)

    def spy_record(*args, **kwargs):
      order.append("event")
      return real_record(*args, **kwargs)

    monkeypatch.setattr(Notifications, "notify", spy_notify)
    monkeypatch.setattr(lifecycle_module, "record_container_event", spy_record)
    with pytest.raises(TaskFailed, match="its CPU limit is more than its worker has"):
      await deploy(manager, container)
    assert order == ["notify", "event"]
    assert notices() == [(
        "error",
        "Deploy of Demo / Web on w1 was refused, so it was left as it was: its CPU limit is more than its worker has.",
        PAGE)]


class TestUnitCleanup:
  async def test_a_stop_refuses_to_run_compose_down_while_its_slot_unit_stays_active(
          self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    worker_host.leave_unit(container.id)
    worker_host.flag("units-stay")
    with pytest.raises(TaskFailed, match="what earlier work on it left running could not be stopped"):
      await manager.stop_container(container.id)
    assert worker_host.runtime(container) == "running d0"


class TestStop:
  async def test_a_stop_commits_stopped_and_keeps_the_applied_deployment(self, manager, worker_host, container, notices):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    await manager.stop_container(container.id)
    assert notices() == [("success", "Demo / Web on w1 stopped.", PAGE)]

    record = worker_record(container)
    assert worker_host.runtime(container) is None
    assert record.applied == deployed(container).applied
    assert record.settled.docker_start is None
    assert (record.settled.runtime_goal, record.settled.result, record.settled.operation_id) == (
        "stopped", "succeeded", record.operation.id)
    assert (record.operation.contract, record.operation.phase, record.operation.verified_on_worker_at) == (
        "stop", "settled", VERIFIED)
    assert events(container) == [("stop", "admitted", None), ("stop", "succeeded", None)]

  async def test_a_stop_of_a_container_never_deployed_records_it_stopped(self, manager, worker_host, container):
    await manager.stop_container(container.id)
    record = worker_record(container)
    assert (record.applied, record.settled.runtime_goal, record.settled.result) == (None, "stopped", "succeeded")

  async def test_a_stop_that_leaves_it_running_is_left_recovering(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    worker_host.flag("down-is-ignored")
    with pytest.raises(TaskFailed):
      await manager.stop_container(container.id)
    record = worker_record(container)
    assert (record.operation.phase, record.operation.outcome, record.settled) == (
        "recovering", "failed", deployed(container).settled)
    assert "still running" in record.operation.reason


class TestRefusals:
  @pytest.mark.parametrize("operation", ["deploy", "stop"])
  async def test_an_unreachable_worker_refuses_it_with_no_effect(self, manager, worker_host, container, operation):
    worker_host.run(container, "running d0")
    worker_host.reachable = False
    with pytest.raises(TaskFailed):
      await (deploy(manager, container) if operation == "deploy" else manager.stop_container(container.id))
    worker_host.reachable = True
    assert (worker_record(container), worker_host.runtime(container)) == (None, "running d0")
    assert events(container) == [(operation, "rejected", {"refusal": "unreachable"})]

  async def test_a_worker_whose_machine_is_not_its_own_says_so(self, manager, worker_host, container, notices):
    worker_host.reachable, worker_host.withholds = False, "its machine isn't set up as this worker"
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    assert [text for _, text, _ in notices()] == ["Deploy of Demo / Web on w1 was refused, so it was left as it was: its worker can't be "
                                                  "reached: its machine isn't set up as this worker"]

  @pytest.mark.parametrize("found, refusal", [
      ("unsettled", "interrupted"), ("invalid", "invalid_record"), ("another Sage", "authority")])
  async def test_a_record_it_cannot_build_on_refuses_it_untouched(self, manager, worker_host, container, found, refusal):
    record = {
        "unsettled": TargetRecord(authority(container), operation=Operation("d9", "deploy", "executing")),
        "invalid": "not a record\n",
        "another Sage": replace(deployed(container), authority=Authority("ffffffffffffffff", "1111111111111111", container.id)),
    }[found]
    place(container, record)
    before = Path(record_path(config.WORKER_HOME_DIR, container.id)).read_text()
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    assert Path(record_path(config.WORKER_HOME_DIR, container.id)).read_text() == before
    assert events(container) == [("deploy", "rejected", {"refusal": refusal})]

  async def test_a_deploy_whose_volume_was_deleted_after_its_request_is_refused_untouched(
          self, manager, worker_host, container, application):
    volume = Volume.create(application=application, name="data", path="/data")
    requested = capture_deploy_config(application.id)
    delete_volume(volume.id)
    with pytest.raises(TaskFailed, match="a volume it was requested with was deleted"):
      await run_deploy(manager, container, requested)
    assert (worker_record(container), worker_host.runtime(container)) == (None, None)
    assert events(container) == [("deploy", "rejected", {"refusal": "volume_deleted"})]

  @pytest.mark.parametrize("cores, refused", [(2, True), (4, False), (None, False)])
  async def test_a_cpu_limit_over_the_workers_reported_cpus_refuses_the_deploy_untouched(
          self, manager, worker_host, container, application, cores, refused):
    commands_patch(application.id, {"cpu_limit": 3.0})
    if cores is not None:
      WorkerReports().accept(container.worker_id, [Snapshot(
          at=VERIFIED, host=replace(HostReading(*([None] * 13)), cores=cores), containers={}, traefik_reachable=True)])
    requested = capture_deploy_config(application.id)
    if refused:
      with pytest.raises(TaskFailed, match="its CPU limit is more than its worker has"):
        await run_deploy(manager, container, requested)
      assert (worker_record(container), worker_host.runtime(container)) == (None, None)
      assert events(container) == [("deploy", "rejected", {"refusal": "cpu_limit"})]
    else:
      await run_deploy(manager, container, requested)
      assert events(container)[-1][:2] == ("deploy", "succeeded")

  async def test_a_volume_deleted_as_a_deploy_is_asked_refuses_it_and_clears_its_intent(
          self, manager, worker_host, container, application):
    volume = Volume.create(application=application, name="data", path="/data")
    request = manager.deploy_request(container, capture_deploy_config(application.id))
    delete_volume(volume.id)
    manager.add_task(**request)
    await manager.run()
    assert (intent(container), worker_record(container)) == (None, None)
    assert events(container) == [("deploy", "rejected", {"refusal": "volume_deleted"})]

  def test_a_container_with_a_deploy_asked_refuses_its_volumes_deletion(self, manager, container, application):
    volume = Volume.create(application=application, name="data", path="/data")
    manager.request_deploy(container.id)
    with pytest.raises(Conflict, match="every container of its application is stopped"):
      delete_volume(volume.id)
    assert Volume.get_or_none(Volume.id == volume.id) is not None

  async def test_a_record_from_before_a_restore_does_not_refuse_and_gives_nothing_to_the_new_authority(
          self, manager, worker_host, container):
    place(container, replace(deployed(container), authority=authority(container, generation="9999999999999999")))
    worker_host.run(container, "running d0")
    await manager.stop_container(container.id)
    record = worker_record(container)
    assert (record.authority, record.applied, record.settled.result) == (authority(container), None, "succeeded")
    assert worker_host.runtime(container) is None

  async def test_a_container_deleted_before_its_turn_is_nothing_to_do(self, manager, worker_host, container):
    container_id = container.id
    container.delete_instance()
    worker_host.reachable = False
    await manager.stop_container(container_id)
    assert ContainerEvent.select().count() == 0


DETAILS = {"image": "nginx@sha256:" + "9" * 64, "version": "latest (999999999999)"}


def unsettled(container):
  return TargetRecord(authority(container), operation=Operation("d9", "deploy", "executing", details=DETAILS))


class TestDelete:
  async def test_a_delete_removes_the_placement_then_the_row_with_its_domains(
          self, manager, worker_host, container, application, notices):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    domain = Domain.create(name="shop", type="public", port=80, container=container)
    await manager.delete_container(container.id)
    assert notices() == [("success", "Demo / Web on w1 deleted.", PAGE)]

    assert not Path(placement_dir(config.WORKER_HOME_DIR, container.id)).exists()
    assert worker_host.runtime(container) is None
    assert Container.get_or_none(Container.id == container.id) is None
    assert Domain.get_or_none(Domain.id == domain.id) is None
    assert Containers().target(container.id) == TargetRead("unobserved")
    assert [(action, transition) for action, transition, _ in events(container)] == [("delete", "admitted"), ("delete", "succeeded")]
    assert [line["message"] for line in Logs().query_application_lines("demo-web")["lines"]] == [
        "Removed from this worker (task t1)"]

  @pytest.mark.parametrize("found", ["unsettled", "invalid"])
  async def test_a_delete_stops_what_old_work_left_running_and_does_not_wait_for_it(
          self, manager, worker_host, container, found):
    place(container, unsettled(container) if found == "unsettled" else "not a record\n")
    worker_host.run(container, "running d9")
    worker_host.leave_unit(container.id)
    await manager.delete_container(container.id)
    assert Container.get_or_none(Container.id == container.id) is None and worker_host.runtime(container) is None
    assert worker_host.units() == []

  async def test_a_delete_whose_old_work_cannot_be_stopped_runs_nothing_beside_it(self, manager, worker_host, container):
    place(container, unsettled(container))
    worker_host.run(container, "running d9")
    worker_host.leave_unit(container.id)
    worker_host.flag("units-stay")
    with pytest.raises(TaskFailed):
      await manager.delete_container(container.id)
    assert (worker_record(container), worker_host.runtime(container)) == (unsettled(container), "running d9")
    assert Container.get_or_none(Container.id == container.id) is not None

  @pytest.mark.parametrize("found", ["unsettled", "invalid"])
  async def test_a_failed_delete_over_old_work_is_left_recovering(self, manager, worker_host, container, found):
    place(container, unsettled(container) if found == "unsettled" else "not a record\n")
    worker_host.run(container, "running d9")
    worker_host.flag("down-is-ignored")
    with pytest.raises(TaskFailed):
      await manager.delete_container(container.id)
    record = worker_record(container)
    assert (record.operation.contract, record.operation.phase) == ("delete", "recovering")
    assert Container.get_or_none(Container.id == container.id) is not None
    assert [(action, transition) for action, transition, _ in events(container)] == [
        *([("deploy", "interrupted")] if found == "unsettled" else []), ("delete", "admitted"), ("delete", "failed")]

  async def test_an_unreachable_worker_refuses_a_delete_without_force(self, manager, worker_host, container):
    worker_host.reachable = False
    with pytest.raises(TaskFailed):
      await manager.delete_container(container.id)
    assert Container.get_or_none(Container.id == container.id) is not None
    assert events(container) == [("delete", "rejected", {"refusal": "unreachable"})]

  async def test_a_forced_delete_of_a_worker_that_is_gone_removes_only_the_row(self, manager, worker_host, container, notices):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    worker_host.reachable = False
    await manager.delete_container(container.id, force=True)
    assert notices() == [("warning", "Demo / Web on w1 deleted from Sage. Its worker could not be reached: the container is removed there once it is "
                          "back online, with its volumes' data unless that is from before a platform restore: then it is kept.",
                          PAGE)]
    assert Container.get_or_none(Container.id == container.id) is None
    assert (worker_record(container), worker_host.runtime(container)) == (deployed(container), "running d0")
    assert events(container) == [("delete", "admitted", {"worker": "unreachable"}),
                                 ("delete", "succeeded", {"worker": "not cleaned up"})]

  async def test_a_forced_delete_of_a_worker_that_answers_cleans_it(self, manager, worker_host, container):
    place(container, deployed(container))
    await manager.delete_container(container.id, force=True)
    assert not Path(placement_dir(config.WORKER_HOME_DIR, container.id)).exists()

  async def test_another_sages_record_refuses_a_delete(self, manager, worker_host, container):
    place(container, replace(deployed(container), authority=Authority("ffffffffffffffff", "1111111111111111", container.id)))
    with pytest.raises(TaskFailed):
      await manager.delete_container(container.id, force=True)
    assert events(container) == [("delete", "rejected", {"refusal": "authority"})]
    assert worker_record(container) is not None

  async def test_unconfirmed_directory_removal_preserves_delete_intent_without_rewriting_the_record(
          self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.loses = "mv -T"
    manager.request_delete(container.id)
    await manager.run()
    assert intent(container) == "delete"
    operation = worker_record(container).operation
    assert (operation.contract, operation.phase) == ("delete", "executing")
    assert events(container)[-1][:2] == ("delete", "failed")

    worker_host.loses = None
    manager.request_delete(container.id, resume=True)
    await manager.run()
    assert Container.get_or_none(Container.id == container.id) is None
    assert not placement_file(container, "").exists()

  async def test_a_failed_delete_keeps_the_row_and_says_why(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    worker_host.flag("down-fails")
    with pytest.raises(TaskFailed):
      await manager.delete_container(container.id)
    record = worker_record(container)
    assert Container.get_or_none(Container.id == container.id) is not None
    assert (record.operation.contract, record.operation.outcome) == ("delete", "failed")
    assert "down failed" in record.operation.reason


class TestDomainApplies:
  @pytest.fixture
  def domains(self, container, application):
    from services.db.models import Worker
    other = Container.create(application=application, worker=Worker.create(hostname="w2", subdomain="blue"))
    Domain.create(name="other", type="public", port=80, container=other)
    return sorted(Domain.create(name=name, type="public", port=80, container=container).id for name in ("shop", "api"))

  async def test_a_deploy_a_stop_a_failure_and_a_delete_wake_the_containers_worker_reconciler(
          self, manager, worker_host, container):
    await deploy(manager, container)
    await manager.stop_container(container.id)
    worker_host.flag("up-fails")
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    (worker_host.state / "up-fails").unlink()
    await manager.delete_container(container.id)
    assert manager.reconciled_workers == ["w1"] * 4 and manager.woke_routing == 0

  async def test_a_delete_of_a_container_with_domains_wakes_routing(
          self, manager, worker_host, container, domains):
    await deploy(manager, container)
    manager.reconciled_workers.clear()
    await manager.delete_container(container.id)
    assert manager.woke_routing == 1 and manager.reconciled_workers == []

  async def test_a_delete_still_wakes_worker_reconciler_when_directory_removal_is_unconfirmed(
          self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    worker_host.loses = "mv -T"
    with pytest.raises(TaskFailed):
      await manager.delete_container(container.id)
    assert worker_host.runtime(container) is None and manager.reconciled_workers == ["w1"]

  async def test_a_refused_operation_wakes_nothing(self, manager, worker_host, container):
    worker_host.reachable = False
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    assert manager.reconciled_workers == [] and manager.woke_routing == 0


class TestDeleteRequests:
  @pytest.fixture
  def other(self, application):
    from services.db.models import Worker
    return Container.create(application=application, worker=Worker.create(hostname="w2", subdomain="blue"))

  def test_a_delete_cancels_the_containers_queued_tasks_and_no_other(self, manager, container, other):
    manager.request_deploy(container.id)
    kept = manager.request_deploy(other.id)
    delete = manager.request_delete(container.id)
    assert [entry["task_id"] for entry in manager.task_queue.snapshot()["queued"]] == [kept, delete]
    [entry] = [entry for entry in manager.task_queue.snapshot()["queued"] if entry["task_id"] == delete]
    assert (entry["name"], entry["key"], entry["params"]) == (
        "delete", ["delete", container.id], {"container_id": container.id, "force": False})

  @pytest.mark.parametrize("running", ["deploy", "stop"])
  async def test_a_delete_cancels_the_running_operation_and_runs_once_it_has_ended(self, manager, container, running):
    ran = []

    async def holds(container_id, **arguments):
      try:
        await cancellable_sleep(60)
      except TaskCancelled:
        ran.append(f"{running} cancelled")
        raise

    async def deletes(container_id, force):
      ran.append("delete")

    setattr(manager, f"{running}_container", holds)
    manager.delete_container = deletes
    getattr(manager, f"request_{running}")(container.id)
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    assert manager.request_delete(container.id)
    await manager.run()
    await manager.run()
    assert ran == [f"{running} cancelled", "delete"]

  @pytest.mark.parametrize("request_name", ["request_deploy", "request_stop"])
  def test_deploy_and_stop_are_refused_while_it_is_being_deleted(self, manager, container, request_name):
    manager.request_delete(container.id)
    with pytest.raises(Conflict, match="being deleted"):
      getattr(manager, request_name)(container.id)

  @pytest.mark.parametrize("resume", [False, True], ids=["past a check that let it through", "resumed"])
  def test_the_queue_itself_refuses_a_request_while_it_is_being_deleted(self, manager, container, monkeypatch, resume):
    delete = manager.request_delete(container.id)
    monkeypatch.setattr(manager, "request_refusal", lambda container, name: None)
    monkeypatch.setattr(manager, "resumable_deploy", lambda container, deploy: {"task": "q1"})
    with pytest.raises(Conflict, match="^This container can't take this request: it is being deleted.$"):
      manager.request_deploy(container.id, resume=resume)
    assert [entry["task_id"] for entry in manager.task_queue.snapshot()["queued"]] == [delete]
    assert (intent(container), intent_params(container)) == ("delete", {"task": delete})

  def test_a_request_for_all_is_refused_while_a_container_is_being_deleted(self, manager, application, container, other):
    manager.request_delete(other.id)
    with pytest.raises(Conflict, match="^A container of this application can't take this request: it is being deleted.$"):
      manager.request_deploy_all(application.id)

  async def test_a_forced_delete_cancels_a_running_delete_and_runs_once_it_has_ended(self, manager, container):
    given = []

    async def deletes(container_id, force):
      given.append(force)
      if not force:
        await cancellable_sleep(60)
        given.append("finished")

    manager.delete_container = deletes
    manager.request_delete(container.id)
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    assert manager.request_delete(container.id, force=True)
    await manager.run()
    await manager.run()
    assert given == [False, True]

  def test_a_delete_asked_while_a_forced_one_waits_is_refused(self, manager, container):
    forced = manager.request_delete(container.id, force=True)
    with pytest.raises(Conflict, match="^This container can't take this request: it is being deleted.$"):
      manager.request_delete(container.id)
    assert [entry["task_id"] for entry in manager.task_queue.snapshot()["queued"]] == [forced]

  @pytest.mark.parametrize("force", [False, True])
  def test_a_stop_asked_again_while_a_delete_waits_is_refused_by_it_in_the_queue(self, manager, container, force):
    delete = manager.request_delete(container.id, force=force)
    with pytest.raises(Conflict, match="^This container can't take this request: it is being deleted.$"):
      manager.request_stop(container.id, resume=True)
    assert [entry["task_id"] for entry in manager.task_queue.snapshot()["queued"]] == [delete]

  def test_a_forced_delete_replaces_a_waiting_one(self, manager, container):
    manager.request_delete(container.id)
    manager.request_delete(container.id, force=True)
    assert [entry["params"]["force"] for entry in manager.task_queue.snapshot()["queued"]] == [True]


def intent(container):
  return Container.get_by_id(container.id).intent


def kill(manager):
  """The Manager is gone at once: what runs is cut off, and nothing it does is stored any more."""
  def gone(changes):
    raise RuntimeError("killed")

  manager.task_queue._save = gone
  for handle in list(manager.task_queue._handles):
    handle.cancel()


class TestIntent:
  @pytest.mark.parametrize("operation", ["deploy", "stop", "delete"])
  def test_a_request_is_its_intent_as_soon_as_it_is_accepted(self, manager, container, operation):
    task = getattr(manager, f"request_{operation}")(container.id)
    assert (intent(container), intent_params(container)["task"]) == (operation, task)

  @pytest.mark.parametrize("operation", ["deploy", "stop", "delete"])
  @pytest.mark.parametrize("ends", ["stopped", "killed"])
  async def test_a_request_still_queued_when_the_manager_exits_is_done_after_its_restart(
          self, manager, worker_host, container, operation, ends):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    task = getattr(manager, f"request_{operation}")(container.id)
    manager.stop_tasks() if ends == "stopped" else kill(manager)
    await restart(worker_host, container)
    assert Task.get_by_id(task).status == "interrupted"
    if operation == "delete":
      assert Container.get_or_none(Container.id == container.id) is None and worker_host.runtime(container) is None
      return
    record = worker_record(container)
    assert (intent(container), record.operation.contract, record.settled.result) == (None, operation, "succeeded")
    assert record.settled.runtime_goal == {"deploy": "running", "stop": "stopped"}[operation]

  async def test_a_kill_while_a_stop_waits_for_the_deploy_it_cancels_does_not_deploy_again(
          self, manager, worker_host, container):
    async def holds(container_id, deploy):
      await asyncio.Event().wait()

    manager.deploy_container = holds
    manager.request_deploy(container.id)
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    manager.request_stop(container.id)
    kill(manager)
    await asyncio.sleep(0)
    await restart(worker_host, container)
    record = worker_record(container)
    assert (intent(container), record.operation.contract, record.settled.runtime_goal, deploys(container)) == (
        None, "stop", "stopped", 0)

  async def test_the_latest_request_accepted_is_the_intent_whatever_becomes_of_the_ones_it_replaced(self, manager, container):
    replaced = manager.request_deploy(container.id)
    latest = manager.request_deploy(container.id)
    assert (Task.get_by_id(replaced).status, intent_params(container)["task"]) == ("cancelled", latest)
    manager.request_stop(container.id)
    assert (Task.get_by_id(latest).status, intent(container)) == ("cancelled", "stop")
    manager.request_delete(container.id)
    assert intent(container) == "delete"

  async def test_a_request_the_queue_does_not_take_leaves_the_running_ones(self, manager, container):
    release = asyncio.Event()

    async def holds(container_id, deploy):
      await release.wait()

    manager.deploy_container = holds
    running = manager.request_deploy(container.id)
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    with pytest.raises(Conflict):
      manager.request_deploy(container.id)
    assert intent_params(container)["task"] == running
    release.set()
    await manager.run()
    assert intent(container) is None

  def test_a_request_that_can_not_be_stored_leaves_the_one_before_it(self, manager, container, monkeypatch):
    before = manager.request_deploy(container.id)

    def fails(task, status):
      follow_task(task, status)
      raise RuntimeError("the disk is full")

    follow_task = commands.follow_task
    monkeypatch.setattr("services.history.follow_task", fails)
    with pytest.raises(RuntimeError):
      manager.request_stop(container.id)
    assert (intent(container), intent_params(container)["task"]) == ("deploy", before)
    assert [(row.task_id, row.status) for row in Task.select()] == [(before, "queued")]
    assert [task["task_id"] for task in manager.task_queue.snapshot()["queued"]] == [before]

  @pytest.mark.parametrize("operation", ["deploy", "stop"])
  async def test_one_whose_end_can_not_be_stored_is_settled_once_it_can_and_a_deploy_not_done_twice(
          self, manager, worker_host, container, operation):
    save = manager.task_queue._save

    def fails_at_the_end(changes):
      if any(status == "completed" for _, status in changes):
        raise RuntimeError("the disk is full")
      return save(changes)

    manager.task_queue._save = fails_at_the_end
    task = getattr(manager, f"request_{operation}")(container.id)
    await manager.run()
    assert (intent(container), Task.get_by_id(task).status) == (operation, "running")
    manager.task_queue._save = save
    manager.interrupt_lost_tasks()
    assert Task.get_by_id(task).status == "interrupted"
    report_runtime(worker_host, container)
    await manager.observe_containers()
    await manager.run()
    assert intent(container) is None and worker_record(container).settled.result == "succeeded"
    assert deploys(container) == (1 if operation == "deploy" else 0)

  async def test_a_forced_delete_is_its_own_task_and_leaves_the_intent_of_a_delete_until_it_succeeds(
          self, manager, container):
    async def deletes(container_id, force):
      assert intent(container) == "delete"

    manager.delete_container = deletes
    forced = manager.request_delete(container.id, force=True)
    [entry] = manager.task_queue.snapshot()["queued"]
    assert (entry["task_id"], entry["name"], entry["key"], entry["params"]) == (
        forced, "force_delete", ["delete", container.id, "force"], {"container_id": container.id, "force": True})
    await manager.run()
    assert intent(container) is None

  async def test_a_deploy_that_succeeds_clears_it(self, manager, worker_host, container):
    manager.request_deploy(container.id)
    await manager.run()
    assert worker_record(container).settled.result == "succeeded" and intent(container) is None

  @pytest.mark.parametrize("operation, kept", [("deploy", None), ("stop", "stop"), ("delete", "delete")])
  async def test_a_failed_deploy_clears_it_and_a_failed_stop_or_delete_keeps_it_to_be_asked_again(
          self, manager, container, operation, kept):
    async def fails(container_id, **arguments):
      raise TaskFailed()

    setattr(manager, f"{operation}_container", fails)
    getattr(manager, f"request_{operation}")(container.id)
    await manager.run()
    assert intent(container) == kept

  def test_while_a_stop_is_not_done_every_other_request_is_refused_but_a_stop_or_a_delete(self, manager, container):
    Container.update(intent="stop").where(Container.id == container.id).execute()
    with pytest.raises(Conflict, match="^Deploy refused: it is being stopped.$"):
      manager.request_deploy(container.id)
    assert manager.request_stop(container.id)
    assert manager.request_delete(container.id)

  def test_while_a_delete_is_not_done_a_stop_is_refused(self, manager, container):
    Container.update(intent="delete").where(Container.id == container.id).execute()
    with pytest.raises(Conflict, match="^Stop refused: it is being deleted.$"):
      manager.request_stop(container.id)

  @pytest.mark.parametrize("operation", ["stop", "delete"])
  async def test_a_stop_or_delete_refused_at_its_start_says_so(self, manager, worker_host, container, notices, operation):
    worker_host.reachable = False
    with pytest.raises(TaskFailed):
      await getattr(manager, f"{operation}_container")(container.id)
    assert notices() == [("error", f"{operation.title()} of Demo / Web on w1 was refused: its worker can't be reached.", PAGE)]

  async def test_a_request_cut_off_by_the_shutdown_keeps_it(self, manager, container):
    async def cut_off(container_id):
      raise TaskCancelled(shutdown=True)

    manager.stop_container = cut_off
    manager.request_stop(container.id)
    await manager.run()
    assert intent(container) == "stop"

  async def test_deploy_intent_cleared_on_user_cancel_and_preserved_on_shutdown(self, manager, container):
    async def cancelled_user(container_id, deploy):
      raise TaskCancelled(shutdown=False)

    manager.deploy_container = cancelled_user
    manager.request_deploy(container.id)
    await manager.run()
    assert intent(container) is None

    async def cancelled_shutdown(container_id, deploy):
      raise TaskCancelled(shutdown=True)

    manager.deploy_container = cancelled_shutdown
    manager.request_deploy(container.id)
    await manager.run()
    assert intent(container) == "deploy"

  async def test_a_shutdown_while_a_stop_waits_for_the_deploy_it_cancels_keeps_the_stop(self, manager, container):
    started, release = asyncio.Event(), asyncio.Event()

    async def holds(container_id, deploy):
      started.set()
      await release.wait()
      check_cancelled()

    manager.deploy_container = holds
    manager.request_deploy(container.id)
    manager.task_queue.dispatch_tick()
    await started.wait()
    assert intent(container) == "deploy"

    stop = manager.request_stop(container.id)
    manager.stop_tasks()
    release.set()
    await manager.run()
    assert (intent(container), intent_params(container)) == ("stop", {"task": stop})

  async def test_a_delete_asked_while_a_deploy_runs_keeps_its_own_once_the_deploy_ends(self, manager, container):
    release, deleting = asyncio.Event(), asyncio.Event()

    async def holds(container_id, deploy):
      await release.wait()

    async def deletes(container_id, force):
      assert intent(container) == "delete"
      deleting.set()

    manager.deploy_container, manager.delete_container = holds, deletes
    manager.request_deploy(container.id)
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    manager.request_delete(container.id)
    release.set()
    await manager.run()
    await manager.run()
    assert deleting.is_set() and intent(container) is None


REPORTED = itertools.count(1)


def report_runtime(worker_host, container):
  """A report from the container's worker of the runtime it has now, gathered after everything verified before it."""
  path = worker_host.state / f"runtime-{runtime_name(container.id)}"
  readings = {}
  if path.exists():
    status, deployment, *owner = path.read_text().strip().split("|")
    name = runtime_name(container.id)
    readings[name] = ContainerReading(
        name=name, status=status, image="nginx", labels=runtime_labels(Authority(*owner), deployment, "demo-web"), exit_code=0,
        oom_killed=False, started_at=1, finished_at=None, health=None, cpu_percent=None, mem_bytes=None, net_rx_bytes=None,
        net_tx_bytes=None)
  WorkerReports().accept(container.worker_id, [Snapshot(
      at=VERIFIED + timedelta(seconds=next(REPORTED)), host=HostReading(*([None] * 13)), containers=readings,
      traefik_reachable=True, docker_start=worker_host.boot_id)])


async def restart(worker_host, *containers):
  """A new Manager over the same database and workers, until it has read the records and converged."""
  Containers().clear()
  manager = Lifecycle()
  manager.interrupt_lost_tasks()
  try:
    for _ in range(5):
      for container in containers:
        report_runtime(worker_host, container)
      await manager.observe_containers()
      while manager.task_queue.snapshot()["queued"]:
        await manager.run()
  finally:
    manager.pool.shutdown(wait=False, cancel_futures=True)


@contextlib.contextmanager
def crash_after_outcome(monkeypatch):
  """The Manager exits once a Deploy's outcome, a success or a failure, is on the worker, before its intent is cleared."""
  async def exits(container, text):
    raise TaskCancelled(shutdown=True)

  with monkeypatch.context() as patch:
    patch.setattr("services.manager.containers.mark", exits)
    patch.setattr("services.manager.lifecycle.mark", exits)
    yield


@contextlib.contextmanager
def crash_after_write(monkeypatch):
  """The Manager exits as soon as a Deploy's outcome is on the worker, before its event is recorded."""
  write = Containers.write

  async def exits(self, container, record):
    await write(self, container, record)
    if record.operation.outcome is not None:
      raise TaskCancelled(shutdown=True)

  with monkeypatch.context() as patch:
    patch.setattr(Containers, "write", exits)
    yield


def deploys(container):
  """How many Deploys of the container began."""
  return sum((action, transition) == ("deploy", "admitted") for action, transition, _ in events(container))


def intent_params(container):
  return Container.get_by_id(container.id).intent_params


UNREADABLE = "Demo / Web on w1 was stopped: its worker record could not be read. A new Deploy is required."


class TestDeployAsSageStops:
  @pytest.fixture
  def stops_at(self, manager, worker_host, monkeypatch):
    """Stops Sage as a command holding the text begins."""
    def at(text):
      original = worker_host.exec_command

      async def exec_command(hostname, command, *args, **kwargs):
        if text in command:
          manager.stop_tasks()
        return await original(hostname, command, *args, **kwargs)

      monkeypatch.setattr(worker_host, "exec_command", exec_command)
    return at

  @pytest.mark.parametrize("command", [" down", " up -d "])
  async def test_one_that_stops_the_old_version_finishes_and_is_not_asked_again(
          self, manager, worker_host, container, stops_at, command):
    await deploy(manager, container)
    old = worker_record(container).applied.deployment_id
    stops_at(command)
    task = manager.request_deploy(container.id)
    await manager.run()
    assert manager.task_state() == "stopping"
    record = worker_record(container)
    assert record.applied.deployment_id != old and record.operation.outcome == "succeeded"
    assert worker_host.runtime(container) == f"running {record.applied.deployment_id}"
    assert Task.get(Task.task_id == task).status == "completed" and intent(container) is None

  async def test_one_that_only_pulls_is_cut_off_with_the_old_version_running_and_asked_again(
          self, manager, worker_host, container, stops_at):
    await deploy(manager, container)
    before = worker_record(container)
    stops_at("docker pull")
    manager.request_deploy(container.id)
    await manager.run()
    assert worker_record(container) == before
    assert worker_host.runtime(container) == f"running {before.applied.deployment_id}"
    assert intent(container) == "deploy"


class TestDeployAfterARestart:
  @pytest.fixture
  def other(self, application):
    from services.db.models import Worker
    return Container.create(application=application, worker=Worker.create(hostname="w2", subdomain="blue"))

  async def crash(self, manager, worker_host, container, monkeypatch, at, crash=crash_after_outcome):
    """A Deploy of the container cut off by the Manager's exit: `succeeded` or `failed` once that is on the worker,
    `pull` before it does anything, or `up` with its effects begun."""
    if at in ("pull", "up"):
      worker_host.cancels_at, worker_host.cancels_shutdown = {"pull": "docker pull", "up": "up -d"}[at], True
    if at == "failed":
      worker_host.flag("up-fails")
    manager.request_deploy(container.id)
    with crash(monkeypatch):
      await manager.run()
    worker_host.cancels_at = None
    (worker_host.state / "up-fails").unlink(missing_ok=True)
    assert intent(container) == "deploy"

  async def test_its_intent_keeps_its_id_and_its_inputs_hash_and_no_input(self, manager, worker_host, container, monkeypatch):
    Application.update(env="SECRET=s3cr3t").execute()
    await self.crash(manager, worker_host, container, monkeypatch, "pull")
    params = intent_params(container)
    assert params == {"task": Task.get().task_id, "inputs": capture_deploy_config(container.application_id).content_hash}

  @pytest.mark.parametrize("outcome", ["succeeded", "failed"])
  @pytest.mark.parametrize("change", ["none", "env", "undeployable"])
  async def test_one_that_reached_its_outcome_is_not_done_again_whatever_its_inputs_are_now(
          self, manager, worker_host, container, monkeypatch, notices, outcome, change):
    await self.crash(manager, worker_host, container, monkeypatch, outcome)
    record, noticed = worker_record(container), notices()
    assert (record.settled.result, record.operation.id) == (outcome, intent_params(container)["task"])
    if change != "none":
      Application.update(**({"env": "NEW=1"} if change == "env" else {"image": ""})).execute()
    await restart(worker_host, container)
    assert (intent(container), intent_params(container), deploys(container)) == (None, None, 1)
    assert (worker_record(container), notices()) == (record, noticed)

  @pytest.mark.parametrize("emergency", [False, True])
  async def test_a_success_history_missed_is_recorded_once_with_its_notice_and_its_own_task(
          self, manager, worker_host, container, monkeypatch, notices, emergency):
    Application.update(emergency_mode=emergency).execute()
    await self.crash(manager, worker_host, container, monkeypatch, "succeeded", crash_after_write)
    operation = worker_record(container).operation
    assert [transition for _, transition, _ in events(container)] == ["admitted"] and notices() == []
    await restart(worker_host, container)
    await restart(worker_host, container)
    assert [transition for _, transition, _ in events(container)] == ["admitted", "succeeded"]
    event = ContainerEvent.get(ContainerEvent.transition == "succeeded")
    assert (event.operation_id, event.task_id, event.reason) == (operation.id, operation.id, operation.details)
    mode = " in Emergency mode" if emergency else ""
    assert notices() == [("success", f"Demo / Web on w1 deployed {operation.details['version']}{mode}.", PAGE)]

  @pytest.mark.parametrize("stop_fails", [False, True])
  async def test_a_failure_history_missed_is_recorded_once_without_another_notice(
          self, manager, worker_host, container, monkeypatch, notices, stop_fails):
    if stop_fails:
      worker_host.flag("down-is-ignored")
    await self.crash(manager, worker_host, container, monkeypatch, "failed", crash_after_write)
    (worker_host.state / "down-is-ignored").unlink(missing_ok=True)
    operation = worker_record(container).operation
    assert operation.phase == ("recovering" if stop_fails else "settled")
    assert [transition for _, transition, _ in events(container)] == ["admitted"]
    await restart(worker_host, container)
    assert [transition for _, transition, _ in events(container)] == [
        "admitted", "failed", *(["interrupted", "recovered"] if stop_fails else [])]
    event = ContainerEvent.get(ContainerEvent.transition == "failed")
    assert (event.operation_id, event.task_id, event.reason["error"]) == (operation.id, operation.id, operation.reason)
    assert [level for level, _, _ in notices()] == ["error", *(["warning"] if stop_fails else [])]

  async def test_an_outcome_history_missed_is_left_out_once_a_later_operation_replaced_it(
          self, manager, worker_host, container, monkeypatch, notices):
    await self.crash(manager, worker_host, container, monkeypatch, "succeeded", crash_after_write)
    worker_host.run(container, "running d9")
    await manager.reset_container(container.id, "unexpected_deployment")
    recorded, noticed = events(container), notices()
    await restart(worker_host, container)
    assert (intent(container), events(container), notices()) == (None, recorded, noticed)

  async def test_a_failure_whose_stop_failed_too_is_recovered_and_not_done_again(
          self, manager, worker_host, container, monkeypatch):
    worker_host.flag("down-is-ignored")
    await self.crash(manager, worker_host, container, monkeypatch, "failed")
    assert worker_record(container).operation.phase == "recovering"
    (worker_host.state / "down-is-ignored").unlink()
    await restart(worker_host, container)
    record = worker_record(container)
    assert (record.operation.phase, record.settled.runtime_goal, record.settled.result) == ("settled", "stopped", "failed")
    assert (intent(container), deploys(container)) == (None, 1)

  @pytest.mark.parametrize("outcome", ["succeeded", "failed"])
  async def test_its_outcome_is_settled_before_a_reset_replaces_it_in_the_record(
          self, manager, worker_host, container, monkeypatch, outcome):
    await self.crash(manager, worker_host, container, monkeypatch, outcome)
    worker_host.run(container, "running d9")
    await restart(worker_host, container)
    assert worker_record(container).operation.contract == "reset"
    assert (intent(container), deploys(container), worker_host.runtime(container)) == (None, 1, None)

  @pytest.mark.parametrize("at, done", [("failed", True), ("up", False)])
  async def test_its_recovery_keeps_whether_it_failed_or_was_cut_off(
          self, manager, worker_host, container, monkeypatch, at, done):
    worker_host.flag("down-is-ignored")
    if at == "up":
      (worker_host.state / "down-is-ignored").unlink()
    await self.crash(manager, worker_host, container, monkeypatch, at)
    (worker_host.state / "down-is-ignored").unlink(missing_ok=True)
    asked = intent_params(container)["task"]
    await manager.recover_container(container.id, asked)
    record = worker_record(container)
    assert (record.operation.phase, record.settled.operation_id) == ("settled", asked)
    assert deploy_completed(TargetRead("present", record), authority(container), asked) == done

  async def test_a_later_backup_leaves_a_success_known(self, manager, worker_host, container, monkeypatch):
    await self.crash(manager, worker_host, container, monkeypatch, "succeeded")
    record = worker_record(container)
    place(container, replace(record, operation=Operation(
        "b1", "backup_preserve", "settled", finished_at=VERIFIED, outcome="succeeded", verified_on_worker_at=VERIFIED)))
    await restart(worker_host, container)
    assert (intent(container), deploys(container)) == (None, 1)

  async def test_one_that_succeeded_is_started_not_deployed_after_its_worker_rebooted_too(
          self, manager, worker_host, container, monkeypatch):
    await self.crash(manager, worker_host, container, monkeypatch, "succeeded")
    deployment = worker_record(container).applied.deployment_id
    worker_host.run(container, f"exited {deployment}")
    worker_host.boot_id = NEW_BOOT_ID
    await restart(worker_host, container)
    assert (intent(container), deploys(container), worker_host.runtime(container)) == (None, 1, f"running {deployment}")
    assert worker_record(container).operation.contract == "reboot_start"

  async def test_a_container_that_crashed_since_its_deploy_succeeded_is_not_started(
          self, manager, worker_host, container, monkeypatch):
    await self.crash(manager, worker_host, container, monkeypatch, "succeeded")
    stopped = f"exited {worker_record(container).applied.deployment_id}"
    worker_host.run(container, stopped)
    await restart(worker_host, container)
    assert (intent(container), deploys(container), worker_host.runtime(container)) == (None, 1, stopped)

  @pytest.mark.parametrize("at, begun", [("pull", 1), ("up", 2)])
  async def test_one_cut_off_before_its_outcome_is_done_with_the_same_inputs_by_a_new_task(
          self, manager, worker_host, container, monkeypatch, at, begun):
    await self.crash(manager, worker_host, container, monkeypatch, at)
    cut_off = intent_params(container)["task"]
    await restart(worker_host, container)
    record = worker_record(container)
    assert (record.settled.result, intent(container), deploys(container)) == ("succeeded", None, begun)
    assert record.applied.deployment_id == record.operation.id != cut_off
    assert Task.get_by_id(cut_off).status == "interrupted" and Task.get_by_id(record.operation.id).status == "completed"
    assert worker_host.runtime(container) == f"running {record.applied.deployment_id}"

  async def test_one_resumed_that_reached_its_outcome_before_a_second_crash_is_not_done_again(
          self, manager, worker_host, container, monkeypatch):
    await self.crash(manager, worker_host, container, monkeypatch, "pull")
    params = intent_params(container)
    resumed = manager.request_deploy(container.id, resume=True)
    assert intent_params(container) == {**params, "task": resumed}
    with crash_after_outcome(monkeypatch):
      await manager.run()
    assert intent_params(container) == {**params, "task": resumed}
    record = worker_record(container)
    await restart(worker_host, container)
    assert (intent(container), worker_record(container), deploys(container)) == (None, record, 1)

  @pytest.mark.parametrize("at", ["pull", "up"])
  async def test_one_cut_off_whose_inputs_changed_is_cleared_with_a_notice(
          self, manager, worker_host, container, monkeypatch, notices, at):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    await self.crash(manager, worker_host, container, monkeypatch, at)
    Application.update(env="NEW=1").execute()
    await restart(worker_host, container)
    assert (intent(container), worker_host.runtime(container)) == (None, "running d0" if at == "pull" else None)
    assert notices()[-1] == ("error", "Demo / Web on w1: the deploy interrupted when Sage restarted was not resumed: "
                             "the application configuration changed. A new Deploy is required.", PAGE)
    assert worker_record(container).applied.deployment_id == "d0"

  async def test_an_edit_after_resume_is_queued_applies_to_the_next_deploy(
          self, manager, worker_host, container, monkeypatch):
    await self.crash(manager, worker_host, container, monkeypatch, "pull")
    original = capture_deploy_config(container.application_id)
    manager.request_deploy(container.id, resume=True)
    Application.update(env="NEW=1").execute()
    await manager.run()
    assert worker_record(container).applied.config_hash == deployment_hash(original)
    assert manager.container_states([container])[container.id].view.config == "dirty"

  async def test_a_new_compose_template_does_not_keep_one_from_being_resumed(
          self, manager, worker_host, container, monkeypatch):
    await self.crash(manager, worker_host, container, monkeypatch, "up")
    before = deployment_hash(capture_deploy_config(container.application_id))
    monkeypatch.setattr("services.containers.rendering.COMPOSE_DIGEST", "another")
    await restart(worker_host, container)
    record = worker_record(container)
    assert record.settled.result == "succeeded"
    assert record.applied.config_hash == deployment_hash(capture_deploy_config(container.application_id)) != before

  async def test_an_unreadable_record_which_may_have_held_its_outcome_stops_it_for_good(
          self, manager, worker_host, container, monkeypatch, notices):
    await self.crash(manager, worker_host, container, monkeypatch, "succeeded")
    place(container, "not a record\n")
    await restart(worker_host, container)
    assert (intent(container), deploys(container), worker_host.runtime(container)) == (None, 1, None)
    assert notices() == [("warning", UNREADABLE, PAGE)]

  async def test_an_unreadable_record_leaves_a_deploy_still_queued_to_run(self, manager, worker_host, container):
    place(container, "not a record\n")
    task = manager.request_deploy(container.id)
    await manager.recover_container(container.id, "unreadable")
    assert (intent(container), intent_params(container)["task"]) == ("deploy", task)
    await manager.run()
    assert (intent(container), worker_record(container).applied.deployment_id) == (None, task)

  async def test_a_record_from_before_a_platform_restore_does_not_tell_its_outcome(
          self, manager, worker_host, container, monkeypatch):
    await self.crash(manager, worker_host, container, monkeypatch, "succeeded")
    Instance.update(state_generation="9999999999999999").execute()
    assert not deploy_completed(TargetRead("present", worker_record(container)), authority(container), intent_params(container)["task"])

  async def test_each_deploy_of_a_deploy_all_is_told_apart(self, manager, worker_host, container, other, application, monkeypatch):
    worker_host.cancels_at, worker_host.cancels_shutdown = f"{runtime_name(other.id)} down", True
    manager.request_deploy_all(application.id)
    with crash_after_outcome(monkeypatch):
      await manager.run()
    worker_host.cancels_at = None
    first, second = intent_params(container), intent_params(other)
    assert first["task"] != second["task"] and first["inputs"] == second["inputs"]
    await restart(worker_host, container, other)
    assert [(intent(row), deploys(row), worker_record(row).settled.result) for row in (container, other)] == [
        (None, 1, "succeeded"), (None, 2, "succeeded")]


class TestRecovery:
  async def test_it_stops_what_the_operation_left_running_and_the_container_then_settles_it_and_lets_a_deploy_run(
          self, manager, worker_host, container, notices, caplog):
    caplog.set_level("INFO")
    place(container, replace(unsettled(container), applied=Applied("d0", "a" * 64, VERIFIED, "nginx")))
    worker_host.run(container, "running d9")
    worker_host.leave_unit(container.id)
    worker_host.leave_unit(ORPHAN)
    await manager.recover_container(container.id, "d9")
    assert notices() == [("warning", "Demo / Web on w1 was stopped: its deploy was interrupted.", PAGE)]
    assert "Found an unsettled deploy (d9); recovering." in caplog.messages
    assert worker_host.units() == [placement_unit(ORPHAN)] and worker_host.runtime(container) is None
    record = worker_record(container)
    assert (record.settled.operation_id, record.settled.runtime_goal, record.settled.result, record.settled.reason) == (
        "d9", "stopped", "failed", "its deploy was interrupted")
    assert (record.operation.phase, record.operation.outcome, record.operation.verified_on_worker_at) == (
        "settled", "interrupted", VERIFIED)
    assert record.applied == Applied("d0", "a" * 64, VERIFIED, "nginx")
    assert [(transition, reason) for _, transition, reason in events(container)] == [
        ("interrupted", DETAILS), ("recovered", DETAILS)]
    await deploy(manager, container)
    assert worker_record(container).settled.result == "succeeded"

  @pytest.mark.parametrize("record", ["not a record", "of format version 1"])
  async def test_an_unreadable_record_stops_the_container_and_lets_a_deploy_run(
          self, manager, worker_host, container, notices, caplog, record):
    caplog.set_level("INFO")
    place(container, "not a record\n" if record == "not a record" else
          json.dumps({**json.loads(encode_record(deployed(container))), "format_version": 1}))
    worker_host.run(container, "running d0")
    await manager.recover_container(container.id, "unreadable")
    assert "Found its record unreadable; recovering." in caplog.messages
    record = worker_record(container)
    assert (record.authority, record.operation.contract, record.operation.phase, record.settled.result, record.settled.reason) == (
        authority(container), "reset", "settled", "failed", "its worker record could not be read. A new Deploy is required")
    assert worker_host.runtime(container) is None and notices() == [("warning", UNREADABLE, PAGE)]
    await deploy(manager, container)
    assert worker_record(container).settled.result == "succeeded"

  async def test_a_record_from_before_a_restore_settles_under_the_current_authority_without_its_proof(
          self, manager, worker_host, container):
    place(container, replace(unsettled(container), authority=authority(container, generation="9999999999999999"),
                             applied=Applied("d0", "a" * 64, VERIFIED, "nginx")))
    await manager.recover_container(container.id, "d9")
    record = worker_record(container)
    assert (record.authority, record.applied, record.settled.result) == (authority(container), None, "failed")

  async def test_a_recovery_the_record_no_longer_needs_does_nothing(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    await manager.recover_container(container.id, "d9")
    assert (worker_record(container), worker_host.runtime(container), events(container)) == (deployed(container), "running d0", [])

  async def test_a_recovery_of_one_incident_leaves_a_newer_one_to_its_own_wait(self, manager, worker_host, container):
    newer = TargetRecord(authority(container), operation=Operation("d10", "deploy", "executing"))
    place(container, newer)
    worker_host.run(container, "running d10")
    await manager.recover_container(container.id, "d9")
    assert (worker_record(container), worker_host.runtime(container)) == (newer, "running d10")

  async def test_a_recovery_that_cannot_stop_it_is_a_failure_and_leaves_the_record(self, manager, worker_host, container):
    place(container, unsettled(container))
    worker_host.run(container, "running d9")
    worker_host.flag("down-is-ignored")
    with pytest.raises(TaskFailed):
      await manager.recover_container(container.id, "d9")
    assert worker_record(container) == unsettled(container)
    assert [(action, transition) for action, transition, _ in events(container)] == [
        ("deploy", "interrupted"), ("deploy", "recovery_failed")]

  async def test_a_recovery_that_cannot_stop_what_the_operation_left_running_runs_nothing_beside_it(
          self, manager, worker_host, container):
    place(container, unsettled(container))
    worker_host.run(container, "running d9")
    worker_host.leave_unit(container.id)
    worker_host.flag("units-stay")
    with pytest.raises(TaskFailed):
      await manager.recover_container(container.id, "d9")
    assert (worker_record(container), worker_host.runtime(container)) == (unsettled(container), "running d9")
    assert [transition for _, transition, _ in events(container)] == ["interrupted", "recovery_failed"]


class TestStopTakeOver:
  async def test_a_stop_over_an_interrupted_deploy_stops_its_leftovers_and_the_container_and_settles_it_stopped(
          self, manager, worker_host, container, notices, caplog):
    caplog.set_level("INFO")
    place(container, replace(unsettled(container), applied=Applied("d0", "a" * 64, VERIFIED, "nginx")))
    worker_host.run(container, "running d9")
    worker_host.leave_unit(container.id)
    worker_host.leave_unit(ORPHAN)
    await manager.stop_container(container.id)
    assert worker_host.units() == [placement_unit(ORPHAN)] and worker_host.runtime(container) is None
    record = worker_record(container)
    assert (record.settled.operation_id, record.settled.result, record.settled.reason) == (record.operation.id, "succeeded", None)
    assert (record.operation.contract, record.operation.phase, record.applied) == (
        "stop", "settled", Applied("d0", "a" * 64, VERIFIED, "nginx"))
    assert [(action, transition) for action, transition, _ in events(container)] == [
        ("deploy", "interrupted"), ("stop", "admitted"), ("stop", "succeeded")]
    assert notices() == [("success", "Demo / Web on w1 stopped.", PAGE)]
    steps = ["Takes over the interrupted deploy (d9).", f"Begins operation {record.operation.id}.", "Stopped; verified on the worker."]
    assert [message for message in caplog.messages if message in steps] == steps

  async def test_a_stop_over_an_interrupted_restore_stops_it_and_keeps_the_incident(
          self, manager, worker_host, container, notices):
    place(container, TargetRecord(authority(container), settled=Settled("s0", "stopped", "succeeded", VERIFIED),
                                  operation=Operation("r9", "restore_stopped", "executing")))
    place_incident(container, "r9")
    await manager.stop_container(container.id)
    record = worker_record(container)
    assert (record.settled.result, record.settled.reason, record.operation.outcome, worker_incident(container)) == (
        "succeeded", None, "succeeded", "r9")
    assert [(action, transition) for action, transition, _ in events(container)] == [
        ("restore_stopped", "interrupted"), ("stop", "admitted"), ("stop", "succeeded")]
    assert notices() == [("warning", "Demo / Web on w1 stopped. Its last volume restore may be incomplete and is still to be "
                          "acknowledged.", PAGE)]

  async def test_a_stop_over_an_interrupted_automatic_backup_leaves_it_stopped(
          self, manager, worker_host, container):
    place(container, replace(deployed(container), operation=Operation("b9", "backup_preserve", "executing")))
    worker_host.run(container, "exited d0")
    await manager.stop_container(container.id)
    record = worker_record(container)
    assert (record.settled.runtime_goal, record.settled.result, worker_host.runtime(container)) == ("stopped", "succeeded", None)

  @pytest.mark.parametrize("operation", ["stop", "delete"])
  async def test_it_cancels_the_containers_backups_still_running_and_no_others(
          self, manager, worker_host, container, application, operation):
    from services.db.models import Backup, Worker
    other = Container.create(application=application, worker=Worker.create(hostname="w2", subdomain="blue"))
    volume = Volume.create(application=application, name="data", path="/data")
    manual = add_backups("s1", VERIFIED, False, ["k1"], [volume], container)
    automatic = add_backups("s1", VERIFIED, True, ["k2"], [volume], container)
    done = add_backups("s1", VERIFIED, False, ["k3"], [volume], container)
    settle_backups(done, "succeeded")
    kept = add_backups("s1", VERIFIED, False, ["k4"], [volume], other)
    await getattr(manager, f"{operation}_container")(container.id)
    assert {row.id: row.status for row in Backup.select()} == {
        **dict.fromkeys(manual + automatic, "cancelled"), **dict.fromkeys(done, "succeeded"), **dict.fromkeys(kept, "running")}

  @pytest.mark.parametrize("operation, force", [("stop", False), ("delete", False), ("delete", True)])
  async def test_one_refused_at_its_start_or_forced_without_a_record_still_cancels_its_running_backups(
          self, manager, worker_host, container, application, operation, force):
    from services.db.models import Backup
    place(container, deployed(container))
    running = add_backups("s1", VERIFIED, True, ["k1"], [Volume.create(application=application, name="data", path="/data")],
                          container)
    worker_host.reachable = False
    if force:
      await manager.delete_container(container.id, force=True)
    else:
      with pytest.raises(TaskFailed):
        await getattr(manager, f"{operation}_container")(container.id)
      assert events(container)[-1] == (operation, "rejected", {"refusal": "unreachable"})
    assert [row.status for row in Backup.select().where(Backup.id.in_(running))] == ["cancelled"]


class TestRequestsWhileRecovering:
  @pytest.fixture
  async def recovering(self, manager, worker_host, container):
    place(container, unsettled(container))
    await Containers().read(container)
    return container

  @pytest.fixture
  def other(self, application):
    from services.db.models import Worker
    return Container.create(application=application, worker=Worker.create(hostname="w2", subdomain="blue"))

  async def test_deploy_is_refused_before_queueing_and_stop_and_delete_are_admitted(self, manager, recovering):
    with pytest.raises(Conflict, match="^Deploy refused: its last action was cut off and it is being stopped.$"):
      manager.request_deploy(recovering.id)
    assert (manager.task_queue.snapshot()["queued"], intent(recovering)) == ([], None)
    assert manager.request_stop(recovering.id)
    assert manager.request_delete(recovering.id)

  async def test_an_unreadable_record_refuses_them_with_its_reason(self, manager, worker_host, container):
    place(container, "not a record\n")
    await Containers().read(container)
    with pytest.raises(Conflict, match="^Deploy refused: its state on its worker can't be read.$"):
      manager.request_deploy(container.id)

  async def test_once_the_recovery_settles_a_deploy_is_admitted(self, manager, worker_host, recovering):
    await manager.recover_container(recovering.id, "d9")
    assert manager.request_deploy(recovering.id)

  async def test_deploy_all_is_refused_whole_and_stop_all_is_admitted(self, manager, recovering, other):
    with pytest.raises(Conflict, match="^A container of this application can't take this request: its last action was cut off"):
      manager.request_deploy_all(recovering.application_id)
    assert manager.task_queue.snapshot()["queued"] == []
    assert len(manager.request_stop_all(recovering.application_id)) == 2


class TestReset:
  async def test_a_runtime_running_after_a_stop_is_stopped_and_the_cause_recorded(self, manager, worker_host, container, notices):
    stopped = replace(deployed(container), settled=Settled("s1", "stopped", "succeeded", VERIFIED))
    place(container, stopped)
    worker_host.run(container, "running d0")
    await manager.reset_container(container.id, "unexpected_running")
    assert notices() == [("warning", "Demo / Web on w1 was stopped: it ran after it was stopped.", PAGE)]
    record = worker_record(container)
    assert worker_host.runtime(container) is None
    assert (record.applied, record.settled.result, record.settled.reason) == (stopped.applied, "failed", "it ran after it was stopped")
    assert (record.operation.contract, record.operation.phase, record.operation.outcome) == ("reset", "settled", "succeeded")
    assert events(container) == [("reset", "admitted", {"cause": "unexpected_running"}),
                                 ("reset", "succeeded", {"cause": "unexpected_running"})]
    assert [line["message"] for line in Logs().query_application_lines("demo-web")["lines"]] == [
        "Stopped: it ran after it was stopped (task t1)"]

  async def test_a_record_from_before_a_restore_is_reset_without_its_proof(self, manager, worker_host, container):
    place(container, replace(deployed(container), authority=authority(container, generation="9999999999999999")))
    worker_host.run(container, "running d0", labelled=authority(container, generation="9999999999999999"))
    await manager.reset_container(container.id, "restored")
    record = worker_record(container)
    assert (record.authority, record.applied, record.settled.reason) == (
        authority(container), None, "Sage's settings were restored from a backup")
    assert worker_host.runtime(container) is None

  async def test_a_runtime_without_a_record_is_stopped(self, manager, worker_host, container):
    worker_host.run(container, "running d5")
    await manager.reset_container(container.id, "no_record")
    assert worker_host.runtime(container) is None and worker_record(container).settled.reason == "it was running without Sage having started it"

  async def test_a_runtime_checked_again_that_agrees_with_its_record_is_left_running(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    await manager.reset_container(container.id, "unexpected_deployment")
    assert (worker_host.runtime(container), worker_record(container), events(container)) == ("running d0", deployed(container), [])

  async def test_another_sages_runtime_is_left_alone(self, manager, worker_host, container):
    worker_host.run(container, "running d5", labelled=Authority("ffffffffffffffff", "1111111111111111", container.id))
    await manager.reset_container(container.id, "no_record")
    assert worker_host.runtime(container) == "running d5" and worker_record(container) is None

  async def test_a_reset_that_cannot_stop_it_is_left_recovering(self, manager, worker_host, container):
    place(container, replace(deployed(container), settled=Settled("s1", "stopped", "succeeded", VERIFIED)))
    worker_host.run(container, "running d0")
    worker_host.flag("down-is-ignored")
    with pytest.raises(TaskFailed):
      await manager.reset_container(container.id, "unexpected_running")
    record = worker_record(container)
    assert (record.operation.contract, record.operation.phase) == ("reset", "recovering")


NEW_BOOT_ID = "00000000-0000-0000-0000-000000000002"


DOCKER_1, DOCKER_2 = f"{WORKER_BOOT_ID}:101", f"{WORKER_BOOT_ID}:202"


class TestDockerRestart:
  """A worker whose Docker restarts, by itself or with it, and applications that end by themselves."""

  def report(self, worker_host, container, exited_for=None, exit_code=0, reported=None, oom_killed=False):
    """The worker's report of the container's runtime now, exited for `exited_for` seconds."""
    at = VERIFIED + timedelta(hours=1, seconds=next(REPORTED))
    path = worker_host.state / f"runtime-{runtime_name(container.id)}"
    status, deployment, *owner = path.read_text().strip().split("|")
    name = runtime_name(container.id)
    finished = None if exited_for is None else int((at.replace(tzinfo=timezone.utc).timestamp() - exited_for) * 1e9)
    WorkerReports().accept(container.worker_id, [Snapshot(
        at=at, host=HostReading(*([None] * 13)), traefik_reachable=True,
        docker_start=reported or f"{worker_host.boot_id}:{worker_host.docker_pid}",
        containers={name: ContainerReading(
            name=name, status=status, image="nginx", labels=runtime_labels(Authority(*owner), deployment, "demo-web"),
            exit_code=exit_code, oom_killed=oom_killed, started_at=1, finished_at=finished, health=None, cpu_percent=None,
            mem_bytes=None, net_rx_bytes=None, net_tx_bytes=None)})])

  @pytest.fixture
  async def running(self, worker_host, container):
    worker_host.docker_pid = "101"
    record = deployed(container)
    place(container, replace(record, settled=replace(record.settled, docker_start=DOCKER_1)))
    worker_host.run(container, "running d0")
    await Containers().read(container)

  async def look(self, manager):
    await manager.observe_containers()
    while manager.task_queue.snapshot()["queued"]:
      await manager.run()

  async def test_what_docker_stopped_as_it_restarted_is_started_again(self, manager, worker_host, container, running, notices):
    worker_host.run(container, "exited d0")
    worker_host.docker_pid = "202"
    self.report(worker_host, container, exited_for=600)
    await self.look(manager)
    assert worker_host.runtime(container) == "running d0" and worker_record(container).settled.docker_start == DOCKER_2
    assert notices() == [] and worker_record(container).settled.result == "succeeded"

  async def test_what_docker_kept_running_is_only_recorded(self, manager, worker_host, container, running):
    worker_host.docker_pid = "202"
    self.report(worker_host, container)
    await self.look(manager)
    assert worker_host.runtime(container) == "running d0" and worker_record(container).settled.docker_start == DOCKER_2

  @pytest.mark.parametrize("later", ["docker restarts", "the worker reboots"])
  @pytest.mark.parametrize("code", [0, 1, 143])
  async def test_one_that_ended_by_itself_is_failed_and_stays_down_whatever_restarts(
          self, manager, worker_host, container, running, notices, later, code):
    worker_host.run(container, "exited d0")
    self.report(worker_host, container, exited_for=config.CRASH_SETTLE_SECONDS + 1, exit_code=code)
    await self.look(manager)
    record, view = worker_record(container), manager.container_states([container])[container.id].view
    assert (record.settled.runtime_goal, record.settled.result) == ("running", "failed") and record.applied is not None
    assert (view.headline, view.reason, view.detail) == ("error", "failed", f"it exited with code {code}")
    assert events(container) == [("health", "observed", {"health": "exited", "cause": f"it exited with code {code}"})]
    assert notices() == [("error", f"Demo / Web on w1 stopped unexpectedly: it exited with code {code}.", PAGE)]
    assert worker_host.runtime(container) == "exited d0"
    if later == "docker restarts":
      worker_host.docker_pid = "202"
    else:
      worker_host.boot_id, worker_host.docker_pid = NEW_BOOT_ID, "101"
    self.report(worker_host, container, exited_for=600)
    await self.look(manager)
    assert worker_host.runtime(container) == "exited d0" and worker_record(container) == record

  async def test_a_confirmed_exit_is_reported_while_the_worker_cannot_save_it(self, manager, worker_host, container, running, notices):
    worker_host.run(container, "exited d0")
    worker_host.records_fail = True
    for _ in range(2):
      with pytest.raises(TaskFailed):
        await manager.record_crash(container.id, "it exited with code 1")
    [(level, text, page)] = notices()
    assert (level, page) == ("error", PAGE)
    assert "stopped unexpectedly: it exited with code 1" in text and "could not confirm" in text
    assert worker_record(container).settled.result == "succeeded"

  async def test_a_crash_notice_identifies_an_out_of_memory_kill(self, manager, worker_host, container, running, notices):
    worker_host.run(container, "exited d0")
    self.report(worker_host, container, exited_for=600, exit_code=137, oom_killed=True)
    await self.look(manager)
    assert notices() == [("error", "Demo / Web on w1 stopped unexpectedly: it exited with code 137, out of memory.", PAGE)]

  async def test_one_started_again_by_hand_runs_and_is_started_after_a_restart_again(
          self, manager, worker_host, container, running, notices):
    worker_host.run(container, "exited d0")
    self.report(worker_host, container, exited_for=600)
    await self.look(manager)
    worker_host.run(container, "running d0")
    self.report(worker_host, container)
    await self.look(manager)
    state = manager.container_states([container])[container.id]
    assert (state.view.headline, state.available) == ("active", True) and worker_record(container).settled.result == "succeeded"
    assert events(container)[-1] == ("health", "observed", {"health": "running"})
    assert [level for level, _, _ in notices()] == ["error"]
    worker_host.run(container, "exited d0")
    worker_host.docker_pid = "202"
    self.report(worker_host, container, exited_for=5)
    await self.look(manager)
    assert worker_host.runtime(container) == "running d0"

  async def test_a_deploy_or_a_stop_clears_it(self, manager, worker_host, container, running):
    worker_host.run(container, "exited d0")
    self.report(worker_host, container, exited_for=600)
    await self.look(manager)
    manager.request_stop(container.id)
    await manager.run()
    assert manager.container_states([container])[container.id].view.headline == "inactive"
    manager.request_deploy(container.id)
    await manager.run()
    assert worker_record(container).settled.result == "succeeded"

  @pytest.mark.parametrize("change", ["just now", "docker went meanwhile", "runs again", "its process is not known"])
  async def test_nothing_is_recorded_of_one_that_docker_may_have_stopped_or_that_runs(
          self, manager, worker_host, container, running, change):
    before = worker_record(container)
    worker_host.run(container, "exited d0")
    if change == "its process is not known":
      before = replace(before, settled=replace(before.settled, docker_start=WORKER_BOOT_ID))
      place(container, before)
      await Containers().read(container)
      worker_host.docker_pid = None
    self.report(worker_host, container, exited_for=5 if change == "just now" else 600,
                reported=WORKER_BOOT_ID if change == "its process is not known" else None)
    if change == "docker went meanwhile":
      worker_host.docker_pid = "202"
    elif change == "runs again":
      worker_host.run(container, "running d0")
    await self.look(manager)
    assert worker_record(container) == before and events(container) == []


class TestRebootStart:
  async def test_starts_a_deployed_container_after_worker_reboot_and_preserves_applied(
          self, manager, worker_host, container, application, notices):
    Domain.create(name="web", type="public", port=80, container=container)
    before = deployed(container)
    place(container, before)
    worker_host.run(container, "exited d0")
    worker_host.leave_unit(container.id)
    worker_host.boot_id = NEW_BOOT_ID

    await manager.reboot_start(container.id)

    record = worker_record(container)
    assert worker_host.runtime(container) == "running d0"
    assert worker_host.units() == []
    assert record.applied == before.applied
    assert (record.settled.operation_id, record.settled.runtime_goal, record.settled.result, record.settled.docker_start) == (
        record.operation.id, "running", "succeeded", NEW_BOOT_ID)
    assert (record.operation.contract, record.operation.phase, record.operation.outcome, record.operation.verified_on_worker_at) == (
        "reboot_start", "settled", "succeeded", VERIFIED)
    assert events(container) == [("reboot_start", "admitted", {"docker_start": NEW_BOOT_ID}),
                                 ("reboot_start", "succeeded", {"docker_start": NEW_BOOT_ID})]
    assert [line["message"] for line in Logs().query_application_lines("demo-web")["lines"]] == [
        "Started after its worker or Docker restarted (task t1)"]
    assert manager.reconciled_workers == ["w1"]
    assert notices() == []

  async def test_one_that_cannot_be_recorded_leaves_the_container_running_and_says_so_until_it_can(
          self, manager, worker_host, container, notices):
    place(container, deployed(container))
    worker_host.run(container, "exited d0")
    worker_host.boot_id = NEW_BOOT_ID
    before = worker_record(container)
    worker_host.records_fail = True
    with pytest.raises(TaskFailed, match="^it runs, but that could not be recorded"):
      await manager.reboot_start(container.id)
    assert (worker_host.runtime(container), worker_record(container)) == ("running d0", before)
    [(level, text, _)] = notices()
    assert level == "warning" and text.startswith("Demo / Web on w1 runs again, but that could not be recorded")
    assert [transition for _, transition, _ in events(container)] == ["admitted", "failed"]
    worker_host.records_fail = False
    await restart(worker_host, container)
    assert worker_host.runtime(container) == "running d0" and worker_record(container).settled.docker_start == NEW_BOOT_ID

  async def test_one_that_runs_already_is_only_recorded(self, manager, worker_host, container, notices):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    worker_host.boot_id = NEW_BOOT_ID
    log, original = [], worker_host.exec_command

    async def exec_command(hostname, command, *args, **kwargs):
      log.append(command)
      return await original(hostname, command, *args, **kwargs)

    worker_host.exec_command = exec_command
    await manager.reboot_start(container.id)
    assert worker_record(container).settled.docker_start == NEW_BOOT_ID and notices() == []
    assert not any(command.startswith("docker compose") for command in log)

  @pytest.mark.parametrize("cut", ["before it starts", "once it runs", "worker lost"])
  async def test_one_cut_off_is_done_again_and_never_stops_the_container(
          self, manager, worker_host, container, notices, cut):
    place(container, deployed(container))
    worker_host.run(container, "exited d0")
    worker_host.boot_id = NEW_BOOT_ID
    before = worker_record(container)
    if cut == "worker lost":
      worker_host.breaks_at = " start"
    elif cut == "before it starts":
      worker_host.cancels_at, worker_host.cancels_shutdown = " start", True
    else:
      inspect = manager.inspect_runtime

      async def exits(*args):
        if worker_host.runtime(container) == "running d0":
          raise TaskCancelled(shutdown=True)
        return await inspect(*args)

      manager.inspect_runtime = exits
    with pytest.raises(TaskFailed if cut == "worker lost" else TaskCancelled):
      await manager.reboot_start(container.id)
    assert worker_record(container) == before
    worker_host.breaks_at = worker_host.cancels_at = None
    worker_host.reachable = True
    await restart(worker_host, container)
    assert worker_host.runtime(container) == "running d0" and worker_record(container).settled.docker_start == NEW_BOOT_ID
    assert [level for level, _, _ in notices()] == (["error"] if cut == "worker lost" else [])
    worker_host.run(container, "exited d0")
    await restart(worker_host, container)
    assert worker_host.runtime(container) == "exited d0"

  async def test_starts_an_emergency_mode_container_and_keeps_it_in_emergency_mode(
          self, manager, worker_host, container):
    before = replace(deployed(container), applied=replace(deployed(container).applied, emergency_mode=True))
    place(container, before)
    worker_host.run(container, "exited d0")
    worker_host.boot_id = NEW_BOOT_ID

    await manager.reboot_start(container.id)

    record = worker_record(container)
    assert record.applied.emergency_mode is True and record.settled.docker_start == NEW_BOOT_ID
    assert worker_host.runtime(container) == "running d0"
    state = manager.container_states([container])[container.id]
    assert (state.view.headline, state.available) == ("emergency", False)

  async def test_a_crash_on_the_same_boot_is_left_stopped(self, manager, worker_host, container):
    before = deployed(container)
    place(container, before)
    worker_host.run(container, "exited d0")

    await manager.reboot_start(container.id)

    assert (worker_host.runtime(container), worker_record(container), events(container)) == ("exited d0", before, [])

  @pytest.mark.parametrize("setup", ["deleted", "absent_record", "unreachable", "stopped", "failed", "restored"])
  async def test_nothing_is_done_when_a_reboot_start_is_no_longer_called_for(self, manager, worker_host, container, setup):
    worker_host.boot_id = NEW_BOOT_ID
    before = deployed(container)
    if setup == "deleted":
      container_id = container.id
      container.delete_instance()
      await manager.reboot_start(container_id)
      assert events(container) == []
      return
    if setup == "absent_record":
      worker_host.run(container, "exited d0")
    elif setup == "unreachable":
      place(container, before)
      worker_host.run(container, "exited d0")
      worker_host.reachable = False
    elif setup == "stopped":
      place(container, replace(before, settled=Settled("s1", "stopped", "succeeded", VERIFIED)))
      worker_host.run(container, "exited d0")
    elif setup == "failed":
      place(container, replace(before, settled=Settled("d1", "stopped", "failed", VERIFIED, "boom")))
      worker_host.run(container, "exited d0")
    elif setup == "restored":
      place(container, replace(before, authority=authority(container, generation="9999999999999999")))
      worker_host.run(container, "exited d0")

    await manager.reboot_start(container.id)
    assert events(container) == []
    assert worker_host.runtime(container) == "exited d0"

  @pytest.mark.parametrize("flag, detail", [
      ("start-fails", "start failed"),
      ("units-stay", "exit code 1"),
  ])
  async def test_a_failed_start_contains_the_container_and_notifies(self, manager, worker_host, container, notices, flag, detail):
    place(container, deployed(container))
    worker_host.run(container, "exited d0")
    if flag == "units-stay":
      worker_host.leave_unit(container.id)
    worker_host.flag(flag)
    worker_host.boot_id = NEW_BOOT_ID

    with pytest.raises(TaskFailed):
      await manager.reboot_start(container.id)

    record = worker_record(container)
    assert [(action, transition) for action, transition, _ in events(container)] == [
        ("reboot_start", "admitted"), ("reboot_start", "failed")]
    assert len(notices()) == 1 and notices()[0][0] == "error" and detail in notices()[0][1]
    if flag == "start-fails":
      assert (record.settled.runtime_goal, record.settled.result, record.settled.docker_start) == ("stopped", "failed", None)
      assert worker_host.runtime(container) is None
    else:
      assert record == deployed(container) and worker_host.runtime(container) == "exited d0"

  async def test_a_container_that_does_not_stay_running_or_runs_another_deployment_fails(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "exited other")
    worker_host.boot_id = NEW_BOOT_ID

    with pytest.raises(TaskFailed):
      await manager.reboot_start(container.id)

    record = worker_record(container)
    assert (record.settled.runtime_goal, record.settled.result) == ("stopped", "failed")
    assert "other" in record.settled.reason and worker_host.runtime(container) is None

  async def test_a_failed_reboot_start_that_could_not_be_stopped_is_recovered_stopped_and_failed(
          self, manager, worker_host, container, notices):
    before = deployed(container)
    place(container, replace(before, operation=Operation("r1", "reboot_start", "recovering", outcome="failed", reason="start failed")))
    worker_host.run(container, "exited d0")

    await manager.recover_container(container.id, "r1")

    record = worker_record(container)
    assert (record.settled.runtime_goal, record.settled.result, record.settled.reason) == (
        "stopped", "failed", "start failed")
    assert notices() == [("warning", "Demo / Web on w1 was stopped: start failed.", PAGE)]

  async def test_a_stop_cancels_a_running_reboot_start_and_leaves_it_inactive(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "exited d0")
    worker_host.boot_id = NEW_BOOT_ID
    started = asyncio.Event()
    original = worker_host.exec_command

    async def slow_start(hostname, command, timeout=300, unit=None, listing=False):
      if command.startswith("docker compose -p") and command.endswith("start"):
        started.set()
        await cancellable_sleep(60)
      return await original(hostname, command, timeout=timeout, unit=unit, listing=listing)

    worker_host.exec_command = slow_start
    manager.request_reboot_start(container)
    manager.task_queue.dispatch_tick()
    await started.wait()
    assert manager.container_states([container])[container.id].view.headline == "starting"

    manager.request_stop(container.id)
    await manager.run()
    await manager.run()

    record = worker_record(container)
    assert (record.settled.runtime_goal, record.settled.result, record.settled.reason) == ("stopped", "succeeded", None)
    assert worker_host.runtime(container) is None
    assert ("stop", "succeeded") in [(a, t) for a, t, _ in events(container)]


ORPHAN = "0f0f0f0f0f0f0f0f"


def orphan_placement(worker_host, record=None, running=True, labelled=None):
  """What a container this Sage has no row for left on the worker."""
  orphan = SimpleNamespace(id=ORPHAN)
  directory = Path(placement_dir(config.WORKER_HOME_DIR, ORPHAN))
  (directory / "volumes" / "1111111111111111").mkdir(parents=True)
  if record is not None:
    (directory / "record.json").write_text(record if isinstance(record, str) else encode_record(record))
  if running:
    worker_host.run(orphan, "running d1", labelled=labelled or authority(orphan))
  return directory


class TestOrphanCleanup:
  async def test_an_orphans_runtime_and_placement_are_removed(self, manager, worker_host, container, notices):
    directory = orphan_placement(worker_host, TargetRecord(authority(SimpleNamespace(id=ORPHAN)),
                                                           settled=Settled("d1", "running", "succeeded", VERIFIED, docker_start=WORKER_BOOT_ID)))
    await manager.cleanup_orphan("w1", ORPHAN)
    assert not directory.exists() and worker_host.runtime(SimpleNamespace(id=ORPHAN)) is None
    assert notices() == [("warning", "Removed a leftover container from worker w1.", f"{MANAGER}/workers/w1")]

  async def test_a_cleanup_that_outlives_its_workers_row_reaches_nothing(self, manager, worker_host, notices):
    from services.db.models import Worker
    directory = orphan_placement(worker_host)
    Worker.delete().where(Worker.hostname == "w1").execute()
    await manager.cleanup_orphan("w1", ORPHAN)
    assert directory.exists() and worker_host.runtime(SimpleNamespace(id=ORPHAN)) is not None
    assert manager.reconciled_workers == [] and notices() == []

  async def test_a_cleanup_wakes_the_workers_reconciler_so_its_network_goes(self, manager, worker_host, container):
    orphan_placement(worker_host, running=False)
    await manager.cleanup_orphan("w1", ORPHAN)
    assert manager.reconciled_workers == ["w1"]

  async def test_unconfirmed_orphan_removal_does_not_report_success(self, manager, worker_host, container, notices):
    directory = orphan_placement(worker_host, running=False)
    worker_host.loses = "mv -T"
    with pytest.raises(TaskFailed):
      await manager.cleanup_orphan("w1", ORPHAN)
    [(level, text, _)] = notices()
    assert directory.exists() and level == "error"
    assert text.startswith("A container on worker w1, which Sage has no entry for, could not be removed: ")

  async def test_a_bare_directory_is_removed(self, manager, worker_host, container, notices):
    directory = orphan_placement(worker_host, running=False)
    await manager.cleanup_orphan("w1", ORPHAN)
    assert not directory.exists()
    assert notices() == [("warning", "Removed a leftover container from worker w1.", f"{MANAGER}/workers/w1")]

  async def test_a_cleanup_with_nothing_left_stops_only_leftover_units_and_sends_no_notice(
          self, manager, worker_host, container, notices):
    worker_host.leave_unit(ORPHAN)
    worker_host.flag("down-fails")
    await manager.cleanup_orphan("w1", ORPHAN)
    assert worker_host.units() == [] and notices() == []

  async def test_a_bare_directory_with_a_leftover_unit_has_the_unit_stopped_before_it_goes(self, manager, worker_host, container):
    directory = orphan_placement(worker_host, running=False)
    worker_host.leave_unit(ORPHAN)
    await manager.cleanup_orphan("w1", ORPHAN)
    assert not directory.exists() and worker_host.units() == []

  async def test_a_bare_directory_whose_leftover_unit_cannot_be_stopped_is_left_as_it_is(self, manager, worker_host, container):
    directory = orphan_placement(worker_host, running=False)
    worker_host.leave_unit(ORPHAN)
    worker_host.flag("units-stay")
    with pytest.raises(TaskFailed):
      await manager.cleanup_orphan("w1", ORPHAN)
    assert directory.exists()

  async def test_a_cleanup_asked_for_on_a_report_from_before_a_delete_finds_nothing_and_says_nothing(
          self, manager, worker_host, container, notices):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    await manager.delete_container(container.id)
    await manager.cleanup_orphan("w1", container.id)
    assert notices() == [("success", "Demo / Web on w1 deleted.", PAGE)]

  async def test_a_container_configured_on_another_worker_keeps_its_runtime_and_data(self, manager, worker_host, container, notices):
    from services.db.models import Worker
    Worker.create(hostname="w9", subdomain="w9")
    directory = orphan_placement(worker_host)
    Container.create(id=ORPHAN, application=container.application, worker="w9")
    await manager.cleanup_orphan("w1", ORPHAN)
    assert (directory / "volumes" / "1111111111111111").exists()
    assert worker_host.runtime(SimpleNamespace(id=ORPHAN)) is not None and notices() == []

  async def test_a_container_that_has_its_row_is_not_an_orphan(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    await manager.cleanup_orphan("w1", container.id)
    assert (worker_record(container), worker_host.runtime(container)) == (deployed(container), "running d0")

  @pytest.mark.parametrize("whose", ["record", "runtime"])
  async def test_another_sages_placement_is_left_alone(self, manager, worker_host, container, whose):
    foreign = Authority("ffffffffffffffff", "1111111111111111", ORPHAN)
    directory = orphan_placement(worker_host, TargetRecord(foreign) if whose == "record" else None,
                                 labelled=foreign if whose == "runtime" else None)
    await manager.cleanup_orphan("w1", ORPHAN)
    assert directory.exists() and worker_host.runtime(SimpleNamespace(id=ORPHAN)) == "running d1"

  @pytest.mark.parametrize("found", ["from before", "unreadable"])
  async def test_an_orphan_that_may_be_from_before_a_platform_restore_is_stopped_once_and_keeps_its_data(
          self, manager, worker_host, container, notices, found):
    orphan = SimpleNamespace(id=ORPHAN)
    before = authority(orphan, "1111111111111111")
    directory = orphan_placement(worker_host, "not a record\n" if found == "unreadable" else TargetRecord(before), labelled=before)
    (directory / ".env").write_text("KEY=value")
    worker_host.leave_unit(ORPHAN)
    await manager.cleanup_orphan("w1", ORPHAN, "demo-web")
    assert worker_host.runtime(orphan) is None and worker_host.units() == []
    assert (directory / "volumes" / "1111111111111111").exists() and (directory / ".env").exists()
    told = [("warning", "demo-web on worker w1 was stopped, as Sage has no entry for it. Its files and volumes' data are "
             f"kept there in {directory}.", f"{MANAGER}/workers/w1")]
    assert notices() == told and manager.reconciled_workers == ["w1"]
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["list_records"]
    await manager.cleanup_orphan("w1", ORPHAN)
    assert (directory / "volumes" / "1111111111111111").exists() and notices() == told

  async def test_an_orphan_from_before_a_platform_restore_that_cannot_be_stopped_is_a_failure(
          self, manager, worker_host, container, notices):
    before = authority(SimpleNamespace(id=ORPHAN), "1111111111111111")
    directory = orphan_placement(worker_host, TargetRecord(before), labelled=before)
    worker_host.flag("down-is-ignored")
    with pytest.raises(TaskFailed):
      await manager.cleanup_orphan("w1", ORPHAN, "demo-web")
    [(level, text, _)] = notices()
    assert directory.exists() and level == "error"
    assert text.startswith("demo-web on worker w1, which Sage has no entry for, could not be stopped: ")

  async def test_old_work_on_an_orphan_is_stopped_and_the_orphan_removed_at_once(self, manager, worker_host, container):
    directory = orphan_placement(worker_host, TargetRecord(
        authority(SimpleNamespace(id=ORPHAN)), operation=Operation("d9", "deploy", "executing")))
    worker_host.leave_unit(ORPHAN)
    await manager.cleanup_orphan("w1", ORPHAN)
    assert not directory.exists() and worker_host.units() == [] and worker_host.runtime(SimpleNamespace(id=ORPHAN)) is None

  async def test_an_orphan_whose_old_work_cannot_be_stopped_is_left_as_it_is(self, manager, worker_host, container):
    directory = orphan_placement(worker_host)
    worker_host.leave_unit(ORPHAN)
    worker_host.flag("units-stay")
    with pytest.raises(TaskFailed):
      await manager.cleanup_orphan("w1", ORPHAN)
    assert directory.exists() and worker_host.runtime(SimpleNamespace(id=ORPHAN)) == "running d1"

  async def test_an_orphan_that_cannot_be_stopped_is_a_failure_and_stays(self, manager, worker_host, container):
    directory = orphan_placement(worker_host)
    worker_host.flag("down-is-ignored")
    with pytest.raises(TaskFailed):
      await manager.cleanup_orphan("w1", ORPHAN)
    assert directory.exists()


class TestKeptFolders:
  """What a platform restore took from the configuration while it is still on the worker."""

  @pytest.fixture
  async def kept(self, manager, worker_host, container, application):
    """A container without its row and, in the one that has its row, a volume without one: their folders."""
    Workers().record_setup("w1", "succeeded")
    volume = Volume.create(application=application, name="new", path="/new")
    await deploy(manager, container)
    volume.delete_instance()
    before = authority(SimpleNamespace(id=ORPHAN))
    directory = orphan_placement(worker_host, TargetRecord(before), running=False)
    (directory / "docker-compose.yml").write_text(
        placement_file(container, "docker-compose.yml").read_text().replace(container.id, ORPHAN))
    Instance.update(state_generation="1111111111111111").execute()
    await manager.list_records("w1")
    return directory, placement_file(container, f"volumes/{volume.id}")

  def folders(self, manager):
    return [(folder["container_id"], folder["path"], folder["application"], folder["deleting"]) for folder in manager.kept_folders("w1")]

  def delete_volume(self, manager, application, volume):
    """The deletion of the kept volume from all it is shown on."""
    [shown] = [shown for shown in manager.kept_volumes(application.id) if shown["id"] == volume.name]
    return manager.request_kept_volume_deletion(application.id, volume.name, [folder["container_id"] for folder in shown["folders"]])

  def volumes(self, manager, application):
    return [(volume["id"], [(folder["worker"], folder["path"]) for folder in volume["folders"]], volume["deleting"])
            for volume in manager.kept_volumes(application.id)]

  async def test_a_container_without_its_row_is_the_workers_and_a_volume_without_one_its_applications(
          self, manager, container, application, kept):
    orphan, volume = kept
    other = Application.create(project=application.project, name="api", label="API", image="nginx")
    assert self.folders(manager) == [(ORPHAN, str(orphan), "demo-web", False)]
    assert self.volumes(manager, application) == [(volume.name, [("w1", str(volume))], False)]
    assert self.volumes(manager, other) == []

  async def test_a_volume_the_next_deploy_deletes_is_not_shown(self, manager, worker_host, container, application):
    volume = Volume.create(application=application, name="old", path="/old")
    assert manager.kept_folders("w1") is None and manager.kept_volumes(application.id) == []
    await deploy(manager, container)
    volume.delete_instance()
    await manager.list_records("w1")
    assert manager.kept_folders("w1") == [] and manager.kept_volumes(application.id) == []

  async def test_deleting_a_kept_container_removes_its_folder_alone(self, manager, worker_host, application, kept, notices):
    orphan, volume = kept
    manager.request_kept_folder_deletion("w1", ORPHAN)
    assert self.folders(manager)[0][3] is True and self.volumes(manager, application)[0][2] is False
    await manager.run()
    assert (orphan.exists(), volume.exists()) == (False, True)
    assert self.folders(manager) == [] and len(self.volumes(manager, application)) == 1
    assert notices()[-1] == ("success", "The data of demo-web kept on worker w1 is deleted.", f"{MANAGER}/workers/w1")

  async def test_deleting_a_kept_volume_removes_its_folder_alone(self, manager, worker_host, application, kept, notices):
    orphan, volume = kept
    self.delete_volume(manager, application, volume)
    assert self.volumes(manager, application)[0][2] is True
    await manager.run()
    assert (orphan.exists(), volume.exists(), volume.parent.exists()) == (True, False, True)
    assert self.volumes(manager, application) == [] and len(self.folders(manager)) == 1
    assert notices()[-1] == ("success", "Demo / Web on w1: the data of a volume that isn't in use is deleted.", PAGE)

  async def test_a_volume_kept_on_several_workers_is_one_and_deleted_from_all_or_none(
          self, manager, worker_host, container, application, kept, monkeypatch):
    _, volume = kept
    from services.db.models import Worker
    second = Container.create(application=application, worker=Worker.create(hostname="w2", subdomain="w2"))
    folder = Path(volume_dir(config.WORKER_HOME_DIR, second.id, volume.name))
    folder.mkdir(parents=True)
    Workers().record_kept_folders("w2", (KeptFolder(second.id, volume.name, str(folder), "demo-web"),), None)
    assert self.volumes(manager, application) == [(volume.name, [("w1", str(volume)), ("w2", str(folder))], False)]
    with pytest.raises(Conflict, match="^Worker w2 is not online.$"):
      self.delete_volume(manager, application, volume)
    assert self.volumes(manager, application)[0][2] is False
    Workers().record_setup("w2", "succeeded")
    with pytest.raises(Conflict, match="^The workers that have this volume's data have changed.$"):
      manager.request_kept_volume_deletion(application.id, volume.name, [container.id])
    assert len(self.delete_volume(manager, application, volume)) == 2
    await manager.run()
    assert not volume.exists() and not folder.exists() and self.volumes(manager, application) == []

  async def test_a_volume_added_back_is_mounted_with_its_data_by_the_next_deploy(
          self, manager, worker_host, container, application, kept):
    _, volume = kept
    (volume / "data").write_text("x")
    [shown] = manager.kept_volumes(application.id)
    assert (shown["name"], shown["path"]) == (None, "/new")
    Backup.create(type="application", s3_path="a", storage_id="s1", source_volume_id=volume.name, source_volume_name="older")
    Backup.create(type="application", s3_path="b", storage_id="s1", source_volume_id=volume.name, source_volume_name="new")
    assert manager.kept_volumes(application.id)[0]["name"] == "new"
    added = manager.add_back_volume(application.id, volume.name, {"name": "uploads", "path": "/uploads"})
    assert (added.id, added.name, added.path) == (volume.name, "uploads", "/uploads")
    assert manager.kept_volumes(application.id) == []
    await deploy(manager, container)
    assert (volume / "data").read_text() == "x"
    assert f"{volume}:/uploads" in placement_file(container, "docker-compose.yml").read_text()

  async def test_where_a_volume_was_mounted_is_not_known_after_the_next_deploy(self, manager, container, application, kept):
    await deploy(manager, container)
    await manager.list_records("w1")
    assert [volume["path"] for volume in manager.kept_volumes(application.id)] == [None]

  async def test_a_volume_is_added_back_under_the_rules_of_a_new_one_and_only_where_it_is_kept(
          self, manager, container, application, kept):
    _, volume = kept
    other = Application.create(project=application.project, name="api", label="API", image="nginx")
    Volume.create(application=application, name="new", path="/data")
    for error, target, volume_id, fields in (
            (Conflict, application, volume.name, {"name": "new", "path": "/new"}),
            (ValueError, application, volume.name, {"name": "back", "path": "/data"}),
            (ValueError, application, volume.name, {"name": "back"}),
            (LookupError, application, "0123456789abcdef", {"name": "back", "path": "/new"}),
            (LookupError, other, volume.name, {"name": "back", "path": "/new"})):
      with pytest.raises(error):
        manager.add_back_volume(target.id, volume_id, fields)
    self.delete_volume(manager, application, volume)
    with pytest.raises(Conflict, match="^This data is being deleted.$"):
      manager.add_back_volume(application.id, volume.name, {"name": "back", "path": "/new"})
    assert Volume.select().count() == 1

  @pytest.mark.parametrize("which", ["container", "volume"])
  async def test_what_has_its_entry_again_is_not_deleted(self, manager, worker_host, application, kept, notices, which):
    orphan, volume = kept
    if which == "container":
      manager.request_kept_folder_deletion("w1", ORPHAN)
      other = Application.create(project=application.project, name="api", label="API", image="nginx")
      Container.create(id=ORPHAN, application=other, worker="w1")
    else:
      self.delete_volume(manager, application, volume)
      Volume.create(id=volume.name, application=application, name="new", path="/new")
    await manager.run()
    assert orphan.exists() and volume.exists()
    assert notices()[-1][0] == "error" and "could not be deleted: Sage has an entry for it" in notices()[-1][1]

  async def test_a_deletion_that_fails_is_told_and_the_volume_stays_shown(self, manager, worker_host, application, kept, notices):
    _, volume = kept
    worker_host.loses = "mv -T"
    self.delete_volume(manager, application, volume)
    await manager.run()
    assert notices()[-1][0] == "error" and len(self.volumes(manager, application)) == 1

  async def test_a_deletion_whose_answer_is_lost_leaves_nothing_to_add_back(self, manager, worker_host, application, kept, monkeypatch):
    _, volume = kept
    run = worker_host.exec_command

    async def lost(hostname, command, **options):
      result = await run(hostname, command, **options)
      if "mv -T" in command:
        worker_host.reachable = False
        raise CommandError("Error executing command on w1: gone")
      return result

    monkeypatch.setattr(worker_host, "exec_command", lost)
    self.delete_volume(manager, application, volume)
    await manager.run()
    assert not volume.exists()
    with pytest.raises(LookupError):
      manager.add_back_volume(application.id, volume.name, {"name": "new", "path": "/new"})

  @pytest.mark.parametrize("which", ["container", "volume"])
  async def test_a_deletion_cut_off_half_way_leaves_nothing_that_passes_for_the_data(
          self, manager, worker_host, application, kept, monkeypatch, which):
    orphan, volume = kept
    folder = orphan if which == "container" else volume
    for name in ("a", "b"):
      (folder / name).write_text("x")
    run = worker_host.exec_command

    async def half(hostname, command, **options):
      if command.startswith("rm -rf "):
        (Path(command.removeprefix("rm -rf ")) / "a").unlink()
        raise CommandError("Error executing command on w1: timed out")
      return await run(hostname, command, **options)

    monkeypatch.setattr(worker_host, "exec_command", half)
    if which == "container":
      manager.request_kept_folder_deletion("w1", ORPHAN)
    else:
      self.delete_volume(manager, application, volume)
    await manager.run()
    await manager.list_records("w1")
    assert not folder.exists() and [path.name for path in Path(config.WORKER_TMP_DIR).glob("removed-*/b")] == ["b"]
    assert (self.folders(manager) if which == "container" else self.volumes(manager, application)) == []

  async def test_a_listing_that_began_before_a_deletion_does_not_bring_it_back(
          self, manager, worker_host, application, kept, monkeypatch):
    _, volume = kept
    run = worker_host.exec_command

    async def overtaken(hostname, command, **options):
      result = await run(hostname, command, **options)
      if "--- records" in command and volume.exists():
        monkeypatch.setattr(worker_host, "exec_command", run)
        await manager.delete_kept_folder("w1", volume.parents[1].name, volume.name)
      return result

    monkeypatch.setattr(worker_host, "exec_command", overtaken)
    await manager.list_records("w1")
    assert not volume.exists() and self.volumes(manager, application) == []

  async def test_a_volume_added_back_deployed_and_deleted_is_not_shown_again(self, manager, worker_host, container, application, kept):
    _, volume = kept
    manager.add_back_volume(application.id, volume.name, {"name": "new", "path": "/new"})
    await deploy(manager, container)
    Volume.delete_by_id(volume.name)
    assert self.volumes(manager, application) == []
    with pytest.raises(LookupError):
      manager.add_back_volume(application.id, volume.name, {"name": "new", "path": "/new"})

  async def test_adding_a_volume_back_tells_the_list_of_unknown_volumes_backups(self, manager, application, kept, signals):
    signals.clear()
    manager.add_back_volume(application.id, kept[1].name, {"name": "new", "path": "/new"})
    assert (UpdateSource.UNKNOWN_BACKUPS, None) in signals

  async def test_a_volumes_deletion_has_nothing_to_do_once_its_container_is_deleted(
          self, manager, worker_host, container, application, kept, notices):
    _, volume = kept
    before = notices()
    self.delete_volume(manager, application, volume)
    container.delete_instance()
    await manager.run()
    assert notices() == before
    assert volume.exists()

  async def test_what_was_kept_is_forgotten_with_its_worker_and_by_a_platform_restore(self, manager, kept):
    folders = Workers().kept_folders("w1")
    assert folders
    for forget in (lambda: Workers().forget("w1"), Workers().clear, lambda: Workers().retain([]),
                   lambda: Workers().forget_kept_folders("w1")):
      Workers().record_kept_folders("w1", folders, None)
      forget()
      assert manager.kept_folders("w1") is None

  async def test_only_what_is_shown_on_a_worker_that_is_online_can_be_deleted(self, manager, worker_host, container, application, kept):
    _, volume = kept
    other = Application.create(project=application.project, name="api", label="API", image="nginx")
    for refused in (lambda: manager.request_kept_folder_deletion("w9", ORPHAN),
                    lambda: manager.request_kept_folder_deletion("w1", container.id),
                    lambda: manager.request_kept_volume_deletion(application.id, "0123456789abcdef", [container.id]),
                    lambda: manager.request_kept_volume_deletion(other.id, volume.name, [container.id])):
      with pytest.raises(LookupError):
        refused()
    Workers().record_setup("w1", None)
    with pytest.raises(Conflict, match="^This worker is not online.$"):
      manager.request_kept_folder_deletion("w1", ORPHAN)


class TestMark:
  def lines(self, application):
    return [(line["hostname"], line["stream"], line["message"])
            for line in Logs().query_application_lines("demo-web")["lines"]]

  async def test_it_writes_what_sage_did_with_the_task_into_the_containers_application_logs(self, container, application):
    await mark(container, "Deployed")
    assert self.lines(application) == [("w1", "sage", "Deployed (task t1)")]

  async def test_outside_a_task_it_is_the_text_alone(self, container, application):
    token = task_id.set("")
    try:
      await mark(container, "Stopped")
    finally:
      task_id.reset(token)
    assert self.lines(application) == [("w1", "sage", "Stopped")]

  async def test_a_marker_that_cannot_be_written_is_a_warning_and_not_the_actions_failure(
          self, container, monkeypatch, caplog):
    def broken(self, *args):
      raise OSError("disk full")

    monkeypatch.setattr(Logs, "write_marker", broken)
    await mark(container, "Deployed")
    assert "Could not mark 'Deployed' in the logs of demo-web." in caplog.text


class TestRequests:
  def queued(self, manager):
    return [{name: entry[name] for name in ("name", "key", "scopes", "params", "labels")}
            for entry in manager.task_queue.snapshot()["queued"]]

  def test_a_deploy_takes_the_containers_lifecycle_slot_with_what_people_call_it(self, manager, container):
    task = manager.request_deploy(container.id)
    assert manager.task_queue.snapshot()["queued"][0]["task_id"] == task
    assert self.queued(manager) == [{
        "name": "deploy", "key": ["lifecycle", container.id], "scopes": [f"worker:w1:workload:container:{container.id}"],
        "params": {"container_id": container.id}, "labels": {"Application": "Demo / Web", "Worker": "w1"}}]

  def test_the_latest_request_replaces_the_one_waiting(self, manager, container):
    manager.request_deploy(container.id)
    manager.request_stop(container.id)
    assert [entry["name"] for entry in self.queued(manager)] == ["stop"]

  async def test_a_request_while_one_runs_is_refused(self, manager, container):
    release = asyncio.Event()

    async def holds(container_id, deploy):
      await release.wait()

    manager.deploy_container = holds
    manager.request_deploy(container.id)
    manager.task_queue.dispatch_tick()
    with pytest.raises(Conflict, match="is busy with another action"):
      manager.request_deploy(container.id)
    release.set()
    await manager.run()

  @pytest.mark.parametrize("change, message", [
      ({"image": None}, "must have an image"), ({"type": "git", "image": None, "repo": None}, "must have a repo")])
  def test_a_deploy_of_inputs_that_cannot_run_is_refused(self, manager, container, application, change, message):
    Application.update(**change).where(Application.id == application.id).execute()
    with pytest.raises(ValueError, match=message):
      manager.request_deploy(container.id)
    assert self.queued(manager) == []

  def test_a_request_for_a_missing_container_is_refused(self, manager):
    with pytest.raises(LookupError):
      manager.request_stop("0123456789abcdef")


class TestRequestsForAll:
  @pytest.fixture
  def containers(self, application, worker):
    from services.db.models import Worker
    second = Worker.create(hostname="w2", subdomain="blue")
    return [Container.create(application=application, worker=host) for host in (worker, second)]

  async def test_deploy_all_gives_each_container_its_own_task_and_the_inputs_of_the_request(
          self, manager, application, containers):
    given = {}

    async def records(container_id, deploy):
      given[container_id] = deploy

    manager.deploy_container = records
    tasks = manager.request_deploy_all(application.id)
    Application.update(image="nginx:2").where(Application.id == application.id).execute()
    await manager.run()
    assert len(set(tasks)) == 2 and set(given) == {container.id for container in containers}
    assert {deploy.image for deploy in given.values()} == {"nginx"}

  def test_a_request_for_all_replaces_a_containers_request_still_waiting(self, manager, application, containers):
    manager.request_deploy(containers[1].id)
    assert len(manager.request_deploy_all(application.id)) == 2
    assert sorted((tuple(entry["key"]), entry["name"]) for entry in manager.task_queue.snapshot()["queued"]) == sorted(
        (("lifecycle", container.id), "deploy") for container in containers)
    assert len(manager.request_stop_all(application.id)) == 2
    assert sorted((tuple(entry["key"]), entry["name"]) for entry in manager.task_queue.snapshot()["queued"]) == sorted(
        (("stop", container.id), "stop") for container in containers)

  def test_deploy_all_is_refused_whole_while_a_container_is_being_stopped(self, manager, application, containers):
    manager.request_stop(containers[1].id)
    with pytest.raises(Conflict, match="^A container of this application can't take this request: it is being stopped.$"):
      manager.request_deploy_all(application.id)
    assert [entry["name"] for entry in manager.task_queue.snapshot()["queued"]] == ["stop"]

  async def test_a_request_for_all_is_refused_whole_while_a_containers_operation_runs(self, manager, application, containers):
    release = asyncio.Event()

    async def holds(container_id, deploy):
      await release.wait()

    manager.deploy_container = holds
    manager.request_deploy(containers[1].id)
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    with pytest.raises(Conflict, match="^A container of this application can't take this request: it is busy with another action"):
      manager.request_deploy_all(application.id)
    assert manager.task_queue.snapshot()["queued"] == []
    release.set()
    await manager.run()

  @pytest.mark.parametrize("bulk, blocker, refusal", [("request_deploy_all", "request_stop", "it is being stopped"),
                                                      ("request_stop_all", "request_delete", "it is being deleted")])
  @pytest.mark.parametrize("gap", ["after_the_check", "before_the_queue"])
  def test_a_request_for_all_crossed_by_one_that_outranks_it_is_refused_whole_and_queues_nothing(
          self, manager, application, containers, bulk, blocker, refusal, gap):
    waiting = manager.request_deploy(containers[0].id)
    crossed, check, add_tasks = [], manager.application_containers, manager.add_tasks

    def checked(*arguments):
      found = check(*arguments)
      crossed.append(getattr(manager, blocker)(containers[1].id))
      return found

    def queued(*requests):
      crossed.append(getattr(manager, blocker)(containers[1].id))
      return add_tasks(*requests)

    if gap == "after_the_check":
      manager.application_containers = checked
    else:
      manager.add_tasks = queued
    with pytest.raises(Conflict, match=f"^A container of this application can't take this request: {refusal}.$"):
      getattr(manager, bulk)(application.id)
    assert [entry["task_id"] for entry in manager.task_queue.snapshot()["queued"]] == [waiting, *crossed]

  async def test_a_request_for_all_is_refused_whole_when_a_containers_waiting_request_starts_before_it_is_queued(
          self, manager, application, containers):
    release = asyncio.Event()

    async def holds(container_id, deploy):
      await release.wait()

    manager.deploy_container = holds
    manager.request_deploy(containers[1].id)
    add_tasks = manager.add_tasks

    def starting(*requests):
      manager.task_queue.dispatch_tick()
      return add_tasks(*requests)

    manager.add_tasks = starting
    with pytest.raises(Conflict, match="^A container of this application can't take this request: it is busy with another action.$"):
      manager.request_deploy_all(application.id)
    assert manager.task_queue.snapshot()["queued"] == []
    release.set()
    await manager.run()

  def test_stop_all_stops_each_container(self, manager, application, containers):
    assert len(manager.request_stop_all(application.id)) == 2
    assert {tuple(entry["key"]) for entry in manager.task_queue.snapshot()["queued"]} == {
        ("stop", container.id) for container in containers}

  @pytest.mark.parametrize("request_name", ["request_deploy_all", "request_stop_all"])
  def test_an_application_without_containers_is_refused(self, manager, application, request_name):
    with pytest.raises(ValueError, match="no containers"):
      getattr(manager, request_name)(application.id)


class TestStopPrecedence:
  async def test_a_stop_clears_the_containers_queued_requests_and_cancels_its_running_one_then_runs(
          self, manager, container):
    ran = []

    async def holds(container_id, deploy):
      try:
        await cancellable_sleep(60)
      except TaskCancelled:
        ran.append("deploy cancelled")
        raise

    async def stops(container_id):
      ran.append("stop")

    manager.deploy_container, manager.stop_container = holds, stops
    manager.request_deploy(container.id)
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    manager.request_deploy(container.id, resume=True)
    stop = manager.request_stop(container.id)
    assert [entry["task_id"] for entry in manager.task_queue.snapshot()["queued"]] == [stop]
    await manager.run()
    await manager.run()
    assert ran == ["deploy cancelled", "stop"]

  @pytest.mark.parametrize("slot", ["recover", "reset", "read_record"])
  async def test_a_stop_cancels_sages_own_correction_running_on_it(self, manager, container, slot):
    ran = []

    async def corrects(container_id):
      try:
        await cancellable_sleep(60)
      except TaskCancelled:
        ran.append(f"{slot} cancelled")
        raise

    async def stops(container_id):
      ran.append("stop")

    manager.stop_container = stops
    manager.add_task(task=corrects, key=(slot, container.id), scopes={placement_scope(container.worker_id, container.id)},
                     executor="main", params={"container_id": container.id})
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    manager.request_stop(container.id)
    await manager.run()
    await manager.run()
    assert ran == [f"{slot} cancelled", "stop"]

  @pytest.mark.parametrize("name, force", [("stop", False), ("delete", False), ("delete", True)])
  async def test_it_removes_the_containers_waiting_tasks_it_outranks_and_leaves_one_shared_with_other_containers(
          self, manager, container, name, force):
    release = asyncio.Event()

    async def holds(**_):
      await release.wait()

    async def ends(container_id, force=False):
      pass

    manager.stop_container = manager.delete_container = ends
    scope = placement_scope(container.worker_id, container.id)
    requested = capture_deploy_config(container.application_id)
    manager.add_task(task=holds, key=("recover", container.id), scopes={scope}, executor="main")
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    shared = manager.add_task(
        task=holds, key=("prune_worker", container.worker_id), scopes={workload_scope(container.worker_id)},
        executor="main")
    outranked = [("deploy", ("lifecycle", container.id)), ("backup", ("maintenance", container.id, "backup", "v1")),
                 ("restore", ("maintenance", container.id, "restore", "v1")),
                 ("backup_automatic", ("backup_automatic", container.id, "v1", "slot")), ("reset", ("reset", container.id)),
                 ("reboot_start", ("reboot_start", container.id)),
                 ("read_record", ("read_record", container.id)), *([("stop", ("stop", container.id))] if name == "delete" else []),
                 *([("delete", ("delete", container.id))] if force else [])]
    for task_name, key in outranked:
      manager.add_task(task=holds, key=key, name=task_name, scopes={scope}, executor="main",
                       params={"container_id": container.id}, inputs={"deploy": requested} if task_name == "deploy" else {})
    added = manager.request_stop(container.id) if name == "stop" else manager.request_delete(container.id, force=force)
    assert [entry["task_id"] for entry in manager.task_queue.snapshot()["queued"]] == [shared.task_id, added]
    release.set()
    await manager.run()
    await manager.run()
    assert manager.task_queue.snapshot() == {"running": [], "queued": []}

  @pytest.mark.parametrize("name", ["deploy", "backup", "restore"])
  def test_every_other_request_is_refused_while_it_is_being_stopped_and_a_stop_joins_it(self, manager, container, name):
    async def body(container_id):
      pass

    stop = manager.request_stop(container.id)
    with pytest.raises(Conflict, match=f"^{NAMES[name]} refused: it is being stopped.$"):
      manager.lifecycle_request(container, name, body, {})
    assert manager.request_stop(container.id) == stop
    assert [entry["task_id"] for entry in manager.task_queue.snapshot()["queued"]] == [stop]

  async def test_lifecycle_request_closure_retains_no_orm_model(self, manager, container):
    seen = []

    async def body(container_id):
      seen.append(container_id)

    request = manager.lifecycle_request(container, "stop", body, {})
    captured = [cell.cell_contents for cell in (request["task"].__closure__ or ())]
    assert not any(isinstance(value, BaseModel) for value in captured)
    await request["task"](**request["params"], **request["inputs"])
    assert seen == [container.id]
