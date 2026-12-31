---
platform: pangle
role: network
primary_channel: browser_playwright_l1
l2_channel: pending_d4_live_test
auth_tier: 3
---

# Pangle Network API & Browser Contract Reference

> **Status (D4)**: Management API previously created apps invisible to restricted sub-accounts. **L1 app creation is permanently locked to Browser (Playwright for Python)**. L2 placement creation supports both API and Browser contracts; Phase 0 runs **1 live visibility test** to lock L2 to `api` (preferred, avoids captchas) or `browser` (fallback).
> **MAX Conflict Fix**: `TIKTOK_BIDDING` / `TIKTOK_NATIVE_BIDDING` now always invoke `PangleAdapter` instead of calling a disabled API transport directly.

## 1. Overview & Channel Matrix

| Layer | Browser Contract (Active) | Management API (L2 pending D4 test) |
| :--- | :--- | :--- |
| L1 App Create | `POST /media/api/site/batch_create` | Disabled for L1 (sub-account visibility issue) |
| L2 Placement Create | `POST /media/api/code/create` | `POST /union/media/open_api/code/create` |
| L2 Placement List | `codes_by_page` | `GET /union/media/open_api/code/get` |
| L2 Placement Update | Portal UI | `POST /union/media/open_api/code/update` (rename) |

## 2. Auth & Rate Limits

- **Browser (Tier 3)**: Passport login may trigger slider/graphical captcha and returns masked email for identity check. Reuse saved `storageState` via headless probe first; only pop visible window when truly expired.
- **API (if enabled for L2)**: Static account signature key (Tier 0).

## 3. L1 App Operations & Policy Defaults

- Required fields: `app_name` (weighted length `<= 60`), `app_category_code` (selected dynamically from live industry tree), `download_url` (Google Play URL), `status=2`, `coppa_value` (`-1|0|1`).
- Dedup rule: exclude only unnamed `status=6` Test Apps with empty package name and link.
- **Async code `50007`**: Means async server validation is in progress; **reconcile only, NEVER replay**.
- If list/edit page omits `coppa_value`, record `submitted_unverified` instead of raising failure.

## 4. L2 Placement Operations

- **Supported Formats (`ad_slot_type`)**:
  - `1` = Native
  - `2` = Banner (size restricted to `600x500` or `640x100`)
  - `3` = App Open (`render_type`: `1 | 2 | 3` all valid)
  - `5` = Rewarded (defaults: `reward_name="reward"`, `reward_count=1`, `reward_is_callback=0`)
  - `6` = Interstitial
- **Bidding / Floor**: `bidding_type` (`0`=Waterfall, `1`=S2S Bidding, `2`=C2S Bidding). Waterfall accepts `cpm` + `currency="usd"`.
- No delete or toggle API exists.

## 5. L3 Aggregator Binding Mapping

- **TopOn (`nw_firm_id=50`)**: App `{ "app_id": "<site_id>" }`; supports TopOn `/v3/third_unit` relay for 5 formats.
- **MAX (`TIKTOK_BIDDING` / `TIKTOK_NATIVE_BIDDING`)**: `ad_network_app_id` = site/app ID, `ad_network_ad_unit_id` = slot/code ID.
- **AdMob**: App ID + Ad Placement ID (5 formats).

## 6. Field & Enum Dictionary

| Field | Values | Meaning |
| :--- | :--- | :--- |
| `ad_slot_type` | `1 / 2 / 3 / 5 / 6` | Native / Banner / App Open / Rewarded / Interstitial |
| `bidding_type` | `0 / 1 / 2` | Waterfall / S2S Bidding / C2S Bidding |
| `render_type` (App Open) | `1 / 2 / 3` | Accept all three values in preview & validation |
| `status` (App) | `2` / `6` | Live / Test App |

## 7. Error Codes & Recovery Matrix

| Code / Symptom | Class | Recovery Action |
| :--- | :--- | :--- |
| `50007` | `uncertain` | Async validation; poll read-only, never replay |
| Captcha / masked email | `pangle_captcha` (exit 10) | Scoped single-account human gate; sibling platforms proceed |
| Missing `render_type=3` | Fixed | Explicitly accepted in validator |

## 8. Built-In Hard-Pitfall Guards

1. **NO frontend bundle chunk-hash pinning**: Validate by semantic DOM roles and intercepted API JSON schema, never by minified JS chunk filenames (eliminates recurring breakage on Pangle frontend deploys).
2. **D4 configurable L2 channel**: Controlled by `platform_policies.pangle_l2_mode` (`browser` | `api`).
3. **Sub-dime waterfall floor ban** when `bidding_type == 0`.
4. **Skip credential sync** from TopOn into API vault while L1 remains browser-only.

## 9. Sanitized Minimal Payloads

```json
// L2 Create App Open Slot (Browser POST /media/api/code/create)
{
  "site_id": 1234567,
  "ad_slot_name": "GP_applovin_open_old_0",
  "ad_slot_type": 3,
  "bidding_type": 1,
  "render_type": 3
}
```
