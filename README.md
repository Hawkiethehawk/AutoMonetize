# AutoMonetize

Clean-room, modular monetization automation engine for **TopOn**, **AdMob**, **AppLovin MAX**, and 9 active ad networks.

## Design Highlights

- **Pure Python 3.12+ single stack**: FastAPI + Typer + Pydantic v2 + httpx + cryptography + keyring + Playwright for Python (no Node.js runtime required for end users; WebUI assets are prebuilt under `src/aumo/api/static/`).
- **Zero hardcoded business data**: All company domains, Feishu Bitable IDs, team aliases, account profiles, and templates live outside source code in `.env` and `config/`.
- **Unified AES-256-GCM secrets vault**: Cross-platform envelope encryption via OS Keyring (single-machine) or `AUMO_MASTER_KEY` (container/server), plus passphrase-encrypted export/import bundles.
- **12 normalized SQLite tables + sidecar leases**: Clean relational schema (`data/aumo.db`) paired with a separate cross-process lease/rate-limit sidecar (`data/runtime_leases.db`) enforcing per-platform rate limits.
- **Strict unidirectional 7-layer architecture**: `core -> storage -> auth/intake -> platforms/tools_engine -> templates/engine/monety -> cli/api` (guarded by AST static tests).
- **Built-in speed & resilience**: Shared HTTP Keep-Alive connection pool, per-platform rate-limit isolation, bounded multi-app and MAX-unit concurrency, automatic browser relogin with encrypted `browser_session` write-back (fail-closed on CAPTCHA/2FA/Okta MFA), single-context Pangle batch placement creation, and `partial` resume on delayed network approvals.

## 5-Minute Quick Start (Single Machine)

```powershell
# 1. Create virtual environment and install dependencies
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 2. Initialize local config and env from sanitized examples
Copy-Item .env.example .env
Copy-Item -Recurse config.example config

# 3. Verify environment health (read-only)
.\.venv\Scripts\aumo.exe sys doctor --json

# 4. Manage the embedded WebUI service (windowless pythonw.exe on Windows)
.\.venv\Scripts\aumo.exe start
.\.venv\Scripts\aumo.exe status
.\.venv\Scripts\aumo.exe restart
.\.venv\Scripts\aumo.exe stop
```

`.\.venv\Scripts\aumo.exe sys up --host 127.0.0.1 --port 8000` remains available for foreground startup.

## 4-Page WebUI Console

The prebuilt console focuses on configuration, governance, and asset visibility (creation wizards, task boards, SSE task streams, Tools write forms, and the monetization dashboard page are intentionally excluded):

1. **Accounts**: Platform-grouped sidebar, Publisher ID / email identifier display, per-row secret reveal and copy, automatic multi-capability derivation (API / OAuth / Browser), and enable/disable toggles.
2. **Template Center**: Ordered by workflow (`L1 Account Profiles -> L2 Placements -> L3 Tools Scenes -> L4 Ad Sources & TopOn Traffic Groups -> Bundles`), with in-place atom key rename cascading cleanly into bundles.
3. **App Asset Ledger**: Copyable internal code, product ID, app name, and package name; granular categories (regular game, reward game, PDF, QR, wallpaper, download); and read-only Google Play delisted detection.
4. **System & Audit Logs**: Local-timezone, human-readable audit log timeline and live read-only safety status.

## Deterministic Execution & Fast-Path CLI

Execution runs strictly through deterministic `aumo` CLI commands:

```powershell
# Plan from read-only Feishu demand table (OpenAPI or local lark-cli fallback),
# auto-fetch missing Google Play metadata, and auto-expand networks from bundle
.\.venv\Scripts\aumo.exe run plan --from-feishu game --packages com.example.app --bundle max-v5-regular-game --json

# Confirm Gate 0 and execute (with optional temporary organic policy override)
.\.venv\Scripts\aumo.exe run confirm --plan-id <plan_id> --json
.\.venv\Scripts\aumo.exe run execute --plan-id <plan_id> --wait 180 --verify --json

# One-shot plan + confirm + execute + live read-back for pre-approved templates
.\.venv\Scripts\aumo.exe run apply --packages com.example.app --mediation max --networks bigo --layers l3 --bundle max-v5-regular-game --yes --verify --json

# Pure read-only live verification (no write flag required)
.\.venv\Scripts\aumo.exe run verify --plan-id <plan_id> --json

# Import manually created AdMob Google Bidding units from TSV and bind to MAX
.\.venv\Scripts\aumo.exe admob import-units --package com.example.app --file units.tsv --profile <slug> --bind-max --json
```

Useful plan/apply flags:

- `--no-gp-fetch`: Skip automatic Google Play metadata lookup (e.g., offline environments).
- `--organic-only-31000003` / `--no-organic-only-31000003`: Override Tools V5 organic splash filtering for a single run without mutating templates.
- `--confirm-update-remote-ids <ids>`: Explicitly authorize in-place Tools Engine overwrites after Diff review.
- MAX plans enforce the 6-step order (`1. MAX App -> 2. MAX Units -> 3. Tools -> 4. Network Apps -> 5. Network Placements -> 6. Bind to MAX`), automatically toggling `api_auto` conflict waves and marking `l3 max` as `partial` while delayed networks (e.g., BIGO review or manual AdMob units) are still pending so resuming the same `--plan-id` completes bindings cleanly.

## Offline Legacy Migration (Read-Only)

Migrate accounts, secrets (decrypted strictly in-memory and re-encrypted with AES-256-GCM), registered apps, and template baselines from a legacy installation without modifying legacy files:

```powershell
# Preview counts only (default dry-run)
.\.venv\Scripts\aumo.exe sys migrate-legacy --legacy-root <path-to-legacy-repo> --admob-root <path-to-admob-dir> --topon-private-dir <path-to-clixml-dir> --dry-run --json

# Apply migration into data/aumo.db
.\.venv\Scripts\aumo.exe sys migrate-legacy --legacy-root <path-to-legacy-repo> --admob-root <path-to-admob-dir> --topon-private-dir <path-to-clixml-dir> --apply --json
```

## Multi-Agent Minimal Routing Skills

Install the thin cross-agent routing skills (`aumo-ops` and `aumo-monitor`) across Antigravity, OMP, Kettu, Codex, and Claude Code via NTFS Junction (or POSIX symlink):

```powershell
.\.venv\Scripts\aumo.exe sys skill-install --dry-run --json
.\.venv\Scripts\aumo.exe sys skill-install --apply --json
```

For Kettu Bot operational runs, configure `worktree: false` using the template in [docs/kettu-ops-role.example.md](docs/kettu-ops-role.example.md).

## Read-Only Monetization Monitoring (`monety`)

Monetization analytics run purely read-only via CLI and the `aumo-monitor` skill:

```powershell
.\.venv\Scripts\aumo.exe monety status --output-mode public_redacted --json
.\.venv\Scripts\aumo.exe monety monitors --mediation max --output-mode internal --json
.\.venv\Scripts\aumo.exe monety changes --adx-scope exclude_adx --output-mode internal --json
.\.venv\Scripts\aumo.exe monety report --output-mode public_redacted --format markdown
```

## Shared-Server / Container Mode (Phase 2 Ready)

Set these environment variables when deploying behind a reverse proxy or container:

- `AUMO_KEY_BACKEND=env` and `AUMO_MASTER_KEY=<base64-32-byte-key>`
- `AUMO_API_TOKEN=<bearer-token>` (protects all `/api/*` endpoints except `/api/system/health`)
- `AUMO_CORS_ORIGINS=https://console.example.internal`

## Development Checks

```powershell
.\.venv\Scripts\pytest.exe tests/ -q
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\mypy.exe src
```

See [docs/architecture.md](docs/architecture.md) for the architecture specification and [references/platforms/README.md](references/platforms/README.md) for the platform API reference suite.
