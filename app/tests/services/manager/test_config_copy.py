"""The copy of the platform's configuration on each worker, a phase of its control pass, against real shells and files."""
import stat
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest

import config
from services.backups.decisions import platform_restore_refusal
from services.backups.keys import is_automatic, taken_at
from services.db import migrations
from services.db.database import Database
from services.db.models import Notification, Worker
from services.manager.workers import WorkersMixin
from services.tailscale import Tailscale
from services.updates import UpdateSource
from services.workers.state import ConfigCopy, Workers
from utils.archive import decrypt_file
from utils.executor import active_executor

pytestmark = pytest.mark.usefixtures("thread_connections")


class Hosts:
  """A worker for each hostname, with a home of its own in place of `WORKER_HOME_DIR`."""

  def __init__(self, root):
    self.root, self.written, self.fails = root, [], None

  def folder(self, hostname) -> Path:
    return self.root / hostname / "backup"

  def copies(self, hostname) -> list[Path]:
    return sorted(self.folder(hostname).iterdir()) if self.folder(hostname).exists() else []

  async def exec_command(self, hostname, command, timeout=300, unit=None, listing=False):
    if self.fails and self.fails in command:
      raise Exception("exit code 1")
    (self.root / hostname).mkdir(exist_ok=True)
    ran = subprocess.run(["sh", "-c", command.replace(config.WORKER_HOME_DIR, str(self.root / hostname))],
                         capture_output=True, text=True, check=True)
    return 0, ran.stdout.splitlines()

  async def sync_file(self, hostname, src, dst, keys=None, formatter=None, timeout=120, mode=0o644):
    if self.fails == "write":
      raise Exception("No space left on device")
    path = Path(dst.replace(config.WORKER_HOME_DIR, str(self.root / hostname)))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(Path(src).read_bytes())
    path.chmod(mode)
    self.written.append((hostname, path.name))


class Manager(WorkersMixin):
  def __init__(self):
    self.checks = 0

  def check_worker_state(self):
    self.checks += 1

  async def _attach_traefik(self, hostname):
    return {}, None

  async def _sync_worker_certificates(self, hostname, force=False, revisions=None):
    return None

  async def _sync_worker_routes(self, hostname, subnets, force=False):
    return [], []

  async def _sync_worker_discovery(self, hostname, force=False):
    return "discovery: it failed"


@pytest.fixture
def hosts(register, tmp_path):
  return register(Tailscale, Hosts(tmp_path))


@pytest.fixture
def manager(worker, hosts):
  pool = ThreadPoolExecutor(max_workers=1)
  token = active_executor.set(pool)
  yield Manager()
  active_executor.reset(token)
  pool.shutdown()


async def test_the_pass_writes_what_a_platform_backup_holds_whatever_failed_before_it(manager, hosts, tmp_path):
  assert await manager._reconcile_worker_control("w1") == (["discovery: it failed"], [])
  [copy] = hosts.copies("w1")
  assert stat.S_IMODE(copy.stat().st_mode) == 0o600
  Database().snapshot(tmp_path / "now.db")
  decrypt_file(copy, tmp_path / "copy.db")
  assert Database.digest(tmp_path / "copy.db") == Database.digest(tmp_path / "now.db")


async def test_its_name_says_when_it_was_taken_and_whether_this_release_can_restore_it(manager, hosts, clock):
  await manager._sync_config_copy("w1")
  [copy] = hosts.copies("w1")
  assert taken_at(copy.name) == "2026-01-01 12:00 UTC" and is_automatic(copy.name)
  assert platform_restore_refusal(copy.name, len(migrations.STEPS)) is None
  assert platform_restore_refusal(copy.name, len(migrations.STEPS) - 1) is not None


async def test_it_is_written_again_only_when_the_configuration_changed_and_replaces_the_one_before(manager, hosts, clock):
  await manager._sync_config_copy("w1")
  clock.advance(timedelta(minutes=2))
  Notification.create(content="Deployed.")
  await manager._sync_config_copy("w1")
  assert len(hosts.written) == 1
  Worker.update(subdomain="blue").execute()
  await manager._sync_config_copy("w1")
  [copy] = hosts.copies("w1")
  assert len(hosts.written) == 2 and copy.name == hosts.written[1][1] != hosts.written[0][1]


async def test_each_worker_has_its_own_and_one_that_lost_it_gets_it_again(manager, hosts):
  for hostname in ("w1", "w2"):
    await manager._sync_config_copy(hostname)
  hosts.copies("w1")[0].unlink()
  for hostname in ("w1", "w2"):
    await manager._sync_config_copy(hostname)
  assert [hostname for hostname, _ in hosts.written] == ["w1", "w2", "w1"]


@pytest.mark.parametrize("fails, why", [("write", "No space left on device"), ("find .", "exit code 1")])
async def test_one_that_cannot_be_written_or_looked_for_is_told_and_leaves_the_one_before(manager, hosts, fails, why):
  await manager._sync_config_copy("w1")
  before = hosts.copies("w1")
  Worker.update(subdomain="blue").execute()
  hosts.fails = fails
  assert await manager._sync_config_copy("w1") == f"platform backup: {why}"
  assert hosts.copies("w1") == before


async def test_a_worker_slow_to_answer_does_not_make_its_older_copy_the_newest(manager, hosts, clock, monkeypatch):
  run = hosts.exec_command

  async def slow(hostname, command, **options):
    if hostname == "w1" and "find ." in command:
      clock.advance(timedelta(seconds=5))
      Worker.update(subdomain="blue").execute()
      await manager._sync_config_copy("w2")
      clock.advance(timedelta(seconds=5))
    return await run(hostname, command, **options)

  monkeypatch.setattr(hosts, "exec_command", slow)
  await manager._sync_config_copy("w1")
  [older], [newer] = hosts.copies("w1"), hosts.copies("w2")
  assert older.name < newer.name


async def test_the_one_before_goes_only_once_the_new_one_is_on_the_disk(manager, hosts, monkeypatch):
  await manager._sync_config_copy("w1")
  [before] = hosts.copies("w1")
  Worker.update(subdomain="blue").execute()
  run = hosts.exec_command
  monkeypatch.setattr(hosts, "exec_command", lambda hostname, command, **options: run(hostname, command.replace("sync ", "false "), **options))
  for _ in range(2):
    assert await manager._sync_config_copy("w1") is not None
    assert before in hosts.copies("w1")
  monkeypatch.setattr(hosts, "exec_command", run)
  await manager._sync_config_copy("w1")
  assert len(hosts.written) == 2 and [copy.name for copy in hosts.copies("w1")] == [hosts.written[1][1]]


async def test_an_empty_one_is_written_again(manager, hosts, clock):
  await manager._sync_config_copy("w1")
  hosts.copies("w1")[0].write_bytes(b"")
  clock.advance(timedelta(minutes=2))
  await manager._sync_config_copy("w1")
  [copy] = hosts.copies("w1")
  assert copy.stat().st_size and len(hosts.written) == 2


async def test_one_whose_name_sage_does_not_read_is_replaced_though_it_names_the_same_content(manager, hosts, clock):
  await manager._sync_config_copy("w1")
  [copy] = hosts.copies("w1")
  copy.rename(copy.with_name(f"{copy.name}.old"))
  clock.advance(timedelta(minutes=2))
  await manager._sync_config_copy("w1")
  [written] = hosts.copies("w1")
  assert len(hosts.written) == 2 and written.name == hosts.written[1][1]
  assert Workers().config_copy("w1") == ConfigCopy(clock.current.replace(microsecond=0))


async def test_the_workers_page_is_told_what_is_there_only_when_that_differs(manager, hosts, clock, signals):
  def told():
    return signals.count((UpdateSource.WORKER_ENTRY, "w1"))

  taken = clock.current.replace(microsecond=0)
  await manager._sync_config_copy("w1")
  assert Workers().config_copy("w1") == ConfigCopy(taken) and told() == 1
  clock.advance(timedelta(minutes=2))
  await manager._sync_config_copy("w1")
  assert Workers().config_copy("w1") == ConfigCopy(taken) and told() == 1
  Worker.update(subdomain="blue").execute()
  for hosts.fails, why in (("write", "No space left on device"), ("find .", "exit code 1")):
    await manager._sync_config_copy("w1")
    assert Workers().config_copy("w1") == ConfigCopy(taken, why)
  hosts.fails = None
  await manager._sync_config_copy("w1")
  assert Workers().config_copy("w1") == ConfigCopy(clock.current.replace(microsecond=0)) and told() == 4


async def test_a_copy_that_is_gone_is_not_shown_as_there(manager, hosts):
  await manager._sync_config_copy("w1")
  hosts.copies("w1")[0].unlink()
  hosts.fails = "write"
  await manager._sync_config_copy("w1")
  assert Workers().config_copy("w1") == ConfigCopy(None, "No space left on device")
