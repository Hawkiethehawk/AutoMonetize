"""BidMachine network adapter (Placement Management API v1.0.0).

Built-in guards:
- Bare `Authorization: <token>` header (NO `Bearer ` prefix).
- Handles `auth 200` + resource `401` explicitly as `resource_unauthorized`.
- Run-scoped single placement list cache (prevents 500+ mid-body stream truncation).
- Rejects unsupported `app_open` format.
- Enforces numeric `source_id` (API) vs fixed Source UUID (MAX) separation.
"""

from __future__ import annotations

import time
from typing import Any

from aumo.auth.middleware import CachedSession
from aumo.core.errors import ExternalBlockerError, ExternalBlockerKind, ValidationBlockedError
from aumo.core.models import AdFormat, AuthTier
from aumo.platforms.base import (
    AdapterContext,
    BaseNetworkAdapter,
    PlacementCreateRequest,
    PlacementReceipt,
    PlatformCapabilities,
    enforce_no_sub_dime_waterfall_floor,
)

BIDMACHINE_API_BASE = "https://api-eu.bidmachine.io/api/v1"
_SUPPORTED_FORMATS = frozenset({AdFormat.INTERSTITIAL, AdFormat.REWARDED, AdFormat.BANNER, AdFormat.NATIVE})


class BidMachineAdapter(BaseNetworkAdapter):
    """BidMachine Placement Management API v1.0.0 adapter (no standalone App API)."""

    capabilities = PlatformCapabilities(
        platform="bidmachine",
        role="network",
        auth_tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
        supported_formats=[AdFormat.INTERSTITIAL, AdFormat.REWARDED, AdFormat.BANNER, AdFormat.NATIVE],
        supports_app_create=False,
        supports_app_update=False,
        supports_placement_delete=False,
        supports_placement_toggle=False,
        supports_waterfall_floors=True,
    )

    def __init__(self, ctx: AdapterContext, *, source_id: str, max_source_uuid: str = "") -> None:
        super().__init__(ctx)
        self.source_id = source_id
        self.max_source_uuid = max_source_uuid
        self._placement_cache: list[dict[str, Any]] | None = None

    async def _auth_token(self, client: Any) -> CachedSession:
        username = str(self.ctx.credentials.get("username") or "")
        password = str(self.ctx.credentials.get("password") or "")
        resp = await client.post(f"{BIDMACHINE_API_BASE}/auth", auth=(username, password))
        if resp.status_code != 200:
            raise ExternalBlockerError(
                ExternalBlockerKind.CREDENTIAL_INVALID,
                f"BidMachine auth failed (HTTP {resp.status_code})",
                platform="bidmachine",
                account_id=self.ctx.account_id,
            )
        token = str(resp.json().get("token") or "")
        return CachedSession(token=token, expires_at=time.monotonic() + 3600.0)

    @staticmethod
    def _bare_auth_header(token: str) -> dict[str, str]:
        # Critical: BidMachine expects raw token WITHOUT `Bearer ` prefix.
        clean = token.removeprefix("Bearer ").strip()
        return {"Authorization": clean, "Content-Type": "application/json"}

    async def list_placements(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        """Run-scoped cache preventing repeated 500+ list fetches & stream drops."""
        if self._placement_cache is not None and not force_refresh:
            return self._placement_cache
        await self._pace()
        client, owns = self._client()
        try:
            async def _op(sess: CachedSession | None) -> list[dict[str, Any]]:
                tok = sess.token if sess else ""
                resp = await client.get(
                    f"{BIDMACHINE_API_BASE}/publisher/sources/{self.source_id}/placements",
                    headers=self._bare_auth_header(tok),
                )
                if resp.status_code == 401:
                    raise ExternalBlockerError(
                        ExternalBlockerKind.CREDENTIAL_INVALID,
                        "BidMachine resource_unauthorized (auth succeeded but source GET returned 401)",
                        platform="bidmachine",
                        account_id=self.ctx.account_id,
                    )
                if resp.status_code >= 400:
                    raise ValidationBlockedError(f"BidMachine HTTP {resp.status_code}: {resp.text[:250]}")
                data = resp.json()
                return list(data) if isinstance(data, list) else list(data.get("placements") or [])

            items = await self.ctx.auth.execute(
                platform="bidmachine",
                account_id=self.ctx.account_id,
                tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
                operation=_op,
                refresh_fn=lambda: self._auth_token(client),
            )
            self._placement_cache = items
            return items
        finally:
            if owns:
                await client.aclose()

    async def create_placement(self, req: PlacementCreateRequest) -> PlacementReceipt:
        self._require_write("create_placement")
        if req.ad_format not in _SUPPORTED_FORMATS:
            raise ValidationBlockedError(f"BidMachine does not support format {req.ad_format.value!r}")
        if not req.bidding and req.floor_usd is not None:
            enforce_no_sub_dime_waterfall_floor(req.floor_usd, is_waterfall=True, label=req.name)

        body: dict[str, Any] = {
            "name": req.name,
            "platform": "android",
            "bundle": req.package_name,
            "adType": req.ad_format.value,
            "placementType": "bidding" if req.bidding else "waterfall",
            "hva": req.hva,
        }
        if req.floor_usd is not None:
            body["pricefloor"] = req.floor_usd

        await self._pace()
        client, owns = self._client()
        try:
            async def _op(sess: CachedSession | None) -> PlacementReceipt:
                tok = sess.token if sess else ""
                resp = await client.post(
                    f"{BIDMACHINE_API_BASE}/publisher/sources/{self.source_id}/placements",
                    headers=self._bare_auth_header(tok),
                    json=body,
                )
                if resp.status_code == 401:
                    raise ExternalBlockerError(
                        ExternalBlockerKind.CREDENTIAL_INVALID,
                        "BidMachine resource_unauthorized on placement create",
                        platform="bidmachine",
                        account_id=self.ctx.account_id,
                    )
                if resp.status_code >= 400:
                    raise ValidationBlockedError(f"BidMachine HTTP {resp.status_code}: {resp.text[:250]}")
                data = resp.json()
                return PlacementReceipt(
                    platform="bidmachine",
                    external_id=str(data.get("id") or ""),
                    name=req.name,
                    ad_format=req.ad_format,
                    extra={
                        "source_id": self.source_id,
                        "max_source_uuid": self.max_source_uuid,
                        "needs_floor_readback": req.floor_usd is not None and data.get("pricefloor") is None,
                    },
                )

            return await self.ctx.auth.execute(
                platform="bidmachine",
                account_id=self.ctx.account_id,
                tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
                operation=_op,
                mutating=True,
                refresh_fn=lambda: self._auth_token(client),
            )
        finally:
            if owns:
                await client.aclose()
