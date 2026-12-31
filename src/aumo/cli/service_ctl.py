"""Local WebUI daemon lifecycle controller (`start`, `stop`, `restart`, `status`)."""

from __future__ import annotations

import json
import os
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from aumo.core.config import AumoSettings
from aumo.core.errors import AumoError

_CREATE_NO_WINDOW = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
_CREATE_NEW_PROCESS_GROUP = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_STILL_ACTIVE = 259
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


def _resolve_background_python() -> str:
    """Prefer windowless pythonw.exe on Windows to prevent terminal popups."""
    if os.name == "nt":
        current = Path(sys.executable)
        if current.name.lower() != "pythonw.exe":
            sibling = current.with_name("pythonw.exe")
            if sibling.is_file():
                return str(sibling)
    return sys.executable


def _hidden_startupinfo() -> Any:
    if os.name != "nt":
        return None
    startupinfo_cls = getattr(subprocess, "STARTUPINFO", None)
    if startupinfo_cls is None:
        return None
    si = startupinfo_cls()
    si.dwFlags |= int(getattr(subprocess, "STARTF_USESHOWWINDOW", 0))
    si.wShowWindow = 0
    return si


def _connect_host(host: str) -> str:
    cleaned = host.strip()
    if cleaned in {"", "0.0.0.0", "::"}:
        return "127.0.0.1"
    return cleaned


def _format_url(host: str, port: int) -> str:
    target = _connect_host(host)
    if ":" in target and not target.startswith("["):
        return f"http://[{target}]:{port}"
    return f"http://{target}:{port}"


def pid_file_path(settings: AumoSettings) -> Path:
    return settings.data_dir / "aumo-server.pid"


def log_file_path(settings: AumoSettings) -> Path:
    return settings.data_dir / "logs" / "server.log"


def _effective_addr(
    settings: AumoSettings,
    host: str | None = None,
    port: int | None = None,
) -> tuple[str, int]:
    return (host or settings.host, port if port is not None else settings.port)


def probe_health(host: str, port: int, *, timeout: float = 1.5) -> dict[str, Any] | None:
    """Probe AuMo health endpoint directly without system HTTP proxy interference."""
    url = f"{_format_url(host, port)}/api/system/health"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            if int(getattr(resp, "status", 0)) != 200:
                return None
            payload = json.loads(resp.read().decode("utf-8"))
            if isinstance(payload, dict) and payload.get("status") == "ok":
                return payload
            return None
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
        return None


def is_port_listening(host: str, port: int, *, timeout: float = 0.6) -> bool:
    """Return True if a TCP listener accepts connections on (host, port)."""
    target = _connect_host(host)
    try:
        with socket.create_connection((target, port), timeout=timeout):
            return True
    except OSError:
        return False


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = getattr(ctypes, "windll", None)
            if kernel32 is None:
                return False
            handle = kernel32.kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                if not kernel32.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return int(exit_code.value) == _STILL_ACTIVE
            finally:
                kernel32.kernel32.CloseHandle(handle)
        except OSError:
            return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _match_aumo_cmdline(cmdline: str, port: int) -> bool:
    lower = cmdline.lower()
    if "aumo" not in lower or "sys up" not in lower:
        return False
    port_match = re.search(r"--port(?:=|\s+)(\d+)", lower)
    if port_match:
        return int(port_match.group(1)) == port
    return port == 8000


def _read_pid_file(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def _write_pid_file(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _remove_pid_file(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _scan_system_aumo_pids(port: int) -> list[int]:
    self_pid = os.getpid()
    found: list[int] = []
    if os.name == "nt":
        ps_cmd = (
            "Get-CimInstance Win32_Process | "
            "Where-Object { $_.ProcessId -ne $PID -and $_.Name -notmatch '^(powershell|pwsh)(\\.exe)?$' "
            "-and $_.CommandLine -match 'aumo' -and $_.CommandLine -match 'sys up' } | "
            "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_cmd],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
                creationflags=_CREATE_NO_WINDOW,
            )
            raw = (proc.stdout or "").strip()
            if not raw:
                return []
            parsed = json.loads(raw)
            rows = parsed if isinstance(parsed, list) else [parsed]
            for row in rows:
                if not isinstance(row, dict):
                    continue
                pid = int(row.get("ProcessId") or 0)
                cmdline = str(row.get("CommandLine") or "")
                if pid > 0 and pid != self_pid and _match_aumo_cmdline(cmdline, port):
                    found.append(pid)
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError):
            return []
        return found

    try:
        proc = subprocess.run(
            ["ps", "-ax", "-o", "pid=,args="],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        for line in (proc.stdout or "").splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            parts = stripped.split(None, 1)
            if len(parts) < 2:
                continue
            try:
                pid = int(parts[0])
            except ValueError:
                continue
            if pid > 0 and pid != self_pid and _match_aumo_cmdline(parts[1], port):
                found.append(pid)
    except (OSError, subprocess.SubprocessError):
        return []
    return found


def find_aumo_server_pids(settings: AumoSettings, port: int) -> list[int]:
    """Return deduplicated live PIDs belonging to the AuMo server on `port`."""
    pids: list[int] = []
    meta = _read_pid_file(pid_file_path(settings))
    if meta is not None:
        meta_pid = int(meta.get("pid") or 0)
        meta_port = int(meta.get("port") or 0)
        if meta_pid > 0 and meta_pid != os.getpid() and meta_port == port and _is_pid_alive(meta_pid):
            pids.append(meta_pid)
    for pid in _scan_system_aumo_pids(port):
        if pid not in pids:
            pids.append(pid)
    return pids


def _terminate_pid(pid: int) -> bool:
    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
                creationflags=_CREATE_NO_WINDOW,
            )
            return proc.returncode == 0 or not _is_pid_alive(pid)
        except (OSError, subprocess.SubprocessError):
            return False

    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except OSError:
        return False

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if not _is_pid_alive(pid):
            return True
        time.sleep(0.1)
    try:
        os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return True


def _spawn_detached(command: list[str], *, log_file: Path, cwd: str) -> subprocess.Popen[bytes]:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_fh = open(log_file, "ab")  # noqa: SIM115
    try:
        if os.name == "nt":
            # Never combine CREATE_NO_WINDOW with DETACHED_PROCESS (mutually exclusive on Win32).
            base_flags = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
            si = _hidden_startupinfo()
            try:
                return subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=log_fh,
                    stderr=log_fh,
                    cwd=cwd,
                    close_fds=True,
                    creationflags=base_flags | _CREATE_BREAKAWAY_FROM_JOB,
                    startupinfo=si,
                )
            except OSError:
                return subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=log_fh,
                    stderr=log_fh,
                    cwd=cwd,
                    close_fds=True,
                    creationflags=base_flags,
                    startupinfo=si,
                )
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log_fh,
            stderr=log_fh,
            cwd=cwd,
            close_fds=True,
            start_new_session=True,
        )
    finally:
        log_fh.close()


def service_status(
    settings: AumoSettings,
    *,
    host: str | None = None,
    port: int | None = None,
) -> dict[str, Any]:
    """Inspect current AuMo WebUI server health and managed PIDs."""
    effective_host, effective_port = _effective_addr(settings, host, port)
    health = probe_health(effective_host, effective_port)
    listening = health is not None or is_port_listening(effective_host, effective_port)
    pids = find_aumo_server_pids(settings, effective_port)
    return {
        "running": health is not None,
        "port_listening": listening,
        "url": _format_url(effective_host, effective_port),
        "pids": pids,
        "pid_file": str(pid_file_path(settings)),
        "log_file": str(log_file_path(settings)),
        "health": health,
    }


def start_service(
    settings: AumoSettings,
    *,
    host: str | None = None,
    port: int | None = None,
    timeout: float = 15.0,
    open_browser: bool = False,
) -> dict[str, Any]:
    """Start the AuMo WebUI server in the background and wait for health check."""
    effective_host, effective_port = _effective_addr(settings, host, port)
    url = _format_url(effective_host, effective_port)
    pfile = pid_file_path(settings)
    lfile = log_file_path(settings)

    health = probe_health(effective_host, effective_port)
    if health is not None:
        pids = find_aumo_server_pids(settings, effective_port)
        if open_browser:
            webbrowser.open(url)
        return {
            "action": "already_running",
            "running": True,
            "url": url,
            "pids": pids,
            "pid_file": str(pfile),
            "log_file": str(lfile),
            "health": health,
        }

    if is_port_listening(effective_host, effective_port):
        raise AumoError(
            f"Port {effective_port} is already occupied by a non-AuMo process.",
            error_code="port_occupied",
            details={"host": effective_host, "port": effective_port, "url": url},
        )

    command = [
        _resolve_background_python(),
        "-m",
        "aumo.cli.main",
        "sys",
        "up",
        "--host",
        effective_host,
        "--port",
        str(effective_port),
        "--no-browser",
    ]
    proc = _spawn_detached(command, log_file=lfile, cwd=str(Path.cwd()))

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        exit_code = proc.poll()
        if exit_code is not None:
            raise AumoError(
                f"AuMo server exited early with code {exit_code}. Check log: {lfile}",
                error_code="start_failed",
                details={"pid": proc.pid, "exit_code": exit_code, "log_file": str(lfile)},
            )
        health = probe_health(effective_host, effective_port, timeout=1.0)
        if health is not None:
            _write_pid_file(
                pfile,
                {
                    "pid": proc.pid,
                    "host": effective_host,
                    "port": effective_port,
                    "started_at": datetime.now(UTC).isoformat(),
                    "log_file": str(lfile),
                    "command": command,
                },
            )
            if open_browser:
                webbrowser.open(url)
            return {
                "action": "started",
                "running": True,
                "pid": proc.pid,
                "url": url,
                "pid_file": str(pfile),
                "log_file": str(lfile),
                "health": health,
            }
        time.sleep(0.3)

    raise AumoError(
        f"Timed out waiting for AuMo server health check at {url}. Check log: {lfile}",
        error_code="start_failed",
        details={"pid": proc.pid, "url": url, "log_file": str(lfile)},
    )


def stop_service(
    settings: AumoSettings,
    *,
    host: str | None = None,
    port: int | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Stop managed AuMo WebUI server process(es) on the configured port."""
    effective_host, effective_port = _effective_addr(settings, host, port)
    url = _format_url(effective_host, effective_port)
    pfile = pid_file_path(settings)

    pids = find_aumo_server_pids(settings, effective_port)
    if not pids:
        if probe_health(effective_host, effective_port) is None:
            if is_port_listening(effective_host, effective_port):
                raise AumoError(
                    f"Port {effective_port} is occupied by a non-AuMo process; refusing to stop it.",
                    error_code="port_occupied",
                    details={"host": effective_host, "port": effective_port, "url": url},
                )
            _remove_pid_file(pfile)
            return {
                "action": "already_stopped",
                "running": False,
                "url": url,
                "stopped_pids": [],
            }
        raise AumoError(
            f"AuMo server is responding at {url} but no managed PID could be located.",
            error_code="stop_failed",
            details={"host": effective_host, "port": effective_port, "url": url},
        )

    stopped: list[int] = []
    for pid in pids:
        if _terminate_pid(pid):
            stopped.append(pid)

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not is_port_listening(effective_host, effective_port):
            break
        time.sleep(0.25)

    still_listening = is_port_listening(effective_host, effective_port)
    if not still_listening:
        _remove_pid_file(pfile)
    return {
        "action": "stopped",
        "running": still_listening,
        "url": url,
        "stopped_pids": stopped,
        "still_listening": still_listening,
    }


def restart_service(
    settings: AumoSettings,
    *,
    host: str | None = None,
    port: int | None = None,
    timeout: float = 15.0,
    open_browser: bool = False,
) -> dict[str, Any]:
    """Stop any running AuMo WebUI server on the port and start a fresh instance."""
    stop_res = stop_service(settings, host=host, port=port, timeout=min(timeout, 10.0))
    start_res = start_service(
        settings,
        host=host,
        port=port,
        timeout=timeout,
        open_browser=open_browser,
    )
    return {
        **start_res,
        "action": "restarted",
        "stopped_pids": stop_res.get("stopped_pids", []),
    }
