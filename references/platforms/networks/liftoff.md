---
platform: liftoff
role: network
primary_channel: publisher_management_api_v1_3
fallback_channel: graphql_browser_appopen_only
auth_tier: 1 (API) / 3 (Okta OTP for Browser appopen)
---

# Liftoff (Vungle) Network API & GraphQL Reference

## 1. Overview & Channel Matrix

| Layer | Primary Channel | Notes |
| :--- | :--- | :--- |
| Auth Token | `GET https://publisher-api.vungle.com/v2/auth` | Exchanges `x-api-key` for short-lived JWT (Tier 1) |
| L1 App Create/List | `POST/GET https://publisher-api.vungle.com/api/v1/applications` | **90s timeout** (create frequently exceeds 20s) |
| L2 Placement (I/R/B/MREC/N) | `POST/GET https://publisher-api.vungle.com/api/v1/placements` | Returns immutable `referenceID` |
| L2 Placement (`appopen`) | Browser GraphQL (`pub-gateway-api.vungle.com/manage/query`) | `createPlacement` — **API does NOT support creating `appopen`** |

## 2. Auth & Rate Limits

- **API (Tier 1)**: `x-api-key` exchanged for JWT via `AuthMiddleware` with 5-minute lead refresh.
- **Browser (Tier 3)**: Okta OIDC login (`/api/v1/authn`) triggers `MFA_REQUIRED` email OTP. Automation **automatically clicks "Send Code"** once and raises `liftoff_okta_otp` (exit 10); user supplies 6-digit OTP (used once, discarded immediately, never stored).

## 3. L1 App Operations & Policy Defaults

- Required fields: `platform: "android"`, `name`, `isCoppa: false`, `store: { id: "<pkg>", category: "Games" | "Non-Gaming", url: "<GP_URL>" }`.
- **Category Constraint**: Only `"Games"` and `"Non-Gaming"` are accepted! Passing Google Play subcategories (e.g., `Tools`, `Puzzle`, `Casual`) triggers `HTTP 406 / category_type`.
- **`app-ads.txt` Validation**: If the store developer website lacks the matching DIRECT line, API returns `HTTP 400`. **Read and surface up to 8 KiB of the error response body** (never swallow it!) and raise scoped `liftoff_app_ads_txt` blocker (exit 10).

## 4. L2 Placement Operations

- **20-Placement Hard Quota per App**: Liftoff has NO delete API; only `Active` / `Inactive` states exist and **deactivating does NOT free quota**. Pre-check total count (active + inactive) before creating.
- **Bidding vs Flat CPM**: `isHBParticipation` and `isFlatCPMEnabled` are mutually exclusive. Prices use `cpmFloor` or `flatCPM` (`default` + `geo`).
- **Banner**: `adRefreshDuration` (`10–240`), `isRefreshEnabled`. **Browser UI pitfall**: Banner edit page renders 2 switches — switch #1 is *Ad Refresh*, switch #2 is *In-App Bidding*.
- **Reactivation Pitfall**: GraphQL `updatePlacement` deactivation can reset `isHBParticipation=false`. Always explicitly re-enable `isHBParticipation=true` when reusing an inactive placement.

## 5. L3 Aggregator Binding Mapping

- Always bind using the **immutable `referenceID`** (NOT internal UUID).
- **TopOn (`nw_firm_id=13`)**: App `{ "app_id": "<liftoff_app_id>" }`; Unit `{ "placement_id": "<referenceID>" }`.
- **MAX (`VUNGLE_BIDDING`)**: I/R/N via API; `APPOPEN` via Browser/optional template toggle.
- **AdMob**: Application ID + Placement Reference ID (all 6 formats including App Open).

## 6. Field & Enum Dictionary

| Field | Values | Notes |
| :--- | :--- | :--- |
| `store.category` | `"Games"` / `"Non-Gaming"` | Reject any GP subcategory |
| `isHBParticipation` | `true` / `false` | Mutually exclusive with `isFlatCPMEnabled` |
| `referenceID` | immutable string | Always export to aggregators |

## 7. Error Codes & Recovery Matrix

| HTTP / Error | Class | Recovery Action |
| :--- | :--- | :--- |
| `400` (`app-ads.txt`) | `liftoff_app_ads_txt` (exit 10) | Parse & return exact missing DIRECT line |
| `406 category_type` | `validation_blocked` | Normalize category to `Games` or `Non-Gaming` |
| `MFA_REQUIRED` | `liftoff_okta_otp` (exit 10) | Auto-click send code, prompt single-use 6-digit OTP |
| Quota `>= 20` | `platform_quota_exceeded` | Contact AM; do not blindly retry |

## 8. Built-In Hard-Pitfall Guards

1. **Strict category normalizer**: Map every category to `Games` or `Non-Gaming`.
2. **90s HTTP timeout** on `POST /api/v1/applications`.
3. **Preserve HTTP 400 body (up to 8 KiB)** to surface exact missing `app-ads.txt` entry.
4. **Pre-create 20-placement cap check** counting both active and inactive placements.
5. **Force `isHBParticipation=true`** on reactivation of inactive bidding placements.
6. **Semantic label targeting** for Banner *In-App Bidding* switch (never click switch index `0`).

## 9. Sanitized Minimal Payloads

```json
// L1 Create App (POST /api/v1/applications)
{
  "platform": "android",
  "name": "Example Game",
  "isCoppa": false,
  "store": {
    "id": "com.example.game",
    "category": "Games",
    "url": "https://play.google.com/store/apps/details?id=com.example.game"
  }
}
```
```json
// L2 Create Bidding Placement (POST /api/v1/placements)
{
  "application": "<app_id>",
  "name": "GP_applovin_int_old_0",
  "type": "interstitial",
  "isHBParticipation": true,
  "isFlatCPMEnabled": false
}
```
