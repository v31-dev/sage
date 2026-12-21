"""The writes of the builds' rows: a build's start, its commit and its end by its task's id, the rows a restart cut
off, and those whose image a registry no longer holds. Each tells the affected application's Builds page when it wrote
a row."""
from datetime import datetime

from services.applications.updates import application_changed, applications_changed
from services.db.models import Application, Build, Worker
from services.db.writes import write
from services.updates import Updates, UpdateSource
from utils.common import utcnow

# What each end of a build says of it when it has nothing more to say.
INTERRUPTED = "Sage restarted while it ran"
CANCELLED = "it was cancelled"


def begin_build(task_id: str, application_id: int, hostname: str, ref: str, build_hash: str,
                repo: str | None = None) -> str | None:
  """Records the build running, unless its application is gone (`application`) or its worker no longer runs builds
  (`worker`): why it wasn't recorded."""
  with write():
    application = Application.get_or_none(Application.id == application_id)
    if application is None:
      return "application"
    if not Worker.select().where((Worker.hostname == hostname) & Worker.builds & ~Worker.removing).exists():
      return "worker"
    now = utcnow()
    Build.create(task_id=task_id, application=application_id, worker=hostname, ref=ref, build_hash=build_hash,
                 status="running", started_at=now, repo=repo)
  application_changed(application)
  Updates().changed(UpdateSource.WORKER_ENTRY, hostname)
  return None


def resolve_build(task_id: str, sha: str):
  """Records the commit the running build's ref resolved to."""
  with write():
    row = Build.select(Build.application, Build.worker).where((Build.task_id == task_id) & (Build.status == "running")).first()
    updated = Build.update(sha=sha, updated_at=utcnow()).where((Build.task_id == task_id) & (Build.status == "running")).execute() if row else 0
  if updated and row:
    applications_changed((row.application_id,))
    Updates().changed(UpdateSource.WORKER_ENTRY, row.worker_id)


def settle_build(task_id: str, status: str, reason: str | None = None, digest: str | None = None):
  """Ends the running build: `succeeded` with the digest its registry holds, or failed, cancelled or interrupted with
  the reason. A row gone with its application or worker, or already ended, is left as it is."""
  now = utcnow()
  with write():
    row = Build.select(Build.application, Build.worker).where((Build.task_id == task_id) & (Build.status == "running")).first()
    updated = (Build.update(status=status, reason=reason, digest=digest, finished_at=now, updated_at=now)
               .where((Build.task_id == task_id) & (Build.status == "running")).execute()) if row else 0
  if updated and row:
    applications_changed((row.application_id,))
    Updates().changed(UpdateSource.WORKER_ENTRY, row.worker_id)


def interrupt_builds() -> int:
  """Ends every running build as interrupted: none survives a restart or a platform restore. How many it ended."""
  now = utcnow()
  with write():
    rows = list(Build.select(Build.application, Build.worker).where(Build.status == "running"))
    affected = {row.application_id for row in rows}
    workers = {row.worker_id for row in rows}
    interrupted = Build.update(status="interrupted", reason=INTERRUPTED, finished_at=now, updated_at=now).where(
        Build.status == "running").execute()
  if interrupted:
    applications_changed(affected)
    for hostname in workers:
      Updates().changed(UpdateSource.WORKER_ENTRY, hostname)
  return interrupted


def forget_builds(hostname: str, task_ids: set[str]) -> int:
  """Deletes the worker's succeeded builds among `task_ids`, whose images its registry no longer holds; how many."""
  if not task_ids:
    return 0
  condition = (Build.worker == hostname) & Build.task_id.in_(task_ids) & (Build.status == "succeeded")
  with write():
    affected = {row.application_id for row in Build.select(Build.application).where(condition)}
    forgotten = Build.delete().where(condition).execute()
  if forgotten:
    applications_changed(affected)
    Updates().changed(UpdateSource.WORKER_ENTRY, hostname)
  return forgotten


def forget_digests(hostname: str, digests: set[str]) -> int:
  """Deletes the worker's builds of the `digests` its registry no longer holds, after its cleanup deleted them; how
  many."""
  if not digests:
    return 0
  condition = (Build.worker == hostname) & Build.digest.in_(digests)
  with write():
    affected = {row.application_id for row in Build.select(Build.application).where(condition)}
    forgotten = Build.delete().where(condition).execute()
  if forgotten:
    applications_changed(affected)
    Updates().changed(UpdateSource.WORKER_ENTRY, hostname)
  return forgotten


def purge_builds(before: datetime) -> int:
  """Deletes the builds that ended without an image (failed, cancelled or interrupted) before `before`; how many. A
  succeeded build stays as long as its image does."""
  condition = (Build.status != "succeeded") & (Build.status != "running") & (Build.finished_at < before)
  with write():
    rows = list(Build.select(Build.application, Build.worker).where(condition))
    affected = {row.application_id for row in rows}
    workers = {row.worker_id for row in rows}
    purged = Build.delete().where(condition).execute()
  if purged:
    applications_changed(affected)
    for hostname in workers:
      Updates().changed(UpdateSource.WORKER_ENTRY, hostname)
  return purged
