"""An application's builds as its Builds page and containers show them: the builds queued and running from the queue,
each finished build from its row, and the build a container currently runs."""
from collections.abc import Iterable, Mapping, Sequence

from services.builds.decisions import commit_url
from services.db.models import Application, Build


def worker_of(scopes: Sequence[str]) -> str | None:
  """The worker a task's scopes are on (`worker:<host>…`)."""
  return next((scope.split(":")[1] for scope in scopes if scope.startswith("worker:")), None)


def active_builds(snapshot: dict) -> list[dict]:
  """The builds running and queued, in the queue's order, from its snapshot: each one's id, status, application id,
  worker and times, and the Deploys waiting on it (their ids and workers)."""
  tasks = [*snapshot["running"], *snapshot["queued"]]
  return [{"task_id": task["task_id"], "status": task["status"], "application_id": int(task["key"][1]),
           "worker": worker_of(task["scopes"]), "queued_at": task["queued_at"], "started_at": task["started_at"],
           "deploys": [{"task_id": other["task_id"], "worker": worker_of(other["scopes"])}
                       for other in tasks if other["after"] == task["task_id"]]}
          for task in tasks if task["name"] == "build"]


def application_reference(application: Application) -> dict:
  """The application as its Builds page names and links it."""
  return {"id": application.id, "name": application.name, "label": application.label,
          "project": {"name": application.project.name, "label": application.project.label}}


def queued_build(active: dict, row: Build | None, repo: str | None) -> dict:
  """A build running or queued (`active_builds`), with what its row says once it started: its ref and commit."""
  sha = row.sha if row else None
  return {"task_id": active["task_id"], "status": active["status"], "worker": active["worker"],
          "ref": row.ref if row else None, "sha": sha, "commit_url": commit_url(repo, sha), "digest": None,
          "reason": None, "queued_at": active["queued_at"], "started_at": active["started_at"], "finished_at": None,
          "deploys": active["deploys"], "deployed_on": []}


def finished_build(row: Build, repo: str | None, deployed_on: Sequence[str] = ()) -> dict:
  """A build that ended, from its row: how it ended and why, when it started and when it ended, and which workers'
  containers currently run it."""
  return {"task_id": row.task_id, "status": row.status, "worker": row.worker_id, "ref": row.ref, "sha": row.sha,
          "commit_url": commit_url(repo, row.sha), "digest": row.digest, "reason": row.reason, "queued_at": None,
          "started_at": row.started_at, "finished_at": row.finished_at, "deploys": [], "deployed_on": list(deployed_on)}


def registry_active_builds(active: Sequence[dict], rows: Mapping[str, Build],
                           applications: Mapping[int, Application]) -> list[dict]:
  """The builds running and queued on a build worker (`active_builds`), each with what its row says (`rows`, by task
  id) and its application; one whose application is gone is left out."""
  return [{**queued_build(build, rows.get(build["task_id"]), application.repo), "application": application_reference(application)}
          for build in active if (application := applications.get(build["application_id"])) is not None]


def registry_images(stored: Sequence[Build], applied: Iterable[tuple[str, str]], limit: int) -> list[dict]:
  """The images a build worker's registry holds, from its succeeded builds newest first (`stored`, with their
  applications): one per application and digest, as its newest build, at most `limit`, each with its application and
  the workers whose containers run any build of that image (`applied`: each container's worker and applied build id,
  in worker order)."""
  image_of = {row.task_id: (row.application_id, row.digest) for row in stored}
  newest: dict[tuple[int, str | None], Build] = {}
  for row in stored:
    newest.setdefault(image_of[row.task_id], row)
  deployed_on: dict[tuple[int, str | None], list[str]] = {}
  for worker, build_id in applied:
    if (image := image_of.get(build_id)) is not None and worker not in deployed_on.setdefault(image, []):
      deployed_on[image].append(worker)
  return [{**finished_build(row, row.application.repo, deployed_on.get(image, ())), "application": application_reference(row.application)}
          for image, row in list(newest.items())[:limit]]


def deployed_build(build_id: str | None, row: Build | None, repo: str | None) -> dict | None:
  """The build a Git container's last deployment ran, with its ref and commit while its row is still kept."""
  if build_id is None:
    return None
  if row is None:
    return {"task_id": build_id, "ref": None, "sha": None, "commit_url": None, "finished_at": None, "exists": False}
  return {"task_id": row.task_id, "ref": row.ref, "sha": row.sha, "commit_url": commit_url(repo, row.sha),
          "finished_at": row.finished_at, "exists": True}
