---
platform: dt_exchange
role: network
primary_channel: management_api_v1_v2
fallback_channel: none_api_only
auth_tier: 1
---

# DT Exchange (Fyber) Network API Reference

## 1. Overview & Channel Matrix

Base URL: `https://console.fyber.com`

| Layer | Method & Path | Notes |
| :--- | :--- | :--- |
| Auth Token | `POST /api/v2/management/auth` | `management_client_credentials` -> Bearer token (Tier 1) |
| L1 App Create | `POST /api/management/v1/app` | Rejects `category1="Games"` (`HTTP 409`) |
| L2 Placement Create | `POST /api/management/v1/placement` | `Banner`, `Interstitial`, `Rewarded`, `MREC` (**rejects `Native` 409**) |
| L2 Placement Update | **`PUT /api/management/v1/placement`** | Update floors/rename/targeting |

## 2. Auth & Rate Limits

- **Dual-Credential Isolation (CRITICAL)**:
  - **DT Management API**: `client_id`, `client_secret`, `publisher_id` (`secret_kind=api_key`).
  - **TopOn Network `37` Reporting/Binding**: Separate `publisher_id`, `consumer_key`, `consumer_secret` (NEVER swap them!).
- **Strict Daily API Request Quota**: **NEVER scan all apps/placements** in an account health check! Query only targeted `appId`s and immediately circuit-break on `HTTP 400 daily api request limit`.

## 3. L1 App Operations & Policy Defaults

- Required fields: `publisherId`, `name`, `bundle` (package name), `platform: "android"`, `category1`, `coppa: false`. Keep `category2` empty/omitted.
- **Subcategory Rule**: Reject `"Games"` and `category2="GAME"` (`HTTP 409`). Allowed verified game subcategories include `Puzzle`, `Casual`, `Arcade`, `Games - Brain & Puzzle`, `Games - Casual`. (Avoid `Games - Card` / `Games - Board` which return `409`.)

## 4. L2 Placement Operations

- **Supported Formats**: `Banner`, `Interstitial`, `Rewarded`, `MREC`.
- **Unsupported via API**:
  - `Native` -> `HTTP 409` (return `deferred` explicitly; web console only).
  - `App Open` -> unsupported format (use `Interstitial` only when template explicitly requests mixed `intopen`).
- **Config Fields**: `coppa`, `creativeTypes` (`video`/`display`), `bannerRefresh`, `floorPrices` (per-country array e.g. `WW`), `targetingEnabled`, `geo`, `connectivity`, `capping`, `pacing`, `ssrConfig`, `skipability`.

## 5. L3 Aggregator Binding Mapping

- **TopOn (`nw_firm_id=37`)**: Waterfall **`header_bidding_switch=1`** (NOT `5`), unit token key `spot_id`. Shares same-type/same-floor placements across regular/shared slots when template specifies.
- **MAX (`FYBER_BIDDING`)**: Reuses `dt_exchange` account credentials; supports `INTER`, `REWARD`, `BANNER` (`APPOPEN`, `NATIVE`, `MREC` explicitly `deferred`).
- **AdMob**: Application ID + Placement ID (`B/I/R/N`).

## 6. Field & Enum Dictionary

| Field | Values | Notes |
| :--- | :--- | :--- |
| `platform` | `"android"` / `"ios"` | Lowercase |
| `category1` | e.g., `"Puzzle"`, `"Casual"`, `"Arcade"` | `"Games"` forbidden (`409`) |
| `floorPrices` | `[{"countryCode": "WW", "floorPrice": 10.0}]` | Sub-dime ban (`0 < p < 0.1`) on waterfall |

## 7. Error Codes & Recovery Matrix

| HTTP / Message | Class | Recovery Action |
| :--- | :--- | :--- |
| `400 daily api request limit` | `platform_quota_exceeded` | Circuit-break immediately; stop retrying |
| `409` on `category1="Games"` | `validation_blocked` | Remap to valid subcategory |
| `409` on `Native` placement | `validation_blocked` | Mark `deferred` (console-only) |
| `401` | `session_expired` | Tier 1 Bearer refresh once |

## 8. Built-In Hard-Pitfall Guards

1. **Pre-write block** on `category1="Games"`, `category2="GAME"`, and `Native` placement creation.
2. **No full-account placement scans**; targeted `appId` queries only.
3. **Sub-dime waterfall floor ban** (`0 < floor < 0.1` rejected; unfloored uses `0` or omitted).
4. **Strict credential separation** between DT Management API and TopOn Network `37`.
5. **Daily quota circuit breaker**.

## 9. Sanitized Minimal Payloads

```json
// L1 Create App (POST /api/management/v1/app)
{
  "publisherId": 10001,
  "name": "Example Game",
  "bundle": "com.example.game",
  "platform": "android",
  "category1": "Puzzle",
  "coppa": false
}
```
```json
// L2 Create Interstitial Placement (POST /api/management/v1/placement)
{
  "appId": 20001,
  "name": "GP_applovin_int_old_0",
  "placementType": "Interstitial",
  "coppa": false,
  "floorPrices": [{ "countryCode": "WW", "floorPrice": 10.0 }]
}
```
