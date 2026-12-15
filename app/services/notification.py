import logging
from datetime import datetime, timedelta
from types import SimpleNamespace

import requests
from playhouse.shortcuts import model_to_dict

import config
from services.base import Base
from services.cloudflare import Cloudflare
from services.db.models import Notification, db
from services.updates import UpdateFeed, Updates
from utils.common import get_env, utcnow
from utils.executor import NOTIFICATIONS_EXECUTOR, submit_with_context
from utils.retry import is_transient, retry

logger = logging.getLogger(__name__)

NOTIFICATION_STYLES = {
    "info": {"emoji": "ℹ️", "color": 3447003},
    "success": {"emoji": "✅", "color": 3066993},
    "warning": {"emoji": "⚠️", "color": 15105570},
    "error": {"emoji": "❌", "color": 15158332},
}


_session = requests.Session()


def webhook_failure(error: Exception, name: str) -> tuple[str, bool]:
  """Why a webhook request failed, without its URL (which holds the webhook token), and
  whether that clears by itself."""
  if isinstance(error, requests.HTTPError):
    message = f"{name} answered HTTP {error.response.status_code}"
  elif isinstance(error, requests.Timeout):
    message = f"{name} did not answer in time"
  elif isinstance(error, requests.ConnectionError):
    message = f"could not reach {name}"
  else:
    message = f"{name} request failed ({type(error).__name__})"
  return message, is_transient(error)


def _request_webhook(method: str, url: str, name: str, timeout: float, delays=(), **kwargs) -> tuple[str, bool] | None:
  """Request a webhook, waiting `timeout` seconds for each attempt and retrying a failure that clears by itself after
  each of `delays`; returns why it failed and whether that clears by itself, or None."""
  try:
    retry(lambda: _session.request(method, url, timeout=timeout, **kwargs).raise_for_status(), delays=delays)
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


TEST_NOTIFICATION = SimpleNamespace(
    type="success",
    content="Test notification — this channel is configured correctly.",
    link=None,
)

# One row per delivery channel, keyed by its `notifications` settings field
CHANNELS = {
    "discord_webhook": {"name": "Discord", "payload": _discord_payload},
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
    self._revision: int | None = None

  def install(self, values: dict, revision: int):
    """Deliver to the channels of `values`, the notifications section saved at `revision`. A revision older than the
    one installed is ignored, so the last save is the one in use."""
    with self.lock:
      if self._revision is None or revision > self._revision:
        self.notifications_config, self._revision = dict(values), revision

  def notify(self, message: str, type: str = "info", link: str | None = None, key: tuple[str, ...] | None = None):
    """A notice: logged at its level, recorded as a Notification row, pushed on the `notifications` feed and sent to the
    channels on their pool. An error or a warning the same as one recorded within `NOTIFICATION_REPEAT_WINDOW_SECONDS`
    (its type, text and key) is only logged, unless a success of its key was recorded after that one. `key` names the
    operation and its subject's ids, as a task key does (`("deploy", container_id)`), shared by its success and its
    failure. `link` is the path of a page of the UI, recorded as the manager's full address of it, so a channel's
    message links to it too."""
    log = logger.info if type in ("info", "success") else getattr(logger, type)
    joined = ":".join(key) if key else None
    with db.atomic("IMMEDIATE"):
      same = Notification.select(Notification.created_at).where(
          (Notification.type == type) & (Notification.content == message)
          & (Notification.key.is_null() if joined is None else Notification.key == joined)
          & (Notification.created_at > utcnow() - timedelta(seconds=config.NOTIFICATION_REPEAT_WINDOW_SECONDS))
      ).order_by(Notification.created_at.desc()).first() if type in ("warning", "error") else None
      held = same is not None and not (joined is not None and Notification.select().where(
          (Notification.key == joined) & (Notification.type == "success") & (Notification.created_at > same.created_at)).exists())
      notification = None if held else Notification.create(
          content=message, type=type, key=joined, link=link and f"https://{Cloudflare().manager_hostname}{link}")
    if notification is None:
      log(f"{message} (already sent in the last {config.NOTIFICATION_REPEAT_WINDOW_SECONDS // 60} minutes)")
      return
    log(message)
    Updates().publish(UpdateFeed.NOTIFICATIONS, [model_to_dict(notification, recurse=False)])
    submit_with_context(NOTIFICATIONS_EXECUTOR, self.dispatch, notification)

  def get_notification_value(self, key: str, default=None):
    with self.lock:
      return self.notifications_config.get(key, default)

  def check_config(self, values: dict, send: bool = True) -> list[str]:
    """Check every configured channel (each is optional) and return their names. Raises
    ChannelCheckFailed naming the ones that failed. With send, each gets a test message;
    without, its webhook is only read, which posts nothing to the channel."""
    source = _source()
    configured = {field: channel for field, channel in CHANNELS.items() if values.get(field)}
    checked = {"timeout": config.SETTINGS_TEST_TIMEOUT_SECONDS, "delays": config.SETTINGS_TEST_RETRY_DELAYS}

    failures = {}
    for field, channel in configured.items():
      if send:
        failure = _request_webhook("POST", values[field], channel["name"], **checked,
                                   json=channel["payload"](TEST_NOTIFICATION, source))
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
        failure = _request_webhook("POST", webhook_url, channel["name"], timeout=config.NOTIFICATION_TIMEOUT_SECONDS,
                                   json=channel["payload"](instance, source))
        if failure:
          logger.error(f"Failed to send notification to {channel['name']}: {failure[0]}")
      except Exception as e:
        logger.error(f"Failed to send notification to {channel['name']}: {e}")
