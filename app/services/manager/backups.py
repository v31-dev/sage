"""Volume backups: the manual backup of a stopped container's volumes, the backup of a running container's volumes by
their backup commands, manual or automatic, and the automatic backup of the others that keeps its container's runtime;
and the restore of a backup into a stopped container's volume, or in place into a volume with a backup command, with
the requests that queue them. Tasks name volumes
by their names in their labels: their ids mean nothing to people, and a backup can be restored into another volume, on
another container and worker."""
import logging
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta

from croniter import croniter

import config
from services.applications.rules import backs_up_live, backup_schedule_cron
from services.backups.commands import add_backups, settle_backups
from services.backups.decisions import slot_due
from services.backups.keys import VOLUME_ARCHIVE_SUFFIX, archive_name, archive_scope, archive_write_scope, taken_at, volume_archive_key
from services.backups.metadata import validate_note, write_backup_metadata
from services.containers.decisions import (RUNNING, RUNNING_VIEWS, STOPPED_VIEWS, emergency_by_intent, maintenance_refusal, outranked,
                                           stopped_by_intent)
from services.containers.placement import COMMAND_MARKER, placement_dir, placement_scope, placement_unit, runtime_name
from services.containers.record import Authority, Baseline, Settled
from services.containers.targets import Containers
from services.db.models import Application, Backup, Container, Instance, Project, Volume
from services.domains.callers import allowing
from services.history import record_container_event
from services.notification import Notifications
from services.s3 import S3, S3Session
from services.tailscale import CommandError, Tailscale, still_running
from utils.common import get_env, new_id, utcnow
from utils.errors import Conflict
from utils.logging import TaskFailed

from .lifecycle import NAMES, REFUSALS, Refused, Rejected, mark, precedence

logger = logging.getLogger(__name__)

# The views (headline and reason) each container may have for a manual backup or restore, by the rules it follows,
# with the refusal of any other. Live contracts let `emergency` through so `maintenance_refusal` gives its reason.
ADMITTED = {"backup_stopped": (STOPPED_VIEWS, "not_stopped"), "restore_stopped": (STOPPED_VIEWS, "not_stopped"),
            "backup_live": (RUNNING_VIEWS + (("emergency", None),), "not_running"),
            "restore_live": (RUNNING_VIEWS + STOPPED_VIEWS + (("emergency", None),), "not_settled")}


def configured_session(storage_id: str | None = None) -> S3Session | None:
  """The configured store's session; None when none is configured, or when it is not the store `storage_id` names."""
  try:
    session = S3().session()
  except Exception:
    return None
  return session if storage_id in (None, session.identity) else None


@contextmanager
def failing(backup_ids: list[str]):
  """Fails those of the backups the block leaves unfinished when it raises, its error as their reason. A block
  cancelled by the loop's shutdown leaves them to the next start's discovery."""
  try:
    yield
  except Exception as error:
    settle_backups(backup_ids, "failed", str(error) or "it could not be completed")
    raise


class BackupsMixin:
  def request_backup(self, application_id: int, volume_ids: list[str], note: str | None = None) -> list[str]:
    """Queues a backup of the volumes from each of the application's containers into the configured store, each in
    its container's maintenance slot under its volumes, so that only a request for the same volumes replaces a waiting
    one, all or none; refused unless every one of them is stopped, or for volumes with a backup command, running. Its
    task records its backups as it starts, of the kind the volumes are then (`backup_volumes`). The ids of the tasks
    queued."""
    cleaned = validate_note(note)
    session = S3().session()
    volumes = list(Volume.select().where((Volume.application == application_id) & Volume.id.in_(volume_ids))
                   .order_by(Volume.name))
    if not volume_ids or len(volumes) != len(set(volume_ids)):
      raise ValueError("Choose volumes of this application to back up.")
    live = {backs_up_live(volume.backup_command) for volume in volumes}
    if len(live) > 1:
      raise ValueError("Volumes with a backup command and volumes without one can't be backed up together.")
    containers = self.application_containers(application_id, "backup")
    refusal = self._request_refusal("backup_live" if live == {True} else "backup_stopped", containers)
    if refusal is not None:
      raise Conflict(f"A container of this application can't be backed up: {REFUSALS[refusal]}.")
    asked = [volume.id for volume in volumes]
    params = {"volume_ids": asked, "storage_id": session.identity, "requested_at": utcnow().isoformat(),
              **({"note": cleaned} if cleaned is not None else {})}
    return self.admitted_task_ids(self.add_tasks(*(
        self.lifecycle_request(container, "backup", self.backup_volumes, {}, params,
                               (archive_write_scope(session.identity, container.id),),
                               {"Volumes": ", ".join(volume.name for volume in volumes)}, intent=("backup", *sorted(asked)),
                               checked=True)
        for container in containers)))

  def request_automatic_backups(self, now: datetime, since_start: bool = False):
    """Queues, for each container of an application, an automatic backup of each of its volumes whose schedule has a
    slot at `now`'s minute, or with `since_start` each schedule's most recent slot before the Manager started, into the
    configured store; nothing without a store or while the queue is not running. Its task picks the volume's kind as
    it starts (`backup_automatic`). Each volume's slot is a request of its own, so every slot is queued, a repeat of one waiting is absorbed, and its task skips a slot already taken. It is on
    the container's scope: a user request waits behind a running one and is never refused or replaced by it."""
    if self.task_state() != "running":
      return
    session = configured_session()
    if session is None:
      return
    minute = now.replace(second=0, microsecond=0)
    for volume in Volume.select().where(Volume.backup_schedule.is_null(False)).order_by(Volume.name):
      cron = backup_schedule_cron(volume.backup_schedule)
      if since_start:
        slot = croniter(cron, self.started_at).get_prev(datetime)
      elif croniter.match(cron, now):
        slot = minute
      else:
        continue
      for container in (Container.select(Container, Application, Project).join(Application).join(Project)
                        .where(Container.application == volume.application_id)):
        if outranked("backup_automatic", container.intent) is not None:
          continue
        self.add_task(
            task=self.backup_automatic, key=("backup_automatic", container.id, volume.id, slot.isoformat()),
            scopes={placement_scope(container.worker_id, container.id), archive_write_scope(session.identity, container.id)},
            executor="main", params={"container_id": container.id, "volume_id": volume.id, "slot": slot.isoformat(),
                                     "storage_id": session.identity},
            labels={**self.container_labels(container), "Volume": volume.name}, **precedence("backup_automatic", container))

  def request_restore(self, container_id: str, backup_id: str, volume_id: str) -> str:
    """Queues the restore of a backup of any configured volume into the container's copy of `volume_id`, any volume
    of that container's application, in the container's maintenance slot; refused unless the backup is completed, of a
    configured volume, in the configured store and not being deleted, and the container is as the target volume's
    restore needs (`_restore_rule`). Its task restores as that volume's kind is then (`restore_volume`). The task's
    id."""
    session = S3().session()
    container = self.lifecycle_container(container_id)
    backup = Backup.get_or_none((Backup.id == backup_id) & Backup.deleted_at.is_null())
    if backup is None:
      raise LookupError("Backup not found.")
    if backup.status != "succeeded":
      raise Conflict("Only a completed backup can be restored.")
    volume = Volume.get_or_none((Volume.id == volume_id) & (Volume.application == container.application_id))
    if (backup.type != "application" or backup.source_volume_id is None
            or not Volume.select().where(Volume.id == backup.source_volume_id).exists() or volume is None):
      raise ValueError("Choose a backup of a configured volume, and a volume of this application.")
    if backup.storage_id != session.identity:
      raise Conflict("This backup is not in the S3 storage set in Settings.")
    if (backup.storage_id, backup.s3_path) in self.deleting_archives():
      raise Conflict("A backup that is being deleted can't be restored.")
    refusal = self._request_refusal(self._restore_rule(volume), [container])
    if refusal is not None:
      raise Conflict(f"This container can't receive a restore: {REFUSALS[refusal]}.")
    return self.admitted_task_id(self.add_task(**self.lifecycle_request(
        container, "restore", self.restore_volume, {},
        {"backup_id": backup.id, "volume_id": volume.id, "storage_id": session.identity},
        (archive_scope(session.identity, backup.s3_path),), {"Volume": volume.name, "Backup of": backup.source_volume_name},
        intent=("restore", volume.id))))

  async def backup_volumes(self, container_id: str, volume_ids: list[str], storage_id: str, requested_at: str,
                           note: str | None = None):
    """A manual backup of the container's volumes still configured, of the kind they are as it starts: by their backup
    commands while it runs (`backup_container_live`), else with it stopped (`backup_container`); refused when they
    are of both kinds then. Nothing when the container or its volumes are gone."""
    container = Container.get_or_none(Container.id == container_id)
    volumes = list(Volume.select().where((Volume.application == container.application_id) & Volume.id.in_(volume_ids))
                   .order_by(Volume.name)) if container is not None else []
    if not volumes:
      logger.info(f"The volumes of container {container_id} were deleted before their backup; nothing to do.")
      return
    if any(backs_up_live(volume.backup_command) for volume in volumes):
      await self.backup_container_live(container, volumes, storage_id, requested_at=requested_at, note=note)
    else:
      await self.backup_container(container, volumes, storage_id, requested_at, note=note)

  async def backup_automatic(self, container_id: str, volume_id: str, slot: str, storage_id: str):
    """An automatic backup of the container's volume for its `slot`, of the kind the volume is as it starts: by its
    backup command while the container runs (`backup_container_live`), else with the runtime kept
    (`backup_container_preserving`). Nothing when the volume or the container is gone."""
    container = Container.get_or_none(Container.id == container_id)
    volume = (Volume.get_or_none((Volume.id == volume_id) & (Volume.application == container.application_id))
              if container is not None else None)
    if volume is None:
      logger.info(f"Volume {volume_id} of container {container_id} was deleted before its backup; nothing to do.")
      return
    if backs_up_live(volume.backup_command):
      await self.backup_container_live(container, [volume], storage_id, slot=slot)
    else:
      await self.backup_container_preserving(container, volume, slot, storage_id)

  async def backup_container(self, container: Container, volumes: list[Volume], storage_id: str, requested_at: str,
                             note: str | None = None):
    """Records the backups of the volumes of a stopped container, takes them into the store it was requested for, then
    commits it stopped and succeeded. Refused while it runs, after a failed action, or once the configured store is
    another; an archive that fails fails it. Its backups are cancelled when the container is deleted before it begins.
    What earlier work left running in it is stopped first."""
    cleaned = validate_note(note)
    session, now = configured_session(storage_id), utcnow()
    backup_ids = add_backups(storage_id, datetime.fromisoformat(requested_at), False, [
        session.get_full_path(volume_archive_key(volume.id, container.id, archive_name(now))) for volume in volumes],
        volumes, container, note=cleaned) if session is not None else []
    with failing(backup_ids):
      begun = await self.begin_lifecycle(container.id, "backup_stopped", prepare=self._backup_check(
          "backup_stopped", session, volumes))
      if begun is None:
        settle_backups(backup_ids, "cancelled", "its container was deleted")
        return
      container, record = begun
      operation = record.operation
      try:
        await self.stop_leftovers(container.worker_id, container.id)
      except Exception as error:
        await self.fail_lifecycle(container, record, error, write_record=False)
      try:
        await Containers().write(container, record)
        failures = await self._archive(
            container, session, list(Backup.select().where(Backup.id.in_(backup_ids))), volumes, note=cleaned)
        if failures:
          raise Exception("; ".join(f"volume {name}: {reason}" for name, reason in failures.items()))
        verified_at = await self.stop_runtime(container.worker_id, container.id)
        now = utcnow()
        await Containers().write(container, replace(
            record, settled=Settled(operation.id, "stopped", "succeeded", now),
            operation=replace(operation, phase="settled", outcome="succeeded", finished_at=now, verified_on_worker_at=verified_at)))
      except Exception as error:
        await self.fail_lifecycle(container, record, error)
    record_container_event(container, "backup_stopped", "succeeded", operation.id, dedupe_key=f"{operation.id}:succeeded")
    await mark(container, "Backed up")
    name, page = self.container_notice(container)
    Notifications().notify(f"Backup of {', '.join(volume.name for volume in volumes)} from {name} created.", "success", page,
                           ("backup_stopped", container.id))

  async def backup_container_live(self, container: Container, volumes: list[Volume], storage_id: str,
                                  requested_at: str | None = None, slot: str | None = None, note: str | None = None):
    """Records the backups of the volumes of a running container, then for each runs its backup command in the
    container and takes the volume into the store it was requested for; refused when one of them has no command. It
    never acts on the runtime: it begins no operation on the worker, leaves the container's
    record as it is, and its failure leaves the container running. What earlier work left running in it is stopped
    first, and again after a failure, since a command can outlive its client. Refused unless the container runs the
    deployment its last action, which succeeded, applied, or once the configured store is another. Its backups are
    cancelled when the container is deleted before it begins. An automatic one names its `slot` and backs up its one
    volume when the slot is not taken yet (`slot_due`), and does nothing, recording nothing, while the container is
    meant to be stopped (`stopped_by_intent`) or to run in Emergency mode (`emergency_by_intent`); it tells only of a
    failure, a refusal included."""
    cleaned = validate_note(note)
    names, contract = ", ".join(volume.name for volume in volumes), "backup_live_automatic" if slot else "backup_live"
    if slot is not None:
      if self._slot_taken(container.id, volumes[0].id, storage_id, datetime.fromisoformat(slot)):
        logger.info(f"Volume {names} is already backed up for the slot {slot}; nothing to do.")
        return
      instance = Instance.get()
      target, authority = await Containers().read(container), Authority(instance.id, instance.state_generation, container.id)
      if stopped_by_intent(target, authority):
        logger.info(f"The container is stopped, and volume {names} is backed up only while it runs; nothing to do.")
        return
      if emergency_by_intent(target, authority):
        logger.info(f"The container is in Emergency mode, where its application doesn't run; volume {names} is not "
                    "backed up.")
        return
      logger.info(f"Volume {names} is due for the slot {slot}.")
    session, now = configured_session(storage_id), utcnow()
    backup_ids = add_backups(storage_id, datetime.fromisoformat(slot or requested_at), slot is not None, [
        session.get_full_path(volume_archive_key(volume.id, container.id, archive_name(now))) for volume in volumes],
        volumes, container, note=cleaned) if session is not None else []
    with failing(backup_ids):
      try:
        begun = await self.begin_lifecycle(container.id, contract, prepare=self._backup_check(
            "backup_live", session, volumes))
      except Rejected as rejected:
        if slot is not None:
          name, page = self.container_notice(container)
          Notifications().notify(f"{NAMES[contract]} of {names} from {name} failed: {rejected}", "error", page,
                                 (contract, container.id, *(volume.id for volume in volumes)))
        raise
      if begun is None:
        settle_backups(backup_ids, "cancelled", "its container was deleted")
        return
      container, record = begun
      operation, failure = record.operation, None
      try:
        await self.stop_leftovers(container.worker_id, container.id)
        failures = await self._archive(
            container, session, list(Backup.select().where(Backup.id.in_(backup_ids))), volumes, note=cleaned)
        if failures:
          failure = "; ".join(f"volume {name}: {reason}" for name, reason in failures.items())
      except Exception as error:
        failure = str(error) or type(error).__name__
      if failure is not None:
        try:
          await self.stop_leftovers(container.worker_id, container.id)
        except Exception as error:
          logger.warning(f"A backup command may still run in the container: {error}")
        record_container_event(container, contract, "failed", operation.id, reason={"error": failure},
                               dedupe_key=f"{operation.id}:failed")
        await mark(container, f"{NAMES[contract]} failed: {failure}")
        name, page = self.container_notice(container)
        Notifications().notify(f"{NAMES[contract]} of {names} from {name} failed: {failure}", "error", page,
                               (contract, container.id, *(volume.id for volume in volumes)))
        raise TaskFailed(failure)
    record_container_event(container, contract, "succeeded", operation.id, dedupe_key=f"{operation.id}:succeeded")
    await mark(container, "Backed up")
    if slot is not None:
      logger.info("Automatic backup done.")
      return
    name, page = self.container_notice(container)
    Notifications().notify(f"Backup of {names} from {name} created.", "success", page, (contract, container.id))

  async def backup_container_preserving(self, container: Container, volume: Volume, slot: str, storage_id: str):
    """Archives the container's volume when its `slot` is not taken yet in the store it was requested for (`slot_due`),
    recording its backup first, and keeps its runtime: whether it ran, and then the deployment and Docker containers it
    ran, are recorded before it is stopped as it is, and it is brought back to that after the archive, whatever it did.
    Nothing when the slot is taken. A failed archive with the runtime back fails
    the task and keeps the container's last outcome; a runtime that can't be brought back is stopped and settled failed.
    Refused, failing the task with a notice, when its last action failed, its runtime disagrees with it, its worker
    can't be reached or the configured store is another. Its backup is cancelled when the container is deleted
    before it begins. Nothing, recording nothing, while the container is meant to run in Emergency mode
    (`emergency_by_intent`). What earlier work left running in it is stopped first."""
    slot_at = datetime.fromisoformat(slot)
    if self._slot_taken(container.id, volume.id, storage_id, slot_at):
      logger.info(f"Volume {volume.name} is already backed up for the slot {slot}; nothing to do.")
      return
    instance = Instance.get()
    if emergency_by_intent(await Containers().read(container), Authority(instance.id, instance.state_generation, container.id)):
      logger.info(f"The container is in Emergency mode, where its application doesn't run; volume {volume.name} is not "
                  "backed up.")
      return
    logger.info(f"Volume {volume.name} is due for the slot {slot}.")
    session, now = configured_session(storage_id), utcnow()
    backup_ids = add_backups(storage_id, slot_at, True, [
        session.get_full_path(volume_archive_key(volume.id, container.id, archive_name(now)))],
        [volume], container) if session is not None else []
    with failing(backup_ids):
      try:
        begun = await self.begin_lifecycle(container.id, "backup_preserve", prepare=self._backup_check(
            "backup_preserve", session, [volume]))
      except Rejected as rejected:
        name, page = self.container_notice(container)
        Notifications().notify(f"Automatic backup of {volume.name} from {name} failed: {rejected}", "error", page,
                               ("backup_preserve", container.id, volume.id))
        raise
      if begun is None:
        settle_backups(backup_ids, "cancelled", "its container was deleted")
        return
      container, record = begun
      operation, host = record.operation, container.worker_id
      try:
        await self.stop_leftovers(host, container.id)
      except Exception as error:
        await self.fail_lifecycle(container, record, error, write_record=False)
      try:
        await Containers().write(container, record)
        if operation.baseline.runtime == "running":
          await self.quiesce_runtime(host, container.id)
        failure = next(iter((await self._archive(
            container, session, list(Backup.select().where(Backup.id.in_(backup_ids))), [volume])).values()), None)
      except Exception as error:
        if still_running(error):
          await self.fail_lifecycle(container, record, error)
        failure = str(error) or type(error).__name__
      try:
        verified_at, boot_id = await self.resume_runtime(host, container.id, operation.baseline)
      except Exception as error:
        await self.fail_lifecycle(container, record, CommandError(
            f"it could not be started again as it was before the backup: {error}", running=still_running(error)))
      settled = (replace(record.settled, boot_id=boot_id)
                 if operation.baseline.runtime == "running" and record.settled is not None else record.settled)
      try:
        await Containers().write(container, replace(record, settled=settled, operation=replace(
            operation, phase="settled", outcome="failed" if failure else "succeeded", reason=failure, finished_at=utcnow(),
            verified_on_worker_at=verified_at)))
      except Exception as error:
        failure = failure or f"its end could not be recorded on the worker: {error}"
      if failure is not None:
        record_container_event(container, "backup_preserve", "failed", operation.id, reason={"error": failure},
                               dedupe_key=f"{operation.id}:failed")
        await mark(container, f"Automatic backup failed: {failure}")
        name, page = self.container_notice(container)
        Notifications().notify(f"Automatic backup of {volume.name} from {name} failed: {failure}", "error", page,
                               ("backup_preserve", container.id, volume.id))
        raise TaskFailed(failure)
    record_container_event(container, "backup_preserve", "succeeded", operation.id, dedupe_key=f"{operation.id}:succeeded")
    await mark(container, "Backed up")
    logger.info("Automatic backup done.")

  async def restore_volume(self, container_id: str, backup_id: str, volume_id: str, storage_id: str):
    """A restore of the backup into the container's copy of the volume, of the kind the volume is as it starts: in
    place with a backup command (`restore_container_live`), else into the stopped container (`restore_container`)."""
    volume = Volume.get_or_none(Volume.id == volume_id)
    body = self.restore_container_live if volume is not None and backs_up_live(volume.backup_command) else self.restore_container
    await body(container_id, backup_id, volume, storage_id)

  async def restore_container(self, container_id: str, backup_id: str, volume: Volume | None, storage_id: str):
    """Replaces the container's copy of the volume with the backup, read from the store it was requested for, and
    commits the container stopped and succeeded. Refused while it runs or after a failed action, once the configured
    store is another, or when the selected backup or the volume is gone. Download, verification, decryption, unpack,
    re-checks and stopping leftovers run before the record is written, leaving the container untouched on failure or
    cancellation; once the executing record is written and the restore starts, a failure leaves it stopped and in
    error, the volume possibly part replaced, and a Deploy or Stop allowed."""
    session = configured_session(storage_id)
    backup = Backup.get_or_none((Backup.id == backup_id) & Backup.deleted_at.is_null() & (Backup.status == "succeeded"))
    begun = await self.begin_lifecycle(container_id, "restore_stopped",
                                       prepare=self._restore_check("restore_stopped", session, backup, volume))
    if begun is None:
      return
    container, record = begun
    operation = record.operation
    run = await self._prepare_restore(container, record, session, backup, volume, "restore_stopped")
    try:
      await Containers().write(container, record)
      await self._apply_restore(container, run, backup, volume)
      verified_at = await self.stop_runtime(container.worker_id, container.id)
      now = utcnow()
      await Containers().write(container, replace(
          record, settled=Settled(operation.id, "stopped", "succeeded", now),
          operation=replace(operation, phase="settled", outcome="succeeded", finished_at=now, verified_on_worker_at=verified_at)))
    except Exception as error:
      if not still_running(error):
        await self._cleanup_run(container.worker_id, run)
      await self.fail_lifecycle(container, record, error)
    record_container_event(container, "restore_stopped", "succeeded", operation.id,
                           reason={"volume": volume.name, "backup_of": backup.source_volume_name}, dedupe_key=f"{operation.id}:succeeded")
    await mark(container, f"Volume {volume.name} restored from a backup of {backup.source_volume_name}")
    name, page = self.container_notice(container)
    Notifications().notify(f"Volume {volume.name} of {name} restored from the backup of {backup.source_volume_name} taken at "
                           f"{taken_at(backup.s3_path)}.", "success", page, ("restore_stopped", container.id))

  async def restore_container_live(self, container_id: str, backup_id: str, volume: Volume, storage_id: str):
    """Puts the backup, read from the store it was requested for, in place of the files of the container's copy of a
    volume with a backup command, whether the container runs or not, then runs the volume's restore command in it.
    Refused unless the container is as the volume's restore needs (`_restore_rule`), once the configured store is
    another, or when the selected backup or the volume is gone. Download, verification, decryption, unpack, re-checks
    and stopping leftovers run before the record is written, leaving the container untouched on failure or cancellation.
    Once the executing record is written and the restore starts, a success settles the operation keeping the
    container's last outcome (and re-applies its domains), while any failure or interruption stops the container and
    settles it stopped and failed."""
    session = configured_session(storage_id)
    backup = Backup.get_or_none((Backup.id == backup_id) & Backup.deleted_at.is_null() & (Backup.status == "succeeded"))
    begun = await self.begin_lifecycle(container_id, "restore_live",
                                       prepare=self._restore_check("restore_live", session, backup, volume))
    if begun is None:
      return
    container, record = begun
    operation = record.operation
    run = await self._prepare_restore(container, record, session, backup, volume, "restore_live")
    try:
      await Containers().write(container, record)
      await self._apply_restore(container, run, backup, volume)
      reading, verified_at, _ = await self.inspect_runtime(container.worker_id, container.id)
      if record.settled is not None and record.settled.runtime_goal == "running":
        if reading.state != "running" or record.applied is None or reading.deployment_id != record.applied.deployment_id:
          raise Exception(f"the container is {reading.state} after the restore")
      elif reading.state in RUNNING:
        raise Exception(f"the container is {reading.state} after the restore")
      now = utcnow()
      await Containers().write(container, replace(
          record, operation=replace(operation, phase="settled", outcome="succeeded", finished_at=now,
                                    verified_on_worker_at=verified_at)))
    except Exception as error:
      if not still_running(error):
        await self._cleanup_run(container.worker_id, run)
        try:
          await self.stop_leftovers(container.worker_id, container.id)
        except Exception as stop_error:
          error = CommandError(f"{error}; {stop_error}", running=True)
      await self.fail_lifecycle(container, record, error)
    record_container_event(container, "restore_live", "succeeded", operation.id,
                           reason={"volume": volume.name, "backup_of": backup.source_volume_name}, dedupe_key=f"{operation.id}:succeeded")
    await mark(container, f"Volume {volume.name} restored from a backup of {backup.source_volume_name}")
    self.request_domain_applies([*(domain.id for domain in container.domains), *allowing(container.application_id)])
    name, page = self.container_notice(container)
    Notifications().notify(f"Volume {volume.name} of {name} restored from the backup of {backup.source_volume_name} taken at "
                           f"{taken_at(backup.s3_path)}.", "success", page, ("restore_live", container.id))

  @staticmethod
  def _restore_rule(volume: Volume) -> str:
    """The rules of `maintenance_refusal` and `ADMITTED` a restore into the volume follows: into a stopped container
    without a backup command; in place with one, and with a restore command the container running, as a backup by
    commands needs it."""
    if not backs_up_live(volume.backup_command):
      return "restore_stopped"
    return "backup_live" if volume.restore_command else "restore_live"

  def _restore_check(self, contract: str, session: S3Session | None, backup: Backup | None, volume: Volume | None):
    """The pre-check of a restore, for `begin_lifecycle`: the store it was requested for is the configured one, the
    backup is of a configured volume, the target volume, as the task read it as it started, is still configured, and
    the container is as that volume's restore needs (`_restore_rule`; into a stopped container for `restore_stopped`),
    its runtime read now."""
    async def prepare(container: Container, kept) -> None:
      if session is None or (backup is not None and backup.storage_id != session.identity):
        raise Refused("store_changed")
      if (backup is None or backup.type != "application" or backup.source_volume_id is None
              or not Volume.select().where(Volume.id == backup.source_volume_id).exists()):
        raise Refused("no_backup")
      if volume is None or not Volume.select().where(
              (Volume.id == volume.id) & (Volume.application == container.application_id)).exists():
        raise Refused("no_volumes")
      reading, _, _ = await self.inspect_runtime(container.worker_id, container.id)
      settled, applied = (kept.settled, kept.applied) if kept is not None else (None, None)
      refusal = maintenance_refusal("restore_stopped" if contract == "restore_stopped" else self._restore_rule(volume),
                                    settled, applied, reading)
      if refusal is not None:
        raise Refused(refusal)
    return prepare

  async def _prepare_restore(self, container: Container, record, session: S3Session, backup: Backup,
                             volume: Volume, contract: str) -> str:
    """Pre-effect staging for a volume restore: downloads, verifies, decrypts and unpacks the archive into a private
    temp folder, stops earlier leftovers, and re-verifies the volume's commands and the container's runtime. A failure
    cleans up the temp folder, records the failure and notifies without touching the record, volume or runtime. Returns
    the staged temp folder path."""
    run = f"{config.WORKER_TMP_DIR}/restore-{new_id()}"
    try:
      await self._stage_restore(container, run, session, backup, volume)
      await self.stop_leftovers(container.worker_id, container.id)
      current = Volume.get_or_none((Volume.id == volume.id) & (Volume.application == container.application_id))
      if current is None:
        raise Exception("its volume was deleted during the restore")
      if (current.backup_command, current.restore_command) != (volume.backup_command, volume.restore_command):
        raise Exception("the volume's commands were changed during the restore")
      reading, _, _ = await self.inspect_runtime(container.worker_id, container.id)
      rule = "restore_stopped" if contract == "restore_stopped" else self._restore_rule(volume)
      refusal = maintenance_refusal(rule, record.settled, record.applied, reading)
      if refusal is not None:
        raise Exception(REFUSALS[refusal])
    except Exception as error:
      reason = str(error) or type(error).__name__
      if not still_running(error):
        await self._cleanup_run(container.worker_id, run)
      record_container_event(container, contract, "failed", record.operation.id, reason={"error": reason},
                             dedupe_key=f"{record.operation.id}:failed")
      await mark(container, f"Restore failed: {reason}")
      name, page = self.container_notice(container)
      Notifications().notify(f"Restore of volume {volume.name} of {name} failed: {reason}", "error", page,
                             (contract, container.id))
      raise TaskFailed(reason)
    return run

  async def _stage_restore(self, container: Container, run: str, session: S3Session, backup: Backup, volume: Volume):
    """Downloads, authenticates, decrypts and unpacks the backup into `run/unpacked` on the worker with
    `restore_stage.sh`, removing its secrets and script before returning."""
    logger.info(f"Restoring volume {volume.name} from the backup of {backup.source_volume_name} taken at "
                f"{taken_at(backup.s3_path)}.")
    script = f"{run}/restore_stage.sh"
    await Tailscale().sync_file(container.worker_id, config.TEMPLATES_DIR / "worker/application/restore_stage.sh", script, {
        "RUN_DIR": run, "ARCHIVED_VOLUME_ID": backup.source_volume_id, "ENCRYPTION_KEY": get_env("ENCRYPTION_KEY"),
        "DOWNLOAD_URL": session.create_presigned_download_url(backup.s3_path, config.WORKER_LINK_SECONDS, raw_path=True),
    }, mode=0o700)
    await Tailscale().exec_command(container.worker_id, script, timeout=config.BACKUP_TIMEOUT_SECONDS,
                                   unit=placement_unit(container.id))

  async def _apply_restore(self, container: Container, run: str, backup: Backup, volume: Volume):
    """Replaces the container's copy of `volume` with the files staged in `run` using `restore_apply.sh`, then runs
    the restore command `volume` has, as the task read it as it started, in the container."""
    script = f"{run}/restore_apply.sh"
    await Tailscale().sync_file(container.worker_id, config.TEMPLATES_DIR / "worker/application/restore_apply.sh", script, {
        "RUN_DIR": run, "PLACEMENT_DIR": placement_dir(config.WORKER_HOME_DIR, container.id),
        "ARCHIVED_VOLUME_ID": backup.source_volume_id, "VOLUME_ID": volume.id,
        "RUNTIME_NAME": runtime_name(container.id), "COMMAND_MARKER": COMMAND_MARKER,
    }, mode=0o700,
        # After the keys are filled, so a placeholder in the command is never filled.
        formatter=lambda text: text.replace("${RESTORE_COMMAND}", volume.restore_command or ""))
    await Tailscale().exec_command(container.worker_id, script, timeout=config.BACKUP_TIMEOUT_SECONDS,
                                   unit=placement_unit(container.id))

  @staticmethod
  async def _cleanup_run(hostname: str, run: str):
    """Best-effort removal of a restore staging folder on the worker."""
    try:
      await Tailscale().exec_command(hostname, f"rm -rf {run}", timeout=30)
    except Exception:
      pass

  @staticmethod
  def _slot_taken(container_id: str, volume_id: str, storage_id: str, slot_at: datetime) -> bool:
    """Whether a backup of the container's volume in the store holds the slot (`slot_due`)."""
    buffer = timedelta(seconds=config.BACKUP_SLOT_BUFFER_SECONDS)
    return not slot_due(list(Backup.select(Backup.slot_at).where(
        (Backup.container_id == container_id) & (Backup.source_volume_id == volume_id) & (Backup.storage_id == storage_id)
        & Backup.slot_at.between(slot_at - buffer, slot_at + buffer)).scalars()), slot_at, buffer)

  def _request_refusal(self, contract: str, containers: list[Container]) -> str | None:
    """The first refusal one of the containers gives under the rules `contract` names: `ADMITTED`'s unless its view
    is one they take (inactive: its record this Sage's, its runtime current and stopped), then what
    `maintenance_refusal` gives from that record and runtime."""
    states = self.container_states(containers)
    views, refused = ADMITTED[contract]
    for container in containers:
      state = states[container.id]
      if (state.view.headline, state.view.reason) not in views:
        return refused
      record = state.target.record
      refusal = maintenance_refusal(contract, record.settled if record else None, record.applied if record else None,
                                    state.runtime.reading)
      if refusal is not None:
        return refusal
    return None

  def _backup_check(self, contract: str, session: S3Session | None, volumes: list[Volume]):
    """The pre-check of a backup, for `begin_lifecycle`: the store it was requested for is the configured one, its
    volumes, as the task read them as it started, are all of one kind and one of them is still configured, and the
    container is as `maintenance_refusal` needs it, its runtime read now; an automatic backup's baseline is what it
    found."""
    async def prepare(container: Container, kept) -> Baseline | None:
      if session is None:
        raise Refused("store_changed")
      if len({backs_up_live(volume.backup_command) for volume in volumes}) > 1:
        raise Refused("mixed_volumes")
      if not Volume.select().where((Volume.application == container.application_id)
                                   & Volume.id.in_([volume.id for volume in volumes])).exists():
        raise Refused("no_volumes")
      settled, applied = (kept.settled, kept.applied) if kept is not None else (None, None)
      reading, _, _ = await self.inspect_runtime(container.worker_id, container.id)
      refusal = maintenance_refusal(contract, settled, applied, reading)
      if refusal is not None:
        raise Refused(refusal)
      if contract != "backup_preserve":
        return None
      if settled.runtime_goal == "stopped":
        return Baseline(settled.operation_id, "stopped", None, ())
      return Baseline(settled.operation_id, "running", applied.deployment_id,
                      await self.runtime_ids(container.worker_id, container.id))
    return prepare

  async def _archive(self, container: Container, session: S3Session, backups: list[Backup],
                     volumes: list[Volume], note: str | None = None) -> dict[str, str]:
    """Takes each of the backups from the container's placement into the store at its key, running first in the
    container the backup command its volume has in `volumes`, as the task read them as it started, and settles it:
    succeeded once uploaded, failed with its error, cancelled when its volume is no longer configured, failed when its
    backup command is no longer the one read then. The error of each volume that failed, by its name; a backup whose
    command may still run raises once the backups left are settled failed."""
    failures, started = {}, {volume.id: volume for volume in volumes}
    pending = sorted(((started[backup.source_volume_id], backup) for backup in backups), key=lambda pair: pair[0].name)
    for index, (volume, backup) in enumerate(pending):
      current = Volume.get_or_none((Volume.id == volume.id) & (Volume.application == container.application_id))
      if current is None:
        settle_backups([backup.id], "cancelled", "its volume was deleted")
        continue
      if current.backup_command != volume.backup_command:
        failures[volume.name] = "its backup command was changed during the backup"
        settle_backups([backup.id], "failed", failures[volume.name])
        continue
      key, name = backup.s3_path, backup.s3_path.rsplit("/", 1)[-1].removesuffix(VOLUME_ARCHIVE_SUFFIX)
      run = f"{config.WORKER_TMP_DIR}/backup-{new_id()}"
      script = f"{run}/backup.sh"
      try:
        await Tailscale().sync_file(container.worker_id, config.TEMPLATES_DIR / "worker/application/backup.sh", script, {
            "RUN_DIR": run, "PLACEMENT_DIR": placement_dir(config.WORKER_HOME_DIR, container.id), "VOLUME_ID": volume.id,
            "ARCHIVE_NAME": name, "ENCRYPTION_KEY": get_env("ENCRYPTION_KEY"),
            "UPLOAD_URL": session.create_presigned_upload_url(key, config.WORKER_LINK_SECONDS, raw_path=True),
            "RUNTIME_NAME": runtime_name(container.id), "COMMAND_MARKER": COMMAND_MARKER,
        }, mode=0o700,
            # After the keys are filled, so a placeholder in the command is never filled.
            formatter=lambda text: text.replace("${BACKUP_COMMAND}", volume.backup_command or ""))
        await Tailscale().exec_command(container.worker_id, script, timeout=config.BACKUP_TIMEOUT_SECONDS,
                                       unit=placement_unit(container.id))
        await write_backup_metadata(session, key, note)
      except Exception as error:
        reason = str(error) or type(error).__name__
        if still_running(error):
          settle_backups([left.id for _, left in pending[index:]], "failed", reason)
          raise
        settle_backups([backup.id], "failed", reason)
        failures[volume.name] = reason
      else:
        settle_backups([backup.id], "succeeded")
        logger.info(f"Volume {volume.name} of container {container.id} backed up to {key}.")
    return failures
