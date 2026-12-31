"""SQLite connection & short-transaction manager (WAL mode, FK enforced).

Never hold a transaction open across network I/O. Use `db.transaction()` only for
fast local reads/writes.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from aumo.storage.schema import SCHEMA_DDL, TABLE_NAMES


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(UTC).isoformat(timespec="seconds")


class Database:
    """Lightweight SQLite manager for the clean-room 12-table database."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    def ensure_initialized(self) -> None:
        """Create parent directory (if file-backed) and initialize all 12 tables."""
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA_DDL)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Open a configured SQLite connection (WAL, foreign keys ON, Row factory)."""
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            isolation_level=None,  # explicit transactions via `transaction()`
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON;")
            if str(self.db_path) != ":memory:":
                conn.execute("PRAGMA journal_mode = WAL;")
                conn.execute("PRAGMA synchronous = NORMAL;")
            yield conn
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute a short atomic IMMEDIATE transaction (no network I/O inside!)."""
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE;")
            try:
                yield conn
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise

    def list_tables(self) -> list[str]:
        """Return all user table names in the database."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name;"
            ).fetchall()
            return [str(row["name"]) for row in rows]

    def table_counts(self) -> dict[str, int]:
        """Return row counts for all 12 core tables."""
        counts: dict[str, int] = {}
        with self.connect() as conn:
            for name in TABLE_NAMES:
                row = conn.execute(f"SELECT COUNT(*) AS cnt FROM {name};").fetchone()
                counts[name] = int(row["cnt"]) if row else 0
        return counts
