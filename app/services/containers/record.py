"""The record Sage keeps on a worker for each container it placed there: who owns it, what was last applied, the
verified outcome of the last intentional action and the latest operation. Only the Manager writes it."""
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime

from utils.common import OPAQUE_ID

FORMAT_VERSION = 2
CONTRACTS = ("deploy", "stop", "delete", "backup_stopped", "backup_preserve", "restore_stopped", "restore_live", "reset",
             "reboot_start")
RESTORES = ("restore_stopped", "restore_live")
PHASES = ("executing", "recovering", "settled")
READS = ("unobserved", "present", "absent", "invalid", "unreachable")
GOALS = ("running", "stopped")
RESULTS = ("succeeded", "failed")
OUTCOMES = ("succeeded", "failed", "interrupted")
RECOVERIES = ("unresolved", "verified")


@dataclass(frozen=True)
class Authority:
  instance_id: str
  state_generation: str
  container_id: str


@dataclass(frozen=True)
class Applied:
  """The last successful deployment: its operation id, the fingerprint of the inputs it applied, the image it runs,
  pulled, by its digest, whether it runs `sleep` in place of the application (Emergency mode), and for a Git
  application the build's task id (its `Build` row holds the ref and the commit)."""
  deployment_id: str
  config_hash: str
  committed_at: datetime
  image: str
  emergency_mode: bool = False
  build: str | None = None


@dataclass(frozen=True)
class Settled:
  """The verified outcome of the last intentional action: the runtime it left, whether it succeeded, and the worker's
  boot id when it left the container running."""
  operation_id: str
  runtime_goal: str
  result: str
  committed_at: datetime
  reason: str | None = None
  boot_id: str | None = None


@dataclass(frozen=True)
class Recovery:
  result: str
  reason: str | None = None


@dataclass(frozen=True)
class Operation:
  """The latest admitted operation. `outcome`, `finished_at` and `verified_on_worker_at` stay None until it settles.
  `verified_on_worker_at` is on the worker's clock, when its outcome was verified there: a report gathered before it
  says nothing about that outcome."""
  id: str
  contract: str
  phase: str
  admitted_at: datetime
  finished_at: datetime | None = None
  input_hash: str | None = None
  outcome: str | None = None
  reason: str | None = None
  recovery: Recovery | None = None
  task_ref: str | None = None
  verified_on_worker_at: datetime | None = None
  # What the operation works on, as each of its events names it: a deploy's image and version, and its Emergency mode.
  details: dict[str, str | bool] | None = None


@dataclass(frozen=True)
class TargetRecord:
  authority: Authority
  applied: Applied | None = None
  settled: Settled | None = None
  operation: Operation | None = None
  # The id of the volume restore whose effects began and never succeeded, which may have left the volume part
  # replaced: set as it begins, cleared by its success or the operator's acknowledgement, and kept by all else.
  restore_incident: str | None = None
  # The request (its id in the container's intent) of the last Deploy that succeeded or failed here, kept by all else: a
  # Deploy still in the container's intent is done when it is this one. An interrupted Deploy never reached its outcome.
  completed_deploy: str | None = None


@dataclass(frozen=True)
class TargetRead:
  """What the last read of the record found, with the last record decoded (kept while a later read could not reach
  the worker)."""
  kind: str
  record: TargetRecord | None = None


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
    value = fields(value, ("operation_id", "runtime_goal", "result", "committed_at", "reason", "boot_id"))
    decoded = Settled(text_of(value["operation_id"]), choice(value["runtime_goal"], GOALS), choice(value["result"], RESULTS),
                      time(value["committed_at"]), text_of(value["reason"], nullable=True),
                      text_of(value["boot_id"], nullable=True))
    if (decoded.runtime_goal == "running") != (decoded.boot_id is not None):
      raise ValueError("A running outcome, and only one, carries a boot id.")
    return decoded

  def recovery(value):
    value = fields(value, ("result", "reason"))
    return Recovery(choice(value["result"], RECOVERIES), text_of(value["reason"], nullable=True))

  def details(value):
    if not isinstance(value, dict):
      raise ValueError("details must be an object.")
    return {text_of(key): item if isinstance(item, bool) else text_of(item) for key, item in value.items()}

  def operation(value):
    value = fields(value, ("id", "contract", "phase", "admitted_at", "finished_at", "input_hash", "outcome", "reason", "recovery",
                           "task_ref", "verified_on_worker_at", "details"))
    decoded = Operation(
        text_of(value["id"]), choice(value["contract"], CONTRACTS), choice(value["phase"], PHASES), time(value["admitted_at"]),
        time(value["finished_at"], nullable=True), text_of(value["input_hash"], nullable=True, pattern="[0-9a-f]{64}"),
        choice(value["outcome"], OUTCOMES, nullable=True),
        text_of(value["reason"], nullable=True), optional(value["recovery"], recovery), text_of(value["task_ref"], nullable=True),
        time(value["verified_on_worker_at"], nullable=True), optional(value["details"], details))
    if decoded.phase == "settled":
      if None in (decoded.outcome, decoded.finished_at, decoded.verified_on_worker_at):
        raise ValueError("A settled operation has an outcome, a finish and a verification.")
    elif decoded.finished_at is not None or decoded.verified_on_worker_at is not None:
      raise ValueError("Only a settled operation has a finish and a verification.")
    if decoded.phase == "executing" and decoded.outcome is not None:
      raise ValueError("An executing operation has no outcome yet.")
    if decoded.phase == "recovering" and decoded.outcome not in ("failed", "interrupted"):
      raise ValueError("A recovering operation has failed or been interrupted.")
    if (decoded.contract == "deploy") != (decoded.input_hash is not None):
      raise ValueError("A deploy, and only a deploy, applies an input fingerprint.")
    return decoded

  try:
    value = json.loads(text)
  except json.JSONDecodeError as error:
    raise ValueError(f"Not JSON: {error}.") from error
  value = fields(value, ("format_version", "authority", "applied", "settled", "operation", "restore_incident", "completed_deploy"))
  if value["format_version"] != FORMAT_VERSION or isinstance(value["format_version"], bool):
    raise ValueError(f"Unknown format version {value['format_version']!r}.")
  authority = fields(value["authority"], ("instance_id", "state_generation", "container_id"))
  return TargetRecord(
      Authority(*(text_of(authority[key], pattern=OPAQUE_ID) for key in ("instance_id", "state_generation", "container_id"))),
      optional(value["applied"], applied), optional(value["settled"], settled), optional(value["operation"], operation),
      text_of(value["restore_incident"], nullable=True), text_of(value["completed_deploy"], nullable=True))


def parse_record_listing(lines: list[str]) -> dict[str, TargetRead]:
  """Each placement's record from `grep -H .` over the records (`<dir>/<container id>/record.json:<line>`), by
  container id: present, or invalid when it is not one record of that container. A placement without a record is
  not listed."""
  found: dict[str, list[str]] = {}
  for line in lines:
    path, separator, content = line.partition(":")
    match = re.fullmatch(rf".*/({OPAQUE_ID})/record\.json", path)
    if separator and match:
      found.setdefault(match[1], []).append(content)
  reads = {}
  for container_id, contents in found.items():
    try:
      if len(contents) != 1:
        raise ValueError("A record is one line.")
      record = decode_record(contents[0])
      if record.authority.container_id != container_id:
        raise ValueError("The record belongs to another container.")
      reads[container_id] = TargetRead("present", record)
    except ValueError:
      reads[container_id] = TargetRead("invalid")
  return reads
