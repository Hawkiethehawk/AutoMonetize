"""Tests for the minimalist 3+2 FastAPI backend and embedded static SPA serving."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient

from aumo.api.app import create_app
from aumo.core.config import AumoSettings
from aumo.monety.ledger import ChangeLedger


def _make_settings(tmp_path: Path, *, api_token: str = "") -> AumoSettings:
    config_dir = tmp_path / "config"
    config_dir.mkdir(exist_ok=True)
    analytics_db = tmp_path / "monety" / "analytics.db"
    monitors_dir = tmp_path / "monety" / "monitors"
    monitors_dir.mkdir(parents=True, exist_ok=True)
    ChangeLedger(analytics_db, read_only=False).record_batch(
        {
            "batch_key": "api-test-b1",
            "change_date_utc": "2026-12-22",
            "app_name": "Demo App",
            "package_name": "com.example.demo",
            "internal_code": "DM-1",
            "category": "floor",
            "channel": "topon_api",
            "title": "Demo floor tuning",
        },
        items=[
            {
                "scope_level": "ad_source",
                "placement_name": "rv_1",
                "network_firm_id": 66,
                "network_name": "TopOn ADX",
                "action_type": "update",
                "field_name": "floor",
                "old_value": 1.0,
                "new_value": 1.5,
            }
        ],
    )
    (monitors_dir / "dm-1.json").write_text(
        json.dumps(
            {
                "slug": "dm-1",
                "app_name": "Demo App",
                "package_name": "com.example.demo",
                "mediation": "max",
                "main_regions": ["US"],
                "readiness_status": "ready",
            }
        ),
        encoding="utf-8",
    )
    session_file = tmp_path / "data" / "tools-engine-session.enc"
    (config_dir / "aumo.yaml").write_text(
        f"""
instance_name: "test-aumo"
tools_engine:
  session_file: "{session_file.as_posix()}"
monety:
  analytics_db_path: "{analytics_db.as_posix()}"
  monitors_dir: "{monitors_dir.as_posix()}"
  default_adx_scope: "exclude_adx"
write_policy:
  enabled: false
""",
        encoding="utf-8",
    )
    master_key = base64.b64encode(os.urandom(32)).decode("ascii")
    return AumoSettings(
        data_dir=tmp_path / "data",
        config_dir=config_dir,
        key_backend="env",
        master_key=master_key,
        api_token=api_token,
    )


def test_minimal_3plus2_api_scope_guard_and_crud(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))

    # D12 Scope guard: zero creation wizard / task board / SSE / Tools write form routes.
    forbidden_fragments = ("wizard", "task-board", "tasks/sse", "tools/publish", "create-run")
    paths = [getattr(r, "path", "") for r in app.routes]
    for frag in forbidden_fragments:
        assert not any(frag in p for p in paths), f"Forbidden legacy route fragment {frag!r} found in {paths}"

    client = TestClient(app)

    # 1. Health & config summary
    h = client.get("/api/system/health")
    assert h.status_code == 200
    assert h.json()["table_count"] == 12
    assert h.json()["write_enabled"] is False

    # 2. Accounts + AES-GCM secret (never echoes plaintext)
    acc_resp = client.post(
        "/api/accounts",
        json={"platform": "topon", "label": "primary", "auth_mode": "api"},
    )
    assert acc_resp.status_code == 201
    acc_id = acc_resp.json()["account"]["id"]

    secret_val = "super-secret-api-key-987654"
    sec_resp = client.put(
        f"/api/accounts/{acc_id}/secret",
        json={"secret_kind": "api_credentials", "payload": {"api_key": secret_val}},
    )
    assert sec_resp.status_code == 200
    assert secret_val not in sec_resp.text

    listed = client.get("/api/accounts")
    assert listed.status_code == 200
    assert secret_val not in listed.text
    assert listed.json()["accounts"][0]["secrets"][0]["secret_kind"] == "api_credentials"
    assert listed.json()["accounts"][0]["account_identifier"] == ""

    # 2b. account_identifier extraction (login email for non-AdMob, external_account_id for AdMob)
    #     plus in-place rename via account_id without creating duplicate rows.
    client.put(
        f"/api/accounts/{acc_id}/secret",
        json={
            "secret_kind": "login_password",
            "payload": {"username": "ops@example.com", "password": "pw-never-exposed-123"},
        },
    )
    listed_with_email = client.get("/api/accounts")
    assert "pw-never-exposed-123" not in listed_with_email.text
    assert listed_with_email.json()["accounts"][0]["account_identifier"] == "ops@example.com"
    assert listed_with_email.json()["accounts"][0]["account_identifier_kind"] == "email"

    dt_resp = client.post(
        "/api/accounts",
        json={"platform": "dt_exchange", "label": "dt_note", "auth_mode": "api"},
    )
    assert dt_resp.status_code == 201
    dt_id = dt_resp.json()["account"]["id"]
    client.put(
        f"/api/accounts/{dt_id}/secret",
        json={
            "secret_kind": "api_key",
            "payload": {"publisher_id": "998877", "client_secret": "dt-secret-never-exposed"},
        },
    )
    client.put(
        f"/api/accounts/{dt_id}/secret",
        json={
            "secret_kind": "login_password",
            "payload": {"username": "dt@example.com", "password": "dt-pw-never-exposed"},
        },
    )
    dt_listed = client.get("/api/accounts")
    assert "dt-secret-never-exposed" not in dt_listed.text
    assert "dt-pw-never-exposed" not in dt_listed.text
    dt_item = next(a for a in dt_listed.json()["accounts"] if a["id"] == dt_id)
    assert dt_item["account_identifier"] == "998877"
    assert dt_item["account_identifier_kind"] == "publisher_id"
    client.delete(f"/api/accounts/{dt_id}")

    admob_resp = client.post(
        "/api/accounts",
        json={
            "platform": "admob",
            "label": "admob_note",
            "external_account_id": "pub-1234567890123456",
            "auth_mode": "oauth",
        },
    )
    assert admob_resp.status_code == 201
    admob_id = admob_resp.json()["account"]["id"]
    assert admob_resp.json()["account"]["account_identifier"] == "pub-1234567890123456"
    assert admob_resp.json()["account"]["account_identifier_kind"] == "publisher_id"

    rename_resp = client.post(
        "/api/accounts",
        json={
            "account_id": admob_id,
            "platform": "admob",
            "label": "admob_renamed",
            "external_account_id": "pub-1234567890123456",
            "auth_mode": "oauth",
            "metadata": {"note": "in-place"},
        },
    )
    assert rename_resp.status_code == 201
    assert rename_resp.json()["account"]["id"] == admob_id
    assert rename_resp.json()["account"]["label"] == "admob_renamed"
    assert client.get("/api/accounts").json()["count"] == 2
    client.delete(f"/api/accounts/{admob_id}")

    revealed = client.post(
        f"/api/accounts/{acc_id}/secret/reveal",
        json={"secret_kind": "api_credentials"},
    )
    assert revealed.status_code == 200
    assert revealed.headers.get("cache-control") == "no-store"
    assert revealed.json()["exists"] is True
    assert revealed.json()["payload"] == {"api_key": secret_val}

    sess = client.get("/api/accounts/tools-session")
    assert sess.status_code == 200
    assert sess.json()["session_exists"] is False

    # 3. Category profile binding
    prof_resp = client.post(
        "/api/profiles",
        json={
            "slug": "cat-default",
            "display_name": "Default Profile",
            "category": "regular_game",
            "default_mediation": "max",
            "bindings": {"topon": acc_id},
        },
    )
    assert prof_resp.status_code == 201
    assert prof_resp.json()["profile"]["bindings"]["topon"]["account_label"] == "primary"

    prof_replace_resp = client.post(
        "/api/profiles",
        json={
            "slug": "cat-default",
            "display_name": "Default Profile",
            "category": "regular_game",
            "default_mediation": "max",
            "bindings": {"max": acc_id},
        },
    )
    assert prof_replace_resp.status_code == 201
    replaced_bindings = prof_replace_resp.json()["profile"]["bindings"]
    assert "topon" not in replaced_bindings
    assert replaced_bindings["max"]["account_label"] == "primary"

    # 4. 5-layer Templates + validation + compose + diff
    bad_atom = client.post(
        "/api/templates/atoms",
        json={"atom_key": "bad", "layer": "unknown_layer", "name": "Bad", "spec": {}},
    )
    assert bad_atom.status_code == 422

    assert (
        client.post(
            "/api/templates/atoms",
            json={
                "atom_key": "l2-max-basic",
                "layer": "l2_placement",
                "name": "MAX Basic",
                "platform": "max",
                "spec": {
                    "aggregator": "max",
                    "units": [{"role": "rv_main", "name_template": "{code}_rv", "ad_format": "rewarded"}],
                },
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/templates/atoms",
            json={
                "atom_key": "l3-base",
                "layer": "l3_traffic_group",
                "name": "Base",
                "spec": {"kind": "base", "groups": [{"name": "base-all", "priority": 1, "countries": []}]},
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/templates/atoms",
            json={
                "atom_key": "l3-ext-us",
                "layer": "l3_traffic_group",
                "name": "US Ext",
                "spec": {"kind": "extension", "groups": [{"name": "us-vip", "priority": 0, "countries": ["US"]}]},
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/templates/atoms",
            json={
                "atom_key": "l4-mix",
                "layer": "l4_source_floor",
                "name": "Mix",
                "spec": {
                    "aggregator": "topon",
                    "sources": [
                        {
                            "placement_role": "rv_main",
                            "network_platform": "mintegral",
                            "traffic_group": "US_新用户",
                            "bidding": True,
                            "mix_format": "splash_mix_interstitial",
                            "count": 1,
                        }
                    ],
                },
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/api/templates/bundles",
            json={
                "bundle_key": "demo-bundle",
                "name": "Demo Bundle",
                "category": "regular_game",
                "mediation_platforms": ["max"],
                "atom_refs": {
                    "l2_placement_refs": ["l2-max-basic@1"],
                    "l3_traffic_group_refs": ["l3-base@1", "l3-ext-us@1"],
                    "l4_source_floor_refs": ["l4-mix@1"],
                },
            },
        ).status_code
        == 201
    )
    composed = client.post("/api/templates/bundles/demo-bundle/compose")
    assert composed.status_code == 200
    resolved = composed.json()["resolved"]
    assert [g["name"] for g in resolved["traffic_groups"]] == ["us-vip", "base-all"]
    assert resolved["sources"][0]["mix_format"] == "splash_mix_interstitial"
    assert resolved["sources"][0]["traffic_group"] == "US_新用户"

    diff = client.post("/api/templates/diff", json={"before": {"floor": 1.0}, "after": {"floor": 1.5}})
    assert diff.status_code == 200
    assert diff.json()["diff_count"] == 1

    # 4b. Rename atom key cascades into bundle atom_refs and rejects key collision with 409
    conflict_resp = client.post(
        "/api/templates/atoms",
        json={
            "original_atom_key": "l2-max-basic",
            "original_version": 1,
            "atom_key": "l3-base",
            "version": 1,
            "layer": "l2_placement",
            "name": "Collision",
            "platform": "max",
            "spec": {
                "aggregator": "max",
                "units": [{"role": "rv_main", "name_template": "{code}_rv", "ad_format": "rewarded"}],
            },
        },
    )
    assert conflict_resp.status_code == 409

    rename_atom_resp = client.post(
        "/api/templates/atoms",
        json={
            "original_atom_key": "l2-max-basic",
            "original_version": 1,
            "atom_key": "l2-max-renamed",
            "version": 1,
            "layer": "l2_placement",
            "name": "MAX Basic Renamed",
            "platform": "max",
            "spec": {
                "aggregator": "max",
                "units": [{"role": "rv_main", "name_template": "{code}_rv", "ad_format": "rewarded"}],
            },
        },
    )
    assert rename_atom_resp.status_code == 201
    atom_keys = [a["atom_key"] for a in client.get("/api/templates/atoms").json()["atoms"]]
    assert "l2-max-basic" not in atom_keys
    assert "l2-max-renamed" in atom_keys
    bundle_after = next(
        b for b in client.get("/api/templates/bundles").json()["bundles"] if b["bundle_key"] == "demo-bundle"
    )
    assert bundle_after["atom_refs"]["l2_placement_refs"] == ["l2-max-renamed@1"]

    # 5. Monety endpoints
    ov = client.get("/api/monety/overview?output_mode=public_redacted")
    assert ov.status_code == 200
    assert ov.json()["monitor_count"] == 1
    assert "com.example.demo" not in ov.text

    ch = client.get("/api/monety/changes?output_mode=internal")
    batch_id = ch.json()["batches"][0]["batch_id"]
    assert client.get(f"/api/monety/changes/{batch_id}/items?adx_scope=exclude_adx").json()["count"] == 0
    assert client.get(f"/api/monety/changes/{batch_id}/items?adx_scope=adx_only").json()["count"] == 1

    # 6. Apps ledger + delisted toggle + audit logs
    from aumo.storage.repositories import AppRepo

    AppRepo(app.state.ctx.db).upsert_app(package_name="com.example.demo", app_name="Demo")
    assert client.get("/api/apps").json()["count"] == 1
    bad_cat = client.patch("/api/apps/com.example.demo/category", json={"category": "bad_cat"})
    assert bad_cat.status_code == 422
    ok_cat = client.patch("/api/apps/com.example.demo/category", json={"category": "utility"})
    assert ok_cat.status_code == 200
    assert ok_cat.json()["app"]["category"] == "utility"
    ok_pdf = client.patch("/api/apps/com.example.demo/category", json={"category": "pdf"})
    assert ok_pdf.status_code == 200
    assert ok_pdf.json()["app"]["category"] == "pdf"

    toggled = client.patch("/api/apps/com.example.demo/delisted", json={"is_delisted": True})
    assert toggled.status_code == 200
    assert toggled.json()["app"]["is_delisted"] is True
    assert client.get("/api/apps?include_delisted=false").json()["count"] == 0

    # GP status sync: 2x404 marks delisted, 200 relists, 429 stays unchanged under needs_review
    AppRepo(app.state.ctx.db).upsert_app(package_name="com.example.gone", app_name="Gone")
    AppRepo(app.state.ctx.db).upsert_app(package_name="com.example.rate", app_name="Rate")
    from aumo.api.routes import system as system_route

    orig_probe = system_route._probe_gp_status
    status_map: dict[str, int | str] = {
        "com.example.demo": 200,
        "com.example.gone": 404,
        "com.example.rate": 429,
    }
    system_route._probe_gp_status = lambda pkg, timeout=10.0: status_map[pkg]
    try:
        gp_res = client.post("/api/apps/check-gp-status")
    finally:
        system_route._probe_gp_status = orig_probe
    assert gp_res.status_code == 200
    gp_body = gp_res.json()
    assert gp_body["live"] == 1
    assert gp_body["delisted"] == 1
    assert gp_body["needs_review"] == ["com.example.rate"]
    assert gp_body["updated_delisted"] == ["com.example.gone"]
    assert gp_body["updated_relisted"] == ["com.example.demo"]
    apps_after = {a["package_name"]: a for a in client.get("/api/apps").json()["apps"]}
    assert apps_after["com.example.demo"]["is_delisted"] is False
    assert apps_after["com.example.gone"]["is_delisted"] is True
    assert apps_after["com.example.rate"]["is_delisted"] is False

    logs = client.get("/api/system/audit-logs")
    assert logs.status_code == 200
    assert logs.json()["count"] >= 4
    assert secret_val not in logs.text

    # 7. Unknown /api path returns JSON 404 (not SPA HTML)
    nf = client.get("/api/does-not-exist")
    assert nf.status_code == 404
    assert nf.headers["content-type"].startswith("application/json")

    # 8. Embedded prebuilt SPA check when static/index.html is present
    static_index = Path(__file__).resolve().parent.parent / "src" / "aumo" / "api" / "static" / "index.html"
    if static_index.is_file():
        home = client.get("/")
        assert home.status_code == 200
        assert "text/html" in home.headers["content-type"]
        assert "AutoMonetize" in home.text


def test_optional_bearer_token_protection(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path, api_token="shared-server-token"))
    client = TestClient(app)

    assert client.get("/api/system/health").status_code == 200
    assert client.get("/api/accounts").status_code == 401
    assert client.get("/api/accounts", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/accounts", headers={"Authorization": "Bearer shared-server-token"}).status_code == 200


def test_setup_status_save_config_and_import_examples(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path))
    client = TestClient(app)

    # Fresh DB should prompt initial setup
    st = client.get("/api/system/setup-status")
    assert st.status_code == 200
    body = st.json()
    assert body["needs_initial_setup"] is True
    assert body["ready_for_production"] is False
    assert len(body["steps"]) == 5
    assert body["counts"]["accounts"] == 0
    assert body["write_enabled"] is False
    assert len(body["example_templates"]) >= 1

    # Invalid pangle_l2_mode rejected
    bad_cfg = client.post(
        "/api/system/setup-config",
        json={"instance_name": "demo", "pangle_l2_mode": "invalid"},
    )
    assert bad_cfg.status_code == 422

    # Save non-sensitive config atomically (write_policy stays false!)
    save_res = client.post(
        "/api/system/setup-config",
        json={
            "instance_name": "team-demo",
            "default_regular_game_profile": "regular-game-default",
            "tools_api_base_url": "https://tools-api.example.com",
            "tools_config_base_url": "https://tools-cfg.example.com",
            "tools_verify_base_url": "",
            "feishu_base_url": "https://open.feishu.cn",
            "feishu_demand_tables": {
                "game": {
                    "app_token": "bascnExample",
                    "table_id": "tblExample",
                    "view_id": "vewExample",
                }
            },
            "admob_allow_browser": False,
            "bigo_allow_api_app_create": False,
            "pangle_l2_mode": "browser",
        },
    )
    assert save_res.status_code == 200
    assert save_res.json()["saved"] is True

    st_after = client.get("/api/system/setup-status").json()
    assert st_after["write_enabled"] is False
    assert st_after["editable_config"]["instance_name"] == "team-demo"
    assert st_after["tools_engine"]["configured"] is True
    assert st_after["feishu"]["table_count"] == 1
    assert st_after["editable_config"]["feishu_demand_tables"]["game"]["table_id"] == "tblExample"

    # Idempotently import sanitized example templates
    imp1 = client.post("/api/system/import-example-templates")
    assert imp1.status_code == 200
    imp1_body = imp1.json()
    assert imp1_body["imported_atoms_count"] >= 3
    assert imp1_body["imported_bundles_count"] >= 1
    assert "max-v5-regular-game@1" in imp1_body["imported_bundles"]

    # Re-import is idempotent
    imp2 = client.post("/api/system/import-example-templates")
    assert imp2.status_code == 200
    assert imp2.json()["imported_atoms_count"] == imp1_body["imported_atoms_count"]
    assert client.get("/api/templates/bundles").json()["count"] == imp1_body["imported_bundles_count"]

    # Once account+secret and profile exist, initial setup & production readiness flip true
    acc_id = client.post(
        "/api/accounts",
        json={"platform": "max", "label": "main", "auth_mode": "api"},
    ).json()["account"]["id"]
    client.put(
        f"/api/accounts/{acc_id}/secret",
        json={"secret_kind": "api_key", "payload": {"api_key": "dummy-secret-val"}},
    )
    client.post(
        "/api/profiles",
        json={
            "slug": "regular-game-default",
            "display_name": "Default",
            "category": "regular_game",
            "default_mediation": "max",
            "bindings": {"max": acc_id},
        },
    )
    final_st = client.get("/api/system/setup-status").json()
    assert final_st["needs_initial_setup"] is False
    assert final_st["ready_for_production"] is True
