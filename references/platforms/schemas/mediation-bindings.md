# Cross-Aggregator Binding Parameter Dictionaries

## 1. TopOn App-Level Binding (`app_auth_content` via Portal `POST /v3/network-app`)

| Ad Network | `nw_firm_id` | Required Keys in `app_auth_content` | Common Pitfall |
| :--- | :---: | :--- | :--- |
| AdMob | `2` | `{ "app_id": "ca-app-pub-...~..." }` | Preserve full string with `~` |
| Mintegral | `6` | `{ "appid": "...", "appkey": "..." }` | Use account-level App Key |
| Unity Ads | `12` | `{ "game_id": "...", "application_id": "..." }` | Pass numeric `game_id` + UUID `application_id` |
| Liftoff | `13` | `{ "app_id": "..." }` | Unit uses immutable `referenceID` |
| DT Exchange (Fyber) | `37` | `{ "app_id": "..." }` | Separate TopOn Network 37 credentials from DT API creds |
| Pangle | `50` | `{ "app_id": "..." }` | Skip credential sync while L1 is browser-only |
| BIGO Ads | `59` | `{ "app_id": "..." }` | App must be approved (`status=2`) for slot creation |
| BidMachine | `65` | `{ "source_id": "..." }` | Numeric or UUID accepted by TopOn |
| Kwai | `77` | `{ "app_id": "...", "app_token": "..." }` | Use `publisher_id` (NOT `userId`) |

## 2. MAX Network Binding Keys (`ad_network_settings`)

| Network Key | App ID | App Key | Unit ID & Extras |
| :--- | :--- | :--- | :--- |
| `ADMOB_BIDDING` | Full `ca-app-pub-...~...` | — | Full `ca-app-pub-.../...` |
| `BIDMACHINE_BIDDING` | **Fixed Source UUID** | — | Placement ID |
| `BIGO_BIDDING` | BIGO App ID | — | Slot ID |
| `MINTEGRAL_BIDDING` | MTG App ID | **`skey` (required)** | Child `unit_id` + `extraParameters.ad_network_optional_placement_id` |
| `MINTEGRAL_NATIVE_BIDDING` | MTG App ID | **`skey` (required)** | Child `unit_id` + `extraParameters.ad_network_optional_placement_id` |
| `TIKTOK_BIDDING` | Pangle App ID | — | Slot ID (via `PangleAdapter`) |
| `TIKTOK_NATIVE_BIDDING` | Pangle App ID | — | Slot ID (via `PangleAdapter`) |
| `UNITY_BIDDING` | **Numeric `game_id`** | — | Readable `placement_id` |
| `VUNGLE_BIDDING` | Liftoff App ID | — | Immutable **`referenceID`** |
| `FYBER_BIDDING` | DT App ID | — | Placement ID (`INTER`/`REWARD`/`BANNER` only) |

## 3. AdMob `adUnitMappings` (`adUnitConfigurations`)

Numeric metadata IDs are resolved **dynamically** from `GET /v1beta/accounts/{pub}/adSources/{id}/adapters` and cached per account — never hardcoded from a stale single-account JSON snapshot.
