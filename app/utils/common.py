import logging
import os
import secrets
import shlex
from datetime import datetime, timezone
from types import SimpleNamespace

logger = logging.getLogger(__name__)


def utcnow() -> datetime:
  """The current time as naive UTC, which is how Sage stores times and how the UI reads a
  timestamp that has no zone. A test freezes it by patching this module's `datetime`."""
  return datetime.now(timezone.utc).replace(tzinfo=None)


OPAQUE_ID = r"[0-9a-f]{16}"


def new_id() -> str:
  """A fresh opaque identity, matching `OPAQUE_ID`."""
  return secrets.token_hex(8)


def fill(text: str, values: dict) -> str:
  """`text` with `${KEY}` replaced by its value for each key given; any other `${...}`, such as a Compose variable, is
  left as it is."""
  for key, value in values.items():
    text = text.replace("${" + key + "}", str(value))
  return text


def list_units_command(*patterns: str) -> str:
  return f"systemctl list-units --plain --full --no-legend --no-pager {shlex.join(patterns)}"


def stop_unit_command(*names: str) -> str:
  """Stops each named systemd unit or pattern independently, clears failed state, prints any unit that was running,
  and fails with any unit that remains."""
  listing = list_units_command(*names)
  stops = "; ".join(f"systemctl stop {shlex.quote(name)} 2>/dev/null" for name in names)
  resets = "; ".join(f"systemctl reset-failed {shlex.quote(name)} 2>/dev/null || true" for name in names)
  return (f"before=$({listing}) || exit 1; "
          '[ -z "$before" ] || printf \'%s\\n\' "$before"; '
          f"{stops}; {resets}; "
          f"after=$({listing}) || exit 1; "
          '[ -z "$after" ] || { printf \'%s\\n\' "$after" >&2; exit 1; }')


def enter_dir_or_absent(directory: str) -> str:
  """POSIX shell snippet (for `set -e`) that enters `directory`, exits 0 only when a readable ancestor proves it is
  absent, and fails non-zero when it or an ancestor cannot be opened."""
  target = shlex.quote(directory.rstrip("/") or "/")
  return (f"dir={target}\n"
          'while ! test -d "$dir"; do\n'
          '  parent=${dir%/*}\n'
          '  if test -d "${parent:-/}"; then\n'
          '    entry=$(find "${parent:-/}" -maxdepth 1 -name "${dir##*/}" -print)\n'
          '    test -z "$entry" && exit 0\n'
          '    echo "Cannot open worker directory $dir" >&2\n'
          '    exit 1\n'
          '  fi\n'
          '  dir=$parent\n'
          'done\n'
          'cd "$dir"')


def dict_to_obj(data):
  """
  Convert a dictionary to an object with named attributes
  """
  return SimpleNamespace(**data)


def get_env(name: str, fallback: str = None) -> str:
  """
  Helper function to get a required environment variable with an optional fallback.
  """
  value = os.getenv(name)

  if value is None or value == "":
    if fallback is not None:
      return fallback
    raise ValueError(f"Environment variable '{name}' is required but not set.")

  return value
