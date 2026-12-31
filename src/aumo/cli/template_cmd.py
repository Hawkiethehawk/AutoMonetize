"""Template CLI commands (`aumo template list|show|import|export|diff`)."""

from __future__ import annotations

import json
from pathlib import Path

import typer
import yaml

from aumo.core.config import AumoSettings
from aumo.core.errors import EXIT_ERROR, EXIT_OK
from aumo.core.models import CliResult
from aumo.storage.db import Database
from aumo.storage.repositories import TemplateRepo
from aumo.templates.composer import diff_specs

template_app = typer.Typer(help="Manage versioned 5-layer composable atomic templates.")


def _emit(result: CliResult, *, as_json: bool) -> None:
    if as_json:
        typer.echo(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
    else:
        typer.echo(f"[{result.status}] {result.summary}")


@template_app.command("list")
def list_templates(
    layer: str | None = typer.Option(None, "--layer", help="Filter by atom layer."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    db = Database(AumoSettings().db_path)
    db.ensure_initialized()
    atoms = TemplateRepo(db).list_atoms(layer=layer)
    _emit(CliResult(status="ok", summary={"count": len(atoms), "atoms": atoms}), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@template_app.command("show")
def show_template(
    atom_key: str = typer.Option(..., "--key", help="Template atom key."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    db = Database(AumoSettings().db_path)
    db.ensure_initialized()
    matches = [a for a in TemplateRepo(db).list_atoms() if a["atom_key"] == atom_key]
    if not matches:
        _emit(CliResult(status="blocked", summary={"error": f"Atom {atom_key!r} not found"}), as_json=as_json)
        raise typer.Exit(EXIT_ERROR)
    _emit(CliResult(status="ok", summary={"atom": matches[0]}), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@template_app.command("import")
def import_template(
    file: Path = typer.Option(..., "--file", help="YAML or JSON file describing a template atom."),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    raw = yaml.safe_load(file.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        _emit(CliResult(status="blocked", summary={"error": "Expected mapping"}), as_json=as_json)
        raise typer.Exit(EXIT_ERROR)
    db = Database(AumoSettings().db_path)
    db.ensure_initialized()
    saved = TemplateRepo(db).save_atom(
        atom_key=str(raw["atom_key"]),
        layer=str(raw["layer"]),
        name=str(raw.get("name") or raw["atom_key"]),
        platform=str(raw.get("platform") or ""),
        version=int(raw.get("version") or 1),
        spec=dict(raw.get("spec") or {}),
    )
    _emit(CliResult(status="ok", summary={"saved": saved["atom_key"], "version": saved["version"]}), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@template_app.command("export")
def export_templates(
    out: Path = typer.Option(..., "--out", help="Destination YAML file."),
    layer: str | None = typer.Option(None, "--layer"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    db = Database(AumoSettings().db_path)
    db.ensure_initialized()
    atoms = TemplateRepo(db).list_atoms(layer=layer)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(yaml.safe_dump({"atoms": atoms}, allow_unicode=True, sort_keys=False), encoding="utf-8")
    _emit(CliResult(status="ok", summary={"count": len(atoms)}, artifacts=[str(out.resolve())]), as_json=as_json)
    raise typer.Exit(EXIT_OK)


@template_app.command("diff")
def diff_templates(
    before: Path = typer.Option(..., "--before"),
    after: Path = typer.Option(..., "--after"),
    as_json: bool = typer.Option(True, "--json/--no-json"),
) -> None:
    b_data = yaml.safe_load(before.read_text(encoding="utf-8")) or {}
    a_data = yaml.safe_load(after.read_text(encoding="utf-8")) or {}
    diffs = diff_specs(b_data, a_data)
    _emit(CliResult(status="ok", summary={"diff_count": len(diffs), "diffs": diffs}), as_json=as_json)
    raise typer.Exit(EXIT_OK)
