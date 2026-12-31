"""Pangle network adapter (L1 Browser permanently; L2 configurable per D4).

Highlights:
- L1 app creation always uses Playwright for Python (sub-account visibility guarantee).
- Zero JS bundle chunk-hash pinning (semantic DOM & intercepted API JSON only).
- Code `50007` returns `UncertainStateError` (async server check — never replay).
- L2 defaults to `"browser"` (`pangle_l2_mode`) and cleanly supports `"api"` once D4 live test passes.
- App Open explicitly accepts `render_type` in `{1, 2, 3}`.
"""

from __future__ import annotations

from typing import Any

from aumo.core.errors import (
    ExternalBlockerError,
    ExternalBlockerKind,
    UncertainStateError,
    ValidationBlockedError,
)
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

PANGLE_API_BASE = "https://open-api.pangleglobal.com"
_FORMAT_TO_PANGLE_SLOT: dict[AdFormat, int] = {
    AdFormat.NATIVE: 1,
    AdFormat.BANNER: 2,
    AdFormat.APP_OPEN: 3,
    AdFormat.REWARDED: 5,
    AdFormat.INTERSTITIAL: 6,
}


class PangleAdapter(BaseNetworkAdapter):
    """Pangle adapter supporting hybrid L1 Browser + configurable L2 channel."""

    capabilities = PlatformCapabilities(
        platform="pangle",
        role="network",
        auth_tier=AuthTier.TIER_3_HUMAN_GATE,
        supported_formats=[
            AdFormat.NATIVE,
            AdFormat.BANNER,
            AdFormat.APP_OPEN,
            AdFormat.REWARDED,
            AdFormat.INTERSTITIAL,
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
        l2_mode: str = "browser",
        browser_driver: BrowserDriver | None = None,
    ) -> None:
        super().__init__(ctx)
        if l2_mode not in ("browser", "api"):
            raise ValidationBlockedError(f"Invalid pangle_l2_mode: {l2_mode!r}")
        self.l2_mode = l2_mode
        self._browser: BrowserDriver = browser_driver or PlaywrightBrowserDriver()

    @staticmethod
    def filter_dedup_apps(apps: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Exclude only unnamed status=6 test apps with empty package and link."""
        kept: list[dict[str, Any]] = []
        for app in apps:
            if (
                int(app.get("status") or 0) == 6
                and not str(app.get("package_name") or "").strip()
                and not str(app.get("download_url") or "").strip()
            ):
                continue
            kept.append(app)
        return kept

    def _browser_storage_state(self) -> dict[str, Any] | None:
        raw = self.ctx.credentials.get("browser_session")
        return raw if isinstance(raw, dict) else None

    def _browser_credentials(self) -> dict[str, Any] | None:
        raw = self.ctx.credentials.get("login_password") or self.ctx.credentials.get("browser")
        return raw if isinstance(raw, dict) else None

    def _build_slot_params(self, req: PlacementCreateRequest) -> dict[str, Any]:
        slot_type = _FORMAT_TO_PANGLE_SLOT.get(req.ad_format)
        if slot_type is None:
            raise ValidationBlockedError(f"Unsupported Pangle format: {req.ad_format.value}")
        if req.ad_format == AdFormat.APP_OPEN and req.render_type not in (1, 2, 3):
            raise ValidationBlockedError(
                f"Invalid Pangle App Open render_type {req.render_type} (expected 1, 2, or 3)"
            )
        bidding_type = 1 if req.bidding else 0
        if bidding_type == 0 and req.floor_usd is not None:
            enforce_no_sub_dime_waterfall_floor(req.floor_usd, is_waterfall=True, label=req.name)

        params: dict[str, Any] = {
            "site_id": req.external_app_id,
            "package_name": req.package_name,
            "ad_slot_name": req.name,
            "ad_slot_type": slot_type,
            "bidding_type": bidding_type,
        }
        if req.ad_format == AdFormat.APP_OPEN:
            params["render_type"] = req.render_type
            params["orientation"] = int(req.extra.get("orientation", 1))
            params["accept_material_type"] = int(req.extra.get("accept_material_type", 3))
        if req.ad_format == AdFormat.INTERSTITIAL:
            params["orientation"] = int(req.extra.get("orientation", 1))
            params["accept_material_type"] = int(req.extra.get("accept_material_type", 3))
        if req.ad_format == AdFormat.NATIVE:
            params["render_type"] = 2
            params["ad_categories"] = list(req.extra.get("ad_categories") or [4])
        if req.ad_format == AdFormat.REWARDED:
            params.update(
                {
                    "orientation": int(req.extra.get("orientation", 1)),
                    "reward_name": "reward",
                    "reward_count": 1,
                    "reward_is_callback": 0,
                }
            )
        if req.ad_format == AdFormat.BANNER:
            params["ad_size"] = req.extra.get("ad_size", "640x100")
        if bidding_type == 0 and req.floor_usd is not None:
            params["cpm"] = req.floor_usd
            params["currency"] = "usd"
        return params

    async def create_app(self, req: AppCreateRequest) -> AppReceipt:
        """L1 app creation is permanently locked to Browser for sub-account visibility."""
        self._require_write("create_app")
        res = await self._browser.run_action(
            platform="pangle",
            action="create_app",
            params={
                "app_name": req.app_name,
                "download_url": req.store_url,
                "app_category_code": req.category,
                "status": 2,
                "coppa_value": 1 if req.coppa else 0,
            },
            storage_state=self._browser_storage_state(),
            credentials=self._browser_credentials(),
        )
        notify_session_refreshed(self.ctx.on_session_refreshed, res.storage_state)
        if res.error_code == "captcha_required":
            raise ExternalBlockerError(
                ExternalBlockerKind.PANGLE_CAPTCHA,
                "Pangle captcha/slider challenge required on login",
                platform="pangle",
                account_id=self.ctx.account_id,
            )
        if str(res.data.get("code")) == "50007" or res.error_code == "50007":
            raise UncertainStateError("Pangle returned 50007 (async check); reconcile only, never replay")
        if not res.ok:
            if res.error_code in ("browser_handler_not_bound", "session_expired"):
                raise ExternalBlockerError(
                    ExternalBlockerKind.BROWSER_MANUAL_REQUIRED,
                    res.error_message or "Pangle L1 requires manual browser login/app creation",
                    platform="pangle",
                    account_id=self.ctx.account_id,
                )
            raise ValidationBlockedError(res.error_message or "Pangle browser create_app failed")
        return AppReceipt(
            platform="pangle",
            package_name=req.package_name,
            external_app_id=str(res.data.get("site_id") or res.data.get("app_id") or ""),
            status="active",
        )

    async def create_placement(self, req: PlacementCreateRequest) -> PlacementReceipt:
        self._require_write("create_placement")
        params = self._build_slot_params(req)

        if self.l2_mode == "api":
            await self._pace()
            client, owns = self._client()
            try:
                resp = await client.post(
                    f"{PANGLE_API_BASE}/union/media/open_api/code/create",
                    json=params,
                    headers={"Authorization": str(self.ctx.credentials.get("api_key") or "")},
                )
                data = resp.json()
                code = str(data.get("code"))
                if code == "50007":
                    raise UncertainStateError("Pangle L2 API returned 50007; reconcile only")
                if code not in ("0", "200"):
                    raise ValidationBlockedError(f"Pangle L2 API error: code={code}")
                info = data.get("data") or {}
                return PlacementReceipt(
                    platform="pangle",
                    external_id=str(info.get("ad_slot_id") or ""),
                    name=req.name,
                    ad_format=req.ad_format,
                )
            finally:
                if owns:
                    await client.aclose()

        res = await self._browser.run_action(
            platform="pangle",
            action="create_placement",
            params=params,
            storage_state=self._browser_storage_state(),
            credentials=self._browser_credentials(),
        )
        notify_session_refreshed(self.ctx.on_session_refreshed, res.storage_state)
        if res.error_code == "captcha_required":
            raise ExternalBlockerError(
                ExternalBlockerKind.PANGLE_CAPTCHA,
                "Pangle captcha required during L2 placement create",
                platform="pangle",
                account_id=self.ctx.account_id,
            )
        if str(res.data.get("code")) == "50007" or res.error_code == "50007":
            raise UncertainStateError("Pangle returned 50007; reconcile only")
        if not res.ok:
            if res.error_code in ("browser_handler_not_bound", "session_expired"):
                raise ExternalBlockerError(
                    ExternalBlockerKind.BROWSER_MANUAL_REQUIRED,
                    res.error_message or "Pangle L2 requires manual browser login/placement creation",
                    platform="pangle",
                    account_id=self.ctx.account_id,
                )
            raise ValidationBlockedError(res.error_message or "Pangle browser create_placement failed")
        return PlacementReceipt(
            platform="pangle",
            external_id=str(res.data.get("ad_slot_id") or res.data.get("code_id") or ""),
            name=req.name,
            ad_format=req.ad_format,
            reused=bool(res.data.get("reused", False)),
        )

    async def create_placements_batch(self, reqs: list[PlacementCreateRequest]) -> list[PlacementReceipt]:
        """Create multiple Pangle slots in ONE Playwright `APIRequestContext` + `csrf_token`."""
        if not reqs:
            return []
        self._require_write("create_placement")
        items = [self._build_slot_params(req) for req in reqs]
        req_by_name = {req.name: req for req in reqs}

        if self.l2_mode == "api":
            created_receipts: list[PlacementReceipt] = []
            created_summary: list[dict[str, Any]] = []
            for idx, req in enumerate(reqs):
                try:
                    rcpt = await self.create_placement(req)
                except (UncertainStateError, ExternalBlockerError, ValidationBlockedError) as exc:
                    exc.details["created"] = created_summary
                    exc.details["failed_index"] = idx
                    exc.details["failed_name"] = req.name
                    raise
                created_receipts.append(rcpt)
                created_summary.append(
                    {
                        "name": rcpt.name,
                        "external_id": rcpt.external_id,
                        "ad_format": rcpt.ad_format.value,
                        "reused": rcpt.reused,
                    }
                )
            return created_receipts

        res = await self._browser.run_action(
            platform="pangle",
            action="create_placements_batch",
            params={"items": items},
            storage_state=self._browser_storage_state(),
            credentials=self._browser_credentials(),
        )
        notify_session_refreshed(self.ctx.on_session_refreshed, res.storage_state)

        raw_created = res.data.get("created") or res.data.get("results") or []
        created_summary = []
        if isinstance(raw_created, list):
            for idx, row in enumerate(raw_created):
                if not isinstance(row, dict):
                    continue
                name = str(row.get("name") or row.get("ad_slot_name") or (reqs[idx].name if idx < len(reqs) else ""))
                matched_req = req_by_name.get(name) or (reqs[idx] if idx < len(reqs) else None)
                created_summary.append(
                    {
                        "name": name,
                        "external_id": str(row.get("ad_slot_id") or row.get("external_id") or row.get("code_id") or ""),
                        "ad_format": matched_req.ad_format.value if matched_req is not None else "",
                        "reused": bool(row.get("reused", False)),
                    }
                )

        if not res.ok:
            err_details: dict[str, Any] = {
                "created": created_summary,
                "failed_index": res.data.get("failed_index", len(created_summary)),
                "failed_name": str(
                    res.data.get("failed_name")
                    or (reqs[len(created_summary)].name if len(created_summary) < len(reqs) else "")
                ),
            }
            if res.error_code == "captcha_required":
                raise ExternalBlockerError(
                    ExternalBlockerKind.PANGLE_CAPTCHA,
                    res.error_message or "Pangle captcha required during batch placement create",
                    platform="pangle",
                    account_id=self.ctx.account_id,
                    details=err_details,
                )
            if str(res.data.get("code")) == "50007" or res.error_code == "50007":
                raise UncertainStateError(
                    "Pangle returned 50007 during batch placement create; reconcile only",
                    details=err_details,
                )
            if res.error_code in ("browser_handler_not_bound", "session_expired"):
                raise ExternalBlockerError(
                    ExternalBlockerKind.BROWSER_MANUAL_REQUIRED,
                    res.error_message or "Pangle L2 batch requires manual browser login/placement creation",
                    platform="pangle",
                    account_id=self.ctx.account_id,
                    details=err_details,
                )
            raise ValidationBlockedError(
                res.error_message or "Pangle browser create_placements_batch failed",
                details=err_details,
            )

        receipts: list[PlacementReceipt] = []
        raw_results = res.data.get("results") or []
        for idx, req in enumerate(reqs):
            row = raw_results[idx] if isinstance(raw_results, list) and idx < len(raw_results) and isinstance(raw_results[idx], dict) else {}
            receipts.append(
                PlacementReceipt(
                    platform="pangle",
                    external_id=str(row.get("ad_slot_id") or row.get("external_id") or row.get("code_id") or ""),
                    name=req.name,
                    ad_format=req.ad_format,
                    reused=bool(row.get("reused", False)),
                )
            )
        return receipts
