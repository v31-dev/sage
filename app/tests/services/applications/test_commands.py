import re

import pytest

from services.applications import commands
from services.applications.commands import (attach_container, check_application_deletion, create_application, create_file, create_project,
                                            create_volume, delete_application, delete_file, delete_project, delete_volume, detach_container,
                                            patch_application, patch_file, patch_global_env, patch_project, patch_volume)
from services.applications.transfer import application_export, project_export
from services.builds.commands import begin_build
from services.db.models import Application, Backup, Build, Container, ContainerEvent, Domain, DomainCaller, File, GlobalEnv, Project, Volume, Worker
from services.updates import UpdateSource
from utils.errors import Conflict

GIT = {"type": "git", "repo": "https://github.com/user/repo.git", "path": "docker/Dockerfile", "args": "A=1",
       "build_secrets": "S=1"}
GIT_FIELDS = ("image", "repo", "path", "args", "build_secrets")
HEALTH_CHECK = {"mode": "custom", "command": "true", "interval": 30, "timeout": 30, "retries": 3, "start_period": 0}


def stored(row):
  return type(row).get_by_id(row.get_id())


def fields(row, names):
  return tuple(getattr(row, name) for name in names)


class TestGlobalEnv:
  def test_it_is_one_row_saved_encrypted_and_empty_at_first(self, db):
    assert (GlobalEnv.select().count(), GlobalEnv.get_by_id(1).env) == (1, None)
    patch_global_env({"env": " A=1\nB=2 "})
    assert stored(GlobalEnv.get_by_id(1)).env == "A=1\nB=2"
    assert "A=1" not in db.execute_sql('SELECT "env" FROM "globalenv"').fetchone()[0]

  def test_an_invalid_env_or_another_field_is_refused(self, db, signals):
    with pytest.raises(ValueError, match="^Environment variables must contain lines in KEY=value format"):
      patch_global_env({"env": "9BAD=1"})
    with pytest.raises(ValueError, match="Unknown fields: id."):
      patch_global_env({"id": 2})
    assert (GlobalEnv.get_by_id(1).env, signals) == (None, [])

  def test_a_change_tells_the_page_of_every_application_and_no_change_says_nothing(self, application, signals):
    other = create_project("Other")
    Application.create(project=other, name="api", label="API", image="nginx")
    patch_global_env({"env": "A=1"})
    assert {signal for signal in signals if signal[0] == UpdateSource.APPLICATION} == {
        (UpdateSource.APPLICATION, "demo/web"), (UpdateSource.APPLICATION, "other/api")}
    signals.clear()
    patch_global_env({"env": "A=1 "})
    assert signals == []


class TestProject:
  def test_it_is_named_from_its_trimmed_label(self, db):
    project = create_project("  My Shop 2 ", " Sells things ")
    assert (stored(project).name, stored(project).label, stored(project).description) == ("myshop2", "My Shop 2", "Sells things")

  def test_a_label_that_gives_no_name_is_refused(self, db):
    with pytest.raises(ValueError, match="does not produce a valid name"):
      create_project("123")

  def test_a_second_project_with_the_same_name_is_refused(self, project):
    with pytest.raises(Conflict, match="A project named 'demo' already exists."):
      create_project("De-mo")

  def test_patches_of_different_fields_keep_each_other(self, project):
    patch_project("demo", {"label": "From the first"})
    patch_project("demo", {"description": "From the second"})
    assert (stored(project).label, stored(project).description) == ("From the first", "From the second")

  def test_a_blank_label_is_refused_as_on_creation(self, project, signals):
    with pytest.raises(ValueError, match="^label is required.$"):
      patch_project("demo", {"label": "   ", "description": "Changed"})
    assert (stored(project).label, stored(project).description, signals) == ("Demo", None, [])

  def test_an_invalid_env_is_refused_and_nothing_of_the_patch_is_written(self, project, signals):
    with pytest.raises(ValueError, match="^Environment variables must contain lines in KEY=value format"):
      patch_project("demo", {"label": "Renamed", "env": "9BAD=1"})
    assert (stored(project).label, stored(project).env) == ("Demo", None)
    assert signals == []

  def test_a_patch_tells_the_page_of_each_of_its_applications(self, application, signals):
    patch_project("demo", {"label": "Renamed"})
    assert signals == [(UpdateSource.APPLICATION, "demo/web")]

  def test_a_patch_that_changes_nothing_says_nothing(self, application, signals):
    patch_project("demo", {"label": " Demo "})
    assert signals == []

  def test_an_unknown_field_is_refused(self, project):
    with pytest.raises(ValueError, match="Unknown fields: name."):
      patch_project("demo", {"name": "other"})

  def test_a_required_field_cannot_be_cleared(self, project):
    with pytest.raises(ValueError, match="label is required."):
      patch_project("demo", {"label": None})

  def test_a_missing_project_is_not_found(self, db):
    with pytest.raises(LookupError, match="Project not found."):
      patch_project("nope", {"label": "x"})

  def test_a_project_with_applications_cannot_be_deleted_and_one_without_can(self, application):
    with pytest.raises(Conflict, match="A project with applications can't be deleted."):
      delete_project("demo")

    delete_application(application.id)
    delete_project("demo")

    assert not Project.select().exists()


class TestApplication:
  def test_it_is_named_from_its_label_and_counted_in_its_project(self, project, signals):
    application = create_application("demo", " Web App ")
    create_application("demo", "Api")

    assert (stored(application).name, stored(application).label) == ("webapp", "Web App")
    assert stored(project).application_count == 2
    assert signals == [(UpdateSource.APPLICATION, "demo/webapp"), (UpdateSource.APPLICATION, "demo/api")]

  def test_it_runs_the_source_it_is_given_checked_as_an_edit_checks_it(self, project):
    docker = create_application("demo", "Web", source={"image": " nginx:1 ", "repo": "https://github.com/o/r.git"})
    git = create_application("demo", "Api", source={"type": "git", "image": "nginx", "repo": "https://github.com/o/api.git"})
    bare = create_application("demo", "Bare")

    assert [(app.type, app.image, app.repo, app.path) for app in map(stored, (docker, git, bare))] == [
        ("docker", "nginx:1", None, "Dockerfile"),
        ("git", None, "https://github.com/o/api.git", "Dockerfile"),
        ("docker", None, None, "Dockerfile"),
    ]

  @pytest.mark.parametrize("source, error", [
      ({"image": "bad image"}, "Invalid image reference"),
      ({"type": "git", "repo": "not-a-repo"}, "Invalid Git repository URL"),
  ])
  def test_a_bad_source_is_refused_and_nothing_is_created(self, project, source, error):
    with pytest.raises(ValueError, match=error):
      create_application("demo", "Web", source=source)
    assert not Application.select().exists()

  def test_a_second_application_with_the_same_name_in_the_project_is_refused(self, application):
    with pytest.raises(Conflict, match="An application named 'web' already exists in this project."):
      create_application("demo", "Web")
    assert stored(application.project).application_count == 0

  def test_an_application_in_a_missing_project_is_not_found(self, db):
    with pytest.raises(LookupError, match="Project not found."):
      create_application("nope", "Web")

  def test_deleting_it_uncounts_it_and_takes_its_volumes_and_builds(self, project, signals):
    application = create_application("demo", "Web")
    create_volume(application.id, "data", "/data")
    Worker.create(hostname="w1", subdomain="red", builds=True)
    begin_build("b1", application.id, "w1", "", "h")
    signals.clear()

    delete_application(application.id)

    assert stored(project).application_count == 0
    assert not Volume.select().exists() and not Build.select().exists()
    assert signals == [(UpdateSource.APPLICATION, "demo/web"), (UpdateSource.WORKER_CONTAINERS, "w1")]

  def test_deleting_one_a_domain_allows_tells_the_domains_pages(self, application, worker, signals):
    caller = create_application("demo", "Api")
    owner = Container.create(application=application, worker=worker)
    domain = Domain.create(name="db", type="tcp", port=5432, container=owner, namespace_worker=worker)
    DomainCaller.create(domain=domain, application=caller)
    signals.clear()

    delete_application(caller.id)

    assert not DomainCaller.select().exists()
    assert signals == [(UpdateSource.APPLICATION, "demo/api"), (UpdateSource.DOMAINS, None),
                       (UpdateSource.APPLICATION, "demo/web"), (UpdateSource.WORKER_CONTAINERS, "w1")]

  def test_relabelling_one_a_domain_allows_tells_the_domains_pages(self, application, worker, signals):
    caller = create_application("demo", "Api")
    owner = Container.create(application=application, worker=worker)
    DomainCaller.create(domain=Domain.create(name="db", type="tcp", port=5432, container=owner, namespace_worker=worker),
                        application=caller)
    signals.clear()

    patch_application(caller.id, {"label": "Backend"})

    assert signals == [(UpdateSource.APPLICATION, "demo/api"), (UpdateSource.DOMAINS, None),
                       (UpdateSource.APPLICATION, "demo/web"), (UpdateSource.WORKER_CONTAINERS, "w1")]

  def test_one_with_containers_cannot_be_deleted(self, application, worker):
    assert check_application_deletion(application.id).id == application.id
    attach_container(application.id, worker.hostname)
    for refused in (check_application_deletion, delete_application):
      with pytest.raises(Conflict, match="An application with containers can't be deleted."):
        refused(application.id)
    assert Application.select().exists()
    with pytest.raises(LookupError):
      check_application_deletion(application.id + 1)

  def test_switching_to_git_keeps_the_git_inputs_and_drops_the_image(self, application):
    patch_application(application.id, GIT)
    assert fields(stored(application), GIT_FIELDS) == (None, GIT["repo"], "docker/Dockerfile", "A=1", "S=1")

  def test_a_later_patch_of_another_field_keeps_the_git_inputs_a_stale_view_did_not_have(self, application):
    stale = Application.get_by_id(application.id)
    patch_application(application.id, GIT)

    patch_application(stale.id, {"label": "Renamed"})

    assert fields(stored(application), GIT_FIELDS) == (None, GIT["repo"], "docker/Dockerfile", "A=1", "S=1")
    assert stored(application).label == "Renamed"

  def test_a_patch_of_another_field_leaves_the_type_fields_as_they_are_stored(self, application):
    Application.update(repo=GIT["repo"]).where(Application.id == application.id).execute()

    patch_application(application.id, {"label": "Renamed"})

    assert stored(application).repo == GIT["repo"]

  def test_git_inputs_sent_to_a_docker_application_are_dropped(self, application):
    patch_application(application.id, {"repo": GIT["repo"], "args": "A=1", "path": "other/Dockerfile"})
    assert fields(stored(application), GIT_FIELDS) == ("nginx", None, "Dockerfile", None, None)

  def test_switching_back_to_docker_drops_the_git_inputs(self, application):
    patch_application(application.id, GIT)
    patch_application(application.id, {"type": "docker", "image": " nginx:1.27 "})
    assert fields(stored(application), GIT_FIELDS) == ("nginx:1.27", None, "Dockerfile", None, None)

  @pytest.mark.parametrize("patch, message", [
      ({"image": "nginx latest"}, "Invalid image reference"),
      ({"type": "git", "repo": "git@github.com:user/repo.git"}, "Invalid Git repository URL"),
      ({"type": "bogus"}, "Invalid choice 'bogus'"),
      ({"env": "9BAD=1"}, "^Environment variables must contain"),
      ({"type": "git", "args": "9BAD=1"}, "^Build arguments must contain"),
      ({"type": "git", "build_secrets": "9BAD=1"}, "^Build secrets must contain"),
      ({"label": "   "}, "^label is required.$"),
  ])
  def test_an_invalid_value_is_refused_and_nothing_of_the_patch_is_written(self, application, signals, patch, message):
    with pytest.raises(ValueError, match=message):
      patch_application(application.id, {"label": "Renamed", **patch})
    assert (stored(application).label, stored(application).type, stored(application).image) == ("Web", "docker", "nginx")
    assert signals == []

  def test_a_patch_tells_the_application_and_the_workers_it_runs_on(self, application, worker, signals):
    attach_container(application.id, worker.hostname)
    signals.clear()

    patch_application(application.id, {"label": "Renamed"})

    assert signals == [(UpdateSource.APPLICATION, "demo/web"), (UpdateSource.WORKER_CONTAINERS, "w1"),
                       (UpdateSource.DOMAINS, None)]


class TestVolume:
  def test_it_is_created_trimmed_without_a_schedule(self, application, signals):
    volume = create_volume(application.id, " data ", " /data ")
    assert (stored(volume).name, stored(volume).path, stored(volume).backup_schedule) == ("data", "/data", None)
    assert signals == [(UpdateSource.APPLICATION, "demo/web")]

  @pytest.mark.parametrize("name, path, schedule, error, message", [
      ("data", "data", None, ValueError, "Invalid volume path"),
      ("data", "/data", {"every": "day", "hour": 24, "minute": 0}, ValueError, "hour must be from 0 to 23"),
      (None, "/data", None, ValueError, "name is required."),
      ("Data", "/data", None, ValueError, "Invalid name"),
  ])
  def test_an_invalid_volume_is_refused(self, application, name, path, schedule, error, message):
    with pytest.raises(error, match=message):
      create_volume(application.id, name, path, schedule)
    assert not Volume.select().exists()

  def test_its_commands_are_stored_trimmed_with_their_lines(self, application):
    volume = create_volume(application.id, "dump", "/dump", None, " pg_dump -f /dump/db.sql\nsync \n", " psql -f /dump/db.sql ")
    assert (stored(volume).backup_command, stored(volume).restore_command) == ("pg_dump -f /dump/db.sql\nsync",
                                                                               "psql -f /dump/db.sql")

  @pytest.mark.parametrize("backup_command", [None, "", "  "])
  def test_a_restore_command_without_a_backup_command_is_refused(self, application, backup_command):
    with pytest.raises(ValueError, match="A restore command needs a backup command."):
      create_volume(application.id, "dump", "/dump", None, backup_command, "psql -f /dump/db.sql")
    assert not Volume.select().exists()

  def test_a_patch_that_leaves_a_restore_command_without_a_backup_command_is_refused_whole(self, application):
    volume = create_volume(application.id, "dump", "/dump", None, "pg_dump -f /dump/db.sql", "psql -f /dump/db.sql")

    with pytest.raises(ValueError, match="A restore command needs a backup command."):
      patch_volume(volume.id, {"name": "dumps", "backup_command": " "})
    assert (stored(volume).name, stored(volume).backup_command) == ("dump", "pg_dump -f /dump/db.sql")

    patch_volume(volume.id, {"backup_command": None, "restore_command": ""})
    assert (stored(volume).backup_command, stored(volume).restore_command) == (None, "")

  def test_a_second_volume_with_the_same_name_is_refused_on_create_and_on_rename(self, application):
    create_volume(application.id, "data", "/data")
    other = create_volume(application.id, "logs", "/logs")

    with pytest.raises(Conflict, match="A volume named 'data' already exists in this application."):
      create_volume(application.id, "data", "/other")
    with pytest.raises(Conflict, match="A volume named 'data' already exists in this application."):
      patch_volume(other.id, {"name": "data"})

  @pytest.mark.parametrize("status, refused", [("running", True), ("succeeded", False), ("failed", False)])
  def test_one_with_a_backup_being_taken_cannot_be_deleted(self, application, status, refused):
    volume = create_volume(application.id, "data", "/data")
    Backup.create(s3_path="k", storage_id="s1", type="application", source_volume_id=volume.id, source_volume_name="data",
                  application=application, status=status)
    if refused:
      with pytest.raises(Conflict, match="A volume with a backup being taken can't be deleted."):
        delete_volume(volume.id)
    else:
      delete_volume(volume.id)
    assert Volume.select().exists() is refused

  def test_a_rename_keeps_its_identity(self, application):
    volume = create_volume(application.id, "data", "/data", {"every": "day", "hour": 3, "minute": 0})

    patch_volume(volume.id, {"name": "files", "backup_schedule": None})

    renamed = stored(volume)
    assert (renamed.id, renamed.name, renamed.path, renamed.backup_schedule) == (volume.id, "files", "/data", None)

  def test_its_response_headers_are_stored_as_their_changes_and_kept_by_a_patch_of_another_field(self, application):
    commands.patch_application(application.id, {"response_headers": {"referrer-policy": "same-origin", "Permissions-Policy": None,
                                                                     "X-App": " v1 "}})
    commands.patch_application(application.id, {"label": "Web 2"})
    assert stored(application).response_headers == {"Referrer-Policy": "same-origin", "X-App": "v1"}

  def test_a_csp_the_application_sends_itself_is_stored_and_its_echo_changes_nothing(self, application):
    commands.patch_application(application.id, {"response_headers": {"Content-Security-Policy": None}})
    assert stored(application).response_headers == {"Content-Security-Policy": None}
    assert commands.patch_application(application.id, {"response_headers": {"Content-Security-Policy": None}}) == set()

  def test_it_returns_the_fields_it_changed(self, application):
    assert commands.patch_application(application.id, {"response_headers": {"X-App": "v1"}}) == {"response_headers"}
    assert commands.patch_application(application.id, {"label": "Web 2", "response_headers": {
        "X-Frame-Options": "DENY", "X-App": "v1"}}) == {"label"}
    assert commands.patch_application(application.id, {"label": "Web 2"}) == set()

  @pytest.mark.parametrize("cleared", [None, {}])
  def test_clearing_them_goes_back_to_the_defaults(self, application, cleared):
    commands.patch_application(application.id, {"response_headers": {"X-App": "v1"}})
    commands.patch_application(application.id, {"response_headers": cleared})
    assert stored(application).response_headers is None

  def test_a_header_sage_cannot_send_is_refused_and_nothing_of_the_patch_is_written(self, application):
    with pytest.raises(ValueError, match="Invalid header name"):
      commands.patch_application(application.id, {"label": "Changed", "response_headers": {"X-Bad Name": "v"}})
    assert (stored(application).label, stored(application).response_headers) == ("Web", None)

  def test_its_health_check_is_stored_checked_and_cleared_back_to_the_images_own(self, application):
    assert commands.patch_application(application.id, {"health_check": {**HEALTH_CHECK, "command": " true "}}) == {"health_check"}
    commands.patch_application(application.id, {"label": "Web 2"})
    assert stored(application).health_check == HEALTH_CHECK
    commands.patch_application(application.id, {"health_check": None})
    assert stored(application).health_check is None

  def test_a_health_check_refused_writes_nothing_of_the_patch(self, application):
    with pytest.raises(ValueError, match="retries must be a whole number"):
      commands.patch_application(application.id, {"label": "Changed", "health_check": {**HEALTH_CHECK, "retries": 0}})
    assert (stored(application).label, stored(application).health_check) == ("Web", None)

  def test_its_limits_are_stored_checked_and_cleared(self, application):
    assert commands.patch_application(application.id, {"memory_limit_mb": 512, "cpu_limit": 1.26}) == {
        "memory_limit_mb", "cpu_limit"}
    assert (stored(application).memory_limit_mb, stored(application).cpu_limit) == (512, 1.3)
    commands.patch_application(application.id, {"memory_limit_mb": None, "cpu_limit": None})
    assert (stored(application).memory_limit_mb, stored(application).cpu_limit) == (None, None)
    with pytest.raises(ValueError, match="at least 6"):
      commands.patch_application(application.id, {"label": "Changed", "memory_limit_mb": 5})
    assert stored(application).label == "Web"

  @pytest.mark.parametrize("value", [None, "true", 1])
  def test_emergency_mode_is_on_or_off_and_nothing_else(self, application, value):
    assert commands.patch_application(application.id, {"emergency_mode": True}) == {"emergency_mode"}
    assert stored(application).emergency_mode is True
    with pytest.raises(ValueError):
      commands.patch_application(application.id, {"label": "Changed", "emergency_mode": value})
    assert (stored(application).label, stored(application).emergency_mode) == ("Web", True)

  def test_a_patched_schedule_is_checked_and_stored_with_its_fields_in_order(self, application):
    volume = create_volume(application.id, "data", "/data")
    with pytest.raises(ValueError, match="every 1, 2, 3, 4, 6, 8 or 12 hours"):
      patch_volume(volume.id, {"backup_schedule": {"every": "hours", "interval": 5, "minute": 0}})
    assert stored(volume).backup_schedule is None
    patch_volume(volume.id, {"backup_schedule": {"minute": 0, "hour": 3, "weekday": 7, "every": "week"}})
    assert list(stored(volume).backup_schedule.items()) == [("every", "week"), ("weekday", 7), ("hour", 3), ("minute", 0)]

  def test_a_patch_that_changes_nothing_says_nothing(self, application, signals):
    volume = create_volume(application.id, "data", "/data", {"minute": 15, "interval": 6, "every": "hours"})
    signals.clear()

    patch_volume(volume.id, {"name": "data", "path": " /data ", "backup_schedule": {"every": "hours", "minute": 15, "interval": 6}})

    assert signals == [] and list(stored(volume).backup_schedule) == ["every", "interval", "minute"]

  def test_deleting_it_tells_its_application(self, application, signals):
    volume = create_volume(application.id, "data", "/data")
    delete_volume(volume.id)
    assert not Volume.select().exists()
    assert signals[-1] == (UpdateSource.APPLICATION, "demo/web")

  def test_each_change_tells_the_workers_its_containers_run_on_whose_config_it_changes(self, application, worker, signals):
    Container.create(application=application, worker=worker)
    told = [(UpdateSource.APPLICATION, "demo/web"), (UpdateSource.WORKER_CONTAINERS, "w1"), (UpdateSource.DOMAINS, None)]

    volume = create_volume(application.id, "data", "/data")
    assert signals == told
    signals.clear()
    patch_volume(volume.id, {"path": "/srv"})
    assert signals == told
    signals.clear()
    delete_volume(volume.id)
    assert signals == told


class TestContainer:
  def test_attaching_counts_it_and_tells_its_pages(self, application, worker, signals):
    container = attach_container(application.id, worker.hostname)

    assert stored(application).container_count == 1
    assert stored(container).worker_id == "w1"
    assert signals == [(UpdateSource.APPLICATION, "demo/web"), (UpdateSource.WORKER_CONTAINERS, "w1"),
                       (UpdateSource.DOMAINS, None)]

  def test_a_second_container_on_the_same_worker_is_refused(self, application, worker):
    attach_container(application.id, worker.hostname)
    with pytest.raises(Conflict, match="Container already exists on worker 'w1'."):
      attach_container(application.id, worker.hostname)
    assert stored(application).container_count == 1

  def test_a_worker_being_removed_is_refused(self, application, worker):
    worker.removing = True
    worker.save()
    with pytest.raises(Conflict, match="Worker 'w1' is being removed, so it can't take containers."):
      attach_container(application.id, worker.hostname)
    assert stored(application).container_count == 0

  def test_a_missing_worker_is_not_found(self, application):
    with pytest.raises(LookupError, match="Worker with hostname 'nobody' not found."):
      attach_container(application.id, "nobody")

  def test_detaching_uncounts_it_deletes_its_domains_and_keeps_its_events(self, application, worker, signals):
    container = attach_container(application.id, worker.hostname)
    other = attach_container(application.id, Worker.create(hostname="w2", subdomain="blue").hostname)
    linked = Domain.create(name="shop", type="public", port=80, container=container)
    kept = Domain.create(name="other", type="public", port=80, container=other)
    ContainerEvent.create(container=container, subject_id=container.id, action="deploy", transition="succeeded",
                          application_name="demo-web", worker_hostname="w1")
    signals.clear()

    assert detach_container(container.id) == [linked.id]

    assert stored(application).container_count == 1
    assert [domain.id for domain in Domain.select()] == [kept.id]
    assert ContainerEvent.get().container_id is None
    assert signals == [(UpdateSource.APPLICATION, "demo/web"), (UpdateSource.WORKER_CONTAINERS, "w1"),
                       (UpdateSource.DOMAINS, None)]

  def test_detaching_a_missing_container_is_not_found(self, db):
    with pytest.raises(LookupError, match="Container not found."):
      detach_container("0123456789abcdef")


class TestTransaction:
  def test_a_command_inside_another_transaction_is_refused(self, project):
    with Project._meta.database.atomic():
      with pytest.raises(RuntimeError, match="runs in its own transaction"):
        patch_project("demo", {"label": "Renamed"})
    assert stored(project).label == "Demo"

  def test_a_membership_write_that_fails_leaves_neither_the_row_nor_the_count_and_says_nothing(
          self, application, worker, signals, monkeypatch):
    def fail(application_id):
      raise RuntimeError("planted")
    monkeypatch.setattr(commands, "_count_containers", fail)

    with pytest.raises(RuntimeError, match="planted"):
      attach_container(application.id, worker.hostname)

    assert not Container.select().exists()
    assert signals == []

  def test_a_worker_row_is_left_alone(self, application, worker):
    attach_container(application.id, worker.hostname)
    assert Worker.select().count() == 1


class TestFile:
  def test_it_is_created_with_its_path_trimmed_and_its_content_as_written_and_encrypted(self, application, signals, db):
    file = create_file(application.id, " /etc/app.conf ", "  key: ${app.KEY}\n\n")
    assert (stored(file).path, stored(file).content) == ("/etc/app.conf", "  key: ${app.KEY}\n\n")
    assert "key:" not in db.execute_sql('SELECT "content" FROM "file"').fetchone()[0]
    assert signals == [(UpdateSource.APPLICATION, "demo/web")]

  @pytest.mark.parametrize("path, content, message", [
      ("etc/app.conf", "", "Invalid file path"),
      ("/etc/", "", "Invalid file path"),
      (None, "", "Invalid file path"),
      ("/app.conf", None, "must be text"),
      ("/app.conf", "x" * (256 * 1024 + 1), "at most 256 KiB"),
  ])
  def test_an_invalid_file_is_refused(self, application, signals, path, content, message):
    with pytest.raises(ValueError, match=message):
      create_file(application.id, path, content)
    assert not File.select().exists()
    assert signals == []

  def test_a_second_file_at_the_same_path_is_refused_on_create_and_on_move(self, application):
    create_file(application.id, "/a.conf", "")
    other = create_file(application.id, "/b.conf", "")

    with pytest.raises(Conflict, match="A file at /a.conf already exists in this application."):
      create_file(application.id, "/a.conf", "x")
    with pytest.raises(Conflict, match="A file at /a.conf already exists in this application."):
      patch_file(other.id, {"path": "/a.conf"})

  def test_a_file_and_a_volume_cant_share_a_path_or_go_under_a_file_whichever_comes_second(self, application):
    file = create_file(application.id, "/etc/app.conf", "")
    volume = create_volume(application.id, "data", "/data")

    for refused in (lambda: create_volume(application.id, "conf", "/etc/app.conf"),
                    lambda: patch_volume(volume.id, {"path": "/etc/app.conf/"}),
                    lambda: create_file(application.id, "/data", ""),
                    lambda: patch_file(file.id, {"path": "/data"})):
      with pytest.raises(ValueError, match="mounted"):
        refused()
    assert ([stored(row).path for row in (file, volume)], Volume.select().count(), File.select().count()) == (
        ["/etc/app.conf", "/data"], 1, 1)
    create_file(application.id, "/data/app.conf", "")

  def test_an_applications_files_hold_at_most_1_mib_together(self, application):
    file = create_file(application.id, "/a", "x" * 128 * 1024)
    for path in ("/b", "/c", "/d"):
      create_file(application.id, path, "x" * 256 * 1024)
    with pytest.raises(ValueError, match="at most 1 MiB together"):
      create_file(application.id, "/e", "x" * (128 * 1024 + 1))
    patch_file(file.id, {"content": "x" * 256 * 1024})
    with pytest.raises(ValueError, match="at most 1 MiB together"):
      create_file(application.id, "/e", "x")
    create_file(application.id, "/e", "")
    assert (File.select().count(), len(stored(file).content)) == (5, 256 * 1024)

  def test_a_patch_keeps_its_identity_and_one_that_changes_nothing_tells_no_page(self, application, signals):
    file = create_file(application.id, "/app.conf", "a")
    signals.clear()

    patch_file(file.id, {"path": "/app.conf", "content": "a"})
    assert signals == []
    patch_file(file.id, {"content": " b "})
    patch_file(file.id, {"path": " /other.conf "})
    assert (stored(file).id, stored(file).path, stored(file).content) == (file.id, "/other.conf", " b ")
    assert signals == [(UpdateSource.APPLICATION, "demo/web")] * 2

  def test_a_patch_of_another_field_is_refused(self, application):
    file = create_file(application.id, "/app.conf", "a")
    with pytest.raises(ValueError, match="Unknown fields: mode."):
      patch_file(file.id, {"mode": 0o644})

  def test_it_is_deleted_even_while_a_deploy_is_requested_and_goes_with_its_application(self, application, worker, signals):
    Container.create(application=application, worker=worker, intent="deploy")
    file = create_file(application.id, "/app.conf", "a")
    signals.clear()
    delete_file(file.id)
    assert not File.select().exists()
    assert (UpdateSource.APPLICATION, "demo/web") in signals

    create_file(application.id, "/app.conf", "a")
    Container.delete().execute()
    delete_application(application.id)
    assert not File.select().exists()


class TestImport:
  @pytest.fixture
  def shop(self, db):
    project = Project.create(name="shop", label="Shop", description="The shop", env="# shared\nDB=secret")
    api = Application.create(project=project, name="api", label="Renamed", type="git", image=None,
                             repo="https://github.com/user/api.git#main", path="build/Dockerfile", env="A=1 # note",
                             args="V=2", build_secrets="T=3", command="serve", response_headers={"X-App": "v1"})
    Application.create(project=project, name="web", label="Web", image="nginx")
    Volume.create(application=api, name="db", path="/var/lib/db", backup_schedule={"every": "day", "hour": 3, "minute": 0},
                  backup_command="pg_dump", restore_command="psql")
    File.create(application=api, path="/etc/api.conf", content="db: ${project.DB}\n")
    Container.create(application=api, worker=Worker.create(hostname="w1", subdomain="red"))
    return project

  @staticmethod
  def rows(project_name):
    """Each application of the project with its volumes and files, as an export file holds them."""
    return [(fields(application, ("name", "label", "description", *commands.IMPORTED_FIELDS, "response_headers")),
             [fields(volume, ("name", "path", "backup_schedule", "backup_command", "restore_command"))
              for volume in application.volumes.order_by(Volume.name)],
             [fields(file, ("path", "content")) for file in application.files.order_by(File.path)])
            for application in Application.select().join(Project).where(Project.name == project_name).order_by(Application.name)]

  def test_a_project_comes_back_under_its_new_label_with_its_description_applications_and_keys_only(self, shop, signals):
    project = commands.import_project(" Shop Copy ", project_export("shop", []))
    copy = stored(project)
    assert (copy.name, copy.label, copy.description, copy.env, copy.application_count) == (
        "shopcopy", "Shop Copy", "The shop", "# shared\nDB=", 2)
    imported = self.rows("shopcopy")
    assert [row[0][0] for row in imported] == ["api", "web"]
    assert imported[0][0][5:] == ("https://github.com/user/api.git#main", "build/Dockerfile", "A=", "V=", "T=", "serve",
                                  {"X-App": "v1"})
    assert [row[1:] for row in imported] == [row[1:] for row in self.rows("shop")]
    assert imported[0][2] == [("/etc/api.conf", "db: ${project.DB}\n")]
    assert Container.select().join(Application).where(Application.project == "shopcopy").count() == 0
    assert signals == [(UpdateSource.APPLICATION, "shopcopy/api"), (UpdateSource.APPLICATION, "shopcopy/web")]

  def test_an_application_comes_into_the_project_under_its_new_label(self, shop, project, signals):
    data = application_export("shop", "api")
    data["application"]["description"] = "The API"
    application = commands.import_application("demo", "Api Copy", data)
    assert (stored(application).name, stored(application).label, stored(application).description) == ("apicopy", "Api Copy", "The API")
    assert self.rows("demo")[0][1:] == self.rows("shop")[0][1:]
    assert (stored(project).application_count, stored(application).container_count) == (1, 0)
    assert signals == [(UpdateSource.APPLICATION, "demo/apicopy")]

  def test_a_name_taken_is_refused(self, shop, application):
    with pytest.raises(Conflict, match="A project named 'shop' already exists."):
      commands.import_project("Shop", project_export("shop", []))
    with pytest.raises(Conflict, match="An application named 'web' already exists in this project."):
      commands.import_application("demo", "Web", application_export("shop", "web"))

  def test_an_application_into_a_project_that_isnt_there_is_not_found(self, shop):
    with pytest.raises(LookupError):
      commands.import_application("missing", "Api", application_export("shop", "api"))

  @pytest.mark.parametrize("change, refusal", [
      (lambda f: f["project"]["applications"][1].update(image="bad image"), "Application 'web' in the file: Invalid image"),
      (lambda f: f["project"]["applications"][1].update(env="not a pair"), "Application 'web' in the file: Environment variables must contain"),
      (lambda f: f["project"]["applications"][1].update(type="helm"), "Application 'web' in the file: Invalid choice 'helm'"),
      (lambda f: f["project"]["applications"][1].update(name="We b"), "Application 'We b' in the file: Invalid name"),
      (lambda f: f["project"]["applications"][1].update(label=" "), "Application 'web' in the file: label is required."),
      (lambda f: f["project"]["applications"][0]["volumes"][0].update(path="relative"), "Application 'api' in the file: Invalid volume path"),
      (lambda f: f["project"]["applications"][0]["volumes"][0].update(backup_command=None),
       "Application 'api' in the file: A restore command needs a backup command."),
      (lambda f: f["project"]["applications"][0]["volumes"].append(dict(f["project"]["applications"][0]["volumes"][0])),
       "Application 'api' in the file: two volumes are named 'db'."),
      (lambda f: f["project"]["applications"][0]["files"][0].update(path="relative"), "Application 'api' in the file: Invalid file path"),
      (lambda f: f["project"]["applications"][0]["files"].append(dict(f["project"]["applications"][0]["files"][0])),
       "Application 'api' in the file: two files are at /etc/api.conf."),
      (lambda f: f["project"]["applications"][0]["files"][0].update(path="/var/lib/db"),
       "Application 'api' in the file: A file and a volume can't both be mounted at /var/lib/db."),
      (lambda f: f["project"]["applications"][1].update(name="api"), "More than one application in the file is named api."),
      (lambda f: f["project"].update(env="9BAD=1"), "Environment variables must contain"),
      (lambda f: f["project"]["applications"][0].update(extra=1), "An application in the file has unknown fields: extra."),
      (lambda f: f["project"]["applications"][1].update(health_check={"mode": "custom", "command": "true"}),
       "Application 'web' in the file: A health check's interval must be"),
      (lambda f: f["project"]["applications"][1].update(cpu_limit=0), "Application 'web' in the file: The CPU limit must be"),
  ])
  def test_a_file_with_a_value_refused_writes_nothing(self, shop, signals, change, refusal):
    data = project_export("shop", [])
    change(data)
    with pytest.raises(ValueError, match=re.escape(refusal)):
      commands.import_project("Copy", data)
    assert (Project.select().count(), Application.select().count(), Volume.select().count(), File.select().count()) == (1, 2, 1, 1)
    assert signals == []

  def test_a_file_from_before_files_imports_without_any(self, shop, project):
    data = application_export("shop", "api")
    del data["application"]["files"]
    application = commands.import_application("demo", "Api Copy", data)
    assert not application.files.exists()

  def test_a_file_of_the_other_kind_is_refused(self, shop, project):
    with pytest.raises(ValueError, match="This file holds a project, not an application."):
      commands.import_application("demo", "Copy", project_export("shop", []))


class TestClone:
  @pytest.fixture
  def shop(self, db):
    project = Project.create(name="shop", label="Shop", description="The shop", env="DB=secret")
    api = Application.create(project=project, name="api", label="API", image="api:1", env="A=1", description="The API")
    Application.create(project=project, name="web", label="Web", image="nginx")
    Volume.create(application=api, name="db", path="/var/lib/db")
    Container.create(application=api, worker=Worker.create(hostname="w1", subdomain="red"))
    return project

  def test_a_project_is_copied_under_its_new_label_with_the_applications_chosen_and_keys_only(self, shop, signals):
    clone = commands.clone_project("shop", "Shop Copy", ["api"])
    assert (clone.name, clone.label, clone.description, clone.env, clone.application_count) == (
        "shopcopy", "Shop Copy", "The shop", "DB=", 1)
    api = Application.get((Application.project == "shopcopy") & (Application.name == "api"))
    assert (api.image, api.env, [volume.name for volume in api.volumes], api.container_count) == ("api:1", "A=", ["db"], 0)
    assert signals == [(UpdateSource.APPLICATION, "shopcopy/api")]

  def test_a_project_is_copied_with_every_application_when_none_is_named(self, shop):
    assert commands.clone_project("shop", "Copy", []).application_count == 2

  def test_an_application_is_copied_into_its_project_or_another_under_its_new_label(self, shop, project):
    same = commands.clone_application("shop", "api", "shop", "API 2")
    other = commands.clone_application("shop", "api", "demo", "API")
    assert [(row.project_id, row.name, row.description, row.env) for row in (same, other)] == [
        ("shop", "api2", "The API", "A="), ("demo", "api", "The API", "A=")]
    assert (stored(shop).application_count, stored(project).application_count) == (3, 1)

  def test_a_copy_starts_with_emergency_mode_off(self, shop):
    Application.update(emergency_mode=True).where(Application.name == "api").execute()
    assert commands.clone_application("shop", "api", "shop", "API 2").emergency_mode is False

  def test_a_name_taken_where_it_goes_is_refused(self, shop):
    with pytest.raises(Conflict, match="An application named 'api' already exists in this project."):
      commands.clone_application("shop", "api", "shop", "API")
    with pytest.raises(Conflict, match="A project named 'shop' already exists."):
      commands.clone_project("shop", "Shop", [])

  @pytest.mark.parametrize("call", [
      lambda: commands.clone_project("missing", "Copy", []),
      lambda: commands.clone_project("shop", "Copy", ["missing"]),
      lambda: commands.clone_application("shop", "missing", "shop", "Copy"),
      lambda: commands.clone_application("shop", "api", "missing", "Copy"),
  ])
  def test_a_source_or_target_that_isnt_there_is_not_found(self, shop, call):
    with pytest.raises(LookupError):
      call()

  def test_the_applications_named_must_be_a_list_of_names(self, shop):
    with pytest.raises(ValueError, match="applications must be a list of application names."):
      commands.clone_project("shop", "Copy", "api")
