"""Built-in AdMob aggregator adapter (official OAuth REST API v1/v1beta/v1alpha).

Replaces external legacy AdMob executor subprocess bridging.
Zero browser automation paths exist in this module.
"""

from __future__ import annotations

from typing import Any

from aumo.core.errors import ExternalBlockerError, ExternalBlockerKind, ValidationBlockedError
from aumo.core.models import AdFormat, AuthTier
from aumo.platforms.admob_common import (
    ADMOB_API_BASE,
    GOOGLE_BIDDING_API_FORMATS,
    classify_admob_http_error,
    enforce_ascending_waterfall_floors,
    enforce_publisher_consistency,
    refresh_oauth_token,
    usd_to_micros,
    validate_publisher_id,
)
from aumo.platforms.base import (
    AdapterContext,
    AppCreateRequest,
    AppReceipt,
    BaseAggregatorAdapter,
    MediationGroupPatchRequest,
    PlacementCreateRequest,
    PlacementReceipt,
    PlatformCapabilities,
)

_FORMAT_TO_ADMOB: dict[AdFormat, str] = {
    AdFormat.APP_OPEN: "APP_OPEN",
    AdFormat.BANNER: "BANNER",
    AdFormat.INTERSTITIAL: "INTERSTITIAL",
    AdFormat.NATIVE: "NATIVE",
    AdFormat.REWARDED: "REWARDED",
}


class AdMobAdapter(BaseAggregatorAdapter):
    """Official Google AdMob REST API adapter (zero browser code paths)."""

    capabilities = PlatformCapabilities(
        platform="admob",
        role="both",
        auth_tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
        supported_formats=[
            AdFormat.APP_OPEN,
            AdFormat.BANNER,
            AdFormat.INTERSTITIAL,
            AdFormat.NATIVE,
            AdFormat.REWARDED,
        ],
        supports_app_create=True,
        supports_app_update=False,
        supports_placement_delete=True,
        supports_placement_toggle=False,
        supports_waterfall_floors=True,
    )

    def __init__(
        self,
        ctx: AdapterContext,
        *,
        publisher_id: str,
        enable_v1alpha_google_bidding: bool = False,
        disabled_packages: frozenset[str] = frozenset(),
    ) -> None:
        super().__init__(ctx)
        self.publisher_id = validate_publisher_id(publisher_id)
        self.enable_v1alpha_google_bidding = enable_v1alpha_google_bidding
        self.disabled_packages = disabled_packages
        self._adapter_matrix_cache: dict[str, Any] | None = None

    async def _request(
        self,
        method: str,
        path: str,
        *,
        context: str,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        mutating: bool = False,
    ) -> dict[str, Any]:
        await self._pace()
        client, owns = self._client()
        try:
            async def _refresh() -> Any:
                return await refresh_oauth_token(client, self.ctx.credentials)

            async def _op(sess: Any) -> dict[str, Any]:
                token = sess.token if sess else ""
                resp = await client.request(
                    method,
                    f"{ADMOB_API_BASE}{path}",
                    headers={"Authorization": f"Bearer {token}"},
                    json=json_body,
                    params=params,
                )
                if resp.status_code >= 400:
                    raise classify_admob_http_error(resp, publisher_id=self.publisher_id, context=context)
                return dict(resp.json()) if resp.text else {}

            return await self.ctx.auth.execute(
                platform="admob",
                account_id=self.ctx.account_id,
                tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
                operation=_op,
                mutating=mutating,
                refresh_fn=_refresh,
            )
        finally:
            if owns:
                await client.aclose()

    async def verify_account(self) -> dict[str, Any]:
        return await self._request("GET", "/v1/accounts", context="verify_account")

    async def sync_adapter_matrix(self, *, force: bool = False) -> dict[str, Any]:
        """Dynamically fetch and cache adSources + adapters for this publisher."""
        if self._adapter_matrix_cache is not None and not force:
            return self._adapter_matrix_cache
        sources_resp = await self._request(
            "GET",
            f"/v1beta/accounts/{self.publisher_id}/adSources",
            context="list_ad_sources",
        )
        matrix: dict[str, Any] = {"publisher_id": self.publisher_id, "ad_sources": {}}
        for src in sources_resp.get("adSources") or []:
            src_id = str(src.get("adSourceId") or "")
            if not src_id:
                continue
            adapters_resp = await self._request(
                "GET",
                f"/v1beta/accounts/{self.publisher_id}/adSources/{src_id}/adapters",
                context=f"list_adapters:{src_id}",
            )
            matrix["ad_sources"][src_id] = {
                "title": src.get("title", ""),
                "adapters": adapters_resp.get("adapters") or [],
            }
        self._adapter_matrix_cache = matrix
        return matrix

    # ---------------- L1: Apps ----------------

    async def list_apps(self) -> list[dict[str, Any]]:
        data = await self._request(
            "GET",
            f"/v1beta/accounts/{self.publisher_id}/apps",
            context="list_apps",
        )
        return list(data.get("apps") or [])

    async def create_app(self, req: AppCreateRequest) -> AppReceipt:
        self._require_write("create_app")
        if req.package_name in self.disabled_packages:
            raise ValidationBlockedError(f"Package {req.package_name!r} is disabled for AdMob")
        body: dict[str, Any] = {
            "platform": "ANDROID",
            "linkedAppInfo": {
                "appStoreId": req.package_name,
                "androidAppStores": ["GOOGLE_PLAY_APP_STORE"],
            },
        }
        if req.app_name:
            body["manualAppInfo"] = {"displayName": req.app_name[:80]}
        data = await self._request(
            "POST",
            f"/v1beta/accounts/{self.publisher_id}/apps",
            context="create_app",
            json_body=body,
            mutating=True,
        )
        app_id = str(data.get("appId") or "")
        return AppReceipt(
            platform="admob",
            package_name=req.package_name,
            external_app_id=app_id,
            status="created",
            raw_status=str(data.get("appApprovalState") or "IN_REVIEW"),
            extra={"store_link_irreversible": True},
        )

    # ---------------- L2: Ad Units ----------------

    async def create_standard_unit(self, req: PlacementCreateRequest) -> PlacementReceipt:
        self._require_write("create_standard_unit")
        if req.floor_usd is not None:
            raise ValidationBlockedError(
                "AdMob standard adUnits API does not support minimum eCPM floors; use waterfall units"
            )
        admob_fmt = _FORMAT_TO_ADMOB.get(req.ad_format)
        if not admob_fmt:
            raise ValidationBlockedError(f"Unsupported AdMob format: {req.ad_format.value}")
        body = {
            "appId": req.external_app_id,
            "displayName": req.name,
            "format": admob_fmt,
        }
        data = await self._request(
            "POST",
            f"/v1beta/accounts/{self.publisher_id}/adUnits",
            context="create_standard_unit",
            json_body=body,
            mutating=True,
        )
        return PlacementReceipt(
            platform="admob",
            external_id=str(data.get("adUnitId") or ""),
            name=req.name,
            ad_format=req.ad_format,
        )

    async def batch_delete_units(self, ad_unit_ids: list[str]) -> dict[str, Any]:
        self._require_write("batch_delete_units")
        if len(ad_unit_ids) > 500:
            raise ValidationBlockedError("AdMob batchDelete supports at most 500 units per call")
        return await self._request(
            "POST",
            f"/v1alpha/accounts/{self.publisher_id}/adUnits:batchDelete",
            context="batch_delete_units",
            json_body={"names": [f"accounts/{self.publisher_id}/adUnits/{uid}" for uid in ad_unit_ids]},
            mutating=True,
        )

    async def batch_create_waterfall_units(
        self,
        *,
        app_id: str,
        primary_ad_unit_id: str,
        ad_format: AdFormat,
        tiers_usd: list[float],
        name_prefix: str,
    ) -> list[PlacementReceipt]:
        self._require_write("batch_create_waterfall_units")
        enforce_publisher_consistency(app_id, [primary_ad_unit_id])
        enforce_ascending_waterfall_floors(tiers_usd)
        admob_fmt = _FORMAT_TO_ADMOB.get(ad_format)
        if not admob_fmt:
            raise ValidationBlockedError(f"Unsupported AdMob waterfall format: {ad_format.value}")
        requests_body = [
            {
                "parent": f"accounts/{self.publisher_id}",
                "adMobNetworkWaterfallAdUnit": {
                    "appId": app_id,
                    "displayName": f"{name_prefix}_{int(floor) if float(floor).is_integer() else floor}",
                    "format": admob_fmt,
                    "mappingSetting": {"primaryAdUnitId": primary_ad_unit_id},
                    "cpmFloorSettings": {"globalFloorMicros": usd_to_micros(floor)},
                },
            }
            for floor in tiers_usd
        ]
        data = await self._request(
            "POST",
            f"/v1alpha/accounts/{self.publisher_id}/adMobNetworkWaterfallAdUnits:batchCreate",
            context="batch_create_waterfall_units",
            json_body={"requests": requests_body},
            mutating=True,
        )
        out: list[PlacementReceipt] = []
        for idx, item in enumerate(data.get("adMobNetworkWaterfallAdUnits") or []):
            out.append(
                PlacementReceipt(
                    platform="admob",
                    external_id=str(item.get("adUnitId") or ""),
                    name=str(item.get("displayName") or f"{name_prefix}_{tiers_usd[idx]}"),
                    ad_format=ad_format,
                    extra={"floor_usd": tiers_usd[idx]},
                )
            )
        return out

    async def batch_create_google_bidding_units(
        self,
        *,
        app_id: str,
        units: list[PlacementCreateRequest],
    ) -> list[PlacementReceipt]:
        """Creates Google Bidding units via v1alpha when enabled; else raises manual paste-in blocker."""
        if not self.enable_v1alpha_google_bidding:
            raise ExternalBlockerError(
                ExternalBlockerKind.ADMOB_MANUAL_UNITS,
                "Google Bidding units require console creation & paste-in table (v1alpha toggle is off)",
                platform="admob",
                account_id=self.ctx.account_id,
                details={"app_id": app_id, "requested_count": len(units)},
            )
        self._require_write("batch_create_google_bidding_units")
        if len(units) > 100:
            raise ValidationBlockedError("Google Bidding batchCreate max 100 units per call")
        unsupported = [
            u.ad_format.value
            for u in units
            if _FORMAT_TO_ADMOB.get(u.ad_format, "") not in GOOGLE_BIDDING_API_FORMATS
        ]
        if unsupported:
            raise ExternalBlockerError(
                ExternalBlockerKind.ADMOB_MANUAL_UNITS,
                f"AdMob v1alpha googleBiddingAdUnits does not support formats: {sorted(set(unsupported))}",
                platform="admob",
                account_id=self.ctx.account_id,
                details={"unsupported_formats": sorted(set(unsupported))},
            )
        reqs = [
            {
                "parent": f"accounts/{self.publisher_id}",
                "googleBiddingAdUnit": {
                    "appId": app_id,
                    "displayName": u.name,
                    "format": _FORMAT_TO_ADMOB[u.ad_format],
                },
            }
            for u in units
        ]
        data = await self._request(
            "POST",
            f"/v1alpha/accounts/{self.publisher_id}/googleBiddingAdUnits:batchCreate",
            context="batch_create_google_bidding_units",
            json_body={"requests": reqs},
            mutating=True,
        )
        return [
            PlacementReceipt(
                platform="admob",
                external_id=str(item.get("adUnitId") or ""),
                name=str(item.get("displayName") or ""),
                ad_format=units[i].ad_format,
            )
            for i, item in enumerate(data.get("googleBiddingAdUnits") or [])
        ]

    # ---------------- L3: Mappings & Mediation Groups (incl. General PATCH) ----------------

    async def batch_create_mappings(self, mappings: list[dict[str, Any]]) -> dict[str, Any]:
        self._require_write("batch_create_mappings")
        return await self._request(
            "POST",
            f"/v1beta/accounts/{self.publisher_id}/adUnitMappings:batchCreate",
            context="batch_create_mappings",
            json_body={"requests": mappings},
            mutating=True,
        )

    async def create_mediation_group(self, body: dict[str, Any]) -> dict[str, Any]:
        self._require_write("create_mediation_group")
        payload = dict(body)
        payload.setdefault("state", "ENABLED")
        return await self._request(
            "POST",
            f"/v1beta/accounts/{self.publisher_id}/mediationGroups",
            context="create_mediation_group",
            json_body=payload,
            mutating=True,
        )

    async def patch_mediation_group(self, req: MediationGroupPatchRequest) -> dict[str, Any]:
        """General PATCH supporting add/rebind/remove/disable/reprice of individual lines.

        Reads the current mediation group first to preserve untouched lines & targeting.
        """
        self._require_write("patch_mediation_group")
        group_path = f"/v1beta/accounts/{self.publisher_id}/mediationGroups/{req.mediation_group_id}"
        current = await self._request("GET", group_path, context="get_mediation_group")
        lines: dict[str, dict[str, Any]] = dict(current.get("mediationGroupLines") or {})

        for patch in req.lines:
            act = patch.action.strip().lower()
            if act == "remove":
                lines.pop(patch.line_key, None)
                continue
            if act == "disable":
                if patch.line_key not in lines:
                    raise ValidationBlockedError(f"Mediation line {patch.line_key!r} not found")
                lines[patch.line_key] = {**lines[patch.line_key], "state": "DISABLED"}
                continue
            if act == "reprice":
                if patch.line_key not in lines:
                    raise ValidationBlockedError(f"Mediation line {patch.line_key!r} not found")
                if patch.cpm_usd is None:
                    raise ValidationBlockedError(f"reprice requires cpm_usd for {patch.line_key!r}")
                lines[patch.line_key] = {
                    **lines[patch.line_key],
                    "cpmMode": "MANUAL",
                    "cpmMicros": usd_to_micros(patch.cpm_usd),
                }
                continue
            if act in ("add", "update"):
                line_obj: dict[str, Any] = dict(lines.get(patch.line_key) or {})
                if patch.ad_source_id:
                    line_obj["adSourceId"] = patch.ad_source_id
                if patch.display_name:
                    line_obj["displayName"] = patch.display_name
                line_obj["cpmMode"] = patch.cpm_mode
                line_obj["state"] = patch.state
                if patch.cpm_mode == "MANUAL" and patch.cpm_usd is not None:
                    line_obj["cpmMicros"] = usd_to_micros(patch.cpm_usd)
                if patch.ad_unit_mappings:
                    line_obj["adUnitMappings"] = dict(patch.ad_unit_mappings)
                lines[patch.line_key] = line_obj
                continue
            raise ValidationBlockedError(f"Unsupported mediation patch action: {patch.action!r}")

        return await self._request(
            "PATCH",
            group_path,
            context="patch_mediation_group",
            params={"updateMask": "mediationGroupLines"},
            json_body={"mediationGroupLines": lines},
            mutating=True,
        )
