"""What a deployment writes on its worker, rendered from its frozen deploy inputs: the files of its placement."""
import hashlib
import json
import re
import shlex
from dataclasses import dataclass
from string import Template

import yaml

import config
from services.applications.deploy_input import DeployConfig, parse_docker_auth_config
from services.containers.placement import bridge_name, file_path, placement_dir, runtime_name, volume_dir
from services.containers.record import Authority

COMPOSE_TEMPLATE = config.TEMPLATES_DIR / "worker/application/compose.yml"
# The Compose template's digest, part of every deployment's hash: it ships in the image, so it is worked out once.
COMPOSE_DIGEST = hashlib.sha256(COMPOSE_TEMPLATE.read_bytes()).hexdigest()[:16]
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
PULLED = re.compile(rf"Digest: ({DIGEST.pattern})")


@dataclass(frozen=True)
class PlacementFile:
  path: str  # relative to the folder it goes in
  content: str
  mode: int


def deployment_hash(deploy: DeployConfig) -> str:
  """What a deployment of `deploy` applies: its inputs and the Compose template."""
  return hashlib.sha256(f"{deploy.content_hash}:{COMPOSE_DIGEST}".encode()).hexdigest()


def docker_config(auth_config: str, plugin_dirs: tuple[str, ...] = ()) -> str:
  """The application's `DOCKER_AUTH_CONFIG` as the `config.json` Sage points `DOCKER_CONFIG` at, with `plugin_dirs`
  first in its `cliPluginsExtraDirs`: the CLI looks for its plugins in its config folder, so a plugin installed in the
  worker's own one would not be found otherwise."""
  content = parse_docker_auth_config(auth_config)
  if plugin_dirs:
    content["cliPluginsExtraDirs"] = [*plugin_dirs, *(content.get("cliPluginsExtraDirs") or ())]
  return json.dumps(content)


def pull_command(image: str, config_dir: str | None = None) -> str:
  """Pulls `image`; with `config_dir`, the folder of the application's `config.json`, with its credentials, removing
  the folder as it ends whatever the pull did."""
  pull = f"docker pull {shlex.quote(image)}"
  if config_dir is None:
    return pull
  return f"chmod 700 {config_dir} && DOCKER_CONFIG={config_dir} {pull}; status=$?; rm -rf {config_dir}; exit $status"


def pinned_image(image: str, pulled: list[str]) -> str:
  """The image by the digest its pull printed last (`Digest: sha256:…`), in place of any digest it named; a ValueError
  when the pull printed none."""
  digests = [match[1] for line in pulled if (match := PULLED.fullmatch(line.strip()))]
  if not digests:
    raise ValueError("The pull did not say which image it got.")
  return f"{image.split('@')[0]}@{digests[-1]}"


def literal(text: str) -> str:
  """`text` for the Compose file, with no `$` left for Compose to fill in."""
  return text.replace("$", "$$")


def literal_env(env: str) -> str:
  """The env file with no `$` left for Compose to fill in: in a double-quoted value `\\$` is a `$` too, and a
  single-quoted one is literal already."""
  def value(text: str) -> str:
    if text.startswith("'"):
      return text
    if text.startswith('"'):
      return re.sub(r"(\\[^$])|\\?\$", lambda match: match[1] or "$$", text)
    return literal(text)

  lines = (line.partition("=") for line in env.split("\n"))
  return "\n".join(f"{key}{separator}{value(text)}" for key, separator, text in lines)


def render_placement(deploy: DeployConfig, authority: Authority, deployment_id: str, home: str, image: str) -> tuple[PlacementFile, ...]:
  """The env file, the Compose file, which runs `image`, already on the worker, and the files it mounts read-only,
  readable by whatever user the image runs as."""
  check = dict(deploy.health_check) if deploy.health_check is not None else None
  if deploy.emergency_mode or (check is not None and check["mode"] == "none"):
    healthcheck = "    healthcheck:\n      disable: true"
  elif check is None:
    healthcheck = ""
  else:
    # The shell in the container expands a `$` from the container's env.
    healthcheck = (f"    healthcheck:\n      test: [\"CMD-SHELL\", {literal(json.dumps(check['command']))}]\n"
                   f"      interval: {check['interval']}s\n      timeout: {check['timeout']}s\n"
                   f"      retries: {check['retries']}\n      start_period: {check['start_period']}s")

  compose = Template(COMPOSE_TEMPLATE.read_text()).substitute(
      RUNTIME_NAME=runtime_name(authority.container_id),
      APPLICATIONS_SLICE=config.APPLICATIONS_SLICE,
      INSTANCE_ID=authority.instance_id,
      STATE_GENERATION=authority.state_generation,
      CONTAINER_ID=authority.container_id,
      BRIDGE_NAME=bridge_name(authority.container_id),
      DEPLOYMENT_ID=deployment_id,
      APPLICATION=deploy.qualified_name,
      IMAGE=json.dumps(image),
      # Exec form passes each token literally. Blank leaves `command:` null, so the image's CMD runs; an empty
      # string would replace it with nothing.
      COMMAND=f"[{', '.join(literal(json.dumps(token)) for token in shlex.split(deploy.command))}]"
      if deploy.command.strip() and not deploy.emergency_mode else "",
      # `sleep` as PID 1 ignores SIGTERM, so `init` stops it at once rather than after Docker's grace period. An
      # entrypoint drops the image's CMD, and the application's command is left out, so `sleep` gets no arguments.
      EMERGENCY_MODE='    entrypoint: ["sleep", "infinity"]\n    init: true' if deploy.emergency_mode else "",
      HEALTHCHECK=healthcheck,
      # A swap limit equal to the memory limit leaves the container no swap.
      LIMITS="\n".join(
          ([f"    mem_limit: {deploy.memory_limit_mb}m", f"    memswap_limit: {deploy.memory_limit_mb}m"]
           if deploy.memory_limit_mb is not None else [])
          + ([f"    cpus: {deploy.cpu_limit}"] if deploy.cpu_limit is not None else [])),
      VOLUMES=", ".join([json.dumps(f"{volume_dir(home, authority.container_id, volume_id)}:{literal(path)}")
                         for volume_id, path in deploy.volumes]
                        + [json.dumps(f"{placement_dir(home, authority.container_id)}/{file_path(file_id)}:{literal(path)}:ro")
                           for file_id, path, _ in deploy.files]),
  )
  # Parsed only to refuse a malformed file: dumping it again would drop the template's quotes, and Compose reads YAML
  # 1.2, where an unquoted id such as 5555555555555e55 is a number.
  yaml.safe_load(compose)
  return (PlacementFile(".env", literal_env(deploy.env), 0o600), PlacementFile("docker-compose.yml", compose, 0o644),
          *(PlacementFile(file_path(file_id), content, 0o444) for file_id, _, content in deploy.files))
