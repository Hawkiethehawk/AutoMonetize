"""Read-only live asset verification for MAX mediation bindings and BIGO slots."""

from __future__ import annotations

from typing import Any

from aumo.engine.wiring import OrchestratorWiring
from aumo.platforms.aggregators.max import MaxAdapter
from aumo.platforms.networks.bigo import BigoAdapter
from aumo.storage.db import Database
from aumo.storage.repositories import AppRepo, AssetRepo

_NETWORK_TO_MAX_KEYS: dict[str, frozenset[str]] = {
    "admob": frozenset({"ADMOB_BIDDING"}),
    "mintegral": frozenset({"MINTEGRAL_BIDDING", "MINTEGRAL_NATIVE_BIDDING"}),
    "unity": frozenset({"UNITY_BIDDING"}),
    "bidmachine": frozenset({"BIDMACHINE_BIDDING"}),
    "liftoff": frozenset({"VUNGLE_BIDDING"}),
    "pangle": frozenset({"TIKTOK_BIDDING", "TIKTOK_NATIVE_BIDDING"}),
    "bigo": frozenset({"BIGO_BIDDING"}),
    "dt_exchange": frozenset({"FYBER_BIDDING", "FYBER_NETWORK"}),
}
_BIGO_AD_TYPE_TO_FORMAT: dict[int, str] = {
    1: "native",
    2: "banner",
    3: "interstitial",
    4: "rewarded",
    12: "app_open",
}


async def verify_live_assets(
    db: Database,
    wiring: OrchestratorWiring,
    *,
    apps: list[dict[str, Any]],
    mediation_platforms: list[str],
    networks: list[str] | None = None,
) -> dict[str, Any]:
    """Verify live MAX ad units/bindings and BIGO slots against local DB assets (read-only)."""
    app_repo = AppRepo(db)
    asset_repo = AssetRepo(db)
    meds = {str(m).strip().lower() for m in mediation_platforms if str(m).strip()}
    target_nets = [str(n).strip().lower() for n in (networks or []) if str(n).strip()]

    max_adapters: dict[str, MaxAdapter] = {}
    max_all_units_by_profile: dict[str, list[dict[str, Any]]] = {}
    per_app_results: list[dict[str, Any]] = []
    all_mismatches: list[str] = []

    for app_entry in apps:
        pkg = str(app_entry.get("package_name") or "").strip()
        profile_slug = str(app_entry.get("resolved_profile") or "").strip()
        app_row = app_repo.get_by_package(pkg)
        app_mismatches: list[str] = []
        app_result: dict[str, Any] = {
            "package_name": pkg,
            "product_id": str(app_entry.get("product_id") or (app_row.get("product_id") if app_row else "") or ""),
            "mismatches": app_mismatches,
        }
        if app_row is None:
            app_mismatches.append(f"{pkg}: app not found in local ledger")
            all_mismatches.extend(app_mismatches)
            per_app_results.append(app_result)
            continue

        app_id = int(app_row["id"])
        all_assets = asset_repo.list_for_app(app_id)
        l1_by_plat = {str(a["platform"]): a for a in all_assets if a["asset_layer"] == "l1_app"}
        l2_by_plat_role = {
            (str(a["platform"]), str(a["asset_role"])): str(a["external_id"])
            for a in all_assets
            if a["asset_layer"] == "l2_unit"
        }
        l3_by_plat: dict[str, list[dict[str, Any]]] = {}
        for a in all_assets:
            if a["asset_layer"] == "l3_source":
                l3_by_plat.setdefault(str(a["platform"]), []).append(a)

        # -------- 1. BIGO live read-back --------
        if (not target_nets or "bigo" in target_nets) and "bigo" in l1_by_plat:
            bigo_app_id = str(l1_by_plat["bigo"]["external_id"])
            bigo_adapter = wiring.build_adapter(profile_slug, "bigo")
            assert isinstance(bigo_adapter, BigoAdapter)
            live_slots = await bigo_adapter.list_slots(bigo_app_id)
            live_by_code = {str(s.get("slotCode") or ""): s for s in live_slots if s.get("slotCode")}
            db_bigo_rows = l3_by_plat.get("bigo", [])
            matched_bigo = 0
            for row in db_bigo_rows:
                slot_code = str(row.get("external_id") or "").strip()
                payload = wiring._parse_asset_payload(row)
                expected_name = str(payload.get("name") or "")
                expected_fmt = str(row.get("ad_format") or "")
                expected_bidding = bool(payload.get("bidding", True))
                live = live_by_code.get(slot_code)
                if live is None:
                    app_mismatches.append(f"{pkg}: BIGO slot {slot_code} missing online")
                    continue
                live_fmt = _BIGO_AD_TYPE_TO_FORMAT.get(int(live.get("adType") or 0), str(live.get("adType")))
                if expected_name and str(live.get("name") or "") != expected_name:
                    app_mismatches.append(
                        f"{pkg}: BIGO slot {slot_code} name mismatch (db={expected_name}, live={live.get('name')})"
                    )
                    continue
                if expected_fmt and live_fmt != expected_fmt:
                    app_mismatches.append(
                        f"{pkg}: BIGO slot {slot_code} format mismatch (db={expected_fmt}, live={live_fmt})"
                    )
                    continue
                if expected_bidding and int(live.get("auctionType") or 0) != 3:
                    app_mismatches.append(
                        f"{pkg}: BIGO slot {slot_code} expected auctionType=3, got {live.get('auctionType')}"
                    )
                    continue
                matched_bigo += 1
            app_result["bigo"] = {
                "app_id": bigo_app_id,
                "live_slots": len(live_slots),
                "db_slots": len(db_bigo_rows),
                "matched_slots": matched_bigo,
            }

        # -------- 2. MAX live read-back --------
        if "max" in meds:
            adapter = max_adapters.get(profile_slug)
            if adapter is None:
                built = wiring.build_adapter(profile_slug, "max")
                assert isinstance(built, MaxAdapter)
                adapter = built
                max_adapters[profile_slug] = adapter
                max_all_units_by_profile[profile_slug] = await adapter.list_ad_units(force_refresh=True)

            role_by_uid = {
                uid: role for (plat, role), uid in l2_by_plat_role.items() if plat == "max"
            }
            pkg_units = [u for u in max_all_units_by_profile[profile_slug] if u.get("package_name") == pkg]
            unit_ids = [str(u["id"]) for u in pkg_units if u.get("id")]
            disabled_count = sum(1 for u in pkg_units if bool(u.get("disabled")))
            if disabled_count:
                app_mismatches.append(f"{pkg}: MAX has {disabled_count} disabled unit(s)")

            details_map = await adapter.get_units_details(unit_ids, include_networks=True, max_concurrency=4)
            net_counts: dict[str, int] = {}
            total_active = 0
            active_by_unit_key: dict[tuple[str, str], set[str]] = {}
            seen_audience_units: dict[tuple[str, str], str] = {}

            for uid, detail in details_map.items():
                role = role_by_uid.get(uid, uid)
                ns = adapter._normalize_network_settings(detail.get("ad_network_settings"))
                for nk, ncfg in ns.items():
                    if bool(ncfg.get("disabled")):
                        continue
                    active_us = [x for x in (ncfg.get("ad_network_ad_units") or []) if not bool(x.get("disabled"))]
                    if active_us:
                        net_counts[nk] = net_counts.get(nk, 0) + len(active_us)
                        total_active += len(active_us)
                    unit_set = active_by_unit_key.setdefault((uid, nk), set())
                    aud = "old" if "_old" in role else ("new" if "_new" in role else "")
                    for x in active_us:
                        ext_unit_id = str(x.get("ad_network_ad_unit_id") or "")
                        if ext_unit_id:
                            unit_set.add(ext_unit_id)
                            if aud:
                                prev_aud = seen_audience_units.get((nk, ext_unit_id))
                                if prev_aud is not None and prev_aud != aud:
                                    app_mismatches.append(
                                        f"{pkg}: MAX cross-audience reuse for {nk} unit {ext_unit_id}"
                                    )
                                seen_audience_units[(nk, ext_unit_id)] = aud

            # Verify every DB l3_source for target networks is bound live on its matching MAX unit
            nets_to_check = target_nets or sorted(l3_by_plat.keys())
            checked_bindings = 0
            for net in nets_to_check:
                allowed_keys = _NETWORK_TO_MAX_KEYS.get(net)
                if not allowed_keys:
                    continue
                for nu in l3_by_plat.get(net, []):
                    base_role = str(nu["asset_role"]).split(":", 1)[0]
                    max_uid = l2_by_plat_role.get(("max", base_role))
                    if not max_uid:
                        continue
                    expected_unit_id = (
                        str(nu.get("external_secondary_id") or "")
                        if net == "mintegral"
                        else str(nu.get("external_id") or "")
                    )
                    if not expected_unit_id:
                        continue
                    checked_bindings += 1
                    found = any(
                        expected_unit_id in active_by_unit_key.get((max_uid, mk), set())
                        for mk in allowed_keys
                    )
                    if not found:
                        app_mismatches.append(
                            f"{pkg}: MAX unit {base_role} ({max_uid}) missing {net} binding {expected_unit_id}"
                        )

            app_result["max"] = {
                "units_total": len(pkg_units),
                "units_disabled": disabled_count,
                "total_active_bindings": total_active,
                "bindings_by_network": dict(sorted(net_counts.items())),
                "checked_target_bindings": checked_bindings,
            }

        all_mismatches.extend(app_mismatches)
        per_app_results.append(app_result)

    return {
        "verified": len(all_mismatches) == 0,
        "mismatch_count": len(all_mismatches),
        "mismatches": all_mismatches,
        "apps": per_app_results,
    }
