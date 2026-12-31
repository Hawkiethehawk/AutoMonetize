---
platform: mintegral
role: network
primary_channel: management_api
fallback_channel: browser_playwright
auth_tier: 0 / 2
---

# Mintegral Network API Reference

## 1. Overview & Channel Matrix

| Layer | Primary Channel (API) | Fallback (Playwright for Python) |
| :--- | :--- | :--- |
| L1 App Create | `POST https://dev.mintegral.com/app/open_api_create` (**NO `/v2`!**) | Fastpage `POST /forward/fastpage-developer` |
| L1 App List | `GET https://dev.mintegral.com/app/open_api_list` | `POST /app/mv_lists` + `GET /app/detail?app_id=...` |
| L2 Placement Create / Edit / Delete | `POST /v2/placement/open_api_create` / `edit` / `delete` | `POST /placement/set_placement` |
| L2 Unit Create / Edit / Delete | `POST /v2/unit/open_api_create` / `edit` / `/unit/open_api_delete` | `POST /unit/set_unit` |

## 2. Auth & Rate Limits

- **API (Tier 0)**: `skey` + MD5 signature (`md5(secret + md5(timestamp))`, clock drift tolerance `±300s`). Stored encrypted in `account_secrets`.
- **Browser Fallback (Tier 2)**: Stored login credentials + `storageState`; silent re-login via `AuthMiddleware` + `SingleFlightLock`.
- **Note**: General docs list success code `0`, but actual create/list endpoints return **`200`** — accept both `0` and `200` with explicit JSON schema check.

## 3. L1 App Operations & Policy Defaults

- Required fields on `POST /app/open_api_create`: `app_name`, `os` (`ANDROID` | `IOS`), `package`, `is_live_in_store` (`1`), `store_url`, `coppa` (**API: `0`=non-COPPA, `1`=COPPA**).
- No official edit-app API exists.
- Browser dedup **must** call `POST /app/mv_lists` + `GET /app/detail?app_id=...` because list table omits full package name. **Sanitize `detail` response** before logging/persisting (never persist `security_key`).

## 4. L2 Placement & Unit Operations

Two-level hierarchy: **Placement** (parent) -> **Unit** (child). Creating a Placement can inline `hb_unit_name` (single bidding unit) or `unit_names` (traditional multi-unit).
- **Supported Formats**: `new_interstitial`, `rewarded_video`, `native`, `banner`, `splash_ad`, `static_interstitial`, `automatic_rendering_native`.
- **Delete order**: Must delete child **Unit(s)** before deleting parent **Placement** (otherwise returns `-15004`).
- **Per-format hard quota**: **10 units per format per app** (`splash_ad` max 10, `new_interstitial` max 10). Pre-check remaining capacity before creating.
- **Native `mix_format` support**:
  - `mix_format=3`: splash-mixed-interstitial inside `new_interstitial`
  - `mix_format=4`: pure splash (`splash_ad`)
  - `mix_format=-1`: regular interstitial (`new_interstitial`)

## 5. L3 Aggregator Binding Mapping

- **TopOn (`nw_firm_id=6`)**: App `{ "appid": "<app_id>", "appkey": "<app_key>" }`; Unit `{ "unit_id": "<unit_id>", "placement_id": "<placement_id>" }`.
- **MAX (`MINTEGRAL_BIDDING` / `MINTEGRAL_NATIVE_BIDDING`)**: Must pass child `unit_id`, **real `placement_id`** in `extraParameters.ad_network_optional_placement_id`, and **`skey`** in `ad_network_app_key`. Missing either field is rejected.
- **AdMob**: Requires 4 fields in `adUnitConfigurations` (App Key, App ID, Placement ID, Ad Unit ID).

## 6. Enum Inversion Table (CRITICAL)

| Semantic | API (`open_api_create`) | Browser UI (Fastpage) |
| :--- | :---: | :---: |
| Non-COPPA (default) | `0` | `2` |
| COPPA (child-directed) | `1` | `1` |
| Success code | `200` (endpoints) / `0` (doc) | `200` |

## 7. Error Codes & Recovery Matrix

| Code / Error | Class | Recovery Action |
| :--- | :--- | :--- |
| `-15004` on placement delete | `validation_blocked` | Delete child units first, then placement |
| `Failed to add new placement` | `platform_quota_exceeded` | Check 10-per-format quota; never reuse across unrelated placements |
| `401` / signature expired | `retryable` | Check system clock (±300s) and regenerate MD5 signature |
| Browser `session_expired` | `session_expired` | Tier 2 silent re-login via `AuthMiddleware` |

## 8. Built-In Hard-Pitfall Guards

1. **COPPA bidirectional mapper**: Never pass raw UI values (`2`) to API or API values (`0`) to UI.
2. **`/app/open_api_create` has NO `/v2` prefix** (unlike `/v2/placement/*` and `/v2/unit/*`).
3. **`target_ecpm` is NOT a hard floor**: Aggregator waterfall still enforces `floor >= 0.1` (or `0`).
4. **10+10 capacity & role isolation guard**: Pre-compute format slot budgets before creating; block assigning one `placement_id/unit_id` to multiple active TopOn placements.
5. **Strip `id=` prefix** from package names scraped from store URLs.

## 9. Sanitized Minimal Payloads

```json
// L1 Create App (POST /app/open_api_create)
{
  "app_name": "Example Game",
  "os": "ANDROID",
  "package": "com.example.game",
  "is_live_in_store": 1,
  "store_url": "https://play.google.com/store/apps/details?id=com.example.game",
  "coppa": 0
}
```
```json
// L2 Create Placement + Bidding Unit (POST /v2/placement/open_api_create)
{
  "app_id": 123456,
  "placement_name": "GP_applovin_int_old_0",
  "ad_type": "new_interstitial",
  "integrate_type": "sdk",
  "hb_unit_name": "GP_applovin_int_old_0"
}
```
