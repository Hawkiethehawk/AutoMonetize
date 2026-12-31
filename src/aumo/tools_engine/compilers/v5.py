"""Tools Engine V5 compiler plugin (per-RID anchors omitting `space_type`, `rule_id=68` isolation).

Enforces all V5 critical invariants:
1. `group_by_type=0`, `country_codes=[]`, `new_user_type=0`; audience via `rule_id` (`68`=new, `None`=old/organic).
2. Grouped cards (including organic splash `31000003`!) create one `{primary}-N` anchor PER real RID,
   **omitting `space_type` key entirely** and enforcing `len(rid) == 1`. All logical `space_id`s use `space_type="ref"`.
3. Standalone unreferenced single-scene card (e.g., native feed `49000001`) MUST set `space_type=" "`.
4. MAX V5 audience isolation (`rule_id=68` forbids `_old` units; `rule_id=None` forbids `_new` units; `49000001` shared).
5. `31000006` anchor ordering: floored `intopen_50_old`/`intopen_100_new` MUST precede unfloored `intopen_old`/`intopen_new`.
"""

from __future__ import annotations

from typing import Any

from aumo.core.errors import ValidationBlockedError
from aumo.tools_engine.compilers.base import (
    ToolsCompileRequest,
    ToolsSpaceCard,
    apply_default_organic_splash_policy,
    current_space_request_id,
    encode_platforms,
    enforce_update_and_copy_guards,
    normalize_rids,
    resolve_organic_flag,
    semantic_compare_base,
)

V5_NEW_USER_RULE_ID = 68
V5_SHARED_NATIVE_SPACE_ID = "49000001"
V5_MIX_PLAQUE_SPACE_ID = "31000006"


class ToolsV5Compiler:
    version = 5

    def apply_organic_splash(
        self,
        cards: list[ToolsSpaceCard],
        *,
        is_organic: bool,
        product_id: str,
        exempt_product_ids: list[str],
    ) -> list[ToolsSpaceCard]:
        return apply_default_organic_splash_policy(
            cards,
            is_organic=is_organic,
            product_id=product_id,
            exempt_product_ids=exempt_product_ids,
        )

    @staticmethod
    def _validate_max_audience_and_order(
        req: ToolsCompileRequest,
        cards: list[ToolsSpaceCard],
    ) -> None:
        if "max" not in {a.value for a in req.l2.mediation_platforms}:
            return
        unit_to_role = {v: k for k, v in req.l2.l2_units_by_role.items()}
        for card in cards:
            if card.primary_space_id == V5_SHARED_NATIVE_SPACE_ID:
                continue
            roles_in_card: list[str] = []
            for r in card.rids:
                rid_id = str(r.get("rid_id") or "")
                role = unit_to_role.get(rid_id, "")
                roles_in_card.append(role)
                if req.rule_id == V5_NEW_USER_RULE_ID and "_old" in role:
                    raise ValidationBlockedError(
                        f"MAX V5 audience violation: new-user config (rule_id=68) cannot use _old role {role!r}"
                    )
                if req.rule_id is None and "_new" in role:
                    raise ValidationBlockedError(
                        f"MAX V5 audience violation: old/organic config (rule_id=None) cannot use _new role {role!r}"
                    )
            # Enforce `31000006` ordering: higher floor before unfloored.
            if card.primary_space_id == V5_MIX_PLAQUE_SPACE_ID and len(roles_in_card) >= 2:
                floored_idx = [i for i, rl in enumerate(roles_in_card) if ("_50_" in rl or "_100_" in rl)]
                unfloored_idx = [i for i, rl in enumerate(roles_in_card) if rl in ("intopen_old", "intopen_new")]
                if floored_idx and unfloored_idx and max(floored_idx) > min(unfloored_idx):
                    raise ValidationBlockedError(
                        "MAX V5 `31000006` anchor order violation: higher-floor unit must precede unfloored unit",
                        details={"roles": roles_in_card},
                    )

    def compile_payload(self, req: ToolsCompileRequest) -> dict[str, Any]:
        enforce_update_and_copy_guards(req)
        organic = resolve_organic_flag(req.market_platform, req.media_platform)
        is_dual = len(req.l2.mediation_platforms) > 1
        shared_ids = set(req.shared_unit_ids)
        tpl_ids = set(req.template_unit_ids)

        cards = self.apply_organic_splash(
            req.cards,
            is_organic=organic,
            product_id=req.l2.product_id,
            exempt_product_ids=req.exempt_organic_splash_product_ids,
        )
        self._validate_max_audience_and_order(req, cards)

        ctl = {
            "ccount": int(req.ctl.get("ccount", 2)),
            "sswait": int(req.ctl.get("sswait", 500)),
        }
        spaces: list[dict[str, Any]] = []
        for card in cards:
            if card.is_shared:
                raise ValidationBlockedError("Shared placements forbidden in Tools Engine V5")
            rids = normalize_rids(
                card.rids,
                is_dual_mediation=is_dual,
                shared_unit_ids=shared_ids,
                template_unit_ids=tpl_ids,
                is_copy=req.is_copy,
            )
            # Organic pure splash `31000003` MUST remain grouped even with 1 space_id.
            force_grouped = organic and card.primary_space_id == "31000003"
            is_standalone = (len(card.space_ids) == 1) and (len(rids) == 1) and not force_grouped

            if is_standalone:
                sp: dict[str, Any] = {
                    "space_id": card.space_ids[0],
                    "space_type": " ",  # Single space mandatory for standalone unreferenced V5 card.
                    "ad_type": card.ad_type,
                    "ctl": dict(ctl),
                    "rid": rids,
                }
                if card.extras:
                    sp["extras"] = dict(card.extras)
                spaces.append(sp)
            else:
                # Grouped V5 card: one typed anchor `{primary}-N` per real RID, omitting `space_type`.
                anchor_ids: list[str] = []
                for idx, single_rid in enumerate(rids, start=1):
                    anchor_id = f"{card.primary_space_id}-{idx}"
                    anchor_ids.append(anchor_id)
                    anchor_row: dict[str, Any] = {
                        "space_id": anchor_id,
                        "ad_type": str(card.rids[idx - 1].get("ad_type") or card.ad_type),
                        "ctl": dict(ctl),
                        "rid": [single_rid],
                    }
                    if card.extras:
                        anchor_row["extras"] = dict(card.extras)
                    spaces.append(anchor_row)
                for sid in card.space_ids:
                    spaces.append(
                        {
                            "space_id": sid,
                            "space_type": "ref",
                            "ad_type": card.ad_type,
                            "ctl": dict(ctl),
                            "rid": [{"rid_id": aid} for aid in anchor_ids],
                        }
                    )

        param_json: dict[str, Any] = {
            "ext": {"space_request_id": current_space_request_id(), "stg": req.stg or "3"},
            "platforms": encode_platforms(req),
            "spaces": spaces,
        }
        if not organic:
            param_json["media_platform"] = req.media_platform or req.market_platform

        payload: dict[str, Any] = {
            "app_id": req.l2.product_id,
            "sub_id": req.sub_id,
            "cha": req.cha,
            "config_version": 5,
            # V5 always zeroes legacy targeting fields in favor of outer `rule_id`.
            "group_by_type": 0,
            "country_codes": [],
            "new_user_type": 0,
            "market_platform": "" if organic else req.market_platform,
            "monetize_platform": req.l2.mediation_platforms[0].value,
            "param_json": param_json,
        }
        if req.rule_id is not None:
            payload["rule_id"] = req.rule_id
        if req.remote_id:
            payload["id"] = req.remote_id
        self.validate_payload(payload, req)
        return payload

    def fold_to_cards(self, spaces: list[dict[str, Any]]) -> list[ToolsSpaceCard]:
        anchors: dict[str, dict[str, Any]] = {}
        standalone: list[dict[str, Any]] = []
        refs: list[dict[str, Any]] = []

        for s in spaces:
            st = s.get("space_type")
            if st is None:
                anchors[str(s["space_id"])] = s
            elif st == "ref":
                refs.append(s)
            elif st == " ":
                standalone.append(s)

        cards: list[ToolsSpaceCard] = []
        for s in standalone:
            cards.append(
                ToolsSpaceCard(
                    primary_space_id=str(s["space_id"]),
                    space_ids=[str(s["space_id"])],
                    ad_type=str(s.get("ad_type") or ""),
                    rids=list(s.get("rid") or []),
                    extras=dict(s.get("extras") or {}),
                )
            )
        grouped: dict[tuple[str, ...], list[str]] = {}
        for ref in refs:
            raw_refs = ref.get("ref")
            if raw_refs:
                key = tuple(str(r) for r in raw_refs)
            else:
                key = tuple(str(r.get("rid_id") or "") for r in (ref.get("rid") or []) if isinstance(r, dict))
            grouped.setdefault(key, []).append(str(ref["space_id"]))
        for anchor_tuple, sids in grouped.items():
            primary = anchor_tuple[0].rsplit("-", 1)[0] if anchor_tuple else ""
            rids: list[dict[str, Any]] = []
            ad_type = ""
            extras: dict[str, Any] = {}
            for aid in anchor_tuple:
                a = anchors.get(aid)
                if a:
                    ad_type = ad_type or str(a.get("ad_type") or "")
                    extras = extras or dict(a.get("extras") or {})
                    for r in a.get("rid") or []:
                        rids.append({**r, "ad_type": str(a.get("ad_type") or "")})
            cards.append(
                ToolsSpaceCard(
                    primary_space_id=primary,
                    space_ids=sids,
                    ad_type=ad_type,
                    rids=rids,
                    extras=extras,
                )
            )
        return cards

    def validate_payload(self, payload: dict[str, Any], req: ToolsCompileRequest) -> None:
        _ = req
        pj = payload.get("param_json") or {}
        if int(payload.get("config_version") or 0) != 5:
            raise ValidationBlockedError("V5 compiler requires config_version=5")
        if payload.get("group_by_type") != 0 or payload.get("country_codes") != [] or payload.get("new_user_type") != 0:
            raise ValidationBlockedError("V5 must zero out group_by_type, country_codes, and new_user_type")

        spaces = pj.get("spaces") or []
        referenced: set[str] = set()
        for sp in spaces:
            if sp.get("space_type") == "ref":
                for ref in sp.get("ref") or []:
                    referenced.add(str(ref))
                for rid_item in sp.get("rid") or []:
                    if isinstance(rid_item, dict) and rid_item.get("rid_id"):
                        referenced.add(str(rid_item["rid_id"]))

        for sp in spaces:
            sid = str(sp.get("space_id") or "")
            st = sp.get("space_type")
            if sid in referenced:
                if "space_type" in sp:
                    raise ValidationBlockedError(
                        f"V5 grouped anchor {sid!r} MUST omit `space_type` key entirely"
                    )
                if len(sp.get("rid") or []) != 1:
                    raise ValidationBlockedError(
                        f"V5 grouped anchor {sid!r} MUST contain exactly 1 RID"
                    )
            elif st != "ref" and st != " ":
                raise ValidationBlockedError(
                    f"V5 standalone card {sid!r} MUST set `space_type=' '` (otherwise UI hides card)"
                )

    def semantic_readback_equal(self, sent: dict[str, Any], fetched: dict[str, Any]) -> bool:
        return semantic_compare_base(sent, fetched)
