"""What a build runs on its build worker, rendered from its frozen deploy inputs: the resolution of its ref, the look
at its registry, the build that pushes its image, and the private files they read."""
import base64
import shlex

import config
from services.applications.deploy_input import DeployConfig
from services.containers.rendering import PlacementFile, with_project_env
from values.key_values import parse_multiline_kv

# Run for `git ls-remote`, which a worker isn't required to have.
GIT_IMAGE = "alpine/git:2.56.1"
# Every kind of manifest a build's image can have: an index (an image with attestations) or a manifest, OCI or Docker.
MANIFEST_TYPES = ("application/vnd.oci.image.index.v1+json", "application/vnd.oci.image.manifest.v1+json",
                  "application/vnd.docker.distribution.manifest.list.v2+json",
                  "application/vnd.docker.distribution.manifest.v2+json")
GIT_ENV = "git.env"
NEEDS_CURL = 'command -v curl >/dev/null || { echo "curl is required on a worker that runs builds" >&2; exit 1; }'


def slice_path(name: str) -> str:
  """The cgroup path of a systemd slice, nested under the slices its dashes name: `a-b.slice` is `/a.slice/a-b.slice`."""
  parts = name.removesuffix(".slice").split("-")
  return "".join(f"/{'-'.join(parts[:end])}.slice" for end in range(1, len(parts) + 1))


def build_secrets(deploy: DeployConfig) -> list[tuple[str, str]]:
  """The application's build secrets, the project's env filled in."""
  _, _, secrets, _ = with_project_env(deploy)
  return parse_multiline_kv(secrets, lambda key, value: (key, value), strip_quotes=True)


def render_run_files(deploy: DeployConfig) -> tuple[PlacementFile, ...]:
  """The private files of a build's folder: each build secret's, and with a `GIT_AUTH_TOKEN` among them, the env of its
  ref's resolution, which sends the token as BuildKit does (Basic, user `x-access-token`) without it on a command line."""
  secrets = build_secrets(deploy)
  files = [PlacementFile(f"secrets/{name}", value, 0o600) for name, value in secrets]
  token = dict(secrets).get("GIT_AUTH_TOKEN")
  if token:
    header = "Authorization: basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()
    files.append(PlacementFile(GIT_ENV, f"GIT_CONFIG_COUNT=1\nGIT_CONFIG_KEY_0=http.extraHeader\nGIT_CONFIG_VALUE_0={header}\n",
                               0o600))
  return tuple(files)


def ls_remote_command(url: str, ref: str, run: str, token: bool) -> str:
  """Lists the refs of the repository that `ref` may name (its default branch without one), for
  `decisions.resolved_sha`, in the Git image, with the token's env from the build's folder (`render_run_files`)."""
  patterns = ["HEAD"] if not ref else [f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"refs/heads/{ref}"]
  command = ["docker", "run", "--rm", "--network", "host", "-e", "GIT_TERMINAL_PROMPT=0",
             *(["--env-file", f"{run}/{GIT_ENV}"] if token else []), GIT_IMAGE, "ls-remote", url, *patterns]
  # Tailscale SSH ignores a new folder's mode, so the folder is locked down before anything reads it.
  return f"mkdir -p {run} && chmod 700 {run} && {shlex.join(command)}"


def registry_url(host: str, repository: str = "", reference: str = "") -> str:
  """The registry's API root, or the manifest of `repository` at `reference` (a tag or a digest)."""
  return f"https://{host}/v2/" + (f"{repository}/manifests/{reference}" if repository else "")


def manifest_command(url: str) -> str:
  """Asks for the manifest at `url` (`HEAD`), printing the answer's status line and headers
  (`decisions.manifest_answer`)."""
  accept = "Accept: " + ", ".join(MANIFEST_TYPES)
  return f"{NEEDS_CURL}; curl -sS -I --max-time 30 -H {shlex.quote(accept)} {shlex.quote(url)}"


def probe_command(urls: list[str]) -> str:
  """Asks for each of `urls` (`HEAD`), printing a line `<status> <url>` for each, `000` when it got no answer."""
  accept = "Accept: " + ", ".join(MANIFEST_TYPES)
  return (f"{NEEDS_CURL}; for url in {' '.join(shlex.quote(url) for url in urls)}; do "
          f"code=$(curl -s -I -o /dev/null --max-time 20 -w '%{{http_code}}' -H {shlex.quote(accept)} \"$url\"); "
          'echo "${code:-000} $url"; done')


def render_build(deploy: DeployConfig, context: str, image: str, run: str) -> str:
  """The command that builds the repository's Dockerfile in `context` with the build args and the build secrets
  written in the folder `run` (`render_run_files`), its `RUN` steps in the applications' slice so they share its memory
  limit, and pushes it as `image`, then prints the metadata that names what it pushed (`decisions.pushed_digest`)."""
  _, args, _, _ = with_project_env(deploy)
  command = ["docker", "buildx", "build", "--progress", "plain", "--cgroup-parent", slice_path(config.APPLICATIONS_SLICE),
             "--file", deploy.path, "--tag", image, "--push", "--metadata-file", f"{run}/metadata.json"]
  for argument in parse_multiline_kv(args, lambda key, value: f"{key}={value}", strip_quotes=True):
    command += ["--build-arg", argument]
  for name, _ in build_secrets(deploy):
    command += ["--secret", f"id={name},src={run}/secrets/{name}"]
  return f"{shlex.join([*command, context])} && cat {run}/metadata.json"
