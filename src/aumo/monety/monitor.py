"""Portfolio monitoring service and ADX 66 scope filtering."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from aumo.core.errors import ValidationBlockedError
from aumo.monety.ledger import ChangeLedger
from aumo.monety.redaction import redact_public_record

ADX_NETWORK_FIRM_ID = 66
_ADX_NAMES = frozenset({"adx", "topon adx", "topon_adx"})
_VALID_SCOPES = frozenset({"include_all", "exclude_adx", "adx_only"})
_VALID_OUTPUT_MODES = frozenset({"internal", "public_redacted"})

_MONITOR_FIELDS: tuple[str, ...] = (
    "slug",
    "app_id",
    "app_name",
    "package_name",
    "internal_code",
    "product_id",
    "mediation",
    "account_label",
    "max_account_label",
    "currency",
    "timezone",
    "main_regions",
    "tail_regions",
    "focus_regions",
    "readiness_status",
    "readiness_note",
    "device_report_enabled",
    "updated_at",
)


def _row_is_adx(row: dict[str, Any]) -> bool:
    firm_id = row.get("network_firm_id")
    if firm_id is not None and str(firm_id).strip() == str(ADX_NETWORK_FIRM_ID):
        return True
    for key in ("network_name", "network"):
        raw = row.get(key)
        if isinstance(raw, str) and raw.strip().casefold() in _ADX_NAMES:
            return True
    return False


def filter_adx_scope(rows: list[dict[str, Any]], *, scope: str = "exclude_adx") -> list[dict[str, Any]]:
    """Filter report or change rows by TopOn ADX (network_firm_id=66) scope."""
    if scope not in _VALID_SCOPES:
        raise ValidationBlockedError(
            f"Invalid ADX scope {scope!r}; expected one of {sorted(_VALID_SCOPES)}"
        )
    if scope == "include_all":
        return list(rows)
    if scope == "exclude_adx":
        return [r for r in rows if not _row_is_adx(r)]
    return [r for r in rows if _row_is_adx(r)]


class MonetyService:
    """Read-only aggregator combining monitor JSON profiles and `analytics.db` ledger."""

    def __init__(
        self,
        analytics_db_path: Path,
        *,
        monitors_dir: Path | None = None,
        default_adx_scope: str = "exclude_adx",
    ) -> None:
        self.analytics_db_path = Path(analytics_db_path)
        self.monitors_dir = Path(monitors_dir) if monitors_dir else self.analytics_db_path.parent / "monitors"
        if default_adx_scope not in _VALID_SCOPES:
            raise ValidationBlockedError(
                f"Invalid default_adx_scope {default_adx_scope!r}; expected one of {sorted(_VALID_SCOPES)}"
            )
        self.default_adx_scope = default_adx_scope
        self.ledger = ChangeLedger(self.analytics_db_path, read_only=True)

    @staticmethod
    def _validate_mode(output_mode: str) -> str:
        if output_mode not in _VALID_OUTPUT_MODES:
            raise ValidationBlockedError(
                f"Invalid output_mode {output_mode!r}; expected one of {sorted(_VALID_OUTPUT_MODES)}"
            )
        return output_mode

    def list_monitors(
        self,
        *,
        mediation: str | None = None,
        output_mode: str = "internal",
    ) -> list[dict[str, Any]]:
        mode = self._validate_mode(output_mode)
        if not self.monitors_dir.exists() or not self.monitors_dir.is_dir():
            return []
        med_filter = mediation.strip().casefold() if mediation else ""
        profiles: list[dict[str, Any]] = []
        for path in sorted(self.monitors_dir.glob("*.json")):
            if not path.is_file():
                continue
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(raw, dict):
                continue
            entry: dict[str, Any] = {field: raw.get(field) for field in _MONITOR_FIELDS}
            if not entry["slug"]:
                entry["slug"] = path.stem
            for list_field in ("main_regions", "tail_regions", "focus_regions"):
                val = entry.get(list_field)
                entry[list_field] = [str(x) for x in val] if isinstance(val, list) else []
            entry["device_report_enabled"] = bool(entry.get("device_report_enabled"))
            if med_filter and str(entry.get("mediation") or "").casefold() != med_filter:
                continue
            if mode == "public_redacted":
                entry = redact_public_record(entry)
            profiles.append(entry)
        return profiles

    def portfolio_overview(self, *, output_mode: str = "internal") -> dict[str, Any]:
        mode = self._validate_mode(output_mode)
        monitors = self.list_monitors(output_mode=mode)
        by_mediation = Counter(str(m.get("mediation") or "unknown") for m in monitors)
        by_readiness = Counter(str(m.get("readiness_status") or "unknown") for m in monitors)
        ledger_summary = self.ledger.summary()
        recent_batches = self.ledger.list_batches(limit=10, output_mode=mode)
        return {
            "output_mode": mode,
            "default_adx_scope": self.default_adx_scope,
            "monitor_count": len(monitors),
            "monitors_dir_exists": self.monitors_dir.exists(),
            "by_mediation": dict(sorted(by_mediation.items())),
            "by_readiness": dict(sorted(by_readiness.items())),
            "ledger": ledger_summary,
            "recent_batches": recent_batches,
        }
