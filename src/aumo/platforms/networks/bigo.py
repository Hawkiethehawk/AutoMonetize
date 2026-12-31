"""BIGO Ads network adapter (L1 Browser ONLY; L2 Inventory API).

Built-in guards:
- Permanently hard-bans L1 `/open/app/add` API (sub-account invisible & global bundle lock).
- L1 requires non-empty `domain` (scraped from Google Play website, not privacy URL).
- App `status=1` (under review) raises scoped `BIGO_APP_REVIEW` blocker (exit 10).
- L2 API enforces strict SHA-1 auth, QPS=1 pacing, integer US cents `reservePrice`
  (waterfall only + sub-dime ban), Native mandatory `adSpecification=[1,2]` + `videoAutoReplay=2`.
"""

from __future__ import annotations

import hashlib
import time
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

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
from aumo.platforms.browser_runtime import (
    BrowserDriver,
    PlaywrightBrowserDriver,
    notify_session_refreshed,
)

BIGO_API_BASE = "https://www.bigossp.com"
_FORMAT_TO_BIGO: dict[AdFormat, int] = {
    AdFormat.NATIVE: 1,
    AdFormat.BANNER: 2,
    AdFormat.INTERSTITIAL: 3,
    AdFormat.REWARDED: 4,
    AdFormat.APP_OPEN: 12,
}


class BigoAdapter(BaseNetworkAdapter):
    """BIGO Ads adapter enforcing Browser-only L1 and API L2."""

    capabilities = PlatformCapabilities(
        platform="bigo",
        role="network",
        auth_tier=AuthTier.TIER_2_BROWSER_SILENT_RELOGIN,
        supported_formats=[
            AdFormat.NATIVE,
            AdFormat.BANNER,
            AdFormat.INTERSTITIAL,
            AdFormat.REWARDED,
            AdFormat.APP_OPEN,
        ],
        supports_app_create=True,
        supports_app_update=False,
        supports_placement_delete=False,
        supports_placement_toggle=False,
        supports_waterfall_floors=True,
    )

    def __init__(
        self,
        ctx: AdapterContext,
        *,
        browser_driver: BrowserDriver | None = None,
        allow_api_app_create: bool = False,
    ) -> None:
        super().__init__(ctx)
        self._browser: BrowserDriver = browser_driver or PlaywrightBrowserDriver()
        self._allow_api_app_create = allow_api_app_create

    def _slot_api_headers(self) -> dict[str, str]:
        dev_id = str(self.ctx.credentials.get("developer_id") or "")
        token = str(self.ctx.credentials.get("token") or "")
        ts_ms = str(int(time.time() * 1000))
        sig = hashlib.sha1(f"{dev_id}-{ts_ms}-{token}".encode()).hexdigest()
        return {
            "X-BIGO-DeveloperId": dev_id,
            "X-BIGO-Sign": f"{sig}.{ts_ms}",
            "Content-Type": "application/json",
        }

    def _browser_storage_state(self) -> dict[str, Any] | None:
        raw = self.ctx.credentials.get("browser_session")
        return raw if isinstance(raw, dict) else None

    def _browser_credentials(self) -> dict[str, Any] | None:
        raw = self.ctx.credentials.get("login_password") or self.ctx.credentials.get("browser")
        return raw if isinstance(raw, dict) else None

    async def create_app(self, req: AppCreateRequest, *, via_api: bool = False) -> AppReceipt:
        self._require_write("create_app")
        if via_api or self._allow_api_app_create:
            raise ValidationBlockedError(
                "BIGO /open/app/add API is permanently banned: apps become invisible to sub-accounts"
            )
        if not req.domain.strip():
            raise ValidationBlockedError("BIGO L1 create_app requires developer website domain")

        res = await self._browser.run_action(
            platform="bigo",
            action="create_app_gp_import",
            params={
                "name": req.app_name,
                "mediaType": 1,
                "platform": 1,
                "pkgName": req.package_name,
                "appStore": "1",
                "domain": req.domain.strip().lower(),
                "mediationPlatform": req.mediation_platforms,
                "category": req.category,
                "coppaOption": 1 if req.coppa else 2,
                "screenDirection": 1 if req.screen_orientation == 2 else 0,
            },
            storage_state=self._browser_storage_state(),
            credentials=self._browser_credentials(),
        )
        notify_session_refreshed(self.ctx.on_session_refreshed, res.storage_state)
        if not res.ok:
            if res.error_code in ("browser_handler_not_bound", "session_expired", "captcha_required"):
                raise ExternalBlockerError(
                    ExternalBlockerKind.BROWSER_MANUAL_REQUIRED,
                    res.error_message or "BIGO L1 requires manual browser login/GP import",
                    platform="bigo",
                    account_id=self.ctx.account_id,
                )
            raise ValidationBlockedError(res.error_message or "BIGO browser create_app failed")
        raw_status = str(res.data.get("status") or "1")
        return AppReceipt(
            platform="bigo",
            package_name=req.package_name,
            external_app_id=str(res.data.get("appCode") or res.data.get("app_id") or ""),
            status="pending_review" if raw_status == "1" else "active",
            raw_status=raw_status,
        )

    async def create_placement(
        self,
        req: PlacementCreateRequest,
        *,
        app_status: str = "2",
    ) -> PlacementReceipt:
        self._require_write("create_placement")
        if str(app_status) == "1":
            raise ExternalBlockerError(
                ExternalBlockerKind.BIGO_APP_REVIEW,
                f"BIGO app {req.external_app_id} is under review (status=1); resume after approval",
                platform="bigo",
                account_id=self.ctx.account_id,
                details={"app_id": req.external_app_id},
            )
        ad_type = _FORMAT_TO_BIGO.get(req.ad_format)
        if ad_type is None:
            raise ValidationBlockedError(f"Unsupported BIGO format: {req.ad_format.value}")

        auction_type = 3 if req.bidding else 1
        body: dict[str, Any] = {
            "appCode": req.external_app_id,
            "name": req.name,
            "adType": ad_type,
            "auctionType": auction_type,
        }
        if ad_type == 1:  # Native mandatory parameters (prevents generic `rejected`).
            body["adSpecification"] = [1, 2]
            body["videoAutoReplay"] = 2
            body["musicSwitch"] = 1
        elif ad_type in (3, 4):  # Interstitial / Rewarded
            body["musicSwitch"] = 1
        elif ad_type == 12:  # Splash 5 required fields
            body.setdefault("splashDuration", 5)
            body.setdefault("skipSwitch", 1)
            body.setdefault("skipDelay", 0)
            body.setdefault("countdownSwitch", 1)
            body.setdefault("logoSwitch", 0)

        if auction_type == 1 and req.floor_usd is not None:
            enforce_no_sub_dime_waterfall_floor(req.floor_usd, is_waterfall=True, label=req.name)
            cents = int((Decimal(str(req.floor_usd)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            body["reservePrice"] = cents
        elif auction_type in (2, 3) and req.floor_usd is not None:
            raise ValidationBlockedError("BIGO Bidding slots must not specify reservePrice")

        await self._pace()
        client, owns = self._client()
        try:
            resp = await client.post(
                f"{BIGO_API_BASE}/open/slot/add",
                headers=self._slot_api_headers(),
                json=body,
            )
            data = resp.json()
            code = str(data.get("code") or "")
            status_val = data.get("status")
            msg = str(data.get("msg") or "")
            if code == "105" and "audit" in msg.lower():
                raise ExternalBlockerError(
                    ExternalBlockerKind.BIGO_APP_REVIEW,
                    f"BIGO app {req.external_app_id} is under review ({msg}); resume after approval",
                    platform="bigo",
                    account_id=self.ctx.account_id,
                    details={"app_id": req.external_app_id, "code": code, "msg": msg},
                )
            if (status_val is not None and status_val != 0) or data.get("code") not in (
                0,
                200,
                "0",
                "200",
                100,
                "100",
            ):
                raise ValidationBlockedError(f"BIGO slot/add error: {data}")
            raw_info = data.get("result")
            if not isinstance(raw_info, dict):
                raw_info = data.get("data")
            info = raw_info if isinstance(raw_info, dict) else {}
            slot_code = str(info.get("slotCode") or info.get("slot_id") or "").strip()
            if not slot_code:
                raise ValidationBlockedError(f"BIGO slot/add returned empty slotCode: {data}")
            return PlacementReceipt(
                platform="bigo",
                external_id=slot_code,
                name=req.name,
                ad_format=req.ad_format,
            )
        finally:
            if owns:
                await client.aclose()

    async def list_slots(self, app_code: str, *, page_size: int = 100) -> list[dict[str, Any]]:
        """Read-only paginated fetch of BIGO Inventory API slots for an approved app."""
        client, owns = self._client()
        slots: list[dict[str, Any]] = []
        page_no = 1
        try:
            while True:
                await self._pace()
                resp = await client.post(
                    f"{BIGO_API_BASE}/open/slot/list",
                    headers=self._slot_api_headers(),
                    json={"appCode": str(app_code), "pageNo": page_no, "pageSize": page_size},
                )
                data = resp.json()
                status_val = data.get("status")
                if (status_val is not None and status_val != 0) or data.get("code") not in (
                    0,
                    200,
                    "0",
                    "200",
                    100,
                    "100",
                ):
                    raise ValidationBlockedError(f"BIGO slot/list error: {data}")
                raw_info = data.get("result")
                if not isinstance(raw_info, dict):
                    raw_info = data.get("data")
                info = raw_info if isinstance(raw_info, dict) else {}
                batch = info.get("list")
                if not isinstance(batch, list) or not batch:
                    break
                slots.extend(item for item in batch if isinstance(item, dict))
                total = info.get("total")
                if len(batch) < page_size or (isinstance(total, int) and len(slots) >= total):
                    break
                page_no += 1
            return slots
        finally:
            if owns:
                await client.aclose()
