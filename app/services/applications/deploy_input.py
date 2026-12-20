import hashlib
import json
from dataclasses import dataclass

from services.db.models import Application, File, GlobalEnv, Project, Volume, db
from values.key_values import without_keys
from values.names import qualified_name
from values.references import fill, fill_lines

# What Sage takes from an application's fields for its own pulls and builds, and never passes into its container:
# `GIT_AUTH_TOKEN` (a build secret BuildKit and `git ls-remote` read) and `DOCKER_AUTH_CONFIG` (a Docker `config.json`
# in its env, for its image's registries).
CREDENTIALS = ("GIT_AUTH_TOKEN", "DOCKER_AUTH_CONFIG")


@dataclass(frozen=True)
class ResolvedFields:
  """An application's env, build args, build secrets, command and files' content with their references filled in,
  its env without the credentials (`CREDENTIALS`), and its `DOCKER_AUTH_CONFIG`; `missing` names the references that
  weren't filled, left as they are."""
  env: str
  args: str
  build_secrets: str
  command: str
  missing: tuple[str, ...]
  docker_auth_config: str | None = None
  files: tuple[tuple[str, str, str], ...] = ()


def resolve_fields(env: str, args: str, build_secrets: str, command: str, project_env: str,
                   global_env: str, files: tuple[tuple[str, str, str], ...] = ()) -> ResolvedFields:
  """The fields with their references filled: the global env's lines from those above them, the project's env's from
  the global env and its own lines above, the application's env's from both and its own lines above, and the build
  args, build secrets, command and each file's content, (id, path, content), from all three. A reference missing in
  the global or project env counts only where its key is used."""
  _, global_values, _ = fill_lines(global_env, {}, "the global environment", own="global")
  _, project_values, _ = fill_lines(project_env, {"global": global_values}, "the project's environment", own="project")
  levels = {"global": global_values, "project": project_values}
  env, levels["app"], env_missing = fill_lines(env, levels, "Environment variables", own="app")
  args, _, args_missing = fill_lines(args, levels, "Build arguments")
  build_secrets, _, secrets_missing = fill_lines(build_secrets, levels, "Build secrets")
  command, command_missing = fill(command, levels, "Command")
  filled = [(file_id, path, fill(content, levels, f"File {path}")) for file_id, path, content in files]
  docker_auth_config = levels["app"].get("DOCKER_AUTH_CONFIG", ("", ()))[0] or None
  return ResolvedFields(without_keys(env, CREDENTIALS), args, build_secrets, command,
                        tuple(dict.fromkeys((*env_missing, *args_missing, *secrets_missing, *command_missing,
                                             *(name for _, _, (_, unset) in filled for name in unset)))),
                        docker_auth_config, tuple((file_id, path, content) for file_id, path, (content, _) in filled))


def parse_docker_auth_config(text: str) -> dict:
  """Parses and validates `DOCKER_AUTH_CONFIG` as a Docker `config.json` object, checking `cliPluginsExtraDirs` when
  present."""
  try:
    content = json.loads(text)
  except ValueError as error:
    raise ValueError("DOCKER_AUTH_CONFIG must be a Docker config.json: one JSON object on one line.") from error
  if not isinstance(content, dict):
    raise ValueError("DOCKER_AUTH_CONFIG must be a Docker config.json: one JSON object on one line.")
  extra = content.get("cliPluginsExtraDirs")
  if extra is not None and (not isinstance(extra, list) or not all(isinstance(item, str) for item in extra)):
    raise ValueError("DOCKER_AUTH_CONFIG cliPluginsExtraDirs must be a list of paths.")
  return content


@dataclass(frozen=True)
class DeployConfig:
  """An application's deploy inputs at one instant: a deploy reads this one view while edits stay instant and apply
  to the next deploy. `volumes` are (volume id, mount path) pairs, sorted; `files` (file id, mount path, content)
  triples by path, their content's references filled in; `health_check` is the check's fields as
  pairs (None for the image's own), and a limit None for none; `emergency_mode` deploys `sleep` in place of the
  application. The env, build args, build secrets and command have their references filled in (`resolve_fields`);
  `missing` names those that weren't. `docker_auth_config` authenticates its pull or its build's base images and is
  never part of its hash: rotating it changes nothing deployed.
  `content_hash` covers what changes the deployment; `qualified_name` only locates it."""
  qualified_name: str
  type: str
  image: str | None
  repo: str | None
  path: str
  env: str
  args: str
  build_secrets: str
  command: str
  volumes: tuple[tuple[str, str], ...]
  files: tuple[tuple[str, str, str], ...] = ()
  health_check: tuple[tuple[str, object], ...] | None = None
  memory_limit_mb: int | None = None
  cpu_limit: float | None = None
  emergency_mode: bool = False
  missing: tuple[str, ...] = ()
  docker_auth_config: str | None = None

  @property
  def content_hash(self) -> str:
    payload = json.dumps(
        {
            "type": self.type,
            "image": self.image,
            "repo": self.repo,
            "path": self.path,
            "env": self.env,
            "args": self.args,
            "build_secrets": self.build_secrets,
            "command": self.command,
            "volumes": [list(volume) for volume in self.volumes],
            "files": [list(file) for file in self.files],
            "health_check": dict(self.health_check) if self.health_check is not None else None,
            "memory_limit_mb": self.memory_limit_mb,
            "cpu_limit": self.cpu_limit,
            "emergency_mode": self.emergency_mode,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()

  def check_deployable(self):
    """ValueError unless the inputs can be deployed: a Docker application needs an image, a Git one its repository
    and Dockerfile path, and every reference needs what it refers to."""
    if self.type == "docker" and not (self.image or "").strip():
      raise ValueError("Docker applications must have an image specified.")
    if self.type == "git" and not ((self.repo or "").strip() and self.path.strip()):
      raise ValueError("Git applications must have a repo & path specified.")
    if self.missing:
      raise ValueError(f"These references aren't set: {', '.join(self.missing)}.")
    if self.docker_auth_config is not None:
      parse_docker_auth_config(self.docker_auth_config)


def capture_deploy_config(application_id: int) -> DeployConfig:
  """The application's deploy inputs, read in one transaction with its project's and the global env, which fill its
  references in; LookupError when it is gone."""
  with db.atomic():
    application = Application.select(Application, Project).join(Project).where(Application.id == application_id).first()
    if application is None:
      raise LookupError("Application not found.")
    volumes = tuple(sorted(Volume.select(Volume.id, Volume.path).where(Volume.application == application_id).tuples()))
    files = tuple(File.select(File.id, File.path, File.content).where(File.application == application_id)
                  .order_by(File.path).tuples())
    global_env = GlobalEnv.get_by_id(1).env
  resolved = resolve_fields(application.env or "", application.args or "", application.build_secrets or "",
                            application.command or "", application.project.env or "", global_env or "", files)
  return DeployConfig(
      qualified_name=qualified_name(application.project.name, application.name),
      type=application.type,
      image=application.image,
      repo=application.repo,
      path=application.path,
      env=resolved.env,
      args=resolved.args,
      build_secrets=resolved.build_secrets,
      command=resolved.command,
      volumes=volumes,
      files=resolved.files,
      health_check=tuple(application.health_check.items()) if application.health_check is not None else None,
      memory_limit_mb=application.memory_limit_mb,
      cpu_limit=application.cpu_limit,
      emergency_mode=application.emergency_mode,
      missing=resolved.missing,
      docker_auth_config=resolved.docker_auth_config,
  )
