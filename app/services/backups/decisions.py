"""The backups' decisions: whether a schedule's slot is due, and whether a platform backup can be restored."""
from datetime import datetime, timedelta

from services.backups.keys import platform_versions


def slot_due(taken_at: list[datetime], slot: datetime, buffer: timedelta) -> bool:
  """Whether a schedule's `slot` is still to be backed up, for one container's volume or for the platform, from the
  times of its backups in the configured store: not while any of them, of any kind or outcome, deleted or not, is
  within `buffer` of it."""
  return not any(abs(at - slot) <= buffer for at in taken_at)


def platform_restore_refusal(s3_path: str, latest: int) -> str | None:
  """Why the platform backup at `s3_path` can't be restored by a Sage whose database's latest version is `latest`: one
  a later Sage took would be refused at its install. None when it can."""
  if (versions := platform_versions(s3_path)) and versions[1] > latest:
    return "A backup from a later version of Sage can't be restored."
  return None
