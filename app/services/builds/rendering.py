"""What a build runs on its build worker, rendered from its frozen deploy inputs: the resolution of its ref, the look
at its registry, the build that pushes its image, and the private files they read."""
import base64
import shlex

import config
from services.applications.deploy_input import DeployConfig
from services.containers.rendering import PlacementFile, docker_config
from services.workers.rendering import LOCAL_REGISTRY, REGISTRY_GC_CONTAINER
from values.key_values import parse_multiline_kv

# Every kind of manifest a build's image can have: an index (an image with attestations) or a manifest, OCI or Docker.
MANIFEST_TYPES = ("application/vnd.oci.image.index.v1+json", "application/vnd.oci.image.manifest.v1+json",
                  "application/vnd.docker.distribution.manifest.list.v2+json",
                  "application/vnd.docker.distribution.manifest.v2+json")
GIT_ENV = "git.env"
# The folder of the application's `config.json` in a build's folder, with its `DOCKER_AUTH_CONFIG`.
DOCKER_DIR = "docker"
# The worker's own Docker config folder: commands run as root (`tailscale.SSH_USER`). A build pointed at the
# application's config keeps Buildx's state and finds the plugins installed here.
WORKER_DOCKER_DIR = "/root/.docker"
NEEDS_CURL = 'command -v curl >/dev/null || { echo "curl is required on a worker that runs builds" >&2; exit 1; }'


def slice_path(name: str) -> str:
  """The cgroup path of a systemd slice, nested under the slices its dashes name: `a-b.slice` is `/a.slice/a-b.slice`."""
  parts = name.removesuffix(".slice").split("-")
  return "".join(f"/{'-'.join(parts[:end])}.slice" for end in range(1, len(parts) + 1))


def build_secrets(deploy: DeployConfig) -> list[tuple[str, str]]:
  """The application's build secrets."""
  return parse_multiline_kv(deploy.build_secrets, lambda key, value: (key, value), strip_quotes=True)


def render_run_files(deploy: DeployConfig) -> tuple[PlacementFile, ...]:
  """The private files of a build's folder: each build secret's, with a `GIT_AUTH_TOKEN` among them the env of its
  ref's resolution, sourced by its shell, which sends the token as BuildKit does (Basic, user `x-access-token`)
  without it on a command line, and with a `DOCKER_AUTH_CONFIG` the `config.json` its build reads it from."""
  secrets = build_secrets(deploy)
  files = [PlacementFile(f"secrets/{name}", value, 0o600) for name, value in secrets]
  token = dict(secrets).get("GIT_AUTH_TOKEN")
  if token:
    header = "Authorization: basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()
    files.append(PlacementFile(GIT_ENV, f"GIT_CONFIG_COUNT=1\nGIT_CONFIG_KEY_0=http.extraHeader\n"
                               f"GIT_CONFIG_VALUE_0={shlex.quote(header)}\n", 0o600))
  if deploy.docker_auth_config is not None:
    files.append(PlacementFile(f"{DOCKER_DIR}/config.json",
                               docker_config(deploy.docker_auth_config, (f"{WORKER_DOCKER_DIR}/cli-plugins",)), 0o600))
  return tuple(files)


def ls_remote_command(url: str, ref: str, run: str, token: bool) -> str:
  """Lists the refs of the repository that `ref` may name (its default branch without one), for
  `decisions.resolved_sha`, with the worker's `git` and the token's env from the build's folder (`render_run_files`)."""
  patterns = ["HEAD"] if not ref else [f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"refs/heads/{ref}"]
  command = f"GIT_TERMINAL_PROMPT=0 git ls-remote {shlex.join([url, *patterns])}"
  # Tailscale SSH ignores a new folder's mode, so the folder is locked down before anything reads it.
  return (f"mkdir -p {run} && chmod 700 {run} && "
          + (f"( set -a && . {run}/{GIT_ENV} && set +a && {command} )" if token else command))


def registry_url(repository: str = "", reference: str = "") -> str:
  """The API root of the registry on its own worker (`LOCAL_REGISTRY`), or the manifest of `repository` at
  `reference` (a tag or a digest)."""
  return f"http://{LOCAL_REGISTRY}/v2/" + (f"{repository}/manifests/{reference}" if repository else "")


def manifest_command(url: str) -> str:
  """Asks for the manifest at `url` (`HEAD`), printing the answer's status line and headers
  (`decisions.manifest_answer`)."""
  accept = "Accept: " + ", ".join(MANIFEST_TYPES)
  return f"{NEEDS_CURL}; curl -sS -I --max-time 30 -H {shlex.quote(accept)} {shlex.quote(url)}"


def probe_command(urls: list[str]) -> str:
  """Asks for each of `urls` (`HEAD`), printing a line `<status> <url>` for each, `000` when it got no answer."""
  accept = "Accept: " + ", ".join(MANIFEST_TYPES)
  return (f"{NEEDS_CURL}; for url in {' '.join(shlex.quote(url) for url in urls)}; do "
          f"code=$(curl -s -I -o /dev/null --max-time 20 -w '%{{http_code}}' -H {shlex.quote(accept)} "
          '"$url"); echo "${code:-000} $url"; done')


def render_build(deploy: DeployConfig, context: str, image: str, run: str) -> str:
  """The command that builds the repository's Dockerfile in `context` with the build args and the build secrets
  written in the folder `run` (`render_run_files`), its `RUN` steps in the applications' slice so they share its memory
  limit, and pushes it as `image`, then prints the metadata that names what it pushed (`decisions.pushed_digest`). With a
  `DOCKER_AUTH_CONFIG`, it pulls its base images with it, Buildx's state staying in the worker's own folder."""
  command = ["docker", "buildx", "build", "--progress", "plain", "--cgroup-parent", slice_path(config.APPLICATIONS_SLICE),
             "--file", deploy.path, "--tag", image, "--push", "--metadata-file", f"{run}/metadata.json"]
  for argument in parse_multiline_kv(deploy.args, lambda key, value: f"{key}={value}", strip_quotes=True):
    command += ["--build-arg", argument]
  for name, _ in build_secrets(deploy):
    command += ["--secret", f"id={name},src={run}/secrets/{name}"]
  auth = (f"DOCKER_CONFIG={run}/{DOCKER_DIR} BUILDX_CONFIG={WORKER_DOCKER_DIR}/buildx "
          if deploy.docker_auth_config is not None else "")
  return f"{auth}{shlex.join([*command, context])} && cat {run}/metadata.json"


def catalog_command() -> str:
  """Prints the repositories the registry holds, as its catalog's JSON (`decisions.parse_catalog`)."""
  return f"{NEEDS_CURL}; curl -sS -f --max-time 30 {shlex.quote(registry_url() + '_catalog?n=1000')}"


def tags_command(repositories: list[str]) -> str:
  """Prints a line `<repository> <its tags' JSON>` for each of `repositories` (`decisions.parse_tags`), the JSON empty
  when the registry didn't answer."""
  urls = " ".join(f"{shlex.quote(repository)}={shlex.quote(registry_url() + repository + '/tags/list?n=1000')}"
                  for repository in repositories)
  return (f"{NEEDS_CURL}; for entry in {urls}; do "
          'printf \'%s %s\\n\' "${entry%%=*}" "$(curl -sS -f --max-time 20 "${entry#*=}")"; done')


def digests_command(urls: list[str]) -> str:
  """Asks for each manifest of `urls` (`HEAD`), printing a line `<url> <its digest>` for each, the digest empty when
  the registry gave none (`decisions.parse_digests`)."""
  accept = "Accept: " + ", ".join(MANIFEST_TYPES)
  return (f"{NEEDS_CURL}; for url in {' '.join(shlex.quote(url) for url in urls)}; do "
          f"digest=$(curl -s -I --max-time 20 -H {shlex.quote(accept)} \"$url\" | tr -d '\\r' "
          "| awk 'tolower($1) == \"docker-content-digest:\" { print $2 }'); "
          'echo "$url $digest"; done')


def delete_command(urls: list[str]) -> str:
  """Deletes each manifest of `urls` by digest, printing a line `<status> <url>` for each, `000` when it got no
  answer."""
  accept = "Accept: " + ", ".join(MANIFEST_TYPES)
  return (f"{NEEDS_CURL}; for url in {' '.join(shlex.quote(url) for url in urls)}; do "
          f"code=$(curl -s -o /dev/null -X DELETE --max-time 20 -w '%{{http_code}}' -H {shlex.quote(accept)} \"$url\"); "
          'echo "${code:-000} $url"; done')


def collect_command(container: str, storage: str) -> str:
  """Stops the registry's `container`, removes from its `storage` the blobs no manifest uses and the manifests no tag
  names, with the registry's own image, and starts it again whatever the collection did; fails when either failed."""
  return (f"trap 'trap \"\" INT TERM; docker rm -f {REGISTRY_GC_CONTAINER} >/dev/null 2>&1 || true; "
          f"docker start {container} >/dev/null 2>&1 || true; exit 1' INT TERM; "
          f"image=$(docker inspect -f '{{{{.Config.Image}}}}' {container}) && docker stop {container} >/dev/null && "
          f"{{ docker rm -f {REGISTRY_GC_CONTAINER} >/dev/null 2>&1 || true; "
          f"docker run --rm --name {REGISTRY_GC_CONTAINER} --entrypoint registry -v {storage}:/var/lib/registry \"$image\" "
          "garbage-collect /etc/distribution/config.yml --delete-untagged & "
          'gc_pid=$!; status=0; wait "$gc_pid" || status=$?; '
          f"docker start {container} >/dev/null || status=1; exit $status; }}")
