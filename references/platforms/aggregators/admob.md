---
platform: admob
role: aggregator_and_network
primary_channel: official_oauth_rest_api
fallback_channel: none_browser_forbidden
auth_tier: 1
---

# AdMob Aggregator & Network API Reference

> **Hard Policy**: Local browser automation against AdMob web console is **permanently forbidden**. All automated actions use the official Google AdMob REST API (`v1`, `v1beta`, `v1alpha`).

## 1. Overview & Channel Matrix

| Layer | Endpoint & Version | OAuth Scope | Notes |
| :--- | :--- | :--- | :--- |
| Account Verify | `GET /v1/accounts` | `admob.readonly` / `admob.monetization` | Match exact `pub-0000000000000000` |
| Adapter Matrix | `GET /v1beta/accounts/{pub}/adSources` & `/adapters` | `admob.monetization` | Dynamically fetched & cached per account |
| L1 App List/Create | `GET/POST /v1beta/accounts/{pub}/apps` | `admob.monetization` (Limited Access) | Create only; no update/icon/COPPA/unlink |
| L2 Standard Ad Unit | `GET/POST /v1beta/accounts/{pub}/adUnits` | `admob.monetization` | 7 formats; no min-eCPM API; no toggle |
| L2 Batch Delete Units | `POST /v1alpha/accounts/{pub}/adUnits:batchDelete` | `admob.monetization` | Max 500 units per call |
| L2 Waterfall Unit | `GET/POST /v1alpha/accounts/{pub}/adMobNetworkWaterfallAdUnits:batchCreate` | `admob.monetization` | Supports `globalFloorMicros` |
| L2 Google Bidding Unit | `GET/POST /v1alpha/accounts/{pub}/googleBiddingAdUnits:batchCreate` | **`admob.googlebidding.readwrite`** | Per-account toggle; `INTERSTITIAL`/`NATIVE`/`REWARDED` only (no `APP_OPEN`/`BANNER`) |
| L3 Ad Unit Mappings | `GET/POST /v1beta/accounts/{pub}/adUnits/{unit}/adUnitMappings` & `:batchCreate` | `admob.monetization` | Replaces separate app-level network bind |
| L3 Mediation Groups | `GET/POST /v1beta/accounts/{pub}/mediationGroups` + **`PATCH /v1beta/.../mediationGroups/{id}`** | `admob.monetization` | General PATCH supports add/rebind/unbind/price |

## 2. Auth & Rate Limits

- **OAuth 2.0 (Tier 1)**: `client_secret` + `refresh_token` stored encrypted in `account_secrets` (`secret_kind=oauth_token`). Access tokens are cached **in-memory** (avoids Windows file ACL cache errors) and auto-refreshed 5 minutes before expiry.
- **Standard Unit Quota**: Hard platform limit of **20 standard units per app per 24 hours** (`HTTP 429 RESOURCE_EXHAUSTED`). Treat quota exhaustion as **per-app skip**, never abort sibling apps.

## 3. L1 App Operations & Policy Defaults

- `POST /v1beta/accounts/{pub}/apps`:
  - Required: `platform: "ANDROID"`, `linkedAppInfo: { appStoreId: "<pkg>", androidAppStores: ["GOOGLE_PLAY_APP_STORE"] }`.
  - Optional: `manualAppInfo.displayName` (1–80 chars, English/ASCII preferred).
- **Limitations**: Store linking is **irreversible**; app cannot be deleted via API; `appApprovalState: "IN_REVIEW"` is normal immediately after creation. Preserve full `ca-app-pub-0000000000000000~0000000000` string including leading zeros.

## 4. L2 Ad Unit Operations

- **Supported Formats**: `APP_OPEN`, `BANNER`, `INTERSTITIAL`, `NATIVE`, `REWARDED`, `BANNER_INTERSTITIAL`, `REWARDED_INTERSTITIAL`.
- **Standard Units**: No minimum eCPM read/write API; reject floor arguments on standard unit create calls.
- **Waterfall Units (`v1alpha`)**: Pass `mappingSetting.primaryAdUnitId` and `cpmFloorSettings.globalFloorMicros` (`Decimal * 1_000_000` integer string). Order tiers ascending (e.g., `$60 -> $500`).
- **Google Bidding Units (`v1alpha`)**: Behind explicit per-account toggle. By default (D6), regular-game 15 Bidding units are created manually in AdMob console and pasted back as `operator_reported` without calling AdMob readback API.

## 5. L3 Ad Unit Mappings & Mediation Groups

- **Mappings (`adUnitMappings:batchCreate`)**: Numeric `adUnitConfigurations` keys are resolved dynamically from the account's live `adSources/{id}/adapters` cache (never rely on a stale single-account static file). No update/delete mapping API exists.
- **Mediation Groups (`create` & general `PATCH`)**:
  - Supports `displayName`, `targeting` (`platform`, `format`, `adUnitIds`, `targetedRegionCodes`/`excludedRegionCodes`), `state` (`ENABLED`/`DISABLED`), and `mediationGroupLines`.
  - General `PATCH /v1beta/accounts/{pub}/mediationGroups/{id}?updateMask=...` handles adding, rebinding, removing/disabling, and repricing single third-party lines while preserving untouched lines and targeting.
  - Note: API cannot set "user value / average eCPM" targeting segments (manual UI step only).

## 6. Field & Enum Dictionary

| Field | Values / Format | Notes |
| :--- | :--- | :--- |
| `appId` | `ca-app-pub-{16-digit}~{10-digit}` | Always output in full |
| `adUnitId` | `ca-app-pub-{16-digit}/{10-digit}` | Always output in full; never confuse `~` and `/` |
| `cpmMode` | `LIVE` / `MANUAL` | Waterfall uses `MANUAL` + `cpmMicros` |
| `state` | `ENABLED` / `DISABLED` | Default `ENABLED` on new groups |

## 7. Error Codes & Recovery Matrix

| HTTP / Status | Class | Recovery Action |
| :--- | :--- | :--- |
| `401` | `session_expired` | Tier 1 OAuth refresh once; if `invalid_grant`, raise `credential_invalid` |
| `403` on `apps.create` | `validation_blocked` | Limited Access not approved for this publisher; isolate account |
| `403` on `googleBiddingAdUnits` | `validation_blocked` | Missing `admob.googlebidding.readwrite` scope; fall back to manual paste-in |
| `429 RESOURCE_EXHAUSTED` | `platform_quota_exceeded` | Per-app 20/24h cap; skip app and continue remaining apps |

## 8. Built-In Hard-Pitfall Guards

1. **Publisher consistency guard**: Every `adUnitId` bound under an app must share the exact `pub-` prefix of that app's `appId`. Never infer `admob_app_id` from third-party directory cache when handling dual mediation.
2. **Browser permanently banned**: Adapter contains zero Playwright code paths for AdMob.
3. **Full ID formatting**: Receipts and reports always preserve full `ca-app-pub-{pub}~{app}` and `ca-app-pub-{pub}/{unit}`.
4. **AdMob Network line mapping omission**: Returned `mediationGroupLines` for AdMob Network may omit `adUnitMappings`; do not treat as failure.
5. **No main-unit floor nagging**: Do not emit manual floor TODOs for mediation carrier main units.

## 9. Sanitized Minimal Payloads

```json
// L1 Create App (POST /v1beta/accounts/pub-0000000000000000/apps)
{
  "platform": "ANDROID",
  "manualAppInfo": { "displayName": "Example Game" },
  "linkedAppInfo": {
    "appStoreId": "com.example.game",
    "androidAppStores": ["GOOGLE_PLAY_APP_STORE"]
  }
}
```
```json
// L3 General PATCH Mediation Group (PATCH .../mediationGroups/{id}?updateMask=mediationGroupLines)
{
  "mediationGroupLines": {
    "line_new_key": {
      "displayName": "network_bidding",
      "adSourceId": "5450213213286189855",
      "cpmMode": "LIVE",
      "state": "ENABLED",
      "adUnitMappings": { "id_0": "mapping_resource_name" }
    }
  }
}
```
