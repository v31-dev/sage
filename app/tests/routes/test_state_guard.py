import asyncio
import threading

import httpx
import pytest
from fastapi.testclient import TestClient

from utils.api import CHANGES
from utils.errors import Conflict

MESSAGES = {
    "paused": "Sage is paused.",
    "restoring": "Sage is restoring a backup.",
    "stopping": "Sage is stopping.",
}


@pytest.fixture
def lenient(manager, thread_connections):
  """A client that returns a 500 for a handler that fails, instead of raising it."""
  from api import app
  return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("state, message", MESSAGES.items())
class TestChangesRefused:
  @pytest.mark.parametrize("method, url", [("post", "/api/release/refresh"), ("put", "/api/anything"),
                                           ("patch", "/api/anything"), ("delete", "/api/anything")])
  def test_a_change_is_a_503_that_says_why_and_asks_for_nothing(self, client, manager, state, message, method, url):
    manager.state = state
    response = client.request(method.upper(), url, json={})
    assert (response.status_code, response.json()) == (503, {"detail": message})
    assert manager.calls == []

  @pytest.mark.parametrize("method", ["get", "head", "options"])
  def test_reading_still_works(self, client, manager, state, message, method):
    manager.state = state
    assert getattr(client, method)("/api/tasks/").status_code != 503

  @pytest.mark.parametrize("url", ["/api/settings/pause", "/api/settings/resume"])
  def test_pause_and_resume_are_never_blocked(self, lenient, manager, state, message, url):
    manager.state = state
    assert lenient.post(url).status_code != 503


class TestStateChangedWhileTheChangeRan:
  def becomes(self, manager, state, answer="task-1"):
    return lambda *args, **kwargs: setattr(manager, "state", state) or answer

  def test_the_restore_request_itself_answers_its_task(self, client, manager):
    manager.answers["request_platform_restore"] = self.becomes(manager, "restoring", answer="r1")
    response = client.post("/api/backups/7/restore")
    assert (response.status_code, response.json()) == (200, {"task_id": "r1"})

  @pytest.mark.parametrize("state", ["paused", "stopping"])
  def test_a_pause_or_stop_meanwhile_leaves_its_answer(self, client, manager, state):
    manager.answers["request_release_check"] = self.becomes(manager, state)
    response = client.post("/api/release/refresh")
    assert (response.status_code, response.json()) == (200, {"task_id": "task-1"})


class TestRunning:
  def test_a_change_goes_through_and_answers_its_task(self, client, manager):
    response = client.post("/api/release/refresh")
    assert (response.status_code, response.json()) == (200, {"task_id": "task-1"})
    assert manager.called("request_release_check") == [((), {})]

  @pytest.mark.parametrize("error, status", [(ValueError("No such period."), 400), (LookupError("Worker not found."), 404),
                                             (Conflict("This container is busy with another action."), 409)])
  def test_what_a_request_refuses_is_its_status_with_its_message(self, client, manager, error, status):
    manager.answers["request_release_check"] = error
    response = client.post("/api/release/refresh")
    assert (response.status_code, response.json()) == (status, {"detail": str(error)})

  @pytest.mark.parametrize("error", [KeyError("hostname"), IndexError("list index out of range"), RuntimeError("boom")])
  def test_any_other_error_is_a_500(self, lenient, manager, error):
    manager.answers["request_release_check"] = error
    assert lenient.post("/api/release/refresh").status_code == 500


class TestChangesInFlight:
  """What the platform restore waits for before it replaces the database: each change let in, while its handler runs."""

  def counting(self, answer="task-1", error=None):
    seen = []

    def handler(*args, **kwargs):
      seen.append(CHANGES.count)
      if error is not None:
        raise error
      return answer

    return seen, handler

  def test_a_change_let_in_counts_while_its_handler_runs_and_not_after(self, client, manager):
    seen, manager.answers["request_release_check"] = self.counting()
    assert client.post("/api/release/refresh").status_code == 200
    assert (seen, CHANGES.count) == ([1], 0)

  @pytest.mark.parametrize("error", [Conflict("busy"), RuntimeError("boom")])
  def test_a_change_that_fails_counts_no_more(self, lenient, manager, error):
    seen, manager.answers["request_release_check"] = self.counting(error=error)
    assert lenient.post("/api/release/refresh").status_code in (409, 500)
    assert (seen, CHANGES.count) == ([1], 0)

  def test_a_change_that_starts_a_restore_counts_no_more_once_answered(self, client, manager):
    def restore(*args, **kwargs):
      manager.state = "restoring"
      return "r1"

    manager.answers["request_platform_restore"] = restore
    assert client.post("/api/backups/7/restore").status_code == 200
    assert CHANGES.count == 0

  @pytest.mark.parametrize("state", ["paused", "restoring", "stopping"])
  def test_a_refused_change_is_not_counted(self, client, manager, state):
    manager.state = state
    assert client.post("/api/release/refresh").status_code == 503
    assert CHANGES.count == 0

  def test_a_read_is_not_counted(self, client, manager):
    seen = []
    manager.answers["task_snapshot"] = lambda: seen.append(CHANGES.count) or {"running": [], "queued": []}
    client.get("/api/tasks/")
    assert seen == [0]

  async def test_a_restore_is_refused_with_409_while_another_change_is_in_flight(self, manager, thread_connections):
    from api import app
    entered, release = threading.Event(), threading.Event()

    def slow_change():
      entered.set()
      assert release.wait(5)
      return "task-1"

    manager.answers["request_release_check"] = slow_change
    manager.answers["request_platform_restore"] = lambda backup: setattr(manager, "state", "restoring") or "r1"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as async_client:
      change = asyncio.create_task(async_client.post("/api/release/refresh"))
      while not entered.is_set():
        await asyncio.sleep(0.01)
      refused = await async_client.post("/api/backups/7/restore")
      release.set()
      completed = await change
    assert (refused.status_code, refused.json()) == (409, {"detail": "Another change is in progress; try again."})
    assert manager.called("request_platform_restore") == []
    assert (completed.status_code, completed.json()) == (200, {"task_id": "task-1"})
    assert (manager.state, CHANGES.count) == ("running", 0)
