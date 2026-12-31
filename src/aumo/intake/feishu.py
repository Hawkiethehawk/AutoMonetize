"""Strictly READ-ONLY Feishu Bitable demand table intake client.

By design, this module exposes NO write, update, or delete methods.
All table identifiers and base URLs are supplied externally via `config/aumo.yaml`.
"""

from __future__ import annotations

import os
import re
from typing import Any

import httpx
from pydantic import BaseModel, Field

from aumo.core.config import FeishuConfig, FeishuDemandTableConfig
from aumo.core.errors import ValidationBlockedError

_PACKAGE_RE = re.compile(r"[?&]id=([a-zA-Z0-9._]+)")

# Normalizes shorthand market platform names to canonical tokens.
_MARKET_ALIASES: dict[str, str] = {
    "apl": "applovin",
    "applovin": "applovin",
    "mtg": "mintegral",
    "mintegral": "mintegral",
    "google": "google",
    "bigo": "bigo",
    "unity": "unity",
    "tiktok": "pangle",
    "pangle": "pangle",
}

_MEDIATION_ALIASES: dict[str, str] = {
    "topon": "topon",
    "admob": "admob",
    "max": "max",
    "applovin": "max",
    "applovin max": "max",
}


class DemandRecord(BaseModel):
    """Normalized read-only app demand entry extracted from a Feishu Bitable row."""

    record_id: str = ""
    internal_code: str = ""
    product_id: str = ""
    app_name: str = ""
    package_name: str = ""
    store_url: str = ""
    category: str = "regular_game"
    market_platforms: list[str] = Field(default_factory=list)
    mediation_platforms: list[str] = Field(default_factory=list)
    max_account_hint: str = ""
    raw_fields: dict[str, Any] = Field(default_factory=dict)


def _extract_text(value: Any) -> str:
    """Flatten Feishu Bitable cell values (str, list of rich text segments, link dict)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, dict):
        if "link" in value:
            return str(value["link"]).strip()
        if "text" in value:
            return str(value["text"]).strip()
        return ""
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            t = _extract_text(item)
            if t:
                parts.append(t)
        return ",".join(parts)
    return str(value).strip()


def _split_tokens(raw: str) -> list[str]:
    if not raw:
        return []
    parts = re.split(r"[,;/，；、\s]+", raw.strip())
    return [p.strip().lower() for p in parts if p.strip()]


def _pick(fields: dict[str, Any], *candidates: str) -> Any:
    for key in candidates:
        if key in fields and fields[key] not in (None, ""):
            return fields[key]
    lower_map = {k.lower().strip(): v for k, v in fields.items()}
    for key in candidates:
        val = lower_map.get(key.lower().strip())
        if val not in (None, ""):
            return val
    return None


def classify_category(internal_code: str, raw_type: str = "") -> str:
    """Classify app category following deterministic naming rules."""
    code_l = internal_code.lower()
    type_l = raw_type.lower()
    if "game" in code_l or "\u6e38\u620f" in type_l:
        if "wz" in code_l or "\u7f51\u8d5a" in type_l:
            return "reward_game"
        return "regular_game"
    return "utility"


def normalize_demand_record(record_id: str, fields: dict[str, Any]) -> DemandRecord:
    """Normalize a raw Feishu Bitable row into a `DemandRecord`."""
    internal_code = _extract_text(_pick(fields, "internal_code", "内部编号", "编号", "产品编号"))
    product_id = _extract_text(_pick(fields, "product_id", "产品ID", "产品id", "在投项目ID"))
    app_name = _extract_text(_pick(fields, "app_name", "产品名称", "应用名称", "名称"))
    store_url = _extract_text(_pick(fields, "store_url", "GP链接", "商店链接", "包链接", "链接"))
    package_name = _extract_text(_pick(fields, "package_name", "包名", "package"))
    if not package_name and store_url:
        m = _PACKAGE_RE.search(store_url)
        if m:
            package_name = m.group(1)

    raw_type = _extract_text(_pick(fields, "category", "类型", "项目组", "备注"))
    category = classify_category(internal_code, raw_type)

    raw_markets = _extract_text(_pick(fields, "market_platforms", "投放平台", "买量平台"))
    market_platforms: list[str] = []
    for tok in _split_tokens(raw_markets):
        norm = _MARKET_ALIASES.get(tok, tok)
        if norm not in market_platforms:
            market_platforms.append(norm)

    raw_meds = _extract_text(_pick(fields, "mediation_platforms", "变现平台", "聚合平台", "聚合"))
    mediation_platforms: list[str] = []
    for tok in _split_tokens(raw_meds):
        med_norm = _MEDIATION_ALIASES.get(tok)
        if med_norm and med_norm not in mediation_platforms:
            mediation_platforms.append(med_norm)

    max_account_hint = _extract_text(_pick(fields, "max_account", "max账户", "MAX账户", "MAX账号"))

    return DemandRecord(
        record_id=record_id,
        internal_code=internal_code,
        product_id=product_id,
        app_name=app_name,
        package_name=package_name,
        store_url=store_url,
        category=category,
        market_platforms=market_platforms,
        mediation_platforms=mediation_platforms,
        max_account_hint=max_account_hint,
        raw_fields=dict(fields),
    )


class FeishuIntakeClient:
    """Strictly read-only Feishu Bitable client (zero write methods)."""

    def __init__(
        self,
        config: FeishuConfig,
        *,
        timeout: float = 20.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._timeout = timeout
        self._http_client = http_client

    def _get_table(self, table_key: str) -> FeishuDemandTableConfig:
        tbl = self._config.demand_tables.get(table_key)
        if tbl is None or not tbl.app_token or not tbl.table_id:
            raise ValidationBlockedError(
                f"Feishu read-only table {table_key!r} is not configured in config/aumo.yaml"
            )
        return tbl

    async def _fetch_tenant_token(self, client: httpx.AsyncClient) -> str:
        app_id = os.environ.get(self._config.app_id_env, "").strip()
        app_secret = os.environ.get(self._config.app_secret_env, "").strip()
        if not app_id or not app_secret:
            raise ValidationBlockedError(
                f"Missing Feishu credentials in env ({self._config.app_id_env}/{self._config.app_secret_env})"
            )
        resp = await client.post(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") != 0 or not data.get("tenant_access_token"):
            raise ValidationBlockedError(f"Feishu token error: code={data.get('code')}")
        return str(data["tenant_access_token"])

    async def fetch_records(
        self,
        table_key: str,
        *,
        query: str | None = None,
        page_size: int = 100,
    ) -> list[DemandRecord]:
        """Read-only paginated fetch of records from a configured Bitable table."""
        tbl = self._get_table(table_key)
        records: list[DemandRecord] = []
        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=self._timeout)
        try:
            token = await self._fetch_tenant_token(client)
            page_token = ""
            while True:
                params: dict[str, Any] = {"page_size": min(max(1, page_size), 500)}
                if tbl.view_id:
                    params["view_id"] = tbl.view_id
                if page_token:
                    params["page_token"] = page_token
                url = (
                    f"https://open.feishu.cn/open-apis/bitable/v1/apps/"
                    f"{tbl.app_token}/tables/{tbl.table_id}/records"
                )
                resp = await client.get(
                    url,
                    params=params,
                    headers={"Authorization": f"Bearer {token}"},
                )
                resp.raise_for_status()
                body = resp.json()
                if body.get("code") != 0:
                    raise ValidationBlockedError(f"Feishu bitable read error: code={body.get('code')}")
                payload = body.get("data") or {}
                for item in payload.get("items") or []:
                    rec = normalize_demand_record(str(item.get("record_id", "")), item.get("fields") or {})
                    if query:
                        q = query.strip().lower()
                        haystack = f"{rec.internal_code} {rec.product_id} {rec.package_name} {rec.app_name}".lower()
                        if q not in haystack:
                            continue
                    records.append(rec)
                if not payload.get("has_more"):
                    break
                page_token = str(payload.get("page_token") or "")
                if not page_token:
                    break
        finally:
            if owns_client:
                await client.aclose()
        return records

    async def fetch_matching_records(
        self,
        table_key: str,
        *,
        identifiers: list[str] | None = None,
        query: str | None = None,
        page_size: int = 100,
    ) -> tuple[list[DemandRecord], list[str]]:
        """Fetch records and match one or more package/code/product identifiers deterministically."""
        cleaned_ids = [i.strip() for i in (identifiers or []) if i.strip()]
        rows = await self.fetch_records(
            table_key,
            query=None if cleaned_ids else query,
            page_size=page_size,
        )
        if not cleaned_ids:
            return rows, []

        matched: list[DemandRecord] = []
        missing: list[str] = []
        seen_keys: set[str] = set()
        for ident in cleaned_ids:
            needle = ident.lower()
            found: DemandRecord | None = None
            for rec in rows:
                exact_pool = {
                    rec.package_name.lower(),
                    rec.internal_code.lower(),
                    rec.product_id.lower(),
                }
                if needle in exact_pool:
                    found = rec
                    break
            if found is None:
                for rec in rows:
                    haystack = f"{rec.package_name} {rec.internal_code} {rec.app_name}".lower()
                    if needle in haystack:
                        found = rec
                        break
            if found is None:
                missing.append(ident)
                continue
            dedup_key = found.record_id or found.package_name or found.internal_code
            if dedup_key not in seen_keys:
                seen_keys.add(dedup_key)
                matched.append(found)
        return matched, missing


def demand_record_to_plan_app(rec: DemandRecord) -> dict[str, Any]:
    """Convert a normalized read-only Feishu `DemandRecord` into an `ExecutionPlanner` app dict."""
    return {
        "package_name": rec.package_name,
        "product_id": rec.product_id,
        "internal_code": rec.internal_code,
        "app_name": rec.app_name,
        "category": rec.category,
        "store_url": rec.store_url,
        "market_platforms": list(rec.market_platforms),
        "mediation_platforms": list(rec.mediation_platforms),
        "max_account_hint": rec.max_account_hint,
    }
