import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

import config
from services import notification
from services.db.models import Notification
from services.notification import (CHANNELS, NOTIFICATION_STYLES, TEST_NOTIFICATION, ChannelCheckFailed, Notifications, _request_webhook,
                                   list_notifications, webhook_failure)
from services.settings import Settings
from services.updates import UpdateFeed, Updates
from tests.conftest import Signals
from utils import retry as retry_module

URL = "https://discord.com/api/webhooks/1/SECRET-TOKEN"


def http_response(status):
  return httpx.Response(status, request=httpx.Request("POST", URL))


def discord_payload(instance, source="manager example.test"):
  return CHANNELS["discord_webhook"]["payload"](instance, source)


@pytest.fixture
def discord(monkeypatch):
  """Discord behind the real client: `outcome` is the status it answers, or the error that reaching it raises."""
  state = SimpleNamespace(outcome=204, requests=[])

  def handle(request):
    state.requests.append(request)
    if isinstance(state.outcome, Exception):
      raise state.outcome
    return httpx.Response(state.outcome, headers={"Location": "/elsewhere"} if state.outcome == 301 else None)

  with httpx.Client(transport=httpx.MockTransport(handle)) as client:
    monkeypatch.setattr(notification, "_client", client)
    yield state


@pytest.fixture
def webhook(monkeypatch):
  """Replaces the webhook request: `failure` is what it returns (or raises, if an exception)."""
  state = SimpleNamespace(failure=None, calls=[])

  def fake(method, url, name, **kwargs):
    state.calls.append((method, url, name, kwargs))
    if isinstance(state.failure, Exception):
      raise state.failure
    return state.failure

  monkeypatch.setattr(notification, "_request_webhook", fake)
  return state


@pytest.fixture
def notifications(db):
  return Notifications()


@pytest.fixture
def configured_notifications(db):
  notifications = Notifications()
  notifications.install({"discord_webhook": URL}, 1)
  return notifications


class TestWebhookFailure:
  @pytest.mark.parametrize("status, transient", [(400, False), (401, False), (404, False), (429, True), (500, True), (503, True)])
  def test_an_http_error_names_the_status_and_says_whether_it_clears(self, status, transient):
    response = http_response(status)
    error = httpx.HTTPStatusError(f"HTTP {status}", request=response.request, response=response)
    assert webhook_failure(error, "Discord") == (f"Discord answered HTTP {status}", transient)

  @pytest.mark.parametrize("error", [httpx.TimeoutException("slow"), httpx.ConnectTimeout("slow")])
  def test_a_timeout_clears_by_itself(self, error):
    assert webhook_failure(error, "Discord") == ("Discord did not answer in time", True)

  def test_a_connection_error_clears_by_itself(self):
    assert webhook_failure(httpx.ConnectError("down"), "Discord") == ("could not reach Discord", True)

  def test_anything_else_is_not_transient_and_names_only_its_type(self):
    assert webhook_failure(ValueError("boom"), "Discord") == ("Discord request failed (ValueError)", False)

  @pytest.mark.parametrize("error", [
      httpx.HTTPStatusError(f"500 Server Error for url: {URL}", request=http_response(500).request, response=http_response(500)),
      httpx.ConnectError(f"ConnectError for url: {URL}"),
      httpx.TimeoutException(f"timed out: {URL}"),
      RuntimeError(f"failed: {URL}"),
  ])
  def test_the_reason_never_holds_the_webhook_url(self, error):
    reason, _ = webhook_failure(error, "Discord")
    assert "SECRET-TOKEN" not in reason


class TestRequestWebhook:
  def test_a_successful_request_has_no_failure(self, discord):
    assert _request_webhook("POST", URL, "Discord", 5, json={"a": 1}) is None

  def test_it_passes_the_method_url_timeout_and_arguments_on(self, discord):
    _request_webhook("POST", URL, "Discord", 3, json={"a": 1})
    [request] = discord.requests
    assert (request.method, request.url, json.loads(request.content)) == ("POST", URL, {"a": 1})
    assert set(request.extensions["timeout"].values()) == {3}

  def test_an_http_error_status_is_a_failure(self, discord):
    discord.outcome = 500
    assert _request_webhook("GET", URL, "Discord", 5) == ("Discord answered HTTP 500", True)

  def test_an_exception_from_the_request_is_a_failure(self, discord):
    discord.outcome = httpx.ConnectError("down")
    assert _request_webhook("GET", URL, "Discord", 5) == ("could not reach Discord", True)

  def test_a_redirect_is_a_failure_and_is_not_followed(self, discord):
    discord.outcome = 301
    assert _request_webhook("POST", URL, "Discord", 5, json={}) == ("Discord answered HTTP 301", False)
    assert len(discord.requests) == 1

  @pytest.mark.parametrize("url", ["discord.com/api/webhooks/1/x", "htps://discord.com/api/webhooks/1/x"])
  def test_an_address_without_a_valid_scheme_does_not_clear_by_itself(self, monkeypatch, url):
    with httpx.Client() as client:
      monkeypatch.setattr(notification, "_client", client)
      assert _request_webhook("GET", url, "Discord", 5, delays=(60,)) == ("Discord request failed (UnsupportedProtocol)", False)

  @pytest.mark.parametrize("outcome, attempts", [(503, 3), (404, 1)])
  def test_a_failure_that_clears_by_itself_is_tried_again_after_each_delay(self, discord, monkeypatch, outcome, attempts):
    sleeps = []
    monkeypatch.setattr(retry_module.time, "sleep", sleeps.append)
    discord.outcome = outcome

    assert _request_webhook("GET", URL, "Discord", 5, delays=(1, 2)) is not None
    assert (len(discord.requests), sleeps) == (attempts, [1, 2][:attempts - 1])


class TestChannelCheckFailed:
  def test_it_is_a_value_error(self):
    assert isinstance(ChannelCheckFailed({"a": ("x", True)}, 1), ValueError)

  def test_it_clears_by_itself_when_every_configured_channel_failed_that_way(self):
    failures = {"a": ("A down", True), "b": ("B down", True)}
    assert ChannelCheckFailed(failures, configured=2).transient is True

  def test_one_failure_that_does_not_clear_makes_it_permanent(self):
    failures = {"a": ("A down", True), "b": ("B refused", False)}
    assert ChannelCheckFailed(failures, configured=2).transient is False

  def test_a_partial_failure_needs_the_user_even_if_it_would_clear(self):
    assert ChannelCheckFailed({"a": ("A down", True)}, configured=2).transient is False

  def test_the_message_is_the_prefix_and_the_reasons(self):
    failures = {"a": ("A down", True), "b": ("B refused", False)}
    assert str(ChannelCheckFailed(failures, 2, "Not delivered")) == "Not delivered: A down; B refused."

  def test_without_a_prefix_the_message_is_just_the_reasons(self):
    assert str(ChannelCheckFailed({"a": ("A down", True)}, 1)) == "A down"

  def test_channels_gives_the_reason_by_field(self):
    failures = {"a": ("A down", True), "b": ("B refused", False)}
    assert ChannelCheckFailed(failures, 2).channels == {"a": "A down", "b": "B refused"}


class TestDiscordPayload:
  def test_the_message_is_one_embed(self):
    payload = discord_payload(SimpleNamespace(type="success", content="Deployed", link=None))

    assert payload == {"embeds": [{"title": "✅ manager example.test", "description": "Deployed", "color": 3066993}]}

  @pytest.mark.parametrize("kind", list(NOTIFICATION_STYLES))
  def test_each_type_has_its_own_emoji_and_color(self, kind):
    embed = discord_payload(SimpleNamespace(type=kind, content="x", link=None))["embeds"][0]

    assert embed["title"].startswith(NOTIFICATION_STYLES[kind]["emoji"])
    assert embed["color"] == NOTIFICATION_STYLES[kind]["color"]

  def test_an_unknown_type_looks_like_info(self):
    embed = discord_payload(SimpleNamespace(type="surprise", content="x", link=None))["embeds"][0]
    assert embed["color"] == NOTIFICATION_STYLES["info"]["color"]

  def test_a_link_is_added_as_a_field(self):
    embed = discord_payload(SimpleNamespace(type="info", content="x", link="https://app.example.test/p"))["embeds"][0]
    assert embed["fields"] == [{"name": "", "value": "https://app.example.test/p", "inline": False}]

  def test_without_a_link_there_are_no_fields(self):
    assert "fields" not in discord_payload(SimpleNamespace(type="info", content="x", link=""))["embeds"][0]


class TestLoadingTheConfig:
  def test_values_come_from_the_installed_section(self, configured_notifications):
    assert configured_notifications.get_notification_value("discord_webhook") == URL

  def test_an_unknown_key_gives_the_default(self, notifications):
    assert notifications.get_notification_value("nope", "fallback") == "fallback"

  def test_a_newly_installed_section_replaces_the_last_and_saved_settings_alone_do_not(self, configured_notifications):
    Settings().set("notifications", {"discord_webhook": "https://discord.com/api/webhooks/2/saved"})
    assert configured_notifications.get_notification_value("discord_webhook") == URL

    configured_notifications.install({"discord_webhook": "https://discord.test/other"}, 2)

    assert configured_notifications.get_notification_value("discord_webhook") == "https://discord.test/other"

  def test_a_revision_older_than_the_one_installed_is_ignored(self, configured_notifications):
    configured_notifications.install({"discord_webhook": "https://discord.test/newer"}, 3)
    configured_notifications.install({"discord_webhook": "https://discord.test/older"}, 2)
    configured_notifications.install({"discord_webhook": "https://discord.test/again"}, 3)
    assert configured_notifications.get_notification_value("discord_webhook") == "https://discord.test/newer"


class TestCheckConfig:
  @pytest.mark.parametrize("config", [{}, {"discord_webhook": ""}, {"discord_webhook": None}])
  def test_without_a_configured_channel_nothing_is_checked(self, notifications, webhook, config):
    assert notifications.check_config(config) == []
    assert webhook.calls == []

  def test_it_returns_the_names_of_the_channels_it_checked(self, notifications, webhook):
    assert notifications.check_config({"discord_webhook": URL}) == ["Discord"]

  def test_with_send_each_channel_gets_a_test_message(self, notifications, webhook):
    notifications.check_config({"discord_webhook": URL}, send=True)

    [(method, url, name, kwargs)] = webhook.calls
    assert (method, url, name) == ("POST", URL, "Discord")
    embed = kwargs["json"]["embeds"][0]
    assert embed["description"] == TEST_NOTIFICATION.content
    assert embed["title"].endswith("manager example.test")

  def test_without_send_the_webhook_is_only_read(self, notifications, webhook):
    notifications.check_config({"discord_webhook": URL}, send=False)
    assert webhook.calls == [("GET", URL, "Discord", {"timeout": config.SETTINGS_TEST_TIMEOUT_SECONDS,
                                                      "delays": config.SETTINGS_TEST_RETRY_DELAYS})]

  def test_a_failing_channel_raises_with_the_reason(self, notifications, webhook):
    webhook.failure = ("Discord answered HTTP 404", False)

    with pytest.raises(ChannelCheckFailed) as raised:
      notifications.check_config({"discord_webhook": URL})

    assert str(raised.value) == "The test message was not delivered: Discord answered HTTP 404."
    assert raised.value.channels == {"discord_webhook": "Discord answered HTTP 404"}
    assert raised.value.transient is False

  def test_a_failure_that_clears_by_itself_is_marked_transient(self, notifications, webhook):
    webhook.failure = ("could not reach Discord", True)

    with pytest.raises(ChannelCheckFailed) as raised:
      notifications.check_config({"discord_webhook": URL})

    assert raised.value.transient is True

  def test_without_send_the_message_has_no_prefix(self, notifications, webhook):
    webhook.failure = ("Discord answered HTTP 404", False)

    with pytest.raises(ChannelCheckFailed, match="^Discord answered HTTP 404$"):
      notifications.check_config({"discord_webhook": URL}, send=False)


class TestHeartbeat:
  ADDRESS = "https://watcher.example.test/SECRET-TOKEN"

  @pytest.fixture
  def beating(self, notifications, clock):
    notifications.install({"heartbeat_url": self.ADDRESS}, 1)
    return notifications

  def test_it_gets_the_address_without_a_body_and_keeps_when(self, beating, discord, clock):
    beating.send_heartbeat()
    [request] = discord.requests
    assert (request.method, str(request.url), request.content) == ("GET", self.ADDRESS, b"")
    assert beating.heartbeat() == {"at": clock.current.isoformat(), "error": None}

  def test_a_failure_says_why_without_the_address_and_sends_no_notice(self, beating, discord, clock, caplog):
    discord.outcome = 404
    beating.send_heartbeat()
    assert beating.heartbeat() == {"at": clock.current.isoformat(), "error": "the address answered HTTP 404"}
    assert len(discord.requests) == 1
    assert "SECRET-TOKEN" not in caplog.text
    assert Notification.select().count() == 0

  def test_a_failure_that_clears_by_itself_is_tried_once_more_after_two_seconds(self, beating, discord, monkeypatch):
    waits = []
    monkeypatch.setattr(retry_module.time, "sleep", waits.append)
    discord.outcome = 503
    beating.send_heartbeat()
    assert (len(discord.requests), waits) == (2, [2])

  def test_without_an_address_nothing_is_sent(self, configured_notifications, discord):
    configured_notifications.send_heartbeat()
    assert (discord.requests, configured_notifications.heartbeat()) == ([], None)

  def test_the_result_is_kept_by_a_save_of_other_fields_and_dropped_by_another_address(self, beating, discord):
    beating.send_heartbeat()
    beating.install({"heartbeat_url": self.ADDRESS, "discord_webhook": URL}, 2)
    assert beating.heartbeat() is not None
    beating.install({"heartbeat_url": self.ADDRESS + "2"}, 3)
    assert beating.heartbeat() is None

  def test_the_result_of_an_address_replaced_meanwhile_is_dropped(self, beating, monkeypatch):
    monkeypatch.setattr(notification, "_request_webhook",
                        lambda *args, **kwargs: beating.install({"heartbeat_url": self.ADDRESS + "2"}, 2))
    beating.send_heartbeat()
    assert beating.heartbeat() is None

  def test_it_is_no_channel_for_notices(self, beating, discord):
    beating.dispatch({"content": "hello"})
    assert discord.requests == []


class TestDispatch:
  def test_a_channel_without_a_webhook_is_skipped(self, notifications, webhook):
    notifications.dispatch({"content": "hello"})
    assert webhook.calls == []

  def test_it_posts_the_notification_to_each_configured_channel(self, configured_notifications, webhook):
    configured_notifications.dispatch({"type": "error", "content": "Deploy failed", "link": "https://app.example.test/p"})

    [(method, url, name, kwargs)] = webhook.calls
    assert (method, url, name, kwargs["timeout"]) == ("POST", URL, "Discord", config.NOTIFICATION_TIMEOUT_SECONDS)
    embed = kwargs["json"]["embeds"][0]
    assert embed["title"] == f"{NOTIFICATION_STYLES['error']['emoji']} manager example.test"
    assert embed["description"] == "Deploy failed"
    assert embed["color"] == NOTIFICATION_STYLES["error"]["color"]
    assert embed["fields"][0]["value"] == "https://app.example.test/p"

  def test_a_dict_without_a_type_is_info_and_without_a_link_has_none(self, configured_notifications, webhook):
    configured_notifications.dispatch({"content": "hello"})

    embed = webhook.calls[0][3]["json"]["embeds"][0]
    assert embed["color"] == NOTIFICATION_STYLES["info"]["color"]
    assert "fields" not in embed

  def test_an_object_is_used_as_it_is(self, configured_notifications, webhook):
    configured_notifications.dispatch(SimpleNamespace(type="warning", content="Disk is full", link=None))

    embed = webhook.calls[0][3]["json"]["embeds"][0]
    assert embed["description"] == "Disk is full"
    assert embed["color"] == NOTIFICATION_STYLES["warning"]["color"]

  def test_a_failed_delivery_is_logged_not_raised(self, configured_notifications, webhook, caplog):
    webhook.failure = ("Discord answered HTTP 500", True)

    with caplog.at_level(logging.ERROR, logger="services.notification"):
      configured_notifications.dispatch({"content": "hello"})

    assert "Failed to send notification to Discord: Discord answered HTTP 500" in caplog.text

  @pytest.mark.parametrize("status, attempts", [(503, 2), (429, 2), (404, 1), (204, 1)])
  def test_a_failure_that_clears_by_itself_is_tried_once_more_after_two_seconds(
          self, configured_notifications, discord, monkeypatch, status, attempts):
    sleeps = []
    monkeypatch.setattr(retry_module.time, "sleep", sleeps.append)
    discord.outcome = status
    configured_notifications.dispatch({"content": "hello"})
    assert (len(discord.requests), sleeps) == (attempts, [2] * (attempts - 1))

  def test_an_exception_is_logged_not_raised(self, configured_notifications, webhook, caplog):
    webhook.failure = RuntimeError("boom")

    with caplog.at_level(logging.ERROR, logger="services.notification"):
      configured_notifications.dispatch({"content": "hello"})

    assert "Failed to send notification to Discord: boom" in caplog.text


class TestNotify:
  @pytest.fixture
  def sent(self, monkeypatch):
    """What was handed to the channels' pool."""
    sent = []
    monkeypatch.setattr(notification, "submit_with_context", lambda executor, func, *args: sent.append((executor, func, args)))
    return sent

  @pytest.fixture
  def hub(self, register):
    return register(Updates, Signals())

  def test_a_notice_is_recorded_pushed_and_sent_with_its_page_as_the_managers_address(
          self, configured_notifications, hub, sent, caplog):
    with caplog.at_level(logging.INFO, logger="services.notification"):
      configured_notifications.notify("Demo / Web on w1 deployed.", "success", "/applications/demo/web")
    [row] = Notification.select()
    assert (row.type, row.content, row.link) == ("success", "Demo / Web on w1 deployed.",
                                                 "https://manager.core.example.test/applications/demo/web")
    [(feed, [pushed], _)] = hub.published
    assert (feed, pushed["id"], pushed["link"]) == (UpdateFeed.NOTIFICATIONS, row.id, row.link)
    [(executor, func, (instance,))] = sent
    assert (executor, func, instance.id) == (notification.NOTIFICATIONS_EXECUTOR, configured_notifications.dispatch, row.id)
    assert [(record.levelname, record.message) for record in caplog.records] == [("INFO", "Demo / Web on w1 deployed.")]

  @pytest.mark.parametrize("level, logged", [("info", "INFO"), ("warning", "WARNING"), ("error", "ERROR")])
  def test_a_notice_without_a_page_has_no_link_and_is_logged_at_its_level(self, notifications, hub, sent, caplog, level, logged):
    with caplog.at_level(logging.INFO, logger="services.notification"):
      notifications.notify("Manager started.", level)
    assert (Notification.get().link, caplog.records[-1].levelname) == (None, logged)

  def test_the_row_a_notice_pushes_is_the_row_the_list_returns(self, notifications, hub, sent):
    notifications.notify("Demo / Web on w1 deployed.", "success", "/applications/demo/web")
    [(_, [pushed], _)] = hub.published
    assert [pushed] == list_notifications()


class TestRepeats:
  """An error or warning the same as one sent within the window is held back from every channel, its row included."""

  FAILED = "Deploy of Demo / Web on w1 failed: the image could not be pulled"

  @pytest.fixture
  def sent(self, monkeypatch):
    sent = []
    monkeypatch.setattr(notification, "submit_with_context", lambda executor, func, *args: sent.append(args[0].content))
    return sent

  @pytest.fixture
  def hub(self, register):
    return register(Updates, Signals())

  def stored(self):
    return [(row.type, row.content, row.key) for row in Notification.select().order_by(Notification.id)]

  @pytest.mark.parametrize("level", ["error", "warning"])
  def test_a_repeat_within_the_window_is_only_logged(self, notifications, hub, sent, clock, caplog, level):
    notifications.notify(self.FAILED, level, "/applications/demo/web", ("deploy", "c1"))
    clock.advance(timedelta(minutes=14, seconds=59))
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="services.notification"):
      notifications.notify(self.FAILED, level, "/applications/demo/web", ("deploy", "c1"))
    assert (self.stored(), sent, len(hub.published)) == ([(level, self.FAILED, "deploy:c1")], [self.FAILED], 1)
    assert caplog.messages == [f"{self.FAILED} (already sent within the repeat window)"]

  def test_changing_values_share_a_window_but_each_worker_has_its_own(self, notifications, hub, sent):
    template = "Worker {hostname} disk usage is {usage}%."
    for hostname, usage in [("w1", 91), ("w1", 93), ("w2", 96)]:
      notifications.notify(template, "warning", key=("disk", hostname), hostname=hostname, usage=usage)
    assert sent == ["Worker w1 disk usage is 91%.", "Worker w2 disk usage is 96%."]
    assert self.stored() == [("warning", sent[0], "disk:w1"), ("warning", sent[1], "disk:w2")]

  def test_each_sent_notice_sets_its_own_expiry(self, notifications, hub, sent, clock):
    notifications.notify("Disk {usage}%", "warning", repeat_after=3600, usage=91)
    notifications.notify("Offline", "error", repeat_after=30)
    clock.advance(timedelta(seconds=30))
    notifications.notify("Offline", "error", repeat_after=30)
    clock.advance(timedelta(minutes=30))
    notifications.notify("Disk {usage}%", "warning", usage=93)
    clock.advance(timedelta(minutes=29, seconds=30))
    notifications.notify("Disk {usage}%", "warning", repeat_after=3600, usage=96)
    assert sent == ["Disk 91%", "Offline", "Offline", "Disk 96%"]

  def test_plain_text_is_never_interpreted_as_a_template(self, notifications, hub, sent):
    notifications.notify("Invalid configuration: {", "error")
    assert sent == ["Invalid configuration: {"]

  def test_the_window_runs_from_the_last_one_sent(self, notifications, hub, sent, clock):
    for _ in range(4):
      notifications.notify(self.FAILED, "error", key=("deploy", "c1"))
      clock.advance(timedelta(minutes=5))
    assert sent == [self.FAILED, self.FAILED]

  @pytest.mark.parametrize("other", [
      dict(message="Deploy of Demo / Web on w1 failed: the port is taken"),
      dict(key=("deploy", "c2")),
      dict(key=None),
      dict(type="warning"),
  ], ids=["another text", "another key", "no key", "another type"])
  def test_a_notice_that_differs_in_its_text_key_or_type_is_sent(self, notifications, hub, sent, other):
    notifications.notify(self.FAILED, "error", key=("deploy", "c1"))
    notifications.notify(**{"message": self.FAILED, "type": "error", "key": ("deploy", "c1"), **other})
    assert len(sent) == 2

  def test_a_success_of_its_key_ends_the_window(self, notifications, hub, sent):
    notifications.notify("Worker w1 is offline.", "error", "/workers/w1", ("connectivity", "w1"))
    notifications.notify("Worker w1 is back online.", "success", "/workers/w1", ("connectivity", "w1"))
    notifications.notify("Worker w1 is offline.", "error", "/workers/w1", ("connectivity", "w1"))
    notifications.notify("Worker w1 is offline.", "error", "/workers/w1", ("connectivity", "w1"))
    assert sent == ["Worker w1 is offline.", "Worker w1 is back online.", "Worker w1 is offline."]

  def test_a_success_of_another_key_or_without_one_leaves_it(self, notifications, hub, sent):
    notifications.notify(self.FAILED, "error", key=("deploy", "c1"))
    notifications.notify("Demo / Web on w2 deployed.", "success", key=("deploy", "c2"))
    notifications.notify("Manager started.", "success")
    notifications.notify(self.FAILED, "error", key=("deploy", "c1"))
    assert sent.count(self.FAILED) == 1

  def test_a_notice_without_a_key_has_its_window_too_and_nothing_ends_it(self, notifications, hub, sent):
    notifications.notify("The domains could not all be checked: w1 timed out", "error")
    notifications.notify("Manager started.", "success")
    notifications.notify("The domains could not all be checked: w1 timed out", "error")
    assert len(sent) == 2

  @pytest.mark.parametrize("level", ["info", "success"])
  def test_info_and_success_are_always_sent(self, notifications, hub, sent, level):
    for _ in range(3):
      notifications.notify("Platform backup created.", level, key=("backup_platform",))
    assert len(sent) == len(self.stored()) == 3

  def test_one_sent_by_many_threads_at_once_is_sent_once(self, notifications, hub, sent, thread_connections, eager_threads):
    with ThreadPoolExecutor(8) as pool:
      list(pool.map(lambda _: notifications.notify(self.FAILED, "error", key=("deploy", "c1")), range(40)))
    assert (sent, len(self.stored())) == ([self.FAILED], 1)

  def test_what_left_the_window_is_forgotten(self, notifications, hub, sent, clock):
    for minute in range(3):
      notifications.notify(f"{self.FAILED} {minute}", "error", key=("deploy", "c1"))
      clock.advance(timedelta(minutes=15))
    assert len(notifications._sent) == 1

  def test_the_limit_holds_while_nothing_can_be_recorded(self, notifications, hub, sent, db, clock):
    db.execute_sql("PRAGMA query_only = 1")
    for _ in range(3):
      notifications.notify(self.FAILED, "error", key=("deploy", "c1"))
    notifications.notify("Demo / Web on w1 deployed.", "success", key=("deploy", "c1"))
    notifications.notify(self.FAILED, "error", key=("deploy", "c1"))
    assert sent == [self.FAILED, "Demo / Web on w1 deployed.", self.FAILED]


class TestNotRecorded:
  def test_a_notice_that_can_not_be_recorded_is_sent_to_the_channels_and_not_pushed(
          self, configured_notifications, register, discord, monkeypatch, db, caplog):
    hub = register(Updates, Signals())
    monkeypatch.setattr(notification, "submit_with_context", lambda executor, func, *args: func(*args))
    db.execute_sql("PRAGMA query_only = 1")

    configured_notifications.notify("Deploy of Demo / Web on w1 failed", "error", "/applications/demo/web", ("deploy", "c1"))

    [request] = discord.requests
    [embed] = json.loads(request.content)["embeds"]
    assert (request.method, request.url, embed["description"], embed["fields"][0]["value"]) == (
        "POST", URL, "Deploy of Demo / Web on w1 failed", "https://manager.core.example.test/applications/demo/web")
    assert (hub.published, Notification.select().count()) == ([], 0)
    assert [message for message in caplog.messages if "record" in message] == [
        "Could not record a notice, which is only sent: attempt to write a readonly database"]


class TestList:
  def test_the_notices_are_newest_first_within_the_window_and_the_limit(self, db, clock):
    for minute in range(4):
      clock.set(datetime(2026, 1, 1, 9, minute))
      Notification.create(content=f"n{minute}")
    assert [row["content"] for row in list_notifications()] == ["n3", "n2", "n1", "n0"]
    assert [row["content"] for row in list_notifications(limit=2)] == ["n3", "n2"]
    assert [row["content"] for row in list_notifications(from_ts=datetime(2026, 1, 1, 9, 0),
                                                         to_ts=datetime(2026, 1, 1, 9, 2))] == ["n2", "n1"]


SLACK = "https://hooks.slack.com/services/T1/B2/secret"


def test_both_webhooks_receive_notices_but_only_discord_is_probed(notifications, webhook):
  values = {"discord_webhook": URL, "slack_webhook": SLACK}
  notifications.install(values, 1)
  assert notifications.check_config(values, send=False) == ["Discord"]
  notifications.dispatch({"content": "Disk full", "type": "warning", "link": "https://manager.example.test/worker"})
  assert [(method, url) for method, url, *_ in webhook.calls] == [("GET", URL), ("POST", URL), ("POST", SLACK)]
  assert webhook.calls[-1][3]["json"]["text"] == "⚠️ manager example.test\nDisk full\nhttps://manager.example.test/worker"


def test_a_slack_notice_is_sent_as_literal_text(notifications, webhook):
  notifications.install({"slack_webhook": SLACK}, 1)
  notifications.dispatch({"content": "a & b failed: <!channel>", "type": "error"})
  assert webhook.calls[-1][3]["json"]["text"].endswith("\na &amp; b failed: &lt;!channel&gt;")


def test_slack_failures_belong_to_the_saved_webhook(notifications, webhook):
  values = {"slack_webhook": SLACK}
  notifications.install(values, 1)
  webhook.failure = ("could not reach Slack", True)
  with pytest.raises(ChannelCheckFailed):
    notifications.check_config(values)
  assert notifications.slack_error(SLACK) == "could not reach Slack"
  notifications.install({"slack_webhook": SLACK + "new"}, 2)
  with pytest.raises(ChannelCheckFailed):
    notifications.check_config(values)
  assert notifications.slack_error(SLACK + "new") is None
