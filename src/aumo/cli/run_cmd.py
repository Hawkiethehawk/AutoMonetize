"""Execution run CLI commands (`aumo run plan|confirm|execute|wait|status|reconcile|release-uncertain|report`)."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
import typer

from aumo.core.config import AumoSettings
from aumo.core.crypto import build_secrets_provider
from aumo.core.errors import (
    EXIT_ERROR,
    EXIT_IN_PROGRESS,
    EXIT_OK,
    EXIT_UNCERTAIN,
    EXIT_VALIDATION_BLOCKED,
    EXIT_WAITING_HUMAN,
    AumoError,
    ConflictError,
    CryptoError,
    ValidationBlockedError,
)
from aumo.core.models import CliResult
from aumo.engine.planner import ExecutionPlanner
from aumo.engine.runner import ExecutionRunner
from aumo.engine.wiring import OrchestratorWiring
from aumo.intake.feishu import FeishuIntakeClient, demand_record_to_plan_app
from aumo.storage.db import Database
from aumo.storage.leases import CrossProcessCoordinator, CrossProcessRateLimiter
from aumo.storage.repositories import AccountRepo
from aumo.tools_engine.client import ToolsEngineClient
from aumo.tools_engine.session import load_tools_session_token

run_app = typer.Typer(help="Plan, confirm (Gate 0), execute, wait, and reconcile parallel runs.")


def _emit(result: CliResult, *, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
    else:
        typer.echo(f"[{result.status}] {result.summary}")


def _csv_list(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


@run_app.command("plan")
def plan_run(
    package_name: str = typer.Option("", "--package", help="Single Android package name."),
    packages: str = typer.Option("", "--packages", help="Comma-separated multi-package list."),
    app_specs: list[str] = typer.Option(
        [],
        "--app",
        help="Repeatable app spec: package_name|product_id|internal_code|store_url",
    ),
    from_feishu: str = typer.Option("", "--from-feishu", help="Read-only Feishu demand table key (e.g. game/utility)."),
    query: str = typer.Option("", "--query", help="Optional Feishu keyword filter when --packages is omitted."),
    product_id: str = typer.Option("", "--product-id"),
    category: str = typer.Option("regular_game", "--category"),
    mediation: str = typer.Option("", "--mediation", help="Comma-separated aggregators (e.g. max or topon,admob)."),
    networks: str = typer.Option("", "--networks"),
    markets: str = typer.Option("", "--markets", help="Comma-separated market platforms."),
    layers: str = typer.Option("", "--layers", help="Optional subset of layers (l1,l2,tools,l3)."),
    mode: str = typer.Option("create", "--mode", help="create | modify | delete | migrate"),
    bundle: str = typer.Option("", "--bundle"),
    profile: str = typer.Option("", "--profile"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    db = Database(settings.db_path)
    db.ensure_initialized()
    planner = ExecutionPlanner(db, ext_cfg)

    pkg_list = _csv_list(packages)
    if package_name.strip() and package_name.strip() not in pkg_list:
        pkg_list.insert(0, package_name.strip())

    meds = _csv_list(mediation)
    nets = _csv_list(networks)
    market_list = _csv_list(markets)
    layer_list = _csv_list(layers) or None

    apps: list[dict[str, Any]] = []
    try:
        if from_feishu.strip():
            intake = FeishuIntakeClient(ext_cfg.feishu)
            records, missing = asyncio.run(
                intake.fetch_matching_records(
                    from_feishu.strip(),
                    identifiers=pkg_list or None,
                    query=query.strip() or None,
                )
            )
            if missing:
                raise ValidationBlockedError(
                    f"Feishu table {from_feishu!r} missing requested packages: {missing}",
                    details={"missing": missing},
                )
            if not records:
                raise ValidationBlockedError(f"No matching records found in Feishu table {from_feishu!r}")
            for rec in records:
                app_dict = demand_record_to_plan_app(rec)
                if market_list and not app_dict.get("market_platforms"):
                    app_dict["market_platforms"] = list(market_list)
                apps.append(app_dict)
                if not meds and rec.mediation_platforms:
                    meds = list(rec.mediation_platforms)
        elif app_specs:
            for raw_spec in app_specs:
                parts = [p.strip() for p in raw_spec.split("|")]
                pkg = parts[0] if len(parts) > 0 else ""
                if not pkg:
                    raise ValidationBlockedError(f"Invalid --app spec (empty package_name): {raw_spec!r}")
                pid = parts[1] if len(parts) > 1 else ""
                code = parts[2] if len(parts) > 2 else ""
                surl = parts[3] if len(parts) > 3 else ""
                apps.append(
                    {
                        "package_name": pkg,
                        "product_id": pid,
                        "internal_code": code,
                        "store_url": surl,
                        "category": category,
                        "market_platforms": list(market_list),
                    }
                )
        else:
            if not pkg_list:
                raise ValidationBlockedError("Provide --app, --package, --packages, or --from-feishu")
            for pkg in pkg_list:
                apps.append(
                    {
                        "package_name": pkg,
                        "product_id": product_id if len(pkg_list) == 1 else "",
                        "category": category,
                        "market_platforms": list(market_list),
                    }
                )

        if not meds:
            meds = ["max"]

        card = planner.create_plan(
            mode=mode,
            apps=apps,
            bundle_key=bundle,
            mediation_platforms=meds,
            networks=nets,
            layers=layer_list,
            explicit_profile=profile,
        )
    except AumoError as exc:
        _emit(CliResult(status="blocked", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc

    _emit(
        CliResult(
            status="ok",
            plan_id=card["plan_id"],
            summary=card,
            next_action=f"aumo run confirm --plan-id {card['plan_id']} --json",
        ),
        as_json=as_json,
    )
    raise typer.Exit(EXIT_OK)


@run_app.command("confirm")
def confirm_run(
    plan_id: str = typer.Option(..., "--plan-id"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    settings = AumoSettings()
    db = Database(settings.db_path)
    db.ensure_initialized()
    planner = ExecutionPlanner(db, settings.load_external_config())
    try:
        res = planner.confirm_plan(plan_id)
    except AumoError as exc:
        _emit(CliResult(status="blocked", plan_id=plan_id, summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc
    _emit(
        CliResult(
            status="ok",
            plan_id=plan_id,
            summary=res,
            next_action=f"aumo run execute --plan-id {plan_id} --wait 180 --json",
        ),
        as_json=as_json,
    )
    raise typer.Exit(EXIT_OK)


@run_app.command("execute")
def execute_run(
    plan_id: str = typer.Option(..., "--plan-id"),
    networks: str = typer.Option("", "--networks"),
    layers: str = typer.Option("", "--layers"),
    confirm_update_remote_ids: str = typer.Option(
        "",
        "--confirm-update-remote-ids",
        help="Comma-separated Tools Engine remote config IDs explicitly confirmed for in-place overwrite.",
    ),
    wait: float = typer.Option(180.0, "--wait", help="Bounded time-slice seconds (0 = unbounded)."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    if not ext_cfg.write_policy.enabled:
        _emit(
            CliResult(
                status="blocked",
                plan_id=plan_id,
                summary={"error": "write_disabled", "message": "Set AUMO_WRITE_ENABLED=true for live writes"},
            ),
            as_json=as_json,
        )
        raise typer.Exit(EXIT_VALIDATION_BLOCKED)

    db = Database(settings.db_path)
    db.ensure_initialized()
    lease_db = settings.data_dir / "runtime_leases.db"
    coordinator = CrossProcessCoordinator(lease_db)
    rl_cfg = ext_cfg.get_rate_limit("default")
    rate_limiter = CrossProcessRateLimiter(
        lease_db,
        requests_per_minute=rl_cfg.requests_per_minute,
        min_interval_seconds=rl_cfg.min_interval_seconds,
    )
    worker_owner = f"pid-{os.getpid()}-{plan_id}"
    net_list = _csv_list(networks) or None
    layer_list = _csv_list(layers) or None
    confirmed_remote_ids = _csv_list(confirm_update_remote_ids)

    def _on_step_complete(step: dict[str, Any], receipt: dict[str, Any]) -> None:
        layer = str(step.get("layer") or "")
        plat = str(step.get("platform") or "")
        pkg = str(step.get("app_package") or "")
        if layer == "l2" and plat == "max":
            block = str(receipt.get("copyable_units_block") or "").strip()
            if block:
                if as_json:
                    typer.echo(
                        json.dumps(
                            {
                                "event": "max_units_ready",
                                "package_name": pkg,
                                "copyable_units_block": block,
                            },
                            ensure_ascii=False,
                        ),
                        err=True,
                    )
                else:
                    typer.echo(f"=== MAX Ad Units ({pkg}) ===\n{block}")
        elif layer == "l1" and plat == "admob":
            admob_app_id = str(receipt.get("admob_app_id") or receipt.get("external_app_id") or "").strip()
            if admob_app_id:
                if as_json:
                    typer.echo(
                        json.dumps(
                            {
                                "event": "admob_app_ready",
                                "package_name": pkg,
                                "admob_app_id": admob_app_id,
                            },
                            ensure_ascii=False,
                        ),
                        err=True,
                    )
                else:
                    typer.echo(f"=== AdMob App ID ({pkg}) ===\n{admob_app_id}")

    async def _run_with_lease() -> dict[str, Any]:
        async with coordinator.plan_lease(plan_id, owner=worker_owner):
            secrets = build_secrets_provider(settings.key_backend, settings.master_key)
            account_repo = AccountRepo(db, secrets)
            tools_client: ToolsEngineClient | None = None
            session_file_raw = ext_cfg.tools_engine.session_file.strip()
            if session_file_raw:
                session_path = Path(session_file_raw)
                if session_path.is_file():
                    try:
                        token = load_tools_session_token(session_path, secrets)
                    except (CryptoError, OSError):
                        token = ""
                    if token:
                        tools_client = ToolsEngineClient(
                            ext_cfg.tools_engine,
                            write_policy=ext_cfg.write_policy,
                            token=token,
                        )
            http_client = (
                httpx.AsyncClient(timeout=30.0, proxy=settings.http_proxy)
                if settings.http_proxy.strip()
                else None
            )
            try:
                wiring = OrchestratorWiring(
                    db,
                    ext_cfg,
                    account_repo,
                    http_client=http_client,
                    tools_client=tools_client,
                    rate_limiter=rate_limiter,
                    coordinator=coordinator,
                    worker_owner=worker_owner,
                )
                runner = ExecutionRunner(
                    db,
                    hooks=wiring.build_hooks(
                        plan_id,
                        confirmed_update_remote_ids=confirmed_remote_ids,
                        on_step_complete=_on_step_complete,
                    ),
                )
                return await runner.execute_plan(
                    plan_id,
                    networks_filter=net_list,
                    layers_filter=layer_list,
                    time_budget_seconds=(wait if wait > 0 else None),
                )
            finally:
                if http_client is not None:
                    await http_client.aclose()

    try:
        summary = asyncio.run(_run_with_lease())
    except ConflictError as exc:
        _emit(
            CliResult(
                status="blocked",
                plan_id=plan_id,
                summary=exc.to_dict(),
                next_action=f"aumo run wait --plan-id {plan_id} --timeout 180 --json",
            ),
            as_json=as_json,
        )
        raise typer.Exit(EXIT_VALIDATION_BLOCKED) from exc
    except AumoError as exc:
        _emit(CliResult(status="blocked", plan_id=plan_id, summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc

    status = str(summary["status"])
    if status == "in_progress":
        _emit(
            CliResult(
                status="in_progress",
                plan_id=plan_id,
                summary=summary,
                should_report_progress=True,
                elapsed_seconds=float(summary.get("elapsed_seconds") or 0.0),
                next_action=f"aumo run execute --plan-id {plan_id} --wait {int(wait) if wait > 0 else 180} --json",
            ),
            as_json=as_json,
        )
        raise typer.Exit(EXIT_IN_PROGRESS)

    code = (
        EXIT_WAITING_HUMAN
        if status == "waiting_human"
        else EXIT_UNCERTAIN
        if status == "uncertain"
        else EXIT_OK
    )
    _emit(
        CliResult(
            status="ok" if status == "completed" else status,  # type: ignore[arg-type]
            plan_id=plan_id,
            summary=summary,
            elapsed_seconds=float(summary.get("elapsed_seconds") or 0.0),
        ),
        as_json=as_json,
    )
    raise typer.Exit(code)


@run_app.command("wait")
def wait_run(
    plan_id: str = typer.Option(..., "--plan-id"),
    timeout: float = typer.Option(180.0, "--timeout", help="Max seconds to wait before heartbeat return."),
    poll_interval: float = typer.Option(2.0, "--poll-interval", help="Read-only SQLite poll interval seconds."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """Bounded read-only waiter for a plan currently running in another worker."""
    db = Database(AumoSettings().db_path)
    db.ensure_initialized()
    runner = ExecutionRunner(db)
    started = time.monotonic()
    deadline = started + max(0.0, timeout)

    while True:
        with db.connect() as conn:
            row = conn.execute("SELECT status FROM runs WHERE plan_id = ?;", (plan_id,)).fetchone()
        if row is None:
            _emit(
                CliResult(status="blocked", plan_id=plan_id, summary={"error": f"Plan {plan_id!r} not found"}),
                as_json=as_json,
            )
            raise typer.Exit(EXIT_VALIDATION_BLOCKED)

        cur_status = str(row["status"])
        progress = runner.progress_snapshot(plan_id)
        elapsed = round(time.monotonic() - started, 2)

        if cur_status not in ("running", "confirmed"):
            out_status = "ok" if cur_status == "completed" else cur_status
            code = (
                EXIT_OK
                if cur_status == "completed"
                else EXIT_WAITING_HUMAN
                if cur_status == "waiting_human"
                else EXIT_UNCERTAIN
                if cur_status == "uncertain"
                else EXIT_ERROR
            )
            _emit(
                CliResult(
                    status=out_status,  # type: ignore[arg-type]
                    plan_id=plan_id,
                    summary={"plan_id": plan_id, "status": cur_status, "progress": progress},
                    elapsed_seconds=elapsed,
                ),
                as_json=as_json,
            )
            raise typer.Exit(code)

        if time.monotonic() >= deadline:
            _emit(
                CliResult(
                    status="in_progress",
                    plan_id=plan_id,
                    summary={"plan_id": plan_id, "status": cur_status, "progress": progress},
                    should_report_progress=True,
                    elapsed_seconds=elapsed,
                    next_action=f"aumo run wait --plan-id {plan_id} --timeout {int(timeout) if timeout > 0 else 180} --json",
                ),
                as_json=as_json,
            )
            raise typer.Exit(EXIT_IN_PROGRESS)

        time.sleep(min(max(0.02, poll_interval), max(0.02, deadline - time.monotonic())))


@run_app.command("status")
def status_run(
    plan_id: str = typer.Option(..., "--plan-id"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    settings = AumoSettings()
    db = Database(settings.db_path)
    db.ensure_initialized()
    planner = ExecutionPlanner(db, settings.load_external_config())
    try:
        plan = planner.get_plan(plan_id)
    except AumoError as exc:
        _emit(CliResult(status="blocked", plan_id=plan_id, summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc
    _emit(CliResult(status="ok", plan_id=plan_id, summary=plan), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@run_app.command("reconcile")
def reconcile_run(
    plan_id: str = typer.Option(..., "--plan-id"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    db = Database(settings.db_path)
    db.ensure_initialized()
    hooks = None
    try:
        secrets = build_secrets_provider(settings.key_backend, settings.master_key)
        account_repo = AccountRepo(db, secrets)
        wiring = OrchestratorWiring(db, ext_cfg, account_repo)
        hooks = wiring.build_hooks(plan_id)
    except Exception:
        # Read-only reconcile gracefully falls back when keyring/plan context is unconfigured.
        hooks = None
    summary = asyncio.run(ExecutionRunner(db, hooks=hooks).reconcile(plan_id))
    _emit(CliResult(status="ok", plan_id=plan_id, summary=summary), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@run_app.command("release-uncertain")
def release_uncertain(
    plan_id: str = typer.Option(..., "--plan-id"),
    step_id: int = typer.Option(..., "--step-id"),
    reason: str = typer.Option("operator verified", "--reason"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    db = Database(AumoSettings().db_path)
    db.ensure_initialized()
    try:
        res = ExecutionRunner(db).release_uncertain(plan_id, step_id, reason=reason)
    except AumoError as exc:
        _emit(CliResult(status="blocked", plan_id=plan_id, summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc
    _emit(CliResult(status="ok", plan_id=plan_id, summary=res), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@run_app.command("report")
def report_run(
    plan_id: str = typer.Option(..., "--plan-id"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    status_run(plan_id=plan_id, as_json=as_json)
