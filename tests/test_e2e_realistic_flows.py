"""Realistic end-to-end simulations using stateful mock HTTP + Browser sandboxes.

100% offline: zero real external network calls, zero writes to legacy repos or live DB.
Exercises real `ExecutionPlanner`, `ExecutionRunner`, `OrchestratorWiring`,
all concrete platform adapters, `TemplateComposer`, `ToolsEngineClient`, and V4/V5 compilers.
"""

from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from aumo.core.config import ExternalYamlConfig, ToolsEngineConfig, WritePolicyConfig
from aumo.core.crypto import build_secrets_provider
from aumo.core.models import AdFormat, MixFormat
from aumo.engine.planner import ExecutionPlanner
from aumo.engine.runner import ExecutionRunner
from aumo.engine.wiring import OrchestratorWiring
from aumo.monety.ledger import ChangeLedger
from aumo.platforms.browser_runtime import BrowserActionResult
from aumo.storage.db import Database
from aumo.storage.repositories import AccountRepo, AppRepo, AssetRepo, ProfileRepo, TemplateRepo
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

# ---------------------------------------------------------------------------
# Stateful Offline External Platform Sandbox
# ---------------------------------------------------------------------------


@dataclass
class MockCall:
    method: str
    url: str
    body: Any
    ts_ms: float


class FakeBrowserDriver:
    """Stateful Playwright replacement simulating Pangle, BIGO, TopOn Portal & Liftoff."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._seq = 0
        self.inject_pangle_50007 = False
        self.pangle_l2_calls = 0

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq}"

    async def run_action(
        self,
        *,
        platform: str,
        action: str,
        params: dict[str, Any],
        credentials: dict[str, Any] | None = None,
        storage_state: dict[str, Any] | None = None,
    ) -> BrowserActionResult:
        _ = credentials, storage_state
        self.calls.append({"platform": platform, "action": action, "params": params, "ts_ms": time.monotonic() * 1000})

        if platform == "topon" and action == "login":
            return BrowserActionResult(ok=True, data={"storage_state": {"cookies": [{"name": "sid", "value": "ok"}]}})
        if platform == "topon" and action == "create_shared_placement":
            return BrowserActionResult(ok=True, data={"placement_id": self._next_id("tp-sh")})
        if platform == "topon" and action == "network_app_bind":
            return BrowserActionResult(ok=True, data={"bound": True})
        if platform == "pangle" and action == "create_app":
            return BrowserActionResult(ok=True, data={"site_id": self._next_id("pg-app")})
        if platform == "pangle" and action == "create_placement":
            self.pangle_l2_calls += 1
            if self.inject_pangle_50007:
                return BrowserActionResult(ok=False, data={"code": "50007"}, error_code="50007")
            return BrowserActionResult(ok=True, data={"ad_slot_id": self._next_id("pg-slot")})
        if platform == "bigo" and action == "create_app_gp_import":
            return BrowserActionResult(ok=True, data={"appCode": self._next_id("bg-app"), "status": "2"})
        if platform == "liftoff" and action == "graphql_create_appopen":
            return BrowserActionResult(ok=True, data={"referenceID": self._next_id("lf-ao")})
        return BrowserActionResult(ok=True, data={"id": self._next_id("br")})


@dataclass
class MockPlatformEcosystem:
    """Stateful mock HTTP transport covering TopOn, AdMob, MAX, 9 networks & Tools Engine."""

    calls: list[MockCall] = field(default_factory=list)
    _seq: int = 0
    max_units: dict[str, dict[str, Any]] = field(default_factory=dict)
    max_toggles: list[dict[str, Any]] = field(default_factory=list)
    admob_groups: dict[str, dict[str, Any]] = field(default_factory=dict)
    topon_segments: list[dict[str, Any]] = field(default_factory=list)
    topon_segment_orders: list[dict[str, Any]] = field(default_factory=list)
    topon_sources: list[dict[str, Any]] = field(default_factory=list)
    tools_configs: list[dict[str, Any]] = field(default_factory=list)
    tools_save_calls: int = 0
    inject_tools_504_after_persist: bool = False
    timeline: list[tuple[str, float]] = field(default_factory=list)

    def _nid(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq}"

    def _record(self, request: httpx.Request) -> Any:
        body: Any = None
        if request.content:
            raw = request.content.decode("utf-8", errors="replace")
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                body = {k: v[0] for k, v in parse_qs(raw).items()}
        self.calls.append(MockCall(request.method, str(request.url), body, time.monotonic() * 1000))
        return body

    def _ok(self, payload: dict[str, Any], status: int = 200) -> httpx.Response:
        return httpx.Response(status, json=payload)

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = self._record(request)
        url = str(request.url)
        host = request.url.host
        path = request.url.path
        method = request.method
        now = time.monotonic() * 1000

        # ---- TopOn Open API ----
        if "topon" in host or "tradplus" in host or "taku" in host:
            if path.endswith("/v3/apps") and method == "POST":
                return self._ok({"code": 0, "data": {"app_id": self._nid("tp-app"), "app_key": "tp-key-demo"}})
            if path.endswith("/v1/deal_placement") and method == "POST":
                return self._ok({"code": 0, "data": {"placement_id": self._nid("tp-pl")}})
            if path.endswith("/v3/shared_placement") and method == "POST":
                return self._ok({"code": 0, "data": {"placement_id": self._nid("tp-sh")}})
            if path.endswith("/v3/mediation_segment") and method == "POST":
                sid = self._nid("seg")
                self.topon_segments.append({"segment_id": sid, "body": body})
                return self._ok({"code": 0, "data": {"segment_id": sid}})
            if "/v3/mediation_segment_priority/" in path and method == "PUT":
                self.topon_segment_orders.append({"path": path, "body": body})
                return self._ok({"code": 0, "data": {}})
            if path.endswith("/v3/units") and method == "POST":
                uid = self._nid("tp-src")
                self.timeline.append(("l3_topon", now))
                self.topon_sources.append({"unit_id": uid, "body": body})
                return self._ok({"code": 0, "data": {"unit_id": uid}})
            return self._ok({"code": 0, "data": {}})

        # ---- Google OAuth (AdMob) ----
        if "oauth2.googleapis.com" in host and path.endswith("/token"):
            return self._ok({"access_token": "mock-admob-access-token", "expires_in": 3600})

        # ---- AdMob API ----
        if "admob.googleapis.com" in host:
            if path.endswith("/apps") and method == "POST":
                return self._ok({"appId": f"ca-app-pub-1234567890123456~{1000000000 + self._seq + 1}"})
            if path.endswith("/mediationGroups") and method == "GET":
                flt = request.url.params.get("filter") or ""
                matched = [
                    grp
                    for gid, grp in self.admob_groups.items()
                    if not flt or gid in flt
                ]
                return self._ok({"mediationGroups": matched})
            if "/mediationGroups/" in path and method == "PATCH":
                mg_id = path.rsplit("/", 1)[-1]
                self.admob_groups[mg_id] = {
                    "mediationGroupId": mg_id,
                    "mediationGroupLines": body.get("mediationGroupLines") or {},
                }
                self.timeline.append(("l3_admob", now))
                return self._ok(self.admob_groups[mg_id])
            return self._ok({})

        # ---- AppLovin MAX Management API ----
        if "applovin.com" in host:
            if path == "/mediation/v1/ad_units" and method == "GET":
                return self._ok(list(self.max_units.values()))
            if path == "/mediation/v1/ad_unit" and method == "POST":
                uid = self._nid("maxu")
                unit = {
                    "id": uid,
                    "name": body["name"],
                    "platform": body.get("platform", "android"),
                    "package_name": body["package_name"],
                    "ad_format": body["ad_format"],
                    "disabled": False,
                    "ad_network_settings": [],
                }
                if body.get("template_size"):
                    unit["template_size"] = body["template_size"]
                self.max_units[uid] = unit
                return self._ok(unit)
            if path.startswith("/mediation/v1/ad_unit/"):
                uid = path.rsplit("/", 1)[-1]
                unit = self.max_units[uid]
                if method == "GET":
                    return self._ok(unit)
                if method == "POST":
                    prev_dis = unit.get("disabled", False)
                    new_dis = bool(body.get("disabled", False))
                    if prev_dis != new_dis:
                        self.max_toggles.append({"id": uid, "disabled": new_dis})
                    unit["disabled"] = new_dis
                    if "ad_network_settings" in body:
                        self.timeline.append(("l3_max", now))
                        unit["ad_network_settings"] = body["ad_network_settings"]
                    return self._ok(unit)

        # ---- Mintegral ----
        if "mintegral.com" in host:
            if path.endswith("/app/open_api_create"):
                return self._ok({"code": 200, "data": {"app_id": self._nid("mtg-app"), "app_key": "mtg-appkey"}})
            if path.endswith("/v2/placement/open_api_create"):
                return self._ok({"code": 200, "data": {"placement_id": self._nid("mtg-pl"), "unit_ids": [self._nid("mtg-u")]}})

        # ---- Unity ----
        if "unity3d.com" in host or "unity.com" in host:
            if path.endswith("/applications"):
                gid = str(500000 + self._seq)
                return self._ok({"gameId": gid, "id": f"unity-uuid-{gid}"})
            if path.endswith("/placements"):
                return self._ok({"placementId": body["name"], "id": self._nid("uni-pl")})

        # ---- Liftoff ----
        if "vungle.com" in host:
            if path == "/v2/auth":
                return self._ok({"token": "lf-jwt"})
            if path == "/api/v1/applications":
                return self._ok({"id": self._nid("lf-app")})
            if path == "/api/v1/placements":
                return self._ok({"referenceID": self._nid("lf-ref"), "id": self._nid("lf-id")})

        # ---- BIGO ----
        if ("bigossp" in host or "bigo" in host) and path.endswith("/open/slot/add"):
            return self._ok({"code": 100, "data": {"slotCode": self._nid("bg-slot")}})

        # ---- BidMachine ----
        if "bidmachine" in host:
            if path.endswith("/auth"):
                return self._ok({"token": "bm-bare-token"})
            if path.endswith("/placements"):
                return self._ok({"id": self._nid("bm-pl")})

        # ---- DT Exchange ----
        if "fyber" in host or "digitalturbine" in host:
            if "auth" in path or "token" in path:
                return self._ok({"access_token": "dt-jwt"})
            if "apps" in path or path.endswith("/app"):
                return self._ok({"appId": self._nid("dt-app")})
            if "placement" in path:
                return self._ok({"placementId": self._nid("dt-pl")})

        # ---- Tools Engine ----
        if "tools.sandbox.local" in host:
            if path.endswith("/ad/config/page"):
                app_id = str(body.get("app_id") or "")
                rows = [r for r in self.tools_configs if str(r.get("app_id")) == app_id]
                return self._ok({"code": 0, "data": {"total": len(rows), "list": rows}})
            if path.endswith("/ad/config/save_or_update"):
                self.tools_save_calls += 1
                self.timeline.append(("tools", now))
                cid = self._nid("te-cfg")
                saved = {**body, "id": cid}
                self.tools_configs.append(saved)
                if self.inject_tools_504_after_persist:
                    return httpx.Response(504, text="Gateway Timeout")
                return self._ok({"code": 0, "data": {"id": cid}})

        return self._ok({"code": 0, "url": url})

    def calls_matching(self, substr: str, *, method: str | None = None) -> list[MockCall]:
        return [c for c in self.calls if substr in c.url and (method is None or c.method == method)]


# ---------------------------------------------------------------------------
# Shared Fixture Builder
# ---------------------------------------------------------------------------


def _build_env(tmp_path: Path, eco: MockPlatformEcosystem) -> tuple[
    Database,
    ExternalYamlConfig,
    AccountRepo,
    ProfileRepo,
    TemplateRepo,
    AppRepo,
    AssetRepo,
    httpx.AsyncClient,
    ToolsEngineClient,
]:
    db = Database(tmp_path / "aumo-e2e.db")
    db.ensure_initialized()
    master_key = base64.b64encode(os.urandom(32)).decode("ascii")
    secrets = build_secrets_provider("env", master_key)
    account_repo = AccountRepo(db, secrets)
    profile_repo = ProfileRepo(db)
    template_repo = TemplateRepo(db)
    app_repo = AppRepo(db)
    asset_repo = AssetRepo(db)

    cfg = ExternalYamlConfig(
        instance_name="e2e-sandbox",
        default_regular_game_profile="regular-game-alpha",
        write_policy=WritePolicyConfig(enabled=True),
        tools_engine=ToolsEngineConfig(
            api_base_url="https://tools.sandbox.local",
            config_base_url="https://tools.sandbox.local",
            verify_base_url="https://verify.sandbox.local",
        ),
    )
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(eco.handler))
    tools_client = ToolsEngineClient(
        cfg.tools_engine,
        write_policy=cfg.write_policy,
        http_client=http_client,
        token="sandbox-feishu-token",
    )
    return db, cfg, account_repo, profile_repo, template_repo, app_repo, asset_repo, http_client, tools_client


def _seed_standard_accounts(account_repo: AccountRepo) -> dict[str, int]:
    specs: list[tuple[str, str, str, dict[str, Any], dict[str, Any]]] = [
        ("topon", "topon-main", "tp-1", {}, {"api_key": "tp-pub-key"}),
        ("admob", "admob-main", "pub-1234567890123456", {"enable_v1alpha_google_bidding": False}, {"refresh_token": "rt", "client_secret": {"installed": {"client_id": "cid", "client_secret": "csec"}}}),
        ("max", "max-alpha", "max-a", {}, {"api_key": "max-mgmt-a", "sdk_key": "max-sdk-alpha"}),
        ("max", "max-beta", "max-b", {}, {"api_key": "max-mgmt-b", "sdk_key": "max-sdk-beta"}),
        ("mintegral", "mtg-main", "mtg-1", {}, {"skey": "mtg-skey-demo", "secret": "mtg-secret-demo"}),
        ("pangle", "pg-main", "pg-1", {}, {"api_key": "pg-key", "browser": {"username": "u", "password": "p"}}),
        ("bigo", "bg-main", "bg-1", {}, {"developer_id": "bg-dev", "token": "bg-tok", "browser": {"username": "u", "password": "p"}}),
        ("liftoff", "lf-main", "lf-1", {}, {"api_key": "lf-key", "browser": {"username": "u", "password": "p"}}),
        ("unity", "uni-main", "org-999", {}, {"key_id": "uk", "secret_key": "us"}),
        ("bidmachine", "bm-main", "4242", {"max_source_uuid": "11111111-2222-3333-4444-555555555555"}, {"username": "u", "password": "p"}),
        ("dt_exchange", "dt-main", "dt-pub-1", {}, {"client_id": "cid", "client_secret": "csec"}),
    ]
    ids: dict[str, int] = {}
    for plat, label, ext_id, meta, sec in specs:
        acc = account_repo.upsert_account(platform=plat, label=label, external_account_id=ext_id, metadata=meta)
        aid = int(acc["id"])
        account_repo.put_secret(aid, "api_credentials", sec)
        ids[label] = aid
    return ids


# ---------------------------------------------------------------------------
# Scenario 1: PDF Dual Mediation (TopOn + AdMob) with Manual Paste-in & Resume
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_e2e_pdf_dual_mediation_topon_admob_with_manual_resume(tmp_path: Path) -> None:
    eco = MockPlatformEcosystem()
    browser = FakeBrowserDriver()
    db, cfg, acct_repo, prof_repo, tpl_repo, app_repo, asset_repo, client, tools_client = _build_env(tmp_path, eco)
    try:
        ids = _seed_standard_accounts(acct_repo)
        prof = prof_repo.upsert_profile(slug="utility-dual", display_name="Utility Dual", category="utility", default_mediation="topon", is_default=True)
        for p, lbl in [("topon", "topon-main"), ("admob", "admob-main"), ("mintegral", "mtg-main"), ("pangle", "pg-main"), ("bigo", "bg-main"), ("liftoff", "lf-main")]:
            prof_repo.bind_platform(int(prof["id"]), p, ids[lbl])

        # 5-layer bundle: TopOn normal+shared, AdMob 15 bidding units, organic splash 31000003
        tpl_repo.save_atom(
            atom_key="l2-tp-pdf",
            layer="l2_placement",
            name="TopOn PDF",
            platform="topon",
            spec=L2PlacementSpec(
                aggregator="topon",
                units=[
                    PlacementUnitTemplate(role="tp_splash", name_template="{code}_splash", ad_format=AdFormat.APP_OPEN),
                    PlacementUnitTemplate(role="tp_rv", name_template="{code}_rv", ad_format=AdFormat.REWARDED),
                    PlacementUnitTemplate(role="tp_splash_sh", name_template="{code}_splash_sh", ad_format=AdFormat.APP_OPEN, is_shared=True),
                ],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_atom(
            atom_key="l2-am-pdf",
            layer="l2_placement",
            name="AdMob 15 Bidding",
            platform="admob",
            spec=L2PlacementSpec(
                aggregator="admob",
                units=[PlacementUnitTemplate(role=f"am_bid_{i}", name_template=f"{{code}}_am_b{i}", ad_format=AdFormat.INTERSTITIAL) for i in range(1, 16)],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_atom(
            atom_key="l4-pdf-src",
            layer="l4_source_floor",
            name="PDF Sources",
            platform="topon",
            spec=L4SourceFloorSpec(
                aggregator="topon",
                sources=[
                    SourceFloorEntry(placement_role="tp_rv", network_platform="mintegral", nw_firm_id=6, bidding=True, count=1),
                    SourceFloorEntry(placement_role="tp_rv", network_platform="pangle", nw_firm_id=50, bidding=True, count=1),
                ],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_atom(
            atom_key="l5-pdf-dual-v4",
            layer="l5_tools_space",
            name="PDF Dual V4",
            spec=L5ToolsSpaceSpec(
                config_version=4,
                cha="pdf_dual",
                cards=[
                    {
                        "primary_space_id": "31000003",
                        "space_ids": ["31000003", "31000004"],
                        "ad_type": "splash",
                        "rid_roles": [
                            {"role": "tp_splash", "platform": "topon"},
                            {"role": "am_bid_1", "platform": "admob"},
                        ],
                    }
                ],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_bundle(
            bundle_key="pdf-dual-topon-admob",
            name="PDF Dual",
            category="utility",
            mediation_platforms=["topon", "admob"],
            atom_refs={
                "l2_placement_refs": ["l2-tp-pdf@1", "l2-am-pdf@1"],
                "l4_source_floor_refs": ["l4-pdf-src@1"],
                "l5_tools_space_refs": ["l5-pdf-dual-v4@1"],
            },
        )

        planner = ExecutionPlanner(db, cfg)
        plan = planner.create_plan(
            mode="create",
            apps=[{
                "package_name": "com.example.pdfreader",
                "product_id": "91001",
                "internal_code": "PDFR",
                "app_name": "PDF Reader Demo",
                "category": "utility",
                "domain": "pdfreader.example",
                "store_url": "https://play.google.com/store/apps/details?id=com.example.pdfreader",
                "market_platforms": [""],
                "admob_mediation_group_id": "mg-pdf-1",
            }],
            bundle_key="pdf-dual-topon-admob",
            mediation_platforms=["topon", "admob"],
            networks=["mintegral", "pangle", "bigo", "liftoff"],
        )
        planner.confirm_plan(plan["plan_id"])

        wiring = OrchestratorWiring(db, cfg, acct_repo, http_client=client, browser_driver=browser, tools_client=tools_client)
        runner = ExecutionRunner(db, hooks=wiring.build_hooks(plan["plan_id"], branch_delay_s=0.05))

        # Run 1: AdMob hits manual 15-unit paste-in gate; D9 holds Tools Engine automatically.
        r1 = await runner.execute_plan(plan["plan_id"])
        assert r1["status"] == "waiting_human"
        assert eco.tools_save_calls == 0  # D9: Tools HELD waiting for AdMob carrier units
        # Immediate AdMob App ID copyable output is surfaced as soon as L1 AdMob completes.
        admob_outputs = [o for o in (r1.get("copyable_outputs") or []) if o["type"] == "admob_app_id"]
        assert len(admob_outputs) == 1
        assert admob_outputs[0]["admob_app_id"].startswith("ca-app-pub-1234567890123456~")
        l1_topon_posts = len(eco.calls_matching("/v3/apps", method="POST"))
        l2_topon_posts = len(eco.calls_matching("/v1/deal_placement", method="POST"))
        assert l1_topon_posts == 1 and l2_topon_posts == 2

        # Human pastes in 15 AdMob Bidding units into AssetRepo.
        app_row = app_repo.get_by_package("com.example.pdfreader")
        assert app_row is not None
        for i in range(1, 16):
            asset_repo.upsert_asset(
                app_id=int(app_row["id"]),
                platform="admob",
                asset_layer="l2_unit",
                asset_role=f"am_bid_{i}",
                external_id=f"ca-app-pub-1234567890123456/{2000 + i}",
                ad_format="interstitial",
            )

        # Run 2: Resume same plan_id -> zero duplicate L1/TopOn L2 POSTs, Tools || L3 completes.
        eco.timeline.clear()
        r2 = await runner.execute_plan(plan["plan_id"])
        assert r2["status"] == "completed", r2
        assert len(eco.calls_matching("/v3/apps", method="POST")) == l1_topon_posts
        assert len(eco.calls_matching("/v1/deal_placement", method="POST")) == l2_topon_posts

        # Tools V4 dual-mediation payload checks
        assert eco.tools_save_calls == 1
        te_payload = eco.tools_configs[0]
        te_pj = json.loads(te_payload["param_json"]) if isinstance(te_payload["param_json"], str) else te_payload["param_json"]
        plats = {p["platform_name"] for p in te_pj["platforms"]}
        assert plats == {"topon", "admob"}
        # Organic splash stripped to pure 31000003
        spaces = te_pj["spaces"]
        assert [s["space_id"] for s in spaces] == ["31000003"]
        # Dual mediation requires rid[].platform on every RID
        for r in spaces[0]["rid"]:
            assert r["platform"] in ("topon", "admob")
            assert not r["rid_id"].startswith("tp-sh-")  # Zero TopOn shared IDs

        # AdMob general PATCH mediation group executed
        assert len(eco.admob_groups["mg-pdf-1"]["mediationGroupLines"]) >= 2
    finally:
        await client.aclose()


# ---------------------------------------------------------------------------
# Scenario 2: Reward TopOn (Base 9 + Ext 10 = 19 groups, mix_format=3, L3-only modify)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_e2e_reward_topon_19_groups_mix_format_and_l3_only_incremental_modify(tmp_path: Path) -> None:
    eco = MockPlatformEcosystem()
    browser = FakeBrowserDriver()
    db, cfg, acct_repo, prof_repo, tpl_repo, app_repo, asset_repo, client, tools_client = _build_env(tmp_path, eco)
    try:
        ids = _seed_standard_accounts(acct_repo)
        prof = prof_repo.upsert_profile(slug="reward-topon", display_name="Reward TopOn", category="reward_game", default_mediation="topon", is_default=True)
        for p, lbl in [("topon", "topon-main"), ("mintegral", "mtg-main"), ("unity", "uni-main")]:
            prof_repo.bind_platform(int(prof["id"]), p, ids[lbl])

        base9 = [TrafficGroupEntry(name=f"base_{i}", priority=i, countries=["US"] if i == 1 else []) for i in range(1, 10)]
        ext10 = [TrafficGroupEntry(name=f"ext_{i}", priority=10 + i, install_age_op=8, install_age_hours=24) for i in range(1, 11)]
        tpl_repo.save_atom(
            atom_key="l2-tp-reward",
            layer="l2_placement",
            name="Reward TopOn",
            platform="topon",
            spec=L2PlacementSpec(
                aggregator="topon",
                units=[PlacementUnitTemplate(role="splash_mix", name_template="{code}_sp", ad_format=AdFormat.APP_OPEN)],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_atom(atom_key="l3-base-9", layer="l3_traffic_group", name="Base 9", spec=L3TrafficGroupSpec(kind="base", groups=base9).model_dump(mode="json"))
        tpl_repo.save_atom(atom_key="l3-ext-10", layer="l3_traffic_group", name="Ext 10", spec=L3TrafficGroupSpec(kind="extension", groups=ext10).model_dump(mode="json"))
        tpl_repo.save_atom(
            atom_key="l4-reward-mix",
            layer="l4_source_floor",
            name="Reward Mix",
            platform="topon",
            spec=L4SourceFloorSpec(
                aggregator="topon",
                sources=[
                    SourceFloorEntry(
                        placement_role="splash_mix",
                        network_platform="mintegral",
                        nw_firm_id=6,
                        bidding=True,
                        mix_format=MixFormat.SPLASH_MIX_INTERSTITIAL,
                        count=2,
                    ),
                ],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_atom(
            atom_key="l5-reward-v4",
            layer="l5_tools_space",
            name="Reward V4",
            spec=L5ToolsSpaceSpec(
                config_version=4,
                cha="reward",
                cards=[{"primary_space_id": "31000003", "space_ids": ["31000003"], "ad_type": "splash", "rid_roles": [{"role": "splash_mix"}]}],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_bundle(
            bundle_key="reward-topon-full",
            name="Reward Full",
            category="reward_game",
            mediation_platforms=["topon"],
            atom_refs={
                "l2_placement_refs": ["l2-tp-reward@1"],
                "l3_traffic_group_refs": ["l3-base-9@1", "l3-ext-10@1"],
                "l4_source_floor_refs": ["l4-reward-mix@1"],
                "l5_tools_space_refs": ["l5-reward-v4@1"],
            },
        )

        planner = ExecutionPlanner(db, cfg)
        plan = planner.create_plan(
            mode="create",
            apps=[{"package_name": "com.example.reward1", "product_id": "92001", "internal_code": "WG1", "category": "reward_game", "market_platforms": [""]}],
            bundle_key="reward-topon-full",
            mediation_platforms=["topon"],
            networks=["mintegral"],
        )
        planner.confirm_plan(plan["plan_id"])
        wiring = OrchestratorWiring(db, cfg, acct_repo, http_client=client, browser_driver=browser, tools_client=tools_client)
        res = await ExecutionRunner(db, hooks=wiring.build_hooks(plan["plan_id"])).execute_plan(plan["plan_id"])
        assert res["status"] == "completed", res

        # Exact 19 segments created + ordered excluding "0"
        assert len(eco.topon_segments) == 19
        assert len(eco.topon_segment_orders) == 1
        assert "0" not in eco.topon_segment_orders[0]["body"]["segment_ids"]

        # Mintegral mix_format=3 and setup_sw=1 enforced on TopOn /v3/units
        assert len(eco.topon_sources) == 2
        for src in eco.topon_sources:
            assert src["body"]["mix_format"] == 3
            assert src["body"]["setup_sw"] == 1

        # Single-mediation Tools V4 payload has NO rid[].platform
        te_raw_pj = eco.tools_configs[0]["param_json"]
        te_v4_pj = json.loads(te_raw_pj) if isinstance(te_raw_pj, str) else te_raw_pj
        te_rids = te_v4_pj["spaces"][0]["rid"]
        assert all("platform" not in r for r in te_rids)

        # ---- Incremental L3-only Modify across 3 existing apps (add Unity splash mix) ----
        tpl_repo.save_atom(
            atom_key="l4-reward-unity-inc",
            layer="l4_source_floor",
            name="Unity Splash Mix Inc",
            platform="topon",
            spec=L4SourceFloorSpec(
                aggregator="topon",
                sources=[
                    SourceFloorEntry(
                        placement_role="splash_mix",
                        network_platform="unity",
                        nw_firm_id=12,
                        bidding=True,
                        mix_format=MixFormat.SPLASH_MIX_INTERSTITIAL,
                        count=1,
                    )
                ],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_bundle(
            bundle_key="reward-unity-l3-inc",
            name="Unity L3 Inc",
            category="reward_game",
            mediation_platforms=["topon"],
            atom_refs={"l2_placement_refs": ["l2-tp-reward@1"], "l4_source_floor_refs": ["l4-reward-unity-inc@1"]},
        )
        existing_apps = []
        for idx in (1, 2, 3):
            pkg = f"com.example.rewardinc{idx}"
            a_row = app_repo.upsert_app(package_name=pkg, product_id=f"9210{idx}", internal_code=f"WI{idx}", category="reward_game")
            asset_repo.upsert_asset(app_id=int(a_row["id"]), platform="topon", asset_layer="l1_app", asset_role="app", external_id=f"tp-old-{idx}")
            asset_repo.upsert_asset(app_id=int(a_row["id"]), platform="unity", asset_layer="l1_app", asset_role="app", external_id=f"6000{idx}", external_secondary_id=f"uni-uuid-{idx}")
            asset_repo.upsert_asset(app_id=int(a_row["id"]), platform="topon", asset_layer="l2_unit", asset_role="splash_mix", external_id=f"tp-pl-old-{idx}")
            existing_apps.append({"package_name": pkg, "product_id": f"9210{idx}", "internal_code": f"WI{idx}", "category": "reward_game"})

        before_l1 = len(eco.calls_matching("/v3/apps", method="POST"))
        before_l2 = len(eco.calls_matching("/v1/deal_placement", method="POST"))
        before_tools = eco.tools_save_calls

        inc_plan = planner.create_plan(
            mode="modify",
            apps=existing_apps,
            bundle_key="reward-unity-l3-inc",
            mediation_platforms=["topon"],
            networks=["unity"],
            layers=["l3"],
            before_spec={"unity_sources": 0},
            after_spec={"unity_sources": 3},
        )
        assert inc_plan["gate"] == "diff_confirmation"
        assert len(inc_plan["diff"]) == 1
        planner.confirm_plan(inc_plan["plan_id"])

        inc_res = await ExecutionRunner(db, hooks=wiring.build_hooks(inc_plan["plan_id"])).execute_plan(inc_plan["plan_id"])
        assert inc_res["status"] == "completed", inc_res
        # Zero L1, zero L2, zero Tools calls!
        assert len(eco.calls_matching("/v3/apps", method="POST")) == before_l1
        assert len(eco.calls_matching("/v1/deal_placement", method="POST")) == before_l2
        assert eco.tools_save_calls == before_tools
        assert len(eco.topon_sources) == 2 + 3

        # Record change attribution into isolated analytics.db & check ADX 66 exclusion
        ledger = ChangeLedger(tmp_path / "analytics.db", read_only=False)
        bid = ledger.record_batch(
            {"batch_key": "inc-unity-3", "change_date_utc": "2026-12-30", "package_name": "com.example.rewardinc1", "category": "optimization", "channel": "topon_api", "title": "Add Unity mix"},
            items=[
                {"network_firm_id": 12, "network_name": "Unity", "action_type": "add_source"},
                {"network_firm_id": 66, "network_name": "TopOn ADX", "action_type": "noop"},
            ],
        )
        ro = ChangeLedger(tmp_path / "analytics.db", read_only=True)
        assert len(ro.get_batch_items(bid, adx_scope="exclude_adx")) == 1
        assert "com.example.rewardinc1" not in json.dumps(ro.list_batches(output_mode="public_redacted"))
    finally:
        await client.aclose()


# ---------------------------------------------------------------------------
# Scenario 3: StdGame Regular Game MAX Dual Profile + Multi-Market V5 + api_auto
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_e2e_stdgame_max_dual_profile_multi_market_v5_and_api_auto(tmp_path: Path) -> None:
    eco = MockPlatformEcosystem()
    browser = FakeBrowserDriver()
    db, cfg, acct_repo, prof_repo, tpl_repo, _app_repo, _asset_repo, client, tools_client = _build_env(tmp_path, eco)
    try:
        ids = _seed_standard_accounts(acct_repo)
        # Dual MAX profiles sharing 3rd-party accounts (D8)
        for slug, max_lbl, is_def in [("regular-game-alpha", "max-alpha", True), ("regular-game-beta", "max-beta", False)]:
            p = prof_repo.upsert_profile(slug=slug, display_name=slug, category="regular_game", default_mediation="max", is_default=is_def)
            prof_repo.bind_platform(int(p["id"]), "max", ids[max_lbl])
            for net_p, lbl in [("mintegral", "mtg-main"), ("unity", "uni-main"), ("bidmachine", "bm-main"), ("dt_exchange", "dt-main")]:
                prof_repo.bind_platform(int(p["id"]), net_p, ids[lbl])

        tpl_repo.save_atom(
            atom_key="l2-max-stdgame",
            layer="l2_placement",
            name="StdGame MAX Roles",
            platform="max",
            spec=L2PlacementSpec(
                aggregator="max",
                units=[
                    PlacementUnitTemplate(role="int_new", name_template="{code}_int_new", ad_format=AdFormat.INTERSTITIAL),
                    PlacementUnitTemplate(role="int_old", name_template="{code}_int_old", ad_format=AdFormat.INTERSTITIAL),
                    PlacementUnitTemplate(role="intopen_100_new", name_template="{code}_io100_new", ad_format=AdFormat.INTERSTITIAL),
                    PlacementUnitTemplate(role="intopen_new", name_template="{code}_io_new", ad_format=AdFormat.INTERSTITIAL),
                    PlacementUnitTemplate(role="intopen_50_old", name_template="{code}_io50_old", ad_format=AdFormat.INTERSTITIAL),
                    PlacementUnitTemplate(role="intopen_old", name_template="{code}_io_old", ad_format=AdFormat.INTERSTITIAL),
                    PlacementUnitTemplate(role="splash_new", name_template="{code}_sp_new", ad_format=AdFormat.APP_OPEN),
                    PlacementUnitTemplate(role="splash_old", name_template="{code}_sp_old", ad_format=AdFormat.APP_OPEN),
                    PlacementUnitTemplate(role="native_shared", name_template="{code}_native", ad_format=AdFormat.NATIVE),
                ],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_atom(
            atom_key="l4-max-stdgame",
            layer="l4_source_floor",
            name="StdGame MAX Sources",
            platform="max",
            spec=L4SourceFloorSpec(
                aggregator="max",
                sources=[
                    SourceFloorEntry(placement_role="int_new", network_platform="mintegral", bidding=True, count=1),
                    SourceFloorEntry(placement_role="int_new", network_platform="unity", bidding=True, count=1),
                    SourceFloorEntry(placement_role="int_old", network_platform="bidmachine", bidding=True, count=1),
                    SourceFloorEntry(placement_role="int_old", network_platform="dt_exchange", bidding=False, count=1, floors_usd=[1.5]),
                ],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_atom(
            atom_key="l5-max-v5",
            layer="l5_tools_space",
            name="MAX V5",
            spec=L5ToolsSpaceSpec(
                config_version=5,
                cha="stdgame",
                cards=[
                    {
                        "primary_space_id": "31000006",
                        "space_ids": ["31000006", "31000008"],
                        "ad_type": "interstitial",
                        "rid_roles": [
                            {"role": "intopen_100_new", "audience": "new"},
                            {"role": "intopen_new", "audience": "new"},
                            {"role": "intopen_50_old", "audience": "old"},
                            {"role": "intopen_old", "audience": "old"},
                        ],
                    },
                    {
                        "primary_space_id": "31000003",
                        "space_ids": ["31000003"],
                        "ad_type": "splash",
                        "rid_roles": [
                            {"role": "splash_new", "audience": "new"},
                            {"role": "splash_old", "audience": "old"},
                        ],
                    },
                    {
                        "primary_space_id": "49000001",
                        "space_ids": ["49000001"],
                        "ad_type": "native",
                        "rid_roles": [{"role": "native_shared"}],
                    },
                ],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_bundle(
            bundle_key="stdgame-max-v5",
            name="StdGame MAX V5",
            category="regular_game",
            mediation_platforms=["max"],
            atom_refs={
                "l2_placement_refs": ["l2-max-stdgame@1"],
                "l4_source_floor_refs": ["l4-max-stdgame@1"],
                "l5_tools_space_refs": ["l5-max-v5@1"],
            },
        )

        planner = ExecutionPlanner(db, cfg)
        # Feishu max_account_hint picks regular-game-beta over default regular-game-alpha!
        plan = planner.create_plan(
            mode="create",
            apps=[{
                "package_name": "com.example.stdgamegame",
                "product_id": "99887",
                "internal_code": "StdGameX",
                "app_name": "StdGame Sample Game",
                "category": "regular_game",
                "max_account_hint": "max-beta",
                "market_platforms": ["applovin", "mintegral", "google", "facebook", ""],
            }],
            bundle_key="stdgame-max-v5",
            mediation_platforms=["max"],
            networks=["mintegral", "unity", "bidmachine", "dt_exchange"],
        )
        assert plan["apps"][0]["resolved_profile"] == "regular-game-beta"
        planner.confirm_plan(plan["plan_id"])

        wiring = OrchestratorWiring(db, cfg, acct_repo, http_client=client, browser_driver=browser, tools_client=tools_client)
        res = await ExecutionRunner(db, hooks=wiring.build_hooks(plan["plan_id"], branch_delay_s=0.04)).execute_plan(plan["plan_id"])
        assert res["status"] == "completed", res

        # 1. MAX api_auto toggled conflict waves & restored every unit to enabled
        assert len(eco.max_toggles) > 0
        assert all(not u["disabled"] for u in eco.max_units.values())
        max_copyable = [o for o in (res.get("copyable_outputs") or []) if o["type"] == "max_units"]
        assert len(max_copyable) == 1
        assert "StdGameX_native" in max_copyable[0]["copyable_units_block"]

        # 2. 9 Tools V5 configs: 4 paid * (rule_id=68, None) + organic * None (no whitelist!)
        assert eco.tools_save_calls == 9
        for cfg_body in eco.tools_configs:
            raw_pj = cfg_body["param_json"]
            pj = json.loads(raw_pj) if isinstance(raw_pj, str) else raw_pj
            assert cfg_body["config_version"] == 5
            assert pj["platforms"][0] == {"platform_name": "max", "appid": "com.example.stdgamegame", "ak": "max-sdk-beta"}
            assert cfg_body["group_by_type"] == 0 and cfg_body["country_codes"] == [] and cfg_body["new_user_type"] == 0
            spaces = pj["spaces"]
            # Standalone 49000001 sets space_type=' '
            native_rows = [s for s in spaces if s["space_id"] == "49000001"]
            assert native_rows and native_rows[0]["space_type"] == " "
            # Grouped anchors omit space_type & carry 1 RID
            refs = {
                str(r["rid_id"])
                for s in spaces
                if s.get("space_type") == "ref"
                for r in (s.get("rid") or [])
                if isinstance(r, dict)
            }
            for s in spaces:
                if s["space_id"] in refs:
                    assert "space_type" not in s and len(s["rid"]) == 1
            # Organic keeps 31000003 grouped
            if cfg_body["market_platform"] == "":
                sp_ref = [s for s in spaces if s["space_id"] == "31000003"]
                assert sp_ref and sp_ref[0]["space_type"] == "ref"

        # 3. B6: third-party placement names omit product_id "99887"
        net_creates = (
            eco.calls_matching("/v2/placement/open_api_create")
            + eco.calls_matching("/placements")
            + eco.calls_matching("/api/management/v1/placement")
        )
        assert len(net_creates) >= 4
        for c in net_creates:
            raw_body = json.dumps(c.body)
            assert "99887" not in raw_body

        # 4. MAX L2 role <-> name exact alignment despite multi-wave creation order
        app_row = _app_repo.get_by_package("com.example.stdgamegame")
        assert app_row is not None
        l2_rows = [
            a for a in _asset_repo.list_for_app(int(app_row["id"]), asset_layer="l2_unit") if a["platform"] == "max"
        ]
        assert len(l2_rows) == 9
        role_to_expected_name = {
            "int_new": "StdGameX_int_new",
            "int_old": "StdGameX_int_old",
            "intopen_100_new": "StdGameX_io100_new",
            "intopen_new": "StdGameX_io_new",
            "intopen_50_old": "StdGameX_io50_old",
            "intopen_old": "StdGameX_io_old",
            "splash_new": "StdGameX_sp_new",
            "splash_old": "StdGameX_sp_old",
            "native_shared": "StdGameX_native",
        }
        for row in l2_rows:
            payload = json.loads(str(row["payload_json"]))
            assert payload["name"] == role_to_expected_name[str(row["asset_role"])]
            assert eco.max_units[str(row["external_id"])]["name"] == payload["name"]

        # 5. MAX network bindings populated Bidding + Waterfall bid_floors with exact network-level fields
        bound_keys: set[str] = set()
        bound_settings: dict[str, dict[str, Any]] = {}
        for u in eco.max_units.values():
            assert isinstance(u["ad_network_settings"], list)
            for item in u["ad_network_settings"]:
                for nk, ncfg in item.items():
                    bound_keys.add(nk)
                    bound_settings[nk] = ncfg
        assert {"MINTEGRAL_BIDDING", "UNITY_BIDDING", "BIDMACHINE_BIDDING", "FYBER_NETWORK"}.issubset(bound_keys)
        # Unity must bind placement name (never placement UUID)
        assert bound_settings["UNITY_BIDDING"]["ad_network_ad_units"][0]["ad_network_ad_unit_id"] == "GP_applovin_int_new_0"
        # Mintegral must bind unit_id and pass placement_id via extraParameters.ad_network_optional_placement_id
        assert bound_settings["MINTEGRAL_BIDDING"]["ad_network_ad_units"][0]["ad_network_ad_unit_id"].startswith("mtg-u-")
        assert bound_settings["MINTEGRAL_BIDDING"]["extraParameters"]["ad_network_optional_placement_id"].startswith("mtg-pl-")
        # BidMachine uses fixed source UUID as ad_network_app_id
        assert bound_settings["BIDMACHINE_BIDDING"]["ad_network_app_id"] == "11111111-2222-3333-4444-555555555555"

        # 6. L3 resume idempotency: re-invoking l3_handler for mintegral/unity skips POST when l3_source exists
        hooks_resume = wiring.build_hooks(plan["plan_id"])
        before_mtg = len(eco.calls_matching("/v2/placement/open_api_create"))
        before_uni = len(eco.calls_matching("/placements"))
        assert hooks_resume.l3_handler is not None
        await hooks_resume.l3_handler({"app_package": "com.example.stdgamegame", "platform": "mintegral"}, None)
        await hooks_resume.l3_handler({"app_package": "com.example.stdgamegame", "platform": "unity"}, None)
        assert len(eco.calls_matching("/v2/placement/open_api_create")) == before_mtg
        assert len(eco.calls_matching("/placements")) == before_uni

        # 7. MAX default 6-step pipeline: Tools V5 completes BEFORE L3 MAX binding
        tools_ts = [t for label, t in eco.timeline if label == "tools"]
        l3_ts = [t for label, t in eco.timeline if label == "l3_max"]
        assert tools_ts and l3_ts and max(tools_ts) <= min(l3_ts)
    finally:
        await client.aclose()


# ---------------------------------------------------------------------------
# Scenario 4: Fault Injection (Pangle 50007 + Tools 504) -> Zero Replay & Reconcile
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_e2e_fault_tolerance_pangle_50007_tools_504_zero_replay_and_reconcile(tmp_path: Path) -> None:
    eco = MockPlatformEcosystem()
    eco.inject_tools_504_after_persist = True
    browser = FakeBrowserDriver()
    browser.inject_pangle_50007 = True
    db, cfg, acct_repo, prof_repo, tpl_repo, _app_repo, _asset_repo, client, tools_client = _build_env(tmp_path, eco)
    try:
        ids = _seed_standard_accounts(acct_repo)
        p = prof_repo.upsert_profile(slug="fault-tp", display_name="Fault TP", category="utility", default_mediation="topon", is_default=True)
        for plat, lbl in [("topon", "topon-main"), ("pangle", "pg-main"), ("mintegral", "mtg-main")]:
            prof_repo.bind_platform(int(p["id"]), plat, ids[lbl])

        tpl_repo.save_atom(
            atom_key="l2-ft",
            layer="l2_placement",
            name="FT L2",
            platform="topon",
            spec=L2PlacementSpec(aggregator="topon", units=[PlacementUnitTemplate(role="rv", name_template="{code}_rv", ad_format=AdFormat.REWARDED)]).model_dump(mode="json"),
        )
        tpl_repo.save_atom(
            atom_key="l4-ft",
            layer="l4_source_floor",
            name="FT L4",
            platform="topon",
            spec=L4SourceFloorSpec(
                aggregator="topon",
                sources=[
                    SourceFloorEntry(placement_role="rv", network_platform="pangle", nw_firm_id=50, bidding=True, count=1),
                    SourceFloorEntry(placement_role="rv", network_platform="mintegral", nw_firm_id=6, bidding=True, count=1),
                ],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_atom(
            atom_key="l5-ft",
            layer="l5_tools_space",
            name="FT L5",
            spec=L5ToolsSpaceSpec(
                config_version=4,
                cha="ft",
                cards=[{"primary_space_id": "31000001", "space_ids": ["31000001"], "ad_type": "reward", "rid_roles": [{"role": "rv"}]}],
            ).model_dump(mode="json"),
        )
        tpl_repo.save_bundle(
            bundle_key="ft-bundle",
            name="FT",
            category="utility",
            mediation_platforms=["topon"],
            atom_refs={"l2_placement_refs": ["l2-ft@1"], "l4_source_floor_refs": ["l4-ft@1"], "l5_tools_space_refs": ["l5-ft@1"]},
        )

        planner = ExecutionPlanner(db, cfg)
        plan = planner.create_plan(
            mode="create",
            apps=[{"package_name": "com.example.fault", "product_id": "93001", "internal_code": "FT1", "category": "utility", "market_platforms": [""]}],
            bundle_key="ft-bundle",
            mediation_platforms=["topon"],
            networks=["pangle", "mintegral"],
        )
        planner.confirm_plan(plan["plan_id"])

        wiring = OrchestratorWiring(db, cfg, acct_repo, http_client=client, browser_driver=browser, tools_client=tools_client)
        runner = ExecutionRunner(db, hooks=wiring.build_hooks(plan["plan_id"]))

        res = await runner.execute_plan(plan["plan_id"])
        assert res["status"] == "uncertain"
        # STRICT ZERO REPLAY on ambiguous write responses!
        assert eco.tools_save_calls == 1
        assert browser.pangle_l2_calls == 1

        steps = planner.get_plan(plan["plan_id"])["steps"]
        by_key = {(s["layer"], s["platform"]): s for s in steps}
        assert by_key[("l3", "mintegral")]["status"] == "ok"  # Sibling unaffected!
        assert by_key[("tools", "tools_engine")]["status"] == "uncertain"
        assert by_key[("l3", "pangle")]["status"] == "uncertain"

        # Read-only reconcile recovers Tools Engine automatically without re-POSTing.
        rec = await runner.reconcile(plan["plan_id"])
        assert rec["uncertain_checked"] == 2
        assert rec["resolved"] == 1
        assert eco.tools_save_calls == 1

        # Explicit human release clears Pangle uncertain step; resume completes cleanly.
        pangle_step_id = int(by_key[("l3", "pangle")]["id"])
        runner.release_uncertain(plan["plan_id"], pangle_step_id, reason="verified absent in console")
        browser.inject_pangle_50007 = False
        eco.inject_tools_504_after_persist = False

        res2 = await runner.execute_plan(plan["plan_id"])
        assert res2["status"] == "completed"
        assert eco.tools_save_calls == 1  # Still never replayed!
    finally:
        await client.aclose()


# ---------------------------------------------------------------------------
# Scenario 5: Organic Template Switch + Explicit --confirm-update-remote-ids
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_e2e_tools_organic_switch_and_confirmed_remote_overwrite(tmp_path: Path) -> None:
    from aumo.core.errors import ValidationBlockedError

    eco = MockPlatformEcosystem()
    browser = FakeBrowserDriver()
    db, cfg, acct_repo, prof_repo, tpl_repo, app_repo, asset_repo, client, tools_client = _build_env(tmp_path, eco)
    try:
        ids = _seed_standard_accounts(acct_repo)
        p = prof_repo.upsert_profile(
            slug="regular-game-alpha",
            display_name="Regular Alpha",
            category="regular_game",
            default_mediation="max",
            is_default=True,
        )
        prof_repo.bind_platform(int(p["id"]), "max", ids["max-alpha"])

        tpl_repo.save_atom(
            atom_key="l2-max-org",
            layer="l2_placement",
            name="MAX Org Test",
            platform="max",
            spec=L2PlacementSpec(
                aggregator="max",
                units=[
                    PlacementUnitTemplate(role="open_old", name_template="{code}_open_old", ad_format=AdFormat.APP_OPEN),
                    PlacementUnitTemplate(role="native", name_template="{code}_native", ad_format=AdFormat.NATIVE),
                ],
            ).model_dump(mode="json"),
        )
        cards = [
            {
                "primary_space_id": "31000003",
                "space_ids": ["31000003"],
                "ad_type": "splash",
                "rid_roles": [{"role": "open_old", "audience": "old"}],
            },
            {
                "primary_space_id": "49000001",
                "space_ids": ["49000001"],
                "ad_type": "msg",
                "rid_roles": [{"role": "native"}],
            },
        ]
        # Switch OFF (default): organic retains non-splash native card 49000001.
        tpl_repo.save_atom(
            atom_key="l5-org-full",
            layer="l5_tools_space",
            name="MAX V5 Organic Full",
            spec=L5ToolsSpaceSpec(config_version=5, cha="google", organic_only_31000003=False, cards=cards).model_dump(mode="json"),
        )
        tpl_repo.save_bundle(
            bundle_key="max-org-full",
            name="MAX Org Full",
            category="regular_game",
            mediation_platforms=["max"],
            atom_refs={"l2_placement_refs": ["l2-max-org@1"], "l5_tools_space_refs": ["l5-org-full@1"]},
        )
        # Switch ON: organic filters to only 31000003.
        tpl_repo.save_atom(
            atom_key="l5-org-31000003",
            layer="l5_tools_space",
            name="MAX V5 Organic Splash Only",
            spec=L5ToolsSpaceSpec(config_version=5, cha="google", organic_only_31000003=True, cards=cards).model_dump(mode="json"),
        )
        tpl_repo.save_bundle(
            bundle_key="max-org-31000003",
            name="MAX Org 31000003",
            category="regular_game",
            mediation_platforms=["max"],
            atom_refs={"l2_placement_refs": ["l2-max-org@1"], "l5_tools_space_refs": ["l5-org-31000003@1"]},
        )

        # Pre-seed L1/L2 assets so we exercise tools_handler directly via ExecutionRunner.
        pkg = "com.example.orgswitch"
        app_row = app_repo.upsert_app(package_name=pkg, product_id="94001", internal_code="ORGSW", category="regular_game")
        asset_repo.upsert_asset(app_id=int(app_row["id"]), platform="max", asset_layer="l1_app", asset_role="app", external_id=pkg)
        asset_repo.upsert_asset(app_id=int(app_row["id"]), platform="max", asset_layer="l2_unit", asset_role="open_old", external_id="rid-open-old", ad_format="app_open", payload={"name": "ORGSW_open_old"})
        asset_repo.upsert_asset(app_id=int(app_row["id"]), platform="max", asset_layer="l2_unit", asset_role="native", external_id="rid-native", ad_format="native", payload={"name": "ORGSW_native"})

        planner = ExecutionPlanner(db, cfg)
        plan_full = planner.create_plan(
            mode="create",
            apps=[{"package_name": pkg, "product_id": "94001", "internal_code": "ORGSW", "category": "regular_game", "market_platforms": [""]}],
            bundle_key="max-org-full",
            mediation_platforms=["max"],
            layers=["tools"],
        )
        planner.confirm_plan(plan_full["plan_id"])
        wiring = OrchestratorWiring(db, cfg, acct_repo, http_client=client, browser_driver=browser, tools_client=tools_client)
        r_full = await ExecutionRunner(db, hooks=wiring.build_hooks(plan_full["plan_id"])).execute_plan(plan_full["plan_id"])
        assert r_full["status"] == "completed"
        first_saved = eco.tools_configs[0]
        first_id = str(first_saved["id"])
        first_pj = json.loads(first_saved["param_json"]) if isinstance(first_saved["param_json"], str) else first_saved["param_json"]
        first_space_ids = [s["space_id"] for s in first_pj["spaces"]]
        # organic_only_31000003=False preserves 49000001 alongside 31000003!
        assert "49000001" in first_space_ids and "31000003" in first_space_ids

        # Second plan with organic_only_31000003=True targeting the same identity tuple:
        # 1) Without confirmed_update_remote_ids -> strictly blocked!
        plan_only = planner.create_plan(
            mode="create",
            apps=[{"package_name": pkg, "product_id": "94001", "internal_code": "ORGSW", "category": "regular_game", "market_platforms": [""]}],
            bundle_key="max-org-31000003",
            mediation_platforms=["max"],
            layers=["tools"],
        )
        planner.confirm_plan(plan_only["plan_id"])
        with pytest.raises(ValidationBlockedError, match="duplicate config"):
            await ExecutionRunner(db, hooks=wiring.build_hooks(plan_only["plan_id"])).execute_plan(plan_only["plan_id"])

        # 2) With explicit confirmed_update_remote_ids=[first_id] -> overwrites in-place with only 31000003!
        r_upd = await ExecutionRunner(
            db,
            hooks=wiring.build_hooks(plan_only["plan_id"], confirmed_update_remote_ids=[first_id]),
        ).execute_plan(plan_only["plan_id"])
        assert r_upd["status"] == "completed"
        latest_saved = eco.tools_configs[-1]
        latest_pj = json.loads(latest_saved["param_json"]) if isinstance(latest_saved["param_json"], str) else latest_saved["param_json"]
        latest_space_ids = [s["space_id"] for s in latest_pj["spaces"]]
        assert latest_space_ids == ["31000003-1", "31000003"]
        # Verify wire payload carried explicit remote `id` for in-place update!
        save_calls = eco.calls_matching("/ad/config/save_or_update", method="POST")
        assert save_calls[-1].body.get("id") == first_id
    finally:
        await client.aclose()
