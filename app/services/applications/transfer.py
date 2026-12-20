"""The file a project or an application is exported to and imported from: its configuration with its variables' keys
and no values, its volumes and its files as written, without containers, Domains or volume data. A file is read in the shape this release
writes, less the fields an older release didn't write."""
import config
from services.applications.lookup import find_application
from services.db.models import Application, File, Project, Volume, db
from values.key_values import keys_only

_TEXT = (str,)
_OPTIONAL_TEXT = (str, type(None))
# Each level's fields and the types a value of it may have.
FIELDS = {
    "project": {"name": _TEXT, "label": _TEXT, "description": _OPTIONAL_TEXT, "env": _OPTIONAL_TEXT,
                "applications": (list,)},
    "application": {"name": _TEXT, "label": _TEXT, "description": _OPTIONAL_TEXT, "type": _TEXT,
                    "image": _OPTIONAL_TEXT, "repo": _OPTIONAL_TEXT, "path": _TEXT, "env": _OPTIONAL_TEXT,
                    "args": _OPTIONAL_TEXT, "build_secrets": _OPTIONAL_TEXT, "command": _OPTIONAL_TEXT,
                    "response_headers": (dict, type(None)), "health_check": (dict, type(None)),
                    "memory_limit_mb": (int, type(None)), "cpu_limit": (int, float, type(None)), "volumes": (list,),
                    "files": (list, type(None))},
    "volume": {"name": _TEXT, "path": _TEXT, "backup_schedule": (dict, type(None)), "backup_command": _OPTIONAL_TEXT,
               "restore_command": _OPTIONAL_TEXT},
    "file": {"path": _TEXT, "content": _TEXT},
}
# Exported with their keys and no values.
VARIABLES = ("env", "args", "build_secrets")
KINDS = {"project": "a project", "application": "an application"}


def _exported(level: str, row, **nested) -> dict:
  return {name: nested[name] if name in nested else keys_only(getattr(row, name)) if name in VARIABLES
          else getattr(row, name) for name in FIELDS[level]}


def _application(application: Application) -> dict:
  volumes = Volume.select().where(Volume.application == application.id).order_by(Volume.name)
  files = File.select().where(File.application == application.id).order_by(File.path)
  return _exported("application", application, volumes=[_exported("volume", volume) for volume in volumes],
                   files=[_exported("file", file) for file in files])


def project_export(project_name: str, application_names: list[str]) -> dict:
  """The project with the applications named, or all of them when none is; a LookupError for a project or an
  application that isn't there."""
  with db.atomic():
    project = Project.get_or_none(Project.name == project_name)
    if project is None:
      raise LookupError("Project not found.")
    applications = project.applications.order_by(Application.name)
    if application_names:
      applications = list(applications.where(Application.name.in_(application_names)))
      if len(applications) != len(set(application_names)):
        raise LookupError("Application not found.")
    return {"sage": config.VERSION, "kind": "project", "project": _exported(
        "project", project, applications=[_application(application) for application in applications])}


def application_export(project_name: str, application_name: str) -> dict:
  """The application; a LookupError when it isn't there."""
  with db.atomic():
    return {"sage": config.VERSION, "kind": "application",
            "application": _application(find_application(project_name, application_name))}


def _checked(level: str, value, where: str):
  """A ValueError naming what of `value` isn't the level's: exactly its fields, each of its type. A field missing whose
  type takes null is filled with null, its default, so an older release's file reads; any other missing is refused."""
  if not isinstance(value, dict):
    raise ValueError(f"{where} must be an object.")
  fields = FIELDS[level]
  if unknown := set(value) - set(fields):
    raise ValueError(f"{where} has unknown fields: {', '.join(sorted(unknown))}.")
  if missing := sorted(name for name, types in fields.items() if name not in value and type(None) not in types):
    raise ValueError(f"{where} is missing fields: {', '.join(missing)}.")
  for name in fields:
    value.setdefault(name, None)
  if wrong := [name for name, types in fields.items() if not isinstance(value[name], types)]:
    raise ValueError(f"{where} has fields of the wrong type: {', '.join(wrong)}.")


def read_file(data, kind: str) -> dict:
  """The project or the application (`kind`) an export file holds, its every level checked against `FIELDS`; a
  ValueError naming what doesn't fit."""
  if not isinstance(data, dict) or not isinstance(data.get("kind"), str) or data["kind"] not in KINDS:
    raise ValueError("The file isn't a Sage export.")
  if data["kind"] != kind:
    raise ValueError(f"This file holds {KINDS[data['kind']]}, not {KINDS[kind]}.")
  if set(data) != {"sage", "kind", kind}:
    raise ValueError(f"The file must hold only sage, kind and {kind}.")
  if kind == "project":
    _checked("project", data["project"], "The project in the file")
  for application in data["project"]["applications"] if kind == "project" else [data["application"]]:
    _checked("application", application, "An application in the file")
    for volume in application["volumes"]:
      _checked("volume", volume, f"A volume of application '{application['name']}' in the file")
    for file in application["files"] or []:
      _checked("file", file, f"A file of application '{application['name']}' in the file")
  return data[kind]
