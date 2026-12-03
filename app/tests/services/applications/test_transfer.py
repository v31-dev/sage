import json

import pytest

import config
from services.applications.transfer import application_export, project_export
from services.db.models import Application, Container, Domain, Project, Volume, Worker

SECRETS = ("p-secret", "a-secret", "arg-secret", "token-secret")


@pytest.fixture
def shop(db):
  project = Project.create(name="shop", label="Shop", description="The shop", env="# shared\nDB_PASSWORD=p-secret")
  api = Application.create(project=project, name="api", label="Renamed", type="git", image=None,
                           repo="https://github.com/user/api.git#main", path="build/Dockerfile",
                           env="A=a-secret # note\n\nB=", args="VERSION=arg-secret",
                           build_secrets="GIT_AUTH_TOKEN=token-secret", command="serve --port 80",
                           response_headers={"X-App": "v1"})
  web = Application.create(project=project, name="web", label="Web", image="nginx:1.27")
  Volume.create(application=api, name="uploads", path="/uploads")
  Volume.create(application=api, name="db", path="/var/lib/db", backup_schedule={"every": "day", "hour": 3, "minute": 0},
                backup_command="pg_dump -U \"$POSTGRES_USER\"", restore_command="psql")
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
      "volumes": [
          {"name": "db", "path": "/var/lib/db", "backup_schedule": {"every": "day", "hour": 3, "minute": 0},
           "backup_command": "pg_dump -U \"$POSTGRES_USER\"", "restore_command": "psql"},
          {"name": "uploads", "path": "/uploads", "backup_schedule": None, "backup_command": None,
           "restore_command": None},
      ]}
  assert not any(secret in json.dumps(exported) for secret in SECRETS)


def test_a_project_exports_only_its_applications_named(shop):
  assert [application["name"] for application in project_export("shop", ["web"])["project"]["applications"]] == ["web"]
  assert [application["name"] for application in project_export("shop", ["web", "web"])["project"]["applications"]] == ["web"]


def test_an_export_carries_no_containers_or_domains(shop):
  web = project_export("shop", ["web"])["project"]["applications"][0]
  assert set(web) == {"name", "label", "description", "type", "image", "repo", "path", "env", "args", "build_secrets",
                      "command", "response_headers", "volumes"}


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
