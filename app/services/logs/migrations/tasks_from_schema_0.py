import logging

from peewee import SqliteDatabase

logger = logging.getLogger(__name__)


def tasks_from_schema_0(db: SqliteDatabase):
  """0.1.3's lines also named the part of the task they were logged in."""
  db.execute_sql('DROP INDEX "tasklogs_task_id_sub_task_id"')
  db.execute_sql('ALTER TABLE "tasklogs" DROP COLUMN "sub_task_id"')
  db.execute_sql('CREATE INDEX "tasklogs_task_id" ON "tasklogs" ("task_id")')
  logger.info("Dropped the column [sub_task_id] from [tasklogs].")
