"""Pure-function extractor converting legacy presets/records into sanitized 5-layer atoms."""

from __future__ import annotations

from typing import Any

from aumo.core.models import AdFormat, MixFormat
from aumo.templates.models import (
    L2PlacementSpec,
    L3TrafficGroupSpec,
    L4SourceFloorSpec,
    PlacementUnitTemplate,
    SourceFloorEntry,
    TrafficGroupEntry,
)


def _infer_format(raw: str) -> AdFormat:
    val = raw.strip().lower()
    if "open" in val or "splash" in val:
        return AdFormat.APP_OPEN
    if "reward" in val or "video" in val:
        return AdFormat.REWARDED
    if "banner" in val:
        return AdFormat.BANNER
    if "native" in val:
        return AdFormat.NATIVE
    return AdFormat.INTERSTITIAL


def extract_atoms_from_legacy_preset(
    *,
    atom_prefix: str,
    aggregator: str,
    preset_config: dict[str, Any],
) -> dict[str, Any]:
    """Decompose a legacy monolithic aggregation preset JSON into L2/L3/L4 atoms."""
    units: list[PlacementUnitTemplate] = []
    sources: list[SourceFloorEntry] = []

    for idx, p in enumerate(preset_config.get("placements") or [], start=1):
        role = str(p.get("role") or p.get("key") or f"slot_{idx}")
        name = str(p.get("name") or role)
        fmt = _infer_format(str(p.get("ad_format") or p.get("format") or name))
        is_shared = bool(p.get("is_shared") or "share" in name.lower())
        units.append(
            PlacementUnitTemplate(
                role=role,
                name_template=name,
                ad_format=fmt,
                is_shared=is_shared,
                wave=int(p.get("wave") or 1),
            )
        )
        for s in p.get("sources") or []:
            mix_raw = s.get("mix_format")
            mix_fmt = (
                MixFormat.SPLASH_MIX_INTERSTITIAL
                if mix_raw == 3
                else MixFormat.SPLASH
                if mix_raw == 4
                else MixFormat.NONE
            )
            sources.append(
                SourceFloorEntry(
                    placement_role=role,
                    network_platform=str(s.get("platform") or s.get("network") or "unknown"),
                    nw_firm_id=int(s["nw_firm_id"]) if s.get("nw_firm_id") is not None else None,
                    bidding=bool(s.get("bidding", True)),
                    mix_format=mix_fmt,
                    count=int(s.get("count") or 1),
                    floors_usd=list(s.get("floors") or []),
                    setup_sw=1,  # Always enforce enabled on extracted templates.
                )
            )

    groups: list[TrafficGroupEntry] = []
    for pri, g in enumerate(preset_config.get("traffic_groups") or [], start=1):
        groups.append(
            TrafficGroupEntry(
                name=str(g.get("name") or f"group_{pri}"),
                priority=int(g.get("priority") or pri),
                countries=list(g.get("countries") or []),
            )
        )

    return {
        f"{atom_prefix}-l2": {
            "layer": "l2_placement",
            "spec": L2PlacementSpec(aggregator=aggregator, units=units).model_dump(),
        },
        f"{atom_prefix}-l3": {
            "layer": "l3_traffic_group",
            "spec": L3TrafficGroupSpec(kind="base", groups=groups).model_dump(),
        },
        f"{atom_prefix}-l4": {
            "layer": "l4_source_floor",
            "spec": L4SourceFloorSpec(aggregator=aggregator, sources=sources).model_dump(),
        },
    }
