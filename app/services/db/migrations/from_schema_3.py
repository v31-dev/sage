import logging

from peewee import SqliteDatabase

from .tables import rebuild_table, rows

logger = logging.getLogger(__name__)


def from_schema_3(db: SqliteDatabase) -> list[dict]:
  """The database `from_schema_2` leaves, which no release has shipped yet: a volume's backup schedule is one of the
  schedules this version offers (`backup_schedule`) instead of a cron, and no cron is carried over; a volume can have
  a backup command and a restore command, none to begin with; a container's history takes the backups of a running
  container by its volumes' commands (`backup_live`, `backup_live_automatic`) and the restore in place
  (`restore_live`). Its actions list each volume whose schedule was cleared, to choose one again."""
  volumes = rows(db, "volume")
  qualified = {row["id"]: f"{row['project_id']}-{row['name']}" for row in rows(db, "application")}
  rebuild_table(db, "volume", """
CREATE TABLE "volume" ("id" VARCHAR(255) NOT NULL PRIMARY KEY, "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "name" VARCHAR(255) NOT NULL, "path" VARCHAR(255) NOT NULL, "backup_schedule" TEXT, "backup_command" VARCHAR(255), "restore_command" VARCHAR(255), "application_id" INTEGER NOT NULL, FOREIGN KEY ("application_id") REFERENCES "application" ("id") ON DELETE CASCADE);
CREATE INDEX "volume_application_id" ON "volume" ("application_id");
CREATE UNIQUE INDEX "volume_application_id_name" ON "volume" ("application_id", "name");
""", [{key: value for key, value in row.items() if key != "backup_cron"} for row in volumes])
  rebuild_table(db, "container_event", """
CREATE TABLE "container_event" ("id" INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT, "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "subject_id" VARCHAR(255) NOT NULL, "operation_id" VARCHAR(255), "transition" VARCHAR(255) NOT NULL CHECK ("transition" IN ('admitted', 'rejected', 'succeeded', 'failed', 'interrupted', 'recovered', 'recovery_failed', 'verified', 'observed')), "reason" TEXT, "task_id" VARCHAR(255), "dedupe_key" VARCHAR(255), "container_id" VARCHAR(255), "action" VARCHAR(255) NOT NULL CHECK ("action" IN ('deploy', 'stop', 'delete', 'backup_stopped', 'backup_live', 'backup_preserve', 'backup_live_automatic', 'restore_stopped', 'restore_live', 'reset')), "application_name" VARCHAR(255) NOT NULL, "worker_hostname" VARCHAR(255) NOT NULL, FOREIGN KEY ("container_id") REFERENCES "container" ("id") ON DELETE SET NULL);
CREATE INDEX "containerevent_operation_id" ON "container_event" ("operation_id");
CREATE UNIQUE INDEX "containerevent_dedupe_key" ON "container_event" ("dedupe_key");
CREATE INDEX "containerevent_container_id" ON "container_event" ("container_id");
CREATE INDEX "containerevent_created_at" ON "container_event" ("created_at");
""", rows(db, "container_event"))
  actions = []
  for row in sorted((row for row in volumes if row["backup_cron"]), key=lambda row: (qualified[row["application_id"]], row["name"])):
    application = qualified[row["application_id"]]
    logger.info(f"Cleared the backup schedule [{row['backup_cron']}] of volume [{row['name']}] ([{row['id']}]) of "
                f"[{application}]: this version offers set schedules instead of a cron.")
    actions.append({"where": "Sage", "command": None,
                    "why": f"The backup schedule [{row['backup_cron']}] of volume [{row['name']}] of [{application}] "
                    "was cleared by this upgrade, which offers set schedules instead of a cron. Choose a schedule "
                    "again on the volume's card, on its application's page."})
  return actions
