"""Clean-room 12-table normalized SQLite schema for AuMo v2."""

from __future__ import annotations

SCHEMA_VERSION = 1

# Exactly 12 normalized tables — no giant workflow JSON blobs, no dead legacy tables.
TABLE_NAMES: tuple[str, ...] = (
    "accounts",
    "account_secrets",
    "account_profiles",
    "account_profile_bindings",
    "apps",
    "app_platform_assets",
    "template_atoms",
    "template_bundles",
    "runs",
    "run_steps",
    "tools_configs",
    "audit_logs",
)

SCHEMA_DDL: str = """
CREATE TABLE IF NOT EXISTS accounts (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    platform            TEXT    NOT NULL,
    role                TEXT    NOT NULL DEFAULT 'both',   -- aggregator | network | both
    label               TEXT    NOT NULL,
    external_account_id TEXT    NOT NULL DEFAULT '',
    auth_mode           TEXT    NOT NULL DEFAULT 'api',    -- api | browser | hybrid | oauth
    status              TEXT    NOT NULL DEFAULT 'active', -- active | disabled | pending_auth
    revision            INTEGER NOT NULL DEFAULT 1,
    metadata_json       TEXT    NOT NULL DEFAULT '{}',
    created_at          TEXT    NOT NULL,
    updated_at          TEXT    NOT NULL,
    UNIQUE (platform, label)
);

CREATE INDEX IF NOT EXISTS idx_accounts_platform ON accounts (platform);

CREATE TABLE IF NOT EXISTS account_secrets (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id      INTEGER NOT NULL REFERENCES accounts (id) ON DELETE CASCADE,
    secret_kind     TEXT    NOT NULL,   -- api_key | sdk_key | report_key | login_password | browser_session | oauth_token | app_key
    key_version     INTEGER NOT NULL DEFAULT 1,
    revision        INTEGER NOT NULL DEFAULT 1,
    envelope_json   TEXT    NOT NULL,   -- AES-256-GCM SecretEnvelope JSON
    updated_at      TEXT    NOT NULL,
    UNIQUE (account_id, secret_kind)
);

CREATE TABLE IF NOT EXISTS account_profiles (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    slug                TEXT    NOT NULL UNIQUE,
    display_name        TEXT    NOT NULL,
    category            TEXT    NOT NULL,   -- utility | reward_game | regular_game | custom
    default_mediation   TEXT    NOT NULL,   -- topon | admob | max | topon+admob
    description         TEXT    NOT NULL DEFAULT '',
    is_default          INTEGER NOT NULL DEFAULT 0,
    metadata_json       TEXT    NOT NULL DEFAULT '{}',
    created_at          TEXT    NOT NULL,
    updated_at          TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS account_profile_bindings (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id      INTEGER NOT NULL REFERENCES account_profiles (id) ON DELETE CASCADE,
    platform        TEXT    NOT NULL,
    account_id      INTEGER NOT NULL REFERENCES accounts (id) ON DELETE RESTRICT,
    priority        INTEGER NOT NULL DEFAULT 0,
    options_json    TEXT    NOT NULL DEFAULT '{}',
    UNIQUE (profile_id, platform)
);

CREATE TABLE IF NOT EXISTS apps (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    package_name    TEXT    NOT NULL UNIQUE,
    product_id      TEXT    NOT NULL DEFAULT '',
    internal_code   TEXT    NOT NULL DEFAULT '',
    app_name        TEXT    NOT NULL DEFAULT '',
    category        TEXT    NOT NULL DEFAULT '',
    store_url       TEXT    NOT NULL DEFAULT '',
    domain          TEXT    NOT NULL DEFAULT '',
    icon_url        TEXT    NOT NULL DEFAULT '',
    is_delisted     INTEGER NOT NULL DEFAULT 0,
    metadata_json   TEXT    NOT NULL DEFAULT '{}',
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_apps_product_id ON apps (product_id);

CREATE TABLE IF NOT EXISTS app_platform_assets (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id                  INTEGER NOT NULL REFERENCES apps (id) ON DELETE CASCADE,
    account_id              INTEGER REFERENCES accounts (id) ON DELETE SET NULL,
    platform                TEXT    NOT NULL,
    asset_layer             TEXT    NOT NULL,   -- l1_app | l2_unit | l3_binding | l3_group | l3_source
    asset_role              TEXT    NOT NULL DEFAULT '',
    external_id             TEXT    NOT NULL,
    external_secondary_id   TEXT    NOT NULL DEFAULT '',
    ad_format               TEXT    NOT NULL DEFAULT '',
    mix_format              TEXT    NOT NULL DEFAULT 'none',
    status                  TEXT    NOT NULL DEFAULT 'active',
    payload_json            TEXT    NOT NULL DEFAULT '{}',
    created_at              TEXT    NOT NULL,
    updated_at              TEXT    NOT NULL,
    UNIQUE (app_id, platform, asset_layer, external_id, asset_role)
);

CREATE INDEX IF NOT EXISTS idx_assets_app_layer ON app_platform_assets (app_id, asset_layer, platform);

CREATE TABLE IF NOT EXISTS template_atoms (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    atom_key        TEXT    NOT NULL,
    layer           TEXT    NOT NULL,   -- l1_account_profile | l2_placement | l3_traffic_group | l4_source_floor | l5_tools_space
    version         INTEGER NOT NULL DEFAULT 1,
    name            TEXT    NOT NULL,
    platform        TEXT    NOT NULL DEFAULT '',
    spec_json       TEXT    NOT NULL DEFAULT '{}',
    is_active       INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    UNIQUE (atom_key, version)
);

CREATE INDEX IF NOT EXISTS idx_template_atoms_layer ON template_atoms (layer, is_active);

CREATE TABLE IF NOT EXISTS template_bundles (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    bundle_key                  TEXT    NOT NULL,
    version                     INTEGER NOT NULL DEFAULT 1,
    name                        TEXT    NOT NULL,
    category                    TEXT    NOT NULL DEFAULT '',
    mediation_platforms_json    TEXT    NOT NULL DEFAULT '[]',
    atom_refs_json              TEXT    NOT NULL DEFAULT '{}',
    is_active                   INTEGER NOT NULL DEFAULT 1,
    created_at                  TEXT    NOT NULL,
    updated_at                  TEXT    NOT NULL,
    UNIQUE (bundle_key, version)
);

CREATE TABLE IF NOT EXISTS runs (
    plan_id         TEXT    PRIMARY KEY,
    mode            TEXT    NOT NULL,   -- create | modify | delete | migrate
    status          TEXT    NOT NULL DEFAULT 'planned', -- planned | confirmed | running | waiting_human | uncertain | completed | failed
    confirmed_at    TEXT,
    request_json    TEXT    NOT NULL DEFAULT '{}',
    summary_json    TEXT    NOT NULL DEFAULT '{}',
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS run_steps (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id             TEXT    NOT NULL REFERENCES runs (plan_id) ON DELETE CASCADE,
    app_package         TEXT    NOT NULL,
    layer               TEXT    NOT NULL,   -- l1 | l2 | l3 | tools
    platform            TEXT    NOT NULL,
    unit_key            TEXT    NOT NULL DEFAULT '',
    status              TEXT    NOT NULL DEFAULT 'pending', -- pending | running | ok | waiting_human | uncertain | failed | skipped
    request_fingerprint TEXT    NOT NULL DEFAULT '',
    blocker_kind        TEXT    NOT NULL DEFAULT '',
    blocker_detail_json TEXT    NOT NULL DEFAULT '{}',
    receipt_json        TEXT    NOT NULL DEFAULT '{}',
    attempt_count       INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT    NOT NULL,
    updated_at          TEXT    NOT NULL,
    UNIQUE (plan_id, app_package, layer, platform, unit_key)
);

CREATE INDEX IF NOT EXISTS idx_run_steps_plan_status ON run_steps (plan_id, status);

CREATE TABLE IF NOT EXISTS tools_configs (
    id                          INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id                      INTEGER NOT NULL REFERENCES apps (id) ON DELETE CASCADE,
    config_version              INTEGER NOT NULL,
    cha                         TEXT    NOT NULL DEFAULT '',
    sub_id                      TEXT    NOT NULL DEFAULT '',
    market_platform             TEXT    NOT NULL DEFAULT '',
    monetize_platform           TEXT    NOT NULL,
    mediation_platforms_json    TEXT    NOT NULL DEFAULT '[]',
    rule_id                     INTEGER,
    remote_config_id            TEXT    NOT NULL DEFAULT '',
    verify_url                  TEXT    NOT NULL DEFAULT '',
    payload_hash                TEXT    NOT NULL DEFAULT '',
    status                      TEXT    NOT NULL DEFAULT 'planned',
    updated_at                  TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tools_configs_app ON tools_configs (app_id, config_version, monetize_platform);

CREATE TABLE IF NOT EXISTS audit_logs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    actor           TEXT    NOT NULL DEFAULT 'system',
    action          TEXT    NOT NULL,
    target_type     TEXT    NOT NULL,
    target_id       TEXT    NOT NULL DEFAULT '',
    status          TEXT    NOT NULL,
    detail_json     TEXT    NOT NULL DEFAULT '{}',
    created_at      TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_logs_created ON audit_logs (created_at);
"""
