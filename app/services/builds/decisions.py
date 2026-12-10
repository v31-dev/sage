"""What a build is, decided from explicit facts: its inputs' hash and its image's tag, the commit its ref resolved to,
what a registry answered, and which build worker builds."""
import hashlib
import json
import re
from collections.abc import Mapping, Sequence

from services.applications.deploy_input import DeployConfig
from services.containers.rendering import DIGEST, with_project_env

COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# The line of a build's metadata file (`buildx build --metadata-file`) that names the image it pushed.
PUSHED = re.compile(rf'"containerimage\.digest"\s*:\s*"({DIGEST.pattern})"')
STATUS = re.compile(r"HTTP/[0-9.]+\s+(\d{3})\b")


def parse_repo(repo: str) -> tuple[str, str, str]:
  """A Git application's repository (`<url>[#<ref>][:<folder>]`, `rules.validate_repo`) as its URL, the ref asked for
  (empty for the default branch) and the folder of its build context (empty for its root)."""
  url, _, fragment = repo.partition("#")
  ref, _, folder = fragment.partition(":")
  return url, ref, folder


def build_hash(deploy: DeployConfig) -> str:
  """What a build of the application's inputs takes besides its commit: the repository, the Dockerfile's path, the
  build args and the build secrets (only their hash), the project's env filled in."""
  _, args, secrets, _ = with_project_env(deploy)
  return hashlib.sha256(json.dumps({"repo": deploy.repo, "path": deploy.path, "args": args,
                                    "secrets": hashlib.sha256(secrets.encode()).hexdigest()},
                                   sort_keys=True).encode()).hexdigest()


def build_tag(application_id: int, sha: str, hash_: str) -> str:
  """The image's repository and tag in a build worker's registry."""
  return f"{application_id}:{sha}-{hash_}"


def build_context(url: str, sha: str, folder: str) -> str:
  """The repository at the commit, as BuildKit's Git context names it."""
  return f"{url}#{sha}" + (f":{folder}" if folder else "")


def resolved_sha(ref: str, listing: list[str]) -> str:
  """The commit `ref` names by the repository's listing (`rendering.ls_remote_command`): a full commit as it is, else
  an annotated tag's commit, a tag, a branch, in that order, and the default branch without a ref. A ValueError when
  it names none."""
  if COMMIT.fullmatch(ref):
    return ref
  found = {}
  for line in listing:
    sha, _, name = line.strip().partition("\t")
    if COMMIT.fullmatch(sha):
      found[name] = sha
  wanted = ("HEAD",) if not ref else (f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"refs/heads/{ref}")
  sha = next((found[name] for name in wanted if name in found), None)
  if sha is None:
    raise ValueError(f"The repository has no branch or tag {ref}." if ref else "The repository has no default branch.")
  return sha


def manifest_answer(lines: list[str]) -> tuple[int | None, str | None]:
  """The status and the `Docker-Content-Digest` of a registry's answer to a manifest `HEAD` (`curl -I`), the last one
  when it answered several."""
  status = digest = None
  for line in lines:
    line = line.strip()
    if match := STATUS.match(line):
      status, digest = int(match[1]), None
    name, _, value = line.partition(":")
    if name.strip().lower() == "docker-content-digest" and DIGEST.fullmatch(value.strip()):
      digest = value.strip()
  return status, digest


def pushed_digest(lines: list[str]) -> str:
  """The digest of the image a build pushed, from its metadata file printed last; a ValueError without one."""
  digests = [match[1] for line in lines if (match := PUSHED.search(line))]
  if not digests:
    raise ValueError("The build did not say which image it pushed.")
  return digests[-1]


def vanished(answers: Mapping[str, str], probe: str, manifests: Mapping[str, str]) -> set[str]:
  """Of the `manifests` (by key, their URL), those a registry said for certain it doesn't hold: it answered its
  `probe` (`/v2/`) with 200, and the manifest with 404. Any other answer proves nothing."""
  if answers.get(probe) != "200":
    return set()
  return {key for key, url in manifests.items() if answers.get(url) == "404"}


def build_worker(enabled: Sequence[str], online: set[str], targets: Sequence[str], load: Mapping[str, int]) -> str | None:
  """The build worker for a Deploy of `targets`: of the `enabled` workers that are `online`, a target, so that it pulls
  from its own registry, else any; the one with the fewest builds queued or running (`load`), then the first by
  hostname. None when none is online."""
  candidates = sorted(name for name in enabled if name in online)
  preferred = [name for name in candidates if name in targets] or candidates
  return min(preferred, key=lambda name: (load.get(name, 0), name), default=None)
