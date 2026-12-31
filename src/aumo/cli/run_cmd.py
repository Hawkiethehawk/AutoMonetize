"""Execution run CLI commands (`aumo run plan|confirm|execute|wait|status|reconcile|release-uncertain|report`)."""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import typer

from aumo.core.config import AumoSettings, ExternalYamlConfig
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
from aumo.engine.verify import verify_live_assets
from aumo.engine.wiring import OrchestratorWiring
from aumo.intake.feishu import FeishuIntakeClient, demand_record_to_plan_app
from aumo.intake.google_play import GooglePlayFetcher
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


def _build_shared_http_client(settings: AumoSettings) -> httpx.AsyncClient:
    """Always create a shared keep-alive connection pool to avoid per-request TLS handshakes."""
    limits = httpx.Limits(max_connections=32, max_keepalive_connections=16)
    proxy = settings.http_proxy.strip()
    if proxy:
        return httpx.AsyncClient(timeout=30.0, limits=limits, proxy=proxy)
    return httpx.AsyncClient(timeout=30.0, limits=limits)


def _build_rate_limiter(lease_db: Path, ext_cfg: ExternalYamlConfig) -> CrossProcessRateLimiter:
    """Build cross-process rate limiter honoring per-platform `rate_limits` overrides."""
    default_cfg = ext_cfg.get_rate_limit("default")
    per_platform = {
        plat: (rc.requests_per_minute, rc.min_interval_seconds)
        for plat, rc in ext_cfg.rate_limits.items()
        if plat.strip().lower() != "default"
    }
    return CrossProcessRateLimiter(
        lease_db,
        requests_per_minute=default_cfg.requests_per_minute,
        min_interval_seconds=default_cfg.min_interval_seconds,
        per_platform_limits=per_platform,
    )


def _extract_package_from_store_url(store_url: str) -> str:
    raw = store_url.strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    ids = parse_qs(parsed.query).get("id") or []
    return ids[0].strip() if ids else ""


def _needs_gp_enrichment(app_entry: dict[str, Any]) -> bool:
    has_id = bool(
        str(app_entry.get("package_name") or "").strip()
        or str(app_entry.get("store_url") or "").strip()
    )
    if not has_id:
        return False
    return any(not str(app_entry.get(k) or "").strip() for k in ("app_name", "domain", "icon_url"))


async def _enrich_apps_from_google_play(
    apps: list[dict[str, Any]],
    *,
    settings: AumoSettings | None = None,
) -> None:
    targets = [a for a in apps if _needs_gp_enrichment(a)]
    if not targets:
        return
    proxy = settings.http_proxy.strip() if settings is not None else ""
    proxies = {"http://": proxy, "https://": proxy} if proxy else None
    fetcher = GooglePlayFetcher(proxies=proxies, timeout=8.0)

    async def _fetch_one(app_entry: dict[str, Any]) -> None:
        pkg = str(app_entry.get("package_name") or "").strip()
        if not pkg:
            pkg = _extract_package_from_store_url(str(app_entry.get("store_url") or ""))
        if not pkg:
            return
        try:
            meta = await fetcher.fetch(pkg)
        except (httpx.HTTPError, OSError, TimeoutError, ValueError):
            return
        if not str(app_entry.get("app_name") or "").strip() and meta.app_name:
            app_entry["app_name"] = meta.app_name
        if not str(app_entry.get("domain") or "").strip() and meta.domain:
            app_entry["domain"] = meta.domain
        if not str(app_entry.get("icon_url") or "").strip() and meta.icon_url:
            app_entry["icon_url"] = meta.icon_url
        if not str(app_entry.get("store_url") or "").strip() and meta.store_url:
            app_entry["store_url"] = meta.store_url
        if not str(app_entry.get("store_category") or "").strip() and meta.category:
            app_entry["store_category"] = meta.category

    await asyncio.gather(*[_fetch_one(a) for a in targets])


def _create_plan_from_options(
    *,
    db: Database,
    ext_cfg: ExternalYamlConfig,
    package_name: str,
    packages: str,
    app_specs: list[str],
    from_feishu: str,
    query: str,
    product_id: str,
    category: str,
    mediation: str,
    networks: str,
    markets: str,
    layers: str,
    mode: str,
    bundle: str,
    profile: str,
    no_gp_fetch: bool = False,
    organic_only_31000003: bool | None = None,
    settings: AumoSettings | None = None,
) -> dict[str, Any]:
    planner = ExecutionPlanner(db, ext_cfg)
    pkg_list = _csv_list(packages)
    if package_name.strip() and package_name.strip() not in pkg_list:
        pkg_list.insert(0, package_name.strip())

    meds = _csv_list(mediation)
    nets = _csv_list(networks)
    market_list = _csv_list(markets)
    layer_list = _csv_list(layers) or None

    apps: list[dict[str, Any]] = []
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

    if not no_gp_fetch:
        asyncio.run(_enrich_apps_from_google_play(apps, settings=settings))

    return planner.create_plan(
        mode=mode,
        apps=apps,
        bundle_key=bundle,
        mediation_platforms=meds,
        networks=nets,
        layers=layer_list,
        explicit_profile=profile,
        organic_only_31000003=organic_only_31000003,
    )


def _run_execute_core(
    *,
    settings: AumoSettings,
    ext_cfg: ExternalYamlConfig,
    db: Database,
    plan_id: str,
    networks: str,
    layers: str,
    confirm_update_remote_ids: str,
    wait: float,
    verify: bool,
    as_json: bool,
) -> None:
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

    lease_db = settings.data_dir / "runtime_leases.db"
    coordinator = CrossProcessCoordinator(lease_db)
    rate_limiter = _build_rate_limiter(lease_db, ext_cfg)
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
            http_client = _build_shared_http_client(settings)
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
                summary = await runner.execute_plan(
                    plan_id,
                    networks_filter=net_list,
                    layers_filter=layer_list,
                    time_budget_seconds=(wait if wait > 0 else None),
                )
                if verify and summary.get("status") == "completed":
                    plan = ExecutionPlanner(db, ext_cfg).get_plan(plan_id)
                    req = plan["request"]
                    ver_nets = net_list if net_list is not None else list(req.get("networks") or [])
                    summary["verification"] = await verify_live_assets(
                        db,
                        wiring,
                        apps=list(req.get("apps") or []),
                        mediation_platforms=list(req.get("mediation_platforms") or []),
                        networks=ver_nets,
                    )
                return summary
            finally:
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

    ver_res = summary.get("verification")
    if isinstance(ver_res, dict) and not ver_res.get("verified", True):
        _emit(
            CliResult(
                status="blocked",
                plan_id=plan_id,
                summary=summary,
                elapsed_seconds=float(summary.get("elapsed_seconds") or 0.0),
            ),
            as_json=as_json,
        )
        raise typer.Exit(EXIT_VALIDATION_BLOCKED)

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
    no_gp_fetch: bool = typer.Option(False, "--no-gp-fetch", help="Skip automatic Google Play metadata lookup."),
    organic_only_31000003: bool | None = typer.Option(
        None,
        "--organic-only-31000003/--no-organic-only-31000003",
        help="Override L5 organic_only_31000003 policy for this run only.",
    ),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    db = Database(settings.db_path)
    db.ensure_initialized()
    try:
        card = _create_plan_from_options(
            db=db,
            ext_cfg=ext_cfg,
            package_name=package_name,
            packages=packages,
            app_specs=app_specs,
            from_feishu=from_feishu,
            query=query,
            product_id=product_id,
            category=category,
            mediation=mediation,
            networks=networks,
            markets=markets,
            layers=layers,
            mode=mode,
            bundle=bundle,
            profile=profile,
            no_gp_fetch=no_gp_fetch,
            organic_only_31000003=organic_only_31000003,
            settings=settings,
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
    verify: bool = typer.Option(False, "--verify", help="Run read-only live read-back verification after completion."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    db = Database(settings.db_path)
    db.ensure_initialized()
    _run_execute_core(
        settings=settings,
        ext_cfg=ext_cfg,
        db=db,
        plan_id=plan_id,
        networks=networks,
        layers=layers,
        confirm_update_remote_ids=confirm_update_remote_ids,
        wait=wait,
        verify=verify,
        as_json=as_json,
    )


@run_app.command("apply")
def apply_run(
    package_name: str = typer.Option("", "--package", help="Single Android package name."),
    packages: str = typer.Option("", "--packages", help="Comma-separated multi-package list."),
    app_specs: list[str] = typer.Option(
        [],
        "--app",
        help="Repeatable app spec: package_name|product_id|internal_code|store_url",
    ),
    from_feishu: str = typer.Option("", "--from-feishu", help="Read-only Feishu demand table key."),
    query: str = typer.Option("", "--query", help="Optional Feishu keyword filter when --packages is omitted."),
    product_id: str = typer.Option("", "--product-id"),
    category: str = typer.Option("regular_game", "--category"),
    mediation: str = typer.Option("", "--mediation", help="Comma-separated aggregators."),
    networks: str = typer.Option("", "--networks"),
    markets: str = typer.Option("", "--markets", help="Comma-separated market platforms."),
    layers: str = typer.Option("", "--layers", help="Optional subset of layers (l1,l2,tools,l3)."),
    mode: str = typer.Option("create", "--mode", help="create | modify | delete | migrate"),
    bundle: str = typer.Option("", "--bundle"),
    profile: str = typer.Option("", "--profile"),
    no_gp_fetch: bool = typer.Option(False, "--no-gp-fetch", help="Skip automatic Google Play metadata lookup."),
    organic_only_31000003: bool | None = typer.Option(
        None,
        "--organic-only-31000003/--no-organic-only-31000003",
        help="Override L5 organic_only_31000003 policy for this run only.",
    ),
    confirm_update_remote_ids: str = typer.Option("", "--confirm-update-remote-ids"),
    wait: float = typer.Option(180.0, "--wait", help="Bounded time-slice seconds (0 = unbounded)."),
    yes: bool = typer.Option(False, "--yes", help="Confirm Gate 0 in the same command for pre-approved template runs."),
    verify: bool = typer.Option(False, "--verify", help="Run read-only live read-back verification after completion."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """One-shot `plan -> confirm -> execute [--verify]` for pre-approved deterministic template runs."""
    if not yes:
        _emit(
            CliResult(
                status="blocked",
                summary={"error": "confirmation_required", "message": "Pass --yes to execute `aumo run apply`"},
            ),
            as_json=as_json,
        )
        raise typer.Exit(EXIT_VALIDATION_BLOCKED)

    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    if not ext_cfg.write_policy.enabled:
        _emit(
            CliResult(
                status="blocked",
                summary={"error": "write_disabled", "message": "Set AUMO_WRITE_ENABLED=true for live writes"},
            ),
            as_json=as_json,
        )
        raise typer.Exit(EXIT_VALIDATION_BLOCKED)

    db = Database(settings.db_path)
    db.ensure_initialized()
    try:
        card = _create_plan_from_options(
            db=db,
            ext_cfg=ext_cfg,
            package_name=package_name,
            packages=packages,
            app_specs=app_specs,
            from_feishu=from_feishu,
            query=query,
            product_id=product_id,
            category=category,
            mediation=mediation,
            networks=networks,
            markets=markets,
            layers=layers,
            mode=mode,
            bundle=bundle,
            profile=profile,
            no_gp_fetch=no_gp_fetch,
            organic_only_31000003=organic_only_31000003,
            settings=settings,
        )
        plan_id = str(card["plan_id"])
        ExecutionPlanner(db, ext_cfg).confirm_plan(plan_id)
    except AumoError as exc:
        _emit(CliResult(status="blocked", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc

    _run_execute_core(
        settings=settings,
        ext_cfg=ext_cfg,
        db=db,
        plan_id=plan_id,
        networks="",
        layers=layers,
        confirm_update_remote_ids=confirm_update_remote_ids,
        wait=wait,
        verify=verify,
        as_json=as_json,
    )


@run_app.command("verify")
def verify_run(
    plan_id: str = typer.Option("", "--plan-id", help="Verify apps/networks scoped to an existing plan."),
    package_name: str = typer.Option("", "--package", help="Single Android package name."),
    packages: str = typer.Option("", "--packages", help="Comma-separated multi-package list."),
    category: str = typer.Option("regular_game", "--category"),
    mediation: str = typer.Option("", "--mediation", help="Comma-separated aggregators."),
    networks: str = typer.Option("", "--networks"),
    profile: str = typer.Option("", "--profile"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """Pure read-only live verification of MAX units/bindings and BIGO slots."""
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    db = Database(settings.db_path)
    db.ensure_initialized()
    planner = ExecutionPlanner(db, ext_cfg)
    started = time.monotonic()

    try:
        if plan_id.strip():
            plan = planner.get_plan(plan_id.strip())
            req = plan["request"]
            apps = list(req.get("apps") or [])
            meds = _csv_list(mediation) or list(req.get("mediation_platforms") or [])
            nets = _csv_list(networks) or list(req.get("networks") or [])
        else:
            pkg_list = _csv_list(packages)
            if package_name.strip() and package_name.strip() not in pkg_list:
                pkg_list.insert(0, package_name.strip())
            if not pkg_list:
                raise ValidationBlockedError("Provide --plan-id, --package, or --packages")
            resolved_slug = planner.resolve_profile_slug(category=category, explicit_profile=profile)
            apps = [{"package_name": pkg, "category": category, "resolved_profile": resolved_slug} for pkg in pkg_list]
            meds = _csv_list(mediation) or ["max"]
            nets = _csv_list(networks)

        async def _verify() -> dict[str, Any]:
            lease_db = settings.data_dir / "runtime_leases.db"
            rate_limiter = _build_rate_limiter(lease_db, ext_cfg)
            secrets = build_secrets_provider(settings.key_backend, settings.master_key)
            account_repo = AccountRepo(db, secrets)
            http_client = _build_shared_http_client(settings)
            try:
                wiring = OrchestratorWiring(
                    db,
                    ext_cfg,
                    account_repo,
                    http_client=http_client,
                    rate_limiter=rate_limiter,
                )
                return await verify_live_assets(
                    db,
                    wiring,
                    apps=apps,
                    mediation_platforms=meds,
                    networks=nets,
                )
            finally:
                await http_client.aclose()

        result = asyncio.run(_verify())
    except AumoError as exc:
        _emit(CliResult(status="blocked", plan_id=plan_id or None, summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc

    elapsed = round(time.monotonic() - started, 2)
    ok = bool(result.get("verified"))
    _emit(
        CliResult(
            status="ok" if ok else "blocked",
            plan_id=plan_id or None,
            summary=result,
            elapsed_seconds=elapsed,
        ),
        as_json=as_json,
    )
    raise typer.Exit(EXIT_OK if ok else EXIT_VALIDATION_BLOCKED)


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
