"""Tests for team pack export/sync, Tools Engine login/status, and safe git upgrade."""

from __future__ import annotations

import json
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from aumo.api.app import create_app
from aumo.cli import sys_cmd
from aumo.cli.main import app
from aumo.core.config import AumoSettings
from aumo.core.crypto import (
    EnvMasterKeyProvider,
    SecretsProvider,
    build_secrets_provider,
    generate_master_key_b64,
)
from aumo.core.errors import EXIT_OK, EXIT_VALIDATION_BLOCKED
from aumo.storage.db import Database
from aumo.storage.repositories import (
    AccountRepo,
    AppRepo,
    AssetRepo,
    AuditRepo,
    ProfileRepo,
    TemplateRepo,
)
from aumo.storage.team_pack import TeamPackOptions, export_team_pack, sync_team_pack
from aumo.tools_engine.auth import (
    AuthRequiredError,
    ToolsAuthConfig,
    interactive_login_tools_engine,
)
from aumo.tools_engine.session import save_tools_session

runner = CliRunner()


def _seed_source_env(root: Path) -> tuple[AumoSettings, Database, SecretsProvider]:
    data_dir = root / "data"
    cfg_dir = root / "config"
    (cfg_dir / "templates").mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    (cfg_dir / "aumo.yaml").write_text(
        yaml.safe_dump(
            {
                "instance_name": "team-src",
                "write_policy": {"enabled": True, "require_diff_for_modify": True},
                "tools_engine": {
                    "api_base_url": "https://tools.example.internal",
                    "session_file": "./data/tools-engine-session.enc",
                },
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    (cfg_dir / "profiles.yaml").write_text("profiles:\n  - slug: alpha\n", encoding="utf-8")
    (cfg_dir / "forbidden_patterns.txt").write_text("# sample\n", encoding="utf-8")
    (cfg_dir / "templates" / "base.yaml").write_text("key: base\n", encoding="utf-8")

    # Excluded runtime files that must never enter the exported zip.
    (data_dir / "tools-engine-session.enc").write_text('{"secret":"personal"}', encoding="utf-8")
    (data_dir / "runtime_leases.db").write_bytes(b"lease-data")
    (data_dir / "aumo-server.pid").write_text('{"pid":9999}', encoding="utf-8")
    (data_dir / "logs").mkdir(exist_ok=True)
    (data_dir / "logs" / "server.log").write_text("log-line\n", encoding="utf-8")
    (data_dir / "legacy-ref").mkdir(exist_ok=True)
    (data_dir / "legacy-ref" / "old.txt").write_text("legacy\n", encoding="utf-8")

    src_key = generate_master_key_b64()
    settings = AumoSettings(
        data_dir=data_dir,
        config_dir=cfg_dir,
        key_backend="env",
        master_key=src_key,
        write_enabled=None,
    )
    db = Database(settings.db_path)
    db.ensure_initialized()
    secrets = build_secrets_provider("env", src_key)

    acc_repo = AccountRepo(db, secrets)
    max_acc = acc_repo.upsert_account(platform="max", label="max-main", role="aggregator")
    acc_repo.put_secret(int(max_acc["id"]), "api_key", {"api_key": "src-max-api-secret"})
    acc_repo.put_secret(int(max_acc["id"]), "browser_session", {"cookie": "src-browser-cookie"})

    prof_repo = ProfileRepo(db)
    prof = prof_repo.upsert_profile(
        slug="regular-alpha",
        display_name="Regular Alpha",
        category="regular_game",
        default_mediation="max",
        is_default=True,
    )
    prof_repo.bind_platform(int(prof["id"]), "max", int(max_acc["id"]), priority=1)

    tpl_repo = TemplateRepo(db)
    tpl_repo.save_atom(atom_key="l2-base", layer="l2_placement", name="Base L2", spec={"slots": 3})
    tpl_repo.save_bundle(
        bundle_key="bundle-alpha",
        name="Bundle Alpha",
        atom_refs={"l2": "l2-base"},
        mediation_platforms=["max"],
    )

    app_row = AppRepo(db).upsert_app(package_name="com.example.srcapp", product_id="10001", app_name="SrcApp")
    AssetRepo(db).upsert_asset(
        app_id=int(app_row["id"]),
        account_id=int(max_acc["id"]),
        platform="max",
        asset_layer="l1_app",
        external_id="max-app-1",
    )
    AuditRepo(db).record(action="seed", target_type="account", target_id="1", status="ok", detail={"note": "src"})

    return settings, db, secrets


def test_export_team_pack_reencrypts_cleans_and_boots_app(tmp_path: Path) -> None:
    src_root = tmp_path / "src_env"
    settings, db, secrets = _seed_source_env(src_root)
    src_counts_before = db.table_counts()

    out_zip = tmp_path / "exports" / "team-pack.zip"
    result = export_team_pack(
        settings,
        db,
        secrets,
        out_zip,
        options=TeamPackOptions(include_apps=False, include_browser_sessions=True, write_enabled=False),
    )

    assert result["self_check_ok"] is True
    assert result["zip_path"] == str(out_zip.resolve())
    assert result["size_bytes"] > 0
    assert len(result["sha256"]) == 64
    assert "master_key" not in json.dumps(result).lower()
    assert "src-max-api-secret" not in json.dumps(result)
    assert "src-browser-cookie" not in json.dumps(result)

    # Source DB remains untouched.
    assert db.table_counts() == src_counts_before

    # Extract into a fresh sandbox and verify contents & bootability.
    sandbox = tmp_path / "sandbox"
    with zipfile.ZipFile(out_zip, "r") as zf:
        names = set(zf.namelist())
        assert ".env" in names
        assert "README-IMPORT.txt" in names
        assert "data/aumo.db" in names
        assert "config/aumo.yaml" in names
        assert "config/profiles.yaml" in names
        assert "config/forbidden_patterns.txt" in names
        assert "config/templates/base.yaml" in names
        # Personal/runtime files strictly excluded.
        assert "data/tools-engine-session.enc" not in names
        assert "data/runtime_leases.db" not in names
        assert "data/aumo-server.pid" not in names
        assert not any(n.startswith("data/logs/") for n in names)
        assert not any(n.startswith("data/legacy-ref/") for n in names)
        assert not any(n.endswith(("-wal", "-shm")) for n in names)
        zf.extractall(sandbox)

    # Packaged config forces write_policy.enabled=False.
    pack_yaml = yaml.safe_load((sandbox / "config" / "aumo.yaml").read_text(encoding="utf-8"))
    assert pack_yaml["write_policy"]["enabled"] is False

    # Packaged .env carries a fresh shared key matching data/aumo.db.
    env_lines = dict(
        line.split("=", 1)
        for line in (sandbox / ".env").read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.strip().startswith("#")
    )
    assert env_lines["AUMO_KEY_BACKEND"] == "env"
    assert env_lines["AUMO_WRITE_ENABLED"] == "false"
    pack_key = env_lines["AUMO_MASTER_KEY"]
    assert pack_key != settings.master_key

    sandbox_settings = AumoSettings(
        data_dir=sandbox / "data",
        config_dir=sandbox / "config",
        key_backend="env",
        master_key=pack_key,
    )
    sandbox_db = Database(sandbox_settings.db_path)
    counts = sandbox_db.table_counts()
    assert counts["accounts"] == 1
    assert counts["account_secrets"] == 2
    assert counts["account_profiles"] == 1
    assert counts["account_profile_bindings"] == 1
    assert counts["template_atoms"] == 1
    assert counts["template_bundles"] == 1
    assert counts["apps"] == 0
    assert counts["app_platform_assets"] == 0
    assert counts["runs"] == 0
    assert counts["run_steps"] == 0
    assert counts["tools_configs"] == 0
    assert counts["audit_logs"] == 0

    # Verify secrets decrypt under the fresh pack key.
    sandbox_secrets = SecretsProvider(EnvMasterKeyProvider(pack_key))
    s_repo = AccountRepo(sandbox_db, sandbox_secrets)
    s_acc = s_repo.get_by_platform_label("max", "max-main")
    assert s_acc is not None
    assert s_repo.get_secret(int(s_acc["id"]), "api_key") == {"api_key": "src-max-api-secret"}
    assert s_repo.get_secret(int(s_acc["id"]), "browser_session") == {"cookie": "src-browser-cookie"}

    # Clean sandbox boots FastAPI create_app() cleanly.
    fastapi_app = create_app(sandbox_settings)
    assert fastapi_app.title == "AuMo Console API"

    # Exporting with include_browser_sessions=False skips browser_session secrets.
    out_zip_no_bs = tmp_path / "exports" / "team-pack-no-bs.zip"
    res_no_bs = export_team_pack(
        settings,
        db,
        secrets,
        out_zip_no_bs,
        options=TeamPackOptions(include_browser_sessions=False),
    )
    assert res_no_bs["counts"]["account_secrets"] == 1


def test_sync_team_pack_preserves_local_apps_audit_env_and_write_policy(tmp_path: Path) -> None:
    src_root = tmp_path / "src"
    src_settings, src_db, src_secrets = _seed_source_env(src_root)
    pack_zip = tmp_path / "pack.zip"
    export_team_pack(src_settings, src_db, src_secrets, pack_zip)

    # Prepare colleague's local installation with its own key, app, audit log, session, and write_policy.enabled=True.
    dst_root = tmp_path / "dst"
    dst_data = dst_root / "data"
    dst_cfg = dst_root / "config"
    dst_data.mkdir(parents=True)
    dst_cfg.mkdir(parents=True)
    (dst_root / ".env").write_text("AUMO_HTTP_PROXY=http://127.0.0.1:7897\n", encoding="utf-8")
    (dst_data / "tools-engine-session.enc").write_text("local-session-marker", encoding="utf-8")
    (dst_cfg / "aumo.yaml").write_text(
        yaml.safe_dump({"instance_name": "colleague-local", "write_policy": {"enabled": True}}),
        encoding="utf-8",
    )

    local_key = generate_master_key_b64()
    dst_settings = AumoSettings(data_dir=dst_data, config_dir=dst_cfg, key_backend="env", master_key=local_key)
    dst_db = Database(dst_settings.db_path)
    dst_db.ensure_initialized()
    dst_secrets = build_secrets_provider("env", local_key)

    local_app = AppRepo(dst_db).upsert_app(package_name="com.example.localapp", product_id="20002", app_name="LocalApp")
    AssetRepo(dst_db).upsert_asset(
        app_id=int(local_app["id"]),
        platform="topon",
        asset_layer="l1_app",
        external_id="tp-local-1",
    )
    AuditRepo(dst_db).record(action="local_op", target_type="app", target_id="20002", status="ok")

    sync_res = sync_team_pack(dst_settings, dst_db, dst_secrets, pack_zip, sync_config=True)
    assert sync_res["accounts_synced"] == 1
    assert sync_res["secrets_synced"] == 2
    assert sync_res["profiles_synced"] == 1
    assert sync_res["bindings_synced"] == 1
    assert sync_res["template_atoms_synced"] == 1
    assert sync_res["template_bundles_synced"] == 1
    assert sync_res["preserved_write_enabled"] is True

    # Local secret decrypts under colleague's own master key.
    dst_repo = AccountRepo(dst_db, dst_secrets)
    dst_acc = dst_repo.get_by_platform_label("max", "max-main")
    assert dst_acc is not None
    assert dst_repo.get_secret(int(dst_acc["id"]), "api_key") == {"api_key": "src-max-api-secret"}

    # Local profile binding remapped correctly.
    prof = ProfileRepo(dst_db).get_profile("regular-alpha")
    assert prof is not None
    assert prof["bindings"]["max"]["account_id"] == int(dst_acc["id"])

    # Local apps, assets, audit logs, .env, session file, and write_policy.enabled preserved.
    assert [a["package_name"] for a in AppRepo(dst_db).list_apps()] == ["com.example.localapp"]
    assert len(AssetRepo(dst_db).list_for_app(int(local_app["id"]))) == 1
    assert len(AuditRepo(dst_db).recent()) == 1
    assert (dst_root / ".env").read_text(encoding="utf-8") == "AUMO_HTTP_PROXY=http://127.0.0.1:7897\n"
    assert (dst_data / "tools-engine-session.enc").read_text(encoding="utf-8") == "local-session-marker"
    merged_yaml = yaml.safe_load((dst_cfg / "aumo.yaml").read_text(encoding="utf-8"))
    assert merged_yaml["write_policy"]["enabled"] is True
    assert merged_yaml["instance_name"] == "team-src"


def test_cli_tools_status_missing_and_valid_redacted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    cfg_dir = tmp_path / "config"
    data_dir.mkdir(parents=True)
    cfg_dir.mkdir(parents=True)
    key = generate_master_key_b64()
    monkeypatch.setenv("AUMO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("AUMO_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("AUMO_KEY_BACKEND", "env")
    monkeypatch.setenv("AUMO_MASTER_KEY", key)

    res_missing = runner.invoke(app, ["tools", "status", "--json"])
    assert res_missing.exit_code == EXIT_OK, res_missing.output
    missing_data = json.loads(res_missing.output)
    assert missing_data["status"] == "ok"
    assert missing_data["summary"]["exists"] is False
    assert missing_data["summary"]["has_token"] is False

    secrets = build_secrets_provider("env", key)
    session_path = data_dir / "tools-engine-session.enc"
    save_tools_session(
        session_path,
        {
            "version": 2,
            "token": "super-secret-tools-token-xyz",
            "user_info": {"email": "member@example.test", "real_name": "Member", "secret": "drop-me"},
            "storage_state": {"cookies": [], "origins": []},
            "updated_at": "2027-01-02T00:00:00+00:00",
        },
        secrets,
    )

    res_valid = runner.invoke(app, ["tools", "status", "--json"])
    assert res_valid.exit_code == EXIT_OK, res_valid.output
    assert "super-secret-tools-token-xyz" not in res_valid.output
    assert "drop-me" not in res_valid.output
    valid_data = json.loads(res_valid.output)
    assert valid_data["summary"]["exists"] is True
    assert valid_data["summary"]["decryptable"] is True
    assert valid_data["summary"]["has_token"] is True
    assert valid_data["summary"]["has_storage_state"] is True
    assert valid_data["summary"]["user"]["email"] == "member@example.test"


@pytest.mark.asyncio
async def test_interactive_login_tools_engine_timeout_raises_auth_required(tmp_path: Path) -> None:
    class _FakePage:
        url = "https://tools.example.internal/tools-engine-web/login"

        def set_default_timeout(self, ms: int) -> None:
            pass

        async def goto(self, url: str, **kwargs: Any) -> None:
            pass

        def is_closed(self) -> bool:
            return False

        async def evaluate(self, script: str) -> None:
            return None

    class _FakeContext:
        def __init__(self) -> None:
            self.pages = [_FakePage()]

        async def new_page(self) -> _FakePage:
            return self.pages[0]

        async def close(self) -> None:
            pass

    class _FakeBrowser:
        async def new_context(self, **kwargs: Any) -> _FakeContext:
            return _FakeContext()

        def is_connected(self) -> bool:
            return True

        async def close(self) -> None:
            pass

    class _FakeChromium:
        def __init__(self) -> None:
            self.launch_kwargs: dict[str, Any] = {}

        async def launch(self, **kwargs: Any) -> _FakeBrowser:
            self.launch_kwargs = dict(kwargs)
            return _FakeBrowser()

    fake_chromium = _FakeChromium()
    secrets = build_secrets_provider("env", generate_master_key_b64())
    cfg = ToolsAuthConfig(web_origin="https://tools.example.internal", channel=None, poll_interval_ms=20)
    with pytest.raises(AuthRequiredError):
        await interactive_login_tools_engine(
            cfg,
            tmp_path / "tools-engine-session.enc",
            secrets,
            timeout_seconds=1,
            proxy="http://127.0.0.1:7897",
            chromium=fake_chromium,
        )
    assert fake_chromium.launch_kwargs["headless"] is False
    assert fake_chromium.launch_kwargs["proxy"] == {"server": "http://127.0.0.1:7897"}


def test_cli_sys_upgrade_dirty_worktree_blocked_and_ff_pull(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AUMO_CONFIG_DIR", str(tmp_path / "config"))

    # Case 1: dirty tracked worktree blocks with exit code 20.
    def _dirty_run(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
        if args[:3] == ["git", "status", "--porcelain"]:
            return subprocess.CompletedProcess(args, 0, stdout=" M README.md\n", stderr="")
        raise AssertionError(f"Unexpected command on dirty worktree: {args}")

    monkeypatch.setattr(sys_cmd, "_run_cmd", _dirty_run)
    res_dirty = runner.invoke(app, ["sys", "upgrade", "--json"])
    assert res_dirty.exit_code == EXIT_VALIDATION_BLOCKED, res_dirty.output
    dirty_json = json.loads(res_dirty.output)
    assert dirty_json["status"] == "blocked"
    assert dirty_json["summary"]["error_code"] == "dirty_worktree"

    # Case 2: clean worktree pulls fast-forward, installs deps, initializes DB, restarts running service.
    calls: list[list[str]] = []
    rev_state = {"n": 0}
    restarted_calls: list[bool] = []

    def _clean_run(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[:3] == ["git", "status", "--porcelain"]:
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        if args[:3] == ["git", "rev-parse", "HEAD"]:
            rev_state["n"] += 1
            sha = "1111111111111111111111111111111111111111" if rev_state["n"] == 1 else "2222222222222222222222222222222222222222"
            return subprocess.CompletedProcess(args, 0, stdout=f"{sha}\n", stderr="")
        if args[:3] == ["git", "pull", "--ff-only"]:
            return subprocess.CompletedProcess(args, 0, stdout="Updating...\n", stderr="")
        if "-m" in args and "pip" in args:
            return subprocess.CompletedProcess(args, 0, stdout="Installed\n", stderr="")
        raise AssertionError(f"Unexpected command: {args}")

    monkeypatch.setattr(sys_cmd, "_run_cmd", _clean_run)
    monkeypatch.setattr(sys_cmd, "service_status", lambda settings: {"running": True})
    monkeypatch.setattr(sys_cmd, "restart_service", lambda settings: restarted_calls.append(True) or {"running": True})

    res_ok = runner.invoke(app, ["sys", "upgrade", "--json"])
    assert res_ok.exit_code == EXIT_OK, res_ok.output
    ok_json = json.loads(res_ok.output)
    assert ok_json["status"] == "ok"
    assert ok_json["summary"]["old_sha"] == "1111111111111111111111111111111111111111"
    assert ok_json["summary"]["new_sha"] == "2222222222222222222222222222222222222222"
    assert ok_json["summary"]["updated"] is True
    assert ok_json["summary"]["deps_installed"] is True
    assert ok_json["summary"]["table_count"] == 12
    assert ok_json["summary"]["restarted"] is True
    assert restarted_calls == [True]
    assert any(c[:3] == ["git", "pull", "--ff-only"] for c in calls)
