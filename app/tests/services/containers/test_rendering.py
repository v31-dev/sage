import dataclasses
import re
from pathlib import Path

import pytest
import yaml

from services.applications.deploy_input import DeployConfig
from services.containers import rendering
from services.containers.placement import LABELS
from services.containers.record import Authority
from services.containers.rendering import Placed, deployment_hash, docker_config, pinned_image, pull_command, read_compose, render_placement

RENDERED = Path(__file__).parent / "rendered"
# Ids that YAML 1.2, which Compose reads, takes for numbers unless they are quoted.
AUTHORITY = Authority("1234567e89012345", "0000000000000123", "2222222222222222")
DEPLOYMENT = "5555555555555e55"
DIGEST = "sha256:" + "ab" * 32
IMAGES = {"docker": f"nginx:1.27@{DIGEST}", "git": "sage-2222222222222222:t1"}

DOCKER = DeployConfig(
    qualified_name="shop-web", type="docker", image="nginx:1.27", repo=None, path="Dockerfile",
    env=(("DB", "postgres://db"), ("HOST", "${SAGE_WORKER_HOSTNAME}"), ("KEEP", "${UNKNOWN}")), args=(), build_secrets=(),
    command='python -m app --name "a b" 8080',
    volumes=(("3333333333333333", "/data"), ("4444444444444444", "/var/cache")))
GIT = DeployConfig(
    qualified_name="shop-api", type="git", image=None, repo="https://github.com/user/api.git#main",
    path="docker/Dockerfile", env=(("TOKEN", "abc"),), args=(("VERSION", "1.2"), ("QUOTED", "x y")),
    build_secrets=(("NPM_TOKEN", "abc"), ("OTHER", "s3cr3t")), command="", volumes=())


def render(deploy):
  return {file.path: (file.content, file.mode)
          for file in render_placement(deploy, AUTHORITY, DEPLOYMENT, "/opt/sage", IMAGES[deploy.type])}


def test_a_deployments_hash_follows_its_inputs_and_the_compose_template(monkeypatch):
  before = deployment_hash(DOCKER)
  assert re.fullmatch("[0-9a-f]{64}", before)
  assert deployment_hash(dataclasses.replace(DOCKER, qualified_name="other-name")) == before
  assert deployment_hash(dataclasses.replace(DOCKER, image="nginx:1.28")) != before
  assert deployment_hash(dataclasses.replace(DOCKER, health_check=(("mode", "none"),))) != before
  assert deployment_hash(dataclasses.replace(DOCKER, memory_limit_mb=512)) != before
  assert deployment_hash(dataclasses.replace(DOCKER, cpu_limit=0.5)) != before
  assert deployment_hash(dataclasses.replace(DOCKER, emergency_mode=True)) != before
  monkeypatch.setattr(rendering, "COMPOSE_DIGEST", "changed")
  assert deployment_hash(DOCKER) != before


def test_a_docker_deployment_is_its_env_file_and_its_compose_file():
  files = render(DOCKER)
  assert list(files) == [".env", "docker-compose.yml"]
  assert files[".env"] == ('DB="postgres://db"\nHOST="\\${SAGE_WORKER_HOSTNAME}"\nKEEP="\\${UNKNOWN}"', 0o600)
  assert files["docker-compose.yml"] == ((RENDERED / "docker.yml").read_text(), 0o644)


@pytest.mark.parametrize("value, written", [
    ("", '""'),
    ("pa$word", r'"pa\$word"'),
    ("${B:-c} $$", r'"\${B:-c} \$\$"'),
    ("abc #def", '"abc #def"'),
    ("""a"b'c""", '"a\\"b\'c"'),
    (r"a\nb", r'"a\\nb"'),
    ("a\nb\r", r'"a\nb\r"'),
    ("🚀 é", '"🚀 é"'),
])
def test_the_env_file_holds_each_value_in_double_quotes_with_what_they_give_a_meaning_escaped(value, written):
  assert render(dataclasses.replace(DOCKER, env=(("A", value), ("B", "1"))))[".env"][0] == f'A={written}\nB="1"'


def test_compose_fills_in_no_dollar_of_the_command_or_a_mount_path():
  files = render(dataclasses.replace(DOCKER, command="sh -c 'echo $PORT'", volumes=(("3333333333333333", "/data$a"),),
                                     files=(("5555555555555555", "/etc/$b", "$kept"),)))
  [service] = yaml.safe_load(files["docker-compose.yml"][0])["services"].values()
  assert service["command"] == ["sh", "-c", "echo $$PORT"]
  assert [volume.partition(":")[2] for volume in service["volumes"]] == ["/data$$a", "/etc/$$b:ro"]
  assert files["files/5555555555555555"][0] == "$kept"


def test_unusual_characters_reach_a_command_and_a_health_check_unchanged():
  text = "a  \x7f \x85 \x9f \u2028  \ufffe café b"
  check = (("mode", "custom"), ("command", text), ("interval", 10), ("timeout", 5), ("retries", 2), ("start_period", 0))
  files = render(dataclasses.replace(DOCKER, command=f"echo '{text}'", health_check=check))
  [service] = yaml.safe_load(files["docker-compose.yml"][0])["services"].values()
  assert service["command"] == ["echo", text]
  assert service["healthcheck"]["test"] == ["CMD-SHELL", text]


def test_a_git_deployment_runs_its_built_image_and_keeps_no_build_secret():
  files = render(GIT)
  assert list(files) == [".env", "docker-compose.yml"]
  assert files[".env"] == ('TOKEN="abc"', 0o600)
  assert files["docker-compose.yml"] == ((RENDERED / "git.yml").read_text(), 0o644)


def test_each_file_is_written_readable_by_any_user_and_mounted_read_only_after_the_volumes():
  content = "listen ${PORT};\n  $host: x\n"
  files = render(dataclasses.replace(DOCKER, files=(("5555555555555555", "/etc/nginx/nginx.conf", content),
                                                    ("6666666666666666", "/data/app.conf", ""))))
  assert list(files) == [".env", "docker-compose.yml", "files/5555555555555555", "files/6666666666666666"]
  assert (files["files/5555555555555555"], files["files/6666666666666666"]) == ((content, 0o444), ("", 0o444))
  [service] = yaml.safe_load(files["docker-compose.yml"][0])["services"].values()
  assert service["volumes"] == [
      "/opt/sage/containers/2222222222222222/volumes/3333333333333333:/data",
      "/opt/sage/containers/2222222222222222/volumes/4444444444444444:/var/cache",
      "/opt/sage/containers/2222222222222222/files/5555555555555555:/etc/nginx/nginx.conf:ro",
      "/opt/sage/containers/2222222222222222/files/6666666666666666:/data/app.conf:ro"]


@pytest.mark.parametrize("deploy", [DOCKER, GIT], ids=["docker", "git"])
def test_a_deployment_runs_the_image_it_got_and_never_pulls_or_builds(deploy):
  [service] = yaml.safe_load(render(deploy)["docker-compose.yml"][0])["services"].values()
  assert (service["image"], service["pull_policy"], "build" in service) == (IMAGES[deploy.type], "never", False)


@pytest.mark.parametrize("image, expected", [
    ("nginx", f"nginx@{DIGEST}"), ("nginx:1.27", f"nginx:1.27@{DIGEST}"),
    ("ghcr.io/org/app:1@sha256:" + "cd" * 32, f"ghcr.io/org/app:1@{DIGEST}")])
def test_a_pulled_image_runs_by_the_digest_its_pull_printed(image, expected):
  pulled = ["1.27: Pulling from library/nginx", "Digest: sha256:" + "00" * 32, f"Digest: {DIGEST}",
            "Status: Image is up to date for nginx:1.27", "docker.io/library/nginx:1.27"]
  assert pinned_image(image, pulled) == expected


@pytest.mark.parametrize("pulled", [[], ["Status: Downloaded newer image"], ["Digest: sha256:short"]])
def test_a_pull_that_names_no_digest_is_an_error(pulled):
  with pytest.raises(ValueError, match="did not say which image"):
    pinned_image("nginx", pulled)


def test_a_blank_command_leaves_the_images_own_and_a_command_is_passed_token_by_token():
  def command(deploy):
    [service] = yaml.safe_load(render(deploy)["docker-compose.yml"][0])["services"].values()
    return service["command"]

  assert command(GIT) is None
  assert command(DOCKER) == ["python", "-m", "app", "--name", "a b", "8080"]


@pytest.mark.parametrize("deploy", [DOCKER, GIT], ids=["docker", "git"])
def test_a_health_check_is_left_to_the_image_turned_off_or_run_in_the_containers_shell(deploy):
  def healthcheck(check):
    [service] = yaml.safe_load(
        render(
            dataclasses.replace(
                deploy,
                health_check=tuple(
                    check.items()) if check else None))["docker-compose.yml"][0])["services"].values()
    return service.get("healthcheck")

  assert healthcheck(None) is None
  assert healthcheck({"mode": "none"}) == {"disable": True}
  assert healthcheck({"mode": "custom", "command": 'curl -f "http://localhost:${PORT}/health" || exit 1', "interval": 10,
                      "timeout": 5, "retries": 2, "start_period": 0}) == {
      "test": ["CMD-SHELL", 'curl -f "http://localhost:$${PORT}/health" || exit 1'], "interval": "10s", "timeout": "5s",
      "retries": 2, "start_period": "0s"}


@pytest.mark.parametrize("deploy", [DOCKER, GIT], ids=["docker", "git"])
@pytest.mark.parametrize("check", [None, {"mode": "none"}, {"mode": "custom", "command": "true", "interval": 10, "timeout": 5,
                                                            "retries": 2, "start_period": 0}], ids=["image", "none", "custom"])
def test_emergency_mode_runs_sleep_alone_with_no_health_check_and_keeps_the_rest(deploy, check):
  def service(emergency_mode):
    [value] = yaml.safe_load(render(dataclasses.replace(
        deploy, health_check=tuple(check.items()) if check else None, memory_limit_mb=512, emergency_mode=emergency_mode))[
        "docker-compose.yml"][0])["services"].values()
    return value

  on, off = service(True), service(False)
  assert (on["entrypoint"], on["init"], on["command"], on["healthcheck"]) == (["sleep", "infinity"], True, None,
                                                                              {"disable": True})
  assert "entrypoint" not in off and "init" not in off
  assert {key: value for key, value in on.items() if key not in ("entrypoint", "init", "command", "healthcheck")} == {
      key: value for key, value in off.items() if key not in ("command", "healthcheck")}


@pytest.mark.parametrize("deploy", [DOCKER, GIT], ids=["docker", "git"])
def test_a_memory_limit_leaves_no_swap_and_each_limit_is_set_only_when_given(deploy):
  def limits(memory, cpus):
    [service] = yaml.safe_load(render(dataclasses.replace(deploy, memory_limit_mb=memory, cpu_limit=cpus))[
        "docker-compose.yml"][0])["services"].values()
    return {key: service[key] for key in ("mem_limit", "memswap_limit", "cpus") if key in service}

  assert limits(None, None) == {}
  assert limits(512, None) == {"mem_limit": "512m", "memswap_limit": "512m"}
  assert limits(None, 0.5) == {"cpus": 0.5}
  assert limits(1024, 2.0) == {"mem_limit": "1024m", "memswap_limit": "1024m", "cpus": 2.0}


@pytest.mark.parametrize("deploy", [DOCKER, GIT], ids=["docker", "git"])
def test_every_label_value_stays_a_quoted_string(deploy):
  lines = render(deploy)["docker-compose.yml"][0].splitlines()
  values = {"sage.instance": AUTHORITY.instance_id, "sage.generation": AUTHORITY.state_generation,
            "sage.container": AUTHORITY.container_id, "sage.deployment": DEPLOYMENT,
            "sage.application": deploy.qualified_name}
  assert set(values) == set(LABELS)
  for label, value in values.items():
    assert f'      {label}: "{value}"' in lines, label


@pytest.mark.parametrize("deploy", [DOCKER, GIT], ids=["docker", "git"])
def test_a_placement_has_a_network_of_its_own_named_and_labelled_by_its_container(deploy):
  compose = yaml.safe_load(render(deploy)["docker-compose.yml"][0])
  (service,) = compose["services"].values()
  assert service["networks"] == ["default"]
  assert compose["networks"] == {"default": {
      "name": "sage-2222222222222222", "driver_opts": {"com.docker.network.bridge.name": "sage22222222222"},
      "labels": {"sage.container": "2222222222222222"}}}


def test_inputs_that_break_the_compose_file_are_refused():
  check = {"mode": "custom", "command": "true", "interval": "1\n  bad: [", "timeout": 5, "retries": 2, "start_period": 0}
  with pytest.raises(yaml.YAMLError):
    render_placement(dataclasses.replace(DOCKER, health_check=tuple(check.items())), AUTHORITY, DEPLOYMENT, "/opt/sage",
                     IMAGES["docker"])


def test_a_pull_with_a_config_folder_reads_it_and_removes_it_whatever_the_pull_did():
  assert pull_command("ghcr.io/org/app:1") == "docker pull ghcr.io/org/app:1"
  assert pull_command("ghcr.io/org/app:1", "/opt/sage/tmp/pull-1") == (
      "chmod 700 /opt/sage/tmp/pull-1 && DOCKER_CONFIG=/opt/sage/tmp/pull-1 docker pull ghcr.io/org/app:1; status=$?; "
      "rm -rf /opt/sage/tmp/pull-1; exit $status")


def test_a_docker_config_puts_the_plugin_folders_before_its_own():
  assert docker_config('{"auths":{}}') == '{"auths": {}}'
  assert docker_config('{"auths":{},"cliPluginsExtraDirs":["/opt/plugins"]}', ("/root/.docker/cli-plugins",)) == (
      '{"auths": {}, "cliPluginsExtraDirs": ["/root/.docker/cli-plugins", "/opt/plugins"]}')
  assert docker_config('{"auths":{},"cliPluginsExtraDirs":null}', ("/root/.docker/cli-plugins",)) == (
      '{"auths": {}, "cliPluginsExtraDirs": ["/root/.docker/cli-plugins"]}')


@pytest.mark.parametrize("bad", ['{"cliPluginsExtraDirs":"/opt/plugins"}', '{"cliPluginsExtraDirs":123}',
                                 '{"cliPluginsExtraDirs":[1]}'])
def test_a_docker_config_rejects_non_list_plugin_folders(bad):
  with pytest.raises(ValueError, match="cliPluginsExtraDirs"):
    docker_config(bad, ("/root/.docker/cli-plugins",))


def test_a_compose_file_is_read_back_with_its_authority_application_and_volumes():
  deploy = dataclasses.replace(DOCKER, files=(("7777777777777777", "/f", "x"),),
                               command="echo /opt/sage/containers/2222222222222222/volumes/8888888888888888:/x")
  compose = render(deploy)["docker-compose.yml"][0]
  assert read_compose(compose, AUTHORITY.container_id, "/opt/sage") == Placed(AUTHORITY, "shop-web", dict(DOCKER.volumes))


@pytest.mark.parametrize("compose", ["", "a: [", "text", "services: {}", "services: {sage-2222222222222222: {labels: null}}",
                                     "services: {sage-2222222222222222: {labels: null, volumes: null}}"])
def test_a_compose_file_that_cannot_be_read_says_nothing(compose):
  assert read_compose(compose, AUTHORITY.container_id, "/opt/sage") == Placed()
