"""5-layer atomic template center, diff inspector, and blueprint composer routes."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, ValidationError

from aumo.api.deps import ApiContext, get_ctx
from aumo.core.errors import ValidationBlockedError
from aumo.storage.repositories import AuditRepo, TemplateRepo
from aumo.templates.composer import TemplateComposer, diff_specs
from aumo.templates.models import (
    L1AccountProfileSpec,
    L2PlacementSpec,
    L3TrafficGroupSpec,
    L4SourceFloorSpec,
    L5ToolsSpaceSpec,
    TemplateBundleSpec,
)

router = APIRouter(prefix="/api/templates", tags=["templates"])

_LAYER_MODELS: dict[str, type[BaseModel]] = {
    "l1_account_profile": L1AccountProfileSpec,
    "l2_placement": L2PlacementSpec,
    "l3_traffic_group": L3TrafficGroupSpec,
    "l4_source_floor": L4SourceFloorSpec,
    "l5_tools_space": L5ToolsSpaceSpec,
}


class AtomSaveBody(BaseModel):
    atom_key: str = Field(min_length=1)
    layer: str = Field(min_length=1)
    name: str = Field(min_length=1)
    platform: str = ""
    version: int = Field(default=1, ge=1)
    is_active: bool = True
    spec: dict[str, Any] = Field(default_factory=dict)
    original_atom_key: str | None = None
    original_version: int | None = None


class DiffBody(BaseModel):
    before: dict[str, Any] = Field(default_factory=dict)
    after: dict[str, Any] = Field(default_factory=dict)


class BundleSaveBody(BaseModel):
    bundle_key: str = Field(min_length=1)
    name: str = Field(min_length=1)
    category: str = ""
    version: int = Field(default=1, ge=1)
    mediation_platforms: list[str] = Field(default_factory=list)
    atom_refs: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True


@router.get("/atoms")
def list_atoms(
    layer: str | None = Query(default=None),
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    atoms = TemplateRepo(ctx.db).list_atoms(layer=layer or None)
    return {"count": len(atoms), "atoms": atoms}


@router.post("/atoms", status_code=status.HTTP_201_CREATED)
def save_atom(
    body: AtomSaveBody,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    model_cls = _LAYER_MODELS.get(body.layer)
    if model_cls is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid atom layer {body.layer!r}; expected one of {sorted(_LAYER_MODELS)}",
        )
    try:
        validated = model_cls.model_validate(body.spec).model_dump(mode="json")
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"layer": body.layer, "errors": exc.errors()},
        ) from exc

    orig_key = (body.original_atom_key or "").strip()
    orig_ver = int(body.original_version) if body.original_version is not None else body.version
    is_rename = bool(orig_key) and (orig_key, orig_ver) != (body.atom_key, body.version)

    if is_rename:
        now = datetime.now(UTC).isoformat()
        with ctx.db.transaction() as conn:
            conflict = conn.execute(
                "SELECT id FROM template_atoms WHERE atom_key = ? AND version = ?;",
                (body.atom_key, body.version),
            ).fetchone()
            if conflict is not None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Atom {body.atom_key}@{body.version} already exists",
                )
            cur = conn.execute(
                """
                UPDATE template_atoms
                SET atom_key = ?, version = ?, layer = ?, name = ?, platform = ?,
                    spec_json = ?, is_active = ?, updated_at = ?
                WHERE atom_key = ? AND version = ?;
                """,
                (
                    body.atom_key,
                    body.version,
                    body.layer,
                    body.name,
                    body.platform,
                    json.dumps(validated, ensure_ascii=False),
                    int(body.is_active),
                    now,
                    orig_key,
                    orig_ver,
                ),
            )
            if cur.rowcount == 0:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Atom {orig_key}@{orig_ver} not found",
                )
            old_ref = f"{orig_key}@{orig_ver}"
            new_ref = f"{body.atom_key}@{body.version}"
            brows = conn.execute(
                "SELECT id, atom_refs_json FROM template_bundles;"
            ).fetchall()
            for brow in brows:
                raw_refs = str(brow["atom_refs_json"] or "{}")
                try:
                    refs = json.loads(raw_refs)
                except json.JSONDecodeError:
                    continue
                if not isinstance(refs, dict):
                    continue
                changed = False
                for field in (
                    "l2_placement_refs",
                    "l3_traffic_group_refs",
                    "l4_source_floor_refs",
                    "l5_tools_space_refs",
                ):
                    items = refs.get(field)
                    if not isinstance(items, list):
                        continue
                    next_items = [
                        new_ref if item in (old_ref, orig_key) else item
                        for item in items
                    ]
                    if next_items != items:
                        refs[field] = next_items
                        changed = True
                if changed:
                    conn.execute(
                        "UPDATE template_bundles SET atom_refs_json = ?, updated_at = ? WHERE id = ?;",
                        (json.dumps(refs, ensure_ascii=False), now, int(brow["id"])),
                    )
            row = conn.execute(
                "SELECT * FROM template_atoms WHERE atom_key = ? AND version = ?;",
                (body.atom_key, body.version),
            ).fetchone()
        saved = dict(row) if row is not None else {}
        saved["spec"] = json.loads(saved.pop("spec_json", "{}") or "{}")
        saved["is_active"] = bool(saved.get("is_active"))
        AuditRepo(ctx.db).record(
            action="template.atom.save",
            target_type="template_atom",
            target_id=f"{body.atom_key}@{body.version}",
            status="ok",
            actor="webui",
            detail={
                "layer": body.layer,
                "platform": body.platform,
                "renamed_from": old_ref,
            },
        )
        return {"atom": saved}

    saved = TemplateRepo(ctx.db).save_atom(
        atom_key=body.atom_key,
        layer=body.layer,
        name=body.name,
        platform=body.platform,
        version=body.version,
        spec=validated,
        is_active=body.is_active,
    )
    saved["spec"] = json.loads(saved.pop("spec_json", "{}") or "{}")
    saved["is_active"] = bool(saved["is_active"])
    AuditRepo(ctx.db).record(
        action="template.atom.save",
        target_type="template_atom",
        target_id=f"{body.atom_key}@{body.version}",
        status="ok",
        actor="webui",
        detail={"layer": body.layer, "platform": body.platform},
    )
    return {"atom": saved}


@router.delete("/atoms/{atom_key}/{version}")
def delete_atom(
    atom_key: str,
    version: int,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    deleted = TemplateRepo(ctx.db).delete_atom(atom_key, version)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Atom {atom_key}@{version} not found",
        )
    AuditRepo(ctx.db).record(
        action="template.atom.delete",
        target_type="template_atom",
        target_id=f"{atom_key}@{version}",
        status="ok",
        actor="webui",
    )
    return {"deleted": True, "atom_key": atom_key, "version": version}


@router.post("/diff")
def compute_diff(body: DiffBody) -> dict[str, Any]:
    diffs = diff_specs(body.before, body.after)
    return {"diff_count": len(diffs), "diffs": diffs}


@router.get("/bundles")
def list_bundles(ctx: ApiContext = Depends(get_ctx)) -> dict[str, Any]:
    bundles = TemplateRepo(ctx.db).list_bundles()
    return {"count": len(bundles), "bundles": bundles}


@router.post("/bundles", status_code=status.HTTP_201_CREATED)
def save_bundle(
    body: BundleSaveBody,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    saved = TemplateRepo(ctx.db).save_bundle(
        bundle_key=body.bundle_key,
        name=body.name,
        category=body.category,
        version=body.version,
        mediation_platforms=body.mediation_platforms,
        atom_refs=body.atom_refs,
        is_active=body.is_active,
    )
    saved["mediation_platforms"] = json.loads(saved.pop("mediation_platforms_json", "[]") or "[]")
    saved["atom_refs"] = json.loads(saved.pop("atom_refs_json", "{}") or "{}")
    saved["is_active"] = bool(saved["is_active"])
    AuditRepo(ctx.db).record(
        action="template.bundle.save",
        target_type="template_bundle",
        target_id=f"{body.bundle_key}@{body.version}",
        status="ok",
        actor="webui",
        detail={"category": body.category, "mediation_platforms": body.mediation_platforms},
    )
    return {"bundle": saved}


@router.delete("/bundles/{bundle_key}/{version}")
def delete_bundle(
    bundle_key: str,
    version: int,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    deleted = TemplateRepo(ctx.db).delete_bundle(bundle_key, version)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Bundle {bundle_key}@{version} not found",
        )
    AuditRepo(ctx.db).record(
        action="template.bundle.delete",
        target_type="template_bundle",
        target_id=f"{bundle_key}@{version}",
        status="ok",
        actor="webui",
    )
    return {"deleted": True, "bundle_key": bundle_key, "version": version}


@router.post("/bundles/{bundle_key}/compose")
def compose_bundle(
    bundle_key: str,
    version: int | None = Query(default=None),
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    repo = TemplateRepo(ctx.db)
    bundle_row = repo.get_bundle(bundle_key, version=version)
    if bundle_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Bundle {bundle_key!r} not found",
        )
    refs = dict(bundle_row.get("atom_refs") or {})
    spec = TemplateBundleSpec(
        bundle_key=str(bundle_row["bundle_key"]),
        version=int(bundle_row["version"]),
        name=str(bundle_row["name"]),
        category=str(bundle_row.get("category") or ""),
        mediation_platforms=list(bundle_row.get("mediation_platforms") or []),
        l1_profile_ref=str(refs.get("l1_profile_ref") or ""),
        l2_placement_refs=list(refs.get("l2_placement_refs") or []),
        l3_traffic_group_refs=list(refs.get("l3_traffic_group_refs") or []),
        l4_source_floor_refs=list(refs.get("l4_source_floor_refs") or []),
        l5_tools_space_refs=list(refs.get("l5_tools_space_refs") or []),
    )
    atom_map: dict[str, dict[str, Any]] = {}
    for atom in repo.list_atoms():
        key = str(atom["atom_key"])
        ver = int(atom["version"])
        atom_map[f"{key}@{ver}"] = atom
        atom_map.setdefault(key, atom)
    try:
        resolved = TemplateComposer.compose(spec, atom_map)
    except ValidationBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=exc.to_dict()) from exc
    return {"resolved": resolved.model_dump(mode="json")}
