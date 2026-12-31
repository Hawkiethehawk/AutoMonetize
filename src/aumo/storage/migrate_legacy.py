"""Offline read-only legacy migrator (D3).

Reads legacy SQLite (`?mode=ro` URI), optional portal CliXML directory, and
optional AdMob OAuth key directory strictly READ-ONLY. Decrypts Windows DPAPI
and PowerShell CliXML strictly in-memory via an injectable `LegacyDecryptor`
protocol, and re-encrypts secrets into AuMo v2's AES-256-GCM 12-table database.

Zero personal paths are hardcoded; callers pass paths explicitly.
Zero plaintext secrets are ever written to disk or emitted in reports.
"""

from __future__ import annotations

import json
import os
import sqlite3
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from aumo.storage.db import Database
from aumo.storage.repositories import AccountRepo, AppRepo, AssetRepo, AuditRepo, TemplateRepo

_PS_NS = {"p": "http://schemas.microsoft.com/powershell/2004/04"}


class LegacyDecryptor(Protocol):
    """Injectable decryptor interface (real DPAPI on Windows, fake in unit tests)."""

    def unprotect(self, blob: bytes, context: str | None) -> bytes: ...


class WindowsDpapiDecryptor:
    """In-memory Windows DPAPI decryptor (read-only migration helper only)."""

    def __init__(self, *, entropy_prefix: str = "AdOpsManager/v1/") -> None:
        self._entropy_prefix = entropy_prefix

    def unprotect(self, blob: bytes, context: str | None) -> bytes:
        if os.name != "nt":
            raise RuntimeError("DPAPI decryption is only supported on Windows")
        import ctypes
        from ctypes import wintypes

        class _Blob(ctypes.Structure):
            _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

        crypt = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        ptr = ctypes.POINTER(_Blob)
        crypt.CryptUnprotectData.argtypes = [
            ptr,
            wintypes.LPCWSTR,
            ptr,
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ptr,
        ]
        crypt.CryptUnprotectData.restype = wintypes.BOOL
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree.restype = ctypes.c_void_p

        src_buf = ctypes.create_string_buffer(blob)
        src = _Blob(len(blob), ctypes.cast(src_buf, ctypes.POINTER(ctypes.c_ubyte)))
        entropy_buf = None
        entropy_ref = None
        if context is not None:
            raw_ent = (self._entropy_prefix + context).encode("utf-8")
            entropy_buf = ctypes.create_string_buffer(raw_ent)
            ent = _Blob(len(raw_ent), ctypes.cast(entropy_buf, ctypes.POINTER(ctypes.c_ubyte)))
            entropy_ref = ctypes.byref(ent)
        out = _Blob()
        try:
            ok = crypt.CryptUnprotectData(
                ctypes.byref(src), None, entropy_ref, None, None, 1, ctypes.byref(out)
            )
            if not ok:
                raise RuntimeError("DPAPI CryptUnprotectData failed for current Windows user")
            return ctypes.string_at(out.data, out.size)
        finally:
            ctypes.memset(src_buf, 0, len(src_buf))
            if out.data:
                ctypes.memset(out.data, 0, out.size)
                kernel.LocalFree(out.data)


@dataclass
class MigrationSummary:
    """Strictly sanitized migration summary (counts & structure only, zero secrets)."""

    dry_run: bool
    legacy_db_found: bool = False
    accounts_found: int = 0
    accounts_migrated: int = 0
    secrets_found: int = 0
    secrets_migrated: int = 0
    topon_portal_accounts_found: int = 0
    admob_oauth_dirs_found: int = 0
    apps_found: int = 0
    apps_migrated: int = 0
    creation_records_count: int = 0
    max_units_count: int = 0
    max_units_migrated: int = 0
    tools_records_count: int = 0
    aggregation_presets_count: int = 0
    traffic_group_templates_count: int = 0
    waterfall_presets_count: int = 0
    templates_migrated: int = 0
    monety_analytics_db_found: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "legacy_db_found": self.legacy_db_found,
            "accounts_found": self.accounts_found,
            "accounts_migrated": self.accounts_migrated,
            "secrets_found": self.secrets_found,
            "secrets_migrated": self.secrets_migrated,
            "topon_portal_accounts_found": self.topon_portal_accounts_found,
            "admob_oauth_dirs_found": self.admob_oauth_dirs_found,
            "apps_found": self.apps_found,
            "apps_migrated": self.apps_migrated,
            "creation_records_count": self.creation_records_count,
            "max_units_count": self.max_units_count,
            "max_units_migrated": self.max_units_migrated,
            "tools_records_count": self.tools_records_count,
            "aggregation_presets_count": self.aggregation_presets_count,
            "traffic_group_templates_count": self.traffic_group_templates_count,
            "waterfall_presets_count": self.waterfall_presets_count,
            "templates_migrated": self.templates_migrated,
            "monety_analytics_db_found": self.monety_analytics_db_found,
            "warnings": self.warnings,
        }


def _parse_clixml_in_memory(path: Path, decryptor: LegacyDecryptor) -> dict[str, str]:
    raw = path.read_bytes()
    text = raw.decode("utf-16") if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else raw.decode("utf-8-sig")
    if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
        raise ValueError("Unsafe XML declaration in CliXML")
    root = ET.fromstring(text)
    user_node = root.find('.//p:S[@N="UserName"]', _PS_NS)
    pass_node = root.find('.//p:SS[@N="Password"]', _PS_NS)
    if user_node is None or pass_node is None or not user_node.text or not pass_node.text:
        raise ValueError("CliXML missing UserName or Password node")
    cipher_bytes = bytes.fromhex(pass_node.text.strip())
    plaintext = decryptor.unprotect(cipher_bytes, None).decode("utf-16-le")
    return {"username": user_node.text, "password": plaintext}


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?;",
        (table,),
    ).fetchone()
    return row is not None


def _count_rows(conn: sqlite3.Connection, table: str) -> int:
    if not _table_exists(conn, table):
        return 0
    row = conn.execute(f"SELECT COUNT(*) FROM {table};").fetchone()
    return int(row[0]) if row else 0


class LegacyMigrator:
    """Strictly read-only offline migrator into AuMo v2's 12-table database."""

    def __init__(
        self,
        *,
        target_db: Database,
        account_repo: AccountRepo | None = None,
        decryptor: LegacyDecryptor | None = None,
    ) -> None:
        self._db = target_db
        self._account_repo = account_repo
        self._app_repo = AppRepo(target_db)
        self._asset_repo = AssetRepo(target_db)
        self._template_repo = TemplateRepo(target_db)
        self._audit_repo = AuditRepo(target_db)
        self._decryptor: LegacyDecryptor = decryptor or WindowsDpapiDecryptor()

    def _find_legacy_db(self, legacy_root: Path) -> Path | None:
        for rel in (Path("backend/adops.db"), Path("adops.db")):
            cand = legacy_root / rel
            if cand.exists() and cand.stat().st_size > 0:
                return cand
        return None

    def _open_ro(self, db_path: Path) -> sqlite3.Connection:
        uri = f"file:{db_path.resolve().as_posix()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def run(
        self,
        *,
        legacy_root: Path | None = None,
        admob_root: Path | None = None,
        topon_private_dir: Path | None = None,
        dry_run: bool = True,
    ) -> MigrationSummary:
        """Inspect (`dry_run=True`) or migrate (`dry_run=False`) legacy data."""
        summary = MigrationSummary(dry_run=dry_run)
        if not dry_run:
            self._db.ensure_initialized()

        legacy_id_to_new: dict[int, int] = {}

        if legacy_root is not None:
            analytics_cand = legacy_root / "backend" / "data" / "monety" / "analytics.db"
            summary.monety_analytics_db_found = analytics_cand.exists()

            db_path = self._find_legacy_db(legacy_root)
            if db_path is not None:
                summary.legacy_db_found = True
                conn = self._open_ro(db_path)
                try:
                    self._migrate_legacy_sqlite(conn, summary, legacy_id_to_new, dry_run=dry_run)
                finally:
                    conn.close()
            else:
                summary.warnings.append(f"No non-empty legacy adops.db found under {legacy_root}")

        if topon_private_dir is not None and topon_private_dir.exists():
            self._migrate_topon_private(topon_private_dir, summary, dry_run=dry_run)

        if admob_root is not None and admob_root.exists():
            self._migrate_admob_keys(admob_root, summary, dry_run=dry_run)

        if not dry_run:
            self._audit_repo.record(
                action="migrate_legacy",
                target_type="system",
                status="ok",
                detail=summary.to_dict(),
            )
        return summary

    def _migrate_legacy_sqlite(
        self,
        conn: sqlite3.Connection,
        summary: MigrationSummary,
        legacy_id_to_new: dict[int, int],
        *,
        dry_run: bool,
    ) -> None:
        # 1. Accounts
        if _table_exists(conn, "accounts"):
            rows = conn.execute("SELECT * FROM accounts WHERE deleted_at IS NULL ORDER BY id;").fetchall()
            summary.accounts_found = len(rows)
            for row in rows:
                platform = str(row["platform"]).lower()
                label = str(row["label"] or row["account_key"] or f"legacy-{row['id']}")
                role = "aggregator" if platform in ("topon", "max") else "network"
                auth_mode = str(row["connection_preference"] or row["login_method"] or "api").lower()
                if auth_mode not in ("api", "browser", "hybrid", "oauth"):
                    auth_mode = "hybrid" if row["browser_fallback"] else "api"
                status = "active" if row["enabled"] else "disabled"
                if not dry_run and self._account_repo is not None:
                    created = self._account_repo.upsert_account(
                        platform=platform,
                        label=label,
                        role=role,
                        external_account_id=str(row["account_key"] or ""),
                        auth_mode=auth_mode,
                        status=status,
                        metadata={
                            "legacy_id": int(row["id"]),
                            "login_status": str(row["login_status"] or ""),
                        },
                    )
                    legacy_id_to_new[int(row["id"])] = int(created["id"])
                    summary.accounts_migrated += 1

        # 2. Encrypted secrets counts & in-memory re-encryption
        secret_sources: list[tuple[str, str, str]] = [
            ("management_api_credentials", "ciphertext", "api_key"),
            ("max_api_credentials", "ciphertext", "api_key"),
            ("max_api_credentials", "sdk_key_ciphertext", "sdk_key"),
            ("max_api_credentials", "report_key_ciphertext", "report_key"),
            ("login_credentials", "ciphertext", "login_password"),
            ("account_app_keys", "ciphertext", "app_key"),
        ]
        legacy_platforms: dict[int, str] = {}
        account_creds_rows: list[tuple[int, bytes, str]] = []
        account_session_rows: list[tuple[int, bytes, str]] = []
        if _table_exists(conn, "accounts"):
            acct_cols = {
                str(r["name"]) for r in conn.execute("PRAGMA table_info(accounts);").fetchall()
            }
            if "credentials" in acct_cols:
                for r in conn.execute(
                    "SELECT id, platform, credentials FROM accounts WHERE deleted_at IS NULL;"
                ).fetchall():
                    old_id = int(r["id"])
                    plat = str(r["platform"])
                    legacy_platforms[old_id] = plat
                    if r["credentials"] is not None:
                        account_creds_rows.append((old_id, bytes(r["credentials"]), plat))
            else:
                for r in conn.execute("SELECT id, platform FROM accounts;").fetchall():
                    legacy_platforms[int(r["id"])] = str(r["platform"])
            if "session" in acct_cols:
                for r in conn.execute(
                    "SELECT id, platform, session FROM accounts WHERE deleted_at IS NULL AND session IS NOT NULL;"
                ).fetchall():
                    account_session_rows.append((int(r["id"]), bytes(r["session"]), str(r["platform"])))

        for table, col, target_kind in secret_sources:
            if not _table_exists(conn, table):
                continue
            rows = conn.execute(
                f"SELECT account_id, {col} AS blob_val FROM {table} WHERE {col} IS NOT NULL;"
            ).fetchall()
            summary.secrets_found += len(rows)
            if dry_run or self._account_repo is None:
                continue
            for r in rows:
                old_aid = int(r["account_id"])
                new_aid = legacy_id_to_new.get(old_aid)
                plat = legacy_platforms.get(old_aid, "")
                if new_aid is None:
                    continue
                if table == "account_app_keys":
                    contexts = [f"account-app-key/{old_aid}/{plat}", f"app-key/{old_aid}/{plat}"]
                elif table == "management_api_credentials":
                    contexts = [f"management-api/{old_aid}/{plat}"]
                elif table == "max_api_credentials":
                    ctx_suffix = (
                        "/management"
                        if col == "ciphertext"
                        else "/sdk_key"
                        if col == "sdk_key_ciphertext"
                        else "/report_key"
                    )
                    contexts = [f"max-api/{old_aid}{ctx_suffix}"]
                else:
                    contexts = [f"login/{old_aid}/{plat}"]

                raw_plain: bytes | None = None
                last_exc: Exception | None = None
                for context in contexts:
                    try:
                        raw_plain = self._decryptor.unprotect(bytes(r["blob_val"]), context)
                        break
                    except Exception as exc:
                        last_exc = exc
                if raw_plain is None:
                    summary.warnings.append(
                        f"Could not decrypt {table}.{col} for legacy account {old_aid}: {type(last_exc).__name__}"
                    )
                    continue
                try:
                    decoded = raw_plain.decode("utf-8")
                    try:
                        payload = json.loads(decoded)
                        if not isinstance(payload, dict):
                            payload = {"value": payload}
                    except json.JSONDecodeError:
                        payload = {"value": decoded}
                    self._account_repo.put_secret(new_aid, target_kind, payload)
                    summary.secrets_migrated += 1
                except Exception as exc:
                    summary.warnings.append(
                        f"Could not store {table}.{col} for legacy account {old_aid}: {type(exc).__name__}"
                    )

        # 2b. Optional legacy `accounts.credentials` column (never overwrites `api_key`)
        if account_creds_rows:
            summary.secrets_found += len(account_creds_rows)
            if not dry_run and self._account_repo is not None:
                for old_aid, blob_val, plat in account_creds_rows:
                    new_aid = legacy_id_to_new.get(old_aid)
                    if new_aid is None:
                        continue
                    try:
                        raw_plain = self._decryptor.unprotect(blob_val, f"account/{old_aid}/{plat}")
                        decoded = raw_plain.decode("utf-8")
                        try:
                            payload = json.loads(decoded)
                            if not isinstance(payload, dict):
                                payload = {"value": payload}
                        except json.JSONDecodeError:
                            payload = {"value": decoded}
                        self._account_repo.put_secret(new_aid, "legacy_credentials", payload)
                        summary.secrets_migrated += 1
                    except Exception as exc:
                        summary.warnings.append(
                            f"Could not decrypt accounts.credentials for legacy account {old_aid}: {type(exc).__name__}"
                        )

        # 2c. Saved browser sessions (`accounts.session` -> `secret_kind='browser_session'`)
        if account_session_rows:
            summary.secrets_found += len(account_session_rows)
            if not dry_run and self._account_repo is not None:
                for old_aid, blob_val, plat in account_session_rows:
                    new_aid = legacy_id_to_new.get(old_aid)
                    if new_aid is None:
                        continue
                    try:
                        raw_plain = self._decryptor.unprotect(blob_val, f"browser/{old_aid}/{plat}")
                        decoded = raw_plain.decode("utf-8")
                        payload = json.loads(decoded)
                        if not isinstance(payload, dict):
                            raise ValueError("Browser session payload must be a JSON object")
                        self._account_repo.put_secret(new_aid, "browser_session", payload)
                        summary.secrets_migrated += 1
                    except Exception as exc:
                        summary.warnings.append(
                            f"Could not decrypt accounts.session for legacy account {old_aid}: {type(exc).__name__}"
                        )

        # 3. Apps (apps.payload is JSON text)
        pkg_to_app_id: dict[str, int] = {}
        if _table_exists(conn, "apps"):
            rows = conn.execute("SELECT id, payload FROM apps ORDER BY id;").fetchall()
            summary.apps_found = len(rows)
            for row in rows:
                try:
                    p = json.loads(str(row["payload"] or "{}"))
                except json.JSONDecodeError:
                    summary.warnings.append(f"Invalid JSON in legacy apps.id={row['id']}")
                    continue
                pkg = str(p.get("package_name") or "").strip()
                if not pkg:
                    continue
                if not dry_run:
                    app = self._app_repo.upsert_app(
                        package_name=pkg,
                        product_id=str(p.get("product_id") or ""),
                        internal_code=str(p.get("internal_code") or ""),
                        app_name=str(p.get("app_name") or p.get("name") or ""),
                        category=str(p.get("category") or ""),
                        store_url=str(p.get("store_url") or ""),
                        domain=str(p.get("domain") or p.get("website") or ""),
                        icon_url=str(p.get("icon_url") or ""),
                        is_delisted=bool(p.get("is_delisted") or p.get("delisted")),
                        metadata={
                            "legacy_app_id": int(row["id"]),
                            "topon_app_id": str(p.get("topon_app_id") or ""),
                            "topon_app_key": str(p.get("topon_app_key") or ""),
                        },
                    )
                    pkg_to_app_id[pkg] = int(app["id"])
                    if p.get("topon_app_id"):
                        self._asset_repo.upsert_asset(
                            app_id=int(app["id"]),
                            platform="topon",
                            asset_layer="l1_app",
                            external_id=str(p["topon_app_id"]),
                            external_secondary_id=str(p.get("topon_app_key") or ""),
                            payload={"source": "legacy_apps"},
                        )
                    summary.apps_migrated += 1

        # 4. Counts for historical asset tables & MAX units extraction
        summary.creation_records_count = _count_rows(conn, "creation_records")
        summary.tools_records_count = _count_rows(conn, "tools_import_records")
        summary.max_units_count = _count_rows(conn, "max_mediation_units")

        if not dry_run and _table_exists(conn, "max_mediation_units"):
            for r in conn.execute("SELECT * FROM max_mediation_units;").fetchall():
                pkg = str(r["package_name"] or "").strip()
                app_id = pkg_to_app_id.get(pkg)
                unit_id = str(r["ad_unit_id"] or "").strip()
                if app_id is None or not unit_id:
                    continue
                self._asset_repo.upsert_asset(
                    app_id=app_id,
                    platform="max",
                    asset_layer="l2_unit",
                    external_id=unit_id,
                    asset_role=str(r["display_name"] or ""),
                    ad_format=str(r["ad_format"] or "").lower(),
                    status="active" if r["enabled_verified"] else "legacy",
                    payload={"source": "legacy_max_mediation_units", "product_id": str(r["product_id"] or "")},
                )
                summary.max_units_migrated += 1

        # 5. Template baselines
        summary.aggregation_presets_count = _count_rows(conn, "aggregation_presets")
        summary.traffic_group_templates_count = _count_rows(conn, "traffic_group_template")
        summary.waterfall_presets_count = _count_rows(conn, "admob_waterfall_presets")

        if not dry_run:
            if _table_exists(conn, "aggregation_presets"):
                for r in conn.execute("SELECT id, name, revision, configuration FROM aggregation_presets;").fetchall():
                    cfg = json.loads(str(r["configuration"] or "{}"))
                    self._template_repo.save_atom(
                        atom_key=f"legacy-preset-{r['id']}",
                        layer="l4_source_floor",
                        version=int(r["revision"] or 1),
                        name=str(r["name"] or r["id"]),
                        platform="topon",
                        spec=cfg,
                    )
                    summary.templates_migrated += 1
            if _table_exists(conn, "traffic_group_template"):
                for r in conn.execute("SELECT id, revision, configuration FROM traffic_group_template;").fetchall():
                    cfg = json.loads(str(r["configuration"] or "{}"))
                    self._template_repo.save_atom(
                        atom_key=f"legacy-traffic-group-{r['id']}",
                        layer="l3_traffic_group",
                        version=int(r["revision"] or 1),
                        name="Legacy Traffic Group Template",
                        platform="topon",
                        spec=cfg,
                    )
                    summary.templates_migrated += 1
            if _table_exists(conn, "admob_waterfall_presets"):
                for r in conn.execute("SELECT id, name, revision, configuration FROM admob_waterfall_presets;").fetchall():
                    cfg = json.loads(str(r["configuration"] or "{}"))
                    self._template_repo.save_atom(
                        atom_key=f"legacy-admob-waterfall-{r['id']}",
                        layer="l4_source_floor",
                        version=int(r["revision"] or 1),
                        name=str(r["name"] or r["id"]),
                        platform="admob",
                        spec=cfg,
                    )
                    summary.templates_migrated += 1

    def _migrate_topon_private(
        self,
        topon_private_dir: Path,
        summary: MigrationSummary,
        *,
        dry_run: bool,
    ) -> None:
        reg_file = topon_private_dir / "topon-accounts.json"
        if not reg_file.exists():
            return
        data = json.loads(reg_file.read_text(encoding="utf-8"))
        entries = data.get("accounts") if isinstance(data, dict) else []
        if not isinstance(entries, list):
            return
        summary.topon_portal_accounts_found = len(entries)
        if dry_run or self._account_repo is None:
            return
        for entry in entries:
            label = str(entry.get("note") or entry.get("id") or "")
            if not label:
                continue
            acc = self._account_repo.upsert_account(
                platform="topon",
                label=label,
                role="aggregator",
                external_account_id=str(entry.get("id") or ""),
                auth_mode="browser",
                status="active",
                metadata={"source": "legacy_topon_portal", "login_status": str(entry.get("login_status") or "")},
            )
            cred_name = str(entry.get("credential_file") or "")
            if cred_name:
                cred_path = Path(cred_name)
                if not cred_path.is_absolute():
                    cred_path = topon_private_dir / cred_name
                if cred_path.exists():
                    try:
                        cred_payload = _parse_clixml_in_memory(cred_path, self._decryptor)
                        self._account_repo.put_secret(int(acc["id"]), "login_password", cred_payload)
                        summary.secrets_migrated += 1
                    except Exception as exc:
                        summary.warnings.append(
                            f"Could not decrypt TopOn CliXML for account {label}: {type(exc).__name__}"
                        )

    def _migrate_admob_keys(
        self,
        admob_root: Path,
        summary: MigrationSummary,
        *,
        dry_run: bool,
    ) -> None:
        key_dirs = [p for p in admob_root.iterdir() if p.is_dir() and any(p.glob("refresh_token.txt"))]
        if not key_dirs:
            # Also support passing parent directory containing a single subfolder of key dirs.
            for sub in admob_root.iterdir():
                if sub.is_dir():
                    cands = [p for p in sub.iterdir() if p.is_dir() and any(p.glob("refresh_token.txt"))]
                    if cands:
                        key_dirs = cands
                        break
        summary.admob_oauth_dirs_found = len(key_dirs)
        if dry_run or self._account_repo is None:
            return
        for kd in key_dirs:
            label = kd.name
            rt_path = kd / "refresh_token.txt"
            client_files = sorted(kd.glob("client_secret*.json"))
            refresh_token = rt_path.read_text(encoding="utf-8").strip()
            client_secret_obj: dict[str, Any] = {}
            if client_files:
                client_secret_obj = json.loads(client_files[0].read_text(encoding="utf-8"))
            acc = self._account_repo.upsert_account(
                platform="admob",
                label=label,
                role="both",
                auth_mode="oauth",
                status="active",
                metadata={"source": "legacy_admob_oauth"},
            )
            self._account_repo.put_secret(
                int(acc["id"]),
                "oauth_token",
                {"refresh_token": refresh_token, "client_secret": client_secret_obj},
            )
            summary.secrets_migrated += 1
