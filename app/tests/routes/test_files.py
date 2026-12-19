import pytest
from fastapi.encoders import jsonable_encoder

from services.applications.payload import file_payload
from services.db.models import Application, File, Volume

URL = "/api/projects/demo/applications/web/files"


@pytest.fixture
def file(application):
  return File.create(application=application, path="/etc/app.conf", content="a")


def test_a_file_is_created_for_the_application_and_answered_with_its_payload(client, application):
  response = client.post(f"{URL}/", json={"path": "/etc/app.conf", "content": "port ${app.PORT}\n"})
  file = File.get(File.application == application.id)
  assert response.json() == jsonable_encoder(file_payload(file))
  assert (file.path, file.content) == ("/etc/app.conf", "port ${app.PORT}\n")
  assert client.post(f"{URL}/", json={"path": "/empty"}).json()["content"] == ""


def test_what_the_command_refuses_is_its_status(client, file, application):
  Volume.create(application=application, name="data", path="/data")
  assert client.post("/api/projects/demo/applications/missing/files/", json={"path": "/x"}).status_code == 404
  assert client.post(f"{URL}/", json={"path": "/etc/app.conf"}).status_code == 409
  assert client.post(f"{URL}/", json={"path": "etc/x"}).status_code == 400
  assert client.post(f"{URL}/", json={"path": "/data"}).status_code == 400
  assert File.select().count() == 1


def test_an_edit_is_written_and_answered_with_its_payload(client, file):
  response = client.put(f"{URL}/{file.id}", json={"content": "b\n"})
  assert response.json()["content"] == File.get_by_id(file.id).content == "b\n"


def test_a_file_of_another_application_or_none_is_a_404(client, file):
  other = File.create(application=Application.create(project=file.application.project, name="api", label="Api"),
                      path="/etc/app.conf", content="a")
  assert client.put(f"{URL}/{other.id}", json={"content": "b"}).status_code == 404
  assert client.delete(f"{URL}/missing").status_code == 404
  assert File.get_by_id(other.id).content == "a"


def test_a_delete_answers_with_no_content(client, file):
  assert client.delete(f"{URL}/{file.id}").status_code == 204
  assert not File.select().exists()
