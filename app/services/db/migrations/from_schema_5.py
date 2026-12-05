import logging

from peewee import SqliteDatabase

logger = logging.getLogger(__name__)


def from_schema_5(db: SqliteDatabase) -> list[dict]:
  """Every application gets Emergency mode, off."""
  db.execute_sql('ALTER TABLE "application" ADD COLUMN "emergency_mode" INTEGER NOT NULL DEFAULT 0')
  logger.info("Applications get Emergency mode, off for every application.")
  return []
