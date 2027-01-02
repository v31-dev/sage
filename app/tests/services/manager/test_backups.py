import asyncio
import hashlib
import os
import signal
import stat
import subprocess
import tarfile
import time
from dataclasses import replace
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from services.applications.commands import delete_volume, patch_volume
from services.applications.deploy_input import capture_deploy_config
from services.backups.commands import add_backups, settle_backups
from services.backups.keys import APPLICATIONS_PREFIX, archive_name, metadata_key, parse_volume_archive, taken_at, volume_archive_key
from services.containers.placement import placement_unit, record_path, runtime_name, volume_dir
from services.containers.record import Applied, Operation, Settled, TargetRecord, decode_record, encode_record
from services.containers.targets import Containers
from services.db.models import Backup, Container, Instance, Task, Volume
from services.history import save_tasks
from services.manager.backup_catalog import BackupCatalogMixin
from services.manager.backups import BackupsMixin, failing
from services.manager.lifecycle import REFUSALS, Rejected
from services.manager.queue import SCOPES, TASK_NAMES
from services.s3 import S3
from services.tailscale import CommandError, Tailscale
from services.worker_reports import ContainerReading, HostReading, Snapshot, WorkerReports
from tests.services.containers.test_placement import runtime_labels
from tests.services.manager.test_containers import (NEW_BOOT_ID, PAGE, VERIFIED, Lifecycle, Worker, authority, deployed, events, place,
                                                    place_incident, run_deploy, worker_incident, worker_record)
from utils.archive import decrypt_file, volume_key
from utils.cancel import CancelToken, TaskCancelled, cancel_token, cancellable_sleep, check_cancelled
from utils.common import fill, get_env, new_id, stop_unit_command, utcnow
from utils.errors import Conflict
from utils.logging import TaskFailed, task_id
from utils.queue import QueuedTask, QueueState, TaskQueue, next_to_start

CURL = """#!/bin/sh
# A presigned link is a local path: an upload copies the file there and answers 200, or 403 with `upload-fails` naming a
# part of the path, or 503 while `upload-unavailable` names a part of the path, once for each of its lines; a download
# copies it from there, or answers 404 without one.
file=""
while [ $# -gt 0 ]; do
  case "$1" in
    --upload-file) file="$2"; shift ;;
    --config) url=$(sed -n 's/^url = "\\(.*\\)"$/\\1/p' "$2"); shift ;;
    --output) out="$2"; shift ;;
  esac
  shift
done
if [ -e "$FAKE_DOCKER/upload-fails" ] && grep -qF "$(cat "$FAKE_DOCKER/upload-fails")" <<EOF
$url
EOF
then echo "AccessDenied" > "$out"; printf 403; exit 0; fi
if [ -s "$FAKE_DOCKER/upload-unavailable" ] && grep -qF "$(head -n 1 "$FAKE_DOCKER/upload-unavailable")" <<EOF
$url
EOF
then sed -i 1d "$FAKE_DOCKER/upload-unavailable"; echo "SlowDown" > "$out"; printf 503; exit 0; fi
if [ -z "$file" ]; then
  [ -e "$url" ] && cp "$url" "$out" && printf 200 || printf 404
  exit 0
fi
mkdir -p "$(dirname "$url")" && cp "$file" "$url" && printf 200
"""


class BackupWorker(Worker):
  """The worker of the container tests, with curl replaced."""

  def __init__(self, root: Path):
    super().__init__(root)
    self.tmp = Path(config.WORKER_TMP_DIR)
    self.tmp.mkdir(parents=True)
    curl = root / "bin" / "curl"
    curl.write_text(CURL)
    curl.chmod(stat.S_IRWXU)
    self.scripts = []

  def ssh(self, hostname):
    return "reachable" if self.reachable else "unreachable"

  async def sync_file(self, hostname, src, dst, keys=None, formatter=None, timeout=120, mode=0o644):
    check_cancelled()
    if dst.startswith(config.WORKER_TMP_DIR):
      self.scripts.append((dst, mode))
    await super().sync_file(hostname, src, dst, keys, formatter, timeout, mode)

  def fail_upload(self, part):
    (self.state / "upload-fails").write_text(part)

  def unavailable(self, part, times):
    """The store answers 503 to the next `times` uploads whose path holds `part`."""
    (self.state / "upload-unavailable").write_text(f"{part}\n" * times)


class Store:
  """The configured S3 store: a folder its presigned links name, under the base path `base`."""

  def __init__(self, root: Path, identity="s1"):
    self.root, self.identity, self.meta_fails = root, identity, None
    self.target = SimpleNamespace(path="base")

  def session(self):
    return self

  def get_full_path(self, key):
    return f"base/{key.strip('/')}"

  def create_presigned_upload_url(self, key, expires_in, raw_path=False):
    return str(self.root / key)

  def create_presigned_download_url(self, key, expires_in, raw_path=False, filename=None):
    return str(self.root / key)

  async def put_object(self, s3_path, body: bytes, content_type="application/octet-stream", raw_path=False):
    if self.meta_fails:
      raise Exception(self.meta_fails)
    key = s3_path.strip("/") if raw_path else self.get_full_path(s3_path)
    (self.root / key).parent.mkdir(parents=True, exist_ok=True)
    (self.root / key).write_bytes(body)
    return key

  async def object_size(self, s3_key):
    return (self.root / s3_key).stat().st_size

  async def delete_object(self, s3_path, raw_path=False):
    key = s3_path.strip("/") if raw_path else self.get_full_path(s3_path)
    (self.root / key).unlink(missing_ok=True)

  def archive(self, row) -> dict[str, bytes]:
    """The files the archive of `row` holds, by path, decrypted with the volumes' key."""
    plain = self.root / "plain.tar.gz"
    decrypt_file(self.root / row.s3_path, plain, volume_key())
    with tarfile.open(plain) as archive:
      return {member.name: archive.extractfile(member).read() for member in archive.getmembers() if member.isfile()}


class Manager(BackupsMixin, BackupCatalogMixin, Lifecycle):
  def __init__(self):
    super().__init__()
    self.started_at = datetime(2000, 1, 1)
    self.task_queue = TaskQueue(SCOPES, names=TASK_NAMES, executors={"main": self.pool}, notify=self._queue_changed,
                                save=self._save_tasks)


@pytest.fixture
def worker_host(register, tmp_path, monkeypatch):
  monkeypatch.setattr(config, "WORKER_HOME_DIR", str(tmp_path / "home"))
  monkeypatch.setattr(config, "WORKER_TMP_DIR", str(tmp_path / "home" / "tmp"))
  return register(Tailscale, BackupWorker(tmp_path))


@pytest.fixture
def store(register, tmp_path):
  store = Store(tmp_path / "store")
  register(S3, SimpleNamespace(session=lambda: store.session()))
  return store


@pytest.fixture
def manager(store, worker_host):
  manager = Manager()
  yield manager
  manager.pool.shutdown(wait=False, cancel_futures=True)


@pytest.fixture
def in_task():
  token = task_id.set("t1")
  yield
  task_id.reset(token)


@pytest.fixture
def volumes(application):
  return [Volume.create(application=application, name=name, path=f"/{name}") for name in ("data", "logs")]


@pytest.fixture
def container(application, worker, volumes):
  container = Container.create(application=application, worker=worker)
  for volume in volumes:
    directory = Path(volume_dir(config.WORKER_HOME_DIR, container.id, volume.id))
    directory.mkdir(parents=True)
    (directory / f"{volume.name}.txt").write_text(f"{volume.name} of {container.id}")
  return container


@pytest.fixture
def dump(application, container):
  """A volume with a backup command, which writes into the container's copy of it the marker it runs with."""
  volume = Volume.create(application=application, name="dump", path="/dump")
  directory = Path(volume_dir(config.WORKER_HOME_DIR, container.id, volume.id))
  directory.mkdir(parents=True)
  volume.backup_command = f'echo "dump with $SAGE_VOLUME_COMMAND" > {directory}/db.sql'
  volume.save()
  return volume


def processes(worker_host, container, *pids):
  """Lists the host processes as the container's own."""
  (worker_host.state / f"processes-{runtime_name(container.id)}").write_text("".join(f"{pid}\n" for pid in pids))


def gone(pid) -> bool:
  """Whether the process ended, within a few seconds."""
  for _ in range(50):
    try:
      if Path(f"/proc/{pid}/stat").read_text().split(") ")[1].startswith("Z"):
        return True
    except FileNotFoundError:
      return True
    time.sleep(0.1)
  return False


def stopped(container, at=VERIFIED):
  """A record of a stop that succeeded after a deploy."""
  return TargetRecord(authority(container), Applied("d0", "a" * 64, at, "nginx"), Settled("s0", "stopped", "succeeded", at),
                      Operation("s0", "stop", "settled", finished_at=at, outcome="succeeded", verified_on_worker_at=at))


def in_emergency_mode(container):
  """A record of a deploy in Emergency mode that succeeded."""
  record = deployed(container)
  return replace(record, applied=replace(record.applied, emergency_mode=True))


def running(container, worker_host):
  place(container, deployed(container))
  worker_host.run(container, "running d0")


def rows():
  """The backups taken."""
  return sorted((parse_volume_archive(row.s3_path, "base")[:2], row.storage_id, row.source_volume_name, row.type)
                for row in Backup.select().where(Backup.status == "succeeded"))


def outcomes():
  return sorted((row.source_volume_name, row.status, row.reason) for row in Backup.select())


def ids(volumes):
  return [volume.id for volume in volumes]


async def read_with_empty_report(container):
  """Read the container's record and receive a current report listing no runtime of it."""
  await Containers().read(container)
  WorkerReports().accept(container.worker_id, [
      Snapshot(at=VERIFIED, host=HostReading(*([None] * 13)), containers={}, traefik_reachable=True)])


async def take(body, container, volumes, store_id="s1"):
  """Runs the backup task `body` on the container's volumes as their request queues it: a manual one asked now, an
  automatic one, of its one volume, for the slot of now's minute."""
  if body.__name__ == "backup_automatic":
    [volume] = volumes
    await body(container_id=container.id, volume_id=volume.id, storage_id=store_id,
               slot=utcnow().replace(second=0, microsecond=0).isoformat())
  else:
    await body(container_id=container.id, volume_ids=ids(volumes), storage_id=store_id, requested_at=utcnow().isoformat())


async def drain(manager):
  """Starts what the queue can start until nothing runs or waits."""
  for _ in range(500):
    if not (manager.task_queue.snapshot()["running"] or manager.task_queue.snapshot()["queued"]):
      return
    manager.task_queue.dispatch_tick()
    await asyncio.sleep(0.01)
  raise AssertionError(f"the queue did not drain: {manager.task_queue.snapshot()}")


def steps(worker_host, lost=None):
  """What the container's backup asks of the worker, in order: Docker Compose's commands and each archive; the first
  `lost` step loses its connection with its unit not stopped."""
  log, original = [], worker_host.exec_command

  async def exec_command(hostname, command, timeout=300, unit=None, listing=False):
    step = command.split()[4] if command.startswith("docker compose -p") else "archive" if command.endswith("/backup.sh") else None
    log.append(step)
    if step == lost and unit is not None and log.count(lost) == 1:
      raise CommandError(f"Error executing command on {hostname}: gone It may still be running.")
    return await original(hostname, command, timeout)

  worker_host.exec_command = exec_command
  return log


def edit_after(worker_host, edit, matches):
  """Makes `edit` right after the first command `matches` of those asked of the worker completes."""
  original, pending = worker_host.exec_command, [edit]

  async def exec_command(hostname, command, timeout=300, unit=None, listing=False):
    result = await original(hostname, command, timeout, unit, listing)
    if pending and matches(command):
      pending.pop()()
    return result

  worker_host.exec_command = exec_command


def edit_before(worker_host, container, edit, matches=None):
  """Makes `edit` just before the first command `matches` of those asked of the worker, by default the container's
  leftover stop, which a task asks once it has begun."""
  matches = matches or (lambda command: command == stop_unit_command(f"{placement_unit(container.id)}.service"))
  original, pending = worker_host.exec_command, [edit]

  async def exec_command(hostname, command, timeout=300, unit=None, listing=False):
    if pending and matches(command):
      pending.pop()()
    return await original(hostname, command, timeout, unit, listing)

  worker_host.exec_command = exec_command


def lose_after(worker_host, script):
  """The connection is lost once `script` has run, with nothing of how it ended."""
  original = worker_host.exec_command

  async def exec_command(hostname, command, timeout=300, unit=None, listing=False):
    result = await original(hostname, command, timeout, unit, listing)
    if command.endswith(script):
      raise CommandError(f"Error executing command on {hostname}: gone It may still be running.")
    return result

  worker_host.exec_command = exec_command
  return original


def is_step(step):
  """Whether a command asked of the worker is Docker Compose's `step` on a container, or the look at its runtime."""
  return lambda command: ("docker ps -a" in command if step == "inspect" else
                          command.startswith("docker compose -p") and command.split()[4] == step)


def commands_with_lost(worker_host, step=None, applied=False, once_started=False):
  """The commands asked of the worker, in order. The first `step` (`is_step`) loses its connection, after its effect with
  `applied`; with `once_started`, the first since the container's start."""
  original, log, lost = worker_host.exec_command, [], []

  async def exec_command(hostname, command, timeout=300, unit=None, listing=False):
    log.append(command)
    loses = step and not lost and is_step(step)(command) and (not once_started or any(map(is_step("start"), log)))
    if loses:
      lost.append(command)
    if not loses or applied:
      result = await original(hostname, command, timeout, unit, listing)
    if loses:
      raise CommandError(f"Error executing command on {hostname}: its connection closed before it ended", transient=True)
    return result

  worker_host.exec_command = exec_command
  return log


async def reconcile(manager, container):
  """One minutely pass on a worker that reports, with what it asked done."""
  WorkerReports().accept(container.worker_id, [
      Snapshot(at=VERIFIED, host=HostReading(*([None] * 13)), containers={}, traefik_reachable=True)])
  await manager.observe_containers()
  await drain(manager)


NOT_CONFIRMED = "Sage could not confirm that the container is back as it was and will try again: "
CHANGED = "its backup command was changed during the backup"


pytestmark = pytest.mark.usefixtures("thread_connections", "in_task", "clock")


class TestManualBackup:
  async def test_a_stopped_containers_volumes_are_archived_by_id_with_the_container_left_as_it_was(
          self, manager, worker_host, store, container, volumes, notices):
    place(container, stopped(container))
    before = worker_record(container)
    await take(manager.backup_volumes, container, volumes)
    assert rows() == sorted(((volume.id, container.id), "s1", volume.name, "application") for volume in volumes)
    assert notices() == [("success", "Backup of data, logs from Demo / Web on w1 created.", PAGE)]
    for row in Backup.select():
      assert store.archive(row) == {f"{row.source_volume_id}/{row.source_volume_name}.txt":
                                    f"{row.source_volume_name} of {container.id}".encode()}
    assert worker_record(container) == before
    assert [(action, transition) for action, transition, _ in events(container)] == [("backup_stopped", "admitted"),
                                                                                     ("backup_stopped", "succeeded")]
    assert [mode for _, mode in worker_host.scripts] == [0o700, 0o700] and list(worker_host.tmp.iterdir()) == []

  async def test_the_notice_names_only_the_volumes_backed_up(self, manager, worker_host, container, volumes, notices):
    place(container, stopped(container))
    await take(manager.backup_volumes, container, [volumes[1]])
    assert notices() == [("success", "Backup of logs from Demo / Web on w1 created.", PAGE)]

  @pytest.mark.parametrize("setup, refusal", [("running", "running"), ("never deployed", "not_deployed"), ("failed", "failed")])
  async def test_it_is_refused_with_the_container_untouched(self, manager, worker_host, container, volumes, setup, refusal):
    if setup == "running":
      running(container, worker_host)
    elif setup == "failed":
      place(container, replace(stopped(container), settled=Settled("d1", "stopped", "failed", VERIFIED, "pull")))
    elif setup != "never deployed":
      place(container, stopped(container))
    before = worker_record(container)
    with pytest.raises(TaskFailed):
      await take(manager.backup_volumes, container, volumes)
    assert worker_record(container) == before and rows() == []
    assert {(status, reason) for _, status, reason in outcomes()} == {("failed", REFUSALS[refusal])}
    assert events(container) == [("backup_stopped", "rejected", {"refusal": refusal})]

  async def test_one_whose_store_changed_is_refused_with_no_backup_recorded(self, manager, worker_host, container, volumes):
    place(container, stopped(container))
    with pytest.raises(TaskFailed):
      await take(manager.backup_volumes, container, volumes, "s0")
    assert outcomes() == [] and events(container) == [("backup_stopped", "rejected", {"refusal": "store_changed"})]

  @pytest.mark.parametrize("task", ["backup_volumes", "backup_automatic"])
  async def test_one_whose_volumes_are_gone_does_nothing(self, manager, worker_host, container, volumes, task):
    place(container, stopped(container))
    gone = [SimpleNamespace(id="0123456789abcdef", name="gone", application_id=container.application_id)]
    await take(getattr(manager, task), container, gone)
    assert outcomes() == [] and events(container) == []

  async def test_a_failed_upload_keeps_the_other_archive_and_leaves_the_container_as_it_was(
          self, manager, worker_host, container, volumes, notices):
    place(container, stopped(container))
    before = worker_record(container)
    worker_host.fail_upload(volumes[0].id)
    with pytest.raises(TaskFailed):
      await take(manager.backup_volumes, container, volumes)
    assert [name for _, _, name, _ in rows()] == ["logs"]
    [(_, _, reason), logs] = outcomes()
    assert logs == ("logs", "succeeded", None) and reason and not reason.startswith("volume data")
    assert worker_record(container) == before
    assert events(container)[-1] == ("backup_stopped", "failed", {"error": f"volume data: {reason}"})
    assert notices() == [("error", f"Backup of data, logs from Demo / Web on w1 failed: volume data: {reason}", PAGE)]

  async def test_a_volume_given_a_command_while_it_runs_fails_and_the_others_are_still_taken(
          self, manager, worker_host, container, volumes):
    place(container, stopped(container))
    before = worker_record(container)
    edit_before(worker_host, container, lambda: patch_volume(volumes[0].id, {"backup_command": "echo dump > /data/db.sql"}))
    with pytest.raises(TaskFailed):
      await take(manager.backup_volumes, container, volumes)
    assert outcomes() == [("data", "failed", CHANGED), ("logs", "succeeded", None)]
    assert worker_record(container) == before
    assert events(container)[-1] == ("backup_stopped", "failed", {"error": f"volume data: {CHANGED}"})


class TestStoppedContainerKeepsItsStatus:
  """Whatever ends the backup of a stopped container, manual or automatic, the container is as it was and takes the next."""

  @pytest.mark.parametrize("task", ["backup_volumes", "backup_automatic"])
  @pytest.mark.parametrize("cut", ["upload", "connection", "stop of Sage", "kill"])
  async def test_a_backup_that_fails_or_is_cut_off_leaves_it_stopped_and_the_next_is_taken(
          self, manager, worker_host, container, volumes, notices, task, cut):
    place(container, stopped(container))
    await Containers().read(container)
    before, original = worker_record(container), worker_host.exec_command

    async def exec_command(hostname, command, timeout=300, unit=None, listing=False):
      if command.endswith("/backup.sh"):
        raise {"connection": CommandError("its connection closed before it ended", transient=True),
               "stop of Sage": TaskCancelled(shutdown=True), "kill": asyncio.CancelledError()}[cut]
      return await original(hostname, command, timeout, unit, listing)

    if cut == "upload":
      worker_host.fail_upload(volumes[0].id)
    else:
      worker_host.exec_command = exec_command
    with pytest.raises(asyncio.CancelledError if cut == "kill" else TaskFailed):
      await take(getattr(manager, task), container, volumes[:1])
    assert len(notices()) == (0 if cut == "kill" else 1)
    worker_host.exec_command = original
    log = commands_with_lost(worker_host)
    await reconcile(manager, container)
    assert worker_record(container) == before and worker_host.runtime(container) is None
    assert not any(is_step(step)(command) for step in ("start", "stop", "down") for command in log)
    assert manager.container_states([container])[container.id].view.headline == "inactive"
    await take(manager.backup_volumes, container, volumes[1:])
    assert [name for _, _, name, _ in rows()] == ["logs"]


class TestLiveBackup:
  async def test_its_command_runs_in_the_running_container_with_the_marker_and_the_volume_is_archived_with_the_container_left_as_it_was(
          self, manager, worker_host, store, container, dump, notices):
    running(container, worker_host)
    before = worker_record(container)
    await take(manager.backup_volumes, container, [dump])
    [row] = Backup.select()
    assert row.status == "succeeded" and set(store.archive(row)) == {f"{dump.id}/db.sql"}
    assert store.archive(row)[f"{dump.id}/db.sql"].decode() == "dump with 1\n"
    assert worker_host.runtime(container) == "running d0" and worker_record(container) == before
    assert [(action, transition) for action, transition, _ in events(container)] == [("backup_live", "admitted"),
                                                                                     ("backup_live", "succeeded")]
    assert notices() == [("success", "Backup of dump from Demo / Web on w1 created.", PAGE)]
    assert list(worker_host.tmp.iterdir()) == []

  async def test_a_failed_command_fails_its_backup_with_its_output_and_leaves_the_container_running(
          self, manager, worker_host, store, container, dump, notices):
    running(container, worker_host)
    before = worker_record(container)
    Volume.update(backup_command="echo pg_dump: connection refused\nexit 3").where(Volume.id == dump.id).execute()
    with pytest.raises(TaskFailed):
      await take(manager.backup_volumes, container, [dump])
    [(_, status, reason)] = outcomes()
    assert status == "failed" and "pg_dump: connection refused" in reason and not list(store.root.rglob("*.enc"))
    assert worker_host.runtime(container) == "running d0" and worker_record(container) == before
    assert events(container)[-1][:2] == ("backup_live", "failed")
    [(level, text, _)] = notices()
    assert level == "error" and text.startswith("Backup of dump from Demo / Web on w1 failed: volume dump:")

  @pytest.mark.parametrize("setup, refusal", [("stopped", "not_running"), ("failed", "failed"),
                                              ("another deployment", "unexpected_runtime"), ("never deployed", "not_deployed"),
                                              ("in emergency mode", "emergency")])
  async def test_it_is_refused_with_the_container_untouched_and_the_command_not_run(
          self, manager, worker_host, container, dump, setup, refusal):
    if setup == "stopped":
      place(container, stopped(container))
    elif setup == "in emergency mode":
      place(container, in_emergency_mode(container))
      worker_host.run(container, "running d0")
    elif setup == "failed":
      place(container, replace(deployed(container), settled=replace(deployed(container).settled, result="failed")))
      worker_host.run(container, "running d0")
    elif setup == "another deployment":
      place(container, deployed(container))
      worker_host.run(container, "running d9")
    else:
      worker_host.run(container, "running d0")
    before = worker_record(container)
    with pytest.raises(TaskFailed):
      await take(manager.backup_volumes, container, [dump])
    assert worker_record(container) == before
    assert outcomes() == [("dump", "failed", REFUSALS[refusal])]
    assert events(container) == [("backup_live", "rejected", {"refusal": refusal})]
    assert not (Path(volume_dir(config.WORKER_HOME_DIR, container.id, dump.id)) / "db.sql").exists()

  async def test_a_command_earlier_work_left_running_is_killed_first_and_the_containers_other_processes_are_left(
          self, manager, worker_host, container, dump):
    running(container, worker_host)
    marked = subprocess.Popen(["sleep", "60"], env={**os.environ, "SAGE_VOLUME_COMMAND": new_id()})
    other = subprocess.Popen(["sleep", "60"])
    try:
      processes(worker_host, container, marked.pid, other.pid)
      await take(manager.backup_volumes, container, [dump])
      assert marked.wait(timeout=5) == -9 and other.poll() is None
      assert [status for _, status, _ in outcomes()] == ["succeeded"]
    finally:
      other.kill()
      other.wait()

  async def test_a_command_that_outlives_its_failure_is_killed_before_the_task_ends(
          self, manager, worker_host, container, dump):
    running(container, worker_host)
    listed = worker_host.state / f"processes-{runtime_name(container.id)}"
    Volume.update(backup_command=f"sleep 300 >/dev/null 2>&1 &\necho $! > {listed}\nexit 1").where(Volume.id == dump.id).execute()
    with pytest.raises(TaskFailed):
      await take(manager.backup_volumes, container, [dump])
    assert gone(int(listed.read_text()))

  async def test_one_whose_earlier_work_cannot_be_stopped_runs_nothing(self, manager, worker_host, container, dump):
    running(container, worker_host)
    worker_host.leave_unit(container.id)
    worker_host.flag("units-stay")
    with pytest.raises(TaskFailed):
      await take(manager.backup_volumes, container, [dump])
    [(_, status, reason)] = outcomes()
    assert status == "failed" and "could not be stopped" in reason
    assert not (Path(volume_dir(config.WORKER_HOME_DIR, container.id, dump.id)) / "db.sql").exists()
    assert worker_host.runtime(container) == "running d0"

  async def test_a_volume_that_lost_its_command_before_the_task_is_backed_up_with_the_container_stopped(
          self, manager, worker_host, container, dump):
    place(container, stopped(container))
    Volume.update(backup_command="").where(Volume.id == dump.id).execute()
    await take(manager.backup_volumes, container, [dump])
    assert [(name, status) for name, status, _ in outcomes()] == [("dump", "succeeded")]
    assert [(action, transition) for action, transition, _ in events(container)] == [("backup_stopped", "admitted"),
                                                                                     ("backup_stopped", "succeeded")]

  @pytest.mark.parametrize("edit", ["changed", "cleared"])
  async def test_a_command_edited_while_it_runs_fails_it_with_neither_command_run_and_the_container_left_running(
          self, manager, worker_host, container, dump, notices, edit):
    running(container, worker_host)
    before, directory = worker_record(container), Path(volume_dir(config.WORKER_HOME_DIR, container.id, dump.id))
    edit_before(worker_host, container, lambda: patch_volume(dump.id, {
        "backup_command": f"echo other > {directory}/other.sql" if edit == "changed" else None}))
    with pytest.raises(TaskFailed):
      await take(manager.backup_volumes, container, [dump])
    assert outcomes() == [("dump", "failed", CHANGED)] and list(directory.iterdir()) == []
    assert worker_host.runtime(container) == "running d0" and worker_record(container) == before
    assert events(container)[-1] == ("backup_live", "failed", {"error": f"volume dump: {CHANGED}"})
    assert notices()[-1][:2] == ("error", f"Backup of dump from Demo / Web on w1 failed: volume dump: {CHANGED}")

  async def test_volumes_of_both_kinds_as_it_starts_refuse_it(self, manager, worker_host, container, volumes, dump):
    running(container, worker_host)
    with pytest.raises(Rejected):
      await take(manager.backup_volumes, container, [volumes[0], dump])
    assert {status for _, status, _ in outcomes()} == {"failed"}
    assert events(container) == [("backup_live", "rejected", {"refusal": "mixed_volumes"})]
    assert not (Path(volume_dir(config.WORKER_HOME_DIR, container.id, dump.id)) / "db.sql").exists()


class TestAutomaticLiveBackup:
  async def take(self, manager, container, volume, slot=None):
    await manager.backup_automatic(container_id=container.id, volume_id=volume.id, storage_id="s1",
                                   slot=slot or utcnow().replace(second=0, microsecond=0).isoformat())

  async def test_a_running_containers_volume_is_backed_up_by_its_command_for_the_slot_with_nothing_told(
          self, manager, worker_host, store, container, dump, notices):
    running(container, worker_host)
    before = worker_record(container)
    await self.take(manager, container, dump)
    [row] = Backup.select()
    assert (row.status, row.automatic, row.slot_at) == ("succeeded", True, utcnow().replace(second=0, microsecond=0))
    assert set(store.archive(row)) == {f"{dump.id}/db.sql"}
    assert store.archive(row)[f"{dump.id}/db.sql"].decode() == "dump with 1\n"
    assert worker_host.runtime(container) == "running d0" and worker_record(container) == before
    assert [(action, transition) for action, transition, _ in events(container)] == [
        ("backup_live_automatic", "admitted"), ("backup_live_automatic", "succeeded")]
    assert notices() == []

  async def test_a_slot_already_taken_is_not_taken_again(self, manager, worker_host, container, dump):
    running(container, worker_host)
    await self.take(manager, container, dump)
    await self.take(manager, container, dump)
    assert Backup.select().count() == 1

  @pytest.mark.parametrize("setup", ["stopped", "never deployed"])
  async def test_a_container_meant_to_be_stopped_is_skipped_with_nothing_recorded_or_told(
          self, manager, worker_host, container, dump, notices, setup):
    if setup == "stopped":
      place(container, stopped(container))
    await self.take(manager, container, dump)
    assert outcomes() == [] and events(container) == [] and notices() == []
    assert not (Path(volume_dir(config.WORKER_HOME_DIR, container.id, dump.id)) / "db.sql").exists()

  async def test_a_container_in_emergency_mode_is_skipped_with_nothing_recorded_or_told(
          self, manager, worker_host, container, dump, notices):
    place(container, in_emergency_mode(container))
    worker_host.run(container, "running d0")
    await self.take(manager, container, dump)
    assert outcomes() == [] and events(container) == [] and notices() == []
    assert not (Path(volume_dir(config.WORKER_HOME_DIR, container.id, dump.id)) / "db.sql").exists()

  async def test_a_container_that_should_run_but_does_not_fails_it_with_a_notice(
          self, manager, worker_host, container, dump, notices):
    place(container, deployed(container))
    worker_host.run(container, "exited d0")
    with pytest.raises(TaskFailed):
      await self.take(manager, container, dump)
    assert outcomes() == [("dump", "failed", REFUSALS["not_running"])]
    assert events(container) == [("backup_live_automatic", "rejected", {"refusal": "not_running"})]
    assert notices() == [(
        "error",
        f"Automatic backup of dump from Demo / Web on w1 was refused, so it was left as it was: {REFUSALS['not_running']}.",
        PAGE)]

  async def test_one_that_ended_by_itself_fails_it_with_a_notice_too(self, manager, worker_host, container, dump, notices):
    running(container, worker_host)
    worker_host.run(container, "exited d0")
    await manager.record_crash(container.id, "it exited with code 1")
    assert worker_record(container).settled.reason == "it exited with code 1"
    with pytest.raises(TaskFailed):
      await self.take(manager, container, dump)
    assert notices() == [("error", "Demo / Web on w1 stopped unexpectedly: it exited with code 1.", PAGE), (
        "error",
        f"Automatic backup of dump from Demo / Web on w1 was refused, so it was left as it was: {REFUSALS['not_running']}.",
        PAGE)]

  async def test_a_failed_command_is_told_and_leaves_the_container_running(
          self, manager, worker_host, container, dump, notices):
    running(container, worker_host)
    Volume.update(backup_command="exit 3").where(Volume.id == dump.id).execute()
    with pytest.raises(TaskFailed):
      await self.take(manager, container, dump)
    [(level, text, _)] = notices()
    assert level == "error" and text.startswith("Automatic backup of dump from Demo / Web on w1 failed: volume dump:")
    assert worker_host.runtime(container) == "running d0" and events(container)[-1][:2] == ("backup_live_automatic", "failed")


class TestManualRequests:
  @pytest.fixture
  def others(self, application, volumes):
    from services.db.models import Worker as Host
    return Container.create(application=application, worker=Host.create(hostname="w2", subdomain="blue"))

  async def held(self, container, record):
    from services.containers.targets import Containers
    place(container, record)
    await Containers().read(container)

  async def test_a_backup_queues_one_task_per_container_in_its_maintenance_slot_holding_the_store(
          self, manager, worker_host, container, others, volumes):
    for each in (container, others):
      await self.held(each, stopped(each))
    manager.request_backup(container.application_id, ids(volumes))
    assert sorted((tuple(task["key"]), task["name"], task["scopes"], task["params"]["storage_id"])
                  for task in manager.task_queue.snapshot()["queued"]) == sorted(
        (("maintenance", each.id, "backup", *sorted(ids(volumes))), "backup",
         sorted({f"worker:{each.worker_id}:workload:container:{each.id}", f"backup:write:{each.id}"}), "s1")
        for each in (container, others))

  async def test_the_request_records_no_backup_and_its_task_records_them_for_the_requests_time(
          self, manager, worker_host, container, others, volumes, clock):
    for each in (container, others):
      await self.held(each, stopped(each))
    for volume in volumes:
      directory = Path(volume_dir(config.WORKER_HOME_DIR, others.id, volume.id))
      directory.mkdir(parents=True)
      (directory / f"{volume.name}.txt").write_text(volume.name)
    manager.request_backup(container.application_id, ids(volumes))
    assert Backup.select().count() == 0
    assert [task["params"] for task in manager.task_queue.snapshot()["queued"]] == [
        {"container_id": each.id, "volume_ids": ids(volumes), "storage_id": "s1", "requested_at": clock.current.isoformat()}
        for each in (container, others)]
    await drain(manager)
    assert sorted((parse_volume_archive(backup.s3_path, "base")[:2], backup.status, backup.slot_at, backup.automatic)
                  for backup in Backup.select()) == sorted(
        ((volume.id, each.id), "succeeded", clock.current, False) for volume in volumes for each in (container, others))

  async def test_one_the_queue_does_not_take_leaves_no_backup(self, manager, worker_host, container, volumes):
    await self.held(container, stopped(container))
    manager.task_queue.stop()
    assert manager.request_backup(container.application_id, ids(volumes)) == []
    assert Backup.select().count() == 0

  async def test_a_request_for_the_same_volumes_replaces_the_waiting_one_and_one_for_others_queues_after_it(
          self, manager, worker_host, container, volumes):
    await self.held(container, stopped(container))
    for asked in ([volumes[0]], [volumes[0]], [volumes[1]]):
      manager.request_backup(container.application_id, ids(asked))
    assert [task["params"]["volume_ids"] for task in manager.task_queue.snapshot()["queued"]] == [[volumes[0].id], [volumes[1].id]]
    manager.request_stop(container.id)
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["stop"] and Backup.select().count() == 0

  async def test_a_backup_asked_as_another_is_admitted_leaves_one_completed_backup_and_nothing_cancelled(
          self, manager, worker_host, store, container, volumes):
    await self.held(container, stopped(container))
    add_tasks, crossed = manager.task_queue.add_tasks, []

    def crossing(*requests):
      manager.task_queue.add_tasks = add_tasks
      added = add_tasks(*requests)
      crossed.append(manager.request_backup(container.application_id, ids(volumes)))
      return added

    manager.task_queue.add_tasks = crossing
    manager.request_backup(container.application_id, ids(volumes))
    [task] = manager.task_queue.snapshot()["queued"]
    assert [task["task_id"]] == crossed[0]
    await drain(manager)
    assert [status for _, status, _ in outcomes()] == ["succeeded"] * 2 and all(store.archive(row) for row in Backup.select())

  async def test_a_deploy_asked_while_a_backup_waits_queues_behind_it(
          self, manager, worker_host, container, volumes):
    await self.held(container, stopped(container))
    manager.request_backup(container.application_id, ids(volumes))
    manager.request_deploy(container.id)
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["backup", "deploy"]

  async def test_a_backup_asked_while_a_deploy_waits_queues_behind_it(self, manager, worker_host, container, volumes):
    await self.held(container, stopped(container))
    manager.request_deploy(container.id)
    manager.request_backup(container.application_id, ids(volumes))
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["deploy", "backup"]

  async def test_it_is_refused_while_a_container_runs(self, manager, worker_host, container, others, volumes):
    await self.held(container, stopped(container))
    await self.held(others, deployed(others))
    with pytest.raises(Conflict, match="^A container of this application can't be backed up: it is not stopped.$"):
      manager.request_backup(container.application_id, ids(volumes))
    assert manager.task_queue.snapshot()["queued"] == []

  async def test_backup_and_restore_are_refused_while_a_container_is_being_recovered(
          self, manager, worker_host, store, container, others, volumes):
    await self.held(container, stopped(container))
    await self.held(others, replace(stopped(others), operation=Operation("d9", "deploy", "recovering", outcome="interrupted")))
    with pytest.raises(Conflict, match="^A container of this application can't take this request: its last action was cut off"):
      manager.request_backup(container.application_id, ids(volumes))
    [backup_id] = add_backups(store.identity, utcnow(), False, [store.get_full_path(volume_archive_key(
        volumes[0].id, container.id, archive_name(utcnow())))], [volumes[0]], container)
    Backup.update(status="succeeded").where(Backup.id == backup_id).execute()
    with pytest.raises(Conflict, match="^This container can't receive a restore: it is not stopped.$"):
      manager.request_restore(others.id, backup_id, volumes[0].id)
    assert manager.task_queue.snapshot()["queued"] == []
    assert manager.request_restore(container.id, backup_id, volumes[0].id)

  async def test_a_restore_is_refused_while_its_backup_is_being_deleted(self, manager, worker_host, store, container, volumes):
    await self.held(container, stopped(container))
    [backup_id] = add_backups(store.identity, utcnow(), False, [store.get_full_path(volume_archive_key(
        volumes[0].id, container.id, archive_name(utcnow())))], [volumes[0]], container)
    Backup.update(status="succeeded").where(Backup.id == backup_id).execute()
    manager.request_backup_deletion(backup_id)
    with pytest.raises(Conflict, match="^A backup that is being deleted can't be restored.$"):
      manager.request_restore(container.id, backup_id, volumes[0].id)
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["delete_archive"]

  @pytest.mark.parametrize("setup", ["failed", "unreachable"])
  async def test_backup_and_restore_are_refused_while_a_stopped_container_is_in_error(
          self, manager, worker_host, store, container, volumes, setup):
    from services.containers.targets import Containers
    if setup == "failed":
      await self.held(container, replace(stopped(container), settled=Settled("s0", "stopped", "failed", VERIFIED, "boom")))
    else:
      await self.held(container, stopped(container))
      worker_host.reachable = False
      await Containers().read(container)
    assert manager.container_states([container])[container.id].view.headline == "error"
    with pytest.raises(Conflict, match="^A container of this application can't be backed up: it is not stopped.$"):
      manager.request_backup(container.application_id, ids(volumes))
    [backup_id] = add_backups(store.identity, utcnow(), False, [store.get_full_path(volume_archive_key(
        volumes[0].id, container.id, archive_name(utcnow())))], [volumes[0]], container)
    Backup.update(status="succeeded").where(Backup.id == backup_id).execute()
    with pytest.raises(Conflict, match="^This container can't receive a restore: it is not stopped.$"):
      manager.request_restore(container.id, backup_id, volumes[0].id)
    assert manager.task_queue.snapshot()["queued"] == []

  async def test_a_backup_of_volumes_with_a_command_queues_one_per_running_container_that_a_stop_clears(
          self, manager, worker_host, container, others, dump):
    for each in (container, others):
      await self.held(each, deployed(each))
    manager.request_backup(container.application_id, [dump.id])
    assert sorted((tuple(task["key"]), task["name"]) for task in manager.task_queue.snapshot()["queued"]) == sorted(
        (("maintenance", each.id, "backup", dump.id), "backup") for each in (container, others))
    manager.request_stop(container.id)
    assert sorted(task["name"] for task in manager.task_queue.snapshot()["queued"]) == ["backup", "stop"]

  async def test_a_backup_of_volumes_with_a_command_takes_a_running_container_reported_unhealthy(
          self, manager, worker_host, container, dump):
    await self.held(container, deployed(container))
    name = runtime_name(container.id)
    WorkerReports().accept(container.worker_id, [Snapshot(
        at=VERIFIED + timedelta(seconds=1), host=HostReading(*([None] * 13)), traefik_reachable=True, containers={
            name: ContainerReading(name=name, status="running", image="nginx", labels=runtime_labels(authority(container), "d0", "demo-web"),
                                   exit_code=None, oom_killed=False, started_at=1, finished_at=None, health="unhealthy",
                                   cpu_percent=None, mem_bytes=None, net_rx_bytes=None, net_tx_bytes=None)})])
    view = manager.container_states([container])[container.id].view
    assert (view.headline, view.reason) == ("error", "unhealthy")
    manager.request_backup(container.application_id, [dump.id])
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["backup"]

  async def test_backup_and_restore_are_refused_while_a_container_is_in_emergency_mode(
          self, manager, worker_host, store, container, volumes, dump):
    await self.held(container, in_emergency_mode(container))
    assert manager.container_states([container])[container.id].view.headline == "emergency"
    with pytest.raises(Conflict, match="^A container of this application can't be backed up: it is not stopped.$"):
      manager.request_backup(container.application_id, [volumes[0].id])
    with pytest.raises(Conflict, match="^A container of this application can't be backed up: it is in Emergency mode.$"):
      manager.request_backup(container.application_id, [dump.id])
    [backup_id] = add_backups(store.identity, utcnow(), False, [store.get_full_path(volume_archive_key(
        volumes[0].id, container.id, archive_name(utcnow())))], [volumes[0]], container)
    Backup.update(status="succeeded").where(Backup.id == backup_id).execute()
    with pytest.raises(Conflict, match="^This container can't receive a restore: it is not stopped.$"):
      manager.request_restore(container.id, backup_id, volumes[0].id)
    with pytest.raises(Conflict, match="^This container can't receive a restore: it is in Emergency mode.$"):
      manager.request_restore(container.id, backup_id, dump.id)
    dump.restore_command = "true"
    dump.save()
    with pytest.raises(Conflict, match="^This container can't receive a restore: it is in Emergency mode.$"):
      manager.request_restore(container.id, backup_id, dump.id)
    assert manager.task_queue.snapshot()["queued"] == []

  async def test_a_backup_of_volumes_with_a_command_is_refused_while_a_container_is_stopped(
          self, manager, worker_host, container, others, dump):
    await self.held(container, deployed(container))
    await self.held(others, stopped(others))
    with pytest.raises(Conflict, match="^A container of this application can't be backed up: it is not running.$"):
      manager.request_backup(container.application_id, [dump.id])
    assert manager.task_queue.snapshot()["queued"] == []

  async def test_volumes_with_and_without_a_command_are_not_backed_up_together(
          self, manager, worker_host, container, volumes, dump):
    await self.held(container, stopped(container))
    with pytest.raises(ValueError, match="can't be backed up together"):
      manager.request_backup(container.application_id, [volumes[0].id, dump.id])
    assert manager.task_queue.snapshot()["queued"] == []

  def test_it_is_refused_for_volumes_of_another_application(self, manager, container, volumes):
    with pytest.raises(ValueError):
      manager.request_backup(container.application_id, ["0123456789abcdef"])

  def test_it_is_refused_without_a_store(self, manager, container, volumes, register):
    def unset():
      raise Conflict("S3 is not configured.")
    register(S3, SimpleNamespace(session=unset))
    with pytest.raises(Conflict, match="S3 is not configured"):
      manager.request_backup(container.application_id, ids(volumes))


class TestAutomaticBackup:
  async def test_a_container_in_emergency_mode_is_skipped_with_nothing_recorded_stopped_or_told(
          self, manager, worker_host, container, volumes, notices):
    place(container, in_emergency_mode(container))
    worker_host.run(container, "running d0")
    before = worker_record(container)
    await take(manager.backup_automatic, container, volumes[:1])
    assert outcomes() == [] and events(container) == [] and notices() == []
    assert worker_host.runtime(container) == "running d0" and worker_record(container) == before

  async def test_a_running_container_is_stopped_as_it_is_archived_and_started_again_the_same(
          self, manager, worker_host, store, container, volumes):
    running(container, worker_host)
    log = []
    original = worker_host.exec_command

    async def exec_command(hostname, command, timeout=300, unit=None, listing=False):
      log.append(command.split()[4] if command.startswith("docker compose -p") else "archive" if command.endswith("/backup.sh") else None)
      return await original(hostname, command, timeout)

    worker_host.exec_command = exec_command
    await take(manager.backup_automatic, container, volumes[:1])
    assert [step for step in log if step] == ["stop", "archive", "start"]
    record = worker_record(container)
    assert (record.operation.contract, record.operation.phase, record.operation.outcome) == ("backup_preserve", "settled", "succeeded")
    assert (record.applied, record.settled) == (deployed(container).applied, deployed(container).settled)
    assert worker_host.runtime(container) == "running d0" and len(rows()) == 1
    assert [transition for _, transition, _ in events(container)] == ["admitted", "succeeded"]

  async def test_a_volume_given_a_command_while_it_runs_fails_it_and_the_runtime_comes_back(
          self, manager, worker_host, container, volumes, notices):
    running(container, worker_host)
    edit_before(worker_host, container, lambda: patch_volume(volumes[0].id, {"backup_command": "echo dump > /data/db.sql"}),
                lambda command: command.startswith("docker compose -p") and command.split()[4] == "stop")
    with pytest.raises(TaskFailed):
      await take(manager.backup_automatic, container, volumes[:1])
    assert outcomes() == [("data", "failed", CHANGED)] and worker_host.runtime(container) == "running d0"
    assert worker_record(container).settled == deployed(container).settled
    assert events(container)[-1] == ("backup_preserve", "failed", {"error": CHANGED})

  async def test_a_stopped_container_is_archived_and_left_as_it_was(self, manager, worker_host, container, volumes, notices):
    place(container, stopped(container))
    before = worker_record(container)
    await take(manager.backup_automatic, container, volumes[:1])
    assert worker_host.runtime(container) is None and worker_record(container) == before
    assert [name for _, _, name, _ in rows()] == ["data"] and notices() == []
    assert [event[:2] for event in events(container)] == [("backup_preserve", "admitted"), ("backup_preserve", "succeeded")]

  async def test_resuming_on_another_boot_updates_the_settled_boot_id(self, manager, worker_host, container, volumes):
    running(container, worker_host)
    worker_host.boot_id = "00000000-0000-0000-0000-000000000002"
    await take(manager.backup_automatic, container, volumes[:1])
    assert worker_record(container).settled == replace(deployed(container).settled, docker_start=worker_host.boot_id)

  async def test_a_failed_archive_is_the_tasks_failure_and_the_runtime_comes_back(
          self, manager, worker_host, container, volumes, notices):
    running(container, worker_host)
    worker_host.fail_upload(volumes[1].id)
    with pytest.raises(TaskFailed):
      await take(manager.backup_automatic, container, volumes[1:])
    [(name, status, reason)] = outcomes()
    assert (name, status) == ("logs", "failed") and reason and rows() == []
    assert notices() == [("error", f"Automatic backup of logs from Demo / Web on w1 failed: {reason}", PAGE)]
    record = worker_record(container)
    assert (record.operation.phase, record.operation.outcome, record.operation.reason) == ("settled", "failed", reason)
    assert record.settled == deployed(container).settled and worker_host.runtime(container) == "running d0"
    assert events(container)[-1][:2] == ("backup_preserve", "failed")

  @pytest.mark.parametrize("step, applied", [("stop", False), ("stop", True), ("start", False), ("start", True), ("inspect", False)])
  @pytest.mark.parametrize("store_fails", [False, True])
  async def test_a_lost_connection_leaves_it_to_one_recovery_that_brings_the_same_container_back(
          self, manager, worker_host, container, volumes, notices, step, applied, store_fails):
    running(container, worker_host)
    if store_fails:
      worker_host.fail_upload(volumes[0].id)
    log = commands_with_lost(worker_host, step, applied, once_started=step == "inspect")
    with pytest.raises(TaskFailed):
      await take(manager.backup_automatic, container, volumes[:1])
    assert worker_record(container).operation.phase == "executing"
    assert any(map(is_step("start"), log)) == (step != "stop")
    [(_, status, reason)] = outcomes()
    assert status == ("failed" if step == "stop" or store_fails else "succeeded")
    assert (reason or "").startswith("its container could not be paused: ") == (step == "stop")
    archived = "was backed up" if status == "succeeded" else f"was not backed up: {reason}"
    [(level, text, _)] = notices()
    assert level == "error" and f"Volume data {archived}. {NOT_CONFIRMED}" in text
    await reconcile(manager, container)
    record = worker_record(container)
    assert (record.operation.phase, record.settled) == ("settled", deployed(container).settled)
    assert worker_host.runtime(container) == "running d0" and not any(map(is_step("down"), log))
    assert len(notices()) == 1 and outcomes() == [("data", status, reason)]
    assert [transition for _, transition, _ in events(container)] == ["admitted", "failed", "interrupted", "recovered"]

  async def test_an_end_that_cannot_be_written_never_stops_the_container(self, manager, worker_host, container, volumes, notices):
    running(container, worker_host)
    log = commands_with_lost(worker_host)
    edit_before(worker_host, container, lambda: setattr(worker_host, "records_fail", True), is_step("start"))
    with pytest.raises(TaskFailed):
      await take(manager.backup_automatic, container, volumes[:1])
    assert f"Volume data was backed up. {NOT_CONFIRMED}" in notices()[0][1]
    for _ in range(3):
      await reconcile(manager, container)
      assert worker_record(container).operation.phase == "executing" and worker_host.runtime(container) == "running d0"
    worker_host.records_fail = False
    await reconcile(manager, container)
    assert worker_record(container).operation.phase == "settled" and worker_host.runtime(container) == "running d0"
    assert worker_record(container).settled == deployed(container).settled
    assert not any(map(is_step("down"), log)) and len(notices()) == 1 and outcomes() == [("data", "succeeded", None)]

  async def test_one_whose_first_record_cannot_be_written_never_pauses_the_container(
          self, manager, worker_host, container, volumes, notices):
    running(container, worker_host)
    before, log = worker_record(container), commands_with_lost(worker_host)
    worker_host.records_fail = True
    with pytest.raises(TaskFailed):
      await take(manager.backup_automatic, container, volumes[:1])
    assert worker_host.runtime(container) == "running d0" and worker_record(container) == before
    assert not any(is_step(step)(command) for step in ("stop", "start", "down") for command in log)
    [(level, text, _)] = notices()
    assert level == "error" and "nothing was changed" in text and "try again" not in text
    [(_, status, reason)] = outcomes()
    assert status == "failed" and "nothing was changed" in reason

  async def test_one_of_a_volume_not_deployed_yet_is_refused_without_pausing_the_container(
          self, manager, worker_host, container, volumes, notices):
    running(container, worker_host)
    folder = Path(volume_dir(config.WORKER_HOME_DIR, container.id, volumes[0].id))
    folder.rename(folder.with_name("elsewhere"))
    before, log = worker_record(container), commands_with_lost(worker_host)
    with pytest.raises(Rejected):
      await take(manager.backup_automatic, container, volumes[:1])
    assert not any(is_step(step)(command) for step in ("stop", "start", "down") for command in log)
    assert worker_host.runtime(container) == "running d0" and worker_record(container) == before
    reason = "the volume is not on its worker until the container is deployed again"
    assert notices() == [(
        "error",
        f"Automatic backup of data from Demo / Web on w1 was refused, so it was left as it was: {reason}.",
        PAGE)]
    assert outcomes() == [("data", "failed", reason)]
    await take(manager.backup_automatic, container, volumes[1:])
    assert [name for _, _, name, _ in rows()] == ["logs"]

  async def test_a_backup_by_hand_still_saves_the_volumes_beside_one_not_deployed_yet(
          self, manager, worker_host, container, volumes):
    place(container, stopped(container))
    folder = Path(volume_dir(config.WORKER_HOME_DIR, container.id, volumes[0].id))
    folder.rename(folder.with_name("elsewhere"))
    with pytest.raises(TaskFailed):
      await take(manager.backup_volumes, container, volumes)
    assert [(name, status) for name, status, _ in outcomes()] == [("data", "failed"), ("logs", "succeeded")]

  async def test_a_shutdown_during_the_pause_leaves_the_start_to_recovery(self, manager, worker_host, container, volumes, notices):
    running(container, worker_host)
    log = commands_with_lost(worker_host)
    worker_host.cancels_at, worker_host.cancels_shutdown = f"{runtime_name(container.id)} stop", True
    edit_before(worker_host, container, lambda: worker_host.run(container, "exited d0"), is_step("stop"))
    with pytest.raises(TaskFailed):
      await take(manager.backup_automatic, container, volumes[:1])
    assert not any(map(is_step("start"), log)) and worker_record(container).operation.phase == "executing"
    assert outcomes() == [("data", "failed", "its container could not be paused: interrupted by shutdown")] and len(notices()) == 1
    worker_host.cancels_at = None
    await reconcile(manager, container)
    assert worker_host.runtime(container) == "running d0" and worker_record(container).settled == deployed(container).settled

  @pytest.mark.parametrize("change, cause", [("start-fails", "start failed"), ("another deployment", "with deployment d9"), ("gone", "is absent")])
  async def test_one_that_fails_to_come_back_twice_is_stopped_settled_failed_and_noticed_with_the_cause(
          self, manager, worker_host, container, volumes, notices, change, cause):
    running(container, worker_host)

    def broken():
      if change == "start-fails":
        worker_host.flag(change)
      elif change == "gone":
        (worker_host.state / f"runtime-{runtime_name(container.id)}").unlink()
      else:
        worker_host.run(container, "exited d9")

    edit_after(worker_host, broken, lambda command: command.endswith("/backup.sh"))
    log = commands_with_lost(worker_host)
    with pytest.raises(TaskFailed):
      await take(manager.backup_automatic, container, volumes[:1])
    assert not any(map(is_step("down"), log)) and worker_record(container).operation.phase == "executing"
    await reconcile(manager, container)
    settled = worker_record(container).settled
    assert (settled.runtime_goal, settled.result, worker_host.runtime(container)) == ("stopped", "failed", None)
    assert settled.reason.startswith("it could not be brought back after its automatic backup: ") and cause in settled.reason
    assert len(list(filter(is_step("start"), log))) == 2 and len(rows()) == 1
    assert [level for level, _, _ in notices()] == ["error", "warning"]
    assert notices()[1] == ("warning", f"Demo / Web on w1 was stopped: {settled.reason}.", PAGE)

  @pytest.mark.parametrize("setup, refusal", [
      ("failed", "failed"), ("exited", "not_running"), ("never deployed", "not_deployed"), ("unreachable", "unreachable"),
      ("another store", "store_changed")])
  async def test_it_is_refused_at_once_as_a_failed_task_with_a_notice_and_the_container_untouched(
          self, manager, worker_host, container, volumes, notices, setup, refusal):
    store_id = "s0" if setup == "another store" else "s1"
    if setup == "failed":
      record = stopped(container)
      place(container, TargetRecord(record.authority, record.applied, Settled("d1", "stopped", "failed", VERIFIED, "pull"),
                                    record.operation))
    elif setup != "never deployed":
      running(container, worker_host)
    if setup == "exited":
      worker_host.run(container, "exited d0")
    if setup == "unreachable":
      worker_host.reachable = False
    before = (worker_record(container), worker_host.runtime(container))
    with pytest.raises(TaskFailed):
      await take(manager.backup_automatic, container, volumes[:1], store_id)
    worker_host.reachable = True
    assert (worker_record(container), worker_host.runtime(container)) == before and rows() == []
    expected = set() if setup == "another store" else {("failed", REFUSALS[refusal])}
    assert {(status, reason) for _, status, reason in outcomes()} == expected
    assert events(container) == [("backup_preserve", "rejected", {"refusal": refusal})]
    assert notices() == [(
        "error",
        f"Automatic backup of data from Demo / Web on w1 was refused, so it was left as it was: {REFUSALS[refusal]}.",
        PAGE)]

  async def test_leftovers_refusal_sends_one_notice_for_each_volume(self, manager, worker_host, container, volumes, notices):
    running(container, worker_host)
    worker_host.leave_unit(container.id)
    worker_host.flag("units-stay")
    for volume in volumes:
      with pytest.raises(Rejected):
        await take(manager.backup_automatic, container, [volume])
    assert [content.split(" was refused")[0] for _, content, _ in notices()] == [
        f"Automatic backup of {name} from Demo / Web on w1" for name in ("data", "logs")]
    assert events(container)[-1][2]["refusal"] == "leftovers"

  async def test_unexpected_prepare_error_records_and_notifies(
          self, manager, worker_host, container, volumes, notices, monkeypatch, caplog):
    running(container, worker_host)

    async def broken_inspect(*args, **kwargs):
      raise RuntimeError("docker silent")
    monkeypatch.setattr(manager, "inspect_runtime", broken_inspect)
    with pytest.raises(Rejected):
      await take(manager.backup_automatic, container, volumes[1:])
    assert len(notices()) == 1
    assert "it could not be checked: docker silent" in notices()[0][1]
    assert any(record.exc_info and str(record.exc_info[1]) == "docker silent" for record in caplog.records)
    assert events(container)[-1] == ("backup_preserve", "rejected", {"refusal": "check_failed", "detail": "docker silent"})

  async def test_manual_backup_and_restore_refused_without_detail_send_a_notice(
          self, manager, worker_host, container, volumes, notices):
    running(container, worker_host)
    with pytest.raises(Rejected):
      await take(manager.backup_volumes, container, volumes[:1])
    assert notices() == [(
        "error",
        f"Backup of data from Demo / Web on w1 was refused, so it was left as it was: {REFUSALS['running']}.",
        PAGE)]
    with pytest.raises(Rejected):
      await manager.restore_volume(container.id, "missing", volumes[0].id, "s1")
    assert notices()[-1] == (
        "error",
        f"Restore of volume data of Demo / Web on w1 was refused, so it was left as it was: {REFUSALS['no_backup']}.",
        PAGE)


class TestNoRetry:
  async def test_an_archive_that_fails_transiently_fails_at_once_and_the_runtime_comes_back(
          self, manager, worker_host, container, volumes):
    running(container, worker_host)
    worker_host.unavailable(volumes[1].id, 1)
    log = steps(worker_host)
    with pytest.raises(TaskFailed):
      await take(manager.backup_automatic, container, volumes[1:])
    assert [step for step in log if step] == ["stop", "archive", "start"]
    [(_, status, reason)] = outcomes()
    assert status == "failed" and "exit code 75" in reason
    assert worker_host.runtime(container) == "running d0"

  async def test_a_manual_backups_archive_that_fails_transiently_fails_at_once(self, manager, worker_host, container, volumes):
    place(container, stopped(container))
    worker_host.unavailable(volumes[0].id, 1)
    with pytest.raises(TaskFailed):
      await take(manager.backup_volumes, container, volumes)
    assert [(name, status) for name, status, _ in outcomes()] == [("data", "failed"), ("logs", "succeeded")]

  async def test_a_manual_backup_whose_worker_cannot_be_reached_is_refused_at_once(self, manager, worker_host, container, volumes):
    place(container, stopped(container))
    worker_host.reachable = False
    with pytest.raises(TaskFailed):
      await take(manager.backup_volumes, container, volumes)
    assert events(container) == [("backup_stopped", "rejected", {"refusal": "unreachable"})]


class TestVolumeDeletion:
  @pytest.fixture
  def others(self, application, volumes):
    from services.db.models import Worker as Host
    return Container.create(application=application, worker=Host.create(hostname="w2", subdomain="blue"))

  async def held(self, container, record):
    from services.containers.targets import Containers
    place(container, record)
    await Containers().read(container)

  def refused(self, manager, volume):
    with pytest.raises(Conflict, match="^A volume can be deleted only while every container of its application is stopped.$"):
      manager.request_volume_deletion(volume.id)
    assert Volume.get_or_none(Volume.id == volume.id) is not None
    assert not manager.has_task(("delete_volume_archives",))

  @pytest.mark.parametrize("setup, headline", [
      ("deployed", "active"), ("recovering", "recovering"), ("failed", "error"), ("unreachable", "error"),
      ("never seen", "checking")])
  async def test_it_is_refused_while_a_container_is_not_inactive(
          self, manager, worker_host, container, others, volumes, setup, headline):
    from services.containers.targets import Containers
    await self.held(container, stopped(container))
    if setup == "deployed":
      await self.held(others, deployed(others))
    elif setup == "recovering":
      await self.held(others, replace(stopped(others), operation=Operation("d9", "deploy", "recovering", outcome="interrupted")))
    elif setup == "failed":
      await self.held(others, replace(stopped(others), settled=Settled("s0", "stopped", "failed", VERIFIED, "boom")))
    elif setup == "unreachable":
      await self.held(others, stopped(others))
      worker_host.reachable = False
      await Containers().read(others)
    else:
      await Containers().read(others)
    assert manager.container_states([others])[others.id].view.headline == headline
    self.refused(manager, volumes[0])

  @pytest.mark.parametrize("request_name", ["request_deploy", "request_stop"])
  async def test_it_is_refused_while_a_request_of_a_container_waits(
          self, manager, worker_host, container, others, volumes, request_name):
    await self.held(container, stopped(container))
    await self.held(others, stopped(others))
    getattr(manager, request_name)(others.id)
    self.refused(manager, volumes[0])

  async def test_an_incomplete_restore_explains_why_no_volume_can_be_deleted(
          self, manager, worker_host, container, others, volumes):
    await self.held(container, deployed(container))
    place_incident(others, "r1")
    await self.held(others, stopped(others))
    manager.request_stop(others.id)
    for volume in volumes:
      with pytest.raises(Conflict, match="unacknowledged restore"):
        manager.request_volume_deletion(volume.id)
      assert Volume.get_or_none(Volume.id == volume.id) is not None
    assert not manager.has_task(("delete_volume_archives",))

  async def test_stopped_and_never_deployed_containers_let_it_go_with_its_archives(
          self, manager, worker_host, container, others, volumes):
    await self.held(container, stopped(container))
    await read_with_empty_report(others)
    assert {state.view.headline for state in manager.container_states([container, others]).values()} == {"inactive"}
    manager.request_volume_deletion(volumes[0].id, delete_backups=True)
    assert Volume.get_or_none(Volume.id == volumes[0].id) is None
    assert manager.has_task(("delete_volume_archives", "s1", volumes[0].id))


class TestSettling:
  @pytest.mark.parametrize("task", ["backup_volumes", "backup_automatic"])
  async def test_its_backups_are_recorded_running_before_it_begins(self, manager, worker_host, container, volumes, task):
    place(container, stopped(container))
    original, seen = manager.begin_lifecycle, []

    async def begin(*args, **kwargs):
      seen.append(outcomes())
      return await original(*args, **kwargs)

    manager.begin_lifecycle = begin
    await take(getattr(manager, task), container, volumes[:1])
    assert seen == [[("data", "running", None)]]

  def test_a_block_that_fails_fails_the_backups_it_left_with_its_error(self, worker_host, container, volumes):
    backup_ids = add_backups("s1", utcnow(), False, ["base/k1", "base/k2"], volumes, container)
    settle_backups(backup_ids[:1], "succeeded")
    with pytest.raises(Exception, match="timed out"), failing(backup_ids):
      raise Exception("Syncing file to w1 timed out")
    assert outcomes() == [("data", "succeeded", None), ("logs", "failed", "Syncing file to w1 timed out")]

  def test_one_cancelled_cooperatively_settles_cancelled_or_failed_on_shutdown(self, worker_host, container, volumes):
    backup_ids = add_backups("s1", utcnow(), False, ["base/k1", "base/k2"], volumes, container)
    settle_backups(backup_ids[:1], "succeeded")
    with pytest.raises(TaskCancelled), failing(backup_ids):
      raise TaskCancelled(shutdown=False)
    assert outcomes() == [("data", "succeeded", None), ("logs", "cancelled", "cancelled")]

    Backup.delete().execute()
    backup_ids = add_backups("s1", utcnow(), False, ["base/k1", "base/k2"], volumes, container)
    with pytest.raises(TaskCancelled), failing(backup_ids):
      raise TaskCancelled(shutdown=True)
    assert outcomes() == [("data", "failed", "interrupted by shutdown"), ("logs", "failed", "interrupted by shutdown")]

  async def test_archive_finishes_metadata_then_cancels_before_next_volume(self, manager, worker_host, container, volumes, store, monkeypatch):
    from services.manager import backups as backups_module
    backup_ids = add_backups("s1", utcnow(), False, ["base/k1", "base/k2"], volumes, container)
    plan = list(zip(backup_ids, volumes, ["base/k1", "base/k2"]))
    token = CancelToken(asyncio.get_running_loop())
    real_write = backups_module.write_backup_metadata
    written = []

    async def write_and_cancel(session, key, note):
      await real_write(session, key, note)
      written.append(key)
      token.cancel()

    monkeypatch.setattr(backups_module, "write_backup_metadata", write_and_cancel)
    var = cancel_token.set(token)
    try:
      with pytest.raises(TaskCancelled), failing(backup_ids):
        await manager._archive(container, store, plan, False)
    finally:
      cancel_token.reset(var)
    assert written == ["base/k1"]
    assert outcomes() == [("data", "succeeded", None), ("logs", "cancelled", "cancelled")]

  async def test_prepare_restore_cleans_up_under_shield_without_notice_on_cancel(
          self, manager, worker_host, container, volumes, store, notices, monkeypatch):
    backup = Backup.create(id="b-cancel", type="application", status="succeeded", storage_id="s1",
                           s3_path="base/k1", source_volume_id=volumes[0].id, source_volume_name=volumes[0].name,
                           container_id=container.id, taken_at=utcnow(), slot_at=utcnow())
    cleaned = []
    real_exec = worker_host.exec_command

    async def stage(*args):
      raise TaskCancelled()

    async def tracked_exec(hostname, command, **kwargs):
      if command.startswith("rm -rf "):
        assert cancel_token.get().shielded
        cleaned.append(command)
      return await real_exec(hostname, command, **kwargs)

    monkeypatch.setattr(manager, "_stage_restore", stage)
    monkeypatch.setattr(worker_host, "exec_command", tracked_exec)
    token = CancelToken(asyncio.get_running_loop())
    token.cancel()
    var = cancel_token.set(token)
    try:
      with pytest.raises(TaskCancelled):
        await manager._prepare_restore(container, None, store, backup, volumes[0], "restore_stopped")
    finally:
      cancel_token.reset(var)
    assert len(cleaned) == 1 and notices() == []

  async def test_archive_cleans_up_run_dir_when_cancelled_after_script_upload(
          self, manager, worker_host, container, volumes, store, monkeypatch):
    backup_ids = add_backups("s1", utcnow(), False, ["base/k1"], volumes[:1], container)
    plan = list(zip(backup_ids, volumes[:1], ["base/k1"]))
    token = CancelToken(asyncio.get_running_loop())
    real_sync = worker_host.sync_file

    async def sync_then_cancel(hostname, src, dst, *args, **kwargs):
      await real_sync(hostname, src, dst, *args, **kwargs)
      if dst.endswith("/backup.sh"):
        assert Path(dst).parent.exists()
        token.cancel()

    monkeypatch.setattr(worker_host, "sync_file", sync_then_cancel)
    var = cancel_token.set(token)
    try:
      with pytest.raises(TaskCancelled), failing(backup_ids):
        await manager._archive(container, store, plan, False)
    finally:
      cancel_token.reset(var)
    assert not any(Path(config.WORKER_TMP_DIR).glob("backup-*"))
    assert outcomes() == [("data", "cancelled", "cancelled")]

  @pytest.mark.parametrize("shutdown", [True, False])
  async def test_backup_container_preserving_resumes_on_shutdown_and_stops_on_user_cancel(
          self, manager, worker_host, container, volumes, store, notices, monkeypatch, shutdown):
    running(container, worker_host)
    token = CancelToken(asyncio.get_running_loop())
    real_sync = worker_host.sync_file

    async def sync_then_cancel(hostname, src, dst, *args, **kwargs):
      await real_sync(hostname, src, dst, *args, **kwargs)
      if dst.endswith("/backup.sh"):
        token.cancel(shutdown=shutdown)

    monkeypatch.setattr(worker_host, "sync_file", sync_then_cancel)
    var = cancel_token.set(token)
    try:
      if shutdown:
        with pytest.raises(TaskFailed, match="interrupted by shutdown"):
          await manager.backup_container_preserving(container, volumes[0], utcnow().isoformat(), "s1")
      else:
        with pytest.raises(TaskCancelled) as info:
          await manager.backup_container_preserving(container, volumes[0], utcnow().isoformat(), "s1")
        assert info.value.shutdown is False
    finally:
      cancel_token.reset(var)
    assert not any(Path(config.WORKER_TMP_DIR).glob("backup-*"))
    if shutdown:
      assert worker_host.runtime(container) == "running d0"
      record = worker_record(container)
      assert (record.operation.phase, record.operation.outcome, record.operation.reason) == (
          "settled", "failed", "interrupted by shutdown")
      assert outcomes() == [("data", "failed", "interrupted by shutdown")]
      assert len(notices()) == 1
    else:
      assert worker_host.runtime(container) == "exited d0"
      assert outcomes() == [("data", "cancelled", "cancelled")]
      assert notices() == []

  async def test_backup_container_preserving_finishes_resume_when_shutdown_arrives_after_archive(
          self, manager, worker_host, container, volumes, store, monkeypatch):
    running(container, worker_host)
    token = CancelToken(asyncio.get_running_loop())
    real_resume = manager.resume_runtime

    async def cancel_then_resume(*args, **kwargs):
      token.cancel(shutdown=True)
      return await real_resume(*args, **kwargs)

    monkeypatch.setattr(manager, "resume_runtime", cancel_then_resume)
    var = cancel_token.set(token)
    try:
      await manager.backup_container_preserving(container, volumes[0], utcnow().isoformat(), "s1")
    finally:
      cancel_token.reset(var)
    assert worker_host.runtime(container) == "running d0"
    record = worker_record(container)
    assert (record.operation.phase, record.operation.outcome) == ("settled", "succeeded")
    assert outcomes() == [("data", "succeeded", None)]

  @pytest.mark.parametrize("shutdown", [True, False])
  async def test_a_backup_by_command_notifies_on_shutdown_and_stays_quiet_on_user_cancel(
          self, manager, worker_host, container, dump, store, notices, monkeypatch, shutdown):
    running(container, worker_host)
    token = CancelToken(asyncio.get_running_loop())
    real_sync = worker_host.sync_file

    async def sync_then_cancel(hostname, src, dst, *args, **kwargs):
      await real_sync(hostname, src, dst, *args, **kwargs)
      if dst.endswith("/backup.sh"):
        token.cancel(shutdown=shutdown)

    monkeypatch.setattr(worker_host, "sync_file", sync_then_cancel)
    var = cancel_token.set(token)
    try:
      if shutdown:
        with pytest.raises(TaskFailed, match="interrupted by shutdown"):
          await manager.backup_container(container, [dump], "s1", slot=utcnow().isoformat())
      else:
        with pytest.raises(TaskCancelled) as info:
          await manager.backup_container(container, [dump], "s1", slot=utcnow().isoformat())
        assert info.value.shutdown is False
    finally:
      cancel_token.reset(var)
    if shutdown:
      assert events(container)[-1][:2] == ("backup_live_automatic", "failed")
      assert outcomes() == [("dump", "failed", "interrupted by shutdown")]
      assert len(notices()) == 1
    else:
      assert events(container)[-1][:2] == ("backup_live_automatic", "admitted")
      assert outcomes() == [("dump", "cancelled", "cancelled")]
      assert notices() == []


class TestEdges:
  @pytest.mark.parametrize("task", ["backup_volumes", "backup_automatic"])
  async def test_a_container_deleted_before_its_backup_runs_is_a_quiet_no_op(self, manager, worker_host, container, volumes, task):
    Container.delete().where(Container.id == container.id).execute()
    await take(getattr(manager, task), container, volumes[:1])
    assert outcomes() == []

  @pytest.mark.parametrize("task", ["backup_volumes", "backup_automatic"])
  async def test_one_deleted_as_it_begins_cancels_its_backups(self, manager, worker_host, container, volumes, task):
    original = manager.begin_lifecycle

    async def begin(*args, **kwargs):
      Container.delete().where(Container.id == container.id).execute()
      return await original(*args, **kwargs)

    manager.begin_lifecycle = begin
    await take(getattr(manager, task), container, volumes[:1])
    assert outcomes() == [("data", "cancelled", "its container was deleted")]


AT_THREE = {"every": "day", "hour": 3, "minute": 0}
HOURLY = {"every": "hours", "interval": 1, "minute": 0}


def volume_of(task):
  """The volume a queued automatic backup takes, by id."""
  return task["params"].get("volume_id", next(iter(task["params"].get("volume_ids", [])), None))


class TestAutomaticRequests:
  @pytest.fixture
  def at(self):
    return datetime(2026, 1, 1, 3, 0, 20)

  def queued(self, manager):
    return [(tuple(task["key"]), task["name"], volume_of(task), task["quiet"]) for task in manager.task_queue.snapshot()["queued"]]

  def test_each_container_of_an_application_with_volumes_scheduled_gets_its_own_automatic_backup(
          self, manager, container, volumes, at):
    Volume.update(backup_schedule=AT_THREE).where(Volume.id == volumes[0].id).execute()
    Volume.update(backup_schedule={"every": "day", "hour": 4, "minute": 0}).where(Volume.id == volumes[1].id).execute()
    manager.request_automatic_backups(at)
    slot = "2026-01-01T03:00:00"
    assert self.queued(manager) == [(("backup_automatic", container.id, volumes[0].id, slot), "backup_automatic", volumes[0].id, False)]
    [task] = manager.task_queue.snapshot()["queued"]
    assert task["scopes"] == sorted({f"worker:{container.worker_id}:workload:container:{container.id}", f"backup:write:{container.id}"})
    assert task["params"] == {"container_id": container.id, "volume_id": volumes[0].id, "slot": slot, "storage_id": "s1"}

  def test_a_volume_with_a_backup_command_gets_the_same_request_as_the_others_which_a_stop_clears(
          self, manager, container, volumes, dump, at):
    Volume.update(backup_schedule=AT_THREE).where(Volume.id.in_([volumes[0].id, dump.id])).execute()
    manager.request_automatic_backups(at)
    slot = "2026-01-01T03:00:00"
    assert sorted(self.queued(manager)) == sorted([
        (("backup_automatic", container.id, volumes[0].id, slot), "backup_automatic", volumes[0].id, False),
        (("backup_automatic", container.id, dump.id, slot), "backup_automatic", dump.id, False)])
    manager.request_stop(container.id)
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["stop"]

  def test_volumes_on_the_same_schedule_get_an_automatic_backup_each(self, manager, container, volumes, at):
    Volume.update(backup_schedule=AT_THREE).execute()
    manager.request_automatic_backups(at)
    slot = "2026-01-01T03:00:00"
    assert self.queued(manager) == [(("backup_automatic", container.id, volume.id, slot), "backup_automatic", volume.id, False)
                                    for volume in volumes]

  def test_every_slot_is_queued_and_a_repeat_of_one_waiting_is_absorbed_with_nothing_recorded(self, manager, container, volumes, at):
    Volume.update(backup_schedule=HOURLY).where(Volume.id == volumes[0].id).execute()
    Volume.update(backup_schedule={"every": "day", "hour": 4, "minute": 0}).where(Volume.id == volumes[1].id).execute()
    manager.request_deploy(container.id)
    for hours in (0, 1, 1, 2):
      manager.request_automatic_backups(at + timedelta(hours=hours))
    assert [(task["name"], volume_of(task), task["params"].get("slot")) for task in manager.task_queue.snapshot()["queued"]] == [
        ("deploy", None, None), ("backup_automatic", volumes[0].id, "2026-01-01T03:00:00"),
        ("backup_automatic", volumes[0].id, "2026-01-01T04:00:00"), ("backup_automatic", volumes[1].id, "2026-01-01T04:00:00"),
        ("backup_automatic", volumes[0].id, "2026-01-01T05:00:00")]
    assert Backup.select().count() == 0

  @pytest.mark.parametrize("intent", ["stop", "delete"])
  def test_nothing_is_queued_or_recorded_while_a_stop_or_delete_of_the_container_is_not_done_yet(
          self, manager, container, volumes, at, intent):
    Volume.update(backup_schedule=AT_THREE).execute()
    Container.update(intent=intent).where(Container.id == container.id).execute()
    manager.request_automatic_backups(at)
    assert (manager.task_queue.snapshot()["queued"], Backup.select().count()) == ([], 0)

  @pytest.mark.parametrize("request_name", ["request_stop", "request_delete"])
  def test_a_stop_or_delete_clears_a_waiting_automatic_backup_with_nothing_recorded(
          self, manager, container, volumes, at, request_name):
    Volume.update(backup_schedule=AT_THREE).execute()
    manager.request_automatic_backups(at)
    getattr(manager, request_name)(container.id)
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == [request_name.removeprefix("request_")]
    assert Backup.select().count() == 0

  @pytest.mark.parametrize("request_name", ["request_stop", "request_delete"])
  def test_nothing_is_queued_or_recorded_while_the_container_is_being_stopped_or_deleted(
          self, manager, container, volumes, at, request_name):
    Volume.update(backup_schedule=AT_THREE).execute()
    getattr(manager, request_name)(container.id)
    manager.request_automatic_backups(at)
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == [request_name.removeprefix("request_")]
    assert Backup.select().count() == 0

  def test_the_catch_up_asks_each_containers_most_recent_slot_before_the_start(self, manager, container, volumes):
    from services.db.models import Worker as Host
    other = Container.create(application=container.application, worker=Host.create(hostname="w2", subdomain="blue"))
    Volume.update(backup_schedule=AT_THREE).where(Volume.id == volumes[0].id).execute()
    manager.started_at = datetime(2026, 1, 2, 9, 30)
    manager.request_automatic_backups(datetime(2026, 1, 3, 3, 10), since_start=True)
    assert sorted((task["params"]["container_id"], task["params"]["slot"]) for task in manager.task_queue.snapshot()["queued"]) == sorted(
        (each.id, "2026-01-02T03:00:00") for each in (container, other))

  def test_nothing_is_queued_without_a_store(self, manager, container, volumes, at, register):
    def unset():
      raise Conflict("S3 is not configured.")
    register(S3, SimpleNamespace(session=unset))
    Volume.update(backup_schedule=AT_THREE).execute()
    manager.request_automatic_backups(at)
    assert self.queued(manager) == []

  @pytest.mark.parametrize("hold", [
      lambda queue: queue.pause(), lambda queue: queue.stop(),
      lambda queue: queue.request_restore(task=lambda: None, name="restore_platform", executor="main")],
      ids=["paused", "stopping", "restoring"])
  def test_nothing_is_recorded_or_queued_while_the_queue_is_not_running(self, manager, container, volumes, at, hold):
    Volume.update(backup_schedule=AT_THREE).execute()
    hold(manager.task_queue)
    before = manager.task_queue.snapshot()
    manager.request_automatic_backups(at)
    assert Backup.select().count() == 0 and manager.task_queue.snapshot() == before

  async def test_a_user_request_during_a_running_automatic_backup_waits_for_it_and_is_not_refused(
          self, manager, worker_host, container, volumes, at):
    running(container, worker_host)
    Volume.update(backup_schedule=AT_THREE).where(Volume.id == volumes[0].id).execute()
    entered = asyncio.Event()
    original = manager._archive

    async def archive(*args):
      entered.set()
      await cancellable_sleep(60)
      return await original(*args)

    manager._archive = archive
    manager.request_automatic_backups(at)
    manager.task_queue.dispatch_tick()
    await asyncio.wait_for(entered.wait(), 5)
    task_id = manager.request_stop(container.id)
    manager.task_queue.dispatch_tick()
    assert [task["task_id"] for task in manager.task_queue.snapshot()["queued"]] == [task_id]
    for _ in range(500):
      if not (manager.task_queue.snapshot()["running"] or manager.task_queue.snapshot()["queued"]):
        break
      manager.task_queue.dispatch_tick()
      await asyncio.sleep(0.01)
    assert worker_record(container).settled.runtime_goal == "stopped"
    assert outcomes() == [("data", "cancelled", "cancelled")]

  @pytest.mark.parametrize("edit", ["given a command", "its command cleared"])
  async def test_a_volume_whose_kind_changes_while_its_request_waits_is_backed_up_as_it_is_as_the_task_starts(
          self, manager, worker_host, store, container, dump, at, edit):
    command = dump.backup_command
    running(container, worker_host)
    Volume.update(backup_schedule=AT_THREE, backup_command=None if edit == "given a command" else command).where(
        Volume.id == dump.id).execute()
    manager.request_automatic_backups(at)
    patch_volume(dump.id, {"backup_command": command if edit == "given a command" else None})
    log = steps(worker_host)
    await drain(manager)
    [row] = Backup.select()
    assert row.status == "succeeded" and worker_host.runtime(container) == "running d0"
    if edit == "given a command":
      assert "stop" not in log and set(store.archive(row)) == {f"{dump.id}/db.sql"}
      assert store.archive(row)[f"{dump.id}/db.sql"].decode() == "dump with 1\n"
      assert [action for action, _, _ in events(container)] == ["backup_live_automatic"] * 2
    else:
      assert "stop" in log and [action for action, _, _ in events(container)] == ["backup_preserve"] * 2


class TestSlot:
  @pytest.mark.parametrize("automatic, status, deleted", [
      (False, "succeeded", False), (False, "failed", False), (True, "interrupted", False), (True, "cancelled", False),
      (True, "succeeded", True)])
  async def test_a_volume_whose_slot_any_backup_within_five_minutes_holds_is_skipped_and_one_held_further_off_taken(
          self, manager, worker_host, container, volumes, automatic, status, deleted, caplog):
    caplog.set_level("INFO")
    place(container, stopped(container))
    for volume, minutes in zip(volumes, (4, 6)):
      [held] = add_backups("s1", utcnow() - timedelta(minutes=minutes), automatic, [f"base/{volume.name}"], [volume], container)
      Backup.update(status=status, deleted_at=utcnow() if deleted else None).where(Backup.id == held).execute()
    for volume in volumes:
      await take(manager.backup_automatic, container, [volume])
    slot = utcnow().replace(second=0, microsecond=0)
    assert [(row.source_volume_name, row.status) for row in Backup.select().where(Backup.slot_at == slot)] == [("logs", "succeeded")]
    assert [row.status for row in Backup.select().where(Backup.source_volume_id == volumes[0].id)] == [status]
    assert [message for message in caplog.messages if "for the slot" in message or message == "Automatic backup done."] == [
        f"Volume data is already backed up for the slot {slot.isoformat()}; nothing to do.",
        f"Volume logs is due for the slot {slot.isoformat()}.", "Automatic backup done."]

  async def test_one_whose_slot_is_held_does_nothing(self, manager, worker_host, container, volumes):
    place(container, stopped(container))
    settle_backups(add_backups("s1", utcnow(), True, ["base/k1"], volumes[:1], container), "failed")
    await take(manager.backup_automatic, container, volumes[:1])
    assert Backup.select().count() == 1 and events(container) == []

  async def test_a_backup_in_another_store_does_not_hold_the_slot(self, manager, worker_host, container, volumes):
    place(container, stopped(container))
    settle_backups(add_backups("s0", utcnow(), True, ["base/k1"], volumes[:1], container), "succeeded")
    await take(manager.backup_automatic, container, volumes[:1])
    assert Backup.select().where((Backup.storage_id == "s1") & (Backup.status == "succeeded")).count() == 1


class TestInterruptedAutomaticBackup:
  def interrupted(self, container, worker_host, generation=None):
    """A running container whose automatic backup stopped it and never settled."""
    record = deployed(container)
    place(container, TargetRecord(authority(container, generation), record.applied, record.settled,
                                  Operation("b1", "backup_preserve", "executing")))
    worker_host.run(container, "exited d0", labelled=authority(container, generation))

  async def test_what_it_left_running_is_stopped_then_it_is_brought_back_on_the_boot_it_now_runs_on(
          self, manager, worker_host, container, notices):
    self.interrupted(container, worker_host)
    worker_host.leave_unit(container.id)
    worker_host.boot_id = NEW_BOOT_ID
    await manager.recover_container(container.id, "b1")
    assert worker_host.units() == [] and notices() == []
    record = worker_record(container)
    assert (record.operation.phase, record.operation.outcome) == ("settled", "interrupted")
    assert record.settled == replace(deployed(container).settled, docker_start=NEW_BOOT_ID)
    assert worker_host.runtime(container) == "running d0"
    assert [transition for _, transition, _ in events(container)] == ["interrupted", "recovered"]

  async def test_each_request_but_a_stop_is_refused_until_it_is_back(self, manager, worker_host, container, volumes):
    self.interrupted(container, worker_host)
    await Containers().read(container)
    state = manager.container_states([container])[container.id]
    assert (state.view.headline, state.view.reason, state.available) == ("recovering", "backup_interrupted", False)
    for request in (lambda: manager.request_deploy(container.id), lambda: manager.request_deploy_all(container.application_id),
                    lambda: manager.request_backup(container.application_id, ids(volumes))):
      with pytest.raises(Conflict, match="its automatic backup was cut off and it is being started again"):
        request()
    assert manager.task_queue.snapshot()["queued"] == []
    await reconcile(manager, container)
    assert worker_host.runtime(container) == "running d0"
    manager.request_deploy(container.id)
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["deploy"]

  async def test_one_neither_brought_back_nor_stopped_is_recovered_at_a_later_pass(self, manager, worker_host, container, notices):
    self.interrupted(container, worker_host)
    before = worker_record(container)
    await Containers().read(container)
    worker_host.flag("start-fails", "down-fails")
    await reconcile(manager, container)
    assert worker_record(container) == before and notices() == []
    for name in ("start-fails", "down-fails"):
      (worker_host.state / name).unlink()
    await reconcile(manager, container)
    assert worker_host.runtime(container) == "running d0" and worker_record(container).settled == before.settled

  async def test_a_stop_during_its_recovery_wins(self, manager, worker_host, container):
    self.interrupted(container, worker_host)
    await Containers().read(container)
    original, starting = worker_host.exec_command, asyncio.Event()

    async def exec_command(hostname, command, timeout=300, unit=None, listing=False):
      result = await original(hostname, command, timeout, unit, listing)
      if is_step("start")(command):
        starting.set()
        await cancellable_sleep(30)
      return result

    worker_host.exec_command = exec_command
    manager.request_recovery(container, "b1")
    manager.task_queue.dispatch_tick()
    await asyncio.wait_for(starting.wait(), 5)
    manager.request_stop(container.id)
    await drain(manager)
    await reconcile(manager, container)
    settled = worker_record(container).settled
    assert (settled.runtime_goal, settled.result, worker_host.runtime(container)) == ("stopped", "succeeded", None)

  async def test_one_from_before_a_platform_restore_is_not_brought_back(self, manager, worker_host, container):
    self.interrupted(container, worker_host, generation="0123456789abcdef")
    log = commands_with_lost(worker_host)
    await manager.recover_container(container.id, "b1")
    settled = worker_record(container).settled
    assert (settled.runtime_goal, settled.result) == ("stopped", "failed") and worker_host.runtime(container) is None
    assert worker_record(container).authority == authority(container) and not any(map(is_step("start"), log))


class TestRestore:
  @pytest.fixture
  def other(self, application):
    """A container of the application on another worker, never deployed."""
    from services.db.models import Worker as Host
    return Container.create(application=application, worker=Host.create(hostname="w2", subdomain="blue"))

  @pytest.fixture
  async def archived(self, manager, worker_host, container, volumes):
    """The volumes of `container` backed up, by volume name."""
    place(container, stopped(container))
    await take(manager.backup_volumes, container, volumes)
    return {row.source_volume_name: row for row in Backup.select()}

  def files(self, container, volume):
    directory = Path(volume_dir(config.WORKER_HOME_DIR, container.id, volume.id))
    return {path.name: path.read_text() for path in directory.iterdir()} if directory.exists() else None

  async def test_a_restore_rejects_an_archive_replaced_by_a_backup_after_retention(
          self, manager, worker_host, store, container, volumes, monkeypatch, thread_connections):
    from services.containers.targets import Containers
    place(container, stopped(container))
    await Containers().read(container)
    before = worker_record(container)
    taken = utcnow() - timedelta(days=config.BACKUP_RETENTION_DAYS + 1)
    [selected_id] = add_backups(store.identity, taken, False, [store.get_full_path(volume_archive_key(
        volumes[0].id, container.id, archive_name(taken)))], [volumes[0]], container)
    Backup.update(status="succeeded").where(Backup.id == selected_id).execute()
    selected = Backup.get_by_id(selected_id)
    volumes[1].backup_schedule = HOURLY
    volumes[1].save()
    entered, release = asyncio.Event(), asyncio.Event()

    async def delete_key(prefix, filter=None, raw_path=False):
      if prefix != APPLICATIONS_PREFIX:
        return []
      entered.set()
      await release.wait()
      return [selected.s3_path] if filter(selected.s3_path) else []

    async def list_objects(prefix):
      return {selected.s3_path: 1} if prefix == APPLICATIONS_PREFIX else {}

    monkeypatch.setattr(config, "BACKUPS_ALWAYS_KEPT", 0)
    monkeypatch.setattr(store, "list_objects", list_objects, raising=False)
    monkeypatch.setattr(store, "delete_key", delete_key, raising=False)
    manager.request_backup_retention()
    manager.task_queue.dispatch_tick()
    try:
      await asyncio.wait_for(entered.wait(), 2)
      manager.request_automatic_backups(utcnow())
      manager.request_restore(container.id, selected.id, volumes[0].id)
    finally:
      release.set()
      await manager.run()
    assert Backup.get_or_none(Backup.id == selected.id) is None
    replacement = Backup.get()
    assert replacement.s3_path != selected.s3_path and replacement.source_volume_id == volumes[1].id
    assert replacement.id != selected.id
    assert self.files(container, volumes[0]) == {"data.txt": f"data of {container.id}"}
    assert worker_record(container) == before
    assert [event for event in events(container) if event[0] == "restore_stopped"] == [
        ("restore_stopped", "rejected", {"refusal": "no_backup"})]

  async def test_a_backup_is_restored_into_a_container_on_another_worker_never_deployed(
          self, manager, worker_host, container, other, volumes, archived, notices):
    task_id.set("t2")
    await manager.restore_volume(other.id, archived["data"].id, volumes[0].id, "s1")
    assert self.files(other, volumes[0]) == {"data.txt": f"data of {container.id}"}
    assert notices()[-1] == ("success", f"Volume data of Demo / Web on w2 restored from the backup of data taken at "
                             f"{taken_at(archived['data'].s3_path)}.", PAGE)
    record = worker_record(other)
    assert (record.applied, record.settled.runtime_goal, record.settled.result) == (None, "stopped", "succeeded")
    assert events(other)[-1] == ("restore_stopped", "succeeded", {"volume": "data", "backup_of": "data"})

  async def test_a_restore_finishes_before_another_stores_discovery_removes_its_row(
          self, manager, worker_host, store, container, other, volumes, archived, monkeypatch, register, thread_connections):
    entered, release = asyncio.Event(), asyncio.Event()
    sync_file = worker_host.sync_file

    async def gated_sync(hostname, src, dst, keys=None, **kwargs):
      if dst == record_path(config.WORKER_HOME_DIR, other.id) and not entered.is_set():
        entered.set()
        await release.wait()
      return await sync_file(hostname, src, dst, keys, **kwargs)

    async def list_objects(prefix):
      return {}

    monkeypatch.setattr(worker_host, "sync_file", gated_sync)
    await read_with_empty_report(other)
    manager.request_restore(other.id, archived["data"].id, volumes[0].id)
    manager.task_queue.dispatch_tick()
    try:
      await asyncio.wait_for(entered.wait(), 2)
      elsewhere = SimpleNamespace(identity="s2", target=SimpleNamespace(path="elsewhere"), list_objects=list_objects)
      register(S3, SimpleNamespace(session=lambda: elsewhere))
      manager.request_backup_discovery()
      manager.task_queue.dispatch_tick()
      await asyncio.sleep(0)
      assert [task["name"] for task in manager.task_queue.snapshot()["running"]] == ["restore"]
      assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["discover_backups"]
    finally:
      release.set()
      await manager.run()
    assert Backup.select().count() == 0
    assert self.files(other, volumes[0]) == {"data.txt": f"data of {container.id}"}
    assert worker_record(other).settled.result == "succeeded"
    assert events(other)[-1] == ("restore_stopped", "succeeded", {"volume": "data", "backup_of": "data"})

  async def test_switching_stores_during_prechecks_still_uploads_the_planned_volume_archive(
          self, manager, worker_host, store, container, volumes, monkeypatch, register, thread_connections):
    from services.containers.targets import Containers
    place(container, stopped(container))
    await Containers().read(container)
    entered, release = asyncio.Event(), asyncio.Event()
    exec_command = worker_host.exec_command

    async def gated_exec(hostname, command, *args, **kwargs):
      if is_step("inspect")(command) and not entered.is_set():
        entered.set()
        await release.wait()
      return await exec_command(hostname, command, *args, **kwargs)

    async def list_objects(prefix):
      return {}

    monkeypatch.setattr(worker_host, "exec_command", gated_exec)
    manager.request_backup(container.application_id, [volumes[0].id])
    manager.task_queue.dispatch_tick()
    try:
      await asyncio.wait_for(entered.wait(), 2)
      elsewhere = SimpleNamespace(identity="s2", target=SimpleNamespace(path="elsewhere"), list_objects=list_objects)
      register(S3, SimpleNamespace(session=lambda: elsewhere))
      manager.request_backup_discovery()
      manager.task_queue.dispatch_tick()
      await asyncio.sleep(0)
      assert [task["name"] for task in manager.task_queue.snapshot()["running"]] == ["backup"]
      assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["discover_backups"]
      assert Backup.select().where((Backup.storage_id == "s1") & (Backup.status == "running")).count() == 1
    finally:
      release.set()
      await manager.run()
    uploaded = list(store.root.rglob("*.tar.gz.enc"))
    assert len(uploaded) == 1
    assert Backup.select().count() == 0
    assert worker_record(container).settled.result == "succeeded"

  async def test_no_worker_is_given_the_encryption_key(self, manager, worker_host, container, volumes, archived, monkeypatch):
    sent, sync_file = [], worker_host.sync_file

    async def recorded(hostname, src, dst, keys=None, *args, **kwargs):
      sent.append(get_env("ENCRYPTION_KEY") in (keys or {}).values())
      await sync_file(hostname, src, dst, keys, *args, **kwargs)

    monkeypatch.setattr(worker_host, "sync_file", recorded)
    row = archived["data"]
    await manager.restore_volume(container.id, row.id, volumes[1].id, "s1")
    assert sent and not any(sent)

  async def test_it_is_restored_into_another_volume_of_the_application_whose_files_it_replaces(
          self, manager, worker_host, container, volumes, archived, notices):
    await manager.restore_volume(container.id, archived["data"].id, volumes[1].id, "s1")
    assert self.files(container, volumes[1]) == {"data.txt": f"data of {container.id}"}
    assert self.files(container, volumes[0]) == {"data.txt": f"data of {container.id}"}
    assert notices()[-1][1].startswith("Volume logs of Demo / Web on w1 restored from the backup of data taken at ")

  async def test_a_deleted_volumes_backup_restores_under_its_recorded_name(self, manager, container, volumes, archived, notices):
    delete_volume(volumes[0].id)
    [backup] = manager.unknown_volume_backup_list()
    assert backup["id"] == archived["data"].id
    await Containers().read(container)
    manager.request_restore(container.id, backup["id"], volumes[1].id)
    await drain(manager)
    assert self.files(container, volumes[1]) == {"data.txt": f"data of {container.id}"}
    assert notices()[-1][1].startswith("Volume logs of Demo / Web on w1 restored from the backup of data taken at ")

  async def test_a_backup_of_another_projects_volume_is_restored_into_this_applications_volume(
          self, manager, worker_host, container, worker, volumes, archived):
    from services.db.models import Application, Project
    other_project = Project.create(name="ops", label="Ops")
    other_app = Application.create(project=other_project, name="tools", label="Tools", image="ubuntu")
    target = Volume.create(application=other_app, name="work", path="/work")
    receiver = Container.create(application=other_app, worker=worker)
    await manager.restore_volume(receiver.id, archived["data"].id, target.id, "s1")
    assert self.files(receiver, target) == {"data.txt": f"data of {container.id}"}
    assert worker_record(receiver).settled.result == "succeeded"

  async def test_a_deploy_after_it_keeps_the_restored_data(self, manager, worker_host, container, other, volumes, archived):
    await manager.restore_volume(other.id, archived["logs"].id, volumes[1].id, "s1")
    await run_deploy(manager, other, capture_deploy_config(other.application_id))
    assert worker_host.runtime(other).startswith("running") and self.files(other, volumes[1]) == {"logs.txt": f"logs of {container.id}"}

  @pytest.mark.parametrize("setup, refusal", [
      ("running", "running"), ("runs though stopped", "running"), ("failed", "failed"), ("another store", "store_changed"),
      ("backup in another store", "store_changed"), ("backup gone", "no_backup"), ("backup deleted", "no_backup"),
      ("platform backup", "no_backup"), ("volume gone", "no_volumes")])
  async def test_it_is_refused_with_the_container_untouched(self, manager, worker_host, container, volumes, archived, setup, refusal):
    store_id, backup = "s1", archived["data"]
    if setup == "running":
      running(container, worker_host)
    elif setup == "failed":
      place(container, replace(stopped(container), settled=Settled("d1", "stopped", "failed", VERIFIED, "pull")))
    elif setup == "runs though stopped":
      worker_host.run(container, "running d0")
    elif setup == "another store":
      store_id = "s0"
    elif setup == "backup in another store":
      Backup.update(storage_id="s0").where(Backup.id == backup.id).execute()
    elif setup == "backup gone":
      Backup.delete().where(Backup.id == backup.id).execute()
    elif setup == "backup deleted":
      Backup.update(deleted_at=utcnow()).where(Backup.id == backup.id).execute()
    elif setup == "platform backup":
      Backup.update(type="platform").where(Backup.id == backup.id).execute()
    else:
      Volume.delete().where(Volume.id == volumes[1].id).execute()
    before = worker_record(container)
    with pytest.raises(TaskFailed):
      await manager.restore_volume(container.id, backup.id, volumes[1].id, store_id)
    assert worker_record(container) == before and self.files(container, volumes[1]) in (None, {"logs.txt": f"logs of {container.id}"})
    assert events(container)[-1] == ("restore_stopped", "rejected", {"refusal": refusal})

  @pytest.mark.parametrize("damage", ["altered", "missing"])
  async def test_a_staging_failure_leaves_the_container_untouched_and_cleans_the_temp_folder(
          self, manager, worker_host, store, container, other, volumes, archived, damage, notices):
    path = store.root / archived["data"].s3_path
    if damage == "altered":
      contents = bytearray(path.read_bytes())
      contents[-1] ^= 1
      path.write_bytes(contents)
    else:
      path.unlink()
    before = worker_record(other)
    with pytest.raises(TaskFailed):
      await manager.restore_volume(other.id, archived["data"].id, volumes[0].id, "s1")
    assert worker_record(other) == before and self.files(other, volumes[0]) is None
    assert list(worker_host.tmp.iterdir()) == []
    assert events(other)[-1][:2] == ("restore_stopped", "failed")
    assert notices()[-1][0] == "error"

  async def test_a_phase_two_failure_before_the_first_file_goes_leaves_no_warning_and_lets_a_deploy_run(
          self, manager, worker_host, container, other, volumes, archived):
    directory = Path(volume_dir(config.WORKER_HOME_DIR, other.id, volumes[0].id))
    directory.mkdir(parents=True)
    (directory / "kept.txt").write_text("existing")

    def wipe_staged():
      for entry in worker_host.tmp.iterdir():
        unpacked = entry / "unpacked"
        if unpacked.exists():
          subprocess.run(["rm", "-rf", str(unpacked)], check=True)

    edit_before(worker_host, other, wipe_staged, matches=lambda command: command.endswith("/restore_apply.sh"))
    with pytest.raises(TaskFailed):
      await manager.restore_volume(other.id, archived["data"].id, volumes[0].id, "s1")
    settled = worker_record(other).settled
    assert (settled.runtime_goal, settled.result) == ("stopped", "failed")
    assert self.files(other, volumes[0]) == {"kept.txt": "existing"}
    assert worker_incident(other) is None
    await run_deploy(manager, other, capture_deploy_config(other.application_id))
    assert worker_record(other).settled.result == "succeeded"

  @pytest.mark.parametrize("edit, reason", [("given a backup command", "the volume's commands were changed during the restore"),
                                            ("deleted", "its volume was deleted during the restore")])
  async def test_a_volume_edited_while_it_stages_fails_it_with_nothing_restored_and_the_container_untouched(
          self, manager, worker_host, container, other, volumes, archived, edit, reason):
    before = worker_record(other)
    edit_after(worker_host, lambda: delete_volume(volumes[0].id) if edit == "deleted" else patch_volume(
        volumes[0].id, {"backup_command": "echo dump > /data/db.sql"}),
        lambda command: command.endswith("/restore_stage.sh"))
    with pytest.raises(TaskFailed):
      await manager.restore_volume(other.id, archived["data"].id, volumes[0].id, "s1")
    assert worker_record(other) == before and self.files(other, volumes[0]) is None
    assert list(worker_host.tmp.iterdir()) == []
    assert events(other)[-1] == ("restore_stopped", "failed", {"error": reason})


class TestLiveRestore:
  @pytest.fixture
  async def dumped(self, manager, worker_host, container, dump):
    """A backup of the dump volume taken while `container` runs, its files in the volume changed since."""
    running(container, worker_host)
    await take(manager.backup_volumes, container, [dump])
    directory = Path(volume_dir(config.WORKER_HOME_DIR, container.id, dump.id))
    (directory / "db.sql").write_text("newer dump")
    (directory / ".partial").write_text("left by a command")
    return Backup.get()

  def files(self, container, volume):
    directory = Path(volume_dir(config.WORKER_HOME_DIR, container.id, volume.id))
    return {path.name: path.read_text() for path in directory.iterdir()} if directory.exists() else None

  def folder(self, container, volume) -> int:
    return os.stat(volume_dir(config.WORKER_HOME_DIR, container.id, volume.id)).st_ino

  async def test_a_running_containers_volume_with_a_backup_command_is_restored_in_place_with_the_container_left_as_it_was(
          self, manager, worker_host, container, dump, dumped, notices):
    from services.db.models import Domain
    Domain.create(container=container, type="public", name="web", port=8000)
    before, folder = worker_record(container), self.folder(container, dump)
    task_id.set("t2")
    await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    assert set(self.files(container, dump)) == {"db.sql"} and self.folder(container, dump) == folder
    assert self.files(container, dump)["db.sql"] == "dump with 1\n"
    assert worker_host.runtime(container) == "running d0"
    after = worker_record(container)
    assert (after.applied, after.settled) == (before.applied, before.settled)
    assert (after.operation.contract, after.operation.phase, after.operation.outcome) == ("restore_live", "settled", "succeeded")
    assert manager.reconciled_workers == []
    assert [(action, transition) for action, transition, _ in events(container)][-2:] == [
        ("restore_live", "admitted"), ("restore_live", "succeeded")]
    assert notices()[-1] == ("success", f"Volume dump of Demo / Web on w1 restored from the backup of dump taken at "
                             f"{taken_at(dumped.s3_path)}.", PAGE)

  @pytest.mark.parametrize("runs", [True, False])
  async def test_one_that_replaces_files_finishes_as_sage_stops(
          self, manager, worker_host, container, dump, dumped, monkeypatch, runs):
    if not runs:
      Volume.update(backup_command=None).where(Volume.id == dump.id).execute()
      place(container, stopped(container))
      worker_host.run(container, "exited d0")
      await Containers().read(container)
    original = worker_host.exec_command

    async def exec_command(hostname, command, *args, **kwargs):
      if command.endswith("/restore_apply.sh"):
        manager.stop_tasks()
      return await original(hostname, command, *args, **kwargs)

    monkeypatch.setattr(worker_host, "exec_command", exec_command)
    manager.request_restore(container.id, dumped.id, dump.id)
    await manager.run()
    assert manager.task_state() == "stopping"
    assert self.files(container, dump) == {"db.sql": "dump with 1\n"}
    assert worker_host.runtime(container) == ("running d0" if runs else None)
    record = worker_record(container)
    assert (record.operation.contract, record.operation.outcome, worker_incident(container)) == (
        "restore_live" if runs else "restore_stopped", "succeeded", None)

  async def test_one_that_only_brings_the_backup_over_is_cut_off_as_sage_stops(
          self, manager, worker_host, container, dump, dumped, monkeypatch):
    before, files = worker_record(container), self.files(container, dump)
    original = worker_host.exec_command

    async def exec_command(hostname, command, *args, **kwargs):
      if command.endswith("/restore_stage.sh"):
        manager.stop_tasks()
      return await original(hostname, command, *args, **kwargs)

    monkeypatch.setattr(worker_host, "exec_command", exec_command)
    manager.request_restore(container.id, dumped.id, dump.id)
    await manager.run()
    assert worker_record(container) == before and self.files(container, dump) == files
    assert worker_host.runtime(container) == "running d0"

  @pytest.mark.parametrize("setup", ["stopped", "never deployed"])
  async def test_one_without_a_restore_command_is_restored_into_a_container_that_does_not_run(
          self, manager, worker_host, container, dump, dumped, setup):
    if setup == "stopped":
      place(container, stopped(container))
      worker_host.run(container, "exited d0")
    else:
      from services.containers.targets import Containers
      Path(record_path(config.WORKER_HOME_DIR, container.id)).unlink()
      Path(worker_host.state / f"runtime-{runtime_name(container.id)}").unlink()
      await Containers().read(container)
    before = worker_record(container)
    await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    after = worker_record(container)
    assert set(self.files(container, dump)) == {"db.sql"}
    assert self.files(container, dump)["db.sql"] == "dump with 1\n"
    assert (after.applied, after.settled) == ((before.applied, before.settled) if before is not None else (None, None))
    assert (after.operation.contract, after.operation.phase, after.operation.outcome) == ("restore_live", "settled", "succeeded")

  async def test_one_with_a_restore_command_is_refused_while_the_container_does_not_run(
          self, manager, worker_host, container, dump, dumped):
    Volume.update(restore_command="psql -f /dump/db.sql").where(Volume.id == dump.id).execute()
    place(container, stopped(container))
    worker_host.run(container, "exited d0")
    before = worker_record(container)
    with pytest.raises(TaskFailed):
      await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    assert self.files(container, dump)["db.sql"] == "newer dump" and worker_record(container) == before
    assert events(container)[-1] == ("restore_live", "rejected", {"refusal": "not_running"})

  async def test_a_failed_restore_is_told_and_leaves_the_container_running(
          self, manager, worker_host, store, container, dump, dumped, notices):
    (store.root / dumped.s3_path).write_bytes(b"not an archive of this Sage" * 4)
    with pytest.raises(TaskFailed):
      await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    assert self.files(container, dump)["db.sql"] == "newer dump" and worker_host.runtime(container) == "running d0"
    assert events(container)[-1][:2] == ("restore_live", "failed")
    level, text, _ = notices()[-1]
    assert level == "error" and text.startswith("Restore of volume dump of Demo / Web on w1 failed:")

  async def test_a_volume_that_lost_its_backup_command_before_the_task_is_restored_only_into_a_stopped_container(
          self, manager, worker_host, container, dump, dumped):
    Volume.update(backup_command="").where(Volume.id == dump.id).execute()
    with pytest.raises(Rejected):
      await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    assert self.files(container, dump)["db.sql"] == "newer dump"
    assert events(container)[-1] == ("restore_stopped", "rejected", {"refusal": "running"})

  @pytest.mark.parametrize("edit", [{"backup_command": "echo other"}, {"restore_command": "echo load"}],
                           ids=["backup command changed", "restore command given"])
  async def test_commands_edited_while_it_runs_fail_it_with_nothing_restored_and_the_container_left_running(
          self, manager, worker_host, container, dump, dumped, edit):
    before = worker_record(container)
    edit_before(worker_host, container, lambda: patch_volume(dump.id, edit))
    with pytest.raises(TaskFailed):
      await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    assert self.files(container, dump)["db.sql"] == "newer dump"
    assert worker_host.runtime(container) == "running d0" and worker_record(container) == before
    assert events(container)[-1] == ("restore_live", "failed", {"error": "the volume's commands were changed during the restore"})

  async def test_its_restore_command_runs_in_the_container_with_the_marker_after_the_files_are_back(
          self, manager, worker_host, container, dump, dumped):
    directory, loaded = Path(volume_dir(config.WORKER_HOME_DIR, container.id, dump.id)), worker_host.state / "loaded"
    Volume.update(restore_command=f'echo "loaded $(cat {directory}/db.sql) with $SAGE_VOLUME_COMMAND" > {loaded}').where(
        Volume.id == dump.id).execute()
    await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    assert loaded.read_text() == "loaded dump with 1 with 1\n" and worker_host.runtime(container) == "running d0"

  async def test_a_failed_restore_command_composes_down_and_settles_stopped_failed_with_its_output(
          self, manager, worker_host, container, dump, dumped, notices):
    Volume.update(restore_command="echo psql: role does not exist\nexit 2").where(Volume.id == dump.id).execute()
    with pytest.raises(TaskFailed):
      await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    assert set(self.files(container, dump)) == {"db.sql"}
    assert self.files(container, dump)["db.sql"] == "dump with 1\n"
    assert worker_host.runtime(container) is None
    record = worker_record(container)
    assert (record.settled.runtime_goal, record.settled.result) == ("stopped", "failed")
    assert "psql: role does not exist" in record.settled.reason
    assert (record.operation.contract, record.operation.phase, record.operation.outcome) == ("restore_live", "settled", "failed")
    level, text, _ = notices()[-1]
    assert level == "error" and "psql: role does not exist" in text
    assert events(container)[-1][:2] == ("restore_live", "failed")

  async def test_a_restore_command_that_outlives_its_failure_is_killed_and_the_container_stopped(
          self, manager, worker_host, container, dump, dumped):
    listed = worker_host.state / f"processes-{runtime_name(container.id)}"
    Volume.update(restore_command=f"sleep 300 >/dev/null 2>&1 &\necho $! > {listed}\nexit 1").where(Volume.id == dump.id).execute()
    with pytest.raises(TaskFailed):
      await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    assert gone(int(listed.read_text())) and worker_host.runtime(container) is None
    assert worker_record(container).settled.result == "failed"

  async def test_staging_locks_down_the_temp_folder_and_removes_the_stage_script_and_secrets_before_apply(
          self, manager, worker_host, container, dump, dumped):
    seen = {}

    def inspect_staged():
      [run_dir] = list(worker_host.tmp.iterdir())
      seen["mode"] = stat.S_IMODE(run_dir.stat().st_mode)
      seen["unpacked_mode"] = stat.S_IMODE((run_dir / "unpacked").stat().st_mode)
      seen["entries"] = sorted(p.name for p in run_dir.iterdir())

    edit_after(worker_host, inspect_staged, lambda command: command.endswith("/restore_stage.sh"))
    await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    assert seen == {"mode": 0o700, "unpacked_mode": 0o700, "entries": ["unpacked"]}
    assert list(worker_host.tmp.iterdir()) == []

  async def test_a_container_that_exits_during_staging_fails_without_touching_its_volume_or_record(
          self, manager, worker_host, container, dump, dumped):
    before = worker_record(container)
    edit_after(worker_host, lambda: worker_host.run(container, "exited d0"),
               lambda command: command.endswith("/restore_stage.sh"))
    with pytest.raises(TaskFailed):
      await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    assert self.files(container, dump)["db.sql"] == "newer dump"
    assert worker_record(container) == before and list(worker_host.tmp.iterdir()) == []
    assert events(container)[-1][:2] == ("restore_live", "failed")

  async def test_a_container_that_exits_during_apply_is_composed_down_and_settled_failed(
          self, manager, worker_host, container, dump, dumped):
    runtime_file = worker_host.state / f"runtime-{runtime_name(container.id)}"
    Volume.update(restore_command=f"sed -i 's/^running|/exited|/' {runtime_file}").where(Volume.id == dump.id).execute()
    with pytest.raises(TaskFailed):
      await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    assert worker_host.runtime(container) is None
    record = worker_record(container)
    assert (record.settled.runtime_goal, record.settled.result) == ("stopped", "failed")
    assert "exited" in record.settled.reason

  @pytest.mark.parametrize("stage, incomplete", [("/restore_stage.sh", False), ("/restore_apply.sh", True)],
                           ids=["cancelled during staging", "cancelled during apply"])
  async def test_a_stop_cancelling_a_live_restore_keeps_an_incident_only_once_files_are_applied(
          self, manager, worker_host, container, dump, dumped, notices, stage, incomplete):
    from services.containers.targets import Containers
    await Containers().read(container)
    entered = asyncio.Event()
    original = worker_host.exec_command

    async def exec_command(hostname, command, timeout=300, unit=None, listing=False):
      if command.endswith(stage):
        if incomplete:
          await original(hostname, command, timeout, unit, listing)
        entered.set()
        await cancellable_sleep(60)
      return await original(hostname, command, timeout, unit, listing)

    worker_host.exec_command = exec_command
    manager.request_restore(container.id, dumped.id, dump.id)
    manager.task_queue.dispatch_tick()
    await asyncio.wait_for(entered.wait(), timeout=5)
    manager.request_stop(container.id)
    await drain(manager)
    record = worker_record(container)
    assert worker_host.runtime(container) is None
    assert (record.settled.runtime_goal, record.settled.result, worker_incident(container) is not None) == (
        "stopped", "succeeded", incomplete)
    if incomplete:
      assert [("restore_live", "interrupted"), ("stop", "admitted"), ("stop", "succeeded")] == [
          (action, transition) for action, transition, _ in events(container)][-3:]
      assert notices()[-1] == ("warning", "Demo / Web on w1 stopped. Its last volume restore may be incomplete and is still "
                               "to be acknowledged.", PAGE)
    else:
      assert ("restore_live", "interrupted") not in [(a, t) for a, t, _ in events(container)]
      assert self.files(container, dump)["db.sql"] == "newer dump"
      assert notices()[-1] == ("success", "Demo / Web on w1 stopped.", PAGE)

  async def test_one_that_fails_once_files_are_replaced_shows_the_warning_at_once(
          self, manager, worker_host, container, dump, dumped):
    await Containers().read(container)
    lose_after(worker_host, "/restore_apply.sh")
    with pytest.raises(TaskFailed):
      await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    state = manager.container_states([container])[container.id]
    assert (state.view.reason, state.restore_incident) == ("restore_incomplete", worker_incident(container)) and state.restore_incident

  async def test_an_interrupted_or_lost_phase_two_live_restore_is_recovered_to_stopped_failed(
          self, manager, worker_host, container, dump, dumped, notices):
    from services.containers.targets import Containers
    await Containers().read(container)
    worker_host.loses = "/restore_apply.sh"
    worker_host.flag("down-fails")
    with pytest.raises(TaskFailed):
      await manager.restore_volume(container.id, dumped.id, dump.id, "s1")
    record = worker_record(container)
    assert (record.operation.contract, record.operation.phase) == ("restore_live", "recovering")
    worker_host.loses = None
    (worker_host.state / "down-fails").unlink()
    worker_host.leave_unit(container.id)
    await manager.recover_container(container.id, record.operation.id)
    recovered = worker_record(container)
    assert worker_host.units() == [] and worker_host.runtime(container) is None
    assert (recovered.settled.runtime_goal, recovered.settled.result) == ("stopped", "failed")
    assert (recovered.operation.contract, recovered.operation.phase) == ("restore_live", "settled")
    assert notices()[-1] == ("warning", f"Demo / Web on w1 was stopped: {record.operation.reason}.", PAGE)

  async def test_a_restore_into_a_stopped_container_keeps_the_volumes_folder_too(
          self, manager, worker_host, container, volumes):
    place(container, stopped(container))
    await take(manager.backup_volumes, container, volumes[:1])
    folder = self.folder(container, volumes[0])
    (Path(volume_dir(config.WORKER_HOME_DIR, container.id, volumes[0].id)) / "extra.txt").write_text("extra")
    await manager.restore_volume(container.id, Backup.get().id, volumes[0].id, "s1")
    assert self.files(container, volumes[0]) == {"data.txt": f"data of {container.id}"} and self.folder(container, volumes[0]) == folder

  async def test_its_request_follows_the_target_volume_and_its_restore_command(
          self, manager, worker_host, container, volumes, dump, dumped):
    from services.containers.targets import Containers
    await Containers().read(container)
    with pytest.raises(Conflict, match="^This container can't receive a restore: it is not stopped.$"):
      manager.request_restore(container.id, dumped.id, volumes[0].id)
    manager.request_restore(container.id, dumped.id, dump.id)
    [task] = manager.task_queue.snapshot()["queued"]
    assert (tuple(task["key"]), task["name"]) == (("maintenance", container.id, "restore", dump.id), "restore")
    place(container, stopped(container))
    worker_host.run(container, "exited d0")
    await Containers().read(container)
    Volume.update(restore_command="psql -f /dump/db.sql").where(Volume.id == dump.id).execute()
    with pytest.raises(Conflict, match="^This container can't receive a restore: it is not running.$"):
      manager.request_restore(container.id, dumped.id, dump.id)

  async def test_its_request_is_refused_while_the_container_is_neither_running_nor_stopped(
          self, manager, worker_host, container, dump, dumped):
    from services.containers.targets import Containers
    place(container, replace(stopped(container), settled=Settled("s0", "stopped", "failed", VERIFIED, "boom")))
    await Containers().read(container)
    with pytest.raises(Conflict, match="^This container can't receive a restore: it is neither running nor stopped.$"):
      manager.request_restore(container.id, dumped.id, dump.id)


class TestRestoreThatCannotBegin:
  @pytest.mark.parametrize("live", [False, True])
  @pytest.mark.parametrize("arrives", [False, True])
  async def test_one_whose_first_record_is_not_confirmed_touches_neither_the_container_nor_its_volume(
          self, manager, worker_host, store, container, volumes, dump, notices, live, arrives):
    volume = dump if live else volumes[0]
    if live:
      running(container, worker_host)
    else:
      place(container, stopped(container))
    await take(manager.backup_volumes, container, [volume])
    before, runtime, original = worker_record(container), worker_host.runtime(container), worker_host.sync_file

    def files():
      root = Path(volume_dir(config.WORKER_HOME_DIR, container.id, volume.id))
      return {path: (path.stat().st_ino, path.read_bytes()) for path in root.rglob("*") if path.is_file()}

    async def sync_file(hostname, src, dst, *args, **kwargs):
      if dst.endswith("record.json"):
        if arrives:
          await original(hostname, src, dst, *args, **kwargs)
        worker_host.sync_file = original
        raise CommandError("its connection closed before it ended", transient=True)
      await original(hostname, src, dst, *args, **kwargs)

    kept, worker_host.sync_file = files(), sync_file
    with pytest.raises(TaskFailed):
      await manager.restore_volume(container.id, Backup.get().id, volume.id, "s1")
    assert kept and files() == kept and worker_host.runtime(container) == runtime
    assert not any(Path(config.WORKER_TMP_DIR).glob("restore-*"))
    assert notices()[-1][0] == "error" and "nothing was changed" in notices()[-1][1]
    assert (worker_record(container) == before) != arrives
    await drain(manager)
    assert Containers().target(container.id).record == worker_record(container)


class TestIncompleteRestore:
  """A restore whose effects began and never succeeded, until the operator acknowledges it."""

  @pytest.fixture(params=["restore_stopped", "restore_live"])
  async def incident(self, request, manager, worker_host, container, volumes, dump):
    """A real restore of each kind that fails as it applies, its record held by the Manager; the restore's id."""
    self.slots = (datetime(2020, 1, 1) + timedelta(days=day) for day in count())
    if request.param == "restore_stopped":
      volume = volumes[0]
      place(container, stopped(container))
    else:
      volume = dump
      running(container, worker_host)
    await take(manager.backup_volumes, container, [volume])
    # Lost with its container not stopped, as when the Manager is cut off: the record stays unsettled.
    original = lose_after(worker_host, "/restore_apply.sh")
    worker_host.flag("down-fails")
    with pytest.raises(TaskFailed):
      await manager.restore_volume(container.id, Backup.get().id, volume.id, "s1")
    worker_host.exec_command = original
    (worker_host.state / "down-fails").unlink()
    record = worker_record(container)
    assert (record.operation.contract, record.operation.phase, worker_incident(container)) == (
        request.param, "recovering", record.operation.id)
    return record.operation.id

  def state(self, manager, container):
    return manager.container_states([Container.get_by_id(container.id)])[container.id]

  async def refuses_all_work(self, manager, worker_host, container, volumes, incident):
    """Nothing but an acknowledgement, a Stop or a Delete is taken, by request or by a task queued earlier."""
    state, before = self.state(manager, container), worker_record(container)
    scripts = list(worker_host.scripts)
    backups = Backup.select().where(Backup.status == "succeeded")
    files = backups.count()
    assert (state.view.headline, state.view.reason, state.restore_incident) == ("error", "restore_incomplete", incident)
    backup = backups.get()
    for request in (lambda: manager.request_deploy(container.id), lambda: manager.request_deploy_all(container.application_id),
                    lambda: manager.request_backup(container.application_id, ids(volumes)),
                    lambda: manager.request_restore(container.id, backup.id, volumes[0].id)):
      with pytest.raises(Conflict, match="its last volume restore may be incomplete and was not acknowledged"):
        request()
    for task in (lambda: run_deploy(manager, container, capture_deploy_config(container.application_id)),
                 lambda: take(manager.backup_volumes, container, volumes),
                 lambda: manager.backup_automatic(container.id, volumes[0].id, next(self.slots).isoformat(), "s1"),
                 lambda: manager.restore_volume(container.id, backup.id, volumes[0].id, "s1")):
      with pytest.raises(Rejected) as refused:
        await task()
      assert refused.value.refusal == "restore_incomplete"
    assert worker_host.scripts == scripts
    assert (worker_record(container), backups.count()) == (before, files)

  @pytest.mark.parametrize("cut", ["never", "after its marker", "after its outcome", "failing"])
  async def test_no_stop_clears_it_however_it_is_cut_off_or_asked_again(
          self, manager, worker_host, container, volumes, incident, cut, monkeypatch):
    with monkeypatch.context() as patch:
      if cut == "failing":
        worker_host.flag("down-fails")
      elif cut != "never":
        write = Containers.write
        phase = "executing" if cut == "after its marker" else "settled"

        async def cut_off(self, container, record):
          await write(self, container, record)
          if record.operation.phase == phase:
            raise TaskCancelled(shutdown=True)

        patch.setattr(Containers, "write", cut_off)
      manager.request_stop(container.id)
      await drain(manager)
    assert Container.get_by_id(container.id).intent == (None if cut == "never" else "stop")
    if cut == "failing":
      (worker_host.state / "down-fails").unlink()
    Containers().clear()
    assert worker_incident(container) == incident
    await read_with_empty_report(container)
    await manager.observe_containers()
    await drain(manager)
    assert Container.get_by_id(container.id).intent is None
    await self.refuses_all_work(manager, worker_host, container, volumes, incident)
    manager.request_stop_all(container.application_id)
    await drain(manager)
    await self.refuses_all_work(manager, worker_host, container, volumes, incident)

  async def test_neither_its_recovery_nor_a_reset_or_a_cut_off_stops_recovery_clears_it(
          self, manager, worker_host, container, volumes, incident):
    await manager.recover_container(container.id, incident)
    await self.refuses_all_work(manager, worker_host, container, volumes, incident)
    worker_host.run(container, "running d0")
    await manager.reset_container(container.id, "unexpected_running")
    assert worker_record(container).operation.contract == "reset"
    await self.refuses_all_work(manager, worker_host, container, volumes, incident)
    place(container, replace(worker_record(container), operation=Operation("s9", "stop", "executing")))
    await manager.recover_container(container.id, "s9")
    await self.refuses_all_work(manager, worker_host, container, volumes, incident)

  @pytest.mark.parametrize("lost", ["damaged", "deleted", "of another format"])
  async def test_it_outlasts_the_containers_record(self, manager, worker_host, container, volumes, incident, lost):
    path = Path(record_path(config.WORKER_HOME_DIR, container.id))
    if lost == "deleted":
      path.unlink()
    else:
      path.write_text("damaged\n" if lost == "damaged" else path.read_text().replace('"format_version":2', '"format_version":1'))
    Containers().clear()
    await read_with_empty_report(container)
    await manager.observe_containers()
    await drain(manager)
    await self.refuses_all_work(manager, worker_host, container, volumes, incident)
    manager.request_stop(container.id)
    await drain(manager)
    await self.refuses_all_work(manager, worker_host, container, volumes, incident)
    manager.request_acknowledge_restore(container.id, incident)
    await drain(manager)
    assert worker_incident(container) is None and self.state(manager, container).view.headline == "inactive"

  @pytest.mark.parametrize("first", ["recovery", "stop"])
  async def test_a_platform_restore_keeps_it_and_the_new_generation_acknowledges_it(
          self, manager, worker_host, container, volumes, incident, first):
    if first == "stop":
      await manager.stop_container(container.id)
    Instance.update(state_generation="9999999999999999").execute()
    await Containers().read(container)
    await (manager.recover_container(container.id, incident) if first == "recovery" else manager.reset_container(container.id, "restored"))
    assert worker_record(container).authority == authority(container)
    await self.refuses_all_work(manager, worker_host, container, volumes, incident)
    manager.request_acknowledge_restore(container.id, incident)
    await drain(manager)
    assert worker_incident(container) is None

  async def test_an_acknowledgement_leaves_it_stopped_and_lets_backups_and_a_deploy_in(
          self, manager, worker_host, container, volumes, incident):
    await manager.stop_container(container.id)
    backed_up = Backup.select().where(Backup.status == "succeeded").count()
    acknowledged = manager.request_acknowledge_restore(container.id, incident)
    [task] = manager.task_queue.snapshot()["queued"]
    assert (task["name"], task["task_id"], task["params"]["acknowledge"]) == ("stop", acknowledged, incident)
    assert manager.request_acknowledge_restore(container.id, incident) == acknowledged
    await drain(manager)
    state, record = self.state(manager, container), worker_record(container)
    assert (state.view.headline, state.restore_incident, worker_incident(container), worker_host.runtime(container)) == (
        "inactive", None, None, None)
    assert (record.settled.runtime_goal, record.settled.result) == ("stopped", "succeeded")
    assert events(container)[-1] == ("stop", "succeeded", {"acknowledged_restore": incident})
    assert decode_record(encode_record(record)) == record
    await take(manager.backup_volumes, container, volumes)
    assert Backup.select().where(Backup.status == "succeeded").count() == backed_up + len(volumes)
    await run_deploy(manager, container, capture_deploy_config(container.application_id))
    assert worker_record(container).settled.result == "succeeded"

  @pytest.mark.parametrize("before", ["unsettled", "running", "cut off in a stop"])
  async def test_an_acknowledgement_stops_the_container_first_whatever_state_it_is_in(
          self, manager, worker_host, container, volumes, incident, before):
    if before == "running":
      worker_host.run(container, "running d0")
    elif before == "cut off in a stop":
      place(container, replace(worker_record(container), operation=Operation("s9", "stop", "executing")))
    await Containers().read(container)
    manager.request_acknowledge_restore(container.id, incident)
    await drain(manager)
    record = worker_record(container)
    assert (worker_host.runtime(container), worker_incident(container), record.settled.result) == (None, None, "succeeded")
    assert self.state(manager, container).view.headline == "inactive" and Container.get_by_id(container.id).intent is None

  @pytest.mark.parametrize("change", ["another incident", "not stopped", "unreachable", "leftovers", "not written", "not cleared", "cut off"])
  async def test_one_that_does_not_reach_its_end_leaves_the_warning_and_is_asked_again_as_a_stop_alone(
          self, manager, worker_host, container, volumes, incident, change, notices):
    await Containers().read(container)
    manager.request_acknowledge_restore(container.id, incident)
    if change == "another incident":
      place_incident(container, "0123456789abcdef")
    elif change == "not stopped":
      worker_host.flag("down-fails")
    elif change == "unreachable":
      worker_host.reachable = False
    elif change == "leftovers":
      worker_host.leave_unit(container.id)
      worker_host.flag("units-stay")
    elif change == "not written":
      worker_host.records_fail = True
    elif change == "not cleared":
      worker_host.breaks_at = "rm -f "
    elif change == "cut off":
      worker_host.cancels_at, worker_host.cancels_shutdown = " down", True
    await drain(manager)
    if change in ("not written", "not cleared"):
      assert notices()[-1][0] == "warning" and "Its incomplete volume restore is still to be acknowledged." in notices()[-1][1]
    left = "0123456789abcdef" if change == "another incident" else incident
    assert worker_incident(container) == left
    assert Container.get_by_id(container.id).intent == (None if change == "another incident" else "stop")
    worker_host.reachable, worker_host.records_fail, worker_host.cancels_at, worker_host.breaks_at = True, False, None, None
    for flag in ("down-fails", "units-stay"):
      (worker_host.state / flag).unlink(missing_ok=True)
    Containers().clear()
    await read_with_empty_report(container)
    await manager.observe_containers()
    await drain(manager)
    assert Container.get_by_id(container.id).intent is None
    await self.refuses_all_work(manager, worker_host, container, volumes, left)

  async def test_a_request_names_the_incident_shown_waits_beside_a_stop_and_a_delete_takes_it_over(
          self, manager, worker_host, container, incident):
    with pytest.raises(Conflict, match="^This is no longer the container's incomplete restore.$"):
      manager.request_acknowledge_restore(container.id, "0123456789abcdef")
    manager.request_stop(container.id)
    manager.request_acknowledge_restore(container.id, incident)
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["stop", "stop"]
    await drain(manager)
    assert worker_incident(container) is None
    place_incident(container, incident)
    await Containers().read(container)
    manager.request_acknowledge_restore(container.id, incident)
    manager.request_delete(container.id)
    assert [task["name"] for task in manager.task_queue.snapshot()["queued"]] == ["delete"]
    with pytest.raises(Conflict):
      manager.request_acknowledge_restore(container.id, incident)
    await drain(manager)
    assert worker_record(container) is None and not Container.select().where(Container.id == container.id).exists()


class TestRestoreRequests:
  @pytest.fixture
  def backup(self, container, volumes):
    return Backup.create(s3_path="base/backups/applications/x", storage_id="s1", type="application", source_volume_id=volumes[0].id,
                         source_volume_name="data", source_project_name="demo", source_application_name="web")

  async def test_a_restore_takes_the_maintenance_slot_holding_the_backup_and_names_both_volumes(
          self, manager, worker_host, container, volumes, backup):
    from services.containers.targets import Containers
    place(container, stopped(container))
    await Containers().read(container)
    manager.request_restore(container.id, backup.id, volumes[1].id)
    [task] = manager.task_queue.snapshot()["queued"]
    assert (tuple(task["key"]), task["name"], task["params"]) == (("maintenance", container.id, "restore", volumes[1].id),
                                                                  "restore", {"container_id": container.id, "backup_id": backup.id, "volume_id": volumes[1].id, "storage_id": "s1"})
    part = hashlib.sha256(backup.s3_path.encode()).hexdigest()[:16]
    assert task["scopes"] == sorted({f"worker:{container.worker_id}:workload:container:{container.id}", f"backup:archive:{part}"})
    assert (task["labels"]["Volume"], task["labels"]["Backup of"]) == ("logs", "data")

  async def test_a_restore_and_the_deletion_of_its_archive_take_turns_and_other_archives_do_not_wait(
          self, manager, worker_host, container, volumes, backup):
    from services.containers.targets import Containers
    place(container, stopped(container))
    await Containers().read(container)
    other = Backup.create(s3_path="base/backups/applications/y", storage_id="s1", type="application",
                          source_volume_id=volumes[0].id, source_volume_name="data", source_project_name="demo", source_application_name="web")
    manager.request_restore(container.id, backup.id, volumes[0].id)
    manager.request_backup_deletion(backup.id)
    manager.request_backup_deletion(other.id)
    restore, own, elsewhere = [QueuedTask(name=task["name"], key=tuple(task["key"]), scopes=frozenset(task["scopes"]),
                                          task=None, executor=task["executor"]) for task in manager.task_queue.snapshot()["queued"]]
    assert (restore.name, own.key, elsewhere.key) == (
        "restore", ("delete_archive", "s1", backup.s3_path), ("delete_archive", "s1", other.s3_path))
    assert next_to_start(QueueState.RUNNING, [own, elsewhere], [restore]) == [elsewhere]
    assert next_to_start(QueueState.RUNNING, [restore], [own]) == []

  async def test_it_is_refused_while_the_container_runs(self, manager, worker_host, container, volumes, backup):
    from services.containers.targets import Containers
    running(container, worker_host)
    await Containers().read(container)
    with pytest.raises(Conflict, match="^This container can't receive a restore: it is not stopped.$"):
      manager.request_restore(container.id, backup.id, volumes[0].id)

  def test_a_backup_in_another_store_is_refused(self, manager, container, volumes, backup):
    Backup.update(storage_id="s0").where(Backup.id == backup.id).execute()
    with pytest.raises(Conflict, match="not in the S3 storage set in Settings"):
      manager.request_restore(container.id, backup.id, volumes[0].id)

  def test_a_backup_not_completed_is_refused_and_a_deleted_one_not_found(self, manager, container, volumes, backup):
    for status in ("running", "failed", "cancelled", "interrupted"):
      Backup.update(status=status).where(Backup.id == backup.id).execute()
      with pytest.raises(Conflict, match="Only a completed backup"):
        manager.request_restore(container.id, backup.id, volumes[0].id)
    Backup.update(status="succeeded", deleted_at=utcnow()).where(Backup.id == backup.id).execute()
    with pytest.raises(LookupError):
      manager.request_restore(container.id, backup.id, volumes[0].id)

  async def test_a_backup_of_another_or_deleted_volume_is_admitted_while_a_foreign_target_is_refused(
          self, manager, worker_host, container, volumes, backup, project):
    from services.containers.targets import Containers
    from services.db.models import Application
    place(container, stopped(container))
    await Containers().read(container)
    elsewhere = Application.create(project=project, name="api", label="API", image="nginx")
    foreign = Volume.create(application=elsewhere, name="pgdata", path="/pgdata")
    foreign_backup = Backup.create(s3_path="base/backups/applications/z", storage_id="s1", type="application",
                                   source_project_name=project.name, source_application_name=elsewhere.name,
                                   source_volume_id=foreign.id, source_volume_name="pgdata")
    with pytest.raises(ValueError):
      manager.request_restore(container.id, backup.id, foreign.id)
    platform = Backup.create(s3_path="base/backups/platform/p", storage_id="s1", type="platform")
    with pytest.raises(ValueError):
      manager.request_restore(container.id, platform.id, volumes[0].id)
    manager.request_restore(container.id, foreign_backup.id, volumes[0].id)
    [task] = manager.task_queue.snapshot()["queued"]
    assert (task["params"]["backup_id"], task["params"]["volume_id"]) == (foreign_backup.id, volumes[0].id)
    Volume.delete().where(Volume.id == foreign.id).execute()
    manager.request_restore(container.id, foreign_backup.id, volumes[0].id)
    [task] = manager.task_queue.snapshot()["queued"]
    assert (task["params"]["backup_id"], task["params"]["volume_id"]) == (foreign_backup.id, volumes[0].id)

  async def test_a_container_deleted_before_its_restore_runs_is_a_quiet_no_op(self, manager, worker_host, container, volumes, backup):
    Container.delete().where(Container.id == container.id).execute()
    await manager.restore_volume(container.id, backup.id, volumes[0].id, "s1")
    assert events(container) == []

  def test_a_backup_not_listed_is_not_found(self, manager, container, volumes):
    with pytest.raises(LookupError):
      manager.request_restore(container.id, "missing", volumes[0].id)


class TestEarlierWorkStoppedFirst:
  WRITERS = ["stop", "delete", "reset", "reboot_start", "backup_stopped", "backup_preserve",
             "deploy", "restore_stopped", "restore_live"]

  async def writer(self, manager, worker_host, container, volumes, dump, contract):
    """The container set up as the task of `contract` admits it, and that task's call."""
    if contract in ("deploy", "stop", "delete", "backup_preserve", "restore_live"):
      running(container, worker_host)
    else:
      place(container, stopped(container))
    if contract == "deploy":
      return lambda: run_deploy(manager, container, capture_deploy_config(container.application_id))
    if contract == "stop":
      return lambda: manager.stop_container(container.id)
    if contract == "delete":
      return lambda: manager.delete_container(container.id)
    if contract == "reboot_start":
      place(container, deployed(container))
      worker_host.run(container, "exited d0")
      worker_host.boot_id = NEW_BOOT_ID
      return lambda: manager.reboot_start(container.id)
    if contract == "reset":
      worker_host.run(container, "running d0")
      return lambda: manager.reset_container(container.id, "unexpected_running")
    if contract == "restore_stopped":
      await take(manager.backup_volumes, container, volumes[:1])
      backup = Backup.get()
      return lambda: manager.restore_volume(container.id, backup.id, volumes[0].id, "s1")
    if contract == "restore_live":
      await take(manager.backup_volumes, container, [dump])
      backup = Backup.get()
      return lambda: manager.restore_volume(container.id, backup.id, dump.id, "s1")
    body = manager.backup_volumes if contract == "backup_stopped" else manager.backup_automatic
    return lambda: take(body, container, volumes[:1])

  @staticmethod
  def commands(worker_host):
    log, original = [], worker_host.exec_command

    async def exec_command(hostname, command, timeout=300, unit=None, listing=False):
      log.append(command)
      return await original(hostname, command, timeout, unit, listing)

    worker_host.exec_command = exec_command
    return log

  @staticmethod
  def acts(command) -> bool:
    """Whether the command changes the runtime, the volumes or the images."""
    return ((command.startswith(("docker compose", "docker pull")))
            or command.endswith(("/backup.sh", "/restore_apply.sh", "/build.sh")))

  @pytest.mark.parametrize("contract", WRITERS)
  async def test_it_stops_what_earlier_work_left_running_before_it_acts(
          self, manager, worker_host, store, container, volumes, dump, contract):
    run = await self.writer(manager, worker_host, container, volumes, dump, contract)
    worker_host.leave_unit(container.id)
    log = self.commands(worker_host)
    await run()
    assert worker_host.units() == []
    first_stop = next(index for index, command in enumerate(log)
                      if command == stop_unit_command(f"{placement_unit(container.id)}.service"))
    assert first_stop < next(index for index, command in enumerate(log) if self.acts(command))

  @pytest.mark.parametrize("contract", [contract for contract in WRITERS if contract not in ("backup_stopped", "delete")])
  async def test_one_whose_record_cannot_be_written_still_stops_what_earlier_work_left_running_before_it_acts(
          self, manager, worker_host, store, container, volumes, dump, contract):
    run = await self.writer(manager, worker_host, container, volumes, dump, contract)
    worker_host.leave_unit(container.id)
    worker_host.records_fail = True
    log = self.commands(worker_host)
    with pytest.raises(TaskFailed):
      await run()
    assert worker_host.units() == []
    first_stop = next(index for index, command in enumerate(log)
                      if command == stop_unit_command(f"{placement_unit(container.id)}.service"))
    assert first_stop < next((index for index, command in enumerate(log) if self.acts(command)), len(log))

  @pytest.mark.parametrize("contract", WRITERS)
  async def test_one_whose_earlier_work_cannot_be_stopped_runs_nothing_and_leaves_the_container_untouched(
          self, manager, worker_host, store, container, volumes, dump, contract):
    run = await self.writer(manager, worker_host, container, volumes, dump, contract)
    before_runtime, before_record = worker_host.runtime(container), worker_record(container)
    worker_host.leave_unit(container.id)
    worker_host.flag("units-stay")
    log = self.commands(worker_host)
    with pytest.raises(TaskFailed):
      await run()
    assert worker_record(container) == before_record and worker_host.runtime(container) == before_runtime
    assert not any(self.acts(command) for command in log)

  async def test_a_deploy_after_a_live_backup_that_may_still_run_stops_it_first(
          self, manager, worker_host, store, container, dump):
    from services.containers.targets import Containers
    running(container, worker_host)
    await Containers().read(container)
    worker_host.loses = "/backup.sh"
    manager.request_backup(container.application_id, [dump.id])
    await drain(manager)
    assert events(container)[-1][:2] == ("backup_live", "failed")
    assert worker_record(container).operation.phase == "settled"
    worker_host.loses = None
    # The fake worker ends a unit with its connection; this one stands for the backup that kept running.
    worker_host.leave_unit(container.id)
    await Containers().read(container)
    log = self.commands(worker_host)
    manager.request_deploy(container.id)
    await drain(manager)
    assert worker_host.units() == [] and worker_record(container).settled.result == "succeeded"
    first_stop = next(index for index, command in enumerate(log)
                      if command == stop_unit_command(f"{placement_unit(container.id)}.service"))
    assert first_stop < next(index for index, command in enumerate(log) if self.acts(command))


class TestVolumeBackupNotes:
  async def test_stopped_volume_backup_writes_sidecar_and_rolls_back_on_sidecar_failure(
          self, manager, worker_host, store, container, volumes):
    place(container, stopped(container))
    Path(volume_dir(config.WORKER_HOME_DIR, container.id, volumes[0].id)).mkdir(parents=True, exist_ok=True)
    (Path(volume_dir(config.WORKER_HOME_DIR, container.id, volumes[0].id)) / "a.txt").write_text("hello")
    await manager.backup_volumes(container.id, [volumes[0].id], "s1", utcnow().isoformat(), note="Before fix")
    row = Backup.get()
    assert (row.status, row.note) == ("succeeded", "Before fix")
    assert (store.root / metadata_key(row.s3_path)).read_bytes() == (
        b'{"project": "demo", "application": "web", "volume": "data", "worker": "w1", "automatic": false, "method": "files", "note": "Before fix"}')

    store.meta_fails = "WriteDenied"
    with pytest.raises(TaskFailed):
      await manager.backup_volumes(container.id, [volumes[0].id], "s1", utcnow().isoformat(), note="Will fail")
    failed = Backup.select().where(Backup.status == "failed").get()
    assert not (store.root / failed.s3_path).exists()
    assert not (store.root / metadata_key(failed.s3_path)).exists()
    assert worker_record(container) == stopped(container)

  async def test_live_volume_backup_writes_sidecar_and_rolls_back_on_sidecar_failure(
          self, manager, worker_host, store, container, dump):
    running(container, worker_host)
    Path(volume_dir(config.WORKER_HOME_DIR, container.id, dump.id)).mkdir(parents=True, exist_ok=True)
    await manager.backup_volumes(container.id, [dump.id], "s1", utcnow().isoformat(), note="Live dump")
    row = Backup.get()
    assert (row.status, row.note) == ("succeeded", "Live dump")
    assert (row.method, row.size) == ("command", (store.root / row.s3_path).stat().st_size)
    assert (store.root / metadata_key(row.s3_path)).read_bytes() == (
        b'{"project": "demo", "application": "web", "volume": "dump", "worker": "w1", "automatic": false, "method": "command", "note": "Live dump"}')

    store.meta_fails = "WriteDenied"
    with pytest.raises(TaskFailed):
      await manager.backup_volumes(container.id, [dump.id], "s1", utcnow().isoformat(), note="Will fail")
    failed = Backup.select().where(Backup.status == "failed").get()
    assert not (store.root / failed.s3_path).exists()
    assert not (store.root / metadata_key(failed.s3_path)).exists()
    assert worker_record(container).settled.result == "succeeded"

  async def test_manual_volume_backup_keeps_note_out_of_active_and_recorded_params(
          self, manager, worker_host, store, container, volumes, monkeypatch):
    from services.containers.targets import Containers
    place(container, stopped(container))
    await Containers().read(container)
    Path(volume_dir(config.WORKER_HOME_DIR, container.id, volumes[0].id)).mkdir(parents=True, exist_ok=True)
    (Path(volume_dir(config.WORKER_HOME_DIR, container.id, volumes[0].id)) / "a.txt").write_text("hello")
    monkeypatch.setattr(manager.task_queue, "_save", save_tasks)
    manager.request_backup(container.application_id, [volumes[0].id], note="Before fix")
    queued = manager.task_queue.snapshot()["queued"]
    assert len(queued) == 1 and "note" not in queued[0]["params"]
    await drain(manager)
    row = Backup.get()
    assert (row.status, row.note) == ("succeeded", "Before fix")
    assert (store.root / metadata_key(row.s3_path)).read_bytes() == (
        b'{"project": "demo", "application": "web", "volume": "data", "worker": "w1", "automatic": false, "method": "files", "note": "Before fix"}')
    recorded = Task.select().where(Task.name == "backup").get()
    assert "note" not in recorded.params


class TestWorkerScriptContainment:
  @pytest.mark.parametrize("name", ["backup.sh", "restore_stage.sh", "restore_apply.sh"])
  def test_worker_scripts_pass_sh_syntax_check(self, name):
    script = config.TEMPLATES_DIR / "worker" / "application" / name
    result = subprocess.run(["sh", "-n", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr

  def _wait_file(self, path: Path, timeout: float = 5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
      if path.exists() and path.read_text().strip():
        return path.read_text().strip()
      time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {path}")

  def test_backup_script_kills_leftover_and_active_command_and_deletes_run_dir_on_sigterm(self, worker_host, tmp_path):
    container_id, volume_id = new_id(), new_id()
    runtime = runtime_name(container_id)
    (worker_host.state / f"runtime-{runtime}").write_text("running|d0\n")
    placement = tmp_path / "placement"
    (placement / "volumes" / volume_id).mkdir(parents=True)
    run_dir = tmp_path / "run-backup"
    run_dir.mkdir()
    started = tmp_path / "started"
    listed = worker_host.state / f"processes-{runtime}"
    leftover = subprocess.Popen(["sleep", "300"], env={**os.environ, "SAGE_VOLUME_COMMAND": "1"})
    other = subprocess.Popen(["sleep", "300"])
    script_proc = None
    try:
      listed.write_text(f"{leftover.pid}\n{other.pid}\n")
      command = f"echo $$ >> {listed}\necho $$ > {started}\nexec sleep 300"
      rendered = fill((config.TEMPLATES_DIR / "worker/application/backup.sh").read_text(), {
          "RUN_DIR": str(run_dir), "PLACEMENT_DIR": str(placement), "VOLUME_ID": volume_id,
          "ARCHIVE_NAME": "arc", "ARCHIVE_KEY": "secret", "UPLOAD_URL": str(tmp_path / "out.enc"),
          "RUNTIME_NAME": runtime,
      }).replace("${BACKUP_COMMAND}", command)
      script = run_dir / "backup.sh"
      script.write_text(rendered)
      script.chmod(0o700)
      script_proc = subprocess.Popen([str(script)], env=worker_host.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
      active_pid = int(self._wait_file(started))
      assert leftover.wait(timeout=5) == -9
      assert other.poll() is None
      script_proc.send_signal(signal.SIGTERM)
      assert script_proc.wait(timeout=5) != 0
      assert gone(active_pid)
      assert not run_dir.exists()
      assert other.poll() is None
    finally:
      for proc in (leftover, other, script_proc):
        if proc is not None and proc.poll() is None:
          proc.kill()
          proc.wait()

  @pytest.mark.parametrize("stops_at", ["the incident", "the first file"])
  def test_the_restore_leaves_its_incident_before_it_removes_the_first_file_or_removes_none(self, worker_host, tmp_path, stops_at):
    volume_id, placement, run_dir = new_id(), tmp_path / "placement", tmp_path / "run-restore"
    volume = placement / "volumes" / volume_id
    volume.mkdir(parents=True)
    (volume / "db.sql").write_text("old")
    (run_dir / "unpacked" / volume_id).mkdir(parents=True)
    (tmp_path / "failing").mkdir()
    failing = tmp_path / "failing" / ("mv" if stops_at == "the incident" else "find")
    failing.write_text("#!/bin/sh\nexit 1\n")
    failing.chmod(0o700)
    incident = placement / "restore_incomplete"
    script = run_dir / "restore_apply.sh"
    script.write_text(fill((config.TEMPLATES_DIR / "worker/application/restore_apply.sh").read_text(), {
        "RUN_DIR": str(run_dir), "PLACEMENT_DIR": str(placement), "ARCHIVED_VOLUME_ID": volume_id, "VOLUME_ID": volume_id,
        "RUNTIME_NAME": "none", "INCIDENT": "r1", "INCIDENT_PATH": str(incident), "RESTORE_COMMAND": ""}))
    script.chmod(0o700)
    env = {**worker_host.env, "PATH": f"{failing.parent}:{worker_host.env['PATH']}"}
    assert subprocess.run([str(script)], env=env, capture_output=True).returncode != 0
    assert (volume / "db.sql").read_text() == "old" and not run_dir.exists()
    assert incident.exists() == (stops_at == "the first file")

  def test_restore_apply_script_kills_leftover_and_active_command_and_deletes_run_dir_on_sigterm(self, worker_host, tmp_path):
    container_id, volume_id = new_id(), new_id()
    runtime = runtime_name(container_id)
    (worker_host.state / f"runtime-{runtime}").write_text("running|d0\n")
    placement = tmp_path / "placement"
    (placement / "volumes" / volume_id).mkdir(parents=True)
    run_dir = tmp_path / "run-restore"
    source = run_dir / "unpacked" / volume_id
    source.mkdir(parents=True)
    (source / "db.sql").write_text("restored")
    started = tmp_path / "started"
    listed = worker_host.state / f"processes-{runtime}"
    leftover = subprocess.Popen(["sleep", "300"], env={**os.environ, "SAGE_VOLUME_COMMAND": "1"})
    other = subprocess.Popen(["sleep", "300"])
    script_proc = None
    try:
      listed.write_text(f"{leftover.pid}\n{other.pid}\n")
      command = f"echo $$ >> {listed}\necho $$ > {started}\nexec sleep 300"
      rendered = fill((config.TEMPLATES_DIR / "worker/application/restore_apply.sh").read_text(), {
          "RUN_DIR": str(run_dir), "PLACEMENT_DIR": str(placement), "ARCHIVED_VOLUME_ID": volume_id,
          "VOLUME_ID": volume_id, "RUNTIME_NAME": runtime, "INCIDENT": "r1", "INCIDENT_PATH": str(placement / "restore_incomplete"),
      }).replace("${RESTORE_COMMAND}", command)
      script = run_dir / "restore_apply.sh"
      script.write_text(rendered)
      script.chmod(0o700)
      script_proc = subprocess.Popen([str(script)], env=worker_host.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
      active_pid = int(self._wait_file(started))
      assert leftover.wait(timeout=5) == -9
      assert other.poll() is None
      script_proc.send_signal(signal.SIGTERM)
      assert script_proc.wait(timeout=5) != 0
      assert gone(active_pid)
      assert not run_dir.exists()
      assert other.poll() is None
    finally:
      for proc in (leftover, other, script_proc):
        if proc is not None and proc.poll() is None:
          proc.kill()
          proc.wait()

  @pytest.mark.parametrize("script_name", ["backup.sh", "restore_apply.sh"])
  def test_surviving_volume_command_fails_with_message_and_still_deletes_run_dir(
          self, worker_host, tmp_path, script_name):
    container_id, volume_id = new_id(), new_id()
    runtime = runtime_name(container_id)
    (worker_host.state / f"runtime-{runtime}").write_text("running|d0\n")
    placement = tmp_path / "placement"
    (placement / "volumes" / volume_id).mkdir(parents=True)
    run_dir = tmp_path / f"run-{script_name}"
    run_dir.mkdir()
    listed = worker_host.state / f"processes-{runtime}"
    stubborn = subprocess.Popen(["sleep", "300"], env={**os.environ, "SAGE_VOLUME_COMMAND": "1"})
    try:
      listed.write_text(f"{stubborn.pid}\n")
      if script_name == "backup.sh":
        rendered = fill((config.TEMPLATES_DIR / "worker/application/backup.sh").read_text(), {
            "RUN_DIR": str(run_dir), "PLACEMENT_DIR": str(placement), "VOLUME_ID": volume_id,
            "ARCHIVE_NAME": "arc", "ARCHIVE_KEY": "secret", "UPLOAD_URL": str(tmp_path / "out.enc"),
            "RUNTIME_NAME": runtime,
        }).replace("${BACKUP_COMMAND}", "echo should-not-run")
      else:
        source = run_dir / "unpacked" / volume_id
        source.mkdir(parents=True)
        (source / "db.sql").write_text("restored")
        rendered = fill((config.TEMPLATES_DIR / "worker/application/restore_apply.sh").read_text(), {
            "RUN_DIR": str(run_dir), "PLACEMENT_DIR": str(placement), "ARCHIVED_VOLUME_ID": volume_id,
            "VOLUME_ID": volume_id, "RUNTIME_NAME": runtime, "INCIDENT": "r1", "INCIDENT_PATH": str(placement / "restore_incomplete"),
        }).replace("${RESTORE_COMMAND}", "echo should-not-run")
      # Simulate a process stuck in uninterruptible I/O that survives SIGKILL, without waiting real seconds.
      rendered = rendered.replace("set -eu\n", "set -eu\nkill() { return 0; }\nsleep() { return 0; }\n", 1)
      script = run_dir / script_name
      script.write_text(rendered)
      script.chmod(0o700)
      result = subprocess.run([str(script)], env=worker_host.env, capture_output=True, text=True, timeout=5)
      assert result.returncode == 1
      assert "Earlier volume command could not be stopped" in result.stderr
      assert not run_dir.exists()
      assert not (placement / "volumes" / volume_id / "db.sql").exists()
    finally:
      if stubborn.poll() is None:
        stubborn.kill()
        stubborn.wait()

  def test_sigterm_deletes_run_dir_even_when_active_command_survives_kill(self, worker_host, tmp_path):
    container_id, volume_id = new_id(), new_id()
    runtime = runtime_name(container_id)
    (worker_host.state / f"runtime-{runtime}").write_text("running|d0\n")
    placement = tmp_path / "placement"
    (placement / "volumes" / volume_id).mkdir(parents=True)
    run_dir = tmp_path / "run-backup-stubborn"
    run_dir.mkdir()
    started = tmp_path / "started"
    listed = worker_host.state / f"processes-{runtime}"
    listed.write_text("")
    script_proc = None
    active_pid = None
    try:
      command = f"echo $$ >> {listed}\necho $$ > {started}\nexec sleep 300"
      rendered = fill((config.TEMPLATES_DIR / "worker/application/backup.sh").read_text(), {
          "RUN_DIR": str(run_dir), "PLACEMENT_DIR": str(placement), "VOLUME_ID": volume_id,
          "ARCHIVE_NAME": "arc", "ARCHIVE_KEY": "secret", "UPLOAD_URL": str(tmp_path / "out.enc"),
          "RUNTIME_NAME": runtime,
      }).replace("${BACKUP_COMMAND}", command)
      rendered = rendered.replace("set -eu\n", "set -eu\nkill() { return 0; }\nsleep() { return 0; }\n", 1)
      script = run_dir / "backup.sh"
      script.write_text(rendered)
      script.chmod(0o700)
      script_proc = subprocess.Popen([str(script)], env=worker_host.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
      active_pid = int(self._wait_file(started))
      script_proc.send_signal(signal.SIGTERM)
      assert script_proc.wait(timeout=5) != 0
      assert not run_dir.exists()
    finally:
      if script_proc is not None and script_proc.poll() is None:
        script_proc.kill()
        script_proc.wait()
      if active_pid is not None:
        try:
          os.kill(active_pid, signal.SIGKILL)
        except ProcessLookupError:
          pass

  def test_double_sigterm_still_completes_backup_script_cleanup(self, worker_host, tmp_path):
    container_id, volume_id = new_id(), new_id()
    runtime = runtime_name(container_id)
    (worker_host.state / f"runtime-{runtime}").write_text("running|d0\n")
    placement = tmp_path / "placement"
    (placement / "volumes" / volume_id).mkdir(parents=True)
    run_dir = tmp_path / "run-backup-double-term"
    run_dir.mkdir()
    started = tmp_path / "started"
    in_cleanup = tmp_path / "in-cleanup"
    listed = worker_host.state / f"processes-{runtime}"
    listed.write_text("")
    script_proc = None
    active_pid = None
    try:
      command = f"echo $$ >> {listed}\necho $$ > {started}\nexec sleep 300"
      rendered = fill((config.TEMPLATES_DIR / "worker/application/backup.sh").read_text(), {
          "RUN_DIR": str(run_dir), "PLACEMENT_DIR": str(placement), "VOLUME_ID": volume_id,
          "ARCHIVE_NAME": "arc", "ARCHIVE_KEY": "secret", "UPLOAD_URL": str(tmp_path / "out.enc"),
          "RUNTIME_NAME": runtime,
      }).replace("${BACKUP_COMMAND}", command)
      # Pause inside cleanup so a second SIGTERM reliably lands mid-cleanup (as systemd + timeout deliver).
      rendered = rendered.replace("cleanup() {\n", f"cleanup() {{\n  echo yes > {in_cleanup}\n  sleep 0.2\n", 1)
      script = run_dir / "backup.sh"
      script.write_text(rendered)
      script.chmod(0o700)
      script_proc = subprocess.Popen([str(script)], env=worker_host.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
      active_pid = int(self._wait_file(started))
      script_proc.send_signal(signal.SIGTERM)
      self._wait_file(in_cleanup)
      script_proc.send_signal(signal.SIGTERM)
      assert script_proc.wait(timeout=5) != 0
      assert gone(active_pid)
      assert not run_dir.exists()
    finally:
      if script_proc is not None and script_proc.poll() is None:
        script_proc.kill()
        script_proc.wait()
      if active_pid is not None:
        try:
          os.kill(active_pid, signal.SIGKILL)
        except ProcessLookupError:
          pass
