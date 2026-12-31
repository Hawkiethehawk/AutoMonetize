---
platform: max
role: aggregator
primary_channel: management_rest_api
fallback_channel: none_api_only
auth_tier: 0
---

# AppLovin MAX Aggregator API Reference

> **Policy**: API-only (web login permanently abandoned due to reCAPTCHA/Castle). Adapter implements full Bidding + non-Bidding Waterfall + `cpm` + `bid_floors` + country targeting + `api_auto` wave toggling (D5).

## 1. Overview & Channel Matrix

| Layer | Endpoint | Support | Notes |
| :--- | :--- | :---: | :--- |
| L1 App | Derived from `GET /mediation/v1/ad_units` | Read-only | MAX has no standalone create-app endpoint; apps auto-group by `(platform, package_name)` |
| L2 List Units | `GET /mediation/v1/ad_units?limit=100&offset=0` | Full | Active units only; **call at most once per run** to avoid HTTP 429 |
| L2 Get Unit | `GET /mediation/v1/ad_unit/{id}?fields=ad_network_settings` | Full | Targeted read by unit ID |
| L2 Create Unit | `POST /mediation/v1/ad_unit` | Full | Supports 6 formats; no delete endpoint |
| L2 Toggle / Update Unit | **`POST /mediation/v1/ad_unit/{id}`** | Full | Explicitly allowlisted in transport; drives `api_auto` wave toggling and L3 network settings |
| L3 Network Settings | `GET` + `POST /mediation/v1/ad_unit/{id}` | Full | Bidding, non-Bidding Waterfall, `cpm`, `bid_floors`, `countries` (`INCLUDE`/`EXCLUDE`) |

## 2. Auth & Rate Limits

- **Management Key (Tier 0)**: `Api-Key` header from `account_secrets` (`secret_kind=api_key`).
- **SDK Key & Report Key**: Stored separately as `sdk_key` (required as Tools Engine `ak`) and `report_key` (used by `monety`). Never mix keys.
- **Rate Limits**: `2,000 req/hour`; pace at `>= 0.8s` per request. On `HTTP 429`, exponential backoff `5s -> 15s -> 30s -> 60s -> 90s`.

## 3. L1 App Operations & Policy Defaults

- No standalone create/update app API exists. Zero hardcoded product ID allowlists — any package matching a template bundle executes directly.
- Account-level `max_sdk_key` is paired with `package_name` (`appid`) when emitting `L2_PLACEMENTS_READY` for Tools Engine.

## 4. L2 Ad Unit Operations & `api_auto` Wave Toggling

- **Formats**: `INTER`, `APPOPEN`, `REWARD`, `NATIVE`, `BANNER`, `MREC`.
- **Required Create Fields**: `name`, `platform` (`android|ios`), `package_name`, `ad_format`; `NATIVE` requires `template_size` (`small_template_1 | medium_template_1 | custom_template_1`; default `custom_template_1`).
- **Platform Single-Active Constraint**: Only **1 enabled (`disabled=false`) unit per `(package_name, platform, ad_format)`** is accepted during API creation; otherwise MAX returns `duplicate`.
- **Automated Wave Toggling (`api_auto`, default enabled)**:
  1. Disable conflicting enabled units for the target format (`GET -> POST disabled=true -> GET`).
  2. Create next wave unit (`POST /mediation/v1/ad_unit`).
  3. Disable newly created wave units that conflict with later waves.
  4. After all waves finish, re-enable every unit disabled in this run (`GET -> POST disabled=false -> GET`) and verify zero remain disabled.
  5. Always preserve `template_size` when toggling or updating `NATIVE` units.

## 5. L3 Network Sources, Waterfall, `bid_floors` & Country Targeting

Updates use `POST /mediation/v1/ad_unit/{id}` with **full `ad_network_settings` read-modify-write** under a per-`ad_unit_id` lock:
- **Bidding Networks (10 active keys)**: `ADMOB_BIDDING`, `BIDMACHINE_BIDDING`, `BIGO_BIDDING`, `MINTEGRAL_BIDDING`, `MINTEGRAL_NATIVE_BIDDING`, `TIKTOK_BIDDING`, `TIKTOK_NATIVE_BIDDING`, `UNITY_BIDDING`, `VUNGLE_BIDDING`, `FYBER_BIDDING`.
- **Non-Bidding Waterfall Networks** (e.g., `*_NETWORK` keys): Supports `cpm` (USD float), `countries` (`{"type": "INCLUDE"|"EXCLUDE", "values": ["US", ...]}`), and per-line `disabled`.
- **`bid_floors`**: Full schema supported on the adapter (`bid_floors: [{"name": "...", "cpm": 1.5, "countries": {"type": "INCLUDE", "values": ["US"]}}]`), disabled by default in standard Bidding templates until opted in by template atom.
- **Single-Network Filtering & Merge Write**: Caller may pass `--networks bigo,mintegral` to update only specified networks. Multiple updates for the same MAX unit merge into one `POST` first; on rejection, automatically fall back to per-network writes to isolate the offending network.

## 6. Field & Enum Dictionary

| Network Key | `ad_network_app_id` | `ad_network_app_key` | `ad_network_ad_unit_id` / Extra |
| :--- | :--- | :--- | :--- |
| `ADMOB_BIDDING` | Full `ca-app-pub-...~...` | omitted | Full `ca-app-pub-.../...` |
| `BIDMACHINE_BIDDING` | **Fixed Source UUID** (NOT numeric `source_id`) | omitted | Placement ID |
| `BIGO_BIDDING` | BIGO App ID | omitted | Slot ID |
| `MINTEGRAL_BIDDING` / `_NATIVE_BIDDING` | MTG App ID | **Required `skey`** | Child `unit_id` + `extraParameters.ad_network_optional_placement_id` = real `placement_id` |
| `TIKTOK_BIDDING` / `_NATIVE_BIDDING` | Pangle App ID | omitted | Slot ID (created via `PangleAdapter`) |
| `UNITY_BIDDING` | **Numeric `game_id`** (NOT UUID) | omitted | Placement ID |
| `VUNGLE_BIDDING` | Liftoff App ID | omitted | Immutable **`referenceID`** |
| `FYBER_BIDDING` | DT App ID | omitted | Placement ID (`INTER`/`REWARD`/`BANNER` only) |

## 7. Error Codes & Recovery Matrix

| HTTP / Message | Class | Recovery Action |
| :--- | :--- | :--- |
| `429` | `rate_limited` | Backoff `5/15/30/60/90s` |
| `duplicate` on create | `validation_blocked` | Trigger `api_auto` disable for conflicting format unit and continue |
| `401` / `403` | `credential_invalid` | Verify `Api-Key` (Management Key, not SDK/Report Key) |
| Timeout on `POST` | `uncertain` | Read-only `GET /mediation/v1/ad_unit/{id}` reconcile; NEVER replay |

## 8. Built-In Hard-Pitfall Guards

1. **Transport allowlist includes `POST /mediation/v1/ad_unit/{id}`**.
2. **Preserve `template_size` on `NATIVE` and existing `extraParameters` on every write**.
3. **No cross-audience unit reuse**: Block attaching the same third-party `ad_network_ad_unit_id` to both `_old` and `_new` MAX units.
4. **Naming driven by template**: MAX unit names retain `{product_id}` when configured; third-party placement names drop `{product_id}` by default (`GP_applovin_<role>_0`).
5. **No hardcoded product allowlist**; **single-writer per `ad_unit_id`**; **one-time `list_ad_units` cache per run**.
6. **Sub-dime waterfall floor ban**: Reject `0 < cpm < 0.1` for non-Bidding waterfall lines (`*_BIDDING` internal fields excluded).

## 9. Sanitized Minimal Payloads

```json
// L2 Create Unit (POST /mediation/v1/ad_unit)
{
  "name": "GP_applovin_00001_int_old_0",
  "platform": "android",
  "package_name": "com.example.game",
  "ad_format": "INTER"
}
```
```json
// L3 Merge Network Source + Optional Bid Floor (POST /mediation/v1/ad_unit/{id})
{
  "id": "unit_id_placeholder",
  "name": "GP_applovin_00001_int_old_0",
  "platform": "android",
  "ad_format": "INTER",
  "package_name": "com.example.game",
  "disabled": false,
  "ad_network_settings": {
    "MINTEGRAL_BIDDING": {
      "disabled": false,
      "ad_network_ad_units": [
        {
          "ad_network_app_id": "123456",
          "ad_network_app_key": "<REDACTED>",
          "ad_network_ad_unit_id": "987654",
          "extraParameters": { "ad_network_optional_placement_id": "456789" },
          "countries": { "type": "EXCLUDE", "values": [] },
          "disabled": false
        }
      ]
    }
  }
}
```
