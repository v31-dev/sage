import logging

from peewee import SqliteDatabase

from .tables import rebuild_table, rows

logger = logging.getLogger(__name__)


def from_schema_3(db: SqliteDatabase) -> list[dict]:
  """The database `from_schema_2` leaves, which no release has shipped yet: a volume's backup schedule is one of the
  schedules this version offers (`backup_schedule`) instead of a cron, and no cron is carried over. Its actions list
  each volume whose schedule was cleared, to choose one again."""
  volumes = rows(db, "volume")
  qualified = {row["id"]: f"{row['project_id']}-{row['name']}" for row in rows(db, "application")}
  rebuild_table(db, "volume", """
CREATE TABLE "volume" ("id" VARCHAR(255) NOT NULL PRIMARY KEY, "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "name" VARCHAR(255) NOT NULL, "path" VARCHAR(255) NOT NULL, "backup_schedule" TEXT, "application_id" INTEGER NOT NULL, FOREIGN KEY ("application_id") REFERENCES "application" ("id") ON DELETE CASCADE);
CREATE INDEX "volume_application_id" ON "volume" ("application_id");
CREATE UNIQUE INDEX "volume_application_id_name" ON "volume" ("application_id", "name");
""", [{key: value for key, value in row.items() if key != "backup_cron"} for row in volumes])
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
