import logging

from peewee import SqliteDatabase

from utils.common import get_env

from .. import migrator
from .tables import rows

logger = logging.getLogger(__name__)


BUILD = """
CREATE TABLE "build" ("task_id" VARCHAR(255) NOT NULL PRIMARY KEY, "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "application_id" INTEGER NOT NULL, "worker_id" VARCHAR(255) NOT NULL, "ref" VARCHAR(255) NOT NULL, "sha" VARCHAR(255), "digest" VARCHAR(255), "build_hash" VARCHAR(255) NOT NULL, "status" VARCHAR(255) NOT NULL CHECK ("status" IN ('running', 'succeeded', 'failed', 'cancelled', 'interrupted')), "reason" VARCHAR(255), "started_at" DATETIME NOT NULL, "finished_at" DATETIME, FOREIGN KEY ("application_id") REFERENCES "application" ("id") ON DELETE CASCADE, FOREIGN KEY ("worker_id") REFERENCES "worker" ("hostname") ON DELETE CASCADE);
CREATE INDEX "build_application_id" ON "build" ("application_id");
CREATE INDEX "build_worker_id" ON "build" ("worker_id");
"""


def from_schema_7(db: SqliteDatabase) -> list[dict]:
  """Every worker gets builds, off, and the builds their table, empty. A container's intent gets its params, none. The
  internal and TCP domains named `registry`, now the name of a build worker's registry under its subdomain, are
  deleted with their allowed callers; its actions list each, to add again under another name."""
  db.execute_sql('ALTER TABLE "worker" ADD COLUMN "builds" INTEGER NOT NULL DEFAULT 0')
  logger.info("Workers get builds, off for every worker.")
  for statement in migrator.statements(BUILD):
    db.execute_sql(statement)
  db.execute_sql('ALTER TABLE "container" ADD COLUMN "intent_params" TEXT')
  logger.info("Builds get their table, and containers their intent's params, none.")
  qualified = {row["id"]: f"{row['project_id']}-{row['name']}" for row in rows(db, "application")}
  cursor = db.execute_sql(
      'SELECT "domain"."id", "domain"."type", "domain"."port", "worker"."hostname", "worker"."subdomain", '
      '"container"."application_id" FROM "domain" JOIN "worker" ON "worker"."hostname" = "domain"."namespace_worker_id" '
      'JOIN "container" ON "container"."id" = "domain"."container_id" '
      "WHERE \"domain\".\"name\" = 'registry' AND \"domain\".\"type\" IN ('internal', 'tcp') "
      'ORDER BY "worker"."hostname", "domain"."id"')
  domain, actions = get_env("DOMAIN"), []
  for domain_id, kind, port, hostname, subdomain, application_id in cursor.fetchall():
    db.execute_sql('DELETE FROM "domaincaller" WHERE "domain_id" = ?', (domain_id,))
    db.execute_sql('DELETE FROM "domain" WHERE "id" = ?', (domain_id,))
    host, application = f"registry.{subdomain}.int.{domain}", qualified[application_id]
    logger.info(f"Deleted the {kind} domain [{host}] ([{domain_id}]) of [{application}] on worker [{hostname}]: "
                "`registry` is now the name of a build worker's registry.")
    actions.append({"where": "Sage", "command": None,
                    "why": f"The {kind} domain [{host}] (port [{port}]) of [{application}] was deleted by this upgrade: "
                    "`registry` under a worker's subdomain is now the name of its registry when it runs builds. Add it "
                    "again under another name on the card of its container, on its application's page, and point its "
                    "clients at the new name."})
  return actions
