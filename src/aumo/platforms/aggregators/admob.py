"""Built-in AdMob aggregator adapter (official OAuth REST API v1/v1beta/v1alpha).

Replaces external legacy AdMob executor subprocess bridging.
Zero browser automation paths exist in this module.
"""

from __future__ import annotations

import os
import re
from typing import Any

import httpx

from aumo.core.errors import (
    ExternalBlockerError,
    ExternalBlockerKind,
    UncertainStateError,
    ValidationBlockedError,
)
from aumo.core.models import AdFormat, AuthTier
from aumo.platforms.admob_common import (
    ADMOB_API_BASE,
    ADMOB_NETWORK_AD_SOURCE_ID,
    BIGO_BIDDING_AD_SOURCE_ID,
    BIGO_BIDDING_ADAPTER_ID,
    GOOGLE_BIDDING_API_FORMATS,
    GOOGLE_BIDDING_OAUTH_SCOPE,
    classify_admob_http_error,
    enforce_ascending_waterfall_floors,
    enforce_publisher_consistency,
    extract_app_publisher,
    extract_unit_publisher,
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
_DEFAULT_AD_TYPES: list[str] = ["RICH_MEDIA", "VIDEO"]
_BATCH_CHUNK_SIZE = 100
_DEFAULT_PAGE_SIZE = 1000
_MAX_PAGE_SIZE = 20000
_MAX_PAGES = 200


def _comparable_group_shape(group: dict[str, Any]) -> dict[str, Any]:
    """Normalize mediation group targeting & lines for create/reuse/conflict comparison.

    AdMob Network lines (`5450213213286189855`) may omit `adUnitMappings` in API responses;
    this normalizer tolerates that without false conflicts.
    """
    targeting = dict(group.get("targeting") or {})
    lines_raw = group.get("mediationGroupLines") or {}
    norm_lines: list[dict[str, Any]] = []
    if isinstance(lines_raw, dict):
        for line in lines_raw.values():
            if not isinstance(line, dict):
                continue
            src_id = str(line.get("adSourceId") or "")
            entry: dict[str, Any] = {
                "adSourceId": src_id,
                "cpmMode": str(line.get("cpmMode") or ""),
                "cpmMicros": str(line.get("cpmMicros") or ""),
                "state": str(line.get("state") or "ENABLED"),
            }
            mappings = line.get("adUnitMappings")
            if isinstance(mappings, dict) and mappings:
                entry["adUnitMappings"] = dict(sorted((str(k), str(v)) for k, v in mappings.items()))
            elif src_id != ADMOB_NETWORK_AD_SOURCE_ID:
                entry["adUnitMappings"] = {}
            norm_lines.append(entry)
    norm_lines.sort(key=lambda x: (x["adSourceId"], x["cpmMode"], x["cpmMicros"], x["state"]))
    return {
        "displayName": str(group.get("displayName") or ""),
        "platform": str(group.get("targeting", {}).get("platform") or group.get("platform") or ""),
        "format": str(group.get("targeting", {}).get("format") or group.get("format") or ""),
        "adUnitIds": sorted(str(u) for u in (targeting.get("adUnitIds") or [])),
        "lines": norm_lines,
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
        http_proxy: str = "",
    ) -> None:
        super().__init__(ctx)
        self.publisher_id = validate_publisher_id(publisher_id)
        self.enable_v1alpha_google_bidding = enable_v1alpha_google_bidding
        self.disabled_packages = disabled_packages
        self.http_proxy = http_proxy
        self._adapter_matrix_cache: dict[str, Any] | None = None

    def _client(self) -> tuple[httpx.AsyncClient, bool]:
        if self.ctx.http_client is not None:
            return self.ctx.http_client, False
        proxy = (
            self.http_proxy.strip()
            or os.environ.get("AUMO_HTTP_PROXY", "").strip()
            or os.environ.get("HTTPS_PROXY", "").strip()
            or os.environ.get("HTTP_PROXY", "").strip()
        )
        if proxy:
            return httpx.AsyncClient(timeout=30.0, proxy=proxy, follow_redirects=False), True
        return httpx.AsyncClient(timeout=30.0, follow_redirects=False), True

    async def _request(
        self,
        method: str,
        path: str,
        *,
        context: str,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        mutating: bool = False,
        oauth_scope: str | None = None,
    ) -> dict[str, Any]:
        await self._pace()
        client, owns = self._client()
        auth_platform_key = f"admob:{oauth_scope}" if oauth_scope else "admob"
        try:
            async def _refresh() -> Any:
                return await refresh_oauth_token(client, self.ctx.credentials, scope=oauth_scope)

            async def _op(sess: Any) -> dict[str, Any]:
                token = sess.token if sess else ""
                try:
                    resp = await client.request(
                        method,
                        f"{ADMOB_API_BASE}{path}",
                        headers={"Authorization": f"Bearer {token}"},
                        json=json_body,
                        params=params,
                        follow_redirects=False,
                    )
                except Exception as exc:
                    if mutating and type(exc).__name__ in (
                        "TimeoutException",
                        "ReadTimeout",
                        "ConnectTimeout",
                        "WriteTimeout",
                        "PoolTimeout",
                        "RemoteProtocolError",
                        "ConnectError",
                    ):
                        raise UncertainStateError(
                            f"AdMob {method} {path} ({context}) ended with transport ambiguity; reconcile read-only"
                        ) from exc
                    raise
                if resp.is_redirect:
                    if mutating:
                        raise UncertainStateError(
                            f"AdMob {method} {path} ({context}) unexpectedly redirected; refusing to forward Bearer token"
                        )
                    raise ValidationBlockedError(
                        f"AdMob {method} {path} ({context}) unexpectedly redirected (HTTP {resp.status_code})"
                    )
                if resp.status_code >= 400:
                    raise classify_admob_http_error(resp, publisher_id=self.publisher_id, context=context)
                return dict(resp.json()) if resp.text else {}

            return await self.ctx.auth.execute(
                platform=auth_platform_key,
                account_id=self.ctx.account_id,
                tier=AuthTier.TIER_1_API_TOKEN_REFRESH,
                operation=_op,
                mutating=mutating,
                refresh_fn=_refresh,
            )
        finally:
            if owns:
                await client.aclose()

    async def _paginated_get(
        self,
        path: str,
        *,
        items_key: str,
        context: str,
        params: dict[str, Any] | None = None,
        page_size: int = _DEFAULT_PAGE_SIZE,
        dedupe_key: str = "name",
        oauth_scope: str | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch all pages via `pageSize` + `nextPageToken`, guarding against token cycles & drift."""
        clamped_size = max(1, min(int(page_size), _MAX_PAGE_SIZE))
        collected: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        seen_tokens: set[str] = set()
        next_token: str | None = None

        for _ in range(_MAX_PAGES):
            req_params: dict[str, Any] = dict(params or {})
            req_params.setdefault("pageSize", clamped_size)
            if next_token:
                req_params["pageToken"] = next_token
            data = await self._request(
                "GET",
                path,
                context=context,
                params=req_params,
                oauth_scope=oauth_scope,
            )
            page_items = data.get(items_key) or []
            if not isinstance(page_items, list):
                raise ValidationBlockedError(f"AdMob {context} returned non-list {items_key!r}")
            for item in page_items:
                if not isinstance(item, dict):
                    continue
                ident = str(
                    item.get(dedupe_key)
                    or item.get("name")
                    or item.get("adUnitId")
                    or item.get("googleBiddingAdUnitId")
                    or item.get("appId")
                    or ""
                )
                if ident:
                    if ident in seen_ids:
                        continue
                    seen_ids.add(ident)
                collected.append(item)

            raw_next = data.get("nextPageToken")
            if raw_next in (None, ""):
                return collected
            if not isinstance(raw_next, str):
                raise ValidationBlockedError(f"AdMob {context} returned non-string nextPageToken")
            if raw_next in seen_tokens:
                raise ValidationBlockedError(f"AdMob {context} pagination cycle detected (repeated nextPageToken)")
            seen_tokens.add(raw_next)
            next_token = raw_next

        raise ValidationBlockedError(f"AdMob {context} exceeded max page limit ({_MAX_PAGES})")

    async def verify_account(self) -> dict[str, Any]:
        return await self._request("GET", "/v1/accounts", context="verify_account")

    async def sync_adapter_matrix(self, *, force: bool = False) -> dict[str, Any]:
        """Dynamically fetch and cache paginated adSources + adapters for this publisher."""
        if self._adapter_matrix_cache is not None and not force:
            return self._adapter_matrix_cache
        sources = await self._paginated_get(
            f"/v1beta/accounts/{self.publisher_id}/adSources",
            items_key="adSources",
            context="list_ad_sources",
            dedupe_key="adSourceId",
        )
        matrix: dict[str, Any] = {"publisher_id": self.publisher_id, "ad_sources": {}}
        for src in sources:
            src_id = str(src.get("adSourceId") or "")
            if not src_id:
                continue
            adapters = await self._paginated_get(
                f"/v1beta/accounts/{self.publisher_id}/adSources/{src_id}/adapters",
                items_key="adapters",
                context=f"list_adapters:{src_id}",
                dedupe_key="adapterId",
            )
            matrix["ad_sources"][src_id] = {
                "title": src.get("title", ""),
                "adapters": adapters,
            }
        self._adapter_matrix_cache = matrix
        return matrix

    @staticmethod
    def match_adapter(
        adapters: list[dict[str, Any]],
        *,
        ad_format: AdFormat | str,
        platform: str = "ANDROID",
    ) -> dict[str, Any] | None:
        """Match an AdMob adapter for `(platform, format)`, supporting `BANNER_AND_INTERSTITIAL`."""
        fmt_str = (
            _FORMAT_TO_ADMOB.get(ad_format, ad_format.value.upper())
            if isinstance(ad_format, AdFormat)
            else str(ad_format).upper()
        )
        plat_upper = platform.strip().upper()
        accepted_formats = {fmt_str}
        if fmt_str in ("BANNER", "INTERSTITIAL"):
            accepted_formats.add("BANNER_AND_INTERSTITIAL")
        for adapter in adapters:
            if str(adapter.get("platform") or "").upper() != plat_upper:
                continue
            supported = {str(f).upper() for f in (adapter.get("formats") or [])}
            if supported & accepted_formats:
                return adapter
        return None

    # ---------------- L1: Apps ----------------

    async def list_apps(self) -> list[dict[str, Any]]:
        return await self._paginated_get(
            f"/v1beta/accounts/{self.publisher_id}/apps",
            items_key="apps",
            context="list_apps",
            dedupe_key="appId",
        )

    async def create_app(
        self,
        req: AppCreateRequest,
        *,
        check_existing: bool = False,
        verify_readback: bool = False,
    ) -> AppReceipt:
        self._require_write("create_app")
        if req.package_name in self.disabled_packages:
            raise ValidationBlockedError(f"Package {req.package_name!r} is disabled for AdMob")

        if check_existing:
            existing_apps = await self.list_apps()
            pkg_matches: list[dict[str, Any]] = []
            name_conflicts: list[dict[str, Any]] = []
            req_name_cf = req.app_name.strip().casefold()
            for app in existing_apps:
                if str(app.get("platform") or "").upper() != "ANDROID":
                    continue
                linked = app.get("linkedAppInfo") or {}
                manual = app.get("manualAppInfo") or {}
                store_id = str(linked.get("appStoreId") or "").strip()
                disp = str(linked.get("displayName") or manual.get("displayName") or "").strip()
                if store_id == req.package_name:
                    pkg_matches.append(app)
                elif req_name_cf and disp.casefold() == req_name_cf:
                    name_conflicts.append(app)

            if len(pkg_matches) > 1:
                raise ValidationBlockedError(
                    f"AdMob app conflict: multiple Android apps linked to {req.package_name!r}",
                    details={"package_name": req.package_name, "count": len(pkg_matches)},
                )
            if len(pkg_matches) == 1:
                existing = pkg_matches[0]
                stores = [str(s) for s in ((existing.get("linkedAppInfo") or {}).get("androidAppStores") or [])]
                if stores and "GOOGLE_PLAY_APP_STORE" not in stores:
                    raise ValidationBlockedError(
                        f"AdMob app conflict: {req.package_name!r} is linked to non-Google-Play store(s) {stores}"
                    )
                existing_id = str(existing.get("appId") or "")
                if existing_id and extract_app_publisher(existing_id) != self.publisher_id:
                    raise ValidationBlockedError(f"AdMob reused appId {existing_id!r} belongs to another publisher")
                return AppReceipt(
                    platform="admob",
                    package_name=req.package_name,
                    external_app_id=existing_id,
                    status="reused",
                    raw_status=str(existing.get("appApprovalState") or ""),
                    reused=True,
                )
            if name_conflicts:
                raise ValidationBlockedError(
                    f"AdMob app conflict: display name {req.app_name!r} already exists with different/unlinked storeId",
                    details={"package_name": req.package_name, "conflict_count": len(name_conflicts)},
                )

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
        if app_id and extract_app_publisher(app_id) != self.publisher_id:
            raise ValidationBlockedError(f"AdMob create_app returned cross-publisher appId {app_id!r}")
        expected_tail = app_id.rsplit("~", 1)[-1] if "~" in app_id else ""
        res_name = str(data.get("name") or "")
        if res_name and expected_tail and res_name != f"accounts/{self.publisher_id}/apps/{expected_tail}":
            raise ValidationBlockedError(f"AdMob create_app resource name mismatch: {res_name!r}")

        status_label = "created"
        if verify_readback and app_id:
            refetched = await self.list_apps()
            found = any(str(a.get("appId") or "") == app_id for a in refetched)
            status_label = "created_verified" if found else "created_unverified"
        return AppReceipt(
            platform="admob",
            package_name=req.package_name,
            external_app_id=app_id,
            status=status_label,
            raw_status=str(data.get("appApprovalState") or "IN_REVIEW"),
            extra={"store_link_irreversible": True},
        )

    async def find_or_create_app(self, req: AppCreateRequest, *, verify_readback: bool = True) -> AppReceipt:
        """Idempotent app creation with full paginated dedupe, conflict guards, and readback."""
        return await self.create_app(req, check_existing=True, verify_readback=verify_readback)

    # ---------------- Read-Only Inventory Lists (P1-2) ----------------

    async def list_ad_units(self) -> list[dict[str, Any]]:
        return await self._paginated_get(
            f"/v1beta/accounts/{self.publisher_id}/adUnits",
            items_key="adUnits",
            context="list_ad_units",
            dedupe_key="adUnitId",
        )

    async def list_ad_unit_mappings(
        self,
        ad_unit_id: str,
        *,
        ignore_404: bool = False,
    ) -> list[dict[str, Any]]:
        unit_res_id = ad_unit_id.rsplit("/", 1)[-1]
        try:
            return await self._paginated_get(
                f"/v1beta/accounts/{self.publisher_id}/adUnits/{unit_res_id}/adUnitMappings",
                items_key="adUnitMappings",
                context=f"list_ad_unit_mappings:{unit_res_id}",
                dedupe_key="name",
            )
        except ValidationBlockedError as exc:
            if ignore_404 and exc.details.get("status_code") == 404:
                return []
            raise

    async def list_mediation_groups(self, *, filter_expr: str = "") -> list[dict[str, Any]]:
        params = {"filter": filter_expr} if filter_expr.strip() else None
        return await self._paginated_get(
            f"/v1beta/accounts/{self.publisher_id}/mediationGroups",
            items_key="mediationGroups",
            context="list_mediation_groups",
            params=params,
            dedupe_key="mediationGroupId",
        )

    async def list_waterfall_ad_units(self) -> list[dict[str, Any]]:
        return await self._paginated_get(
            f"/v1alpha/accounts/{self.publisher_id}/adMobNetworkWaterfallAdUnits",
            items_key="adMobNetworkWaterfallAdUnits",
            context="list_waterfall_ad_units",
            dedupe_key="adUnitId",
        )

    async def list_google_bidding_ad_units(self) -> list[dict[str, Any]]:
        return await self._paginated_get(
            f"/v1alpha/accounts/{self.publisher_id}/googleBiddingAdUnits",
            items_key="googleBiddingAdUnits",
            context="list_google_bidding_ad_units",
            dedupe_key="googleBiddingAdUnitId",
            oauth_scope=GOOGLE_BIDDING_OAUTH_SCOPE,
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
        # Official v1beta /adUnits schema uses `adFormat` (NOT `format`) and `adTypes`.
        body: dict[str, Any] = {
            "appId": req.external_app_id,
            "displayName": req.name,
            "adFormat": admob_fmt,
            "adTypes": list(req.extra.get("adTypes") or _DEFAULT_AD_TYPES),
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

    async def batch_delete_units(
        self,
        ad_unit_ids: list[str],
        *,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        self._require_write("batch_delete_units")
        if not ad_unit_ids:
            raise ValidationBlockedError("AdMob batchDelete requires at least 1 ad unit ID")
        if len(ad_unit_ids) > 500:
            raise ValidationBlockedError("AdMob batchDelete supports at most 500 units per call")
        for uid in ad_unit_ids:
            if extract_unit_publisher(uid) != self.publisher_id:
                raise ValidationBlockedError(
                    f"AdMob batchDelete unit {uid!r} does not belong to publisher {self.publisher_id}"
                )
        return await self._request(
            "POST",
            f"/v1alpha/accounts/{self.publisher_id}/adUnits:batchDelete",
            context="batch_delete_units",
            json_body={"adUnitIds": list(ad_unit_ids), "dryRun": dry_run},
            mutating=not dry_run,
        )

    async def batch_create_waterfall_units(
        self,
        *,
        app_id: str,
        primary_ad_unit_id: str,
        ad_format: AdFormat,
        tiers_usd: list[float],
        name_prefix: str,
        admob_format_override: str | None = None,
    ) -> list[PlacementReceipt]:
        self._require_write("batch_create_waterfall_units")
        enforce_publisher_consistency(app_id, [primary_ad_unit_id])
        enforce_ascending_waterfall_floors(tiers_usd)
        admob_fmt = (
            admob_format_override.strip().upper()
            if admob_format_override
            else _FORMAT_TO_ADMOB.get(ad_format)
        )
        if not admob_fmt:
            raise ValidationBlockedError(f"Unsupported AdMob waterfall format: {ad_format.value}")

        out: list[PlacementReceipt] = []
        for start in range(0, len(tiers_usd), _BATCH_CHUNK_SIZE):
            chunk = tiers_usd[start : start + _BATCH_CHUNK_SIZE]
            requests_body: list[dict[str, Any]] = []
            for floor in chunk:
                unit_spec: dict[str, Any] = {
                    "appId": app_id,
                    "displayName": f"{name_prefix}_{int(floor) if float(floor).is_integer() else floor}",
                    "format": admob_fmt,
                    "adTypes": list(_DEFAULT_AD_TYPES),
                    "mappingSetting": {"primaryAdUnitId": primary_ad_unit_id},
                }
                if floor is not None:
                    unit_spec["cpmFloorSettings"] = {"globalFloorMicros": usd_to_micros(floor)}
                requests_body.append(
                    {
                        "parent": f"accounts/{self.publisher_id}",
                        "adMobNetworkWaterfallAdUnit": unit_spec,
                    }
                )
            data = await self._request(
                "POST",
                f"/v1alpha/accounts/{self.publisher_id}/adMobNetworkWaterfallAdUnits:batchCreate",
                context="batch_create_waterfall_units",
                json_body={"requests": requests_body},
                mutating=True,
            )
            for idx, item in enumerate(data.get("adMobNetworkWaterfallAdUnits") or []):
                floor_val = chunk[idx] if idx < len(chunk) else None
                out.append(
                    PlacementReceipt(
                        platform="admob",
                        external_id=str(item.get("adUnitId") or ""),
                        name=str(item.get("displayName") or f"{name_prefix}_{floor_val}"),
                        ad_format=ad_format,
                        extra={"floor_usd": floor_val},
                    )
                )
        return out

    async def batch_create_google_bidding_units(
        self,
        *,
        app_id: str,
        units: list[PlacementCreateRequest],
        check_existing: bool = False,
    ) -> list[PlacementReceipt]:
        """Creates Google Bidding units via v1alpha (dedicated scope) when enabled; else raises manual blocker."""
        if not self.enable_v1alpha_google_bidding:
            raise ExternalBlockerError(
                ExternalBlockerKind.ADMOB_MANUAL_UNITS,
                "Google Bidding units require console creation & paste-in table (v1alpha toggle is off)",
                platform="admob",
                account_id=self.ctx.account_id,
                details={"app_id": app_id, "requested_count": len(units)},
            )
        self._require_write("batch_create_google_bidding_units")
        if extract_app_publisher(app_id) != self.publisher_id:
            raise ValidationBlockedError(f"Google Bidding app_id {app_id!r} does not belong to {self.publisher_id}")
        if len(units) > _BATCH_CHUNK_SIZE:
            raise ValidationBlockedError(f"Google Bidding batchCreate max {_BATCH_CHUNK_SIZE} units per call")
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

        reused_by_idx: dict[int, PlacementReceipt] = {}
        to_create_indices: list[int] = list(range(len(units)))
        existing_ids: set[str] = set()

        if check_existing:
            existing_gb = await self.list_google_bidding_ad_units()
            existing_std = await self.list_ad_units()
            gb_by_key: dict[tuple[str, str], dict[str, Any]] = {}
            for row in existing_gb:
                gid = str(row.get("googleBiddingAdUnitId") or row.get("adUnitId") or "")
                if gid:
                    existing_ids.add(gid)
                k = (str(row.get("appId") or ""), str(row.get("displayName") or "").strip().casefold())
                gb_by_key[k] = row
            std_by_key: dict[tuple[str, str], dict[str, Any]] = {}
            for row in existing_std:
                uid = str(row.get("adUnitId") or "")
                if uid:
                    existing_ids.add(uid)
                k = (str(row.get("appId") or ""), str(row.get("displayName") or "").strip().casefold())
                std_by_key[k] = row

            to_create_indices = []
            for idx, u in enumerate(units):
                key = (app_id, u.name.strip().casefold())
                if key in gb_by_key:
                    matched_gb = gb_by_key[key]
                    reused_by_idx[idx] = PlacementReceipt(
                        platform="admob",
                        external_id=str(matched_gb.get("googleBiddingAdUnitId") or matched_gb.get("adUnitId") or ""),
                        name=str(matched_gb.get("displayName") or u.name),
                        ad_format=u.ad_format,
                        reused=True,
                    )
                elif key in std_by_key:
                    raise ValidationBlockedError(
                        f"Google Bidding name conflict (ad_unit_name_match_without_partner_bidding_identity): {u.name!r}",
                        details={"app_id": app_id, "display_name": u.name},
                    )
                else:
                    to_create_indices.append(idx)

        created_by_idx: dict[int, PlacementReceipt] = {}
        if to_create_indices:
            reqs = [
                {
                    "parent": f"accounts/{self.publisher_id}",
                    "googleBiddingAdUnit": {
                        "appId": app_id,
                        "displayName": units[i].name,
                        "format": _FORMAT_TO_ADMOB[units[i].ad_format],
                    },
                }
                for i in to_create_indices
            ]
            data = await self._request(
                "POST",
                f"/v1alpha/accounts/{self.publisher_id}/googleBiddingAdUnits:batchCreate",
                context="batch_create_google_bidding_units",
                json_body={"requests": reqs},
                mutating=True,
                oauth_scope=GOOGLE_BIDDING_OAUTH_SCOPE,
            )
            returned_items = list(data.get("googleBiddingAdUnits") or [])
            if len(returned_items) != len(to_create_indices):
                raise ValidationBlockedError(
                    f"Google Bidding batchCreate count mismatch: expected {len(to_create_indices)}, got {len(returned_items)}"
                )
            for pos, item in enumerate(returned_items):
                orig_idx = to_create_indices[pos]
                gb_id = str(item.get("googleBiddingAdUnitId") or item.get("adUnitId") or "")
                if not gb_id:
                    raise ValidationBlockedError("Google Bidding batchCreate returned empty googleBiddingAdUnitId")
                if gb_id in existing_ids:
                    raise ValidationBlockedError(f"Google Bidding batchCreate returned colliding ID {gb_id!r}")
                existing_ids.add(gb_id)
                created_by_idx[orig_idx] = PlacementReceipt(
                    platform="admob",
                    external_id=gb_id,
                    name=str(item.get("displayName") or units[orig_idx].name),
                    ad_format=units[orig_idx].ad_format,
                )

        return [
            reused_by_idx[i] if i in reused_by_idx else created_by_idx[i]
            for i in range(len(units))
        ]

    # ---------------- L3: Mappings & Mediation Groups (incl. General PATCH) ----------------

    async def batch_create_mappings(
        self,
        mappings: list[dict[str, Any]],
        *,
        dedupe_existing: bool = False,
        ignore_404: bool = True,
    ) -> dict[str, Any]:
        self._require_write("batch_create_mappings")
        filtered = list(mappings)
        reused: list[dict[str, Any]] = []

        if dedupe_existing and filtered:
            existing_keys: dict[tuple[str, str, tuple[tuple[str, str], ...]], dict[str, Any]] = {}
            seen_units: set[str] = set()
            for req_item in filtered:
                parent = str(req_item.get("parent") or "")
                unit_tail = parent.rsplit("/", 1)[-1] if "/" in parent else parent
                if unit_tail and unit_tail not in seen_units:
                    seen_units.add(unit_tail)
                    for ex in await self.list_ad_unit_mappings(unit_tail, ignore_404=ignore_404):
                        cfg = tuple(sorted((str(k), str(v)) for k, v in (ex.get("adUnitConfigurations") or {}).items()))
                        existing_keys[(unit_tail, str(ex.get("adapterId") or ""), cfg)] = ex
            deduped: list[dict[str, Any]] = []
            for req_item in filtered:
                parent = str(req_item.get("parent") or "")
                unit_tail = parent.rsplit("/", 1)[-1] if "/" in parent else parent
                m_obj = req_item.get("adUnitMapping") or {}
                cfg = tuple(sorted((str(k), str(v)) for k, v in (m_obj.get("adUnitConfigurations") or {}).items()))
                key = (unit_tail, str(m_obj.get("adapterId") or ""), cfg)
                if key in existing_keys:
                    reused.append(existing_keys[key])
                else:
                    deduped.append(req_item)
            filtered = deduped

        created_mappings: list[dict[str, Any]] = []
        for start in range(0, len(filtered), _BATCH_CHUNK_SIZE):
            chunk = filtered[start : start + _BATCH_CHUNK_SIZE]
            resp = await self._request(
                "POST",
                f"/v1beta/accounts/{self.publisher_id}/adUnitMappings:batchCreate",
                context="batch_create_mappings",
                json_body={"requests": chunk},
                mutating=True,
            )
            created_mappings.extend(list(resp.get("adUnitMappings") or []))
        return {
            "adUnitMappings": reused + created_mappings,
            "created_count": len(created_mappings),
            "reused_count": len(reused),
        }

    async def create_mediation_group(
        self,
        body: dict[str, Any],
        *,
        check_existing: bool = False,
    ) -> dict[str, Any]:
        self._require_write("create_mediation_group")
        payload = dict(body)
        payload.setdefault("state", "ENABLED")
        if check_existing:
            disp = str(payload.get("displayName") or "")
            plat = str((payload.get("targeting") or {}).get("platform") or payload.get("platform") or "")
            fmt = str((payload.get("targeting") or {}).get("format") or payload.get("format") or "")
            existing_groups = await self.list_mediation_groups()
            matches = [
                g
                for g in existing_groups
                if str(g.get("displayName") or "") == disp
                and str((g.get("targeting") or {}).get("platform") or "") == plat
                and str((g.get("targeting") or {}).get("format") or "") == fmt
            ]
            if matches:
                want_shape = _comparable_group_shape(payload)
                for m in matches:
                    if _comparable_group_shape(m) == want_shape:
                        return {**m, "reused": True}
                raise ValidationBlockedError(
                    f"AdMob mediation group conflict for ({disp!r}, {plat!r}, {fmt!r}): existing group shape differs"
                )
        return await self._request(
            "POST",
            f"/v1beta/accounts/{self.publisher_id}/mediationGroups",
            context="create_mediation_group",
            json_body=payload,
            mutating=True,
        )

    async def patch_mediation_group(self, req: MediationGroupPatchRequest) -> dict[str, Any]:
        """General PATCH supporting surgical single-line `-1` append OR full merged line edits.

        Uses official `GET /v1beta/accounts/{pub}/mediationGroups?filter=IN(MEDIATION_GROUP_ID,"...")`
        (v1beta does NOT expose a single-resource `GET /mediationGroups/{id}` endpoint).
        """
        self._require_write("patch_mediation_group")
        group_name = f"accounts/{self.publisher_id}/mediationGroups/{req.mediation_group_id}"
        group_path = f"/v1beta/{group_name}"

        # Fast surgical single-line append (`updateMask=mediationGroupLines["-1"]`) touches zero existing lines.
        if (
            len(req.lines) == 1
            and req.lines[0].action.strip().lower() == "add"
            and req.lines[0].line_key == "-1"
        ):
            patch = req.lines[0]
            new_line: dict[str, Any] = {
                "id": "-1",
                "adSourceId": patch.ad_source_id,
                "displayName": patch.display_name,
                "cpmMode": patch.cpm_mode,
                "state": patch.state,
                "experimentVariant": "ORIGINAL",
            }
            if patch.cpm_mode == "MANUAL" and patch.cpm_usd is not None:
                new_line["cpmMicros"] = usd_to_micros(patch.cpm_usd)
            if patch.ad_unit_mappings:
                new_line["adUnitMappings"] = dict(patch.ad_unit_mappings)
            return await self._request(
                "PATCH",
                group_path,
                context="patch_mediation_group_surgical_add",
                params={"updateMask": 'mediationGroupLines["-1"]'},
                json_body={"name": group_name, "mediationGroupLines": {"-1": new_line}},
                mutating=True,
            )

        matched_groups = await self.list_mediation_groups(
            filter_expr=f'IN(MEDIATION_GROUP_ID, "{req.mediation_group_id}")',
        )
        current = next(
            (
                g
                for g in matched_groups
                if str(g.get("mediationGroupId") or "") == str(req.mediation_group_id)
                or str(g.get("name") or "") == group_name
            ),
            matched_groups[0] if matched_groups else {},
        )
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
                is_new = patch.line_key not in lines
                line_obj: dict[str, Any] = dict(lines.get(patch.line_key) or {})
                if is_new:
                    line_obj.setdefault("id", patch.line_key)
                    line_obj.setdefault("experimentVariant", "ORIGINAL")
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
            json_body={"name": group_name, "mediationGroupLines": lines},
            mutating=True,
        )

    async def patch_bigo_app_open_group(
        self,
        *,
        mediation_group_id: str,
        ad_unit_id: str,
        mapping_name: str,
        display_name: str = "Bigo Ads SDK（出价）",
    ) -> dict[str, Any]:
        """Surgical BIGO App Open mediation group append with full safety invariants."""
        self._require_write("patch_bigo_app_open_group")
        groups = await self.list_mediation_groups(
            filter_expr=f'IN(MEDIATION_GROUP_ID, "{mediation_group_id}")',
        )
        group = next(
            (g for g in groups if str(g.get("mediationGroupId") or "") == str(mediation_group_id)),
            None,
        )
        if group is None:
            raise ValidationBlockedError(f"AdMob mediation group {mediation_group_id!r} not found")
        ab_state = str(group.get("mediationAbExperimentState") or "NOT_RUNNING")
        if ab_state != "NOT_RUNNING":
            raise ValidationBlockedError(
                f"Mediation group {mediation_group_id!r} is locked by A/B experiment ({ab_state})"
            )
        existing_lines = group.get("mediationGroupLines") or {}
        if isinstance(existing_lines, dict):
            for line_id, line in existing_lines.items():
                if not isinstance(line, dict):
                    continue
                if str(line.get("adSourceId") or "") == BIGO_BIDDING_AD_SOURCE_ID:
                    raise ValidationBlockedError(
                        f"Mediation group {mediation_group_id!r} already contains BIGO line {line_id!r}"
                    )
                if str(line.get("cpmMode") or "") == "MANUAL":
                    micros = str(line.get("cpmMicros") or "")
                    if not micros.isdigit() or int(micros) <= 0:
                        raise ValidationBlockedError(
                            f"Mediation group {mediation_group_id!r} has invalid MANUAL cpmMicros on line {line_id!r}"
                        )

        group_name = f"accounts/{self.publisher_id}/mediationGroups/{mediation_group_id}"
        patch_resp = await self._request(
            "PATCH",
            f"/v1beta/{group_name}",
            context="patch_bigo_app_open_group",
            params={"updateMask": 'mediationGroupLines["-1"]'},
            json_body={
                "name": group_name,
                "mediationGroupLines": {
                    "-1": {
                        "id": "-1",
                        "displayName": display_name,
                        "adSourceId": BIGO_BIDDING_AD_SOURCE_ID,
                        "cpmMode": "LIVE",
                        "state": "ENABLED",
                        "experimentVariant": "ORIGINAL",
                        "adUnitMappings": {ad_unit_id: mapping_name},
                    }
                },
            },
            mutating=True,
        )
        # Extract real numeric line_id from PATCH response or fallback list readback.
        resolved_line_id = ""
        for lid, line in (patch_resp.get("mediationGroupLines") or {}).items():
            if isinstance(line, dict) and str(line.get("adSourceId") or "") == BIGO_BIDDING_AD_SOURCE_ID:
                resolved_line_id = str(line.get("id") or lid)
                break
        if not resolved_line_id:
            refetched = await self.list_mediation_groups(
                filter_expr=f'IN(MEDIATION_GROUP_ID, "{mediation_group_id}")',
            )
            for g in refetched:
                for lid, line in (g.get("mediationGroupLines") or {}).items():
                    if isinstance(line, dict) and str(line.get("adSourceId") or "") == BIGO_BIDDING_AD_SOURCE_ID:
                        resolved_line_id = str(line.get("id") or lid)
                        break
        return {
            "mediation_group_id": mediation_group_id,
            "ad_source_id": BIGO_BIDDING_AD_SOURCE_ID,
            "adapter_id": BIGO_BIDDING_ADAPTER_ID,
            "line_id": resolved_line_id,
            "response": patch_resp,
        }


_ADMOB_UNIT_ID_RE = re.compile(r"^ca-app-pub-\d{16}/\d{6,20}$")
_ADMOB_ROLE_SUFFIX_MAP: dict[str, str] = {
    "int_old": "inter_old",
    "inter_old": "inter_old",
    "int_new": "inter_new",
    "inter_new": "inter_new",
    "intopen_old": "intopen_old",
    "intopen_new": "intopen_new",
    "intopen_50_old": "intopen_50_old",
    "intopen_100_new": "intopen_100_new",
    "open_old": "open_old",
    "open_new": "open_new",
    "open_30_old": "open_30_old",
    "open_50_new": "open_50_new",
    "openmix_old": "openmix_old",
    "openmix_new": "openmix_new",
    "rw_old": "rw_old",
    "rw_new": "rw_new",
    "native": "native",
}
_ADMOB_ROLE_NAME_RE = re.compile(
    r"^(?:GP_applovin_(?:\d+_)?|MAX\d+_)?([a-z0-9_]+?)(?:_\d+)?$",
    re.I,
)


def infer_admob_max_role(unit_name: str) -> str:
    """Derive canonical MAX role key (e.g. `inter_old`, `openmix_new`) from AdMob unit name."""
    cleaned = unit_name.strip()
    m = _ADMOB_ROLE_NAME_RE.fullmatch(cleaned)
    if m:
        candidate = m.group(1).lower()
        if candidate in _ADMOB_ROLE_SUFFIX_MAP:
            return _ADMOB_ROLE_SUFFIX_MAP[candidate]
    low = cleaned.lower()
    for suffix, role in sorted(_ADMOB_ROLE_SUFFIX_MAP.items(), key=lambda kv: -len(kv[0])):
        if f"_{suffix}_" in low or low.endswith(f"_{suffix}") or low == suffix:
            return role
    return cleaned


def _parse_admob_format_label(raw_type: str, role: str) -> str:
    low = raw_type.strip().lower()
    if any(k in low for k in ("原生", "native")):
        return AdFormat.NATIVE.value
    if any(k in low for k in ("激励", "reward")):
        return AdFormat.REWARDED.value
    if any(k in low for k in ("开屏", "app_open", "app open", "appopen", "splash")):
        return AdFormat.APP_OPEN.value
    if any(k in low for k in ("插屏", "interstitial", "inter")):
        return AdFormat.INTERSTITIAL.value
    if any(k in low for k in ("横幅", "banner")):
        return AdFormat.BANNER.value
    if role.startswith(("open", "splash")):
        return AdFormat.APP_OPEN.value
    if role.startswith(("rw_", "reward")):
        return AdFormat.REWARDED.value
    if role == "native":
        return AdFormat.NATIVE.value
    return AdFormat.INTERSTITIAL.value


def parse_admob_units_tsv(tsv_text: str) -> list[dict[str, Any]]:
    """Parse pasted AdMob TSV rows (`应用名称\\t广告位类型\\t出价方式\\t广告位名称\\t广告位ID`)."""
    parsed: list[dict[str, Any]] = []
    seen_roles: set[str] = set()
    for line_no, raw_line in enumerate(tsv_text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        cols = [c.strip() for c in raw_line.split("\t")]
        if len(cols) < 5:
            # Skip header-like or malformed short separator lines only if header keywords appear
            if any(h in line for h in ("广告位ID", "广告位名称", "应用名称", "unit_id")):
                continue
            raise ValidationBlockedError(
                f"AdMob TSV line {line_no} expected 5 tab-separated columns, got {len(cols)}: {line!r}"
            )
        app_name, ad_type_label, bidding_label, unit_name, unit_id = cols[:5]
        if unit_id in ("广告位ID", "unit_id", "ad_unit_id") or unit_name in ("广告位名称", "unit_name"):
            continue
        if not _ADMOB_UNIT_ID_RE.fullmatch(unit_id):
            raise ValidationBlockedError(
                f"AdMob TSV line {line_no} has invalid AdMob unit ID {unit_id!r} (expected ca-app-pub-16digits/digits)"
            )
        role = infer_admob_max_role(unit_name)
        if role in seen_roles:
            raise ValidationBlockedError(
                f"AdMob TSV line {line_no} duplicates resolved role {role!r} ({unit_name!r})"
            )
        seen_roles.add(role)
        ad_fmt = _parse_admob_format_label(ad_type_label, role)
        bidding_low = bidding_label.lower()
        is_bidding = (
            not bidding_low
            or any(k in bidding_low for k in ("竞价", "bidding", "实时", "rtb", "hb"))
        )
        parsed.append(
            {
                "app_name": app_name,
                "ad_type_label": ad_type_label,
                "bidding_label": bidding_label,
                "bidding": is_bidding,
                "unit_name": unit_name,
                "unit_id": unit_id,
                "role": role,
                "ad_format": ad_fmt,
            }
        )
    if not parsed:
        raise ValidationBlockedError("AdMob TSV input contained no valid ad unit rows")
    return parsed
