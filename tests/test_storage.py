"""Tests for the clean-room 12-table SQLite schema and repositories."""

from __future__ import annotations

import os
from pathlib import Path

from aumo.core.crypto import SecretsProvider, StaticMasterKeyProvider
from aumo.storage.db import Database
from aumo.storage.repositories import (
    AccountRepo,
    AppRepo,
    AssetRepo,
    AuditRepo,
    ProfileRepo,
    RunRepo,
    TemplateRepo,
)
from aumo.storage.schema import TABLE_NAMES


def _make_db(tmp_path: Path) -> tuple[Database, SecretsProvider]:
    db = Database(tmp_path / "aumo.db")
    db.ensure_initialized()
    secrets = SecretsProvider(StaticMasterKeyProvider({1: os.urandom(32)}))
    return db, secrets


def test_exactly_12_tables_created(tmp_path: Path) -> None:
    db, _ = _make_db(tmp_path)
    tables = db.list_tables()
    assert len(tables) == 12
    assert set(tables) == set(TABLE_NAMES)


def test_accounts_secrets_and_multi_entity_profiles(tmp_path: Path) -> None:
    db, secrets = _make_db(tmp_path)
    acc_repo = AccountRepo(db, secrets)
    prof_repo = ProfileRepo(db)

    a_max = acc_repo.upsert_account(platform="max", label="team-a-max", role="aggregator")
    a_mtg = acc_repo.upsert_account(platform="mintegral", label="team-b-mtg", role="network")
    acc_repo.put_secret(int(a_max["id"]), "api_key", {"api_key": "k-max-secret"})
    acc_repo.put_secret(int(a_max["id"]), "sdk_key", {"sdk_key": "s-max-sdk"})

    # Plain listing must not expose secrets.
    listed = acc_repo.list_accounts()
    assert len(listed) == 2
    assert "k-max-secret" not in str(listed)

    # Decrypted read works.
    assert acc_repo.get_secret(int(a_max["id"]), "api_key") == {"api_key": "k-max-secret"}

    prof = prof_repo.upsert_profile(
        slug="regular-game-alpha",
        display_name="Regular Games A",
        category="regular_game",
        default_mediation="max",
        is_default=True,
    )
    prof_repo.bind_platform(int(prof["id"]), "max", int(a_max["id"]))
    prof_repo.bind_platform(int(prof["id"]), "mintegral", int(a_mtg["id"]))

    profiles = prof_repo.list_profiles(category="regular_game")
    assert len(profiles) == 1
    assert profiles[0]["bindings"]["max"]["account_label"] == "team-a-max"
    assert profiles[0]["bindings"]["mintegral"]["account_label"] == "team-b-mtg"


def test_apps_assets_templates_runs_and_audit_redaction(tmp_path: Path) -> None:
    db, _ = _make_db(tmp_path)
    app_repo = AppRepo(db)
    asset_repo = AssetRepo(db)
    tpl_repo = TemplateRepo(db)
    run_repo = RunRepo(db)
    audit_repo = AuditRepo(db)

    app = app_repo.upsert_app(
        package_name="com.example.puzzle",
        product_id="90001",
        internal_code="reg-game-001",
        app_name="Example Puzzle",
    )
    # Upsert preserves non-empty product_id when omitted.
    app2 = app_repo.upsert_app(package_name="com.example.puzzle", domain="example.com")
    assert app2["product_id"] == "90001"
    assert app2["domain"] == "example.com"

    asset_repo.upsert_asset(
        app_id=int(app["id"]),
        platform="mintegral",
        asset_layer="l3_source",
        external_id="unit-1",
        mix_format="splash_mix_interstitial",
    )
    assets = asset_repo.list_for_app(int(app["id"]), asset_layer="l3_source")
    assert len(assets) == 1
    assert assets[0]["mix_format"] == "splash_mix_interstitial"

    tpl_repo.save_atom(
        atom_key="group-base-9",
        layer="l3_traffic_group",
        name="Base 9 Groups",
        spec={"groups": ["US", "KR", "JP", "T1", "T2", "T3"]},
    )
    tpl_repo.save_bundle(
        bundle_key="bundle-max-standard",
        name="MAX Standard",
        atom_refs={"l3_traffic_group": ["group-base-9@1"]},
        mediation_platforms=["max"],
    )
    assert len(tpl_repo.list_atoms(layer="l3_traffic_group")) == 1

    run_repo.create_run(plan_id="plan-1", mode="create", request={"apps": ["com.example.puzzle"]})
    run_repo.upsert_step(
        plan_id="plan-1",
        app_package="com.example.puzzle",
        layer="l2",
        platform="max",
        unit_key="int_old",
        status="ok",
    )
    assert len(run_repo.list_steps("plan-1")) == 1

    audit_repo.record(
        action="test_op",
        target_type="account",
        status="ok",
        detail={"password": "leak-me", "nested": {"api_key": "also-leak"}},
    )
    logs = audit_repo.recent(5)
    assert "leak-me" not in logs[0]["detail_json"]
    assert "also-leak" not in logs[0]["detail_json"]
