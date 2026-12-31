"""Read-only monetization monitoring & change-ledger CLI commands (`aumo monety`)."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from aumo.core.config import AumoSettings
from aumo.core.errors import EXIT_OK, AumoError
from aumo.core.models import CliResult
from aumo.monety.ledger import ChangeLedger
from aumo.monety.monitor import MonetyService

monety_app = typer.Typer(help="Monetization monitoring, change ledger, and read-only analytics.")


def _emit(result: CliResult, *, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
    else:
        typer.echo(f"[{result.status}] {result.summary}")


def _resolve_paths(db: Path | None, monitors_dir: Path | None) -> tuple[Path, Path | None, str]:
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    db_path = db if db is not None else Path(ext_cfg.monety.analytics_db_path)
    mon_path: Path | None
    if monitors_dir is not None:
        mon_path = monitors_dir
    elif ext_cfg.monety.monitors_dir:
        mon_path = Path(ext_cfg.monety.monitors_dir)
    else:
        mon_path = None
    return db_path, mon_path, ext_cfg.monety.default_adx_scope


@monety_app.command("status")
def status_cmd(
    db: Path | None = typer.Option(None, "--db", help="Path to analytics.db (read-only)."),
    monitors_dir: Path | None = typer.Option(None, "--monitors-dir", help="Path to monitors JSON dir."),
    output_mode: str = typer.Option("internal", "--output-mode", help="internal | public_redacted"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """Summarize active monitor profiles and change-attribution ledger counts."""
    db_path, mon_path, default_scope = _resolve_paths(db, monitors_dir)
    try:
        svc = MonetyService(db_path, monitors_dir=mon_path, default_adx_scope=default_scope)
        overview = svc.portfolio_overview(output_mode=output_mode)
    except AumoError as exc:
        _emit(CliResult(status="blocked", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc
    _emit(CliResult(status="ok", summary=overview), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@monety_app.command("monitors")
def monitors_cmd(
    monitors_dir: Path | None = typer.Option(None, "--monitors-dir", help="Path to monitors JSON dir."),
    db: Path | None = typer.Option(None, "--db", help="Fallback analytics.db path to locate monitors/."),
    mediation: str = typer.Option("", "--mediation", help="Filter by mediation platform."),
    output_mode: str = typer.Option("internal", "--output-mode", help="internal | public_redacted"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """List active monitor JSON profiles (excludes _disabled/ and runs/)."""
    db_path, mon_path, default_scope = _resolve_paths(db, monitors_dir)
    try:
        svc = MonetyService(db_path, monitors_dir=mon_path, default_adx_scope=default_scope)
        items = svc.list_monitors(mediation=mediation or None, output_mode=output_mode)
    except AumoError as exc:
        _emit(CliResult(status="blocked", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc
    _emit(CliResult(status="ok", summary={"count": len(items), "monitors": items}), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@monety_app.command("changes")
def changes_cmd(
    db: Path | None = typer.Option(None, "--db", help="Path to analytics.db (read-only)."),
    app_filter: str = typer.Option("", "--app", help="Filter batches by package, code, product ID, or name."),
    batch_id: int | None = typer.Option(None, "--batch-id", help="Inspect items for a single batch ID."),
    adx_scope: str = typer.Option("include_all", "--adx-scope", help="include_all | exclude_adx | adx_only"),
    limit: int = typer.Option(50, "--limit", help="Maximum batches to return."),
    output_mode: str = typer.Option("internal", "--output-mode", help="internal | public_redacted"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """Query optimization change batches or drill into a batch's items."""
    db_path, _, _ = _resolve_paths(db, None)
    ledger = ChangeLedger(db_path, read_only=True)
    try:
        if batch_id is not None:
            items = ledger.get_batch_items(batch_id, adx_scope=adx_scope, output_mode=output_mode)
            _emit(
                CliResult(status="ok", summary={"batch_id": batch_id, "adx_scope": adx_scope, "count": len(items), "items": items}),
                as_json=as_json,
            )
        else:
            batches = ledger.list_batches(app_filter=app_filter or None, limit=limit, output_mode=output_mode)
            _emit(
                CliResult(status="ok", summary={"count": len(batches), "batches": batches}),
                as_json=as_json,
            )
    except AumoError as exc:
        _emit(CliResult(status="blocked", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc
    raise typer.Exit(EXIT_OK)


@monety_app.command("report")
def report_cmd(
    db: Path | None = typer.Option(None, "--db", help="Path to analytics.db (read-only)."),
    output_mode: str = typer.Option("public_redacted", "--output-mode", help="public_redacted | internal"),
    limit: int = typer.Option(30, "--limit", help="Maximum batches to include."),
    fmt: str = typer.Option("json", "--format", help="json | markdown"),
) -> None:
    """Export a change-ledger summary in JSON or Markdown (redacted by default)."""
    db_path, _, _ = _resolve_paths(db, None)
    ledger = ChangeLedger(db_path, read_only=True)
    try:
        batches = ledger.list_batches(limit=limit, output_mode=output_mode)
        if fmt == "markdown":
            typer.echo(ledger.render_markdown(batches, output_mode=output_mode), nl=False)
        else:
            _emit(
                CliResult(status="ok", summary={"output_mode": output_mode, "count": len(batches), "batches": batches}),
                as_json=True,
            )
    except AumoError as exc:
        _emit(CliResult(status="blocked", summary=exc.to_dict()), as_json=True)
        raise typer.Exit(exc.exit_code) from exc
    raise typer.Exit(EXIT_OK)
