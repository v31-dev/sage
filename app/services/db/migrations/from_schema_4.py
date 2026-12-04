import logging

from peewee import SqliteDatabase

logger = logging.getLogger(__name__)


def from_schema_4(db: SqliteDatabase) -> list[dict]:
  """0.2.2's database: every application gets its health check, none set, so each runs its image's own."""
  db.execute_sql('ALTER TABLE "application" ADD COLUMN "health_check" TEXT')
  logger.info("Applications get their health check: none is set, so every application runs its image's own.")
  return []
