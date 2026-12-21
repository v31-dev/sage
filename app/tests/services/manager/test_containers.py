import asyncio
import contextlib
import json
import os
import stat
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime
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
from services.containers.placement import placement_dir, placement_scope, placement_unit, record_path, runtime_name, volume_dir
from services.containers.record import (Applied, Authority, Baseline, Operation, Recovery, Settled, TargetRead, TargetRecord, decode_record,
                                        encode_record)
from services.containers.rendering import deployment_hash
from services.containers.targets import Containers
from services.db.models import Application, BaseModel, Container, ContainerEvent, Domain, File, Instance, Volume
from services.logs import Logs
from services.manager.builds import BuildsMixin
from services.manager.containers import ContainersMixin
from services.manager.lifecycle import NAMES, LifecycleMixin, mark
from services.manager.queue import SCOPES, TASK_NAMES, QueueMixin
from services.tailscale import EX_TEMPFAIL, CommandError, Tailscale
from services.worker_reports import HostReading, Snapshot, WorkerReports
from services.workers.rendering import stack_scope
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
# runtime's Docker container is `id-<project>` until it is recreated (`replaced`). A command exec'd in a running one
# runs here with the environment it is given; the host process ids of a container's processes are in `processes-<name>`.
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
  "compose -p ps")
    grep -qs '^running|' "$state/runtime-$3" && { [ -e "$state/replaced" ] && echo "other-$3" || echo "id-$3"; }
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
for last; do :; done
case "$1" in
  stop)
    shift
    [ -e "$state/units-stay" ] || for name do rm -f "$state"/unit-${name%.service}; done ;;
  list-units)
    [ -e "$state/list-fails" ] && exit 1
    for unit in "$state"/unit-${last%.service}; do
      [ -e "$unit" ] && echo "${unit##*/unit-}.service loaded active running"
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
    self.reachable = True
    self.breaks_at = None
    self.records_fail = False
    self.loses = None
    self.cancels_at = None
    self.boot_id = WORKER_BOOT_ID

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
    (self.state / f"unit-{prefix or placement_unit(container_id)}-{len(self.units()):016x}").touch()

  def units(self) -> list[str]:
    return sorted(path.name.removeprefix("unit-") for path in self.state.glob("unit-*"))

  def ssh(self, hostname):
    return "reachable" if self.reachable else "unreachable"

  def answer(self, what):
    if self.breaks_at is not None and self.breaks_at in what:
      self.reachable = False
    if not self.reachable:
      raise CommandError("Error connecting to w1: no route", transient=True)

  async def exec_command(self, hostname, command, timeout=300, unit=None, listing=False):
    """Runs the command; a tracked one holding `loses` instead loses its connection, its unit not stopped."""
    self.answer(command)
    if self.cancels_at is not None and self.cancels_at in command:
      raise asyncio.CancelledError()
    if unit is not None and self.loses is not None and self.loses in command:
      raise CommandError(f"Error executing command on {hostname}: gone It may still be running.", running=True)
    if "/proc/sys/kernel/random/boot_id" in command:
      boot = self.state / "boot_id"
      boot.write_text(f"{self.boot_id}\n" if self.boot_id else "")
      command = command.replace("/proc/sys/kernel/random/boot_id", str(boot))
    result = subprocess.run(["sh", "-c", command], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=self.env)
    if result.returncode:
      raise CommandError(f"Error executing command on {hostname}: exit code {result.returncode}\n{result.stdout}",
                         transient=result.returncode == EX_TEMPFAIL)
    return result.returncode, result.stdout.splitlines()

  async def sync_file(self, hostname, src, dst, keys=None, formatter=None, timeout=120, mode=0o644):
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
    self.applied, self.reconciled, self.traefik_networks = [], 0, []
    self.task_queue = TaskQueue(SCOPES, names=TASK_NAMES, executors={"main": self.pool}, record=lambda task, status: None, notify=self._queue_changed)
    self.container_state = self.containers_state_fact()

  def request_domain_applies(self, domain_ids):
    if ids := sorted(domain_ids):
      self.applied.append(ids)

  def request_domain_reconciliation(self):
    self.reconciled += 1

  def request_traefik_networks(self, hostname):
    self.traefik_networks.append(hostname)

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


def place(container, record: TargetRecord | str):
  path = Path(record_path(config.WORKER_HOME_DIR, container.id))
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_text(record if isinstance(record, str) else encode_record(record))


def placement_file(container, name) -> Path:
  return Path(placement_dir(config.WORKER_HOME_DIR, container.id)) / name


def events(container):
  return [(event.action, event.transition, event.reason) for event in ContainerEvent.select().order_by(ContainerEvent.id)
          if event.subject_id == container.id]


def deployed(container, at=VERIFIED, boot_id=WORKER_BOOT_ID):
  """A record of a deploy that succeeded."""
  return TargetRecord(authority(container), Applied("d0", "a" * 64, at), Settled("d0", "running", "succeeded", at, boot_id=boot_id),
                      Operation("d0", "deploy", "settled", at, at, "a" * 64, outcome="succeeded", verified_on_worker_at=at))


async def deploy(manager, container):
  await manager.deploy_container(container.id, capture_deploy_config(container.application_id))


pytestmark = pytest.mark.usefixtures("thread_connections", "in_task")

MANAGER = "https://manager.core.example.test"
PAGE = f"{MANAGER}/projects/demo/web"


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
    assert (record.settled.operation_id, record.settled.runtime_goal, record.settled.result, record.settled.boot_id) == (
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
    assert (env.read_text(), stat.S_IMODE(env.stat().st_mode)) == ("GREETING=hi", 0o600)
    assert f'sage.deployment: "{worker_record(container).operation.id}"' in placement_file(container, "docker-compose.yml").read_text()

  async def test_a_deploy_keeps_the_folder_of_a_volume_configured_since_its_request_and_prunes_a_deleted_ones(
          self, manager, worker_host, container, application):
    requested = capture_deploy_config(application.id)
    added = Volume.create(application=application, name="data", path="/data")
    restored = Path(volume_dir(config.WORKER_HOME_DIR, container.id, added.id)) / "restored"
    deleted = Path(volume_dir(config.WORKER_HOME_DIR, container.id, "0123456789abcdef"))
    for path in (restored, deleted / "old"):
      path.parent.mkdir(parents=True, exist_ok=True)
      path.write_text("data\n")
    await manager.deploy_container(container.id, requested)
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
    await deploy(manager, container)
    assert [(transition, reason.get("emergency_mode")) for _, transition, reason in events(container)] == [
        ("admitted", True), ("succeeded", True), ("admitted", None), ("succeeded", None)]
    assert [content for _, content, _ in notices()] == [
        "Demo / Web on w1 deployed latest (abababababab) in Emergency mode.", "Demo / Web on w1 deployed latest (abababababab)."]
    assert [line["message"] for line in Logs().query_application_lines("demo-web")["lines"]] == [
        "Deployed in Emergency mode (task t1)", "Deployed (task t1)"]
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
        await asyncio.Event().wait()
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

  @pytest.mark.parametrize("step", ["ls -1", "/volumes/0123456789abcdef"])
  async def test_unconfirmed_volume_directory_changes_leave_deploy_recovering(self, manager, worker_host, container, step):
    placement_file(container, "volumes/0123456789abcdef").mkdir(parents=True)
    worker_host.loses = step
    with pytest.raises(TaskFailed, match="may still be running"):
      await deploy(manager, container)
    assert worker_record(container).operation.phase == "recovering"
    assert worker_host.runtime(container) is None

  async def test_a_redeploy_replaces_the_running_deployment(self, manager, worker_host, container):
    await deploy(manager, container)
    first = worker_record(container).operation.id
    await deploy(manager, container)
    second = worker_record(container).operation.id
    assert first != second and worker_host.runtime(container) == f"running {second}"

  async def test_a_deploy_keeps_its_volumes_and_prunes_the_others_of_sage(self, manager, worker_host, container, application,
                                                                          caplog):
    caplog.set_level("INFO")
    volume = Volume.create(application=application, name="data", path="/data")
    volumes = placement_file(container, "volumes")
    for name in (volume.id, "0123456789abcdef", "planted"):
      (volumes / name).mkdir(parents=True)
    await deploy(manager, container)
    assert sorted(path.name for path in volumes.iterdir()) == sorted([volume.id, "planted"])
    assert "Volume folders kept for /data; removed: 0123456789abcdef." in caplog.messages
    assert f"Running deployment {worker_record(container).operation.id}, verified." in caplog.messages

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
    assert placement_file(container, ".env").read_text() == "A=1"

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
    assert record.settled.boot_id is None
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

  async def test_a_deploy_whose_command_may_still_run_is_left_recovering_without_a_stop(self, manager, worker_host, container):
    worker_host.loses = "up -d"
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    record = worker_record(container)
    assert (record.operation.phase, record.operation.outcome, record.settled) == ("recovering", "failed", None)
    assert "may still be running" in record.operation.reason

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

  async def test_a_begin_write_that_may_have_failed_counts_as_begun(self, manager, worker_host, container):
    worker_host.run(container, "running old")
    worker_host.records_fail = True
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    assert worker_host.runtime(container) is None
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
    reading, verified_at, boot_id = await manager.inspect_runtime(container.worker_id, container.id)
    assert (reading.state, verified_at, boot_id) == ("absent", VERIFIED, WORKER_BOOT_ID)
    worker_host.boot_id = ""
    with pytest.raises(Exception, match="Unexpected answer from the worker"):
      await manager.inspect_runtime(container.worker_id, container.id)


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

  @pytest.mark.parametrize("failure", ["units-stay", "list-fails", "top-fails"])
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


class TestUnitCleanup:
  async def test_a_delayed_stop_leaves_a_newer_unit_running_and_fails_verification(
          self, manager, worker_host, container, monkeypatch):
    worker_host.leave_unit(container.id)
    execute = worker_host.exec_command
    delayed = []

    async def lose_stop(hostname, command, **options):
      if command.startswith("systemctl stop"):
        delayed.append(command)
        raise CommandError("lost")
      return await execute(hostname, command, **options)

    monkeypatch.setattr(worker_host, "exec_command", lose_stop)
    with pytest.raises(CommandError) as error:
      await manager.stop_leftovers("w1", container.id)
    assert error.value.running
    worker_host.leave_unit(container.id)
    later = worker_host.units()[-1]
    with pytest.raises(CommandError):
      await execute("w1", delayed[0])
    assert worker_host.units() == [later]

  @pytest.mark.parametrize("unexpected", ["sage-run-*.service", "sage-worker-0123456789abcdef.service", "invalid"])
  async def test_a_bad_listing_stops_nothing(self, manager, worker_host, container, monkeypatch, unexpected):
    worker_host.leave_unit(container.id)
    before = worker_host.units()
    execute = worker_host.exec_command

    async def bad_listing(hostname, command, **options):
      status, lines = await execute(hostname, command, **options)
      return status, [*lines, unexpected]

    monkeypatch.setattr(worker_host, "exec_command", bad_listing)
    with pytest.raises(CommandError, match="Unexpected unit listing"):
      await manager.stop_leftovers("w1", container.id)
    assert worker_host.units() == before

  async def test_placement_cleanup_stops_its_own_traefik_network_unit_without_touching_others(
          self, manager, worker_host, container):
    from services.workers.rendering import WORKER_UNIT, worker_network_unit
    other_id = "fedcba9876543210"
    worker_host.leave_unit(container.id, prefix=worker_network_unit(container.id))
    worker_host.leave_unit(other_id, prefix=worker_network_unit(other_id))
    worker_host.leave_unit(container.id, prefix=WORKER_UNIT)
    await manager.stop_leftovers("w1", container.id)
    assert not any(unit.startswith(worker_network_unit(container.id)) for unit in worker_host.units())
    assert any(unit.startswith(worker_network_unit(other_id)) for unit in worker_host.units())
    assert any(unit.startswith(f"{WORKER_UNIT}-") and not unit.startswith(f"{WORKER_UNIT}-network-")
               for unit in worker_host.units())
    # A stack writer stops both regular worker units and network attachment units.
    await manager.stop_leftovers("w1")
    assert worker_host.units() == []

  async def test_a_stop_refuses_to_run_compose_down_while_its_traefik_network_unit_stays_active(
          self, manager, worker_host, container):
    from services.workers.rendering import worker_network_unit
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    worker_host.leave_unit(container.id, prefix=worker_network_unit(container.id))
    worker_host.flag("units-stay")
    with pytest.raises(TaskFailed):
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
    assert record.settled.boot_id is None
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

  @pytest.mark.parametrize("found, refusal", [
      ("unsettled", "interrupted"), ("invalid", "invalid_record"), ("another Sage", "authority")])
  async def test_a_record_it_cannot_build_on_refuses_it_untouched(self, manager, worker_host, container, found, refusal):
    record = {
        "unsettled": TargetRecord(authority(container), operation=Operation("d9", "deploy", "executing", VERIFIED,
                                                                            input_hash="a" * 64)),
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
      await manager.deploy_container(container.id, requested)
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
        await manager.deploy_container(container.id, requested)
      assert (worker_record(container), worker_host.runtime(container)) == (None, None)
      assert events(container) == [("deploy", "rejected", {"refusal": "cpu_limit"})]
    else:
      await manager.deploy_container(container.id, requested)
      assert events(container)[-1][:2] == ("deploy", "succeeded")

  async def test_a_volume_deleted_between_a_deploys_request_and_its_start_refuses_it_and_clears_its_intent(
          self, manager, worker_host, container, application):
    volume = Volume.create(application=application, name="data", path="/data")
    manager.request_deploy(container.id)
    delete_volume(volume.id)
    await manager.run()
    assert (intent(container), worker_record(container)) == (None, None)
    assert events(container) == [("deploy", "rejected", {"refusal": "volume_deleted"})]

  def test_a_container_being_deployed_refuses_its_volumes_deletion(self, container, application):
    volume = Volume.create(application=application, name="data", path="/data")
    commands.record_intent(container.id, "deploy")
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
  return TargetRecord(authority(container), operation=Operation("d9", "deploy", "executing", VERIFIED, input_hash="a" * 64,
                                                                details=DETAILS))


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
    assert notices() == [("warning", "Demo / Web on w1 deleted from Sage; the worker could not be reached, so its files stay there.",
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
    worker_host.loses = "rm -rf"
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

  async def test_a_deploy_a_stop_or_a_failure_leaves_its_own_domains_whose_routes_stand_alone(
          self, manager, worker_host, container, domains):
    await deploy(manager, container)
    await manager.stop_container(container.id)
    worker_host.flag("up-fails")
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    assert manager.applied == []

  async def test_a_deploy_and_a_delete_ask_for_traefiks_networks_when_they_end_and_a_failed_deploy_does_not(
          self, manager, worker_host, container):
    worker_host.flag("up-fails")
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    assert manager.traefik_networks == []
    (worker_host.state / "up-fails").unlink()
    await deploy(manager, container)
    await manager.delete_container(container.id)
    assert manager.traefik_networks == ["w1", "w1"]

  async def test_a_delete_of_a_container_with_domains_has_every_workers_callers_follow_it(
          self, manager, worker_host, container, domains):
    await deploy(manager, container)
    manager.traefik_networks.clear()
    await manager.delete_container(container.id)
    assert manager.traefik_networks == [None]

  @pytest.fixture
  def allowing(self, container, project):
    """An internal Domain of another application, on another worker, that allows the container's application."""
    from services.db.models import Application, DomainCaller, Worker
    other = Application.create(project=project, name="pg", label="PG", image="postgres")
    target = Container.create(application=other, worker=Worker.create(hostname="w9", subdomain="grey"))
    domain = Domain.create(name="pg", type="tcp", port=5432, container=target, namespace_worker="w9")
    DomainCaller.create(domain=domain, application=container.application)
    return domain.id

  async def test_a_deploy_a_stop_a_failure_and_a_delete_have_the_domains_allowing_its_application_applied(
          self, manager, worker_host, container, allowing):
    await deploy(manager, container)
    await manager.stop_container(container.id)
    worker_host.flag("up-fails")
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    (worker_host.state / "up-fails").unlink()
    await manager.delete_container(container.id)
    assert manager.applied == [[allowing]] * 4

  async def test_a_delete_still_refreshes_callers_when_directory_removal_is_unconfirmed(
          self, manager, worker_host, container, allowing):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    worker_host.loses = "rm -rf"
    with pytest.raises(TaskFailed):
      await manager.delete_container(container.id)
    assert worker_host.runtime(container) is None and manager.applied == [[allowing]]

  async def test_a_refused_operation_has_nothing_applied(self, manager, worker_host, container, allowing):
    worker_host.reachable = False
    with pytest.raises(TaskFailed):
      await deploy(manager, container)
    assert manager.applied == []

  async def test_a_delete_with_domains_asks_the_pass_to_remove_their_routes_and_records(
          self, manager, worker_host, container, domains):
    await manager.delete_container(container.id)
    assert (manager.applied, manager.reconciled) == ([], 1)

  async def test_a_delete_without_domains_asks_for_no_pass(self, manager, worker_host, container):
    await manager.delete_container(container.id)
    assert (manager.applied, manager.reconciled) == ([], 0)

  async def test_a_delete_of_a_container_a_domain_allows_asks_the_pass_to_remove_that_domains_file_on_its_worker(
          self, manager, worker_host, container, allowing):
    await manager.delete_container(container.id)
    assert (manager.applied, manager.reconciled) == ([[allowing]], 1)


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
    release, ran = asyncio.Event(), []

    async def holds(container_id, **arguments):
      try:
        await release.wait()
      except asyncio.CancelledError:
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
    with pytest.raises(Conflict, match="^This container can't take this request: it is being deleted.$"):
      manager.request_deploy(container.id, resume=resume)
    assert [entry["task_id"] for entry in manager.task_queue.snapshot()["queued"]] == [delete]
    assert intent(container) is None

  def test_a_request_for_all_is_refused_while_a_container_is_being_deleted(self, manager, application, container, other):
    manager.request_delete(other.id)
    with pytest.raises(Conflict, match="^A container of this application can't take this request: it is being deleted.$"):
      manager.request_deploy_all(application.id)

  async def test_a_forced_delete_cancels_a_running_delete_and_runs_once_it_has_ended(self, manager, container):
    release, given = asyncio.Event(), []

    async def deletes(container_id, force):
      given.append(force)
      if not force:
        await release.wait()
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


class TestIntent:
  async def test_a_request_records_what_was_asked_as_its_task_starts(self, manager, container):
    release = asyncio.Event()

    async def holds(container_id, deploy):
      await release.wait()

    manager.deploy_container = holds
    manager.request_deploy(container.id)
    assert intent(container) is None
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    assert intent(container) == "deploy"
    release.set()
    await manager.run()

  def test_a_request_still_queued_when_the_manager_stops_leaves_none(self, manager, container):
    manager.request_stop(container.id)
    manager.task_queue.stop()
    assert intent(container) is None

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

  async def test_a_request_the_queue_does_not_take_writes_none_and_the_running_one_clears_its_own(
          self, manager, container, monkeypatch):
    release, written = asyncio.Event(), []
    record_intent = commands.record_intent

    async def holds(container_id, deploy):
      await release.wait()

    def recording(container_id, name, params=None):
      written.append(name)
      record_intent(container_id, name, params)

    monkeypatch.setattr(commands, "record_intent", recording)
    manager.deploy_container = holds
    manager.request_deploy(container.id)
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    with pytest.raises(Conflict):
      manager.request_deploy(container.id)
    assert (written, intent(container)) == (["deploy"], "deploy")
    release.set()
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
      raise asyncio.CancelledError()

    manager.stop_container = cut_off
    manager.request_stop(container.id)
    await manager.run()
    assert intent(container) == "stop"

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


class TestRecovery:
  async def test_it_stops_what_the_operation_left_running_and_the_container_then_settles_it_and_lets_a_deploy_run(
          self, manager, worker_host, container, notices, caplog):
    caplog.set_level("INFO")
    place(container, replace(unsettled(container), applied=Applied("d0", "a" * 64, VERIFIED)))
    worker_host.run(container, "running d9")
    worker_host.leave_unit(container.id)
    worker_host.leave_unit(ORPHAN)
    await manager.recover_container(container.id, "d9")
    assert notices() == [("warning", "Demo / Web on w1 was stopped: its deploy did not finish.", PAGE)]
    assert "Found an unsettled deploy (d9); recovering." in caplog.messages
    assert worker_host.units() == [f"{placement_unit(ORPHAN)}-0000000000000001"] and worker_host.runtime(container) is None
    record = worker_record(container)
    assert (record.settled.operation_id, record.settled.runtime_goal, record.settled.result, record.settled.reason) == (
        "d9", "stopped", "failed", "its deploy was interrupted")
    assert (record.operation.phase, record.operation.outcome, record.operation.recovery,
            record.operation.verified_on_worker_at) == ("settled", "interrupted", Recovery("verified"), VERIFIED)
    assert record.applied == Applied("d0", "a" * 64, VERIFIED)
    assert [(transition, reason) for _, transition, reason in events(container)] == [
        ("interrupted", DETAILS), ("recovered", DETAILS)]
    await deploy(manager, container)
    assert worker_record(container).settled.result == "succeeded"

  async def test_an_unreadable_record_is_settled_as_a_reset(self, manager, worker_host, container, caplog):
    caplog.set_level("INFO")
    place(container, "not a record\n")
    worker_host.run(container, "running d9")
    await manager.recover_container(container.id, "unreadable")
    assert "Found its record unreadable; recovering." in caplog.messages
    record = worker_record(container)
    assert (record.authority, record.operation.contract, record.operation.phase, record.settled.result,
            record.settled.reason) == (authority(container), "reset", "settled", "failed", "its record could not be read")
    assert worker_host.runtime(container) is None

  async def test_a_record_from_before_a_restore_settles_under_the_current_authority_without_its_proof(
          self, manager, worker_host, container):
    place(container, replace(unsettled(container), authority=authority(container, generation="9999999999999999"),
                             applied=Applied("d0", "a" * 64, VERIFIED)))
    await manager.recover_container(container.id, "d9")
    record = worker_record(container)
    assert (record.authority, record.applied, record.settled.result) == (authority(container), None, "failed")

  async def test_a_recovery_the_record_no_longer_needs_does_nothing(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "running d0")
    await manager.recover_container(container.id, "d9")
    assert (worker_record(container), worker_host.runtime(container), events(container)) == (deployed(container), "running d0", [])

  async def test_a_recovery_of_one_incident_leaves_a_newer_one_to_its_own_wait(self, manager, worker_host, container):
    newer = TargetRecord(authority(container), operation=Operation("d10", "deploy", "executing", VERIFIED, input_hash="b" * 64))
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
    place(container, replace(unsettled(container), applied=Applied("d0", "a" * 64, VERIFIED)))
    worker_host.run(container, "running d9")
    worker_host.leave_unit(container.id)
    worker_host.leave_unit(ORPHAN)
    await manager.stop_container(container.id)
    assert worker_host.units() == [f"{placement_unit(ORPHAN)}-0000000000000001"] and worker_host.runtime(container) is None
    record = worker_record(container)
    assert (record.settled.operation_id, record.settled.result, record.settled.reason) == (record.operation.id, "succeeded", None)
    assert (record.operation.contract, record.operation.phase, record.applied) == (
        "stop", "settled", Applied("d0", "a" * 64, VERIFIED))
    assert [(action, transition) for action, transition, _ in events(container)] == [
        ("deploy", "interrupted"), ("stop", "admitted"), ("stop", "succeeded")]
    assert notices() == [("success", "Demo / Web on w1 stopped.", PAGE)]
    steps = ["Takes over the interrupted deploy (d9).", f"Begins operation {record.operation.id}.", "Stopped; verified on the worker."]
    assert [message for message in caplog.messages if message in steps] == steps

  async def test_a_stop_over_an_interrupted_restore_settles_it_stopped_and_failed(
          self, manager, worker_host, container, notices):
    place(container, TargetRecord(authority(container), settled=Settled("s0", "stopped", "succeeded", VERIFIED),
                                  operation=Operation("r9", "restore_stopped", "executing", VERIFIED)))
    await manager.stop_container(container.id)
    record = worker_record(container)
    assert (record.settled.result, record.settled.reason, record.operation.outcome) == (
        "failed", "its restore was interrupted", "failed")
    assert [(action, transition) for action, transition, _ in events(container)] == [
        ("restore_stopped", "interrupted"), ("stop", "admitted"), ("stop", "failed")]
    assert notices() == [("error", "Demo / Web on w1 stopped: its restore was interrupted.", PAGE)]

  async def test_a_stop_over_an_interrupted_automatic_backup_leaves_it_stopped(
          self, manager, worker_host, container):
    place(container, replace(deployed(container), operation=Operation(
        "b9", "backup_preserve", "executing", VERIFIED, baseline=Baseline("d0", "running", "d0", ("id-x",)))))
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
    assert (record.settled.operation_id, record.settled.runtime_goal, record.settled.result, record.settled.boot_id) == (
        record.operation.id, "running", "succeeded", NEW_BOOT_ID)
    assert (record.operation.contract, record.operation.phase, record.operation.outcome, record.operation.verified_on_worker_at) == (
        "reboot_start", "settled", "succeeded", VERIFIED)
    assert events(container) == [("reboot_start", "admitted", {"boot_id": NEW_BOOT_ID}),
                                 ("reboot_start", "succeeded", {"boot_id": NEW_BOOT_ID})]
    assert [line["message"] for line in Logs().query_application_lines("demo-web")["lines"]] == [
        "Started after worker reboot (task t1)"]
    assert manager.applied == [] and manager.traefik_networks == ["w1"]
    assert notices() == []

  async def test_starts_an_emergency_mode_container_and_keeps_it_in_emergency_mode(
          self, manager, worker_host, container):
    before = replace(deployed(container), applied=replace(deployed(container).applied, emergency_mode=True))
    place(container, before)
    worker_host.run(container, "exited d0")
    worker_host.boot_id = NEW_BOOT_ID

    await manager.reboot_start(container.id)

    record = worker_record(container)
    assert record.applied.emergency_mode is True and record.settled.boot_id == NEW_BOOT_ID
    assert worker_host.runtime(container) == "running d0"
    state = manager.container_states([container])[container.id]
    assert (state.view.headline, state.available) == ("emergency", False)

  async def test_a_crash_on_the_same_boot_is_left_stopped(self, manager, worker_host, container):
    before = deployed(container)
    place(container, before)
    worker_host.run(container, "exited d0")

    await manager.reboot_start(container.id)

    assert (worker_host.runtime(container), worker_record(container), events(container)) == ("exited d0", before, [])

  @pytest.mark.parametrize("setup", ["deleted", "pending_stop", "pending_delete", "pending_deploy",
                                     "absent_record", "unreachable", "already_running", "stopped", "failed", "restored"])
  async def test_nothing_is_done_when_a_reboot_start_is_no_longer_called_for(self, manager, worker_host, container, setup):
    worker_host.boot_id = NEW_BOOT_ID
    before = deployed(container)
    if setup == "deleted":
      container_id = container.id
      container.delete_instance()
      await manager.reboot_start(container_id)
      assert events(container) == []
      return
    if setup.startswith("pending_"):
      place(container, before)
      worker_host.run(container, "exited d0")
      commands.record_intent(container.id, setup.removeprefix("pending_"))
    elif setup == "absent_record":
      worker_host.run(container, "exited d0")
    elif setup == "unreachable":
      place(container, before)
      worker_host.run(container, "exited d0")
      worker_host.reachable = False
    elif setup == "already_running":
      place(container, before)
      worker_host.run(container, "running d0")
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
    assert worker_host.runtime(container) == ("running d0" if setup == "already_running" else "exited d0")

  @pytest.mark.parametrize("flag, detail", [
      ("start-fails", "start failed"),
      ("units-stay", "What earlier work on it left running could not be stopped"),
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
      assert (record.settled.runtime_goal, record.settled.result, record.settled.boot_id) == ("stopped", "failed", None)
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

  async def test_an_interrupted_reboot_start_is_recovered_stopped_and_failed(self, manager, worker_host, container, notices):
    before = deployed(container)
    place(container, replace(before, operation=Operation("r1", "reboot_start", "executing", VERIFIED)))
    worker_host.run(container, "exited d0")

    await manager.recover_container(container.id, "r1")

    record = worker_record(container)
    assert (record.settled.runtime_goal, record.settled.result, record.settled.reason) == (
        "stopped", "failed", "its start after reboot was interrupted")
    assert notices() == [("warning", "Demo / Web on w1 was stopped: its start after reboot did not finish.", PAGE)]

  async def test_a_stop_cancels_a_running_reboot_start_and_leaves_it_inactive(self, manager, worker_host, container):
    place(container, deployed(container))
    worker_host.run(container, "exited d0")
    worker_host.boot_id = NEW_BOOT_ID
    started, hold = asyncio.Event(), asyncio.Event()
    original = worker_host.exec_command

    async def slow_start(hostname, command, timeout=300, unit=None, listing=False):
      if command.startswith("docker compose -p") and command.endswith("start"):
        started.set()
        await hold.wait()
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
    assert ("reboot_start", "interrupted") in [(a, t) for a, t, _ in events(container)]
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
                                                           settled=Settled("d1", "running", "succeeded", VERIFIED)))
    await manager.cleanup_orphan("w1", ORPHAN)
    assert not directory.exists() and worker_host.runtime(SimpleNamespace(id=ORPHAN)) is None
    assert notices() == [("warning", "Removed a leftover container from worker w1.", f"{MANAGER}/workers/w1")]

  async def test_a_cleanup_that_outlives_its_workers_row_reaches_nothing(self, manager, worker_host, notices):
    from services.db.models import Worker
    directory = orphan_placement(worker_host)
    Worker.delete().where(Worker.hostname == "w1").execute()
    await manager.cleanup_orphan("w1", ORPHAN)
    assert directory.exists() and worker_host.runtime(SimpleNamespace(id=ORPHAN)) is not None
    assert manager.traefik_networks == [] and notices() == []

  async def test_a_cleanup_asks_for_traefiks_networks_so_its_network_goes(self, manager, worker_host, container):
    orphan_placement(worker_host, running=False)
    await manager.cleanup_orphan("w1", ORPHAN)
    assert manager.traefik_networks == ["w1"]

  async def test_unconfirmed_orphan_removal_does_not_report_success(self, manager, worker_host, container, notices):
    directory = orphan_placement(worker_host, running=False)
    worker_host.loses = "rm -rf"
    with pytest.raises(TaskFailed):
      await manager.cleanup_orphan("w1", ORPHAN)
    assert directory.exists() and notices() == []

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

  @pytest.mark.parametrize("found", ["unsettled", "unreadable"])
  async def test_old_work_on_an_orphan_is_stopped_and_the_orphan_removed_at_once(self, manager, worker_host, container, found):
    directory = orphan_placement(worker_host, "not a record\n" if found == "unreadable" else TargetRecord(
        authority(SimpleNamespace(id=ORPHAN)), operation=Operation("d9", "deploy", "executing", VERIFIED, input_hash="a" * 64)))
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
        "name": "deploy", "key": ["lifecycle", container.id], "scopes": [f"worker:w1:container:{container.id}"],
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
    release, ran = asyncio.Event(), []

    async def holds(container_id, deploy):
      try:
        await release.wait()
      except asyncio.CancelledError:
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
    release, ran = asyncio.Event(), []

    async def corrects(container_id):
      try:
        await release.wait()
      except asyncio.CancelledError:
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
    manager.add_task(task=holds, key=("recover", container.id), scopes={scope}, executor="main")
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0)
    shared = manager.add_task(
        task=holds, key=("attach_traefik_networks", container.worker_id), scopes={
            stack_scope(container.worker_id), scope, placement_scope(container.worker_id, "other")}, executor="main")
    outranked = [("deploy", ("lifecycle", container.id)), ("backup", ("maintenance", container.id, "backup", "v1")),
                 ("restore", ("maintenance", container.id, "restore", "v1")),
                 ("backup_automatic", ("backup_automatic", container.id, "v1", "slot")), ("reset", ("reset", container.id)),
                 ("reboot_start", ("reboot_start", container.id)),
                 ("read_record", ("read_record", container.id)), *([("stop", ("stop", container.id))] if name == "delete" else []),
                 *([("delete", ("delete", container.id))] if force else [])]
    for task_name, key in outranked:
      manager.add_task(task=holds, key=key, name=task_name, scopes={scope}, executor="main")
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

  async def test_lifecycle_request_closure_retains_no_orm_model_and_tracks_intent(self, manager, container):
    seen = []

    async def body(container_id):
      seen.append((container_id, Container.get_by_id(container_id).intent))

    request = manager.lifecycle_request(container, "stop", body, {})
    captured = [cell.cell_contents for cell in (request["task"].__closure__ or ())]
    assert not any(isinstance(value, BaseModel) for value in captured)
    await request["task"](**request["params"], **request["inputs"])
    assert seen == [(container.id, "stop")]
    assert Container.get_by_id(container.id).intent is None
