from pathlib import Path

import pytest
from peewee import SqliteDatabase

from services.db import migrations
from services.db.database import MODELS
from services.db.migrator import built_schema, describe, migrate, models_schema

SCHEMAS = Path(__file__).parent / "schemas"


def test_every_migration_is_registered_in_schema_order():
  names = [f"from_schema_{version}" for version in range(len(migrations.STEPS))]
  files = Path(migrations.__file__).parent.glob("from_schema_*.py")
  assert {path.stem for path in files} == set(names)
  for name, step in zip(names, migrations.STEPS):
    assert (step.__module__, step.__name__) == (f"{migrations.__name__}.{name}", name)


@pytest.mark.parametrize("version", range(1, len(migrations.STEPS)))
def test_each_versions_schema_through_the_later_steps_equals_a_new_database(data_dir, tmp_path, version):
  db = SqliteDatabase(tmp_path / "data.db")
  db.connect()
  db.connection().executescript((SCHEMAS / f"schema_{version}.sql").read_text() + f"PRAGMA user_version = {version};")

  migrate(db, migrations.BASELINE, migrations.STEPS, models_schema(MODELS))

  assert describe(db.execute_sql) == built_schema(models_schema(MODELS))
  assert db.execute_sql("PRAGMA user_version").fetchone()[0] == len(migrations.STEPS)
  db.close()


def test_every_version_a_step_converts_from_has_its_schema_and_no_other():
  assert sorted(path.name for path in SCHEMAS.glob("schema_*.sql")) == sorted(
      f"schema_{version}.sql" for version in range(1, len(migrations.STEPS)))
