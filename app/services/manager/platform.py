"""The platform's backup, which keeps its configuration in the store, and its restore, which installs one as a restart
of the Manager would find it; what runs when Sage starts, at startup and after a restore; its daily cleanup and the
minutely write of the metrics; the check for a newer release; and the restore and backup facts the pages show."""
import logging
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from croniter import croniter

import config
from services.backups.commands import add_backups, settle_backups
from services.backups.decisions import platform_restore_refusal, slot_due
from services.backups.keys import (BACKUP_TIMESTAMP_FORMAT, PLATFORM_BACKUP_SUFFIX, PLATFORM_PREFIX, archive_name, archive_write_scope,
                                   platform_backup_key, taken_at, timestamp_from_key)
from services.backups.metadata import validate_note, write_backup_metadata
from services.builds.commands import interrupt_builds
from services.containers.targets import Containers
from services.db import migrations
from services.db.database import Database
from services.db.migration_log import MigrationRuns
from services.db.models import Backup
from services.domains.state import Domains
from services.history import purge_history
from services.logs import Logs
from services.metrics import Metrics, metrics_scope
from services.notification import Notifications
from services.releases import Releases
from services.s3 import S3
from services.settings import Settings
from services.tailscale import Tailscale
from services.updates import Fact, UpdateSource
from services.worker_reports import WorkerReports
from services.workers.state import Workers
from utils.archive import decrypt_file, encrypt_file
from utils.common import get_env, utcnow
from utils.errors import Conflict
from utils.executor import run_in_executor_with_context
from utils.logging import TaskFailed
from utils.queue import OnConflict, Outcome

from .backups import configured_session, failing

logger = logging.getLogger(__name__)


class PlatformMixin:
  def platform_queue_facts(self) -> list[Fact]:
    return [Fact(self.restoring_from, UpdateSource.RESTORING), Fact(self.backup_status, UpdateSource.BACKUP_STATUS)]

  def backup_status(self) -> dict:
    """Whether a platform backup is running, whether backups are being discovered and whether the store is being
    cleared."""
    return {"platform_backup_in_progress": self.has_task(("backup_platform",), running_only=True),
            "discovery_in_progress": self.has_task(("discover_backups",)),
            "clear_in_progress": self.has_task(("clear_store",))}

  def info(self) -> dict:
    """What every page shows of the manager, from memory only: it is the health check and is served while paused or
    restoring. A settings status that cannot be built is none, with the error logged."""
    try:
      settings = self.settings_status()
    except Exception:
      logger.error("Could not build the settings status.", exc_info=True)
      settings = None
    return {
        "version": self.version,
        "latest_version": Releases().latest_version,
        "domain": get_env("DOMAIN"),
        "name": get_env("TS_NAME"),
        "ip": Tailscale().ip(),
        "start_time": self.started_at.isoformat(),
        "state": self.task_state(),
        "restoring_from": self.restoring_from(),
        "database": self.database_problem(),
        "migration": MigrationRuns().latest(),
        "settings": settings,
    }

  def restoring_from(self) -> str | None:
    """When the backup being restored was taken, while restoring."""
    if self.task_state() != "restoring":
      return None
    snapshot = self.task_snapshot()
    for task in (*snapshot["running"], *snapshot["queued"]):
      if task["name"] == "restore_platform" and (timestamp := timestamp_from_key(task["key"][1])):
        return datetime.strptime(timestamp, BACKUP_TIMESTAMP_FORMAT).isoformat()
    return None

  def request_startup(self):
    """Requests what runs when Sage starts, at startup and after a platform restore: the workers' observation, whose
    setups follow, and their paths; the containers' observation; the certificates' renewal; the Domain pass, whose
    discovery follows; the settings checks; the backup discovery; the release check."""
    self.request_worker_observation()
    self.request_worker_paths()
    self.request_tunnel_listing()
    self.request_container_observation()
    self.request_certificate_renewal()
    self.request_dns_reconcile()
    self.request_settings_checks()
    # Last, those that are refused while the database can't be written.
    self.request_backup_discovery()
    self.request_release_check()

  def request_cleanup(self):
    """Requests the daily cleanup, each part a task of its own: the metrics, logs, history and the copies
    beside the database past their retention, each worker's temp folder and unused images, each build worker's registry, and
    the store's old backups."""
    self.add_task(task=Metrics().cleanup, key=("metrics_cleanup",), scopes={metrics_scope()}, executor="main")
    self.add_task(task=Logs().cleanup, key=("logs_cleanup",), scopes=set(), executor="common")
    self.add_task(task=purge_history, key=("purge_history",), scopes=set(), executor="common")
    self.add_task(task=Database().remove_safety_copies, key=("safety_copies_cleanup",), scopes=set(), executor="common")
    self.request_worker_tmp_cleanup()
    self.request_worker_prune()
    self.request_registry_cleanup()
    self.request_backup_retention()

  def request_metrics_flush(self):
    """Queues the write of the metrics' completed minutes, the manager's and each worker's."""
    self.add_task(task=Metrics().flush, key=("flush_metrics",), scopes={metrics_scope()}, executor="main")

  def request_release_check(self) -> str:
    """Queues fetching the newest release, from the schedule, at startup and when asked for; one queued or running
    does it. The task's id."""
    return self.add_task(task=Releases().refresh, key=("refresh_latest_release",), scopes=set(), executor="main").task_id

  def request_platform_backup(self, slot: datetime | None = None, note: str | None = None) -> str | None:
    """Queues a platform backup into the configured store; None while the queue is not running, and without a store
    the schedule's is None and a user's a Conflict. A user's request has one key, so one waits at most and one asked while another runs is queued after it, its snapshot
    taken then; the schedule's names its `slot` in its key, so it never replaces a user's request, a repeat of a slot
    waiting is absorbed, and its task skips a slot already taken. It holds only its part of the store, so it runs
    alongside other work. Its task records its backup as it starts. The task's id."""
    cleaned = validate_note(note)
    if self.task_state() != "running":
      return None
    session = S3().session() if slot is None else configured_session()
    if session is None:
      return None
    if slot is None:
      name, key, on_conflict, timing = "backup_platform", ("backup_platform",), OnConflict.REPLACE, {"requested_at": utcnow().isoformat()}
    else:
      at = slot.replace(second=0, microsecond=0).isoformat()
      name, key, on_conflict, timing = "backup_platform_automatic", ("backup_platform", at), OnConflict.DEDUP, {"slot": at}
    params = {"storage_id": session.identity, **timing}
    return self.add_task(task=self.backup_platform, name=name, key=key, scopes={archive_write_scope("platform")},
                         executor="main", params=params, inputs={"note": cleaned}, on_conflict=on_conflict).task_id

  def request_backup_catch_up(self, platform_cron: str):
    """Requests, once after the Manager starts, each backup schedule's most recent slot before the start that no
    backup holds: each volume's on each container of its application, and the platform's (`platform_cron`)."""
    self.request_automatic_backups(utcnow(), since_start=True)
    self.request_platform_backup(croniter(platform_cron, self.started_at).get_prev(datetime))

  async def backup_platform(self, storage_id: str, slot: str | None = None, requested_at: str | None = None,
                            note: str | None = None):
    """Writes the platform's configuration (`Database.snapshot`), encrypted, into the store it was requested for,
    recording its backup first and settling it succeeded: the schedule's for its `slot`, skipped when a platform backup
    of that store holds the slot (`slot_due`); a user's for when it was asked. Refused, with no backup recorded, once
    the configured store is another."""
    cleaned = validate_note(note)
    slot_at, buffer = datetime.fromisoformat(slot or requested_at), timedelta(seconds=config.BACKUP_SLOT_BUFFER_SECONDS)
    if slot is not None and not slot_due(list(Backup.select(Backup.slot_at).where(
            (Backup.type == "platform") & (Backup.storage_id == storage_id)
            & Backup.slot_at.between(slot_at - buffer, slot_at + buffer)).scalars()), slot_at, buffer):
      logger.info(f"The platform's backup slot {slot} is already taken; nothing to do.")
      return
    session = configured_session(storage_id)
    if session is None:
      logger.error("The configured store is not the one this backup was asked for; nothing was written.")
      raise TaskFailed("the backup storage has changed")
    key = platform_backup_key(archive_name(utcnow()), config.VERSION, len(migrations.STEPS))
    backup_ids = add_backups(storage_id, slot_at, slot is not None, [session.get_full_path(key)], note=cleaned)
    name = key.rsplit("/", 1)[-1].removesuffix(PLATFORM_BACKUP_SUFFIX)
    with failing(backup_ids):
      try:
        with TemporaryDirectory(dir=config.TMP_DIR) as directory:
          plain, encrypted = Path(directory) / f"{name}.db", Path(directory) / f"{name}{PLATFORM_BACKUP_SUFFIX}"
          await run_in_executor_with_context(Database().snapshot, plain)
          await run_in_executor_with_context(encrypt_file, plain, encrypted)
          uploaded = await session.upload_to_key(encrypted, PLATFORM_PREFIX)
        await write_backup_metadata(session, uploaded, cleaned)
      except Exception as error:
        Notifications().notify(f"The platform backup failed: {error}", "error", "/backups", ("backup_platform",))
        raise TaskFailed(str(error) or type(error).__name__)
    settle_backups(backup_ids, "succeeded")
    logger.info(f"Platform backup written to {uploaded}.")
    Notifications().notify("Platform backup created.", "success", "/backups", ("backup_platform",))

  def request_platform_restore(self, backup_id: str) -> str:
    """Requests the restore of a completed platform backup in the configured store, not being deleted: from now on every other request is refused,
    and the restore starts once the tasks queued before it have finished. The task's id."""
    session = S3().session()
    backup = Backup.get_or_none((Backup.id == backup_id) & Backup.deleted_at.is_null())
    if backup is None:
      raise LookupError("Backup not found.")
    if backup.type != "platform":
      raise ValueError("Only a platform backup restores the platform.")
    if backup.status != "succeeded":
      raise Conflict("Only a completed backup can be restored.")
    if backup.storage_id != session.identity:
      raise Conflict("This backup is not in the S3 storage set in Settings.")
    if (backup.storage_id, backup.s3_path) in self.deleting_archives():
      raise Conflict("A backup that is being deleted can't be restored.")
    if refusal := platform_restore_refusal(backup.s3_path, len(migrations.STEPS)):
      raise Conflict(refusal)
    added = self.add_restore(task=self.restore_platform, name="restore_platform", key=("restore_platform", backup.s3_path),
                             executor="main", params={"s3_path": backup.s3_path, "storage_id": backup.storage_id})
    if added.outcome == Outcome.REFUSED:
      raise Conflict("Sage is not running, so it can't restore now.")
    return added.task_id

  async def restore_platform(self, s3_path: str, storage_id: str):
    """Restores a platform backup as a restart of the Manager would find it. It runs alone in the queue's restoring
    state: every other request is refused, the tasks queued before it have finished, and the API refuses changes and
    the ingest API the workers' reports. It downloads the backup from the store it was requested for and installs it
    (`Database.install`: the configuration replaced, the history and the Backup rows started empty), keeps the
    configured S3 settings, installs the other settings' consumers, clears what is held in memory of the old
    configuration and settles the builds the backup holds running as interrupted; then the restoring state ends and what runs at startup is requested. A failure before the install
    leaves the database as it was and still runs the startup requests to reconcile any follow-ups refused while draining."""
    restored = False
    try:
      session = configured_session(storage_id)
      if session is None:
        raise Exception("the configured store is not the one this restore was asked for")
      store = Settings().get("s3")
      with TemporaryDirectory(dir=config.TMP_DIR, ignore_cleanup_errors=True) as directory:
        encrypted, plain = Path(directory) / "platform.db.enc", Path(directory) / "platform.db"
        await session.download_key(s3_path, str(encrypted), raw_path=True)
        await run_in_executor_with_context(decrypt_file, encrypted, plain)
        logger.info(f"Downloaded and decrypted the backup taken at {taken_at(s3_path)}.")
        run = await run_in_executor_with_context(Database().install, plain, {"s3": store})
        restored = True
        logger.info(f"Installed it (migration run {run}).")
      Settings().load_all()
      for consumer, key in ((S3(), "s3"), (Notifications(), "notifications")):
        saved = Settings().snapshot(key)
        consumer.install(saved.values, saved.revision)
      for owner in (Containers(), Workers(), WorkerReports(), Domains()):
        owner.clear()
      # Before the queue reopens: no build survives a restore either.
      interrupt_builds()
      # A worker may have another machine by the backup: neither the connection nor what was observed of it counts.
      await Tailscale().clear()
      for held in (self.setup_failures, self.stack_repairs, self.removal_failures, self.cert_failures):
        held.clear()
      self._expired_holds = (frozenset(), frozenset())
      self._container_availability.clear()
      self._worker_readiness.clear()
      self._worker_workable.clear()
      logger.info("Settings and memory reloaded.")
    except Exception as error:
      Notifications().notify(f"The platform restore from the backup taken at {taken_at(s3_path)} failed"
                             f"{'' if restored else '; nothing changed'}: {error}", "error", "/backups", ("restore_platform",))
      raise TaskFailed()
    finally:
      self.end_restore()
      self.request_startup()
    Notifications().notify(f"Platform restored from the backup taken at {taken_at(s3_path)}.", "success", "/backups",
                           ("restore_platform",))
    self.notify_migration(run)

  def notify_migration(self, run: str):
    """Tells of `run` of the migration history when this process recorded it: what it brought the data up to and how
    many steps it left to do by hand, linking to its log."""
    migration = MigrationRuns().latest()
    if not migration or migration["run"] != run:
      return
    source = "The platform restore" if migration["trigger"] == "restore" else "This start of Sage"
    left = (f" It left {migration['actions']} {'step' if migration['actions'] == 1 else 'steps'} to do by hand."
            if migration["actions"] else "")
    Notifications().notify(f"{source} brought its data up to v{migration['release']}.{left}",
                           "warning" if migration["actions"] else "info", f"/upgrade?migration={run}")
