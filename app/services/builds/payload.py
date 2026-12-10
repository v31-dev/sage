"""The Builds page's parts: the builds queued and running as the queue holds them, each build as the page lists it,
and each build worker's registry with the images its builds pushed there."""
from collections.abc import Iterable, Sequence

from services.builds.decisions import build_tag
from services.db.models import Application, Build
from services.workers.decisions import WorkerReport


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


def application_reference(application: Application | None) -> dict | None:
  """The application as the page names and links it; None once it is gone."""
  if application is None:
    return None
  return {"id": application.id, "name": application.name, "label": application.label,
          "project": {"name": application.project.name, "label": application.project.label}}


def queued_build(active: dict, row: Build | None, application: Application | None) -> dict:
  """A build running or queued (`active_builds`), with what its row says once it started: its ref and commit."""
  return {"task_id": active["task_id"], "status": active["status"], "application": application_reference(application),
          "worker": active["worker"], "ref": row.ref if row else None, "sha": row.sha if row else None, "reason": None,
          "queued_at": active["queued_at"], "started_at": active["started_at"], "finished_at": None,
          "deploys": active["deploys"]}


def finished_build(row: Build) -> dict:
  """A build that ended, from its row: how it ended and why, when it started and when it ended."""
  return {"task_id": row.task_id, "status": row.status, "application": application_reference(row.application),
          "worker": row.worker_id, "ref": row.ref, "sha": row.sha, "reason": row.reason, "queued_at": None,
          "started_at": row.started_at, "finished_at": row.finished_at, "deploys": []}


def registry_status(report: WorkerReport) -> str | None:
  """The status of the registry's container in the worker's current report; None while no current report says."""
  return dict(report.stack).get("registry", "missing") if report.knowledge == "known" else None


def registry_payload(hostname: str, host: str, status: str | None, succeeded: Iterable[Build]) -> dict:
  """A build worker's registry: its name, its status, and each image its `succeeded` rows (newest first) name, once,
  with the newest build of it."""
  images = {}
  for row in succeeded:
    repository, tag = build_tag(row.application_id, row.sha, row.build_hash).split(":")
    images.setdefault((repository, tag, row.digest), {
        "repository": repository, "tag": tag, "digest": row.digest, "application": application_reference(row.application),
        "build": row.task_id, "built_at": row.finished_at})
  return {"worker": hostname, "host": host, "status": status, "images": list(images.values())}
