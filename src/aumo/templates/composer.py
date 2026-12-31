"""Composable 5-layer template resolver & structured diff generator."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from aumo.core.errors import ValidationBlockedError
from aumo.templates.models import (
    L2PlacementSpec,
    L3TrafficGroupSpec,
    L4SourceFloorSpec,
    L5ToolsSpaceSpec,
    PlacementUnitTemplate,
    SourceFloorEntry,
    TemplateBundleSpec,
    TrafficGroupEntry,
)


class ResolvedBundle(BaseModel):
    """Executable flattened blueprint composed from 5 atomic layers."""

    bundle_key: str
    version: int
    category: str
    mediation_platforms: list[str]
    profile_ref: str = ""
    placements: list[PlacementUnitTemplate] = Field(default_factory=list)
    traffic_groups: list[TrafficGroupEntry] = Field(default_factory=list)
    sources: list[SourceFloorEntry] = Field(default_factory=list)
    tools_specs: list[L5ToolsSpaceSpec] = Field(default_factory=list)


class TemplateComposer:
    """Resolves versioned atom references (e.g., `atom-key@1`) into a `ResolvedBundle`."""

    @staticmethod
    def _lookup(atoms: dict[str, dict[str, Any]], ref: str, *, expected_layer: str) -> dict[str, Any]:
        key = ref.split("@", 1)[0]
        atom = atoms.get(ref) or atoms.get(key)
        if atom is None:
            raise ValidationBlockedError(
                f"Template atom reference {ref!r} not found (layer={expected_layer})"
            )
        if atom.get("layer") != expected_layer:
            raise ValidationBlockedError(
                f"Template atom {ref!r} belongs to layer {atom.get('layer')!r}, expected {expected_layer!r}"
            )
        return dict(atom.get("spec") or {})

    @classmethod
    def compose(
        cls,
        bundle: TemplateBundleSpec,
        atom_map: dict[str, dict[str, Any]],
    ) -> ResolvedBundle:
        """Merge Base + Extension atoms cleanly (e.g. Base 9 + regional split -> 19 groups)."""
        placements: list[PlacementUnitTemplate] = []
        seen_roles: set[str] = set()
        for ref in bundle.l2_placement_refs:
            spec = L2PlacementSpec.model_validate(cls._lookup(atom_map, ref, expected_layer="l2_placement"))
            for unit in spec.units:
                if unit.role not in seen_roles:
                    placements.append(unit)
                    seen_roles.add(unit.role)

        groups_by_name: dict[str, TrafficGroupEntry] = {}
        for ref in bundle.l3_traffic_group_refs:
            gspec = L3TrafficGroupSpec.model_validate(
                cls._lookup(atom_map, ref, expected_layer="l3_traffic_group")
            )
            for grp in gspec.groups:
                groups_by_name[grp.name] = grp
        traffic_groups = sorted(groups_by_name.values(), key=lambda g: (g.priority, g.name))

        sources: list[SourceFloorEntry] = []
        for ref in bundle.l4_source_floor_refs:
            sspec = L4SourceFloorSpec.model_validate(
                cls._lookup(atom_map, ref, expected_layer="l4_source_floor")
            )
            sources.extend(sspec.sources)

        tools_specs: list[L5ToolsSpaceSpec] = []
        for ref in bundle.l5_tools_space_refs:
            tspec = L5ToolsSpaceSpec.model_validate(
                cls._lookup(atom_map, ref, expected_layer="l5_tools_space")
            )
            tools_specs.append(tspec)

        return ResolvedBundle(
            bundle_key=bundle.bundle_key,
            version=bundle.version,
            category=bundle.category,
            mediation_platforms=list(bundle.mediation_platforms),
            profile_ref=bundle.l1_profile_ref,
            placements=placements,
            traffic_groups=traffic_groups,
            sources=sources,
            tools_specs=tools_specs,
        )


def diff_specs(before: dict[str, Any], after: dict[str, Any], *, prefix: str = "") -> list[dict[str, Any]]:
    """Compute human-readable structured diffs for modify/delete confirmations (D11)."""
    diffs: list[dict[str, Any]] = []
    keys = sorted(set(before.keys()) | set(after.keys()))
    for k in keys:
        path = f"{prefix}.{k}" if prefix else k
        in_b = k in before
        in_a = k in after
        if in_b and not in_a:
            diffs.append({"path": path, "op": "remove", "old": before[k], "new": None})
        elif in_a and not in_b:
            diffs.append({"path": path, "op": "add", "old": None, "new": after[k]})
        else:
            vb, va = before[k], after[k]
            if isinstance(vb, dict) and isinstance(va, dict):
                diffs.extend(diff_specs(vb, va, prefix=path))
            elif vb != va:
                diffs.append({"path": path, "op": "replace", "old": vb, "new": va})
    return diffs
