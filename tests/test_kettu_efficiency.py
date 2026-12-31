"""Tests for Kettu & multi-agent efficiency enhancements:
1. Cross-process SQLite sidecar leases & rate-limit windows (keeps `aumo.db` at 12 tables).
2. `aumo run plan --from-feishu --packages ...` one-shot multi-package planning.
3. Bounded time-slice execution (`time_budget_seconds` -> `in_progress`, exit 12) and `aumo run wait`.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from aumo.cli.main import app as cli_app
from aumo.core.config import ExternalYamlConfig, FeishuConfig
from aumo.core.errors import EXIT_IN_PROGRESS, EXIT_OK, EXIT_WAITING_HUMAN, ConflictError
from aumo.core.models import L2PlacementsReady
from aumo.engine.planner import ExecutionPlanner
from aumo.engine.runner import ExecutionHooks, ExecutionRunner
from aumo.intake.feishu import FeishuIntakeClient
from aumo.storage.db import Database
from aumo.storage.leases import CrossProcessCoordinator, CrossProcessRateLimiter


@pytest.mark.asyncio
async def test_cross_process_leases_and_rate_limiter_keep_12_tables(tmp_path: Path) -> None:
    core_db = Database(tmp_path / "aumo.db")
    core_db.ensure_initialized()
    lease_db = tmp_path / "runtime_leases.db"

    c1 = CrossProcessCoordinator(lease_db)
    c2 = CrossProcessCoordinator(lease_db)

    # 1. Mutual exclusion on account lease
    active_count = 0
    max_active = 0

    async def worker(coord: CrossProcessCoordinator, owner: str) -> None:
        nonlocal active_count, max_active
        async with coord.hold_lease("acct:pangle:1", owner=owner, ttl_seconds=5.0, wait_timeout=2.0, poll_interval=0.01):
            active_count += 1
            max_active = max(max_active, active_count)
            await asyncio.sleep(0.05)
            active_count -= 1

    await asyncio.gather(worker(c1, "worker-a"), worker(c2, "worker-b"))
    assert max_active == 1

    # 2. Expired TTL lease automatic reclamation (crash-safe)
    assert c1.try_acquire_lease("acct:bigo:1", owner="crashed", ttl_seconds=1.0) is True
    with c2.lease_db_path.open("rb"):
        pass
    import sqlite3

    conn = sqlite3.connect(str(lease_db))
    conn.execute("UPDATE leases SET expires_at = ? WHERE lease_key = 'acct:bigo:1';", (time.time() - 10.0,))
    conn.commit()
    conn.close()
    assert c2.try_acquire_lease("acct:bigo:1", owner="recovered", ttl_seconds=5.0) is True

    # 3. plan_lease zero-wait conflict guard
    async with c1.plan_lease("plan-123", owner="worker-a"):
        with pytest.raises(ConflictError):
            async with c2.plan_lease("plan-123", owner="worker-b"):
                pass

    # 4. CrossProcessRateLimiter enforces spacing across two independent instances
    rl1 = CrossProcessRateLimiter(lease_db, requests_per_minute=600, min_interval_seconds=0.08)
    rl2 = CrossProcessRateLimiter(lease_db, requests_per_minute=600, min_interval_seconds=0.08)
    timestamps: list[float] = []

    async def hit(rl: CrossProcessRateLimiter) -> None:
        await rl.acquire("topon:1")
        timestamps.append(time.monotonic())

    await asyncio.gather(hit(rl1), hit(rl2), hit(rl1))
    timestamps.sort()
    assert (timestamps[1] - timestamps[0]) >= 0.06
    assert (timestamps[2] - timestamps[1]) >= 0.06

    # 5. Core aumo.db strictly remains 12 tables
    assert len(core_db.list_tables()) == 12


def test_from_feishu_multi_package_plan_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "aumo.yaml").write_text(
        """
default_regular_game_profile: "regular-game-alpha"
feishu:
  app_id_env: "TEST_FEISHU_ID"
  app_secret_env: "TEST_FEISHU_SECRET"
  demand_tables:
    game:
      app_token: "app_tok_demo"
      table_id: "tbl_demo"
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("AUMO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("AUMO_CONFIG_DIR", str(config_dir))
    monkeypatch.setenv("TEST_FEISHU_ID", "demo-id")
    monkeypatch.setenv("TEST_FEISHU_SECRET", "demo-secret")

    # Seed dual MAX profiles in DB
    db = Database(data_dir / "aumo.db")
    db.ensure_initialized()
    import base64
    import os

    from aumo.core.crypto import build_secrets_provider
    from aumo.storage.repositories import AccountRepo, ProfileRepo
    ar = AccountRepo(db, build_secrets_provider("env", base64.b64encode(os.urandom(32)).decode()))
    m_alpha = int(ar.upsert_account(platform="max", label="max-alpha")["id"])
    m_beta = int(ar.upsert_account(platform="max", label="max-beta")["id"])
    pr = ProfileRepo(db)
    pa = pr.upsert_profile(slug="regular-game-alpha", display_name="Alpha", category="regular_game", default_mediation="max", is_default=True)
    pb = pr.upsert_profile(slug="regular-game-beta", display_name="Beta", category="regular_game", default_mediation="max")
    pr.bind_platform(int(pa["id"]), "max", m_alpha)
    pr.bind_platform(int(pb["id"]), "max", m_beta)

    def fake_feishu(request: httpx.Request) -> httpx.Response:
        if "tenant_access_token" in str(request.url):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t-tok"})
        return httpx.Response(
            200,
            json={
                "code": 0,
                "data": {
                    "has_more": False,
                    "items": [
                        {
                            "record_id": "rec1",
                            "fields": {
                                "内部编号": "GAME-01",
                                "产品ID": "95001",
                                "产品名称": "Game One",
                                "包名": "com.example.g1",
                                "投放平台": "apl,mtg",
                                "聚合平台": "max",
                                "max账户": "max-alpha",
                            },
                        },
                        {
                            "record_id": "rec2",
                            "fields": {
                                "内部编号": "GAME-02",
                                "产品ID": "95002",
                                "产品名称": "Game Two",
                                "包名": "com.example.g2",
                                "投放平台": "google,apl",
                                "聚合平台": "max",
                                "max账户": "max-beta",
                            },
                        },
                    ],
                },
            },
        )

    orig_init = FeishuIntakeClient.__init__

    def patched_init(self: FeishuIntakeClient, config: FeishuConfig, **kwargs: Any) -> None:
        orig_init(self, config, http_client=httpx.AsyncClient(transport=httpx.MockTransport(fake_feishu)), **kwargs)

    monkeypatch.setattr(FeishuIntakeClient, "__init__", patched_init)

    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        [
            "run",
            "plan",
            "--from-feishu",
            "game",
            "--packages",
            "com.example.g1,com.example.g2",
            "--bundle",
            "stdgame-max-v5",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["summary"]["gate"] == "gate_0_single_confirm"
    apps = data["summary"]["apps"]
    assert len(apps) == 2
    assert apps[0]["resolved_profile"] == "regular-game-alpha"
    assert apps[0]["market_platforms"] == ["applovin", "mintegral"]
    assert apps[1]["resolved_profile"] == "regular-game-beta"
    assert apps[1]["market_platforms"] == ["google", "applovin"]


@pytest.mark.asyncio
async def test_bounded_time_slice_and_cli_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_dir = tmp_path / "data"
    db = Database(data_dir / "aumo.db")
    db.ensure_initialized()
    planner = ExecutionPlanner(db, ExternalYamlConfig())
    plan = planner.create_plan(
        mode="create",
        apps=[
            {"package_name": "com.example.s1", "product_id": "96001", "category": "regular_game"},
            {"package_name": "com.example.s2", "product_id": "96002", "category": "regular_game"},
        ],
        mediation_platforms=["max"],
        networks=["mintegral"],
    )
    pid = plan["plan_id"]
    planner.confirm_plan(pid)

    l1_calls: list[str] = []

    async def slow_l1(step: dict[str, Any], _l2: L2PlacementsReady | None) -> dict[str, Any]:
        l1_calls.append(f"{step['app_package']}:{step['platform']}")
        await asyncio.sleep(0.06)
        return {"external_app_id": step["app_package"]}

    runner = ExecutionRunner(db, hooks=ExecutionHooks(l1_handler=slow_l1))

    # Time budget expires after App 1 finishes L1 -> yields cleanly without cancelling in-flight work.
    s1 = await runner.execute_plan(pid, time_budget_seconds=0.04)
    assert s1["status"] == "in_progress"
    assert s1["should_report_progress"] is True
    assert s1["progress"]["ok"] >= 1
    assert s1["progress"]["pending"] > 0

    # CLI `aumo run wait` exits 12 while plan is still `running`.
    monkeypatch.setenv("AUMO_DATA_DIR", str(data_dir))
    cli = CliRunner()
    w1 = cli.invoke(cli_app, ["run", "wait", "--plan-id", pid, "--timeout", "0.1", "--poll-interval", "0.03", "--json"])
    assert w1.exit_code == EXIT_IN_PROGRESS
    assert json.loads(w1.output)["should_report_progress"] is True

    # Resume finishes remaining steps with zero duplicate L1 calls.
    before_count = len(l1_calls)
    s2 = await runner.execute_plan(pid, time_budget_seconds=5.0)
    assert s2["status"] == "completed"
    assert len(l1_calls) == 4
    assert len(set(l1_calls)) == 4  # Every (app, platform) L1 step executed exactly once!
    assert before_count < len(l1_calls)

    w2 = cli.invoke(cli_app, ["run", "wait", "--plan-id", pid, "--timeout", "0.5", "--poll-interval", "0.03", "--json"])
    assert w2.exit_code == EXIT_OK

    # Flip status to waiting_human to verify exit code 10.
    with db.transaction() as conn:
        conn.execute("UPDATE runs SET status = 'waiting_human' WHERE plan_id = ?;", (pid,))
    w3 = cli.invoke(cli_app, ["run", "wait", "--plan-id", pid, "--timeout", "0.5", "--poll-interval", "0.03", "--json"])
    assert w3.exit_code == EXIT_WAITING_HUMAN
