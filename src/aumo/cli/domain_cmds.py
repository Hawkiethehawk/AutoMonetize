"""App ledger, placement, mediation, and Tools Engine CLI commands."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from urllib.parse import urlparse

import typer

from aumo.core.config import AumoSettings, ExternalYamlConfig
from aumo.core.crypto import build_secrets_provider
from aumo.core.errors import (
    EXIT_OK,
    EXIT_VALIDATION_BLOCKED,
    EXIT_WAITING_HUMAN,
    AumoError,
    CryptoError,
)
from aumo.core.models import CliResult
from aumo.platforms.registry import build_default_registry
from aumo.storage.db import Database
from aumo.storage.repositories import AppRepo
from aumo.tools_engine.auth import (
    ToolsAuthConfig,
    interactive_login_tools_engine,
    sanitize_user_info,
)
from aumo.tools_engine.client import ToolsEngineClient
from aumo.tools_engine.compilers.base import ToolsCompileRequest
from aumo.tools_engine.session import load_tools_session

app_cmd = typer.Typer(help="Manage registered app ledger (auto-upsert enabled).")
placement_app = typer.Typer(help="Inspect/plan L2 aggregator placements and units.")
mediation_app = typer.Typer(help="Inspect/plan L3 mediation bindings and sources.")
tools_app = typer.Typer(help="Compile, validate, and preview Tools Engine V3/V4/V5 configs.")


def _emit(result: CliResult, *, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
    else:
        typer.echo(f"[{result.status}] {result.summary}")


@app_cmd.command("list")
def list_apps(as_json: bool = typer.Option(True, "--json/--no-json")) -> None:
    db = Database(AumoSettings().db_path)
    db.ensure_initialized()
    apps = AppRepo(db).list_apps()
    _emit(CliResult(status="ok", summary={"count": len(apps), "apps": apps}), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@app_cmd.command("upsert")
def upsert_app(
    package_name: str = typer.Option(..., "--package"),
    product_id: str = typer.Option("", "--product-id"),
    internal_code: str = typer.Option("", "--code"),
    app_name: str = typer.Option("", "--name"),
    category: str = typer.Option("", "--category"),
    domain: str = typer.Option("", "--domain"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    db = Database(AumoSettings().db_path)
    db.ensure_initialized()
    saved = AppRepo(db).upsert_app(
        package_name=package_name,
        product_id=product_id,
        internal_code=internal_code,
        app_name=app_name,
        category=category,
        domain=domain,
    )
    _emit(CliResult(status="ok", summary={"app": saved}), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@placement_app.command("list")
def list_platforms_for_placement(as_json: bool = typer.Option(True, "--json/--no-json")) -> None:
    reg = build_default_registry()
    _emit(CliResult(status="ok", summary={"platforms": reg.list_platforms()}), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@placement_app.command("plan")
def plan_placement(
    package_name: str = typer.Option(..., "--package"),
    aggregator: str = typer.Option(..., "--aggregator"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    _emit(
        CliResult(
            status="ok",
            summary={"package_name": package_name, "aggregator": aggregator, "layer": "l2"},
            next_action="Use `aumo run plan` to execute full L1 -> L2 -> Tools || L3 flow",
        ),
        as_json=as_json,
    )
    raise typer.Exit(EXIT_OK)


@mediation_app.command("plan")
def plan_mediation(
    package_name: str = typer.Option(..., "--package"),
    aggregator: str = typer.Option(..., "--aggregator"),
    networks: str = typer.Option("", "--networks"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    net_list = [n.strip() for n in networks.split(",") if n.strip()]
    _emit(
        CliResult(
            status="ok",
            summary={
                "package_name": package_name,
                "aggregator": aggregator,
                "networks": net_list,
                "layer": "l3",
            },
        ),
        as_json=as_json,
    )
    raise typer.Exit(EXIT_OK)


@tools_app.command("compile")
def compile_tools(
    input_file: Path = typer.Option(..., "--input", help="JSON file matching ToolsCompileRequest."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    try:
        req = ToolsCompileRequest.model_validate_json(input_file.read_text(encoding="utf-8"))
        client = ToolsEngineClient(ext_cfg.tools_engine, write_policy=ext_cfg.write_policy)
        payload, digest = client.compile(req)
    except AumoError as exc:
        _emit(CliResult(status="blocked", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc
    _emit(
        CliResult(status="ok", summary={"payload": payload, "payload_hash": digest}),
        as_json=as_json,
    )
    raise typer.Exit(EXIT_OK)


@tools_app.command("validate")
def validate_tools(
    input_file: Path = typer.Option(..., "--input", help="JSON file matching ToolsCompileRequest."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    try:
        req = ToolsCompileRequest.model_validate_json(input_file.read_text(encoding="utf-8"))
        client = ToolsEngineClient(ext_cfg.tools_engine, write_policy=ext_cfg.write_policy)
        _, digest = client.compile(req)
    except AumoError as exc:
        _emit(CliResult(status="blocked", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(EXIT_VALIDATION_BLOCKED) from exc
    _emit(
        CliResult(status="ok", summary={"valid": True, "payload_hash": digest}),
        as_json=as_json,
    )
    raise typer.Exit(EXIT_OK)


@tools_app.command("preview")
def preview_tools(
    input_file: Path = typer.Option(..., "--input", help="JSON file matching ToolsCompileRequest."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    compile_tools(input_file=input_file, as_json=as_json)


def _resolve_tools_session_path(settings: AumoSettings, ext_cfg: ExternalYamlConfig) -> Path:
    raw = ext_cfg.tools_engine.session_file.strip()
    if not raw:
        return settings.data_dir / "tools-engine-session.enc"
    if raw == "./data/tools-engine-session.enc" and settings.data_dir.resolve() != Path("./data").resolve():
        return settings.data_dir / "tools-engine-session.enc"
    return Path(raw)


@tools_app.command("login")
def login_tools(
    timeout: int = typer.Option(180, "--timeout", help="Seconds to wait for Feishu QR login."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """Open a visible browser window for first-time Tools Engine Feishu QR login."""
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    origin_source = (ext_cfg.tools_engine.api_base_url or ext_cfg.tools_engine.config_base_url).strip()
    parsed = urlparse(origin_source)
    if not parsed.scheme or not parsed.netloc:
        _emit(
            CliResult(
                status="blocked",
                summary={
                    "error_code": "validation_blocked",
                    "message": "Tools Engine api_base_url/config_base_url is not configured in config/aumo.yaml",
                },
            ),
            as_json=as_json,
        )
        raise typer.Exit(EXIT_VALIDATION_BLOCKED)

    web_origin = f"{parsed.scheme}://{parsed.netloc}"
    session_path = _resolve_tools_session_path(settings, ext_cfg)
    proxy = settings.http_proxy.strip() or os.environ.get("HTTPS_PROXY") or os.environ.get("HTTP_PROXY") or None
    auth_cfg = ToolsAuthConfig(web_origin=web_origin, force_reauth=True)
    try:
        secrets = build_secrets_provider(settings.key_backend, settings.master_key)
        summary = asyncio.run(
            interactive_login_tools_engine(
                auth_cfg,
                session_path,
                secrets,
                timeout_seconds=timeout,
                proxy=proxy,
            )
        )
    except AumoError as exc:
        if exc.exit_code == EXIT_WAITING_HUMAN:
            _emit(CliResult(status="waiting_human", summary=exc.to_dict()), as_json=as_json)
        else:
            _emit(CliResult(status="blocked", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc

    _emit(
        CliResult(
            status="ok",
            summary=summary,
            next_action="Verify with `aumo tools status --json`",
        ),
        as_json=as_json,
    )
    raise typer.Exit(EXIT_OK)


@tools_app.command("status")
def status_tools(
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """Read-only check of the encrypted Tools Engine session (never prints tokens)."""
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    session_path = _resolve_tools_session_path(settings, ext_cfg)

    if not session_path.is_file():
        _emit(
            CliResult(
                status="ok",
                summary={
                    "session_path": str(session_path),
                    "exists": False,
                    "decryptable": False,
                    "has_token": False,
                    "has_storage_state": False,
                    "user": {},
                    "updated_at": None,
                },
                next_action="Run `aumo tools login` to scan Feishu QR code",
            ),
            as_json=as_json,
        )
        raise typer.Exit(EXIT_OK)

    try:
        secrets = build_secrets_provider(settings.key_backend, settings.master_key)
        payload = load_tools_session(session_path, secrets)
    except (CryptoError, OSError, ValueError) as exc:
        _emit(
            CliResult(
                status="ok",
                summary={
                    "session_path": str(session_path),
                    "exists": True,
                    "decryptable": False,
                    "has_token": False,
                    "has_storage_state": False,
                    "user": {},
                    "updated_at": None,
                    "error": str(exc),
                },
                next_action="Re-run `aumo tools login` to refresh local session",
            ),
            as_json=as_json,
        )
        raise typer.Exit(EXIT_OK) from None

    raw_token = payload.get("token")
    has_token = isinstance(raw_token, str) and bool(raw_token.strip())
    has_storage_state = isinstance(payload.get("storage_state"), dict)
    user = sanitize_user_info(payload.get("user_info"))
    updated_at = payload.get("updated_at")

    _emit(
        CliResult(
            status="ok",
            summary={
                "session_path": str(session_path),
                "exists": True,
                "decryptable": True,
                "has_token": has_token,
                "has_storage_state": has_storage_state,
                "user": user,
                "updated_at": updated_at if isinstance(updated_at, str) else None,
            },
            next_action="ready" if has_token else "Run `aumo tools login`",
        ),
        as_json=as_json,
    )
    raise typer.Exit(EXIT_OK)
