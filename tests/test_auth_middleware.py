"""Tests for unified AuthMiddleware (Tier 0–3, SingleFlight, post-write guard)."""

from __future__ import annotations

import asyncio

import pytest

from aumo.auth.middleware import AuthMiddleware, CachedSession, SessionExpiredError
from aumo.core.errors import ExternalBlockerError, ExternalBlockerKind, UncertainStateError
from aumo.core.models import AuthTier


@pytest.mark.asyncio
async def test_single_flight_coalesces_concurrent_relogins() -> None:
    mw = AuthMiddleware()
    calls = 0

    async def relogin() -> CachedSession:
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return CachedSession(token="fresh-token")

    async def op(sess: CachedSession | None) -> str:
        assert sess is not None
        return sess.token

    results = await asyncio.gather(
        *[
            mw.execute(
                platform="bigo",
                account_id=10,
                tier=AuthTier.TIER_2_BROWSER_SILENT_RELOGIN,
                operation=op,
                relogin_fn=relogin,
            )
            for _ in range(10)
        ]
    )
    assert results == ["fresh-token"] * 10
    assert calls == 1


@pytest.mark.asyncio
async def test_read_retries_once_on_session_expiry() -> None:
    mw = AuthMiddleware()
    mw.set_cached_session("topon", 1, CachedSession(token="stale"))
    op_calls = 0
    relogins = 0

    async def relogin() -> CachedSession:
        nonlocal relogins
        relogins += 1
        return CachedSession(token="renewed")

    async def op(sess: CachedSession | None) -> str:
        nonlocal op_calls
        op_calls += 1
        if sess and sess.token == "stale":
            raise SessionExpiredError("code=9000")
        return "ok-renewed"

    res = await mw.execute(
        platform="topon",
        account_id=1,
        tier=AuthTier.TIER_2_BROWSER_SILENT_RELOGIN,
        operation=op,
        mutating=False,
        relogin_fn=relogin,
    )
    assert res == "ok-renewed"
    assert relogins == 1
    assert op_calls == 2


@pytest.mark.asyncio
async def test_post_write_expiry_never_replays_mutating_op() -> None:
    mw = AuthMiddleware()
    mw.set_cached_session("topon", 2, CachedSession(token="stale"))
    post_calls = 0
    reconcile_calls = 0

    async def relogin() -> CachedSession:
        return CachedSession(token="renewed")

    async def post_op(_sess: CachedSession | None) -> str:
        nonlocal post_calls
        post_calls += 1
        raise SessionExpiredError("expired during write")

    async def reconcile_op(sess: CachedSession | None) -> str:
        nonlocal reconcile_calls
        reconcile_calls += 1
        assert sess is not None and sess.token == "renewed"
        return "reconciled"

    res = await mw.execute(
        platform="topon",
        account_id=2,
        tier=AuthTier.TIER_2_BROWSER_SILENT_RELOGIN,
        operation=post_op,
        mutating=True,
        relogin_fn=relogin,
        reconcile_fn=reconcile_op,
    )
    assert res == "reconciled"
    assert post_calls == 1
    assert reconcile_calls == 1


@pytest.mark.asyncio
async def test_post_write_timeout_without_reconcile_raises_uncertain() -> None:
    mw = AuthMiddleware()
    mw.set_cached_session("max", 3, CachedSession(token="ok"))

    async def post_op(_sess: CachedSession | None) -> str:
        raise TimeoutError("boom")

    with pytest.raises(UncertainStateError):
        await mw.execute(
            platform="max",
            account_id=3,
            tier=AuthTier.TIER_0_STATIC_KEY,
            operation=post_op,
            mutating=True,
        )


@pytest.mark.asyncio
async def test_single_account_blocker_does_not_block_sibling_account() -> None:
    mw = AuthMiddleware()

    async def blocked_relogin() -> CachedSession:
        raise ExternalBlockerError(
            ExternalBlockerKind.LIFTOFF_OKTA_OTP,
            "OTP required",
            platform="liftoff",
            account_id=101,
        )

    async def healthy_relogin() -> CachedSession:
        return CachedSession(token="ok-102")

    with pytest.raises(ExternalBlockerError):
        await mw.execute(
            platform="liftoff",
            account_id=101,
            tier=AuthTier.TIER_2_BROWSER_SILENT_RELOGIN,
            operation=lambda s: asyncio.sleep(0, result="x"),
            relogin_fn=blocked_relogin,
        )

    ok = await mw.execute(
        platform="liftoff",
        account_id=102,
        tier=AuthTier.TIER_2_BROWSER_SILENT_RELOGIN,
        operation=lambda s: asyncio.sleep(0, result=s.token if s else ""),
        relogin_fn=healthy_relogin,
    )
    assert ok == "ok-102"
