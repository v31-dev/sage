import logging

from peewee import SqliteDatabase

from utils.common import get_env

from .tables import rows

logger = logging.getLogger(__name__)


def from_schema_7(db: SqliteDatabase) -> list[dict]:
  """Every worker gets builds, off. The internal and TCP domains named `registry`, now the name of a build worker's
  registry under its subdomain, are deleted with their allowed callers; its actions list each, to add again under
  another name."""
  db.execute_sql('ALTER TABLE "worker" ADD COLUMN "builds" INTEGER NOT NULL DEFAULT 0')
  logger.info("Workers get builds, off for every worker.")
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
