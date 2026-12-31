# Canonical Formats & Cross-Platform Enum Dictionary

## 1. Ad Format Mapping

| Canonical (`AdFormat`) | TopOn (`adformat`) | AdMob (`format`) | MAX (`ad_format`) | Mintegral (`ad_type`) | Pangle (`ad_slot_type`) | BIGO (`adType`) | Liftoff (`type`) | BidMachine (`adType`) | Kwai (`knAdType`) | Unity (`adFormat`) | DT (`placementType`) |
| :--- | :--- | :--- | :--- | :--- | :---: | :---: | :--- | :--- | :---: | :--- | :--- |
| `app_open` | `splash` | `APP_OPEN` | `APPOPEN` | `splash_ad` | `3` | `12` | `appopen` *(Browser)* | *unsupported* | *unsupported* | *unsupported* | *unsupported* |
| `interstitial` | `interstitial` | `INTERSTITIAL` | `INTER` | `new_interstitial` | `6` | `3` | `interstitial` | `interstitial` | `3` | `interstitial` | `Interstitial` |
| `rewarded` | `rewarded_video` | `REWARDED` | `REWARD` | `rewarded_video` | `5` | `4` | `rewarded` | `rewarded` | `2` | `rewarded` | `Rewarded` |
| `banner` | `banner` | `BANNER` | `BANNER` | `banner` | `2` | `2` | `banner` | `banner` | *unsupported* | `banner` | `Banner` |
| `native` | `native` | `NATIVE` | `NATIVE` | `native` | `1` | `1` | `native` | `native` | *unsupported* | *unsupported* | *API 409* |
| `mrec` | *via banner* | *via banner* | `MREC` | *unsupported* | *unsupported* | *unsupported* | `mrec` | *unsupported* | *unsupported* | *unsupported* | `MREC` |

## 2. `MixFormat` Semantics

| Canonical (`MixFormat`) | Meaning | Example Platform Field |
| :--- | :--- | :--- |
| `none` | Standard single-purpose ad unit | Mintegral `mix_format=-1` |
| `splash_mix_interstitial` | Interstitial unit serving splash traffic | Mintegral `mix_format=3` inside `new_interstitial`; Unity splash-mixed source |
| `splash` | Dedicated splash format | Mintegral `mix_format=4` inside `splash_ad` |

## 3. COPPA Enum Matrix

| Platform | Non-COPPA (Default) | COPPA (Child-Directed) |
| :--- | :---: | :---: |
| TopOn | `2` (verify field per endpoint) | `1` |
| Mintegral API | `0` | `1` |
| Mintegral Browser UI | `2` | `1` |
| Pangle | `0` (or `-1` unspecified) | `1` |
| BIGO (`coppaOption`) | `2` | `1` |
| Liftoff / Unity / DT | `false` | `true` |

## 4. Auction / Bidding Modes

| Concept | TopOn (`header_bidding_switch`) | BIGO (`auctionType`) | Pangle (`bidding_type`) | BidMachine (`placementType`) |
| :--- | :---: | :---: | :---: | :---: |
| Waterfall | `1` | `1` | `0` | `"waterfall"` |
| C2S Bidding | `4` / `7` | `2` | `2` | `"bidding"` |
| S2S Bidding | `5` | `3` | `1` | `"bidding"` |
