from services.applications.payload import application_payload, application_summary, project_payload
from services.db.models import Application, File, Project, Volume
from values.headers import APPLICATION_OWN_HEADERS, SECURITY_HEADERS


def container(headline):
  return {"view": {"headline": headline}}


def test_an_application_is_its_configuration_volumes_files_and_containers_with_how_many_are_active(application):
  volume = Volume.create(application=application, name="data", path="/data", backup_schedule={"every": "day", "hour": 3, "minute": 0})
  file = File.create(application=application, path="/etc/app.conf", content="port ${app.PORT}\n")
  containers = [container("active"), container("deploying"), container("active"), container("error")]
  application.container_count = len(containers)
  payload = application_payload(application, [volume], [file], containers)
  assert {key: payload[key] for key in ("name", "label", "type", "image", "project")} == {
      "name": "web", "label": "Web", "type": "docker", "image": "nginx", "project": {"name": "demo", "label": "Demo"}}
  assert [(item["id"], item["name"], item["path"], item["backup_schedule"]) for item in payload["volumes"]] == [
      (volume.id, "data", "/data", {"every": "day", "hour": 3, "minute": 0})]
  assert [(item["id"], item["path"], item["content"]) for item in payload["files"]] == [
      (file.id, "/etc/app.conf", "port ${app.PORT}\n")]
  assert (payload["containers"], payload["active_count"], payload["container_count"]) == (containers, 2, 4)
  assert "status" not in payload


def test_an_application_carries_the_default_response_headers_and_its_changes(application):
  application.response_headers = {"Content-Security-Policy": None, "X-App": "v1"}
  payload = application_payload(application, [], [], [])
  assert payload["response_headers"] == {"defaults": SECURITY_HEADERS, "changes": {"Content-Security-Policy": None, "X-App": "v1"},
                                         "own_allowed": list(APPLICATION_OWN_HEADERS)}
  application.response_headers = None
  assert application_payload(application, [], [], [])["response_headers"]["changes"] == {}


def test_an_application_without_containers_has_none_active(application):
  assert application_payload(application, [], [], [])["active_count"] == 0


def test_a_project_is_its_configuration_and_how_many_applications_it_has(db):
  payload = project_payload(Project.create(name="demo", label="Demo", env="A=1", application_count=2))
  assert {key: payload[key] for key in ("name", "label", "env", "application_count")} == {
      "name": "demo", "label": "Demo", "env": "A=1", "application_count": 2}


def test_an_applications_summary_has_what_it_runs_and_how_many_of_its_containers_are_active(application):
  assert "status" not in Application._meta.fields
  application.container_count = 5
  summary = application_summary(application, 3)
  assert {key: summary[key] for key in ("name", "label", "type", "image", "container_count", "active_count")} == {
      "name": "web", "label": "Web", "type": "docker", "image": "nginx", "container_count": 5, "active_count": 3}
  assert not {"env", "containers", "status"} & summary.keys()
