"""The file a project or an application is exported to: its configuration with its variables' keys and no values, and
its volumes, without containers, Domains or volume data."""
import config
from services.applications.lookup import find_application
from services.db.models import Application, Project, Volume, db
from values.key_values import keys_only


def _application(application: Application) -> dict:
  volumes = Volume.select().where(Volume.application == application.id).order_by(Volume.name)
  return {
      "name": application.name,
      "label": application.label,
      "description": application.description,
      "type": application.type,
      "image": application.image,
      "repo": application.repo,
      "path": application.path,
      "env": keys_only(application.env),
      "args": keys_only(application.args),
      "build_secrets": keys_only(application.build_secrets),
      "command": application.command,
      "response_headers": application.response_headers,
      "volumes": [{"name": volume.name, "path": volume.path, "backup_schedule": volume.backup_schedule,
                   "backup_command": volume.backup_command, "restore_command": volume.restore_command}
                  for volume in volumes],
  }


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
    return {"sage": config.VERSION, "kind": "project", "project": {
        "name": project.name,
        "label": project.label,
        "description": project.description,
        "env": keys_only(project.env),
        "applications": [_application(application) for application in applications],
    }}


def application_export(project_name: str, application_name: str) -> dict:
  """The application; a LookupError when it isn't there."""
  with db.atomic():
    return {"sage": config.VERSION, "kind": "application",
            "application": _application(find_application(project_name, application_name))}
