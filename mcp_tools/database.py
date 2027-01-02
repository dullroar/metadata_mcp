"""Query a closed SQLite snapshot without creating a journal or loading extensions."""

import math
import os
import sqlite3
from contextlib import closing
from pathlib import PureWindowsPath
from time import monotonic

from .boundary import BoundaryError, local_path, request_deadline
from .workflows import revision

FUNCTIONS = frozenset("""
    abs avg coalesce count date datetime extension glob ifnull instr julianday length
    like lower ltrim max min nullif replace round rtrim strftime substr substring sum
    time total trim typeof unixepoch upper
""".split())


def extension(value):
    return PureWindowsPath(value).suffix.lower() if isinstance(value, str) else None


def authorize(action, arg, name, database, source):
    if source is None and (
        action == sqlite3.SQLITE_SELECT
        or action == sqlite3.SQLITE_READ and database == "main"
        or action == sqlite3.SQLITE_FUNCTION and name in FUNCTIONS
    ):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def value(item):
    if isinstance(item, bytes):
        return {"blob_bytes": len(item)}
    if isinstance(item, float) and not math.isfinite(item):
        return str(item)
    return item


def query_database(path, statement, limit, *, jpeg_expected=None):
    _, file = local_path(path, max_bytes=None)
    before = revision(file)
    if any(os.path.lexists(str(file) + suffix) for suffix in ("-wal", "-shm", "-journal")):
        raise BoundaryError("conflict", "Use a closed snapshot without journal or WAL files.")
    with file.open("rb") as handle:
        if handle.read(16) != b"SQLite format 3\x00":
            raise BoundaryError("unsupported_format", "Expected a SQLite 3 database.")
    deadline = min(request_deadline(), monotonic() + 5)
    steps = 0

    def stop():
        nonlocal steps
        steps += 1
        return steps > 25000 or monotonic() >= deadline

    try:
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 128 * 1024)
            db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 256)
            db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 8192)
            db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
            db.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 50)
            db.setlimit(sqlite3.SQLITE_LIMIT_VDBE_OP, 25000)
            db.set_progress_handler(stop, 1000)
            db.create_function("extension", 1, extension, deterministic=True)
            if statement is None:
                statement = ("SELECT name, type, sql FROM sqlite_schema "
                             "WHERE type IN ('table','view') ORDER BY name")
            db.set_authorizer(authorize)
            if jpeg_expected is not None:
                sha, expected = jpeg_expected
                cursor = db.execute("SELECT seq,marker,payload FROM metadata WHERE sha=? ORDER BY seq", (sha,))
                if (any(cursor.fetchone() != entry for entry in expected)
                        or cursor.fetchone() is not None):
                    raise BoundaryError("readback_mismatch", "JPEG marker count, order or payload differs.")
            else:
                cursor = db.execute(statement)
            if cursor.description is None:
                raise BoundaryError("invalid_argument", "Expected a SELECT query.")
            columns = [field[0] for field in cursor.description]
            rows = []
            for row in cursor:
                if len(rows) == limit:
                    break
                rows.append([value(cell) for cell in row])
            else:
                limit = None
    except (sqlite3.Error, MemoryError, UnicodeError, ValueError) as exc:
        if getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_INTERRUPT, sqlite3.SQLITE_TOOBIG):
            raise BoundaryError("limit_exceeded", "Reduce the query or result size.") from None
        raise BoundaryError("invalid_argument", "Use one allowed SELECT on a valid SQLite snapshot.") from None
    if before is None or revision(file) != before:
        raise BoundaryError("conflict", "The database changed during the query.")
    return {"status": "ok", "columns": columns, "rows": rows, "truncated": limit is not None}
