import base64
import dataclasses
import re
import shlex

import pytest

from services.applications.deploy_input import DeployConfig
from services.builds.rendering import (catalog_command, delete_command, digests_command, ls_remote_command, manifest_command, probe_command,
                                       registry_url, render_build, render_run_files, slice_path, tags_command)

GIT = DeployConfig(
    qualified_name="shop-api", type="git", image=None, repo="https://github.com/user/api.git#main",
    path="docker/Dockerfile", env="TOKEN=${TOKEN}", args='VERSION=${VERSION}\nQUOTED="x y"',
    build_secrets="NPM_TOKEN=${TOKEN}\nOTHER='s3cr3t'", command="", project_env="TOKEN=abc\nVERSION=1.2", volumes=())
IMAGE = "registry.red.int.example.test/7:" + "a" * 40 + "-" + "f" * 64


def test_a_build_has_a_private_file_for_each_build_secret_and_builds_and_pushes_in_the_applications_slice():
  assert [(file.path, file.content, file.mode) for file in render_run_files(GIT)] == [
      ("secrets/NPM_TOKEN", "abc", 0o600), ("secrets/OTHER", "s3cr3t", 0o600)]
  command, printed = render_build(GIT, "https://github.com/user/api.git#" + "a" * 40, IMAGE, "/opt/sage/tmp/build-1").split(" && ")
  assert shlex.split(command) == [
      "docker", "buildx", "build", "--progress", "plain", "--cgroup-parent", "/sage.slice/sage-apps.slice",
      "--file", "docker/Dockerfile", "--tag", IMAGE, "--push", "--metadata-file", "/opt/sage/tmp/build-1/metadata.json",
      "--build-arg", "VERSION=1.2", "--build-arg", "QUOTED=x y",
      "--secret", "id=NPM_TOKEN,src=/opt/sage/tmp/build-1/secrets/NPM_TOKEN",
      "--secret", "id=OTHER,src=/opt/sage/tmp/build-1/secrets/OTHER",
      "https://github.com/user/api.git#" + "a" * 40]
  assert printed == "cat /opt/sage/tmp/build-1/metadata.json"


def test_a_build_without_args_or_secrets_has_neither_and_its_inputs_stay_one_argument_each():
  deploy = dataclasses.replace(GIT, args="", build_secrets="", path="my dir/Dockerfile; rm -rf /")
  assert render_run_files(deploy) == ()
  command = render_build(deploy, "ctx", IMAGE, "/run")
  assert "--build-arg" not in command and "--secret" not in command
  assert shlex.split(command)[8] == "my dir/Dockerfile; rm -rf /"


def test_a_git_token_reaches_the_refs_resolution_as_buildkit_sends_it_in_a_private_env_file():
  deploy = dataclasses.replace(GIT, build_secrets="GIT_AUTH_TOKEN=${TOKEN}")
  [secret, env] = render_run_files(deploy)
  assert (secret.path, secret.content, env.path, env.mode) == ("secrets/GIT_AUTH_TOKEN", "abc", "git.env", 0o600)
  assert env.content.splitlines()[:2] == ["GIT_CONFIG_COUNT=1", "GIT_CONFIG_KEY_0=http.extraHeader"]
  [value] = shlex.split(env.content.splitlines()[2].removeprefix("GIT_CONFIG_VALUE_0="))
  assert base64.b64decode(value.removeprefix("Authorization: basic ")).decode() == "x-access-token:abc"
  command = ls_remote_command("https://github.com/user/api.git", "v1", "/run", token=True)
  assert "abc" not in command
  assert command == ("mkdir -p /run && chmod 700 /run && ( set -a && . /run/git.env && set +a && GIT_TERMINAL_PROMPT=0 "
                     "git ls-remote https://github.com/user/api.git 'refs/tags/v1^{}' refs/tags/v1 refs/heads/v1 )")


def test_without_a_ref_the_default_branch_is_listed_and_without_a_token_no_env_is_read():
  command = ls_remote_command("https://github.com/user/api.git", "", "/run", token=False)
  assert command == "mkdir -p /run && chmod 700 /run && GIT_TERMINAL_PROMPT=0 git ls-remote https://github.com/user/api.git HEAD"


HOST, ADDRESS = "registry.red.int.example.test", "100.64.0.2"
MANIFEST = registry_url(HOST, "1", "sha256:" + "a" * 64)
REGISTRY_COMMANDS = {"manifest": manifest_command(MANIFEST, ADDRESS), "probe": probe_command([registry_url(HOST), MANIFEST], ADDRESS),
                     "catalog": catalog_command(HOST, ADDRESS), "tags": tags_command(HOST, ["1"], ADDRESS),
                     "digests": digests_command([MANIFEST], ADDRESS), "delete": delete_command([MANIFEST], ADDRESS)}


@pytest.mark.parametrize("command", [REGISTRY_COMMANDS["manifest"], REGISTRY_COMMANDS["probe"]], ids=["manifest", "probe"])
def test_a_look_at_a_registry_needs_curl_and_accepts_every_kind_of_manifest(command):
  assert command.startswith("command -v curl >/dev/null || {")
  for kind in ("oci.image.index.v1", "oci.image.manifest.v1", "docker.distribution.manifest.list.v2",
               "docker.distribution.manifest.v2"):
    assert kind in command


@pytest.mark.parametrize("command", REGISTRY_COMMANDS.values(), ids=REGISTRY_COMMANDS.keys())
def test_every_call_to_a_registry_reaches_its_own_workers_address_whatever_its_name_resolves_to(command):
  unpinned = re.findall(r"(?<!-v )\bcurl (?!--resolve |is required)", command)
  assert f"curl --resolve {HOST}:443:{ADDRESS} " in command and unpinned == []


@pytest.mark.parametrize("name, path", [("sage-apps.slice", "/sage.slice/sage-apps.slice"), ("a.slice", "/a.slice"),
                                        ("a-b-c.slice", "/a.slice/a-b.slice/a-b-c.slice")])
def test_a_slices_cgroup_path_nests_it_under_the_slices_its_dashes_name(name, path):
  assert slice_path(name) == path
