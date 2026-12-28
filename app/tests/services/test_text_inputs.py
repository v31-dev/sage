"""Text a user can type, valid and not, through the commands that save it and the checks before a Deploy."""
import pytest

from services.applications.commands import (attach_container, clone_application, clone_project, create_application, create_file, create_project,
                                            create_volume, import_application, import_project, patch_application, patch_file, patch_global_env,
                                            patch_project, patch_volume)
from services.applications.deploy_input import capture_deploy_config
from services.applications.transfer import application_export, project_export
from services.backups.metadata import encode_metadata, validate_note
from services.containers.record import Authority
from services.containers.rendering import render_placement
from services.db.models import Volume
from services.domains.commands import create_domain, patch_domain
from services.domains.config import DomainConfig
from services.settings import Settings
from services.workers.commands import add_worker, update_worker

CUSTOM_HEALTH_CHECK = {"mode": "custom", "command": "true", "interval": 30, "timeout": 10, "retries": 3, "start_period": 0}
S3_GOOD = {"access_key": "AK", "secret_key": "SK", "bucket": "my-bucket", "endpoint": "https://s3.example.test", "path": "sage/backups"}


@pytest.fixture
def env(db):
  worker = add_worker("worker-1", "w1")
  project = create_project("Demo", "A demo project")
  application = create_application(project.name, "Web", "Main app", {"type": "docker", "image": "nginx:1.27"})
  container = attach_container(application.id, worker.hostname)
  return worker, project, application, container


class TestWorkerTextInputs:
  @pytest.mark.parametrize("hostname, subdomain", [("worker-a", "eu1"), ("node-02", "us-west-2")])
  def test_accepts_valid_worker_names(self, db, hostname, subdomain):
    worker = add_worker(hostname, subdomain)
    assert (worker.hostname, worker.subdomain) == (hostname, subdomain)
    update_worker(hostname, {"subdomain": f"{subdomain}-new"})

  @pytest.mark.parametrize("hostname, subdomain", [
      ("Worker-1", "w1"),
      ("worker_1", "w1"),
      ("worker 1", "w1"),
      ("worker-🚀", "w1"),
      ("worker\n1", "w1"),
      ("worker-1", "-bad"),
      ("worker-1", "bad-"),
      ("worker-1", "Bad"),
      ("worker-1", "w_1"),
      ("worker-1", "w1.sub"),
      ("worker-1", "w\x001"),
  ])
  def test_refuses_invalid_worker_names(self, db, hostname, subdomain):
    with pytest.raises(ValueError):
      add_worker(hostname, subdomain)


class TestDomainTextInputs:
  @pytest.mark.parametrize("fields", [
      {"name": "api-1", "type": "public", "port": 8080, "service": "api", "pool": "eu-1",
       "cors_origins": ["https://app.example.test", "https://münchen.de"]},
      {"name": "db", "type": "tcp", "port": 5432, "service": "postgres", "pool": None},
      {"name": "web", "type": "internal", "port": 80, "cors_origins": ["*"]},
  ])
  def test_accepts_valid_domain_fields_and_renders_routes(self, env, fields):
    _, _, _, container = env
    domain = create_domain(container.id, fields)
    rendered = DomainConfig.capture(domain, "example.test").route()
    assert domain.name in rendered

  @pytest.mark.parametrize("fields", [
      {"name": "Bad", "type": "public", "port": 80},
      {"name": "core", "type": "public", "port": 80},
      {"name": "a_b", "type": "public", "port": 80},
      {"name": "ok", "type": "public", "port": 80, "service": "Bad_Svc"},
      {"name": "ok", "type": "public", "port": 80, "pool": "-pool"},
      {"name": "ok", "type": "public", "port": 80, "cors_origins": ["https://a.test/{{x}}"]},
      {"name": "ok", "type": "public", "port": 80, "cors_origins": ["https://a.test\nX: 1"]},
      {"name": "ok", "type": "public", "port": 80, "cors_origins": ["https://user@a.test"]},
      {"name": "ok", "type": "public", "port": 80, "cors_origins": ["https://a.test/path"]},
  ])
  def test_refuses_invalid_domain_fields(self, env, fields):
    _, _, _, container = env
    with pytest.raises(ValueError):
      create_domain(container.id, fields)

  def test_patch_domain_refuses_invalid_origin_with_template(self, env):
    _, _, _, container = env
    domain = create_domain(container.id, {"name": "web", "type": "public", "port": 80})
    with pytest.raises(ValueError):
      patch_domain(domain.id, {"cors_origins": ["https://a.test/{x}"]})


class TestProjectAndGlobalEnvTextInputs:
  @pytest.mark.parametrize("env_text", [
      "A=1\nB=\"two words\" # note\nC='it\\'s'\nD=🚀\nE=1\r\nF=2",
      "A=a\"b\nB=don't stop\nC=\"escaped\\\\\"",
      "",
  ])
  def test_accepts_valid_env_text_at_every_level(self, env, env_text):
    _, project, application, _ = env
    git_app = create_application(project.name, "GitApp", None, {"type": "git", "repo": "https://github.com/u/r.git"})
    patch_global_env({"env": env_text})
    patch_project(project.name, {"label": "Demo 🚀", "description": "Line 1\nLine 2 🚀", "env": env_text})
    patch_application(application.id, {"env": env_text})
    patch_application(git_app.id, {"args": env_text, "build_secrets": env_text})

  @pytest.mark.parametrize("env_text", [
      'A="unclosed',
      "A='unclosed",
      'A="escaped\\"',
      "A='escaped\\'",
      'A="closed"trailing',
      'A=""x""',
      "A=a\x00b",
      "A=\ud800",
      "BAD KEY=1",
  ])
  def test_refuses_invalid_env_text_at_every_level(self, env, env_text):
    _, project, application, _ = env
    git_app = create_application(project.name, "GitApp", None, {"type": "git", "repo": "https://github.com/u/r.git"})
    for action in (
        lambda: patch_global_env({"env": env_text}),
        lambda: patch_project(project.name, {"env": env_text}),
        lambda: patch_application(application.id, {"env": env_text}),
        lambda: patch_application(git_app.id, {"args": env_text}),
        lambda: patch_application(git_app.id, {"build_secrets": env_text}),
    ):
      with pytest.raises(ValueError):
        action()

  def test_refuses_lone_surrogate_in_project_and_application_labels_and_descriptions(self, env):
    _, project, application, _ = env
    for action in (
        lambda: create_project("Bad \ud800"),
        lambda: patch_project(project.name, {"label": "Bad \ud800"}),
        lambda: patch_project(project.name, {"description": "Bad \ud800"}),
        lambda: patch_application(application.id, {"label": "Bad \ud800"}),
        lambda: patch_application(application.id, {"description": "Bad \ud800"}),
    ):
      with pytest.raises(ValueError):
        action()


class TestApplicationTextInputs:
  @pytest.mark.parametrize("fields", [
      {"type": "docker", "image": "ghcr.io/org/app:v1.2"},
      {"type": "git", "repo": "https://github.com/user/repo.git#main:sub", "path": "docker/Dockerfile.prod"},
      {"command": 'sh -c "echo café ${app.MSG}"'},
      {"command": "python -m app --flag 'a b'"},
      {"response_headers": {"X-App": "v1", "Content-Security-Policy": "default-src 'self'"}},
      {"health_check": {**CUSTOM_HEALTH_CHECK, "command": "curl -f localhost/health || echo café"}},
  ])
  def test_accepts_valid_application_fields(self, env, fields):
    _, _, application, _ = env
    patch_application(application.id, fields)

  @pytest.mark.parametrize("fields", [
      {"type": "docker", "image": "nginxé:1"},
      {"type": "docker", "image": "nginx;rm -rf /"},
      {"type": "git", "repo": "https://github.com/user/repö.git"},
      {"type": "git", "repo": "https://github.com/user/repo.git", "path": "Docker\nfile"},
      {"type": "git", "repo": "https://github.com/user/repo.git", "path": "Docker\x00file"},
      {"command": 'sh -c "unclosed'},
      {"command": "sh -c 'unclosed"},
      {"command": "echo \\"},
      {"command": "echo \x00"},
      {"command": "echo 🚀"},
      {"health_check": {**CUSTOM_HEALTH_CHECK, "command": "echo 🚀"}},
      {"command": "echo \ud800"},
      {"response_headers": {"X-Bad": "{{template}}"}},
      {"response_headers": {"X-Bad": "café"}},
      {"response_headers": {"X-Bad": "🚀"}},
      {"response_headers": {"X-Bad": "a\ud800"}},
      {"health_check": {**CUSTOM_HEALTH_CHECK, "command": "echo a\nb"}},
      {"health_check": {**CUSTOM_HEALTH_CHECK, "command": "echo \x00"}},
      {"health_check": {**CUSTOM_HEALTH_CHECK, "command": "echo \ud800"}},
  ])
  def test_refuses_invalid_application_fields(self, env, fields):
    _, _, application, _ = env
    with pytest.raises(ValueError):
      patch_application(application.id, fields)


class TestVolumeAndFileTextInputs:
  def test_accepts_valid_volumes_and_files_and_normalizes_trailing_slash(self, env):
    _, _, application, container = env
    vol = create_volume(application.id, "data", "/data/", backup_command="pg_dump > /data/dump.sql",
                        restore_command="psql < /data/dump.sql")
    assert vol.path == "/data"
    vol2 = create_volume(application.id, "other", "/mnt/other")
    assert vol2.path == "/mnt/other"
    f = create_file(application.id, "/data/app.conf", "hello 🚀 ${app.X}\n")
    assert f.path == "/data/app.conf"
    patch_volume(vol.id, {"path": "/var/data/"})
    assert capture_deploy_config(application.id).volumes == tuple(sorted([(vol.id, "/var/data"), (vol2.id, "/mnt/other")]))

    patch_application(application.id, {"env": "X=🚀", "command": "echo café"})
    deploy = capture_deploy_config(application.id)
    deploy.check_deployable()
    files = render_placement(deploy, Authority("1" * 16, "2" * 16, container.id), "3" * 16, "/opt/sage", "nginx@sha256:" + "a" * 64)
    contents = {item.path.partition("/")[0]: item.content for item in files}
    assert contents[".env"] == 'X="🚀"' and contents["files"] == "hello 🚀 🚀\n"

  def test_refuses_duplicate_volume_paths_and_invalid_mounts(self, env):
    _, _, application, _ = env
    v1 = create_volume(application.id, "one", "/data")
    v2 = create_volume(application.id, "two", "/other")
    for action in (
        lambda: create_volume(application.id, "dup", "/data"),
        lambda: create_volume(application.id, "dup2", "/data/"),
        lambda: patch_volume(v2.id, {"path": "/data"}),
        lambda: patch_volume(v2.id, {"path": "/data/"}),
        lambda: create_volume(application.id, "root", "/"),
        lambda: create_volume(application.id, "dotdot", "/a/../b"),
        lambda: create_volume(application.id, "dbl", "//data"),
        lambda: create_volume(application.id, "ctrl", "/data\x00"),
        lambda: create_volume(application.id, "tab", "/data\tx"),
        lambda: create_volume(application.id, "surr", "/data/\ud800"),
        lambda: create_volume(application.id, "badcmd", "/ok", backup_command="pg_dump\x00"),
        lambda: create_volume(application.id, "badcmd2", "/ok", backup_command=123),
        lambda: create_volume(application.id, "badcmd3", "/ok", backup_command="pg_dump", restore_command="psql\x00"),
        lambda: create_volume(application.id, "badcmd4", "/ok", backup_command="pg_dump", restore_command=123),
        lambda: create_volume(application.id, "badcmd5", "/ok", backup_command="pg_dump \ud800"),
        lambda: patch_volume(v1.id, {"backup_command": "pg_dump\x00"}),
        lambda: create_file(application.id, "/etc/\x00.conf", "x"),
        lambda: create_file(application.id, "/etc/\t.conf", "x"),
        lambda: create_file(application.id, "/etc/a.conf", "\ud800"),
        lambda: create_file(application.id, "/data", "clashes with volume"),
        lambda: patch_volume(v1.id, {"path": "/"}),
    ):
      with pytest.raises(ValueError):
        action()

  def test_paths_saved_under_looser_rules_are_corrected_one_at_a_time(self, env):
    _, _, application, _ = env
    one, two = create_volume(application.id, "one", "/a"), create_volume(application.id, "two", "/b")
    Volume.update(path="/data//one").where(Volume.id == one.id).execute()
    Volume.update(path="/my data").where(Volume.id == two.id).execute()
    with pytest.raises(ValueError, match="Two volumes can't both be mounted at /data/one"):
      create_volume(application.id, "three", "/data/one")
    patch_volume(one.id, {"path": "/data/one"})
    with pytest.raises(ValueError, match="Invalid volume path: '/my data'"):
      capture_deploy_config(application.id).check_deployable()
    patch_volume(two.id, {"path": "/data/two"})
    capture_deploy_config(application.id).check_deployable()

  def test_patch_file_refuses_invalid_path_or_content(self, env):
    _, _, application, _ = env
    file = create_file(application.id, "/etc/app.conf", "ok")
    for fields in ({"path": "/etc/\x00.conf"}, {"path": "/etc/"}, {"content": "\ud800"}):
      with pytest.raises(ValueError):
        patch_file(file.id, fields)


class TestImportAndCloneTextInputs:
  def test_import_and_clone_round_trip_valid_utf8_and_normalize_volume_paths(self, env):
    _, project, application, _ = env
    patch_application(application.id, {"command": "echo café", "health_check": {**CUSTOM_HEALTH_CHECK, "command": "echo café"}})
    create_volume(application.id, "data", "/data/")
    create_file(application.id, "/data/app.conf", "hi 🚀")

    cloned_app = clone_application(project.name, application.name, project.name, "Web Clone")
    assert cloned_app.command == "echo café"
    cloned_project = clone_project(project.name, "Demo Clone", [application.name])
    assert cloned_project.application_count == 1

  @pytest.mark.parametrize("mutate", [
      lambda app: app.update(command='sh -c "unclosed'),
      lambda app: app.update(type="git", image=None, repo="https://github.com/u/r.git", path="Docker\nfile"),
      lambda app: app["volumes"].extend([{"name": "a", "path": "/data", "backup_schedule": None, "backup_command": None,
                                          "restore_command": None},
                                         {"name": "b", "path": "/data/", "backup_schedule": None, "backup_command": None,
                                          "restore_command": None}]),
      lambda app: app["volumes"].append({"name": "root", "path": "/", "backup_schedule": None, "backup_command": None,
                                         "restore_command": None}),
      lambda app: app["files"].append({"path": "/etc/\x00.conf", "content": "x"}),
      lambda app: app["files"].append({"path": "/my app.conf", "content": "x"}),
      lambda app: app.update(command="echo 🚀"),
  ])
  def test_import_refuses_invalid_fields_in_application_and_project_exports(self, env, mutate):
    _, project, application, _ = env
    app_data = application_export(project.name, application.name)
    mutate(app_data["application"])
    with pytest.raises(ValueError):
      import_application(project.name, "Imported App", app_data)

    proj_data = project_export(project.name, [application.name])
    mutate(proj_data["project"]["applications"][0])
    with pytest.raises(ValueError):
      import_project("Imported Project", proj_data)


class TestReferenceExpansionInputs:
  def test_a_quote_from_a_reference_is_kept_in_an_env_and_refused_where_it_breaks_a_command(self, env):
    _, project, application, _ = env
    patch_global_env({"env": "GOOD=hello\nBAD_Q='\"unclosed'\nBAD_CMD='\"unclosed'"})
    patch_project(project.name, {"env": "P=${global.GOOD}"})
    patch_application(application.id, {"env": "A=${project.P}", "command": "echo ${global.GOOD}"})
    capture_deploy_config(application.id).check_deployable()

    patch_application(application.id, {"env": "A=${global.BAD_Q}", "command": ""})
    deploy = capture_deploy_config(application.id)
    deploy.check_deployable()
    assert deploy.env == (("A", '"unclosed'),)

    patch_application(application.id, {"env": "", "command": "echo ${global.BAD_CMD}"})
    with pytest.raises(ValueError, match="Invalid command"):
      capture_deploy_config(application.id).check_deployable()


class TestBackupNoteAndSettingsTextInputs:
  def test_backup_note_accepts_utf8_and_refuses_control_chars_and_surrogates(self):
    from services.backups.metadata import BackupMetadata
    assert validate_note("  Before upgrade 🚀  ") == "Before upgrade 🚀"
    assert encode_metadata(BackupMetadata(note="Before upgrade 🚀")) == '{"note": "Before upgrade 🚀"}'.encode("utf-8")
    for bad in ("line1\nline2", "a\x00b", "a\x7fb", "x" * 501, "half \ud800"):
      with pytest.raises(ValueError):
        validate_note(bad)
    with pytest.raises(ValueError):
      encode_metadata(BackupMetadata(note="half \ud800"))

  def test_settings_accepts_valid_values_and_refuses_control_chars_and_surrogates(self, db):
    settings = Settings()
    settings.set("s3", S3_GOOD)
    settings.set("notifications", {"discord_webhook": "https://discord.com/api/webhooks/1/abc"})
    for section, bad in (
        ("s3", {**S3_GOOD, "access_key": "AK\nINJECT"}),
        ("s3", {**S3_GOOD, "secret_key": "SK\x00"}),
        ("s3", {**S3_GOOD, "bucket": "b\ud800"}),
        ("s3", {**S3_GOOD, "path": "p\r\nx"}),
        ("notifications", {"discord_webhook": "https://discord.test/hook\n"}),
        ("notifications", {"discord_webhook": "https://discord.test/\ud800"}),
    ):
      with pytest.raises(ValueError):
        settings.set(section, bad)
