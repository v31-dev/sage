import logging

from peewee import SqliteDatabase

from .tables import rebuild_table, rows

logger = logging.getLogger(__name__)


def from_schema_2(db: SqliteDatabase) -> list[dict]:
  """0.2.1's database: a backup's row is recorded as its task starts, so none is queued any more. A row 0.2.1 left
  queued never started and has no archive, so it is interrupted. A notice gets the key of the operation it tells of;
  those 0.2.1 recorded have none."""
  db.execute_sql('ALTER TABLE "notification" ADD COLUMN "key" VARCHAR(255)')
  backups = rows(db, "backup")
  queued = [row for row in backups if row["status"] == "queued"]
  for row in queued:
    row["status"] = "interrupted"
  rebuild_table(db, "backup", """
CREATE TABLE "backup" ("id" VARCHAR(255) NOT NULL PRIMARY KEY, "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "type" VARCHAR(255) NOT NULL CHECK ("type" IN ('platform', 'application')), "s3_path" VARCHAR(255) NOT NULL, "storage_id" VARCHAR(255) NOT NULL, "source_volume_id" VARCHAR(255), "source_volume_name" VARCHAR(255), "container_id" VARCHAR(255), "worker_hostname" VARCHAR(255), "application_id" INTEGER, "slot_at" DATETIME, "automatic" INTEGER NOT NULL, "status" VARCHAR(255) NOT NULL CHECK ("status" IN ('running', 'succeeded', 'failed', 'cancelled', 'interrupted')), "reason" VARCHAR(255), "deleted_at" DATETIME, FOREIGN KEY ("application_id") REFERENCES "application" ("id") ON DELETE CASCADE);
CREATE INDEX "backup_application_id" ON "backup" ("application_id");
""", backups)
  for row in queued:
    logger.info(f"The backup [{row['id']}] at [{row['s3_path']}] was queued and never started: it is interrupted.")
  return []
