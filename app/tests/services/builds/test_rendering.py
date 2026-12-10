import base64
import dataclasses
import shlex

import pytest

from services.applications.deploy_input import DeployConfig
from services.builds.rendering import GIT_IMAGE, ls_remote_command, manifest_command, probe_command, render_build, render_run_files, slice_path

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
  header = env.content.splitlines()[2].removeprefix("GIT_CONFIG_VALUE_0=Authorization: basic ")
  assert env.content.splitlines()[:2] == ["GIT_CONFIG_COUNT=1", "GIT_CONFIG_KEY_0=http.extraHeader"]
  assert base64.b64decode(header).decode() == "x-access-token:abc"
  command = ls_remote_command("https://github.com/user/api.git", "v1", "/run", token=True)
  assert "abc" not in command
  assert command.startswith("mkdir -p /run && chmod 700 /run && ")
  assert shlex.split(command.removeprefix("mkdir -p /run && chmod 700 /run && ")) == [
      "docker", "run", "--rm", "--network", "host", "-e", "GIT_TERMINAL_PROMPT=0", "--env-file", "/run/git.env",
      GIT_IMAGE, "ls-remote", "https://github.com/user/api.git", "refs/tags/v1^{}", "refs/tags/v1", "refs/heads/v1"]


def test_without_a_ref_the_default_branch_is_listed_and_without_a_token_no_env_is_read():
  command = ls_remote_command("https://github.com/user/api.git", "", "/run", token=False)
  assert "--env-file" not in command and shlex.split(command)[-2:] == ["https://github.com/user/api.git", "HEAD"]


@pytest.mark.parametrize("command", [manifest_command("https://r/v2/1/manifests/x"), probe_command(["https://r/v2/", "https://r/v2/1/manifests/x"])])
def test_a_look_at_a_registry_needs_curl_and_accepts_every_kind_of_manifest(command):
  assert command.startswith("command -v curl >/dev/null || {")
  for kind in ("oci.image.index.v1", "oci.image.manifest.v1", "docker.distribution.manifest.list.v2",
               "docker.distribution.manifest.v2"):
    assert kind in command


@pytest.mark.parametrize("name, path", [("sage-apps.slice", "/sage.slice/sage-apps.slice"), ("a.slice", "/a.slice"),
                                        ("a-b-c.slice", "/a.slice/a-b.slice/a-b-c.slice")])
def test_a_slices_cgroup_path_nests_it_under_the_slices_its_dashes_name(name, path):
  assert slice_path(name) == path
