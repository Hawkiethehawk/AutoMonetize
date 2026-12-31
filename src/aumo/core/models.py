"""Canonical cross-layer domain models and CLI output contract."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class AggregatorId(StrEnum):
    """Supported mediation aggregator platforms."""

    TOPON = "topon"
    ADMOB = "admob"
    MAX = "max"


class NetworkId(StrEnum):
    """Active ad network platforms (Meta/Moloco/Xiaomi excluded per D7)."""

    MINTEGRAL = "mintegral"
    PANGLE = "pangle"
    BIGO = "bigo"
    LIFTOFF = "liftoff"
    BIDMACHINE = "bidmachine"
    KWAI = "kwai"
    UNITY = "unity"
    DT_EXCHANGE = "dt_exchange"
    ADMOB_SOURCE = "admob_source"


class PlatformId(StrEnum):
    """Unified platform identifier spanning aggregators and ad networks."""

    TOPON = "topon"
    ADMOB = "admob"
    MAX = "max"
    MINTEGRAL = "mintegral"
    PANGLE = "pangle"
    BIGO = "bigo"
    LIFTOFF = "liftoff"
    BIDMACHINE = "bidmachine"
    KWAI = "kwai"
    UNITY = "unity"
    DT_EXCHANGE = "dt_exchange"


class AdFormat(StrEnum):
    """Canonical ad format identifiers across platforms."""

    APP_OPEN = "app_open"
    INTERSTITIAL = "interstitial"
    REWARDED = "rewarded"
    BANNER = "banner"
    NATIVE = "native"
    MREC = "mrec"


class MixFormat(StrEnum):
    """Cross-network mixed ad format semantics (e.g. splash-mixed-interstitial)."""

    NONE = "none"
    SPLASH_MIX_INTERSTITIAL = "splash_mix_interstitial"  # e.g. Mintegral mix_format=3
    SPLASH = "splash"  # e.g. Mintegral mix_format=4


class AssetLayer(StrEnum):
    """Normalized asset hierarchy stored in `app_platform_assets`."""

    L1_APP = "l1_app"
    L2_UNIT = "l2_unit"
    L3_BINDING = "l3_binding"
    L3_GROUP = "l3_group"
    L3_SOURCE = "l3_source"


class TemplateLayer(StrEnum):
    """Five-layer composable atomic template layers."""

    L1_ACCOUNT_PROFILE = "l1_account_profile"
    L2_PLACEMENT = "l2_placement"
    L3_TRAFFIC_GROUP = "l3_traffic_group"
    L4_SOURCE_FLOOR = "l4_source_floor"
    L5_TOOLS_SPACE = "l5_tools_space"


class AuthTier(StrEnum):
    """Unified authentication/re-login tier in AuthMiddleware."""

    TIER_0_STATIC_KEY = "tier0_static_key"
    TIER_1_API_TOKEN_REFRESH = "tier1_api_token_refresh"
    TIER_2_BROWSER_SILENT_RELOGIN = "tier2_browser_silent_relogin"
    TIER_3_HUMAN_GATE = "tier3_human_gate"


class PlatformAppInfo(BaseModel):
    """Minimal L1 aggregator app descriptor passed into `L2PlacementsReady`."""

    platform: AggregatorId
    app_id: str
    app_key: str = ""
    sdk_key_ref: str = ""


class L2PlacementsReady(BaseModel):
    """Immutable pure-data milestone contract enabling `Tools || L3` parallelism.

    Contains ZERO dependency on L3 traffic groups, ad sources, or legacy DAG state.
    """

    product_id: str
    package_name: str
    internal_code: str = ""
    mediation_platforms: list[AggregatorId]
    platform_apps: dict[str, PlatformAppInfo] = Field(default_factory=dict)
    l2_units_by_role: dict[str, str] = Field(default_factory=dict)
    market_platforms: list[str] = Field(default_factory=list)
    config_version: int = 5
    cha: str = ""
    sub_id: str = ""


class CliBlocker(BaseModel):
    """Structured external blocker entry in CLI JSON responses."""

    kind: str
    platform: str = ""
    account_id: int | None = None
    message: str


class CliResult(BaseModel):
    """Uniform JSON envelope emitted by every `aumo <domain> <action> --json` command."""

    status: Literal["ok", "waiting_human", "blocked", "uncertain", "in_progress", "error"]
    plan_id: str | None = None
    summary: dict[str, Any] = Field(default_factory=dict)
    next_action: str | None = None
    should_report_progress: bool = False
    elapsed_seconds: float | None = None
    external_blockers: list[CliBlocker] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
