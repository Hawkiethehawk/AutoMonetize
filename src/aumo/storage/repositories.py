"""Typed CRUD repositories for the 12-table AuMo v2 SQLite schema."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from aumo.core.crypto import SecretEnvelope, SecretsProvider
from aumo.core.errors import NotFoundError
from aumo.storage.db import Database, utc_now_iso

# Keys automatically redacted before inserting into `audit_logs.detail_json`.
_REDACT_KEYS = frozenset(
    {
        "password",
        "secret",
        "token",
        "api_key",
        "sdk_key",
        "report_key",
        "refresh_token",
        "client_secret",
        "app_key",
        "cookie",
        "cookies",
        "authorization",
    }
)


def _sanitize_audit_detail(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(k): ("<REDACTED>" if str(k).lower() in _REDACT_KEYS else _sanitize_audit_detail(v))
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_sanitize_audit_detail(item) for item in value]
    return value


def _secret_aad(account_id: int, secret_kind: str) -> str:
    return f"aumo-v2:account:{account_id}:secret:{secret_kind}"


def _row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return dict(row)


class AccountRepo:
    """Repository for `accounts` and AES-256-GCM encrypted `account_secrets`."""

    def __init__(self, db: Database, secrets: SecretsProvider) -> None:
        self._db = db
        self._secrets = secrets

    def upsert_account(
        self,
        *,
        platform: str,
        label: str,
        role: str = "both",
        external_account_id: str = "",
        auth_mode: str = "api",
        status: str = "active",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        with self._db.transaction() as conn:
            existing = conn.execute(
                "SELECT id, revision FROM accounts WHERE platform = ? AND label = ?;",
                (platform, label),
            ).fetchone()
            if existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO accounts
                        (platform, role, label, external_account_id, auth_mode, status, revision, metadata_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?);
                    """,
                    (platform, role, label, external_account_id, auth_mode, status, meta_json, now, now),
                )
                account_id = int(cur.lastrowid or 0)
            else:
                account_id = int(existing["id"])
                conn.execute(
                    """
                    UPDATE accounts
                    SET role = ?, external_account_id = ?, auth_mode = ?, status = ?,
                        revision = revision + 1, metadata_json = ?, updated_at = ?
                    WHERE id = ?;
                    """,
                    (role, external_account_id, auth_mode, status, meta_json, now, account_id),
                )
            row = conn.execute("SELECT * FROM accounts WHERE id = ?;", (account_id,)).fetchone()
        assert row is not None
        return _row_to_dict(row) or {}

    def get_account(self, account_id: int) -> dict[str, Any]:
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM accounts WHERE id = ?;", (account_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Account {account_id} not found")
        return _row_to_dict(row) or {}

    def get_by_platform_label(self, platform: str, label: str) -> dict[str, Any] | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM accounts WHERE platform = ? AND label = ?;",
                (platform, label),
            ).fetchone()
        return _row_to_dict(row)

    def list_accounts(self, *, platform: str | None = None) -> list[dict[str, Any]]:
        with self._db.connect() as conn:
            if platform:
                rows = conn.execute(
                    "SELECT * FROM accounts WHERE platform = ? ORDER BY platform, label;",
                    (platform,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM accounts ORDER BY platform, label;").fetchall()
            secret_rows = conn.execute(
                "SELECT account_id, secret_kind, key_version, revision, updated_at FROM account_secrets;"
            ).fetchall()
        secrets_by_account: dict[int, list[dict[str, Any]]] = {}
        for srow in secret_rows:
            aid = int(srow["account_id"])
            secrets_by_account.setdefault(aid, []).append(
                {
                    "secret_kind": str(srow["secret_kind"]),
                    "key_version": int(srow["key_version"]),
                    "revision": int(srow["revision"]),
                    "updated_at": str(srow["updated_at"]),
                }
            )
        results: list[dict[str, Any]] = []
        for row in rows:
            item = _row_to_dict(row) or {}
            item["metadata"] = json.loads(item.pop("metadata_json", "{}") or "{}")
            item["secrets"] = secrets_by_account.get(int(item["id"]), [])
            results.append(item)
        return results

    @staticmethod
    def list_accounts_metadata(db: Database, *, platform: str | None = None) -> list[dict[str, Any]]:
        """List accounts and stored secret metadata WITHOUT decrypting secrets."""
        with db.connect() as conn:
            if platform:
                rows = conn.execute(
                    "SELECT * FROM accounts WHERE platform = ? ORDER BY platform, label;",
                    (platform,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM accounts ORDER BY platform, label;").fetchall()
            secret_rows = conn.execute(
                "SELECT account_id, secret_kind, key_version, revision, updated_at FROM account_secrets;"
            ).fetchall()
        secrets_by_account: dict[int, list[dict[str, Any]]] = {}
        for srow in secret_rows:
            aid = int(srow["account_id"])
            secrets_by_account.setdefault(aid, []).append(
                {
                    "secret_kind": str(srow["secret_kind"]),
                    "key_version": int(srow["key_version"]),
                    "revision": int(srow["revision"]),
                    "updated_at": str(srow["updated_at"]),
                }
            )
        results: list[dict[str, Any]] = []
        for row in rows:
            item = _row_to_dict(row) or {}
            item["metadata"] = json.loads(item.pop("metadata_json", "{}") or "{}")
            item["secrets"] = secrets_by_account.get(int(item["id"]), [])
            results.append(item)
        return results

    def delete_account(self, account_id: int) -> bool:
        """Delete an account row (cascades secrets & profile bindings). Returns True if deleted."""
        with self._db.transaction() as conn:
            cur = conn.execute("DELETE FROM accounts WHERE id = ?;", (account_id,))
        return cur.rowcount > 0

    def put_secret(self, account_id: int, secret_kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        aad = _secret_aad(account_id, secret_kind)
        env = self._secrets.encrypt_json(payload, aad=aad)
        now = utc_now_iso()
        with self._db.transaction() as conn:
            existing = conn.execute(
                "SELECT id FROM account_secrets WHERE account_id = ? AND secret_kind = ?;",
                (account_id, secret_kind),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO account_secrets (account_id, secret_kind, key_version, revision, envelope_json, updated_at)
                    VALUES (?, ?, ?, 1, ?, ?);
                    """,
                    (account_id, secret_kind, env.key_version, env.to_json(), now),
                )
                rev = 1
            else:
                conn.execute(
                    """
                    UPDATE account_secrets
                    SET key_version = ?, revision = revision + 1, envelope_json = ?, updated_at = ?
                    WHERE account_id = ? AND secret_kind = ?;
                    """,
                    (env.key_version, env.to_json(), now, account_id, secret_kind),
                )
                row = conn.execute(
                    "SELECT revision FROM account_secrets WHERE account_id = ? AND secret_kind = ?;",
                    (account_id, secret_kind),
                ).fetchone()
                rev = int(row["revision"]) if row else 1
        return {
            "account_id": account_id,
            "secret_kind": secret_kind,
            "key_version": env.key_version,
            "revision": rev,
            "updated_at": now,
        }

    def get_secret(self, account_id: int, secret_kind: str) -> dict[str, Any] | None:
        with self._db.connect() as conn:
            row = conn.execute(
                "SELECT envelope_json FROM account_secrets WHERE account_id = ? AND secret_kind = ?;",
                (account_id, secret_kind),
            ).fetchone()
        if row is None:
            return None
        env = SecretEnvelope.from_json(str(row["envelope_json"]))
        return self._secrets.decrypt_json(env, expected_aad=_secret_aad(account_id, secret_kind))

    def export_all_with_secrets(self) -> dict[str, Any]:
        """Export accounts and decrypted secret payloads strictly in-memory for bundle encryption."""
        accounts = self.list_accounts()
        items: list[dict[str, Any]] = []
        for acc in accounts:
            aid = int(acc["id"])
            secret_map: dict[str, dict[str, Any]] = {}
            for s in acc["secrets"]:
                kind = s["secret_kind"]
                val = self.get_secret(aid, kind)
                if val is not None:
                    secret_map[kind] = val
            items.append(
                {
                    "platform": acc["platform"],
                    "role": acc["role"],
                    "label": acc["label"],
                    "external_account_id": acc["external_account_id"],
                    "auth_mode": acc["auth_mode"],
                    "status": acc["status"],
                    "metadata": acc["metadata"],
                    "secrets": secret_map,
                }
            )
        return {"schema_version": 1, "accounts": items}

    def import_all_with_secrets(self, data: dict[str, Any]) -> dict[str, int]:
        """Import decrypted account bundle payload, re-encrypting under the active master key."""
        imported_accounts = 0
        imported_secrets = 0
        for item in data.get("accounts", []):
            acc = self.upsert_account(
                platform=str(item["platform"]),
                label=str(item["label"]),
                role=str(item.get("role", "both")),
                external_account_id=str(item.get("external_account_id", "")),
                auth_mode=str(item.get("auth_mode", "api")),
                status=str(item.get("status", "active")),
                metadata=dict(item.get("metadata") or {}),
            )
            imported_accounts += 1
            for kind, payload in (item.get("secrets") or {}).items():
                if isinstance(payload, dict):
                    self.put_secret(int(acc["id"]), str(kind), payload)
                    imported_secrets += 1
        return {"accounts": imported_accounts, "secrets": imported_secrets}


class ProfileRepo:
    """Repository for `account_profiles` and `account_profile_bindings`."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def upsert_profile(
        self,
        *,
        slug: str,
        display_name: str,
        category: str,
        default_mediation: str,
        description: str = "",
        is_default: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        with self._db.transaction() as conn:
            existing = conn.execute("SELECT id FROM account_profiles WHERE slug = ?;", (slug,)).fetchone()
            if existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO account_profiles
                        (slug, display_name, category, default_mediation, description, is_default, metadata_json, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    (slug, display_name, category, default_mediation, description, int(is_default), meta_json, now, now),
                )
                pid = int(cur.lastrowid or 0)
            else:
                pid = int(existing["id"])
                conn.execute(
                    """
                    UPDATE account_profiles
                    SET display_name = ?, category = ?, default_mediation = ?, description = ?,
                        is_default = ?, metadata_json = ?, updated_at = ?
                    WHERE id = ?;
                    """,
                    (display_name, category, default_mediation, description, int(is_default), meta_json, now, pid),
                )
            row = conn.execute("SELECT * FROM account_profiles WHERE id = ?;", (pid,)).fetchone()
        return _row_to_dict(row) or {}

    def bind_platform(
        self,
        profile_id: int,
        platform: str,
        account_id: int,
        *,
        priority: int = 0,
        options: dict[str, Any] | None = None,
    ) -> None:
        opts_json = json.dumps(options or {}, ensure_ascii=False)
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO account_profile_bindings (profile_id, platform, account_id, priority, options_json)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (profile_id, platform) DO UPDATE SET
                    account_id = excluded.account_id,
                    priority = excluded.priority,
                    options_json = excluded.options_json;
                """,
                (profile_id, platform, account_id, priority, opts_json),
            )

    def list_profiles(self, *, category: str | None = None) -> list[dict[str, Any]]:
        with self._db.connect() as conn:
            if category:
                prows = conn.execute(
                    "SELECT * FROM account_profiles WHERE category = ? ORDER BY slug;",
                    (category,),
                ).fetchall()
            else:
                prows = conn.execute("SELECT * FROM account_profiles ORDER BY category, slug;").fetchall()
            brows = conn.execute(
                """
                SELECT b.profile_id, b.platform, b.account_id, b.priority, b.options_json, a.label AS account_label
                FROM account_profile_bindings b
                JOIN accounts a ON a.id = b.account_id
                ORDER BY b.priority, b.platform;
                """
            ).fetchall()
        bindings_by_pid: dict[int, dict[str, dict[str, Any]]] = {}
        for br in brows:
            pid = int(br["profile_id"])
            bindings_by_pid.setdefault(pid, {})[str(br["platform"])] = {
                "account_id": int(br["account_id"]),
                "account_label": str(br["account_label"]),
                "priority": int(br["priority"]),
                "options": json.loads(str(br["options_json"] or "{}")),
            }
        results: list[dict[str, Any]] = []
        for pr in prows:
            item = _row_to_dict(pr) or {}
            item["is_default"] = bool(item["is_default"])
            item["metadata"] = json.loads(item.pop("metadata_json", "{}") or "{}")
            item["bindings"] = bindings_by_pid.get(int(item["id"]), {})
            results.append(item)
        return results

    def get_profile(self, slug: str) -> dict[str, Any] | None:
        """Fetch a single profile with its resolved platform bindings."""
        for item in self.list_profiles():
            if item["slug"] == slug:
                return item
        return None

    def delete_profile(self, slug: str) -> bool:
        """Delete a profile by slug (cascades bindings)."""
        with self._db.transaction() as conn:
            cur = conn.execute("DELETE FROM account_profiles WHERE slug = ?;", (slug,))
        return cur.rowcount > 0

    def unbind_platform(self, profile_id: int, platform: str) -> bool:
        """Remove a single platform binding from a profile."""
        with self._db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM account_profile_bindings WHERE profile_id = ? AND platform = ?;",
                (profile_id, platform),
            )
        return cur.rowcount > 0


class AppRepo:
    """Repository for `apps` ledger (auto-upsert enabled to eliminate unregistered deadlocks)."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def upsert_app(
        self,
        *,
        package_name: str,
        product_id: str = "",
        internal_code: str = "",
        app_name: str = "",
        category: str = "",
        store_url: str = "",
        domain: str = "",
        icon_url: str = "",
        is_delisted: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO apps
                    (package_name, product_id, internal_code, app_name, category, store_url, domain, icon_url, is_delisted, metadata_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (package_name) DO UPDATE SET
                    product_id = CASE WHEN excluded.product_id != '' THEN excluded.product_id ELSE apps.product_id END,
                    internal_code = CASE WHEN excluded.internal_code != '' THEN excluded.internal_code ELSE apps.internal_code END,
                    app_name = CASE WHEN excluded.app_name != '' THEN excluded.app_name ELSE apps.app_name END,
                    category = CASE WHEN excluded.category != '' THEN excluded.category ELSE apps.category END,
                    store_url = CASE WHEN excluded.store_url != '' THEN excluded.store_url ELSE apps.store_url END,
                    domain = CASE WHEN excluded.domain != '' THEN excluded.domain ELSE apps.domain END,
                    icon_url = CASE WHEN excluded.icon_url != '' THEN excluded.icon_url ELSE apps.icon_url END,
                    is_delisted = excluded.is_delisted,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at;
                """,
                (
                    package_name,
                    product_id,
                    internal_code,
                    app_name,
                    category,
                    store_url,
                    domain,
                    icon_url,
                    int(is_delisted),
                    meta_json,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM apps WHERE package_name = ?;", (package_name,)).fetchone()
        return _row_to_dict(row) or {}

    def get_by_package(self, package_name: str) -> dict[str, Any] | None:
        with self._db.connect() as conn:
            row = conn.execute("SELECT * FROM apps WHERE package_name = ?;", (package_name,)).fetchone()
        return _row_to_dict(row)

    def list_apps(self) -> list[dict[str, Any]]:
        with self._db.connect() as conn:
            rows = conn.execute("SELECT * FROM apps ORDER BY product_id, package_name;").fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = _row_to_dict(row) or {}
            item["is_delisted"] = bool(item["is_delisted"])
            item["metadata"] = json.loads(item.pop("metadata_json", "{}") or "{}")
            out.append(item)
        return out

    def set_delisted(self, package_name: str, is_delisted: bool) -> dict[str, Any] | None:
        """Toggle `is_delisted` flag without overwriting other metadata."""
        now = utc_now_iso()
        with self._db.transaction() as conn:
            cur = conn.execute(
                "UPDATE apps SET is_delisted = ?, updated_at = ? WHERE package_name = ?;",
                (int(is_delisted), now, package_name),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM apps WHERE package_name = ?;", (package_name,)).fetchone()
        item = _row_to_dict(row)
        if item is None:
            return None
        item["is_delisted"] = bool(item["is_delisted"])
        item["metadata"] = json.loads(item.pop("metadata_json", "{}") or "{}")
        return item


class AssetRepo:
    """Repository for normalized L1/L2/L3 `app_platform_assets`."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def upsert_asset(
        self,
        *,
        app_id: int,
        platform: str,
        asset_layer: str,
        external_id: str,
        account_id: int | None = None,
        asset_role: str = "",
        external_secondary_id: str = "",
        ad_format: str = "",
        mix_format: str = "none",
        status: str = "active",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        payload_json = json.dumps(payload or {}, ensure_ascii=False)
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO app_platform_assets
                    (app_id, account_id, platform, asset_layer, asset_role, external_id, external_secondary_id, ad_format, mix_format, status, payload_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (app_id, platform, asset_layer, external_id, asset_role) DO UPDATE SET
                    account_id = COALESCE(excluded.account_id, app_platform_assets.account_id),
                    external_secondary_id = excluded.external_secondary_id,
                    ad_format = excluded.ad_format,
                    mix_format = excluded.mix_format,
                    status = excluded.status,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at;
                """,
                (
                    app_id,
                    account_id,
                    platform,
                    asset_layer,
                    asset_role,
                    external_id,
                    external_secondary_id,
                    ad_format,
                    mix_format,
                    status,
                    payload_json,
                    now,
                    now,
                ),
            )
            row = conn.execute(
                """
                SELECT * FROM app_platform_assets
                WHERE app_id = ? AND platform = ? AND asset_layer = ? AND external_id = ? AND asset_role = ?;
                """,
                (app_id, platform, asset_layer, external_id, asset_role),
            ).fetchone()
        return _row_to_dict(row) or {}

    def list_for_app(self, app_id: int, *, asset_layer: str | None = None) -> list[dict[str, Any]]:
        with self._db.connect() as conn:
            if asset_layer:
                rows = conn.execute(
                    "SELECT * FROM app_platform_assets WHERE app_id = ? AND asset_layer = ? ORDER BY platform, asset_role;",
                    (app_id, asset_layer),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM app_platform_assets WHERE app_id = ? ORDER BY asset_layer, platform, asset_role;",
                    (app_id,),
                ).fetchall()
        return [_row_to_dict(r) or {} for r in rows]


class TemplateRepo:
    """Repository for versioned 5-layer `template_atoms` and `template_bundles`."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def save_atom(
        self,
        *,
        atom_key: str,
        layer: str,
        name: str,
        spec: dict[str, Any],
        platform: str = "",
        version: int = 1,
        is_active: bool = True,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        spec_json = json.dumps(spec, ensure_ascii=False)
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO template_atoms (atom_key, layer, version, name, platform, spec_json, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (atom_key, version) DO UPDATE SET
                    layer = excluded.layer,
                    name = excluded.name,
                    platform = excluded.platform,
                    spec_json = excluded.spec_json,
                    is_active = excluded.is_active,
                    updated_at = excluded.updated_at;
                """,
                (atom_key, layer, version, name, platform, spec_json, int(is_active), now, now),
            )
            row = conn.execute(
                "SELECT * FROM template_atoms WHERE atom_key = ? AND version = ?;",
                (atom_key, version),
            ).fetchone()
        return _row_to_dict(row) or {}

    def save_bundle(
        self,
        *,
        bundle_key: str,
        name: str,
        atom_refs: dict[str, Any],
        mediation_platforms: list[str],
        category: str = "",
        version: int = 1,
        is_active: bool = True,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO template_bundles
                    (bundle_key, version, name, category, mediation_platforms_json, atom_refs_json, is_active, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (bundle_key, version) DO UPDATE SET
                    name = excluded.name,
                    category = excluded.category,
                    mediation_platforms_json = excluded.mediation_platforms_json,
                    atom_refs_json = excluded.atom_refs_json,
                    is_active = excluded.is_active,
                    updated_at = excluded.updated_at;
                """,
                (
                    bundle_key,
                    version,
                    name,
                    category,
                    json.dumps(mediation_platforms),
                    json.dumps(atom_refs, ensure_ascii=False),
                    int(is_active),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM template_bundles WHERE bundle_key = ? AND version = ?;",
                (bundle_key, version),
            ).fetchone()
        return _row_to_dict(row) or {}

    def list_atoms(self, *, layer: str | None = None) -> list[dict[str, Any]]:
        with self._db.connect() as conn:
            if layer:
                rows = conn.execute(
                    "SELECT * FROM template_atoms WHERE layer = ? ORDER BY atom_key, version DESC;",
                    (layer,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM template_atoms ORDER BY layer, atom_key, version DESC;"
                ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = _row_to_dict(r) or {}
            item["spec"] = json.loads(item.pop("spec_json", "{}") or "{}")
            item["is_active"] = bool(item["is_active"])
            out.append(item)
        return out

    def get_atom(self, atom_key: str, *, version: int | None = None) -> dict[str, Any] | None:
        """Fetch an atom by key and optional version (defaults to latest version)."""
        with self._db.connect() as conn:
            if version is None:
                row = conn.execute(
                    "SELECT * FROM template_atoms WHERE atom_key = ? ORDER BY version DESC LIMIT 1;",
                    (atom_key,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM template_atoms WHERE atom_key = ? AND version = ?;",
                    (atom_key, version),
                ).fetchone()
        item = _row_to_dict(row)
        if item is None:
            return None
        item["spec"] = json.loads(item.pop("spec_json", "{}") or "{}")
        item["is_active"] = bool(item["is_active"])
        return item

    def delete_atom(self, atom_key: str, version: int) -> bool:
        """Delete a specific atom version."""
        with self._db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM template_atoms WHERE atom_key = ? AND version = ?;",
                (atom_key, version),
            )
        return cur.rowcount > 0

    def list_bundles(self) -> list[dict[str, Any]]:
        """List all template bundles with parsed mediation platforms and atom refs."""
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM template_bundles ORDER BY bundle_key, version DESC;"
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = _row_to_dict(r) or {}
            item["mediation_platforms"] = json.loads(item.pop("mediation_platforms_json", "[]") or "[]")
            item["atom_refs"] = json.loads(item.pop("atom_refs_json", "{}") or "{}")
            item["is_active"] = bool(item["is_active"])
            out.append(item)
        return out

    def get_bundle(self, bundle_key: str, *, version: int | None = None) -> dict[str, Any] | None:
        """Fetch a single bundle by key and optional version (defaults to latest)."""
        with self._db.connect() as conn:
            if version is None:
                row = conn.execute(
                    "SELECT * FROM template_bundles WHERE bundle_key = ? ORDER BY version DESC LIMIT 1;",
                    (bundle_key,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM template_bundles WHERE bundle_key = ? AND version = ?;",
                    (bundle_key, version),
                ).fetchone()
        item = _row_to_dict(row)
        if item is None:
            return None
        item["mediation_platforms"] = json.loads(item.pop("mediation_platforms_json", "[]") or "[]")
        item["atom_refs"] = json.loads(item.pop("atom_refs_json", "{}") or "{}")
        item["is_active"] = bool(item["is_active"])
        return item

    def delete_bundle(self, bundle_key: str, version: int) -> bool:
        """Delete a specific bundle version."""
        with self._db.transaction() as conn:
            cur = conn.execute(
                "DELETE FROM template_bundles WHERE bundle_key = ? AND version = ?;",
                (bundle_key, version),
            )
        return cur.rowcount > 0


class RunRepo:
    """Repository for `runs`, `run_steps`, and `tools_configs`."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def create_run(
        self,
        *,
        plan_id: str,
        mode: str,
        request: dict[str, Any],
        status: str = "planned",
    ) -> dict[str, Any]:
        now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO runs (plan_id, mode, status, request_json, summary_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, '{}', ?, ?);
                """,
                (plan_id, mode, status, json.dumps(request, ensure_ascii=False), now, now),
            )
            row = conn.execute("SELECT * FROM runs WHERE plan_id = ?;", (plan_id,)).fetchone()
        return _row_to_dict(row) or {}

    def upsert_step(
        self,
        *,
        plan_id: str,
        app_package: str,
        layer: str,
        platform: str,
        unit_key: str = "",
        status: str = "pending",
        request_fingerprint: str = "",
        blocker_kind: str = "",
        blocker_detail: dict[str, Any] | None = None,
        receipt: dict[str, Any] | None = None,
    ) -> None:
        now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO run_steps
                    (plan_id, app_package, layer, platform, unit_key, status, request_fingerprint, blocker_kind, blocker_detail_json, receipt_json, attempt_count, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT (plan_id, app_package, layer, platform, unit_key) DO UPDATE SET
                    status = excluded.status,
                    request_fingerprint = excluded.request_fingerprint,
                    blocker_kind = excluded.blocker_kind,
                    blocker_detail_json = excluded.blocker_detail_json,
                    receipt_json = excluded.receipt_json,
                    attempt_count = run_steps.attempt_count + 1,
                    updated_at = excluded.updated_at;
                """,
                (
                    plan_id,
                    app_package,
                    layer,
                    platform,
                    unit_key,
                    status,
                    request_fingerprint,
                    blocker_kind,
                    json.dumps(blocker_detail or {}, ensure_ascii=False),
                    json.dumps(receipt or {}, ensure_ascii=False),
                    now,
                    now,
                ),
            )

    def list_steps(self, plan_id: str) -> list[dict[str, Any]]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM run_steps WHERE plan_id = ? ORDER BY layer, app_package, platform, unit_key;",
                (plan_id,),
            ).fetchall()
        return [_row_to_dict(r) or {} for r in rows]


class AuditRepo:
    """Append-only redacted audit log repository."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def record(
        self,
        *,
        action: str,
        target_type: str,
        status: str,
        target_id: str = "",
        actor: str = "system",
        detail: dict[str, Any] | None = None,
    ) -> None:
        safe_detail = _sanitize_audit_detail(detail or {})
        now = utc_now_iso()
        with self._db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (actor, action, target_type, target_id, status, detail_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?);
                """,
                (actor, action, target_type, target_id, status, json.dumps(safe_detail, ensure_ascii=False), now),
            )

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?;",
                (limit,),
            ).fetchall()
        return [_row_to_dict(r) or {} for r in rows]
