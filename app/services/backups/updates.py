"""What tells the backups' pages: the platform's list, unknown-volume backups, and each configured volume's."""
from collections.abc import Iterable

from services.db.models import Volume
from services.updates import Updates, UpdateSource


def backups_changed(volume_ids: Iterable[str | None]):
  """Backup rows were written, each of its source volume (None for a platform backup): the lists showing them are sent
  again."""
  ids = set(volume_ids)
  if None in ids:
    Updates().changed(UpdateSource.BACKUPS)
  non_none = ids - {None}
  if non_none:
    known = set(Volume.select(Volume.id).where(Volume.id.in_(non_none)).scalars())
    for volume_id in known:
      Updates().changed(UpdateSource.VOLUME_BACKUPS, volume_id)
    if non_none - known:
      Updates().changed(UpdateSource.UNKNOWN_BACKUPS)


def store_changed():
  """The configured store changed, and with it which backups every list shows."""
  Updates().changed(UpdateSource.UNKNOWN_BACKUPS)
  backups_changed([None, *Volume.select(Volume.id).scalars()])
