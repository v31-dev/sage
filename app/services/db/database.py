import hashlib
import logging
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from peewee import SqliteDatabase

import config
from services.base import Base
from utils.common import new_id, utcnow
from utils.db import SqliteFile
from utils.logging import task_id

from . import migrations, migrator
from .models import (Application, Backup, Build, Container, ContainerEvent, Domain, DomainCaller, File, GlobalEnv, Instance, Notification, Project,
                     Setting, Task, Volume, Worker, WorkerEvent, db)

logger = logging.getLogger(__name__)

MODELS = [Setting, Instance, GlobalEnv, Project, Application, Volume, File, Domain, DomainCaller, Worker, Container, ContainerEvent, WorkerEvent,
          Notification, Backup, Task, Build]
# What happened rather than what is configured: never in a platform backup, and emptied by a restore, but for its own task.
HISTORY = (ContainerEvent, WorkerEvent, Notification, Task)
# What a platform backup leaves out and a restore empties: the history, the Backup rows, which mirror the store, and the
# builds, whose images are found again in their registries or built again.
NOT_BACKED_UP = (*HISTORY, Backup, Build)


class Database(Base):
  def __init__(self):
    super().__init__()

    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db.init(
        str(config.DB_PATH),
        pragmas={
            "journal_mode": "wal",  # Allow readers while writer active.
            "cache_size": -64000,  # 64 MB page cache.
            "foreign_keys": 1,  # Enforce FK constraints.
            "busy_timeout": 5000,  # Wait up to 5s before returning SQLITE_BUSY.
        },
    )
    db.connect(reuse_if_open=True)

    self.migrate()

    logger.info("Connected to database.")

  def migrate(self):
    """Brings the database to this version's schema at boot (`migrator.migrate`), keeping a copy from before its steps, and
    gives the manager what it always has (`_add_own_rows`)."""
    migrator.migrate(db, migrations.BASELINE, migrations.STEPS, migrator.models_schema(MODELS), keep_copy=True)
    self._add_own_rows(db)

  @staticmethod
  def _add_own_rows(file: SqliteDatabase):
    """Gives the database `file` the manager's identity and its global env's row if it has none."""
    # Not `exists()`: peewee runs it on the live database, whichever it is given.
    if not list(Instance.select().execute(file)):
      Instance.insert(id=new_id()).execute(file)
    GlobalEnv.insert(id=1).on_conflict_ignore().execute(file)

  @staticmethod
  def digest(path: Path) -> str:
    """What identifies the content of the `snapshot` at `path`: the same for two of the same configuration. Blocking."""
    digest = hashlib.sha256()
    with closing(sqlite3.connect(path)) as copy:
      for statement in copy.iterdump():
        # SQLite's own table of each table's last id, which goes on with the history left out.
        if not statement.startswith(('DELETE FROM "sqlite_sequence"', 'INSERT INTO "sqlite_sequence"')):
          digest.update(statement.encode())
    return digest.hexdigest()

  @staticmethod
  def is_configured() -> bool:
    """Whether there is any configuration to keep: a worker or a project. A new Sage has none until it is set up or a
    platform backup is restored."""
    return Worker.select().exists() or Project.select().exists()

  def snapshot(self, path: Path):
    """Copies the live database to `path` as a platform backup holds it: its configuration, without what `NOT_BACKED_UP`
    names, the containers' intents and their params (a restore stops every container until it is deployed again) or the
    workers' removal marks (the worker may have been added again since), compacted. Blocking: offload it."""
    with closing(sqlite3.connect(path)) as copy:
      db.connection().backup(copy)
      for model in NOT_BACKED_UP:
        copy.execute(f'DELETE FROM "{model._meta.table_name}"')
      copy.execute(f'UPDATE "{Container._meta.table_name}" SET intent = NULL, intent_params = NULL')
      copy.execute(f'UPDATE "{Worker._meta.table_name}" SET removing = 0')
      copy.commit()
      copy.execute("VACUUM")

  def install(self, path: Path, settings: dict[str, dict]) -> str:
    """Replaces the live database with the platform backup at `path` and returns its migration's run id. The backup file
    is made the restored state first, in place: checked, migrated, a fresh state generation, the sections in `settings`
    (key to values) kept over the backup's, what `NOT_BACKED_UP` names emptied (discovery rebuilds the Backup rows), and the
    row of the task that runs it, if any, carried over, so that a kill shows. Then the live database is copied beside itself, to put
    back by hand, and last the file is copied in, which SQLite commits whole or not at all. So a failure or a kill leaves
    the old database or the restored one, never one in between.
    Blocking: offload it, with nothing else writing meanwhile: the platform restore runs it alone, in the queue's
    restoring state, with changes and the workers' reports refused."""
    run = new_id()
    with closing(sqlite3.connect(path)) as backup:
      if (result := backup.execute("PRAGMA integrity_check").fetchone()[0]) != "ok":
        raise ValueError(f"The backup is not a sound database: {result}.")
    file = SqliteFile(str(path), pragmas={"foreign_keys": 1})
    with closing(file):
      migrator.migrate(file, migrations.BASELINE, migrations.STEPS, migrator.models_schema(MODELS), run=run, trigger="restore",
                       put_in_place=lambda: self._replace_live(file, settings))
    return run

  def _replace_live(self, file: SqliteDatabase, settings: dict[str, dict]):
    own_task = Task.select().where(Task.task_id == task_id.get()).dicts().first()
    with file.atomic():
      self._add_own_rows(file)
      Instance.update(state_generation=new_id()).execute(file)
      for key, values in settings.items():
        Setting.insert(key=key, value=values).on_conflict(
            conflict_target=[Setting.key], preserve=[Setting.value, Setting.updated_at]).execute(file)
      for model in NOT_BACKED_UP:
        model.delete().execute(file)
      if own_task is not None:
        Task.insert(own_task).execute(file)
    migrator.copy_beside(config.DB_PATH, f"restore-{utcnow():%Y%m%d_%H%M%S}")
    file.connection().backup(db.connection())

  def remove_safety_copies(self):
    """Removes the copies beside the live database past their retention: those from before a platform restore
    (`RETENTION_DAYS`) and those a boot took before migrating
    (`MIGRATION_COPY_RETENTION_DAYS`)."""
    removed = 0
    for pattern, days, kind in ((".restore-*", config.RETENTION_DAYS, "the copy from before a platform restore"),
                                (".migration-*", config.MIGRATION_COPY_RETENTION_DAYS, "the copy from before a migration")):
      before = utcnow() - timedelta(days=days)
      for path in config.DB_PATH.parent.glob(f"{config.DB_PATH.name}{pattern}"):
        if datetime.fromtimestamp(path.stat().st_mtime, UTC).replace(tzinfo=None) < before:
          path.unlink(missing_ok=True)
          removed += 1
          logger.info(f"Removed {path.name}, {kind}.")
    logger.info(f"Copies beside the database: {removed} removed.")

  def checkpoint(self):
    """Writes everything the WAL holds into the database file and empties the WAL, so the file alone holds every
    committed change: what a stop does last. A checkpoint that can't finish (another connection busy) is logged."""
    busy, _, _ = db.execute_sql("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if busy:
      logger.warning("The database's WAL could not be emptied: another connection was busy.")
