"""Liftoff (Vungle) network adapter (Publisher API v1.3 + GraphQL appopen).

Built-in guards:
- Category normalizer forces `"Games"` or `"Non-Gaming"` (prevents HTTP 406).
- 90s timeout on `POST /api/v1/applications`.
- Preserves up to 8 KiB HTTP 400 error body extracting missing `app-ads.txt` DIRECT line.
- 20-placement hard cap per app (counts BOTH active and inactive placements).
- Mutually exclusive `isHBParticipation` and `isFlatCPMEnabled`.
- `appopen` routes automatically to Browser GraphQL (`In-App Bidding` semantic switch;
  Okta MFA auto-triggers send-code and raises scoped `LIFTOFF_OKTA_OTP`).
- Reactivating an inactive placement forces `isHBParticipation=true`.
"""

from __future__ import annotations

import re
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
)
from aumo.platforms.browser_runtime import BrowserDriver, PlaywrightBrowserDriver

LIFTOFF_API_BASE = "https://publisher-api.vungle.com"
LIFTOFF_MAX_PLACEMENTS_PER_APP = 20
_APP_ADS_LINE_RE = re.compile(r"([a-z0-9.-]+\.[a-z]{2,},\s*[A-Za-z0-9_-]+,\s*DIRECT[^\r\n\"']*)", re.I)


def normalize_liftoff_category(raw_category: str) -> str:
    """Force Liftoff's strict `Games` / `Non-Gaming` category enum."""
    val = raw_category.strip().lower()
    if val in ("games", "game") or "game" in val or "puzzle" in val or "casual" in val or "arcade" in val:
        return "Games"
    return "Non-Gaming"


def extract_app_ads_missing_line(body_text: str) -> str:
    """Extract missing `app-ads.txt` DIRECT line from HTTP 400 response body (<= 8 KiB)."""
    clipped = body_text[:8192]
    m = _APP_ADS_LINE_RE.search(clipped)
    if m:
        return m.group(1).strip()
    return clipped.strip()


class LiftoffAdapter(BaseNetworkAdapter):
    """Liftoff Publisher Management API v1.3 + GraphQL appopen adapter."""

    capabilities = PlatformCapabilities(
        platform="liftoff",
        role="network",
        auth_tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
        supported_formats=[
            AdFormat.INTERSTITIAL,
            AdFormat.REWARDED,
            AdFormat.BANNER,
            AdFormat.MREC,
            AdFormat.NATIVE,
            AdFormat.APP_OPEN,  # via GraphQL Browser
        ],
        supports_app_create=True,
        supports_app_update=False,
        supports_placement_delete=False,
        supports_placement_toggle=True,
        supports_waterfall_floors=True,
    )

    def __init__(self, ctx: AdapterContext, *, browser_driver: BrowserDriver | None = None) -> None:
        super().__init__(ctx)
        self._browser: BrowserDriver = browser_driver or PlaywrightBrowserDriver()

    async def _refresh_jwt(self, client: Any) -> CachedSession:
        api_key = str(self.ctx.credentials.get("api_key") or self.ctx.credentials.get("x_api_key") or "")
        resp = await client.get(f"{LIFTOFF_API_BASE}/v2/auth", headers={"x-api-key": api_key})
        if resp.status_code != 200:
            raise ExternalBlockerError(
                ExternalBlockerKind.CREDENTIAL_INVALID,
                f"Liftoff JWT exchange failed (HTTP {resp.status_code})",
                platform="liftoff",
                account_id=self.ctx.account_id,
            )
        token = str(resp.json().get("token") or "")
        return CachedSession(token=token, expires_at=time.monotonic() + 3600.0)

    async def create_app(self, req: AppCreateRequest) -> AppReceipt:
        self._require_write("create_app")
        category = normalize_liftoff_category(req.category)
        body = {
            "platform": "android",
            "name": req.app_name,
            "isCoppa": req.coppa,
            "store": {
                "id": req.package_name,
                "category": category,
                "url": req.store_url,
            },
        }
        await self._pace()
        client, owns = self._client()
        try:
            async def _op(sess: CachedSession | None) -> AppReceipt:
                tok = sess.token if sess else ""
                resp = await client.post(
                    f"{LIFTOFF_API_BASE}/api/v1/applications",
                    headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                    json=body,
                    timeout=90.0,
                )
                if resp.status_code == 401:
                    raise SessionExpiredError("Liftoff JWT expired")
                if resp.status_code == 400:
                    evidence = extract_app_ads_missing_line(resp.text)
                    raise ExternalBlockerError(
                        ExternalBlockerKind.LIFTOFF_APP_ADS_TXT,
                        f"Liftoff rejected app (likely missing app-ads.txt): {evidence}",
                        platform="liftoff",
                        account_id=self.ctx.account_id,
                        details={"app_ads_evidence": evidence},
                    )
                if resp.status_code >= 400:
                    raise ValidationBlockedError(f"Liftoff HTTP {resp.status_code}: {resp.text[:300]}")
                data = resp.json()
                return AppReceipt(
                    platform="liftoff",
                    package_name=req.package_name,
                    external_app_id=str(data.get("id") or data.get("vungleAppId") or ""),
                )

            return await self.ctx.auth.execute(
                platform="liftoff",
                account_id=self.ctx.account_id,
                tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
                operation=_op,
                mutating=True,
                refresh_fn=lambda: self._refresh_jwt(client),
            )
        finally:
            if owns:
                await client.aclose()

    async def create_placement(
        self,
        req: PlacementCreateRequest,
        *,
        existing_total_placements: int = 0,
        flat_cpm_enabled: bool = False,
    ) -> PlacementReceipt:
        self._require_write("create_placement")
        if existing_total_placements >= LIFTOFF_MAX_PLACEMENTS_PER_APP:
            raise ExternalBlockerError(
                ExternalBlockerKind.PLATFORM_QUOTA_EXCEEDED,
                f"Liftoff 20-placement hard cap reached ({existing_total_placements}/{LIFTOFF_MAX_PLACEMENTS_PER_APP}); inactive slots still count",
                platform="liftoff",
                account_id=self.ctx.account_id,
            )
        if req.bidding and flat_cpm_enabled:
            raise ValidationBlockedError("Liftoff isHBParticipation and isFlatCPMEnabled are mutually exclusive")

        if req.ad_format == AdFormat.APP_OPEN:
            res = await self._browser.run_action(
                platform="liftoff",
                action="graphql_create_appopen",
                params={
                    "application_id": req.external_app_id,
                    "name": req.name,
                    "isHBParticipation": req.bidding,
                    "switch_label": "In-App Bidding",
                    "okta_auto_send_otp": True,
                },
                credentials=self.ctx.credentials.get("browser"),
            )
            if res.error_code == "MFA_REQUIRED":
                raise ExternalBlockerError(
                    ExternalBlockerKind.LIFTOFF_OKTA_OTP,
                    "Liftoff Okta MFA triggered (code auto-sent to email); provide 6-digit OTP once",
                    platform="liftoff",
                    account_id=self.ctx.account_id,
                )
            if not res.ok:
                raise ValidationBlockedError(res.error_message or "Liftoff appopen GraphQL failed")
            return PlacementReceipt(
                platform="liftoff",
                external_id=str(res.data.get("referenceID") or ""),
                name=req.name,
                ad_format=req.ad_format,
            )

        body: dict[str, Any] = {
            "application": req.external_app_id,
            "name": req.name,
            "type": req.ad_format.value,
            "isHBParticipation": req.bidding,
            "isFlatCPMEnabled": flat_cpm_enabled,
        }
        if req.ad_format == AdFormat.BANNER:
            body["adRefreshDuration"] = max(10, min(240, req.banner_refresh_rate or 30))
            body["isRefreshEnabled"] = True

        await self._pace()
        client, owns = self._client()
        try:
            async def _op(sess: CachedSession | None) -> PlacementReceipt:
                tok = sess.token if sess else ""
                resp = await client.post(
                    f"{LIFTOFF_API_BASE}/api/v1/placements",
                    headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                    json=body,
                )
                if resp.status_code == 401:
                    raise SessionExpiredError("Liftoff JWT expired")
                if resp.status_code >= 400:
                    raise ValidationBlockedError(f"Liftoff HTTP {resp.status_code}: {resp.text[:300]}")
                data = resp.json()
                return PlacementReceipt(
                    platform="liftoff",
                    external_id=str(data.get("referenceID") or ""),
                    external_secondary_id=str(data.get("id") or ""),
                    name=req.name,
                    ad_format=req.ad_format,
                )

            return await self.ctx.auth.execute(
                platform="liftoff",
                account_id=self.ctx.account_id,
                tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
                operation=_op,
                mutating=True,
                refresh_fn=lambda: self._refresh_jwt(client),
            )
        finally:
            if owns:
                await client.aclose()

    async def reactivate_bidding_placement(self, *, reference_id: str) -> dict[str, Any]:
        """Force `isHBParticipation=true` when reactivating a previously disabled placement."""
        self._require_write("reactivate_bidding_placement")
        res = await self._browser.run_action(
            platform="liftoff",
            action="graphql_update_placement",
            params={"referenceID": reference_id, "status": "Active", "isHBParticipation": True},
            credentials=self.ctx.credentials.get("browser"),
        )
        if not res.ok:
            raise ValidationBlockedError(res.error_message or "Liftoff reactivation failed")
        return {"referenceID": reference_id, "status": "Active", "isHBParticipation": True}
