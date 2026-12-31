---
platform: kwai
role: network
primary_channel: browser_playwright_only
fallback_channel: none
auth_tier: 2
---

# Kwai Network Browser Contract Reference

> No public overseas publisher management API exists. All operations use Playwright for Python against `/rest/ssp/*` endpoints under the authenticated session.

## 1. Overview & Channel Matrix

| Layer | Endpoint (Browser Session) | Notes |
| :--- | :--- | :--- |
| L1 App Meta Lookup | `/rest/ssp/app/meta/info` | Fetches GP `iconLink` |
| L1 Industry Tree | `/rest/ssp/app/industry/tree` | Select leaf node dynamically |
| L1 App Create | `POST /rest/ssp/app/add` | Hash route `#/applicationManage/appList` |
| L2 Placement List | `/rest/ssp/app/pos/list` | Scoped by `appId` |
| L2 Placement Create | `POST /rest/ssp/app/pos/add` | Portrait `interstitial` & `rewarded` only |

## 2. Auth & Rate Limits

- **Browser (Tier 2)**: Email/password login (`/pass/ksi18n/web/login/emailPassword`) silently managed by `AuthMiddleware` + `SingleFlightLock`.
- Risk-triggered slider captcha or QR verification (`qr_verification_required`) pauses only the affected account (exit 10).

## 3. L1 App Operations & Policy Defaults

- Required fields: `appName`, `osType=1` (Android), `linkUrl` (Google Play URL), `bundleName` (package name), `iconLink`, `industry` (leaf node), `accessType=2` (SDK).
- No edit-app endpoint exists.

## 4. L2 Placement Operations

- **Supported Formats**: Android portrait **`INTERSTITIAL` (`knAdType=3`)** and **`REWARDED` (`knAdType=2`)** only.
- **Strict Minimal Body**: `{ "appId": <id>, "posName": "<name>", "knAdType": 2|3, "playDirect": 1 }`.
  - `accessType=2` is inherited from parent App — **do NOT send it in placement body**.
  - **No Bidding, HVA, or floor price fields exist** — reject them at pre-write guard.
- No edit, delete, or toggle endpoints exist.

## 5. L3 Aggregator Binding Mapping

- **TopOn (`nw_firm_id=77`)**: App `{ "app_id": "<app_id>", "app_token": "<app_token>" }`.
  - **Account-level ID MUST be `publisher_id`, NOT `userId`**.
- **MAX**: Excluded from default bundles.
- **AdMob**: Not supported.

## 6. Field & Enum Dictionary

| Field | Values | Meaning |
| :--- | :--- | :--- |
| `osType` | `1` | Android |
| `accessType` | `2` | SDK (parent App only) |
| `knAdType` | `2` / `3` | Rewarded / Interstitial |
| `playDirect` | `1` | Enabled |

## 7. Error Codes & Recovery Matrix

| Symptom | Class | Recovery Action |
| :--- | :--- | :--- |
| `session_expired` | `session_expired` | Tier 2 silent re-login |
| `qr_verification_required` / slider | `credential_invalid` (exit 10) | Scoped single-account human challenge |

## 8. Built-In Hard-Pitfall Guards

1. **Enforce `publisher_id` over `userId`** when exporting account metadata to TopOn.
2. **Reject unsupported formats** (`app_open`, `native`, `banner`, `mrec`) and any bidding/HVA/floor fields.
3. **Strip `accessType` from `pos/add` payload**.

## 9. Sanitized Minimal Payloads

```json
// L2 Create Interstitial Placement (POST /rest/ssp/app/pos/add)
{
  "appId": 123456,
  "posName": "GP_topon_int_1",
  "knAdType": 3,
  "playDirect": 1
}
```
