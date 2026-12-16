"""What tells the backups' pages: the platform's list and each volume's."""
from collections.abc import Iterable

from services.db.models import Volume
from services.updates import Updates, UpdateSource


def backups_changed(volume_ids: Iterable[str | None]):
  """Backup rows were written, each of its source volume (None for a platform backup): the lists showing them are sent
  again."""
  volume_ids = set(volume_ids)
  if None in volume_ids:
    Updates().changed(UpdateSource.BACKUPS)
  for volume_id in volume_ids - {None}:
    Updates().changed(UpdateSource.VOLUME_BACKUPS, volume_id)


def store_changed():
  """The configured store changed, and with it which backups every list shows."""
  backups_changed([None, *Volume.select(Volume.id).scalars()])
