import logging

from peewee import SqliteDatabase

from .tables import rebuild_table, rows

logger = logging.getLogger(__name__)


def from_schema_6(db: SqliteDatabase) -> list[dict]:
  """A container's history takes starts after a worker reboot (`reboot_start`)."""
  rebuild_table(db, "container_event", """
CREATE TABLE "container_event" ("id" INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "subject_id" VARCHAR(255) NOT NULL, "operation_id" VARCHAR(255), "transition" VARCHAR(255) NOT NULL CHECK ("transition" IN ('admitted', 'rejected', 'succeeded', 'failed', 'interrupted', 'recovered', 'recovery_failed', 'verified', 'observed')), "reason" TEXT, "task_id" VARCHAR(255), "dedupe_key" VARCHAR(255), "container_id" VARCHAR(255), "action" VARCHAR(255) NOT NULL CHECK ("action" IN ('deploy', 'stop', 'delete', 'backup_stopped', 'backup_live', 'backup_preserve', 'backup_live_automatic', 'restore_stopped', 'restore_live', 'reset', 'health', 'reboot_start')), "application_name" VARCHAR(255) NOT NULL, "worker_hostname" VARCHAR(255) NOT NULL, FOREIGN KEY ("container_id") REFERENCES "container" ("id") ON DELETE SET NULL);
CREATE INDEX "containerevent_operation_id" ON "container_event" ("operation_id");
CREATE UNIQUE INDEX "containerevent_dedupe_key" ON "container_event" ("dedupe_key");
CREATE INDEX "containerevent_container_id" ON "container_event" ("container_id");
CREATE INDEX "containerevent_created_at" ON "container_event" ("created_at");
""", rows(db, "container_event"))
  logger.info("Containers' history takes starts after a worker reboot.")
  return []
