import logging

from peewee import SqliteDatabase

logger = logging.getLogger(__name__)


def from_schema_0(db: SqliteDatabase):
  """A container's minute has its disk size too, and no value for what was not measured."""
  db.execute_sql('ALTER TABLE "containermetrics" RENAME TO "containermetrics_0"')
  db.execute_sql('CREATE TABLE "containermetrics" ("name" VARCHAR(255) NOT NULL, "ts" DATETIME NOT NULL, "cpu_pct" REAL, '
                 '"mem_used_mb" REAL, "net_rx_kbps" REAL, "net_tx_kbps" REAL, "disk_used_mb" REAL, PRIMARY KEY ("name", "ts"))')
  db.execute_sql('INSERT INTO "containermetrics" ("name", "ts", "cpu_pct", "mem_used_mb", "net_rx_kbps", "net_tx_kbps") '
                 'SELECT "name", "ts", "cpu_pct", "mem_used_mb", "net_rx_kbps", "net_tx_kbps" FROM "containermetrics_0"')
  db.execute_sql('DROP TABLE "containermetrics_0"')
  logger.info("Added the column [disk_used_mb] to [containermetrics] and let its readings be empty.")
