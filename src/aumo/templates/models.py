"""Pydantic models for the 5-layer composable atomic template system."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from aumo.core.models import AdFormat, MixFormat


class L1AccountProfileSpec(BaseModel):
    """Layer 1 atom: category -> multi-entity account profile reference."""

    profile_slug: str
    category: str
    default_mediation: str
    platform_bindings: dict[str, str] = Field(default_factory=dict)


class PlacementUnitTemplate(BaseModel):
    """Single placement or MAX role definition inside an L2 atom."""

    role: str
    name_template: str
    ad_format: AdFormat
    is_shared: bool = False
    template_size: str = "custom_template_1"
    wave: int = 1


class L2PlacementSpec(BaseModel):
    """Layer 2 atom: aggregator placements or MAX roles."""

    aggregator: str
    units: list[PlacementUnitTemplate] = Field(default_factory=list)


class TrafficGroupEntry(BaseModel):
    """Single regional / audience traffic group definition."""

    name: str
    priority: int
    countries: list[str] = Field(default_factory=list)
    exclude_countries: bool = False
    install_age_op: int | None = None  # 8=new, 7=old
    install_age_hours: int | None = None


class L3TrafficGroupSpec(BaseModel):
    """Layer 3 atom: base regional groups (e.g., Base 9) or regional split extensions."""

    kind: str = "base"  # base | extension
    groups: list[TrafficGroupEntry] = Field(default_factory=list)


class SourceFloorEntry(BaseModel):
    """Single ad source + floor ladder spec supporting native `mix_format`."""

    placement_role: str
    network_platform: str
    traffic_group: str = ""
    nw_firm_id: int | None = None
    bidding: bool = True
    mix_format: MixFormat = MixFormat.NONE
    count: int = 1
    floors_usd: list[float | None] = Field(default_factory=list)
    setup_sw: int = 1


class L4SourceFloorSpec(BaseModel):
    """Layer 4 atom: ad sources, floor ladders, and mixed-format specs."""

    aggregator: str
    sources: list[SourceFloorEntry] = Field(default_factory=list)


class L5ToolsSpaceSpec(BaseModel):
    """Layer 5 atom: Tools Engine V3/V4/V5 space card template (RIDs stripped)."""

    config_version: int = 5
    cha: str = ""
    organic_splash_only_31000003: bool = True
    organic_only_31000003: bool = False
    cards: list[dict[str, Any]] = Field(default_factory=list)


class TemplateBundleSpec(BaseModel):
    """Composable blueprint referencing versioned atoms across all 5 layers."""

    bundle_key: str
    version: int = 1
    name: str
    category: str = ""
    mediation_platforms: list[str] = Field(default_factory=list)
    l1_profile_ref: str = ""
    l2_placement_refs: list[str] = Field(default_factory=list)
    l3_traffic_group_refs: list[str] = Field(default_factory=list)
    l4_source_floor_refs: list[str] = Field(default_factory=list)
    l5_tools_space_refs: list[str] = Field(default_factory=list)
