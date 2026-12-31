"""Secondary console views: read-only app ledger (with delisted toggle), system & audit logs."""

from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, ValidationError

from aumo import __version__
from aumo.api.deps import ApiContext, get_ctx
from aumo.api.routes.templates import _LAYER_MODELS
from aumo.core.config import ExternalYamlConfig
from aumo.storage.repositories import AppRepo, AssetRepo, AuditRepo, TemplateRepo
from aumo.templates.models import TemplateBundleSpec

router = APIRouter(tags=["system"])
health_router = APIRouter(tags=["health"])


VALID_CATEGORIES = frozenset(
    {"", "regular_game", "reward_game", "pdf", "qr", "wallpaper", "download", "utility"}
)


class DelistedPatchBody(BaseModel):
    is_delisted: bool


class CategoryPatchBody(BaseModel):
    category: str


class DemandTableEntry(BaseModel):
    app_token: str = ""
    table_id: str = ""
    view_id: str = ""


class SetupConfigBody(BaseModel):
    instance_name: str = Field(default="aumo", min_length=1, max_length=64)
    default_regular_game_profile: str = Field(default="", max_length=128)
    tools_api_base_url: str = Field(default="", max_length=256)
    tools_config_base_url: str = Field(default="", max_length=256)
    tools_verify_base_url: str = Field(default="", max_length=256)
    feishu_base_url: str = Field(default="", max_length=256)
    feishu_demand_tables: dict[str, DemandTableEntry] = Field(default_factory=dict)
    admob_allow_browser: bool = False
    bigo_allow_api_app_create: bool = False
    pangle_l2_mode: str = "browser"


def _candidate_example_templates_dirs(ctx: ApiContext) -> list[Path]:
    repo_root = Path(__file__).resolve().parents[4]
    return [
        repo_root / "config.example" / "templates",
        ctx.settings.config_dir.parent / "config.example" / "templates",
    ]


def _list_example_template_files(ctx: ApiContext) -> list[Path]:
    seen: set[Path] = set()
    files: list[Path] = []
    for directory in _candidate_example_templates_dirs(ctx):
        if not directory.is_dir():
            continue
        for candidate in sorted(directory.glob("*.yaml")):
            resolved = candidate.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            files.append(candidate)
    return files


def _inspect_skills() -> dict[str, Any]:
    home = Path.home()
    roots = [
        home / ".codex" / "skills",
        home / ".claude" / "skills",
        home / ".agents" / "skills",
        home / ".gemini" / "antigravity" / "skills",
        home / ".kettu" / "skills",
    ]
    ops_found: list[str] = []
    mon_found: list[str] = []
    for root in roots:
        if (root / "aumo-ops" / "SKILL.md").is_file():
            ops_found.append(str(root / "aumo-ops"))
        if (root / "aumo-monitor" / "SKILL.md").is_file():
            mon_found.append(str(root / "aumo-monitor"))
    return {
        "aumo_ops_installed": bool(ops_found),
        "aumo_monitor_installed": bool(mon_found),
        "found_paths": ops_found + mon_found,
    }


def _atomic_write_yaml(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    fd, tmp_name = tempfile.mkstemp(prefix=".aumo-setup-", suffix=".yaml", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.replace(tmp_name, path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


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


@router.get("/api/system/setup-status")
def setup_status(ctx: ApiContext = Depends(get_ctx)) -> dict[str, Any]:
    """Read-only first-time deployment readiness summary (never echoes secrets)."""
    cfg = ctx.ext_cfg
    config_path = ctx.settings.config_dir / "aumo.yaml"
    env_path = ctx.settings.config_dir.parent / ".env"
    session_path = Path(cfg.tools_engine.session_file)
    if not session_path.is_absolute():
        session_path = ctx.settings.config_dir.parent / session_path

    with ctx.db.connect() as conn:
        accounts_count = int(conn.execute("SELECT COUNT(*) FROM accounts;").fetchone()[0])
        accounts_with_secrets = int(
            conn.execute("SELECT COUNT(DISTINCT account_id) FROM account_secrets;").fetchone()[0]
        )
        profiles_count = int(conn.execute("SELECT COUNT(*) FROM account_profiles;").fetchone()[0])
        atoms_count = int(conn.execute("SELECT COUNT(*) FROM template_atoms;").fetchone()[0])
        bundles_count = int(conn.execute("SELECT COUNT(*) FROM template_bundles;").fetchone()[0])
        apps_count = int(conn.execute("SELECT COUNT(*) FROM apps;").fetchone()[0])

    master_key_ok = (
        ctx.settings.key_backend.strip().lower() == "keyring"
        or bool(ctx.settings.master_key.strip())
    )
    tools_configured = bool(
        cfg.tools_engine.api_base_url.strip() and cfg.tools_engine.config_base_url.strip()
    )
    demand_tables = {
        k: v.model_dump() for k, v in sorted(cfg.feishu.demand_tables.items())
    }
    feishu_table_count = sum(
        1 for v in demand_tables.values() if v.get("app_token") and v.get("table_id")
    )
    lark_cli_available = shutil.which("lark-cli") is not None
    skills = _inspect_skills()

    example_templates: list[dict[str, Any]] = []
    for tpl_file in _list_example_template_files(ctx):
        try:
            raw = yaml.safe_load(tpl_file.read_text(encoding="utf-8")) or {}
        except Exception:
            continue
        if not isinstance(raw, dict):
            continue
        atoms_raw = raw.get("atoms") or []
        bundle_raw = raw.get("bundle") or {}
        example_templates.append(
            {
                "filename": tpl_file.name,
                "atoms_count": len(atoms_raw) if isinstance(atoms_raw, list) else 0,
                "bundle_key": str(bundle_raw.get("bundle_key") or "")
                if isinstance(bundle_raw, dict)
                else "",
            }
        )

    steps = [
        {
            "key": "base_env",
            "index": 1,
            "title": "运行环境与加密密钥",
            "required": True,
            "status": "ok" if (ctx.db.db_path.exists() and master_key_ok) else "todo",
            "summary": (
                f"主库已就绪，密钥后端：{ctx.settings.key_backend}"
                if (ctx.db.db_path.exists() and master_key_ok)
                else "需配置加密密钥后端（keyring 或 AUMO_MASTER_KEY）"
            ),
            "detail": "默认使用系统 Keyring；容器或共享服务器部署时请在 .env 中设置 AUMO_KEY_BACKEND=env 与 AUMO_MASTER_KEY。",
            "target_page": "setup",
        },
        {
            "key": "config_yaml",
            "index": 2,
            "title": "核心配置文件 config/aumo.yaml",
            "required": True,
            "status": "ok" if config_path.is_file() else "todo",
            "summary": (
                f"已加载：{cfg.instance_name}"
                if config_path.is_file()
                else "尚未创建 config/aumo.yaml，可在本页直接填写并生成"
            ),
            "detail": "保存实例名称、Tools Engine 接口地址、飞书只读需求表及平台策略；外部写入开关仍由 .env 单独控制。",
            "target_page": "setup",
        },
        {
            "key": "accounts",
            "index": 3,
            "title": "平台账号与加密凭据",
            "required": True,
            "status": "ok" if (accounts_count > 0 and accounts_with_secrets > 0) else "todo",
            "summary": (
                f"已录入 {accounts_count} 个账号（其中 {accounts_with_secrets} 个已存凭据）"
                if accounts_count > 0
                else "尚未录入平台账号与 API/登录凭据"
            ),
            "detail": "在「账号管理」按平台录入聚合平台（MAX/TopOn/AdMob）与广告网络账号及 AES-256-GCM 加密凭据。",
            "target_page": "accounts",
        },
        {
            "key": "templates",
            "index": 4,
            "title": "L1 账号组与模板导入",
            "required": True,
            "status": "ok" if (profiles_count > 0 and atoms_count > 0) else "todo",
            "summary": (
                f"已配置 {profiles_count} 个账号组、{atoms_count} 个原子模板、{bundles_count} 套组合蓝图"
                if (profiles_count > 0 or atoms_count > 0)
                else "尚未配置 L1 账号组或导入标准模板"
            ),
            "detail": "先一键导入示例模板（含 MAX 常规游戏标准 15 位 + 8 平台竞价矩阵），再在「模板管理中心」创建并绑定 L1 账号组。",
            "target_page": "templates",
        },
        {
            "key": "integrations",
            "index": 5,
            "title": "Tools Engine 与飞书需求表联动",
            "required": False,
            "status": "ok"
            if (tools_configured and feishu_table_count > 0)
            else ("optional" if tools_configured else "todo"),
            "summary": (
                f"Tools 地址已配，飞书需求表 {feishu_table_count} 张"
                if tools_configured
                else "未配置 Tools Engine 地址（可选同步配置飞书只读需求表）"
            ),
            "detail": "支持配置 Tools Engine 地址（会话由 CLI 登录维护）与多张飞书 Bitable 只读需求表；本机也可通过 lark-cli 只读兜底。",
            "target_page": "setup",
        },
    ]

    needs_initial_setup = accounts_count == 0 or profiles_count == 0
    ready_for_production = all(s["status"] == "ok" for s in steps if s["required"])

    return {
        "needs_initial_setup": needs_initial_setup,
        "ready_for_production": ready_for_production,
        "config_file_exists": config_path.is_file(),
        "config_path": config_path.as_posix(),
        "env_file_exists": env_path.is_file(),
        "key_backend": ctx.settings.key_backend,
        "master_key_configured": master_key_ok,
        "write_enabled": cfg.write_policy.enabled,
        "counts": {
            "accounts": accounts_count,
            "accounts_with_secrets": accounts_with_secrets,
            "profiles": profiles_count,
            "atoms": atoms_count,
            "bundles": bundles_count,
            "apps": apps_count,
        },
        "tools_engine": {
            "api_base_url": cfg.tools_engine.api_base_url,
            "config_base_url": cfg.tools_engine.config_base_url,
            "verify_base_url": cfg.tools_engine.verify_base_url,
            "configured": tools_configured,
            "session_exists": session_path.is_file(),
        },
        "feishu": {
            "base_url": cfg.feishu.base_url,
            "demand_tables": demand_tables,
            "table_count": feishu_table_count,
            "lark_cli_available": lark_cli_available,
        },
        "skills": skills,
        "example_templates": example_templates,
        "editable_config": {
            "instance_name": cfg.instance_name,
            "default_regular_game_profile": cfg.default_regular_game_profile,
            "tools_api_base_url": cfg.tools_engine.api_base_url,
            "tools_config_base_url": cfg.tools_engine.config_base_url,
            "tools_verify_base_url": cfg.tools_engine.verify_base_url,
            "feishu_base_url": cfg.feishu.base_url,
            "feishu_demand_tables": demand_tables,
            "admob_allow_browser": cfg.platform_policies.admob_allow_browser,
            "bigo_allow_api_app_create": cfg.platform_policies.bigo_allow_api_app_create,
            "pangle_l2_mode": cfg.platform_policies.pangle_l2_mode,
        },
        "steps": steps,
    }


@router.post("/api/system/setup-config")
def save_setup_config(
    body: SetupConfigBody,
    ctx: ApiContext = Depends(get_ctx),
) -> dict[str, Any]:
    """Save non-sensitive fields into `config/aumo.yaml` atomically without altering write_policy."""
    pangle_mode = body.pangle_l2_mode.strip().lower()
    if pangle_mode not in {"browser", "api"}:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="pangle_l2_mode must be 'browser' or 'api'",
        )

    config_path = ctx.settings.config_dir / "aumo.yaml"
    existing: dict[str, Any] = {}
    if config_path.is_file():
        loaded = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Existing config/aumo.yaml is not a YAML mapping",
            )
        existing = dict(loaded)

    existing["instance_name"] = body.instance_name.strip()
    existing["default_regular_game_profile"] = body.default_regular_game_profile.strip()

    tools_sec = dict(existing.get("tools_engine") or {})
    tools_sec["api_base_url"] = body.tools_api_base_url.strip()
    tools_sec["config_base_url"] = body.tools_config_base_url.strip()
    tools_sec["verify_base_url"] = body.tools_verify_base_url.strip()
    existing["tools_engine"] = tools_sec

    feishu_sec = dict(existing.get("feishu") or {})
    feishu_sec["base_url"] = body.feishu_base_url.strip()
    cleaned_tables: dict[str, dict[str, str]] = {}
    for raw_key, entry in body.feishu_demand_tables.items():
        key = raw_key.strip()
        if not key:
            continue
        cleaned_tables[key] = {
            "app_token": entry.app_token.strip(),
            "table_id": entry.table_id.strip(),
            "view_id": entry.view_id.strip(),
        }
    feishu_sec["demand_tables"] = cleaned_tables
    existing["feishu"] = feishu_sec

    pol_sec = dict(existing.get("platform_policies") or {})
    pol_sec["admob_allow_browser"] = bool(body.admob_allow_browser)
    pol_sec["bigo_allow_api_app_create"] = bool(body.bigo_allow_api_app_create)
    pol_sec["pangle_l2_mode"] = pangle_mode
    existing["platform_policies"] = pol_sec

    try:
        validated = ExternalYamlConfig.model_validate(existing)
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.errors(),
        ) from exc

    _atomic_write_yaml(config_path, existing)

    if ctx.settings.write_enabled is not None:
        validated.write_policy.enabled = bool(ctx.settings.write_enabled)
    ctx.ext_cfg = validated

    AuditRepo(ctx.db).record(
        action="system.setup.config",
        target_type="config",
        target_id="aumo.yaml",
        status="ok",
        actor="webui",
        detail={
            "instance_name": validated.instance_name,
            "tools_configured": bool(
                validated.tools_engine.api_base_url and validated.tools_engine.config_base_url
            ),
            "feishu_table_count": len(cleaned_tables),
            "pangle_l2_mode": pangle_mode,
        },
    )
    return {"saved": True, "config_path": config_path.as_posix()}


@router.post("/api/system/import-example-templates")
def import_example_templates(ctx: ApiContext = Depends(get_ctx)) -> dict[str, Any]:
    """Idempotently validate and import public sanitized templates from `config.example/templates/`."""
    tpl_files = _list_example_template_files(ctx)
    if not tpl_files:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No example template YAML files found under config.example/templates/",
        )

    repo = TemplateRepo(ctx.db)
    imported_atoms: list[str] = []
    imported_bundles: list[str] = []
    skipped_files: list[str] = []

    for tpl_file in tpl_files:
        try:
            raw = yaml.safe_load(tpl_file.read_text(encoding="utf-8")) or {}
        except Exception:
            skipped_files.append(tpl_file.name)
            continue
        if not isinstance(raw, dict):
            skipped_files.append(tpl_file.name)
            continue

        atoms_raw = raw.get("atoms") or []
        if isinstance(atoms_raw, list):
            for atom in atoms_raw:
                if not isinstance(atom, dict):
                    continue
                layer = str(atom.get("layer") or "")
                model_cls = _LAYER_MODELS.get(layer)
                if model_cls is None:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail=f"Invalid atom layer {layer!r} in {tpl_file.name}",
                    )
                try:
                    spec_validated = model_cls.model_validate(atom.get("spec") or {}).model_dump(
                        mode="json"
                    )
                except ValidationError as exc:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        detail={"file": tpl_file.name, "errors": exc.errors()},
                    ) from exc
                atom_key = str(atom["atom_key"])
                version = int(atom.get("version") or 1)
                repo.save_atom(
                    atom_key=atom_key,
                    layer=layer,
                    name=str(atom.get("name") or atom_key),
                    platform=str(atom.get("platform") or ""),
                    version=version,
                    spec=spec_validated,
                    is_active=True,
                )
                imported_atoms.append(f"{atom_key}@{version}")

        bundle_raw = raw.get("bundle")
        if isinstance(bundle_raw, dict) and bundle_raw.get("bundle_key"):
            refs_candidate = {
                "l1_profile_ref": str(bundle_raw.get("l1_profile_ref") or ""),
                "l2_placement_refs": list(bundle_raw.get("l2_placement_refs") or []),
                "l3_traffic_group_refs": list(bundle_raw.get("l3_traffic_group_refs") or []),
                "l4_source_floor_refs": list(bundle_raw.get("l4_source_floor_refs") or []),
                "l5_tools_space_refs": list(bundle_raw.get("l5_tools_space_refs") or []),
            }
            spec_payload = {
                "bundle_key": str(bundle_raw["bundle_key"]),
                "version": int(bundle_raw.get("version") or 1),
                "name": str(bundle_raw.get("name") or bundle_raw["bundle_key"]),
                "category": str(bundle_raw.get("category") or ""),
                "mediation_platforms": list(bundle_raw.get("mediation_platforms") or []),
                **refs_candidate,
            }
            try:
                bundle_spec = TemplateBundleSpec.model_validate(spec_payload)
            except ValidationError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail={"file": tpl_file.name, "errors": exc.errors()},
                ) from exc
            repo.save_bundle(
                bundle_key=bundle_spec.bundle_key,
                version=bundle_spec.version,
                name=bundle_spec.name,
                category=bundle_spec.category,
                mediation_platforms=bundle_spec.mediation_platforms,
                atom_refs=refs_candidate,
                is_active=True,
            )
            imported_bundles.append(f"{bundle_spec.bundle_key}@{bundle_spec.version}")

    AuditRepo(ctx.db).record(
        action="system.setup.import_examples",
        target_type="templates",
        target_id="config.example",
        status="ok",
        actor="webui",
        detail={
            "atoms_count": len(imported_atoms),
            "bundles_count": len(imported_bundles),
            "skipped_files": skipped_files,
        },
    )
    return {
        "imported_atoms_count": len(imported_atoms),
        "imported_atoms": imported_atoms,
        "imported_bundles_count": len(imported_bundles),
        "imported_bundles": imported_bundles,
        "skipped_files": skipped_files,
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
