"""The writes of the builds' rows: a build's start, its commit and its end by its task's id, the rows a restart cut
off, and those whose image a registry no longer holds. Each tells the Builds page when it wrote a row."""
from datetime import datetime

from services.builds.updates import builds_changed
from services.db.models import Application, Build, Worker
from services.db.writes import write
from utils.common import utcnow

# What each end of a build says of it when it has nothing more to say.
INTERRUPTED = "Sage restarted while it ran"
CANCELLED = "it was cancelled"


def begin_build(task_id: str, application_id: int, hostname: str, ref: str, build_hash: str) -> str | None:
  """Records the build running, unless its application is gone (`application`) or its worker no longer runs builds
  (`worker`): why it wasn't recorded."""
  with write():
    if not Application.select().where(Application.id == application_id).exists():
      return "application"
    if not Worker.select().where((Worker.hostname == hostname) & Worker.builds & ~Worker.removing).exists():
      return "worker"
    now = utcnow()
    Build.create(task_id=task_id, application=application_id, worker=hostname, ref=ref, build_hash=build_hash,
                 status="running", started_at=now)
  builds_changed()
  return None


def resolve_build(task_id: str, sha: str):
  """Records the commit the running build's ref resolved to."""
  with write():
    updated = Build.update(sha=sha, updated_at=utcnow()).where((Build.task_id == task_id) & (Build.status == "running")).execute()
  if updated:
    builds_changed()


def settle_build(task_id: str, status: str, reason: str | None = None, digest: str | None = None):
  """Ends the running build: `succeeded` with the digest its registry holds, or failed, cancelled or interrupted with
  the reason. A row gone with its application or worker, or already ended, is left as it is."""
  now = utcnow()
  with write():
    updated = Build.update(status=status, reason=reason, digest=digest, finished_at=now, updated_at=now).where(
        (Build.task_id == task_id) & (Build.status == "running")).execute()
  if updated:
    builds_changed()


def interrupt_builds() -> int:
  """Ends every running build as interrupted: none survives a restart or a platform restore. How many it ended."""
  now = utcnow()
  with write():
    interrupted = Build.update(status="interrupted", reason=INTERRUPTED, finished_at=now, updated_at=now).where(
        Build.status == "running").execute()
  if interrupted:
    builds_changed()
  return interrupted


def forget_builds(hostname: str, task_ids: set[str]) -> int:
  """Deletes the worker's succeeded builds among `task_ids`, whose images its registry no longer holds; how many."""
  if not task_ids:
    return 0
  with write():
    forgotten = Build.delete().where((Build.worker == hostname) & Build.task_id.in_(task_ids)
                                     & (Build.status == "succeeded")).execute()
  if forgotten:
    builds_changed()
  return forgotten


def forget_digests(hostname: str, digests: set[str]) -> int:
  """Deletes the worker's builds of the `digests` its registry no longer holds, after its cleanup deleted them; how
  many."""
  if not digests:
    return 0
  with write():
    forgotten = Build.delete().where((Build.worker == hostname) & Build.digest.in_(digests)).execute()
  if forgotten:
    builds_changed()
  return forgotten


def purge_builds(before: datetime) -> int:
  """Deletes the builds that ended without an image (failed, cancelled or interrupted) before `before`; how many. A
  succeeded build stays as long as its image does."""
  with write():
    purged = Build.delete().where((Build.status != "succeeded") & (Build.status != "running")
                                  & (Build.finished_at < before)).execute()
  if purged:
    builds_changed()
  return purged
