import logging

from peewee import SqliteDatabase

from .tables import rebuild_table, rows

logger = logging.getLogger(__name__)


def from_schema_4(db: SqliteDatabase) -> list[dict]:
  """0.2.2's database: every application gets its health check, none set, so each runs its image's own, and its
  memory and CPU limits, none set; a container's history takes its health turning unhealthy and back (`health`)."""
  db.execute_sql('ALTER TABLE "application" ADD COLUMN "health_check" TEXT')
  db.execute_sql('ALTER TABLE "application" ADD COLUMN "memory_limit_mb" INTEGER')
  db.execute_sql('ALTER TABLE "application" ADD COLUMN "cpu_limit" REAL')
  logger.info("Applications get their health check and their memory and CPU limits: none is set, so every application "
              "runs its image's own health check, with no limit of its own.")
  rebuild_table(db, "container_event", """
CREATE TABLE "container_event" ("id" INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "subject_id" VARCHAR(255) NOT NULL, "operation_id" VARCHAR(255), "transition" VARCHAR(255) NOT NULL CHECK ("transition" IN ('admitted', 'rejected', 'succeeded', 'failed', 'interrupted', 'recovered', 'recovery_failed', 'verified', 'observed')), "reason" TEXT, "task_id" VARCHAR(255), "dedupe_key" VARCHAR(255), "container_id" VARCHAR(255), "action" VARCHAR(255) NOT NULL CHECK ("action" IN ('deploy', 'stop', 'delete', 'backup_stopped', 'backup_live', 'backup_preserve', 'backup_live_automatic', 'restore_stopped', 'restore_live', 'reset', 'health')), "application_name" VARCHAR(255) NOT NULL, "worker_hostname" VARCHAR(255) NOT NULL, FOREIGN KEY ("container_id") REFERENCES "container" ("id") ON DELETE SET NULL);
CREATE INDEX "containerevent_operation_id" ON "container_event" ("operation_id");
CREATE UNIQUE INDEX "containerevent_dedupe_key" ON "container_event" ("dedupe_key");
CREATE INDEX "containerevent_container_id" ON "container_event" ("container_id");
CREATE INDEX "containerevent_created_at" ON "container_event" ("created_at");
""", rows(db, "container_event"))
  logger.info("Containers' history takes their health turning unhealthy and healthy again.")
  return []
