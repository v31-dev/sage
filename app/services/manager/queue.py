import logging
from contextlib import contextmanager
from datetime import timedelta

from services.db.writes import check_writable
from services.history import container_events, save_tasks, task_history_filters
from services.notification import Notifications
from services.settings import SETTING_DEFINITIONS
from services.updates import Fact, UpdateFeed, Updates, UpdateSource
from utils.db import unwritable
from utils.executor import LANES, NOTIFICATIONS_EXECUTOR, submit_with_context
from utils.queue import Added, Cancelled, Changes, Outcome, Store

from .backup_catalog import BackupCatalogMixin
from .lifecycle import REQUESTS
from .settings import SETTING_SECTIONS

logger = logging.getLogger(__name__)

SCOPES = frozenset({"worker", "certificate", "backup", "settings", "metrics", "cloudflare"})
# Every task's name, with what is stored of it (`Store`): a task of another name is refused, and the history's filter
# offers each.
TASK_NAMES = {
    **dict.fromkeys((
        *REQUESTS,
        "backup_automatic",
        "recover",
        "reset",
        "reboot_start",
        "converge_worker",
        "resync_worker",
        "build",
        "discover_builds",
        "add_worker",
        "repair_worker",
        "remove_worker",
        "reboot_worker",
        "delete_kept_folder",
        "discover_backups",
        "discover_config_copies",
        "delete_archive",
        "delete_volume_archives",
        "clear_store",
        "update_backup_note",
        "backup_platform",
        "backup_platform_automatic",
        "restore_platform",
        "refresh_latest_release",
        "send_summary_notification",
        # Only a section saved in the UI is tested there; the required env sections are only checked.
        *(f"test_{section}" for section in SETTING_DEFINITIONS),
    ), Store.REQUIRED),
    # Corrective work that is safe without a record.
    **dict.fromkeys((
        # The reconciles a change asks for.
        "apply_worker",
        "apply_dns",
        "cleanup_orphan",
        "record_crash",
        "repair_worker_stack",
        "repair_registry",
        "clean_registry",
        "cleanup_worker_tmp",
        "prune_worker",
        "renew_certificates",
        "prune_backups",
        "metrics_cleanup",
        "logs_cleanup",
        "purge_history",
        "safety_copies_cleanup",
    ), Store.BEST_EFFORT),
    # What is asked for every few minutes.
    **dict.fromkeys((
        "observe_workers",
        "refresh_worker_paths",
        "list_tunnels",
        "connect_cloudflare",
        "reconcile_worker",
        "reconcile_dns",
        "observe_containers",
        "list_records",
        "measure_disk",
        "read_record",
        "flush_metrics",
        "send_heartbeat",
        *(f"check_{section}" for section in SETTING_SECTIONS),
    ), Store.FAILURE),
}

# The one-time actions, as the notice of an interruption calls them. The work of any other task comes
# back: from a container's intent, a worker's row, or by a start or a schedule's next time. The exceptions are not worth a
# notice: a day's summary, and a settings test or a look on workers, which whoever asked sees unanswered.
ONE_TIME = {
    "backup": "Backup",
    "backup_automatic": "Automatic backup",
    "backup_platform": "Platform backup",
    "backup_platform_automatic": "Automatic platform backup",
    "restore": "Restore",
    "restore_platform": "Platform restore",
    "reboot_worker": "Worker restart",
    "repair_worker": "Worker repair",
    "resync_worker": "Worker resync",
    "delete_kept_folder": "Deletion of kept data",
    "delete_archive": "Deletion of a backup",
    "delete_volume_archives": "Deletion of a deleted volume's backups",
    "clear_store": "Deletion of all S3 backups",
    "update_backup_note": "Backup note",
}
# Those a start asks for when they had not started (`request_backup_catch_up`).
CAUGHT_UP = frozenset({"backup_automatic", "backup_platform_automatic"})
# Those asked for again with the params of their row (`_ask_again`), by the request that does.
ASK_AGAIN = {"delete_archive": BackupCatalogMixin.request_archive_deletion,
             "delete_volume_archives": BackupCatalogMixin.request_archives_deletion}
# How many of them the notice names.
NAMED = 5


def dropped_by_restart(task: dict) -> bool:
  """Whether a one-time action is lost when Sage stops before the `task` ended (`ONE_TIME`)."""
  name = task["name"]
  return name in ONE_TIME and name not in ASK_AGAIN and (task["started_at"] is not None or name not in CAUGHT_UP)


def interruption_notice(lost: list[dict]) -> tuple[str, str]:
  """The notice of the one-time actions `lost`, found interrupted together, and the path of the Tasks page showing them."""
  named = [ONE_TIME[task["name"]] + (f" ({', '.join(task['labels'].values())})" if task["labels"] else "") for task in lost[:NAMED]]
  if len(lost) > NAMED:
    named.append(f"and {len(lost) - NAMED} more")
  # Their end is when they were found: from it on none found earlier shows, and until it none queued later. The page
  # filters by the minute.
  found = lost[0]["finished_at"].replace(second=0, microsecond=0)
  page = f"/tasks?status=interrupted&from={found:%Y-%m-%dT%H:%MZ}&to={found + timedelta(minutes=1):%Y-%m-%dT%H:%MZ}"
  return (f"Interrupted, and may not have finished: {'; '.join(named)}. Sage doesn't repeat this by itself: check it, and ask "
          "again where needed."), page


def save_problem(error: Exception | None) -> str | None:
  """Why tasks can't be stored, given the `error` of a save; None without one. An error that isn't the database's to clear is a
  bug, which holds back required tasks all the same."""
  if error is None:
    return None
  return unwritable(error) or "Sage can't store its tasks: its log says why."


class QueueMixin:
  """Manager-facing surface for the operation queue."""

  def add_task(self, **params) -> Added:
    return self.task_queue.add_task(**params)

  def add_tasks(self, *requests: dict) -> list[Added]:
    return self.task_queue.add_tasks(*requests)

  def task_history_filters(self) -> dict:
    """The choices of the history's filters: every task name and executor lane, with those stored, and the statuses."""
    return task_history_filters(TASK_NAMES, LANES)

  def cancel_task(self, task_id: str) -> Cancelled:
    return self.task_queue.cancel_task(task_id)

  def is_busy(self, scopes: frozenset[str]) -> bool:
    return self.task_queue.is_busy(scopes)

  def has_task(self, prefix: tuple[str, ...], running_only: bool = False) -> bool:
    return self.task_queue.has_task(prefix, running_only)

  def pause_tasks(self):
    self.task_queue.pause()

  def resume_tasks(self):
    self.task_queue.resume()

  def add_restore(self, **params) -> Added:
    return self.task_queue.request_restore(**params)

  def end_restore(self):
    self.task_queue.end_restore()

  def stop_tasks(self):
    self.task_queue.stop()

  def task_state(self) -> str:
    """running, paused, restoring or stopping."""
    return self.task_queue.state.value

  def is_restoring(self) -> bool:
    """True while a platform restore is waiting or running, including during a stop drain."""
    return self.task_queue.restoring

  def dispatch_tick(self):
    """Starts what can start. A platform restore given up as it could not start is followed by what runs at startup, as one
    that ended is."""
    if self.task_queue.dispatch_tick():
      self.request_startup()

  def task_snapshot(self) -> dict:
    """Running + queued tasks held in memory by the queue, each with whether a restart now drops it (`dropped_by_restart`)."""
    return {section: [{**task, "dropped_by_restart": dropped_by_restart(task)} for task in tasks]
            for section, tasks in self.task_queue.snapshot().items()}

  def _live_tasks(self) -> list[dict]:
    snapshot = self.task_snapshot()
    return [*snapshot["running"], *snapshot["queued"]]

  def container_events(self, container_id: str, limit: int, after_id: int = 0) -> list[dict]:
    """The container's newest `limit` events (after the event `after_id`, if given), each with its task's times,
    running and queued tasks included."""
    return container_events(container_id, self._live_tasks(), limit, after_id)

  def tasks_queue_facts(self) -> list[Fact]:
    """What the queue itself holds that topics show: its tasks, its state and whether they can be stored."""
    return [Fact(self.task_snapshot, UpdateSource.TASKS), Fact(self.task_state, UpdateSource.QUEUE_STATE),
            Fact(self.database_problem, UpdateSource.DATABASE)]

  def database_problem(self) -> str | None:
    """Why tasks can't be stored, as the last try found it (`TaskQueue.save_error`); None when they can."""
    return save_problem(self.task_queue.save_error)

  def check_stored_tasks(self):
    """The minutely look at what is stored: whether anything can be (`TaskQueue.check_save`), and then the tasks that were lost."""
    if self.task_queue.check_save():
      self.interrupt_lost_tasks()

  def interrupt_lost_tasks(self) -> list[dict]:
    """Ends as interrupted the stored tasks the queue doesn't hold (`TaskQueue.interrupt_lost`), asks again for those it can
    (`_ask_again`), and sends a notice of those nothing asks for again (`interruption_notice`); their rows."""
    tasks = self.task_queue.interrupt_lost()
    lost = [task for task in tasks if dropped_by_restart(task) or (task["name"] in ASK_AGAIN and not self._ask_again(task))]
    if lost:
      message, page = interruption_notice(lost)
      Notifications().notify(message, "warning", page)
    return tasks

  def _ask_again(self, task: dict) -> bool:
    """Whether the work of the interrupted `task` was asked for again, by a new task with the params of its row. Only for
    idempotent tasks: it may have finished already, and runs again at any later time, so what it acts on has to be named in
    full by those params. Clearing the store isn't: run later, it would delete the backups taken since."""
    try:
      added = ASK_AGAIN[task["name"]](self, **task["params"], labels=task["labels"])
    except Exception as error:
      logger.error(f"Could not ask again for {task['name']} {task['task_id']}: {error}")
      return False
    if added.outcome not in (Outcome.ACCEPTED, Outcome.EXISTING):
      return False
    logger.info(f"Asked again for {task['name']} {task['task_id']}, as {added.task_id}.")
    return True

  def _save_tasks(self, changes: Changes) -> list[dict]:
    """Stores the queue's tasks (`save_tasks`)."""
    with self._telling_failure():
      return save_tasks(changes)

  def _check_database(self):
    with self._telling_failure():
      check_writable()

  @contextmanager
  def _telling_failure(self):
    """Sends a notice when what runs in it fails, which holds back required tasks (`save_problem`)."""
    try:
      yield
    except Exception as error:
      # On its own thread: the queue may hold its admission lock here, on the event loop.
      submit_with_context(NOTIFICATIONS_EXECUTOR, Notifications().notify,
                          f"{save_problem(error)} Until it can, changes may be refused, and tasks such as Deploys and scheduled "
                          "backups don't start.", "error", key=("database",))
      raise

  def _queue_changed(self, ended: list[dict]):
    """TaskQueue change hook, called from any thread after the tasks or the state changed, with the rows of the tasks that
    ended, which go to the history's feed. Each owner's facts that come from the queue (`queue_facts`) are checked."""
    if ended:
      Updates().publish(UpdateFeed.TASK_HISTORY, ended)
    for fact in self.queue_facts:
      fact.check()
