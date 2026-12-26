import dataclasses
import re

import pytest

from services.applications.commands import (create_file, create_volume, delete_file, patch_application, patch_file, patch_global_env, patch_project,
                                            patch_volume)
from services.applications.deploy_input import DeployConfig, ResolvedFields, capture_deploy_config, resolve_fields

DEPLOY_CONFIG = DeployConfig(
    qualified_name="demo-web", type="docker", image="nginx:1.27", repo=None, path="Dockerfile", env=(("A", "1"),), args=(),
    build_secrets=(), command="", volumes=(("0123456789abcdef", "/data"),))


def test_the_hash_is_pinned_because_a_change_marks_every_deployed_application_as_changed():
  assert DEPLOY_CONFIG.content_hash == "4888b4c7b2abede41912b3b41eaf53742b22c5e33dfa5cd06084785503dec140"


def test_the_name_is_not_part_of_it():
  assert dataclasses.replace(DEPLOY_CONFIG, qualified_name="other-name").content_hash == DEPLOY_CONFIG.content_hash


@pytest.mark.parametrize("field, value", [
    ("type", "git"),
    ("image", "nginx:1.28"),
    ("repo", "https://github.com/user/repo.git"),
    ("path", "docker/Dockerfile"),
    ("env", "A=2"),
    ("args", "ARG=1"),
    ("build_secrets", "SECRET=1"),
    ("command", "serve"),
    ("volumes", (("0123456789abcdef", "/other"),)),
    ("volumes", (("fedcba9876543210", "/data"),)),
    ("volumes", ()),
    ("files", (("1111111111111111", "/etc/app.conf", ""),)),
    ("health_check", (("mode", "none"),)),
    ("memory_limit_mb", 512),
    ("cpu_limit", 0.5),
    ("emergency_mode", True),
    ("health_check", (("mode", "custom"), ("command", "true"), ("interval", 30), ("timeout", 30), ("retries", 3),
                      ("start_period", 0))),
])
def test_every_deploy_input_is_part_of_it(field, value):
  assert dataclasses.replace(DEPLOY_CONFIG, **{field: value}).content_hash != DEPLOY_CONFIG.content_hash


def resolve(env="", args="", build_secrets="", command="", project_env="", global_env="", files=()) -> ResolvedFields:
  return resolve_fields(env, args, build_secrets, command, project_env, global_env, files)


def test_a_reference_reads_the_levels_above_and_its_own_lines_above_in_any_case_of_its_level():
  assert resolve(
      global_env="ROOT=/opt\nBASE=${global.ROOT}/sage", project_env="DATA=${GLOBAL.BASE}/data",
      env="PREFIX='/srv app'  # quoted\nPATH_A=${app.PREFIX}/a\nPATH_B=${App.PREFIX}/${project.DATA}\n# ${app.NONE}\n",
      args="V=${app.PATH_A}", build_secrets="S=${global.BASE}", command="serve ${APP.PATH_B}") == ResolvedFields(
      env=(("PREFIX", "/srv app"), ("PATH_A", "/srv app/a"), ("PATH_B", "/srv app//opt/sage/data")),
      args=(("V", "/srv app/a"),), build_secrets=(("S", "/opt/sage"),), command="serve /srv app//opt/sage/data", missing=())


def test_a_files_content_reads_every_level_and_keeps_the_rest_as_it_is():
  content = "server {\n  listen ${app.PORT};\n  set $host ${HOST};\n  root ${project.ROOT}/${global.SITE};\n}\n"
  resolved = resolve(env="PORT=8080", project_env="ROOT=/srv", global_env="SITE=shop",
                     files=(("f1", "/etc/nginx/nginx.conf", content), ("f2", "/empty", "")))
  assert resolved.files == (("f1", "/etc/nginx/nginx.conf", "server {\n  listen 8080;\n  set $host ${HOST};\n  root /srv/shop;\n}\n"),
                            ("f2", "/empty", ""))
  assert resolved.missing == ()


def test_a_file_reads_the_application_env_before_its_credentials_are_taken_out():
  resolved = resolve(env="A=1\nDOCKER_AUTH_CONFIG={}", files=(("f1", "/auth.json", "${app.DOCKER_AUTH_CONFIG}"),))
  assert (resolved.env, resolved.files[0][2]) == ((("A", "1"),), "{}")


def test_any_other_dollar_brace_is_plain_text():
  env, command = "A=${HOME}\nB=${P}\nC=${other.P}", "sh -c 'echo ${PATH}'"
  assert resolve(env=env, command=command, project_env="P=1") == ResolvedFields(
      (("A", "${HOME}"), ("B", "${P}"), ("C", "${other.P}")), (), (), command, ())


@pytest.mark.parametrize("fields, missing", [
    (dict(env="A=${app.B}\nB=1"), "${app.B} in Environment variables"),
    (dict(env="A=${app.A}"), "${app.A} in Environment variables"),
    (dict(env="A=${project.NONE}"), "${project.NONE} in Environment variables"),
    (dict(args="A=${app.NONE}"), "${app.NONE} in Build arguments"),
    (dict(build_secrets="A=${global.NONE}"), "${global.NONE} in Build secrets"),
    (dict(command="run ${app.NONE}"), "${app.NONE} in Command"),
    (dict(files=(("f1", "/etc/app.conf", "key: ${project.NONE}"),)), "${project.NONE} in File /etc/app.conf"),
    (dict(project_env="P=${app.A}", env="A=1\nB=${project.P}"), "${app.A} in the project's environment"),
    (dict(global_env="G=${project.P}", command="${global.G}"), "${project.P} in the global environment"),
])
def test_a_reference_that_is_not_set_refuses_the_deploy_naming_it(fields, missing):
  resolved = resolve(**fields)
  assert resolved.missing == (missing,)
  with pytest.raises(ValueError, match=re.escape(missing)):
    dataclasses.replace(DEPLOY_CONFIG, missing=resolved.missing).check_deployable()


def test_a_missing_reference_in_the_project_or_global_env_counts_only_where_its_key_is_used():
  assert resolve(env="A=${project.P}", global_env="BROKEN=${global.NONE}", project_env="P=1\nALSO=${app.X}").missing == ()


def test_credentials_are_taken_out_of_the_env_and_the_docker_auth_config_is_kept_filled_in_and_unquoted():
  resolved = resolve(env="A=1\nGIT_AUTH_TOKEN=t0ken\nDOCKER_AUTH_CONFIG='${global.AUTH}'  # registry\nB=2",
                     global_env='AUTH={"auths":{}}')
  assert (resolved.env, resolved.docker_auth_config) == ((("A", "1"), ("B", "2")), '{"auths":{}}')
  assert resolve(env="DOCKER_AUTH_CONFIG=").docker_auth_config is None


@pytest.mark.parametrize("value", ["not json", "[]", '"text"'])
def test_a_docker_auth_config_that_is_not_a_json_object_refuses_the_deploy(value):
  with pytest.raises(ValueError, match="DOCKER_AUTH_CONFIG must be a Docker config.json"):
    dataclasses.replace(DEPLOY_CONFIG, docker_auth_config=value).check_deployable()
  dataclasses.replace(DEPLOY_CONFIG, docker_auth_config="{}").check_deployable()


def test_rotating_a_credential_leaves_the_hash(application):
  patch_application(application.id, {"env": 'A=1\nGIT_AUTH_TOKEN=one\nDOCKER_AUTH_CONFIG={"auths":{}}'})
  before = capture_deploy_config(application.id).content_hash
  patch_application(application.id, {"env": 'A=1\nGIT_AUTH_TOKEN=two\nDOCKER_AUTH_CONFIG={"auths":{"x":{}}}'})
  assert capture_deploy_config(application.id).content_hash == before


def test_the_project_and_global_envs_change_the_hash_only_where_they_are_used(application):
  patch_application(application.id, {"env": "A=${project.P}", "command": "run ${global.G}"})
  patch_project("demo", {"env": "P=1"})
  patch_global_env({"env": "G=1"})
  before = capture_deploy_config(application.id).content_hash

  patch_project("demo", {"env": "P=1\nOTHER=1"})
  patch_global_env({"env": "G=1\nOTHER=1"})
  assert capture_deploy_config(application.id).content_hash == before

  for edit in (lambda: patch_project("demo", {"env": "P=2"}), lambda: patch_global_env({"env": "G=2"})):
    edit()
    assert capture_deploy_config(application.id).content_hash != before
    before = capture_deploy_config(application.id).content_hash


def test_it_is_a_snapshot_that_cannot_be_changed():
  with pytest.raises(dataclasses.FrozenInstanceError):
    DEPLOY_CONFIG.env = "A=2"


def test_it_holds_the_current_deploy_inputs_with_references_filled_and_unset_text_as_empty(application):
  patch_application(application.id, {"env": "A=1", "command": "serve ${project.P} ${global.G}", "health_check": {"mode": "none"},
                                     "memory_limit_mb": 512, "cpu_limit": 0.5, "emergency_mode": True})
  patch_project("demo", {"env": "P=1"})
  patch_global_env({"env": "G=2"})
  second = create_volume(application.id, "zeta", "/z")
  first = create_volume(application.id, "alpha", "/a")

  assert capture_deploy_config(application.id) == DeployConfig(
      qualified_name="demo-web", type="docker", image="nginx", repo=None, path="Dockerfile", env=(("A", "1"),), args=(),
      build_secrets=(), command="serve 1 2",
      volumes=tuple(sorted([(first.id, "/a"), (second.id, "/z")])), health_check=(("mode", "none"),), memory_limit_mb=512,
      cpu_limit=0.5, emergency_mode=True)


def test_renaming_a_volume_leaves_the_hash_and_moving_its_mount_changes_it(application):
  volume = create_volume(application.id, "data", "/data")
  before = capture_deploy_config(application.id).content_hash

  patch_volume(volume.id, {"name": "files"})
  assert capture_deploy_config(application.id).content_hash == before

  patch_volume(volume.id, {"path": "/files"})
  assert capture_deploy_config(application.id).content_hash != before


def test_it_holds_its_files_by_path_with_their_references_filled(application):
  patch_application(application.id, {"env": "PORT=80"})
  second = create_file(application.id, "/z.conf", "port ${app.PORT}")
  first = create_file(application.id, "/a.conf", "  kept as written \n")

  assert capture_deploy_config(application.id).files == ((first.id, "/a.conf", "  kept as written \n"),
                                                         (second.id, "/z.conf", "port 80"))


def test_editing_moving_or_deleting_a_file_changes_the_hash(application):
  file = create_file(application.id, "/app.conf", "a")
  hashes = [capture_deploy_config(application.id).content_hash]
  for edit in (lambda: patch_file(file.id, {"content": "b"}), lambda: patch_file(file.id, {"path": "/other.conf"}),
               lambda: delete_file(file.id)):
    edit()
    hashes.append(capture_deploy_config(application.id).content_hash)
  assert len(set(hashes)) == 4


def test_a_snapshot_keeps_its_inputs_after_a_later_edit(application):
  snapshot = capture_deploy_config(application.id)

  patch_application(application.id, {"image": "nginx:1.28", "env": "A=2"})

  assert (snapshot.image, snapshot.env) == ("nginx", ())
  assert capture_deploy_config(application.id).image == "nginx:1.28"


def test_a_missing_application_is_not_found(db):
  with pytest.raises(LookupError, match="Application not found"):
    capture_deploy_config(1)


def test_check_deployable_accepts_null_and_rejects_invalid_plugin_folders(application):
  patch_application(application.id, {"env": 'DOCKER_AUTH_CONFIG={"auths":{},"cliPluginsExtraDirs":null}'})
  capture_deploy_config(application.id).check_deployable()

  patch_application(application.id, {"env": 'DOCKER_AUTH_CONFIG={"auths":{},"cliPluginsExtraDirs":"/opt/plugins"}'})
  with pytest.raises(ValueError, match="cliPluginsExtraDirs"):
    capture_deploy_config(application.id).check_deployable()


def test_check_deployable_rejects_a_command_a_reference_broke(application):
  patch_project("demo", {"env": "BAD_CMD='unclosed \"quote'"})
  patch_application(application.id, {"command": "echo ${project.BAD_CMD}"})
  with pytest.raises(ValueError, match="Invalid command: No closing quotation"):
    capture_deploy_config(application.id).check_deployable()


@pytest.mark.parametrize("line, value", [
    ('P="abc #def"', "abc #def"), ("P=abc #def", "abc"), ("P=\"'x'\"", "'x'"), ("P='a\"b'", 'a"b'), (r'P="1\nB=2"', "1\nB=2"),
])
def test_a_filled_value_is_never_read_as_syntax(line, value):
  resolved = resolve(global_env=line, env="A=${global.P}\nQ=\"${global.P}\" # note\nR='${app.A}'", args="V=${global.P}",
                     files=(("f1", "/f", "${global.P}"),))
  assert resolved.env == (("A", value), ("Q", value), ("R", value))
  assert (resolved.args, resolved.files) == ((("V", value),), (("f1", "/f", value),))


def test_lines_saved_before_that_cant_be_read_refuse_the_deploy_naming_them():
  resolved = resolve(env='A=1\nB="open', args="V=1\nnot a pair", project_env='P="open')
  assert resolved.unreadable == ("line 2 of Environment variables", "line 2 of Build arguments")
  with pytest.raises(ValueError, match="line 2 of Environment variables, line 2 of Build arguments"):
    dataclasses.replace(DEPLOY_CONFIG, unreadable=resolved.unreadable).check_deployable()


@pytest.mark.parametrize("volumes, message", [
    ((("1111111111111111", "/data"), ("2222222222222222", "/data")), "Two volumes can't both be mounted at /data"),
    ((("1111111111111111", "/data"), ("2222222222222222", "/data/")), "Two volumes can't both be mounted at /data"),
    ((("1111111111111111", "/"),), "Invalid volume path"),
])
def test_check_deployable_rejects_invalid_or_duplicate_volumes_already_saved(volumes, message):
  with pytest.raises(ValueError, match=message):
    dataclasses.replace(DEPLOY_CONFIG, volumes=volumes).check_deployable()


@pytest.mark.parametrize("fields, message", [
    ({"command": "echo 🚀"}, "Command can't contain an emoji"),
    ({"health_check": (("mode", "custom"), ("command", "echo 🚀"))}, "A health check's command can't contain an emoji"),
    ({"files": (("1111111111111111", "/my app.conf", ""),)}, "Invalid file path"),
])
def test_check_deployable_rejects_an_emoji_or_a_file_path_already_saved(fields, message):
  with pytest.raises(ValueError, match=message):
    dataclasses.replace(DEPLOY_CONFIG, **fields).check_deployable()


def test_a_health_checks_command_has_its_references_filled(application):
  check = {"mode": "custom", "command": "curl -f localhost:${app.PORT}/$P", "interval": 30, "timeout": 5, "retries": 3, "start_period": 0}
  patch_application(application.id, {"health_check": check, "env": "PORT=8080"})
  deploy = capture_deploy_config(application.id)
  deploy.check_deployable()
  assert dict(deploy.health_check) == {**check, "command": "curl -f localhost:8080/$P"}

  patch_application(application.id, {"env": ""})
  with pytest.raises(ValueError, match=re.escape("${app.PORT} in Health check")):
    capture_deploy_config(application.id).check_deployable()
