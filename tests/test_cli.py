"""Tests for the unified deterministic CLI JSON contract."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from aumo.cli.main import app

runner = CliRunner()


def test_cli_sys_doctor_init_and_account_list(tmp_path: Path, monkeypatch: object) -> None:
    monkeypatch.setenv("AUMO_DATA_DIR", str(tmp_path / "data"))  # type: ignore[attr-defined]
    monkeypatch.setenv("AUMO_CONFIG_DIR", str(tmp_path / "config"))  # type: ignore[attr-defined]

    res = runner.invoke(app, ["sys", "doctor", "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["status"] == "ok"
    assert data["summary"]["write_enabled"] is False

    res_init = runner.invoke(app, ["sys", "init", "--json"])
    assert res_init.exit_code == 0, res_init.output
    init_data = json.loads(res_init.output)
    assert init_data["summary"]["table_count"] == 12

    res_acc = runner.invoke(app, ["account", "list", "--json"])
    assert res_acc.exit_code == 0, res_acc.output
    acc_data = json.loads(res_acc.output)
    assert acc_data["status"] == "ok"
    assert acc_data["summary"]["count"] == 0
