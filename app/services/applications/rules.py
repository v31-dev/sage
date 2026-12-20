import math
import posixpath
import re

from services.builds.decisions import REPO
from values.headers import APPLICATION_OWN_HEADERS, SECURITY_HEADERS

MAX_RESPONSE_HEADERS = 50
MAX_HEADER_VALUE_LENGTH = 4096
MAX_FILE_BYTES = 256 * 1024
MAX_APPLICATION_FILE_BYTES = 1024 * 1024
HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")

_MINUTE = (range(60), "The minute must be from 0 to 59.")
_HOUR = (range(24), "The hour must be from 0 to 23.")
# Each kind of backup schedule (`every`), with its fields in the order a schedule keeps them: the values each takes and
# the refusal of any other. Times are UTC; the hours fall at multiples of the interval from 00:00.
BACKUP_SCHEDULES = {
    "hours": {"interval": ((1, 2, 3, 4, 6, 8, 12), "Backups can run every 1, 2, 3, 4, 6, 8 or 12 hours."), "minute": _MINUTE},
    "day": {"hour": _HOUR, "minute": _MINUTE},
    "week": {"weekday": (range(1, 8), "The day of the week must be from 1 (Monday) to 7 (Sunday)."), "hour": _HOUR,
             "minute": _MINUTE},
    "month": {"day": (range(1, 29), "The day of the month must be from 1 to 28."), "hour": _HOUR, "minute": _MINUTE},
}


def validate_image(image: str | None) -> str | None:
  if image is not None and (not isinstance(image, str) or (image and not re.fullmatch(r"[A-Za-z0-9][\w.\-/:@]*", image))):
    raise ValueError(f"Invalid image reference: {image!r}. Allowed characters: letters, digits, and . _ - / : @")
  return image


def validate_repo(repo: str | None) -> str | None:
  if repo is not None and (not isinstance(repo, str) or (repo and not REPO.fullmatch(repo))):
    raise ValueError(
        f"Invalid Git repository URL: {repo}. Should be in format 'https://github.com/user/repo.git<?#branch><?:sub-directory>'")
  return repo


def apply_type(config: dict):
  """Clears in `config` what the other type uses: a Docker application builds nothing, a Git one pulls no image."""
  if config["type"] == "docker":
    config.update(repo=None, path="Dockerfile", args=None, build_secrets=None)
  else:
    config["image"] = None


def validate_volume_path(path: str | None) -> str:
  # The container-side mount target: ':' and quotes would break the Compose volume entry.
  if not isinstance(path, str) or not re.fullmatch(r"/[^\n\r:\"]*", path):
    raise ValueError(f"Invalid volume path: {path!r}. Must be an absolute path without ':' or quotes.")
  return path


def validate_file_path(path: str | None) -> str:
  """A file's mount target, written as it resolves: no `.` or `..` part, doubled `/` or trailing `/`."""
  if (not isinstance(path, str) or not re.fullmatch(r"/[^\n\r:\"]*[^/\n\r:\"]", path) or "//" in path
          or posixpath.normpath(path) != path):
    raise ValueError(f"Invalid file path: {path!r}. Must be an absolute path to a file, without ':', quotes, "
                     "'.' or '..' parts, or a trailing '/'.")
  return path


def validate_file_content(content) -> str:
  if not isinstance(content, str):
    raise ValueError("A file's content must be text.")
  try:
    size = len(content.encode())
  except UnicodeEncodeError:
    raise ValueError("A file's content must be UTF-8 text.") from None
  if size > MAX_FILE_BYTES:
    raise ValueError(f"A file can hold at most {MAX_FILE_BYTES // 1024} KiB.")
  return content


def check_mounts(volume_paths: list[str], files: list[tuple[str, str]]):
  """A ValueError unless an application's volumes and files can all be mounted: no file at a volume's path, nothing
  under a file's path, and its files' content within `MAX_APPLICATION_FILE_BYTES` together. A file under a volume's
  path is mounted over it."""
  file_paths = [path for path, _ in files]
  for path in [*volume_paths, *file_paths]:
    if under := next((file for file in file_paths if path.startswith(f"{file}/")), None):
      raise ValueError(f"Nothing can be mounted under the file {under}.")
  if clash := sorted(set(file_paths) & {path.rstrip("/") for path in volume_paths}):
    raise ValueError(f"A file and a volume can't both be mounted at {clash[0]}.")
  if sum(len(content.encode()) for _, content in files) > MAX_APPLICATION_FILE_BYTES:
    raise ValueError(f"An application's files can hold at most {MAX_APPLICATION_FILE_BYTES // 1024 // 1024} MiB together.")


def backs_up_live(backup_command: str | None) -> bool:
  """Whether a volume with this backup command is backed up while its container runs, by the command."""
  return bool(backup_command)


def validate_volume_commands(backup_command: str | None, restore_command: str | None):
  if restore_command and not backs_up_live(backup_command):
    raise ValueError("A restore command needs a backup command.")


def validate_backup_schedule(value) -> dict | None:
  """The schedule with its kind and then its fields in `BACKUP_SCHEDULES`' order, or None for no scheduled backup."""
  if value is None:
    return None
  if not isinstance(value, dict) or not isinstance(value.get("every"), str) or value["every"] not in BACKUP_SCHEDULES:
    raise ValueError("A backup schedule runs every few hours, every day, every week or every month.")
  fields = BACKUP_SCHEDULES[value["every"]]
  if unknown := set(value) - {"every", *fields}:
    raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}.")
  for name, (allowed, refusal) in fields.items():
    if type(value.get(name)) is not int or value[name] not in allowed:
      raise ValueError(refusal)
  return {"every": value["every"], **{name: value[name] for name in fields}}


def backup_schedule_cron(schedule: dict) -> str:
  """The cron expression of a valid schedule, as croniter reads it (Sunday is 0)."""
  if schedule["every"] == "hours":
    hours = "*" if schedule["interval"] == 1 else f"*/{schedule['interval']}"
    return f"{schedule['minute']} {hours} * * *"
  day = schedule["day"] if schedule["every"] == "month" else "*"
  weekday = schedule["weekday"] % 7 if schedule["every"] == "week" else "*"
  return f"{schedule['minute']} {schedule['hour']} {day} * {weekday}"


# A custom health check's numbers, in the order a check keeps them: the least each takes and the refusal of a smaller one
# or of a value that is not a whole number. Timings are in seconds.
HEALTH_CHECK_NUMBERS = {
    "interval": (1, "A health check's interval must be a whole number of seconds, at least 1."),
    "timeout": (1, "A health check's timeout must be a whole number of seconds, at least 1."),
    "retries": (1, "A health check's retries must be a whole number, at least 1."),
    "start_period": (0, "A health check's start period must be a whole number of seconds, 0 or more."),
}


def validate_health_check(value) -> dict | None:
  """The health check with its mode and, for a custom one, its trimmed command and then its numbers in
  `HEALTH_CHECK_NUMBERS`' order; None for the image's own."""
  if value is None:
    return None
  if not isinstance(value, dict) or value.get("mode") not in ("none", "custom"):
    raise ValueError("A health check is the image's own, a custom one or none.")
  fields = ("command", *HEALTH_CHECK_NUMBERS) if value["mode"] == "custom" else ()
  if unknown := set(value) - {"mode", *fields}:
    raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}.")
  if not fields:
    return {"mode": "none"}
  command = value.get("command")
  if not isinstance(command, str) or not command.strip() or CONTROL_CHARACTERS.search(command):
    raise ValueError("A custom health check needs its command, on one line.")
  for name, (least, refusal) in HEALTH_CHECK_NUMBERS.items():
    if type(value.get(name)) is not int or value[name] < least:
      raise ValueError(refusal)
  return {"mode": "custom", "command": command.strip(), **{name: value[name] for name in HEALTH_CHECK_NUMBERS}}


MIN_MEMORY_LIMIT_MB = 6  # Docker refuses less


def validate_memory_limit(value) -> int | None:
  """The memory limit in MB, or None for none."""
  if value is not None and (type(value) is not int or value < MIN_MEMORY_LIMIT_MB):
    raise ValueError(f"The memory limit must be a whole number of MB, at least {MIN_MEMORY_LIMIT_MB}.")
  return value


def validate_cpu_limit(value) -> float | None:
  """The CPU limit in CPUs, to one decimal, or None for none."""
  if value is None:
    return None
  if type(value) not in (int, float) or not math.isfinite(value) or round(value, 1) < 0.1:
    raise ValueError("The CPU limit must be a number of CPUs, at least 0.1.")
  return round(float(value), 1)


def validate_emergency_mode(value) -> bool:
  if not isinstance(value, bool):
    raise ValueError("Emergency mode is either on or off.")
  return value


def validate_response_headers(headers: dict | None) -> dict | None:
  """The application's changes to its response headers: a security header's new value, spelled as Sage spells it, or
  null for one of `APPLICATION_OWN_HEADERS` the application sends itself, and its own `X-` headers. What holds no
  change is dropped: another name, a value that is null (for any other header), blank, not text or the default. None
  when there are none."""
  if headers is None:
    return None
  if not isinstance(headers, dict):
    raise ValueError("response_headers must be an object of header names to values.")
  defaults = {name.lower(): name for name in SECURITY_HEADERS}
  seen = set()
  changes = {}
  for name, value in headers.items():
    if not isinstance(name, str):
      continue
    known = defaults.get(name.lower())
    if known is None and not name.lower().startswith("x-"):
      continue
    if not HEADER_NAME.fullmatch(name):
      raise ValueError(f"Invalid header name: {name!r}.")
    if name.lower() in seen:
      raise ValueError(f"Header {name} is given twice.")
    seen.add(name.lower())
    if value is None and known in APPLICATION_OWN_HEADERS:
      changes[known] = None
      continue
    if not isinstance(value, str) or not value.strip():
      continue
    if len(value) > MAX_HEADER_VALUE_LENGTH or CONTROL_CHARACTERS.search(value):
      raise ValueError(f"Invalid value for header {name}: one line of at most {MAX_HEADER_VALUE_LENGTH} characters.")
    if value.strip() != SECURITY_HEADERS.get(known):
      changes[known or name] = value.strip()
  if len(changes) > MAX_RESPONSE_HEADERS:
    raise ValueError(f"An application can change at most {MAX_RESPONSE_HEADERS} response headers.")
  return changes or None


def response_headers(changes: dict | None) -> dict[str, str]:
  """What the application's HTTP names send: Sage's security headers with the application's changes over them, less
  those the application sends itself."""
  return {name: value for name, value in {**SECURITY_HEADERS, **(changes or {})}.items() if value is not None}
