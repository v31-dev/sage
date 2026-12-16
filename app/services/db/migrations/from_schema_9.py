import logging

from peewee import SqliteDatabase

logger = logging.getLogger(__name__)

GLOBAL_ENV = """
CREATE TABLE "globalenv" ("id" INTEGER NOT NULL PRIMARY KEY CHECK (id = 1), "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "env" TEXT);
"""
FILE = """
CREATE TABLE "file" ("id" VARCHAR(255) NOT NULL PRIMARY KEY, "created_at" DATETIME NOT NULL, "updated_at" DATETIME NOT NULL, "path" VARCHAR(255) NOT NULL, "content" TEXT NOT NULL, "application_id" INTEGER NOT NULL, FOREIGN KEY ("application_id") REFERENCES "application" ("id") ON DELETE CASCADE);
CREATE INDEX "file_application_id" ON "file" ("application_id");
CREATE UNIQUE INDEX "file_application_id_path" ON "file" ("application_id", "path");
"""


def from_schema_9(db: SqliteDatabase) -> list[dict]:
  """The global env gets its table, empty (the boot adds its row), and applications' files theirs, empty. References now
  name their level, and a bare `${KEY}` is plain text: each application with any env (its own env, build args or build
  secrets, or its project's env) is an action to rewrite its references, which are left as they are."""
  db.execute_sql(GLOBAL_ENV.strip())
  logger.info("The global env gets its table.")
  for statement in FILE.strip().splitlines():
    db.execute_sql(statement)
  logger.info("Applications' files get their table.")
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
