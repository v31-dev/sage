import pytest

from utils.queue import Cancelled

URL = "/api/builds"


def test_the_list_is_the_managers_page(client, manager):
  manager.answers["builds_page"] = {"registries": [], "active": [], "finished": []}
  assert client.get(f"{URL}/").json() == {"registries": [], "active": [], "finished": []}
  assert manager.called("builds_page") == [((), {})]


@pytest.mark.parametrize("cancelled", [Cancelled.REMOVED, Cancelled.CANCELLING])
def test_a_cancel_asks_for_that_build_and_says_what_it_did(client, manager, cancelled):
  manager.answers["cancel_build"] = cancelled
  assert client.post(f"{URL}/b1/cancel").json() == {"outcome": cancelled.value}
  assert manager.called("cancel_build") == [(("b1",), {})]


def test_a_cancel_of_a_build_no_longer_queued_or_running_is_a_404(client, manager):
  manager.answers["cancel_build"] = LookupError("This build is no longer queued or running.")
  response = client.post(f"{URL}/b1/cancel")
  assert (response.status_code, response.json()) == (404, {"detail": "This build is no longer queued or running."})


def test_a_cancel_while_paused_is_refused(client, manager):
  manager.state = "paused"
  assert client.post(f"{URL}/b1/cancel").status_code == 503
  assert manager.called("cancel_build") == []
