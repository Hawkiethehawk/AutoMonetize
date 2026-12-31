"""TopOn aggregator adapter (REST Open API primary + Portal fallback).

Zero MCP write paths — MCP is strictly excluded from mutations.
Built-in guards:
- Strict JSON response checking (never substring check for `"err"`).
- `POST /v1/apps` code `607` normalized to empty list.
- `POST /v1/placements` omits `start`/`limit` when filtering by `app_ids`.
- `PUT /v3/apps` full-object read-modify-write passthrough (omitting `platform`).
- Mandatory `setup_sw=1`, sub-dime waterfall floor ban, single unfloored fallback,
  cross-network `mix_format`, automatic ADX(66)/disabled(91) stripping.
"""

from __future__ import annotations

import hashlib
import time
from typing import Any

from aumo.auth.middleware import CachedSession, SessionExpiredError
from aumo.core.errors import UncertainStateError, ValidationBlockedError
from aumo.core.models import AdFormat, AuthTier, MixFormat
from aumo.platforms.base import (
    TOPON_DISABLED_FIRM_IDS,
    TOPON_SYSTEM_ADX_FIRM_ID,
    AdapterContext,
    AppCreateRequest,
    AppReceipt,
    AppUpdateRequest,
    BaseAggregatorAdapter,
    BindingReceipt,
    BindingRequest,
    PlacementCreateRequest,
    PlacementReceipt,
    PlatformCapabilities,
    SourceReceipt,
    SourceSpec,
    TrafficGroupReceipt,
    TrafficGroupSpec,
    enforce_group_floor_ladder,
    enforce_new_source_enabled,
    enforce_no_cross_placement_reuse,
    enforce_no_sub_dime_waterfall_floor,
)
from aumo.platforms.browser_runtime import (
    BrowserDriver,
    PlaywrightBrowserDriver,
    notify_session_refreshed,
)

TOPON_OPEN_API_BASE = "https://api.toponad.net"
TOPON_THIRD_UNIT_URL = "https://api.toponad.com/v3/third_unit"
_TOPON_RELAY_SUPPORTED_FIRMS = frozenset({50, 59})  # Pangle, BIGO
_FORMAT_TO_TOPON: dict[AdFormat, str] = {
    AdFormat.NATIVE: "native",
    AdFormat.BANNER: "banner",
    AdFormat.REWARDED: "rewarded_video",
    AdFormat.INTERSTITIAL: "interstitial",
    AdFormat.APP_OPEN: "splash",
}


def build_topon_auth_content(nw_firm_id: int, creds: dict[str, Any]) -> dict[str, Any]:
    """Build exact `app_auth_content` dictionary for TopOn's 9 active networks."""
    if nw_firm_id in (2, 13, 37, 50, 59):
        app_id = str(creds.get("app_id") or "").strip()
        if not app_id:
            raise ValidationBlockedError(f"TopOn binding for firm {nw_firm_id} requires app_id")
        return {"app_id": app_id}
    if nw_firm_id == 6:  # Mintegral
        appid = str(creds.get("appid") or creds.get("app_id") or "").strip()
        appkey = str(creds.get("appkey") or creds.get("app_key") or "").strip()
        if not appid or not appkey:
            raise ValidationBlockedError("TopOn Mintegral binding requires appid and appkey")
        return {"appid": appid, "appkey": appkey}
    if nw_firm_id == 12:  # Unity
        game_id = str(creds.get("game_id") or "").strip()
        application_id = str(creds.get("application_id") or "").strip()
        if not game_id or not application_id:
            raise ValidationBlockedError("TopOn Unity binding requires game_id and application_id")
        return {"game_id": game_id, "application_id": application_id}
    if nw_firm_id == 65:  # BidMachine
        source_id = str(creds.get("source_id") or "").strip()
        if not source_id:
            raise ValidationBlockedError("TopOn BidMachine binding requires source_id")
        return {"source_id": source_id}
    if nw_firm_id == 77:  # Kwai
        app_id = str(creds.get("app_id") or "").strip()
        app_token = str(creds.get("app_token") or "").strip()
        if not app_id or not app_token:
            raise ValidationBlockedError("TopOn Kwai binding requires app_id and app_token")
        return {"app_id": app_id, "app_token": app_token}
    raise ValidationBlockedError(f"Unsupported TopOn nw_firm_id for binding: {nw_firm_id}")


class TopOnAdapter(BaseAggregatorAdapter):
    """Fixed atomic TopOn adapter (REST Open API + Portal fallback; zero MCP writes)."""

    capabilities = PlatformCapabilities(
        platform="topon",
        role="aggregator",
        auth_tier=AuthTier.TIER_0_STATIC_KEY,
        supported_formats=[
            AdFormat.APP_OPEN,
            AdFormat.INTERSTITIAL,
            AdFormat.REWARDED,
            AdFormat.BANNER,
            AdFormat.NATIVE,
        ],
        supports_app_create=True,
        supports_app_update=True,
        supports_placement_delete=False,
        supports_placement_toggle=False,
        supports_waterfall_floors=True,
    )

    def __init__(
        self,
        ctx: AdapterContext,
        *,
        browser_driver: BrowserDriver | None = None,
        shared_placement_api_whitelisted: bool = False,
    ) -> None:
        super().__init__(ctx)
        self._browser: BrowserDriver = browser_driver or PlaywrightBrowserDriver()
        self._shared_api_whitelisted = shared_placement_api_whitelisted

    def _rest_headers(self) -> dict[str, str]:
        pub_key = str(self.ctx.credentials.get("publisher_key") or self.ctx.credentials.get("api_key") or "")
        ts = str(int(time.time() * 1000))
        sig = hashlib.sha1(f"{pub_key}{ts}".encode()).hexdigest().upper()
        return {
            "X-Up-Key": pub_key,
            "X-Up-Timestamp": ts,
            "X-Up-Signature": sig,
            "Content-Type": "application/json",
        }

    def _parse_json_response(self, text: str, *, context: str) -> dict[str, Any]:
        """Strict JSON validation (catches Chinese plain-text errors that lack 'err')."""
        import json

        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValidationBlockedError(
                f"TopOn returned non-JSON error during {context}: {text[:200]}"
            ) from exc
        if not isinstance(data, dict):
            raise ValidationBlockedError(f"TopOn returned unexpected JSON type during {context}")
        code = data.get("code")
        if code in (401, 403, 9000, 10001):
            raise SessionExpiredError(f"TopOn session expired (code={code}) during {context}")
        if code not in (None, 0, 200, "0", "200"):
            raise ValidationBlockedError(
                f"TopOn rejected {context}: code={code} msg={data.get('msg')}",
                details={"code": code, "msg": data.get("msg")},
            )
        return data

    def _browser_credentials(self) -> dict[str, Any] | None:
        raw = (
            self.ctx.credentials.get("login_password")
            or self.ctx.credentials.get("portal")
            or self.ctx.credentials.get("browser")
        )
        return raw if isinstance(raw, dict) else None

    async def _portal_relogin(self) -> CachedSession:
        res = await self._browser.run_action(
            platform="topon",
            action="login",
            params={"probe_endpoint": "/v3/account/me"},
            credentials=self._browser_credentials(),
        )
        notify_session_refreshed(self.ctx.on_session_refreshed, res.storage_state)
        if not res.ok:
            raise SessionExpiredError(res.error_message or "TopOn portal login failed")
        return CachedSession(
            token=str(res.data.get("token") or "portal-session"),
            metadata={"storage_state": res.storage_state},
        )

    # ---------------- L1: Apps ----------------

    async def list_apps(self, *, app_ids: list[str] | None = None) -> list[dict[str, Any]]:
        await self._pace()
        client, owns = self._client()
        try:
            payload: dict[str, Any] = {}
            if app_ids:
                payload["app_ids"] = app_ids
            resp = await client.post(
                f"{TOPON_OPEN_API_BASE}/v1/apps",
                headers=self._rest_headers(),
                json=payload,
            )
            import json

            raw = json.loads(resp.text)
            if raw.get("code") == 607:
                return []
            data = self._parse_json_response(resp.text, context="list_apps")
            items = data.get("data") or []
            return items if isinstance(items, list) else list(items.get("list") or [])
        finally:
            if owns:
                await client.aclose()

    async def create_app(self, req: AppCreateRequest) -> AppReceipt:
        self._require_write("create_app")
        if req.icon_url and "googleusercontent.com" not in req.icon_url:
            raise ValidationBlockedError(
                "TopOn app icon_url must originate from googleusercontent.com",
                details={"icon_url": req.icon_url},
            )
        await self._pace()
        client, owns = self._client()
        try:
            body: dict[str, Any] = {
                "platform": 1,
                "name": req.app_name,
                "store_on_sale": 2,
                "store_type": 2,
                "store_url": req.store_url,
                "package_name": req.package_name,
                "category": req.category,
                "sub_category": req.sub_category,
                "screen_orientation": req.screen_orientation,
                "coppa": 1 if req.coppa else 2,
                "ccpa": 1 if req.ccpa else 2,
            }
            if req.icon_url:
                body["icon_url"] = req.icon_url
            try:
                resp = await client.post(
                    f"{TOPON_OPEN_API_BASE}/v3/apps",
                    headers=self._rest_headers(),
                    json=body,
                )
            except TimeoutError as exc:
                raise UncertainStateError("TopOn create_app timed out; reconcile read-only") from exc
            data = self._parse_json_response(resp.text, context="create_app")
            info = data.get("data") or {}
            return AppReceipt(
                platform="topon",
                package_name=req.package_name,
                external_app_id=str(info.get("app_id") or ""),
                app_key=str(info.get("app_key") or ""),
                status="active",
            )
        finally:
            if owns:
                await client.aclose()

    async def update_app(self, req: AppUpdateRequest, *, current_app: dict[str, Any]) -> AppReceipt:
        """Full-object PUT /v3/apps passthrough (never sends partial patch)."""
        self._require_write("update_app")
        if req.icon_url is not None and "googleusercontent.com" not in req.icon_url:
            raise ValidationBlockedError("TopOn icon_url must originate from googleusercontent.com")
        merged = dict(current_app)
        merged.pop("platform", None)
        merged["app_id"] = req.external_app_id
        if req.icon_url is not None:
            merged["icon_url"] = req.icon_url
        if req.ccpa is not None:
            merged["ccpa"] = 1 if req.ccpa else 2
        if req.coppa is not None:
            merged["coppa"] = 1 if req.coppa else 2
        if req.app_name is not None:
            merged["name"] = req.app_name
        merged.update(req.extra)

        await self._pace()
        client, owns = self._client()
        try:
            resp = await client.put(
                f"{TOPON_OPEN_API_BASE}/v3/apps",
                headers=self._rest_headers(),
                json=merged,
            )
            self._parse_json_response(resp.text, context="update_app")
            return AppReceipt(
                platform="topon",
                package_name=str(merged.get("package_name") or ""),
                external_app_id=req.external_app_id,
                app_key=str(merged.get("app_key") or ""),
                status="updated",
            )
        finally:
            if owns:
                await client.aclose()

    # ---------------- L2: Placements ----------------

    async def list_placements(self, *, app_ids: list[str] | None = None) -> list[dict[str, Any]]:
        await self._pace()
        client, owns = self._client()
        try:
            # Never pass start/limit alongside app_ids (TopOn server may ignore filter).
            payload: dict[str, Any] = {"app_ids": app_ids} if app_ids else {"start": 0, "limit": 100}
            resp = await client.post(
                f"{TOPON_OPEN_API_BASE}/v1/placements",
                headers=self._rest_headers(),
                json=payload,
            )
            data = self._parse_json_response(resp.text, context="list_placements")
            items = data.get("data") or []
            return items if isinstance(items, list) else list(items.get("list") or [])
        finally:
            if owns:
                await client.aclose()

    async def create_placement(self, req: PlacementCreateRequest) -> PlacementReceipt:
        self._require_write("create_placement")
        adformat = _FORMAT_TO_TOPON.get(req.ad_format)
        if not adformat:
            raise ValidationBlockedError(f"TopOn does not support format {req.ad_format.value!r}")

        if req.is_shared:
            if not req.shared_placement_ids:
                raise ValidationBlockedError("TopOn shared placement requires shared_placement_ids")
            if self._shared_api_whitelisted:
                await self._pace()
                client, owns = self._client()
                try:
                    resp = await client.post(
                        f"{TOPON_OPEN_API_BASE}/v3/shared_placement",
                        headers=self._rest_headers(),
                        json={
                            "app_id": req.external_app_id,
                            "name": req.name,
                            "adformat": adformat,
                            "placement_ids": req.shared_placement_ids,
                            "unbind_others_on_share": 0,
                        },
                    )
                    data = self._parse_json_response(resp.text, context="create_shared_placement")
                    pid = str((data.get("data") or {}).get("placement_id") or "")
                    return PlacementReceipt(
                        platform="topon",
                        external_id=pid,
                        name=req.name,
                        ad_format=req.ad_format,
                        mix_format=req.mix_format,
                    )
                finally:
                    if owns:
                        await client.aclose()

            res = await self.ctx.auth.execute(
                platform="topon",
                account_id=self.ctx.account_id,
                tier=AuthTier.TIER_2_BROWSER_SILENT_RELOGIN,
                mutating=True,
                relogin_fn=self._portal_relogin,
                operation=lambda sess: self._browser.run_action(
                    platform="topon",
                    action="create_shared_placement",
                    params={
                        "app_id": req.external_app_id,
                        "name": req.name,
                        "adformat": adformat,
                        "placement_ids": req.shared_placement_ids,
                    },
                    storage_state=(sess.metadata.get("storage_state") if sess else None),
                    credentials=self._browser_credentials(),
                ),
            )
            notify_session_refreshed(self.ctx.on_session_refreshed, res.storage_state)
            if not res.ok:
                raise ValidationBlockedError(res.error_message or "TopOn shared placement portal failed")
            return PlacementReceipt(
                platform="topon",
                external_id=str(res.data.get("placement_id") or ""),
                name=req.name,
                ad_format=req.ad_format,
                mix_format=req.mix_format,
            )

        await self._pace()
        client, owns = self._client()
        try:
            resp = await client.post(
                f"{TOPON_OPEN_API_BASE}/v1/deal_placement",
                headers=self._rest_headers(),
                json={
                    "app_id": req.external_app_id,
                    "placement_name": req.name,
                    "adformat": adformat,
                },
            )
            data = self._parse_json_response(resp.text, context="create_placement")
            pid = str((data.get("data") or {}).get("placement_id") or "")
            return PlacementReceipt(
                platform="topon",
                external_id=pid,
                name=req.name,
                ad_format=req.ad_format,
                mix_format=req.mix_format,
            )
        finally:
            if owns:
                await client.aclose()

    # ---------------- L3: Bindings, Traffic Groups & Sources ----------------

    async def bind_network_app(self, req: BindingRequest) -> BindingReceipt:
        self._require_write("bind_network_app")
        if req.nw_firm_id == TOPON_SYSTEM_ADX_FIRM_ID or req.nw_firm_id in TOPON_DISABLED_FIRM_IDS:
            raise ValidationBlockedError(f"TopOn firm {req.nw_firm_id} cannot be bound")
        auth_content = build_topon_auth_content(req.nw_firm_id, req.credentials)
        res = await self.ctx.auth.execute(
            platform="topon",
            account_id=self.ctx.account_id,
            tier=AuthTier.TIER_2_BROWSER_SILENT_RELOGIN,
            mutating=True,
            relogin_fn=self._portal_relogin,
            operation=lambda sess: self._browser.run_action(
                platform="topon",
                action="network_app_bind",
                params={
                    "app_id": req.external_app_id,
                    "nw_firm_id": req.nw_firm_id,
                    "app_auth_content": auth_content,
                    "force_sync": 1 if req.force_sync else 0,
                },
                storage_state=(sess.metadata.get("storage_state") if sess else None),
                credentials=self._browser_credentials(),
            ),
        )
        notify_session_refreshed(self.ctx.on_session_refreshed, res.storage_state)
        if not res.ok:
            raise ValidationBlockedError(res.error_message or "TopOn network binding failed")
        return BindingReceipt(
            aggregator="topon",
            external_app_id=req.external_app_id,
            network_platform=req.network_platform,
            status="rebound" if req.force_sync else "bound",
            force_sync=req.force_sync,
        )

    async def create_segment(self, mgid: str, spec: TrafficGroupSpec) -> TrafficGroupReceipt:
        self._require_write("create_segment")
        await self._pace()
        client, owns = self._client()
        try:
            body = {
                "mediation_group_id": mgid,
                "name": spec.name,
                "rules": [
                    {"type": r.rule_type, "rule": r.rule_op, "content": r.values}
                    for r in spec.rules
                ],
            }
            resp = await client.post(
                f"{TOPON_OPEN_API_BASE}/v3/mediation_segment",
                headers=self._rest_headers(),
                json=body,
            )
            data = self._parse_json_response(resp.text, context="create_segment")
            seg_id = str((data.get("data") or {}).get("segment_id") or "")
            return TrafficGroupReceipt(placement_id=mgid, segment_id=seg_id, name=spec.name)
        finally:
            if owns:
                await client.aclose()

    async def order_segments(self, mgid: str, segment_ids: list[str]) -> list[str]:
        """PUT segment priority excluding default segment `0`."""
        self._require_write("order_segments")
        ordered = [str(s) for s in segment_ids if str(s) != "0"]
        await self._pace()
        client, owns = self._client()
        try:
            resp = await client.put(
                f"{TOPON_OPEN_API_BASE}/v3/mediation_segment_priority/{mgid}",
                headers=self._rest_headers(),
                json={"segment_ids": ordered},
            )
            self._parse_json_response(resp.text, context="order_segments")
            return ordered
        finally:
            if owns:
                await client.aclose()

    @staticmethod
    def filter_managed_sources(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Exclude system ADX (66) and disabled networks (91) from managed stats/ops."""
        return [
            s
            for s in sources
            if int(s.get("nw_firm_id") or 0) != TOPON_SYSTEM_ADX_FIRM_ID
            and int(s.get("nw_firm_id") or 0) not in TOPON_DISABLED_FIRM_IDS
        ]

    @staticmethod
    def validate_source_batch(
        specs: list[SourceSpec],
        *,
        existing_unit_bindings: dict[str, str] | None = None,
    ) -> None:
        """Run all pre-write TopOn source guards before dispatching any mutation."""
        grouped_floors: dict[tuple[str, str, int, MixFormat], list[float | None]] = {}
        bindings = dict(existing_unit_bindings or {})

        for spec in specs:
            if spec.nw_firm_id == TOPON_SYSTEM_ADX_FIRM_ID or spec.nw_firm_id in TOPON_DISABLED_FIRM_IDS:
                raise ValidationBlockedError(f"TopOn firm {spec.nw_firm_id} is excluded from managed sources")
            enforce_new_source_enabled(spec.setup_sw, label=spec.unit_name)
            is_wf = spec.header_bidding_switch == 1
            enforce_no_sub_dime_waterfall_floor(spec.floor_usd, is_waterfall=is_wf, label=spec.unit_name)
            remote_uid = str(
                spec.remote_unit.get("unit_id")
                or spec.remote_unit.get("placement_id")
                or spec.remote_unit.get("slot_id")
                or ""
            )
            allow_shared_wf = is_wf and spec.nw_firm_id in (2, 37)  # AdMob & DT same-tier waterfall
            enforce_no_cross_placement_reuse(
                bindings, remote_uid, spec.placement_id, allow_shared_waterfall=allow_shared_wf
            )
            if remote_uid and not allow_shared_wf:
                bindings[remote_uid] = spec.placement_id
            if is_wf:
                key = (spec.placement_id, spec.segment_id, spec.nw_firm_id, spec.mix_format)
                grouped_floors.setdefault(key, []).append(spec.floor_usd)

        for key, floors in grouped_floors.items():
            enforce_group_floor_ladder(floors, label=f"{key[0]}:{key[1]}:firm={key[2]}")

    async def create_sources(
        self,
        specs: list[SourceSpec],
        *,
        existing_unit_bindings: dict[str, str] | None = None,
    ) -> list[SourceReceipt]:
        self._require_write("create_sources")
        self.validate_source_batch(specs, existing_unit_bindings=existing_unit_bindings)
        receipts: list[SourceReceipt] = []
        client, owns = self._client()
        try:
            for spec in specs:
                await self._pace()
                body: dict[str, Any] = {
                    "placement_id": spec.placement_id,
                    "nw_firm_id": spec.nw_firm_id,
                    "header_bidding_switch": spec.header_bidding_switch,
                    "setup_sw": 1,
                    "unit_name": spec.unit_name,
                    "cap_hour": -1,
                    "cap_day": -1,
                    "pacing": -1,
                    "remote_unit": spec.remote_unit,
                }
                if spec.mix_format == MixFormat.SPLASH_MIX_INTERSTITIAL:
                    body["mix_format"] = 3
                elif spec.mix_format == MixFormat.SPLASH:
                    body["mix_format"] = 4
                if spec.floor_usd is not None and spec.header_bidding_switch == 1:
                    body["ecpm"] = spec.floor_usd

                try:
                    resp = await client.post(
                        f"{TOPON_OPEN_API_BASE}/v3/units",
                        headers=self._rest_headers(),
                        json=body,
                    )
                except TimeoutError as exc:
                    raise UncertainStateError(
                        f"TopOn create_source timed out for {spec.unit_name}; reconcile read-only"
                    ) from exc
                data = self._parse_json_response(resp.text, context=f"create_source:{spec.unit_name}")
                uid = str((data.get("data") or {}).get("unit_id") or "")
                receipts.append(
                    SourceReceipt(
                        placement_id=spec.placement_id,
                        unit_id=uid,
                        nw_firm_id=spec.nw_firm_id,
                        unit_name=spec.unit_name,
                        setup_sw=1,
                        floor_usd=spec.floor_usd,
                        mix_format=spec.mix_format,
                    )
                )
            return receipts
        finally:
            if owns:
                await client.aclose()

    async def relay_third_unit(self, *, nw_firm_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """TopOn `/v3/third_unit` relay (supports Pangle 50 & BIGO 59 only)."""
        self._require_write("relay_third_unit")
        if nw_firm_id not in _TOPON_RELAY_SUPPORTED_FIRMS:
            raise ValidationBlockedError(
                f"TopOn /v3/third_unit only supports firms {sorted(_TOPON_RELAY_SUPPORTED_FIRMS)}, got {nw_firm_id}"
            )
        await self._pace()
        client, owns = self._client()
        try:
            resp = await client.post(
                TOPON_THIRD_UNIT_URL,
                headers=self._rest_headers(),
                json={**payload, "nw_firm_id": nw_firm_id},
            )
            return self._parse_json_response(resp.text, context="relay_third_unit")
        finally:
            if owns:
                await client.aclose()
