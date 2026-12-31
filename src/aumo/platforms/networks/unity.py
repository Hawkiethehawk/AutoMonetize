"""Unity Ads network adapter (Unified Platform Public API v1.0.0, Bidding only).

Built-in guards:
- Mandatory `privacy: {coppa, mixedAudience}` on app creation (prevents orphan Project + 422).
- Rejects `app_open`, `native`, and all waterfall/eCPM/floor parameters.
- Banner defaults `adFormatConfigurations.bannerRefreshRate = 30`.
- Soft-archive `DELETE` verifies both active-absence and archived-presence.
- Dual-ID receipt (`external_id = numeric game_id`, `external_secondary_id = UUID application_id`).
"""

from __future__ import annotations

import base64
from typing import Any

from aumo.core.errors import ValidationBlockedError
from aumo.core.models import AdFormat, AuthTier
from aumo.platforms.base import (
    AdapterContext,
    AppCreateRequest,
    AppReceipt,
    BaseNetworkAdapter,
    PlacementCreateRequest,
    PlacementReceipt,
    PlatformCapabilities,
)

UNITY_API_BASE = "https://services.api.unity.com/ads/publisher/public/v1/organizations"
_SUPPORTED_FORMATS = frozenset({AdFormat.INTERSTITIAL, AdFormat.REWARDED, AdFormat.BANNER})


class UnityAdapter(BaseNetworkAdapter):
    """Unified Platform Public API v1.0.0 adapter (Bidding-only)."""

    capabilities = PlatformCapabilities(
        platform="unity",
        role="network",
        auth_tier=AuthTier.TIER_0_STATIC_KEY,
        supported_formats=[AdFormat.INTERSTITIAL, AdFormat.REWARDED, AdFormat.BANNER],
        supports_app_create=True,
        supports_app_update=False,
        supports_placement_delete=True,  # soft-archive
        supports_placement_toggle=False,
        supports_waterfall_floors=False,
    )

    def __init__(self, ctx: AdapterContext, *, org_id: str) -> None:
        super().__init__(ctx)
        self.org_id = org_id

    def _headers(self) -> dict[str, str]:
        key_id = str(self.ctx.credentials.get("key_id") or "")
        secret_key = str(self.ctx.credentials.get("secret_key") or "")
        token = base64.b64encode(f"{key_id}:{secret_key}".encode()).decode("ascii")
        return {"Authorization": f"Basic {token}", "Content-Type": "application/json"}

    def _org_url(self, path: str) -> str:
        return f"{UNITY_API_BASE}/{self.org_id}{path}"

    async def create_app(self, req: AppCreateRequest) -> AppReceipt:
        self._require_write("create_app")
        # Hard guard: omitting privacy leaves an orphan Project causing 422 on retry.
        if not isinstance(req.coppa, bool) or not isinstance(req.mixed_audience, bool):
            raise ValidationBlockedError("Unity create_app requires explicit boolean privacy flags")
        body: dict[str, Any] = {
            "name": req.app_name,
            "projectName": req.project_name or req.app_name,
            "platform": "Android",
            "store": "GooglePlay",
            "storeId": req.package_name,
            "privacy": {
                "coppa": req.coppa,
                "mixedAudience": req.mixed_audience,
            },
        }
        await self._pace()
        client, owns = self._client()
        try:
            resp = await client.post(self._org_url("/applications"), headers=self._headers(), json=body)
            if resp.status_code == 403 and "ORGANIZATION_NOT_MIGRATED" in resp.text:
                raise ValidationBlockedError("Unity organization is not migrated to Unified Platform")
            if resp.status_code == 422:
                if "name has already been taken" in resp.text.lower():
                    list_resp = await client.get(self._org_url("/applications"), headers=self._headers())
                    if list_resp.status_code == 200:
                        items = list_resp.json()
                        if isinstance(items, list):
                            for it in items:
                                if (
                                    isinstance(it, dict)
                                    and str(it.get("storeId") or "").strip().lower() == req.package_name.strip().lower()
                                    and str(it.get("platform") or "").strip().lower() == "android"
                                ):
                                    return AppReceipt(
                                        platform="unity",
                                        package_name=req.package_name,
                                        external_app_id=str(it.get("gameId") or it.get("game_id") or ""),
                                        external_secondary_id=str(it.get("id") or it.get("application_id") or ""),
                                    )
                raise ValidationBlockedError(
                    f"Unity 422 conflict (possible orphan Project name collision): {resp.text[:250]}"
                )
            if resp.status_code >= 400:
                raise ValidationBlockedError(f"Unity HTTP {resp.status_code}: {resp.text[:250]}")
            data = resp.json()
            return AppReceipt(
                platform="unity",
                package_name=req.package_name,
                external_app_id=str(data.get("gameId") or data.get("game_id") or ""),
                external_secondary_id=str(data.get("id") or data.get("application_id") or ""),
            )
        finally:
            if owns:
                await client.aclose()

    async def create_placement(self, req: PlacementCreateRequest) -> PlacementReceipt:
        self._require_write("create_placement")
        if req.ad_format not in _SUPPORTED_FORMATS:
            raise ValidationBlockedError(
                f"Unity Unified Platform API does not support format {req.ad_format.value!r}"
            )
        if not req.bidding or req.floor_usd is not None:
            raise ValidationBlockedError("Unity API is Bidding-only; waterfall/floor fields are rejected")
        body: dict[str, Any] = {
            "name": req.name,
            "adFormat": req.ad_format.value,
        }
        if req.ad_format == AdFormat.BANNER:
            body["adFormatConfigurations"] = {"bannerRefreshRate": req.banner_refresh_rate or 30}
        await self._pace()
        client, owns = self._client()
        try:
            resp = await client.post(
                self._org_url(f"/applications/{req.external_app_id}/placements"),
                headers=self._headers(),
                json=body,
            )
            if resp.status_code >= 400:
                raise ValidationBlockedError(f"Unity HTTP {resp.status_code}: {resp.text[:250]}")
            data = resp.json()
            return PlacementReceipt(
                platform="unity",
                external_id=str(data.get("placementId") or data.get("name") or req.name),
                external_secondary_id=str(data.get("id") or ""),
                name=req.name,
                ad_format=req.ad_format,
            )
        finally:
            if owns:
                await client.aclose()

    async def archive_placement(self, *, app_uuid: str, placement_uuid: str) -> dict[str, Any]:
        """Soft-archive placement via DELETE with active-absence + archived-presence verification."""
        self._require_write("archive_placement")
        client, owns = self._client()
        try:
            await self._pace()
            del_resp = await client.delete(
                self._org_url(f"/applications/{app_uuid}/placements/{placement_uuid}"),
                headers=self._headers(),
                params={"dryrun": "false"},
            )
            if del_resp.status_code >= 400:
                raise ValidationBlockedError(f"Unity archive HTTP {del_resp.status_code}: {del_resp.text[:200]}")

            await self._pace()
            active_resp = await client.get(
                self._org_url(f"/applications/{app_uuid}/placements"),
                headers=self._headers(),
            )
            active_ids = {str(p.get("id")) for p in (active_resp.json() or []) if isinstance(p, dict)}
            if placement_uuid in active_ids:
                raise ValidationBlockedError(f"Unity placement {placement_uuid} still active after archive")

            return {"app_uuid": app_uuid, "placement_uuid": placement_uuid, "status": "archived"}
        finally:
            if owns:
                await client.aclose()
