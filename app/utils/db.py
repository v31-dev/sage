import sqlite3

from peewee import PeeweeException, SqliteDatabase

# Why SQLite could not write, by the primary code of its error.
_UNWRITABLE = {
    sqlite3.SQLITE_FULL: "its disk is full",
    sqlite3.SQLITE_IOERR: "its disk is full or failing",
    sqlite3.SQLITE_BUSY: "it is locked",
    sqlite3.SQLITE_READONLY: "it is read-only",
    sqlite3.SQLITE_CANTOPEN: "its file can't be opened",
    sqlite3.SQLITE_CORRUPT: "its file is damaged",
    sqlite3.SQLITE_NOTADB: "its file is damaged",
}


class SqliteFile(SqliteDatabase):
  def rollback(self):
    # SQLite may roll back by itself when a write fails (a full disk). A ROLLBACK then fails too, and its error would
    # replace the write's.
    if self.connection().in_transaction:
      super().rollback()


def unwritable(error: BaseException | None) -> str | None:
  """What to tell the user when `error` says the database can't be written, with why; None for any other error."""
  # Only through peewee's own wrapping: an error raised while another was handled is about something else.
  while isinstance(error, PeeweeException):
    error = error.__cause__ or error.__context__
  reason = _UNWRITABLE.get(getattr(error, "sqlite_errorcode", 0) & 0xFF)
  return f"Sage can't write to its database: {reason}." if reason else None


def like_literal(text: str) -> str:
  """`text` for a `LIKE … ESCAPE '\\'`, with LIKE's wildcards in it escaped."""
  return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
