---
platform: bidmachine
role: network
primary_channel: placement_api_v1
fallback_channel: none_api_default
auth_tier: 1
---

# BidMachine Network API Reference (Placement Management v1.0.0)

## 1. Overview & Channel Matrix

Base URL: `https://api-eu.bidmachine.io/api/v1`

| Layer | Method & Path | Notes |
| :--- | :--- | :--- |
| Auth Token | `POST /api/v1/auth` | Basic auth -> token (Tier 1; parse Java `Z[GMT]` timestamps) |
| L1 App | None | Account-level Source + `bundle` (derived read-only from placements) |
| L2 Placement Create | `POST /publisher/sources/{sourceId}/placements` | `interstitial`, `rewarded`, `banner`, `native` (**no `app_open`**) |
| L2 Placement List | `GET /publisher/sources/{sourceId}/placements` | **Cache once per run** (500+ items risk mid-body truncation) |

## 2. Auth & Rate Limits

- **CRITICAL Header Difference**: Pass **bare token** in `Authorization: <token>` — **DO NOT prefix with `Bearer `**.
- Handle `auth` HTTP 200 followed by resource GET `401` explicitly as `resource_unauthorized` (scope/account mismatch).
- Do NOT trigger browser session checks in API mode.

## 3. L1 App Operations & Policy Defaults

- No independent App or Source creation API exists. Apps are implicitly grouped by `(platform, bundle)` under a pre-existing account `sourceId`.

## 4. L2 Placement Operations

- **Supported Formats**: `interstitial`, `rewarded`, `banner`, `native`. (`app_open` unsupported — skip/defer explicitly.)
- **Required Create Fields**: `name`, `platform: "android"`, `bundle`, `adType`, `placementType` (`"bidding"` | `"waterfall"`), `hva: true`. Optional: `pricefloor` (USD).
- Placement IDs are deterministically generated server-side from `name + bundle` (duplicate returns `HTTP 409`).
- **Response quirk**: If `POST` returns `pricefloor: null`, do a single targeted readback before reporting mismatch.
- No update, delete, or toggle API exists.

## 5. L3 Aggregator Binding Mapping

- **Dual-ID Separation (CRITICAL)**:
  - Management API uses numeric **`source_id`** (stored in `accounts.external_account_id`).
  - MAX `BIDMACHINE_BIDDING` requires the account's **fixed Source UUID** (stored in `accounts.metadata.max_source_uuid`) as `ad_network_app_id`.
- **TopOn (`nw_firm_id=65`)**: App `{ "source_id": "<source_id>" }`.
- **AdMob**: Source ID + Placement ID (`B/I/R/N` Bidding).

## 6. Field & Enum Dictionary

| Field | Values | Notes |
| :--- | :--- | :--- |
| `placementType` | `"bidding"` / `"waterfall"` | Default `"bidding"` |
| `hva` | `true` / `false` | Default `true` for bidding templates |
| `adType` | `interstitial` / `rewarded` / `banner` / `native` | `app_open` unsupported |

## 7. Error Codes & Recovery Matrix

| HTTP / Symptom | Class | Recovery Action |
| :--- | :--- | :--- |
| `401` on resource after `auth` 200 | `credential_invalid` | Report `resource_unauthorized` (do not loop auth) |
| `409` on create | `conflict` | Reconcile existing placement by `bundle + name` |
| Mid-body stream drop on `GET` | `uncertain` / `retryable` | Use run-scoped cache; retry read with bounded timeout |

## 8. Built-In Hard-Pitfall Guards

1. **Bare `Authorization` header** (strips accidental `Bearer ` prefix).
2. **Run-scoped single placement list cache** (eliminates repeated 500+ item fetches and truncation failures).
3. **Reject `app_open`** before HTTP dispatch.
4. **Enforce numeric `source_id` (API) vs Source UUID (MAX)** separation.
5. **Sub-dime waterfall floor ban** when `placementType == "waterfall"`.

## 9. Sanitized Minimal Payloads

```json
// L2 Create Bidding Placement (POST /api/v1/publisher/sources/1001/placements)
{
  "name": "GP_applovin_int_old_0",
  "platform": "android",
  "bundle": "com.example.game",
  "adType": "interstitial",
  "placementType": "bidding",
  "hva": true
}
```
