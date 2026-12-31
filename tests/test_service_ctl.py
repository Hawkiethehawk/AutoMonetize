"""Unit tests for AuMo background server lifecycle commands."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from aumo.cli import service_ctl
from aumo.cli.main import app
from aumo.core.config import AumoSettings
from aumo.core.errors import AumoError


class _FakeProc:
    def __init__(self, pid: int, exit_code: int | None = None) -> None:
        self.pid = pid
        self._exit_code = exit_code

    def poll(self) -> int | None:
        return self._exit_code


def _make_settings(tmp_path: Path) -> AumoSettings:
    return AumoSettings(data_dir=tmp_path, host="127.0.0.1", port=18080)


def test_cli_help_lists_lifecycle_commands() -> None:
    runner = CliRunner()
    top_help = runner.invoke(app, ["--help"])
    sys_help = runner.invoke(app, ["sys", "--help"])
    assert top_help.exit_code == 0
    assert sys_help.exit_code == 0
    for name in ("start", "stop", "restart", "status"):
        assert name in top_help.stdout
        assert name in sys_help.stdout


def test_start_service_already_running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _make_settings(tmp_path)
    monkeypatch.setattr(service_ctl, "probe_health", lambda *_a, **_kw: {"status": "ok"})
    monkeypatch.setattr(service_ctl, "find_aumo_server_pids", lambda *_a, **_kw: [4242])

    res = service_ctl.start_service(settings)
    assert res["action"] == "already_running"
    assert res["running"] is True
    assert res["pids"] == [4242]


def test_start_service_refuses_occupied_non_aumo_port(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_settings(tmp_path)
    monkeypatch.setattr(service_ctl, "probe_health", lambda *_a, **_kw: None)
    monkeypatch.setattr(service_ctl, "is_port_listening", lambda *_a, **_kw: True)

    with pytest.raises(AumoError) as exc_info:
        service_ctl.start_service(settings)
    assert exc_info.value.error_code == "port_occupied"


def test_start_service_spawns_and_writes_pid_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_settings(tmp_path)
    probes = iter([None, {"status": "ok", "version": "2.0.0a1"}])
    monkeypatch.setattr(service_ctl, "probe_health", lambda *_a, **_kw: next(probes))
    monkeypatch.setattr(service_ctl, "is_port_listening", lambda *_a, **_kw: False)
    monkeypatch.setattr(service_ctl, "_spawn_detached", lambda *_a, **_kw: _FakeProc(9876))

    res = service_ctl.start_service(settings, timeout=2.0)
    assert res["action"] == "started"
    assert res["pid"] == 9876
    assert service_ctl.pid_file_path(settings).exists()


def test_stop_service_already_stopped_cleans_stale_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _make_settings(tmp_path)
    pfile = service_ctl.pid_file_path(settings)
    pfile.parent.mkdir(parents=True, exist_ok=True)
    pfile.write_text('{"pid": 1111, "port": 18080}', encoding="utf-8")

    monkeypatch.setattr(service_ctl, "find_aumo_server_pids", lambda *_a, **_kw: [])
    monkeypatch.setattr(service_ctl, "probe_health", lambda *_a, **_kw: None)
    monkeypatch.setattr(service_ctl, "is_port_listening", lambda *_a, **_kw: False)

    res = service_ctl.stop_service(settings)
    assert res["action"] == "already_stopped"
    assert res["stopped_pids"] == []
    assert not pfile.exists()


def test_stop_and_restart_and_status(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _make_settings(tmp_path)
    killed: list[int] = []

    monkeypatch.setattr(service_ctl, "find_aumo_server_pids", lambda *_a, **_kw: [2222])
    monkeypatch.setattr(
        service_ctl,
        "_terminate_pid",
        lambda pid: killed.append(pid) or True,
    )
    monkeypatch.setattr(service_ctl, "is_port_listening", lambda *_a, **_kw: False)

    stop_res = service_ctl.stop_service(settings, timeout=1.0)
    assert stop_res["action"] == "stopped"
    assert stop_res["stopped_pids"] == [2222]
    assert killed == [2222]

    calls: list[str] = []

    def _fake_stop(*_a: Any, **_kw: Any) -> dict[str, Any]:
        calls.append("stop")
        return {"action": "stopped", "stopped_pids": [2222]}

    def _fake_start(*_a: Any, **_kw: Any) -> dict[str, Any]:
        calls.append("start")
        return {"action": "started", "running": True, "pid": 3333, "url": "http://127.0.0.1:18080"}

    monkeypatch.setattr(service_ctl, "stop_service", _fake_stop)
    monkeypatch.setattr(service_ctl, "start_service", _fake_start)
    restart_res = service_ctl.restart_service(settings)
    assert restart_res["action"] == "restarted"
    assert restart_res["stopped_pids"] == [2222]
    assert restart_res["pid"] == 3333
    assert calls == ["stop", "start"]

    monkeypatch.setattr(service_ctl, "probe_health", lambda *_a, **_kw: {"status": "ok"})
    status_res = service_ctl.service_status(settings)
    assert status_res["running"] is True
    assert status_res["pids"] == [2222]


def test_background_python_prefers_pythonw_and_omits_detached_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_dir = tmp_path / "Scripts"
    fake_dir.mkdir()
    fake_py = fake_dir / "python.exe"
    fake_pyw = fake_dir / "pythonw.exe"
    fake_py.write_bytes(b"")
    fake_pyw.write_bytes(b"")

    monkeypatch.setattr(service_ctl.os, "name", "nt")
    monkeypatch.setattr(service_ctl.sys, "executable", str(fake_py))
    assert service_ctl._resolve_background_python() == str(fake_pyw)

    captured: dict[str, Any] = {}

    def _fake_popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return _FakeProc(5555)

    monkeypatch.setattr(service_ctl.subprocess, "Popen", _fake_popen)
    log_file = tmp_path / "logs" / "server.log"
    service_ctl._spawn_detached([str(fake_pyw), "-m", "aumo.cli.main"], log_file=log_file, cwd=str(tmp_path))
    flags = int(captured["kwargs"].get("creationflags", 0))
    assert flags & service_ctl._CREATE_NO_WINDOW
    assert not (flags & 0x00000008)  # DETACHED_PROCESS must never be combined with CREATE_NO_WINDOW
