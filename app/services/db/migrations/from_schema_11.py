import logging

from peewee import SqliteDatabase

logger = logging.getLogger(__name__)


def from_schema_11(db: SqliteDatabase) -> list[dict]:
  """Workers keep Tailscale's ID of their machine, empty until the next setup of each records it."""
  db.execute_sql('ALTER TABLE "worker" ADD COLUMN "node_id" VARCHAR(255)')
  db.execute_sql('CREATE UNIQUE INDEX "worker_node_id" ON "worker" ("node_id")')
  logger.info("Workers keep Tailscale's ID of their machine, recorded at their next setup.")
  return []
