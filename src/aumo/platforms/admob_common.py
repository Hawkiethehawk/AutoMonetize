"""Shared AdMob OAuth Tier-1 refresh and official REST helpers.

Shared cleanly by both `platforms/aggregators/admob.py` and
`platforms/networks/admob_source.py` without violating sibling import rules.

NO browser automation paths exist anywhere in AdMob code.
"""

from __future__ import annotations

import re
import time
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import httpx

from aumo.auth.middleware import CachedSession, SessionExpiredError
from aumo.core.errors import ExternalBlockerError, ExternalBlockerKind, ValidationBlockedError

ADMOB_API_BASE = "https://admob.googleapis.com"
OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"

APP_ID_RE = re.compile(r"^ca-app-pub-(\d{16})~(\d{10})$")
AD_UNIT_ID_RE = re.compile(r"^ca-app-pub-(\d{16})/(\d{10})$")
PUBLISHER_ID_RE = re.compile(r"^pub-(\d{16})$")

GOOGLE_BIDDING_API_FORMATS: frozenset[str] = frozenset({"INTERSTITIAL", "NATIVE", "REWARDED"})
STANDARD_UNIT_DAILY_LIMIT = 20


def validate_publisher_id(publisher_id: str) -> str:
    """Validate exact `pub-XXXXXXXXXXXXXXXX` format."""
    if not PUBLISHER_ID_RE.match(publisher_id):
        raise ValidationBlockedError(f"Invalid AdMob publisher ID format: {publisher_id!r}")
    return publisher_id


def extract_app_publisher(app_id: str) -> str:
    """Validate full `ca-app-pub-{pub}~{app}` and return `pub-{pub}`."""
    match = APP_ID_RE.match(app_id)
    if not match:
        raise ValidationBlockedError(
            f"Invalid AdMob App ID (expected ca-app-pub-16d~10d): {app_id!r}"
        )
    return f"pub-{match.group(1)}"


def extract_unit_publisher(ad_unit_id: str) -> str:
    """Validate full `ca-app-pub-{pub}/{unit}` and return `pub-{pub}`."""
    match = AD_UNIT_ID_RE.match(ad_unit_id)
    if not match:
        raise ValidationBlockedError(
            f"Invalid AdMob Ad Unit ID (expected ca-app-pub-16d/10d): {ad_unit_id!r}"
        )
    return f"pub-{match.group(1)}"


def enforce_publisher_consistency(app_id: str, ad_unit_ids: list[str]) -> None:
    """Ensure every bound ad unit ID belongs to the exact same publisher as the app."""
    app_pub = extract_app_publisher(app_id)
    for unit_id in ad_unit_ids:
        unit_pub = extract_unit_publisher(unit_id)
        if unit_pub != app_pub:
            raise ValidationBlockedError(
                f"AdMob publisher mismatch: app belongs to {app_pub}, unit {unit_id!r} belongs to {unit_pub}",
                details={"app_publisher": app_pub, "unit_publisher": unit_pub, "ad_unit_id": unit_id},
            )


def usd_to_micros(usd_amount: float | Decimal | str) -> str:
    """Convert USD floor price to integer micro-USD string (`Decimal * 1_000_000`)."""
    dec = Decimal(str(usd_amount))
    if dec < 0:
        raise ValidationBlockedError(f"AdMob floor cannot be negative: {usd_amount}")
    micros = (dec * Decimal("1000000")).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return str(int(micros))


def enforce_ascending_waterfall_floors(floors_usd: list[float]) -> None:
    """Enforce ascending order on AdMob waterfall tiers (e.g., 60 -> 500)."""
    if len(floors_usd) <= 1:
        return
    if floors_usd != sorted(floors_usd):
        raise ValidationBlockedError(
            "AdMob waterfall floor tiers must be ordered ascending",
            details={"floors_usd": floors_usd},
        )


def classify_admob_http_error(resp: httpx.Response, *, publisher_id: str, context: str) -> Exception:
    """Map AdMob HTTP failures to structured AuMo errors."""
    status = resp.status_code
    body_text = resp.text[:500]
    if status == 401:
        return SessionExpiredError(f"AdMob OAuth token expired during {context}")
    if status == 429 and "RESOURCE_EXHAUSTED" in body_text:
        return ExternalBlockerError(
            ExternalBlockerKind.PLATFORM_QUOTA_EXCEEDED,
            f"AdMob per-app 20/24h quota exhausted during {context}; skip this app and continue siblings",
            platform="admob",
            details={"publisher_id": publisher_id, "status_code": status},
        )
    if status == 403:
        return ValidationBlockedError(
            f"AdMob HTTP 403 forbidden during {context} (check Limited Access / OAuth scope)",
            details={"publisher_id": publisher_id, "status_code": status, "body": body_text},
        )
    return ValidationBlockedError(
        f"AdMob HTTP {status} during {context}: {body_text}",
        details={"publisher_id": publisher_id, "status_code": status},
    )


async def refresh_oauth_token(
    client: httpx.AsyncClient,
    credentials: dict[str, Any],
) -> CachedSession:
    """Exchange encrypted OAuth `refresh_token` for an in-memory access token."""
    refresh_token = str(credentials.get("refresh_token") or "").strip()
    cs = credentials.get("client_secret") or {}
    installed = cs.get("installed") or cs.get("web") or cs
    client_id = str(installed.get("client_id") or credentials.get("client_id") or "").strip()
    client_secret = str(installed.get("client_secret") or credentials.get("client_secret_value") or "").strip()

    if not refresh_token or not client_id or not client_secret:
        raise ExternalBlockerError(
            ExternalBlockerKind.CREDENTIAL_INVALID,
            "AdMob OAuth credentials missing refresh_token, client_id, or client_secret",
            platform="admob",
        )
    resp = await client.post(
        OAUTH_TOKEN_URL,
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
        },
    )
    if resp.status_code != 200:
        raise ExternalBlockerError(
            ExternalBlockerKind.CREDENTIAL_INVALID,
            f"AdMob OAuth refresh failed (HTTP {resp.status_code})",
            platform="admob",
        )
    data = resp.json()
    access_token = str(data.get("access_token") or "")
    expires_in = float(data.get("expires_in") or 3600.0)
    if not access_token:
        raise ExternalBlockerError(
            ExternalBlockerKind.CREDENTIAL_INVALID,
            "AdMob OAuth refresh returned empty access_token",
            platform="admob",
        )
    return CachedSession(
        token=access_token,
        expires_at=time.monotonic() + expires_in,
        metadata={"token_type": str(data.get("token_type") or "Bearer")},
    )
