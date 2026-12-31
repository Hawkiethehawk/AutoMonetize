"""AdMob CLI commands (`aumo admob import-units`).

Supports importing user-pasted 5-column AdMob Google Bidding TSV tables:
`应用名称<TAB>广告位类型<TAB>出价方式<TAB>广告位名称<TAB>广告位ID`
idempotently into `app_platform_assets` (`platform='admob'`, `asset_layer='l3_source'`),
with optional `--bind-max` incremental binding into MAX `ADMOB_BIDDING`.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import httpx
import typer

from aumo.core.config import AumoSettings
from aumo.core.crypto import build_secrets_provider
from aumo.core.errors import EXIT_OK, EXIT_VALIDATION_BLOCKED, AumoError, ValidationBlockedError
from aumo.core.models import CliResult
from aumo.engine.wiring import OrchestratorWiring
from aumo.platforms.aggregators.admob import parse_admob_units_tsv
from aumo.platforms.aggregators.max import MaxAdapter
from aumo.platforms.base import MaxNetworkBindingSpec
from aumo.storage.db import Database
from aumo.storage.repositories import AccountRepo, AppRepo, AssetRepo

admob_app = typer.Typer(help="Import manual AdMob Google Bidding units and optionally bind them to MAX.")


def _emit(result: CliResult, *, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
    else:
        typer.echo(f"[{result.status}] {result.summary}")


def _import_admob_tsv_into_db(
    *,
    db: Database,
    package_name: str,
    tsv_text: str,
    admob_app_id: str = "",
    admob_account_id: int | None = None,
) -> dict[str, Any]:
    rows = parse_admob_units_tsv(tsv_text)
    app_repo = AppRepo(db)
    asset_repo = AssetRepo(db)
    app_row = app_repo.get_by_package(package_name)
    if app_row is None:
        app_row = app_repo.upsert_app(
            package_name=package_name,
            app_name=str(rows[0].get("app_name") or ""),
        )
    app_id = int(app_row["id"])

    existing_l1 = [
        a
        for a in asset_repo.list_for_app(app_id, asset_layer="l1_app")
        if str(a["platform"]) == "admob"
    ]
    resolved_app_id = admob_app_id.strip() or (str(existing_l1[0]["external_id"]) if existing_l1 else "")
    resolved_account_id = admob_account_id or (
        int(existing_l1[0]["account_id"])
        if existing_l1 and existing_l1[0].get("account_id") is not None
        else None
    )

    if admob_app_id.strip():
        if not (admob_app_id.strip().startswith("ca-app-pub-") and "~" in admob_app_id.strip()):
            raise ValidationBlockedError(
                f"Invalid AdMob App ID {admob_app_id!r} (expected ca-app-pub-16digits~digits)"
            )
        asset_repo.upsert_asset(
            app_id=app_id,
            platform="admob",
            account_id=resolved_account_id,
            asset_layer="l1_app",
            asset_role="app",
            external_id=admob_app_id.strip(),
            payload={"source": "admob_tsv_import"},
        )

    imported: list[dict[str, Any]] = []
    for row in rows:
        asset = asset_repo.upsert_asset(
            app_id=app_id,
            platform="admob",
            account_id=resolved_account_id,
            asset_layer="l3_source",
            asset_role=f"{row['role']}:0",
            external_id=str(row["unit_id"]),
            ad_format=str(row["ad_format"]),
            payload={
                "name": str(row["unit_name"]),
                "bidding": bool(row["bidding"]),
                "app_name": str(row["app_name"]),
                "source": "admob_tsv_import",
            },
        )
        imported.append(
            {
                "asset_id": int(asset["id"]),
                "role": str(row["role"]),
                "ad_format": str(row["ad_format"]),
                "unit_name": str(row["unit_name"]),
                "unit_id": str(row["unit_id"]),
            }
        )
    return {
        "app_id": app_id,
        "package_name": package_name,
        "admob_app_id": resolved_app_id,
        "imported_count": len(imported),
        "units": imported,
    }


@admob_app.command("import-units")
def import_units(
    package_name: str = typer.Option(..., "--package", help="Target Android package name."),
    file: Path | None = typer.Option(
        None,
        "--file",
        help="Path to TSV file (`应用名称\\t广告位类型\\t出价方式\\t广告位名称\\t广告位ID`); reads stdin if omitted.",
    ),
    admob_app_id: str = typer.Option(
        "",
        "--app-id",
        help="Optional full AdMob App ID (`ca-app-pub-...~...`) to upsert as L1 app.",
    ),
    profile: str = typer.Option("", "--profile", help="Account profile slug for account resolution / MAX binding."),
    bind_max: bool = typer.Option(
        False,
        "--bind-max/--no-bind-max",
        help="Also incrementally bind imported units to MAX `ADMOB_BIDDING` (requires AUMO_WRITE_ENABLED=true).",
    ),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """Import pasted AdMob Google Bidding TSV units into `aumo.db` and optionally bind MAX."""
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    if bind_max and not ext_cfg.write_policy.enabled:
        _emit(
            CliResult(
                status="blocked",
                summary={
                    "error": "write_disabled",
                    "message": "Set AUMO_WRITE_ENABLED=true before using --bind-max",
                },
            ),
            as_json=as_json,
        )
        raise typer.Exit(EXIT_VALIDATION_BLOCKED)

    try:
        tsv_text = file.read_text(encoding="utf-8-sig") if file is not None else sys.stdin.read()
        db = Database(settings.db_path)
        db.ensure_initialized()

        resolved_admob_acct_id: int | None = None
        if profile.strip():
            secrets = build_secrets_provider(settings.key_backend, settings.master_key)
            acct_repo = AccountRepo(db, secrets)
            wiring_tmp = OrchestratorWiring(db, ext_cfg, acct_repo)
            try:
                admob_acct = wiring_tmp.resolve_account(profile.strip(), "admob")
                resolved_admob_acct_id = int(admob_acct["account_id"])
            except ValidationBlockedError:
                resolved_admob_acct_id = None

        result = _import_admob_tsv_into_db(
            db=db,
            package_name=package_name.strip(),
            tsv_text=tsv_text,
            admob_app_id=admob_app_id,
            admob_account_id=resolved_admob_acct_id,
        )

        if bind_max:
            app_id = int(result["app_id"])
            resolved_app_id = str(result["admob_app_id"] or "").strip()
            if not (resolved_app_id.startswith("ca-app-pub-") and "~" in resolved_app_id):
                raise ValidationBlockedError(
                    "Cannot --bind-max without valid AdMob App ID (`--app-id` or existing admob l1_app)"
                )
            asset_repo = AssetRepo(db)
            max_l2_by_role = {
                str(a["asset_role"]): str(a["external_id"])
                for a in asset_repo.list_for_app(app_id, asset_layer="l2_unit")
                if str(a["platform"]) == "max"
            }
            bindings: list[MaxNetworkBindingSpec] = []
            unmatched_roles: list[str] = []
            for item in result["units"]:
                role = str(item["role"])
                max_uid = max_l2_by_role.get(role)
                if not max_uid:
                    unmatched_roles.append(role)
                    continue
                bindings.append(
                    MaxNetworkBindingSpec(
                        ad_unit_id=max_uid,
                        audience_role=role,
                        network_key="ADMOB_BIDDING",
                        ad_network_app_id=resolved_app_id,
                        ad_network_ad_unit_id=str(item["unit_id"]),
                    )
                )
            if unmatched_roles:
                raise ValidationBlockedError(
                    f"Missing MAX L2 unit(s) for AdMob role(s): {', '.join(unmatched_roles)}"
                )

            async def _do_bind() -> dict[str, Any]:
                secrets = build_secrets_provider(settings.key_backend, settings.master_key)
                acct_repo = AccountRepo(db, secrets)
                http_client = (
                    httpx.AsyncClient(timeout=30.0, proxy=settings.http_proxy)
                    if settings.http_proxy.strip()
                    else None
                )
                try:
                    wiring = OrchestratorWiring(db, ext_cfg, acct_repo, http_client=http_client)
                    adapter = wiring.build_adapter(profile.strip(), "max")
                    assert isinstance(adapter, MaxAdapter)
                    return await adapter.bind_network_sources(bindings)
                finally:
                    if http_client is not None:
                        await http_client.aclose()

            result["max_binding"] = asyncio.run(_do_bind())
    except AumoError as exc:
        _emit(CliResult(status="blocked", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc

    _emit(CliResult(status="ok", summary=result), as_json=as_json)
    raise typer.Exit(EXIT_OK)
