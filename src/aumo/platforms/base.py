"""Base platform contracts, reusable pre-write guards, and adapter registry."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic import BaseModel, Field

from aumo.auth.middleware import AuthMiddleware
from aumo.core.config import WritePolicyConfig
from aumo.core.errors import ValidationBlockedError, WriteDisabledError
from aumo.core.models import AdFormat, AuthTier, MixFormat
from aumo.core.rate_limit import RateLimiter, TokenBucketRateLimiter

# System ADX & retired TopOn network IDs
TOPON_SYSTEM_ADX_FIRM_ID = 66
TOPON_DISABLED_FIRM_IDS: frozenset[int] = frozenset({91})
MIN_WATERFALL_FLOOR_USD = 0.1


# ---------------------------------------------------------------------------
# Reusable Contract Guards (fail-fast before any external HTTP/browser write)
# ---------------------------------------------------------------------------


def enforce_write_enabled(write_policy: WritePolicyConfig, *, action: str = "write") -> None:
    """Block external mutating operations when global write safety switch is off."""
    if not write_policy.enabled:
        raise WriteDisabledError(
            f"External write blocked for {action!r}: AUMO_WRITE_ENABLED is false",
            details={"action": action},
        )


def enforce_platform_enabled(platform: str, disabled_platforms: Iterable[str]) -> None:
    """Reject explicitly disabled platforms (e.g., meta, moloco)."""
    disabled = {p.strip().lower() for p in disabled_platforms}
    if platform.strip().lower() in disabled:
        raise ValidationBlockedError(
            f"Platform {platform!r} is disabled by policy",
            details={"platform": platform},
        )


def enforce_no_sub_dime_waterfall_floor(
    floor_usd: float | None,
    *,
    is_waterfall: bool,
    label: str = "",
) -> None:
    """Ban `0 < floor < 0.1` on waterfall lines (allows `None` or `0` for unfloored)."""
    if not is_waterfall or floor_usd is None:
        return
    if 0.0 < float(floor_usd) < MIN_WATERFALL_FLOOR_USD:
        raise ValidationBlockedError(
            f"Waterfall floor {floor_usd} USD is forbidden (must be 0/None or >= {MIN_WATERFALL_FLOOR_USD})",
            details={"floor_usd": floor_usd, "label": label},
        )


def enforce_new_source_enabled(setup_sw: int, *, label: str = "") -> None:
    """Ensure every newly created or mounted ad source starts enabled (`setup_sw == 1`)."""
    if setup_sw != 1:
        raise ValidationBlockedError(
            f"New ad source must be enabled (setup_sw=1), got {setup_sw}",
            details={"setup_sw": setup_sw, "label": label},
        )


def enforce_group_floor_ladder(floors: Sequence[float | None], *, label: str = "") -> None:
    """Enforce exactly 1 unfloored fallback (`0`/`None`) and strictly descending positive floors."""
    if not floors:
        return
    unfloored = [f for f in floors if f is None or float(f) == 0.0]
    positives = [float(f) for f in floors if f is not None and float(f) > 0.0]

    if len(unfloored) < 1:
        raise ValidationBlockedError(
            f"Floor ladder must include at least 1 unfloored fallback source (0/None) [{label}]",
            details={"floors": list(floors)},
        )
    if len(unfloored) > 1:
        raise ValidationBlockedError(
            f"Floor ladder may contain at most 1 unfloored fallback source (0/None) [{label}]",
            details={"floors": list(floors)},
        )
    for f in positives:
        enforce_no_sub_dime_waterfall_floor(f, is_waterfall=True, label=label)
    if len(set(positives)) != len(positives):
        raise ValidationBlockedError(
            f"Flat identical positive floor values are forbidden [{label}]",
            details={"positives": positives},
        )
    if positives != sorted(positives, reverse=True):
        raise ValidationBlockedError(
            f"Positive floor ladder must be strictly descending [{label}]",
            details={"positives": positives},
        )


def enforce_no_cross_placement_reuse(
    existing_bindings: Mapping[str, str],
    unit_id: str,
    placement_id: str,
    *,
    allow_shared_waterfall: bool = False,
) -> None:
    """Prevent reusing the same third-party unit across distinct placements."""
    if allow_shared_waterfall or not unit_id:
        return
    owner = existing_bindings.get(unit_id)
    if owner is not None and owner != placement_id:
        raise ValidationBlockedError(
            f"Third-party unit {unit_id!r} is already bound to placement {owner!r}",
            details={"unit_id": unit_id, "existing_placement": owner, "target_placement": placement_id},
        )


# ---------------------------------------------------------------------------
# Typed Domain Request / Receipt Contracts
# ---------------------------------------------------------------------------


class PlatformCapabilities(BaseModel):
    """Static capability descriptor exposed by every registered adapter."""

    platform: str
    role: str  # aggregator | network | both
    auth_tier: AuthTier
    supported_formats: list[AdFormat] = Field(default_factory=list)
    supports_app_create: bool = True
    supports_app_update: bool = False
    supports_placement_delete: bool = False
    supports_placement_toggle: bool = False
    supports_waterfall_floors: bool = False


class AppCreateRequest(BaseModel):
    package_name: str
    app_name: str
    store_url: str = ""
    domain: str = ""
    icon_url: str = ""
    category: str = ""
    sub_category: str = ""
    coppa: bool = False
    ccpa: bool = False
    screen_orientation: int = 1
    mixed_audience: bool = False
    project_name: str = ""
    mediation_platforms: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)


class AppUpdateRequest(BaseModel):
    external_app_id: str
    icon_url: str | None = None
    ccpa: bool | None = None
    coppa: bool | None = None
    app_name: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class AppReceipt(BaseModel):
    platform: str
    package_name: str
    external_app_id: str
    external_secondary_id: str = ""
    app_key: str = ""
    status: str = "active"
    raw_status: str = ""
    reused: bool = False
    extra: dict[str, Any] = Field(default_factory=dict)


class PlacementCreateRequest(BaseModel):
    external_app_id: str
    package_name: str = ""
    name: str
    ad_format: AdFormat
    mix_format: MixFormat = MixFormat.NONE
    is_shared: bool = False
    shared_placement_ids: list[str] = Field(default_factory=list)
    bidding: bool = True
    hva: bool = True
    floor_usd: float | None = None
    template_size: str = "custom_template_1"
    banner_refresh_rate: int = 30
    render_type: int = 1
    extra: dict[str, Any] = Field(default_factory=dict)


class PlacementReceipt(BaseModel):
    platform: str
    external_id: str
    external_secondary_id: str = ""
    name: str
    ad_format: AdFormat
    mix_format: MixFormat = MixFormat.NONE
    status: str = "active"
    reused: bool = False
    extra: dict[str, Any] = Field(default_factory=dict)


class BindingRequest(BaseModel):
    external_app_id: str
    network_platform: str
    nw_firm_id: int
    credentials: dict[str, Any]
    force_sync: bool = False


class BindingReceipt(BaseModel):
    aggregator: str
    external_app_id: str
    network_platform: str
    status: str = "bound"
    force_sync: bool = False


class TrafficGroupRule(BaseModel):
    rule_type: int  # 0=geo, 20=install_age
    rule_op: int  # geo: 0/1; age: 8=new, 7=old
    values: list[str] | int


class TrafficGroupSpec(BaseModel):
    name: str
    priority: int = 1
    rules: list[TrafficGroupRule] = Field(default_factory=list)


class TrafficGroupReceipt(BaseModel):
    placement_id: str
    segment_id: str
    name: str
    status: str = "active"


class SourceSpec(BaseModel):
    placement_id: str
    nw_firm_id: int
    unit_name: str
    header_bidding_switch: int = 5  # 1=waterfall, 4/7=C2S, 5=S2S
    setup_sw: int = 1
    floor_usd: float | None = None
    mix_format: MixFormat = MixFormat.NONE
    is_shared: bool = False
    remote_unit: dict[str, Any] = Field(default_factory=dict)
    segment_id: str = "0"


class SourceReceipt(BaseModel):
    placement_id: str
    unit_id: str
    nw_firm_id: int
    unit_name: str
    setup_sw: int
    floor_usd: float | None = None
    mix_format: MixFormat = MixFormat.NONE
    status: str = "active"


class MediationLinePatch(BaseModel):
    action: str  # add | update | remove | disable | reprice
    line_key: str
    ad_source_id: str = ""
    display_name: str = ""
    cpm_mode: str = "LIVE"
    cpm_usd: float | None = None
    state: str = "ENABLED"
    ad_unit_mappings: dict[str, str] = Field(default_factory=dict)


class MediationGroupPatchRequest(BaseModel):
    mediation_group_id: str
    lines: list[MediationLinePatch] = Field(default_factory=list)


class MaxCountryTargeting(BaseModel):
    type: str = "EXCLUDE"  # INCLUDE | EXCLUDE
    values: list[str] = Field(default_factory=list)


class MaxBidFloorSpec(BaseModel):
    name: str
    cpm: float
    countries: MaxCountryTargeting = Field(default_factory=MaxCountryTargeting)


class MaxNetworkBindingSpec(BaseModel):
    ad_unit_id: str
    audience_role: str  # e.g. int_old, int_new, native
    network_key: str  # e.g. MINTEGRAL_BIDDING, FYBER_NETWORK
    ad_network_app_id: str
    ad_network_ad_unit_id: str
    ad_network_app_key: str = ""
    cpm: float | None = None
    bid_floors: list[MaxBidFloorSpec] = Field(default_factory=list)
    countries: MaxCountryTargeting = Field(default_factory=MaxCountryTargeting)
    extra_parameters: dict[str, Any] = Field(default_factory=dict)
    disabled: bool = False


# ---------------------------------------------------------------------------
# Base Adapter Classes & Registry
# ---------------------------------------------------------------------------


@dataclass
class AdapterContext:
    """Shared runtime dependencies injected into every platform adapter."""

    account_id: int
    credentials: dict[str, Any] = field(default_factory=dict)
    write_policy: WritePolicyConfig = field(default_factory=WritePolicyConfig)
    auth: AuthMiddleware = field(default_factory=AuthMiddleware)
    rate_limiter: RateLimiter = field(default_factory=TokenBucketRateLimiter)
    http_client: httpx.AsyncClient | None = None
    disabled_platforms: tuple[str, ...] = ("meta", "moloco")
    on_session_refreshed: Callable[[dict[str, Any]], None] | None = None


class BasePlatformAdapter:
    """Common base for all aggregator and ad network adapters."""

    capabilities: PlatformCapabilities

    def __init__(self, ctx: AdapterContext) -> None:
        self.ctx = ctx

    @property
    def platform(self) -> str:
        return self.capabilities.platform

    def _require_write(self, action: str) -> None:
        enforce_platform_enabled(self.platform, self.ctx.disabled_platforms)
        enforce_write_enabled(self.ctx.write_policy, action=f"{self.platform}.{action}")

    async def _pace(self) -> None:
        await self.ctx.rate_limiter.acquire(f"{self.platform}:{self.ctx.account_id}")

    def _client(self) -> tuple[httpx.AsyncClient, bool]:
        if self.ctx.http_client is not None:
            return self.ctx.http_client, False
        return httpx.AsyncClient(timeout=30.0), True


class BaseAggregatorAdapter(BasePlatformAdapter):
    """Marker base class for TopOn, AdMob, and MAX."""


class BaseNetworkAdapter(BasePlatformAdapter):
    """Marker base class for the 9 active ad networks."""


class PlatformRegistry:
    """Registry mapping canonical platform IDs to adapter classes."""

    def __init__(self) -> None:
        self._classes: dict[str, type[BasePlatformAdapter]] = {}

    def register(self, adapter_cls: type[BasePlatformAdapter]) -> type[BasePlatformAdapter]:
        plat = adapter_cls.capabilities.platform
        self._classes[plat] = adapter_cls
        return adapter_cls

    def get(self, platform: str) -> type[BasePlatformAdapter]:
        key = platform.strip().lower()
        if key not in self._classes:
            raise ValidationBlockedError(f"No adapter registered for platform {platform!r}")
        return self._classes[key]

    def list_platforms(self) -> list[str]:
        return sorted(self._classes)

    def create(self, platform: str, ctx: AdapterContext) -> BasePlatformAdapter:
        cls = self.get(platform)
        return cls(ctx)
