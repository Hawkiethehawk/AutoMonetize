"""DT Exchange (Fyber) network adapter (Management API v1/v2).

Built-in guards:
- Rejects `category1="Games"` and `category2="GAME"` (prevents HTTP 409).
- Rejects `Native` placement creation via API (`HTTP 409`).
- Implements both `POST` and `PUT /api/management/v1/placement`.
- Targeted queries only — NEVER scans all account apps/placements (daily quota limit).
- Circuit-breaks immediately on `HTTP 400 daily api request limit`.
- Sub-dime waterfall floor ban (`0 < floor < 0.1`).
"""

from __future__ import annotations

import time
from typing import Any

from aumo.auth.middleware import CachedSession, SessionExpiredError
from aumo.core.errors import ExternalBlockerError, ExternalBlockerKind, ValidationBlockedError
from aumo.core.models import AdFormat, AuthTier
from aumo.platforms.base import (
    AdapterContext,
    AppCreateRequest,
    AppReceipt,
    BaseNetworkAdapter,
    PlacementCreateRequest,
    PlacementReceipt,
    PlatformCapabilities,
    enforce_no_sub_dime_waterfall_floor,
)

DT_API_BASE = "https://console.fyber.com"
_FORMAT_TO_DT: dict[AdFormat, str] = {
    AdFormat.BANNER: "Banner",
    AdFormat.INTERSTITIAL: "Interstitial",
    AdFormat.REWARDED: "Rewarded",
    AdFormat.MREC: "MREC",
}
_FORBIDDEN_CATEGORIES = frozenset({"games", "game", "games - card", "games - board"})


class DtExchangeAdapter(BaseNetworkAdapter):
    """DT Exchange (Fyber) Management API v1/v2 adapter."""

    capabilities = PlatformCapabilities(
        platform="dt_exchange",
        role="network",
        auth_tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
        supported_formats=[AdFormat.BANNER, AdFormat.INTERSTITIAL, AdFormat.REWARDED, AdFormat.MREC],
        supports_app_create=True,
        supports_app_update=False,
        supports_placement_delete=False,
        supports_placement_toggle=False,
        supports_waterfall_floors=True,
    )

    def __init__(self, ctx: AdapterContext, *, publisher_id: str) -> None:
        super().__init__(ctx)
        self.publisher_id = publisher_id

    async def _auth_bearer(self, client: Any) -> CachedSession:
        resp = await client.post(
            f"{DT_API_BASE}/api/v2/management/auth",
            json={
                "grant_type": "management_client_credentials",
                "client_id": str(self.ctx.credentials.get("client_id") or ""),
                "client_secret": str(self.ctx.credentials.get("client_secret") or ""),
            },
        )
        if resp.status_code != 200:
            raise ExternalBlockerError(
                ExternalBlockerKind.CREDENTIAL_INVALID,
                f"DT Exchange auth failed (HTTP {resp.status_code})",
                platform="dt_exchange",
                account_id=self.ctx.account_id,
            )
        token = str(resp.json().get("accessToken") or resp.json().get("access_token") or "")
        return CachedSession(token=token, expires_at=time.monotonic() + 3600.0)

    def _check_error(self, resp: Any, *, context: str) -> None:
        if resp.status_code == 401:
            raise SessionExpiredError(f"DT Exchange token expired during {context}")
        if resp.status_code == 400 and "daily api request limit" in resp.text.lower():
            raise ExternalBlockerError(
                ExternalBlockerKind.PLATFORM_QUOTA_EXCEEDED,
                "DT Exchange daily API request limit reached; circuit-breaker tripped",
                platform="dt_exchange",
                account_id=self.ctx.account_id,
            )
        if resp.status_code >= 400:
            raise ValidationBlockedError(f"DT Exchange HTTP {resp.status_code} ({context}): {resp.text[:250]}")

    async def create_app(self, req: AppCreateRequest) -> AppReceipt:
        self._require_write("create_app")
        cat = req.category.strip()
        if not cat or cat.lower() in _FORBIDDEN_CATEGORIES:
            raise ValidationBlockedError(
                f"DT Exchange rejects category1={cat!r} (HTTP 409); pass a concrete subcategory like Puzzle/Casual/Arcade"
            )
        body = {
            "publisherId": int(self.publisher_id) if self.publisher_id.isdigit() else self.publisher_id,
            "name": req.app_name,
            "bundle": req.package_name,
            "platform": "android",
            "category1": cat,
            "coppa": req.coppa,
        }
        await self._pace()
        client, owns = self._client()
        try:
            async def _op(sess: CachedSession | None) -> AppReceipt:
                tok = sess.token if sess else ""
                resp = await client.post(
                    f"{DT_API_BASE}/api/management/v1/app",
                    headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                    json=body,
                )
                self._check_error(resp, context="create_app")
                data = resp.json()
                return AppReceipt(
                    platform="dt_exchange",
                    package_name=req.package_name,
                    external_app_id=str(data.get("appId") or data.get("id") or ""),
                )

            return await self.ctx.auth.execute(
                platform="dt_exchange",
                account_id=self.ctx.account_id,
                tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
                operation=_op,
                mutating=True,
                refresh_fn=lambda: self._auth_bearer(client),
            )
        finally:
            if owns:
                await client.aclose()

    async def create_placement(self, req: PlacementCreateRequest) -> PlacementReceipt:
        self._require_write("create_placement")
        dt_type = _FORMAT_TO_DT.get(req.ad_format)
        if dt_type is None:
            raise ValidationBlockedError(
                f"DT Exchange Management API does not support {req.ad_format.value!r} (Native returns HTTP 409)"
            )
        body: dict[str, Any] = {
            "appId": int(req.external_app_id) if req.external_app_id.isdigit() else req.external_app_id,
            "name": req.name,
            "placementType": dt_type,
            "coppa": bool(req.extra.get("coppa", False)),
        }
        if req.floor_usd is not None:
            enforce_no_sub_dime_waterfall_floor(req.floor_usd, is_waterfall=True, label=req.name)
            body["floorPrices"] = [{"countryCode": "WW", "floorPrice": req.floor_usd}]

        await self._pace()
        client, owns = self._client()
        try:
            async def _op(sess: CachedSession | None) -> PlacementReceipt:
                tok = sess.token if sess else ""
                resp = await client.post(
                    f"{DT_API_BASE}/api/management/v1/placement",
                    headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                    json=body,
                )
                self._check_error(resp, context="create_placement")
                data = resp.json()
                return PlacementReceipt(
                    platform="dt_exchange",
                    external_id=str(data.get("placementId") or data.get("id") or ""),
                    name=req.name,
                    ad_format=req.ad_format,
                )

            return await self.ctx.auth.execute(
                platform="dt_exchange",
                account_id=self.ctx.account_id,
                tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
                operation=_op,
                mutating=True,
                refresh_fn=lambda: self._auth_bearer(client),
            )
        finally:
            if owns:
                await client.aclose()

    async def update_placement(
        self,
        *,
        placement_id: str,
        name: str | None = None,
        floor_usd: float | None = None,
    ) -> dict[str, Any]:
        """Update DT Exchange placement via `PUT /api/management/v1/placement`."""
        self._require_write("update_placement")
        body: dict[str, Any] = {"placementId": placement_id}
        if name is not None:
            body["name"] = name
        if floor_usd is not None:
            enforce_no_sub_dime_waterfall_floor(floor_usd, is_waterfall=True, label=placement_id)
            body["floorPrices"] = [{"countryCode": "WW", "floorPrice": floor_usd}]

        await self._pace()
        client, owns = self._client()
        try:
            async def _op(sess: CachedSession | None) -> dict[str, Any]:
                tok = sess.token if sess else ""
                resp = await client.put(
                    f"{DT_API_BASE}/api/management/v1/placement",
                    headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                    json=body,
                )
                self._check_error(resp, context="update_placement")
                return dict(resp.json()) if resp.text else {"placementId": placement_id}

            return await self.ctx.auth.execute(
                platform="dt_exchange",
                account_id=self.ctx.account_id,
                tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
                operation=_op,
                mutating=True,
                refresh_fn=lambda: self._auth_bearer(client),
            )
        finally:
            if owns:
                await client.aclose()
