import pytest

import config
from services.db.models import Worker

URL = "/api/workers"


class TestReads:
  def test_the_list_is_the_managers(self, client, manager):
    assert client.get(f"{URL}/").status_code == 200
    assert manager.called("worker_list") == [((), {})]

  def test_a_page_is_the_managers_for_its_hostname(self, client, manager):
    manager.answers["worker_page"] = lambda hostname: {"hostname": hostname}
    assert client.get(f"{URL}/w1").json() == {"hostname": "w1"}

  def test_the_graphs_are_the_managers_for_the_period_asked(self, client, manager):
    manager.answers["worker_graphs"] = {}
    client.get(f"{URL}/w1/metrics", params={"period": "24h"})
    client.get(f"{URL}/manager/metrics")
    assert manager.called("worker_graphs") == [(("w1", "24h"), {}), (("manager", "1h"), {})]

  def test_a_period_that_is_not_one_is_refused(self, client, manager):
    assert client.get(f"{URL}/w1/metrics", params={"period": "2h"}).status_code == 422
    assert manager.calls == []

  def test_worker_events_are_the_managers_reading_after_an_event_with_limit(self, client, manager):
    manager.answers["worker_events"] = [{"action": "reboot", "task": None}]
    response = client.get(f"{URL}/w1/events", params={"limit": 1})
    assert response.status_code == 200
    assert response.json() == [{"action": "reboot", "task": None}]
    client.get(f"{URL}/w1/events", params={"after_id": 7})
    assert manager.called("worker_events") == [(("w1", 1, 0), {}), (("w1", config.LIST_MAX_ROWS, 7), {})]
    assert client.get(f"{URL}/w1/events", params={"limit": 0}).status_code == 422
    assert client.get(f"{URL}/w1/events", params={"limit": config.LIST_MAX_ROWS + 1}).status_code == 422


class TestAdd:
  def test_the_machine_asked_for_is_added_and_its_hostname_and_task_answered(self, client, manager):
    manager.answers["request_add_worker"] = ("w7", "t1")
    response = client.post(f"{URL}/", json={"host": "100.64.0.7", "subdomain": "red"})
    assert response.json() == {"task_id": "t1", "hostname": "w7"}
    assert manager.called("request_add_worker") == [(("100.64.0.7", "red"), {})]


class TestEdit:
  @pytest.fixture
  def page(self, manager):
    manager.answers["worker_page"] = lambda hostname: {"hostname": hostname}

  def test_a_new_subdomain_is_written_its_follow_ups_asked_and_the_page_answered(self, client, worker, manager, page):
    assert client.put(f"{URL}/w1", json={"subdomain": " blue "}).json() == {"hostname": "w1"}
    assert Worker.get_by_id("w1").subdomain == "blue"
    assert manager.called("worker_edited") == [(("w1", {"subdomain"}), {})]

  def test_turning_builds_on_or_off_asks_for_its_follow_ups(self, client, worker, manager, page):
    assert client.put(f"{URL}/w1", json={"builds": True}).json() == {"hostname": "w1"}
    assert Worker.get_by_id("w1").builds is True
    client.put(f"{URL}/w1", json={"subdomain": "red", "builds": False})
    assert manager.called("worker_edited") == [(("w1", {"builds"}), {})] * 2

  def test_both_together_are_one_edit(self, client, worker, manager, page):
    client.put(f"{URL}/w1", json={"subdomain": "blue", "builds": True})
    assert manager.called("worker_edited") == [(("w1", {"subdomain", "builds"}), {})]

  def test_an_edit_that_changes_nothing_asks_for_nothing(self, client, worker, manager, page):
    assert client.put(f"{URL}/w1", json={"subdomain": "red", "builds": False}).status_code == 200
    assert client.put(f"{URL}/w1", json={}).status_code == 200
    assert manager.called("worker_edited") == []

  @pytest.mark.parametrize("hostname, body, status", [
      ("w9", {"subdomain": "blue"}, 404), ("manager", {"subdomain": "blue"}, 404), ("w1", {"subdomain": "green"}, 409),
      ("w1", {"subdomain": ""}, 400), ("w1", {"subdomain": "Blue"}, 400), ("w1", {"builds": "on"}, 400),
      ("w1", {"builds": True, "hostname": "w3"}, 400), ("w1", {"builds": True, "subdomain": "green"}, 409)])
  def test_what_the_command_refuses_is_its_status_and_asks_for_nothing(self, client, worker, manager, page, hostname,
                                                                       body, status):
    Worker.create(hostname="w2", subdomain="green")
    assert client.put(f"{URL}/{hostname}", json=body).status_code == status
    assert (Worker.get_by_id("w1").subdomain, Worker.get_by_id("w1").builds) == ("red", False)
    assert manager.calls == []


class TestTasks:
  @pytest.mark.parametrize("method, path, request_name, arguments", [
      ("DELETE", "", "request_remove_worker", (("w1",), {})),
      ("POST", "/reboot", "request_reboot", (("w1",), {})),
      ("POST", "/repair", "request_repair", (("w1",), {})),
      ("POST", "/resync", "request_resync", (("w1",), {})),
      ("DELETE", "/kept-folders/c1", "request_kept_folder_deletion", (("w1", "c1"), {})),
      ("POST", "/registry/cleanup", "request_worker_registry_cleanup", (("w1",), {}))])
  def test_each_answers_the_task_it_asked_for(self, client, worker, manager, method, path, request_name, arguments):
    manager.answers[request_name] = "t1"
    assert client.request(method, f"{URL}/w1{path}").json() == {"task_id": "t1"}
    assert manager.called(request_name) == [arguments]
