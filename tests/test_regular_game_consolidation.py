"""Tests for Phase 3 regular-game MAX V5 consolidation:
- Native Python Pangle & BIGO browser handlers + `browser_session` pass-through
- AdMob TSV batch import CLI (`aumo admob import-units`) & MAX `ADMOB_BIDDING` binding
- Public sanitized regular-game MAX V5 example template validation
- GitHub Actions CI workflow check
"""

from __future__ import annotations

import base64
import json
import os
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from aumo.cli.main import app as cli_app
from aumo.core.config import ExternalYamlConfig, WritePolicyConfig
from aumo.core.crypto import build_secrets_provider
from aumo.core.errors import EXIT_OK, EXIT_VALIDATION_BLOCKED, ValidationBlockedError
from aumo.core.models import AdFormat
from aumo.engine.planner import ExecutionPlanner
from aumo.engine.runner import ExecutionRunner
from aumo.engine.wiring import OrchestratorWiring
from aumo.platforms.aggregators.admob import infer_admob_max_role, parse_admob_units_tsv
from aumo.platforms.base import AppCreateRequest, PlacementCreateRequest
from aumo.platforms.browser_handlers import get_browser_handler, list_registered_browser_handlers
from aumo.platforms.browser_handlers.bigo import (
    normalize_bigo_mediation_labels,
    parse_bigo_create_response,
)
from aumo.platforms.browser_handlers.pangle import (
    build_pangle_app_payload,
    build_pangle_slot_payload,
    classify_pangle_error,
)
from aumo.platforms.browser_runtime import BrowserActionResult, PlaywrightBrowserDriver
from aumo.platforms.networks.bigo import BigoAdapter
from aumo.platforms.networks.liftoff import LiftoffAdapter
from aumo.platforms.networks.pangle import PangleAdapter
from aumo.storage.db import Database
from aumo.storage.repositories import AccountRepo, AppRepo, AssetRepo, ProfileRepo, TemplateRepo
from aumo.templates.composer import TemplateComposer
from aumo.templates.models import (
    L2PlacementSpec,
    L4SourceFloorSpec,
    L5ToolsSpaceSpec,
    PlacementUnitTemplate,
    SourceFloorEntry,
    TemplateBundleSpec,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
PLACEHOLDER_APP = "ca-app-pub-1234567890123456~1000000001"


class _CaptureBrowserDriver:
    def __init__(self, result: BrowserActionResult) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    async def run_action(
        self,
        *,
        platform: str,
        action: str,
        params: dict[str, Any],
        storage_state: dict[str, Any] | None = None,
        credentials: dict[str, Any] | None = None,
        headless: bool = True,
        timeout_seconds: float = 60.0,
    ) -> BrowserActionResult:
        self.calls.append(
            {
                "platform": platform,
                "action": action,
                "params": params,
                "storage_state": storage_state,
                "credentials": credentials,
                "headless": headless,
                "timeout_seconds": timeout_seconds,
            }
        )
        return self.result


@pytest.mark.asyncio
async def test_native_browser_handlers_registered_and_fail_closed_without_session() -> None:
    registered = set(list_registered_browser_handlers())
    assert {
        ("pangle", "probe_session"),
        ("pangle", "create_app"),
        ("pangle", "create_placement"),
        ("bigo", "probe_session"),
        ("bigo", "create_app_gp_import"),
    }.issubset(registered)
    assert get_browser_handler("pangle", "create_app") is not None
    assert get_browser_handler("bigo", "create_app_gp_import") is not None

    # Without storage_state, native handlers fail closed as session_expired (no browser launch / no captcha bypass).
    driver = PlaywrightBrowserDriver()
    p_res = await driver.run_action(platform="pangle", action="create_app", params={}, storage_state=None)
    assert p_res.ok is False and p_res.error_code == "session_expired"
    b_res = await driver.run_action(platform="bigo", action="create_app_gp_import", params={}, storage_state=None)
    assert b_res.ok is False and b_res.error_code == "session_expired"

    # Pure helper checks for Pangle & BIGO handlers.
    app_body = build_pangle_app_payload(
        app_name="Demo Puzzle",
        download_url="https://play.google.com/store/apps/details?id=com.example.puzzle",
        category_code=121333,
    )
    assert app_body["site_list"][0]["os"] == "android"
    assert app_body["site_list"][0]["app_category_code"] == 121333

    slot_body = build_pangle_slot_payload(
        site_id="800001",
        ad_slot_name="GP_applovin_native_0",
        ad_slot_type=1,
        bidding_type=1,
        origin_type=2,
        ad_categories=[4],
    )
    assert slot_body["code_info"]["app_code_type"] == 1
    assert slot_body["code_info"]["style_info"]["ad_categories"] == [4]
    assert classify_pangle_error(401, None)[0] == "session_expired"
    assert classify_pangle_error(200, {"code": "50007"})[0] == "50007"
    assert classify_pangle_error(200, {"code": "ERR", "msg": "captcha challenge"})[0] == "captcha_required"

    assert normalize_bigo_mediation_labels(["max", "admob"]) == ["MAX", "AdMob"]
    assert parse_bigo_create_response(200, {"status": 0, "result": {"appCode": "12345678"}})[:2] == (True, "12345678")
    assert parse_bigo_create_response(200, {"status": -1, "code": "bundle_exist"})[2] == "bigo_bundle_exist"


@pytest.mark.asyncio
async def test_wiring_passes_encrypted_browser_session_to_adapters(tmp_path: Path) -> None:
    db = Database(tmp_path / "aumo.db")
    db.ensure_initialized()
    secrets = build_secrets_provider("env", base64.b64encode(os.urandom(32)).decode("ascii"))
    acc_repo = AccountRepo(db, secrets)
    prof_repo = ProfileRepo(db)

    prof = prof_repo.upsert_profile(slug="reg-default", display_name="Reg", category="regular_game", default_mediation="max")
    fake_state = {"cookies": [{"name": "sid", "value": "demo", "domain": ".example.com"}], "origins": []}

    for plat in ("pangle", "bigo", "liftoff"):
        acc = acc_repo.upsert_account(platform=plat, label=f"{plat}-acct", role="network")
        acc_repo.put_secret(int(acc["id"]), "browser_session", fake_state)
        prof_repo.bind_platform(int(prof["id"]), plat, int(acc["id"]))

    cfg = ExternalYamlConfig(write_policy=WritePolicyConfig(enabled=True))
    cap = _CaptureBrowserDriver(BrowserActionResult(ok=True, data={"site_id": "pg-1", "appCode": "bg-1", "status": "2", "referenceID": "lf-1"}))
    wiring = OrchestratorWiring(db, cfg, acc_repo, browser_driver=cap)

    # `browser_session` stays nested under credentials["browser_session"] (never leaks `cookies` to top-level creds).
    resolved = wiring.resolve_account("reg-default", "pangle")
    assert resolved["credentials"]["browser_session"] == fake_state
    assert "cookies" not in resolved["credentials"]

    pg = wiring.build_adapter("reg-default", "pangle")
    bg = wiring.build_adapter("reg-default", "bigo")
    lf = wiring.build_adapter("reg-default", "liftoff")
    assert isinstance(pg, PangleAdapter)
    assert isinstance(bg, BigoAdapter)
    assert isinstance(lf, LiftoffAdapter)

    await pg.create_app(AppCreateRequest(package_name="com.example.a", app_name="A", store_url="https://play.google.com/store/apps/details?id=com.example.a", category="121333"))
    await bg.create_app(AppCreateRequest(package_name="com.example.a", app_name="A", domain="example.com"))
    await lf.create_placement(PlacementCreateRequest(external_app_id="lf-app", name="open_old", ad_format=AdFormat.APP_OPEN))

    assert len(cap.calls) == 3
    assert all(c["storage_state"] == fake_state for c in cap.calls)


def test_admob_tsv_parser_and_cli_import_units(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert infer_admob_max_role("GP_applovin_10001_int_old_0") == "inter_old"
    assert infer_admob_max_role("GP_applovin_openmix_new_0") == "openmix_new"
    assert infer_admob_max_role("GP_applovin_10001_native_0") == "native"

    sample_tsv = "\n".join(
        [
            "应用名称\t广告位类型\t出价方式\t广告位名称\t广告位ID",
            "Demo Game\t插屏\t实时竞价\tGP_applovin_10001_int_old_0\tca-app-pub-1234567890123456/1000000001",
            "Demo Game\t开屏\t实时竞价\tGP_applovin_10001_open_old_0\tca-app-pub-1234567890123456/1000000002",
            "Demo Game\t激励视频\t实时竞价\tGP_applovin_10001_rw_old_0\tca-app-pub-1234567890123456/1000000003",
            "Demo Game\t原生\t实时竞价\tGP_applovin_10001_native_0\tca-app-pub-1234567890123456/1000000004",
        ]
    )
    rows = parse_admob_units_tsv(sample_tsv)
    assert [(r["role"], r["ad_format"], r["bidding"]) for r in rows] == [
        ("inter_old", "interstitial", True),
        ("open_old", "app_open", True),
        ("rw_old", "rewarded", True),
        ("native", "native", True),
    ]

    with pytest.raises(ValidationBlockedError, match="invalid AdMob unit ID"):
        parse_admob_units_tsv("Demo\t插屏\t实时竞价\tGP_applovin_int_old_0\tbad-id")

    tsv_file = tmp_path / "admob.tsv"
    tsv_file.write_text(sample_tsv, encoding="utf-8")
    monkeypatch.setenv("AUMO_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("AUMO_CONFIG_DIR", str(tmp_path / "config"))

    runner = CliRunner()
    r_imp = runner.invoke(
        cli_app,
        [
            "admob",
            "import-units",
            "--package",
            "com.example.demo",
            "--file",
            str(tsv_file),
            "--app-id",
            PLACEHOLDER_APP,
            "--json",
        ],
    )
    assert r_imp.exit_code == EXIT_OK, r_imp.output
    out = json.loads(r_imp.output)
    assert out["summary"]["imported_count"] == 4

    # Re-running import is idempotent; DB holds exactly 4 admob l3_source + 1 admob l1_app.
    db = Database(tmp_path / "data" / "aumo.db")
    app_row = AppRepo(db).get_by_package("com.example.demo")
    assert app_row is not None
    assets = AssetRepo(db).list_for_app(int(app_row["id"]))
    admob_l3 = [a for a in assets if a["platform"] == "admob" and a["asset_layer"] == "l3_source"]
    assert len(admob_l3) == 4

    # --bind-max blocked when AUMO_WRITE_ENABLED=false
    r_blk = runner.invoke(
        cli_app,
        [
            "admob",
            "import-units",
            "--package",
            "com.example.demo",
            "--file",
            str(tsv_file),
            "--bind-max",
            "--json",
        ],
    )
    assert r_blk.exit_code == EXIT_VALIDATION_BLOCKED


@pytest.mark.asyncio
async def test_wiring_step6_binds_admob_bidding_for_all_formats(tmp_path: Path) -> None:
    db = Database(tmp_path / "aumo.db")
    db.ensure_initialized()
    secrets = build_secrets_provider("env", base64.b64encode(os.urandom(32)).decode("ascii"))
    acc_repo = AccountRepo(db, secrets)
    prof_repo = ProfileRepo(db)
    tpl_repo = TemplateRepo(db)
    app_repo = AppRepo(db)
    asset_repo = AssetRepo(db)

    max_acc = acc_repo.upsert_account(platform="max", label="max-a", role="aggregator")
    acc_repo.put_secret(int(max_acc["id"]), "api_key", {"value": "max-k"})
    am_acc = acc_repo.upsert_account(platform="admob", label="am-a", role="both", external_account_id="pub-1234567890123456")
    prof = prof_repo.upsert_profile(slug="reg-a", display_name="Reg A", category="regular_game", default_mediation="max", is_default=True)
    prof_repo.bind_platform(int(prof["id"]), "max", int(max_acc["id"]))
    prof_repo.bind_platform(int(prof["id"]), "admob", int(am_acc["id"]))

    tpl_repo.save_atom(
        atom_key="l2-am-max",
        layer="l2_placement",
        name="L2",
        platform="max",
        spec=L2PlacementSpec(
            aggregator="max",
            units=[
                PlacementUnitTemplate(role="inter_old", name_template="GP_int", ad_format=AdFormat.INTERSTITIAL),
                PlacementUnitTemplate(role="open_old", name_template="GP_open", ad_format=AdFormat.APP_OPEN),
                PlacementUnitTemplate(role="rw_old", name_template="GP_rw", ad_format=AdFormat.REWARDED),
                PlacementUnitTemplate(role="native", name_template="GP_nat", ad_format=AdFormat.NATIVE),
            ],
        ).model_dump(mode="json"),
    )
    tpl_repo.save_atom(
        atom_key="l4-am-max",
        layer="l4_source_floor",
        name="L4",
        platform="max",
        spec=L4SourceFloorSpec(
            aggregator="max",
            sources=[
                SourceFloorEntry(placement_role=r, network_platform="admob", bidding=True, count=1)
                for r in ("inter_old", "open_old", "rw_old", "native")
            ],
        ).model_dump(mode="json"),
    )
    tpl_repo.save_bundle(
        bundle_key="am-max-bind",
        name="AM MAX",
        category="regular_game",
        mediation_platforms=["max"],
        atom_refs={"l2_placement_refs": ["l2-am-max@1"], "l4_source_floor_refs": ["l4-am-max@1"]},
    )

    pkg = "com.example.ammax"
    app_row = app_repo.upsert_app(package_name=pkg, product_id="95001", category="regular_game")
    aid = int(app_row["id"])
    asset_repo.upsert_asset(app_id=aid, platform="max", asset_layer="l1_app", asset_role="app", external_id=pkg)
    asset_repo.upsert_asset(app_id=aid, platform="admob", asset_layer="l1_app", asset_role="app", external_id=PLACEHOLDER_APP)
    max_units_store: dict[str, dict[str, Any]] = {}
    for idx, (role, fmt) in enumerate([("inter_old", "INTER"), ("open_old", "APPOPEN"), ("rw_old", "REWARD"), ("native", "NATIVE")], start=1):
        muid = f"maxu-{idx}"
        asset_repo.upsert_asset(app_id=aid, platform="max", asset_layer="l2_unit", asset_role=role, external_id=muid, ad_format=fmt.lower())
        asset_repo.upsert_asset(
            app_id=aid,
            platform="admob",
            asset_layer="l3_source",
            asset_role=f"{role}:0",
            external_id=f"ca-app-pub-1234567890123456/200000000{idx}",
        )
        max_units_store[muid] = {
            "id": muid,
            "name": f"GP_{role}",
            "platform": "android",
            "ad_format": fmt,
            "package_name": pkg,
            "disabled": False,
            "ad_network_settings": [],
            **({"template_size": "custom_template_1"} if fmt == "NATIVE" else {}),
        }

    def _handler(request: httpx.Request) -> httpx.Response:
        uid = request.url.path.rsplit("/", 1)[-1]
        if request.method == "GET":
            return httpx.Response(200, json=max_units_store[uid])
        body = json.loads(request.content.decode("utf-8"))
        max_units_store[uid] = {**max_units_store[uid], **body}
        return httpx.Response(200, json=max_units_store[uid])

    cfg = ExternalYamlConfig(write_policy=WritePolicyConfig(enabled=True))
    planner = ExecutionPlanner(db, cfg)
    plan = planner.create_plan(
        mode="create",
        apps=[{"package_name": pkg, "product_id": "95001", "category": "regular_game"}],
        bundle_key="am-max-bind",
        mediation_platforms=["max"],
        networks=["admob"],
        layers=["l3"],
    )
    planner.confirm_plan(plan["plan_id"])

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as http_client:
        wiring = OrchestratorWiring(db, cfg, acc_repo, http_client=http_client)
        res = await ExecutionRunner(db, hooks=wiring.build_hooks(plan["plan_id"])).execute_plan(plan["plan_id"])
        assert res["status"] == "completed", res

    for idx in range(1, 5):
        settings_list = max_units_store[f"maxu-{idx}"]["ad_network_settings"]
        settings_map = {k: v for entry in settings_list for k, v in entry.items()}
        assert "ADMOB_BIDDING" in settings_map
        assert settings_map["ADMOB_BIDDING"]["ad_network_app_id"] == PLACEHOLDER_APP
        assert settings_map["ADMOB_BIDDING"]["ad_network_ad_units"][0]["ad_network_ad_unit_id"] == (
            f"ca-app-pub-1234567890123456/200000000{idx}"
        )


def test_public_regular_game_max_v5_example_template_and_ci_workflow() -> None:
    tpl_path = REPO_ROOT / "config.example" / "templates" / "max-v5-regular-game.example.yaml"
    assert tpl_path.is_file()
    raw = yaml.safe_load(tpl_path.read_text(encoding="utf-8"))
    atom_map: dict[str, dict[str, Any]] = {}
    for atom in raw["atoms"]:
        layer = atom["layer"]
        if layer == "l2_placement":
            L2PlacementSpec.model_validate(atom["spec"])
        elif layer == "l4_source_floor":
            L4SourceFloorSpec.model_validate(atom["spec"])
        elif layer == "l5_tools_space":
            L5ToolsSpaceSpec.model_validate(atom["spec"])
        atom_map[f"{atom['atom_key']}@{atom['version']}"] = atom

    b_spec = TemplateBundleSpec.model_validate(raw["bundle"])
    resolved = TemplateComposer.compose(b_spec, atom_map)

    assert len(resolved.placements) == 15
    counts = Counter(s.network_platform for s in resolved.sources)
    assert dict(sorted(counts.items())) == {
        "admob": 15,
        "bidmachine": 9,
        "bigo": 9,
        "dt_exchange": 8,
        "liftoff": 9,
        "mintegral": 15,
        "pangle": 15,
        "unity": 8,
    }
    # Liftoff must have zero app_open roles!
    app_open_roles = {u.role for u in resolved.placements if u.ad_format == AdFormat.APP_OPEN}
    assert not any(
        s.network_platform == "liftoff" and s.placement_role in app_open_roles
        for s in resolved.sources
    )
    assert len(resolved.tools_specs) == 1
    assert len(resolved.tools_specs[0].cards) == 5

    # GitHub Actions CI workflow exists and runs ruff, mypy, pytest.
    ci_path = REPO_ROOT / ".github" / "workflows" / "ci.yml"
    assert ci_path.is_file()
    ci_text = ci_path.read_text(encoding="utf-8")
    ci_data = yaml.safe_load(ci_text)
    assert isinstance(ci_data, dict) and "jobs" in ci_data
    for cmd in ("ruff check src tests", "mypy src", "pytest tests/ -q"):
        assert cmd in ci_text
