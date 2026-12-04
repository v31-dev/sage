import logging

from peewee import SqliteDatabase

logger = logging.getLogger(__name__)


def from_schema_4(db: SqliteDatabase) -> list[dict]:
  """0.2.2's database: every application gets its health check, none set, so each runs its image's own, and its
  memory and CPU limits, none set."""
  db.execute_sql('ALTER TABLE "application" ADD COLUMN "health_check" TEXT')
  db.execute_sql('ALTER TABLE "application" ADD COLUMN "memory_limit_mb" INTEGER')
  db.execute_sql('ALTER TABLE "application" ADD COLUMN "cpu_limit" REAL')
  logger.info("Applications get their health check and their memory and CPU limits: none is set, so every application "
              "runs its image's own health check, with no limit of its own.")
  return []
