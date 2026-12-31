"""Account, portable encrypted bundle, and multi-entity profile CLI commands."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from aumo.core.config import AumoSettings
from aumo.core.crypto import PassphraseBundleCrypto, build_secrets_provider
from aumo.core.errors import EXIT_ERROR, EXIT_OK
from aumo.core.models import CliResult
from aumo.storage.db import Database
from aumo.storage.repositories import AccountRepo, ProfileRepo

account_app = typer.Typer(help="Manage unified platform accounts and encrypted bundles.")
profile_app = typer.Typer(help="Manage category -> multi-entity account profiles.")


def _emit(result: CliResult, *, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
    else:
        typer.echo(f"[{result.status}] {result.summary}")


@account_app.command("list")
def list_accounts(
    platform: str | None = typer.Option(None, "--platform", help="Filter by platform ID."),
    as_json: bool = typer.Option(True, "--json/--no-json", help="Emit structured JSON output."),
) -> None:
    """List accounts and secret metadata (never prints secret plaintext)."""
    settings = AumoSettings()
    db = Database(settings.db_path)
    db.ensure_initialized()
    # Listing accounts never requires decrypting secrets.
    with db.connect() as conn:
        if platform:
            rows = conn.execute(
                "SELECT id, platform, role, label, external_account_id, auth_mode, status, revision FROM accounts WHERE platform = ? ORDER BY platform, label;",
                (platform,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, platform, role, label, external_account_id, auth_mode, status, revision FROM accounts ORDER BY platform, label;"
            ).fetchall()
        sec_rows = conn.execute(
            "SELECT account_id, secret_kind, key_version, revision FROM account_secrets;"
        ).fetchall()
    sec_map: dict[int, list[dict[str, object]]] = {}
    for sr in sec_rows:
        sec_map.setdefault(int(sr["account_id"]), []).append(
            {
                "secret_kind": str(sr["secret_kind"]),
                "key_version": int(sr["key_version"]),
                "revision": int(sr["revision"]),
            }
        )
    accounts = []
    for r in rows:
        item = dict(r)
        item["secrets"] = sec_map.get(int(item["id"]), [])
        accounts.append(item)

    _emit(CliResult(status="ok", summary={"count": len(accounts), "accounts": accounts}), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@account_app.command("export")
def export_bundle(
    out: Path = typer.Option(..., "--out", help="Destination path for encrypted bundle JSON."),
    passphrase: str = typer.Option(..., "--passphrase", prompt=True, hide_input=True),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """Export all accounts and secrets into a passphrase-encrypted portable bundle."""
    settings = AumoSettings()
    db = Database(settings.db_path)
    db.ensure_initialized()
    try:
        secrets = build_secrets_provider(settings.key_backend, settings.master_key)
        repo = AccountRepo(db, secrets)
        payload = repo.export_all_with_secrets()
        encrypted = PassphraseBundleCrypto.encrypt_bundle(payload, passphrase)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(encrypted, encoding="utf-8")
    except Exception as exc:
        _emit(CliResult(status="error", summary={"error": str(exc)}), as_json=as_json)
        raise typer.Exit(EXIT_ERROR) from exc

    _emit(
        CliResult(
            status="ok",
            summary={"account_count": len(payload["accounts"])},
            artifacts=[str(out.resolve())],
        ),
        as_json=as_json,
    )
    raise typer.Exit(EXIT_OK)


@account_app.command("import")
def import_bundle(
    bundle: Path = typer.Option(..., "--bundle", help="Path to encrypted bundle JSON."),
    passphrase: str = typer.Option(..., "--passphrase", prompt=True, hide_input=True),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """Import accounts and secrets from a passphrase-encrypted portable bundle."""
    settings = AumoSettings()
    db = Database(settings.db_path)
    db.ensure_initialized()
    try:
        secrets = build_secrets_provider(settings.key_backend, settings.master_key)
        repo = AccountRepo(db, secrets)
        raw = bundle.read_text(encoding="utf-8")
        payload = PassphraseBundleCrypto.decrypt_bundle(raw, passphrase)
        counts = repo.import_all_with_secrets(payload)
    except Exception as exc:
        _emit(CliResult(status="error", summary={"error": str(exc)}), as_json=as_json)
        raise typer.Exit(EXIT_ERROR) from exc

    _emit(CliResult(status="ok", summary=counts), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@profile_app.command("list")
def list_profiles(
    category: str | None = typer.Option(None, "--category", help="Filter by business category."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """List category -> multi-entity account profiles."""
    settings = AumoSettings()
    db = Database(settings.db_path)
    db.ensure_initialized()
    profiles = ProfileRepo(db).list_profiles(category=category)
    _emit(CliResult(status="ok", summary={"count": len(profiles), "profiles": profiles}), as_json=as_json)
    raise typer.Exit(EXIT_OK)
