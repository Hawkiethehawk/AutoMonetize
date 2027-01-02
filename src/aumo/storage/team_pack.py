"""Portable team configuration pack export and safe incremental sync.

Exports a clean-room 12-table SQLite database whose `account_secrets` are decrypted
strictly in memory and re-encrypted under a fresh 256-bit shared `AUMO_MASTER_KEY`.
Personal runtime files (session envelopes, logs, leases, PID files, legacy refs)
are never included.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from aumo.core.config import AumoSettings
from aumo.core.crypto import EnvMasterKeyProvider, SecretsProvider, generate_master_key_b64
from aumo.core.errors import CryptoError, ValidationBlockedError
from aumo.storage.db import Database
from aumo.storage.repositories import AccountRepo, AppRepo, AssetRepo, ProfileRepo, TemplateRepo
from aumo.storage.schema import TABLE_NAMES

_EXCLUDED_DATA_NAMES = frozenset(
    {
        "tools-engine-session.enc",
        "runtime_leases.db",
        "aumo-server.pid",
        "legacy-ref",
        "logs",
    }
)
_ROOT_CONFIG_FILES: tuple[str, ...] = (
    "aumo.yaml",
    "profiles.yaml",
    "forbidden_patterns.txt",
)
_README_IMPORT_TEXT = """\
AuMo 团队配置包导入说明
========================

本压缩包包含团队共享的平台账号（AES-256-GCM 密文）、L1 账号组、模板与非敏感配置，
以及一套独立的共享主密钥（位于包根目录 .env 的 AUMO_MASTER_KEY）。

本压缩包不包含：个人 Tools Engine 会话（tools-engine-session.enc）、运行日志、
历史任务记录、审计日志、限流租约库或进程 PID 文件。

【首次部署导入】
1. 将本压缩包解压到 AuMo 仓库根目录，覆盖同名文件：
   - .env
   - config/
   - data/aumo.db
2. 如需使用本地代理，编辑根目录 .env 中的 AUMO_HTTP_PROXY（例如 http://127.0.0.1:7897）。
3. 运行 `aumo sys doctor --json` 核验环境与数据库表结构（应为 12 张表）。
4. 运行 `aumo tools login` 使用个人飞书扫码登录 Tools Engine（会话仅保存在本机）。
5. 确认无误后，按需将 .env 中的 AUMO_WRITE_ENABLED 改为 true 开启外部写入。

【已部署同事后续增量同步】
切勿直接解压覆盖本地 data/aumo.db 或 .env！请改用：
  aumo sys sync-team-pack --file <本压缩包路径> --json

该命令仅增量同步共享账号、L1 账号组、模板与非敏感配置，并完整保留：
- 本地 .env（含代理与写入开关）
- 本地已建的应用资产（apps / app_platform_assets）
- 本地任务、Tools 记录与审计日志
- 个人 Tools Engine 会话（data/tools-engine-session.enc）
"""


@dataclass(frozen=True)
class TeamPackOptions:
    """Options controlling what gets written into a team configuration pack."""

    include_apps: bool = False
    include_browser_sessions: bool = True
    write_enabled: bool = False
    master_key: str | None = None


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _parse_json_object(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (json.JSONDecodeError, TypeError):
        return {}


def _parse_env_text(content: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        cleaned_key = key.strip()
        cleaned_val = val.strip()
        if len(cleaned_val) >= 2 and cleaned_val[0] == cleaned_val[-1] and cleaned_val[0] in {"'", '"'}:
            cleaned_val = cleaned_val[1:-1]
        if cleaned_key:
            values[cleaned_key] = cleaned_val
    return values


def _render_pack_env(shared_master_key: str, *, write_enabled: bool) -> str:
    write_flag = "true" if write_enabled else "false"
    return (
        "# AuMo Team Pack Environment\n"
        "# Contains the shared AES-256 master key matching data/aumo.db inside this pack.\n"
        "# Keep this file private inside your team. Never commit .env to Git.\n"
        "\n"
        "AUMO_DATA_DIR=./data\n"
        "AUMO_CONFIG_DIR=./config\n"
        "AUMO_KEY_BACKEND=env\n"
        f"AUMO_MASTER_KEY={shared_master_key}\n"
        f"AUMO_WRITE_ENABLED={write_flag}\n"
        "\n"
        "# Fill in your local HTTP proxy if needed (e.g. http://127.0.0.1:7897)\n"
        "AUMO_HTTP_PROXY=\n"
        "AUMO_NO_PROXY=127.0.0.1,localhost\n"
        "\n"
        "AUMO_HOST=127.0.0.1\n"
        "AUMO_PORT=8000\n"
    )


def _rewrite_aumo_yaml_write_enabled(raw_text: str, write_enabled: bool) -> str:
    parsed = yaml.safe_load(raw_text)
    data: dict[str, Any] = parsed if isinstance(parsed, dict) else {}
    wp = data.get("write_policy")
    wp = dict(wp) if isinstance(wp, dict) else {}
    wp["enabled"] = bool(write_enabled)
    data["write_policy"] = wp
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


def _read_local_write_enabled(yaml_path: Path) -> bool | None:
    if not yaml_path.is_file():
        return None
    try:
        parsed = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None
    if not isinstance(parsed, dict):
        return None
    wp = parsed.get("write_policy")
    if isinstance(wp, dict) and "enabled" in wp:
        return bool(wp["enabled"])
    return None


def _checkpoint_and_switch_delete_mode(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path), timeout=15.0, isolation_level=None)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.execute("PRAGMA journal_mode = DELETE;")
    finally:
        conn.close()
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_path}{suffix}")
        if sidecar.exists():
            sidecar.unlink()


def _copy_accounts_and_secrets(
    source_db: Database,
    source_secrets: SecretsProvider,
    target_db: Database,
    target_secrets: SecretsProvider,
    *,
    include_browser_sessions: bool,
) -> tuple[dict[tuple[str, str], int], dict[int, int], int, int]:
    """Decrypt secrets strictly in memory and re-encrypt into `target_db`.

    Returns `(platform_label_to_target_id, source_id_to_target_id, account_count, secret_count)`.
    """
    src_repo = AccountRepo(source_db, source_secrets)
    dst_repo = AccountRepo(target_db, target_secrets)

    src_accounts = src_repo.list_accounts()
    label_map: dict[tuple[str, str], int] = {}
    id_map: dict[int, int] = {}
    secret_count = 0

    for acc in src_accounts:
        src_id = int(acc["id"])
        platform = str(acc["platform"])
        label = str(acc["label"])
        dst_acc = dst_repo.upsert_account(
            platform=platform,
            label=label,
            role=str(acc.get("role", "both")),
            external_account_id=str(acc.get("external_account_id", "")),
            auth_mode=str(acc.get("auth_mode", "api")),
            status=str(acc.get("status", "active")),
            metadata=dict(acc.get("metadata") or {}),
        )
        dst_id = int(dst_acc["id"])
        label_map[(platform, label)] = dst_id
        id_map[src_id] = dst_id

        for sec_meta in acc.get("secrets") or []:
            kind = str(sec_meta["secret_kind"])
            if not include_browser_sessions and kind == "browser_session":
                continue
            payload = src_repo.get_secret(src_id, kind)
            if payload is not None:
                dst_repo.put_secret(dst_id, kind, payload)
                secret_count += 1

    return label_map, id_map, len(src_accounts), secret_count


def _copy_profiles(
    source_db: Database,
    target_db: Database,
    label_map: dict[tuple[str, str], int],
    *,
    source_account_labels: dict[int, tuple[str, str]],
) -> tuple[int, int]:
    """Upsert `account_profiles` and replace bindings remapped to `target_db` account IDs."""
    src_profiles = ProfileRepo(source_db).list_profiles()
    dst_repo = ProfileRepo(target_db)

    profile_count = 0
    binding_count = 0
    for prof in src_profiles:
        dst_prof = dst_repo.upsert_profile(
            slug=str(prof["slug"]),
            display_name=str(prof["display_name"]),
            category=str(prof["category"]),
            default_mediation=str(prof["default_mediation"]),
            description=str(prof.get("description", "")),
            is_default=bool(prof.get("is_default", False)),
            metadata=dict(prof.get("metadata") or {}),
        )
        dst_pid = int(dst_prof["id"])
        profile_count += 1

        bindings = prof.get("bindings") or {}
        with target_db.transaction() as conn:
            conn.execute("DELETE FROM account_profile_bindings WHERE profile_id = ?;", (dst_pid,))
            for platform, binfo in bindings.items():
                src_aid = int(binfo["account_id"])
                key = source_account_labels.get(src_aid) or (str(platform), str(binfo.get("account_label", "")))
                dst_aid = label_map.get(key)
                if dst_aid is None:
                    continue
                opts_json = json.dumps(dict(binfo.get("options") or {}), ensure_ascii=False)
                conn.execute(
                    """
                    INSERT INTO account_profile_bindings (profile_id, platform, account_id, priority, options_json)
                    VALUES (?, ?, ?, ?, ?);
                    """,
                    (dst_pid, str(platform), dst_aid, int(binfo.get("priority", 0)), opts_json),
                )
                binding_count += 1

    return profile_count, binding_count


def _copy_templates(source_db: Database, target_db: Database) -> tuple[int, int]:
    """Upsert all `template_atoms` and `template_bundles` from source to target."""
    src_tpl = TemplateRepo(source_db)
    dst_tpl = TemplateRepo(target_db)

    atoms = src_tpl.list_atoms()
    for atom in atoms:
        dst_tpl.save_atom(
            atom_key=str(atom["atom_key"]),
            layer=str(atom["layer"]),
            name=str(atom["name"]),
            spec=dict(atom.get("spec") or {}),
            platform=str(atom.get("platform", "")),
            version=int(atom.get("version", 1)),
            is_active=bool(atom.get("is_active", True)),
        )

    bundles = src_tpl.list_bundles()
    for bundle in bundles:
        dst_tpl.save_bundle(
            bundle_key=str(bundle["bundle_key"]),
            name=str(bundle["name"]),
            atom_refs=dict(bundle.get("atom_refs") or {}),
            mediation_platforms=[str(p) for p in (bundle.get("mediation_platforms") or [])],
            category=str(bundle.get("category", "")),
            version=int(bundle.get("version", 1)),
            is_active=bool(bundle.get("is_active", True)),
        )

    return len(atoms), len(bundles)


def _copy_apps_and_assets(
    source_db: Database,
    target_db: Database,
    account_id_map: dict[int, int],
) -> tuple[int, int]:
    """Copy `apps` and `app_platform_assets` remapping app & account foreign keys."""
    src_app_repo = AppRepo(source_db)
    dst_app_repo = AppRepo(target_db)
    src_asset_repo = AssetRepo(source_db)
    dst_asset_repo = AssetRepo(target_db)

    apps = src_app_repo.list_apps()
    asset_count = 0
    for app in apps:
        src_app_id = int(app["id"])
        dst_app = dst_app_repo.upsert_app(
            package_name=str(app["package_name"]),
            product_id=str(app.get("product_id", "")),
            internal_code=str(app.get("internal_code", "")),
            app_name=str(app.get("app_name", "")),
            category=str(app.get("category", "")),
            store_url=str(app.get("store_url", "")),
            domain=str(app.get("domain", "")),
            icon_url=str(app.get("icon_url", "")),
            is_delisted=bool(app.get("is_delisted", False)),
            metadata=dict(app.get("metadata") or {}),
        )
        dst_app_id = int(dst_app["id"])
        for asset in src_asset_repo.list_for_app(src_app_id):
            raw_aid = asset.get("account_id")
            mapped_aid = account_id_map.get(int(raw_aid)) if raw_aid is not None else None
            dst_asset_repo.upsert_asset(
                app_id=dst_app_id,
                account_id=mapped_aid,
                platform=str(asset["platform"]),
                asset_layer=str(asset["asset_layer"]),
                asset_role=str(asset.get("asset_role", "")),
                external_id=str(asset["external_id"]),
                external_secondary_id=str(asset.get("external_secondary_id", "")),
                ad_format=str(asset.get("ad_format", "")),
                mix_format=str(asset.get("mix_format", "none")),
                status=str(asset.get("status", "active")),
                payload=_parse_json_object(asset.get("payload_json")),
            )
            asset_count += 1

    return len(apps), asset_count


def _self_check_pack(zip_path: Path, expected_counts: dict[str, int]) -> bool:
    """Verify the generated archive opens cleanly, decrypts a secret, and matches row counts."""
    with tempfile.TemporaryDirectory(prefix="aumo-pack-check-") as check_dir:
        check_root = Path(check_dir)
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = set(zf.namelist())
            for excluded in _EXCLUDED_DATA_NAMES:
                if f"data/{excluded}" in names or any(n.startswith(f"data/{excluded}/") for n in names):
                    raise ValidationBlockedError(f"Forbidden runtime file present in pack: data/{excluded}")
            if ".env" not in names or "data/aumo.db" not in names or "README-IMPORT.txt" not in names:
                raise ValidationBlockedError("Team pack archive is missing required root files")
            env_map = _parse_env_text(zf.read(".env").decode("utf-8"))
            pack_key = env_map.get("AUMO_MASTER_KEY", "")
            if not pack_key:
                raise CryptoError("Team pack .env is missing AUMO_MASTER_KEY")
            db_bytes = zf.read("data/aumo.db")

        check_db_path = check_root / "aumo.db"
        check_db_path.write_bytes(db_bytes)
        check_db = Database(check_db_path)
        actual_counts = check_db.table_counts()
        if set(check_db.list_tables()) != set(TABLE_NAMES):
            raise ValidationBlockedError("Team pack database schema does not match expected 12 tables")
        for table_name, expected in expected_counts.items():
            if actual_counts.get(table_name) != expected:
                raise ValidationBlockedError(
                    f"Team pack row count mismatch for {table_name}: expected {expected}, got {actual_counts.get(table_name)}"
                )

        if expected_counts.get("account_secrets", 0) > 0:
            check_secrets = SecretsProvider(EnvMasterKeyProvider(pack_key))
            check_repo = AccountRepo(check_db, check_secrets)
            decrypted_any = False
            for acc in check_repo.list_accounts():
                for sec in acc.get("secrets") or []:
                    val = check_repo.get_secret(int(acc["id"]), str(sec["secret_kind"]))
                    if val is None:
                        raise CryptoError("Failed to decrypt secret during team pack self-check")
                    decrypted_any = True
                    break
                if decrypted_any:
                    break
            if not decrypted_any:
                raise CryptoError("Team pack self-check could not verify any encrypted secret")

    return True


def _validate_zip_member(name: str) -> PurePosixPath:
    if name.startswith("/") or name.startswith("\\") or "\\" in name:
        raise ValidationBlockedError(f"Unsafe zip member path: {name!r}")
    pure = PurePosixPath(name)
    if pure.is_absolute() or ".." in pure.parts:
        raise ValidationBlockedError(f"Path traversal detected in zip member: {name!r}")
    return pure


def _read_source_account_labels(source_db: Database) -> dict[int, tuple[str, str]]:
    with source_db.connect() as conn:
        rows = conn.execute("SELECT id, platform, label FROM accounts;").fetchall()
    return {int(r["id"]): (str(r["platform"]), str(r["label"])) for r in rows}


def export_team_pack(
    settings: AumoSettings,
    source_db: Database,
    source_secrets: SecretsProvider,
    out_zip: Path,
    options: TeamPackOptions | None = None,
) -> dict[str, Any]:
    """Export a portable team configuration pack zip without mutating source DB or Keyring."""
    opts = options or TeamPackOptions()
    shared_master_key = opts.master_key.strip() if opts.master_key else generate_master_key_b64()
    target_secrets = SecretsProvider(EnvMasterKeyProvider(shared_master_key))

    out_path = Path(out_zip).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_zip = out_path.with_suffix(out_path.suffix + ".tmp")

    with tempfile.TemporaryDirectory(prefix="aumo-team-pack-") as stage_dir:
        stage_root = Path(stage_dir)
        tmp_db_path = stage_root / "data" / "aumo.db"
        target_db = Database(tmp_db_path)
        target_db.ensure_initialized()

        src_labels = _read_source_account_labels(source_db)
        label_map, id_map, _acc_n, _sec_n = _copy_accounts_and_secrets(
            source_db,
            source_secrets,
            target_db,
            target_secrets,
            include_browser_sessions=opts.include_browser_sessions,
        )
        _copy_profiles(source_db, target_db, label_map, source_account_labels=src_labels)
        _copy_templates(source_db, target_db)
        if opts.include_apps:
            _copy_apps_and_assets(source_db, target_db, id_map)

        counts = target_db.table_counts()
        _checkpoint_and_switch_delete_mode(tmp_db_path)

        # Stage config/ subset safely.
        config_files_to_pack: list[tuple[str, bytes]] = []
        src_cfg_dir = settings.config_dir
        for fname in _ROOT_CONFIG_FILES:
            src_file = src_cfg_dir / fname
            if not src_file.is_file():
                continue
            if fname == "aumo.yaml":
                rewritten = _rewrite_aumo_yaml_write_enabled(
                    src_file.read_text(encoding="utf-8"),
                    opts.write_enabled,
                )
                config_files_to_pack.append((f"config/{fname}", rewritten.encode("utf-8")))
            else:
                config_files_to_pack.append((f"config/{fname}", src_file.read_bytes()))

        templates_dir = src_cfg_dir / "templates"
        if templates_dir.is_dir():
            for tpl_file in sorted(templates_dir.glob("*.yaml")):
                if tpl_file.is_file():
                    config_files_to_pack.append((f"config/templates/{tpl_file.name}", tpl_file.read_bytes()))

        env_bytes = _render_pack_env(shared_master_key, write_enabled=opts.write_enabled).encode("utf-8")
        readme_bytes = _README_IMPORT_TEXT.encode("utf-8")

        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(".env", env_bytes)
            zf.writestr("README-IMPORT.txt", readme_bytes)
            zf.write(tmp_db_path, arcname="data/aumo.db")
            for arcname, content in config_files_to_pack:
                zf.writestr(arcname, content)

    try:
        self_check_ok = _self_check_pack(tmp_zip, counts)
        tmp_zip.replace(out_path)
    except Exception:
        if tmp_zip.exists():
            tmp_zip.unlink()
        raise

    return {
        "zip_path": str(out_path),
        "size_bytes": out_path.stat().st_size,
        "sha256": _sha256_file(out_path),
        "counts": counts,
        "config_files": len(config_files_to_pack),
        "self_check_ok": self_check_ok,
    }


def sync_team_pack(
    settings: AumoSettings,
    target_db: Database,
    target_secrets: SecretsProvider,
    pack_zip: Path,
    *,
    sync_config: bool = True,
) -> dict[str, Any]:
    """Incrementally sync shared accounts, profiles, templates, and config from a team pack.

    Never modifies local `.env`, `apps`, `app_platform_assets`, `runs`, `run_steps`,
    `tools_configs`, `audit_logs`, `data/tools-engine-session.enc`, or local `write_policy.enabled`.
    """
    zip_path = Path(pack_zip).resolve()
    if not zip_path.is_file():
        raise ValidationBlockedError(f"Team pack archive not found: {zip_path}")

    target_db.ensure_initialized()

    with tempfile.TemporaryDirectory(prefix="aumo-team-sync-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        config_entries: list[tuple[PurePosixPath, bytes]] = []

        with zipfile.ZipFile(zip_path, "r") as zf:
            member_names = zf.namelist()
            for name in member_names:
                _validate_zip_member(name)
            name_set = set(member_names)
            if ".env" not in name_set or "data/aumo.db" not in name_set:
                raise ValidationBlockedError("Invalid team pack: missing .env or data/aumo.db")

            pack_env = _parse_env_text(zf.read(".env").decode("utf-8"))
            pack_master_key = pack_env.get("AUMO_MASTER_KEY", "")
            if not pack_master_key:
                raise CryptoError("Invalid team pack: .env is missing AUMO_MASTER_KEY")

            pack_db_path = tmp_root / "pack.db"
            pack_db_path.write_bytes(zf.read("data/aumo.db"))

            if sync_config:
                for name in member_names:
                    pure = PurePosixPath(name)
                    if name.endswith("/") or len(pure.parts) < 2 or pure.parts[0] != "config":
                        continue
                    is_root_cfg = len(pure.parts) == 2 and pure.parts[1] in _ROOT_CONFIG_FILES
                    is_tpl_yaml = (
                        len(pure.parts) == 3
                        and pure.parts[1] == "templates"
                        and pure.parts[2].endswith(".yaml")
                    )
                    if is_root_cfg or is_tpl_yaml:
                        config_entries.append((pure, zf.read(name)))

        pack_db = Database(pack_db_path)
        pack_secrets = SecretsProvider(EnvMasterKeyProvider(pack_master_key))

        pack_labels = _read_source_account_labels(pack_db)
        label_map, _id_map, accounts_synced, secrets_synced = _copy_accounts_and_secrets(
            pack_db,
            pack_secrets,
            target_db,
            target_secrets,
            include_browser_sessions=True,
        )
        profiles_synced, bindings_synced = _copy_profiles(
            pack_db,
            target_db,
            label_map,
            source_account_labels=pack_labels,
        )
        atoms_synced, bundles_synced = _copy_templates(pack_db, target_db)

    synced_config_paths: list[str] = []
    preserved_write_enabled: bool | None = None
    if sync_config and config_entries:
        cfg_dir = settings.config_dir
        cfg_dir.mkdir(parents=True, exist_ok=True)
        local_aumo_yaml = cfg_dir / "aumo.yaml"
        preserved_write_enabled = _read_local_write_enabled(local_aumo_yaml)

        for pure, raw_bytes in config_entries:
            rel_parts = pure.parts[1:]
            dest = cfg_dir.joinpath(*rel_parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if rel_parts == ("aumo.yaml",):
                text = raw_bytes.decode("utf-8")
                effective_write = preserved_write_enabled if preserved_write_enabled is not None else False
                merged = _rewrite_aumo_yaml_write_enabled(text, effective_write)
                dest.write_text(merged, encoding="utf-8")
            else:
                dest.write_bytes(raw_bytes)
            synced_config_paths.append(pure.as_posix())

    return {
        "zip_path": str(zip_path),
        "accounts_synced": accounts_synced,
        "secrets_synced": secrets_synced,
        "profiles_synced": profiles_synced,
        "bindings_synced": bindings_synced,
        "template_atoms_synced": atoms_synced,
        "template_bundles_synced": bundles_synced,
        "config_files_synced": synced_config_paths,
        "preserved_write_enabled": preserved_write_enabled,
    }
