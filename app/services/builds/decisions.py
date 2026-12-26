"""What a build is, decided from explicit facts: its inputs' hash and its image's tag, the commit its ref resolved to,
what a registry answered, and which build worker builds."""
import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from urllib.parse import urlparse

from services.applications.deploy_input import DeployConfig
from services.containers.rendering import DIGEST

COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
# The line of a build's metadata file (`buildx build --metadata-file`) that names the image it pushed.
PUSHED = re.compile(rf'"containerimage\.digest"\s*:\s*"({DIGEST.pattern})"')
STATUS = re.compile(r"HTTP/[0-9.]+\s+(\d{3})\b")
# An image reference by digest, as a container names the image it was created from.
IMAGE_DIGEST = re.compile(rf"@({DIGEST.pattern})")
# The repositories and tags a build pushes: an application's id, and `<commit>-<build hash>`.
REPOSITORY = re.compile(r"[0-9]+")
TAG = re.compile(r"[0-9a-f]+-[0-9a-f]+")


# A Git application's repository: `<url>.git[#<ref>][:<folder>]`.
REPO = re.compile(r"(?P<url>https?://[\w.-]+/[\w.-]+/[\w.-]+\.git)(?:#(?P<ref>[\w.-]+))?(?::(?P<folder>[\w./-]+))?", re.ASCII)


def parse_repo(repo: str) -> tuple[str, str, str]:
  """A Git application's repository (`<url>[#<ref>][:<folder>]`, `rules.validate_repo`) as its URL, the ref asked for
  (empty for the default branch) and the folder of its build context (empty for its root)."""
  if match := REPO.fullmatch(repo):
    return match["url"], match["ref"] or "", match["folder"] or ""
  url, _, fragment = repo.partition("#")
  ref, _, folder = fragment.partition(":")
  return url, ref, folder


COMMIT_PATHS = {
    "github.com": "commit",
    "codeberg.org": "commit",
    "gitlab.com": "-/commit",
    "bitbucket.org": "commits",
}


def commit_url(repo: str | None, sha: str | None) -> str | None:
  """The web URL of commit `sha` in `repo` for known Git hosts; None when unknown or without a commit."""
  if not repo or not sha:
    return None
  url, _, _ = parse_repo(repo)
  base = url.removesuffix(".git")
  path = COMMIT_PATHS.get((urlparse(base).hostname or "").lower())
  return f"{base}/{path}/{sha}" if path else None


def build_hash(deploy: DeployConfig) -> str:
  """What a build of the application's inputs takes besides its commit: the repository, the Dockerfile's path, the
  build args and the build secrets (only their hash) but its `GIT_AUTH_TOKEN`, which only lets it fetch, their
  references filled in."""
  secrets = json.dumps([[name, value] for name, value in deploy.build_secrets if name != "GIT_AUTH_TOKEN"])
  return hashlib.sha256(json.dumps({"repo": deploy.repo, "path": deploy.path, "args": deploy.args,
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


def build_outcome(build: str | None, task: str | None) -> str:
  """How a build that the queue doesn't hold ended, from the status of its row and of its task (None without one):
  `succeeded`, `failed`, `cancelled`, `interrupted`, also when one is still stored as open, or `gone` when nothing tells.
  Its own row comes first, since the end of its task may not have been stored."""
  if build in ("succeeded", "failed", "cancelled"):
    return build
  if task in ("failed", "cancelled"):
    return task
  return "gone" if build is None and task in (None, "completed") else "interrupted"


def build_worker(enabled: Sequence[str], online: set[str], targets: Sequence[str], load: Mapping[str, int]) -> str | None:
  """The build worker for a Deploy of `targets`: of the `enabled` workers that are `online`, a target, so that it pulls
  from its own registry, else any; the one with the fewest builds queued or running (`load`), then the first by
  hostname. None when none is online."""
  candidates = sorted(name for name in enabled if name in online)
  preferred = [name for name in candidates if name in targets] or candidates
  return min(preferred, key=lambda name: (load.get(name, 0), name), default=None)


def used_digests(lines: list[str]) -> set[str]:
  """The digests of the images a worker's containers use, from their image references (`docker ps -a`), each that
  names one (`…@sha256:…`)."""
  return {match[1] for line in lines if (match := IMAGE_DIGEST.search(line))}


def parse_catalog(text: str) -> list[str]:
  """The repositories a registry's catalog lists that a build could have pushed: an application's id each."""
  repositories = json.loads(text or "{}").get("repositories") or []
  return sorted(name for name in repositories if isinstance(name, str) and REPOSITORY.fullmatch(name))


def parse_tags(lines: list[str]) -> dict[str, list[str]]:
  """Each repository's tags, from `rendering.tags_command`'s lines; a repository the registry didn't answer for has
  none."""
  tags = {}
  for line in lines:
    repository, _, text = line.strip().partition(" ")
    if not REPOSITORY.fullmatch(repository):
      continue
    try:
      listed = json.loads(text).get("tags") or [] if text else []
    except ValueError:
      listed = []
    tags[repository] = [tag for tag in listed if isinstance(tag, str) and TAG.fullmatch(tag)]
  return tags


def parse_digests(lines: list[str]) -> dict[str, str]:
  """Each manifest URL's digest, from `rendering.digests_command`'s lines, those the registry gave one for."""
  digests = {}
  for line in lines:
    url, _, digest = line.strip().partition(" ")
    if url and DIGEST.fullmatch(digest.strip()):
      digests[url] = digest.strip()
  return digests


def unused_digests(listed: Iterable[str], in_use: set[str], newest: Mapping[str, datetime], now: datetime,
                   retention: timedelta) -> set[str]:
  """Of the digests a registry holds (`listed`), those to delete: no container on any worker uses it (`in_use`), and
  either no build row names it or the newest that does (`newest`, by when it started) is older than `retention`."""
  return {digest for digest in listed if digest not in in_use
          and (digest not in newest or newest[digest] < now - retention)}


def build_failure(error: str, hostname: str, memory_mb: int | None, reserve_mb: int) -> str:
  """What failed a build, in words: running out of memory when it exited 137 or says it was killed, naming the worker
  with its memory (`memory_mb`, None when not known) and what of it the applications' slice, where builds run too,
  has once `reserve_mb` is kept back; else its error."""
  if not re.search(r"exit code:? 137\b|\bkilled\b", error, re.IGNORECASE):
    return error
  if memory_mb is None:
    return f"it ran out of memory on worker {hostname}"
  return (f"it ran out of memory on worker {hostname}, which has {memory_mb} MB, "
          f"{max(memory_mb - reserve_mb, 0)} MB of it for its applications and their builds")
