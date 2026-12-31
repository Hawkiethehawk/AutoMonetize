---
platform: topon
role: aggregator
primary_channel: rest_open_api
fallback_channel: portal_playwright
auth_tier: 0 / 2
mcp_write_policy: disabled_read_only_reporting_only
---

# TopOn Aggregator API Reference

## 1. Overview & Channel Matrix

TopOn is consolidated to **REST Open API primary + Portal (Playwright for Python) targeted fallback**. The unstable MCP write path is stripped; MCP is retained strictly for read-only reporting under `monety`.

| Layer | Primary Channel | Fallback Channel | Reason for Fallback |
| :--- | :--- | :--- | :--- |
| L1 App List/Create/Update | REST (`POST /v1/apps`, `POST/PUT /v3/apps`) | Portal (`POST /v3/app`, `GET /v3/app/search-app`) | GP store icon lookup & verification |
| L2 Normal Placement | REST (`POST /v1/deal_placement`) | Portal (`POST /v3/placement`) | Custom options unavailable in REST |
| L2 Shared Placement | REST (`POST /v3/shared_placement`) | Portal (`POST /v3/placement-share-v2`) | Requires AM whitelist per account |
| L2 Structure Copy | Portal (`POST /v3/placement/mediation-copy`) | — | No REST equivalent |
| L3 App-Level Network Bind | Portal (`POST /v3/network-app`) | — | REST `set_networks` overwrites all networks (unsafe) |
| L3 Traffic Groups & Priority | REST (`GET/POST /v3/mediation_segment`, `PUT /v3/mediation_segment_priority/{mgid}`) | Portal (`/v3/segment/copy`, `/v3/traffic/unbind-segment`) | Copy/unbind only in Portal |
| L3 Sources / Floors / Toggle | REST (`POST /v3/units`, `POST /v3/third_unit`) + Portal (`/v3/unit-batch/save_v3`, `update_v3`, `batch-delete`, `unit-third/add`) | — | Replaces unreliable MCP write tools |

## 2. Auth & Rate Limits

- **REST Open API (Tier 0)**: Static publisher key signature headers (stored encrypted in `account_secrets`).
- **Portal (Tier 2)**: Cookie/token session with signed query (`token`, `__v`, `__mf`). Health probe via `GET /v3/account/me` (5-min TTL). On `401` / `403` / `code=9000` / `code=10001`, `AuthMiddleware` silently re-logs in via stored credentials under `SingleFlightLock`.
- **Rate Limits**: Same developer + endpoint concurrency `= 1`, min interval `2.1s`, max `20 req/min` and `200 req/30 min`.

## 3. L1 App Operations & Policy Defaults

- **Query**: `POST /v1/apps` (read-only query; error code `607` means empty list, not failure).
- **Create**: `POST /v3/apps` (REST) or `POST /v3/app` (Portal multipart). Required: `platform=1` (Android), `store_on_sale=2`, `store_type=2` (Google Play), `name`, `package_name`, `store_url`, `category`, `sub_category`, `screen_orientation` (`1..3`), `coppa` (`1|2`), `ccpa` (`1|2`).
- **Update / Icon Sync**: `PUT /v3/apps` **requires full-object passthrough** (read current object, update `icon_url` / `ccpa`, preserve untouched fields such as `wx_app_openid`, omit `platform`). Verify `icon_url` domain matches `googleusercontent.com`.

## 4. L2 Placement Operations

- **Query**: `POST /v1/placements` with `app_ids`. **Do NOT pass `start`/`limit`** when filtering by `app_ids` (server may ignore filter).
- **Create Normal**: `POST /v1/deal_placement` (`app_id`, `placement_name`, `adformat`: `native|banner|rewarded_video|interstitial|splash`).
- **Create Shared**: `POST /v3/shared_placement` (`placement_ids[]`, `unbind_others_on_share`) when whitelisted, else Portal `POST /v3/placement-share-v2`.
- **Naming Convention**: Full-width Chinese parentheses with uppercase suffix (configurable by template), e.g., `google_interstitial（N）`.

## 5. L3 Binding, Traffic Groups & Sources

- **App-Level Binding (Portal)**: `POST /v3/network-app` (`force_sync=0` for bind, `force_sync=1` for explicit account rebind). See `../schemas/mediation-bindings.md` for all 9 `app_auth_content` schemas.
- **Traffic Groups (REST)**:
  - `GET /v3/mediation_group/{placement_id}`
  - `GET /v3/mediation_segment/{mediation_group_id}`
  - `POST /v3/mediation_segment` (`rules`: geo `type=0, rule=0|1` with ISO country list; install age `type=20, rule=8(new)|7(old)` with integer hours).
  - `PUT /v3/mediation_segment_priority/{mgid}` (pass non-default group IDs only; omit default `segment_id=0`).
- **Sources & Relay**:
  - S2S Bidding source: `POST /v3/units` (`header_bidding_switch=5`).
  - Third-party unit relay: `POST /v3/third_unit` (supports Pangle `50` and BIGO `59` only).
  - Batch waterfall/save/update/delete: Portal `/v3/unit-batch/save_v3`, `update_v3`, `batch-delete`, `unit-third/add`.

## 6. Field & Enum Dictionary

| Field | Values | Meaning |
| :--- | :--- | :--- |
| `header_bidding_switch` | `1` / `4` / `5` / `7` | `1`=Waterfall, `5`=S2S Bidding, `4`/`7`=C2S Bidding |
| `setup_sw` | `1` / `2` | `1`=Enabled (**mandatory on create**), `2`=Disabled |
| `nw_firm_id` | `2,6,12,13,37,50,59,65,77` | AdMob, Mintegral, Unity, Liftoff, DT, Pangle, BIGO, BidMachine, Kwai |
| `nw_firm_id=66` | System ADX | **Always ignore**, never create/copy/count |
| `nw_firm_id=91` | Disabled network | Always omit |
| `cap_hour` / `cap_day` / `pacing` | `-1` | Unlimited (**never pass `0`**) |

## 7. Error Codes & Recovery Matrix

| Code / Symptom | Class | Recovery Action |
| :--- | :--- | :--- |
| `607` on `POST /v1/apps` | Empty result | Treat as `[]` |
| `401` / `403` / `9000` / `10001` | `session_expired` | Silent Tier 2 re-login; if post-write, reconcile read-only |
| `4062007` or non-JSON Chinese error text | `validation_blocked` | Strict JSON response validation (never substring-check `"err"`) |
| `429` | `rate_limited` | Respect cooldown and exponential backoff |
| Timeout on mutating POST | `uncertain` | Read-only reconcile; NEVER replay |

## 8. Built-In Hard-Pitfall Guards

1. **No sub-dime waterfall floor**: For `header_bidding_switch=1`, reject any `0 < floor < 0.1` (`0.01`, `0.02`, `0.05` banned). Unfloored uses `0` or empty.
2. **Force new source enabled**: Reject `setup_sw != 1` on any newly created/mounted source; verify `setup_sw == 1` on readback.
3. **Single unfloored source per `(placement, segment, network)`**: Enforce at least 1 and at most 1 unfloored fallback source; remaining floors strictly descending (no flat identical floor ladders).
4. **Cross-placement unit uniqueness**: Block reusing the same third-party unit across placements (except AdMob waterfall & DT same-tier waterfall).
5. **Cross-network `mix_format`**: Model mixed-format units natively (e.g., splash-mixed-interstitial for both Mintegral and Unity).
6. **System ADX `66` exclusion**: Automatically strip from counts, templates, and mutations.
7. **TopOn full `PUT` preservation**: Always read-modify-write full app object for `PUT /v3/apps`.

## 9. Sanitized Minimal Payloads

```json
// L2 Create Normal Placement (REST POST /v1/deal_placement)
{
  "app_id": "h0000000000000",
  "placement_name": "google_interstitial（N）",
  "adformat": "interstitial"
}
```
```json
// L3 Create S2S Bidding Source (REST POST /v3/units)
{
  "placement_id": "b0000000000000",
  "nw_firm_id": 59,
  "header_bidding_switch": 5,
  "setup_sw": 1,
  "unit_name": "bigo_bidding_1",
  "remote_unit": { "slot_id": "00000000-0000" }
}
```
