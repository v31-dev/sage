import logging

from peewee import SqliteDatabase

from .tables import rebuild_table, rows

logger = logging.getLogger(__name__)


def from_schema_10(db: SqliteDatabase) -> list[dict]:
  """Builds keep the repository URL they built from so editing an application's repository never redirects older
  commit links; preexisting rows stay without a URL. A Deploy not finished yet is no longer asked: its intent has no
  request id to resume it by. A task can be queued, running or interrupted too."""
  db.execute_sql('ALTER TABLE "build" ADD COLUMN "repo" VARCHAR(255)')
  logger.info("Builds keep their source repository URL.")
  cleared = db.execute_sql("UPDATE container SET intent = NULL, intent_params = NULL WHERE intent = 'deploy'").rowcount
  logger.info(f"Deploys not finished yet, cleared: {cleared}. They need a new Deploy.")
  rebuild_table(db, "task", """
CREATE TABLE "task" ("task_id" VARCHAR(255) NOT NULL PRIMARY KEY, "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "name" VARCHAR(255) NOT NULL, "scopes" TEXT, "params" TEXT, "labels" TEXT, "executor" VARCHAR(255) NOT NULL, "status" VARCHAR(255) NOT NULL CHECK ("status" IN ('queued', 'running', 'completed', 'failed', 'cancelled', 'interrupted')), "started_at" DATETIME, "finished_at" DATETIME);
CREATE INDEX "task_created_at" ON "task" ("created_at");
CREATE INDEX "task_finished_at" ON "task" ("finished_at");
CREATE INDEX "task_status_finished_at" ON "task" ("status", "finished_at");
CREATE INDEX "task_name_finished_at" ON "task" ("name", "finished_at");
""", rows(db, "task"))
  logger.info("Tasks can be stored before they end, and their history is indexed by status and by name.")
  return []
