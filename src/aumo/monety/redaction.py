"""Secret scrubbing and deterministic public anonymization helpers for monety."""

from __future__ import annotations

import hashlib
import re
from typing import Any

REDACTED = "[REDACTED]"

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s,;\"']+"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*"),
    re.compile(
        r"(?i)((?:api[_-]?key|report[_-]?key|sdk[_-]?key|access[_-]?token|refresh[_-]?token|client[_-]?secret|password|secret|token)\s*[:=]\s*['\"]?)([^&;\s,'\"]+)"
    ),
)

_ID_PREFIX_MAP: dict[str, str] = {
    "app_name": "app",
    "package_name": "pkg",
    "internal_code": "code",
    "product_id": "prd",
    "account_label": "acct",
    "max_account_label": "acct",
    "app_id": "appid",
    "placement_id": "pl",
    "placement_name": "pl",
    "ad_source_id": "src",
    "ad_source_name": "src",
    "slug": "mon",
    "batch_key": "bkey",
    "batch_code": "bcode",
}

_STRIP_PATHS_KEYS: frozenset[str] = frozenset(
    {
        "before_snapshot_path",
        "after_snapshot_path",
        "evidence_paths",
    }
)

_REVENUE_KEYS: frozenset[str] = frozenset(
    {
        "estimated_revenue",
        "revenue",
        "revenue_usd",
        "total_revenue",
        "gross_revenue",
    }
)


def scrub_secrets(text: str) -> str:
    """Redact credential-bearing patterns from arbitrary error or log strings."""
    cleaned = text
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub(lambda m: f"{m.group(1)}{REDACTED}", cleaned)
    return cleaned


def anonymize_token(prefix: str, raw: str) -> str:
    """Return a deterministic short SHA-256 pseudonym for non-empty identifiers."""
    if not raw:
        return ""
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"{prefix}_{digest}"


def redact_public_record(record: dict[str, Any]) -> dict[str, Any]:
    """Produce a copy safe for `output_mode='public_redacted'`.

    - Replaces identifying strings (app name, package, IDs, account labels, etc.)
      with deterministic SHA-256 pseudonyms.
    - Blanks raw monetary revenue fields (`None`) while retaining structural metadata,
      change types, dates, mediation types, and region metadata.
    """
    out: dict[str, Any] = {}
    for key, value in record.items():
        if key in _REVENUE_KEYS:
            out[key] = None
        elif key in _STRIP_PATHS_KEYS:
            out[key] = [] if isinstance(value, list) else ""
        elif key in _ID_PREFIX_MAP:
            if isinstance(value, str) and value:
                out[key] = anonymize_token(_ID_PREFIX_MAP[key], value)
            elif value is None:
                out[key] = None
            else:
                out[key] = anonymize_token(_ID_PREFIX_MAP[key], str(value))
        elif isinstance(value, dict):
            out[key] = redact_public_record(value)
        elif isinstance(value, list):
            out[key] = [redact_public_record(item) if isinstance(item, dict) else item for item in value]
        elif isinstance(value, str):
            out[key] = scrub_secrets(value)
        else:
            out[key] = value
    return out
