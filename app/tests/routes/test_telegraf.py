import gzip
import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import config
from services.metrics import Metrics
from services.tailscale import Mismatch
from services.worker_reports import WorkerReports, parse_batch, snapshot
from tests.routes.fakes import MANAGER_IP

BATCH = json.loads((Path(__file__).parent.parent / "data" / "telegraf_batch.json").read_text())
URL = "/api/telegraf/report"
SENDER = {"X-Node-Name": "w1", "X-Node-ID": "node-w1"}


@pytest.fixture
def worker(worker):
  """Its machine recorded, as a setup leaves it."""
  worker.node_id = SENDER["X-Node-ID"]
  worker.save()
  return worker


@pytest.fixture
def client(db, thread_connections, manager, tailscale):
  from api_ingest import app
  return TestClient(app, base_url=f"http://{MANAGER_IP}:9001")


@pytest.fixture
def ingested(register):
  class Metric:
    def __init__(self):
      self.ingested = []

    def ingest(self, hostname, snapshots):
      self.ingested.append((hostname, snapshots))

  return register(Metrics, Metric()).ingested


def post(client, body, node="w1", encoding="gzip", chunked=True, node_id="node-w1"):
  """What Telegraf sends: a gzip body, chunked (no Content-Length)."""
  headers = {"X-Node-Name": node, "X-Node-ID": node_id, "Content-Type": "application/json"}
  if encoding:
    headers["Content-Encoding"] = encoding
    body = gzip.compress(body)
  content = iter([body[:40], body[40:]]) if chunked else body
  return client.post(URL, content=content, headers=headers)


def later(batch):
  later = json.loads(json.dumps(batch))
  later["metrics"] = [dict(m, timestamp=m["timestamp"] + 10_000) for m in later["metrics"]]
  return later


class TestReport:
  def test_a_chunked_gzip_report_from_a_worker_is_kept(self, client, worker, ingested):
    response = post(client, json.dumps(BATCH).encode())
    assert response.status_code == 204
    assert WorkerReports().latest("w1").snapshot.containers["web"].status == "running"

  def test_a_plain_body_with_a_length_is_read_too(self, client, worker, ingested):
    assert post(client, json.dumps(BATCH).encode(), encoding=None, chunked=False).status_code == 204
    assert WorkerReports().latest("w1") is not None

  @pytest.mark.parametrize("host", ["rebound.example", "100.64.0.10", "localhost"])
  def test_a_report_sent_to_another_name_is_refused_and_not_kept(self, client, worker, ingested, host):
    response = client.post(f"http://{host}:9001{URL}", content=json.dumps(BATCH).encode(), headers=SENDER)
    assert response.status_code == 421
    assert WorkerReports().latest("w1") is None
    assert ingested == []

  def test_a_report_a_browser_sends_is_refused_and_not_kept(self, client, worker, ingested):
    response = client.post(URL, content=json.dumps(BATCH).encode(),
                           headers={**SENDER, "Sec-Fetch-Site": "same-origin", "Origin": "http://rebound.example:9001"})
    assert response.status_code == 403
    assert WorkerReports().latest("w1") is None
    assert ingested == []

  def test_a_batch_of_several_gathers_keeps_each_but_the_newest_until_the_next_report(self, client, worker, ingested):
    first, second = [snapshot(metrics) for _, metrics in sorted(parse_batch(BATCH).items())]
    post(client, json.dumps(BATCH).encode())
    assert WorkerReports().latest("w1").snapshot.at == first.at
    post(client, json.dumps(later(BATCH)).encode())
    assert WorkerReports().latest("w1").snapshot.at == second.at

  def test_the_complete_snapshots_go_to_the_metrics_under_the_workers_name(self, client, worker, ingested):
    first, _ = [snapshot(metrics) for _, metrics in sorted(parse_batch(BATCH).items())]
    post(client, json.dumps(BATCH).encode())
    assert ingested == [("w1", [first])]

  @pytest.mark.parametrize("state", ["paused", "stopping"])
  def test_a_report_is_taken_while_sage_is_paused_or_stopping(self, client, worker, ingested, manager, state):
    manager.state = state
    assert post(client, json.dumps(BATCH).encode()).status_code == 204
    assert ingested and manager.called("worker_reported") == [(("w1",), {})]


class TestWhatAReportTells:
  def test_the_first_report_tells_the_pages_of_every_container_it_lists_and_the_workers_state(
          self, client, worker, ingested, manager):
    post(client, json.dumps(BATCH).encode())
    [(args, _)] = manager.called("containers_reported")
    assert (args[0], set(args[1])) == ("w1", {"web", "traefik", "old-job"})
    assert manager.called("worker_reported") == [(("w1",), {})]

  def test_a_report_that_changes_no_container_tells_only_the_workers_state(self, client, worker, ingested, manager):
    post(client, json.dumps(BATCH).encode())
    post(client, json.dumps(later(BATCH)).encode())
    assert len(manager.called("containers_reported")) == 1
    assert len(manager.called("worker_reported")) == 2

  def test_a_container_that_changed_is_the_only_one_told(self, client, worker, ingested, manager):
    post(client, json.dumps(BATCH).encode())
    changed = later(BATCH)
    for metric in changed["metrics"]:
      if metric["name"] == "docker_container_status" and metric["tags"]["container_name"] == "web":
        metric["tags"]["container_status"] = "restarting"
    post(client, json.dumps(changed).encode())
    args, _ = manager.called("containers_reported")[-1]
    assert (args[0], set(args[1])) == ("w1", {"web"})

  def test_a_report_older_than_the_one_held_tells_nothing(self, client, worker, ingested, manager):
    post(client, json.dumps(later(BATCH)).encode())
    post(client, json.dumps(BATCH).encode())
    assert len(manager.called("worker_reported")) == 1

  def test_the_first_report_is_logged_and_the_next_is_not(self, client, worker, ingested, caplog):
    with caplog.at_level(logging.INFO, logger="routes.telegraf"):
      post(client, json.dumps(BATCH).encode())
      post(client, json.dumps(later(BATCH)).encode())
    assert [r.message for r in caplog.records] == ["Receiving reports from w1."]


class TestRefused:
  def test_a_report_while_restoring_is_refused_before_anything_is_read_or_kept(
          self, client, worker, ingested, manager, monkeypatch):
    from services.db.models import Worker
    manager.state = "restoring"
    monkeypatch.setattr(Worker, "get_or_none", lambda *a, **k: pytest.fail("the worker was looked up while restoring"))
    response = post(client, json.dumps(BATCH).encode())
    assert (response.status_code, response.json()) == (503, {"detail": "Sage is restoring a backup."})
    assert (ingested, manager.calls, WorkerReports().latest("w1")) == ([], [], None)

  def test_a_report_while_stopping_during_a_running_restore_is_refused(
          self, client, worker, ingested, manager, monkeypatch):
    from services.db.models import Worker
    manager.state = "stopping"
    manager.restoring = True
    monkeypatch.setattr(Worker, "get_or_none", lambda *a, **k: pytest.fail("the worker was looked up while restoring"))
    response = post(client, json.dumps(BATCH).encode())
    assert (response.status_code, response.json()) == (503, {"detail": "Sage is restoring a backup."})
    assert (ingested, manager.calls, WorkerReports().latest("w1")) == ([], [], None)

  @pytest.mark.parametrize("node", ["", "stranger", "Not A Name"])
  def test_a_name_that_is_not_a_worker_is_refused_and_kept_out(self, client, worker, ingested, manager, node):
    assert post(client, json.dumps(BATCH).encode(), node=node).status_code == 404
    assert (WorkerReports().latest(node), ingested, manager.calls) == (None, [], [])

  def test_a_worker_that_was_removed_is_refused(self, client, worker, ingested):
    worker.delete_instance()
    assert post(client, json.dumps(BATCH).encode()).status_code == 404

  @pytest.mark.parametrize("sent, recorded", [("node-old", "node-w1"), ("", "node-w1"), ("node-w1", None), ("", None)],
                           ids=["another machine", "no ID sent", "none recorded", "neither"])
  def test_a_report_that_is_not_known_to_be_from_the_workers_machine_is_refused(
          self, client, worker, ingested, manager, sent, recorded):
    worker.node_id = recorded
    worker.save()
    assert post(client, json.dumps(BATCH).encode(), node_id=sent).status_code == 404
    assert (WorkerReports().latest("w1"), ingested, manager.calls) == (None, [], [])

  def test_a_broken_worker_is_refused_though_it_is_its_own_machine(self, client, worker, ingested, manager, tailscale):
    tailscale.mismatch = lambda hostname: Mismatch("renamed", "w9")
    assert post(client, json.dumps(BATCH).encode()).status_code == 404
    assert (WorkerReports().latest("w1"), ingested, manager.calls) == (None, [], [])

  def test_an_unknown_name_is_logged_once(self, client, worker, caplog):
    with caplog.at_level(logging.WARNING, logger="routes.telegraf"):
      post(client, b"{}", node="stranger")
      post(client, b"{}", node="stranger")
    assert len(caplog.records) == 1

  @pytest.mark.parametrize("body", [b"not json", b"[]", b'{"metrics": 5}', b'{"metrics": [{"name": "cpu"}]}'])
  def test_a_body_that_is_not_telegrafs_json_is_a_400_and_tells_nothing(self, client, worker, ingested, manager, body):
    assert post(client, body).status_code == 400
    assert (WorkerReports().latest("w1"), ingested, manager.calls) == (None, [], [])

  def test_a_gzip_header_over_a_body_that_is_not_gzip_is_a_400(self, client, worker):
    response = client.post(URL, content=b"plainly not gzip", headers={**SENDER, "Content-Encoding": "gzip"})
    assert response.status_code == 400

  def test_a_body_over_the_limit_is_refused_before_it_is_decompressed(self, client, worker, monkeypatch):
    monkeypatch.setattr(config, "REPORT_MAX_BYTES", 100)
    assert client.post(URL, content=b"x" * 101, headers=SENDER).status_code == 413

  def test_a_small_body_that_inflates_over_the_limit_is_refused(self, client, worker, monkeypatch):
    monkeypatch.setattr(config, "REPORT_MAX_BYTES", 1000)
    bomb = gzip.compress(b"0" * 100_000)
    assert len(bomb) < 1000
    response = client.post(URL, content=bomb, headers={**SENDER, "Content-Encoding": "gzip"})
    assert response.status_code == 413
    assert WorkerReports().latest("w1") is None
