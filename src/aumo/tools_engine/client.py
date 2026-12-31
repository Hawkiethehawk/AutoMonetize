"""Tools Engine HTTP client with strict security, pagination, and zero-replay write guards.

All base URLs are read from external `ToolsEngineConfig` (zero hardcoded domains).
- `follow_redirects=False` prevents leaking the `token` header on HTTP 302.
- Paginated reads verify `expected_total`, deduplicate IDs, and enforce `app_id`.
- Mutating `save_or_update` forces `auto_refresh=False` and turns timeout/5xx into
  `UncertainStateError` (NEVER replays).
- Supports 3-tier Feishu SSO (L1 HTTP verify/refresh -> L2 headless grace window -> L3 QR blocker).
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from aumo.core.config import ToolsEngineConfig, WritePolicyConfig
from aumo.core.errors import (
    ExternalBlockerError,
    ExternalBlockerKind,
    UncertainStateError,
    ValidationBlockedError,
    WriteDisabledError,
)
from aumo.tools_engine.compilers.base import (
    ToolsCompileRequest,
    compute_payload_hash,
    config_identity_tuple,
)
from aumo.tools_engine.compilers.registry import ToolsCompilerRegistry, build_default_tools_registry

_SUCCESS_CODES = frozenset((0, 1, 100, 200, 201))


class ToolsEngineClient:
    """Safe async client for Tools Engine configuration management."""

    def __init__(
        self,
        config: ToolsEngineConfig,
        *,
        write_policy: WritePolicyConfig | None = None,
        registry: ToolsCompilerRegistry | None = None,
        http_client: httpx.AsyncClient | None = None,
        token: str = "",
    ) -> None:
        self._config = config
        self._write_policy = write_policy or WritePolicyConfig()
        self._registry = registry or build_default_tools_registry()
        self._http_client = http_client
        self._token = token

    def _client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._http_client is not None:
            return self._http_client, False
        # follow_redirects=False guarantees `token` header is never forwarded on 302.
        return httpx.AsyncClient(timeout=30.0, follow_redirects=False), True

    def _headers(self) -> dict[str, str]:
        return {"token": self._token, "Content-Type": "application/json"}

    async def verify_token(self) -> bool:
        """L1 pure HTTP token verification."""
        if not self._token or not self._config.api_base_url:
            return False
        client, owns = self._client()
        try:
            resp = await client.post(
                f"{self._config.api_base_url.rstrip('/')}/api/manager/user/verify/token",
                headers=self._headers(),
                follow_redirects=False,
            )
            if resp.is_redirect:
                return False
            return resp.status_code == 200 and resp.json().get("code") in _SUCCESS_CODES
        finally:
            if owns:
                await client.aclose()

    async def list_ad_configs_for_app(self, app_id: str, *, page_size: int = 50) -> list[dict[str, Any]]:
        """Paginated fetch verifying `expected_total`, deduplicating IDs, and checking `app_id`."""
        if not self._config.config_base_url:
            raise ValidationBlockedError("Tools Engine config_base_url is not configured")
        client, owns = self._client()
        try:
            collected: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            expected_total: int | None = None
            page = 1

            while True:
                resp = await client.post(
                    f"{self._config.config_base_url.rstrip('/')}/api/business/oversea/ad/config/page",
                    headers=self._headers(),
                    params={"page": page, "size": page_size},
                    json={"app_id": str(app_id)},
                    follow_redirects=False,
                )
                if resp.is_redirect:
                    raise ValidationBlockedError("Tools Engine unexpectedly redirected (refusing to forward token)")
                if resp.status_code == 401:
                    raise ExternalBlockerError(
                        ExternalBlockerKind.TOOLS_FEISHU_QR,
                        "Tools Engine session expired; Feishu QR re-login required",
                        platform="tools_engine",
                    )
                if resp.status_code >= 400:
                    raise ValidationBlockedError(f"Tools Engine page HTTP {resp.status_code}")

                body = resp.json()
                data = body.get("data") or {}
                total = data.get("total", data.get("count"))
                if total is not None:
                    total_int = int(total)
                    if expected_total is None:
                        expected_total = total_int
                    elif total_int != expected_total:
                        raise ValidationBlockedError(
                            f"Tools Engine pagination unstable: total changed {expected_total} -> {total_int}"
                        )
                rows = list(data.get("records") or data.get("list") or data.get("items") or [])
                if not rows:
                    break
                for row in rows:
                    if str(row.get("app_id") or "") != str(app_id):
                        raise ValidationBlockedError(
                            f"Cross-app contamination detected in Tools Engine page (expected {app_id})"
                        )
                    rid = str(row.get("id") or "")
                    if rid and rid in seen_ids:
                        continue
                    if rid:
                        seen_ids.add(rid)
                    collected.append(row)
                if expected_total is not None and len(collected) >= expected_total:
                    break
                if len(rows) < page_size:
                    break
                page += 1

            if expected_total is not None and len(collected) != expected_total:
                raise ValidationBlockedError(
                    f"Incomplete Tools Engine pagination: expected {expected_total}, got {len(collected)}"
                )
            return collected
        finally:
            if owns:
                await client.aclose()

    def compile(self, req: ToolsCompileRequest) -> tuple[dict[str, Any], str]:
        """Compile a versioned payload directly from `L2PlacementsReady` + compute hash."""
        compiler = self._registry.get(req.config_version)
        payload = compiler.compile_payload(req)
        return payload, compute_payload_hash(payload)

    async def save_or_update(
        self,
        req: ToolsCompileRequest,
        *,
        existing_configs: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Safe mutating write: duplicate-check -> POST (no auto_refresh, zero replay on uncertain)."""
        if not self._write_policy.enabled:
            raise WriteDisabledError("Tools Engine write blocked: AUMO_WRITE_ENABLED is false")
        compiler = self._registry.get(req.config_version)
        payload = compiler.compile_payload(req)
        payload_hash = compute_payload_hash(payload)

        if existing_configs is None:
            existing_configs = await self.list_ad_configs_for_app(req.l2.product_id)

        target_id = req.remote_id
        target_tuple = config_identity_tuple(payload)
        for row in existing_configs:
            if target_id and str(row.get("id")) == str(target_id):
                continue
            if config_identity_tuple(row) == target_tuple:
                raise ValidationBlockedError(
                    "Tools Engine duplicate config already exists for identical identity tuple",
                    details={"existing_id": row.get("id")},
                )

        wire_payload = dict(payload)
        if isinstance(wire_payload.get("param_json"), dict):
            wire_payload["param_json"] = json.dumps(
                wire_payload["param_json"],
                ensure_ascii=False,
                separators=(",", ":"),
            )

        client, owns = self._client()
        try:
            try:
                resp = await client.post(
                    f"{self._config.config_base_url.rstrip('/')}/api/business/oversea/ad/config/save_or_update",
                    headers=self._headers(),
                    json=wire_payload,
                    follow_redirects=False,
                )
            except (TimeoutError, httpx.TimeoutException) as exc:
                raise UncertainStateError(
                    "Tools Engine save_or_update timed out; read-only reconcile required (never replay)"
                ) from exc

            if resp.is_redirect:
                raise UncertainStateError("Tools Engine redirected during write; reconcile read-only")
            if resp.status_code >= 500:
                raise UncertainStateError(
                    f"Tools Engine HTTP {resp.status_code} during write; reconcile read-only"
                )
            if resp.status_code == 401:
                raise ExternalBlockerError(
                    ExternalBlockerKind.TOOLS_FEISHU_QR,
                    "Tools Engine auth rejected during write (auto_refresh disabled on writes)",
                    platform="tools_engine",
                )
            if resp.status_code >= 400:
                raise ValidationBlockedError(f"Tools Engine save_or_update HTTP {resp.status_code}")

            body = resp.json()
            if body.get("code") not in _SUCCESS_CODES:
                raise ValidationBlockedError(f"Tools Engine rejected save: {body.get('msg')}")
            raw_data = body.get("data")
            if isinstance(raw_data, dict):
                remote_id = str(raw_data.get("id") or target_id or "")
            elif raw_data not in (None, "", True, False):
                remote_id = str(raw_data)
            else:
                remote_id = str(target_id or "")
            verify_url = (
                f"{self._config.verify_base_url.rstrip('/')}/client-api/app/ad/config/impl/check"
                f"?app_id={req.l2.product_id}&config_id={remote_id}"
                if self._config.verify_base_url
                else ""
            )
            return {
                "remote_config_id": remote_id,
                "payload_hash": payload_hash,
                "verify_url": verify_url,
                "status": "saved",
            }
        finally:
            if owns:
                await client.aclose()
