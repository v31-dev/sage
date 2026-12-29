"""The record Sage keeps on a worker for each container it placed there: who owns it, what was last applied, the
verified outcome of the last intentional action and the latest operation. Only the Manager writes it."""
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime

from utils.common import OPAQUE_ID

FORMAT_VERSION = 2
# The files of a placement: its record, and the id of the volume restore that may have left its data incomplete.
RECORD_FILE = "record.json"
INCIDENT_FILE = "restore_incomplete"
CONTRACTS = ("deploy", "stop", "delete", "backup_preserve", "restore_stopped", "restore_live", "reset", "reboot_start")
PHASES = ("executing", "recovering", "settled")
READS = ("unobserved", "present", "absent", "invalid", "unreachable")
GOALS = ("running", "stopped")
RESULTS = ("succeeded", "failed")
OUTCOMES = ("succeeded", "failed", "interrupted")


@dataclass(frozen=True)
class Authority:
  instance_id: str
  state_generation: str
  container_id: str


@dataclass(frozen=True)
class Applied:
  """The last successful deployment: its operation id (its task's), the fingerprint of the inputs it applied, the image it
  runs, pulled, by its digest, whether it runs `sleep` in place of the application (Emergency mode), and for a Git
  application the build's task id (its `Build` row holds the ref and the commit)."""
  deployment_id: str
  config_hash: str
  committed_at: datetime
  image: str
  emergency_mode: bool = False
  build: str | None = None


@dataclass(frozen=True)
class Settled:
  """The verified outcome of the last intentional action: the runtime it left, whether it succeeded, and the start of
  the worker's Docker (`name_docker_start`) it left the container running on."""
  operation_id: str
  runtime_goal: str
  result: str
  committed_at: datetime
  reason: str | None = None
  docker_start: str | None = None


@dataclass(frozen=True)
class Operation:
  """The latest admitted operation, its id that of the task that does it. `outcome`, `finished_at` and
  `verified_on_worker_at` stay None until it settles.
  `verified_on_worker_at` is on the worker's clock, when its outcome was verified there: a report gathered before it
  says nothing about that outcome."""
  id: str
  contract: str
  phase: str
  finished_at: datetime | None = None
  outcome: str | None = None
  reason: str | None = None
  verified_on_worker_at: datetime | None = None
  # What the operation works on, as each of its events names it: a deploy's image and version, and its Emergency mode.
  details: dict[str, str | bool] | None = None


@dataclass(frozen=True)
class TargetRecord:
  authority: Authority
  applied: Applied | None = None
  settled: Settled | None = None
  operation: Operation | None = None


@dataclass(frozen=True)
class TargetRead:
  """What the last read of the placement found: its record, with the last one decoded, and its `incident`, the id of the
  volume restore that began to replace files and never succeeded (both kept while a later read could not reach the
  worker). The incident is a file of its own beside the record, so it outlasts a record that is lost or can't be read."""
  kind: str
  record: TargetRecord | None = None
  incident: str | None = None


def encode_record(record: TargetRecord) -> str:
  """The record as one line of JSON."""
  def plain(value):
    if isinstance(value, datetime):
      return value.isoformat()
    if isinstance(value, dict):
      return {key: plain(item) for key, item in value.items()}
    return value
  return json.dumps({"format_version": FORMAT_VERSION, **plain(asdict(record))}, sort_keys=True, separators=(",", ":"))


def decode_record(text: str) -> TargetRecord:
  """The record in `text`; ValueError when it is not a record of this format."""
  def fields(value, names: tuple) -> dict:
    if not isinstance(value, dict) or value.keys() != set(names):
      raise ValueError(f"Expected the fields {', '.join(names)}.")
    return value

  def text_of(value, nullable=False, pattern=None):
    if value is None and nullable:
      return None
    if not isinstance(value, str) or not value or (pattern and not re.fullmatch(pattern, value)):
      raise ValueError(f"Invalid value {value!r}.")
    return value

  def choice(value, choices, nullable=False):
    if (value is None and nullable) or value in choices:
      return value
    raise ValueError(f"Invalid value {value!r}: expected one of {', '.join(choices)}.")

  def time(value, nullable=False):
    if value is None and nullable:
      return None
    moment = datetime.fromisoformat(text_of(value))
    if moment.tzinfo is not None:
      raise ValueError(f"Invalid time {value!r}: times are naive UTC.")
    return moment

  def optional(value, decode):
    return None if value is None else decode(value)

  def applied(value):
    value = fields(value, ("deployment_id", "config_hash", "committed_at", "image", "emergency_mode", "build"))
    if not isinstance(value["emergency_mode"], bool):
      raise ValueError(f"Invalid value {value['emergency_mode']!r}: expected true or false.")
    return Applied(text_of(value["deployment_id"]), text_of(value["config_hash"], pattern="[0-9a-f]{64}"),
                   time(value["committed_at"]), text_of(value["image"]), value["emergency_mode"], text_of(value["build"], nullable=True))

  def settled(value):
    value = fields(value, ("operation_id", "runtime_goal", "result", "committed_at", "reason", "docker_start"))
    decoded = Settled(text_of(value["operation_id"]), choice(value["runtime_goal"], GOALS), choice(value["result"], RESULTS),
                      time(value["committed_at"]), text_of(value["reason"], nullable=True),
                      text_of(value["docker_start"], nullable=True))
    if (decoded.runtime_goal == "running") != (decoded.docker_start is not None):
      raise ValueError("A running outcome, and only one, carries the start of Docker it runs on.")
    return decoded

  def details(value):
    if not isinstance(value, dict):
      raise ValueError("details must be an object.")
    return {text_of(key): item if isinstance(item, bool) else text_of(item) for key, item in value.items()}

  def operation(value):
    value = fields(value, ("id", "contract", "phase", "finished_at", "outcome", "reason", "verified_on_worker_at", "details"))
    decoded = Operation(
        text_of(value["id"]), choice(value["contract"], CONTRACTS), choice(value["phase"], PHASES),
        time(value["finished_at"], nullable=True), choice(value["outcome"], OUTCOMES, nullable=True),
        text_of(value["reason"], nullable=True), time(value["verified_on_worker_at"], nullable=True), optional(value["details"], details))
    if decoded.phase == "settled":
      if None in (decoded.outcome, decoded.finished_at, decoded.verified_on_worker_at):
        raise ValueError("A settled operation has an outcome, a finish and a verification.")
    elif decoded.finished_at is not None or decoded.verified_on_worker_at is not None:
      raise ValueError("Only a settled operation has a finish and a verification.")
    if decoded.phase == "executing" and decoded.outcome is not None:
      raise ValueError("An executing operation has no outcome yet.")
    if decoded.phase == "recovering" and decoded.outcome not in ("failed", "interrupted"):
      raise ValueError("A recovering operation has failed or been interrupted.")
    return decoded

  try:
    value = json.loads(text)
  except json.JSONDecodeError as error:
    raise ValueError(f"Not JSON: {error}.") from error
  value = fields(value, ("format_version", "authority", "applied", "settled", "operation"))
  if value["format_version"] != FORMAT_VERSION or isinstance(value["format_version"], bool):
    raise ValueError(f"Unknown format version {value['format_version']!r}.")
  authority = fields(value["authority"], ("instance_id", "state_generation", "container_id"))
  return TargetRecord(
      Authority(*(text_of(authority[key], pattern=OPAQUE_ID) for key in ("instance_id", "state_generation", "container_id"))),
      optional(value["applied"], applied), optional(value["settled"], settled), optional(value["operation"], operation))


def parse_record_listing(lines: list[str]) -> dict[str, TargetRead]:
  """Each placement's record and incident from the lines of both files (`<dir>/<container id>/<file>:<line>`), by
  container id: present, absent without a record, or invalid when it is not one record of that container. The incident
  file counts whatever it holds. A placement with neither is not listed."""
  found: dict[str, list[str]] = {}
  incidents: dict[str, str] = {}
  for line in lines:
    path, separator, content = line.partition(":")
    match = re.fullmatch(rf".*/({OPAQUE_ID})/({re.escape(RECORD_FILE)}|{re.escape(INCIDENT_FILE)})", path)
    if not separator or not match:
      continue
    if match[2] == RECORD_FILE:
      found.setdefault(match[1], []).append(content)
    else:
      incidents.setdefault(match[1], content.strip() or "unknown")
  reads = {container_id: TargetRead("absent", None, incident) for container_id, incident in incidents.items()}
  for container_id, contents in found.items():
    try:
      if len(contents) != 1:
        raise ValueError("A record is one line.")
      record = decode_record(contents[0])
      if record.authority.container_id != container_id:
        raise ValueError("The record belongs to another container.")
      reads[container_id] = TargetRead("present", record, incidents.get(container_id))
    except ValueError:
      reads[container_id] = TargetRead("invalid", None, incidents.get(container_id))
  return reads
