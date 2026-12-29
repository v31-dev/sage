from services.applications.rules import (apply_type, validate_backup_schedule, validate_cpu_limit, validate_dockerfile_path, validate_emergency_mode,
                                         validate_health_check, validate_image, validate_memory_limit, validate_repo, validate_response_headers,
                                         validate_volume_commands)
from services.applications.transfer import application_export, project_export, read_file
from services.applications.updates import application_changed, build_hosts, container_changed, hosts_changed
from services.backups.catalog import UNFINISHED
from services.db.models import Application, Backup, Container, File, GlobalEnv, Project, Volume, Worker
from services.db.writes import get, merged, save_changes, trim, write
from services.domains.callers import allowing
from services.domains.updates import callers_changed
from utils.common import new_id
from utils.errors import Conflict
from values.commands import validate_command
from values.mounts import check_mounts, validate_file_content, validate_file_path, validate_volume_path
from values.names import derive_name

PROJECT_FIELDS = ("label", "description", "env")
APPLICATION_FIELDS = ("label", "description", "type", "image", "repo", "path", "env", "args", "build_secrets", "command",
                      "response_headers", "health_check", "memory_limit_mb", "cpu_limit", "emergency_mode")
SOURCE_FIELDS = ("type", "image", "repo", "path")
TYPE_FIELDS = {"type", "image", "repo", "path", "args", "build_secrets"}
VOLUME_FIELDS = ("name", "path", "backup_schedule", "backup_command", "restore_command")
FILE_FIELDS = ("path", "content")
# What an application in an export file sets besides its name, label, description, response headers and volumes.
IMPORTED_FIELDS = ("type", "image", "repo", "path", "env", "args", "build_secrets", "command")


def _shown_changed(application: Application, build_workers: set[str] | None = None, callers: list[str] | None = None):
  """What other pages show of the application (its label, its project's) changed, or it was deleted: its workers' and
  build workers' pages and those of the domains allowing it to call them. A deleted application's builds and callers go
  with it, so its delete passes them as they were."""
  hosts_changed(application, build_workers)
  callers_changed(allowing(application.id) if callers is None else callers)


def _count_applications(project_name: str):
  Project.update(application_count=Application.select().where(Application.project == project_name).count()).where(
      Project.name == project_name).execute()


def _count_containers(application_id: int):
  Application.update(container_count=Container.select().where(Container.application == application_id).count()).where(
      Application.id == application_id).execute()


def _checked_type(config: dict):
  """Clears in `config` what the other type uses and checks the image or repository and Dockerfile path left."""
  apply_type(config)
  validate_image(config["image"])
  validate_repo(config["repo"])
  validate_dockerfile_path(config["path"])


def _volume_values(name: str | None, path: str | None, backup_schedule: dict | None = None,
                   backup_command: str | None = None, restore_command: str | None = None) -> dict:
  """A new volume's values, trimmed and checked."""
  name, path, backup_command, restore_command = trim(name), trim(path), trim(backup_command), trim(restore_command)
  if name is None:
    raise ValueError("name is required.")
  validate_volume_commands(backup_command, restore_command)
  return {"name": name, "path": validate_volume_path(path), "backup_schedule": validate_backup_schedule(backup_schedule),
          "backup_command": backup_command, "restore_command": restore_command}


def _file_values(path: str | None, content) -> dict:
  """A file's values, checked; its content as it is, whitespace and all."""
  return {"path": validate_file_path(trim(path)), "content": validate_file_content(content)}


def _check_mounts(application_id: int):
  """Refuses, rolling the command back, unless the application's volumes and files as written can all be mounted."""
  check_mounts([path for path, in Volume.select(Volume.path).where(Volume.application == application_id).tuples()],
               list(File.select(File.path, File.content).where(File.application == application_id).tuples()))


def create_project(label: str, description: str | None = None) -> Project:
  label, description = trim(label), trim(description)
  name = derive_name(label)
  with write():
    if Project.select().where(Project.name == name).exists():
      raise Conflict(f"A project named '{name}' already exists.")
    return Project.create(name=name, label=label, description=description)


def patch_project(name: str, fields: dict) -> tuple[Project, set[str]]:
  with write():
    project = get(Project, Project.name == name)
    changed = save_changes(project, merged(project, fields, PROJECT_FIELDS))
    applications = list(project.applications) if changed else []
  for application in applications:
    _shown_changed(application)
  return project, changed


def patch_global_env(fields: dict) -> tuple[GlobalEnv, set[str]]:
  """Saves the global env (`env`); every application's inputs may read it, so their pages are sent again when it
  changed."""
  with write():
    global_env = GlobalEnv.get_by_id(1)
    changed = save_changes(global_env, merged(global_env, fields, ("env",)))
    applications = list(Application.select()) if changed else []
  for application in applications:
    _shown_changed(application)
  return global_env, changed


def delete_project(name: str):
  with write():
    project = get(Project, Project.name == name)
    if project.applications.exists():
      raise Conflict("A project with applications can't be deleted.")
    project.delete_instance()


def create_application(project_name: str, label: str, description: str | None = None,
                       source: dict | None = None) -> Application:
  """A new application named from `label`; `source`, any of `SOURCE_FIELDS`, says what it runs (a Docker image, or a
  Git repository and its Dockerfile path), checked as an edit checks it."""
  label, description = trim(label), trim(description)
  name = derive_name(label)
  source = source or {}
  config = {"type": trim(source.get("type")) or "docker", "image": trim(source.get("image")),
            "repo": trim(source.get("repo")), "path": trim(source.get("path")) or "Dockerfile"}
  _checked_type(config)
  with write():
    project = get(Project, Project.name == project_name)
    if project.applications.where(Application.name == name).exists():
      raise Conflict(f"An application named '{name}' already exists in this project.")
    application = Application.create(project=project, name=name, label=label, description=description, **config)
    _count_applications(project_name)
  application_changed(application)
  return application


def patch_application(application_id: int, fields: dict) -> set[str]:
  """The names of the fields it changed."""
  with write():
    application = get(Application, Application.id == application_id)
    config = merged(application, fields, APPLICATION_FIELDS)
    if TYPE_FIELDS & set(fields):
      _checked_type(config)
    if "command" in fields:
      config["command"] = validate_command(config["command"])
    if "response_headers" in fields:
      config["response_headers"] = validate_response_headers(config["response_headers"])
    if "health_check" in fields:
      config["health_check"] = validate_health_check(config["health_check"])
    if "memory_limit_mb" in fields:
      config["memory_limit_mb"] = validate_memory_limit(config["memory_limit_mb"])
    if "cpu_limit" in fields:
      config["cpu_limit"] = validate_cpu_limit(config["cpu_limit"])
    if "emergency_mode" in fields:
      config["emergency_mode"] = validate_emergency_mode(config["emergency_mode"])
    changed = save_changes(application, config)
  if changed:
    _shown_changed(application)
  return changed


def check_application_deletion(application_id: int) -> Application:
  """The application, which can be deleted: a LookupError when it is gone, a Conflict while it has containers."""
  application = get(Application, Application.id == application_id)
  if application.containers.exists():
    raise Conflict("An application with containers can't be deleted.")
  return application


def delete_application(application_id: int):
  """Deletes the application, refused as `check_application_deletion` says, with its volumes and builds."""
  with write():
    application = check_application_deletion(application_id)
    build_workers, callers = build_hosts(application_id), allowing(application_id)
    application.delete_instance()
    _count_applications(application.project_id)
  _shown_changed(application, build_workers, callers)


def create_volume(application_id: int, name: str, path: str, backup_schedule: dict | None = None,
                  backup_command: str | None = None, restore_command: str | None = None, volume_id: str | None = None) -> Volume:
  """A new volume; with `volume_id`, the one whose data is kept under that id, back in the configuration."""
  values = _volume_values(name, path, backup_schedule, backup_command, restore_command)
  with write():
    application = get(Application, Application.id == application_id)
    if application.volumes.where(Volume.name == values["name"]).exists():
      raise Conflict(f"A volume named '{values['name']}' already exists in this application.")
    if volume_id is not None and Volume.select().where(Volume.id == volume_id).exists():
      raise Conflict("This volume is already part of an application.")
    volume = Volume.create(application=application, id=volume_id or new_id(), **values)
    _check_mounts(application.id)
  hosts_changed(application)
  return volume


def patch_volume(volume_id: str, fields: dict) -> Volume:
  with write():
    volume = get(Volume, Volume.id == volume_id)
    config = merged(volume, fields, VOLUME_FIELDS)
    config["path"] = validate_volume_path(config["path"])
    config["backup_schedule"] = validate_backup_schedule(config["backup_schedule"])
    validate_volume_commands(config["backup_command"], config["restore_command"])
    if config["name"] != volume.name and Volume.select().where(
            (Volume.application == volume.application_id) & (Volume.name == config["name"])).exists():
      raise Conflict(f"A volume named '{config['name']}' already exists in this application.")
    changed = save_changes(volume, config)
    _check_mounts(volume.application_id)
  if changed:
    hosts_changed(volume.application)
  return volume


def delete_volume(volume_id: str):
  """Deletes the volume; refused while one of its backups is running, or while a Deploy asked of a container of its
  application isn't done (its intent)."""
  with write():
    volume = get(Volume, Volume.id == volume_id)
    if Backup.select().where((Backup.source_volume_id == volume_id) & Backup.status.in_(UNFINISHED)).exists():
      raise Conflict("A volume with a backup being taken can't be deleted.")
    if Container.select().where((Container.application == volume.application_id) & (Container.intent == "deploy")).exists():
      raise Conflict("A volume can be deleted only while every container of its application is stopped.")
    volume.delete_instance()
  hosts_changed(volume.application)


def create_file(application_id: int, path: str | None, content) -> File:
  values = _file_values(path, content)
  with write():
    application = get(Application, Application.id == application_id)
    if application.files.where(File.path == values["path"]).exists():
      raise Conflict(f"A file at {values['path']} already exists in this application.")
    file = File.create(application=application, **values)
    _check_mounts(application.id)
  hosts_changed(application)
  return file


def patch_file(file_id: str, fields: dict) -> File:
  if unknown := set(fields) - set(FILE_FIELDS):
    raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}.")
  with write():
    file = get(File, File.id == file_id)
    config = _file_values(fields.get("path", file.path), fields.get("content", file.content))
    if config["path"] != file.path and File.select().where(
            (File.application == file.application_id) & (File.path == config["path"])).exists():
      raise Conflict(f"A file at {config['path']} already exists in this application.")
    changed = save_changes(file, config)
    _check_mounts(file.application_id)
  if changed:
    hosts_changed(file.application)
  return file


def delete_file(file_id: str):
  """Deletes the file: a Deploy already requested mounts the content it read."""
  with write():
    file = get(File, File.id == file_id)
    file.delete_instance()
  hosts_changed(file.application)


def _import_application(project: Project, name: str, label: str | None, description: str | None,
                        content: dict) -> Application:
  """The application, its volumes and its files from what an export file holds of it, every value checked; a ValueError
  names the application."""
  try:
    if not label:
      raise ValueError("label is required.")
    config = {field: trim(content[field]) for field in IMPORTED_FIELDS}
    _checked_type(config)
    validate_command(config["command"])
    application = Application.create(project=project, name=name, label=label, description=description,
                                     response_headers=validate_response_headers(content["response_headers"]),
                                     health_check=validate_health_check(content["health_check"]),
                                     memory_limit_mb=validate_memory_limit(content["memory_limit_mb"]),
                                     cpu_limit=validate_cpu_limit(content["cpu_limit"]), **config)
    names = set()
    for volume in content["volumes"]:
      values = _volume_values(**volume)
      if values["name"] in names:
        raise ValueError(f"two volumes are named '{values['name']}'.")
      names.add(values["name"])
      Volume.create(application=application, **values)
    paths = set()
    for file in content["files"] or []:
      values = _file_values(**file)
      if values["path"] in paths:
        raise ValueError(f"two files are at {values['path']}.")
      paths.add(values["path"])
      File.create(application=application, **values)
    _check_mounts(application.id)
  except ValueError as error:
    raise ValueError(f"Application '{name}' in the file: {error}") from error
  return application


def import_project(label: str, data) -> Project:
  """A new project named from `label`, with the description, configuration, applications and volumes of an export file
  of a project; its applications keep their names."""
  content = read_file(data, "project")
  label = trim(label)
  name = derive_name(label)
  names = [application["name"] for application in content["applications"]]
  if repeated := sorted({application for application in names if names.count(application) > 1}):
    raise ValueError(f"More than one application in the file is named {', '.join(repeated)}.")
  with write():
    if Project.select().where(Project.name == name).exists():
      raise Conflict(f"A project named '{name}' already exists.")
    project = Project.create(name=name, label=label, description=trim(content["description"]), env=trim(content["env"]))
    applications = [_import_application(project, application["name"], trim(application["label"]),
                                        trim(application["description"]), application)
                    for application in content["applications"]]
    _count_applications(name)
  for application in applications:
    application_changed(application)
  return Project.get_by_id(name)


def import_application(project_name: str, label: str, data) -> Application:
  """A new application of the project, named from `label`, with the description, configuration and volumes of an
  export file of an application."""
  content = read_file(data, "application")
  label = trim(label)
  name = derive_name(label)
  with write():
    project = get(Project, Project.name == project_name)
    if project.applications.where(Application.name == name).exists():
      raise Conflict(f"An application named '{name}' already exists in this project.")
    application = _import_application(project, name, label, trim(content["description"]), content)
    _count_applications(project_name)
  application_changed(application)
  return application


def clone_project(project_name: str, label: str, application_names: list[str]) -> Project:
  """A new project named from `label`, imported from the project's export with the applications named, or all of
  them when none is."""
  if not isinstance(application_names, list) or not all(isinstance(name, str) for name in application_names):
    raise ValueError("applications must be a list of application names.")
  return import_project(label, project_export(project_name, application_names))


def clone_application(project_name: str, application_name: str, target_name: str, label: str) -> Application:
  """A new application of the project `target_name`, named from `label`, imported from the application's export."""
  return import_application(target_name, label, application_export(project_name, application_name))


def attach_container(application_id: int, worker_hostname: str) -> Container:
  with write():
    application = get(Application, Application.id == application_id)
    worker = Worker.get_or_none(Worker.hostname == worker_hostname)
    if worker is None:
      raise LookupError(f"Worker with hostname '{worker_hostname}' not found.")
    if worker.removing:
      raise Conflict(f"Worker '{worker_hostname}' is being removed, so it can't take containers.")
    if application.containers.where(Container.worker == worker).exists():
      raise Conflict(f"Container already exists on worker '{worker_hostname}'.")
    container = Container.create(application=application, worker=worker)
    _count_containers(application_id)
  container_changed(container)
  return container


def detach_container(container_id: str) -> list[str]:
  """Deletes the container's row with its domains, and returns their ids."""
  with write():
    container = get(Container, Container.id == container_id)
    domains = [domain.id for domain in container.domains]
    container.delete_instance()
    _count_containers(container.application_id)
  container_changed(container)
  return domains
