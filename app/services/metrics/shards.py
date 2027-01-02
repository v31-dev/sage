"""A host's metrics file: its size, its minutes and its containers' minutes."""
from pathlib import Path

from peewee import CharField, CompositeKey, DateTimeField, FloatField, IntegerField, Model

from services.db.migrator import discard, migrate, models_schema, unsound
from utils.db import SqliteFile

from . import migrations


def open_shard(path: str, again: bool = True) -> dict:
  """The host's file at `path`, created when missing and started again empty, once, when it isn't a sound database:
  its database and its models by name."""
  db = SqliteFile(
      path,
      pragmas={
          "journal_mode": "wal",
          "cache_size": -2000,
          "foreign_keys": 1,
          "busy_timeout": 5000,
      },
  )

  class BaseModel(Model):
    class Meta:
      database = db

  class WorkerMeta(BaseModel):
    id = IntegerField(primary_key=True)  # always row id=1
    cpu_cores = IntegerField()
    mem_total_mb = IntegerField()
    disk_total_gb = FloatField()

  class WorkerMetrics(BaseModel):
    ts = DateTimeField(primary_key=True)
    cpu_pct = FloatField()
    mem_used_mb = IntegerField()
    mem_cached_mb = IntegerField()
    disk_used_gb = FloatField()
    load_avg_1m = FloatField(null=True)
    load_avg_5m = FloatField(null=True)
    load_avg_15m = FloatField(null=True)
    net_rx_kbps = FloatField()
    net_tx_kbps = FloatField()

  class ContainerMetrics(BaseModel):
    name = CharField()
    ts = DateTimeField()
    # Each null when it was not measured in the minute.
    cpu_pct = FloatField(null=True)
    mem_used_mb = FloatField(null=True)
    net_rx_kbps = FloatField(null=True)
    net_tx_kbps = FloatField(null=True)
    disk_used_mb = FloatField(null=True)

    class Meta:
      primary_key = CompositeKey("name", "ts")

  try:
    db.connect(reuse_if_open=True)
    migrate(db, migrations.BASELINE, migrations.STEPS, models_schema([WorkerMeta, WorkerMetrics, ContainerMetrics]), disposable=True)
  except Exception as error:
    db.close()
    if not (again and unsound(error)):
      raise
    discard(Path(path), error)
    return open_shard(path, again=False)
  return {
      "db": db,
      "models": {
          "WorkerMeta": WorkerMeta,
          "WorkerMetrics": WorkerMetrics,
          "ContainerMetrics": ContainerMetrics,
      },
  }
