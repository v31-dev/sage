import threading

import pytest
from fastapi.testclient import TestClient

import config
from services.logs import Logs
from services.tailscale import Mismatch
from tests.routes.fakes import MANAGER_IP
from tests.services.logs.builders import event, push

URL = "/api/vector/logs"
SENDER = {"X-Node-Name": "w1", "X-Node-ID": "node-w1"}


@pytest.fixture
def worker(worker):
  """Its machine recorded, as a setup leaves it."""
  worker.node_id = SENDER["X-Node-ID"]
  worker.save()
  return worker


@pytest.fixture
def client(worker, thread_connections, tailscale):
  from api_ingest import app
  return TestClient(app, base_url=f"http://{MANAGER_IP}:9001")


def body(*messages, container="demo-web"):
  return push(*(event(container, message) for message in messages))


def stored(container="demo-web"):
  return [row["message"] for row in Logs().query_application_lines(container)["lines"]]


class TestIntake:
  def test_a_push_is_stored_and_answered_with_no_content(self, client):
    response = client.post(URL, content=body("one", "two"), headers=SENDER)

    assert response.status_code == 204
    assert stored() == ["one", "two"]

  def test_lines_sent_to_another_name_are_refused_and_not_stored(self, client):
    response = client.post(f"http://rebound.example:9001{URL}", content=body("forged"), headers=SENDER)

    assert response.status_code == 421
    assert stored() == []

  def test_lines_a_browser_sends_are_refused_and_not_stored(self, client):
    response = client.post(URL, content=body("forged"), headers={**SENDER, "Origin": "http://rebound.example:9001"})

    assert response.status_code == 403
    assert stored() == []

  def test_it_is_decoded_and_written_on_the_logs_thread_not_the_event_loop(self, client, monkeypatch):
    threads = []
    ingest = Logs.ingest

    def watched(self, hostname, pushed):
      threads.append(threading.current_thread().name)
      return ingest(self, hostname, pushed)

    monkeypatch.setattr(Logs, "ingest", watched)
    client.post(URL, content=body("one"), headers=SENDER)

    assert [name.startswith("sage-logs") for name in threads] == [True]

  def test_lines_it_skips_are_counted_in_a_warning(self, client, caplog):
    response = client.post(URL, content=b"not json\n" + body("kept"), headers=SENDER)

    assert response.status_code == 204
    assert stored() == ["kept"]
    assert "Skipped 1 log lines from w1" in caplog.text

  def test_a_push_without_the_workers_name_is_refused(self, client):
    response = client.post(URL, content=body("one"))

    assert response.status_code == 400
    assert stored() == []

  @pytest.mark.parametrize("sent, status", [
      ({"X-Node-Name": "w1", "X-Node-ID": "node-old"}, 404), ({"X-Node-Name": "w9", "X-Node-ID": "node-w1"}, 404),
      ({"X-Node-Name": "Not A Name", "X-Node-ID": "node-w1"}, 404), ({"X-Node-Name": "w1"}, 503)],
      ids=["another machine", "no such worker", "no worker's name", "no ID until its next setup"])
  def test_lines_not_known_to_be_from_a_workers_machine_are_dropped_or_sent_again(self, client, sent, status):
    assert client.post(URL, content=body("one"), headers=sent).status_code == status
    assert stored() == []

  def test_a_broken_workers_own_lines_are_stored(self, client, tailscale):
    tailscale.mismatch = lambda hostname: Mismatch("renamed", "w9")
    assert client.post(URL, content=body("one"), headers=SENDER).status_code == 204
    assert stored() == ["one"]

  def test_a_push_over_the_limit_is_refused(self, client, monkeypatch):
    monkeypatch.setattr(config, "LOG_INTAKE_MAX_BYTES", 100)

    response = client.post(URL, content=body("x" * 200), headers=SENDER)

    assert response.status_code == 413
    assert stored() == []

  def test_a_write_that_fails_is_a_5xx_so_that_vector_sends_the_batch_again(self, client):
    (config.DATA_DIR / "logs").mkdir(exist_ok=True)
    (config.DATA_DIR / "logs" / "demo-web.db").mkdir()

    response = client.post(URL, content=body("lost") + b"\n" + body("kept", container="demo-api"),
                           headers=SENDER)

    assert response.status_code == 503
    assert stored("demo-api") == ["kept"]
