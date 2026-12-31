"""Tests for offline read-only legacy migrator using synthetic fixtures."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from aumo.core.crypto import SecretsProvider, StaticMasterKeyProvider
from aumo.storage.db import Database
from aumo.storage.migrate_legacy import LegacyMigrator
from aumo.storage.repositories import AccountRepo, AppRepo, AssetRepo, TemplateRepo


class _FakeDecryptor:
    """Reversible fake decryptor for deterministic non-DPAPI unit tests."""

    def unprotect(self, blob: bytes, context: str | None) -> bytes:
        assert blob.startswith(b"FAKE:")
        return blob[5:]


def _build_synthetic_legacy(root: Path) -> tuple[Path, Path, Path]:
    legacy_root = root / "legacy"
    db_path = legacy_root / "backend" / "adops.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE accounts (
            id INTEGER PRIMARY KEY, platform TEXT, account_key TEXT, label TEXT,
            enabled INTEGER, revision INTEGER, credentials BLOB, last_check TEXT,
            checked_at TEXT, created_at TEXT, login_username TEXT, login_method TEXT,
            login_status TEXT, session BLOB, session_saved_at TEXT, session_generation INTEGER,
            platform_identity TEXT, login_verified_at TEXT, deleted_at TEXT,
            connection_preference TEXT, browser_fallback INTEGER,
            metadata_revision INTEGER, credential_revision INTEGER, identity_revision INTEGER
        );
        CREATE TABLE management_api_credentials (account_id INTEGER, ciphertext BLOB);
        CREATE TABLE max_api_credentials (account_id INTEGER, ciphertext BLOB, sdk_key_ciphertext BLOB, report_key_ciphertext BLOB);
        CREATE TABLE apps (id INTEGER PRIMARY KEY, payload TEXT);
        CREATE TABLE creation_records (id INTEGER PRIMARY KEY, package_name TEXT);
        CREATE TABLE max_mediation_units (
            id INTEGER PRIMARY KEY, plan_id TEXT, package_name TEXT, product_id TEXT,
            max_account_name TEXT, display_name TEXT, ad_format TEXT, ad_unit_id TEXT,
            template_unit_name TEXT, template_unit_id TEXT, max_sdk_key TEXT,
            enabled_verified INTEGER, source TEXT, created_at TEXT, updated_at TEXT
        );
        CREATE TABLE tools_import_records (id INTEGER PRIMARY KEY, package_name TEXT);
        CREATE TABLE aggregation_presets (id TEXT, name TEXT, revision INTEGER, configuration TEXT);
        CREATE TABLE traffic_group_template (id INTEGER, revision INTEGER, configuration TEXT);
        CREATE TABLE admob_waterfall_presets (id TEXT, name TEXT, revision INTEGER, configuration TEXT);
        """
    )
    conn.execute(
        "INSERT INTO accounts (id, platform, account_key, label, enabled, connection_preference, browser_fallback, deleted_at) VALUES (1, 'max', 'max-a', 'team-a-max', 1, 'api', 0, NULL);"
    )
    conn.execute(
        "INSERT INTO max_api_credentials VALUES (1, ?, ?, NULL);",
        (b"FAKE:" + json.dumps({"api_key": "mkey-xyz"}).encode("utf-8"), b"FAKE:sdk-abc"),
    )
    conn.execute(
        "INSERT INTO apps VALUES (1, ?);",
        (json.dumps({"package_name": "com.example.synth", "product_id": "91001", "internal_code": "reg-001", "topon_app_id": "h123", "topon_app_key": "tk1"}),),
    )
    conn.execute("INSERT INTO creation_records VALUES (1, 'com.example.synth');")
    conn.execute(
        "INSERT INTO max_mediation_units VALUES (1, 'p1', 'com.example.synth', '91001', 'team-a-max', 'int_old', 'INTER', 'unit-001', '', '', '', 1, 'api', '', '');"
    )
    conn.execute("INSERT INTO aggregation_presets VALUES ('pre1', 'DemoPreset', 2, '{\"placements\":[]}');")
    conn.execute("INSERT INTO traffic_group_template VALUES (1, 1, '{\"tiers\":[]}');")
    conn.execute("INSERT INTO admob_waterfall_presets VALUES ('wf1', 'WF10', 1, '{\"floors\":[60]}');")
    conn.commit()
    conn.close()

    # Synthetic TopOn CliXML dir
    topon_dir = root / "topon_private"
    topon_dir.mkdir(parents=True, exist_ok=True)
    pw_hex = (b"FAKE:" + "topon-pass-1".encode("utf-16-le")).hex()
    clixml_path = topon_dir / "demo.clixml"
    clixml_path.write_text(
        f'<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
        f'<Obj RefId="0"><Props><S N="UserName">ops@example.com</S><SS N="Password">{pw_hex}</SS></Props></Obj></Objs>',
        encoding="utf-8",
    )
    (topon_dir / "topon-accounts.json").write_text(
        json.dumps({"schema_version": 1, "accounts": [{"id": "tp-1", "note": "team-a-topon", "credential_file": "demo.clixml"}]}),
        encoding="utf-8",
    )

    # Synthetic AdMob OAuth key dir
    admob_dir = root / "admob_keys" / "team-a-admob"
    admob_dir.mkdir(parents=True, exist_ok=True)
    (admob_dir / "refresh_token.txt").write_text("rt-secret-999", encoding="utf-8")
    (admob_dir / "client_secret_test.json").write_text(json.dumps({"installed": {"client_id": "cid"}}), encoding="utf-8")

    return legacy_root, topon_dir, root / "admob_keys"


def test_migrate_legacy_dry_run_and_apply_without_mutating_source(tmp_path: Path) -> None:
    legacy_root, topon_dir, admob_dir = _build_synthetic_legacy(tmp_path)
    legacy_db_path = legacy_root / "backend" / "adops.db"
    before_bytes = legacy_db_path.read_bytes()

    target_db = Database(tmp_path / "new" / "aumo.db")
    secrets = SecretsProvider(StaticMasterKeyProvider({1: os.urandom(32)}))
    acc_repo = AccountRepo(target_db, secrets)
    migrator = LegacyMigrator(target_db=target_db, account_repo=acc_repo, decryptor=_FakeDecryptor())

    # Dry-run
    dry = migrator.run(legacy_root=legacy_root, admob_root=admob_dir, topon_private_dir=topon_dir, dry_run=True)
    assert dry.dry_run is True
    assert dry.accounts_found == 1
    assert dry.topon_portal_accounts_found == 1
    assert dry.admob_oauth_dirs_found == 1
    assert dry.apps_found == 1
    assert dry.max_units_count == 1
    assert "mkey-xyz" not in json.dumps(dry.to_dict())
    assert not target_db.db_path.exists()

    # Apply
    applied = migrator.run(legacy_root=legacy_root, admob_root=admob_dir, topon_private_dir=topon_dir, dry_run=False)
    assert applied.accounts_migrated == 1
    assert applied.apps_migrated == 1
    assert applied.max_units_migrated == 1
    assert applied.templates_migrated == 3
    assert applied.secrets_migrated == 4

    # Source legacy DB untouched byte-for-byte.
    assert legacy_db_path.read_bytes() == before_bytes

    # Verify new DB stores encrypted envelopes, never plaintext.
    new_db_bytes = target_db.db_path.read_bytes()
    assert b"mkey-xyz" not in new_db_bytes
    assert b"rt-secret-999" not in new_db_bytes
    assert b"topon-pass-1" not in new_db_bytes

    # Verify decrypted retrieval works.
    max_acc = acc_repo.get_by_platform_label("max", "team-a-max")
    assert max_acc is not None
    assert acc_repo.get_secret(int(max_acc["id"]), "api_key") == {"api_key": "mkey-xyz"}
    assert AppRepo(target_db).get_by_package("com.example.synth") is not None
    assert len(AssetRepo(target_db).list_for_app(1)) == 2  # l1_app topon + l2_unit max
    assert len(TemplateRepo(target_db).list_atoms()) == 3
