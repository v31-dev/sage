from datetime import datetime

from services.builds.payload import registry_active_builds, registry_images
from services.db.models import Application, Build, Project

AT = datetime(2026, 1, 2, 3, 4, 5)
DEMO = Project(name="demo", label="Demo")
WEB = Application(id=1, project=DEMO, name="web", label="Web", repo="https://github.com/user/web.git")
API = Application(id=2, project=DEMO, name="api", label="Api", repo=None)


def succeeded(task_id, application, digest):
  return Build(task_id=task_id, application=application, worker="w1", status="succeeded", sha="a" * 40, digest=digest,
               finished_at=AT)


def images(stored, applied=(), limit=10):
  return [(image["task_id"], image["application"]["name"], image["deployed_on"]) for image in registry_images(stored, applied, limit)]


class TestImages:
  def test_each_image_is_its_newest_build_of_an_application_and_digest_in_the_order_given(self):
    stored = [succeeded("b3", WEB, "sha256:x"), succeeded("b2", API, "sha256:x"), succeeded("b1", WEB, "sha256:x"),
              succeeded("b0", WEB, "sha256:y")]
    assert images(stored) == [("b3", "web", []), ("b2", "api", []), ("b0", "web", [])]

  def test_an_image_is_deployed_where_a_container_runs_any_build_of_it_each_worker_once(self):
    stored = [succeeded("b2", WEB, "sha256:x"), succeeded("b1", WEB, "sha256:x"), succeeded("b0", WEB, "sha256:y")]
    applied = [("w1", "b1"), ("w2", "b2"), ("w2", "b1"), ("w3", "gone")]
    assert images(stored, applied) == [("b2", "web", ["w1", "w2"]), ("b0", "web", [])]

  def test_at_most_the_limit_is_listed(self):
    stored = [succeeded(f"b{n}", WEB, f"sha256:{n}") for n in range(3)]
    assert [task_id for task_id, *_ in images(stored, limit=2)] == ["b0", "b1"]


class TestActiveBuilds:
  def test_each_has_its_rows_commit_once_started_and_its_application_and_one_of_an_application_gone_is_left_out(self):
    active = [{"task_id": task_id, "status": status, "application_id": application_id, "worker": "w1", "queued_at": AT,
               "started_at": None, "deploys": []}
              for task_id, status, application_id in (("b1", "running", 1), ("b2", "queued", 2), ("b3", "queued", 9))]
    listed = registry_active_builds(
        active,
        {"b1": Build(task_id="b1", ref="main", sha="a" * 40, repo="https://github.com/user/web.git")},
        {1: WEB, 2: API},
    )
    assert [(build["task_id"], build["sha"], build["application"]["name"]) for build in listed] == [
        ("b1", "a" * 40, "web"), ("b2", None, "api")]
    assert listed[0]["commit_url"] == f"https://github.com/user/web/commit/{'a' * 40}"

  def test_a_build_without_a_stored_repo_omits_its_commit_link(self):
    [image] = registry_images([succeeded("b1", WEB, "sha256:x")], (), 10)
    assert image["commit_url"] is None
