"""Explicit, local-only user memory, separate from agent conversation history.

This store is deliberately not an agent tool or a prompt-context provider.
A trusted user-facing controller must authorize writes and deletions.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import os
import sqlite3
from typing import Literal

MemoryKind = Literal["preference", "project_fact"]
_KIND = frozenset(("preference", "project_fact"))
_MAX_ENTRIES = 500
_MAX_VALUE = 2000
_MAX_KEY = 100
_MAX_SCOPE = 100


@dataclass(frozen=True)
class SavedMemory:
    id: int
    kind: MemoryKind
    scope: str
    key: str
    value: str
    updated_at: str


def _label(value: str, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be non-empty text")
    if len(value) > limit or "\x00" in value:
        raise ValueError(f"{field} exceeds its limit or contains a NUL")
    return value.strip()


class SavedMemoryStore:
    """SQLite storage at an explicitly chosen local path.

    Bounded, exact-key upserts avoid silently discarding previous user facts.
    No transcript ingestion, inference, retrieval injection or model calls.
    The database is private-by-default on POSIX, but is not encrypted.
    """

    def __init__(self, path: str | Path, *, max_entries: int = _MAX_ENTRIES):
        if type(max_entries) is not int or not 1 <= max_entries <= _MAX_ENTRIES:
            raise ValueError(f"max_entries must be in 1..{_MAX_ENTRIES}")
        self.max_entries = max_entries
        self.path = Path(path).expanduser().absolute()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Create with restrictive permissions before SQLite writes any content.
        # Existing file permissions remain the owner's responsibility.
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if self.path.is_symlink() or not self.path.is_file():
                raise ValueError("memory path must be a regular file")
        else:
            os.close(fd)
        with closing(self._connect()) as db, db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS saved_memory (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL CHECK(kind IN ('preference','project_fact')),
                    scope TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(kind, scope, key)
                )"""
            )

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        # Prevent residual deleted values remaining in ordinary free DB pages.
        # This is not a secure-erasure promise for backups/SSD/journaling.
        db.execute("PRAGMA secure_delete = ON")
        return db

    @staticmethod
    def _kind(kind: str) -> str:
        if not isinstance(kind, str) or kind not in _KIND:
            raise ValueError("kind must be preference or project_fact")
        return kind

    def save(self, *, kind: MemoryKind, scope: str, key: str, value: str) -> SavedMemory:
        """Save only text explicitly supplied/approved by the user."""
        kind = self._kind(kind)
        scope = _label(scope, "scope", _MAX_SCOPE)
        key = _label(key, "key", _MAX_KEY)
        value = _label(value, "value", _MAX_VALUE)
        updated_at = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT id FROM saved_memory WHERE kind=? AND scope=? AND key=?",
                (kind, scope, key),
            ).fetchone()
            if old is None:
                count = db.execute("SELECT count(*) FROM saved_memory").fetchone()[0]
                if count >= self.max_entries:
                    raise ValueError("memory is full; delete an entry before saving a new one")
                cursor = db.execute(
                    "INSERT INTO saved_memory(kind,scope,key,value,updated_at) VALUES(?,?,?,?,?)",
                    (kind, scope, key, value, updated_at),
                )
                record_id = cursor.lastrowid
            else:
                record_id = old["id"]
                db.execute(
                    "UPDATE saved_memory SET value=?,updated_at=? WHERE id=?",
                    (value, updated_at, record_id),
                )
            row = db.execute("SELECT * FROM saved_memory WHERE id=?", (record_id,)).fetchone()
            return SavedMemory(**dict(row))

    def list(self, *, scope: str | None = None, kind: MemoryKind | None = None) -> list[SavedMemory]:
        """View saved facts; supply an exact scope when selecting project facts."""
        clauses, args = [], []
        if scope is not None:
            clauses.append("scope=?")
            args.append(_label(scope, "scope", _MAX_SCOPE))
        if kind is not None:
            clauses.append("kind=?")
            args.append(self._kind(kind))
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with closing(self._connect()) as db:
            rows = db.execute("SELECT * FROM saved_memory" + where + " ORDER BY id", args)
            return [SavedMemory(**dict(row)) for row in rows]

    def delete(self, record_id: int) -> bool:
        """Forget a single explicitly selected memory."""
        if type(record_id) is not int or record_id <= 0:
            raise ValueError("record_id must be a positive integer")
        with closing(self._connect()) as db, db:
            return db.execute("DELETE FROM saved_memory WHERE id=?", (record_id,)).rowcount == 1

    def reset(self, *, scope: str | None = None) -> int:
        """Forget all saved facts (or an exact scope) without touching chat history."""
        with closing(self._connect()) as db, db:
            if scope is None:
                return db.execute("DELETE FROM saved_memory").rowcount
            return db.execute(
                "DELETE FROM saved_memory WHERE scope=?", (_label(scope, "scope", _MAX_SCOPE),)
            ).rowcount
