import contextlib
import sqlite3

import pytest
from peewee import DatabaseError, OperationalError

from services.db.models import Notification
from services.logs.store import open_db
from services.metrics.shards import open_shard
from utils.db import SqliteFile, unwritable


@pytest.fixture
def full(db):
  """The database with no room for another page, which SQLite reports as it does a full disk."""
  pages = db.execute_sql("PRAGMA page_count").fetchone()[0]
  db.execute_sql(f"PRAGMA max_page_count = {pages}")
  return db


def write(db, content="x"):
  with db.atomic("IMMEDIATE"):
    Notification.create(content=content)


class TestFullDisk:
  def test_a_failed_write_tells_its_own_error_and_leaves_nothing(self, full):
    with pytest.raises(OperationalError, match="database or disk is full") as raised:
      write(full, "x" * 1_000_000)
    assert unwritable(raised.value) == "Sage can't write to its database: its disk is full."
    assert (full.in_transaction(), Notification.select().count()) == (False, 0)

  def test_writes_go_on_once_there_is_room(self, full):
    with pytest.raises(OperationalError):
      write(full, "x" * 1_000_000)
    full.execute_sql("PRAGMA max_page_count = 1000000")
    write(full, "x" * 1_000_000)
    assert Notification.select().count() == 1


class TestSideFiles:
  @pytest.mark.parametrize("open_file", [
      lambda directory: open_db(directory / "side.db"),
      lambda directory: open_shard(str(directory / "side.db"))["db"],
  ], ids=["logs", "metrics"])
  def test_a_full_disk_tells_its_own_error(self, data_dir, open_file):
    with contextlib.closing(open_file(data_dir)) as side:
      side.execute_sql("CREATE TABLE lines (line TEXT)")
      side.execute_sql(f"PRAGMA max_page_count = {side.execute_sql('PRAGMA page_count').fetchone()[0]}")
      with pytest.raises(OperationalError, match="database or disk is full"):
        with side.atomic("IMMEDIATE"):
          side.execute_sql("INSERT INTO lines VALUES (?)", ("x" * 10_000_000,))


class TestRollback:
  def test_an_error_inside_a_transaction_undoes_its_writes(self, db):
    with pytest.raises(RuntimeError, match="stop"):
      with db.atomic("IMMEDIATE"):
        Notification.create(content="x")
        raise RuntimeError("stop")
    assert Notification.select().count() == 0


class TestUnwritable:
  def test_a_locked_database(self, db):
    db.execute_sql("PRAGMA busy_timeout = 0")
    with contextlib.closing(sqlite3.connect(db.database, isolation_level=None)) as other:
      other.execute("BEGIN IMMEDIATE")
      with pytest.raises(OperationalError) as raised:
        write(db)
    assert unwritable(raised.value) == "Sage can't write to its database: it is locked."

  def test_a_read_only_database(self, db):
    db.execute_sql("PRAGMA query_only = 1")
    with pytest.raises(OperationalError) as raised:
      write(db)
    assert unwritable(raised.value) == "Sage can't write to its database: it is read-only."

  def test_a_damaged_database(self, db):
    db.execute_sql("PRAGMA wal_checkpoint(TRUNCATE)")
    page_size = db.execute_sql("PRAGMA page_size").fetchone()[0]
    [root] = db.execute_sql("SELECT rootpage FROM sqlite_master WHERE name = 'notification'").fetchone()
    db.close()
    with open(db.database, "r+b") as file:
      file.seek((root - 1) * page_size)
      file.write(b"\xff" * page_size)
    with pytest.raises(DatabaseError, match="malformed") as raised:
      write(db)
    assert unwritable(raised.value) == "Sage can't write to its database: its file is damaged."

  def test_a_file_that_is_no_database(self, tmp_path):
    (tmp_path / "x.db").write_bytes(b"not a database at all" * 200)
    with contextlib.closing(SqliteFile(tmp_path / "x.db")) as other, pytest.raises(DatabaseError) as raised:
      other.execute_sql("CREATE TABLE x (y)")
    assert unwritable(raised.value) == "Sage can't write to its database: its file is damaged."

  def test_an_extended_code_is_read_as_its_primary_one(self):
    error = sqlite3.OperationalError("disk I/O error")
    error.sqlite_errorcode = sqlite3.SQLITE_IOERR_WRITE
    assert unwritable(error) == "Sage can't write to its database: its disk is full or failing."

  def test_a_mistake_in_a_query_is_another_error(self, db):
    with pytest.raises(OperationalError) as raised:
      db.execute_sql("INSERT INTO nowhere VALUES (1)")
    assert unwritable(raised.value) is None

  def test_an_error_raised_while_a_failed_write_is_handled_is_another_error(self, db):
    db.execute_sql("PRAGMA query_only = 1")
    with pytest.raises(KeyError) as raised:
      try:
        write(db)
      except OperationalError:
        raise KeyError("x")
    assert (unwritable(raised.value), unwritable(None)) == (None, None)
