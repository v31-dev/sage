import logging

from peewee import SqliteDatabase

logger = logging.getLogger(__name__)

GLOBAL_ENV = """
CREATE TABLE "globalenv" ("id" INTEGER NOT NULL PRIMARY KEY CHECK (id = 1), "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "env" TEXT);
"""


def from_schema_9(db: SqliteDatabase) -> list[dict]:
  """The global env gets its table, empty (the boot adds its row). References now name their level, and a bare `${KEY}`
  is plain text: each application with any env (its own env, build args or build secrets, or its project's env) is an
  action to rewrite its references, which are left as they are."""
  db.execute_sql(GLOBAL_ENV.strip())
  logger.info("The global env gets its table.")
  cursor = db.execute_sql(
      'SELECT "application"."project_id", "application"."name" FROM "application" '
      'JOIN "project" ON "project"."name" = "application"."project_id" '
      'WHERE "application"."env" IS NOT NULL OR "application"."args" IS NOT NULL '
      'OR "application"."build_secrets" IS NOT NULL OR "project"."env" IS NOT NULL '
      'ORDER BY "application"."project_id", "application"."name"')
  return [{"where": "Sage", "command": None,
           "why": f"References now name their level, and a `${{KEY}}` is plain text from this version on. In [{project}-{name}], "
           "rewrite each in the env, build args, build secrets and command as `${project.KEY}` for a key of the "
           "project's env, or `${app.KEY}` for a key of the application's own env above it."}
          for project, name in cursor.fetchall()]
