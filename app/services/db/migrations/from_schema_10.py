import logging

from peewee import SqliteDatabase

logger = logging.getLogger(__name__)


def from_schema_10(db: SqliteDatabase) -> list[dict]:
  """Builds keep the repository URL they built from so editing an application's repository never redirects older
  commit links; preexisting rows stay without a URL."""
  db.execute_sql('ALTER TABLE "build" ADD COLUMN "repo" VARCHAR(255)')
  logger.info("Builds keep their source repository URL.")
  return []
