# AuMo v2

Clean-room, modular monetization automation engine for **TopOn**, **AdMob**, **AppLovin MAX**, and 9 active ad networks.

## Design Highlights

- **Pure Python 3.12+ single stack**: FastAPI + Typer + Pydantic v2 + httpx + cryptography + keyring + Playwright for Python (no Node.js runtime required for end users; WebUI assets are prebuilt under `src/aumo/api/static/`).
- **Zero hardcoded business data**: All company domains, Feishu Bitable IDs, team aliases, account profiles, and templates live outside source code in `.env` and `config/`.
- **Unified AES-256-GCM secrets vault**: Cross-platform envelope encryption via OS Keyring (single-machine) or `AUMO_MASTER_KEY` (container/server), plus passphrase-encrypted export/import bundles.
- **12 normalized SQLite tables**: Clean relational schema with zero giant workflow JSON blobs and zero dead tables.
- **Strict unidirectional architecture**: `core -> storage -> auth/intake -> platforms/tools_engine -> templates/engine/monety -> cli/api`.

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

# 4. Launch the embedded 3+2 WebUI console (zero Node.js needed)
.\.venv\Scripts\aumo.exe sys up --host 127.0.0.1 --port 8000
```

The `3 + 2` console includes 3 primary pages (**Accounts & Profiles**, **5-Layer Atomic Template Center**, **Monetization Monitoring**) and 2 lightweight secondary views (**Read-Only App Ledger** with delisted toggle, **System Settings & Audit Logs**). Creation wizards, task boards, SSE task streams, and Tools write forms are intentionally excluded; execution runs deterministically through `aumo run`.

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

See [docs/architecture-v2.md](docs/architecture-v2.md) for the full approved architecture specification and [references/platforms/README.md](references/platforms/README.md) for the platform API reference suite.
