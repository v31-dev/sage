import logging
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone

import config
from services.base import Base
from utils.common import utcnow

logger = logging.getLogger(__name__)

# Telegraf reports the container labels it includes as tags, beside tags of its own; Sage's labels share this prefix.
LABEL_PREFIX = "sage."


@dataclass(frozen=True)
class ContainerReading:
  """One container as Telegraf saw it, with the Sage labels it carries. Times are nanoseconds since the epoch (the
  worker's clock); `finished_at` is absent for a container that never stopped."""
  name: str
  status: str
  image: str
  labels: dict[str, str]
  exit_code: int | None
  oom_killed: bool
  started_at: int | None
  finished_at: int | None
  health: str | None
  cpu_percent: float | None
  mem_bytes: int | None
  net_rx_bytes: int | None
  net_tx_bytes: int | None
  # Health checks failed in a row, while Docker reports a health.
  failing_streak: int | None = None
  # None without a memory limit of its own.
  mem_limit: int | None = None


@dataclass(frozen=True)
class HostReading:
  """The worker host. Network bytes are counters summed over the physical interfaces."""
  cpu_idle_percent: float | None
  cores: int | None
  mem_total: int | None
  mem_used: int | None
  mem_cached: int | None
  mem_available: int | None
  load1: float | None
  load5: float | None
  load15: float | None
  disk_total: int | None
  disk_used: int | None
  net_rx_bytes: int | None
  net_tx_bytes: int | None


@dataclass(frozen=True)
class Snapshot:
  """Everything gathered in one interval. `at` is the worker's clock; `traefik_reachable` is
  None when the report carried no check, and `docker_start` (`name_docker_start`) is None when the report carried none."""
  at: datetime
  host: HostReading
  containers: dict[str, ContainerReading]
  traefik_reachable: bool | None
  docker_start: str | None = None


@dataclass(frozen=True)
class Received:
  """The newest snapshot of a worker and when the manager received it (the manager's clock)."""
  arrived_at: datetime
  snapshot: Snapshot


@dataclass(frozen=True)
class Arrival:
  """What a report changed: whether it is the first of the worker (or the first after a silence), the
  names of the containers that appeared, vanished or changed state, version, start or health since the
  snapshot held before, and the report now held."""
  resumed: bool
  changed: frozenset[str]
  received: Received


def is_current(arrived_at: datetime, now: datetime) -> bool:
  """Whether a report that arrived at `arrived_at` is recent enough to describe the worker at `now`."""
  return (now - arrived_at).total_seconds() <= config.REPORT_STALE_SECONDS


def container_started_at(received: Received | None, container: str) -> int | None:
  """When the container last started, on the worker's clock (nanoseconds), from a report. None when there is no
  report or it does not list the container."""
  reading = received.snapshot.containers.get(container) if received is not None else None
  return reading.started_at if reading is not None else None


def _fingerprint(container: ContainerReading):
  return (container.status, container.started_at, container.labels, container.health)


def _number(value):
  return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _integer(value):
  value = _number(value)
  return None if value is None else int(value)


def _sum(values):
  values = [value for value in values if value is not None]
  return sum(values) if values else None


def _host(metrics) -> HostReading:
  by_name = {}
  for metric in metrics:
    by_name.setdefault(metric["name"], []).append(metric)

  def fields(name):
    return by_name[name][0]["fields"] if name in by_name else {}

  interfaces = [m["fields"] for m in by_name.get("net", []) if m["tags"].get("interface") != "all"]
  return HostReading(
      cpu_idle_percent=_number(fields("cpu").get("usage_idle")),
      cores=_integer(fields("system").get("n_cpus")),
      mem_total=_integer(fields("mem").get("total")),
      mem_used=_integer(fields("mem").get("used")),
      mem_cached=_integer(fields("mem").get("cached")),
      mem_available=_integer(fields("mem").get("available")),
      load1=_number(fields("system").get("load1")),
      load5=_number(fields("system").get("load5")),
      load15=_number(fields("system").get("load15")),
      disk_total=_integer(fields("disk").get("total")),
      disk_used=_integer(fields("disk").get("used")),
      net_rx_bytes=_sum(_integer(i.get("bytes_recv")) for i in interfaces),
      net_tx_bytes=_sum(_integer(i.get("bytes_sent")) for i in interfaces),
  )


def _field(measurements, measurement, key):
  return measurements[measurement]["fields"].get(key) if measurement in measurements else None


def _own_limit(limit: int | None, mem_total: int | None) -> int | None:
  """A container's memory limit; None without one, when Docker gives the machine's memory, or 0 for a stopped one."""
  return limit if limit and mem_total and limit < mem_total else None


def _containers(metrics, mem_total: int | None) -> dict[str, ContainerReading]:
  by_container = {}
  for metric in metrics:
    if metric["name"].startswith("docker_container_") and "container_name" in metric["tags"]:
      by_container.setdefault(metric["tags"]["container_name"], {})[metric["name"]] = metric

  containers = {}
  for name, measurements in by_container.items():
    status = measurements.get("docker_container_status")
    if status is None:
      continue
    fields = status["fields"]
    tags = status["tags"]
    containers[name] = ContainerReading(
        name=name,
        status=str(tags.get("container_status", "")),
        image=str(tags.get("container_image", "")),
        labels={tag: value for tag, value in tags.items() if tag.startswith(LABEL_PREFIX)},
        exit_code=_integer(fields.get("exitcode")),
        oom_killed=fields.get("oomkilled") is True,
        started_at=_integer(fields.get("started_at")),
        finished_at=_integer(fields.get("finished_at")),
        health=_field(measurements, "docker_container_health", "health_status"),
        failing_streak=_integer(_field(measurements, "docker_container_health", "failing_streak")),
        cpu_percent=_number(_field(measurements, "docker_container_cpu", "usage_percent")),
        mem_bytes=_integer(_field(measurements, "docker_container_mem", "usage")),
        mem_limit=_own_limit(_integer(_field(measurements, "docker_container_mem", "limit")), mem_total),
        net_rx_bytes=_integer(_field(measurements, "docker_container_net", "rx_bytes")),
        net_tx_bytes=_integer(_field(measurements, "docker_container_net", "tx_bytes")),
    )
  return containers


def parse_batch(batch) -> dict[int, list[dict]]:
  """The metrics of a Telegraf batch (the JSON of the `http` output) by gather. A batch holds one gather when
  everything is live, several after an outage of the manager, and part of one when Telegraf sent it while the gather
  ran.

  The metrics of one gather carry timestamps a second or two apart (the Docker input takes a while), so a gather is
  every metric in the same interval-sized bucket of the worker's clock, keyed by that bucket.
  Raises ValueError for a batch that is not Telegraf's JSON."""
  if not isinstance(batch, dict) or not isinstance(batch.get("metrics"), list):
    raise ValueError("expected an object with a list of metrics")

  bucket_ms = config.REPORT_INTERVAL_SECONDS * 1000
  buckets: dict[int, list] = {}
  for metric in batch["metrics"]:
    if (not isinstance(metric, dict) or not isinstance(metric.get("name"), str)
            or not isinstance(metric.get("tags"), dict) or not isinstance(metric.get("fields"), dict)
            or _integer(metric.get("timestamp")) is None):
      raise ValueError("a metric needs a name, tags, fields and a timestamp")
    buckets.setdefault(int(metric["timestamp"]) // bucket_ms, []).append(metric)
  return buckets


def name_docker_start(boot_id: str, docker_pid: str) -> str | None:
  """What names the start of a worker's Docker: the worker's boot id with the process of its dockerd, or the boot id alone
  where that isn't known; None without a boot id."""
  if not boot_id:
    return None
  return f"{boot_id}:{docker_pid}" if docker_pid else boot_id


def _text(metrics, name: str) -> str:
  """The stripped text a metric of one value holds; empty without one."""
  value = next((m["fields"].get("value") for m in metrics if m["name"] == name), None)
  return value.strip() if isinstance(value, str) else ""


def snapshot(metrics) -> Snapshot:
  """The snapshot of one gather's metrics."""
  check = next((m for m in metrics if m["name"] == "net_response"), None)
  host = _host(metrics)
  return Snapshot(
      at=datetime.fromtimestamp(min(m["timestamp"] for m in metrics) / 1000, tz=timezone.utc).replace(tzinfo=None),
      host=host,
      containers=_containers(metrics, host.mem_total),
      traefik_reachable=None if check is None else check["fields"].get("result_code") == 0,
      docker_start=name_docker_start(_text(metrics, "boot"), _text(metrics, "docker_pid")),
  )


class WorkerReports(Base):
  """The snapshots Telegraf reported for each worker, the newest REPORT_HISTORY_SIZE of them, in memory. The report
  route fills it and decides nothing; the operation queue reads it. `started` is when the manager started: a worker
  that has not reported is given a grace after it."""

  def __init__(self):
    super().__init__()
    self.started = utcnow()
    self._history: dict[str, deque[Received]] = {}
    self._open: dict[str, tuple[datetime, int, list[dict]]] = {}
    self._unknown: set[str] = set()

  def assemble(self, hostname: str, gathers: dict[int, list[dict]]) -> list[Snapshot]:
    """The snapshots of the worker's gathers that are complete, oldest first. Telegraf sends on a timer that is not
    aligned with its gathers, so one gather can arrive in two reports: the newest gather is held, with its arrival,
    and joined with the rest of it a later report brings; it is complete once a later gather arrives. A held gather
    whose arrival is no longer current is dropped."""
    now = utcnow()
    with self.lock:
      held = self._open.pop(hostname, None)
      if held is not None and is_current(held[0], now):
        gathers = {**gathers, held[1]: held[2] + gathers.get(held[1], [])}
      if not gathers:
        return []
      newest = max(gathers)
      self._open[hostname] = (now, newest, gathers[newest])
    return [snapshot(gathers[bucket]) for bucket in sorted(gathers) if bucket != newest]

  def accept(self, hostname: str, snapshots: list[Snapshot]) -> Arrival | None:
    """Keep the snapshots of the batch gathered after the newest one held, and say what the newest changed. A batch
    with none (a replay arriving late, or the same snapshot again) is ignored and gives None, so a replay does not
    make what is held look recently received."""
    now = utcnow()
    with self.lock:
      held = self._history.get(hostname)
      current = held[-1] if held else None
      fresh = [snapshot for snapshot in snapshots if current is None or snapshot.at > current.snapshot.at]
      if not fresh:
        return None
      held = self._history.setdefault(hostname, deque(maxlen=config.REPORT_HISTORY_SIZE))
      held.extend(Received(now, snapshot) for snapshot in fresh)
      received = held[-1]
    newest = received.snapshot
    if current is None:
      changed = frozenset(newest.containers)
    else:
      before = {name: _fingerprint(c) for name, c in current.snapshot.containers.items()}
      after = {name: _fingerprint(c) for name, c in newest.containers.items()}
      changed = frozenset(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
    silence = config.REPORT_INTERVAL_SECONDS * 3
    resumed = current is None or (now - current.arrived_at).total_seconds() > silence
    return Arrival(resumed, changed, received)

  def first_unknown(self, hostname: str) -> bool:
    """True the first time a report sent with that name is refused, so it is logged once. At most
    REPORT_UNKNOWN_LIMIT names are remembered; past that the memory starts over."""
    with self.lock:
      if hostname in self._unknown:
        return False
      if len(self._unknown) >= config.REPORT_UNKNOWN_LIMIT:
        self._unknown.clear()
      self._unknown.add(hostname)
      return True

  def latest(self, hostname: str) -> Received | None:
    with self.lock:
      held = self._history.get(hostname)
      return held[-1] if held else None

  def history(self, hostname: str) -> list[Received]:
    """The snapshots held for the worker, oldest first."""
    with self.lock:
      return list(self._history.get(hostname, ()))

  def current(self, hostname: str) -> Received | None:
    """The newest report, if it is recent enough to describe the worker now."""
    received = self.latest(hostname)
    if received is None or not is_current(received.arrived_at, utcnow()):
      return None
    return received

  def started_at(self, hostname: str, container: str, current: bool = True) -> int | None:
    """When the container last started, on the worker's clock (nanoseconds), from the current report or,
    with `current` false, from the newest one however old. None when the report does not list it."""
    return container_started_at(self.current(hostname) if current else self.latest(hostname), container)

  def memory_limit(self, hostname: str, container: str) -> int | None:
    """The container's memory limit in bytes from the newest report, however old; None without one or while it is
    stopped."""
    received = self.latest(hostname)
    reading = received.snapshot.containers.get(container) if received is not None else None
    return reading.mem_limit if reading is not None else None

  def silent_for(self, hostname: str) -> float:
    """Seconds since the worker last reported, or since the manager started if it has not."""
    received = self.latest(hostname)
    since = received.arrived_at if received is not None else self.started
    return (utcnow() - since).total_seconds()

  def forget(self, hostname: str):
    with self.lock:
      self._history.pop(hostname, None)
      self._open.pop(hostname, None)

  def clear(self):
    """Drops what is held of every worker, as when the Manager starts: after a platform restore."""
    with self.lock:
      self.started = utcnow()
      self._history.clear()
      self._open.clear()

  def retain(self, hostnames):
    """Drops what is held of every worker but `hostnames`, the rows there are."""
    kept = set(hostnames)
    with self.lock:
      for held in (self._history, self._open):
        for hostname in held.keys() - kept:
          del held[hostname]
