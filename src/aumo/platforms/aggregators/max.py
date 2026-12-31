"""AppLovin MAX aggregator adapter (API-only, full Bidding + Waterfall + bid_floors).

Highlights:
- Transport allowlist explicitly permits `POST /mediation/v1/ad_unit/{id}` (no workaround needed).
- Built-in `api_auto` multi-wave conflict toggling (`GET -> POST -> GET`, preserves NATIVE `template_size`).
- Zero hardcoded product ID allowlists.
- Run-scoped single `list_ad_units` cache prevents HTTP 429 storms.
- Full L3 `ad_network_settings` support: 10 Bidding keys + non-Bidding Waterfall + `cpm` + `bid_floors` + countries.
- Per-`ad_unit_id` single-writer lock, merged single-POST with automatic per-network fallback.
"""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from typing import Any

import httpx

from aumo.core.errors import UncertainStateError, ValidationBlockedError
from aumo.core.models import AdFormat, AuthTier
from aumo.platforms.base import (
    AdapterContext,
    BaseAggregatorAdapter,
    MaxNetworkBindingSpec,
    PlacementCreateRequest,
    PlacementReceipt,
    PlatformCapabilities,
    enforce_no_sub_dime_waterfall_floor,
)

MAX_API_BASE = "https://o.applovin.com"
_ALLOWED_ORIGIN_PATTERNS = (
    ("GET", re.compile(r"^/mediation/v1/ad_units$")),
    ("GET", re.compile(r"^/mediation/v1/ad_unit/[A-Za-z0-9_-]{1,128}$")),
    ("POST", re.compile(r"^/mediation/v1/ad_unit$")),
    ("POST", re.compile(r"^/mediation/v1/ad_unit/[A-Za-z0-9_-]{1,128}$")),
)
_RATE_LIMIT_BACKOFF_SECONDS = (5.0, 15.0, 30.0, 60.0, 90.0)
_FORMAT_TO_MAX: dict[AdFormat, str] = {
    AdFormat.INTERSTITIAL: "INTER",
    AdFormat.APP_OPEN: "APPOPEN",
    AdFormat.REWARDED: "REWARD",
    AdFormat.NATIVE: "NATIVE",
    AdFormat.BANNER: "BANNER",
    AdFormat.MREC: "MREC",
}
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def validate_max_path_allowed(method: str, path: str) -> None:
    """Explicit transport allowlist including `POST /mediation/v1/ad_unit/{id}`."""
    m = method.upper()
    clean_path = path.split("?", 1)[0]
    for allowed_m, rx in _ALLOWED_ORIGIN_PATTERNS:
        if m == allowed_m and rx.match(clean_path):
            return
    raise ValidationBlockedError(f"Disallowed MAX Management API route: {m} {clean_path}")


def format_max_delivery_blocks(admob_app_id: str, units: list[PlacementReceipt]) -> str:
    """Render the standard two-block plain-text delivery copy output for MAX."""
    lines = ["=== AdMob App ID ===", admob_app_id, "", "=== MAX Ad Units ==="]
    for u in units:
        lines.append(u.name)
        lines.append(u.external_id)
    return "\n".join(lines)


class MaxAdapter(BaseAggregatorAdapter):
    """Fixed atomic MAX Management REST API adapter (zero web automation)."""

    capabilities = PlatformCapabilities(
        platform="max",
        role="aggregator",
        auth_tier=AuthTier.TIER_0_STATIC_KEY,
        supported_formats=[
            AdFormat.INTERSTITIAL,
            AdFormat.APP_OPEN,
            AdFormat.REWARDED,
            AdFormat.NATIVE,
            AdFormat.BANNER,
            AdFormat.MREC,
        ],
        supports_app_create=False,
        supports_app_update=False,
        supports_placement_delete=False,
        supports_placement_toggle=True,
        supports_waterfall_floors=True,
    )

    def __init__(
        self,
        ctx: AdapterContext,
        *,
        backoff_seconds: tuple[float, ...] = _RATE_LIMIT_BACKOFF_SECONDS,
    ) -> None:
        super().__init__(ctx)
        self._backoff = backoff_seconds
        self._unit_list_cache: list[dict[str, Any]] | None = None
        self._unit_locks: dict[str, asyncio.Lock] = {}

    def _headers(self) -> dict[str, str]:
        api_key = str(self.ctx.credentials.get("api_key") or self.ctx.credentials.get("management_key") or "")
        return {"Api-Key": api_key, "Content-Type": "application/json"}

    def _unit_lock(self, unit_id: str) -> asyncio.Lock:
        lock = self._unit_locks.get(unit_id)
        if lock is None:
            lock = asyncio.Lock()
            self._unit_locks[unit_id] = lock
        return lock

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        mutating: bool = False,
    ) -> Any:
        validate_max_path_allowed(method, path)
        client, owns = self._client()
        try:
            for attempt in range(len(self._backoff) + 1):
                await self._pace()
                try:
                    resp = await client.request(
                        method,
                        f"{MAX_API_BASE}{path}",
                        headers=self._headers(),
                        params=params,
                        json=json_body,
                    )
                except (TimeoutError, httpx.TimeoutException) as exc:
                    if mutating:
                        raise UncertainStateError(
                            f"MAX {method} {path} timed out; read-only reconcile required"
                        ) from exc
                    raise
                if resp.status_code == 429 and attempt < len(self._backoff):
                    await asyncio.sleep(self._backoff[attempt])
                    continue
                if resp.status_code >= 400:
                    raise ValidationBlockedError(
                        f"MAX HTTP {resp.status_code} on {method} {path}: {resp.text[:300]}",
                        details={"status_code": resp.status_code, "body": resp.text[:300]},
                    )
                return resp.json() if resp.text else {}
            raise ValidationBlockedError(f"MAX rate limit exhausted on {method} {path}")
        finally:
            if owns:
                await client.aclose()

    # ---------------- L2: Ad Units & api_auto Wave Toggling ----------------

    async def list_ad_units(self, *, force_refresh: bool = False) -> list[dict[str, Any]]:
        """Run-scoped single list fetch (prevents repeated full-list HTTP 429 storms)."""
        if self._unit_list_cache is not None and not force_refresh:
            return self._unit_list_cache
        units: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = await self._request(
                "GET",
                "/mediation/v1/ad_units",
                params={"limit": 100, "offset": offset},
            )
            if not isinstance(page, list) or not page:
                break
            units.extend(page)
            if len(page) < 100:
                break
            offset += 100
        self._unit_list_cache = units
        return units

    async def get_unit(self, ad_unit_id: str, *, include_networks: bool = True) -> dict[str, Any]:
        params = {"fields": "ad_network_settings"} if include_networks else None
        data = await self._request("GET", f"/mediation/v1/ad_unit/{ad_unit_id}", params=params)
        return dict(data) if isinstance(data, dict) else {}

    async def create_unit(self, req: PlacementCreateRequest) -> PlacementReceipt:
        self._require_write("create_unit")
        max_fmt = _FORMAT_TO_MAX.get(req.ad_format)
        if not max_fmt:
            raise ValidationBlockedError(f"Unsupported MAX format: {req.ad_format.value}")
        body: dict[str, Any] = {
            "name": req.name,
            "platform": "android",
            "package_name": req.package_name,
            "ad_format": max_fmt,
        }
        if max_fmt == "NATIVE":
            body["template_size"] = req.template_size or "custom_template_1"
        data = await self._request("POST", "/mediation/v1/ad_unit", json_body=body, mutating=True)
        return PlacementReceipt(
            platform="max",
            external_id=str(data.get("id") or ""),
            name=str(data.get("name") or req.name),
            ad_format=req.ad_format,
            extra={"ad_format": max_fmt, "template_size": body.get("template_size", "")},
        )

    async def set_unit_disabled(
        self,
        ad_unit_id: str,
        *,
        disabled: bool,
        expected_package_name: str,
    ) -> dict[str, Any]:
        """GET -> POST -> GET toggle preserving NATIVE `template_size`."""
        self._require_write("set_unit_disabled")
        async with self._unit_lock(ad_unit_id):
            before = await self.get_unit(ad_unit_id, include_networks=False)
            pkg = str(before.get("package_name") or "")
            if pkg and pkg != expected_package_name:
                raise ValidationBlockedError(
                    f"MAX unit {ad_unit_id} belongs to {pkg!r}, expected {expected_package_name!r}"
                )
            if bool(before.get("disabled")) == disabled:
                return before

            body: dict[str, Any] = {
                "id": ad_unit_id,
                "name": before["name"],
                "platform": before.get("platform", "android"),
                "ad_format": before["ad_format"],
                "package_name": expected_package_name,
                "disabled": disabled,
            }
            if before.get("ad_format") == "NATIVE":
                body["template_size"] = before.get("template_size") or "custom_template_1"

            await self._request(
                "POST",
                f"/mediation/v1/ad_unit/{ad_unit_id}",
                json_body=body,
                mutating=True,
            )
            after = await self.get_unit(ad_unit_id, include_networks=False)
            if bool(after.get("disabled")) != disabled:
                raise UncertainStateError(
                    f"MAX toggle readback mismatch for {ad_unit_id}: expected disabled={disabled}"
                )
            return after

    async def create_units_with_api_auto(
        self,
        *,
        package_name: str,
        units: list[PlacementCreateRequest],
    ) -> tuple[list[PlacementReceipt], list[str]]:
        """Automated multi-wave unit creation with conflict disable & full re-enable."""
        self._require_write("create_units_with_api_auto")
        existing = await self.list_ad_units()
        active_by_fmt: dict[str, list[str]] = defaultdict(list)
        for u in existing:
            if u.get("package_name") == package_name and not u.get("disabled"):
                active_by_fmt[str(u.get("ad_format"))].append(str(u.get("id")))

        disabled_for_waves: list[str] = []
        created: list[PlacementReceipt] = []

        # Group requested units into conflict-free waves (at most 1 per format per wave).
        waves: list[list[PlacementCreateRequest]] = []
        remaining = list(units)
        while remaining:
            wave: list[PlacementCreateRequest] = []
            seen_fmt: set[AdFormat] = set()
            next_rem: list[PlacementCreateRequest] = []
            for req in remaining:
                if req.ad_format not in seen_fmt:
                    seen_fmt.add(req.ad_format)
                    wave.append(req)
                else:
                    next_rem.append(req)
            waves.append(wave)
            remaining = next_rem

        for wave_idx, wave in enumerate(waves):
            for req in wave:
                max_fmt = _FORMAT_TO_MAX[req.ad_format]
                for conflict_id in list(active_by_fmt.get(max_fmt) or []):
                    await self.set_unit_disabled(conflict_id, disabled=True, expected_package_name=package_name)
                    if conflict_id not in disabled_for_waves:
                        disabled_for_waves.append(conflict_id)
                active_by_fmt[max_fmt] = []

                receipt = await self.create_unit(req)
                created.append(receipt)
                if wave_idx < len(waves) - 1:
                    later_formats = {r.ad_format for w in waves[wave_idx + 1 :] for r in w}
                    if req.ad_format in later_formats:
                        await self.set_unit_disabled(
                            receipt.external_id, disabled=True, expected_package_name=package_name
                        )
                        if receipt.external_id not in disabled_for_waves:
                            disabled_for_waves.append(receipt.external_id)
                    else:
                        active_by_fmt[max_fmt].append(receipt.external_id)

        # Re-enable every unit disabled during this run and assert zero remain disabled.
        still_disabled: list[str] = []
        for uid in disabled_for_waves:
            after = await self.set_unit_disabled(uid, disabled=False, expected_package_name=package_name)
            if bool(after.get("disabled")):
                still_disabled.append(uid)
        if still_disabled:
            raise UncertainStateError(
                f"MAX api_auto left units disabled after re-enable: {still_disabled}",
                details={"still_disabled": still_disabled},
            )
        return created, disabled_for_waves

    # ---------------- L3: Network Bindings, Waterfall & bid_floors ----------------

    @staticmethod
    def _validate_binding_spec(spec: MaxNetworkBindingSpec) -> None:
        is_waterfall = not spec.network_key.endswith("_BIDDING")
        if is_waterfall:
            enforce_no_sub_dime_waterfall_floor(spec.cpm, is_waterfall=True, label=spec.network_key)
            for bf in spec.bid_floors:
                enforce_no_sub_dime_waterfall_floor(bf.cpm, is_waterfall=True, label=bf.name)
        if spec.network_key in ("MINTEGRAL_BIDDING", "MINTEGRAL_NATIVE_BIDDING"):
            if not spec.ad_network_app_key:
                raise ValidationBlockedError("MAX Mintegral binding requires ad_network_app_key (skey)")
            if not spec.extra_parameters.get("ad_network_optional_placement_id"):
                raise ValidationBlockedError(
                    "MAX Mintegral binding requires extra_parameters.ad_network_optional_placement_id"
                )
        if spec.network_key == "BIDMACHINE_BIDDING" and not _UUID_RE.match(spec.ad_network_app_id):
            raise ValidationBlockedError(
                "MAX BidMachine binding requires fixed Source UUID (not numeric source_id)"
            )
        if spec.network_key == "UNITY_BIDDING" and not spec.ad_network_app_id.isdigit():
            raise ValidationBlockedError("MAX Unity binding requires numeric game_id (not UUID)")

    @staticmethod
    def enforce_cross_audience_uniqueness(bindings: list[MaxNetworkBindingSpec]) -> None:
        """Forbid attaching the same third-party unit ID to both `_old` and `_new` units."""
        seen: dict[tuple[str, str], str] = {}
        for b in bindings:
            if "_old" in b.audience_role:
                aud = "old"
            elif "_new" in b.audience_role:
                aud = "new"
            else:
                continue
            key = (b.network_key, b.ad_network_ad_unit_id)
            prev = seen.get(key)
            if prev is not None and prev != aud:
                raise ValidationBlockedError(
                    f"Cross-audience unit reuse blocked for {b.network_key} unit {b.ad_network_ad_unit_id!r}"
                )
            seen[key] = aud

    @staticmethod
    def _to_max_network_entry(spec: MaxNetworkBindingSpec) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "ad_network_app_id": spec.ad_network_app_id,
            "ad_network_ad_unit_id": spec.ad_network_ad_unit_id,
            "countries": spec.countries.model_dump(),
            "disabled": spec.disabled,
        }
        if spec.ad_network_app_key:
            entry["ad_network_app_key"] = spec.ad_network_app_key
        if spec.extra_parameters:
            entry["extraParameters"] = dict(spec.extra_parameters)
        if spec.cpm is not None:
            entry["cpm"] = spec.cpm
        if spec.bid_floors:
            entry["bid_floors"] = [bf.model_dump() for bf in spec.bid_floors]
        return entry

    async def bind_network_sources(
        self,
        bindings: list[MaxNetworkBindingSpec],
        *,
        networks: list[str] | None = None,
    ) -> dict[str, Any]:
        """Single-writer per-unit merged network update with per-network fallback."""
        self._require_write("bind_network_sources")
        selected = bindings
        if networks:
            allow = {n.strip().upper() for n in networks}
            selected = [b for b in bindings if b.network_key.upper() in allow]

        for b in selected:
            self._validate_binding_spec(b)
        self.enforce_cross_audience_uniqueness(selected)

        by_unit: dict[str, list[MaxNetworkBindingSpec]] = defaultdict(list)
        for b in selected:
            by_unit[b.ad_unit_id].append(b)

        results: dict[str, Any] = {"updated_units": [], "fallback_errors": []}
        for unit_id, unit_bindings in by_unit.items():
            async with self._unit_lock(unit_id):
                current = await self.get_unit(unit_id, include_networks=True)
                settings: dict[str, Any] = dict(current.get("ad_network_settings") or {})
                merged = {k: dict(v) for k, v in settings.items()}
                for b in unit_bindings:
                    net_cfg = dict(merged.get(b.network_key) or {})
                    existing_list = list(net_cfg.get("ad_network_ad_units") or [])
                    new_entry = self._to_max_network_entry(b)
                    # Preserve untouched units; replace matching ID in place.
                    replaced = False
                    for idx, cur_item in enumerate(existing_list):
                        if cur_item.get("ad_network_ad_unit_id") == b.ad_network_ad_unit_id:
                            old_extras = dict(cur_item.get("extraParameters") or {})
                            old_extras.update(new_entry.get("extraParameters") or {})
                            if old_extras:
                                new_entry["extraParameters"] = old_extras
                            existing_list[idx] = new_entry
                            replaced = True
                            break
                    if not replaced:
                        existing_list.append(new_entry)
                    net_cfg["disabled"] = False
                    net_cfg["ad_network_ad_units"] = existing_list
                    merged[b.network_key] = net_cfg

                body: dict[str, Any] = {
                    "id": unit_id,
                    "name": current["name"],
                    "platform": current.get("platform", "android"),
                    "ad_format": current["ad_format"],
                    "package_name": current["package_name"],
                    "disabled": bool(current.get("disabled", False)),
                    "ad_network_settings": merged,
                }
                if current.get("ad_format") == "NATIVE":
                    body["template_size"] = current.get("template_size") or "custom_template_1"

                try:
                    await self._request(
                        "POST",
                        f"/mediation/v1/ad_unit/{unit_id}",
                        json_body=body,
                        mutating=True,
                    )
                    results["updated_units"].append(unit_id)
                except ValidationBlockedError:
                    # Fallback to per-network writes to isolate the failing network.
                    for b in unit_bindings:
                        single_settings = dict(settings)
                        single_net = dict(single_settings.get(b.network_key) or {})
                        single_net["disabled"] = False
                        single_net["ad_network_ad_units"] = [self._to_max_network_entry(b)]
                        single_settings[b.network_key] = single_net
                        single_body = {**body, "ad_network_settings": single_settings}
                        try:
                            await self._request(
                                "POST",
                                f"/mediation/v1/ad_unit/{unit_id}",
                                json_body=single_body,
                                mutating=True,
                            )
                            settings = single_settings
                        except ValidationBlockedError as single_exc:
                            results["fallback_errors"].append(
                                {"unit_id": unit_id, "network_key": b.network_key, "error": str(single_exc)}
                            )
        return results
