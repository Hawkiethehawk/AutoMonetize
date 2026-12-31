"""App ledger, placement, mediation, and Tools Engine CLI commands."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from aumo.core.config import AumoSettings
from aumo.core.errors import EXIT_OK, EXIT_VALIDATION_BLOCKED, AumoError
from aumo.core.models import CliResult
from aumo.platforms.registry import build_default_registry
from aumo.storage.db import Database
from aumo.storage.repositories import AppRepo
from aumo.tools_engine.client import ToolsEngineClient
from aumo.tools_engine.compilers.base import ToolsCompileRequest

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
