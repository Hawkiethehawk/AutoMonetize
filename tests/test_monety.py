"""Tests for `src/aumo/monety/` change ledger, ADX 66 scoping, MAX report adapter, and CLI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aumo.cli.main import app as cli_app
from aumo.core.errors import ValidationBlockedError
from aumo.monety.ledger import ChangeLedger
from aumo.monety.max_report_adapter import MaxReportAdapter, MaxReportError
from aumo.monety.monitor import MonetyService, filter_adx_scope


def _seed_analytics(db_path: Path, monitors_dir: Path) -> int:
    ledger = ChangeLedger(db_path, read_only=False)
    batch_id = ledger.record_batch(
        {
            "batch_key": "batch-demo-1",
            "change_date_utc": "2026-12-20",
            "app_id": "app123",
            "app_name": "Sample Game",
            "package_name": "com.example.samplegame",
            "internal_code": "SG-01",
            "product_id": "99001",
            "account_label": "main-acct",
            "title": "Adjust waterfall floor",
            "category": "waterfall",
            "channel": "topon_api",
            "reason": "Improve ARPDAU",
            "status": "applied",
        },
        items=[
            {
                "scope_level": "ad_source",
                "placement_name": "rv_main",
                "network_firm_id": 6,
                "network_name": "Mintegral",
                "action_type": "update_floor",
                "field_name": "ecpm_floor",
                "old_value": 1.0,
                "new_value": 1.2,
                "note": "Normal network",
            },
            {
                "scope_level": "ad_source",
                "placement_name": "rv_main",
                "network_firm_id": 66,
                "network_name": "TopOn ADX",
                "action_type": "update_floor",
                "field_name": "ecpm_floor",
                "old_value": 0.5,
                "new_value": 0.6,
                "note": "ADX item",
            },
        ],
    )
    monitors_dir.mkdir(parents=True, exist_ok=True)
    (monitors_dir / "sg-01.json").write_text(
        json.dumps(
            {
                "slug": "sg-01",
                "app_id": "app123",
                "app_name": "Sample Game",
                "package_name": "com.example.samplegame",
                "internal_code": "SG-01",
                "mediation": "topon",
                "currency": "USD",
                "timezone": "UTC",
                "main_regions": ["US", "JP"],
                "readiness_status": "ready",
                "device_report_enabled": True,
            }
        ),
        encoding="utf-8",
    )
    (monitors_dir / "_disabled").mkdir()
    (monitors_dir / "_disabled" / "skip.json").write_text(json.dumps({"slug": "skip"}), encoding="utf-8")
    (monitors_dir / "runs").mkdir()
    (monitors_dir / "runs" / "snap.json").write_text(json.dumps({"slug": "snap"}), encoding="utf-8")
    return batch_id


def test_ledger_read_only_and_redaction(tmp_path: Path) -> None:
    db_path = tmp_path / "analytics.db"
    monitors_dir = tmp_path / "monitors"
    batch_id = _seed_analytics(db_path, monitors_dir)

    ro = ChangeLedger(db_path, read_only=True)
    with pytest.raises(PermissionError):
        ro.ensure_schema()

    summary = ro.summary()
    assert summary["db_exists"] is True
    assert summary["batch_count"] == 1
    assert summary["item_count"] == 2
    assert summary["distinct_apps"] == 1

    internal = ro.list_batches(app_filter="sg-01", output_mode="internal")
    assert len(internal) == 1
    assert internal[0]["package_name"] == "com.example.samplegame"

    redacted = ro.list_batches(output_mode="public_redacted")
    assert redacted[0]["package_name"].startswith("pkg_")
    assert redacted[0]["app_name"].startswith("app_")
    assert "com.example.samplegame" not in json.dumps(redacted)

    md = ro.render_markdown(internal, output_mode="public_redacted")
    assert "com.example.samplegame" not in md
    assert "Sample Game" not in md

    no_adx = ro.get_batch_items(batch_id, adx_scope="exclude_adx")
    only_adx = ro.get_batch_items(batch_id, adx_scope="adx_only")
    all_items = ro.get_batch_items(batch_id, adx_scope="include_all")
    assert len(all_items) == 2
    assert len(no_adx) == 1 and no_adx[0]["network_firm_id"] == 6
    assert len(only_adx) == 1 and only_adx[0]["network_firm_id"] == 66


def test_monitor_service_and_adx_scope(tmp_path: Path) -> None:
    db_path = tmp_path / "analytics.db"
    monitors_dir = tmp_path / "monitors"
    _seed_analytics(db_path, monitors_dir)

    svc = MonetyService(db_path, monitors_dir=monitors_dir)
    monitors = svc.list_monitors(output_mode="internal")
    assert [m["slug"] for m in monitors] == ["sg-01"]

    ov = svc.portfolio_overview(output_mode="public_redacted")
    assert ov["monitor_count"] == 1
    assert ov["by_mediation"] == {"topon": 1}
    assert "com.example.samplegame" not in json.dumps(ov)

    rows = [{"network_firm_id": 66}, {"network_name": "TopOn ADX"}, {"network_firm_id": 13, "network_name": "Vungle"}]
    assert len(filter_adx_scope(rows, scope="exclude_adx")) == 1
    assert len(filter_adx_scope(rows, scope="adx_only")) == 2
    with pytest.raises(ValidationBlockedError):
        filter_adx_scope(rows, scope="bad_scope")


def test_max_report_adapter_pagination_control_and_redaction() -> None:
    secret_key = "rk-top-secret-value-12345"
    pages = [
        {
            "code": 200,
            "results": [
                {
                    "day": "2026-12-20",
                    "application": f"Echo {secret_key}",
                    "package_name": "com.example.app",
                    "impressions": "10",
                    "estimated_revenue": "1.25",
                    "max_ad_unit_test": "Control",
                },
                {
                    "day": "2026-12-20",
                    "application": "Test row",
                    "package_name": "com.example.app",
                    "impressions": "5",
                    "estimated_revenue": "0.10",
                    "max_ad_unit_test": "true",
                },
            ],
        },
        {
            "code": 200,
            "results": [
                {
                    "day": "2026-12-21",
                    "application": "Normal",
                    "package_name": "com.example.app",
                    "impressions": "20",
                    "estimated_revenue": "2.50",
                    "max_ad_unit_test": None,
                }
            ],
        },
    ]
    calls = 0

    def fake_transport(req: Any, *, timeout: int, max_bytes: int) -> tuple[int, bytes]:
        nonlocal calls
        assert timeout > 0 and max_bytes > 0
        payload = pages[calls]
        calls += 1
        return 200, json.dumps(payload).encode("utf-8")

    adapter = MaxReportAdapter(secret_key, transport=fake_transport, page_limit=2, max_pages=5)
    rows, meta = adapter.fetch_network_report_with_meta(["com.example.app"], "2026-12-20", "2026-12-21")
    assert calls == 2
    assert meta["test_filtered_rows"] == 1
    assert len(rows) == 2
    assert rows[0]["impressions"] == 10
    assert rows[0]["max_ad_unit_test"] is False
    assert secret_key not in rows[0]["application"]

    # Redirect must be rejected without echoing key.
    redir_adapter = MaxReportAdapter(secret_key, transport=lambda *a, **kw: (302, b""))
    with pytest.raises(MaxReportError) as exc_info:
        redir_adapter.fetch_placement_report(["com.example.app"], "2026-12-20", "2026-12-21")
    assert exc_info.value.code == "redirect"
    assert secret_key not in str(exc_info.value)

    # Duplicate JSON key must be rejected.
    dup_adapter = MaxReportAdapter(
        secret_key,
        transport=lambda *a, **kw: (200, b'{"code":200,"code":200,"results":[]}'),
    )
    with pytest.raises(MaxReportError) as exc_info2:
        dup_adapter.fetch_placement_report(["com.example.app"], "2026-12-20", "2026-12-21")
    assert exc_info2.value.code == "invalid_response"


def test_monety_cli_commands(tmp_path: Path) -> None:
    db_path = tmp_path / "analytics.db"
    monitors_dir = tmp_path / "monitors"
    batch_id = _seed_analytics(db_path, monitors_dir)
    runner = CliRunner()

    r_status = runner.invoke(
        cli_app,
        ["monety", "status", "--db", str(db_path), "--monitors-dir", str(monitors_dir), "--output-mode", "public_redacted", "--json"],
    )
    assert r_status.exit_code == 0, r_status.stdout
    data = json.loads(r_status.stdout)
    assert data["summary"]["monitor_count"] == 1
    assert "com.example.samplegame" not in r_status.stdout

    r_mon = runner.invoke(
        cli_app,
        ["monety", "monitors", "--monitors-dir", str(monitors_dir), "--mediation", "topon", "--json"],
    )
    assert r_mon.exit_code == 0
    assert json.loads(r_mon.stdout)["summary"]["count"] == 1

    r_ch = runner.invoke(
        cli_app,
        ["monety", "changes", "--db", str(db_path), "--batch-id", str(batch_id), "--adx-scope", "exclude_adx", "--json"],
    )
    assert r_ch.exit_code == 0
    assert json.loads(r_ch.stdout)["summary"]["count"] == 1

    r_rep = runner.invoke(
        cli_app,
        ["monety", "report", "--db", str(db_path), "--output-mode", "public_redacted", "--format", "markdown"],
    )
    assert r_rep.exit_code == 0
    assert "Monetization Change Ledger (public_redacted)" in r_rep.stdout
    assert "com.example.samplegame" not in r_rep.stdout
