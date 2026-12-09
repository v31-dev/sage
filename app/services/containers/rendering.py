"""What a deployment writes on its worker, rendered from its frozen deploy inputs: the files of its placement and, for
a Git application, the build of its image."""
import hashlib
import json
import re
import shlex
from dataclasses import dataclass
from string import Template

import yaml

import config
from services.applications.deploy_input import DeployConfig
from services.containers.placement import bridge_name, runtime_name, volume_dir
from services.containers.record import Authority
from values.key_values import parse_multiline_kv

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


def with_project_env(deploy: DeployConfig) -> tuple[str, str, str, str]:
  """The env, build args, build secrets and command, with the project's env filling their `${KEY}` references."""
  texts = (deploy.env, deploy.args, deploy.build_secrets, deploy.command)
  for key, value in parse_multiline_kv(deploy.project_env, lambda key, value: (key, value)):
    texts = tuple(text.replace("${" + key + "}", value) for text in texts)
  return texts


def slice_path(name: str) -> str:
  """The cgroup path of a systemd slice, nested under the slices its dashes name: `a-b.slice` is `/a.slice/a-b.slice`."""
  parts = name.removesuffix(".slice").split("-")
  return "".join(f"/{'-'.join(parts[:end])}.slice" for end in range(1, len(parts) + 1))


def render_build(deploy: DeployConfig, tag: str, run: str) -> tuple[tuple[PlacementFile, ...], str]:
  """A Git application's build in the folder `run`: each build secret's file in it, and the command that builds the
  repository's Dockerfile with the build args and those secrets, tagged `tag`, its `RUN` steps in the applications'
  slice so they share its memory limit."""
  _, args, build_secrets, _ = with_project_env(deploy)
  secrets = parse_multiline_kv(build_secrets, lambda key, value: (key, value), strip_quotes=True)
  command = ["docker", "buildx", "build", "--progress", "plain", "--cgroup-parent", slice_path(config.APPLICATIONS_SLICE),
             "--file", deploy.path, "--tag", tag]
  for argument in parse_multiline_kv(args, lambda key, value: f"{key}={value}", strip_quotes=True):
    command += ["--build-arg", argument]
  for name, _ in secrets:
    command += ["--secret", f"id={name},src={run}/secrets/{name}"]
  return tuple(PlacementFile(f"secrets/{name}", value, 0o600) for name, value in secrets), shlex.join([*command, deploy.repo])


def pinned_image(image: str, pulled: list[str]) -> str:
  """The image by the digest its pull printed last (`Digest: sha256:…`), in place of any digest it named; a ValueError
  when the pull printed none."""
  digests = [match[1] for line in pulled if (match := PULLED.fullmatch(line.strip()))]
  if not digests:
    raise ValueError("The pull did not say which image it got.")
  return f"{image.split('@')[0]}@{digests[-1]}"


def render_placement(deploy: DeployConfig, authority: Authority, deployment_id: str, home: str, image: str) -> tuple[PlacementFile, ...]:
  """The env file and the Compose file, which runs `image`, already on the worker."""
  env, _, _, command = with_project_env(deploy)
  check = dict(deploy.health_check) if deploy.health_check is not None else None
  if deploy.emergency_mode or (check is not None and check["mode"] == "none"):
    healthcheck = "    healthcheck:\n      disable: true"
  elif check is None:
    healthcheck = ""
  else:
    # `$$` keeps Compose from filling `$` in: the shell in the container expands it from the container's env.
    healthcheck = (f"    healthcheck:\n      test: [\"CMD-SHELL\", {json.dumps(check['command']).replace('$', '$$')}]\n"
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
      COMMAND=f"[{', '.join(json.dumps(token) for token in shlex.split(command))}]"
      if command.strip() and not deploy.emergency_mode else "",
      # `sleep` as PID 1 ignores SIGTERM, so `init` stops it at once rather than after Docker's grace period. An
      # entrypoint drops the image's CMD, and the application's command is left out, so `sleep` gets no arguments.
      EMERGENCY_MODE='    entrypoint: ["sleep", "infinity"]\n    init: true' if deploy.emergency_mode else "",
      HEALTHCHECK=healthcheck,
      # A swap limit equal to the memory limit leaves the container no swap.
      LIMITS="\n".join(
          ([f"    mem_limit: {deploy.memory_limit_mb}m", f"    memswap_limit: {deploy.memory_limit_mb}m"]
           if deploy.memory_limit_mb is not None else [])
          + ([f"    cpus: {deploy.cpu_limit}"] if deploy.cpu_limit is not None else [])),
      VOLUMES=", ".join(json.dumps(f"{volume_dir(home, authority.container_id, volume_id)}:{path}")
                        for volume_id, path in deploy.volumes),
  )
  # Parsed only to refuse a malformed file: dumping it again would drop the template's quotes, and Compose reads YAML
  # 1.2, where an unquoted id such as 5555555555555e55 is a number.
  yaml.safe_load(compose)
  return PlacementFile(".env", env, 0o600), PlacementFile("docker-compose.yml", compose, 0o644)
