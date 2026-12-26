import pytest
from fastapi.encoders import jsonable_encoder

from services.applications.payload import project_payload
from services.db.models import Application, Project

URL = "/api/projects"


class TestList:
  def test_it_is_the_managers_pages_of_every_project(self, client, manager):
    manager.answers["project_pages"] = [{"name": "demo", "applications": []}]
    assert client.get(f"{URL}/").json() == [{"name": "demo", "applications": []}]
    assert manager.called("project_pages") == [((), {})]


class TestCreate:
  def test_a_project_is_named_from_its_label_and_answered_with_its_payload(self, client, db):
    response = client.post(f"{URL}/", json={"label": "My Project", "description": "Notes", "env": "A=1"})
    assert response.status_code == 200
    assert response.json() == jsonable_encoder(project_payload(Project.get_by_id("myproject")))
    assert (response.json()["description"], response.json()["env"]) == ("Notes", None)

  def test_a_name_already_taken_is_a_409_and_a_label_that_gives_none_a_400(self, client, project):
    assert client.post(f"{URL}/", json={"label": "Demo!"}).status_code == 409
    assert client.post(f"{URL}/", json={"label": "123"}).status_code == 400
    assert Project.select().count() == 1


class TestPage:
  def test_it_is_the_managers_page_of_the_project(self, client, manager):
    manager.answers["project_page"] = {"name": "demo", "applications": []}
    assert client.get(f"{URL}/demo").json() == {"name": "demo", "applications": []}
    assert manager.called("project_page") == [(("demo",), {})]


class TestEdit:
  def test_an_edit_is_written_and_answered_with_the_payload(self, client, project):
    response = client.put(f"{URL}/demo", json={"label": "Renamed"})
    assert (response.status_code, response.json()["name"], response.json()["label"]) == (200, "demo", "Renamed")
    assert Project.get_by_id("demo").label == "Renamed"

  def test_a_field_the_project_does_not_own_is_refused_and_nothing_written(self, client, project):
    response = client.put(f"{URL}/demo", json={"label": "Renamed", "name": "other"})
    assert (response.status_code, response.json()) == (400, {"detail": "Unknown fields: name."})
    assert Project.get_by_id("demo").label == "Demo"

  def test_an_unknown_project_is_a_404_and_a_name_none_can_have_a_400(self, client, db):
    assert client.put(f"{URL}/missing", json={"label": "X"}).status_code == 404
    assert client.put(f"{URL}/NotValid", json={"label": "X"}).status_code == 400


class TestDelete:
  def test_an_empty_project_is_deleted_with_no_content(self, client, project):
    response = client.delete(f"{URL}/demo")
    assert (response.status_code, response.content) == (204, b"")
    assert Project.select().count() == 0

  def test_a_project_with_applications_is_refused_and_stays(self, client, application):
    assert client.delete(f"{URL}/demo").status_code == 409
    assert Project.select().count() == 1


class TestExport:
  def test_the_applications_named_in_the_query_are_exported_or_all_when_none_is(self, client, application):
    Application.create(project=application.project, name="api", label="Api")

    def names(response):
      return [item["name"] for item in response.json()["project"]["applications"]]
    assert names(client.get(f"{URL}/demo/export")) == ["api", "web"]
    assert names(client.get(f"{URL}/demo/export?applications=web")) == ["web"]
    assert names(client.get(f"{URL}/demo/export?applications=web&applications=api")) == ["api", "web"]

  def test_an_unknown_project_or_application_is_a_404(self, client, application):
    assert client.get(f"{URL}/missing/export").status_code == 404
    assert client.get(f"{URL}/demo/export?applications=missing").status_code == 404


class TestImport:
  def test_an_export_comes_back_as_a_new_project_answered_with_its_payload(self, client, application):
    exported = client.get(f"{URL}/demo/export").json()
    response = client.post(f"{URL}/import", json={"label": "Demo Copy", "file": exported})
    assert (response.status_code, response.json()["name"], response.json()["application_count"]) == (200, "democopy", 1)

  def test_a_refused_file_is_a_400_and_a_name_taken_a_409(self, client, application):
    exported = client.get(f"{URL}/demo/export").json()
    assert client.post(f"{URL}/import", json={"label": "Copy", "file": {"kind": "project"}}).status_code == 400
    assert client.post(f"{URL}/import", json={"label": "Demo", "file": exported}).status_code == 409


class TestClone:
  @pytest.mark.parametrize("selection", [{}, {"applications": []}])
  def test_omitted_or_empty_selection_clones_every_application(self, client, application, selection):
    Application.create(project=application.project, name="api", label="Api")
    response = client.post(f"{URL}/demo/clone", json={"label": "Copy", **selection})
    assert response.status_code == 200
    assert {app.name for app in Project.get_by_id("copy").applications} == {"web", "api"}

  @pytest.mark.parametrize("selection", [False, 0, {}, "", None, [False]])
  def test_an_invalid_selection_does_not_clone_the_project(self, client, application, selection):
    response = client.post(f"{URL}/demo/clone", json={"label": "Copy", "applications": selection})
    assert response.status_code == 400
    assert Project.select().count() == 1 and Application.select().count() == 1

  def test_a_copy_is_answered_with_its_payload_and_a_name_taken_is_a_409(self, client, application):
    response = client.post(f"{URL}/demo/clone", json={"label": "Demo Copy", "applications": ["web"]})
    assert (response.status_code, response.json()["name"], response.json()["application_count"]) == (200, "democopy", 1)
    assert client.post(f"{URL}/demo/clone", json={"label": "Demo"}).status_code == 409
    assert client.post(f"{URL}/missing/clone", json={"label": "Other"}).status_code == 404


def test_an_edit_of_the_global_env_is_saved_and_told_to_the_manager(client, db, manager):
  assert client.put("/api/env/", json={"env": "A=1"}).json()["env"] == "A=1"
  assert client.put("/api/env/", json={"env": "A=1"}).json()["env"] == "A=1"
  assert manager.called("env_edited") == [((), {})]


def test_an_edit_of_a_projects_env_tells_the_manager(client, application, manager):
  assert client.put(f"{URL}/demo", json={"env": "P=1"}).status_code == 200
  assert manager.called("env_edited") == [(("demo",), {})]
