import asyncio
import logging
import posixpath
import shlex
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import asyncssh
import pytest

import config
from services import tailscale as tailscale_module
from services.tailscale import CommandError, Machine, Mismatch, NotOwned, Tailscale, next_online, owner_check, ping_path, unclaimed
from services.workers.rendering import NOT_OWNED, NOT_OWNED_STATUS, owner_check_command
from utils.cancel import CancelToken, TaskCancelled, cancel_token
from utils.executor import active_executor

HOST = "worker-1"


class FakeProcess:
  """What `create_session` returns: `lines` come out of `stdout` one by one, then it waits for
  `gate` (when given) before it ends, or raises `error`. A `status` of None is a channel closed
  before the worker said how the command ended."""

  def __init__(self, lines=(), status=0, gate=None, error=None):
    self.lines = list(lines)
    self.status = status
    self.gate = gate
    self.error = error
    self.closed = False
    self.stdout = self._stream()

  async def _stream(self):
    for line in self.lines:
      yield line
    if self.gate is not None:
      await self.gate.wait()
    if self.error is not None:
      raise self.error

  async def redirect(self, *, stderr):
    assert stderr == asyncssh.STDOUT

  async def wait(self):
    return SimpleNamespace(exit_status=self.status, returncode=self.status)

  def close(self):
    self.closed = True


class FakeConn:
  """A pooled connection. An event stalls channel open and a callback controls execution acknowledgement."""

  def __init__(self, *outcomes, closed=False):
    self.outcomes = list(outcomes)
    self.calls = []
    self.closed = closed

  def is_closed(self):
    return self.closed

  def close(self):
    self.closed = True

  async def wait_closed(self):
    pass

  async def create_session(self, factory, command, **kwargs):
    self.calls.append((command, kwargs))
    outcome = self.outcomes.pop(0)
    if isinstance(outcome, Exception):
      raise outcome
    if isinstance(outcome, asyncio.Event):
      await outcome.wait()
    if callable(outcome):
      return await outcome(factory)
    return None, outcome


@pytest.fixture(autouse=True)
def without_owner_check(monkeypatch):
  """`TestOwnerCheck` covers what runs ahead of every command and upload."""
  monkeypatch.setattr(tailscale_module, "owner_check", lambda hostname: None)


@pytest.fixture
def tailscale(monkeypatch):
  service = Tailscale()
  service.evicted = []

  async def evict(hostname, conn=None):
    service.evicted.append(hostname)

  monkeypatch.setattr(service, "_evict", evict)
  return service


@pytest.fixture
def pool(monkeypatch):
  async def refused(*args, **options):
    raise OSError("no route")

  monkeypatch.setattr(asyncssh, "connect", refused)
  service = Tailscale()
  service._ssh[HOST], service._machines[HOST] = "reachable", Machine("100.64.0.2", "node-1")
  return service


def use(tailscale, *conns):
  """The pool hands out these connections in turn."""
  pending = list(conns)

  async def get_conn(hostname):
    return pending.pop(0)

  tailscale._get_conn = get_conn


async def run(tailscale, outcome, command="docker ps", **kwargs):
  conn = FakeConn(outcome)
  use(tailscale, conn)
  return conn, await tailscale.exec_command(HOST, command, **kwargs)


async def test_the_command_runs_as_an_ephemeral_unit_under_timeout_through_the_sessions_shell(tailscale):
  command = """echo 'a "b"' && echo $(date) | tr a-z A-Z"""
  conn = FakeConn(FakeProcess(), FakeProcess())
  use(tailscale, conn, conn)
  await tailscale.exec_command(HOST, command, timeout=120)
  await tailscale.exec_command(HOST, command, timeout=120)

  (first, kwargs), (second, _) = conn.calls
  parts = shlex.split(first)
  runtime_max = 120 + config.COMMAND_KILL_AFTER_SECONDS + 5
  assert parts[:5] == ["systemd-run", "--quiet", "--wait", "--pipe", "--collect"]
  assert parts[6:] == [
      "-E", "HOME", "-p", f"TimeoutStopSec={config.COMMAND_KILL_AFTER_SECONDS}", "-p", f"RuntimeMaxSec={runtime_max}",
      "timeout", "-k", str(config.COMMAND_KILL_AFTER_SECONDS), "120", "${SHELL:-/bin/sh}", "-c",
      command.replace("$", "$$")]
  assert unit_of(first).startswith("sage-cmd-") and unit_of(first) != unit_of(second)
  assert kwargs == {"errors": "replace"}


async def test_the_default_deadline_is_five_minutes(tailscale):
  conn, _ = await run(tailscale, FakeProcess())

  parts = shlex.split(conn.calls[0][0])
  assert parts[parts.index("timeout") + 3] == "300"


@pytest.mark.parametrize("timeout", [0, -5])
async def test_a_deadline_that_is_not_positive_is_refused(tailscale, timeout):
  # `timeout 0` runs the command with no deadline
  use(tailscale, FakeConn())
  with pytest.raises(ValueError, match="positive"):
    await tailscale.exec_command(HOST, "docker ps", timeout=timeout)


async def test_it_returns_the_exit_status_and_the_output_lines(tailscale):
  _, result = await run(tailscale, FakeProcess(["first\n", "second\n", "last"]))

  assert result == (0, ["first", "second", "last"])


async def test_an_empty_line_in_the_output_is_kept(tailscale):
  _, (_, lines) = await run(tailscale, FakeProcess(["a\n", "\n", "b\n"]))

  assert lines == ["a", "", "b"]


async def test_carriage_returns_split_a_line_and_the_client_version_warning_is_dropped(tailscale):
  _, (_, lines) = await run(tailscale, FakeProcess(
      ["step 1\rstep 2\r\n", "Warning: client version 1.2 is older than the server\n", "done\n"]))

  assert lines == ["step 1", "step 2", "done"]


async def test_each_line_is_logged_when_it_arrives_not_when_the_command_ends(tailscale, caplog):
  gate = asyncio.Event()
  conn = FakeConn(FakeProcess(["building\n"], gate=gate))
  use(tailscale, conn)

  with caplog.at_level(logging.INFO, logger="services.tailscale"):
    task = asyncio.create_task(tailscale.exec_command(HOST, "docker compose up"))
    for _ in range(20):
      await asyncio.sleep(0)
    assert f"[{HOST}] building" in caplog.text
    assert not task.done()

    gate.set()
    assert await task == (0, ["building"])


async def test_a_command_logs_itself_and_its_output_and_nothing_once_it_succeeds(tailscale, caplog):
  with caplog.at_level(logging.INFO, logger="services.tailscale"):
    await run(tailscale, FakeProcess(["pulled\n", "started\n"]), "docker compose up")

  assert caplog.messages == [f"Executing command on {HOST}: docker compose up", f"[{HOST}] pulled", f"[{HOST}] started"]


async def test_a_listing_logs_itself_but_not_its_output_which_it_returns(tailscale, caplog):
  with caplog.at_level(logging.INFO, logger="services.tailscale"):
    _, result = await run(tailscale, FakeProcess(["domain-a.yml\n", "domain-b.yml\n"]), "ls", listing=True)

  assert caplog.messages == [f"Executing command on {HOST}: ls"]
  assert result == (0, ["domain-a.yml", "domain-b.yml"])


async def test_a_failing_listing_raises_with_the_tail_of_its_output(tailscale):
  with pytest.raises(CommandError, match="no such file"):
    await run(tailscale, FakeProcess(["ls: no such file\n"], status=2), "ls", listing=True)


async def test_a_failing_command_raises_with_the_tail_of_its_output(tailscale):
  lines = [f"line {number}\n" for number in range(1, 16)]

  with pytest.raises(Exception) as raised:
    await run(tailscale, FakeProcess(lines, status=3))

  message = str(raised.value)
  assert "exit code 3" in message
  assert "line 15" in message and "line 6" in message
  assert "line 5" not in message


@pytest.mark.parametrize("status, transient", [(75, True), (1, False), (2, False)])
async def test_only_a_command_exiting_with_a_temporary_failure_is_transient(tailscale, status, transient):
  with pytest.raises(CommandError) as raised:
    await run(tailscale, FakeProcess(status=status))

  assert raised.value.transient is transient


async def test_a_failing_command_without_output_names_only_the_exit_code(tailscale):
  with pytest.raises(Exception) as raised:
    await run(tailscale, FakeProcess(status=1))

  assert str(raised.value) == f"Error executing command on {HOST}: exit code 1"


@pytest.mark.parametrize("status", [124, 137])
async def test_the_exit_status_timeout_gives_at_the_deadline_is_a_timeout(tailscale, monkeypatch, status):
  clock = iter([100.0, 100.0 + 60])
  monkeypatch.setattr(tailscale_module, "time", SimpleNamespace(monotonic=lambda: next(clock)))

  with pytest.raises(Exception, match=f"Command on {HOST} timed out after 60s: docker ps"):
    await run(tailscale, FakeProcess(status=status), timeout=60)


async def test_exit_124_long_before_the_deadline_is_the_commands_own_failure(tailscale):
  with pytest.raises(Exception, match="exit code 124"):
    await run(tailscale, FakeProcess(status=124), timeout=300)


async def test_a_worker_that_answers_nothing_is_given_up_on_after_the_grace_and_the_connection_kept(tailscale, monkeypatch):
  monkeypatch.setattr(config, "COMMAND_WAIT_GRACE_SECONDS", 0)
  process = FakeProcess(["working\n"], gate=asyncio.Event())
  conn = FakeConn(process, FakeProcess())
  use(tailscale, conn, conn)

  with pytest.raises(Exception, match=f"Command on {HOST} timed out after 0.05s: docker ps"):
    async with asyncio.timeout(2):  # the configured grace applies, not the default one
      await tailscale.exec_command(HOST, "docker ps", timeout=0.05)

  assert tailscale.evicted == []
  assert process.closed
  assert f"systemctl stop {unit_of(conn.calls[0][0])}.service 2>/dev/null;" in conn.calls[1][0]


async def test_an_ssh_error_that_is_not_a_lost_connection_ends_only_the_command(tailscale):
  process = FakeProcess(["started\n"], error=asyncssh.Error(2, "channel failure"))
  conn = FakeConn(process, FakeProcess())
  use(tailscale, conn, conn)

  with pytest.raises(CommandError, match=f"Error executing command on {HOST}: channel failure"):
    await tailscale.exec_command(HOST, "docker ps")

  assert tailscale.evicted == []
  assert process.closed


async def test_the_manager_waits_past_the_deadline_for_the_workers_own_answer(tailscale, monkeypatch):
  monkeypatch.setattr(config, "COMMAND_WAIT_GRACE_SECONDS", 2)
  gate = asyncio.Event()
  asyncio.get_running_loop().call_later(0.2, gate.set)
  conn = FakeConn(FakeProcess(["done\n"], gate=gate))
  use(tailscale, conn)

  assert await tailscale.exec_command(HOST, "docker ps", timeout=0.05) == (0, ["done"])


async def test_a_connection_lost_while_the_command_runs_is_not_retried(tailscale):
  process = FakeProcess(["started\n"], error=asyncssh.ConnectionLost("gone"))
  lost = FakeConn(process)
  stopping = FakeConn(FakeProcess())
  use(tailscale, lost, stopping)

  with pytest.raises(Exception, match=f"Error executing command on {HOST}: gone"):
    await tailscale.exec_command(HOST, "docker compose up")

  assert len(lost.calls) == 1
  assert len(stopping.calls) == 1
  assert f"systemctl stop {unit_of(lost.calls[0][0])}.service 2>/dev/null;" in stopping.calls[0][0]
  assert tailscale.evicted == [HOST]
  assert process.closed


def unit_of(sent):
  return next(token.removeprefix("--unit=") for token in shlex.split(sent) if token.startswith("--unit="))


async def test_a_tracked_command_runs_in_its_deterministic_slot_unit_clearing_failed_state(tailscale):
  conn = FakeConn(FakeProcess(), FakeProcess())
  use(tailscale, conn, conn)
  await tailscale.exec_command(HOST, "docker compose up", timeout=120, unit="sage-container-c1")
  await tailscale.exec_command(HOST, "docker compose up", timeout=120, unit="sage-container-c1")

  first, second = (sent for sent, _ in conn.calls)
  prefix = "systemctl reset-failed sage-container-c1.service 2>/dev/null || true; "
  assert first.startswith(prefix) and second == first
  parts = shlex.split(first.removeprefix(prefix))
  runtime_max = 120 + config.COMMAND_KILL_AFTER_SECONDS + 5
  assert parts == [
      "systemd-run", "--quiet", "--wait", "--pipe", "--collect", "--unit=sage-container-c1",
      "-E", "HOME", "-p", f"TimeoutStopSec={config.COMMAND_KILL_AFTER_SECONDS}", "-p", f"RuntimeMaxSec={runtime_max}",
      "timeout", "-k", str(config.COMMAND_KILL_AFTER_SECONDS), "120", "${SHELL:-/bin/sh}", "-c", "docker compose up"]
  assert unit_of(first) == "sage-container-c1"


async def test_stop_unit_and_stop_worker_units_run_raw_without_systemd_run(tailscale, caplog):
  conn = FakeConn(FakeProcess(), FakeProcess(["sage-container-c1.service loaded active running\n"]), FakeProcess())
  use(tailscale, conn, conn, conn)
  with caplog.at_level(logging.INFO, logger="services.tailscale"):
    await tailscale.stop_unit(HOST, "sage-container-c1")
    assert caplog.messages == []
    await tailscale.stop_worker_units(HOST)
    await tailscale.stop_workload_units(HOST)

  assert caplog.messages == [f"Stopped running unit(s) on {HOST}: sage-container-c1.service."]
  (one, _), (all_units, _), (workload_units, _) = conn.calls
  assert "systemd-run" not in one and "systemd-run" not in all_units and "systemd-run" not in workload_units
  assert ("systemctl stop sage-container-c1.service 2>/dev/null; "
          "systemctl reset-failed sage-container-c1.service 2>/dev/null || true;") in shlex.split(one)[-1]
  assert ("systemctl stop sage-worker.service 2>/dev/null; systemctl stop sage-prune.service 2>/dev/null; "
          "systemctl stop sage-build.service 2>/dev/null; "
          "systemctl stop 'sage-container-*.service' 2>/dev/null;") in shlex.split(all_units)[-1]
  workload_cmd = shlex.split(workload_units)[-1]
  assert ("systemctl stop sage-prune.service 2>/dev/null; systemctl stop sage-build.service 2>/dev/null; "
          "systemctl stop 'sage-container-*.service' 2>/dev/null;") in workload_cmd
  assert "sage-worker.service" not in workload_cmd
  assert "$$" not in one and "$$" not in all_units and "$$" not in workload_units


async def test_exec_command_escapes_dollar_signs_for_systemd_run(tailscale):
  conn = FakeConn(FakeProcess(), FakeProcess())
  use(tailscale, conn, conn)
  command = 'parent=${dir%/*}; echo "${code:-000} $parent $$"'
  await tailscale.exec_command(HOST, command, timeout=30)
  await tailscale.exec_command(HOST, command, timeout=30, unit="sage-worker")

  (ephemeral, _), (slotted, _) = conn.calls
  escaped = 'parent=$${dir%/*}; echo "$${code:-000} $$parent $$$$"'
  assert shlex.split(ephemeral)[-1] == escaped
  prefix = "systemctl reset-failed sage-worker.service 2>/dev/null || true; "
  assert shlex.split(slotted.removeprefix(prefix))[-1] == escaped


async def test_a_tracked_command_whose_connection_is_lost_is_stopped_and_fails_transiently(tailscale):
  lost = FakeConn(FakeProcess(["started\n"], error=asyncssh.ConnectionLost("gone")))
  fresh = FakeConn(FakeProcess())
  use(tailscale, lost, fresh)

  with pytest.raises(CommandError, match=f"Error executing command on {HOST}: gone") as raised:
    await tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1")

  [(stop, _)] = fresh.calls
  assert f"systemctl stop {unit_of(lost.calls[0][0])}.service 2>/dev/null;" in stop
  assert raised.value.transient is True


@pytest.mark.parametrize("stop", [FakeProcess(status=1), OSError("no route")], ids=["still active", "unreachable"])
async def test_a_tracked_command_whose_stop_is_not_confirmed_says_so_and_is_not_transient(tailscale, stop):
  use(tailscale, FakeConn(FakeProcess(error=asyncssh.ConnectionLost("gone"))), FakeConn(stop))

  with pytest.raises(CommandError, match="It may still be running") as raised:
    await tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1")

  assert raised.value.transient is False


@pytest.mark.parametrize("stop, unconfirmed", [(FakeProcess(), False), (FakeProcess(status=1), True)], ids=["stopped", "still active"])
async def test_a_tracked_command_whose_worker_answers_nothing_is_stopped_too(tailscale, monkeypatch, stop, unconfirmed):
  monkeypatch.setattr(config, "COMMAND_WAIT_GRACE_SECONDS", 0)
  use(tailscale, FakeConn(FakeProcess(gate=asyncio.Event())), FakeConn(stop))

  with pytest.raises(Exception, match=f"Command on {HOST} timed out after 0.05s: docker compose up") as raised:
    await tailscale.exec_command(HOST, "docker compose up", timeout=0.05, unit="sage-container-c1")

  assert ("It may still be running" in str(raised.value)) is unconfirmed


async def test_a_tracked_command_whose_channel_closes_without_an_exit_status_is_stopped_and_fails_transiently(tailscale):
  closed = FakeConn(FakeProcess(["started\n"], status=None))
  stopping = FakeConn(FakeProcess())
  use(tailscale, closed, stopping)

  with pytest.raises(CommandError, match="its connection closed before it ended") as raised:
    await tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1")

  [(stop, _)] = stopping.calls
  assert f"systemctl stop {unit_of(closed.calls[0][0])}.service 2>/dev/null;" in stop
  assert raised.value.transient is True
  assert tailscale.evicted == []


@pytest.mark.parametrize("stop", [FakeProcess(status=1), OSError("no route")], ids=["still active", "unreachable"])
async def test_a_tracked_command_whose_channel_closes_without_an_exit_status_and_whose_stop_is_not_confirmed_says_so(
        tailscale, stop):
  use(tailscale, FakeConn(FakeProcess(status=None)), FakeConn(stop))

  with pytest.raises(CommandError, match="It may still be running") as raised:
    await tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1")

  assert raised.value.transient is False


async def test_an_ephemeral_command_whose_channel_closes_without_an_exit_status_stops_its_unit_and_fails_transiently(tailscale):
  conn = FakeConn(FakeProcess(status=None), FakeProcess())
  use(tailscale, conn, conn)

  with pytest.raises(CommandError, match="its connection closed before it ended") as raised:
    await tailscale.exec_command(HOST, "docker ps")

  assert raised.value.transient and len(conn.calls) == 2 and tailscale.evicted == []
  assert f"systemctl stop {unit_of(conn.calls[0][0])}.service 2>/dev/null;" in conn.calls[1][0]


async def test_cooperative_cancel_whose_stop_fails_logs_warning_and_raises_task_cancelled(tailscale, caplog):
  gate = asyncio.Event()
  conn = FakeConn(FakeProcess(["started\n"], gate=gate), FakeProcess(status=1))
  use(tailscale, conn, conn)
  token = CancelToken(asyncio.get_running_loop())
  var = cancel_token.set(token)
  try:
    running = asyncio.create_task(tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1"))
    while not conn.calls:
      await asyncio.sleep(0)
    await asyncio.sleep(0)
    token.cancel()
    with caplog.at_level(logging.WARNING, logger="services.tailscale"):
      with pytest.raises(TaskCancelled):
        await running
  finally:
    cancel_token.reset(var)
  assert any("may still be running in sage-container-c1" in record.getMessage() for record in caplog.records)


async def test_cooperative_cancel_stops_ephemeral_unit(tailscale):
  gate = asyncio.Event()
  conn = FakeConn(FakeProcess(["started\n"], gate=gate), FakeProcess())
  use(tailscale, conn, conn)
  token = CancelToken(asyncio.get_running_loop())
  var = cancel_token.set(token)
  try:
    running = asyncio.create_task(tailscale.exec_command(HOST, "docker compose up"))
    while not conn.calls:
      await asyncio.sleep(0)
    await asyncio.sleep(0)
    token.cancel()
    with pytest.raises(TaskCancelled):
      await running
  finally:
    cancel_token.reset(var)
  (started, _), (stop, _) = conn.calls
  assert unit_of(started).startswith("sage-cmd-")
  assert f"systemctl stop {unit_of(started)}.service 2>/dev/null;" in stop and tailscale.evicted == []


async def test_cooperative_cancel_aborts_blocked_connect(pool, monkeypatch):
  connecting = asyncio.Event()

  async def stalled(*args, **kwargs):
    connecting.set()
    await asyncio.Event().wait()

  monkeypatch.setattr(asyncssh, "connect", stalled)
  token = CancelToken(asyncio.get_running_loop())
  var = cancel_token.set(token)
  try:
    running = asyncio.create_task(pool.exec_command(HOST, "docker ps"))
    await connecting.wait()
    token.cancel(shutdown=True)
    with pytest.raises(TaskCancelled) as info:
      await running
    assert info.value.shutdown is True
  finally:
    cancel_token.reset(var)


@pytest.mark.parametrize("shutdown", [False, True])
async def test_cooperative_cancel_stops_active_unit_under_shield_and_raises_task_cancelled(tailscale, shutdown):
  gate = asyncio.Event()
  process = FakeProcess(["started\n"], gate=gate)
  conn = FakeConn(process, FakeProcess())
  use(tailscale, conn, conn)
  token = CancelToken(asyncio.get_running_loop())
  var = cancel_token.set(token)
  try:
    running = asyncio.create_task(tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1"))
    while not conn.calls:
      await asyncio.sleep(0)
    await asyncio.sleep(0)
    token.cancel(shutdown=shutdown)
    with pytest.raises(TaskCancelled) as info:
      await running
    assert info.value.shutdown is shutdown
  finally:
    cancel_token.reset(var)
  (started, _), (stop, _) = conn.calls
  assert process.closed and tailscale.evicted == []
  assert f"systemctl stop {unit_of(started)}.service 2>/dev/null;" in stop


async def test_cooperative_cancel_respects_shield(tailscale):
  conn = FakeConn(FakeProcess(["ok\n"]))
  use(tailscale, conn)
  token = CancelToken(asyncio.get_running_loop())
  token.cancel()
  var = cancel_token.set(token)
  try:
    with token.shield():
      status, lines = await tailscale.exec_command(HOST, "rm -rf /tmp/run")
    assert (status, lines) == (0, ["ok"])
  finally:
    cancel_token.reset(var)


async def test_connection_loss_still_stops_unit_when_cancel_token_fires_concurrently(tailscale):
  lost = FakeConn(FakeProcess(["started\n"], error=asyncssh.ConnectionLost("gone")))
  fresh = FakeConn(FakeProcess())
  token = CancelToken(asyncio.get_running_loop())
  original_evict = tailscale._evict

  async def evict_and_cancel(hostname, conn=None):
    token.cancel()
    await original_evict(hostname, conn)

  tailscale._evict = evict_and_cancel
  use(tailscale, lost, fresh)
  var = cancel_token.set(token)
  try:
    with pytest.raises(CommandError, match=f"Error executing command on {HOST}: gone"):
      await tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1")
  finally:
    cancel_token.reset(var)
  assert len(fresh.calls) == 1
  assert "systemctl stop sage-container-c1.service 2>/dev/null;" in fresh.calls[0][0]


async def test_cooperative_cancel_during_start_command_stops_unit(tailscale, monkeypatch):
  opened = asyncio.Event()
  process = FakeProcess()
  monkeypatch.setattr(asyncssh, "SSHClientProcess", lambda: process)

  async def unanswered(factory):
    factory()
    opened.set()
    await asyncio.Event().wait()

  conn = FakeConn(unanswered, FakeProcess())
  use(tailscale, conn, conn)
  token = CancelToken(asyncio.get_running_loop())
  var = cancel_token.set(token)
  try:
    task = asyncio.create_task(tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1"))
    await opened.wait()
    token.cancel(shutdown=True)
    with pytest.raises(TaskCancelled) as info:
      await task
    assert info.value.shutdown is True
  finally:
    cancel_token.reset(var)
  (start, _), (stop, _) = conn.calls
  assert process.closed and f"systemctl stop {unit_of(start)}.service 2>/dev/null;" in stop


async def test_sync_file_cancels_before_connect_and_mid_upload_and_respects_shield(tailscale, tmp_path, monkeypatch):
  src = tmp_path / "f.txt"
  src.write_text("hello")
  token = CancelToken(asyncio.get_running_loop())
  token.cancel()
  var = cancel_token.set(token)
  try:
    with pytest.raises(TaskCancelled):
      await tailscale.sync_file(HOST, str(src), "/opt/sage/f.txt")
  finally:
    cancel_token.reset(var)

  # Mid-upload cancel stops promptly, cleans up temp file, and bounds a hung remove.
  monkeypatch.setattr(config, "SSH_CLOSE_WAIT_SECONDS", 0.05)
  conn = FakeSftpConnection()
  sftp = conn.sftp
  sftp.write_gate = asyncio.Event()

  async def stalled_remove(path):
    await asyncio.Event().wait()

  sftp.remove = stalled_remove
  use(tailscale, conn)
  token = CancelToken(asyncio.get_running_loop())
  var = cancel_token.set(token)
  try:
    async with asyncio.timeout(2):
      upload = asyncio.create_task(tailscale.sync_file(HOST, str(src), "/opt/sage/f.txt"))
      await asyncio.sleep(0.01)
      token.cancel(shutdown=True)
      with pytest.raises(TaskCancelled) as info:
        await upload
      assert info.value.shutdown is True
  finally:
    cancel_token.reset(var)
  assert "/opt/sage/f.txt" not in sftp.files

  # Shielded upload completes even when token is cancelled.
  conn2 = FakeSftpConnection()
  use(tailscale, conn2)
  token = CancelToken(asyncio.get_running_loop())
  token.cancel()
  var = cancel_token.set(token)
  try:
    with token.shield():
      await tailscale.sync_file(HOST, str(src), "/opt/sage/f.txt")
  finally:
    cancel_token.reset(var)
  assert conn2.sftp.files["/opt/sage/f.txt"]["data"] == b"hello"


async def test_race_cancel_cancels_both_tasks_on_base_exception():
  token = CancelToken(asyncio.get_running_loop())
  inner_cancelled = asyncio.Event()

  async def blocked():
    try:
      await asyncio.Event().wait()
    except asyncio.CancelledError:
      inner_cancelled.set()
      raise

  outer = asyncio.create_task(Tailscale._race_cancel(blocked(), token))
  await asyncio.sleep(0)
  outer.cancel()
  with pytest.raises(asyncio.CancelledError):
    await outer
  assert inner_cancelled.is_set()


@pytest.mark.parametrize("prefer_result", [False, True])
async def test_race_cancel_concurrent_completion_with_token(prefer_result):
  token = CancelToken(asyncio.get_running_loop())
  token.cancel()

  async def immediate():
    return "value"

  completed, result = await Tailscale._race_cancel(immediate(), token, prefer_result=prefer_result)
  assert (completed, result) == (prefer_result, "value")


@pytest.mark.parametrize("prefer_result", [False, True])
async def test_race_cancel_concurrent_failure_with_token(prefer_result):
  token = CancelToken(asyncio.get_running_loop())
  token.cancel()

  async def failing():
    raise RuntimeError("boom")

  if prefer_result:
    with pytest.raises(RuntimeError, match="boom"):
      await Tailscale._race_cancel(failing(), token, prefer_result=True)
  else:
    completed, result = await Tailscale._race_cancel(failing(), token, prefer_result=False)
    assert (completed, result) == (False, None)


def closed_while_opening():
  return asyncssh.ChannelOpenError(2, "SSH connection closed")


async def test_a_connection_lost_while_the_channel_opens_is_replaced_and_the_start_retried_once(tailscale):
  stale = FakeConn(closed_while_opening(), closed=True)
  fresh = FakeConn(FakeProcess(["ok\n"]))
  use(tailscale, stale, fresh)

  assert await tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1") == (0, ["ok"])

  assert len(stale.calls) == 1 and len(fresh.calls) == 1
  assert unit_of(stale.calls[0][0]) == unit_of(fresh.calls[0][0])
  assert tailscale.evicted == [HOST]


async def test_an_ephemeral_command_lost_as_it_starts_is_stopped_and_started_again_on_a_fresh_connection(tailscale):
  stale = FakeConn(asyncssh.ConnectionLost("gone"))
  stopping = FakeConn(FakeProcess())
  fresh = FakeConn(FakeProcess(["ok\n"]))
  use(tailscale, stale, stopping, fresh)

  assert await tailscale.exec_command(HOST, "docker ps") == (0, ["ok"])

  assert f"systemctl stop {unit_of(stale.calls[0][0])}.service 2>/dev/null;" in stopping.calls[0][0]
  assert stale.calls[0][0] == fresh.calls[0][0]
  assert tailscale.evicted == [HOST]


async def test_a_unit_lost_as_it_starts_is_stopped_before_it_is_started_again_under_its_name(tailscale):
  lost = FakeConn(asyncssh.ConnectionLost("gone"))
  stopping = FakeConn(FakeProcess())
  fresh = FakeConn(FakeProcess(["ok\n"]))
  use(tailscale, lost, stopping, fresh)

  assert await tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1") == (0, ["ok"])

  name = unit_of(lost.calls[0][0])
  [(stop, _)] = stopping.calls
  assert f"systemctl stop {name}.service 2>/dev/null;" in stop
  assert fresh.calls[0][0] == lost.calls[0][0]


@pytest.mark.parametrize("stops", [[FakeProcess(status=1)], [OSError("no route"), OSError("no route")]],
                         ids=["still active", "unreachable"])
async def test_a_unit_lost_as_it_starts_whose_stop_is_not_confirmed_is_not_started_again(tailscale, stops):
  unused = FakeConn(FakeProcess())
  use(tailscale, FakeConn(asyncssh.ConnectionLost("gone")), *(FakeConn(stop) for stop in stops), unused)

  with pytest.raises(CommandError, match="gone It may still be running") as raised:
    await tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1")

  assert raised.value.transient is False
  assert unused.calls == []


async def test_a_unit_lost_twice_as_it_starts_is_stopped_each_time_and_fails_transiently(tailscale):
  first, second = FakeConn(asyncssh.ConnectionLost("gone")), FakeConn(asyncssh.ConnectionLost("gone again"))
  stops = FakeConn(FakeProcess()), FakeConn(FakeProcess())
  use(tailscale, first, stops[0], second, stops[1])

  with pytest.raises(CommandError, match="gone again") as raised:
    await tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1")

  assert raised.value.transient is True
  assert all(len(stop.calls) == 1 for stop in stops)


async def test_a_timeout_while_starting_a_command_evicts_the_connection_and_does_not_retry(tailscale):
  conn = FakeConn(TimeoutError("handshake stalled"), FakeProcess(["ok\n"]))
  use(tailscale, conn, conn)

  with pytest.raises(CommandError, match="handshake stalled") as raised:
    await tailscale.exec_command(HOST, "docker compose up", unit="sage-container-c1")

  assert raised.value.transient and len(conn.calls) == 1 and tailscale.evicted == [HOST]


@pytest.mark.parametrize("scenario", ["timeout", "cleanup timeout"])
async def test_an_unacknowledged_exec_stops_its_possible_writer(pool, monkeypatch, scenario):
  monkeypatch.setattr(config, "SSH_COMMAND_START_SECONDS", 0.05)
  opened = asyncio.Event()
  process = FakeProcess()
  monkeypatch.setattr(asyncssh, "SSHClientProcess", lambda: process)

  async def unanswered(factory):
    factory()
    opened.set()
    await asyncio.Event().wait()

  cleanup_stalls = scenario == "cleanup timeout"
  conn = FakeConn(unanswered, FakeProcess())
  fresh = FakeConn(asyncio.Event() if cleanup_stalls else FakeProcess())

  async def connect(*args, **kwargs):
    return fresh
  monkeypatch.setattr(asyncssh, "connect", connect)
  pool._conns[HOST] = conn
  async with asyncio.timeout(2):
    task = asyncio.create_task(pool.exec_command(HOST, "docker compose up", unit="sage-container-c1"))
    await opened.wait()
    with pytest.raises(CommandError, match="startup timed out") as raised:
      await task
    assert ("It may still be running" in str(raised.value)) is cleanup_stalls
    assert raised.value.transient is not cleanup_stalls

  [(start, _)] = conn.calls
  [(stop, _)] = fresh.calls
  assert process.closed and conn.closed
  assert f"systemctl stop {unit_of(start)}.service 2>/dev/null;" in stop


async def test_a_refused_channel_is_a_transient_failure_that_keeps_the_connection(tailscale):
  refusing = FakeConn(asyncssh.ChannelOpenError(2, "connect failed"))
  use(tailscale, refusing, FakeConn(FakeProcess(["ok\n"])))

  with pytest.raises(CommandError, match="connect failed") as raised:
    await tailscale.exec_command(HOST, "docker ps")

  assert raised.value.transient and len(refusing.calls) == 1 and tailscale.evicted == []


async def test_a_start_lost_twice_raises(tailscale):
  first = FakeConn(OSError("reset"))
  second = FakeConn(asyncssh.ConnectionLost("gone"))
  use(tailscale, first, FakeConn(FakeProcess()), second, FakeConn(FakeProcess()))

  with pytest.raises(CommandError, match=f"Error executing command on {HOST}: gone") as raised:
    await tailscale.exec_command(HOST, "docker ps")

  assert tailscale.evicted == [HOST, HOST] and raised.value.transient


async def test_a_worker_that_cannot_be_reached_raises(tailscale):
  async def get_conn(hostname):
    raise OSError("no route")

  tailscale._get_conn = get_conn

  with pytest.raises(CommandError, match=f"Error connecting to {HOST}: no route") as raised:
    await tailscale.exec_command(HOST, "docker ps")

  assert raised.value.transient


async def test_the_channel_is_closed_after_success_and_after_failure(tailscale):
  done = FakeProcess(["ok\n"])
  failed = FakeProcess(status=2)
  use(tailscale, FakeConn(done), FakeConn(failed))

  await tailscale.exec_command(HOST, "true")
  with pytest.raises(Exception):
    await tailscale.exec_command(HOST, "false")

  assert done.closed and failed.closed


async def test_the_channel_is_closed_when_the_task_is_cancelled(tailscale):
  process = FakeProcess(["working\n"], gate=asyncio.Event())
  use(tailscale, FakeConn(process))

  task = asyncio.create_task(tailscale.exec_command(HOST, "docker compose up"))
  for _ in range(20):
    await asyncio.sleep(0)
  task.cancel()

  with pytest.raises(asyncio.CancelledError):
    await task
  assert process.closed


class FakeSftpFile:
  def __init__(self, sftp, path, attrs):
    self.sftp = sftp
    self.path = path
    self.attrs = attrs

  async def __aenter__(self):
    # A new file takes the mode it is created with, a rewritten one keeps its mode (checked on a worker)
    mode = self.sftp.files[self.path]["mode"] if self.path in self.sftp.files else (self.attrs.permissions or 0o644)
    self.sftp.files[self.path] = {"data": b"", "mode": mode}
    return self

  async def __aexit__(self, *exc):
    return False

  async def write(self, data):
    if self.sftp.write_gate is not None:
      await self.sftp.write_gate.wait()
    if self.sftp.write_error is not None:
      raise self.sftp.write_error
    self.sftp.files[self.path]["data"] = data if isinstance(data, bytes) else data.encode()


class FakeSftp:
  """The worker's SFTP file system as checked on a worker: a rename replaces an existing file."""

  def __init__(self):
    self.files = {}
    self.directories = []
    self.renames = []
    self.write_error = None
    self.write_gate = None
    self.rename_error = None

  async def __aenter__(self):
    return self

  async def __aexit__(self, *exc):
    return False

  async def makedirs(self, path, attrs=None, exist_ok=False):
    self.directories.append(path)

  def open(self, path, flags="r", attrs=None):
    return FakeSftpFile(self, path, attrs or asyncssh.SFTPAttrs())

  async def posix_rename(self, old, new):
    if self.rename_error is not None:
      raise self.rename_error
    self.renames.append((old, new))
    self.files[new] = self.files.pop(old)

  async def remove(self, path):
    self.files.pop(path, None)


class FakeSftpConnection:
  def __init__(self, closed=False, start_error=None):
    self.sftp = FakeSftp()
    self.closed = closed
    self.start_error = start_error
    self.starts = 0

  def is_closed(self):
    return self.closed

  def close(self):
    self.closed = True

  async def wait_closed(self):
    pass

  def start_sftp_client(self):
    self.starts += 1
    if self.start_error is not None:
      raise self.start_error
    return self.sftp


@pytest.fixture
def sftp(tailscale):
  connection = FakeSftpConnection()
  use(tailscale, connection, connection)  # a failed upload is tried once more on a fresh connection
  return connection.sftp


@pytest.fixture
def template(tmp_path):
  path = tmp_path / "template"
  path.write_text("TOKEN=${CONTENT}")
  return path


DESTINATION = "/opt/sage/applications/demo-web/.env"


class TestSyncFileWithAMode:
  async def test_the_file_is_created_with_the_mode_and_renamed_into_place(self, tailscale, sftp, template):
    await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "abc"}, mode=0o600)

    assert sftp.files == {DESTINATION: {"data": b"TOKEN=abc", "mode": 0o600}}
    [(temporary, target)] = sftp.renames
    assert target == DESTINATION
    assert posixpath.dirname(temporary) == config.WORKER_TMP_DIR
    assert temporary != DESTINATION

  async def test_a_file_written_earlier_with_the_default_mode_is_replaced_not_rewritten(self, tailscale, sftp, template):
    sftp.files[DESTINATION] = {"data": b"old", "mode": 0o644}

    await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"}, mode=0o600)

    assert sftp.files[DESTINATION] == {"data": b"TOKEN=new", "mode": 0o600}

  async def test_a_script_gets_its_own_mode(self, tailscale, sftp, template):
    await tailscale.sync_file(HOST, template, "/opt/sage/tmp/backup-1234/backup.sh", {"CONTENT": "x"}, mode=0o700)

    assert sftp.files["/opt/sage/tmp/backup-1234/backup.sh"]["mode"] == 0o700

  async def test_a_file_copied_as_it_is_keeps_every_byte(self, tailscale, sftp, tmp_path):
    key = tmp_path / "key.pem"
    key.write_bytes(b"-----BEGIN PRIVATE KEY-----\n\xff\xfe\x00binary\n-----END PRIVATE KEY-----\n")

    await tailscale.sync_file(HOST, key, "/opt/sage/traefik/certs/key.pem", mode=0o600)

    assert sftp.files == {"/opt/sage/traefik/certs/key.pem": {"data": key.read_bytes(), "mode": 0o600}}

  async def test_the_parent_directory_and_the_temp_folder_are_made(self, tailscale, sftp, template):
    await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "x"}, mode=0o600)

    assert sftp.directories == ["/opt/sage/applications/demo-web", config.WORKER_TMP_DIR]


class TestSyncFileWithoutAMode:
  async def test_the_file_is_created_with_0o644_and_renamed_into_place(self, tailscale, sftp, template):
    await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"})

    assert sftp.files == {DESTINATION: {"data": b"TOKEN=new", "mode": 0o644}}
    [(temporary, target)] = sftp.renames
    assert target == DESTINATION
    assert posixpath.dirname(temporary) == config.WORKER_TMP_DIR
    assert temporary != DESTINATION

  async def test_a_file_written_earlier_with_another_mode_is_replaced_with_0o644(self, tailscale, sftp, template):
    sftp.files[DESTINATION] = {"data": b"old", "mode": 0o600}

    await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"})

    assert sftp.files[DESTINATION] == {"data": b"TOKEN=new", "mode": 0o644}

  async def test_a_file_without_substitutions_is_copied_whole_and_renamed_into_place(self, tailscale, sftp, template):
    await tailscale.sync_file(HOST, template, DESTINATION)

    assert sftp.files == {DESTINATION: {"data": b"TOKEN=${CONTENT}", "mode": 0o644}}
    assert len(sftp.renames) == 1


@pytest.mark.parametrize("arguments", [{"mode": 0o600}, {}], ids=["with a mode", "without a mode"])
class TestAFailedSync:
  async def test_a_failed_upload_leaves_no_temporary_file_and_the_old_one_alone(self, tailscale, sftp, template, arguments):
    sftp.files[DESTINATION] = {"data": b"old", "mode": 0o600}
    sftp.write_error = asyncssh.SFTPFailure("disk full")

    with pytest.raises(Exception, match="disk full"):
      await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"}, **arguments)

    assert sftp.files == {DESTINATION: {"data": b"old", "mode": 0o600}}

  async def test_a_failed_rename_leaves_no_temporary_file_either(self, tailscale, sftp, template, arguments):
    sftp.files[DESTINATION] = {"data": b"old", "mode": 0o600}
    sftp.rename_error = asyncssh.SFTPFailure("permission denied")

    with pytest.raises(Exception, match="permission denied"):
      await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"}, **arguments)

    assert sftp.files == {DESTINATION: {"data": b"old", "mode": 0o600}}


class TestSyncLines:
  async def test_a_file_written_is_one_line_naming_it_and_its_worker(self, tailscale, sftp, template, caplog):
    with caplog.at_level(logging.INFO, logger="services.tailscale"):
      await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"})

    assert caplog.messages == [f"Wrote {DESTINATION} on {HOST}."]

  async def test_a_file_that_could_not_be_written_is_named_in_the_error_and_not_logged(self, tailscale, sftp, template,
                                                                                       caplog):
    sftp.write_error = asyncssh.SFTPNoSpaceOnFilesystem("disk full")

    with caplog.at_level(logging.INFO, logger="services.tailscale"), pytest.raises(CommandError) as raised:
      await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"})

    assert str(raised.value) == f"Error writing {DESTINATION} on {HOST}: disk full"
    assert caplog.messages == []


class TestSyncFailures:
  async def test_a_file_error_fails_at_once_and_keeps_the_connection(self, tailscale, sftp, template):
    sftp.write_error = asyncssh.SFTPNoSpaceOnFilesystem("disk full")

    with pytest.raises(CommandError, match="disk full") as raised:
      await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"})

    assert not raised.value.transient and tailscale.evicted == []

  async def test_a_lost_session_is_tried_once_more_on_a_fresh_connection(self, tailscale, sftp, template):
    sftp.write_error = asyncssh.SFTPConnectionLost("session gone")

    with pytest.raises(CommandError, match="session gone") as raised:
      await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"})

    assert raised.value.transient and tailscale.evicted == [HOST, HOST]

  async def test_a_closed_connection_while_opening_sftp_is_replaced_and_retried_once(self, tailscale, template):
    stale = FakeSftpConnection(closed=True, start_error=closed_while_opening())
    fresh = FakeSftpConnection()
    use(tailscale, stale, fresh)

    await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"})

    assert stale.starts == 1 and fresh.starts == 1
    assert tailscale.evicted == [HOST]
    assert fresh.sftp.files[DESTINATION]["data"] == b"TOKEN=new"

  async def test_a_refused_sftp_channel_keeps_the_connection_and_is_not_retried(self, tailscale, template):
    refusing = FakeSftpConnection(start_error=asyncssh.ChannelOpenError(2, "connect failed"))
    use(tailscale, refusing, FakeSftpConnection())

    with pytest.raises(CommandError, match="connect failed") as raised:
      await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"})

    assert raised.value.transient and refusing.starts == 1 and tailscale.evicted == []

  async def test_an_upload_timeout_keeps_the_connection_and_is_not_retried(self, tailscale, sftp, template):
    sftp.write_gate = asyncio.Event()

    with pytest.raises(Exception, match=f"Writing {DESTINATION} on {HOST} timed out after 0.05s."):
      await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"}, timeout=0.05)

    assert tailscale.evicted == []


class TestPooledTimeouts:
  async def test_execution_timeout_keeps_the_pooled_connection_while_start_timeout_evicts_it(self, pool, monkeypatch):
    monkeypatch.setattr(config, "COMMAND_WAIT_GRACE_SECONDS", 0)
    gate = asyncio.Event()
    other = FakeProcess(["ok\n"], gate=gate)
    stalled = FakeProcess(gate=asyncio.Event())
    monkeypatch.setattr(config, "SSH_COMMAND_START_SECONDS", 0.05)
    conn = FakeConn(other, stalled, FakeProcess(), asyncio.Event())
    pool._conns[HOST] = conn

    running = asyncio.create_task(pool.exec_command(HOST, "docker ps"))
    while len(conn.calls) < 1:
      await asyncio.sleep(0)

    with pytest.raises(Exception, match="timed out after 0.05s"):
      await pool.exec_command(HOST, "docker stats", timeout=0.05)

    assert pool._conns.get(HOST) is conn and not conn.closed
    gate.set()
    assert await running == (0, ["ok"])

    async with asyncio.timeout(2):
      with pytest.raises(CommandError, match="startup timed out"):
        await pool.exec_command(HOST, "docker info", unit="sage-container-c1")
    assert HOST not in pool._conns and conn.closed

  async def test_an_upload_timeout_lets_a_concurrent_command_on_the_same_pooled_connection_continue(self, pool, template):
    gate = asyncio.Event()
    conn = FakeConn(FakeProcess(["ok\n"], gate=gate))
    sftp = FakeSftp()
    sftp.write_gate = asyncio.Event()
    conn.start_sftp_client = lambda: sftp
    pool._conns[HOST] = conn

    running = asyncio.create_task(pool.exec_command(HOST, "docker ps"))
    while len(conn.calls) < 1:
      await asyncio.sleep(0)

    with pytest.raises(Exception, match=f"Writing {DESTINATION} on {HOST} timed out after 0.05s."):
      await pool.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"}, timeout=0.05)

    assert pool._conns.get(HOST) is conn and not conn.closed
    gate.set()
    assert await running == (0, ["ok"])

  async def test_a_true_disconnect_still_evicts_the_pooled_connection(self, pool):
    conn = FakeConn(FakeProcess(error=asyncssh.ConnectionLost("gone")))
    pool._conns[HOST] = conn

    with pytest.raises(CommandError, match="gone"):
      await pool.exec_command(HOST, "docker ps")

    assert HOST not in pool._conns and conn.closed


class ClosableConnection:
  def __init__(self, close_error=None, wait_error=None):
    self.close_error = close_error
    self.wait_error = wait_error
    self.closed = False
    self.waited = False

  def close(self):
    if self.close_error is not None:
      raise self.close_error
    self.closed = True

  async def wait_closed(self):
    self.waited = True
    if self.wait_error is not None:
      raise self.wait_error


class TestClose:
  async def test_every_pooled_connection_is_closed_and_waited_for_and_the_pool_is_emptied(self, tailscale):
    first, second = ClosableConnection(), ClosableConnection()
    tailscale._conns = {"w1": first, "w2": second}

    await tailscale.close()

    assert (first.closed, first.waited, second.closed, second.waited) == (True, True, True, True)
    assert tailscale._conns == {}

  async def test_one_that_fails_to_close_does_not_stop_the_others(self, tailscale):
    broken, healthy = ClosableConnection(close_error=OSError("already gone")), ClosableConnection()
    tailscale._conns = {"w1": broken, "w2": healthy}

    await tailscale.close()

    assert healthy.closed and healthy.waited
    assert tailscale._conns == {}

  async def test_a_connection_that_fails_while_closing_does_not_fail_the_shutdown(self, tailscale):
    broken, healthy = ClosableConnection(wait_error=asyncssh.ConnectionLost("reset")), ClosableConnection()
    tailscale._conns = {"w1": broken, "w2": healthy}

    await tailscale.close()

    assert healthy.waited and tailscale._conns == {}

  async def test_with_no_connections_there_is_nothing_to_do(self, tailscale):
    await tailscale.close()

    assert tailscale._conns == {}


class TestEvict:
  async def test_the_connection_is_dropped_closed_and_waited_for(self, pool):
    conn, other = ClosableConnection(), ClosableConnection()
    pool._conns = {"w1": conn, "w2": other}

    await pool._evict("w1")

    assert (conn.closed, conn.waited) == (True, True)
    assert pool._conns == {"w2": other}
    assert (other.closed, other.waited) == (False, False)

  @pytest.mark.parametrize("failing", [{"close_error": OSError("already gone")}, {"wait_error": asyncssh.ConnectionLost("reset")}])
  async def test_a_connection_that_fails_while_closing_does_not_hide_the_error_being_handled(self, pool, failing):
    pool._conns = {"w1": ClosableConnection(**failing)}

    await pool._evict("w1")

    assert pool._conns == {}

  async def test_a_connection_that_never_finishes_closing_is_given_up_on(self, pool, monkeypatch):
    class Stuck(ClosableConnection):
      async def wait_closed(self):
        await asyncio.Event().wait()

    monkeypatch.setattr(config, "SSH_CLOSE_WAIT_SECONDS", 0.01)
    pool._conns = {"w1": Stuck()}

    await pool._evict("w1")

    assert pool._conns == {}

  async def test_a_worker_with_no_connection_is_nothing_to_do(self, pool):
    await pool._evict("w1")

    assert pool._conns == {}

  async def test_a_failed_connection_the_pool_has_replaced_is_closed_and_the_replacement_kept(self, pool):
    failed, replacement = ClosableConnection(), ClosableConnection()
    pool._conns = {"w1": replacement}

    await pool._evict("w1", failed)

    assert (failed.closed, failed.waited) == (True, True)
    assert pool._conns == {"w1": replacement} and not replacement.closed

  async def test_a_failed_connection_still_pooled_is_dropped(self, pool):
    failed = ClosableConnection()
    pool._conns = {"w1": failed}

    await pool._evict("w1", failed)

    assert pool._conns == {} and failed.closed

  async def test_a_command_lost_on_a_connection_the_pool_has_replaced_leaves_the_replacement_pooled(self, pool):
    lost, replacement = FakeConn(FakeProcess(error=asyncssh.ConnectionLost("gone"))), ClosableConnection()
    use(pool, lost)
    pool._conns = {HOST: replacement}

    with pytest.raises(CommandError, match="gone"):
      await pool.exec_command(HOST, "docker ps")

    assert pool._conns == {HOST: replacement} and not replacement.closed


class TestForget:
  async def test_the_connection_is_closed_and_the_lock_dropped(self, pool):
    conn = ClosableConnection()
    pool._conns = {"w1": conn}
    pool._conn_locks = {"w1": asyncio.Lock(), "w2": asyncio.Lock()}

    await pool.forget("w1")

    assert (conn.closed, conn.waited) == (True, True)
    assert pool._conns == {}
    assert list(pool._conn_locks) == ["w2"]


class TestNextOnline:
  @pytest.mark.parametrize("was_online", [True, False, None])
  def test_an_answer_makes_it_online_and_clears_the_misses(self, was_online):
    assert next_online(was_online, True, 5) == (True, 0)

  def test_one_miss_keeps_an_online_worker_online(self):
    assert next_online(True, False, 0) == (True, 1)

  def test_the_miss_that_reaches_the_limit_takes_it_offline(self):
    assert next_online(True, False, config.OFFLINE_AFTER_MISSED_CHECKS - 1) == (False, config.OFFLINE_AFTER_MISSED_CHECKS)

  def test_a_worker_that_is_offline_stays_offline_however_it_misses(self):
    assert next_online(False, False, 0) == (False, 1)

  def test_a_worker_not_known_yet_stays_not_known_until_the_misses_reach_the_limit_and_then_is_offline(self):
    assert next_online(None, False, 0) == (None, 1)
    assert next_online(None, False, config.OFFLINE_AFTER_MISSED_CHECKS - 1) == (False, config.OFFLINE_AFTER_MISSED_CHECKS)


class FakePing:
  """The `tailscale ping` process: prints `output` and ends with `status`, or never ends."""

  def __init__(self, status=0, hangs=False, output=""):
    self.status = status
    self.hangs = hangs
    self.output = output
    self.killed = False
    self.returncode = None

  async def communicate(self):
    if self.hangs and not self.killed:
      await asyncio.sleep(3600)
    self.returncode = -9 if self.killed else self.status
    return self.output.encode(), None

  async def wait(self):
    return -9 if self.killed else self.status

  def kill(self):
    self.killed = True


class FakeBanner:
  """A `tailscale nc` process: `stdout.readline()` gives `banner`, or never ends when `hangs`."""

  def __init__(self, banner=b"", hangs=False):
    self.banner = banner
    self.hangs = hangs
    self.killed = False
    self.stdout = SimpleNamespace(readline=self._readline)

  async def _readline(self):
    if self.hangs:
      await asyncio.sleep(3600)
    return self.banner

  def kill(self):
    self.killed = True

  async def wait(self):
    return -9


class TestReachable:
  @pytest.fixture
  def started(self, monkeypatch):
    commands = []

    def use(process):
      async def create(*command, **kwargs):
        commands.append(command)
        return process
      monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
      return commands

    return use

  async def test_a_worker_that_sends_the_ssh_banner_is_reachable(self, tailscale, started):
    commands = started(FakeBanner(b"SSH-2.0-Tailscale\r\n"))
    assert await tailscale.answers("100.64.0.2") is True
    assert commands == [("tailscale", "nc", "100.64.0.2", "22")]

  @pytest.mark.parametrize("sent", [b"", b"HTTP/1.1 400 Bad Request\r\n", b"220 mail ready\r\n"])
  async def test_anything_else_or_nothing_is_not(self, tailscale, started, sent):
    started(FakeBanner(sent))
    assert await tailscale.answers("100.64.0.2") is False

  async def test_a_worker_that_sends_nothing_is_given_up_on(self, tailscale, started, monkeypatch):
    monkeypatch.setattr(config, "SSH_BANNER_TIMEOUT_SECONDS", 0.01)
    started(FakeBanner(hangs=True))
    assert await tailscale.answers("100.64.0.2") is False

  @pytest.mark.parametrize("process", [lambda: FakeBanner(b"SSH-2.0-Tailscale\r\n"), lambda: FakeBanner(hangs=True)])
  async def test_the_connection_is_always_stopped(self, tailscale, started, monkeypatch, process):
    monkeypatch.setattr(config, "SSH_BANNER_TIMEOUT_SECONDS", 0.01)
    fake = process()
    started(fake)
    await tailscale.answers("100.64.0.2")
    assert fake.killed


class TestPing:
  @pytest.fixture
  def started(self, monkeypatch):
    commands = []

    def use(process):
      async def create(*command, **kwargs):
        commands.append(command)
        return process
      monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
      return commands

    return use

  def test_the_peer_is_pinged_once(self, tailscale, started):
    commands = started(FakePing(0, output="pong from w1 (100.64.0.2) via 203.0.113.5:41641 in 2ms\n"))
    asyncio.run(tailscale.ping("100.64.0.2"))
    assert commands[0][:5] == ("tailscale", "ping", "-c", "1", f"--timeout={config.PING_TIMEOUT_SECONDS}s")
    assert commands[0][-1] == "100.64.0.2"

  @pytest.mark.parametrize("output, expected", [
      ("pong from w1 (100.64.0.2) via 203.0.113.5:41641 in 2ms\n", "direct"),
      ("pong from w1 (100.64.0.2) via DERP(blr) in 30ms\n", "relay blr"),
  ])
  def test_an_answer_gives_how_it_arrived(self, tailscale, started, output, expected):
    started(FakePing(0, output=output))
    assert asyncio.run(tailscale.ping("100.64.0.2")) == expected

  def test_an_answer_that_does_not_say_how_it_arrived_gives_none(self, tailscale, started):
    started(FakePing(0, output="something new\n"))
    assert asyncio.run(tailscale.ping("100.64.0.2")) is None

  def test_a_peer_that_does_not_answer_gives_none(self, tailscale, started):
    started(FakePing(1, output="pong from w1 (100.64.0.2) via DERP(blr) in 30ms\n"))
    assert asyncio.run(tailscale.ping("100.64.0.2")) is None

  def test_a_ping_that_never_ends_is_stopped_and_gives_none(self, tailscale, started, monkeypatch):
    monkeypatch.setattr(config, "PING_TIMEOUT_SECONDS", -4.9)  # the wait is the timeout plus 5 s: 0.1 s
    process = FakePing(hangs=True)
    started(process)
    assert asyncio.run(tailscale.ping("100.64.0.2")) is None
    assert process.killed

  def test_a_ping_keeps_nothing(self, tailscale, started):
    started(FakePing(0, output="pong from w1 (100.64.0.2) via DERP(blr) in 30ms\n"))
    asyncio.run(tailscale.ping("100.64.0.2"))
    assert tailscale.path("100.64.0.2") is None


class TestPingPath:
  @pytest.mark.parametrize("output, expected", [
      ("pong from w1 (100.64.0.2) via 203.0.113.5:41641 in 2ms", "direct"),
      ("pong from w1 (100.64.0.2) via [2001:db8::1]:41641 in 2ms", "direct"),
      ("pong from w1 (100.64.0.2) via DERP(blr) in 30ms", "relay blr"),
      ("pong from w1 (100.64.0.2) via DERP(us-east) in 30ms", "relay us-east"),
      ("pong from w1 (100.64.0.2) via peer-relay(10.0.0.1:1234) in 9ms", "relay"),
      ("some warning\npong from w1 (100.64.0.2) via DERP(nyc) in 30ms\n", "relay nyc"),
      ("", None),
      ("ping \"100.64.0.2\" did not respond", None),
  ])
  def test_table(self, output, expected):
    assert ping_path(output) == expected


class TestOwnAddress:
  def test_the_address_found_when_built_is_read_without_asking_again(self, tailnet_address):
    tailscale = Tailscale()
    tailnet_address.stdout = "100.64.0.9\n"
    assert tailscale.ip() == "100.64.0.1"

  def test_a_node_with_no_address_cannot_be_built(self, tailnet_address):
    tailnet_address.stdout = ""
    with pytest.raises(Exception, match="Failed to get Tailscale IP address"):
      Tailscale()


def machines(addresses):
  return {name: Machine(ip, f"node-{name}") for name, ip in addresses.items()}


class TestPeers:
  @pytest.fixture
  def peers(self, tailscale, monkeypatch):
    def peer(node_id, host, dns, *ips):
      return {"ID": node_id, "HostName": host, "DNSName": dns, "TailscaleIPs": list(ips)}

    status = {"CurrentTailnet": {"MagicDNSSuffix": "tail1.ts.net"}, "Peer": {
        "k1": peer("n1", "worker-1", "worker-1.tail1.ts.net.", "100.64.0.2", "fd7a::2"),
        "k2": peer("n2", "old-name", "Renamed.tail1.ts.net.", "100.64.0.3"),
        "k3": peer("n3", "worker-1", "worker-1-1.tail1.ts.net.", "100.64.0.4"),
        "k4": peer("n4", "worker-1", "worker-1.tail2.ts.net.", "100.64.0.5"),
        "k5": peer("n5", "pending", "pending.tail1.ts.net."),
        "k6": {"ID": "n6", "HostName": "no-addresses", "DNSName": "no-addresses.tail1.ts.net."},
        "k7": peer("n7", "nameless", "", "100.64.0.6"),
    }}
    monkeypatch.setattr(tailscale, "status", lambda timeout: status)
    return tailscale

  def test_the_tailnets_own_machines_with_an_address_are_listed_by_their_name_in_tailscale(self, peers):
    assert peers.peers() == {"worker-1": Machine("100.64.0.2", "n1"), "renamed": Machine("100.64.0.3", "n2"),
                             "worker-1-1": Machine("100.64.0.4", "n3")}

  def test_a_tailnet_without_peers_lists_none(self, tailscale, monkeypatch):
    monkeypatch.setattr(tailscale, "status", lambda timeout: {})
    assert tailscale.peers() == {}


class TestObserveWorkers:
  @pytest.fixture
  def answers(self, tailscale, monkeypatch):
    """Which machines the tailnet lists (hostname to address), which workers' SSH servers answer, and which were asked;
    `connected` is whether the manager's own node is; `failing` names the call that raises (peers, reachable or
    connected)."""
    state = SimpleNamespace(listed={"a": "100.64.0.2", "b": "100.64.0.3", "c": "100.64.0.4"}, up=set(), connected=True, asked=[],
                            failing=None, recorded={})

    def fail(call):
      if state.failing == call:
        raise Exception(f"Tailscale {call} timed out")

    async def answers(address):
      fail("answers")
      hostname = next(name for name, ip in state.listed.items() if ip == address)
      state.asked.append(hostname)
      return hostname in state.up

    def connected():
      fail("connected")
      return state.connected

    def peers():
      fail("peers")
      return machines(state.listed)

    monkeypatch.setattr(tailscale, "answers", answers)
    monkeypatch.setattr(tailscale_module, "recorded_machines", lambda hostnames: state.recorded)
    monkeypatch.setattr(tailscale, "connected", connected)
    monkeypatch.setattr(tailscale, "peers", peers)
    # The blocking calls run on the pool of the task that calls them.
    executor = ThreadPoolExecutor(max_workers=1)
    token = active_executor.set(executor)
    yield state
    active_executor.reset(token)
    executor.shutdown()

  def observe(self, tailscale, *hostnames):
    asyncio.run(tailscale.observe_workers(list(hostnames)))
    return {hostname: tailscale.ssh(hostname) for hostname in hostnames}

  def test_a_worker_never_asked_is_unobserved(self, tailscale):
    assert (tailscale.ssh("a"), tailscale.address("a")) == ("unobserved", None)

  def test_workers_that_answer_are_reachable_at_once_with_their_address(self, tailscale, answers):
    answers.up = {"a", "b"}
    assert self.observe(tailscale, "a", "b") == {"a": "reachable", "b": "reachable"}
    assert (tailscale.address("b"), tailscale.node_id("b")) == ("100.64.0.3", "node-b")

  def test_a_reachable_worker_that_misses_once_stays_reachable_and_the_second_miss_makes_it_unreachable(
          self, tailscale, answers):
    answers.up = {"a"}
    self.observe(tailscale, "a")
    answers.up = set()
    assert self.observe(tailscale, "a") == {"a": "reachable"}
    assert self.observe(tailscale, "a") == {"a": "unreachable"}

  def test_a_worker_never_answered_stays_unobserved_until_its_misses_make_it_unreachable(self, tailscale, answers):
    assert self.observe(tailscale, "a") == {"a": "unobserved"}
    assert self.observe(tailscale, "a") == {"a": "unreachable"}

  def test_an_answer_between_misses_starts_the_count_again(self, tailscale, answers):
    answers.up = {"a"}
    self.observe(tailscale, "a")
    answers.up = set()
    self.observe(tailscale, "a")
    answers.up = {"a"}
    self.observe(tailscale, "a")
    answers.up = set()
    assert self.observe(tailscale, "a") == {"a": "reachable"}

  def test_a_worker_the_tailnet_does_not_list_is_unreachable_and_not_asked(self, tailscale, answers):
    answers.listed = {"a": "100.64.0.2"}
    answers.up = {"a"}
    assert self.observe(tailscale, "a", "gone") == {"a": "reachable", "gone": "unreachable"}
    assert answers.asked == ["a"] and (tailscale.address("gone"), tailscale.node_id("gone")) == (None, None)

  def test_while_the_manager_is_cut_off_every_worker_is_unknown_and_what_was_found_stays(self, tailscale, answers):
    answers.up = {"a"}
    self.observe(tailscale, "a", "b")
    answers.up, answers.connected = set(), False
    assert self.observe(tailscale, "a", "b") == {"a": "unknown", "b": "unknown"}
    assert self.observe(tailscale, "a", "b") == {"a": "unknown", "b": "unknown"}
    answers.connected = True
    assert self.observe(tailscale, "a", "b") == {"a": "reachable", "b": "unreachable"}

  def test_without_the_coordination_server_a_worker_that_answers_leaves_the_others_misses_their_own(self, tailscale, answers):
    answers.up = {"a", "b"}
    self.observe(tailscale, "a", "b")
    answers.up, answers.connected = {"a"}, False
    assert self.observe(tailscale, "a", "b") == {"a": "reachable", "b": "reachable"}
    assert self.observe(tailscale, "a", "b") == {"a": "reachable", "b": "unreachable"}

  def test_without_the_coordination_server_workers_the_tailnet_does_not_list_are_unknown(self, tailscale, answers):
    answers.listed, answers.connected = {}, False
    assert self.observe(tailscale, "a") == {"a": "unknown"}

  def test_every_machine_the_tailnet_lists_is_kept_whether_a_worker_or_not_and_none_before_a_first_look(self, tailscale, answers):
    assert tailscale.listed_peers() is None
    self.observe(tailscale, "a")
    assert tailscale.listed_peers() == machines({"a": "100.64.0.2", "b": "100.64.0.3", "c": "100.64.0.4"})
    answers.listed = {"d": "100.64.0.5"}
    self.observe(tailscale)
    assert tailscale.listed_peers() == machines({"d": "100.64.0.5"})

  def test_while_the_manager_is_cut_off_the_listing_is_not_known(self, tailscale, answers):
    self.observe(tailscale, "a")
    answers.connected = False
    self.observe(tailscale, "a")
    assert tailscale.listed_peers() is None
    answers.up, answers.connected, answers.listed = {"a"}, True, {"a": "100.64.0.2"}
    self.observe(tailscale, "a")
    assert tailscale.listed_peers() == machines({"a": "100.64.0.2"})

  def fail(self, tailscale, *hostnames):
    with pytest.raises(Exception, match="timed out"):
      asyncio.run(tailscale.observe_workers(list(hostnames)))
    return {hostname: tailscale.ssh(hostname) for hostname in hostnames}

  @pytest.mark.parametrize("call", ["peers", "answers", "connected"])
  def test_a_failed_observation_changes_nothing_and_the_second_in_a_row_cuts_the_manager_off(self, tailscale, answers, call):
    answers.up = {"a"}
    self.observe(tailscale, "a", "b")
    answers.up, answers.failing = set(), call
    assert self.fail(tailscale, "a", "b") == {"a": "reachable", "b": "unobserved"}
    assert self.fail(tailscale, "a", "b") == {"a": "unknown", "b": "unknown"}
    assert tailscale.address("a") == "100.64.0.2"

  def test_a_failed_observation_keeps_the_listing_until_the_manager_is_cut_off(self, tailscale, answers):
    self.observe(tailscale, "a")
    answers.listed, answers.failing = {}, "peers"
    self.fail(tailscale, "a")
    assert tailscale.listed_peers() == machines({"a": "100.64.0.2", "b": "100.64.0.3", "c": "100.64.0.4"})
    self.fail(tailscale, "a")
    assert tailscale.listed_peers() is None

  def test_after_the_failures_what_was_found_before_and_the_misses_carry_on(self, tailscale, answers):
    answers.up = {"a"}
    self.observe(tailscale, "a")
    answers.failing = "peers"
    self.fail(tailscale, "a")
    self.fail(tailscale, "a")
    answers.up, answers.failing = set(), None
    assert self.observe(tailscale, "a") == {"a": "reachable"}
    assert self.observe(tailscale, "a") == {"a": "unreachable"}

  def test_failures_from_the_start_leave_workers_unobserved_once_then_unknown_until_an_observation_succeeds(self, tailscale, answers):
    answers.failing = "peers"
    assert self.fail(tailscale, "a") == {"a": "unobserved"}
    assert self.fail(tailscale, "a") == {"a": "unknown"}
    assert self.fail(tailscale, "a") == {"a": "unknown"}
    answers.up, answers.failing = {"a"}, None
    assert self.observe(tailscale, "a") == {"a": "reachable"}

  def test_an_observation_that_succeeds_between_failures_starts_the_count_again(self, tailscale, answers):
    answers.up = {"a"}
    self.observe(tailscale, "a")
    answers.failing = "peers"
    self.fail(tailscale, "a")
    answers.failing = None
    self.observe(tailscale, "a")
    answers.failing = "peers"
    assert self.fail(tailscale, "a") == {"a": "reachable"}

  def test_a_manager_cut_off_whose_observation_then_fails_stays_cut_off(self, tailscale, answers):
    answers.up = {"a"}
    self.observe(tailscale, "a")
    answers.up, answers.connected = set(), False
    self.observe(tailscale, "a")
    answers.failing = "peers"
    assert self.fail(tailscale, "a") == {"a": "unknown"}

  def test_a_worker_left_out_of_an_observation_keeps_what_was_found_until_it_is_forgotten(self, tailscale, answers):
    answers.up = {"a", "b"}
    self.observe(tailscale, "a", "b")
    self.observe(tailscale, "a")
    assert (tailscale.ssh("b"), tailscale.address("b")) == ("reachable", "100.64.0.3")
    asyncio.run(tailscale.forget("b"))
    assert (tailscale.ssh("b"), tailscale.address("b")) == ("unobserved", None)
    assert (tailscale.ssh("a"), tailscale.address("a")) == ("reachable", "100.64.0.2")

  def test_retaining_the_configured_workers_forgets_the_others(self, tailscale, answers):
    answers.up = {"a", "b"}
    self.observe(tailscale, "a", "b")
    tailscale._conns["b"] = object()
    asyncio.run(tailscale.retain(["a"]))
    assert (tailscale.ssh("a"), tailscale.address("a")) == ("reachable", "100.64.0.2")
    assert (tailscale.ssh("b"), tailscale.address("b")) == ("unobserved", None)
    assert tailscale.evicted == ["b"]

  def test_a_worker_asked_on_its_own_during_an_observation_keeps_its_answer(self, tailscale, answers, monkeypatch):
    answers.up = {"a", "b"}
    asked = tailscale.answers

    async def scenario():
      reached, gate = asyncio.Event(), asyncio.Event()

      async def answering(address):
        if address == "100.64.0.2":
          reached.set()
          await gate.wait()
        return await asked(address)

      monkeypatch.setattr(tailscale, "answers", answering)
      observing = asyncio.create_task(tailscale.observe_workers(["a"]))
      await reached.wait()
      await tailscale.observe_worker("b")
      gate.set()
      await observing

    asyncio.run(scenario())
    assert (tailscale.ssh("b"), tailscale.address("b")) == ("reachable", "100.64.0.3")
    assert (tailscale.ssh("a"), tailscale.address("a")) == ("reachable", "100.64.0.2")

  def test_a_worker_the_tailnet_stops_listing_loses_its_address(self, tailscale, answers):
    answers.up = {"a"}
    self.observe(tailscale, "a")
    answers.listed = {}
    assert self.observe(tailscale, "a") == {"a": "unreachable"}
    assert tailscale.address("a") is None

  def test_a_worker_given_another_machine_during_an_observation_waits_for_the_next(self, tailscale, answers, monkeypatch):
    answers.up, answers.recorded = {"a", "b"}, {"a": "node-old", "b": "node-b"}

    async def answering(address):
      answers.recorded = {"a": "node-a", "b": "node-b"}
      return True

    monkeypatch.setattr(tailscale, "answers", answering)
    assert self.observe(tailscale, "a", "b") == {"a": "unobserved", "b": "reachable"}
    assert tailscale.mismatch("a") is None
    assert self.observe(tailscale, "a") == {"a": "reachable"}

  def test_clearing_closes_every_connection_and_leaves_every_worker_unobserved(self, tailscale, answers):
    answers.up = {"a", "b"}
    self.observe(tailscale, "a", "b")
    tailscale._conns["a"] = object()
    asyncio.run(tailscale.clear())
    assert tailscale.evicted == ["a"]
    assert [(tailscale.ssh(name), tailscale.address(name)) for name in "ab"] == [("unobserved", None)] * 2

  def test_no_workers_is_nothing_to_ask(self, tailscale, answers):
    assert self.observe(tailscale) == {} and answers.asked == []

  def test_one_worker_looked_at_now_is_reachable_with_its_address_when_it_answers(self, tailscale, answers):
    answers.up = set()
    self.observe(tailscale, "a")
    self.observe(tailscale, "a")
    assert tailscale.ssh("a") == "unreachable"
    answers.up = {"a"}
    asyncio.run(tailscale.observe_worker("a"))
    assert (tailscale.ssh("a"), tailscale.address("a")) == ("reachable", "100.64.0.2")
    answers.up = set()
    assert self.observe(tailscale, "a") == {"a": "reachable"}

  @pytest.mark.parametrize("listed", [True, False], ids=["silent", "not listed"])
  def test_one_worker_that_does_not_answer_or_is_not_listed_is_left_as_it_was(self, tailscale, answers, listed):
    answers.up = {"a"}
    self.observe(tailscale, "a")
    answers.up = set()
    if not listed:
      answers.listed = {}
    asyncio.run(tailscale.observe_worker("a"))
    assert tailscale.ssh("a") == "reachable"

  @pytest.mark.parametrize("listed, mismatch", [
      ({"new": "100.64.0.2"}, Mismatch("renamed", "new")),
      ({"a": "100.64.0.9"}, Mismatch("replaced")),
      ({"a": "100.64.0.9", "new": "100.64.0.2"}, Mismatch("replaced")),
      ({}, None),
  ], ids=["its machine has another name", "another machine has its name", "both", "neither is listed"])
  def test_a_worker_whose_machine_is_not_there_under_its_name_is_unreachable_and_never_asked(
          self, tailscale, answers, monkeypatch, listed, mismatch):
    ids = {"100.64.0.2": "mine", "100.64.0.9": "other"}
    monkeypatch.setattr(tailscale, "peers", lambda: {name: Machine(ip, ids[ip]) for name, ip in answers.listed.items()})
    answers.recorded, answers.up, answers.listed = {"a": "mine"}, {"a", "new"}, {"a": "100.64.0.2"}
    assert self.observe(tailscale, "a") == {"a": "reachable"} and tailscale.mismatch("a") is None
    answers.listed, answers.asked = listed, []
    assert self.observe(tailscale, "a") == {"a": "unreachable"}
    assert asyncio.run(tailscale.observe_worker("a")) is False
    assert (tailscale.mismatch("a"), tailscale.address("a"), answers.asked) == (mismatch, None, [])
    answers.listed = {"a": "100.64.0.2"}
    assert self.observe(tailscale, "a") == {"a": "reachable"} and tailscale.mismatch("a") is None


class TestConnection:
  """Which machine `_get_conn` connects to."""

  @pytest.fixture
  def tailnet(self, tailscale, monkeypatch):
    state = SimpleNamespace(peers={"a": Machine("100.64.0.2", "mine")}, recorded={"a": "mine"}, connected=[])

    async def connect(host, **options):
      state.connected.append((host, options["proxy_command"]))
      return FakeConn()

    async def answers(address):
      return True

    monkeypatch.setattr(tailscale_module.asyncssh, "connect", connect)
    monkeypatch.setattr(tailscale_module, "recorded_machines", lambda hostnames: state.recorded)
    monkeypatch.setattr(tailscale, "peers", lambda: state.peers)
    monkeypatch.setattr(tailscale, "answers", answers)
    monkeypatch.setattr(tailscale, "connected", lambda: True)
    executor = ThreadPoolExecutor(max_workers=1)
    token = active_executor.set(executor)
    yield state
    active_executor.reset(token)
    executor.shutdown()

  async def test_it_is_the_workers_own_by_its_address_also_before_a_first_observation(self, tailscale, tailnet):
    conn = await tailscale._get_conn("a")
    assert await tailscale._get_conn("a") is conn
    assert tailnet.connected == [("100.64.0.2", ["tailscale", "nc", "100.64.0.2", "22"])]

  @pytest.mark.parametrize("peers, reason", [
      ({"a": Machine("100.64.0.9", "other")}, "another machine now has its name in Tailscale"),
      ({"new": Machine("100.64.0.2", "mine")}, "its machine is now called new in Tailscale"),
      ({}, "the tailnet doesn't list it")])
  async def test_without_its_own_machine_there_is_no_connection(self, tailscale, tailnet, peers, reason):
    tailnet.peers = peers
    with pytest.raises(CommandError, match=f"Error connecting to a: {reason}"):
      await tailscale.exec_command("a", "docker ps")
    with pytest.raises(CommandError, match=f"Error connecting to a: {reason}"):
      await tailscale.sync_file("a", __file__, "/opt/sage/x")
    assert tailnet.connected == []

  async def test_a_worker_given_another_machine_leaves_the_connection_to_the_one_it_had(self, tailscale, tailnet, monkeypatch):
    async def evict(hostname, conn=None):
      tailscale._conns.pop(hostname, None)

    monkeypatch.setattr(tailscale, "_evict", evict)
    old = await tailscale._get_conn("a")
    tailnet.peers, tailnet.recorded = {"a": Machine("100.64.0.9", "new")}, {"a": "new"}
    await tailscale.observe_worker("a")
    conn = await tailscale._get_conn("a")
    assert conn is not old and [address for address, _ in tailnet.connected] == ["100.64.0.2", "100.64.0.9"]
    assert await tailscale._get_conn("a") is conn

  async def test_a_worker_that_breaks_refuses_the_next_command_though_its_connection_is_open(self, tailscale, tailnet):
    await tailscale._get_conn("a")
    tailnet.peers = {"new": Machine("100.64.0.2", "mine")}
    await tailscale.observe_workers(["a"])
    with pytest.raises(ConnectionError, match="now called new"):
      await tailscale._get_conn("a")


class TestOwnerCheck:
  """What runs on the machine itself ahead of every command and upload."""

  @pytest.fixture(autouse=True)
  def checked(self, without_owner_check, monkeypatch):
    monkeypatch.setattr(tailscale_module, "owner_check", owner_check)
    monkeypatch.setattr(tailscale_module, "Instance", SimpleNamespace(get=lambda: SimpleNamespace(id="me")))
    monkeypatch.setattr(tailscale_module, "recorded_machines", lambda hostnames: {HOST: "n1"})
    return owner_check_command(config.WORKER_HOME_DIR, "me", HOST, "n1")

  async def test_it_comes_first_in_every_command_and_stop(self, tailscale, checked):
    conn = FakeConn(FakeProcess(), FakeProcess(), FakeProcess())
    use(tailscale, conn, conn, conn)
    await tailscale.exec_command(HOST, "docker ps")
    await tailscale.exec_command(HOST, "docker ps", unit="sage-worker")
    await tailscale.stop_worker_units(HOST)
    assert [sent.startswith(f"{checked}; ") for sent, _ in conn.calls] == [True] * 3
    assert tailscale.owned(HOST) and tailscale.withheld(HOST) is None

  async def test_unclaimed_work_goes_without_it(self, tailscale, checked):
    conn = FakeConn(FakeProcess())
    use(tailscale, conn)
    with unclaimed():
      await tailscale.exec_command(HOST, "docker ps")
    assert checked not in conn.calls[0][0]

  async def test_a_machine_that_is_not_the_workers_is_told_apart_from_a_command_that_fails(self, tailscale):
    with pytest.raises(NotOwned, match="Nothing was done on worker-1: its machine isn't set up as this worker."):
      await run(tailscale, FakeProcess([f"{NOT_OWNED}\n"], status=NOT_OWNED_STATUS))
    assert (tailscale.owned(HOST), tailscale.withheld(HOST)) == (False, "its machine isn't set up as this worker")
    with pytest.raises(CommandError, match="exit code 86") as raised:
      await run(tailscale, FakeProcess(["its own\n"], status=NOT_OWNED_STATUS))
    assert not isinstance(raised.value, NotOwned) and tailscale.owned(HOST)

  @pytest.mark.parametrize("status, written", [(0, True), (NOT_OWNED_STATUS, False)])
  async def test_an_upload_writes_only_to_the_workers_own_machine(self, tailscale, template, checked, status, written):
    connection, asked = FakeSftpConnection(), []

    async def answer(command):
      asked.append(command)
      return SimpleNamespace(exit_status=status)

    connection.run = answer
    use(tailscale, connection)
    if written:
      await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"})
    else:
      with pytest.raises(NotOwned):
        await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"})
    assert (asked, DESTINATION in connection.sftp.files, connection.starts) == ([checked], written, int(written))
    assert tailscale.owned(HOST) is written

  @pytest.mark.parametrize("status", [1, 2, 127, -1, None])
  async def test_an_upload_whose_check_did_not_end_as_it_should_writes_nothing(self, tailscale, template, status):
    connection = FakeSftpConnection()

    async def answer(command):
      return SimpleNamespace(exit_status=status)

    connection.run = answer
    use(tailscale, connection)
    with pytest.raises(CommandError, match="could not be checked") as raised:
      await tailscale.sync_file(HOST, template, DESTINATION, {"CONTENT": "new"})
    assert not isinstance(raised.value, NotOwned) and connection.starts == 0 and tailscale.owned(HOST)

  async def test_a_machine_that_is_the_workers_again_and_a_forgotten_worker_are_not_held(self, tailscale):
    for clears in (lambda: run(tailscale, FakeProcess()), lambda: tailscale.forget(HOST)):
      with pytest.raises(NotOwned):
        await run(tailscale, FakeProcess([f"{NOT_OWNED}\n"], status=NOT_OWNED_STATUS))
      await clears()
      assert tailscale.owned(HOST)


class TestRefreshPaths:
  @pytest.fixture
  def pings(self, tailscale, monkeypatch):
    """What each peer's ping gives, by IP, and which were pinged."""
    state = SimpleNamespace(gives={}, asked=[])

    async def ping(target):
      state.asked.append(target)
      return state.gives.get(target)

    monkeypatch.setattr(tailscale, "ping", ping)
    return state

  async def test_the_peers_asked_are_pinged_and_their_paths_kept(self, tailscale, pings):
    pings.gives = {"100.64.0.1": "direct", "100.64.0.2": "relay blr"}
    await tailscale.refresh_paths(["100.64.0.1", "100.64.0.2"])
    assert sorted(pings.asked) == ["100.64.0.1", "100.64.0.2"]
    assert tailscale.path("100.64.0.1") == "direct"
    assert tailscale.path("100.64.0.2") == "relay blr"

  async def test_the_latest_ping_replaces_the_path_before(self, tailscale, pings):
    pings.gives = {"100.64.0.1": "relay blr"}
    await tailscale.refresh_paths(["100.64.0.1"])
    pings.gives = {"100.64.0.1": "direct"}
    await tailscale.refresh_paths(["100.64.0.1"])
    assert tailscale.path("100.64.0.1") == "direct"

  async def test_a_peer_that_stops_answering_loses_its_path(self, tailscale, pings):
    pings.gives = {"100.64.0.1": "direct", "100.64.0.2": "direct"}
    await tailscale.refresh_paths(["100.64.0.1", "100.64.0.2"])
    pings.gives = {"100.64.0.2": "direct"}
    await tailscale.refresh_paths(["100.64.0.1", "100.64.0.2"])
    assert tailscale.path("100.64.0.1") is None
    assert tailscale.path("100.64.0.2") == "direct"

  async def test_a_peer_that_is_not_asked_loses_its_path(self, tailscale, pings):
    tailscale._paths = {"100.64.0.9": "relay blr"}
    await tailscale.refresh_paths(["100.64.0.1"])
    assert tailscale.path("100.64.0.9") is None
