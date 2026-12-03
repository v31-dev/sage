from peewee import SqliteDatabase

from .. import migrator


def rows(db: SqliteDatabase, table: str) -> list[dict]:
  cursor = db.execute_sql(f'SELECT * FROM "{table}"')
  return [dict(zip([column[0] for column in cursor.description], row)) for row in cursor.fetchall()]


def rebuild_table(db: SqliteDatabase, table: str, schema: str, copied: list[dict]):
  """Replaces `table` with the one `schema` creates, holding the `copied` rows."""
  # SQLite's procedure: the new table under another name, the old one dropped, the new one renamed into its place,
  # so the other tables' foreign keys keep naming it.
  create, *indexes = migrator.statements(schema)
  db.execute_sql(create.replace(f'CREATE TABLE "{table}"', f'CREATE TABLE "{table}_rebuilt"', 1))
  for row in copied:
    db.execute_sql(f'INSERT INTO "{table}_rebuilt" ({", ".join(f'"{key}"' for key in row)}) '
                   f'VALUES ({", ".join("?" * len(row))})', list(row.values()))
  db.execute_sql(f'DROP TABLE IF EXISTS "{table}"')
  db.execute_sql(f'ALTER TABLE "{table}_rebuilt" RENAME TO "{table}"')
  for index in indexes:
    db.execute_sql(index)
