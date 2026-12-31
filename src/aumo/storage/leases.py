"""Cross-process SQLite sidecar coordinator for account leases and rate-limit windows.

Stored strictly in a separate sidecar file (e.g. `data/runtime_leases.db`) so the
core clean-room schema in `data/aumo.db` stays at exactly 12 tables.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from aumo.core.errors import ConflictError

_LEASE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS leases (
    lease_key   TEXT PRIMARY KEY,
    owner       TEXT NOT NULL,
    acquired_at REAL NOT NULL,
    expires_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS rate_windows (
    rate_key        TEXT PRIMARY KEY,
    next_allowed_at REAL NOT NULL,
    updated_at      REAL NOT NULL
);
"""


def _open_sidecar(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


@contextmanager
def _sidecar_tx(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = _open_sidecar(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE;")
        try:
            yield conn
            conn.execute("COMMIT;")
        except Exception:
            conn.execute("ROLLBACK;")
            raise
    finally:
        conn.close()


class CrossProcessCoordinator:
    """Crash-safe TTL lease manager shared across concurrent Kettu/CLI worker processes."""

    def __init__(self, lease_db_path: Path) -> None:
        self.lease_db_path = Path(lease_db_path)
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        conn = _open_sidecar(self.lease_db_path)
        try:
            conn.executescript(_LEASE_SCHEMA_SQL)
        finally:
            conn.close()

    def try_acquire_lease(self, lease_key: str, *, owner: str, ttl_seconds: float = 60.0) -> bool:
        now = time.time()
        expires_at = now + max(1.0, ttl_seconds)
        with _sidecar_tx(self.lease_db_path) as conn:
            conn.execute("DELETE FROM leases WHERE expires_at <= ?;", (now,))
            row = conn.execute(
                "SELECT owner FROM leases WHERE lease_key = ?;",
                (lease_key,),
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO leases (lease_key, owner, acquired_at, expires_at) VALUES (?, ?, ?, ?);",
                    (lease_key, owner, now, expires_at),
                )
                return True
            if str(row["owner"]) == owner:
                conn.execute(
                    "UPDATE leases SET expires_at = ? WHERE lease_key = ?;",
                    (expires_at, lease_key),
                )
                return True
            return False

    def release_lease(self, lease_key: str, *, owner: str) -> None:
        with _sidecar_tx(self.lease_db_path) as conn:
            conn.execute(
                "DELETE FROM leases WHERE lease_key = ? AND owner = ?;",
                (lease_key, owner),
            )

    @asynccontextmanager
    async def hold_lease(
        self,
        lease_key: str,
        *,
        owner: str,
        ttl_seconds: float = 60.0,
        wait_timeout: float = 10.0,
        poll_interval: float = 0.05,
    ) -> AsyncIterator[None]:
        deadline = time.monotonic() + max(0.0, wait_timeout)
        while True:
            if self.try_acquire_lease(lease_key, owner=owner, ttl_seconds=ttl_seconds):
                break
            if time.monotonic() >= deadline:
                raise ConflictError(
                    f"Lease {lease_key!r} is currently held by another worker",
                    details={"lease_key": lease_key},
                )
            await asyncio.sleep(poll_interval)
        try:
            yield
        finally:
            self.release_lease(lease_key, owner=owner)

    @asynccontextmanager
    async def plan_lease(
        self,
        plan_id: str,
        *,
        owner: str,
        ttl_seconds: float = 300.0,
    ) -> AsyncIterator[None]:
        """Zero-wait mutual exclusion preventing duplicate execution of the same `plan_id`."""
        async with self.hold_lease(
            f"plan:{plan_id}",
            owner=owner,
            ttl_seconds=ttl_seconds,
            wait_timeout=0.0,
        ):
            yield


class CrossProcessRateLimiter:
    """SQLite-backed async rate limiter enforcing per-platform spacing across OS processes."""

    def __init__(
        self,
        lease_db_path: Path,
        *,
        requests_per_minute: int = 30,
        min_interval_seconds: float = 0.5,
        per_platform_limits: dict[str, tuple[int, float]] | None = None,
    ) -> None:
        self.lease_db_path = Path(lease_db_path)
        self._default_spacing = self._compute_spacing(requests_per_minute, min_interval_seconds)
        self._spacing = self._default_spacing
        self._platform_spacings: dict[str, float] = {
            plat.strip().lower(): self._compute_spacing(rpm, min_int)
            for plat, (rpm, min_int) in (per_platform_limits or {}).items()
            if plat.strip()
        }
        conn = _open_sidecar(self.lease_db_path)
        try:
            conn.executescript(_LEASE_SCHEMA_SQL)
        finally:
            conn.close()

    @staticmethod
    def _compute_spacing(requests_per_minute: int, min_interval_seconds: float) -> float:
        return max(
            max(0.0, min_interval_seconds),
            60.0 / max(1, requests_per_minute),
        )

    def _spacing_for(self, key: str) -> float:
        prefix = key.split(":", 1)[0].strip().lower()
        return self._platform_spacings.get(prefix, self._default_spacing)

    async def acquire(self, key: str) -> None:
        spacing = self._spacing_for(key)
        with _sidecar_tx(self.lease_db_path) as conn:
            now = time.time()
            row = conn.execute(
                "SELECT next_allowed_at FROM rate_windows WHERE rate_key = ?;",
                (key,),
            ).fetchone()
            existing = float(row["next_allowed_at"]) if row is not None else 0.0
            slot = max(now, existing)
            new_next = slot + spacing
            conn.execute(
                """
                INSERT INTO rate_windows (rate_key, next_allowed_at, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT (rate_key) DO UPDATE SET
                    next_allowed_at = excluded.next_allowed_at,
                    updated_at = excluded.updated_at;
                """,
                (key, new_next, now),
            )
        wait_for = slot - now
        if wait_for > 0.0:
            await asyncio.sleep(wait_for)
