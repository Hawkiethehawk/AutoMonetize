"""Secondary console views: read-only app ledger (with delisted toggle), system & audit logs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel

from aumo import __version__
from aumo.api.deps import ApiContext, get_ctx
from aumo.storage.repositories import AppRepo, AssetRepo, AuditRepo

router = APIRouter(tags=["system"])
health_router = APIRouter(tags=["health"])


class DelistedPatchBody(BaseModel):
    is_delisted: bool


@health_router.get("/api/system/health")
def system_health(ctx: ApiContext = Depends(get_ctx)) -> dict[str, Any]:
    tables = ctx.db.list_tables()
    static_index = Path(__file__).resolve().parent.parent / "static" / "index.html"
    return {
        "status": "ok",
        "version": __version__,
        "db_initialized": ctx.db.db_path.exists(),
        "table_count": len(tables),
        "write_enabled": ctx.ext_cfg.write_policy.enabled,
        "key_backend": ctx.settings.key_backend,
        "auth_required": bool(ctx.settings.api_token.strip()),
        "static_ui_ready": static_index.exists(),
    }


@router.get("/api/system/config-summary")
def config_summary(ctx: ApiContext = Depends(get_ctx)) -> dict[str, Any]:
    cfg = ctx.ext_cfg
    return {
        "instance_name": cfg.instance_name,
        "default_regular_game_profile": cfg.default_regular_game_profile,
        "write_policy": cfg.write_policy.model_dump(),
        "platform_policies": cfg.platform_policies.model_dump(),
        "monety": {
            "analytics_db_path": cfg.monety.analytics_db_path,
            "monitors_dir": cfg.monety.monitors_dir,
            "default_adx_scope": cfg.monety.default_adx_scope,
        },
        "tools_engine": {
            "api_base_url_configured": bool(cfg.tools_engine.api_base_url.strip()),
            "config_base_url_configured": bool(cfg.tools_engine.config_base_url.strip()),
            "verify_base_url_configured": bool(cfg.tools_engine.verify_base_url.strip()),
            "session_file": cfg.tools_engine.session_file,
        },
        "feishu_demand_tables": sorted(cfg.feishu.demand_tables.keys()),
    }


@router.get("/api/system/audit-logs")
def audit_logs(
    limit: int = Query(default=50, ge=1, le=200),
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    rows = AuditRepo(ctx.db).recent(limit=limit)
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        raw_detail = item.pop("detail_json", "{}") or "{}"
        try:
            item["detail"] = json.loads(str(raw_detail))
        except json.JSONDecodeError:
            item["detail"] = {"raw": str(raw_detail)}
        out.append(item)
    return {"count": len(out), "logs": out}


@router.get("/api/apps")
def list_apps(
    include_delisted: bool = Query(default=True),
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    apps = AppRepo(ctx.db).list_apps()
    if not include_delisted:
        apps = [a for a in apps if not a["is_delisted"]]
    with ctx.db.connect() as conn:
        counts = conn.execute(
            "SELECT app_id, COUNT(*) AS cnt FROM app_platform_assets GROUP BY app_id;"
        ).fetchall()
    asset_counts = {int(r["app_id"]): int(r["cnt"]) for r in counts}
    for app in apps:
        app["asset_count"] = asset_counts.get(int(app["id"]), 0)
    return {"count": len(apps), "apps": apps}


@router.get("/api/apps/{package_name}/assets")
def app_assets(
    package_name: str,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    app_row = AppRepo(ctx.db).get_by_package(package_name)
    if app_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"App {package_name!r} not found",
        )
    app_row["is_delisted"] = bool(app_row["is_delisted"])
    app_row["metadata"] = json.loads(app_row.pop("metadata_json", "{}") or "{}")
    assets = AssetRepo(ctx.db).list_for_app(int(app_row["id"]))
    for asset in assets:
        raw_payload = asset.pop("payload_json", "{}") or "{}"
        try:
            asset["payload"] = json.loads(str(raw_payload))
        except json.JSONDecodeError:
            asset["payload"] = {}
    return {"app": app_row, "count": len(assets), "assets": assets}


@router.patch("/api/apps/{package_name}/delisted")
def toggle_app_delisted(
    package_name: str,
    body: DelistedPatchBody,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    updated = AppRepo(ctx.db).set_delisted(package_name, body.is_delisted)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"App {package_name!r} not found",
        )
    AuditRepo(ctx.db).record(
        action="app.delisted.toggle",
        target_type="app",
        target_id=package_name,
        status="ok",
        actor="webui",
        detail={"is_delisted": body.is_delisted},
    )
    return {"app": updated}
