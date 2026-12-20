"""Projects and applications as their pages show them: an application around the payloads of its containers."""
from services.db.models import Application, File, GlobalEnv, Project, Volume
from values.headers import APPLICATION_OWN_HEADERS, SECURITY_HEADERS


def project_payload(project: Project) -> dict:
  """Its configuration and how many applications it has."""
  return {
      "name": project.name,
      "label": project.label,
      "description": project.description,
      "env": project.env,
      "application_count": project.application_count,
      "created_at": project.created_at,
      "updated_at": project.updated_at,
  }


def global_env_payload(global_env: GlobalEnv | None = None) -> dict:
  """The global env, the saved one when none is given."""
  global_env = global_env or GlobalEnv.get_by_id(1)
  return {"env": global_env.env, "updated_at": global_env.updated_at}


def application_summary(application: Application, active_count: int) -> dict:
  """The application as a list of applications shows it: what it runs, and how many of its containers are active: an
  application has no state of its own."""
  return {
      "id": application.id,
      "name": application.name,
      "label": application.label,
      "description": application.description,
      "type": application.type,
      "image": application.image,
      "repo": application.repo,
      "container_count": application.container_count,
      "active_count": active_count,
      "created_at": application.created_at,
      "updated_at": application.updated_at,
  }


def volume_payload(volume: Volume) -> dict:
  return {"id": volume.id, "name": volume.name, "path": volume.path, "backup_schedule": volume.backup_schedule,
          "backup_command": volume.backup_command, "restore_command": volume.restore_command,
          "created_at": volume.created_at, "updated_at": volume.updated_at}


def file_payload(file: File) -> dict:
  return {"id": file.id, "path": file.path, "content": file.content, "created_at": file.created_at,
          "updated_at": file.updated_at}


def application_payload(application: Application, volumes: list[Volume], files: list[File], containers: list[dict]) -> dict:
  """Its summary with the rest of its configuration, its project, volumes and files, and the payloads of its
  containers."""
  return {
      **application_summary(application, sum(container["view"]["headline"] == "active" for container in containers)),
      "path": application.path,
      "env": application.env,
      "args": application.args,
      "build_secrets": application.build_secrets,
      "command": application.command,
      "health_check": application.health_check,
      "memory_limit_mb": application.memory_limit_mb,
      "cpu_limit": application.cpu_limit,
      "emergency_mode": application.emergency_mode,
      "response_headers": {"defaults": SECURITY_HEADERS, "changes": application.response_headers or {},
                           "own_allowed": list(APPLICATION_OWN_HEADERS)},
      "project": {"name": application.project.name, "label": application.project.label},
      "volumes": [volume_payload(volume) for volume in volumes],
      "files": [file_payload(file) for file in files],
      "containers": containers,
  }
