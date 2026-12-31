# AuMo v2 Platform API Reference Library

Single source of truth for all **3 mediation aggregators** and **9 active ad networks** (plus retired/manual reference notes). Every platform document follows a uniform **9-section specification** aligned directly with `src/aumo/platforms/` contract guards.

> All examples use sanitized placeholders (`pub-0000000000000000`, `com.example.game`, `team-a`, `<REDACTED>`). No real credentials, company domains, or product IDs belong in this directory.

## Unified Platform Capability Matrix

| Platform | Role | L1 App (Create / Update) | L2 Unit / Placement (Create / Toggle / Delete) | L3 Bind / Group / Source / Floor | Auth Tier | Primary Channel |
| :--- | :--- | :--- | :--- | :--- | :---: | :--- |
| [TopOn](aggregators/topon.md) | Aggregator | Create (Portal/REST) / Full `PUT` icon sync | Normal (REST) / Shared (REST whitelist or Portal) / Copy (Portal) | 9-network bind/rebind (Portal), segments & priority (REST), sources/floors/batch (REST + Portal; MCP write stripped) | Tier 0 / Tier 2 | REST Open API + Portal |
| [AdMob](aggregators/admob.md) | Aggregator + Network | Create (`v1beta` limited, no update/icon/unlink) | Standard (`v1beta`), Waterfall (`v1alpha`), Google Bidding (`v1alpha` scope-gated), Batch Delete (`v1alpha`) | `adUnitMappings:batchCreate`, `mediationGroups` create + general `PATCH` (add/rebind/unbind/price) | Tier 1 (OAuth) | Official REST API (Browser forbidden) |
| [AppLovin MAX](aggregators/max.md) | Aggregator | None (derived from units) | Create / `api_auto` wave toggle (`POST /ad_unit/{id}`) / No delete | Bidding + non-Bidding Waterfall + `cpm` + `bid_floors` + country targeting (single-writer unit merge) | Tier 0 (API Key) | Management REST API (API-only) |
| [Mintegral](networks/mintegral.md) | Network | API `/app/open_api_create` (no `/v2`) + Browser fallback | API `/v2/placement/*` & `/v2/unit/*` CRUD (rename + delete) | TopOn(`6`), MAX(`MINTEGRAL_*`), AdMob (4 fields); native `mix_format=3` & 10+10 quota | Tier 0 / Tier 2 | Management API + Browser fallback |
| [Unity Ads](networks/unity.md) | Network | Unified Platform API v1.0.0 (mandatory `privacy`) | API Bidding-only (`I/R/B/rewarded_offers`) + `DELETE` archive | TopOn(`12`), MAX(`UNITY_BIDDING` numeric `game_id`), AdMob | Tier 0 (Basic Auth) | Unified Platform API v1.0.0 |
| [Pangle](networks/pangle.md) | Network | Browser L1 (`/media/api/site/batch_create`) | Pending D4 live test: API vs Browser L2 (no chunk-hash lock) | TopOn(`50`), MAX(`TIKTOK_*` via `PangleAdapter`), AdMob | Tier 3 (Captcha risk) | Hybrid (pending D4 test) / Browser |
| [BIGO Ads](networks/bigo.md) | Network | **Browser ONLY** (API banned: sub-account invisible) | API `/open/slot/add` (1.1s QPS=1, cents floor) | TopOn(`59`), MAX(`BIGO_BIDDING`), AdMob `PATCH` | Tier 2 (L1) / Tier 0 (L2) | L1 Browser + L2 Inventory API |
| [Liftoff (Vungle)](networks/liftoff.md) | Network | API v1 (`Games`/`Non-Gaming`, 90s timeout) | API (5 formats) + Browser GraphQL (`appopen` only); 20-cap | TopOn(`13`), MAX(`VUNGLE_BIDDING` `referenceID`), AdMob (6 formats) | Tier 1 (API) / Tier 3 (Okta OTP) | API v1.3 + GraphQL (`appopen`) |
| [BidMachine](networks/bidmachine.md) | Network | None (account-level Source + `bundle`) | API v1.0.0 (`I/R/B/N`, no `app_open`, bare token) | TopOn(`65` numeric/UUID), MAX(`BIDMACHINE_BIDDING` UUID), AdMob | Tier 1 (Token) | Placement API v1.0.0 |
| [Kwai Network](networks/kwai.md) | Network | Browser `/rest/ssp/app/add` | Browser `/rest/ssp/app/pos/add` (portrait `I/R` only) | TopOn(`77`, `publisher_id`), excluded on MAX/AdMob | Tier 2 (Browser) | Browser only |
| [DT Exchange (Fyber)](networks/dt_exchange.md) | Network | API v1 (subcategory required, rejects `Games`) | API `POST`/`PUT` (`B/I/R/MREC`, rejects `Native` 409) | TopOn(`37` waterfall dual-creds), MAX(`FYBER_BIDDING`), AdMob | Tier 1 (Bearer) | Management API v1/v2 |

## Shared Schemas & Retired Notes

- [schemas/formats-and-enums.md](schemas/formats-and-enums.md) — Canonical ad format, `mix_format`, COPPA, and auction-type enum mappings.
- [schemas/mediation-bindings.md](schemas/mediation-bindings.md) — Exact cross-platform binding key dictionaries (TopOn `app_auth_content`, MAX network keys, AdMob mapping fields).
- [retired-and-manual.md](retired-and-manual.md) — Disabled platforms (Meta, Moloco) and manual-only channels (Xiaomi Columbus `81`, InMobi/IronSource notes).
