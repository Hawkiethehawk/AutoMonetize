"""Base protocol, shared platform encoding, and all 18 historical pitfall guards
for pluggable Tools Engine version compilers (V3, V4, V5, and future V6+).
"""

from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Protocol

from pydantic import BaseModel, Field

from aumo.core.errors import ValidationBlockedError
from aumo.core.models import L2PlacementsReady


class ToolsSpaceCard(BaseModel):
    """Logical space card input representing one UI card in Tools Engine."""

    primary_space_id: str
    space_ids: list[str]
    ad_type: str
    rids: list[dict[str, Any]] = Field(default_factory=list)
    extras: dict[str, Any] = Field(default_factory=dict)
    is_shared: bool = False  # TopOn shared placements are strictly forbidden


class ToolsCompileRequest(BaseModel):
    """Inputs to compile one Tools Engine configuration payload."""

    l2: L2PlacementsReady
    config_version: int
    market_platform: str = ""  # "" or null -> organic
    media_platform: str | None = None
    cha: str = ""
    sub_id: str = ""
    group_by_type: int = 0
    country_codes: list[str] = Field(default_factory=list)
    new_user_type: int = 0
    rule_id: int | None = None  # V5: 68=new user, None=old/organic
    stg: str | None = None
    ctl: dict[str, int] = Field(default_factory=dict)
    cards: list[ToolsSpaceCard] = Field(default_factory=list)
    remote_id: str | None = None  # MUST be None on copy; explicit on update
    confirmed_update_remote_ids: list[str] = Field(default_factory=list)
    exempt_organic_splash_product_ids: list[str] = Field(default_factory=list)
    max_sdk_key: str = ""
    shared_unit_ids: list[str] = Field(default_factory=list)
    is_copy: bool = False
    template_remote_id: str | None = None
    template_unit_ids: list[str] = Field(default_factory=list)


class ToolsCompiler(Protocol):
    """Five pure-function plugin contract for each Tools Engine config version."""

    version: int

    def compile_payload(self, req: ToolsCompileRequest) -> dict[str, Any]: ...

    def fold_to_cards(self, spaces: list[dict[str, Any]]) -> list[ToolsSpaceCard]: ...

    def apply_organic_splash(
        self,
        cards: list[ToolsSpaceCard],
        *,
        is_organic: bool,
        product_id: str,
        exempt_product_ids: list[str],
    ) -> list[ToolsSpaceCard]: ...

    def validate_payload(self, payload: dict[str, Any], req: ToolsCompileRequest) -> None: ...

    def semantic_readback_equal(
        self,
        sent: dict[str, Any],
        fetched: dict[str, Any],
    ) -> bool: ...


# ---------------------------------------------------------------------------
# Shared Helpers & Guards (reused across V3/V4/V5/V6+ compilers)
# ---------------------------------------------------------------------------


def normalize_sub_id(value: Any) -> str:
    """Normalize None/empty `sub_id` to `""` while strictly preserving `"0"`."""
    if value is None:
        return ""
    return str(value)


def normalize_mediation_tuple(platforms: list[str]) -> tuple[str, ...]:
    return tuple(sorted({p.strip().lower() for p in platforms if p.strip()}))


def config_identity_tuple(payload: dict[str, Any]) -> tuple[Any, ...]:
    """Business uniqueness key INCLUDING normalized mediation platforms."""
    pj = payload.get("param_json") or {}
    if isinstance(pj, str):
        pj = json.loads(pj)
    plat_names = [str(p.get("platform_name") or "") for p in (pj.get("platforms") or [])]
    return (
        str(payload.get("app_id") or ""),
        normalize_sub_id(payload.get("sub_id")),
        str(payload.get("cha") or "").casefold(),
        str(payload.get("market_platform") or "").casefold(),
        normalize_mediation_tuple(plat_names),
        int(payload.get("config_version") or 0),
        int(pj.get("group_by_type") or 0),
        tuple(sorted(str(c).upper() for c in (pj.get("country_codes") or []))),
        int(pj.get("new_user_type") or 0),
        payload.get("rule_id"),
    )


def is_organic_market(market_platform: Any, media_platform: Any) -> bool:
    """Fail-closed organic detector requiring outer & inner fields to agree."""
    outer_empty = market_platform is None or str(market_platform).strip() == ""
    inner_empty = media_platform is None or str(media_platform).strip() == ""
    if outer_empty != inner_empty:
        raise ValidationBlockedError(
            "Inconsistent market_platform and media_platform (one empty, one non-empty)",
            details={"market_platform": market_platform, "media_platform": media_platform},
        )
    return outer_empty and inner_empty


def resolve_organic_flag(market_platform: str, media_platform: str | None) -> bool:
    """Resolve compile-time organic mode: omitted `media_platform` defaults to `market_platform`."""
    effective_inner = market_platform if media_platform is None else media_platform
    return is_organic_market(market_platform, effective_inner)


def encode_platforms(req: ToolsCompileRequest) -> list[dict[str, str]]:
    """Encode `param_json.platforms[]` for TopOn, AdMob, and MAX."""
    encoded: list[dict[str, str]] = []
    for agg in req.l2.mediation_platforms:
        name = agg.value
        info = req.l2.platform_apps.get(name)
        if name == "topon":
            if info is None or not info.app_id or not info.app_key:
                raise ValidationBlockedError("Tools TopOn config requires app_id and app_key")
            encoded.append({"platform_name": "topon", "appid": info.app_id, "ak": info.app_key})
        elif name == "admob":
            if info is None or not info.app_id.startswith("ca-app-pub-"):
                raise ValidationBlockedError("Tools AdMob config requires full ca-app-pub-...~... app_id")
            encoded.append({"platform_name": "admob", "appid": info.app_id, "ak": "0"})
        elif name == "max":
            sdk_key = req.max_sdk_key.strip()
            if not sdk_key:
                raise ValidationBlockedError("Tools MAX config requires account-level max_sdk_key")
            encoded.append({"platform_name": "max", "appid": req.l2.package_name, "ak": sdk_key})
        else:
            encoded.append({"platform_name": name, "appid": "", "ak": "0"})
    return encoded


def normalize_rids(
    rids: list[dict[str, Any]],
    *,
    is_dual_mediation: bool,
    shared_unit_ids: set[str],
    template_unit_ids: set[str],
    is_copy: bool,
) -> list[dict[str, Any]]:
    """Enforce single- vs dual-mediation `rid[].platform` & block shared/unreplaced RIDs."""
    out: list[dict[str, Any]] = []
    for r in rids:
        rid_id = str(r.get("rid_id") or "").strip()
        if not rid_id:
            raise ValidationBlockedError("Tools Engine rid_id cannot be empty")
        if rid_id in shared_unit_ids:
            raise ValidationBlockedError(
                f"TopOn shared placement ID {rid_id!r} is strictly forbidden in Tools Engine"
            )
        if is_copy and rid_id in template_unit_ids:
            raise ValidationBlockedError(
                f"Unreplaced template RID detected in copy output: {rid_id!r}"
            )
        if not is_dual_mediation and rid_id.startswith("ca-app-pub-"):
            raise ValidationBlockedError(
                f"AdMob RID {rid_id!r} is forbidden inside single-mediation config"
            )
        entry: dict[str, Any] = {"rid_id": rid_id}
        if is_dual_mediation:
            plat = str(r.get("platform") or "").strip().lower()
            if not plat:
                raise ValidationBlockedError(
                    f"Dual/multi mediation requires rid[].platform on {rid_id!r}"
                )
            entry["platform"] = plat
        out.append(entry)
    return out


def apply_default_organic_splash_policy(
    cards: list[ToolsSpaceCard],
    *,
    is_organic: bool,
    product_id: str,
    exempt_product_ids: list[str],
) -> list[ToolsSpaceCard]:
    """Keep only pure `31000003` for splash on organic traffic (preserves standalone `31000007`)."""
    if not is_organic or str(product_id) in {str(x) for x in exempt_product_ids}:
        return list(cards)
    out: list[ToolsSpaceCard] = []
    for card in cards:
        if card.ad_type == "splash":
            if "31000003" in card.space_ids or card.primary_space_id == "31000003":
                # Strip extra splash IDs (31000004/05/39000001) and keep pure 31000003.
                out.append(
                    card.model_copy(
                        update={
                            "primary_space_id": "31000003",
                            "space_ids": ["31000003"],
                        }
                    )
                )
            continue
        out.append(card)
    return out


def enforce_update_and_copy_guards(req: ToolsCompileRequest) -> None:
    """Prevent accidental heterogeneous overwrite via `copy_items[].remote_id`."""
    if req.is_copy and req.remote_id:
        raise ValidationBlockedError(
            "Copy mode MUST NOT set remote_id (prevents cross-mediation overwrite)"
        )
    if req.remote_id and req.remote_id not in req.confirmed_update_remote_ids:
        raise ValidationBlockedError(
            f"In-place update of remote_id={req.remote_id!r} requires explicit confirmed_update_remote_ids"
        )


def compute_payload_hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def current_space_request_id() -> str:
    """10-digit Unix timestamp refreshed on every save."""
    return str(int(time.time()))


def semantic_compare_base(sent: dict[str, Any], fetched: dict[str, Any]) -> bool:
    """Compare sent vs fetched config ignoring whitespace, `updated_at`, and `version_tag`."""
    if str(sent.get("app_id")) != str(fetched.get("app_id")):
        return False
    if normalize_sub_id(sent.get("sub_id")) != normalize_sub_id(fetched.get("sub_id")):
        return False
    if str(sent.get("cha") or "") != str(fetched.get("cha") or ""):
        return False
    if str(sent.get("market_platform") or "") != str(fetched.get("market_platform") or ""):
        return False
    if sent.get("rule_id") != fetched.get("rule_id"):
        return False
    if int(sent.get("config_version") or 0) != int(fetched.get("config_version") or 0):
        return False
    s_pj = sent.get("param_json")
    f_pj = fetched.get("param_json")
    if isinstance(s_pj, str):
        s_pj = json.loads(s_pj)
    if isinstance(f_pj, str):
        f_pj = json.loads(f_pj)
    return s_pj == f_pj


def orient_dict_options(raw_items: list[dict[str, Any]]) -> dict[str, str]:
    """Normalize Tools Engine `/dict/list` where `key` is label and `val` is submit value."""
    return {str(item["key"]): str(item["val"]) for item in raw_items if "key" in item and "val" in item}
