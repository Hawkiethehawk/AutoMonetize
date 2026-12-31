"""Secondary console views: read-only app ledger (with delisted toggle), system & audit logs."""

from __future__ import annotations

import concurrent.futures
import json
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel

from aumo import __version__
from aumo.api.deps import ApiContext, get_ctx
from aumo.storage.repositories import AppRepo, AssetRepo, AuditRepo

router = APIRouter(tags=["system"])
health_router = APIRouter(tags=["health"])


VALID_CATEGORIES = frozenset(
    {"", "regular_game", "reward_game", "pdf", "qr", "wallpaper", "download", "utility"}
)


class DelistedPatchBody(BaseModel):
    is_delisted: bool


class CategoryPatchBody(BaseModel):
    category: str


def _infer_category(internal_code: str) -> str:
    low = (internal_code or "").lower()
    if low.startswith("wzb-"):
        return "reward_game"
    if low.startswith("ngb-h5") or "-game-" in low:
        return "regular_game"
    if "pdf" in low:
        return "pdf"
    if "-qr-" in low or low.startswith("ngb-qr"):
        return "qr"
    if "wallpaper" in low:
        return "wallpaper"
    if "download" in low:
        return "download"
    return ""


def _probe_gp_status(package_name: str, *, timeout: float = 10.0) -> int | str:
    """Read-only probe of public Google Play details page (auto proxy / direct fallback)."""
    url = f"https://play.google.com/store/apps/details?id={package_name}&hl=en&gl=US"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        },
    )
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return int(getattr(resp, "status", 200))
        except urllib.error.HTTPError as exc:
            return int(exc.code)
        except Exception as exc:
            if attempt == 0:
                time.sleep(0.4)
                continue
            return f"error:{type(exc).__name__}"
    return "error:unknown"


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
        if not str(app.get("category") or "").strip():
            app["category"] = _infer_category(str(app.get("internal_code") or ""))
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


@router.patch("/api/apps/{package_name}/category")
def update_app_category(
    package_name: str,
    body: CategoryPatchBody,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    category = body.category.strip()
    if category not in VALID_CATEGORIES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"Invalid category {category!r}; expected one of {sorted(VALID_CATEGORIES)}",
        )
    now = datetime.now(UTC).isoformat()
    with ctx.db.transaction() as conn:
        cur = conn.execute(
            "UPDATE apps SET category = ?, updated_at = ? WHERE package_name = ?;",
            (category, now, package_name),
        )
    if cur.rowcount == 0:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"App {package_name!r} not found",
        )
    updated = AppRepo(ctx.db).get_by_package(package_name) or {}
    if updated:
        updated["is_delisted"] = bool(updated.get("is_delisted"))
        updated["metadata"] = json.loads(updated.pop("metadata_json", "{}") or "{}")
    AuditRepo(ctx.db).record(
        action="app.category.update",
        target_type="app",
        target_id=package_name,
        status="ok",
        actor="webui",
        detail={"category": category},
    )
    return {"app": updated}


@router.post("/api/apps/check-gp-status")
def check_gp_status(
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    """Read-only Google Play availability check with 2x HTTP 404 confirmation."""
    repo = AppRepo(ctx.db)
    apps = repo.list_apps()
    pkgs = [str(a["package_name"]) for a in apps]
    if not pkgs:
        return {
            "checked": 0,
            "live": 0,
            "delisted": 0,
            "needs_review": [],
            "updated_delisted": [],
            "updated_relisted": [],
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(pkgs))) as ex:
        first_results = dict(zip(pkgs, ex.map(_probe_gp_status, pkgs), strict=True))

    recheck_pkgs = [pkg for pkg, code in first_results.items() if code == 404]
    second_results: dict[str, int | str] = {}
    if recheck_pkgs:
        time.sleep(1.5)
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(recheck_pkgs))) as ex:
            second_results = dict(zip(recheck_pkgs, ex.map(_probe_gp_status, recheck_pkgs), strict=True))

    live = 0
    delisted = 0
    needs_review: list[str] = []
    updated_delisted: list[str] = []
    updated_relisted: list[str] = []

    for app in apps:
        pkg = str(app["package_name"])
        was_delisted = bool(app["is_delisted"])
        first_code = first_results[pkg]
        if first_code == 200:
            live += 1
            if was_delisted:
                repo.set_delisted(pkg, False)
                updated_relisted.append(pkg)
        elif first_code == 404 and second_results.get(pkg) == 404:
            delisted += 1
            if not was_delisted:
                repo.set_delisted(pkg, True)
                updated_delisted.append(pkg)
        else:
            needs_review.append(pkg)

    AuditRepo(ctx.db).record(
        action="app.gp_status.sync",
        target_type="apps",
        target_id="all",
        status="ok",
        actor="webui",
        detail={
            "checked": len(pkgs),
            "live": live,
            "delisted": delisted,
            "needs_review_count": len(needs_review),
            "updated_delisted": updated_delisted,
            "updated_relisted": updated_relisted,
        },
    )
    return {
        "checked": len(pkgs),
        "live": live,
        "delisted": delisted,
        "needs_review": needs_review,
        "updated_delisted": updated_delisted,
        "updated_relisted": updated_relisted,
    }
