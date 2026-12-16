import asyncio
import threading

import httpx
import pytest

from services.db.models import Setting
from services.settings import Settings
from utils.errors import Conflict

URL = "/api/settings"
STORE = {"access_key": "a", "secret_key": "s", "bucket": "b", "endpoint": "https://s3.example.test", "path": "sage"}


@pytest.fixture
def settings(db):
  return Settings()


class TestRead:
  def test_a_section_is_its_saved_row(self, client, settings):
    settings.set("s3", STORE)
    assert client.get(f"{URL}/s3").json()["value"] == STORE

  @pytest.mark.parametrize("section", ["cloudflare", "tailscale", "missing"])
  def test_a_section_not_saved_in_the_table_is_a_404(self, client, settings, section):
    assert client.get(f"{URL}/{section}").status_code == 404


class TestSave:
  def test_the_fields_sent_are_saved_over_the_others_then_the_save_handed_on_and_the_row_answered(
          self, client, settings, manager):
    settings.set("s3", STORE)
    response = client.put(f"{URL}/s3", json={"value": {"bucket": "other"}})
    assert response.json()["value"] == {**STORE, "bucket": "other"} == settings.get("s3")
    assert manager.called("settings_saved") == [(("s3",), {})]

  def test_a_save_that_changes_nothing_hands_nothing_on_and_answers_the_row(self, client, settings, manager):
    settings.set("s3", STORE)
    assert client.put(f"{URL}/s3", json={"value": {"bucket": "b"}}).json()["value"] == STORE
    assert manager.calls == []

  @pytest.mark.parametrize("section, value, status", [
      ("s3", {"bucket": "b"}, 400), ("s3", {**STORE, "region": "eu"}, 400), ("s3", {"bucket": 5}, 400),
      ("s3", None, 400), ("s3", "bucket", 400), ("cloudflare", {"zone": "z"}, 404)])
  def test_values_the_section_refuses_are_not_saved_and_hand_nothing_on(self, client, settings, manager, section, value,
                                                                        status):
    assert client.put(f"{URL}/{section}", json={"value": value}).status_code == status
    assert settings.get("s3") == dict.fromkeys(STORE)
    assert manager.calls == []

  async def test_concurrent_partial_saves_keep_both_fields(self, manager, settings, thread_connections, monkeypatch):
    from api import app
    settings.set("s3", STORE)
    both = threading.Barrier(2)
    original_set = Settings.set

    def synchronized_set(self, key, value):
      both.wait(timeout=5)
      return original_set(self, key, value)

    monkeypatch.setattr(Settings, "set", synchronized_set)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as async_client:
      first, second = await asyncio.gather(
          async_client.put(f"{URL}/s3", json={"value": {"bucket": "b1"}}),
          async_client.put(f"{URL}/s3", json={"value": {"path": "p1"}}),
      )

    expected = {**STORE, "bucket": "b1", "path": "p1"}
    assert (first.status_code, second.status_code) == (200, 200)
    assert settings.get("s3") == expected
    assert Setting.get_by_id("s3").value == expected

  async def test_partial_save_racing_a_clear_is_refused_and_does_not_resurrect_fields(
          self, manager, settings, thread_connections, monkeypatch):
    from api import app
    settings.set("s3", STORE)
    both, cleared = threading.Barrier(2), threading.Event()
    original_set = Settings.set

    def ordered_set(self, key, value):
      both.wait(timeout=5)
      if value.get("access_key") is None and "access_key" in value:
        try:
          return original_set(self, key, value)
        finally:
          cleared.set()
      assert cleared.wait(timeout=5)
      return original_set(self, key, value)

    monkeypatch.setattr(Settings, "set", ordered_set)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as async_client:
      clear_resp, partial_resp = await asyncio.gather(
          async_client.put(f"{URL}/s3", json={"value": dict.fromkeys(STORE)}),
          async_client.put(f"{URL}/s3", json={"value": {"bucket": "b1"}}),
      )

    assert (clear_resp.status_code, partial_resp.status_code) == (200, 400)
    assert settings.get("s3") == dict.fromkeys(STORE)
    assert Setting.get_by_id("s3").value == dict.fromkeys(STORE)


class TestTest:
  def test_the_saved_values_with_those_sent_are_tested_by_a_task_whose_id_is_answered(self, client, settings, manager):
    settings.set("s3", STORE)
    manager.answers["request_test"] = lambda section, values: "t1"
    assert client.post(f"{URL}/s3/test", json={"value": {"bucket": "other"}}).json() == {"task_id": "t1"}
    assert manager.called("request_test") == [(("s3", {**STORE, "bucket": "other"}), {})]
    assert settings.get("s3") == STORE

  def test_a_test_while_one_of_the_section_is_queued_or_running_is_a_409(self, client, settings, manager):
    manager.answers["request_test"] = Conflict("A test of this section is already running.")
    response = client.post(f"{URL}/s3/test", json={"value": {}})
    assert (response.status_code, response.json()["detail"]) == (409, "A test of this section is already running.")


class TestQueue:
  @pytest.mark.parametrize("path, request_name", [("pause", "pause_tasks"), ("resume", "resume_tasks")])
  def test_pause_and_resume_answer_the_state_they_leave(self, client, manager, path, request_name):
    manager.state = "paused"
    assert client.post(f"{URL}/{path}").json() == {"state": "paused"}
    assert manager.called(request_name) == [((), {})]
