import pytest
from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.routing import Mount

from api import SpaStaticFiles


@pytest.fixture
def ui(tmp_path):
  (tmp_path / "index.html").write_text("<!doctype html><title>sage</title>")
  (tmp_path / "assets").mkdir()
  (tmp_path / "assets" / "index-abc123.js").write_text("export {}")
  return TestClient(Starlette(routes=[Mount("/", SpaStaticFiles(directory=tmp_path, html=False))]))


class TestTheUI:
  def test_a_built_file_is_served_and_cached_for_good(self, ui):
    response = ui.get("/assets/index-abc123.js")
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "public, max-age=31536000, immutable"

  def test_a_built_file_from_an_earlier_release_is_not_found_not_the_page(self, ui):
    response = ui.get("/assets/index-old999.js")
    assert response.status_code == 404
    assert "<title>sage</title>" not in response.text

  @pytest.mark.parametrize("path", ["/", "/index.html", "/applications/demo/web", "/workers/w1/metrics"])
  def test_the_page_is_served_for_every_address_and_checked_on_every_load(self, ui, path):
    response = ui.get(path)
    assert response.status_code == 200
    assert "<title>sage</title>" in response.text
    assert response.headers["Cache-Control"] == "no-cache"

  @pytest.mark.parametrize("path", ["/api", "/api/nothing-here"])
  def test_an_api_address_is_never_the_page(self, ui, path):
    assert ui.get(path).status_code == 404
