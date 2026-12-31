`Status: approved (2026-12-30)`

# AuMo v2 Clean-Room Architecture Specification

## 1. Goals & Scope

AuMo v2 is a clean-room refactor replacing the bloated legacy dual-repository setup with a single-stack Python 3.12+ modular automation engine suitable for internal company-wide deployment.

- **Single runtime stack (D3b)**: Python 3.12+ (`FastAPI`, `Typer`, `Pydantic v2`, `httpx`, `cryptography`, `keyring`, `PyYAML`, `Playwright for Python`). Zero Node.js runtime requirement for end users.
- **Zero hardcoded business data (D1)**: Company domains, Feishu Bitable IDs, account aliases, product IDs, and templates live externally in `.env` and `config/`.
- **Unified cross-platform secrets (D2)**: AES-256-GCM envelope encryption backed by OS Keyring (single-machine) or `AUMO_MASTER_KEY` (container/server), plus passphrase-encrypted export/import bundles. Built-in AdMob adapter replaces external repository bridging.
- **Clean-room 12-table SQLite schema (D3)**: Normalized relational tables with no giant workflow JSON blobs and no dead legacy tables.

## 2. Locked Decisions Summary

| ID | Decision |
| :---: | :--- |
| D1 | Single-machine first, stateless/containerizable boundaries reserved for Phase 2 shared server. Zero hardcoded business data. |
| D2 | Merge AdMob executor into `src/aumo/platforms/admob/`. Unified AES-256-GCM vault with Keyring + Env backends. |
| D3 | Clean-room 12-table schema + read-only offline `migrate-legacy` tool (in-memory decrypt & re-encrypt). Archive legacy DB. |
| D3b | Independent clean-room repository, pure Python 3.12+ + Playwright for Python; WebUI prebuilt static assets. |
| D4 | Pangle hybrid route (L1 Browser + verify L2 API visibility in sub-account once before locking L2 in Milestone 2). |
| D5 | MAX full API adapter & Reference (Bidding + Waterfall + `cpm`/`bid_floors` + country targeting + `api_auto` wave toggling). |
| D6 | AdMob API App create + paste-in 15 Bidding units (`v1alpha` behind toggle) + general `PATCH mediationGroups`. |
| D7 | TopOn REST primary + Portal fallback (strip unstable MCP write path). 3 aggregators + 9 active networks. |
| D8 | Regular games support dual MAX profiles (multi-entity profiles configured externally in `config/profiles.yaml`), Feishu column first, configurable default. |
| D9 | Atomic 3 aggregators + dual mediation waits for L2 AdMob carrier units before parallel Tools; reward-game traffic groups split into Base 9 + regional extensions; native cross-network `mix_format`. |
| D10 | Pluggable Tools Engine compiler registry: V3 + V4 + V5 write compilers + V6+ extension point + 18 historical pitfall guards. |
| D11 | Risk-tiered gates: new pure-create = single Gate 0 confirmation then fully automated; modify/delete/in-place update = pre-write Diff confirmation. |
| D12 | Minimalist `3 + 2` WebUI (Accounts + 5-Layer Templates + `monety` Monitoring, plus lightweight read-only App Ledger & Audit Logs). |

## 3. Unidirectional Layer Dependency Graph

```text
Layer 6: cli/, api/
Layer 5: engine/, monety/
Layer 4: templates/
Layer 3: platforms/, tools_engine/
Layer 2: intake/, auth/
Layer 1: storage/
Layer 0: core/
```

Rules enforced by `tests/test_layer_dependencies.py`:
- `core` imports nothing from other `aumo` packages.
- `storage` imports only `core`.
- `auth` and `intake` import only `core` and `storage`.
- `platforms` and `tools_engine` import only `core`, `auth`, and `storage`. Sibling platform adapters never import each other directly.
- `templates` imports only `core` and `storage`.
- `engine` and `monety` import only Layers 0–4.
- `cli` and `api` sit at the top and wire Layers 0–5 together.

## 4. 12 Normalized SQLite Tables

1. `accounts`: Unified registry across all aggregators and ad networks (`UNIQUE(platform, label)`).
2. `account_secrets`: AES-256-GCM envelopes keyed by `(account_id, secret_kind)` with `key_version` and `revision`.
3. `account_profiles`: Category/business-line profile definitions (e.g., utility, reward game, regular game variants).
4. `account_profile_bindings`: Explicit `profile_id x platform -> account_id` mapping for multi-entity setups.
5. `apps`: App asset ledger (`package_name UNIQUE`, `product_id`, `internal_code`, `domain`, `icon_url`, `is_delisted`).
6. `app_platform_assets`: Normalized L1/L2/L3 IDs and relationships (`l1_app|l2_unit|l3_source|l3_binding|l3_group`, `mix_format`).
7. `template_atoms`: Versioned 5-layer atomic specs (`l1_account_profile`, `l2_placement`, `l3_traffic_group`, `l4_source_floor`, `l5_tools_space`).
8. `template_bundles`: Composable blueprints referencing atom keys/versions.
9. `runs`: Execution plans keyed by single `plan_id` (replaces fragmented hash gates).
10. `run_steps`: Fine-grained per-`(app, layer, platform, unit)` state, idempotency fingerprint, and external blocker metadata.
11. `tools_configs`: Tools Engine V3–V5 landed configs and `verify_url`.
12. `audit_logs`: Redacted operational audit trail (zero plaintext secrets).

## 5. Parallel Execution Model

```text
Phase 0 (intake: read-only Feishu + GP metadata)
  -> Gate 0 (single summary confirmation for new apps)
  -> L1 (upsert app ledger + parallel aggregator/network app creation)
  -> L2 (aggregator placements/units; MAX wave api_auto toggling)
  -> Emit pure contract `L2_PLACEMENTS_READY`
       || Branch A: Tools Engine (pluggable V3/V4/V5 compiler + guards)
       || Branch B: L3 network placements -> bindings / traffic groups / sources / floors / mediation PATCH
  -> Final summary receipt & copy blocks
```

## 6. CLI Contract & Deterministic Exit Codes

All `aumo <domain> <action> --json` commands return a uniform `CliResult`:
```json
{
  "status": "ok|waiting_human|blocked|uncertain|error",
  "plan_id": null,
  "summary": {},
  "next_action": null,
  "external_blockers": [],
  "artifacts": []
}
```
Exit codes: `0` OK, `10` waiting_human (scoped external blocker), `20` validation blocked, `30` uncertain (read-only reconcile required), `1` system error.

## 7. Security & Redaction Rules

- Default write policy is read-only (`AUMO_WRITE_ENABLED=false`).
- Secrets are wrapped in `RedactedSecret` whose `__str__`/`__repr__` always outputs `<REDACTED>`.
- Post-write disconnect invariant: once a mutating request leaves the process, 401/timeout triggers re-auth + read-only `reconcile`, never blind `POST` replay.
- Legacy migration opens legacy SQLite strictly with `?mode=ro` URI and decrypts strictly in memory.
