---
platform: bigo
role: network
primary_channel: l1_browser_l2_inventory_api
fallback_channel: topon_relay_supported
auth_tier: 2 (L1) / 0 (L2)
---

# BIGO Ads Network API & Browser Contract Reference

> **Hard Policy**: **L1 `POST /open/app/add` is permanently banned in code.** Apps created via API skip GP icon import, attach to the parent account (invisible in sub-account console), and occupy the package globally (`bundle_exist`) with no delete/share API.

## 1. Overview & Channel Matrix

| Layer | Allowed Channel | Endpoint |
| :--- | :--- | :--- |
| L1 App Create | **Browser ONLY** (Playwright for Python) | `/union/app/importFromStore` + `/union/app/add` |
| L1 App List | API or Browser | `POST https://www.bigossp.com/open/app/list` |
| L2 Slot Create | **Inventory API** (Tier 0) | `POST https://www.bigossp.com/open/slot/add` |
| L2 Slot List | **Inventory API** (Tier 0) | `POST https://www.bigossp.com/open/slot/list` |

## 2. Auth & Rate Limits

- **L2 Inventory API (Tier 0)**: SHA-1 signature `sha1(f"{devId}-{ts_ms}-{token}").{ts_ms}` using encrypted `developer_id` + `token`.
- **L1 Browser (Tier 2)**: Salted login (`/account/getSalt`) via stored credentials. Lowercase email normalization prevents false identity mismatch. Occasional GeeTest/Turnstile triggers single-account human blocker.
- **Rate Limits**: Strict **QPS = 1** (`min_interval_seconds = 1.1`).

## 3. L1 App Operations & Policy Defaults

- Required fields: `name`, `mediaType=1`, `platform=1` (Android), `pkgName`, `appStore="1"` (string on write; API reads may return int), `domain` (scraped automatically from Google Play developer website — never privacy policy URL!), `mediationPlatform[]`, `category`, `coppaOption` (`1|2`), `screenDirection` (`0|1`).
- **App Review State**: Newly created apps enter `status=1` (under review, Edit disabled). Slot API creation is rejected until `status=2` (approved). Raise scoped `bigo_app_review` blocker (exit 10); **never recreate duplicate app**, and never block sibling platforms or Tools Engine.

## 4. L2 Slot Operations

- **Supported Formats (`adType`)**:
  - `1` = Native (**must pass `adSpecification: [1, 2], videoAutoReplay: 2`** — passing `[1]` alone yields generic `rejected`)
  - `2` = Banner
  - `3` = Interstitial (`musicSwitch: 1|2` required)
  - `4` = Rewarded (`musicSwitch: 1|2` required)
  - `12` = Splash (5 duration/close-button fields required)
  - `20` = Popup (`musicSwitch: 1|2` required)
- **Auction & Floor**: `auctionType`: `1`=Waterfall, `2`=C2S Bidding, `3`=S2S Bidding.
  - Only `auctionType=1` accepts `reservePrice` (**integer US cents**, e.g., `$10.00` = `1000`).
  - **Reject `reservePrice`** on `auctionType in (2, 3)`.
- No slot edit, delete, or toggle API exists.

## 5. L3 Aggregator Binding Mapping

- **TopOn (`nw_firm_id=59`)**: App `{ "app_id": "<bigo_app_id>" }`; Unit `{ "slot_id": "<slot_id>" }` (Native adds `render_type`/`template_type`/`button_type`). Supports TopOn `/v3/third_unit` relay for `I`/`O`.
- **MAX (`BIGO_BIDDING`)**: Supports `I`/`R`/`N`/`O` (`APPOPEN` controlled explicitly by template).
- **AdMob**: Supported via general `PATCH mediationGroups`.

## 6. Field & Enum Dictionary

| Field | Values | Notes |
| :--- | :--- | :--- |
| `appStore` | `"1"` (write) / `1` (read) | Normalize int <-> str |
| `auctionType` | `1 / 2 / 3` | Waterfall / C2S / S2S Bidding |
| `reservePrice` | integer cents | Waterfall only; enforce `>= 10` (cents = `$0.10`) or omit |
| `app status` | `1` / `2` | Under review / Approved |

## 7. Error Codes & Recovery Matrix

| Code / Symptom | Class | Recovery Action |
| :--- | :--- | :--- |
| `bundle_exist` | `conflict` | Reconcile existing app; never attempt API delete |
| App `status=1` on slot create | `bigo_app_review` (exit 10) | Pause BIGO L2 only; resume after review approval |
| GeeTest / Turnstile on login | `credential_invalid` (exit 10) | Pause single account for human challenge |
| Generic `rejected` on Native slot | `validation_blocked` | Verify `adSpecification=[1,2]` and `videoAutoReplay=2` |

## 8. Built-In Hard-Pitfall Guards

1. **Hard-ban `/open/app/add`** at transport/adapter layer (`bigo_allow_api_app_create=false`).
2. **Auto-fill `domain` from `GooglePlayFetcher`** (rejecting privacy URLs).
3. **Strict 1.1s per-account token bucket pacing**.
4. **Native mandatory `[1, 2]` + `videoAutoReplay=2` injection**.
5. **Email case-insensitive identity comparison** on Browser login verification.
6. **Cents floor conversion & sub-dime ban** (`0 < floor_usd < 0.10` rejected on waterfall).

## 9. Sanitized Minimal Payloads

```json
// L2 Create Native Bidding Slot (POST /open/slot/add)
{
  "appCode": "12345678",
  "name": "GP_applovin_native_0",
  "adType": 1,
  "auctionType": 3,
  "adSpecification": [1, 2],
  "videoAutoReplay": 2,
  "musicSwitch": 1
}
```
