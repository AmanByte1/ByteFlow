"""Read-only queries against an explicitly selected, offline SQLite snapshot.

No raw SQL API, credentials, remote connection, or model-triggered execution.
Only regular tables, typed equality filters, and bounded output are supported.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import re
import sqlite3
import stat
import time

MAX_ROWS = 100
MAX_COLUMNS = 20
MAX_FILTERS = 8
MAX_VALUE_BYTES = 4096
MAX_OUTPUT_BYTES = 64 * 1024
MAX_DB_BYTES = 512 * 1024 * 1024
MAX_QUERY_SECONDS = 2.0
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_SENSITIVE = re.compile(r"secret|credential|password|passwd|token|api.?key|private.?key|"
                        r"cookie|session|auth|vault|profile|keychain|login", re.I)


class DatabaseReadError(RuntimeError):
    pass


@dataclass(frozen=True)
class Column:
    name: str
    declared_type: str


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple[Column, ...]


@dataclass(frozen=True)
class QueryResult:
    columns: tuple[str, ...]
    rows: tuple[tuple, ...]
    truncated: bool


def _identifier(value):
    return isinstance(value, str) and bool(_IDENTIFIER.fullmatch(value)) and not _SENSITIVE.search(value)


def _quoted(value):
    if not _identifier(value):
        raise DatabaseReadError("Invalid or protected database identifier.")
    return '"' + value + '"'


def _alias(path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _database_path(value):
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise DatabaseReadError("Select a specific SQLite snapshot file.")
    try:
        path = Path(value).expanduser().absolute()
        if any(_alias(p) for p in (path, *path.parents)):
            raise DatabaseReadError("Database symlinks and junctions are not supported.")
        path = path.resolve(strict=True)
        if (any(part.startswith(".") or _SENSITIVE.search(part) or
                part.casefold() in {"appdata", "library", "browser", "chrome", "firefox", "edge"}
                for part in path.parts[1:])
                or path.name.casefold() in {"history", "cookies", "web data", "login data"}
                or path.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}):
            raise DatabaseReadError("Choose a non-protected SQLite snapshot.")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 16 <= info.st_size <= MAX_DB_BYTES:
            raise DatabaseReadError("Database must be a regular, bounded, unlinked snapshot file.")
        for ending in ("-wal", "-shm", "-journal"):
            if Path(str(path) + ending).exists():
                raise DatabaseReadError("Database has active journal files. Use a closed, consistent snapshot.")
        with path.open("rb") as stream:
            if stream.read(16) != b"SQLite format 3\x00":
                raise DatabaseReadError("Not an ordinary SQLite database file.")
        return path
    except (OSError, ValueError) as exc:
        raise DatabaseReadError("Cannot open the selected SQLite snapshot.") from exc


class ReadonlySQLite:
    """A user-selected closed snapshot, with no persistent connection."""

    def __init__(self, path, *, timeout=MAX_QUERY_SECONDS):
        if type(timeout) not in (int, float) or not 0 < timeout <= MAX_QUERY_SECONDS:
            raise DatabaseReadError("Invalid query timeout.")
        self.path = _database_path(path)
        self.timeout = timeout
        self._reviewed = self._identity()

    def _identity(self):
        try:
            info = self.path.stat()
        except OSError as exc:
            raise DatabaseReadError("Snapshot unavailable. Request a fresh review.") from exc
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    def _check_snapshot(self):
        if self._identity() != self._reviewed:
            raise DatabaseReadError("Snapshot changed. Request a fresh review.")

    @contextmanager
    def _connection(self):
        # Recheck before each connection: no automatic fallback to a live DB.
        path = _database_path(self.path)
        self._check_snapshot()
        db = None
        try:
            db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=self.timeout)
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            # Enable only the two fixed metadata pragmas in application-owned calls.
            db.set_authorizer(self._authorize)
            if hasattr(db, "setlimit"):
                db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_OUTPUT_BYTES)
                db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 4096)
                db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
            deadline = time.monotonic() + self.timeout
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 100)
            self._check_snapshot()
            yield db
            self._check_snapshot()
        except sqlite3.Error as exc:
            raise DatabaseReadError("SQLite read failed, denied, or exceeded the query budget.") from exc
        finally:
            if db is not None:
                db.close()

    @staticmethod
    def _authorize(action, arg1, arg2, database, trigger):
        if trigger is not None:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and database == "main":
            if arg1 in {"sqlite_schema", "sqlite_master"}:
                # Internal SQLite schema reads are necessary for table_info.
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_OK if _identifier(arg1) and _identifier(arg2) else sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_PRAGMA:
            # Read-only fixed allowlist, used solely by internal introspection.
            if arg1 == "table_list" and arg2 is None:
                return sqlite3.SQLITE_OK
            if arg1 == "table_info" and _identifier(arg2):
                return sqlite3.SQLITE_OK
        # All functions (including load_extension), transactions, writes,
        # schema changes, attachment and other pragmas are denied.
        return sqlite3.SQLITE_DENY

    @staticmethod
    def _tables(db):
        rows = db.execute("PRAGMA main.table_list").fetchmany(501)
        if len(rows) > 500:
            raise DatabaseReadError("Schema exceeds table introspection budget.")
        return sorted(row[1] for row in rows
                      if row[0] == "main" and row[2] == "table"
                      and not row[1].startswith("sqlite_") and _identifier(row[1]))

    @staticmethod
    def _columns(db, table):
        rows = db.execute("PRAGMA main.table_info(" + _quoted(table) + ")").fetchmany(201)
        if len(rows) > 200:
            raise DatabaseReadError("Table exceeds column introspection budget.")
        # Return only allowlisted SQLite affinity family; never raw manifest/default values.
        columns = []
        for row in rows:
            if not _identifier(row[1]):
                continue
            declared = (row[2] or "").upper()
            affinity = ("INTEGER" if "INT" in declared else
                        "TEXT" if any(t in declared for t in ("CHAR", "CLOB", "TEXT")) else
                        "BLOB" if not declared or "BLOB" in declared else
                        "REAL" if any(t in declared for t in ("REAL", "FLOA", "DOUB")) else "NUMERIC")
            if affinity != "BLOB":
                columns.append(Column(row[1], affinity))
        return tuple(columns)

    def schema(self):
        """Allowed regular tables and safe column names, no rows or SQL source."""
        with self._connection() as db:
            return tuple(Table(name, self._columns(db, name)) for name in self._tables(db))

    def select(self, table, columns, *, equals=None, limit=MAX_ROWS):
        """Typed projection and AND-ed equality filters, no arbitrary SQL."""
        if not _identifier(table) or not isinstance(columns, (list, tuple)) or not 1 <= len(columns) <= MAX_COLUMNS:
            raise DatabaseReadError("Select a table and explicit bounded column names.")
        if any(not _identifier(col) for col in columns) or len(set(columns)) != len(columns):
            raise DatabaseReadError("Invalid or duplicate column names.")
        if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
            raise DatabaseReadError("Invalid result row limit.")
        if equals is None:
            equals = {}
        if not isinstance(equals, dict) or len(equals) > MAX_FILTERS:
            raise DatabaseReadError("Invalid equality filters.")
        for key, value in equals.items():
            if not _identifier(key) or type(value) not in (str, int, float, type(None)):
                raise DatabaseReadError("Unsupported filter value or column.")
            if isinstance(value, str) and len(value.encode("utf-8")) > MAX_VALUE_BYTES:
                raise DatabaseReadError("Filter value exceeds byte budget.")
            if type(value) is int and not -(2**63) <= value < 2**63:
                raise DatabaseReadError("Filter integer exceeds SQLite range.")
        with self._connection() as db:
            if table not in self._tables(db):
                raise DatabaseReadError("Table is not an allowed ordinary table.")
            allowed = {col.name for col in self._columns(db, table)}
            if not set(columns) <= allowed or not set(equals) <= allowed:
                raise DatabaseReadError("Unknown, protected or unsupported column.")
            query = "SELECT " + ", ".join(map(_quoted, columns)) + " FROM " + _quoted(table)
            parameters = []
            conditions = []
            for col, value in equals.items():
                conditions.append(_quoted(col) + (" IS NULL" if value is None else " = ?"))
                if value is not None:
                    parameters.append(value)
            if conditions:
                query += " WHERE " + " AND ".join(conditions)
            query += " LIMIT ?"
            parameters.append(limit + 1)
            cursor = db.execute(query, parameters)
            rows = []
            used = 0
            truncated = False
            for row in cursor:
                if len(rows) >= limit:
                    truncated = True
                    break
                clean = []
                for value in row:
                    # Dynamic SQLite types can carry binary values in nominal text columns.
                    if isinstance(value, bytes):
                        raise DatabaseReadError("Binary value refused.")
                    if isinstance(value, str):
                        encoded = value.encode("utf-8")
                        if len(encoded) > MAX_VALUE_BYTES:
                            value = encoded[:MAX_VALUE_BYTES].decode("utf-8", "ignore")
                            truncated = True
                    clean.append(value)
                cost = len(repr(clean).encode("utf-8"))
                if used + cost > MAX_OUTPUT_BYTES:
                    truncated = True
                    break
                used += cost
                rows.append(tuple(clean))
            return QueryResult(tuple(columns), tuple(rows), truncated)
