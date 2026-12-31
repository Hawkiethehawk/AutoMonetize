"""Unified authentication & silent re-login middleware (AuthMiddleware).

Fixes the legacy 4-way disconnect where re-login only lived in old DAG `prepare()`.
Every platform adapter routes authenticated operations through this middleware.

Tiers:
- Tier 0: Static API key (no refresh/login needed).
- Tier 1: API token auto-refresh (5-min lead buffer, in-memory cache).
- Tier 2: Browser silent re-login (SingleFlightLock, max 2 retries).
- Tier 3: Scoped single-account human blocker (exit code 10; sibling accounts continue).

CRITICAL INVARIANT (post-write disconnect):
Once a mutating request has been dispatched (`mutating=True`), an auth error or
timeout MUST trigger re-auth + read-only `reconcile_fn`, NEVER blind replay of
the mutating operation.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from aumo.core.errors import (
    AuthError,
    ExternalBlockerError,
    ExternalBlockerKind,
    UncertainStateError,
)
from aumo.core.models import AuthTier
from aumo.core.rate_limit import SingleFlightLock

T = TypeVar("T")

TOKEN_REFRESH_LEAD_SECONDS = 300.0
DEFAULT_MAX_RELOGIN_ATTEMPTS = 2


@dataclass(slots=True)
class CachedSession:
    """In-memory cached session/token for a single account."""

    token: str
    expires_at: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def is_valid(self, *, lead_seconds: float = TOKEN_REFRESH_LEAD_SECONDS) -> bool:
        if not self.token:
            return False
        if self.expires_at is None:
            return True
        return (self.expires_at - lead_seconds) > time.monotonic()


class SessionExpiredError(AuthError):
    """Signals that an operation failed due to an expired/invalid session or token."""


class AuthMiddleware:
    """Coordinates Tier 0–3 authentication with per-account single-flight locking."""

    def __init__(self, *, max_relogin_attempts: int = DEFAULT_MAX_RELOGIN_ATTEMPTS) -> None:
        self._max_relogin_attempts = max(1, max_relogin_attempts)
        self._single_flight = SingleFlightLock()
        self._sessions: dict[str, CachedSession] = {}
        self._blocked_accounts: dict[str, ExternalBlockerError] = {}

    @staticmethod
    def _account_key(platform: str, account_id: int) -> str:
        return f"{platform}:{account_id}"

    def is_blocked(self, platform: str, account_id: int) -> ExternalBlockerError | None:
        """Return active human blocker for a single account if any."""
        return self._blocked_accounts.get(self._account_key(platform, account_id))

    def clear_blocker(self, platform: str, account_id: int) -> None:
        """Clear a resolved external blocker after human OTP/QR/captcha completion."""
        self._blocked_accounts.pop(self._account_key(platform, account_id), None)

    def get_cached_session(self, platform: str, account_id: int) -> CachedSession | None:
        """Return cached in-memory session even if local disk cache had ACL issues."""
        return self._sessions.get(self._account_key(platform, account_id))

    def set_cached_session(self, platform: str, account_id: int, session: CachedSession) -> None:
        self._sessions[self._account_key(platform, account_id)] = session

    async def ensure_session(
        self,
        *,
        platform: str,
        account_id: int,
        tier: AuthTier,
        refresh_fn: Callable[[], Awaitable[CachedSession]] | None = None,
        relogin_fn: Callable[[], Awaitable[CachedSession]] | None = None,
        force: bool = False,
    ) -> CachedSession | None:
        """Ensure a valid session for Tier 1/2 accounts using single-flight locking."""
        if tier == AuthTier.TIER_0_STATIC_KEY:
            return None

        key = self._account_key(platform, account_id)
        existing_blocker = self._blocked_accounts.get(key)
        if existing_blocker is not None and not force:
            raise existing_blocker

        cached = self._sessions.get(key)
        if not force and cached is not None and cached.is_valid():
            return cached

        if tier == AuthTier.TIER_3_HUMAN_GATE:
            blocker = ExternalBlockerError(
                ExternalBlockerKind.CREDENTIAL_INVALID,
                f"Account {key} requires human authentication",
                platform=platform,
                account_id=account_id,
            )
            self._blocked_accounts[key] = blocker
            raise blocker

        async def _acquire() -> CachedSession:
            # Double-check cache inside single-flight owner (prevents redundant refreshes).
            current = self._sessions.get(key)
            if not force and current is not None and current.is_valid():
                return current

            if tier == AuthTier.TIER_1_API_TOKEN_REFRESH:
                if refresh_fn is None:
                    raise AuthError(f"Tier 1 account {key} is missing refresh_fn")
                try:
                    new_session = await refresh_fn()
                except ExternalBlockerError as exc:
                    self._blocked_accounts[key] = exc
                    raise
                self._sessions[key] = new_session
                self._blocked_accounts.pop(key, None)
                return new_session

            # Tier 2: silent browser re-login with bounded retries.
            if relogin_fn is None:
                raise AuthError(f"Tier 2 account {key} is missing relogin_fn")
            last_err: Exception | None = None
            for _attempt in range(self._max_relogin_attempts):
                try:
                    new_session = await relogin_fn()
                    self._sessions[key] = new_session
                    self._blocked_accounts.pop(key, None)
                    return new_session
                except ExternalBlockerError as exc:
                    self._blocked_accounts[key] = exc
                    raise
                except Exception as exc:
                    last_err = exc
            blocker = ExternalBlockerError(
                ExternalBlockerKind.CREDENTIAL_INVALID,
                f"Silent re-login failed for {key} after {self._max_relogin_attempts} attempts: {last_err}",
                platform=platform,
                account_id=account_id,
            )
            self._blocked_accounts[key] = blocker
            raise blocker

        return await self._single_flight.run(key, _acquire)

    async def execute(
        self,
        *,
        platform: str,
        account_id: int,
        tier: AuthTier,
        operation: Callable[[CachedSession | None], Awaitable[T]],
        mutating: bool = False,
        refresh_fn: Callable[[], Awaitable[CachedSession]] | None = None,
        relogin_fn: Callable[[], Awaitable[CachedSession]] | None = None,
        reconcile_fn: Callable[[CachedSession | None], Awaitable[T]] | None = None,
    ) -> T:
        """Run an authenticated platform operation with safe re-auth & post-write guard.

        - Read operations (`mutating=False`): on `SessionExpiredError`, refresh/re-login
          once (under SingleFlightLock) and retry `operation` once.
        - Mutating operations (`mutating=True`): on `SessionExpiredError` or timeout
          AFTER dispatch, refresh/re-login and run `reconcile_fn` read-only — NEVER
          replay `operation`.
        """
        session = await self.ensure_session(
            platform=platform,
            account_id=account_id,
            tier=tier,
            refresh_fn=refresh_fn,
            relogin_fn=relogin_fn,
        )
        try:
            return await operation(session)
        except TimeoutError as exc:
            if mutating:
                if reconcile_fn is not None:
                    return await reconcile_fn(session)
                raise UncertainStateError(
                    f"Mutating operation timed out on {platform}:{account_id}; read-only reconcile required",
                    details={"platform": platform, "account_id": account_id},
                ) from exc
            raise
        except SessionExpiredError as exc:
            if tier == AuthTier.TIER_0_STATIC_KEY:
                blocker = ExternalBlockerError(
                    ExternalBlockerKind.CREDENTIAL_INVALID,
                    f"Static credentials rejected for {platform}:{account_id}: {exc}",
                    platform=platform,
                    account_id=account_id,
                )
                self._blocked_accounts[self._account_key(platform, account_id)] = blocker
                raise blocker from exc

            new_session = await self.ensure_session(
                platform=platform,
                account_id=account_id,
                tier=tier,
                refresh_fn=refresh_fn,
                relogin_fn=relogin_fn,
                force=True,
            )
            if mutating:
                if reconcile_fn is not None:
                    return await reconcile_fn(new_session)
                raise UncertainStateError(
                    f"Mutating operation hit session expiry on {platform}:{account_id}; re-authenticated, read-only reconcile required",
                    details={"platform": platform, "account_id": account_id},
                ) from exc
            return await operation(new_session)
