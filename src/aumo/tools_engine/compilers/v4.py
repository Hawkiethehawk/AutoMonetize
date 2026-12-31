"""Tools Engine V4 compiler plugin (`ext.stg="3"`, 5-item `ctl`, flat `space_type="wf"`)."""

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


class ToolsV4Compiler:
    version = 4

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

        # V4 flattens every logical space_id into its own `space_type="wf"` row.
        spaces: list[dict[str, Any]] = []
        seen_sids: set[str] = set()
        for card in cards:
            if card.is_shared:
                raise ValidationBlockedError("Shared placements forbidden in Tools Engine V4")
            rids = normalize_rids(
                card.rids,
                is_dual_mediation=is_dual,
                shared_unit_ids=shared_ids,
                template_unit_ids=tpl_ids,
                is_copy=req.is_copy,
            )
            for sid in card.space_ids:
                if sid in seen_sids:
                    raise ValidationBlockedError(f"Duplicate space_id in V4 config: {sid!r}")
                seen_sids.add(sid)
                wf_rids: list[dict[str, Any]] = []
                for r in rids:
                    item = dict(r)
                    item["rid_type"] = "" if sid != card.primary_space_id else card.ad_type
                    wf_rids.append(item)
                row: dict[str, Any] = {
                    "space_id": sid,
                    "space_type": "wf",
                    "ad_type": card.ad_type,
                    "rid": wf_rids,
                }
                if card.extras:
                    row["extras"] = dict(card.extras)
                spaces.append(row)

        ctl = {
            "ccount": int(req.ctl.get("ccount", 2)),
            "sswait": int(req.ctl.get("sswait", 500)),
            "ridtimeout": int(req.ctl.get("ridtimeout", 0)),
            "sptimeout": int(req.ctl.get("sptimeout", 0)),
            "cachecount": int(req.ctl.get("cachecount", 0)),
        }
        param_json: dict[str, Any] = {
            "platforms": encode_platforms(req),
            "ext": {"stg": "3"},  # V4 strictly locked to "3"
            "ctl": ctl,
            "group_by_type": req.group_by_type,
            "country_codes": [] if req.group_by_type == 0 else list(req.country_codes),
            "new_user_type": req.new_user_type,
            "spaces": spaces,
            "space_request_id": current_space_request_id(),
        }
        if not organic:
            param_json["media_platform"] = req.media_platform or req.market_platform

        payload: dict[str, Any] = {
            "app_id": req.l2.product_id,
            "cha": req.cha,
            "sub_id": req.sub_id,
            "market_platform": "" if organic else req.market_platform,
            "monetize_platform": req.l2.mediation_platforms[0].value,
            "config_version": 4,
            "rule_id": None,
            "param_json": param_json,
        }
        if req.remote_id:
            payload["id"] = req.remote_id
        self.validate_payload(payload, req)
        return payload

    def fold_to_cards(self, spaces: list[dict[str, Any]]) -> list[ToolsSpaceCard]:
        return [
            ToolsSpaceCard(
                primary_space_id=str(s["space_id"]),
                space_ids=[str(s["space_id"])],
                ad_type=str(s.get("ad_type") or ""),
                rids=list(s.get("rid") or []),
                extras=dict(s.get("extras") or {}),
            )
            for s in spaces
        ]

    def validate_payload(self, payload: dict[str, Any], req: ToolsCompileRequest) -> None:
        _ = req
        pj = payload.get("param_json") or {}
        if int(payload.get("config_version") or 0) != 4:
            raise ValidationBlockedError("V4 compiler requires config_version=4")
        if (pj.get("ext") or {}).get("stg") != "3":
            raise ValidationBlockedError("V4 ext.stg must be strictly '3'")
        for sp in pj.get("spaces") or []:
            if sp.get("space_type") != "wf":
                raise ValidationBlockedError("V4 spaces must use space_type='wf'")
        required_ctl = {"ccount", "sswait", "ridtimeout", "sptimeout", "cachecount"}
        if set((pj.get("ctl") or {}).keys()) != required_ctl:
            raise ValidationBlockedError(f"V4 ctl must contain {sorted(required_ctl)}")

    def semantic_readback_equal(self, sent: dict[str, Any], fetched: dict[str, Any]) -> bool:
        return semantic_compare_base(sent, fetched)
