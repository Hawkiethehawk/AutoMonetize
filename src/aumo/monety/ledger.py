"""Read/write compatibility layer for `monety/analytics.db` change ledger."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aumo.core.errors import ValidationBlockedError
from aumo.monety.redaction import redact_public_record

BATCH_COLUMNS: tuple[str, ...] = (
    "batch_id",
    "batch_key",
    "change_date_utc",
    "change_date_bj",
    "executed_at_utc",
    "baseline_date_utc",
    "effective_full_day_utc",
    "app_id",
    "app_name",
    "package_name",
    "internal_code",
    "product_id",
    "account_id",
    "account_label",
    "batch_code",
    "title",
    "category",
    "channel",
    "reason",
    "hypothesis",
    "expected_metrics_json",
    "guardrails_json",
    "rollback_plan",
    "evidence_level",
    "verified",
    "before_snapshot_path",
    "after_snapshot_path",
    "proposal_id",
    "item_count",
    "status",
    "metadata_json",
    "created_at",
    "updated_at",
)

ITEM_COLUMNS: tuple[str, ...] = (
    "item_id",
    "batch_id",
    "item_key",
    "change_date_utc",
    "app_id",
    "scope_level",
    "placement_id",
    "placement_name",
    "mediation_group_id",
    "segment_id",
    "segment_name",
    "region_bucket",
    "user_tier",
    "abtest_group_item_id",
    "network_firm_id",
    "network_name",
    "ad_source_id",
    "ad_source_name",
    "ad_source_type",
    "action_type",
    "field_name",
    "old_value_json",
    "new_value_json",
    "currency",
    "rollback_action",
    "note",
)

LEDGER_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS optimization_change_batches (
    batch_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_key TEXT NOT NULL UNIQUE,
    change_date_utc TEXT NOT NULL DEFAULT '',
    change_date_bj TEXT NOT NULL DEFAULT '',
    executed_at_utc TEXT NOT NULL DEFAULT '',
    baseline_date_utc TEXT NOT NULL DEFAULT '',
    effective_full_day_utc TEXT NOT NULL DEFAULT '',
    app_id TEXT NOT NULL DEFAULT '',
    app_name TEXT NOT NULL DEFAULT '',
    package_name TEXT NOT NULL DEFAULT '',
    internal_code TEXT NOT NULL DEFAULT '',
    product_id TEXT NOT NULL DEFAULT '',
    account_id INTEGER,
    account_label TEXT NOT NULL DEFAULT '',
    batch_code TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT '',
    channel TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    hypothesis TEXT NOT NULL DEFAULT '',
    expected_metrics_json TEXT NOT NULL DEFAULT '{}',
    guardrails_json TEXT NOT NULL DEFAULT '{}',
    rollback_plan TEXT NOT NULL DEFAULT '',
    evidence_level TEXT NOT NULL DEFAULT '',
    verified INTEGER NOT NULL DEFAULT 0,
    before_snapshot_path TEXT NOT NULL DEFAULT '',
    after_snapshot_path TEXT NOT NULL DEFAULT '',
    proposal_id TEXT NOT NULL DEFAULT '',
    item_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'recorded',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS optimization_change_items (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL,
    item_key TEXT NOT NULL DEFAULT '',
    change_date_utc TEXT NOT NULL DEFAULT '',
    app_id TEXT NOT NULL DEFAULT '',
    scope_level TEXT NOT NULL DEFAULT '',
    placement_id TEXT NOT NULL DEFAULT '',
    placement_name TEXT NOT NULL DEFAULT '',
    mediation_group_id TEXT NOT NULL DEFAULT '',
    segment_id TEXT NOT NULL DEFAULT '',
    segment_name TEXT NOT NULL DEFAULT '',
    region_bucket TEXT NOT NULL DEFAULT '',
    user_tier TEXT NOT NULL DEFAULT '',
    abtest_group_item_id TEXT NOT NULL DEFAULT '',
    network_firm_id INTEGER,
    network_name TEXT NOT NULL DEFAULT '',
    ad_source_id TEXT NOT NULL DEFAULT '',
    ad_source_name TEXT NOT NULL DEFAULT '',
    ad_source_type TEXT NOT NULL DEFAULT '',
    action_type TEXT NOT NULL DEFAULT '',
    field_name TEXT NOT NULL DEFAULT '',
    old_value_json TEXT NOT NULL DEFAULT '',
    new_value_json TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT '',
    rollback_action TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (batch_id) REFERENCES optimization_change_batches(batch_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_change_batches_date ON optimization_change_batches(change_date_utc DESC);
CREATE INDEX IF NOT EXISTS idx_change_items_batch ON optimization_change_items(batch_id);
"""

_ADX_NAMES = frozenset({"adx", "topon adx", "topon_adx"})
_VALID_ADX_SCOPES = frozenset({"include_all", "exclude_adx", "adx_only"})
_VALID_OUTPUT_MODES = frozenset({"internal", "public_redacted"})


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _parse_json_or_raw(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return value


def _is_adx_row(row: dict[str, Any]) -> bool:
    firm_id = row.get("network_firm_id")
    if firm_id is not None and str(firm_id).strip() == "66":
        return True
    for key in ("network_name", "network"):
        raw = row.get(key)
        if isinstance(raw, str) and raw.strip().casefold() in _ADX_NAMES:
            return True
    return False


class ChangeLedger:
    """Change attribution ledger compatible with `optimization_change_batches/items`.

    When `read_only=True` (default), opens SQLite strictly via `?mode=ro` URI
    so legacy databases never receive WAL/SHM sidecar files or mutations.
    """

    def __init__(self, db_path: Path, *, read_only: bool = True) -> None:
        self.db_path = Path(db_path)
        self.read_only = read_only

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        if self.read_only:
            uri = f"file:{self.db_path.resolve().as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
            conn.execute("PRAGMA foreign_keys = ON;")
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def _has_tables(self, conn: sqlite3.Connection) -> bool:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('optimization_change_batches', 'optimization_change_items');"
        ).fetchall()
        names = {str(r["name"]) for r in rows}
        return "optimization_change_batches" in names and "optimization_change_items" in names

    @staticmethod
    def _validate_output_mode(output_mode: str) -> str:
        if output_mode not in _VALID_OUTPUT_MODES:
            raise ValidationBlockedError(
                f"Invalid output_mode {output_mode!r}; expected one of {sorted(_VALID_OUTPUT_MODES)}"
            )
        return output_mode

    def ensure_schema(self) -> None:
        if self.read_only:
            raise PermissionError("Cannot create schema on a read-only ChangeLedger")
        with self._connect() as conn:
            conn.executescript(LEDGER_SCHEMA_SQL)
            conn.commit()

    def summary(self) -> dict[str, Any]:
        if not self.db_path.exists():
            return {
                "db_exists": False,
                "batch_count": 0,
                "item_count": 0,
                "distinct_apps": 0,
                "latest_change_date_utc": "",
                "categories": {},
                "channels": {},
            }
        with self._connect() as conn:
            if not self._has_tables(conn):
                return {
                    "db_exists": True,
                    "batch_count": 0,
                    "item_count": 0,
                    "distinct_apps": 0,
                    "latest_change_date_utc": "",
                    "categories": {},
                    "channels": {},
                }
            batch_count = int(conn.execute("SELECT COUNT(*) FROM optimization_change_batches;").fetchone()[0])
            item_count = int(conn.execute("SELECT COUNT(*) FROM optimization_change_items;").fetchone()[0])
            distinct_apps = int(
                conn.execute(
                    "SELECT COUNT(DISTINCT package_name) FROM optimization_change_batches WHERE package_name != '';"
                ).fetchone()[0]
            )
            latest_row = conn.execute(
                "SELECT MAX(change_date_utc) AS latest FROM optimization_change_batches;"
            ).fetchone()
            latest = str(latest_row["latest"] or "") if latest_row else ""
            cat_rows = conn.execute(
                "SELECT category, channel FROM optimization_change_batches;"
            ).fetchall()
        categories = Counter(str(r["category"] or "uncategorized") for r in cat_rows)
        channels = Counter(str(r["channel"] or "unknown") for r in cat_rows)
        return {
            "db_exists": True,
            "batch_count": batch_count,
            "item_count": item_count,
            "distinct_apps": distinct_apps,
            "latest_change_date_utc": latest,
            "categories": dict(sorted(categories.items())),
            "channels": dict(sorted(channels.items())),
        }

    def list_batches(
        self,
        *,
        app_filter: str | None = None,
        limit: int = 50,
        output_mode: str = "internal",
    ) -> list[dict[str, Any]]:
        mode = self._validate_output_mode(output_mode)
        if not self.db_path.exists():
            return []
        bounded_limit = max(1, min(int(limit), 500))
        with self._connect() as conn:
            if not self._has_tables(conn):
                return []
            if app_filter and app_filter.strip():
                needle = f"%{app_filter.strip().casefold()}%"
                rows = conn.execute(
                    """
                    SELECT * FROM optimization_change_batches
                    WHERE LOWER(package_name) LIKE ?
                       OR LOWER(internal_code) LIKE ?
                       OR LOWER(product_id) LIKE ?
                       OR LOWER(app_name) LIKE ?
                    ORDER BY change_date_utc DESC, batch_id DESC
                    LIMIT ?;
                    """,
                    (needle, needle, needle, needle, bounded_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM optimization_change_batches
                    ORDER BY change_date_utc DESC, batch_id DESC
                    LIMIT ?;
                    """,
                    (bounded_limit,),
                ).fetchall()

        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["expected_metrics"] = _parse_json_or_raw(item.pop("expected_metrics_json", "{}")) or {}
            item["guardrails"] = _parse_json_or_raw(item.pop("guardrails_json", "{}")) or {}
            item["metadata"] = _parse_json_or_raw(item.pop("metadata_json", "{}")) or {}
            item["verified"] = bool(item.get("verified"))
            if mode == "public_redacted":
                item = redact_public_record(item)
            results.append(item)
        return results

    def get_batch_items(
        self,
        batch_id: int,
        *,
        adx_scope: str = "include_all",
        output_mode: str = "internal",
    ) -> list[dict[str, Any]]:
        mode = self._validate_output_mode(output_mode)
        if adx_scope not in _VALID_ADX_SCOPES:
            raise ValidationBlockedError(
                f"Invalid adx_scope {adx_scope!r}; expected one of {sorted(_VALID_ADX_SCOPES)}"
            )
        if not self.db_path.exists():
            return []
        with self._connect() as conn:
            if not self._has_tables(conn):
                return []
            rows = conn.execute(
                "SELECT * FROM optimization_change_items WHERE batch_id = ? ORDER BY item_id ASC;",
                (batch_id,),
            ).fetchall()

        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            if adx_scope == "exclude_adx" and _is_adx_row(item):
                continue
            if adx_scope == "adx_only" and not _is_adx_row(item):
                continue
            item["old_value"] = _parse_json_or_raw(item.pop("old_value_json", ""))
            item["new_value"] = _parse_json_or_raw(item.pop("new_value_json", ""))
            if mode == "public_redacted":
                item = redact_public_record(item)
            out.append(item)
        return out

    def record_batch(self, batch: dict[str, Any], items: list[dict[str, Any]] | None = None) -> int:
        if self.read_only:
            raise PermissionError("Cannot write to a read-only ChangeLedger")
        self.ensure_schema()
        item_list = list(items or [])
        now = _utc_now()
        record = {
            "batch_key": str(batch["batch_key"]),
            "change_date_utc": str(batch.get("change_date_utc", "")),
            "change_date_bj": str(batch.get("change_date_bj", "")),
            "executed_at_utc": str(batch.get("executed_at_utc", now)),
            "baseline_date_utc": str(batch.get("baseline_date_utc", "")),
            "effective_full_day_utc": str(batch.get("effective_full_day_utc", "")),
            "app_id": str(batch.get("app_id", "")),
            "app_name": str(batch.get("app_name", "")),
            "package_name": str(batch.get("package_name", "")),
            "internal_code": str(batch.get("internal_code", "")),
            "product_id": str(batch.get("product_id", "")),
            "account_id": batch.get("account_id"),
            "account_label": str(batch.get("account_label", "")),
            "batch_code": str(batch.get("batch_code", "")),
            "title": str(batch.get("title", "")),
            "category": str(batch.get("category", "")),
            "channel": str(batch.get("channel", "")),
            "reason": str(batch.get("reason", "")),
            "hypothesis": str(batch.get("hypothesis", "")),
            "expected_metrics_json": json.dumps(batch.get("expected_metrics", {}), ensure_ascii=False),
            "guardrails_json": json.dumps(batch.get("guardrails", {}), ensure_ascii=False),
            "rollback_plan": str(batch.get("rollback_plan", "")),
            "evidence_level": str(batch.get("evidence_level", "")),
            "verified": int(bool(batch.get("verified", False))),
            "before_snapshot_path": str(batch.get("before_snapshot_path", "")),
            "after_snapshot_path": str(batch.get("after_snapshot_path", "")),
            "proposal_id": str(batch.get("proposal_id", "")),
            "item_count": len(item_list),
            "status": str(batch.get("status", "recorded")),
            "metadata_json": json.dumps(batch.get("metadata", {}), ensure_ascii=False),
            "created_at": str(batch.get("created_at", now)),
            "updated_at": now,
        }
        batch_cols = [c for c in BATCH_COLUMNS if c != "batch_id"]
        placeholders = ", ".join("?" for _ in batch_cols)
        with self._connect() as conn:
            cur = conn.execute(
                f"INSERT INTO optimization_change_batches ({', '.join(batch_cols)}) VALUES ({placeholders});",
                [record[c] for c in batch_cols],
            )
            batch_id = int(cur.lastrowid or 0)
            item_cols = [c for c in ITEM_COLUMNS if c != "item_id"]
            item_ph = ", ".join("?" for _ in item_cols)
            for idx, raw_item in enumerate(item_list):
                item_rec = {
                    "batch_id": batch_id,
                    "item_key": str(raw_item.get("item_key", f"{record['batch_key']}:{idx}")),
                    "change_date_utc": str(raw_item.get("change_date_utc", record["change_date_utc"])),
                    "app_id": str(raw_item.get("app_id", record["app_id"])),
                    "scope_level": str(raw_item.get("scope_level", "")),
                    "placement_id": str(raw_item.get("placement_id", "")),
                    "placement_name": str(raw_item.get("placement_name", "")),
                    "mediation_group_id": str(raw_item.get("mediation_group_id", "")),
                    "segment_id": str(raw_item.get("segment_id", "")),
                    "segment_name": str(raw_item.get("segment_name", "")),
                    "region_bucket": str(raw_item.get("region_bucket", "")),
                    "user_tier": str(raw_item.get("user_tier", "")),
                    "abtest_group_item_id": str(raw_item.get("abtest_group_item_id", "")),
                    "network_firm_id": raw_item.get("network_firm_id"),
                    "network_name": str(raw_item.get("network_name", "")),
                    "ad_source_id": str(raw_item.get("ad_source_id", "")),
                    "ad_source_name": str(raw_item.get("ad_source_name", "")),
                    "ad_source_type": str(raw_item.get("ad_source_type", "")),
                    "action_type": str(raw_item.get("action_type", "")),
                    "field_name": str(raw_item.get("field_name", "")),
                    "old_value_json": json.dumps(raw_item.get("old_value"), ensure_ascii=False)
                    if "old_value" in raw_item
                    else str(raw_item.get("old_value_json", "")),
                    "new_value_json": json.dumps(raw_item.get("new_value"), ensure_ascii=False)
                    if "new_value" in raw_item
                    else str(raw_item.get("new_value_json", "")),
                    "currency": str(raw_item.get("currency", "")),
                    "rollback_action": str(raw_item.get("rollback_action", "")),
                    "note": str(raw_item.get("note", "")),
                }
                conn.execute(
                    f"INSERT INTO optimization_change_items ({', '.join(item_cols)}) VALUES ({item_ph});",
                    [item_rec[c] for c in item_cols],
                )
            conn.commit()
        return batch_id

    @staticmethod
    def render_markdown(batches: list[dict[str, Any]], *, output_mode: str = "public_redacted") -> str:
        if output_mode not in _VALID_OUTPUT_MODES:
            raise ValidationBlockedError(
                f"Invalid output_mode {output_mode!r}; expected one of {sorted(_VALID_OUTPUT_MODES)}"
            )
        lines = [
            f"# Monetization Change Ledger ({output_mode})",
            "",
            "| Date (UTC) | App | Category | Channel | Items | Status | Title |",
            "| --- | --- | --- | --- | ---: | --- | --- |",
        ]
        for raw in batches:
            b = redact_public_record(raw) if output_mode == "public_redacted" else raw
            app_disp = str(b.get("internal_code") or b.get("package_name") or b.get("app_name") or "-")
            title = str(b.get("title") or "-").replace("|", "\\|")
            lines.append(
                f"| {b.get('change_date_utc') or '-'} | {app_disp} | {b.get('category') or '-'} | "
                f"{b.get('channel') or '-'} | {b.get('item_count', 0)} | {b.get('status') or '-'} | {title} |"
            )
        return "\n".join(lines) + "\n"
