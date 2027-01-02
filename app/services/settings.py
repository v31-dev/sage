import logging
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from botocore.utils import is_valid_uri

import config
from services.base import Base
from services.db.models import Setting
from services.db.writes import write
from services.notification import CHANNELS
from services.updates import Updates, UpdateSource
from utils.common import utcnow

logger = logging.getLogger(__name__)

RESOURCE_THRESHOLDS = {
    "disk_percent": "Disk usage",
    "memory_percent": "Memory usage",
    "container_memory_percent": "Container memory usage",
    "load_percent": "Worker load",
    "cpu_percent": "Manager CPU usage",
}

SETTING_DEFINITIONS = {
    "s3": ("access_key", "secret_key", "bucket", "endpoint", "path"),
    "notifications": (*CHANNELS, "heartbeat_url", *RESOURCE_THRESHOLDS),
}


@dataclass(frozen=True)
class SettingsSnapshot:
  """A section's saved values at `revision`, which every save that changes it and every reload move on."""
  key: str
  revision: int
  values: dict


@dataclass(frozen=True)
class SettingCheck:
  """How a check of the section at `revision` went: ok, retrying or error. `channels` says why each failing channel of
  a section of channels failed."""
  revision: int
  state: str
  message: str | None
  checked_at: str
  channels: dict | None = None


def settings_scope(key: str) -> str:
  """The queue's scope of the section's check result."""
  return f"settings:{key}"


def validate_section(key: str, values: dict):
  """The local rules of a section's values, which a save applies before storing them: only the section's fields, text
  or nothing in each, and in a section whose fields belong together, all of them or none."""
  if key not in SETTING_DEFINITIONS:
    raise KeyError(f"Unknown setting key: {key}")
  if unknown := set(values) - set(SETTING_DEFINITIONS[key]):
    raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}.")
  for field in SETTING_DEFINITIONS[key]:
    if values.get(field) is not None:
      if not isinstance(values[field], str):
        raise ValueError(f"{field} must be text.")
      if re.search(r"[\x00-\x1f\x7f]", values[field]):
        raise ValueError(f"{field} must be on one line without control characters.")
  provided = [values.get(field) for field in SETTING_DEFINITIONS[key]]
  if key != "notifications" and any(provided) and not all(provided):
    raise ValueError("Fill in every field, or leave them all empty.")
  if key == "s3" and values.get("endpoint"):
    validate_http_url(values["endpoint"], "the S3 endpoint")
  if key == "notifications":
    if values.get("discord_webhook"):
      validate_discord_webhook(values["discord_webhook"])
    if values.get("slack_webhook") and not re.fullmatch(
            r"https://hooks\.slack\.com/services/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", values["slack_webhook"]):
      raise ValueError("Enter a Slack webhook URL in the form https://hooks.slack.com/services/TEAM/HOOK/TOKEN.")
    if values.get("heartbeat_url"):
      validate_http_url(values["heartbeat_url"], "the heartbeat")
    for field, label in RESOURCE_THRESHOLDS.items():
      if field in values and not re.fullmatch(r"[1-9][0-9]?|100", values[field] or ""):
        raise ValueError(f"{label} must be a whole percentage from 1 to 100.")


def validate_http_url(value: str, name: str):
  try:
    url = urlsplit(value)
    if url.scheme in ("http", "https") and url.port != 0 and is_valid_uri(value):
      return
  except ValueError:
    pass
  raise ValueError(f"Enter an HTTP or HTTPS URL with a valid host and port for {name}.")


def validate_discord_webhook(url: str):
  # `thread_id` sends to a thread of the webhook's channel, which a forum channel needs.
  if not re.fullmatch(r"https://discord\.com/api/webhooks/[0-9]+/[A-Za-z0-9_-]+(\?thread_id=[0-9]+)?", url):
    raise ValueError("Enter a Discord webhook URL in the form https://discord.com/api/webhooks/ID/TOKEN.")


def fields_set(key: str, values: dict) -> bool:
  """Whether every field of the section is set in `values`."""
  if key not in SETTING_DEFINITIONS:
    raise KeyError(f"Unknown setting key: {key}")
  return all(values.get(field) not in (None, "") for field in SETTING_DEFINITIONS[key])


def setting_payload(key: str) -> dict:
  """The saved row of the section (Settings creates each section's row when it loads); a LookupError for an unknown
  section."""
  row = Setting.get_or_none(Setting.key == key) if key in SETTING_DEFINITIONS else None
  if row is None:
    raise LookupError("Setting not found.")
  return {"key": row.key, "value": row.value, "created_at": row.created_at, "updated_at": row.updated_at}


def section_status(configured: bool, applying_task_id: str | None, check: SettingCheck | None,
                   certificates: list[dict] | None = None, unconnected: dict | None = None) -> dict:
  """What a settings section shows: not_configured, applying (with the task), why it is not connected (`unconnected`,
  Cloudflare's state and message), or the state of its current check, which `certificates` (Cloudflare's) turn into an
  error when one needs attention."""
  entry = {"state": check and check.state, "message": check and check.message, "task_id": None,
           "checked_at": check and check.checked_at, "details": None, "channels": check and check.channels}
  if not configured:
    entry.update(state="not_configured", message=None, channels=None)
  elif applying_task_id:
    entry.update(state="applying", task_id=applying_task_id)
  elif unconnected is not None:
    entry.update(unconnected)
  elif check is None:
    entry.update(state="applying", message="Checking…")
  elif certificates is not None and check.state == "ok":
    failed = [certificate for certificate in certificates if not certificate["valid"] or certificate["error"]]
    if failed:
      entry.update(state="error", message="Certificates need attention: " + "; ".join(
          f"{', '.join(certificate['names']) or certificate['id']}: {certificate['error'] or 'not valid'}"
          for certificate in failed))
    else:
      entry["message"] += f" Certificates valid until {min(certificate['expiry'] for certificate in certificates)[:10]}."
  return entry


class Settings(Base):
  def __init__(self):
    super().__init__()

    self.values = {}
    self.revisions: dict[str, int] = {}
    self._checks: dict[str, SettingCheck] = {}
    self.load_all()

  def load_all(self):
    # Clean up any settings rows that are no longer defined in SETTING_DEFINITIONS.
    removed = Setting.delete().where(Setting.key.not_in(list(SETTING_DEFINITIONS))).execute()
    if removed:
      logger.info(f"Removed {removed} unused settings row(s).")

    for key in SETTING_DEFINITIONS:
      self.load(key)

  def load(self, key: str):
    with self.lock:
      template = {k: None for k in SETTING_DEFINITIONS.get(key, {})}
      if key == "notifications":
        template.update(dict.fromkeys(RESOURCE_THRESHOLDS, str(config.RESOURCE_WARNING_PERCENT)))
        template["container_memory_percent"] = str(config.CONTAINER_MEMORY_WARNING_PERCENT)
      setting, _ = Setting.get_or_create(key=key, defaults={"value": template})
      current_value = setting.value or {}
      needs_save = False

      for field in SETTING_DEFINITIONS[key]:
        if field not in current_value:
          current_value[field] = template[field]
          needs_save = True

      # Fields that aren't defined are unused; they are dropped like undefined rows.
      for field in [field for field in current_value if field not in SETTING_DEFINITIONS[key]]:
        del current_value[field]
        needs_save = True

      if needs_save:
        setting.value = current_value
        setting.save()

      self.values[key] = setting.value
      self.revisions[key] = self.revisions.get(key, 0) + 1
      return dict(self.values[key])

  def get(self, key: str, field: str | None = None, default=None):
    if key not in SETTING_DEFINITIONS:
      raise KeyError(f"Unknown setting key: {key}")

    if field is not None and field not in SETTING_DEFINITIONS[key]:
      raise KeyError(f"Unknown setting field: {field} for key: {key}")

    with self.lock:
      section = self.values.get(key)
      if section is None or (field and field not in section):
        return default
      if field:
        value = section[field]
        return default if value is None or value == "" else value
      return dict(section)

  def merged(self, key: str, value) -> dict:
    """`value`, a subset of `key`'s fields, over the saved values."""
    if key not in SETTING_DEFINITIONS:
      raise LookupError("Setting not found.")
    if not isinstance(value, dict):
      raise ValueError(f"Send the {key} settings as an object of their fields: {', '.join(SETTING_DEFINITIONS[key])}.")
    with self.lock:
      return {**self.values[key], **value}

  def set(self, key: str, value) -> set[str]:
    """Saves `value` (a subset of `key`'s fields) over the saved values once the merged section passes its local rules,
    and returns the names of the fields it changed. Only a change moves the revision, which drops the current check."""
    with self.lock:
      new_value = self.merged(key, value)
      validate_section(key, new_value)
      changed = {field for field, field_value in new_value.items() if self.values[key].get(field) != field_value}
      if changed:
        with write():
          Setting.update(value=new_value, updated_at=utcnow()).where(Setting.key == key).execute()
        self.values[key] = new_value
        self.revisions[key] = self.revisions.get(key, 0) + 1
    if changed:
      Updates().changed(UpdateSource.CHECKS)
    return changed

  def snapshot(self, key: str) -> SettingsSnapshot:
    """The section as saved now, to validate, install and check as one; a required env section is revision 0."""
    with self.lock:
      return SettingsSnapshot(key, self.revisions.get(key, 0), dict(self.values.get(key, {})))

  def record_check(self, key: str, check: SettingCheck) -> bool:
    """Keep the check while the section is still at the revision it checked; False when it was saved or reloaded
    meanwhile, and the check is dropped."""
    with self.lock:
      if check.revision != self.revisions.get(key, 0):
        return False
      self._checks[key] = check
      return True

  def check(self, key: str) -> SettingCheck | None:
    """The check of the section as saved now, None when there is none yet."""
    with self.lock:
      check = self._checks.get(key)
      return check if check is not None and check.revision == self.revisions.get(key, 0) else None

  def is_valid(self, key: str, value: dict | None = None):
    """Whether every field is set, in the stored value or the one given."""
    return fields_set(key, self.get(key) if value is None else value)

  def is_configured(self, key: str, value: dict | None = None):
    """Whether the section has what it needs: every field set, or for a section of
    independent channels, at least one."""
    if key != "notifications":
      return self.is_valid(key, value)

    if value is None:
      value = self.get(key)

    return any(value.get(field) for field in CHANNELS)
