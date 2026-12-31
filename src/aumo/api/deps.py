"""Shared FastAPI dependencies and optional Bearer token auth for shared-server mode."""

from __future__ import annotations

import hmac
from dataclasses import dataclass, field

from fastapi import HTTPException, Request, status

from aumo.core.config import AumoSettings, ExternalYamlConfig
from aumo.core.crypto import SecretsProvider, build_secrets_provider
from aumo.storage.db import Database


@dataclass
class ApiContext:
    """Application-scoped state without mutating global singletons."""

    settings: AumoSettings
    db: Database
    ext_cfg: ExternalYamlConfig
    _secrets: SecretsProvider | None = field(default=None, init=False, repr=False)

    def get_secrets(self) -> SecretsProvider:
        """Lazily initialize the master key provider only on secret write/rotation."""
        if self._secrets is None:
            self._secrets = build_secrets_provider(self.settings.key_backend, self.settings.master_key)
        return self._secrets


def get_ctx(request: Request) -> ApiContext:
    ctx: ApiContext = request.app.state.ctx
    return ctx


def require_api_token(request: Request) -> None:
    """Enforce Bearer token when `AUMO_API_TOKEN` is configured (D1 Phase 2 readiness)."""
    ctx = get_ctx(request)
    expected = ctx.settings.api_token.strip()
    if not expected:
        return
    auth_header = request.headers.get("Authorization", "")
    prefix = "Bearer "
    if not auth_header.startswith(prefix):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Bearer token",
        )
    provided = auth_header[len(prefix) :].strip()
    if not hmac.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid Bearer token",
        )
