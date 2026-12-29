from contextlib import contextmanager

from services.db.models import db


@contextmanager
def write():
  """A resource command's transaction, which takes SQLite's write lock before anything is read."""
  if db.in_transaction():
    raise RuntimeError("A command runs in its own transaction, so that it publishes only after its commit.")
  with db.atomic("IMMEDIATE"):
    yield


def check_writable():
  """Raises when the database can't be written: writes its schema version again as it is, which changes nothing but reaches
  the disk."""
  with write():
    version, = db.execute_sql("PRAGMA user_version").fetchone()
    db.execute_sql(f"PRAGMA user_version = {version}")


def trim(value):
  return value.strip() if isinstance(value, str) else value


def get(model, *where):
  row = model.get_or_none(*where)
  if row is None:
    raise LookupError(f"{model.__name__} not found.")
  return row


def merged(row, fields: dict, allowed: tuple[str, ...]) -> dict:
  """The `allowed` values of `row` with the sent `fields` over them, trimmed. A required field can't be cleared: sent
  as None, or blank when it has no default to stand for it (a label)."""
  if unknown := set(fields) - set(allowed):
    raise ValueError(f"Unknown fields: {', '.join(sorted(unknown))}.")
  config = {name: getattr(row, name) for name in allowed}
  for name, value in fields.items():
    field, value = row._meta.fields[name], trim(value)
    if not field.null and (value is None or (value == "" and field.default is None)):
      raise ValueError(f"{name} is required.")
    config[name] = value
  return config


def save_changes(row, config: dict) -> set[str]:
  """Writes the values of `config` that differ from `row`, and returns their names."""
  changed = {name: value for name, value in config.items() if getattr(row, name) != value}
  for name, value in changed.items():
    setattr(row, name, value)
  if changed:
    row.save()
  return set(changed)
