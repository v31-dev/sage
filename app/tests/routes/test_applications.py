import ast
import inspect

import pytest

import config
from routes import applications
from services.db.models import Application, Container, Project, Volume, Worker
from services.logs import Logs
from utils.errors import Conflict
from utils.queue import Cancelled

URL = "/api/projects/demo/applications"


def lines(application_name, rows):
  Logs().write_application_lines(application_name, [
      {"hostname": host, "ts": f"2026-01-01T12:00:0{index}.000000000Z", "stream": "stdout", "message": message}
      for index, (host, message) in enumerate(rows)])


class TestApplication:
  def test_a_new_application_is_named_from_its_label_and_answered_with_its_page(self, client, project, manager):
    manager.answers["application_page"] = lambda project, name: {"page": f"{project}/{name}"}
    response = client.post(f"{URL}/", json={"label": "My App", "description": "Notes", "image": "nginx"})
    assert response.json() == {"page": "demo/myapp"}
    application = Application.get(Application.name == "myapp")
    assert (application.label, application.description, application.type, application.image) == (
        "My App", "Notes", "docker", "nginx")

  def test_a_new_git_application_takes_its_repository_and_dockerfile(self, client, project, manager):
    manager.answers["application_page"] = lambda project, name: {"page": f"{project}/{name}"}
    client.post(f"{URL}/", json={"label": "Api", "type": "git", "repo": "https://github.com/o/api.git",
                                 "path": "docker/Dockerfile", "env": "ignored=1"})
    application = Application.get(Application.name == "api")
    assert (application.type, application.repo, application.path, application.env) == (
        "git", "https://github.com/o/api.git", "docker/Dockerfile", None)

  def test_a_new_one_in_an_unknown_project_is_a_404_and_one_of_a_name_taken_a_409(self, client, application):
    assert client.post("/api/projects/missing/applications/", json={"label": "Web"}).status_code == 404
    assert client.post(f"{URL}/", json={"label": "Web"}).status_code == 409

  def test_its_page_is_the_managers(self, client, manager):
    manager.answers["application_page"] = {"name": "web"}
    assert client.get(f"{URL}/web").json() == {"name": "web"}
    assert manager.called("application_page") == [(("demo", "web"), {})]

  def test_its_builds_are_the_managers(self, client, manager):
    manager.answers["application_builds"] = {"active": [], "finished": []}
    assert client.get(f"{URL}/web/builds").json() == {"active": [], "finished": []}
    assert manager.called("application_builds") == [(("demo", "web"), {})]

  @pytest.mark.parametrize("cancelled", [Cancelled.REMOVED, Cancelled.CANCELLING])
  def test_cancelling_a_build_asks_the_manager_for_that_application_and_build(self, client, application, manager, cancelled):
    manager.answers["cancel_build"] = cancelled
    assert client.post(f"{URL}/web/builds/b1/cancel").json() == {"outcome": cancelled.value}
    assert manager.called("cancel_build") == [((application.id, "b1"), {})]

  def test_cancelling_a_missing_build_or_application_is_a_404_and_while_paused_a_503(self, client, application, manager):
    assert client.post(f"{URL}/missing/builds/b1/cancel").status_code == 404
    manager.answers["cancel_build"] = LookupError("This build is no longer in progress.")
    response = client.post(f"{URL}/web/builds/b1/cancel")
    assert (response.status_code, response.json()) == (404, {"detail": "This build is no longer in progress."})
    manager.calls.clear()
    manager.state = "paused"
    assert client.post(f"{URL}/web/builds/b1/cancel").status_code == 503
    assert manager.called("cancel_build") == []

  def test_an_edit_is_written_and_answered_with_its_page(self, client, application, manager):
    manager.answers["application_page"] = {"name": "web"}
    assert client.put(f"{URL}/web", json={"image": "redis"}).json() == {"name": "web"}
    assert Application.get_by_id(application.id).image == "redis"
    assert manager.called("application_edited") == [((application.id, {"image"}), {})]

  def test_an_edit_that_changes_nothing_tells_the_manager_nothing(self, client, application, manager):
    client.put(f"{URL}/web", json={"image": "nginx", "response_headers": {"Set-Cookie": "a=b"}})
    assert manager.called("application_edited") == []

  def test_a_header_sage_cannot_send_is_a_400_and_nothing_is_applied(self, client, application, manager):
    response = client.put(f"{URL}/web", json={"response_headers": {"X-Bad Name": "v"}})
    assert response.status_code == 400 and "Invalid header name" in response.json()["detail"]
    assert manager.called("application_edited") == []

  def test_an_edit_of_an_unknown_application_or_one_of_another_project_is_a_404(self, client, application):
    other = Project.create(name="other", label="Other")
    assert client.put(f"{URL}/missing", json={"image": "redis"}).status_code == 404
    assert client.put("/api/projects/other/applications/web", json={"image": "redis"}).status_code == 404
    assert other.applications.count() == 0 and Application.get_by_id(application.id).image == "nginx"

  def test_a_delete_asks_for_the_applications_deletion_with_no_content(self, client, application, manager):
    assert client.delete(f"{URL}/web").status_code == 204
    assert client.delete(f"{URL}/web?delete_backups=true").status_code == 204
    assert manager.called("request_application_deletion") == [
        ((application.id,), {"delete_backups": False}),
        ((application.id,), {"delete_backups": True}),
    ]

  def test_a_refused_deletion_is_a_409(self, client, application, manager):
    manager.answers["request_application_deletion"] = Conflict("An application with containers can't be deleted.")
    assert client.delete(f"{URL}/web").status_code == 409

  def test_an_imported_one_is_named_from_its_label_and_answered_with_its_page(self, client, application, manager):
    manager.answers["application_page"] = lambda project, name: {"page": f"{project}/{name}"}
    exported = client.get(f"{URL}/web/export").json()
    response = client.post(f"{URL}/import", json={"label": "Web Copy", "file": exported})
    assert response.json() == {"page": "demo/webcopy"}
    assert client.post(f"{URL}/import", json={"label": "Web", "file": exported}).status_code == 409
    assert client.post("/api/projects/missing/applications/import", json={"label": "W", "file": exported}).status_code == 404

  @pytest.mark.parametrize("target", [False, 0, {}, "", None, [], ["demo"]])
  def test_an_invalid_project_does_not_clone_the_application(self, client, application, target):
    response = client.post(f"{URL}/web/clone", json={"label": "Copy", "project": target})
    assert response.status_code == 400
    assert Application.select().count() == 1

  def test_a_copy_goes_into_its_project_or_the_one_named_and_is_answered_with_its_page(self, client, application,
                                                                                       manager):
    manager.answers["application_page"] = lambda project, name: {"page": f"{project}/{name}"}
    Project.create(name="other", label="Other")
    assert client.post(f"{URL}/web/clone", json={"label": "Web 2"}).json() == {"page": "demo/web2"}
    assert client.post(f"{URL}/web/clone", json={"label": "Web", "project": "other"}).json() == {"page": "other/web"}
    assert client.post(f"{URL}/web/clone", json={"label": "Web"}).status_code == 409
    assert client.post(f"{URL}/web/clone", json={"label": "W", "project": "missing"}).status_code == 404

  def test_its_export_is_the_application_alone_and_an_unknown_one_a_404(self, client, application):
    exported = client.get(f"{URL}/web/export").json()
    assert (exported["kind"], exported["application"]["name"]) == ("application", "web")
    assert client.get(f"{URL}/missing/export").status_code == 404


class TestAllContainers:
  @pytest.mark.parametrize("action, request_name", [("deploy", "request_deploy_all"), ("stop", "request_stop_all")])
  def test_deploy_and_stop_ask_for_each_container_and_answer_the_tasks(self, client, application, manager, action,
                                                                       request_name):
    manager.answers[request_name] = ["t1", "t2"]
    assert client.post(f"{URL}/web/{action}").json() == {"task_ids": ["t1", "t2"]}
    assert manager.called(request_name) == [((application.id,), {})]

  def test_an_unknown_application_is_a_404_and_asks_for_nothing(self, client, project, manager):
    assert client.post(f"{URL}/missing/deploy").status_code == 404
    assert manager.calls == []


class TestMetricsAndLogs:
  def test_the_graphs_are_the_managers_for_the_period_asked(self, client, manager):
    manager.answers["application_graphs"] = []
    assert client.get(f"{URL}/web/metrics", params={"period": "24h"}).json() == []
    assert manager.called("application_graphs") == [(("demo", "web", "24h"), {})]

  def test_a_period_that_is_not_one_is_refused(self, client, manager):
    assert client.get(f"{URL}/web/metrics", params={"period": "2h"}).status_code == 422
    assert manager.calls == []

  def test_the_logs_are_the_applications_own_lines_filtered_as_asked(self, client, application):
    lines("demo-web", [("w1", "Started"), ("w2", "started again"), ("w2", "stopped")])
    lines("demo-other", [("w2", "started elsewhere")])
    response = client.get(f"{URL}/web/logs", params={"hostname": "w2", "search": "START", "limit": 5})
    assert ([row["message"] for row in response.json()["lines"]], response.json()["more"]) == (["started again"], False)

  @pytest.mark.parametrize("params", [{"from_ts": "yesterday"}, {"limit": 0}, {"limit": config.LIST_MAX_ROWS + 1}])
  def test_a_time_that_is_not_one_or_a_limit_out_of_bounds_is_refused(self, client, application, params):
    assert client.get(f"{URL}/web/logs", params=params).status_code == 422

  def test_an_unknown_application_has_no_logs(self, client, project):
    assert client.get(f"{URL}/missing/logs").status_code == 404


class TestContainers:
  def test_a_container_is_placed_on_a_worker_and_answered_with_its_payload(self, client, application, worker, manager):
    manager.answers["container_payloads"] = lambda containers: [{"id": container.id} for container in containers]
    response = client.post(f"{URL}/web/containers/", json={"worker": "w1"})
    container = Container.get(Container.application == application.id)
    assert (response.json(), container.worker_id) == ({"id": container.id}, "w1")

  def test_an_unknown_worker_is_a_404_and_a_second_on_one_worker_a_409(self, client, application, worker, manager):
    assert client.post(f"{URL}/web/containers/", json={"worker": "w9"}).status_code == 404
    manager.answers["container_payloads"] = lambda containers: [{}]
    client.post(f"{URL}/web/containers/", json={"worker": "w1"})
    assert client.post(f"{URL}/web/containers/", json={"worker": "w1"}).status_code == 409
    assert Container.select().count() == 1

  @pytest.mark.parametrize("path, request_name, arguments", [
      ("deploy", "request_deploy", ()), ("stop", "request_stop", ())])
  def test_a_request_on_one_container_answers_its_task(self, client, application, worker, manager, path, request_name,
                                                       arguments):
    container = Container.create(application=application, worker=worker)
    manager.answers[request_name] = "t1"
    assert client.post(f"{URL}/web/containers/{container.id}/{path}").json() == {"task_id": "t1"}
    assert manager.called(request_name) == [((container.id, *arguments), {})]

  def test_acknowledgement_requires_the_container_and_restore_shown(self, client, application, worker, manager):
    container = Container.create(application=application, worker=worker)
    path = f"{URL}/web/containers/{container.id}/acknowledge-restore"
    for body in ({}, {"incident": ""}, {"incident": None}):
      assert client.post(path, json=body).status_code == 422
    Application.create(project=application.project, name="api", label="Api")
    assert client.post(path.replace("/web/", "/api/"), json={"incident": "r1"}).status_code == 404
    assert client.post(path, json={"incident": "r1"}).json() == {"task_id": "task-1"}
    assert manager.called("request_acknowledge_restore") == [((container.id, "r1"), {})]

  @pytest.mark.parametrize("query, force", [({}, False), ({"force": "true"}, True)])
  def test_a_delete_answers_its_task_and_force_reaches_it(self, client, application, worker, manager, query, force):
    container = Container.create(application=application, worker=worker)
    assert client.delete(f"{URL}/web/containers/{container.id}", params=query).json() == {"task_id": "task-1"}
    assert manager.called("request_delete") == [((container.id, force), {})]

  @pytest.mark.parametrize("method, path", [("post", "deploy"), ("post", "stop"), ("post", "cancel/deploy"), ("delete", ""), ("get", "events")])
  def test_a_container_of_another_application_or_none_is_a_404_and_asks_for_nothing(
          self, client, application, worker, manager, method, path):
    other = Application.create(project=application.project, name="api", label="Api")
    elsewhere = Container.create(application=other, worker=Worker.create(hostname="w2", subdomain="blue"))
    for container in (elsewhere.id, "c0000000000000000"):
      response = client.request(method.upper(), f"{URL}/web/containers/{container}/{path}".rstrip("/"))
      assert response.status_code == 404
    assert manager.calls == []

  def test_container_events_are_the_managers_reading_after_an_event_and_validate_limit(self, client, manager, application, worker):
    container = Container.create(application=application, worker=worker)
    manager.answers["container_events"] = [{"action": "deploy", "transition": "succeeded", "task": None}]
    response = client.get(f"{URL}/web/containers/{container.id}/events", params={"limit": 1})
    assert response.status_code == 200
    assert response.json() == [{"action": "deploy", "transition": "succeeded", "task": None}]
    client.get(f"{URL}/web/containers/{container.id}/events", params={"after_id": 7})
    assert manager.called("container_events") == [((container.id, 1, 0), {}), ((container.id, config.LIST_MAX_ROWS, 7), {})]
    assert client.get(f"{URL}/web/containers/{container.id}/events", params={"limit": 0}).status_code == 422
    assert client.get(f"{URL}/web/containers/{container.id}/events",
                      params={"limit": config.LIST_MAX_ROWS + 1}).status_code == 422


def test_the_deletion_of_a_kept_volume_answers_the_tasks_it_asked_for(client, application, manager):
  manager.answers["request_kept_volume_deletion"] = ["t1", "t2"]
  assert client.delete("/api/projects/demo/applications/web/kept-volumes/v1?container=c1&container=c2").json() == {"task_ids": ["t1", "t2"]}
  assert manager.called("request_kept_volume_deletion") == [((application.id, "v1", ["c1", "c2"]), {})]
  assert client.delete("/api/projects/demo/applications/missing/kept-volumes/v1?container=c1").status_code == 404


def test_a_volume_added_back_is_answered_with_its_payload(client, application, manager):
  volume = Volume.create(application=application, name="data", path="/data")
  manager.answers["add_back_volume"] = volume
  body = {"name": "data", "path": "/data"}
  response = client.post(f"/api/projects/demo/applications/web/kept-volumes/{volume.id}", json=body)
  assert response.json()["id"] == volume.id
  assert manager.called("add_back_volume") == [((application.id, volume.id, body), {})]


def test_adding_a_volume_back_and_deleting_it_run_on_the_event_loop_without_an_await():
  """So that neither slips in between the other's check and its effect."""
  for route in (applications.add_back_volume, applications.delete_kept_volume):
    assert inspect.iscoroutinefunction(route)
    assert not any(isinstance(node, ast.Await) for node in ast.walk(ast.parse(inspect.getsource(route))))
