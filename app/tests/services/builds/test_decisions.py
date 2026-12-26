import dataclasses
from datetime import datetime, timedelta

import pytest

from services.applications.deploy_input import DeployConfig
from services.applications.rules import validate_repo
from services.builds.decisions import (build_context, build_failure, build_hash, build_outcome, build_tag, build_worker, commit_url, manifest_answer,
                                       parse_catalog, parse_digests, parse_repo, parse_tags, pushed_digest, resolved_sha, unused_digests,
                                       used_digests, vanished)

SHA = "a" * 40
DIGEST = "sha256:" + "ab" * 32
GIT = DeployConfig(
    qualified_name="shop-api", type="git", image=None, repo="https://github.com/user/api.git#main",
    path="Dockerfile", env=(("TOKEN", "abc"),), args=(("VERSION", "1.2"),), build_secrets=(("NPM_TOKEN", "abc"),),
    command="run", volumes=())


@pytest.mark.parametrize("repo, expected", [
    ("https://github.com/user/api.git", ("https://github.com/user/api.git", "", "")),
    ("https://github.com/user/api.git#main", ("https://github.com/user/api.git", "main", "")),
    ("https://github.com/user/api.git#v1.2:services/api", ("https://github.com/user/api.git", "v1.2", "services/api")),
    ("https://github.com/user/api.git:services/api", ("https://github.com/user/api.git", "", "services/api")),
])
def test_a_repository_is_its_url_its_ref_and_its_folder(repo, expected):
  assert validate_repo(repo) == repo
  assert parse_repo(repo) == expected
  url, _, folder = expected
  assert build_context(url, SHA, folder) == (f"{url}#{SHA}:{folder}" if folder else f"{url}#{SHA}")
  assert commit_url(repo, SHA) == f"https://github.com/user/api/commit/{SHA}"


@pytest.mark.parametrize("repo, sha, expected", [
    ("https://github.com/user/api.git#main:sub", SHA, f"https://github.com/user/api/commit/{SHA}"),
    ("https://gitlab.com/user/api.git#main", SHA, f"https://gitlab.com/user/api/-/commit/{SHA}"),
    ("https://bitbucket.org/user/api.git", SHA, f"https://bitbucket.org/user/api/commits/{SHA}"),
    ("https://codeberg.org/user/api.git", SHA, f"https://codeberg.org/user/api/commit/{SHA}"),
    ("https://git.example.test/user/api.git", SHA, None),
    ("https://github.com/user/api.git", None, None),
    (None, SHA, None),
])
def test_a_commit_links_to_known_git_hosts_only(repo, sha, expected):
  assert commit_url(repo, sha) == expected


def test_the_build_hash_follows_what_the_build_takes_and_nothing_else():
  before = build_hash(GIT)
  for changed in (dict(repo="https://github.com/user/api.git#dev"), dict(path="other/Dockerfile"), dict(args=(("VERSION", "2"),)),
                  dict(build_secrets=(("NPM_TOKEN", "other"),))):
    assert build_hash(dataclasses.replace(GIT, **changed)) != before, changed
  for kept in (dict(env=(("OTHER", "1"),)), dict(command="other"), dict(memory_limit_mb=64), dict(qualified_name="x-y"),
               dict(emergency_mode=True), dict(build_secrets=(("NPM_TOKEN", "abc"), ("GIT_AUTH_TOKEN", "rotated"))),
               dict(docker_auth_config="{}")):
    assert build_hash(dataclasses.replace(GIT, **kept)) == before, kept


def test_the_build_hash_holds_no_secret_in_the_clear():
  assert "abc" not in build_hash(GIT) and len(build_hash(GIT)) == 64


def test_the_tag_and_the_context_name_the_commit():
  assert build_tag(7, SHA, "f" * 64) == f"7:{SHA}-{'f' * 64}"
  assert build_context("https://h/u/r.git", SHA, "") == f"https://h/u/r.git#{SHA}"
  assert build_context("https://h/u/r.git", SHA, "api") == f"https://h/u/r.git#{SHA}:api"


LISTING = [f"{'1' * 40}\trefs/heads/v1", f"{'2' * 40}\trefs/tags/v1", f"{'3' * 40}\trefs/tags/v1^{{}}",
           f"{'4' * 40}\trefs/heads/main", f"{'5' * 40}\tHEAD"]


@pytest.mark.parametrize("ref, listing, expected", [
    ("v1", LISTING, "3" * 40), ("v1", LISTING[:2], "2" * 40), ("v1", LISTING[:1], "1" * 40), ("main", LISTING, "4" * 40),
    ("", LISTING, "5" * 40), (SHA, [], SHA)])
def test_a_ref_resolves_to_an_annotated_tags_commit_a_tag_a_branch_or_the_default_branch(ref, listing, expected):
  assert resolved_sha(ref, listing) == expected


@pytest.mark.parametrize("ref, message", [("gone", "no branch or tag gone"), ("", "no default branch")])
def test_a_ref_the_repository_lacks_is_an_error(ref, message):
  with pytest.raises(ValueError, match=message):
    resolved_sha(ref, ["garbage", f"{'4' * 40}\trefs/heads/main" if ref else "nothing"])


def test_a_registrys_answer_is_its_last_status_with_its_digest():
  assert manifest_answer(["HTTP/2 200", "content-type: application/vnd.oci.image.index.v1+json",
                          f"docker-content-digest: {DIGEST}", ""]) == (200, DIGEST)
  assert manifest_answer(["HTTP/1.1 404 Not Found", "Content-Type: application/json"]) == (404, None)
  assert manifest_answer(["HTTP/1.1 301 Moved", f"Docker-Content-Digest: {DIGEST}", "HTTP/2 404"]) == (404, None)
  assert manifest_answer([]) == (None, None)


def test_a_pushed_digest_is_the_last_one_its_metadata_names():
  lines = ["#9 pushing manifest", '  "containerimage.descriptor": {', f'    "digest": "sha256:{"00" * 32}",',
           f'  "containerimage.digest": "{DIGEST}",', '  "image.name": "r/1:x"']
  assert pushed_digest(lines) == DIGEST
  with pytest.raises(ValueError, match="did not say"):
    pushed_digest(lines[:3])


def test_only_a_registry_that_answers_and_a_404_prove_an_image_is_gone():
  manifests = {"b1": "https://r/v2/1/manifests/x", "b2": "https://r/v2/1/manifests/y", "b3": "https://r/v2/2/manifests/z"}
  answers = {"https://r/v2/": "200", "https://r/v2/1/manifests/x": "404", "https://r/v2/1/manifests/y": "200",
             "https://r/v2/2/manifests/z": "000"}
  assert vanished(answers, "https://r/v2/", manifests) == {"b1"}
  for probe in ("502", "000", None):
    assert vanished({**answers, "https://r/v2/": probe}, "https://r/v2/", manifests) == set()


@pytest.mark.parametrize("enabled, online, targets, load, expected", [
    (["a", "b", "c"], {"a", "b", "c"}, ["c"], {}, "c"),
    (["a", "b", "c"], {"a", "b", "c"}, ["b", "c"], {"b": 2, "c": 1}, "c"),
    (["a", "b", "c"], {"a", "b", "c"}, ["b", "c"], {}, "b"),
    (["a", "b", "c"], {"a", "b"}, ["c"], {"a": 1}, "b"),
    (["a", "b"], {"a", "b"}, ["x"], {}, "a"),
    (["b", "a"], {"a", "b"}, [], {"a": 3, "b": 3}, "a"),
    (["a", "b"], set(), ["a"], {}, None),
    ([], {"a"}, ["a"], {}, None),
])
def test_a_target_builds_when_it_is_an_online_build_worker_else_the_least_busy_online_one(enabled, online, targets, load, expected):
  assert build_worker(enabled, online, targets, load) == expected


def test_the_images_containers_use_are_those_they_name_by_digest():
  other = "sha256:" + "cd" * 32
  assert used_digests([f"registry.red.int.example.com/7:{SHA}-h@{DIGEST}", "traefik:v3.7.19", f"nginx:1.27@{other}", "",
                       "sha256:" + "ef" * 32]) == {DIGEST, other}


def test_a_catalog_names_only_the_repositories_a_build_could_have_pushed():
  assert parse_catalog('{"repositories": ["12", "7", "library/nginx", "x7"]}') == ["12", "7"]
  assert parse_catalog('{"repositories": null}') == parse_catalog("") == []


def test_each_repository_has_the_tags_a_build_could_have_pushed_and_none_when_its_registry_did_not_answer():
  lines = [f'7 {{"name": "7", "tags": ["{SHA}-ab12", "latest"]}}', '12 {"name": "12", "tags": null}', "9 ", "13 not json",
           'nginx {"tags": ["1"]}']
  assert parse_tags(lines) == {"7": [f"{SHA}-ab12"], "12": [], "9": [], "13": []}


def test_a_manifest_has_the_digest_its_registry_gave():
  assert parse_digests([f"https://r/v2/7/manifests/a {DIGEST}", "https://r/v2/7/manifests/b ", "https://r/v2/7/manifests/c x"]) == {
      "https://r/v2/7/manifests/a": DIGEST}


def test_an_image_is_deleted_once_no_container_uses_it_and_its_newest_build_is_past_retention_or_none_names_it():
  now, retention = datetime(2026, 12, 10), timedelta(days=14)
  old, young, used, unnamed = ("sha256:" + digit * 64 for digit in "1234")
  newest = {old: now - timedelta(days=15), young: now - timedelta(days=13), used: now - timedelta(days=30)}
  assert unused_digests([old, young, used, unnamed], {used}, newest, now, retention) == {old, unnamed}


@pytest.mark.parametrize("error, memory, said", [
    ('ERROR: failed to solve: process "/bin/sh -c npm ci" did not complete successfully: exit code: 137', 4096,
     "it ran out of memory on worker w1, which has 4096 MB, 3584 MB of it for its applications and their builds"),
    ("Error executing command on w1: exit code 137", None, "it ran out of memory on worker w1"),
    ("npm ci\nKilled", 256, "it ran out of memory on worker w1, which has 256 MB, 0 MB of it for its applications and their builds"),
    ("ERROR: failed to solve: exit code: 1370", 4096, "ERROR: failed to solve: exit code: 1370"),
    ("Command on w1 timed out after 1800s: build.sh", 4096, "Command on w1 timed out after 1800s: build.sh"),
], ids=["a step killed", "the build killed", "killed in its output", "another exit code", "a timeout"])
def test_a_build_that_ran_out_of_memory_says_so_and_any_other_failure_says_its_error(error, memory, said):
  assert build_failure(error, "w1", memory, 512) == said


@pytest.mark.parametrize("build, task, expected", [
    ("succeeded", "interrupted", "succeeded"),
    ("failed", "interrupted", "failed"),
    ("cancelled", "cancelled", "cancelled"),
    ("interrupted", None, "interrupted"),
    ("running", "interrupted", "interrupted"),
    (None, "interrupted", "interrupted"),
    ("running", "running", "interrupted"),
    ("running", None, "interrupted"),
    (None, "running", "interrupted"),
    (None, "queued", "interrupted"),
    (None, "failed", "failed"),
    (None, "cancelled", "cancelled"),
    (None, "completed", "gone"),
    (None, None, "gone"),
])
def test_how_a_build_ended_is_told_by_its_row_before_its_task(build, task, expected):
  assert build_outcome(build, task) == expected
