"""System diagnostics and read-only legacy migration commands."""

from __future__ import annotations

import json
import os
import platform as py_platform
import sys
from pathlib import Path

import typer

from aumo import __version__
from aumo.cli.service_ctl import restart_service, service_status, start_service, stop_service
from aumo.cli.skill_installer import SkillInstaller
from aumo.core.config import AumoSettings
from aumo.core.crypto import build_secrets_provider
from aumo.core.errors import EXIT_ERROR, EXIT_OK, AumoError
from aumo.core.models import CliResult
from aumo.storage.db import Database
from aumo.storage.migrate_legacy import LegacyMigrator
from aumo.storage.repositories import AccountRepo

sys_app = typer.Typer(help="System health, diagnostics, and offline migration.")


def _emit(result: CliResult, *, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
    else:
        typer.echo(f"[{result.status}] {result.summary}")


@sys_app.command("doctor")
def doctor(
    as_json: bool = typer.Option(True, "--json/--no-json", help="Emit structured JSON output."),
) -> None:
    """Verify Python runtime, config, database initialization, and crypto readiness."""
    settings = AumoSettings()
    ext_cfg = settings.load_external_config()
    db = Database(settings.db_path)
    db_initialized = db.db_path.exists()
    tables = db.list_tables() if db_initialized else []

    playwright_installed = False
    try:
        import playwright  # noqa: F401

        playwright_installed = True
    except ImportError:
        pass

    result = CliResult(
        status="ok",
        summary={
            "version": __version__,
            "python": sys.version.split()[0],
            "os": py_platform.system(),
            "config_dir": str(settings.config_dir),
            "config_yaml_exists": (settings.config_dir / "aumo.yaml").exists(),
            "data_dir": str(settings.data_dir),
            "db_path": str(settings.db_path),
            "db_initialized": db_initialized,
            "table_count": len(tables),
            "key_backend": settings.key_backend,
            "write_enabled": ext_cfg.write_policy.enabled,
            "playwright_installed": playwright_installed,
        },
        next_action="ready" if db_initialized else "Run `aumo sys init` or `aumo sys migrate-legacy`",
    )
    _emit(result, as_json=as_json)
    raise typer.Exit(EXIT_OK)


@sys_app.command("init")
def init_db(
    as_json: bool = typer.Option(True, "--json/--no-json", help="Emit structured JSON output."),
) -> None:
    """Initialize the clean-room 12-table SQLite database."""
    settings = AumoSettings()
    db = Database(settings.db_path)
    db.ensure_initialized()
    result = CliResult(
        status="ok",
        summary={
            "db_path": str(settings.db_path),
            "tables": db.list_tables(),
            "table_count": len(db.list_tables()),
        },
    )
    _emit(result, as_json=as_json)
    raise typer.Exit(EXIT_OK)


@sys_app.command("migrate-legacy")
def migrate_legacy(
    legacy_root: Path | None = typer.Option(None, "--legacy-root", help="Path to legacy AuMo repo (read-only)."),
    admob_root: Path | None = typer.Option(None, "--admob-root", help="Path to legacy AdMob executor/keys dir (read-only)."),
    topon_private_dir: Path | None = typer.Option(
        None, "--topon-private-dir", help="Path to legacy TopOn private CliXML dir (read-only)."
    ),
    dry_run: bool = typer.Option(True, "--dry-run/--apply", help="Dry-run counts only (default) or apply migration."),
    as_json: bool = typer.Option(True, "--json/--no-json", help="Emit structured JSON output."),
) -> None:
    """Read-only inspect or offline-migrate legacy DB, CliXML, and AdMob OAuth."""
    settings = AumoSettings()
    db = Database(settings.db_path)
    account_repo: AccountRepo | None = None
    try:
        if not dry_run:
            secrets = build_secrets_provider(settings.key_backend, settings.master_key)
            account_repo = AccountRepo(db, secrets)
        migrator = LegacyMigrator(target_db=db, account_repo=account_repo)
        summary = migrator.run(
            legacy_root=legacy_root,
            admob_root=admob_root,
            topon_private_dir=topon_private_dir,
            dry_run=dry_run,
        )
    except Exception as exc:
        err_result = CliResult(status="error", summary={"error": str(exc)})
        _emit(err_result, as_json=as_json)
        raise typer.Exit(EXIT_ERROR) from exc

    result = CliResult(
        status="ok",
        summary=summary.to_dict(),
        next_action="Review counts before running with --apply" if dry_run else "Verify via `aumo account list --json`",
    )
    _emit(result, as_json=as_json)
    raise typer.Exit(EXIT_OK)


@sys_app.command("up")
def start_server(
    host: str | None = typer.Option(None, "--host", help="Bind host (defaults to AUMO_HOST / 127.0.0.1)."),
    port: int | None = typer.Option(None, "--port", help="Bind port (defaults to AUMO_PORT / 8000)."),
    no_browser: bool = typer.Option(True, "--no-browser/--open-browser", help="Do not launch browser automatically."),
) -> None:
    """Start the embedded 3+2 FastAPI + prebuilt WebUI server (zero Node.js runtime needed)."""
    import webbrowser

    import uvicorn

    settings = AumoSettings()
    effective_host = host or settings.host
    effective_port = port if port is not None else settings.port
    if not no_browser:
        webbrowser.open(f"http://{effective_host}:{effective_port}")
    # Ensure pythonw.exe (windowless GUI subsystem) has valid stdout/stderr streams for uvicorn.
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    use_colors = bool(getattr(sys.stdout, "isatty", lambda: False)())
    # Reference factory via import string to preserve unidirectional cli -> api layer boundary.
    uvicorn.run(
        "aumo.api.app:create_app",
        factory=True,
        host=effective_host,
        port=effective_port,
        use_colors=use_colors,
    )


@sys_app.command("start")
def cmd_start(
    host: str | None = typer.Option(None, "--host", help="Bind host (defaults to AUMO_HOST / 127.0.0.1)."),
    port: int | None = typer.Option(None, "--port", help="Bind port (defaults to AUMO_PORT / 8000)."),
    timeout: float = typer.Option(15.0, "--timeout", help="Seconds to wait for health check."),
    open_browser: bool = typer.Option(False, "--open-browser/--no-browser", help="Open WebUI in browser."),
    as_json: bool = typer.Option(True, "--json/--no-json", help="Emit structured JSON output."),
) -> None:
    """Start the AuMo WebUI server in the background."""
    settings = AumoSettings()
    try:
        summary = start_service(
            settings,
            host=host,
            port=port,
            timeout=timeout,
            open_browser=open_browser,
        )
    except AumoError as exc:
        _emit(CliResult(status="error", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc
    _emit(CliResult(status="ok", summary=summary), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@sys_app.command("stop")
def cmd_stop(
    host: str | None = typer.Option(None, "--host", help="Bind host (defaults to AUMO_HOST / 127.0.0.1)."),
    port: int | None = typer.Option(None, "--port", help="Bind port (defaults to AUMO_PORT / 8000)."),
    timeout: float = typer.Option(10.0, "--timeout", help="Seconds to wait for port release."),
    as_json: bool = typer.Option(True, "--json/--no-json", help="Emit structured JSON output."),
) -> None:
    """Stop the background AuMo WebUI server."""
    settings = AumoSettings()
    try:
        summary = stop_service(settings, host=host, port=port, timeout=timeout)
    except AumoError as exc:
        _emit(CliResult(status="error", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc
    _emit(CliResult(status="ok", summary=summary), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@sys_app.command("restart")
def cmd_restart(
    host: str | None = typer.Option(None, "--host", help="Bind host (defaults to AUMO_HOST / 127.0.0.1)."),
    port: int | None = typer.Option(None, "--port", help="Bind port (defaults to AUMO_PORT / 8000)."),
    timeout: float = typer.Option(15.0, "--timeout", help="Seconds to wait for health check."),
    open_browser: bool = typer.Option(False, "--open-browser/--no-browser", help="Open WebUI in browser."),
    as_json: bool = typer.Option(True, "--json/--no-json", help="Emit structured JSON output."),
) -> None:
    """Restart the background AuMo WebUI server."""
    settings = AumoSettings()
    try:
        summary = restart_service(
            settings,
            host=host,
            port=port,
            timeout=timeout,
            open_browser=open_browser,
        )
    except AumoError as exc:
        _emit(CliResult(status="error", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc
    _emit(CliResult(status="ok", summary=summary), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@sys_app.command("status")
def cmd_status(
    host: str | None = typer.Option(None, "--host", help="Bind host (defaults to AUMO_HOST / 127.0.0.1)."),
    port: int | None = typer.Option(None, "--port", help="Bind port (defaults to AUMO_PORT / 8000)."),
    as_json: bool = typer.Option(True, "--json/--no-json", help="Emit structured JSON output."),
) -> None:
    """Show AuMo WebUI server health and PID status."""
    settings = AumoSettings()
    summary = service_status(settings, host=host, port=port)
    _emit(CliResult(status="ok", summary=summary), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@sys_app.command("skill-install")
def skill_install(
    targets: str = typer.Option(
        "antigravity,codex,claude,omp,kettu",
        "--targets",
        help="Comma-separated agent targets.",
    ),
    skills: str = typer.Option(
        "aumo-ops,aumo-monitor",
        "--skills",
        help="Comma-separated skill names to install.",
    ),
    home: Path | None = typer.Option(None, "--home", help="Override target user home directory."),
    source_dir: Path | None = typer.Option(None, "--source-dir", help="Override source skills directory."),
    dry_run: bool = typer.Option(True, "--dry-run/--apply", help="Preview links (default) or apply them."),
    force: bool = typer.Option(False, "--force", help="Replace conflicting links/junctions (never real dirs)."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    """Install minimal AuMo routing skills across agents via NTFS Junction / symlink."""
    repo_root = Path(__file__).resolve().parents[3]
    resolved_src = source_dir if source_dir is not None else (repo_root / "skills")
    resolved_home = home if home is not None else Path.home()
    target_list = [t.strip().lower() for t in targets.split(",") if t.strip()]
    skill_list = [s.strip() for s in skills.split(",") if s.strip()]
    try:
        installer = SkillInstaller(source_dir=resolved_src, home_dir=resolved_home, repo_root=repo_root)
        report = installer.run(
            skills=skill_list,
            targets=target_list,
            dry_run=dry_run,
            force=force,
        )
    except AumoError as exc:
        _emit(CliResult(status="blocked", summary=exc.to_dict()), as_json=as_json)
        raise typer.Exit(exc.exit_code) from exc
    _emit(
        CliResult(
            status="ok",
            summary=report,
            next_action="Run with --apply to create links" if dry_run else "Skills linked",
        ),
        as_json=as_json,
    )
    raise typer.Exit(EXIT_OK)
