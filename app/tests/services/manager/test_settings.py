import asyncio
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace

import botocore.exceptions
import httpx
import pytest

import config
from services.certs import Certs
from services.cloudflare import Cloudflare, CloudflareError
from services.db.models import Setting
from services.logs import Logs
from services.manager import Manager
from services.manager.queue import SCOPES, TASK_NAMES, QueueMixin
from services.manager.settings import APPLYING_TASKS, SETTING_SECTIONS, SettingsMixin, _is_applying
from services.metrics import Metrics
from services.notification import ChannelCheckFailed, Notifications
from services.s3 import S3
from services.settings import SettingCheck, Settings
from services.tailscale import Tailscale
from services.updates import UpdateFeed, Updates, UpdateSource
from tests.services.test_certs import write_certificate
from tests.services.test_cloudflare import ACCOUNT, INGRESS, MANAGER_RECORD, TUNNELS, ZONE, Api, fail, ok, zone
from utils.errors import Conflict
from utils.executor import active_executor
from utils.logging import TaskFailed
from utils.queue import TaskQueue

STORE = {"access_key": "a", "secret_key": "a", "bucket": "a", "endpoint": "https://a.example.test", "path": "base"}
WEBHOOK = {"discord_webhook": "https://discord.com/api/webhooks/1/x"}


async def test_manager_starts_with_a_malformed_saved_endpoint_and_accepts_a_correction(db, register):
  register(Logs, SimpleNamespace(start_capture=lambda: None))
  register(Metrics, SimpleNamespace(start_sampler=lambda: None))
  Setting.create(key="s3", value={**STORE, "endpoint": "https://["})

  manager = Manager()
  assert manager.request_backup_discovery() is None
  with pytest.raises(Conflict):
    S3().session()
  with ThreadPoolExecutor(max_workers=1) as pool, active_executor.set(pool):
    await manager.check_setting("s3")
  check = Settings().check("s3")
  assert check.state == "error" and "S3 endpoint" in check.message

  Settings().set("s3", {"endpoint": STORE["endpoint"]})
  manager.settings_saved("s3")
  assert S3().session().target.endpoint == STORE["endpoint"]


def describe(error):
  return SettingsMixin.describe_check_error(error)


def client_error(status):
  response = {"Error": {"Code": "Failure", "Message": "nope"}, "ResponseMetadata": {"HTTPStatusCode": status}}
  return botocore.exceptions.ClientError(response, "ListObjectsV2")


class TestDescribeCheckError:
  def test_a_channel_failure_keeps_its_message_and_its_own_transient_flag(self):
    transient = ChannelCheckFailed({"discord_webhook": ("could not reach Discord", True)}, configured=1)
    permanent = ChannelCheckFailed({"discord_webhook": ("Discord answered HTTP 404", False)}, configured=1)

    assert describe(transient) == ("could not reach Discord", True)
    assert describe(permanent) == ("Discord answered HTTP 404", False)

  def test_a_partial_channel_failure_is_not_transient(self):
    error = ChannelCheckFailed({"a": ("A down", True)}, configured=2)
    assert describe(error) == ("A down", False)

  @pytest.mark.parametrize("status, transient", [(503, True), (403, False)])
  def test_an_s3_error_keeps_its_message_and_is_transient_only_for_a_server_error(self, status, transient):
    error = client_error(status)
    assert describe(error) == (str(error), transient)

  @pytest.mark.parametrize("status, transient", [(503, True), (429, True), (403, False)])
  def test_a_cloudflare_error_follows_its_own_flag(self, status, transient):
    error = CloudflareError(status, "reason")
    assert describe(error) == (f"Cloudflare answered HTTP {status}: reason", transient)

  @pytest.mark.parametrize("error", [httpx.ConnectError("failed: https://api.cloudflare.com/client/v4/zones"), httpx.ReadTimeout("slow")])
  def test_a_network_error_reaching_cloudflare_is_transient_and_hides_the_details(self, error):
    assert describe(error) == ("could not reach Cloudflare", True)

  @pytest.mark.parametrize("error", [ValueError("Every S3 field is required."), RuntimeError("boom"), KeyError("x")])
  def test_anything_else_is_permanent_with_its_own_message(self, error):
    assert describe(error) == (str(error), False)


class TestIsApplying:
  @pytest.mark.parametrize("name, key, params, sections", [
      ("check_tailscale", ["check_tailscale"], {}, {"tailscale"}),
      ("resync_worker", ["resync_worker", "w1"], {"hostname": "w1"}, set()),
      ("check_cloudflare", ["check_cloudflare"], {}, {"cloudflare"}),
      ("renew_certificates", ["renew_certificates"], {}, {"cloudflare"}),
      ("check_s3", ["check_s3"], {}, {"s3"}),
      ("check_s3", ["check_s3", "scheduled"], {}, set()),
      ("check_notifications", ["check_notifications"], {}, {"notifications"}),
      ("check_notifications", ["check_notifications", "scheduled"], {}, set()),
      ("backup_platform", ["backup_platform"], {}, set()),
  ])
  def test_a_task_makes_only_its_own_sections_apply_by_its_key(self, name, key, params, sections):
    queued = {"name": name, "key": key, "params": params}
    assert {section for section in APPLYING_TASKS if _is_applying(queued, section)} == sections

  def test_every_settings_section_has_applying_tasks(self):
    assert set(APPLYING_TASKS) == set(SETTING_SECTIONS)

  @pytest.mark.parametrize("key", SETTING_SECTIONS)
  def test_every_section_applies_while_its_own_check_runs(self, key):
    assert _is_applying({"name": f"check_{key}", "key": [f"check_{key}"], "params": {"key": key}}, key)

  @pytest.mark.parametrize("name", [key[0] for section, keys in APPLYING_TASKS.items() for key in keys
                                    if key != (f"check_{section}",)])
  def test_the_other_tasks_are_manager_methods(self, name):
    assert callable(getattr(Manager, name))


class Node:
  """The manager's node; `timeouts` are what each call was given."""

  def __init__(self, state="Running", dns_name="manager.tail1234.ts.net."):
    self.state, self.dns_name, self.timeouts = state, dns_name, []

  def status(self, timeout):
    self.timeouts.append(timeout)
    return {"BackendState": self.state, "Self": {"HostName": "manager", "DNSName": self.dns_name}}

  def peers(self, timeout):
    self.timeouts.append(timeout)
    return ["w1", "w2"]


class TestTailscaleCheck:
  def check(self, register, **node):
    register(Tailscale, Node(**node))
    return SettingsMixin._test_tailscale(SimpleNamespace(), {}, False)

  def test_a_node_named_ts_name_says_so(self, register):
    assert self.check(register) == "The node is running as manager; 2 other machine(s) on the tailnet."

  @pytest.mark.parametrize("dns_name", ["manager-1.tail1234.ts.net.", "renamed.tail1234.ts.net."])
  def test_a_node_under_another_name_says_which(self, register, dns_name):
    machine = dns_name.split(".")[0]

    assert self.check(register, dns_name=dns_name) == (
        f"The node is running as {machine}, not manager (TS_NAME); 2 other machine(s) on the tailnet.")

  def test_a_node_that_is_not_running_fails_the_check(self, register):
    with pytest.raises(ValueError, match=r"not running \(NeedsLogin\)"):
      self.check(register, state="NeedsLogin")

  def test_its_calls_wait_the_test_timeout(self, register, monkeypatch):
    monkeypatch.setattr(config, "SETTINGS_TEST_TIMEOUT_SECONDS", 3)
    node = register(Tailscale, Node())
    SettingsMixin._test_tailscale(SimpleNamespace(), {}, False)
    assert node.timeouts == [3, 3]


@pytest.fixture
def account(register):
  """Cloudflare connected to an account whose token is active and whose zone is visible; its tunnels are what the test
  lists in `api`."""
  api = Api()
  api.on("GET", "/user/tokens/verify", ok({"status": "active"}))
  api.on("GET", "/zones", ok([zone(ZONE, ACCOUNT)]))
  cloudflare = Cloudflare()
  cloudflare.http.close()
  cloudflare.http = httpx.Client(base_url="https://cloudflare.test", transport=httpx.MockTransport(api.handle))
  cloudflare._zone_id, cloudflare._account_id, cloudflare._tunnel_id = ZONE, ACCOUNT, "tunnel1"
  register(Cloudflare, cloudflare)
  yield api
  cloudflare.http.close()


class TestCloudflareCheck:
  def check(self, account, statuses):
    account.on("GET", TUNNELS, ok([{"id": name, "name": name, "status": status} for name, status in statuses.items()]))
    return SettingsMixin._test_cloudflare(SimpleNamespace(), {}, False)

  def test_the_check_keeps_no_health_and_names_the_platform_tunnels_health_as_the_listing_knows_it(self, account):
    statuses = {"sage-example.test-w1": "healthy", "sage-example.test": "degraded"}
    assert self.check(account, statuses) == "API token, zone example.test and account verified; tunnel health not known."
    assert Cloudflare().tunnel_statuses() == {}
    Cloudflare().tunnels()
    assert self.check(account, statuses) == "API token, zone example.test and account verified; tunnel degraded."

  def test_it_checks_the_tunnel_in_the_zones_account_while_not_connected(self, account):
    Cloudflare()._zone_id = Cloudflare()._account_id = Cloudflare()._tunnel_id = None
    assert self.check(account, {"sage-example.test": "healthy"}).startswith("API token, zone example.test and account verified")

  def test_without_the_platform_tunnel_the_check_fails(self, account):
    with pytest.raises(ValueError, match="The tunnel sage-example.test is not in the account."):
      self.check(account, {"sage-example.test-w1": "healthy"})


class Settled(SettingsMixin, QueueMixin):
  """The settings part of the Manager on a real queue; what it requests of the other parts is recorded."""

  def __init__(self):
    self.pool = ThreadPoolExecutor(max_workers=1)
    self.queue_facts, self.requested = [], []
    self.task_queue = TaskQueue(SCOPES, names=TASK_NAMES, executors={"main": self.pool}, notify=self._queue_changed)

  def request_backup_discovery(self):
    self.requested.append("request_backup_discovery")

  def queued(self):
    return [(tuple(task["key"]), task["scopes"], task["executor"], task["params"], task["quiet"])
            for task in self.task_queue.snapshot()["queued"]]


@pytest.fixture
def settled(db, thread_connections, register, signals):
  register(Tailscale, Node())
  installed = SimpleNamespace(s3=[], notifications=[])
  register(S3, SimpleNamespace(install=lambda values, revision: installed.s3.append(values), check_config=lambda values, write: None))
  register(Notifications, SimpleNamespace(install=lambda values, revision: installed.notifications.append(values),
                                          check_config=lambda values, send: ["Discord"], send_heartbeat=lambda: None))
  manager = Settled()
  manager.installed = installed
  token = active_executor.set(manager.pool)
  yield manager
  active_executor.reset(token)
  manager.pool.shutdown(wait=False, cancel_futures=True)


class TestSave:
  def test_a_saved_store_is_installed_its_backups_discovered_and_checked(self, settled):
    Settings().set("s3", STORE)
    settled.settings_saved("s3")
    assert (settled.installed.s3, settled.installed.notifications, settled.requested) == (
        [STORE], [], ["request_backup_discovery"])
    assert settled.queued() == [(("check_s3",), ["settings:s3"], "main", {"key": "s3"}, True)]
    assert settled.applying_tasks()["s3"]["name"] == "check_s3"

  def test_a_cleared_store_is_installed_off_and_not_checked(self, settled):
    Settings().set("s3", dict.fromkeys(STORE, ""))
    settled.settings_saved("s3")
    assert (settled.installed.s3, settled.queued()) == ([dict.fromkeys(STORE, "")], [])

  def test_saved_notifications_are_installed_and_checked_without_a_discovery(self, settled):
    Settings().set("notifications", WEBHOOK)
    settled.settings_saved("notifications")
    assert (settled.installed.notifications, settled.installed.s3, settled.requested) == ([Settings().get("notifications")], [], [])
    assert [key for key, *_ in settled.queued()] == [("check_notifications",)]

  def test_a_saved_heartbeat_is_sent_at_once_and_one_waits_at_most(self, settled):
    settled.request_heartbeat()
    assert settled.queued() == []
    Settings().set("notifications", {"heartbeat_url": "https://watcher.example.test/x"})
    settled.settings_saved("notifications")
    settled.request_heartbeat()
    assert settled.queued() == [(("send_heartbeat",), [], "main", {}, True)]

  def test_a_second_save_replaces_the_check_still_queued(self, settled):
    Settings().set("s3", STORE)
    settled.settings_saved("s3")
    Settings().set("s3", {**STORE, "bucket": "b"})
    settled.settings_saved("s3")
    assert [key for key, *_ in settled.queued()] == [("check_s3",)]


class TestScheduledChecks:
  def test_every_configured_section_is_checked_on_its_own_key_without_applying(self, settled):
    Settings().set("notifications", WEBHOOK)
    settled.request_settings_checks()
    assert settled.queued() == [
        (("check_tailscale", "scheduled"), ["settings:tailscale"], "main", {"key": "tailscale"}, True),
        (("check_cloudflare", "scheduled"), ["settings:cloudflare"], "main", {"key": "cloudflare"}, True),
        (("check_notifications", "scheduled"), ["settings:notifications"], "main", {"key": "notifications"}, True)]
    assert set(settled.applying_tasks().values()) == {None}

  def test_a_scheduled_check_after_a_save_leaves_the_saves_check_applying(self, settled):
    Settings().set("s3", STORE)
    settled.settings_saved("s3")
    settled.request_settings_checks()
    assert [key for key, *_ in settled.queued() if key[0] == "check_s3"] == [("check_s3",), ("check_s3", "scheduled")]
    assert settled.applying_tasks()["s3"]["key"] == ["check_s3"]

  def test_its_fact_is_the_task_that_makes_each_section_apply(self, settled):
    Settings().set("s3", STORE)
    settled.settings_saved("s3")
    applying, _ = settled.settings_queue_facts()
    assert applying._compute() == (None, None, settled.applying_tasks()["s3"]["task_id"], None)

  def test_a_sections_test_is_a_fact_of_its_own_apart_from_its_check(self, settled):
    applying, testing = settled.settings_queue_facts()
    settled.request_test("s3", STORE)
    assert (applying._compute(), testing._compute()) == ((None, None, None, None), (False, False, True, False))
    Settings().set("s3", STORE)
    settled.settings_saved("s3")
    assert testing._compute() == (False, False, True, False)


async def drain(settled):
  for _ in range(500):
    snapshot = settled.task_queue.snapshot()
    if not (snapshot["running"] or snapshot["queued"]):
      return
    settled.task_queue.dispatch_tick()
    await asyncio.sleep(0.01)


def unreachable(values, write):
  raise ValueError("bucket unreachable")


class TestTest:
  def test_it_is_queued_apart_from_the_check_naming_what_it_tests_and_no_secret(self, settled):
    settled.request_test("s3", STORE)
    settled.request_test("notifications", WEBHOOK)
    assert settled.queued() == [
        (("test_s3",), [], "main", {"section": "s3", "endpoint": STORE["endpoint"], "bucket": "a", "path": "base"}, False),
        (("test_notifications",), [], "main", {"section": "notifications", "channels": ["Discord"], "discord_webhook_id": "1"},
         False)]
    assert [task.inputs for task in settled.task_queue._queue] == [{"value": STORE}, {"value": WEBHOOK}]

  async def test_another_test_of_a_section_is_refused_while_one_is_queued_or_running_and_another_section_is_free(
          self, settled, register):
    entered, release = threading.Event(), threading.Event()

    def held(values, write):
      entered.set()
      assert release.wait(5)

    register(S3, SimpleNamespace(check_config=held))
    settled.request_test("s3", STORE)
    with pytest.raises(Conflict, match="A test of this section is already running."):
      settled.request_test("s3", STORE)
    settled.task_queue.dispatch_tick()
    for _ in range(500):
      if entered.is_set():
        break
      await asyncio.sleep(0.01)
    with pytest.raises(Conflict, match="A test of this section is already running."):
      settled.request_test("s3", STORE)
    settled.request_test("notifications", WEBHOOK)
    release.set()
    await drain(settled)
    assert settled.request_test("s3", STORE) is not None

  @pytest.mark.parametrize("section", ["tailscale", "cloudflare", "unknown"])
  def test_a_section_not_saved_in_the_ui_is_not_tested(self, settled, section):
    with pytest.raises(LookupError, match="Setting not found."):
      settled.request_test(section, {})
    assert settled.task_snapshot()["queued"] == []

  @pytest.mark.parametrize("field, name", [("discord_webhook", "Discord"), ("slack_webhook", "Slack")])
  def test_an_address_that_is_no_webhook_is_refused_before_it_is_queued(self, settled, field, name):
    with pytest.raises(ValueError, match=f"Enter a {name} webhook URL"):
      settled.request_test("notifications", {field: "https://example.test/page"})
    assert settled.queued() == []

  async def test_its_outcome_is_one_line_of_its_log_and_one_row_of_its_sections_feed_and_a_failure_fails_it(
          self, settled, register, clock, caplog):
    with caplog.at_level(logging.INFO, logger="services.manager.settings"):
      await settled.run_test("s3", STORE, bucket="a")
      register(S3, SimpleNamespace(check_config=unreachable))
      with pytest.raises(TaskFailed):
        await settled.run_test("s3", STORE, bucket="a")
    assert [record.getMessage() for record in caplog.records if record.name == "services.manager.settings"] == [
        "The s3 test: Bucket reachable and writable.", "The s3 test failed: bucket unreachable"]
    assert Updates().published == [
        (UpdateFeed.SETTING_TESTS, [{"ok": True, "message": "Bucket reachable and writable.", "at": clock.current}], "s3"),
        (UpdateFeed.SETTING_TESTS, [{"ok": False, "message": "bucket unreachable", "at": clock.current}], "s3")]


class TestCheck:
  async def test_a_check_is_recorded_for_the_revision_it_checked(self, settled, signals, caplog):
    caplog.set_level("INFO")
    await settled.check_setting("tailscale")
    check = Settings().check("tailscale")
    assert (check.revision, check.state, check.message) == (
        0, "ok", "The node is running as manager; 2 other machine(s) on the tailnet.")
    assert "tailscale check: The node is running as manager; 2 other machine(s) on the tailnet." in caplog.messages
    assert signals

  @pytest.mark.parametrize("error, state", [(ValueError("refused"), "error"), (client_error(503), "retrying")])
  async def test_a_failed_check_records_whether_it_will_pass_by_itself(self, settled, register, error, state):
    Settings().set("s3", STORE)

    def refuse(values, write):
      raise error

    register(S3, SimpleNamespace(check_config=refuse))
    await settled.check_setting("s3")
    assert (Settings().check("s3").state, Settings().check("s3").message) == (state, str(error))

  async def test_a_notifications_check_names_its_channels_and_a_failing_one_says_why(self, settled, register):
    Settings().set("notifications", WEBHOOK)
    await settled.check_setting("notifications")
    assert Settings().check("notifications").message == "Webhook valid: Discord."

    def refuse(values, send):
      raise ChannelCheckFailed({"discord_webhook": ("Discord answered HTTP 404", False)}, configured=1)

    register(Notifications, SimpleNamespace(check_config=refuse))
    await settled.check_setting("notifications")
    check = Settings().check("notifications")
    assert (check.state, check.channels) == ("error", {"discord_webhook": "Discord answered HTTP 404"})

  async def test_a_check_of_values_saved_over_meanwhile_is_dropped(self, settled, register, signals):
    Settings().set("s3", STORE)
    signals.clear()
    register(S3, SimpleNamespace(check_config=lambda values, write: Settings().set("s3", {**STORE, "bucket": "b"})))
    await settled.check_setting("s3")
    assert (Settings().check("s3"), signals) == (None, [(UpdateSource.CHECKS, None)])


@pytest.fixture
def catalog(db, clock, register):
  clock.set(datetime.now(timezone.utc).replace(tzinfo=None))
  register(Updates, SimpleNamespace(changed=lambda source: None))
  return Certs()


class TestSettingsStatus:
  def status(self, register, applying=None, testing=(), fake=True, notifications_check=("ok", "Provider reachable", "now")):
    if fake:
      register(
          Cloudflare,
          SimpleNamespace(
              get_account_id=lambda required=True: "a",
              get_tunnel_id=lambda required=True: "t", connection=lambda: None,
              tunnel_name="platform",
              tunnel_status="healthy"))
    manager = SimpleNamespace(applying_tasks=lambda: {**dict.fromkeys(SETTING_SECTIONS), **(applying or {})},
                              testing_sections=lambda: tuple(key in testing for key in SETTING_SECTIONS),
                              section_needs_check=lambda key: key != "notifications" or SettingsMixin().section_needs_check(key))
    for key in SETTING_SECTIONS:
      check = notifications_check if key == "notifications" else ("ok", "Provider reachable", "now")
      Settings().record_check(key, SettingCheck(Settings().snapshot(key).revision, *check))
    return SettingsMixin.settings_status(manager)

  def test_slack_health_follows_delivery_without_probes(self, catalog, register, monkeypatch, signals):
    url = "https://hooks.slack.com/services/T1/B1/token"
    settings = Settings()
    settings.set("notifications", {"slack_webhook": url})
    notifications = Notifications()
    notifications.install(settings.get("notifications"), 1)
    assert not SettingsMixin().section_needs_check("notifications")
    assert self.status(register)["notifications"]["state"] == "ok"
    monkeypatch.setattr("services.notification._request_webhook", lambda *args, **kwargs: ("Slack answered HTTP 404", False))
    signals.clear()
    notifications.dispatch({"content": "Private message"})
    assert (UpdateSource.CHECKS, None) in signals
    status = self.status(register)["notifications"]
    assert status["state"] == "error"
    assert status["message"] == "Slack answered HTTP 404"
    assert status["channels"] == {"slack_webhook": "Slack answered HTTP 404"}
    settings.set("notifications", WEBHOOK)
    notifications.install(settings.get("notifications"), 2)
    assert self.status(register)["notifications"]["state"] == "error"
    monkeypatch.setattr("services.notification._request_webhook", lambda *args, **kwargs: None)
    notifications.check_config({"slack_webhook": url + "other"})
    assert self.status(register)["notifications"]["state"] == "error"
    notifications.check_config({"slack_webhook": url})
    assert self.status(register)["notifications"]["state"] == "ok"

  def test_a_failing_heartbeat_shows_apart_from_the_sections_state(self, catalog, register, monkeypatch):
    values = {**WEBHOOK, "heartbeat_url": "https://watcher.example.test/x"}
    Settings().set("notifications", values)
    Notifications().install(values, 1)
    assert self.status(register)["notifications"]["heartbeat"] is None
    monkeypatch.setattr("services.notification._request_webhook", lambda *args, **kwargs: ("the address answered HTTP 404", False))
    Notifications().send_heartbeat()
    status = self.status(register)["notifications"]
    assert (status["state"], status["channels"]) == ("ok", None)
    assert status["heartbeat"]["error"] == "the address answered HTTP 404"

  def test_discord_and_slack_each_keep_their_own_failure(self, catalog, register, monkeypatch):
    values = {**WEBHOOK, "slack_webhook": "https://hooks.slack.com/services/T1/B1/token"}
    Settings().set("notifications", values)
    notifications = Notifications()
    notifications.install(values, 1)
    discord = ("error", "Discord answered HTTP 404", "now", {"discord_webhook": "Discord answered HTTP 404"})
    monkeypatch.setattr("services.notification._request_webhook", lambda *args, **kwargs: None)
    notifications.dispatch({"content": "Delivered"})
    status = self.status(register, notifications_check=discord)["notifications"]
    assert (status["state"], status["message"], status["channels"]) == (discord[0], discord[1], discord[3])

    monkeypatch.setattr("services.notification._request_webhook", lambda *args, **kwargs: ("Slack answered HTTP 410", False))
    notifications.dispatch({"content": "Refused"})
    status = self.status(register, notifications_check=discord)["notifications"]
    assert (status["state"], status["message"]) == ("error", "Discord answered HTTP 404; Slack answered HTTP 410")
    assert status["channels"] == {"discord_webhook": "Discord answered HTTP 404", "slack_webhook": "Slack answered HTTP 410"}

  def test_settings_report_a_failed_renewal_even_when_the_leaf_remains_valid(self, catalog, register, monkeypatch):
    for certificate in catalog.inventory().values():
      write_certificate(certificate.fullchain_path.parent, certificate.names)
      catalog.reload(certificate)
    catalog.discovery.error = "order rejected"
    monkeypatch.setattr(type(catalog.directory), "read_bytes", lambda self: pytest.fail("settings read certificate files"))
    status = self.status(register)["cloudflare"]
    assert status["state"] == "error"
    assert "order rejected" in status["message"]
    assert status["details"]["certificates"][1]["valid"]
    assert status["details"]["tunnel_status"] == "healthy"

  def test_cloudflare_shows_why_it_is_not_connected_ahead_of_its_check_until_it_connects(self, catalog, account, register,
                                                                                         monkeypatch):
    for certificate in catalog.inventory().values():
      write_certificate(certificate.fullchain_path.parent, certificate.names)
      catalog.reload(certificate)
    monkeypatch.setattr(config, "CLOUDFLARE_RETRY_DELAYS", ())
    register(Tailscale, SimpleNamespace(ip=lambda: "100.64.0.1"))
    cloudflare = Cloudflare()
    cloudflare._zone_id = cloudflare._account_id = cloudflare._tunnel_id = None
    account.on("GET", "/user/tokens/verify", fail(503, "busy"), ok({"status": "active"}))
    account.on("GET", TUNNELS, ok([{"id": "tunnel1", "name": "sage-example.test"}]))
    account.on("GET", f"{TUNNELS}/tunnel1/configurations", ok({"config": {"ingress": INGRESS}}))
    account.on("GET", f"/zones/{ZONE}/dns_records", ok([MANAGER_RECORD]))
    with pytest.raises(CloudflareError):
      cloudflare.connect()
    status = self.status(register, fake=False)["cloudflare"]
    assert (status["state"], status["message"]) == ("retrying", "Not connected to Cloudflare: Cloudflare answered HTTP 503: busy")
    cloudflare.connect()
    assert self.status(register, fake=False)["cloudflare"]["state"] == "ok"

  def test_a_section_shows_whether_its_test_runs_apart_from_its_state(self, catalog, register):
    status = self.status(register, testing=("s3",))
    assert (status["s3"]["testing"], status["s3"]["state"], status["notifications"]["testing"]) == (True, "ok", False)

  def test_a_section_applies_while_its_task_is_queued_and_shows_its_check_otherwise(self, catalog, register):
    status = self.status(register, applying={"s3": {"task_id": "t1"}})
    assert (status["s3"]["state"], status["s3"]["task_id"]) == ("applying", "t1")
    assert (status["tailscale"]["state"], status["notifications"]["state"]) == ("ok", "not_configured")


def test_overlapping_saves_of_a_section_end_with_the_last_saved_values_installed(db, monkeypatch):
  from services import s3

  older = {"access_key": "a", "secret_key": "a", "bucket": "a", "endpoint": "https://a.example.test", "path": "base"}
  newer = {**older, "endpoint": "https://b.example.test"}
  building, release = threading.Event(), threading.Event()

  class Clients:
    def client(self, *args, **kwargs):
      if kwargs["endpoint_url"] == older["endpoint"]:
        building.set()
        assert release.wait(5)
      return object()

  class Workflow(SettingsMixin):
    def request_backup_discovery(self):
      pass

    def _request_check(self, key, scheduled=False):
      pass

  monkeypatch.setattr(s3.boto3.session, "Session", Clients)
  Settings().set("s3", older)
  first = threading.Thread(target=Workflow().settings_saved, args=("s3",))
  first.start()
  try:
    assert building.wait(5)
    Settings().set("s3", newer)
    Workflow().settings_saved("s3")
  finally:
    release.set()
    first.join(5)
  assert not first.is_alive()
  assert S3().session().target.endpoint == newer["endpoint"]
  Settings().set("s3", {**older, "endpoint": "https://c.example.test"})
  Workflow().settings_saved("s3")
  assert S3().session().target.endpoint == "https://c.example.test"
