import asyncio
import contextlib
import json
import logging
import math
import os
import posixpath
import re
import secrets
import shlex
import subprocess
import time
from pathlib import Path

import asyncssh

import config
from services.base import Base
from services.containers.placement import UNIT_PREFIX
from services.workers.rendering import BUILD_UNIT, PRUNE_UNIT, WORKER_UNIT
from utils.cancel import TaskCancelled, cancel_token, shield_cancel
from utils.common import dict_to_obj, fill, new_id, stop_unit_command
from utils.executor import run_in_executor_with_context

logger = logging.getLogger(__name__)

SSH_USER = "root"
CMD_UNIT_PREFIX = "sage-cmd"


def next_online(was_online: bool | None, answered: bool, misses: int) -> tuple[bool | None, int]:
  """A worker's online state after one check (None: not known yet), and the checks missed in a row: online at
  the first answer, offline once OFFLINE_AFTER_MISSED_CHECKS in a row have gone unanswered, as it was until then."""
  if answered:
    return True, 0
  misses += 1
  return (was_online if misses < config.OFFLINE_AFTER_MISSED_CHECKS else False), misses


def ping_path(output: str) -> str | None:
  """How the answer to a `tailscale ping` reached the manager: "direct", or "relay" (with the region for a
  DERP relay). None when the output holds no answer."""
  match = re.search(r"^pong from .* via (\S+)", output, re.MULTILINE)
  if match is None:
    return None
  via = match.group(1)
  region = re.fullmatch(r"DERP\(([\w-]+)\)", via)
  if region:
    return f"relay {region.group(1)}"
  return "direct" if re.fullmatch(r"[0-9a-fA-F.:\[\]]+:\d+", via) else "relay"


# sysexits.h: a temporary failure, which a worker script exits with when trying again can work.
EX_TEMPFAIL = 75


# The failures that mean the connection itself is gone, so the pool drops it; any other leaves it to the other tasks.
LOST = (OSError, asyncssh.DisconnectError, asyncssh.SFTPConnectionLost, asyncssh.SFTPNoConnection)


def is_lost(error: BaseException, conn=None) -> bool:
  """Whether `error` means the pooled SSH connection itself is gone and should be evicted. `TimeoutError` is an
  `OSError` subclass, so it is excluded; `ChannelOpenError` only counts once the connection is closed."""
  if isinstance(error, TimeoutError):
    return False
  if isinstance(error, asyncssh.ChannelOpenError):
    return conn is not None and conn.is_closed()
  return isinstance(error, LOST)


class CommandError(Exception):
  """A worker could not be reached, or a command on it failed; `transient` when trying again can work: the connection
  failed, or the command exited with `EX_TEMPFAIL`."""

  def __init__(self, message: str, transient: bool = False):
    super().__init__(message)
    self.transient = transient


class Tailscale(Base):
  def __init__(self):
    super().__init__()

    self.uds = "/var/run/tailscale/tailscaled.sock"
    # Pooled SSH connections per worker
    self._conns: dict[str, asyncssh.SSHClientConnection] = {}
    self._conn_locks: dict[str, asyncio.Lock] = {}
    self._misses: dict[str, int] = {}
    # How each peer (by Tailscale IP) was reached at the last `refresh_paths`.
    self._paths: dict[str, str] = {}
    # What the last `observe_workers` found of each worker: its SSH server's answer and its address in the tailnet.
    self._ssh: dict[str, str] = {}
    self._addresses: dict[str, str] = {}
    # Every machine with an address the tailnet listed at the last `observe_workers`, hostname to address; None until
    # a first listing.
    self._peers: dict[str, str] | None = None
    # Whether the manager's own node was connected to the tailnet (None until known), and the observations failed in a
    # row since it was last known.
    self._connected: bool | None = None
    self._failures = 0
    # The manager's own address in the tailnet, which can't change while it runs: the entrypoint starts it only once
    # the node has one.
    try:
      result = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
      raise Exception("Tailscale ip timed out after 10s (tailscaled unresponsive?).")
    self._ip = result.stdout.strip()
    if not self._ip:
      raise Exception("Failed to get Tailscale IP address.")
    logger.info(f"Tailscale IP address: {self._ip}")

  async def _get_conn(self, hostname):
    """Return a live pooled SSH connection to `hostname`, connecting if needed."""
    conn = self._conns.get(hostname)
    if conn is not None and not conn.is_closed():
      return conn
    lock = self._conn_locks.setdefault(hostname, asyncio.Lock())
    async with lock:
      conn = self._conns.get(hostname)
      if conn is not None and not conn.is_closed():
        return conn
      # keepalive: ping every 30s, drop after ~90s of silence, so a silently
      # dead pooled connection is detected (is_closed) and reconnected instead
      # of hanging the next command, and idle connections stay NAT/firewall-warm.
      # tailscaled runs in userspace mode, so there is no route into the tailnet;
      # `tailscale nc` carries the connection through tailscaled instead.
      conn = await asyncssh.connect(
          hostname, username=SSH_USER, known_hosts=None, connect_timeout=30,
          keepalive_interval=30, keepalive_count_max=3,
          proxy_command=["tailscale", "nc", hostname, "22"])
      self._conns[hostname] = conn
      return conn

  async def _evict(self, hostname, conn=None):
    """Drop a pooled connection (after an error) and wait for it to close: `conn`, taken out of the pool only while it
    is the one pooled, or else the worker's pooled one."""
    if conn is None:
      conn = self._conns.pop(hostname, None)
    elif self._conns.get(hostname) is conn:
      del self._conns[hostname]
    if conn is None:
      return
    with contextlib.suppress(Exception):
      conn.close()
      await asyncio.wait_for(conn.wait_closed(), config.SSH_CLOSE_WAIT_SECONDS)

  async def forget(self, hostname):
    """Close the pooled connection of a worker that is no longer managed, and drop its lock and what was observed of
    it."""
    await self._evict(hostname)
    self._conn_locks.pop(hostname, None)
    with self.lock:
      for held in (self._ssh, self._addresses, self._misses):
        held.pop(hostname, None)

  async def retain(self, hostnames: list[str]):
    """Forgets (`forget`) every worker held here that is not among `hostnames`, the workers now configured."""
    with self.lock:
      gone = (set(self._ssh) | set(self._addresses) | set(self._misses) | set(self._conns)) - set(hostnames)
    for hostname in sorted(gone):
      await self.forget(hostname)

  async def close(self):
    """Close every pooled connection and wait for them to close, so none is left to be torn down
    after the event loop has stopped. One that fails to close does not stop the others."""
    connections = list(self._conns.values())
    self._conns.clear()
    for connection in connections:
      with contextlib.suppress(Exception):
        connection.close()
    await asyncio.gather(*(connection.wait_closed() for connection in connections), return_exceptions=True)

  def status(self, timeout: float = 10):
    try:
      result = subprocess.run(
          ["tailscale", "status", "--json"],
          capture_output=True, text=True, timeout=timeout,
      )
    except subprocess.TimeoutExpired:
      raise Exception(f"Tailscale status timed out after {timeout:g}s (tailscaled unresponsive?).")
    if result.returncode != 0:
      raise Exception(f"Tailscale status failed: {result.stderr.strip()}")
    return json.loads(result.stdout)

  def connected(self) -> bool:
    """Whether the manager's own node is connected to the tailnet's coordination server."""
    return bool(self.status().get("Self", {}).get("Online"))

  async def reachable(self, hostname: str) -> bool:
    """Whether the worker's SSH server sends its banner through `tailscale nc`, the path commands take."""
    process = await asyncio.create_subprocess_exec(
        "tailscale", "nc", hostname, "22",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
      banner = await asyncio.wait_for(process.stdout.readline(), config.SSH_BANNER_TIMEOUT_SECONDS)
    except TimeoutError:
      return False
    finally:
      with contextlib.suppress(ProcessLookupError):
        process.kill()
      await process.wait()
    return banner.startswith(b"SSH-")

  async def ping(self, target: str) -> str | None:
    """How a peer's answer to `tailscale ping` reached the manager (`ping_path`): None when it did not
    answer, or its answer did not say."""
    process = await asyncio.create_subprocess_exec(
        "tailscale", "ping", "-c", "1", f"--timeout={config.PING_TIMEOUT_SECONDS}s", target,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
      output, _ = await asyncio.wait_for(process.communicate(), config.PING_TIMEOUT_SECONDS + 5)
    except TimeoutError:
      process.kill()
      await process.wait()
      return None
    return ping_path(output.decode(errors="replace")) if process.returncode == 0 else None

  def path(self, target: str) -> str | None:
    """How the peer with that Tailscale IP was reached at the last `refresh_paths`: "direct", or "relay" with
    its region. None when it was not asked, did not answer, or its answer did not say."""
    return self._paths.get(target)

  async def refresh_paths(self, ips: list[str]):
    """Ping the peers with these Tailscale IPs and keep how each is reached (`path`)."""
    paths = await asyncio.gather(*(self.ping(ip) for ip in ips))
    self._paths = {ip: path for ip, path in zip(ips, paths) if path}

  async def observe_workers(self, hostnames: list[str]):
    """Asks each worker's SSH server (`reachable`) and holds what it found, with each one's address in the tailnet:
    reachable at the first answer, unreachable once OFFLINE_AFTER_MISSED_CHECKS checks in a row have gone unanswered
    or when the tailnet does not list it, as it was until then (`next_online`). The manager's own node is cut off
    when no worker answered and it is not connected to the coordination server: a miss then says nothing of the
    workers, every one is unknown, and what was found before and the misses stay as they were. One worker's answer
    shows the manager is in the tailnet, whatever the coordination server, so the others' misses are their own. An
    observation that fails is a miss of the manager's own node: everything stays as it was, and once
    OFFLINE_AFTER_MISSED_CHECKS in a row have failed the manager is cut off; the failure is raised. Only the workers
    it was given are written, so another's answer found meanwhile (`observe_worker`) stays; a worker's entries go with
    `forget` or `retain`. Every machine the tailnet listed is kept too (`listed_peers`)."""
    try:
      machines = {peer.hostname: peer.ip for peer in await run_in_executor_with_context(self.peers)}
      addresses = {hostname: machines[hostname] for hostname in hostnames if hostname in machines}
      listed = [hostname for hostname in hostnames if hostname in addresses]
      answers = dict(zip(listed, await asyncio.gather(*(self.reachable(hostname) for hostname in listed))))
      cut_off = bool(hostnames) and not any(answers.values()) and not await run_in_executor_with_context(self.connected)
    except Exception:
      with self.lock:
        self._connected, self._failures = next_online(self._connected, False, self._failures)
      raise
    if cut_off:
      logger.warning("The manager is not connected to the tailnet; nothing is known of the workers.")
    with self.lock:
      self._connected, self._failures, self._peers = not cut_off, 0, machines
      for hostname in hostnames:
        if hostname in addresses:
          self._addresses[hostname] = addresses[hostname]
        else:
          self._addresses.pop(hostname, None)
      if cut_off:
        return
      for hostname in hostnames:
        if hostname not in answers:
          self._ssh[hostname] = "unreachable"
          self._misses.pop(hostname, None)
          continue
        was = {"reachable": True, "unreachable": False}.get(self._ssh.get(hostname))
        online, self._misses[hostname] = next_online(was, answers[hostname], self._misses.get(hostname, 0))
        self._ssh[hostname] = {True: "reachable", False: "unreachable", None: "unobserved"}[online]

  async def observe_worker(self, hostname: str):
    """Asks one worker's SSH server now, as a workflow on it needs before it goes on: reachable when it answered, with its
    address; otherwise as it was, its misses left to `observe_workers`."""
    peer = next((peer for peer in await run_in_executor_with_context(self.peers) if peer.hostname == hostname), None)
    if peer is not None and await self.reachable(hostname):
      with self.lock:
        self._ssh[hostname], self._addresses[hostname], self._misses[hostname] = "reachable", peer.ip, 0

  def ssh(self, hostname: str) -> str:
    """What the last observation found of the worker's SSH server: reachable, unreachable, unknown (the manager was
    cut off) or unobserved."""
    with self.lock:
      return "unknown" if self._connected is False else self._ssh.get(hostname, "unobserved")

  def address(self, hostname: str) -> str | None:
    """The worker's address in the tailnet at the last observation; None when it was not listed."""
    with self.lock:
      return self._addresses.get(hostname)

  def ip(self) -> str:
    """The manager's own address in the tailnet, found when the service was built."""
    return self._ip

  def peers(self, timeout: float = 10):
    """Every machine of the tailnet that has an address, as objects with hostname and ip; the hostname in lowercase,
    as Sage names a worker (`tailscale nc` resolves a name in any case)."""
    return [
        dict_to_obj({"hostname": peer["HostName"].lower(), "ip": peer["TailscaleIPs"][0]})
        for peer in self.status(timeout).get("Peer", {}).values()
        if peer.get("TailscaleIPs")
    ]

  def listed_peers(self) -> dict[str, str] | None:
    """Every machine with an address the tailnet listed at the last observation, its hostname in lowercase to its
    Tailscale IP; None before a first listing and while the manager is cut off."""
    with self.lock:
      return None if self._connected is False or self._peers is None else dict(self._peers)

  async def _exec_raw(self, hostname: str, command: str, timeout: float = 30):
    """Execute a command directly without `systemd-run`; used only to stop systemd units."""
    wrapped = (
        f'timeout -k {config.COMMAND_KILL_AFTER_SECONDS} {timeout} "${{SHELL:-/bin/sh}}" -c {shlex.quote(command)}')
    return await self._run(hostname, command, wrapped, timeout, listing=True, quiet=True)

  async def _stop_units(self, hostname: str, *names: str):
    _, lines = await self._exec_raw(hostname, stop_unit_command(*names), timeout=30)
    stopped = [line.split()[0] for line in lines if line.strip()]
    if stopped:
      logger.info(f"Stopped running unit(s) on {hostname}: {', '.join(stopped)}.")

  async def stop_unit(self, hostname: str, unit: str):
    """Stops the named systemd unit on the worker; raises unless it is confirmed stopped."""
    await self._stop_units(hostname, f"{unit}.service")

  async def stop_worker_units(self, hostname: str):
    """Stops all worker, prune, build, and container slot units on the worker; raises unless none remain."""
    await self._stop_units(hostname, f"{WORKER_UNIT}.service", f"{PRUNE_UNIT}.service", f"{BUILD_UNIT}.service",
                           f"{UNIT_PREFIX}-*.service")

  async def stop_workload_units(self, hostname: str):
    """Stops all prune, build, and container slot units on the worker (leaving stack/worker units alone); raises
    unless none remain."""
    await self._stop_units(hostname, f"{PRUNE_UNIT}.service", f"{BUILD_UNIT}.service", f"{UNIT_PREFIX}-*.service")

  async def _cancel_unit(self, hostname, name):
    try:
      await self.stop_unit(hostname, name)
    except Exception as stop_error:
      logger.warning(f"The cancelled command on {hostname} may still be running in {name}: {stop_error}")

  @staticmethod
  async def _race_cancel(coro, token, *, prefer_result: bool = False):
    """Run `coro`, racing against `token.wait()` when `token` is active and unshielded. Returns `(True, value)` when
    `coro` finishes (and wins a tie when `prefer_result` is True), or `(False, value_or_none)` when `token` wins."""
    if token is None or token.shielded:
      return True, await coro
    task = asyncio.create_task(coro)
    cancel_wait = asyncio.create_task(token.wait())
    try:
      done, _ = await asyncio.wait((task, cancel_wait), return_when=asyncio.FIRST_COMPLETED)
    except BaseException:
      for t in (task, cancel_wait):
        if not t.done():
          t.cancel()
          with contextlib.suppress(BaseException):
            await t
        elif not t.cancelled():
          t.exception()
      raise
    if cancel_wait in done and (not prefer_result or task not in done):
      result = None
      if not task.done():
        task.cancel()
        with contextlib.suppress(BaseException):
          await task
      elif not task.cancelled() and task.exception() is None:
        result = task.result()
      return False, result
    cancel_wait.cancel()
    with contextlib.suppress(asyncio.CancelledError):
      await cancel_wait
    return True, task.result()

  async def _start_command(self, hostname, command, unit=None):
    """Retry once only on connection loss. After channel open, the worker may have started the unit even if
    its acknowledgement never arrived. Stop it before retrying or reporting failure."""
    def session():
      # AsyncSSH calls the factory after channel open, before sending exec.
      nonlocal process
      process = asyncssh.SSHClientProcess()
      return process

    token = cancel_token.get()
    for attempt in range(2):
      if token is not None:
        token.check()
      try:
        completed, conn = await self._race_cancel(self._get_conn(hostname), token, prefer_result=True)
      except (OSError, asyncssh.Error) as e:
        raise CommandError(f"Error connecting to {hostname}: {e}", transient=True)
      if not completed:
        raise TaskCancelled(shutdown=token.shutdown)
      process = None

      async def _open():
        async with asyncio.timeout(config.SSH_COMMAND_START_SECONDS):
          _, created = await conn.create_session(session, command, errors="replace")
          await created.redirect(stderr=asyncssh.STDOUT)
          return created

      try:
        completed, opened = await self._race_cancel(_open(), token)
        if not completed:
          if opened is not None:
            process = opened
          if process is not None:
            process.close()
            if unit is not None:
              with token.shield():
                await self._cancel_unit(hostname, unit)
          raise TaskCancelled(shutdown=token.shutdown)
        return conn, opened
      except (OSError, asyncssh.Error) as e:
        error = e
      if process is not None:
        process.close()
      lost = is_lost(error, conn)
      if lost or isinstance(error, TimeoutError):
        await self._evict(hostname, conn)
      if lost:
        logger.warning(f"The connection to {hostname} was lost as the command started: {error}")
      detail = str(error)
      if isinstance(error, TimeoutError) and not detail:
        detail = f"startup timed out after {config.SSH_COMMAND_START_SECONDS}s"
      message = f"Error executing command on {hostname}: {detail}"
      if unit is not None and not isinstance(error, asyncssh.ChannelOpenError) and (process is not None or lost):
        try:
          with shield_cancel():
            await self.stop_unit(hostname, unit)
        except Exception as stop_error:
          raise CommandError(f"{message} It may still be running: it could not be stopped ({stop_error}).") from error
        logger.info(f"Stopped {unit}, which may have started.")
      if not lost or attempt == 1:
        raise CommandError(message, transient=True) from error
      logger.info("Starting the command again on a new connection.")

  async def _run(self, hostname, command, wrapped, timeout, unit=None, listing=False, quiet=False):
    token = cancel_token.get()
    if token is not None:
      token.check()
    if not quiet:
      logger.info(f"Executing command on {hostname}: {command}")
    conn, process = await self._start_command(hostname, wrapped, unit)

    output_lines = []
    started = time.monotonic()
    lost = cause = None

    async def _stream():
      async with asyncio.timeout(timeout + config.COMMAND_WAIT_GRACE_SECONDS):
        async for chunk in process.stdout:
          for line in chunk.splitlines():
            if "Warning: client version" in line:
              continue
            output_lines.append(line)
            if not listing:
              logger.info(f"[{hostname}] {line}")
        return await process.wait()

    try:
      completed, result = await self._race_cancel(_stream(), token, prefer_result=True)
      if not completed:
        process.close()
        if unit is not None:
          with token.shield():
            await self._cancel_unit(hostname, unit)
        raise TaskCancelled(shutdown=token.shutdown)
    except (TimeoutError, OSError, asyncssh.Error) as e:
      # Other tasks' commands share the connection: only a lost one goes, and the keepalive closes one that died.
      if is_lost(e):
        await self._evict(hostname, conn)
      lost = (Exception(f"Command on {hostname} timed out after {timeout}s: {command}") if isinstance(e, TimeoutError)
              else CommandError(f"Error executing command on {hostname}: {e}", transient=True))
      cause = e
    finally:
      process.close()

    if lost is None and result.returncode is None:
      lost = CommandError(f"Error executing command on {hostname}: its connection closed before it ended", transient=True)
    if lost is not None:
      if unit is not None:
        try:
          with shield_cancel():
            await self.stop_unit(hostname, unit)
        except Exception as stop_error:
          raise CommandError(f"{lost} It may still be running: it could not be stopped ({stop_error}).") from cause
      raise lost from cause

    status = result.exit_status
    # `timeout` exits 124 at the deadline, or 137 when it had to kill the command
    if status in (124, 137) and time.monotonic() - started >= timeout - 1:
      raise Exception(f"Command on {hostname} timed out after {timeout}s: {command}")
    if status != 0:
      tail = "\n".join(output_lines[-10:])
      raise CommandError(
          f"Error executing command on {hostname}: exit code {status}" + (f"\n{tail}" if tail else ""),
          transient=status == EX_TEMPFAIL)

    return (status, output_lines)

  async def exec_command(self, hostname, command, timeout=300, unit=None, listing=False):
    """
    Execute a command on a worker over the Tailscale SSH server via asyncssh,
    reusing a pooled connection. Every command runs inside a transient systemd unit:
    the deterministic slot `unit` when given (clearing any lingering failed state first),
    or an ephemeral `sage-cmd-*` unit otherwise. Returns (exit_status, output_lines);
    raises on timeout, and `CommandError` on a failed connection or non-zero exit.
    """
    if timeout <= 0:
      raise ValueError(f"timeout must be positive, got {timeout}")  # `timeout 0` would mean no deadline
    name = unit if unit is not None else f"{CMD_UNIT_PREFIX}-{new_id()}"
    runtime_max = math.ceil(timeout) + config.COMMAND_KILL_AFTER_SECONDS + 5
    # Escape `$` as `$$` so systemd-run's default environment-variable expansion does not rewrite shell `${...}`
    # parameter expansions (works on systemd < 254 where `--expand-environment=no` is unavailable).
    inner = (
        f'timeout -k {config.COMMAND_KILL_AFTER_SECONDS} {timeout} "${{SHELL:-/bin/sh}}" -c '
        f'{shlex.quote(command.replace("$", "$$"))}')
    # A unit has no HOME of its own, where Docker keeps its credentials.
    wrapped = (f"systemd-run --quiet --wait --pipe --collect --unit={name} -E HOME "
               f"-p TimeoutStopSec={config.COMMAND_KILL_AFTER_SECONDS} -p RuntimeMaxSec={runtime_max} {inner}")
    if unit is not None:
      wrapped = f"systemctl reset-failed {name}.service 2>/dev/null || true; {wrapped}"
    return await self._run(hostname, command, wrapped, timeout, unit=name, listing=listing)

  async def sync_file(self, hostname, src, dst, keys=None, formatter=None, timeout=120, mode=0o644):
    """
    Copy a single file to a worker via SFTP over the Tailscale SSH server.
    If keys (dict) is given, src is treated as a template and ${VAR} placeholders
    are substituted before upload. If formatter is given, it receives the file
    text (after any substitution) and returns the text to upload. Either one
    reads src as text; with neither, src is copied verbatim. Missing parent
    directories are created.

    The file is created with `mode` (secrets 0o600, scripts 0o700) under a temporary
    name in the worker's temp folder (`WORKER_TMP_DIR`, on the same filesystem as every
    `dst`) and renamed over it: a reader finds the whole old file or the whole new one,
    and `dst` takes `mode` even when an earlier copy had another one.

    `timeout` caps the whole connect+transfer so a wedged sync can't hold a
    task's scope forever. A lost connection is evicted and the copy tried once more on a fresh
    one; any other failure keeps the connection and is not retried.
    """
    if os.path.isdir(src):
      raise Exception(f"src must be a file, not a directory: {src}")

    if keys or formatter:
      with open(src, "r") as f:
        content = f.read()
      if keys:
        content = fill(content, keys)
      if formatter:
        content = formatter(content)
      data = content.encode()
    else:
      data = Path(src).read_bytes()

    remote_dir = posixpath.dirname(dst)

    async def _upload(conn):
      async with conn.start_sftp_client() as sftp:
        for directory in (remote_dir, config.WORKER_TMP_DIR):
          if directory:
            await sftp.makedirs(directory, exist_ok=True)
        temporary = posixpath.join(config.WORKER_TMP_DIR, f"{posixpath.basename(dst)}.{secrets.token_hex(4)}.tmp")
        try:
          async with sftp.open(temporary, "wb", asyncssh.SFTPAttrs(permissions=mode)) as remote_file:
            await remote_file.write(data)
          await sftp.posix_rename(temporary, dst)
        except BaseException:
          with contextlib.suppress(Exception, TimeoutError):
            await asyncio.wait_for(sftp.remove(temporary), config.SSH_CLOSE_WAIT_SECONDS)
          raise

    token = cancel_token.get()
    for attempt in range(2):
      if token is not None:
        token.check()
      try:
        completed, conn = await self._race_cancel(self._get_conn(hostname), token, prefer_result=True)
      except (OSError, asyncssh.Error) as e:
        raise CommandError(f"Error connecting to {hostname}: {e}", transient=True)
      if not completed:
        raise TaskCancelled(shutdown=token.shutdown)
      try:
        completed, _ = await self._race_cancel(asyncio.wait_for(_upload(conn), timeout), token, prefer_result=True)
        if not completed:
          raise TaskCancelled(shutdown=token.shutdown)
        break
      except TimeoutError:
        raise Exception(f"Writing {dst} on {hostname} timed out after {timeout}s.")
      except (OSError, asyncssh.Error) as e:
        if is_lost(e, conn):
          await self._evict(hostname, conn)
          if attempt == 1:
            raise CommandError(f"Error writing {dst} on {hostname}: {e}", transient=True)
        else:
          raise CommandError(f"Error writing {dst} on {hostname}: {e}",
                             transient=isinstance(e, asyncssh.ChannelOpenError))
    logger.info(f"Wrote {dst} on {hostname}.")
