"""The configured store's backup catalog: a backup's archive deleted before its row is marked deleted, the Backup table
made to mirror the store, the backups and rows past the retention period removed, and every backup cleared from the
store, with the requests that queue them. Each holds the global `backup` scope, or a part of it, and verifies its
target `storage_id` against the configured store at task start, so a store configured since is never touched. Also the
archives being deleted, and the backup lists and download links, which follow them."""
import logging
from datetime import timedelta

import config
from services.applications.commands import check_application_deletion, delete_application, delete_volume
from services.backups.catalog import UNFINISHED, CatalogPlan, CatalogRow, reconcile_catalog
from services.backups.commands import apply_catalog, mark_deleted, set_backup_note
from services.backups.download import download_link
from services.backups.keys import (APPLICATIONS_PREFIX, BACKUPS_PREFIX, PLATFORM_PREFIX, archive_key_of, archive_scope, expired_backup_keys,
                                   is_metadata_key, metadata_key, parse_platform_backup, parse_volume_archive, store_scope, taken_at)
from services.backups.metadata import decode_metadata, encode_metadata, validate_note
from services.backups.payload import backup_payload, platform_backups, volume_backups
from services.backups.updates import backups_changed
from services.containers.decisions import volume_deletion_refusal
from services.db.database import Database
from services.db.models import Backup, Container, Volume
from services.notification import Notifications
from services.s3 import S3, DeletionFailed
from services.updates import Fact
from utils.common import utcnow
from utils.errors import Conflict
from utils.executor import run_in_executor_with_context
from utils.logging import TaskFailed
from utils.queue import Added, OnConflict, Outcome

from .backups import configured_session

logger = logging.getLogger(__name__)


class BackupCatalogMixin:
  def deleting_archives(self) -> frozenset[tuple[str, str]]:
    """The store identity and key of each archive whose deletion is queued or running."""
    snapshot = self.task_snapshot()
    return frozenset((task["key"][1], task["key"][2]) for task in (*snapshot["running"], *snapshot["queued"])
                     if task["name"] == "delete_archive")

  def saving_notes(self) -> frozenset[tuple[str, str]]:
    """The store identity and key of each archive whose note update is queued or running."""
    snapshot = self.task_snapshot()
    return frozenset((task["key"][1], task["key"][2]) for task in (*snapshot["running"], *snapshot["queued"])
                     if task["name"] == "update_backup_note")

  def backup_catalog_queue_facts(self) -> list[Fact]:
    """The archives being deleted or having their note saved: the lists showing them are sent again when that changes."""
    def watch(reader):
      previous = frozenset()

      def changed(current):
        nonlocal previous
        if affected := current ^ previous:
          rows = Backup.select(Backup.storage_id, Backup.s3_path, Backup.source_volume_id).where(
              Backup.s3_path.in_([s3_path for _, s3_path in affected]))
          backups_changed(row.source_volume_id for row in rows if (row.storage_id, row.s3_path) in affected)
        previous = current

      return Fact(reader, on_change=changed)

    return [watch(self.deleting_archives), watch(self.saving_notes)]

  def platform_backup_list(self) -> list[dict]:
    """The platform backups in the configured store and, while nothing is configured, the copies found on workers, newest
    first."""
    copies = [] if Database().is_configured() else [backup_payload(copy, False) for copy in self.config_copies.values()]
    return sorted(platform_backups(self.deleting_archives(), self.saving_notes()) + copies,
                  key=lambda backup: backup["created_at"], reverse=True)

  def volume_backup_list(self, volume_id: str) -> list[dict]:
    return volume_backups(volume_id, self.deleting_archives(), self.saving_notes())

  def backup_download_link(self, backup_id: str) -> dict:
    """A link that downloads the backup (`download_link`); refused while its archive is being deleted."""
    backup = Backup.get_or_none((Backup.id == backup_id) & Backup.deleted_at.is_null())
    if backup is None:
      raise LookupError("Backup not found.")
    if (backup.storage_id, backup.s3_path) in self.deleting_archives():
      raise Conflict("A backup that is being deleted can't be downloaded.")
    return download_link(backup)

  def request_backup_deletion(self, backup_id: str) -> str | None:
    """Queues deletion of a completed backup's archive, then marks its rows in that store deleted, the task's id; a
    backup that was not completed has no archive and is marked deleted at once, with None. Refused while it is being
    taken."""
    backup = Backup.get_or_none((Backup.id == backup_id) & Backup.deleted_at.is_null())
    if backup is None:
      raise LookupError("Backup not found.")
    if backup.status in UNFINISHED:
      raise Conflict("A backup that is still being taken can't be deleted.")
    if backup.status != "succeeded":
      mark_deleted([backup.id])
      return None
    return self.request_archive_deletion(backup.s3_path, backup.storage_id, {
        "Backup of": backup.source_volume_name if backup.type == "application" else "the platform"}).task_id

  def request_archive_deletion(self, s3_path: str, storage_id: str, labels: dict[str, str]) -> Added:
    """Queues the deletion of one archive: a user's request, or the same asked again after an interruption."""
    return self.add_task(task=self.delete_archive, key=("delete_archive", storage_id, s3_path), scopes={archive_scope(s3_path)},
                         executor="main", params={"s3_path": s3_path, "storage_id": storage_id}, labels=labels)

  def request_backup_note(self, backup_id: str, note: str | None) -> str:
    """Queues writing or clearing the note sidecar for a completed backup in the configured store, then updating its
    catalog row. Refused when not completed, in another store, or being deleted. The task's id."""
    cleaned = validate_note(note)
    session = S3().session()
    backup = Backup.get_or_none((Backup.id == backup_id) & Backup.deleted_at.is_null())
    if backup is None:
      raise LookupError("Backup not found.")
    if backup.status != "succeeded":
      raise Conflict("Only a completed backup can have its note edited.")
    if backup.storage_id != session.identity:
      raise Conflict("This backup is not in the S3 storage set in Settings.")
    added = self.add_task(
        task=self.update_backup_note, key=("update_backup_note", backup.storage_id, backup.s3_path),
        scopes={archive_scope(backup.s3_path)}, executor="main", on_conflict=OnConflict.REPLACE,
        refused_by=(("delete_archive", ("delete_archive", backup.storage_id, backup.s3_path)),),
        params={"s3_path": backup.s3_path, "storage_id": backup.storage_id}, inputs={"note": cleaned},
        labels={"Backup of": backup.source_volume_name if backup.type == "application" else "the platform"})
    if added.outcome == Outcome.BLOCKED:
      raise Conflict("A backup that is being deleted can't be edited.")
    if added.outcome == Outcome.REFUSED:
      raise Conflict("Sage is not running, so the backup note can't be saved now.")
    return added.task_id

  async def update_backup_note(self, s3_path: str, storage_id: str, note: str | None):
    """Writes or deletes the archive's `.meta.json` sidecar in the configured store, then updates its Backup rows."""
    cleaned = validate_note(note)
    session = configured_session(storage_id)
    if session is None:
      logger.error(f"The archive {s3_path} is in a store that is no longer the configured one; its note was not saved.")
      raise TaskFailed()
    if not Backup.select().where((Backup.storage_id == storage_id) & (Backup.s3_path == s3_path)
                                 & (Backup.status == "succeeded") & Backup.deleted_at.is_null()).exists():
      logger.info(f"The backup {s3_path} was deleted before its note was saved; nothing to do.")
      return
    try:
      exists = await run_in_executor_with_context(session.key_exists, s3_path, raw_path=True)
    except Exception as error:
      Notifications().notify(f"The note for the backup taken at {taken_at(s3_path)} could not be saved: {error}",
                             "error", "/backups", ("update_backup_note", storage_id, s3_path))
      raise TaskFailed()
    if not exists:
      logger.error(f"The backup file {s3_path} is no longer in S3; its note was not written.")
      Notifications().notify(f"The note for the backup taken at {taken_at(s3_path)} could not be saved: "
                             "the backup file is no longer in S3.", "error", "/backups",
                             ("update_backup_note", storage_id, s3_path))
      raise TaskFailed()
    body = encode_metadata(cleaned)
    try:
      if body is None:
        await session.delete_object(metadata_key(s3_path), raw_path=True)
      else:
        await session.put_object(metadata_key(s3_path), body, content_type="application/json", raw_path=True)
    except Exception as error:
      Notifications().notify(f"The note for the backup taken at {taken_at(s3_path)} could not be saved: {error}",
                             "error", "/backups", ("update_backup_note", storage_id, s3_path))
      raise TaskFailed()
    set_backup_note(storage_id, s3_path, cleaned)
    logger.info(f"{'Saved' if body is not None else 'Cleared'} the note for {s3_path}.")

  async def delete_archive(self, s3_path: str, storage_id: str):
    """Deletes the archive and its metadata sidecar, then marks its rows in that store deleted; refused when the store
    is no longer configured."""
    session = configured_session(storage_id)
    if session is None:
      logger.error(f"The archive {s3_path} is in a store that is no longer the configured one; it was left there.")
      raise TaskFailed()
    try:
      await session.delete_key(s3_path, filter=lambda key: key in (s3_path, metadata_key(s3_path)), raw_path=True)
    except Exception as error:
      if isinstance(error, DeletionFailed) and s3_path in error.deleted:
        mark_deleted(list(Backup.select(Backup.id).where((Backup.storage_id == storage_id) & (Backup.s3_path == s3_path)).scalars()))
        Notifications().notify(
            f"The backup taken at {taken_at(s3_path)} was deleted from S3, but its metadata could not be removed: {error}",
            "error", "/backups", ("delete_archive", storage_id, s3_path))
      else:
        Notifications().notify(f"The backup taken at {taken_at(s3_path)} could not be deleted from S3: {error}", "error", "/backups",
                               ("delete_archive", storage_id, s3_path))
      raise TaskFailed()
    mark_deleted(list(Backup.select(Backup.id).where((Backup.storage_id == storage_id) & (Backup.s3_path == s3_path)).scalars()))
    logger.info(f"Deleted the archive {s3_path}.")

  def request_volume_deletion(self, volume_id: str):
    """Deletes the volume (`delete_volume`), then queues the deletion of its archives in the configured store; refused
    unless every container of its application is inactive with nothing queued on it, since a queued Deploy mounts the
    volumes it was requested with."""
    volume = Volume.get_or_none(Volume.id == volume_id)
    if volume is None:
      raise LookupError("Volume not found.")
    states = self.container_states(list(Container.select().where(Container.application == volume.application_id)))
    if refusal := volume_deletion_refusal((state.view, state.queued, state.restore_incident) for state in states.values()):
      raise Conflict(refusal)
    delete_volume(volume_id)
    self.request_volume_archives_deletion([volume])

  def request_application_deletion(self, application_id: int):
    """Deletes the application once it may be (`check_application_deletion`), after cancelling its builds, which can
    outlive its containers, then queues the deletion of each of its volumes' archives in the configured store; their
    rows and its builds' went with it."""
    check_application_deletion(application_id)
    self.cancel_builds(application_id)
    volumes = list(Volume.select().where(Volume.application == application_id))
    delete_application(application_id)
    self.request_volume_archives_deletion(volumes)

  def request_volume_archives_deletion(self, volumes: list[Volume]):
    """Queues, for each deleted volume, the deletion of its archives in the configured store, holding the store, so
    it waits for a backup still writing there; nothing without a store, the archives left where they are."""
    session = configured_session()
    if session is None:
      if volumes:
        logger.info("No backup store is configured, so the archives of the deleted volumes are left where they are.")
      return
    for volume in volumes:
      self.request_archives_deletion(volume.id, session.identity, {"Volume": volume.name})

  def request_archives_deletion(self, volume_id: str, storage_id: str, labels: dict[str, str]) -> Added:
    """Queues the deletion of a deleted volume's archives: with the volume, or asked again after an interruption."""
    return self.add_task(task=self.delete_volume_archives, key=("delete_volume_archives", storage_id, volume_id),
                         scopes={store_scope()}, executor="main", params={"volume_id": volume_id, "storage_id": storage_id},
                         labels=labels)

  async def delete_volume_archives(self, volume_id: str, storage_id: str):
    """Deletes every archive of the deleted volume from the store, with one listing of its folder, then marks its rows
    in that store deleted. Nothing when the configured store is another by now."""
    session = configured_session(storage_id)
    if session is None:
      logger.info("The configured store is not the one this deletion was asked for; nothing to do.")
      return
    try:
      deleted = await session.delete_key(
          f"{APPLICATIONS_PREFIX}/{volume_id}",
          filter=lambda key: (parsed := parse_volume_archive(archive_key_of(key), session.target.path)) is not None
          and parsed[0] == volume_id)
    except Exception as error:
      Notifications().notify(f"The backups of a deleted volume could not be removed from S3: {error}", "error", "/backups",
                             ("delete_volume_archives", volume_id))
      raise TaskFailed()
    mark_deleted(list(Backup.select(Backup.id).where(
        (Backup.source_volume_id == volume_id) & (Backup.storage_id == storage_id)).scalars()))
    logger.info(f"Removed the {len(deleted)} archive(s) of deleted volume {volume_id}.")

  def request_store_clear(self, endpoint: str, bucket: str, path: str) -> str:
    """Queues clearing the confirmed store under the backup scope, only while it is still configured."""
    session = S3().session()
    target = session.target
    if (endpoint, bucket, path.strip("/")) != (target.endpoint, target.bucket, target.path):
      raise Conflict("The configured S3 store has changed.")
    return self.add_task(task=self.clear_store, key=("clear_store", session.identity), scopes={store_scope()},
                         executor="main", params={"storage_id": session.identity}).task_id

  async def clear_store(self, storage_id: str):
    """Deletes every object under the store's backups folder with one listing, then every Backup row of that store.
    Nothing when the configured store is another by now."""
    session = configured_session(storage_id)
    if session is None:
      logger.info("The configured store is not the one this clear was asked for; nothing to do.")
      return
    prefix = session.get_full_path(BACKUPS_PREFIX)
    try:
      deleted = await session.delete_key(BACKUPS_PREFIX, filter=lambda key: key.startswith(f"{prefix}/"))
    except Exception as error:
      Notifications().notify(f"The backups could not all be removed from S3: {error}", "error", "/backups",
                             ("clear_store", storage_id))
      self.request_backup_discovery()
      raise TaskFailed()
    apply_catalog(CatalogPlan(deletes=list(Backup.select(Backup.id).where(Backup.storage_id == storage_id).scalars())))
    logger.info(f"Removed {len(deleted)} object(s) under {prefix}/ and every backup recorded in this store.")
    Notifications().notify("S3 backups cleared.", "success", "/backups", ("clear_store", storage_id))

  def request_backup_discovery(self, required: bool = False) -> str | None:
    """Queues making the Backup table mirror the configured store; without a store None, or a Conflict when
    `required` (a user's request). A request while one runs gets one of its own after it. The task's id."""
    session = S3().session() if required else configured_session()
    if session is None:
      return None
    return self.add_task(task=self.discover_backups, key=("discover_backups",), scopes={store_scope()},
                         executor="main", params={"storage_id": session.identity}, on_conflict=OnConflict.REPLACE).task_id

  async def discover_backups(self, storage_id: str):
    """Lists the platform backups and volume archives in the store, then reads the rows, and makes the table mirror the
    store (`reconcile_catalog`): rows of another store, and completed ones of an object gone, are dropped; rows left
    unfinished by an earlier run of the Manager are settled; listed backups no row records are added, a volume archive
    only while its volume is configured. Nothing when the configured store is another by now, whose own
    discovery follows its save."""
    session = configured_session(storage_id)
    if session is None:
      logger.info("The configured store is not the one this discovery was asked for; nothing to do.")
      return
    try:
      platform_objects = set(await session.get_keys(PLATFORM_PREFIX))
      volume_objects = set(await session.get_keys(APPLICATIONS_PREFIX))
    except Exception as error:
      logger.error(f"The backups in the store could not be listed: {error}")
      raise TaskFailed()
    meta_keys = {key for key in (platform_objects | volume_objects) if is_metadata_key(key)}
    platform_keys, volume_keys = platform_objects - meta_keys, volume_objects - meta_keys
    rows = list(Backup.select(Backup.s3_path, Backup.deleted_at).where(Backup.storage_id == session.identity))
    volumes = set(Volume.select(Volume.id).scalars())
    deleted_only = ({row.s3_path for row in rows if row.deleted_at is not None}
                    - {row.s3_path for row in rows if row.deleted_at is None})
    matched = ({key for key in platform_keys if parse_platform_backup(key, session.target.path)}
               | {key for key in volume_keys if (parsed := parse_volume_archive(key, session.target.path)) and parsed[0] in volumes}
               ) - deleted_only
    notes: dict[str, str | None] = {}
    for key in sorted(matched):
      sidecar = metadata_key(key)
      if sidecar not in meta_keys:
        notes[key] = None
        continue
      try:
        raw = await session.get_object(sidecar, raw_path=True)
      except Exception as error:
        logger.warning(f"Could not read backup metadata {sidecar}: {error}")
        continue
      notes[key] = decode_metadata(raw, sidecar).note if raw is not None else None
    if configured_session(storage_id) is None:
      logger.info("The configured store changed during discovery; nothing to apply.")
      return
    plan = None

    def build() -> CatalogPlan:
      nonlocal plan
      current_rows = [
          CatalogRow(row.id, row.s3_path, row.storage_id, row.status, row.deleted_at is not None, row.updated_at, row.note)
          for row in Backup.select(Backup.id, Backup.s3_path, Backup.storage_id, Backup.status, Backup.deleted_at,
                                   Backup.updated_at, Backup.note)]
      current_volumes = {volume.id: (volume.application_id, volume.name)
                         for volume in Volume.select(Volume.id, Volume.application, Volume.name)}
      current_workers = {container.id: container.worker_id for container in Container.select(Container.id, Container.worker)}
      plan = reconcile_catalog(session.identity, session.target.path, platform_keys, volume_keys, current_rows,
                               current_volumes, self.started_at, current_workers, notes)
      return plan

    apply_catalog(build)
    logger.info(f"Backups discovered: {len(plan.inserts)} added, {len(plan.settles)} settled, {len(plan.notes)} updated, "
                f"{len(plan.deletes)} dropped, {plan.unmatched} archive(s) of no configured volume left out.")

  def request_backup_retention(self):
    """Queues the removal of the configured store's backups past the retention period; nothing without a store."""
    session = configured_session()
    if session is None:
      return
    self.add_task(task=self.prune_backups, key=("prune_backups",), scopes={store_scope()},
                  executor="main", params={"storage_id": session.identity})

  async def prune_backups(self, storage_id: str):
    """Deletes from the store the platform backups and volume archives older than `config.BACKUP_RETENTION_DAYS`, those Sage
    took of the platform by itself after `config.AUTOMATIC_PLATFORM_BACKUP_RETENTION_DAYS`, but for the newest
    `config.BACKUPS_ALWAYS_KEPT` of each (`expired_backup_keys`), so that backups that keep failing never leave none; then the rows
    of those it deleted, those of a prefix that failed included, and the store's rows of that age that are not a
    completed backup or were deleted by the user. Nothing when the configured store is another by now, or while nothing is configured: the old backups are then what
    a lost Sage is restored from."""
    session = configured_session(storage_id)
    if session is None:
      logger.info("The configured store is not the one this retention was asked for; nothing to do.")
      return
    if not Database().is_configured():
      logger.info("Nothing is configured, so every backup is kept for a restore.")
      return
    now, deleted, failure = utcnow(), [], None
    cutoff = now - timedelta(days=config.BACKUP_RETENTION_DAYS)
    automatic_cutoff = now - timedelta(days=config.AUTOMATIC_PLATFORM_BACKUP_RETENTION_DAYS)
    for prefix in (PLATFORM_PREFIX, APPLICATIONS_PREFIX):
      try:
        expired = expired_backup_keys(await session.get_keys(prefix), session.target.path, cutoff, automatic_cutoff,
                                      config.BACKUPS_ALWAYS_KEPT)
        if expired:
          deleted += await session.delete_key(prefix, filter=expired.__contains__)
      except Exception as error:
        deleted += error.deleted if isinstance(error, DeletionFailed) else []
        failure = f"{failure + '; ' if failure else ''}{prefix}: {error}"
    apply_catalog(CatalogPlan(deletes=list(Backup.select(Backup.id).where((Backup.storage_id == session.identity) & (
        Backup.s3_path.in_(deleted) | ((Backup.created_at < cutoff)
                                       & ((Backup.status != "succeeded") | Backup.deleted_at.is_null(False))))).scalars())))
    if failure is not None:
      Notifications().notify(f"Old backups could not all be removed from S3: {failure}", "error", "/backups", ("prune_backups",))
      raise TaskFailed()
    logger.info(f"Removed {len(deleted)} backup(s) past their time from the store.")
