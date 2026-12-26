import json
import threading
import time
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest

import config
from services.cloudflare import Cloudflare, CloudflareError, blocking_records
from services.tailscale import Tailscale
from services.updates import Updates, UpdateSource
from utils.errors import Conflict

ACCOUNT = "test-account"
ZONE = "zone1"
TUNNEL = "tunnel1"
TUNNEL_NAME = "sage-example.test"
RECORDS = f"/zones/{ZONE}/dns_records"
TUNNELS = f"/accounts/{ACCOUNT}/cfd_tunnel"
CONFIGURATIONS = f"{TUNNELS}/{TUNNEL}/configurations"
INGRESS = [{"hostname": "*.example.test", "service": "http://traefik:80"}, {"service": "http_status:404"}]
MANAGER_RECORD = {"id": "m", "name": "manager.core.example.test", "content": "100.64.0.1", "type": "A", "ttl": 60,
                  "comment": "sage-manager"}


class Api:
  """The Cloudflare API as the tests need it: answers queued per method and path (the last one
  repeats; a function answers from the request), every request recorded."""

  def __init__(self):
    self.routes = {}
    self.requests = []

  def on(self, method, path, *answers):
    self.routes[(method, path)] = list(answers)

  def handle(self, request):
    self.requests.append(request)
    answers = self.routes.get((request.method, request.url.path))
    if answers is None:
      raise AssertionError(f"Unexpected request: {request.method} {request.url.path}")
    answer = answers.pop(0) if len(answers) > 1 else answers[0]
    if isinstance(answer, Exception):
      raise answer
    return answer(request) if callable(answer) else answer

  def sent(self, method, path=None):
    return [request for request in self.requests if request.method == method and (path is None or request.url.path == path)]


def ok(result=None, **extra):
  return httpx.Response(200, json={"success": True, "result": result, **extra})


def fail(status, *messages):
  return httpx.Response(status, json={"success": False, "errors": [{"code": 1, "message": message} for message in messages]})


def body(request):
  return json.loads(request.content)


def zone(zone_id, account_id):
  return {"id": zone_id, "account": {"id": account_id, "name": f"{account_id} account"}}


class FakeTailscale:
  def ip(self):
    return "100.64.0.1"


@pytest.fixture
def api():
  return Api()


@pytest.fixture
def sleeps(monkeypatch):
  delays = []
  monkeypatch.setattr(config, "CLOUDFLARE_RETRY_DELAYS", (1, 2))
  monkeypatch.setattr(time, "sleep", delays.append)
  return delays


@pytest.fixture
def cloudflare(api, sleeps):
  instance = Cloudflare()
  instance.http.close()
  instance.http = httpx.Client(base_url="https://cloudflare.test", transport=httpx.MockTransport(api.handle))
  yield instance
  instance.http.close()


@pytest.fixture
def connected(cloudflare):
  cloudflare._zone_id = ZONE
  cloudflare._account_id = ACCOUNT
  cloudflare._tunnel_id = TUNNEL
  return cloudflare


@pytest.fixture
def healthy(api, register):
  """An account where the token is active, the zone is active and visible, and there is no tunnel or record yet."""
  register(Tailscale, FakeTailscale())
  api.on("GET", "/user/tokens/verify", ok({"status": "active"}))
  api.on("GET", "/zones", ok([zone(ZONE, ACCOUNT)]))
  api.on("GET", TUNNELS, ok([]))
  api.on("POST", TUNNELS, ok({"id": TUNNEL, "name": TUNNEL_NAME}))
  api.on("PUT", CONFIGURATIONS, ok({}))
  api.on("GET", RECORDS, ok([]))
  api.on("POST", RECORDS, ok({}))
  return api


@pytest.fixture
def right(connected, api, register):
  """Connected, with the platform's tunnel, its ingress (each rule with a field beside the ones Sage sets) and the manager's
  record as they should be."""
  register(Tailscale, FakeTailscale())
  api.on("GET", TUNNELS, ok([{"id": TUNNEL, "name": TUNNEL_NAME}]))
  api.on("GET", CONFIGURATIONS, ok({"config": {"ingress": [{**rule, "originRequest": {}} for rule in INGRESS]}}))
  api.on("PUT", CONFIGURATIONS, ok({}))
  api.on("GET", RECORDS, ok([MANAGER_RECORD]))
  api.on("PUT", f"{RECORDS}/m", ok({}))
  return api


class TestCloudflareError:
  @pytest.mark.parametrize("status, transient", [(400, False), (401, False), (403, False), (404, False), (429, True), (500, True), (503, True)])
  def test_only_rate_limits_and_server_errors_are_transient(self, status, transient):
    error = CloudflareError(status, "")
    assert error.status_code == status
    assert error.transient is transient

  def test_the_message_has_the_status_and_the_apis_reasons(self):
    assert str(CloudflareError(403, "Invalid token; No access")) == "Cloudflare answered HTTP 403: Invalid token; No access"

  def test_without_reasons_the_message_has_only_the_status(self):
    assert str(CloudflareError(502, "")) == "Cloudflare answered HTTP 502"

  @pytest.mark.parametrize("header, seconds", [
      (None, None), ("", None), ("300", 300), ("0", 0), (" 120 ", 120),
      ("Thu, 01 Jan 2026 12:02:00 GMT", 120), ("Thursday, 01-Jan-26 12:02:00 GMT", 120),
      ("Thu Jan  1 12:02:00 2026", 120), ("Thu, 01 Jan 2026 17:32:00 +0530", 120),
      ("Thu, 01 Jan 2026 11:59:00 GMT", 0),
      ("-1", None), ("+10", None), ("1.5", None), ("soon", None), ("NaN", None), ("Infinity", None),
      ("Thu, 32 Jan 2026 12:02:00 GMT", None), ("Thu, 01 Jan 999999 12:02:00 GMT", None),
  ])
  def test_retry_after_is_a_nonnegative_delay_from_the_utc_clock(self, clock, header, seconds):
    assert CloudflareError(429, "rate limited", header).retry_after_seconds == seconds

  def test_the_terminal_error_includes_the_provider_wait(self):
    assert str(CloudflareError(429, "rate limited", "300")) == "Cloudflare answered HTTP 429: rate limited (retry after 300s)"


class TestConstruction:
  def test_the_names_come_from_the_environment(self):
    cloudflare = Cloudflare()

    assert cloudflare.config == {"api_token": "test-token", "domain": "example.test"}
    assert cloudflare.domain == "example.test"
    assert cloudflare.manager_hostname == "manager.core.example.test"

  def test_it_starts_unconnected(self):
    cloudflare = Cloudflare()
    assert (cloudflare._zone_id, cloudflare._account_id, cloudflare._tunnel_id, cloudflare.tunnel_status) == (
        None, None, None, None)

  def test_the_api_url_comes_from_the_config(self, monkeypatch):
    monkeypatch.setattr(config, "CLOUDFLARE_API_URL", "https://cloudflare.test/v4")
    assert str(Cloudflare().http.base_url).rstrip("/") == "https://cloudflare.test/v4"

  @pytest.mark.parametrize("variable", ["CLOUDFLARE_API_TOKEN", "DOMAIN", "TS_NAME"])
  def test_a_missing_variable_is_named_in_the_error(self, monkeypatch, variable):
    monkeypatch.delenv(variable)
    with pytest.raises(Exception, match=variable):
      Cloudflare()


class TestRequest:
  def test_it_authenticates_with_the_configured_token(self, cloudflare, api):
    api.on("GET", "/zones", ok([]))
    cloudflare.request("GET", "/zones")
    assert api.requests[0].headers["Authorization"] == "Bearer test-token"

  def test_a_given_token_replaces_the_configured_one(self, cloudflare, api):
    api.on("GET", "/zones", ok([]))
    cloudflare.request("GET", "/zones", token="candidate")
    assert api.requests[0].headers["Authorization"] == "Bearer candidate"

  def test_params_and_a_json_body_are_passed_on(self, cloudflare, api):
    api.on("PUT", "/thing", ok({}))

    cloudflare.request("PUT", "/thing", params={"name": "a"}, json={"x": 1})

    request = api.requests[0]
    assert request.url.params["name"] == "a"
    assert body(request) == {"x": 1}

  @pytest.mark.parametrize("status", [429, 500, 502, 503])
  def test_a_transient_status_is_retried_after_each_delay(self, cloudflare, api, sleeps, status):
    api.on("GET", "/zones", fail(status, "busy"), fail(status, "busy"), ok([]))

    assert cloudflare.request("GET", "/zones")["result"] == []

    assert sleeps == [1, 2]
    assert len(api.requests) == 3

  def test_it_gives_up_when_the_retries_run_out(self, cloudflare, api, sleeps):
    api.on("GET", "/zones", fail(503, "unavailable"))

    with pytest.raises(CloudflareError, match="HTTP 503: unavailable") as raised:
      cloudflare.request("GET", "/zones")

    assert raised.value.transient is True
    assert sleeps == [1, 2]
    assert len(api.requests) == 3

  @pytest.mark.parametrize("status", [400, 401, 403, 404])
  def test_any_other_status_fails_at_once(self, cloudflare, api, sleeps, status):
    api.on("GET", "/zones", fail(status, "no"))

    with pytest.raises(CloudflareError) as raised:
      cloudflare.request("GET", "/zones")

    assert raised.value.status_code == status
    assert sleeps == []
    assert len(api.requests) == 1

  def test_the_error_carries_every_message_the_api_gave(self, cloudflare, api):
    api.on("POST", "/zones", fail(400, "Invalid name", "Invalid content"))

    with pytest.raises(CloudflareError) as raised:
      cloudflare.request("POST", "/zones")

    assert str(raised.value) == "Cloudflare answered HTTP 400: Invalid name; Invalid content"

  @pytest.mark.parametrize("response", [
      httpx.Response(400, text="<html>bad gateway</html>"),
      httpx.Response(400, json={"errors": None}),
      httpx.Response(400, json={}),
  ])
  def test_an_error_without_messages_still_raises(self, cloudflare, api, response):
    api.on("GET", "/zones", response)

    with pytest.raises(CloudflareError) as raised:
      cloudflare.request("GET", "/zones")

    assert str(raised.value) == "Cloudflare answered HTTP 400"

  def test_a_network_error_is_retried(self, cloudflare, api, sleeps):
    api.on("GET", "/zones", httpx.ConnectError("down"), ok([]))

    assert cloudflare.request("GET", "/zones")["result"] == []

    assert sleeps == [1]

  def test_a_network_error_that_persists_is_raised(self, cloudflare, api, sleeps):
    api.on("GET", "/zones", httpx.ConnectError("down"))

    with pytest.raises(httpx.ConnectError):
      cloudflare.request("GET", "/zones")

    assert sleeps == [1, 2]
    assert len(api.requests) == 3

  def test_each_response_can_change_the_minimum_retry_wait(self, cloudflare, api, sleeps):
    first = fail(429, "slow down")
    first.headers["Retry-After"] = "300"
    second = fail(503, "still busy")
    second.headers["Retry-After"] = "60"
    api.on("GET", "/zones", first, second, ok([]))

    cloudflare.request("GET", "/zones")

    assert sleeps == [300, 60]

  def test_a_date_header_waits_until_the_provider_time(self, cloudflare, api, sleeps, clock):
    response = fail(429, "slow down")
    response.headers["Retry-After"] = "Thu, 01 Jan 2026 12:02:00 GMT"
    api.on("GET", "/zones", response, ok([]))

    cloudflare.request("GET", "/zones")

    assert sleeps == [120]

  def test_a_transport_error_does_not_reuse_an_earlier_provider_delay(self, cloudflare, api, sleeps):
    response = fail(429, "slow down")
    response.headers["Retry-After"] = "300"
    api.on("GET", "/zones", response, httpx.ConnectError("down"), ok([]))

    cloudflare.request("GET", "/zones")

    assert sleeps == [300, 2]

  def test_retry_after_does_not_add_attempts_or_hide_the_terminal_error(self, cloudflare, api, sleeps):
    response = fail(429, "rate limited")
    response.headers["Retry-After"] = "300"
    api.on("GET", "/zones", response)

    with pytest.raises(CloudflareError, match="rate limited.*retry after 300s") as raised:
      cloudflare.request("GET", "/zones")

    assert raised.value.status_code == 429
    assert sleeps == [300, 300]

  def test_a_provider_wait_does_not_make_a_permanent_error_retryable(self, cloudflare, api, sleeps):
    response = fail(400, "DNS quota exceeded")
    response.headers["Retry-After"] = "300"
    api.on("POST", "/zones", response)

    with pytest.raises(CloudflareError, match="DNS quota exceeded"):
      cloudflare.request("POST", "/zones")

    assert sleeps == []


class TestListAll:
  def test_a_single_page_is_returned_whole(self, cloudflare, api):
    api.on("GET", "/things", ok([1, 2], result_info={"total_pages": 1}))

    assert cloudflare.list_all("/things") == [1, 2]

    assert len(api.requests) == 1
    assert dict(api.requests[0].url.params) == {"page": "1", "per_page": "100"}

  def test_every_page_is_collected_in_order(self, cloudflare, api):
    info = {"total_pages": 3}
    api.on("GET", "/things", ok([1], result_info=info), ok([2], result_info=info), ok([3], result_info=info))

    assert cloudflare.list_all("/things") == [1, 2, 3]

    assert [request.url.params["page"] for request in api.requests] == ["1", "2", "3"]

  def test_a_response_without_page_info_is_one_page(self, cloudflare, api):
    api.on("GET", "/things", ok([1]))

    assert cloudflare.list_all("/things") == [1]

    assert len(api.requests) == 1

  def test_extra_params_are_sent_with_every_page(self, cloudflare, api):
    info = {"total_pages": 2}
    api.on("GET", "/things", ok([1], result_info=info), ok([2], result_info=info))

    cloudflare.list_all("/things", name="a")

    assert [request.url.params["name"] for request in api.requests] == ["a", "a"]


class TestConnect:
  def test_it_finds_the_zone_and_the_tunnel(self, cloudflare, healthy):
    cloudflare.connect()

    assert cloudflare._zone_id == ZONE
    assert cloudflare._tunnel_id == TUNNEL

  def test_the_account_is_the_one_holding_the_zone(self, cloudflare, healthy):
    cloudflare.connect()
    assert cloudflare._account_id == ACCOUNT
    assert healthy.sent("POST", TUNNELS)

  def test_the_zone_is_looked_up_by_the_domain_and_must_be_active(self, cloudflare, healthy):
    cloudflare.connect()
    params = healthy.sent("GET", "/zones")[0].url.params
    assert (params["name"], params["status"]) == ("example.test", "active")

  def test_it_publishes_the_managers_address_in_dns(self, cloudflare, healthy):
    cloudflare.connect()

    records = [body(request) for request in healthy.sent("POST", RECORDS)]
    assert {"name": "manager.core.example.test", "content": "100.64.0.1", "type": "A", "ttl": 60, "comment": "sage-manager"} in records

  def test_the_tunnel_is_named_after_sage_and_the_domain_so_sages_sharing_an_account_have_their_own(self, cloudflare, healthy):
    cloudflare.connect()

    assert healthy.sent("GET", TUNNELS)[0].url.params["name"] == "sage-example.test"
    assert [body(request)["name"] for request in healthy.sent("POST", TUNNELS)] == ["sage-example.test"]

  def test_the_managers_record_is_the_only_one_it_writes(self, cloudflare, healthy):
    cloudflare.connect()

    assert [body(request)["name"] for request in healthy.sent("POST", RECORDS)] == ["manager.core.example.test"]

  def test_the_first_connect_is_a_change(self, cloudflare, healthy):
    assert cloudflare.connect() is True

  def test_a_run_on_what_is_right_writes_nothing_and_is_no_change(self, connected, right):
    assert connected.connect() is False
    assert (right.sent("POST"), right.sent("PUT"), right.sent("GET", "/zones")) == ([], [], [])

  def test_a_tunnel_recreated_with_a_new_id_is_a_change(self, connected, right):
    right.on("GET", TUNNELS, ok([]))
    right.on("POST", TUNNELS, ok({"id": "recreated", "name": TUNNEL_NAME}))
    right.on("PUT", f"{TUNNELS}/recreated/configurations", ok({}))

    assert connected.connect() is True
    assert connected._tunnel_id == "recreated"

  def test_a_corrected_ingress_or_record_is_no_change(self, connected, right):
    right.on("GET", CONFIGURATIONS, ok({"config": {"ingress": [{"service": "http_status:404"}]}}))
    right.on("GET", RECORDS, ok([{**MANAGER_RECORD, "content": "100.64.0.9"}]))

    assert connected.connect() is False
    assert [request.url.path for request in right.sent("PUT")] == [CONFIGURATIONS, f"{RECORDS}/m"]

  def test_the_tunnels_health_is_read_while_a_connect_waits_on_cloudflare(self, cloudflare, healthy):
    asked, answered = threading.Event(), threading.Event()

    def slow(request):
      asked.set()
      answered.wait(5)
      return ok({"status": "active"})

    healthy.on("GET", "/user/tokens/verify", slow)
    connecting = threading.Thread(target=cloudflare.connect)
    connecting.start()
    try:
      assert asked.wait(5)
      reader = threading.Thread(target=cloudflare.tunnel_statuses)
      reader.start()
      reader.join(1)
      assert not reader.is_alive()
    finally:
      answered.set()
      connecting.join(5)

  def test_an_inactive_token_is_refused(self, cloudflare, healthy):
    healthy.on("GET", "/user/tokens/verify", ok({"status": "disabled"}))

    with pytest.raises(ValueError, match="token is not active"):
      cloudflare.connect()

    assert cloudflare._zone_id is None
    assert healthy.sent("GET", "/zones") == []

  def test_a_zone_the_token_cannot_see_is_refused(self, cloudflare, healthy):
    healthy.on("GET", "/zones", ok([]))

    with pytest.raises(ValueError, match="No active zone for example.test"):
      cloudflare.connect()

    assert cloudflare._zone_id is None

  def test_two_active_zones_are_refused_rather_than_guessed(self, cloudflare, healthy):
    healthy.on("GET", "/zones", ok([zone("z1", "a1"), zone("z2", "a2")]))

    with pytest.raises(ValueError, match="sees 2 active zones for example.test"):
      cloudflare.connect()

    assert (cloudflare._zone_id, cloudflare._account_id) == (None, None)
    assert healthy.sent("POST", TUNNELS) == []

  @pytest.mark.parametrize("answer", [{"id": ZONE}, {"id": ZONE, "account": None}, {"id": ZONE, "account": {"name": "n"}}])
  def test_a_zone_that_does_not_name_its_account_is_refused(self, cloudflare, healthy, answer):
    healthy.on("GET", "/zones", ok([answer]))

    with pytest.raises(ValueError, match="did not say which account holds the zone for example.test"):
      cloudflare.connect()

    assert cloudflare._zone_id is None

  def test_a_failed_step_keeps_what_was_found_before_it_and_the_next_run_does_the_rest(self, cloudflare, healthy):
    healthy.on("POST", TUNNELS, fail(400, "not allowed"))

    with pytest.raises(CloudflareError):
      cloudflare.connect()
    assert (cloudflare._zone_id, cloudflare._account_id, cloudflare._tunnel_id) == (ZONE, ACCOUNT, None)

    healthy.on("POST", TUNNELS, ok({"id": TUNNEL, "name": TUNNEL_NAME}))
    assert cloudflare.connect() is True
    assert cloudflare._tunnel_id == TUNNEL
    assert len(healthy.sent("GET", "/zones")) == 1


class TestConnection:
  @pytest.fixture
  def sources(self, register):
    fired = []
    register(Updates, SimpleNamespace(changed=fired.append))
    return fired

  def test_before_a_connect_it_is_not_connected(self, cloudflare):
    assert cloudflare.connection() == {"state": "retrying", "message": "Not connected to Cloudflare: not tried yet"}

  @pytest.mark.parametrize("answer, state", [(fail(503, "busy"), "retrying"), (fail(401, "Invalid API Token"), "error")])
  def test_a_failed_connect_says_why_and_whether_it_clears_by_itself(self, cloudflare, healthy, sources, answer, state):
    healthy.on("GET", "/user/tokens/verify", answer)
    with pytest.raises(CloudflareError) as failure:
      cloudflare.connect()
    assert cloudflare.connection() == {"state": state, "message": f"Not connected to Cloudflare: {failure.value}"}
    assert sources == [UpdateSource.CLOUDFLARE]

  def test_without_the_platforms_tunnel_it_is_still_not_connected(self, cloudflare, healthy, sources):
    healthy.on("POST", TUNNELS, fail(400, "not allowed"))
    with pytest.raises(CloudflareError):
      cloudflare.connect()
    assert cloudflare.connection()["state"] == "error"

  def test_a_connect_that_succeeds_clears_it_and_a_repeat_fires_nothing(self, cloudflare, healthy, sources):
    healthy.on("GET", "/user/tokens/verify", *[fail(503, "busy")] * 3, ok({"status": "active"}))
    with pytest.raises(CloudflareError):
      cloudflare.connect()
    cloudflare.connect()
    assert cloudflare.connection() is None
    healthy.on("GET", TUNNELS, ok([{"id": TUNNEL, "name": TUNNEL_NAME}]))
    healthy.on("GET", CONFIGURATIONS, ok({"config": {"ingress": INGRESS}}))
    cloudflare.connect()
    assert sources == [UpdateSource.CLOUDFLARE, UpdateSource.CLOUDFLARE]

  def test_a_failed_repair_once_connected_keeps_it_connected(self, connected, right, sources):
    right.on("GET", RECORDS, fail(503, "busy"))
    with pytest.raises(CloudflareError):
      connected.connect()
    assert connected.connection() is None


class TestNotConnected:
  @pytest.mark.parametrize("call", [
      lambda cloudflare: cloudflare.get_dns_records(),
      lambda cloudflare: cloudflare.get_dns_records("a.example.test"),
      lambda cloudflare: cloudflare.sync_worker_records("w1"),
      lambda cloudflare: cloudflare.create_dns_record("a.example.test", "1.1.1.1", existing=[]),
      lambda cloudflare: cloudflare.tunnels(),
      lambda cloudflare: cloudflare.find_tunnel(TUNNEL_NAME),
      lambda cloudflare: cloudflare.create_tunnel(TUNNEL_NAME),
      lambda cloudflare: cloudflare.delete_tunnel(TUNNEL_NAME),
      lambda cloudflare: cloudflare.get_tunnel_token("other"),
  ])
  def test_a_call_that_needs_the_zone_or_the_account_fails_at_once(self, cloudflare, api, call):
    with pytest.raises(RuntimeError, match="Cloudflare is not connected yet."):
      call(cloudflare)
    assert api.requests == []

  def test_without_the_platforms_tunnel_only_its_token_fails(self, connected, api):
    connected._tunnel_id = None
    api.on("GET", f"{TUNNELS}/other/token", ok("other-token"))

    with pytest.raises(RuntimeError, match="Cloudflare is not connected yet."):
      connected.get_tunnel_token()
    assert connected.get_tunnel_token("other").token == "other-token"

  def test_a_tunnel_in_a_given_account_is_found_without_a_connection(self, cloudflare, api):
    api.on("GET", "/accounts/other/cfd_tunnel", ok([{"id": "t", "name": TUNNEL_NAME}]))
    assert cloudflare.find_tunnel(TUNNEL_NAME, "other") == {"id": "t", "name": TUNNEL_NAME}


class TestCheckConfig:
  VALUES = {"api_token": "candidate", "domain": "other.test"}

  @pytest.fixture
  def candidate(self, api):
    api.on("GET", "/user/tokens/verify", ok({"status": "active"}))
    api.on("GET", "/zones", ok([zone("z", "other-account")]))
    api.on("GET", "/accounts/other-account/cfd_tunnel", ok([]))
    return api

  @pytest.mark.parametrize("values, named", [
      ({}, "api_token, domain"),
      ({"domain": "d"}, "api_token"),
      ({"api_token": "t", "domain": ""}, "domain"),
      ({"api_token": None, "domain": "d"}, "api_token"),
  ])
  def test_every_field_is_mandatory(self, cloudflare, values, named):
    with pytest.raises(ValueError, match=f"Missing values for: {named}\\."):
      cloudflare.check_config(values)

  def test_it_checks_the_token_the_zone_and_the_tunnel_access_with_the_given_values(self, cloudflare, candidate):
    assert cloudflare.check_config(self.VALUES) == "other-account"

    assert [(request.method, request.url.path) for request in candidate.requests] == [
        ("GET", "/user/tokens/verify"), ("GET", "/zones"), ("GET", "/accounts/other-account/cfd_tunnel")]
    assert {request.headers["Authorization"] for request in candidate.requests} == {"Bearer candidate"}
    assert (candidate.requests[1].url.params["name"], candidate.requests[1].url.params["status"]) == ("other.test", "active")

  def test_an_inactive_token_is_refused(self, cloudflare, candidate):
    candidate.on("GET", "/user/tokens/verify", ok({"status": "expired"}))
    with pytest.raises(ValueError, match="The API token is not active."):
      cloudflare.check_config(self.VALUES)

  def test_a_domain_without_an_active_visible_zone_is_refused(self, cloudflare, candidate):
    candidate.on("GET", "/zones", ok([]))
    with pytest.raises(ValueError, match="No active zone for other.test is visible to this API token."):
      cloudflare.check_config(self.VALUES)

  def test_its_calls_wait_the_test_timeout_and_retry_after_the_test_delays(self, cloudflare, candidate, sleeps, monkeypatch):
    monkeypatch.setattr(config, "SETTINGS_TEST_TIMEOUT_SECONDS", 3)
    monkeypatch.setattr(config, "SETTINGS_TEST_RETRY_DELAYS", (7,))
    candidate.on("GET", "/accounts/other-account/cfd_tunnel", fail(503, "unavailable"))
    with pytest.raises(CloudflareError, match="HTTP 503"):
      cloudflare.check_config(self.VALUES)
    assert sleeps == [7] and len(candidate.sent("GET", "/accounts/other-account/cfd_tunnel")) == 2
    assert {request.extensions["timeout"]["read"] for request in candidate.requests} == {3}

  def test_no_tunnel_access_for_the_accounts_of_the_zone_raises_the_apis_error(self, cloudflare, candidate):
    candidate.on("GET", "/accounts/other-account/cfd_tunnel", fail(403, "Authentication error"))
    with pytest.raises(CloudflareError, match="HTTP 403: Authentication error"):
      cloudflare.check_config(self.VALUES)


class TestTunnels:
  def test_each_tunnel_of_the_account_by_name(self, connected, api):
    tunnels = [{"id": "1", "name": "sage-example.test", "status": "healthy"},
               {"id": "2", "name": "sage-example.test-w1", "status": "down"}]
    api.on("GET", TUNNELS, ok(tunnels))

    assert connected.tunnels() == {"sage-example.test": tunnels[0], "sage-example.test-w1": tunnels[1]}

  def test_a_listing_keeps_the_clients_timeout_and_retries_unless_given_its_own(self, connected, api, sleeps):
    api.on("GET", TUNNELS, fail(503, "unavailable"))
    with pytest.raises(CloudflareError):
      connected.tunnels()
    assert sleeps == [1, 2] and api.requests[-1].extensions["timeout"]["read"] == connected.http.timeout.read
    sleeps.clear()
    with pytest.raises(CloudflareError):
      connected.tunnels(timeout=3, delays=(7,))
    assert sleeps == [7] and api.requests[-1].extensions["timeout"]["read"] == 3


class TestTunnelStatuses:
  @pytest.fixture
  def listed(self, connected, api, clock):
    api.on("GET", TUNNELS, ok([{"id": "1", "name": "sage-example.test", "status": "healthy"},
                               {"id": "2", "name": "sage-example.test-w1", "status": "down"}]))
    return connected

  def test_nothing_is_known_before_a_listing(self, listed):
    assert (listed.tunnel_statuses(), listed.tunnel("sage-example.test-w1"), listed.tunnel_status) == ({}, None, None)

  def test_a_listing_is_known_for_the_bound_and_then_not_at_all(self, listed, clock):
    listed.tunnels()
    clock.advance(timedelta(seconds=config.TUNNEL_LISTING_STALE_SECONDS))
    assert listed.tunnel_statuses() == {"sage-example.test": "healthy", "sage-example.test-w1": "down"}
    assert (listed.tunnel("sage-example.test-w1"), listed.tunnel("sage-example.test-w2")) == ("down", None)
    clock.advance(timedelta(seconds=1))
    assert (listed.tunnel_statuses(), listed.tunnel("sage-example.test-w1"), listed.tunnel_status) == ({}, None, None)

  def test_a_failed_listing_keeps_what_was_listed_and_when(self, listed, api, clock, sleeps):
    listed.tunnels()
    clock.advance(timedelta(seconds=200))
    api.on("GET", TUNNELS, fail(503, "unavailable"))
    with pytest.raises(CloudflareError):
      listed.tunnels()
    assert listed.tunnel_status == "healthy"
    clock.advance(timedelta(seconds=config.TUNNEL_LISTING_STALE_SECONDS - 199))
    assert listed.tunnel_status is None

  def test_a_tunnel_gone_from_the_newest_listing_is_not_known(self, listed, api):
    listed.tunnels()
    api.on("GET", TUNNELS, ok([{"id": "1", "name": "sage-example.test", "status": "degraded"}]))
    listed.tunnels()
    assert listed.tunnel_statuses() == {"sage-example.test": "degraded"}


class TestDnsRecords:
  def test_only_records_with_exactly_that_name_are_returned(self, connected, api):
    wanted = {"id": "1", "name": "a.example.test", "content": "1.1.1.1"}
    api.on("GET", RECORDS, ok([wanted, {"id": "2", "name": "b.a.example.test", "content": "2.2.2.2"}]))

    assert connected.get_dns_records("a.example.test") == [wanted]
    assert api.requests[0].url.params["name"] == "a.example.test"

  def test_a_sync_keeps_the_right_records_corrects_and_adds_the_rest_and_deletes_the_others_from_one_list(
          self, connected, api):
    api.on("GET", RECORDS, ok([
        {"id": "1", "name": "a.example.test", "content": "t1", "comment": "sage-domain", "type": "CNAME", "proxied": True},
        {"id": "2", "name": "b.example.test", "content": "old", "comment": "sage-domain"},
        {"id": "3", "name": "gone.example.test", "content": "t1", "comment": "sage-domain"},
        {"id": "4", "name": "theirs.example.test", "content": "t1", "comment": "SAGE-DOMAIN"},
        {"id": "5", "name": "*.example.test", "content": "t0", "comment": "sage-tunnel"},
    ]))
    for record in ("2", "3", "5"):
      api.on("PUT" if record == "2" else "DELETE", f"{RECORDS}/{record}", ok({}))
    api.on("POST", RECORDS, ok({}))

    connected.sync_dns_records({
        "sage-domain": {"a.example.test": "t1", "b.example.test": "t2", "c.example.test": "t1"},
        "sage-tunnel": {"discovery.example.test": "t0"},
    }, type="CNAME", proxied=True)

    assert [request.url.path for request in api.sent("DELETE")] == [f"{RECORDS}/3", f"{RECORDS}/5"]
    assert [(body(request)["name"], body(request)["content"]) for request in api.sent("PUT")] == [("b.example.test", "t2")]
    assert [(body(request)["name"], body(request)["comment"], body(request)["proxied"])
            for request in api.sent("POST")] == [
        ("c.example.test", "sage-domain", True), ("discovery.example.test", "sage-tunnel", True)]
    assert len(api.sent("GET", RECORDS)) == 1

  def test_a_workers_record_follows_its_tag_and_without_one_all_of_its_records_go(self, connected, api):
    api.on("GET", RECORDS, ok([
        {"id": "1", "name": "*.int.example.test", "content": "100.64.0.2", "comment": "sage-worker-w1"}]))
    api.on("DELETE", f"{RECORDS}/1", ok({}))
    api.on("POST", RECORDS, ok({}))

    connected.sync_worker_records("w1", "eu1", "100.64.0.2")
    connected.sync_worker_records("w1")

    assert [body(request)["name"] for request in api.sent("POST")] == ["*.eu1.int.example.test"]
    assert [request.url.path for request in api.sent("DELETE")] == [f"{RECORDS}/1"] * 2

  def test_a_record_already_gone_is_deleted_and_any_other_error_is_raised(self, connected, api):
    record = {"id": "1", "name": "*.blue.int.example.test", "comment": "sage-worker-w2"}
    api.on("DELETE", f"{RECORDS}/1", fail(404, "Record does not exist."), fail(403, "No access"))
    connected.delete_record(record)
    with pytest.raises(CloudflareError, match="No access"):
      connected.delete_record(record)

  def test_delete_all_removes_every_record_at_the_name(self, connected, api):
    api.on("GET", RECORDS, ok([{"id": "1", "name": "a.example.test", "type": "A"},
                               {"id": "2", "name": "a.example.test", "type": "TXT"}]))
    api.on("DELETE", f"{RECORDS}/1", ok({}))
    api.on("DELETE", f"{RECORDS}/2", ok({}))

    connected.delete_dns_records("a.example.test")

    assert [request.url.path for request in api.sent("DELETE")] == [f"{RECORDS}/1", f"{RECORDS}/2"]

  def test_delete_all_can_be_limited_to_one_type(self, connected, api):
    api.on("GET", RECORDS, ok([{"id": "1", "name": "a.example.test", "type": "A"},
                               {"id": "2", "name": "a.example.test", "type": "TXT"}]))
    api.on("DELETE", f"{RECORDS}/2", ok({}))

    connected.delete_dns_records("a.example.test", type="TXT")

    assert [request.url.path for request in api.sent("DELETE")] == [f"{RECORDS}/2"]

  def test_delete_all_with_no_records_deletes_nothing(self, connected, api):
    api.on("GET", RECORDS, ok([]))

    connected.delete_dns_records("a.example.test")

    assert api.sent("DELETE") == []


class TestBlockingRecords:
  ZONE = [
      {"id": "1", "name": "a.example.test", "type": "CNAME", "comment": "sage-domain-1"},
      {"id": "2", "name": "b.example.test", "type": "A", "comment": "theirs"},
      {"id": "3", "name": "c.example.test", "type": "AAAA"},
      {"id": "4", "name": "d.example.test", "type": "TXT", "comment": "theirs"},
      {"id": "5", "name": "e.example.test", "type": "CNAME", "comment": "theirs"},
      {"id": "6", "name": "f.example.test", "type": "A", "comment": "sage-domain-2"},
  ]

  @pytest.mark.parametrize("name, type, comment, blocked", [
      ("a.example.test", "CNAME", "sage-domain-1", []),
      ("a.example.test", "CNAME", "sage-domain-2", ["1"]),
      ("b.example.test", "CNAME", "sage-domain-1", ["2"]),
      ("c.example.test", "CNAME", "sage-domain-1", ["3"]),
      ("d.example.test", "CNAME", "sage-domain-1", []),
      ("b.example.test", "A", "sage-domain-1", []),
      ("c.example.test", "AAAA", "sage-domain-1", []),
      ("e.example.test", "A", "sage-domain-1", ["5"]),
      ("e.example.test", "AAAA", "sage-domain-1", ["5"]),
      ("f.example.test", "CNAME", "sage-domain-2", []),
      ("g.example.test", "CNAME", "sage-domain-1", []),
      ("a.example.test", "TXT", "sage-domain-2", []),
      ("a.example.test", None, "sage-domain-2", []),
  ])
  def test_a_record_of_another_comment_blocks_only_where_cloudflare_refuses_both(self, name, type, comment, blocked):
    assert [record["id"] for record in blocking_records(self.ZONE, name, type, comment)] == blocked

  def test_a_blocked_sync_is_refused_whole_naming_each_record(self, connected, api):
    zone = [{"id": "1", "name": "a.example.test", "type": "CNAME", "comment": "sage-domain-old"},
            {"id": "2", "name": "a.example.test", "type": "A"},
            {"id": "3", "name": "b.example.test", "content": "t1", "comment": "sage-domain-new", "type": "CNAME"}]
    message = 'a.example.test already has a CNAME record (comment "sage-domain-old") and an A record (no comment).'
    with pytest.raises(Conflict) as refused:
      connected.sync_dns_records({"sage-domain-new": {"a.example.test": "t1"}}, zone=zone, type="CNAME", proxied=True)
    assert str(refused.value) == message
    assert api.requests == []


class TestCreateDnsRecord:
  def test_a_new_record_is_created(self, connected, api):
    api.on("GET", RECORDS, ok([]))
    api.on("POST", RECORDS, ok({}))

    connected.create_dns_record("a.example.test", "1.1.1.1", comment="mine", type="TXT")

    assert [body(request) for request in api.sent("POST")] == [{"name": "a.example.test", "content": "1.1.1.1", "type": "TXT", "comment": "mine"}]

  def test_an_a_record_gets_a_ttl_of_60_unless_one_is_given(self, connected, api):
    api.on("GET", RECORDS, ok([]))
    api.on("POST", RECORDS, ok({}))

    connected.create_dns_record("a.example.test", "1.1.1.1", type="A")
    connected.create_dns_record("b.example.test", "1.1.1.1", type="A", ttl=300)

    assert [body(request)["ttl"] for request in api.sent("POST")] == [60, 300]

  def test_other_record_types_get_no_ttl(self, connected, api):
    api.on("GET", RECORDS, ok([]))
    api.on("POST", RECORDS, ok({}))

    connected.create_dns_record("a.example.test", "target.example.test", type="CNAME", proxied=True)

    assert body(api.sent("POST")[0]) == {"name": "a.example.test", "content": "target.example.test", "type": "CNAME", "proxied": True}

  def test_a_record_with_different_content_is_updated_not_duplicated(self, connected, api):
    api.on("GET", RECORDS, ok([{"id": "7", "name": "a.example.test", "content": "1.1.1.1", "comment": "mine"}]))
    api.on("PUT", f"{RECORDS}/7", ok({}))

    connected.create_dns_record("a.example.test", "2.2.2.2", comment="mine", type="A")

    assert api.sent("POST") == []
    [update] = api.sent("PUT")
    assert body(update) == {"name": "a.example.test", "content": "2.2.2.2", "type": "A", "ttl": 60, "comment": "mine"}

  def test_a_record_that_is_already_right_is_left_alone(self, connected, api):
    api.on("GET", RECORDS, ok([{"id": "7", "name": "a.example.test", "content": "1.1.1.1", "comment": "mine", "type": "A", "ttl": 60}]))

    connected.create_dns_record("a.example.test", "1.1.1.1", comment="mine", type="A")

    assert api.sent("POST") == []
    assert api.sent("PUT") == []

  def test_a_record_with_another_comment_is_not_ours_so_a_new_one_is_created(self, connected, api):
    api.on("GET", RECORDS, ok([{"id": "7", "name": "a.example.test", "content": "1.1.1.1", "comment": "someone-else"}]))
    api.on("POST", RECORDS, ok({}))

    connected.create_dns_record("a.example.test", "2.2.2.2", comment="mine", type="A")

    assert len(api.sent("POST")) == 1
    assert api.sent("PUT") == []

  def test_without_a_comment_any_record_at_the_name_counts(self, connected, api):
    api.on("GET", RECORDS, ok([{"id": "7", "name": "a.example.test", "content": "1.1.1.1", "comment": "someone-else"}]))
    api.on("PUT", f"{RECORDS}/7", ok({}))

    connected.create_dns_record("a.example.test", "2.2.2.2", type="A")

    assert api.sent("POST") == []
    assert len(api.sent("PUT")) == 1


class TestCreateTunnel:
  def test_a_missing_tunnel_is_created(self, connected, healthy):
    connected.create_tunnel(TUNNEL_NAME)

    assert [body(request) for request in healthy.sent("POST", TUNNELS)] == [{"name": TUNNEL_NAME, "config_src": "cloudflare"}]

  def test_an_existing_tunnel_is_reused(self, connected, healthy):
    healthy.on("GET", TUNNELS, ok([{"id": "existing", "name": TUNNEL_NAME}]))
    healthy.on("GET", f"{TUNNELS}/existing/configurations", ok({"config": None}))
    healthy.on("PUT", f"{TUNNELS}/existing/configurations", ok({}))

    assert connected.create_tunnel(TUNNEL_NAME) == "existing"

    assert healthy.sent("POST", TUNNELS) == []

  def test_a_tunnel_with_another_name_is_not_reused(self, connected, healthy):
    healthy.on("GET", TUNNELS, ok([{"id": "other", "name": "something-else"}]))

    assert connected.create_tunnel(TUNNEL_NAME) == TUNNEL

    assert len(healthy.sent("POST", TUNNELS)) == 1

  def test_only_live_tunnels_of_that_name_are_listed(self, connected, healthy):
    connected.create_tunnel(TUNNEL_NAME)

    params = healthy.sent("GET", TUNNELS)[0].url.params
    assert (params["name"], params["is_deleted"]) == (TUNNEL_NAME, "false")

  def test_the_ingress_sends_the_wildcard_to_traefik_and_everything_else_to_404(self, connected, healthy):
    connected.create_tunnel(TUNNEL_NAME)

    [push] = healthy.sent("PUT", f"{TUNNELS}/{TUNNEL}/configurations")
    assert body(push) == {"config": {"ingress": [
        {"hostname": "*.example.test", "service": "http://traefik:80"},
        {"service": "http_status:404"},
    ]}}

  def test_it_returns_the_tunnel_id(self, connected, healthy):
    assert connected.create_tunnel(TUNNEL_NAME) == TUNNEL

  def test_an_ingress_with_the_rules_set_is_not_put_again(self, connected, right):
    assert connected.create_tunnel(TUNNEL_NAME) == TUNNEL
    assert right.sent("PUT") == []

  @pytest.mark.parametrize("ingress", [
      None,
      [{"service": "http_status:404"}],
      [{"hostname": "*.example.test", "service": "http://other:80"}, {"service": "http_status:404"}],
      [*INGRESS, {"service": "http_status:404"}],
  ])
  def test_an_ingress_that_differs_is_put(self, connected, right, ingress):
    right.on("GET", CONFIGURATIONS, ok({"config": {"ingress": ingress}}))

    connected.create_tunnel(TUNNEL_NAME)

    assert [body(request) for request in right.sent("PUT", CONFIGURATIONS)] == [{"config": {"ingress": INGRESS}}]


class TestGetTunnelToken:
  def test_it_uses_the_connected_tunnel_by_default(self, connected, api):
    api.on("GET", f"{TUNNELS}/{TUNNEL}/token", ok("the-token"))

    token = connected.get_tunnel_token()

    assert (token.id, token.token) == (TUNNEL, "the-token")

  def test_another_tunnel_can_be_asked_for(self, connected, api):
    api.on("GET", f"{TUNNELS}/other/token", ok("other-token"))

    token = connected.get_tunnel_token("other")

    assert (token.id, token.token) == ("other", "other-token")
