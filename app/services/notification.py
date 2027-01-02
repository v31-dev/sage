import logging
from datetime import datetime, timedelta
from html import escape
from types import SimpleNamespace

import httpx
from peewee import PeeweeException
from playhouse.shortcuts import model_to_dict

import config
from services.base import Base
from services.cloudflare import Cloudflare
from services.db.models import Notification
from services.updates import UpdateFeed, Updates, UpdateSource
from utils.common import get_env, utcnow
from utils.executor import NOTIFICATIONS_EXECUTOR, submit_with_context
from utils.retry import NETWORK_ERRORS, is_transient, retry

logger = logging.getLogger(__name__)

NOTIFICATION_STYLES = {
    "info": {"emoji": "ℹ️", "color": 3447003},
    "success": {"emoji": "✅", "color": 3066993},
    "warning": {"emoji": "⚠️", "color": 15105570},
    "error": {"emoji": "❌", "color": 15158332},
}


_client = httpx.Client()


def webhook_failure(error: Exception, name: str) -> tuple[str, bool]:
  """Why a webhook request failed, without its URL (which holds the webhook token), and
  whether that clears by itself."""
  if isinstance(error, httpx.HTTPStatusError):
    message = f"{name} answered HTTP {error.response.status_code}"
  elif isinstance(error, httpx.TimeoutException):
    message = f"{name} did not answer in time"
  elif isinstance(error, NETWORK_ERRORS):
    message = f"could not reach {name}"
  else:
    message = f"{name} request failed ({type(error).__name__})"
  return message, is_transient(error)


def _request_webhook(method: str, url: str, name: str, timeout: float, delays=(), **kwargs) -> tuple[str, bool] | None:
  """Request a webhook, waiting `timeout` seconds for each attempt and retrying a failure that clears by itself after
  each of `delays`; returns why it failed and whether that clears by itself, or None."""
  try:
    retry(lambda: _client.request(method, url, timeout=timeout, **kwargs).raise_for_status(), delays=delays)
  except Exception as e:
    return webhook_failure(e, name)
  return None


class ChannelCheckFailed(ValueError):
  """Some configured channels failed a check. `failures` is {field: (reason, transient)}."""

  def __init__(self, failures: dict[str, tuple[str, bool]], configured: int, prefix: str = ""):
    self.failures = failures
    # Only a section whose every channel failed, each in a way that clears by itself, is
    # retrying. A partial failure needs the user.
    self.transient = len(failures) == configured and all(transient for _, transient in failures.values())
    reasons = "; ".join(reason for reason, _ in failures.values())
    super().__init__(f"{prefix}: {reasons}." if prefix else reasons)

  @property
  def channels(self) -> dict[str, str]:
    """Why each failing channel failed, by its settings field."""
    return {field: reason for field, (reason, _) in self.failures.items()}


def _source() -> str:
  """The manager's name and domain."""
  return f"{get_env('TS_NAME')} {get_env('DOMAIN')}"


def _discord_payload(instance, source):
  style = NOTIFICATION_STYLES.get(instance.type, NOTIFICATION_STYLES["info"])
  embed = {
      "title": f"{style['emoji']} {source}",
      "description": instance.content,
      "color": style["color"],
  }
  if instance.link:
    embed["fields"] = [{"name": "", "value": instance.link, "inline": False}]
  return {"embeds": [embed]}


def _slack_payload(instance, source):
  style = NOTIFICATION_STYLES.get(instance.type, NOTIFICATION_STYLES["info"])
  text = f"{style['emoji']} {source}\n{instance.content}"
  if instance.link:
    text += f"\n{instance.link}"
  # Slack reads &, < and > as control characters: a raw <!channel> would notify everyone.
  return {"text": escape(text, quote=False), "mrkdwn": False, "unfurl_links": False, "unfurl_media": False}


TEST_NOTIFICATION = SimpleNamespace(
    type="success",
    content="Test notification — this channel is configured correctly.",
    link=None,
)

# One row per delivery channel, keyed by its `notifications` settings field
CHANNELS = {
    "discord_webhook": {"name": "Discord", "payload": _discord_payload, "readable": True},
    "slack_webhook": {"name": "Slack", "payload": _slack_payload, "readable": False},
}


def list_notifications(limit: int | None = None, from_ts: datetime | None = None, to_ts: datetime | None = None) -> list[dict]:
  """The notices, newest first: after `from_ts` and up to `to_ts`, the newest `limit` of them."""
  query = Notification.select().order_by(Notification.created_at.desc())
  if from_ts:
    query = query.where(Notification.created_at > from_ts)
  if to_ts:
    query = query.where(Notification.created_at <= to_ts)
  if limit:
    query = query.limit(limit)
  return list(query.dicts())


class Notifications(Base):
  def __init__(self):
    super().__init__()
    self.notifications_config = {}
    self._slack_error: str | None = None
    self._revision: int | None = None
    # When the last heartbeat to the installed address ended, and why it failed.
    self._heartbeat: dict | None = None
    # When each warning or error can be sent again, by type, message template and key.
    self._sent: dict[tuple[str, str, tuple[str, ...] | None], datetime] = {}

  def install(self, values: dict, revision: int):
    """Deliver to the channels of `values`, the notifications section saved at `revision`. A revision older than the
    one installed is ignored, so the last save is the one in use."""
    with self.lock:
      if self._revision is None or revision > self._revision:
        if values.get("slack_webhook") != self.notifications_config.get("slack_webhook"):
          self._slack_error = None
        if values.get("heartbeat_url") != self.notifications_config.get("heartbeat_url"):
          self._heartbeat = None
        self.notifications_config, self._revision = dict(values), revision

  def notify(self, message: str, type: str = "info", link: str | None = None, key: tuple[str, ...] | None = None,
             *, repeat_after: int | None = None, **values):
    """Record, publish and send a notice. If recording fails, still send it. A link is a UI path.
    Supply values for named placeholders in a fixed template, or pass plain text alone.
    A warning or error starts a repeat window of repeat_after seconds for its type, template and key.
    A success clears the window for its operation and subject, e.g. ("deploy", container_id)."""
    log = logger.info if type in ("info", "success") else getattr(logger, type)
    template = message
    if values:
      message = template.format(**values)
    if self._is_repeat(type, template, key, repeat_after):
      log(f"{message} (already sent within the repeat window)")
      return
    log(message)
    notification = Notification(content=message, type=type, key=":".join(key) if key else None,
                                link=link and f"https://{Cloudflare().manager_hostname}{link}")
    try:
      notification.save(force_insert=True)
    except PeeweeException as error:
      logger.error(f"Could not record a notice, which is only sent: {error}")
    else:
      Updates().publish(UpdateFeed.NOTIFICATIONS, [model_to_dict(notification, recurse=False)])
    submit_with_context(NOTIFICATIONS_EXECUTOR, self.dispatch, notification)

  def _is_repeat(self, type: str, template: str, key: tuple[str, ...] | None, repeat_after: int | None) -> bool:
    """Check and remember a notice in one step. Only a sent notice starts a window."""
    with self.lock:
      if type == "success" and key:
        self._sent = {sent: until for sent, until in self._sent.items() if sent[2] != key}
      if type not in ("warning", "error"):
        return False
      now = utcnow()
      self._sent = {sent: until for sent, until in self._sent.items() if until > now}
      if (type, template, key) in self._sent:
        return True
      seconds = config.NOTIFICATION_REPEAT_WINDOW_SECONDS if repeat_after is None else repeat_after
      self._sent[type, template, key] = now + timedelta(seconds=seconds)
      return False

  def get_notification_value(self, key: str, default=None):
    with self.lock:
      return self.notifications_config.get(key, default)

  def slack_error(self, url: str) -> str | None:
    with self.lock:
      return self._slack_error if url == self.notifications_config.get("slack_webhook") else None

  def heartbeat(self) -> dict | None:
    with self.lock:
      return self._heartbeat

  def send_heartbeat(self):
    """Request the heartbeat address once, which tells the watcher behind it that Sage runs, and keep the result."""
    url = self.get_notification_value("heartbeat_url")
    if not url:
      return
    failure = _request_webhook("GET", url, "the address", timeout=config.NOTIFICATION_TIMEOUT_SECONDS,
                               delays=config.NOTIFICATION_RETRY_DELAYS)
    error = failure[0] if failure else None
    if error:
      logger.warning(f"Heartbeat failed: {error}")
    with self.lock:
      if url != self.notifications_config.get("heartbeat_url"):
        return
      self._heartbeat = {"at": utcnow().isoformat(), "error": error}
    Updates().changed(UpdateSource.CHECKS)

  def _send(self, field, url, channel, instance, source, **options):
    failure = _request_webhook("POST", url, channel["name"], json=channel["payload"](instance, source), **options)
    if field == "slack_webhook":
      error = failure[0] if failure else None
      with self.lock:
        if url != self.notifications_config.get(field) or error == self._slack_error:
          return failure
        self._slack_error = error
      Updates().changed(UpdateSource.CHECKS)
    return failure

  def check_config(self, values: dict, send: bool = True) -> list[str]:
    """Return the names of the channels checked. Raises
    ChannelCheckFailed naming the ones that failed. With send, each gets a test message;
    without, only webhooks that support a read are checked."""
    source = _source()
    configured = {field: channel for field, channel in CHANNELS.items() if values.get(field) and (send or channel["readable"])}
    checked = {"timeout": config.SETTINGS_TEST_TIMEOUT_SECONDS, "delays": config.SETTINGS_TEST_RETRY_DELAYS}

    failures = {}
    for field, channel in configured.items():
      if send:
        failure = self._send(field, values[field], channel, TEST_NOTIFICATION, source, **checked)
      else:
        failure = _request_webhook("GET", values[field], channel["name"], **checked)
      if failure:
        failures[field] = failure

    if failures:
      raise ChannelCheckFailed(
          failures, len(configured), "The test message was not delivered" if send else "")
    return [channel["name"] for channel in configured.values()]

  def dispatch(self, instance):
    if isinstance(instance, dict):
      instance = SimpleNamespace(type=instance.get("type", "info"),
                                 content=instance["content"],
                                 link=instance.get("link"),)

    source = _source()

    for field, channel in CHANNELS.items():
      webhook_url = self.get_notification_value(field)
      if not webhook_url:
        continue
      try:
        failure = self._send(field, webhook_url, channel, instance, source, timeout=config.NOTIFICATION_TIMEOUT_SECONDS,
                             delays=config.NOTIFICATION_RETRY_DELAYS)
        if failure:
          logger.error(f"Failed to send notification to {channel['name']}: {failure[0]}")
      except Exception as e:
        logger.error(f"Failed to send notification to {channel['name']}: {e}")
