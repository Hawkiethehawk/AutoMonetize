"""Comprehensive offline integration & resilience tests across all 4 migration tracks.

Covers:
1. Feishu read-only `lark-cli` fallback, URL resolution, pagination & Chinese column aliases.
2. Google Play auto-enrichment (`--no-gp-fetch` & soft fallback), bundle network expansion
   (including `admob`), and `--organic-only-31000003` per-run override without mutating templates.
3. ExecutionRunner `l3_agg` `partial` status when upstream networks remain incomplete, and
   resuming the same `plan_id` to re-bind and transition `partial` -> `ok` / `completed`
   (both MAX 6-step and standard Branch B paths).
4. BIGO & Pangle auto-relogin `on_session_refreshed` persistence (plus BIGO `ACCOUNT_KEY`
   stripping), Pangle single-context `create_placements_batch` partial failure reporting
   and `OrchestratorWiring` asset persistence before re-raising, plus TopOn/Liftoff handlers.
5. Tools Engine empty-`data` `save_or_update` single read-only reconcile backfill (zero replay)
   and read-only vs write-path `auto_refresh` safety boundaries.

100% offline: zero real external network calls, zero writes to live DB or `.env`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from aumo.cli.main import app as cli_app
from aumo.cli.run_cmd import _enrich_apps_from_google_play
from aumo.core.config import (
    ExternalYamlConfig,
    FeishuConfig,
    FeishuDemandTableConfig,
    ToolsEngineConfig,
    WritePolicyConfig,
)
from aumo.core.crypto import build_secrets_provider
from aumo.core.errors import (
    ExternalBlockerError,
    ExternalBlockerKind,
    UncertainStateError,
    ValidationBlockedError,
)
from aumo.core.models import AdFormat, AggregatorId, L2PlacementsReady
from aumo.engine.planner import ExecutionPlanner
from aumo.engine.runner import ExecutionHooks, ExecutionRunner
from aumo.engine.wiring import OrchestratorWiring
from aumo.intake.feishu import (
    FeishuIntakeClient,
    demand_record_to_plan_app,
    normalize_demand_record,
)
from aumo.intake.google_play import StoreMetadata
from aumo.platforms.base import AdapterContext, AppCreateRequest
from aumo.platforms.browser_handlers import list_registered_browser_handlers
from aumo.platforms.browser_handlers.bigo import _sanitize_bigo_storage_state
from aumo.platforms.browser_runtime import BrowserActionResult, extract_login_credentials
from aumo.platforms.networks.bigo import BigoAdapter
from aumo.platforms.networks.pangle import PangleAdapter
from aumo.storage.db import Database
from aumo.storage.repositories import (
    AccountRepo,
    AppRepo,
    AssetRepo,
    ProfileRepo,
    RunRepo,
    TemplateRepo,
)
from aumo.templates.models import (
    L2PlacementSpec,
    L3TrafficGroupSpec,
    L4SourceFloorSpec,
    L5ToolsSpaceSpec,
    PlacementUnitTemplate,
    SourceFloorEntry,
    TrafficGroupEntry,
)
from aumo.tools_engine.client import ToolsEngineClient
from aumo.tools_engine.compilers.base import ToolsCompileRequest, ToolsSpaceCard


def _make_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "verify.db")
    db.ensure_initialized()
    return db


def _make_account_repo(tmp_path: Path, db: Database) -> AccountRepo:
    _ = tmp_path
    os.environ["AUMO_KEY_BACKEND"] = "env"
    os.environ["AUMO_MASTER_KEY"] = "0" * 64
    secrets = build_secrets_provider(backend="env", master_key="0" * 64)
    return AccountRepo(db, secrets)


# ---------------------------------------------------------------------------
# 1. Feishu lark-cli read-only fallback & Chinese column mapping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_feishu_lark_cli_fallback_pagination_url_resolve_and_aliases() -> None:
    calls: list[list[str]] = []

    def fake_cli(args: list[str]) -> str:
        calls.append(list(args))
        if args[:2] == ["base", "+url-resolve"]:
            return "\ufeff" + json.dumps(
                {"data": {"base_token": "bascnFakeToken1", "table_id": "tblFake1", "view_id": "vewFake1"}}
            )
        if "--offset" not in args:
            return json.dumps(
                {
                    "data": {
                        "fields": ["内部代号", "产品ID", "应用名", "包名", "GP链接", "品类", "投放平台", "聚合平台", "max账户"],
                        "record_id_list": ["rec1"],
                        "data": [
                            [
                                "NGB-100",
                                "90001",
                                "Demo Clean App",
                                "com.example.demo.clean",
                                "https://play.google.com/store/apps/details?id=com.example.demo.clean",
                                "工具",
                                "gp,meta",
                                "TopOn/AdMob",
                                {"name": "team-alpha"},
                            ]
                        ],
                        "has_more": True,
                    }
                }
            )
        return json.dumps(
            {
                "data": {
                    "items": [
                        {
                            "record_id": "rec2",
                            "fields": {
                                "内部编号": "WZB-200",
                                "产品ID": "90002",
                                "产品名称": "Demo Reward Game",
                                "包名": "com.example.demo.reward",
                                "商店链接": "https://play.google.com/store/apps/details?id=com.example.demo.reward",
                                "品类": "网赚游戏",
                                "买量平台": "google",
                                "变现平台": "topon",
                                "MAX账号": "网赚游戏",
                            },
                        }
                    ],
                    "has_more": False,
                }
            }
        )

    cfg = FeishuConfig(
        base_url="https://example.invalid",
        demand_tables={
            "game": FeishuDemandTableConfig(app_token="https://example.invalid/wiki/FakeDemandDoc"),
            "placeholder": FeishuDemandTableConfig(app_token="<YOUR_BASE_TOKEN>", table_id="<YOUR_TABLE_ID>"),
        },
    )
    client = FeishuIntakeClient(cfg, cli_runner=fake_cli)

    with pytest.raises(ValidationBlockedError):
        await client.fetch_records("placeholder")

    rows = await client.fetch_records("game", page_size=1)
    assert len(rows) == 2
    assert calls[0][:2] == ["base", "+url-resolve"]
    assert any("--offset" in c for c in calls)

    rec1 = rows[0]
    assert rec1.internal_code == "NGB-100"
    assert rec1.product_id == "90001"
    assert rec1.app_name == "Demo Clean App"
    assert rec1.package_name == "com.example.demo.clean"
    assert rec1.category == "utility"
    assert rec1.market_platforms == ["google", "meta"]
    assert rec1.mediation_platforms == ["topon", "admob"]
    assert rec1.max_account_hint == "team-alpha"

    plan_app = demand_record_to_plan_app(rec1)
    assert plan_app["package_name"] == "com.example.demo.clean"
    assert plan_app["max_account_hint"] == "team-alpha"

    rec2 = normalize_demand_record("rec2", rows[1].raw_fields)
    assert rec2.category == "reward_game"
    assert rec2.market_platforms == ["google"]
    assert rec2.mediation_platforms == ["topon"]


# ---------------------------------------------------------------------------
# 2. GooglePlayFetcher + bundle network expansion (incl. admob) + organic flag
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gp_enrichment_fills_missing_only_and_degrades_gracefully(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeFetcher:
        def __init__(self, *, proxies: dict[str, str] | None = None, timeout: float = 8.0) -> None:
            _ = proxies, timeout

        async def fetch(self, pkg: str) -> StoreMetadata:
            if pkg == "com.example.ok":
                return StoreMetadata(
                    package_name=pkg,
                    app_name="Fetched Name",
                    domain="fetched.example.com",
                    icon_url="https://cdn.example.com/icon.png",
                    store_url=f"https://play.google.com/store/apps/details?id={pkg}",
                    category="GAME_PUZZLE",
                )
            raise httpx.ConnectError("offline")

    monkeypatch.setattr("aumo.cli.run_cmd.GooglePlayFetcher", FakeFetcher)
    apps: list[dict[str, Any]] = [
        {"package_name": "com.example.ok", "app_name": "Explicit Name"},
        {"package_name": "com.example.fail"},
    ]
    await _enrich_apps_from_google_play(apps)

    assert apps[0]["app_name"] == "Explicit Name"
    assert apps[0]["domain"] == "fetched.example.com"
    assert apps[0]["icon_url"] == "https://cdn.example.com/icon.png"
    assert apps[0]["store_category"] == "GAME_PUZZLE"
    assert apps[1].get("app_name") is None


def test_bundle_expands_networks_with_admob_and_cli_organic_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = _make_db(tmp_path)
    trepo = TemplateRepo(db)
    trepo.save_atom(
        atom_key="max-l4-test",
        layer="l4_source_floor",
        version=1,
        name="Test MAX L4",
        platform="max",
        spec=L4SourceFloorSpec(
            aggregator="max",
            sources=[
                SourceFloorEntry(placement_role="rv", network_platform="applovin", bidding=True),
                SourceFloorEntry(placement_role="rv", network_platform="admob", bidding=True),
                SourceFloorEntry(placement_role="rv", network_platform="pangle", bidding=True),
                SourceFloorEntry(placement_role="in", network_platform="admob", bidding=True),
                SourceFloorEntry(placement_role="in", network_platform="bigo", bidding=True),
            ],
        ).model_dump(),
    )
    trepo.save_bundle(
        bundle_key="bundle-with-admob",
        version=1,
        name="Bundle With AdMob",
        category="regular_game",
        mediation_platforms=["max"],
        atom_refs={"l4_source_floor_refs": ["max-l4-test@1"]},
    )

    planner = ExecutionPlanner(db, ExternalYamlConfig())
    card = planner.create_plan(
        mode="create",
        apps=[{"package_name": "com.example.expand", "app_name": "Expand"}],
        bundle_key="bundle-with-admob",
        mediation_platforms=["max"],
        networks=None,
        organic_only_31000003=True,
    )
    assert card["networks"] == ["applovin", "admob", "pangle", "bigo"]
    assert "admob" in card["networks"]
    assert card["organic_only_31000003"] is True

    plan = planner.get_plan(card["plan_id"])
    assert plan["request"]["organic_only_31000003"] is True
    l3_platforms = [s["platform"] for s in plan["steps"] if s["layer"] == "l3"]
    assert "admob" in l3_platforms
    assert "pangle" in l3_platforms

    # CLI test with --no-gp-fetch and --organic-only-31000003
    data_dir = tmp_path / "cli_data"
    cfg_dir = tmp_path / "cli_cfg"
    data_dir.mkdir()
    cfg_dir.mkdir()
    monkeypatch.setenv("AUMO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("AUMO_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("AUMO_WRITE_ENABLED", "false")
    runner = CliRunner()
    res = runner.invoke(
        cli_app,
        [
            "run",
            "plan",
            "--package",
            "com.example.cliflag",
            "--mediation",
            "max",
            "--networks",
            "pangle",
            "--no-gp-fetch",
            "--organic-only-31000003",
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    out = json.loads(res.stdout)
    assert out["summary"]["organic_only_31000003"] is True


@pytest.mark.asyncio
async def test_tools_handler_respects_per_run_organic_only_31000003_override(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    acct_repo = _make_account_repo(tmp_path, db)
    prof_repo = ProfileRepo(db)
    app_repo = AppRepo(db)
    trepo = TemplateRepo(db)

    acct_id = int(acct_repo.upsert_account(platform="max", label="max-test", external_account_id="acct-1")["id"])
    acct_repo.put_secret(acct_id, "api_credentials", {"sdk_key": "demo-max-sdk-key"})
    prof = prof_repo.upsert_profile(
        slug="reg-test",
        display_name="Reg Test",
        category="regular_game",
        default_mediation="max",
        is_default=True,
    )
    prof_repo.bind_platform(int(prof["id"]), "max", acct_id)
    app_id = int(
        app_repo.upsert_app(
            package_name="com.example.override",
            product_id="88001",
            app_name="Override Game",
            category="regular_game",
        )["id"]
    )
    trepo.save_atom(
        atom_key="l2-max-ov",
        layer="l2_placement",
        version=1,
        name="L2 OV",
        platform="max",
        spec=L2PlacementSpec(
            aggregator="max",
            units=[
                PlacementUnitTemplate(role="splash", name_template="splash", ad_format=AdFormat.APP_OPEN),
                PlacementUnitTemplate(role="rv", name_template="rv", ad_format=AdFormat.REWARDED),
            ],
        ).model_dump(),
    )
    trepo.save_atom(
        atom_key="l5-max-ov",
        layer="l5_tools_space",
        version=1,
        name="L5 OV",
        platform="tools_engine",
        spec=L5ToolsSpaceSpec(
            config_version=5,
            cha="TEST",
            organic_only_31000003=False,
            cards=[
                {
                    "primary_space_id": "31000003",
                    "space_ids": ["31000003"],
                    "ad_type": "splash",
                    "rid_roles": [{"role": "splash"}],
                },
                {
                    "primary_space_id": "31000005",
                    "space_ids": ["31000005"],
                    "ad_type": "video",
                    "rid_roles": [{"role": "rv"}],
                },
            ],
        ).model_dump(),
    )
    trepo.save_bundle(
        bundle_key="ov-bundle",
        version=1,
        name="OV Bundle",
        category="regular_game",
        mediation_platforms=["max"],
        atom_refs={"l2_placement_refs": ["l2-max-ov@1"], "l5_tools_space_refs": ["l5-max-ov@1"]},
    )

    AssetRepo(db).upsert_asset(
        app_id=app_id,
        platform="max",
        account_id=acct_id,
        asset_layer="l2_unit",
        asset_role="splash",
        external_id="unit-splash-1",
    )
    AssetRepo(db).upsert_asset(
        app_id=app_id,
        platform="max",
        account_id=acct_id,
        asset_layer="l2_unit",
        asset_role="rv",
        external_id="unit-rv-1",
    )

    captured_payloads: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/page"):
            return httpx.Response(200, json={"code": 200, "data": {"records": [], "total": 0}})
        body = json.loads(request.content.decode("utf-8"))
        captured_payloads.append(body)
        return httpx.Response(200, json={"code": 200, "data": {"id": 5000 + len(captured_payloads)}})

    cfg = ExternalYamlConfig(
        write_policy=WritePolicyConfig(enabled=True),
        tools_engine=ToolsEngineConfig(
            api_base_url="https://te.example.invalid",
            config_base_url="https://te.example.invalid",
            verify_base_url="https://te.example.invalid",
        ),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        te_client = ToolsEngineClient(
            cfg.tools_engine,
            write_policy=cfg.write_policy,
            token="tok",
            http_client=http_client,
        )
        wiring = OrchestratorWiring(
            db,
            cfg,
            acct_repo,
            http_client=http_client,
            tools_client=te_client,
        )
        planner = ExecutionPlanner(db, cfg)
        card = planner.create_plan(
            mode="create",
            apps=[
                {
                    "package_name": "com.example.override",
                    "product_id": "88001",
                    "app_name": "Override Game",
                    "category": "regular_game",
                    "market_platforms": [""],
                }
            ],
            bundle_key="ov-bundle",
            mediation_platforms=["max"],
            layers=["tools"],
            organic_only_31000003=True,
        )
        planner.confirm_plan(card["plan_id"])
        tools_step = next(s for s in RunRepo(db).list_steps(card["plan_id"]) if s["layer"] == "tools")
        hooks = wiring.build_hooks(card["plan_id"])
        assert hooks.tools_handler is not None
        await hooks.tools_handler(tools_step, None)

    assert len(captured_payloads) == 1
    param_json = json.loads(captured_payloads[0]["param_json"])
    space_ids = [str(sp.get("space_id") or sp.get("id")) for sp in param_json["spaces"]]
    assert "31000003" in space_ids
    assert all(sid.startswith("31000003") for sid in space_ids)
    assert all("31000005" not in sid for sid in space_ids)
    # Underlying L5 template atom stays untouched.
    atom = trepo.get_atom("l5-max-ov", version=1)
    assert atom is not None
    assert atom["spec"]["organic_only_31000003"] is False


# ---------------------------------------------------------------------------
# 3. ExecutionRunner l3_agg partial -> resume same plan_id -> ok / completed
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("mediation", ["max", "topon"])
async def test_runner_l3_agg_partial_then_resume_same_plan_turns_ok(tmp_path: Path, mediation: str) -> None:
    db = _make_db(tmp_path)
    planner = ExecutionPlanner(db, ExternalYamlConfig())
    card = planner.create_plan(
        mode="create",
        apps=[{"package_name": "com.example.partial", "app_name": "Partial App"}],
        mediation_platforms=[mediation],
        networks=["applovin", "bigo"],
        layers=["l1", "l2", "tools", "l3"],
    )
    plan_id = card["plan_id"]
    planner.confirm_plan(plan_id)

    bigo_ready = False
    agg_l3_calls = 0

    async def l1_handler(step: dict[str, Any], _l2: Any) -> dict[str, Any]:
        return {"platform": step["platform"], "external_app_id": f"{step['platform']}-app"}

    async def l2_handler(step: dict[str, Any], _l2: Any) -> dict[str, Any]:
        return {"platform": step["platform"], "unit_ids": ["u1"]}

    async def tools_handler(_step: dict[str, Any], _l2: Any) -> dict[str, Any]:
        return {"saved_count": 1}

    async def l3_handler(step: dict[str, Any], _l2: Any) -> dict[str, Any]:
        nonlocal agg_l3_calls
        if step["platform"] == "bigo" and not bigo_ready:
            raise ExternalBlockerError(
                ExternalBlockerKind.BIGO_APP_REVIEW,
                "BIGO app under review",
                platform="bigo",
            )
        if step["platform"] == mediation:
            agg_l3_calls += 1
        return {"platform": step["platform"], "bound": True, "call": agg_l3_calls}

    runner = ExecutionRunner(
        db,
        hooks=ExecutionHooks(
            l1_handler=l1_handler,
            l2_handler=l2_handler,
            tools_handler=tools_handler,
            l3_handler=l3_handler,
        ),
    )

    first = await runner.execute_plan(plan_id)
    assert first["status"] == "waiting_human"
    assert first["progress"]["partial"] == 1
    assert first["progress"]["waiting_human"] == 1
    steps_first = {(s["layer"], s["platform"]): s["status"] for s in RunRepo(db).list_steps(plan_id)}
    assert steps_first[("l3", "applovin")] == "ok"
    assert steps_first[("l3", "bigo")] == "waiting_human"
    assert steps_first[("l3", mediation)] == "partial"

    # Network recovers -> resume the exact same plan_id
    bigo_ready = True
    second = await runner.execute_plan(plan_id)
    assert second["status"] == "completed"
    assert second["progress"]["partial"] == 0
    assert second["progress"]["waiting_human"] == 0
    assert agg_l3_calls == 2
    steps_second = {(s["layer"], s["platform"]): s["status"] for s in RunRepo(db).list_steps(plan_id)}
    assert steps_second[("l3", "bigo")] == "ok"
    assert steps_second[("l3", mediation)] == "ok"


# ---------------------------------------------------------------------------
# 4. BIGO/Pangle auto-relogin + on_session_refreshed + Pangle batch + handlers
# ---------------------------------------------------------------------------


def test_browser_handlers_registered_and_bigo_sanitizes_account_key() -> None:
    expected = {
        ("pangle", "probe_session"),
        ("pangle", "login"),
        ("pangle", "create_app"),
        ("pangle", "create_placement"),
        ("pangle", "create_placements_batch"),
        ("bigo", "probe_session"),
        ("bigo", "login"),
        ("bigo", "create_app_gp_import"),
        ("topon", "login"),
        ("topon", "create_shared_placement"),
        ("liftoff", "login"),
        ("liftoff", "create_app"),
    }
    assert expected.issubset(set(list_registered_browser_handlers()))

    sanitized = _sanitize_bigo_storage_state(
        {
            "cookies": [
                {"name": "SESSIONID", "value": "ok"},
                {"name": "ACCOUNT_KEY", "value": "secret-reversible"},
            ]
        }
    )
    cookie_names = [c["name"] for c in sanitized["cookies"]]
    assert cookie_names == ["SESSIONID"]

    creds = extract_login_credentials({"login_password": {"email": "u@example.com", "password": "pw"}})
    assert creds == ("u@example.com", "pw")


@pytest.mark.asyncio
async def test_bigo_and_pangle_session_refresh_and_batch_partial_persist(tmp_path: Path) -> None:
    db = _make_db(tmp_path)
    acct_repo = _make_account_repo(tmp_path, db)
    prof_repo = ProfileRepo(db)
    app_repo = AppRepo(db)
    asset_repo = AssetRepo(db)
    trepo = TemplateRepo(db)

    pangle_acct = int(acct_repo.upsert_account(platform="pangle", label="pg-1", external_account_id="1001")["id"])
    acct_repo.put_secret(pangle_acct, "login_password", {"email": "pg@example.com", "password": "pw"})
    bigo_acct = int(acct_repo.upsert_account(platform="bigo", label="bg-1", external_account_id="2001")["id"])
    prof = prof_repo.upsert_profile(
        slug="batch-prof",
        display_name="Batch Prof",
        category="regular_game",
        default_mediation="max",
        is_default=True,
    )
    prof_repo.bind_platform(int(prof["id"]), "pangle", pangle_acct)
    prof_repo.bind_platform(int(prof["id"]), "bigo", bigo_acct)
    app_id = int(
        app_repo.upsert_app(
            package_name="com.example.batch",
            product_id="77001",
            app_name="Batch Game",
            category="regular_game",
        )["id"]
    )
    asset_repo.upsert_asset(
        app_id=app_id,
        platform="pangle",
        account_id=pangle_acct,
        asset_layer="l1_app",
        asset_role="app",
        external_id="800001",
    )
    trepo.save_atom(
        atom_key="l3-empty",
        layer="l3_traffic_group",
        version=1,
        name="L3",
        platform="max",
        spec=L3TrafficGroupSpec(groups=[TrafficGroupEntry(name="g1", priority=1, countries=["US"])]).model_dump(),
    )
    trepo.save_atom(
        atom_key="l4-pangle-2",
        layer="l4_source_floor",
        version=1,
        name="Pangle 2",
        platform="max",
        spec=L4SourceFloorSpec(
            aggregator="max",
            sources=[
                SourceFloorEntry(placement_role="rv", network_platform="pangle", bidding=True),
                SourceFloorEntry(placement_role="in", network_platform="pangle", bidding=True),
            ],
        ).model_dump(),
    )
    trepo.save_bundle(
        bundle_key="batch-bundle",
        version=1,
        name="Batch Bundle",
        category="regular_game",
        mediation_platforms=["max"],
        atom_refs={"l4_source_floor_refs": ["l4-pangle-2@1"]},
    )

    refreshed_state_bigo = {"cookies": [{"name": "BG_SID", "value": "fresh-bg"}]}
    refreshed_state_pangle = {"cookies": [{"name": "PG_SID", "value": "fresh-pg"}]}
    bigo_cb_states: list[dict[str, Any]] = []

    class FakeDriver:
        async def run_action(
            self,
            *,
            platform: str,
            action: str,
            params: dict[str, Any],
            credentials: dict[str, Any] | None = None,
            storage_state: dict[str, Any] | None = None,
        ) -> BrowserActionResult:
            _ = storage_state
            assert credentials is not None
            if platform == "bigo" and action == "create_app_gp_import":
                return BrowserActionResult(
                    ok=True,
                    data={"appCode": "bg-app-1", "status": "2"},
                    storage_state=refreshed_state_bigo,
                )
            if platform == "pangle" and action == "create_placements_batch":
                items = params["items"]
                assert len(items) == 2
                return BrowserActionResult(
                    ok=False,
                    error_code="50007",
                    error_message="daily limit reached on second slot",
                    data={
                        "created": [{"name": items[0]["ad_slot_name"], "ad_slot_id": "900111"}],
                        "failed_index": 1,
                        "failed_name": items[1]["ad_slot_name"],
                    },
                    storage_state=refreshed_state_pangle,
                )
            raise AssertionError(f"Unexpected browser call: {platform}.{action}")

    driver = FakeDriver()
    # Direct BIGO adapter check
    bigo_adapter = BigoAdapter(
        AdapterContext(
            account_id=bigo_acct,
            credentials={"login_password": {"email": "b@example.com", "password": "pw"}},
            write_policy=WritePolicyConfig(enabled=True),
            on_session_refreshed=bigo_cb_states.append,
        ),
        browser_driver=driver,
    )
    bigo_rcpt = await bigo_adapter.create_app(
        AppCreateRequest(
            package_name="com.example.batch",
            app_name="Batch Game",
            domain="example.com",
            store_url="https://play.google.com/store/apps/details?id=com.example.batch",
        )
    )
    assert bigo_rcpt.external_app_id == "bg-app-1"
    assert bigo_cb_states == [refreshed_state_bigo]

    # Direct Pangle adapter empty batch check
    pangle_direct = PangleAdapter(
        AdapterContext(account_id=pangle_acct, credentials={}, write_policy=WritePolicyConfig(enabled=True)),
        browser_driver=driver,
    )
    assert await pangle_direct.create_placements_batch([]) == []

    # Wiring check: partial batch failure persists refreshed session AND first created asset before raising
    cfg = ExternalYamlConfig(write_policy=WritePolicyConfig(enabled=True))
    wiring = OrchestratorWiring(db, cfg, acct_repo, browser_driver=driver)
    planner = ExecutionPlanner(db, cfg)
    card = planner.create_plan(
        mode="create",
        apps=[{"package_name": "com.example.batch", "product_id": "77001", "app_name": "Batch Game"}],
        bundle_key="batch-bundle",
        mediation_platforms=["max"],
        networks=["pangle"],
        layers=["l3"],
    )
    pangle_step = next(s for s in RunRepo(db).list_steps(card["plan_id"]) if s["platform"] == "pangle")
    hooks = wiring.build_hooks(card["plan_id"])
    assert hooks.l3_handler is not None
    with pytest.raises(UncertainStateError) as exc_info:
        await hooks.l3_handler(pangle_step, None)
    assert exc_info.value.details["failed_index"] == 1
    assert acct_repo.get_secret(pangle_acct, "browser_session") == refreshed_state_pangle

    saved_assets = [
        a for a in asset_repo.list_for_app(app_id, asset_layer="l3_source") if a["platform"] == "pangle"
    ]
    assert len(saved_assets) == 1
    assert saved_assets[0]["external_id"] == "900111"


# ---------------------------------------------------------------------------
# 5. Tools Engine empty-data save reconcile backfill & read/write auth boundary
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("empty_data", [None, True, {}, ""])
async def test_tools_engine_empty_data_backfills_remote_id_without_replay(empty_data: Any) -> None:
    calls: list[tuple[str, str]] = []
    saved_row: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/page"):
            rows = [saved_row] if saved_row else []
            return httpx.Response(200, json={"code": 200, "data": {"records": rows, "total": len(rows)}})
        if request.url.path.endswith("/save_or_update"):
            body = json.loads(request.content.decode("utf-8"))
            saved_row.update(body)
            saved_row["id"] = 4321
            return httpx.Response(200, json={"code": 200, "data": empty_data})
        raise AssertionError(f"Unexpected path {request.url.path}")

    cfg = ToolsEngineConfig(
        api_base_url="https://te.example.invalid",
        config_base_url="https://te.example.invalid",
        verify_base_url="https://te.example.invalid",
    )
    req = ToolsCompileRequest(
        l2=L2PlacementsReady(
            product_id="99001",
            package_name="com.example.te",
            mediation_platforms=[AggregatorId.MAX],
            l2_units_by_role={"rv": "u_rv_1"},
            market_platforms=[],
        ),
        config_version=5,
        market_platform="",
        cha="TEST",
        max_sdk_key="demo-max-sdk-key",
        cards=[ToolsSpaceCard(primary_space_id="31000005", space_ids=["31000005"], ad_type="video", rids=[{"rid_id": "u_rv_1"}])],
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = ToolsEngineClient(
            cfg,
            write_policy=WritePolicyConfig(enabled=True),
            token="tok",
            http_client=http_client,
        )
        res = await client.save_or_update(req)

    assert res["remote_config_id"] == "4321"
    assert res["reconciled_id"] is True
    assert "config_id=4321" in res["verify_url"]
    assert sum(1 for m, p in calls if m == "POST" and p.endswith("/save_or_update")) == 1
    assert sum(1 for m, p in calls if m == "POST" and p.endswith("/page")) == 2


@pytest.mark.asyncio
async def test_tools_engine_write_path_never_auto_refreshes_and_timeout_is_uncertain() -> None:
    refresh_calls = 0

    async def fake_refresh() -> str | None:
        nonlocal refresh_calls
        refresh_calls += 1
        return "new-token"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/page"):
            if request.headers.get("token") == "expired":
                return httpx.Response(401, json={"code": 401})
            return httpx.Response(200, json={"code": 200, "data": {"records": [], "total": 0}})
        raise httpx.ReadTimeout("timeout", request=request)

    cfg = ToolsEngineConfig(
        api_base_url="https://te.example.invalid",
        config_base_url="https://te.example.invalid",
        verify_base_url="https://te.example.invalid",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
        client = ToolsEngineClient(
            cfg,
            write_policy=WritePolicyConfig(enabled=True),
            token="expired",
            http_client=http_client,
            silent_reauth_callback=fake_refresh,
        )
        # Read path may refresh once.
        rows = await client.list_ad_configs_for_app("99001")
        assert rows == []
        assert refresh_calls == 1

        # Write path must NOT replay or silently refresh on timeout.
        req = ToolsCompileRequest(
            l2=L2PlacementsReady(
                product_id="99001",
                package_name="com.example.te",
                mediation_platforms=[AggregatorId.MAX],
                l2_units_by_role={"rv": "u_rv_1"},
                market_platforms=[],
            ),
            config_version=5,
            market_platform="",
            cha="TEST",
            max_sdk_key="demo-max-sdk-key",
            cards=[ToolsSpaceCard(primary_space_id="31000005", space_ids=["31000005"], ad_type="video", rids=[{"rid_id": "u_rv_1"}])],
        )
        with pytest.raises(UncertainStateError):
            await client.save_or_update(req, existing_configs=[])
        assert refresh_calls == 1
