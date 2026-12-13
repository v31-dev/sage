import logging

from peewee import SqliteDatabase

from .tables import rebuild_table, rows

logger = logging.getLogger(__name__)


def from_schema_8(db: SqliteDatabase) -> list[dict]:
  """A worker's history takes registry cleanup, image prune, temp cleanup, and certificate distribution."""
  rebuild_table(db, "worker_event", """
CREATE TABLE "worker_event" ("id" INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "subject_id" VARCHAR(255) NOT NULL, "operation_id" VARCHAR(255), "transition" VARCHAR(255) NOT NULL CHECK ("transition" IN ('admitted', 'rejected', 'succeeded', 'failed', 'interrupted', 'recovered', 'recovery_failed', 'verified', 'observed')), "reason" TEXT, "task_id" VARCHAR(255), "dedupe_key" VARCHAR(255), "worker_id" VARCHAR(255), "action" VARCHAR(255) NOT NULL CHECK ("action" IN ('add', 'remove', 'configure', 'infrastructure', 'repair', 'reboot', 'connectivity', 'readiness', 'ownership', 'registry_cleanup', 'prune', 'tmp_cleanup', 'certificates')), FOREIGN KEY ("worker_id") REFERENCES "worker" ("hostname") ON DELETE SET NULL);
CREATE INDEX "workerevent_operation_id" ON "worker_event" ("operation_id");
CREATE UNIQUE INDEX "workerevent_dedupe_key" ON "worker_event" ("dedupe_key");
CREATE INDEX "workerevent_worker_id" ON "worker_event" ("worker_id");
CREATE INDEX "workerevent_created_at" ON "worker_event" ("created_at");
""", rows(db, "worker_event"))
  logger.info("Workers' history takes registry cleanup, image prune, temp cleanup, and certificate distribution.")
  return []
