"""Tools Engine V3 compiler plugin (grouped anchor `space_type=" "`, 2-item `ctl`)."""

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


class ToolsV3Compiler:
    version = 3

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

        spaces: list[dict[str, Any]] = []
        for card in cards:
            if card.is_shared:
                raise ValidationBlockedError("Shared placements forbidden in Tools Engine V3")
            rids = normalize_rids(
                card.rids,
                is_dual_mediation=is_dual,
                shared_unit_ids=shared_ids,
                template_unit_ids=tpl_ids,
                is_copy=req.is_copy,
            )
            if len(card.space_ids) <= 1:
                sid = card.space_ids[0] if card.space_ids else card.primary_space_id
                spaces.append(
                    {
                        "space_id": sid,
                        "space_type": " ",
                        "ad_type": card.ad_type,
                        "rid": rids,
                        **({"extras": card.extras} if card.extras else {}),
                    }
                )
            else:
                anchor_id = f"{card.primary_space_id}-1"
                spaces.append(
                    {
                        "space_id": anchor_id,
                        "space_type": " ",
                        "ad_type": card.ad_type,
                        "rid": rids,
                        **({"extras": card.extras} if card.extras else {}),
                    }
                )
                for sid in card.space_ids:
                    spaces.append(
                        {
                            "space_id": sid,
                            "space_type": "ref",
                            "ref": [anchor_id],
                            "ad_type": card.ad_type,
                        }
                    )

        ctl = {
            "ccount": int(req.ctl.get("ccount", 2)),
            "sswait": int(req.ctl.get("sswait", 500)),
        }
        param_json: dict[str, Any] = {
            "platforms": encode_platforms(req),
            "ext": {"stg": req.stg or "1"},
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
            "config_version": 3,
            "rule_id": None,
            "param_json": param_json,
        }
        if req.remote_id:
            payload["id"] = req.remote_id
        self.validate_payload(payload, req)
        return payload

    def fold_to_cards(self, spaces: list[dict[str, Any]]) -> list[ToolsSpaceCard]:
        anchors = {str(s["space_id"]): s for s in spaces if s.get("space_type") == " "}
        grouped: dict[str, list[str]] = {k: [] for k in anchors}
        for s in spaces:
            if s.get("space_type") == "ref":
                for ref in s.get("ref") or []:
                    if str(ref) in grouped:
                        grouped[str(ref)].append(str(s["space_id"]))
        cards: list[ToolsSpaceCard] = []
        for aid, a in anchors.items():
            sids = grouped.get(aid) or [aid]
            primary = aid.rsplit("-", 1)[0] if aid.endswith("-1") else aid
            cards.append(
                ToolsSpaceCard(
                    primary_space_id=primary,
                    space_ids=sids,
                    ad_type=str(a.get("ad_type") or ""),
                    rids=list(a.get("rid") or []),
                    extras=dict(a.get("extras") or {}),
                )
            )
        return cards

    def validate_payload(self, payload: dict[str, Any], req: ToolsCompileRequest) -> None:
        _ = req
        pj = payload.get("param_json") or {}
        if int(payload.get("config_version") or 0) != 3:
            raise ValidationBlockedError("V3 compiler requires config_version=3")
        if set((pj.get("ctl") or {}).keys()) != {"ccount", "sswait"}:
            raise ValidationBlockedError("V3 ctl must contain exactly {ccount, sswait}")

    def semantic_readback_equal(self, sent: dict[str, Any], fetched: dict[str, Any]) -> bool:
        return semantic_compare_base(sent, fetched)
