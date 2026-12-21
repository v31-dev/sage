import json
import re

import pytest

import config
from services.applications.transfer import application_export, project_export, read_file
from services.db.models import Application, Container, Domain, File, Project, Volume, Worker

SECRETS = ("p-secret", "a-secret", "arg-secret", "token-secret")


CHECK = {"mode": "custom", "command": "curl -f localhost/health", "interval": 10, "timeout": 5, "retries": 2,
         "start_period": 30}


@pytest.fixture
def shop(db):
  project = Project.create(name="shop", label="Shop", description="The shop", env="# shared\nDB_PASSWORD=p-secret")
  api = Application.create(project=project, name="api", label="Renamed", type="git", image=None,
                           repo="https://github.com/user/api.git#main", path="build/Dockerfile",
                           env="A=a-secret # note\n\nB=", args="VERSION=arg-secret",
                           build_secrets="GIT_AUTH_TOKEN=token-secret", command="serve --port 80",
                           response_headers={"X-App": "v1"}, health_check=CHECK, memory_limit_mb=512, cpu_limit=0.5)
  web = Application.create(project=project, name="web", label="Web", image="nginx:1.27")
  Volume.create(application=api, name="uploads", path="/uploads")
  Volume.create(application=api, name="db", path="/var/lib/db", backup_schedule={"every": "day", "hour": 3, "minute": 0},
                backup_command="pg_dump -U \"$POSTGRES_USER\"", restore_command="psql")
  File.create(application=api, path="/etc/nginx/nginx.conf", content="user ${app.USER};\n  listen 80;\n")
  File.create(application=api, path="/etc/app.pem", content="-----BEGIN-----\n")
  container = Container.create(application=web, worker=Worker.create(hostname="w1", subdomain="red"))
  Domain.create(name="shop", type="public", port=80, container=container)
  return project


def test_a_project_exports_its_configuration_and_its_applications_with_keys_and_no_values(shop):
  exported = project_export("shop", [])
  assert {key: exported[key] for key in ("sage", "kind")} == {"sage": config.VERSION, "kind": "project"}
  project = exported["project"]
  assert {key: project[key] for key in ("name", "label", "description", "env")} == {
      "name": "shop", "label": "Shop", "description": "The shop", "env": "# shared\nDB_PASSWORD="}
  assert [application["name"] for application in project["applications"]] == ["api", "web"]
  assert project["applications"][0] == {
      "name": "api", "label": "Renamed", "description": None, "type": "git", "image": None,
      "repo": "https://github.com/user/api.git#main", "path": "build/Dockerfile", "env": "A=\n\nB=", "args": "VERSION=",
      "build_secrets": "GIT_AUTH_TOKEN=", "command": "serve --port 80", "response_headers": {"X-App": "v1"},
      "health_check": CHECK, "memory_limit_mb": 512, "cpu_limit": 0.5, "volumes": [
          {"name": "db", "path": "/var/lib/db", "backup_schedule": {"every": "day", "hour": 3, "minute": 0},
           "backup_command": "pg_dump -U \"$POSTGRES_USER\"", "restore_command": "psql"},
          {"name": "uploads", "path": "/uploads", "backup_schedule": None, "backup_command": None,
           "restore_command": None},
      ], "files": [
          {"path": "/etc/app.pem", "content": "-----BEGIN-----\n"},
          {"path": "/etc/nginx/nginx.conf", "content": "user ${app.USER};\n  listen 80;\n"},
      ]}
  assert not any(secret in json.dumps(exported) for secret in SECRETS)


def test_a_project_exports_only_its_applications_named(shop):
  assert [application["name"] for application in project_export("shop", ["web"])["project"]["applications"]] == ["web"]
  assert [application["name"] for application in project_export("shop", ["web", "web"])["project"]["applications"]] == ["web"]


def test_an_export_carries_no_containers_or_domains(shop):
  web = project_export("shop", ["web"])["project"]["applications"][0]
  assert set(web) == {"name", "label", "description", "type", "image", "repo", "path", "env", "args", "build_secrets",
                      "command", "response_headers", "health_check", "memory_limit_mb", "cpu_limit", "volumes", "files"}


@pytest.mark.parametrize("project, applications", [("missing", []), ("shop", ["web", "missing"])])
def test_a_project_or_application_that_isnt_there_is_not_found(shop, project, applications):
  with pytest.raises(LookupError):
    project_export(project, applications)


def test_an_application_exports_alone_in_the_same_shape(shop):
  exported = application_export("shop", "api")
  assert exported["kind"] == "application"
  assert exported["application"] == project_export("shop", ["api"])["project"]["applications"][0]
  assert not any(secret in json.dumps(exported) for secret in SECRETS)
  with pytest.raises(LookupError):
    application_export("shop", "missing")


def file_of(kind="project", **changes):
  application = {"name": "web", "label": "Web", "description": None, "type": "docker", "image": "nginx", "repo": None,
                 "path": "Dockerfile", "env": None, "args": None, "build_secrets": None, "command": None,
                 "response_headers": None, "health_check": None, "memory_limit_mb": None, "cpu_limit": None,
                 "volumes": [{"name": "data", "path": "/data", "backup_schedule": None, "backup_command": None,
                              "restore_command": None}],
                 "files": [{"path": "/etc/app.conf", "content": "a\n"}]}
  if kind == "application":
    return {"sage": "0.2.1", "kind": kind, "application": application, **changes}
  return {"sage": "0.2.1", "kind": kind, "project": {"name": "shop", "label": "Shop", "description": None, "env": None,
                                                     "applications": [application]}, **changes}


class TestReadFile:
  def test_an_export_reads_back_as_its_project_or_application(self, shop):
    assert read_file(project_export("shop", []), "project") == project_export("shop", [])["project"]
    assert read_file(application_export("shop", "api"), "application") == application_export("shop", "api")["application"]

  @pytest.mark.parametrize("data", [None, [], "text", {}, {"kind": "volume"}, {"kind": []}, {"kind": {}}, {"kind": 1}])
  def test_what_isnt_an_export_is_refused(self, data):
    with pytest.raises(ValueError, match="The file isn't a Sage export."):
      read_file(data, "project")

  def test_a_file_of_the_other_kind_is_refused(self):
    with pytest.raises(ValueError, match="This file holds an application, not a project."):
      read_file(file_of("application"), "project")
    with pytest.raises(ValueError, match="This file holds a project, not an application."):
      read_file(file_of("project"), "application")

  def test_a_file_with_more_at_its_top_is_refused(self):
    with pytest.raises(ValueError, match="The file must hold only sage, kind and project."):
      read_file(file_of(format=1), "project")

  @pytest.mark.parametrize("change, refusal", [
      (lambda f: f["project"].update(extra=1), "The project in the file has unknown fields: extra."),
      (lambda f: f["project"].pop("label"), "The project in the file is missing fields: label."),
      (lambda f: f["project"]["applications"][0].pop("type"), "An application in the file is missing fields: type."),
      (lambda f: f["project"].update(applications={}), "The project in the file has fields of the wrong type: applications."),
      (lambda f: f.update(project=[]), "The project in the file must be an object."),
      (lambda f: f["project"]["applications"][0].update(port=80), "An application in the file has unknown fields: port."),
      (lambda f: f["project"]["applications"][0].update(path=None), "An application in the file has fields of the wrong type: path."),
      (lambda f: f["project"]["applications"].append("web"), "An application in the file must be an object."),
      (lambda f: f["project"]["applications"][0]["volumes"][0].pop("path"),
       "A volume of application 'web' in the file is missing fields: path."),
      (lambda f: f["project"]["applications"][0]["volumes"][0].update(backup_schedule="daily"),
       "A volume of application 'web' in the file has fields of the wrong type: backup_schedule."),
  ])
  def test_a_level_that_isnt_its_shape_is_refused_by_name(self, change, refusal):
    data = file_of()
    change(data)
    with pytest.raises(ValueError, match=re.escape(refusal)):
      read_file(data, "project")

  def test_a_field_an_older_release_didnt_write_reads_as_null(self):
    data = file_of()
    data["project"].pop("env")
    application = data["project"]["applications"][0]
    for name in ("description", "env", "args", "build_secrets", "command", "response_headers", "health_check",
                 "memory_limit_mb", "cpu_limit"):
      application.pop(name)
    application["volumes"][0].pop("backup_schedule")
    application.pop("files")
    expected = file_of()["project"]
    expected["applications"][0]["files"] = None

    assert read_file(data, "project") == expected

  def test_an_application_file_is_checked_to_its_files(self):
    data = file_of("application")
    data["application"]["files"][0]["mode"] = 1
    with pytest.raises(ValueError, match="A file of application 'web' in the file has unknown fields: mode."):
      read_file(data, "application")
    data["application"]["files"][0] = {"path": "/etc/app.conf"}
    with pytest.raises(ValueError, match="A file of application 'web' in the file is missing fields: content."):
      read_file(data, "application")
    data["application"]["files"][0] = {"path": "/etc/app.conf", "content": None}
    with pytest.raises(ValueError, match="has fields of the wrong type: content."):
      read_file(data, "application")

  def test_an_application_file_is_checked_to_its_volumes(self):
    data = file_of("application")
    data["application"]["volumes"][0]["size"] = 1
    with pytest.raises(ValueError, match="A volume of application 'web' in the file has unknown fields: size."):
      read_file(data, "application")
