import logging
import shutil

import config
from services.base import Base
from services.builds.commands import interrupt_builds
from services.certs import Certs
from services.db import migration_log
from services.db.database import Database
from services.db.models import Backup
from services.history import interrupt_tasks
from services.logs import Logs
from services.metrics import Metrics
from services.notification import Notifications
from services.s3 import S3
from services.settings import Settings
from services.tailscale import Tailscale
from services.worker_reports import WorkerReports
from utils.common import utcnow
from utils.executor import LANES
from utils.queue import TaskQueue

from .backup_catalog import BackupCatalogMixin
from .backups import BackupsMixin
from .builds import BuildsMixin
from .certificates import CertificatesMixin
from .containers import ContainersMixin
from .discovery import DiscoveryMixin
from .domains import DomainsMixin
from .lifecycle import LifecycleMixin
from .platform import PlatformMixin
from .queue import SCOPES, TASK_NAMES, QueueMixin
from .settings import SettingsMixin
from .summary import SummaryMixin
from .workers import WorkersMixin

logger = logging.getLogger(__name__)


class Manager(
    ContainersMixin,
    BuildsMixin,
    BackupsMixin,
    LifecycleMixin,
    BackupCatalogMixin,
    DomainsMixin,
    DiscoveryMixin,
    WorkersMixin,
    CertificatesMixin,
    PlatformMixin,
    SettingsMixin,
    SummaryMixin,
    QueueMixin,
    Base,
):
  def __init__(self):
    super().__init__()

    try:
      logger.info("Running Manager setup...")

      shutil.rmtree(config.TMP_DIR, ignore_errors=True)
      config.TMP_DIR.mkdir(parents=True)

      self.version = config.VERSION
      self.started_at = utcnow()

      # What each owner works out from the queue at every change of it.
      self.queue_facts = [*self.tasks_queue_facts(), *self.containers_queue_facts(), *self.domains_queue_facts(),
                          *self.workers_queue_facts(), *self.builds_queue_facts(), *self.platform_queue_facts(),
                          *self.backup_catalog_queue_facts(), *self.settings_queue_facts()]
      self.container_state = self.containers_state_fact()
      self.worker_state = self.workers_state_fact()
      self.tunnel_state = self.tunnels_fact()
      self._expired_holds: tuple[frozenset[str], frozenset[str]] = (frozenset(), frozenset())
      self._container_availability: dict[str, bool | None] = {}
      self._worker_readiness: dict[str, bool] = {}
      self._worker_workable: set[tuple[str, str | None]] = set()
      self._worker_tunnels_down: set[str] = set()
      self._reported_tunnels_down: set[str] = set()
      # When each worker's setup last failed or was refused, when its stack was last started for being down, and when
      # its removal last failed, on this process's monotonic clock: how often they are tried again.
      self.setup_failures = {}
      self.stack_repairs = {}
      self.removal_failures = {}
      self.cert_failures: dict[str, str] = {}
      # The key in the store and the content (`Database.digest`) of the last platform backup written since the Manager started.
      self.last_platform_backup: tuple[str, str] | None = None
      # The copies of a platform's configuration the last look on workers found, by id, each as a Backup no table holds.
      self.config_copies: dict[str, Backup] = {}

      self.task_queue = TaskQueue(scopes=SCOPES, executors=LANES, names=TASK_NAMES, save=self._save_tasks, interrupt=interrupt_tasks,
                                  notify=self._queue_changed, check=self._check_database)

      # Initialize all services
      Database()
      # No build survives a restart: the rows it left running are settled before anything can start one.
      if interrupted := interrupt_builds():
        logger.info(f"{interrupted} builds were interrupted when Sage stopped.")
      Logs().start_capture()
      WorkerReports()
      Tailscale()
      Settings()
      for consumer, key in ((Notifications(), "notifications"), (S3(), "s3")):
        saved = Settings().snapshot(key)
        consumer.install(saved.values, saved.revision)
      Certs()
      Metrics().start_sampler()
      # The queue is empty yet: every task still open was cut off when Sage stopped.
      self.interrupt_lost_tasks()
      Notifications().notify("Manager started.")
      self.notify_migration(migration_log.BOOT)
    except Exception as e:
      raise Exception(f"Manager setup failed : {e}.")


__all__ = ["Manager"]
