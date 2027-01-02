"""The settings sections' checks against their providers, the workflow of a Save, and the status the settings pages
show."""
import logging
import re

import httpx

import config
from services.certs import Certs
from services.cloudflare import Cloudflare
from services.notification import CHANNELS, ChannelCheckFailed, Notifications
from services.s3 import S3
from services.settings import SETTING_DEFINITIONS, SettingCheck, Settings, section_status, settings_scope, validate_section
from services.tailscale import Tailscale
from services.updates import Fact, UpdateFeed, Updates, UpdateSource
from utils.common import get_env, utcnow
from utils.errors import Conflict
from utils.executor import run_in_executor_with_context
from utils.logging import TaskFailed
from utils.queue import OnConflict, Outcome
from utils.retry import is_transient

logger = logging.getLogger(__name__)

SETTING_SECTIONS = ("tailscale", "cloudflare", "s3", "notifications")


# While a task with one of these keys is queued or running, its section shows as applying.
APPLYING_TASKS = {
    "tailscale": (("check_tailscale",),),
    "cloudflare": (("check_cloudflare",), ("renew_certificates",)),
    "s3": (("check_s3",),),
    "notifications": (("check_notifications",),),
}


# What a Test's record names of the values it tested, per section; never a secret. A Discord webhook's id is the
# number in its URL, before the token.
TESTED = {
    "s3": lambda value: {field: value.get(field) for field in ("endpoint", "bucket", "path")},
    "notifications": lambda value: {
        "channels": [channel["name"] for field, channel in CHANNELS.items() if value.get(field)],
        "discord_webhook_id": (match[1] if (match := re.search(r"/webhooks/(\d+)/", value.get("discord_webhook") or ""))
                               else None)},
}


def _is_applying(queued: dict, key: str) -> bool:
  """Whether a queued or running task (as in task_snapshot) makes the section apply."""
  return tuple(queued["key"]) in APPLYING_TASKS[key]


class SettingsMixin:
  """Live checks of the settings sections against their providers, the workflow of a Save, and the status the
  settings pages show."""

  def settings_saved(self, key: str):
    """After a Save that changed the section (the values already validated and saved): its consumer installed from the saved
    snapshot, the backups of a new store discovered, and the section checked as saved."""
    saved = Settings().snapshot(key)
    if key == "s3":
      S3().install(saved.values, saved.revision)
      self.request_backup_discovery()
    elif key == "notifications":
      Notifications().install(saved.values, saved.revision)
      self.request_heartbeat()
    if self.section_needs_check(key):
      self._request_check(key)

  def request_settings_checks(self):
    """Queues the check of every configured section, on its own key, so the section does not show as applying;
    scheduled every 5 minutes and at startup."""
    for key in SETTING_SECTIONS:
      if self.section_needs_check(key):
        self._request_check(key, scheduled=True)

  def request_heartbeat(self):
    """Queues a heartbeat to the saved address, from the schedule and after a save. Going through the queue, it stops
    when the scheduler or the queue does, and while Sage is paused."""
    if Settings().get("notifications", "heartbeat_url"):
      self.add_task(task=Notifications().send_heartbeat, key=("send_heartbeat",), scopes=set(), executor="main",
                    on_conflict=OnConflict.REPLACE)

  def _request_check(self, key: str, scheduled: bool = False):
    self.add_task(task=self.check_setting, key=(f"check_{key}", *(("scheduled",) if scheduled else ())),
                  scopes={settings_scope(key)}, executor="main", params={"key": key}, on_conflict=OnConflict.REPLACE)

  def request_test(self, key: str, value: dict) -> str:
    """Queues the explicit Test of a section's candidate values, with its test effects, apart from the section's
    check: one per section, a Conflict while one is queued or running. The task's id."""
    if key not in SETTING_DEFINITIONS:
      raise LookupError("Setting not found.")
    if key == "notifications":
      validate_section(key, {field: value.get(field) for field in CHANNELS})
    added = self.add_task(task=self.run_test, key=(f"test_{key}",), scopes=set(), executor="main",
                          params={"section": key, **TESTED.get(key, lambda value: {})(value)}, inputs={"value": value},
                          labels={"Section": key})
    if added.outcome == Outcome.EXISTING:
      raise Conflict("A test of this section is already running.")
    return added.task_id

  async def run_test(self, section: str, value: dict, **tested):
    """The explicit Test of a section's candidate `value`: its outcome in one line of this task's log and in a row of
    the section's `setting-tests` feed, which only a page following it then sees; failed when the Test failed.
    `tested` names what it tested."""
    try:
      message, ok = await run_in_executor_with_context(self.test_setting, section, value), True
    except Exception as error:
      message, ok = self.describe_check_error(error)[0], False
    if ok:
      logger.info(f"The {section} test: {message}")
    else:
      logger.error(f"The {section} test failed: {message}")
    Updates().publish(UpdateFeed.SETTING_TESTS, [{"ok": ok, "message": message, "at": utcnow()}], section)
    if not ok:
      raise TaskFailed()

  def test_setting(self, key: str, value: dict, side_effects: bool = True) -> str:
    """Check a section's values; returns what was verified, raises with the reason
    otherwise. With side_effects, S3 also writes to the bucket and notifications send a
    test message; the periodic check runs without them."""
    tests = {
        "tailscale": self._test_tailscale,
        "cloudflare": self._test_cloudflare,
        "s3": self._test_s3,
        "notifications": self._test_notifications,
    }
    if key not in tests:
      raise KeyError(f"Unknown settings section: {key}")
    return tests[key](value, side_effects)

  def _test_tailscale(self, value: dict, side_effects: bool) -> str:
    """Env vars, so checked as configured: the node is up and sees the tailnet, and the name it has there."""
    status = Tailscale().status(config.SETTINGS_TEST_TIMEOUT_SECONDS)
    if status.get("BackendState") != "Running":
      raise ValueError(f"The manager's tailnet node is not running ({status.get('BackendState')}).")
    peers = f"{len(Tailscale().peers(config.SETTINGS_TEST_TIMEOUT_SECONDS))} other machine(s) on the tailnet"
    # The machine name, which Tailscale suffixes when another machine has it.
    machine = (status.get("Self", {}).get("DNSName") or "").split(".")[0]
    if machine.lower() != get_env("TS_NAME").lower():
      return f"The node is running as {machine}, not {get_env('TS_NAME')} (TS_NAME); {peers}."
    return f"The node is running as {machine}; {peers}."

  def _test_cloudflare(self, value: dict, side_effects: bool) -> str:
    """Env vars, so checked as configured: token, zone and account, and that the platform tunnel is in the account;
    its health is the one the tunnel listing knows (`list_tunnels`)."""
    cloudflare = Cloudflare()
    if cloudflare.find_tunnel(cloudflare.tunnel_name, cloudflare.check_config(cloudflare.config), timeout=config.SETTINGS_TEST_TIMEOUT_SECONDS,
                              delays=config.SETTINGS_TEST_RETRY_DELAYS) is None:
      raise ValueError(f"The tunnel {cloudflare.tunnel_name} is not in the account.")
    return (f"API token, zone {cloudflare.domain} and account verified; tunnel "
            f"{cloudflare.tunnel_status or 'health not known'}.")

  def _test_s3(self, value: dict, side_effects: bool) -> str:
    if not Settings().is_valid("s3", value):
      raise ValueError("Every S3 field is required.")
    S3().check_config(value, write=side_effects)
    return "Bucket reachable and writable." if side_effects else "Bucket reachable."

  def _test_notifications(self, value: dict, side_effects: bool) -> str:
    """Test all channels or read only the ones that support it."""
    if not Settings().is_configured("notifications", value):
      raise ValueError("No webhook is set.")
    names = ", ".join(Notifications().check_config(value, send=side_effects))
    if side_effects:
      return f"Test message sent to {names}."
    return f"Webhook valid: {names}." if names else "Slack configured."

  @staticmethod
  def describe_check_error(error: Exception) -> tuple[str, bool]:
    """The message for a failed check (never a webhook URL, which holds its token) and
    whether the failure is transient."""
    message = "could not reach Cloudflare" if isinstance(error, httpx.TransportError) else str(error)
    return message, is_transient(error)

  def section_needs_check(self, key: str) -> bool:
    """Slack reports delivery failures directly. Only readable channels need a check."""
    if key == "notifications":
      values = Settings().get(key)
      return any(values.get(field) and channel["readable"] for field, channel in CHANNELS.items())
    return key not in SETTING_DEFINITIONS or Settings().is_configured(key)

  async def check_setting(self, key: str):
    """Check a section as saved now and record the result for its status, unless it was saved or reloaded meanwhile:
    the result then says nothing about what is saved, and the next check, which that save queued, does."""
    snapshot = Settings().snapshot(key)
    channels = None
    try:
      message = await run_in_executor_with_context(self.test_setting, key, snapshot.values, False)
      state = "ok"
      logger.info(f"{key} check: {message}")
    except Exception as e:
      message, transient = self.describe_check_error(e)
      state = "retrying" if transient else "error"
      channels = e.channels if isinstance(e, ChannelCheckFailed) else None
      logger.warning(f"{key} check failed: {message}")
    if Settings().record_check(key, SettingCheck(snapshot.revision, state, message, utcnow().isoformat(), channels)):
      Updates().changed(UpdateSource.CHECKS)

  def applying_tasks(self) -> dict:
    """Per section, the queued or running task that makes it apply, or None."""
    snapshot = self.task_snapshot()
    active = [*snapshot["running"], *snapshot["queued"]]
    return {key: next((t for t in active if _is_applying(t, key)), None) for key in SETTING_SECTIONS}

  def applying_task_ids(self) -> tuple:
    """The task that makes each section apply, or None, in the order of the sections."""
    return tuple(task and task["task_id"] for task in self.applying_tasks().values())

  def testing_sections(self) -> tuple[bool, ...]:
    """Whether each section's Test is queued or running, in the order of the sections."""
    return tuple(self.has_task((f"test_{key}",)) for key in SETTING_SECTIONS)

  def settings_queue_facts(self) -> list[Fact]:
    return [Fact(self.applying_task_ids, UpdateSource.SETTINGS_APPLYING),
            Fact(self.testing_sections, UpdateSource.SETTINGS_TESTING)]

  def settings_status(self) -> dict:
    """Per section: not_configured, applying (with the task), ok, retrying or error, and apart from that whether its
    Test is queued or running; Cloudflare's with the details its read-only page shows."""
    applying_tasks, cloudflare, certificates = self.applying_tasks(), Cloudflare(), Certs().status()
    status = {}
    for key, testing in zip(SETTING_SECTIONS, self.testing_sections()):
      applying = applying_tasks[key]
      status[key] = {**section_status(self.section_needs_check(key), applying and applying["task_id"], Settings().check(key),
                                      certificates if key == "cloudflare" else None,
                                      cloudflare.connection() if key == "cloudflare" else None), "testing": testing}
    # Discord checks and Slack deliveries finish independently. Neither clears the other's failure.
    slack = Settings().get("notifications", "slack_webhook")
    if slack:
      entry = status["notifications"]
      if entry["state"] == "not_configured":
        entry.update(state="ok", message="Slack configured.")
      error = Notifications().slack_error(slack)
      if error:
        entry["channels"] = {**(entry["channels"] or {}), "slack_webhook": error}
        entry["message"] = "; ".join(entry["channels"].values())
        if entry["state"] != "applying":
          entry["state"] = "error"
    status["notifications"]["heartbeat"] = Notifications().heartbeat()
    status["cloudflare"]["details"] = {
        "account_id": cloudflare.get_account_id(required=False),
        "tunnel_id": cloudflare.get_tunnel_id(required=False),
        "tunnel_name": cloudflare.tunnel_name,
        "tunnel_status": cloudflare.tunnel_status,
        "certificates": certificates,
    }
    return status
