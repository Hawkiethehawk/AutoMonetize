"""Per-account token bucket rate limiter and single-flight re-login lock."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Protocol, TypeVar

T = TypeVar("T")


class RateLimiter(Protocol):
    """Protocol shared by in-process and cross-process async rate limiters."""

    async def acquire(self, key: str) -> None: ...


class TokenBucketRateLimiter:
    """Async per-key rate limiter enforcing both RPM and minimum inter-request spacing."""

    def __init__(self, *, requests_per_minute: int = 30, min_interval_seconds: float = 0.5) -> None:
        self._rpm = max(1, requests_per_minute)
        self._min_interval = max(0.0, min_interval_seconds)
        self._refill_rate = self._rpm / 60.0
        self._capacity = float(max(1, min(self._rpm, 5)))
        self._tokens: dict[str, float] = {}
        self._last_refill: dict[str, float] = {}
        self._last_dispatch: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    def _get_lock(self, key: str) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    async def acquire(self, key: str) -> None:
        """Wait until a single request for `key` is permitted."""
        async with self._get_lock(key):
            while True:
                now = time.monotonic()
                tokens = self._tokens.get(key, self._capacity)
                last_refill = self._last_refill.get(key, now)
                elapsed = max(0.0, now - last_refill)
                tokens = min(self._capacity, tokens + elapsed * self._refill_rate)
                self._tokens[key] = tokens
                self._last_refill[key] = now

                last_disp = self._last_dispatch.get(key, 0.0)
                spacing_wait = max(0.0, (last_disp + self._min_interval) - now)
                token_wait = 0.0 if tokens >= 1.0 else (1.0 - tokens) / self._refill_rate
                wait_for = max(spacing_wait, token_wait)
                if wait_for <= 0.0:
                    self._tokens[key] = max(0.0, tokens - 1.0)
                    self._last_dispatch[key] = now
                    return
                await asyncio.sleep(wait_for)


class SingleFlightLock:
    """Coalesces concurrent async calls sharing the same key into a single execution.

    Prevents 10 parallel apps on the same account from triggering 10 simultaneous
    browser re-logins that kick each other's sessions offline.
    """

    def __init__(self) -> None:
        self._inflight: dict[str, asyncio.Task[object]] = {}
        self._guard = asyncio.Lock()

    async def run(self, key: str, fn: Callable[[], Awaitable[T]]) -> T:
        """Execute `fn` once for concurrent callers sharing `key` and share its outcome."""
        async with self._guard:
            existing = self._inflight.get(key)
            if existing is None:
                task: asyncio.Task[object] = asyncio.create_task(self._invoke(fn))
                self._inflight[key] = task
                is_owner = True
            else:
                task = existing
                is_owner = False

        try:
            result = await asyncio.shield(task)
            return result  # type: ignore[return-value]
        finally:
            if is_owner:
                async with self._guard:
                    if self._inflight.get(key) is task:
                        self._inflight.pop(key, None)

    @staticmethod
    async def _invoke(fn: Callable[[], Awaitable[T]]) -> T:
        return await fn()
