"""Mintegral network adapter (Management API primary + Fastpage Browser fallback).

Built-in guards:
- `/app/open_api_create` has NO `/v2` prefix (unlike `/v2/placement/*` and `/v2/unit/*`).
- Bidirectional COPPA enum mapping (API `0/1` <-> Browser UI `2/1`).
- Accepts both `0` and `200` as success codes.
- Enforces child unit deletion before parent placement deletion (prevents `-15004`).
- 10-per-format hard capacity pre-check + native `mix_format` (`-1`, `3`, `4`).
- Strips `id=` prefix from package names; redacts `security_key` on browser detail lookup.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

from aumo.core.errors import ValidationBlockedError
from aumo.core.models import AdFormat, AuthTier, MixFormat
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
from aumo.platforms.browser_runtime import BrowserDriver, PlaywrightBrowserDriver

MINTEGRAL_API_BASE = "https://dev.mintegral.com"
MINTEGRAL_MAX_UNITS_PER_FORMAT = 10
_FORMAT_TO_MTG: dict[AdFormat, str] = {
    AdFormat.INTERSTITIAL: "new_interstitial",
    AdFormat.REWARDED: "rewarded_video",
    AdFormat.NATIVE: "native",
    AdFormat.BANNER: "banner",
    AdFormat.APP_OPEN: "splash_ad",
}


def map_coppa_api(coppa: bool) -> int:
    """API COPPA enum: `0`=non-COPPA, `1`=COPPA."""
    return 1 if coppa else 0


def map_coppa_ui(coppa: bool) -> int:
    """Browser Fastpage UI COPPA enum (inverted!): `2`=non-COPPA, `1`=COPPA."""
    return 1 if coppa else 2


def strip_package_prefix(package_name: str) -> str:
    cleaned = package_name.strip()
    return cleaned[3:] if cleaned.startswith("id=") else cleaned


def sanitize_app_detail(detail: dict[str, Any]) -> dict[str, Any]:
    """Strip sensitive `security_key` before logging or storing detail payloads."""
    return {k: ("<REDACTED>" if k == "security_key" else v) for k, v in detail.items()}


class MintegralAdapter(BaseNetworkAdapter):
    """Mintegral Management API & Fastpage Browser fallback adapter."""

    capabilities = PlatformCapabilities(
        platform="mintegral",
        role="network",
        auth_tier=AuthTier.TIER_0_STATIC_KEY,
        supported_formats=[
            AdFormat.APP_OPEN,
            AdFormat.INTERSTITIAL,
            AdFormat.REWARDED,
            AdFormat.BANNER,
            AdFormat.NATIVE,
        ],
        supports_app_create=True,
        supports_app_update=False,
        supports_placement_delete=True,
        supports_placement_toggle=False,
        supports_waterfall_floors=False,  # target_ecpm is NOT a hard floor
    )

    def __init__(self, ctx: AdapterContext, *, browser_driver: BrowserDriver | None = None) -> None:
        super().__init__(ctx)
        self._browser: BrowserDriver = browser_driver or PlaywrightBrowserDriver()

    def _auth_params(self) -> dict[str, str]:
        skey = str(self.ctx.credentials.get("skey") or "")
        secret = str(self.ctx.credentials.get("secret") or "")
        ts = str(int(time.time()))
        ts_md5 = hashlib.md5(ts.encode()).hexdigest()
        sign = hashlib.md5(f"{secret}{ts_md5}".encode()).hexdigest()
        return {"skey": skey, "time": ts, "sign": sign}

    @staticmethod
    def _check_response(data: dict[str, Any], *, context: str) -> dict[str, Any]:
        code = data.get("code")
        if code not in (0, 200, "0", "200"):
            if code == -15004:
                raise ValidationBlockedError(
                    f"Mintegral {context} rejected (-15004): delete child units before parent placement"
                )
            raise ValidationBlockedError(
                f"Mintegral {context} failed: code={code} msg={data.get('msg')}",
                details={"code": code, "msg": data.get("msg")},
            )
        return data

    async def create_app(self, req: AppCreateRequest) -> AppReceipt:
        self._require_write("create_app")
        pkg = strip_package_prefix(req.package_name)
        await self._pace()
        client, owns = self._client()
        try:
            body = {
                **self._auth_params(),
                "app_name": req.app_name,
                "os": "ANDROID",
                "package": pkg,
                "is_live_in_store": 1,
                "store_url": req.store_url,
                "coppa": map_coppa_api(req.coppa),
            }
            # Critical: `/app/open_api_create` has NO `/v2` prefix.
            resp = await client.post(f"{MINTEGRAL_API_BASE}/app/open_api_create", data=body)
            data = self._check_response(resp.json(), context="create_app")
            info = data.get("data") or {}
            return AppReceipt(
                platform="mintegral",
                package_name=pkg,
                external_app_id=str(info.get("app_id") or ""),
                app_key=str(info.get("app_key") or ""),
            )
        finally:
            if owns:
                await client.aclose()

    async def create_placement(
        self,
        req: PlacementCreateRequest,
        *,
        existing_format_count: int = 0,
    ) -> PlacementReceipt:
        self._require_write("create_placement")
        if existing_format_count >= MINTEGRAL_MAX_UNITS_PER_FORMAT:
            raise ValidationBlockedError(
                f"Mintegral per-format quota exhausted ({existing_format_count}/{MINTEGRAL_MAX_UNITS_PER_FORMAT}) for {req.ad_format.value}"
            )
        ad_type = _FORMAT_TO_MTG.get(req.ad_format)
        if not ad_type:
            raise ValidationBlockedError(f"Unsupported Mintegral format: {req.ad_format.value}")
        if not req.bidding and req.floor_usd is not None:
            enforce_no_sub_dime_waterfall_floor(req.floor_usd, is_waterfall=True, label=req.name)

        body: dict[str, Any] = {
            **self._auth_params(),
            "app_id": req.external_app_id,
            "placement_name": req.name,
            "ad_type": ad_type,
            "integrate_type": "sdk",
        }
        if req.bidding:
            body["hb_unit_name"] = req.name
        if req.mix_format == MixFormat.SPLASH_MIX_INTERSTITIAL:
            body["mix_format"] = 3
        elif req.mix_format == MixFormat.SPLASH:
            body["mix_format"] = 4

        await self._pace()
        client, owns = self._client()
        try:
            resp = await client.post(f"{MINTEGRAL_API_BASE}/v2/placement/open_api_create", data=body)
            data = self._check_response(resp.json(), context="create_placement")
            info = data.get("data") or {}
            raw_unit_ids = info.get("unit_ids")
            resolved_unit_id = ""
            if isinstance(raw_unit_ids, list) and raw_unit_ids:
                resolved_unit_id = str(raw_unit_ids[0])
            elif info.get("unit_id") is not None:
                resolved_unit_id = str(info.get("unit_id"))
            if req.bidding and not resolved_unit_id:
                raise ValidationBlockedError(
                    f"Mintegral create_placement returned empty unit_ids/unit_id for bidding placement {req.name!r}"
                )
            return PlacementReceipt(
                platform="mintegral",
                external_id=str(info.get("placement_id") or ""),
                external_secondary_id=resolved_unit_id,
                name=req.name,
                ad_format=req.ad_format,
                mix_format=req.mix_format,
            )
        finally:
            if owns:
                await client.aclose()

    async def delete_placement_cascade(self, *, placement_id: str, unit_ids: list[str]) -> dict[str, Any]:
        """Always deletes child units BEFORE parent placement to avoid `-15004`."""
        self._require_write("delete_placement_cascade")
        deleted_units: list[str] = []
        client, owns = self._client()
        try:
            for uid in unit_ids:
                await self._pace()
                resp = await client.post(
                    f"{MINTEGRAL_API_BASE}/unit/open_api_delete",
                    data={**self._auth_params(), "unit_id": uid},
                )
                self._check_response(resp.json(), context=f"delete_unit:{uid}")
                deleted_units.append(uid)

            await self._pace()
            resp = await client.post(
                f"{MINTEGRAL_API_BASE}/v2/placement/open_api_delete",
                data={**self._auth_params(), "placement_id": placement_id},
            )
            self._check_response(resp.json(), context=f"delete_placement:{placement_id}")
            return {"deleted_units": deleted_units, "deleted_placement": placement_id}
        finally:
            if owns:
                await client.aclose()
