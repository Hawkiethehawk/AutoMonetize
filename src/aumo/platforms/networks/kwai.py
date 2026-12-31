"""Kwai Network adapter (Browser-only `/rest/ssp/*`).

Built-in guards:
- Portrait `interstitial (knAdType=3)` and `rewarded (knAdType=2)` only.
- Strips `accessType` from `pos/add` payload (inherited from parent App).
- Rejects bidding, HVA, and floor price parameters (unsupported by platform).
- Exposes `publisher_id` (NOT `userId`) for TopOn binding metadata.
"""

from __future__ import annotations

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
from aumo.platforms.browser_runtime import BrowserDriver, PlaywrightBrowserDriver

_FORMAT_TO_KN_AD_TYPE: dict[AdFormat, int] = {
    AdFormat.REWARDED: 2,
    AdFormat.INTERSTITIAL: 3,
}


class KwaiAdapter(BaseNetworkAdapter):
    """Kwai Network Browser-only adapter."""

    capabilities = PlatformCapabilities(
        platform="kwai",
        role="network",
        auth_tier=AuthTier.TIER_2_BROWSER_SILENT_RELOGIN,
        supported_formats=[AdFormat.INTERSTITIAL, AdFormat.REWARDED],
        supports_app_create=True,
        supports_app_update=False,
        supports_placement_delete=False,
        supports_placement_toggle=False,
        supports_waterfall_floors=False,
    )

    def __init__(
        self,
        ctx: AdapterContext,
        *,
        publisher_id: str,
        browser_driver: BrowserDriver | None = None,
    ) -> None:
        super().__init__(ctx)
        self.publisher_id = publisher_id
        self._browser: BrowserDriver = browser_driver or PlaywrightBrowserDriver()

    async def create_app(self, req: AppCreateRequest) -> AppReceipt:
        self._require_write("create_app")
        res = await self._browser.run_action(
            platform="kwai",
            action="create_app",
            params={
                "appName": req.app_name,
                "osType": 1,
                "linkUrl": req.store_url,
                "bundleName": req.package_name,
                "iconLink": req.icon_url,
                "industry": req.category,
                "accessType": 2,
            },
            credentials=self.ctx.credentials.get("browser"),
        )
        if not res.ok:
            raise ValidationBlockedError(res.error_message or "Kwai create_app failed")
        return AppReceipt(
            platform="kwai",
            package_name=req.package_name,
            external_app_id=str(res.data.get("appId") or ""),
            extra={"publisher_id": self.publisher_id},
        )

    async def create_placement(self, req: PlacementCreateRequest) -> PlacementReceipt:
        self._require_write("create_placement")
        kn_type = _FORMAT_TO_KN_AD_TYPE.get(req.ad_format)
        if kn_type is None:
            raise ValidationBlockedError(
                f"Kwai supports portrait interstitial/rewarded only, got {req.ad_format.value!r}"
            )
        if req.floor_usd is not None or req.extra.get("hva"):
            raise ValidationBlockedError("Kwai backend does not support HVA or floor price fields")

        # Strict minimal body — never include `accessType`.
        params = {
            "appId": req.external_app_id,
            "posName": req.name,
            "knAdType": kn_type,
            "playDirect": 1,
        }
        res = await self._browser.run_action(
            platform="kwai",
            action="create_placement",
            params=params,
            credentials=self.ctx.credentials.get("browser"),
        )
        if not res.ok:
            raise ValidationBlockedError(res.error_message or "Kwai create_placement failed")
        return PlacementReceipt(
            platform="kwai",
            external_id=str(res.data.get("posId") or res.data.get("id") or ""),
            name=req.name,
            ad_format=req.ad_format,
            extra={"publisher_id": self.publisher_id},
        )
