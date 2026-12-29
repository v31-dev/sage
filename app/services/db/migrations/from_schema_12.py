import logging

from peewee import SqliteDatabase

from .tables import rebuild_table, rows

logger = logging.getLogger(__name__)


def from_schema_12(db: SqliteDatabase) -> list[dict]:
  """Keep the catalog independent of application deletion. Discovery supplies the new fields."""
  backups = rows(db, "backup")
  for backup in backups:
    del backup["application_id"]
  rebuild_table(db, "backup", """
CREATE TABLE "backup" ("id" VARCHAR(255) NOT NULL PRIMARY KEY, "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "type" VARCHAR(255) NOT NULL CHECK ("type" IN ('platform', 'application')), "s3_path" VARCHAR(255) NOT NULL, "storage_id" VARCHAR(255) NOT NULL, "source_project_name" VARCHAR(255), "source_application_name" VARCHAR(255), "source_volume_id" VARCHAR(255), "source_volume_name" VARCHAR(255), "container_id" VARCHAR(255), "worker_hostname" VARCHAR(255), "slot_at" DATETIME, "automatic" INTEGER NOT NULL, "method" VARCHAR(255) CHECK ("method" IN ('files', 'command')), "size" INTEGER, "status" VARCHAR(255) NOT NULL CHECK ("status" IN ('running', 'succeeded', 'failed', 'cancelled', 'interrupted', 'corrupted')), "reason" VARCHAR(255), "note" VARCHAR(255), "deleted_at" DATETIME);
""", backups)
  logger.info("Backups now outlive their applications and can be marked corrupted.")
  return []
