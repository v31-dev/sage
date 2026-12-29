"""A change while the database can't be written says so, whatever it changes."""
import pytest
from fastapi.testclient import TestClient

from services.db.models import Project

URL = "/api/projects/"


@pytest.fixture
def lenient(manager, thread_connections):
  """A client that returns a 500 for a handler that fails, instead of raising it."""
  from api import app
  return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def read_only(db):
  # For the connections of the routes' threads.
  db.pragma("query_only", 1, permanent=True)


def test_a_change_is_a_503_that_says_why_with_a_line_in_the_log(lenient, read_only, caplog):
  response = lenient.post(URL, json={"label": "Demo"})
  assert (response.status_code, response.json()) == (503, {"detail": "Sage can't write to its database: it is read-only."})
  assert "POST /api/projects/: Sage can't write to its database: it is read-only." in caplog.messages


def test_reading_still_works(lenient, db, read_only):
  assert lenient.get(URL).status_code == 200


def test_another_database_error_stays_a_500(lenient, db):
  db.drop_tables([Project], safe=False)
  assert lenient.post(URL, json={"label": "Demo"}).status_code == 500
