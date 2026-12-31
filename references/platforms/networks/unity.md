---
platform: unity
role: network
primary_channel: unified_platform_public_api_v1
fallback_channel: none_api_only
auth_tier: 0
---

# Unity Ads Network API Reference (Unified Platform v1.0.0)

> Replaces outdated legacy `/monetize/v1/` references. Unity operates exclusively via Unified Platform Public API v1.0.0 (Bidding only).

## 1. Overview & Channel Matrix

Base URL: `https://services.api.unity.com/ads/publisher/public/v1/organizations/{orgId}`

| Layer | Method & Path | Notes |
| :--- | :--- | :--- |
| L1 List Applications | `GET /applications` | Returns both UUID `application_id` and numeric `game_id` |
| L1 Create Application | `POST /applications` | Atomically creates Unity Project when `projectId` omitted & `projectName` set |
| L2 List Placements (App) | `GET /applications/{appUuid}/placements` | **Always use app-scoped endpoint** (org-level list omits UUID) |
| L2 Create Placement | `POST /applications/{appUuid}/placements` | Bidding-only (`interstitial`, `rewarded`, `banner`, `rewarded_offers`) |
| L2 Soft-Archive Placement | `DELETE /applications/{appUuid}/placements/{placementUuid}?dryrun=true\|false` | Double-readback: absent from active + present in archived |

## 2. Auth & Rate Limits

- **Basic Auth (Tier 0)**: Service account `key_id:secret_key` (requires *Ads Publisher Automation* role; org must be migrated to Unified Platform).
- Standard conservative pacing `>= 0.5s` per request; no browser login path exists.

## 3. L1 App Operations & Policy Defaults

- Required fields on `POST /applications`:
  - `name`
  - `platform`: `"Android"` | `"iOS"`
  - `store`: `"GooglePlay"` | `"AppleAppStore"`
  - `storeId`: Android package name
  - `projectName`: app name (when omitting `projectId`)
  - **`privacy`: `{ "coppa": false, "mixedAudience": false }`** — **CRITICAL MANDATORY FIELD**

## 4. L2 Placement Operations

- **Supported Formats**: `interstitial`, `rewarded`, `banner` (requires `adFormatConfigurations.bannerRefreshRate`, default `30`), `rewarded_offers`.
- **Unsupported**: `app_open`, `native`, and ALL Waterfall / eCPM / floor parameters. Reject at pre-write guard.
- **No rename/update API**: Use soft-archive (`DELETE`) + recreate if needed.

## 5. L3 Aggregator Binding Mapping

- **TopOn (`nw_firm_id=12`)**: App `{ "game_id": "<numeric>", "application_id": "<uuid>" }`.
- **MAX (`UNITY_BIDDING`)**: `ad_network_app_id` = **numeric `game_id`** (UUID is only for Unity API path), `ad_network_ad_unit_id` = readable `placement_id`.
- **AdMob**: Numeric `game_id` + `placement_id` (Bidding/Waterfall).

## 6. Field & Enum Dictionary

| Field | Values | Notes |
| :--- | :--- | :--- |
| `platform` | `"Android"` / `"iOS"` | TitleCase required |
| `store` | `"GooglePlay"` / `"AppleAppStore"` | CamelCase required |
| `bannerRefreshRate` | `30` (default) | Required for `banner` format |
| `application_id` vs `game_id` | UUID vs digits | Store both in `app_platform_assets` |

## 7. Error Codes & Recovery Matrix

| HTTP / Error | Class | Recovery Action |
| :--- | :--- | :--- |
| `403 ORGANIZATION_NOT_MIGRATED` | `validation_blocked` | Org not migrated to Unified Platform; cannot use v1 API |
| `400` on missing `privacy` | `validation_blocked` | **Leaves orphan empty Project!** Guard prevents sending without `privacy` |
| `422 Name has already been taken` | `conflict` | Often caused by orphan empty Project from a prior 400; bind existing `projectId` or rename |
| `404` on `/monetize/v1/` | `internal_error` | Wrong legacy base path; always use Unified Platform v1 |

## 8. Built-In Hard-Pitfall Guards

1. **Mandatory `privacy` guard**: Adapter refuses to dispatch `POST /applications` if `privacy.coppa` or `privacy.mixedAudience` is missing (prevents irreversible orphan Project + 422 deadlock).
2. **Reject `app_open`, `native`, and waterfall/floor parameters** before HTTP dispatch.
3. **Always query app-scoped `/applications/{appUuid}/placements`** so `placementUuid` is captured for future soft-archive.
4. **Dual-ID storage**: Store numeric `game_id` as `external_id` and UUID `application_id` as `external_secondary_id`.

## 9. Sanitized Minimal Payloads

```json
// L1 Create App (POST /applications)
{
  "name": "Example Game",
  "projectName": "Example Game",
  "platform": "Android",
  "store": "GooglePlay",
  "storeId": "com.example.game",
  "privacy": { "coppa": false, "mixedAudience": false }
}
```
```json
// L2 Create Banner Placement (POST /applications/{appUuid}/placements)
{
  "name": "GP_applovin_banner_0",
  "adFormat": "banner",
  "adFormatConfigurations": { "bannerRefreshRate": 30 }
}
```
