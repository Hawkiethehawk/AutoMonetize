# Retired, Disabled & Manual-Only Platforms

Platforms explicitly **excluded** from automated AuMo v2 adapters (per D7).

## 1. Disabled Platforms (Code-Level Excluded)

- **Meta Audience Network (`meta`)**: Excluded from account creation, templates, and mediation orchestration.
- **Moloco (`moloco`, TopOn `nw_firm_id=91`)**: Excluded from account creation, templates, and mediation orchestration. Filtered out automatically during TopOn/AdMob template processing.

## 2. Manual-Only Platforms (Reference Notes Only)

- **Xiaomi Columbus (`nw_firm_id=81`)**: Created manually in the cloud console; NOT tracked in AuMo adapters or asset ledger.
  - Known manual TopOn mount shape: `remote_unit: { "position_id": "<slot>" }`, `header_bidding_switch: 5`, `unit_auto_sw: 2`.
- **InMobi / IronSource / Chartboost / LINE**: Present only in aggregator adapter dictionaries; no standalone AuMo v2 adapter implemented in this phase.
