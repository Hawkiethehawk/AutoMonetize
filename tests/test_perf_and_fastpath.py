"""Tests for AuMo engine speed optimizations, L1 auto-activation, and fast-path CLI commands."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from aumo.cli.main import app as cli_app
from aumo.core.config import ExternalYamlConfig, WritePolicyConfig
from aumo.core.crypto import build_secrets_provider
from aumo.core.errors import EXIT_OK, EXIT_VALIDATION_BLOCKED
from aumo.core.models import AdFormat, L2PlacementsReady
from aumo.core.rate_limit import TokenBucketRateLimiter
from aumo.engine.planner import ExecutionPlanner
from aumo.engine.runner import ExecutionHooks, ExecutionRunner
from aumo.engine.wiring import OrchestratorWiring
from aumo.platforms.aggregators.max import MaxAdapter
from aumo.platforms.base import AdapterContext, MaxNetworkBindingSpec
from aumo.storage.db import Database
from aumo.storage.leases import CrossProcessRateLimiter
from aumo.storage.repositories import AccountRepo, AppRepo, AssetRepo, ProfileRepo, TemplateRepo
from aumo.templates.models import (
    L2PlacementSpec,
    L4SourceFloorSpec,
    PlacementUnitTemplate,
    SourceFloorEntry,
    TemplateBundleSpec,
)


@pytest.mark.asyncio
async def test_cross_process_rate_limiter_per_platform_isolation(tmp_path: Path) -> None:
    lease_db = tmp_path / "runtime_leases.db"
    rl = CrossProcessRateLimiter(
        lease_db,
        requests_per_minute=3000,
        min_interval_seconds=0.02,
        per_platform_limits={
            "bigo": (600, 0.14),
            "max": (3000, 0.02),
        },
    )

    bigo_ts: list[float] = []
    max_ts: list[float] = []

    async def hit_bigo() -> None:
        await rl.acquire("bigo:19")
        bigo_ts.append(time.monotonic())

    async def hit_max() -> None:
        await rl.acquire("max:20")
        max_ts.append(time.monotonic())

    await asyncio.gather(hit_bigo(), hit_bigo(), hit_max(), hit_max(), hit_max())
    bigo_ts.sort()
    max_ts.sort()

    # BIGO strictly respects its 0.14s spacing while MAX completes quickly without waiting on BIGO.
    assert (bigo_ts[1] - bigo_ts[0]) >= 0.12
    assert (max_ts[-1] - max_ts[0]) < 0.12


@pytest.mark.asyncio
async def test_max_bind_network_sources_bounded_concurrency() -> None:
    active = 0
    max_active = 0
    unit_state: dict[str, dict[str, Any]] = {
        f"u{i}": {
            "id": f"u{i}",
            "name": f"unit_{i}",
            "platform": "android",
            "ad_format": "INTER",
            "package_name": "com.example.speed",
            "disabled": False,
            "ad_network_settings": [
                {"ADMOB_BIDDING": {"ad_network_app_id": "ca-app-pub-1~1", "disabled": False, "ad_network_ad_units": [{"ad_network_ad_unit_id": f"ca-app-pub-1/{i}", "countries": {"type": "EXCLUDE", "values": []}, "disabled": False}]}}
            ],
        }
        for i in range(6)
    }

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, max_active
        uid = request.url.path.rsplit("/", 1)[-1]
        if request.method == "GET":
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.05)
            active -= 1
            return httpx.Response(200, json=unit_state[uid])
        body = json.loads(request.content.decode("utf-8"))
        unit_state[uid] = body
        return httpx.Response(200, json=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ctx = AdapterContext(
            account_id=1,
            credentials={"api_key": "test-key"},
            write_policy=WritePolicyConfig(enabled=True),
            rate_limiter=TokenBucketRateLimiter(requests_per_minute=6000, min_interval_seconds=0.0),
            http_client=client,
        )
        adapter = MaxAdapter(ctx, max_concurrency=3)
        bindings = [
            MaxNetworkBindingSpec(
                ad_unit_id=f"u{i}",
                audience_role="inter_old",
                network_key="BIGO_BIDDING",
                ad_network_app_id="12548404",
                ad_network_ad_unit_id=f"12548404-slot-{i}",
            )
            for i in range(6)
        ]
        res = await adapter.bind_network_sources(bindings)

    assert max_active >= 2
    assert max_active <= 3
    assert res["updated_units"] == [f"u{i}" for i in range(6)]
    assert res["fallback_errors"] == []
    # Existing ADMOB_BIDDING preserved on every unit.
    for i in range(6):
        ns = MaxAdapter._normalize_network_settings(unit_state[f"u{i}"]["ad_network_settings"])
        assert "ADMOB_BIDDING" in ns
        assert "BIGO_BIDDING" in ns


@pytest.mark.asyncio
async def test_runner_parallel_apps_overlap_and_preserve_order(tmp_path: Path) -> None:
    db = Database(tmp_path / "aumo.db")
    db.ensure_initialized()
    planner = ExecutionPlanner(db, ExternalYamlConfig())
    plan = planner.create_plan(
        mode="create",
        apps=[
            {"package_name": "com.example.p1", "product_id": "1001", "category": "regular_game"},
            {"package_name": "com.example.p2", "product_id": "1002", "category": "regular_game"},
        ],
        mediation_platforms=["max"],
        networks=["bigo"],
        layers=["l3"],
    )
    pid = plan["plan_id"]
    planner.confirm_plan(pid)

    events: list[str] = []
    active = 0
    max_active = 0

    async def l3_handler(step: dict[str, Any], _l2: L2PlacementsReady | None) -> dict[str, Any]:
        nonlocal active, max_active
        events.append(f"{step['app_package']}:{step['platform']}:start")
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.08)
        active -= 1
        events.append(f"{step['app_package']}:{step['platform']}:end")
        return {"platform": step["platform"], "ok": True}

    summary = await ExecutionRunner(db, hooks=ExecutionHooks(l3_handler=l3_handler)).execute_plan(
        pid, max_parallel_apps=2
    )

    assert summary["status"] == "completed"
    # Two apps execute concurrently.
    assert max_active == 2
    # Per-app order preserved: BIGO finishes before MAX starts for each app.
    for pkg in ("com.example.p1", "com.example.p2"):
        assert events.index(f"{pkg}:bigo:end") < events.index(f"{pkg}:max:start")


def test_apply_verify_and_auto_activate_l1_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    master_key = base64.b64encode(os.urandom(32)).decode("ascii")
    monkeypatch.setenv("AUMO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("AUMO_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("AUMO_KEY_BACKEND", "env")
    monkeypatch.setenv("AUMO_MASTER_KEY", master_key)
    monkeypatch.setenv("AUMO_WRITE_ENABLED", "true")

    (config_dir / "aumo.yaml").write_text(
        """
default_regular_game_profile: "regular-game-test"
write_policy:
  enabled: false
rate_limits:
  max:
    requests_per_minute: 6000
    min_interval_seconds: 0.0
  bigo:
    requests_per_minute: 6000
    min_interval_seconds: 0.0
  default:
    requests_per_minute: 6000
    min_interval_seconds: 0.0
""",
        encoding="utf-8",
    )

    db = Database(data_dir / "aumo.db")
    db.ensure_initialized()
    secrets = build_secrets_provider("env", master_key)
    acct_repo = AccountRepo(db, secrets)
    profile_repo = ProfileRepo(db)
    app_repo = AppRepo(db)
    asset_repo = AssetRepo(db)
    tpl_repo = TemplateRepo(db)

    max_acct = int(acct_repo.upsert_account(platform="max", label="max-test")["id"])
    acct_repo.put_secret(max_acct, "api_key", {"api_key": "fake-max-key"})
    bigo_acct = int(acct_repo.upsert_account(platform="bigo", label="bigo-test")["id"])
    acct_repo.put_secret(bigo_acct, "api_key", {"developer_id": "dev-1", "token": "tok-1"})

    prof = profile_repo.upsert_profile(
        slug="regular-game-test",
        display_name="Test",
        category="regular_game",
        default_mediation="max",
        is_default=True,
    )
    profile_repo.bind_platform(int(prof["id"]), "max", max_acct)
    profile_repo.bind_platform(int(prof["id"]), "bigo", bigo_acct)

    tpl_repo.save_atom(
        atom_key="max-l2-test",
        layer="l2_placement",
        name="MAX L2",
        spec=L2PlacementSpec(
            aggregator="max",
            units=[PlacementUnitTemplate(role="inter_old", name_template="GP_applovin_{product_id}_int_old_0", ad_format=AdFormat.INTERSTITIAL)],
        ).model_dump(mode="json"),
    )
    tpl_repo.save_atom(
        atom_key="max-l4-test",
        layer="l4_source_floor",
        name="MAX L4",
        spec=L4SourceFloorSpec(
            aggregator="max",
            sources=[SourceFloorEntry(placement_role="inter_old", network_platform="bigo", bidding=True, count=1)],
        ).model_dump(mode="json"),
    )
    tpl_repo.save_bundle(
        bundle_key="max-test-bundle",
        name="MAX Test Bundle",
        category="regular_game",
        mediation_platforms=["max"],
        atom_refs=TemplateBundleSpec(
            bundle_key="max-test-bundle",
            name="MAX Test Bundle",
            category="regular_game",
            mediation_platforms=["max"],
            l2_placement_refs=["max-l2-test@1"],
            l4_source_floor_refs=["max-l4-test@1"],
        ).model_dump(mode="json"),
    )

    app_row = app_repo.upsert_app(
        package_name="com.example.fast",
        product_id="99001",
        internal_code="NGB-H5-test-gp",
        category="regular_game",
    )
    app_id = int(app_row["id"])
    asset_repo.upsert_asset(
        app_id=app_id,
        platform="max",
        account_id=max_acct,
        asset_layer="l1_app",
        asset_role="app",
        external_id="com.example.fast",
        status="active",
    )
    asset_repo.upsert_asset(
        app_id=app_id,
        platform="max",
        account_id=max_acct,
        asset_layer="l2_unit",
        asset_role="inter_old",
        external_id="max-u-1",
        ad_format="interstitial",
        status="active",
        payload={"name": "GP_applovin_99001_int_old_0"},
    )
    asset_repo.upsert_asset(
        app_id=app_id,
        platform="bigo",
        account_id=bigo_acct,
        asset_layer="l1_app",
        asset_role="app",
        external_id="12345678",
        status="pending_review",
        payload={"raw_status": "1"},
    )

    # 1. `apply` without `--yes` is blocked
    runner = CliRunner()
    blocked = runner.invoke(
        cli_app,
        ["run", "apply", "--package", "com.example.fast", "--mediation", "max", "--networks", "bigo", "--layers", "l3", "--json"],
    )
    assert blocked.exit_code == EXIT_VALIDATION_BLOCKED

    # 2. Fake BIGO + MAX HTTP transport shared across execute & verify
    bigo_slots: list[dict[str, Any]] = []
    max_units: dict[str, dict[str, Any]] = {
        "max-u-1": {
            "id": "max-u-1",
            "name": "GP_applovin_99001_int_old_0",
            "platform": "android",
            "ad_format": "INTER",
            "package_name": "com.example.fast",
            "disabled": False,
            "ad_network_settings": [],
        }
    }
    clients_created = 0

    async def mock_http(request: httpx.Request) -> httpx.Response:
        if request.url.host == "www.bigossp.com":
            if request.url.path == "/open/slot/add":
                body = json.loads(request.content.decode("utf-8"))
                slot = {
                    "slotCode": "12345678-9001",
                    "name": body["name"],
                    "adType": body["adType"],
                    "auctionType": body["auctionType"],
                }
                bigo_slots.append(slot)
                return httpx.Response(200, json={"code": "100", "status": 0, "result": slot})
            if request.url.path == "/open/slot/list":
                return httpx.Response(200, json={"code": "100", "status": 0, "result": {"list": bigo_slots, "total": len(bigo_slots)}})
        if request.url.host == "o.applovin.com":
            if request.url.path == "/mediation/v1/ad_units":
                return httpx.Response(200, json=list(max_units.values()))
            uid = request.url.path.rsplit("/", 1)[-1]
            if request.method == "GET":
                return httpx.Response(200, json=max_units[uid])
            body = json.loads(request.content.decode("utf-8"))
            max_units[uid] = body
            return httpx.Response(200, json=body)
        return httpx.Response(404, json={"error": str(request.url)})

    import aumo.cli.run_cmd as run_cmd_mod

    orig_builder = run_cmd_mod._build_shared_http_client

    def fake_builder(settings: Any) -> httpx.AsyncClient:
        nonlocal clients_created
        clients_created += 1
        return httpx.AsyncClient(transport=httpx.MockTransport(mock_http))

    monkeypatch.setattr(run_cmd_mod, "_build_shared_http_client", fake_builder)
    _ = orig_builder

    # 3. One-shot `apply --yes --verify` executes L3 + auto-activates BIGO L1 + verifies live
    res = runner.invoke(
        cli_app,
        [
            "run",
            "apply",
            "--package",
            "com.example.fast",
            "--mediation",
            "max",
            "--networks",
            "bigo",
            "--layers",
            "l3",
            "--bundle",
            "max-test-bundle",
            "--profile",
            "regular-game-test",
            "--yes",
            "--verify",
            "--json",
        ],
    )
    assert res.exit_code == EXIT_OK, res.output
    data = json.loads(res.output)
    assert data["status"] == "ok"
    assert data["summary"]["verification"]["verified"] is True
    assert clients_created == 1

    # Verify BIGO L1 app status auto-upgraded to active (raw_status="2")
    bigo_l1 = [a for a in asset_repo.list_for_app(app_id, asset_layer="l1_app") if a["platform"] == "bigo"][0]
    assert bigo_l1["status"] == "active"
    assert json.loads(str(bigo_l1["payload_json"]))["raw_status"] == "2"

    # 4. Standalone read-only `verify` works with AUMO_WRITE_ENABLED=false
    monkeypatch.setenv("AUMO_WRITE_ENABLED", "false")
    v_ok = runner.invoke(cli_app, ["run", "verify", "--plan-id", data["plan_id"], "--json"])
    assert v_ok.exit_code == EXIT_OK, v_ok.output
    assert json.loads(v_ok.output)["summary"]["verified"] is True

    # 5. Tampering live MAX bindings causes `verify` to fail with exit 20
    max_units["max-u-1"]["ad_network_settings"] = []
    v_fail = runner.invoke(cli_app, ["run", "verify", "--plan-id", data["plan_id"], "--json"])
    assert v_fail.exit_code == EXIT_VALIDATION_BLOCKED
    assert json.loads(v_fail.output)["summary"]["verified"] is False
    _ = OrchestratorWiring
