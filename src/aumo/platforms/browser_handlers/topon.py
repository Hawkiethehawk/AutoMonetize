"""Native Python Playwright handler for TopOn Publisher Portal.

Supports:
- `login`: verifies existing `storage_state` or signs in with `login_password` credentials.
- `create_shared_placement`: creates a shared placement via portal session after auth check.

Security rules:
- Keeps `storage_state` strictly in memory; zero disk persistence or secret logging.
- Never pins minified JS bundle chunk hashes.
- Immediately fails closed on CAPTCHA/OTP/human-verification challenges (never bypasses).
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any, cast

from aumo.platforms.browser_runtime import (
    CHALLENGE_SELECTOR,
    extract_login_credentials,
    is_valid_storage_state,
)

if TYPE_CHECKING:
    from aumo.platforms.browser_runtime import BrowserActionResult

TOPON_ORIGIN = "https://app.toponad.com"
TOPON_LOGIN_PATH = "/m/login"
TOPON_HOME_PATH = "/m/app"
_DEFAULT_PROBE_ENDPOINT = "/v3/account/me"
_SUPPORTED_ACTIONS = frozenset({"login", "create_shared_placement"})


def _classify_topon_auth_error(http_status: int, payload: dict[str, Any] | None) -> tuple[str, str]:
    """Classify TopOn portal auth/response errors into structured codes."""
    if http_status in (401, 403):
        return "session_expired", f"TopOn portal session expired (HTTP {http_status})"
    if not isinstance(payload, dict):
        return "topon_response_invalid", f"Unexpected TopOn portal response (HTTP {http_status})"
    code = payload.get("code")
    msg = str(payload.get("msg") or payload.get("message") or "")
    low = f"{code} {msg}".lower()
    if any(tok in low for tok in ("captcha", "verify", "slider", "challenge", "otp", "mfa", "robot")):
        return "captcha_required", f"TopOn captcha/human verification required ({msg or code})"
    if code in (401, 403, 9000, 10001) or any(tok in low for tok in ("login", "session", "expired", "unauth")):
        return "session_expired", f"TopOn portal session expired ({msg or code})"
    return "topon_portal_error", f"TopOn portal rejected request: code={code} msg={msg}"


def _is_topon_login_url(url: str) -> bool:
    low = url.lower()
    return "/login" in low or "/signin" in low


async def _has_challenge(page: Any) -> bool:
    return bool(await page.locator(CHALLENGE_SELECTOR).count() > 0)


async def _probe_topon_session(page: Any, probe_endpoint: str) -> tuple[bool, int, dict[str, Any] | None]:
    endpoint = probe_endpoint if probe_endpoint.startswith("/") else f"/{probe_endpoint}"
    try:
        result = await page.evaluate(
            """async (ep) => {
                const r = await fetch(ep, {method: 'GET', credentials: 'include'});
                let body = null;
                try { body = await r.json(); } catch {}
                return {status: r.status, body};
            }""",
            endpoint,
        )
    except Exception:
        return False, 0, None
    if not isinstance(result, dict):
        return False, 0, None
    status = int(result.get("status") or 0)
    body = result.get("body") if isinstance(result.get("body"), dict) else None
    code = body.get("code") if body is not None else None
    ok = status == 200 and body is not None and code in (None, 0, 200, "0", "200")
    return ok, status, body


async def _topon_auto_login(
    page: Any,
    login_creds: tuple[str, str],
    *,
    timeout_seconds: float,
    probe_endpoint: str,
) -> BrowserActionResult | None:
    """Perform semantic TopOn portal login; return None on success or failure result."""
    from aumo.platforms.browser_runtime import BrowserActionResult

    username, password = login_creds
    await page.goto(f"{TOPON_ORIGIN}{TOPON_LOGIN_PATH}", wait_until="domcontentloaded")
    if await _has_challenge(page):
        return BrowserActionResult(
            ok=False,
            error_code="captcha_required",
            error_message="TopOn login requires CAPTCHA/human verification; failing closed",
        )

    pw_input = page.locator('input[type="password"]:visible')
    await pw_input.first.wait_for(state="visible", timeout=timeout_seconds * 1000.0)
    if await _has_challenge(page):
        return BrowserActionResult(
            ok=False,
            error_code="captcha_required",
            error_message="TopOn login requires CAPTCHA/human verification; failing closed",
        )

    user_input = page.locator(
        'input[type="email"]:visible,'
        'input[name*="email" i]:visible,'
        'input[name*="user" i]:visible,'
        'input[placeholder*="email" i]:visible,'
        'input[placeholder*="邮箱" i]:visible,'
        'input[type="text"]:visible'
    )
    submit_btn = page.locator(
        'button[type="submit"]:visible,'
        'button:visible'
    ).filter(has_text=re.compile(r"^(Log\s*in|Sign\s*in|Login|登\s*录)$", re.I))

    if await user_input.count() < 1 or await pw_input.count() < 1 or await submit_btn.count() < 1:
        return BrowserActionResult(
            ok=False,
            error_code="login_form_unavailable",
            error_message="TopOn portal login form controls not uniquely visible",
        )

    await user_input.first.fill(username)
    await pw_input.first.fill(password)
    if await _has_challenge(page):
        return BrowserActionResult(
            ok=False,
            error_code="captcha_required",
            error_message="TopOn login requires CAPTCHA/human verification; failing closed",
        )

    await submit_btn.first.click()
    max_polls = max(1, int(timeout_seconds / 0.25))
    for _ in range(max_polls):
        if await _has_challenge(page):
            return BrowserActionResult(
                ok=False,
                error_code="captcha_required",
                error_message="TopOn login triggered CAPTCHA/OTP challenge; failing closed",
            )
        if not _is_topon_login_url(page.url):
            ok, st, body = await _probe_topon_session(page, probe_endpoint)
            if ok:
                return None
            if st in (401, 403):
                err_code, err_msg = _classify_topon_auth_error(st, body)
                return BrowserActionResult(ok=False, error_code=err_code, error_message=err_msg)
            # Still transitioning SPA after redirect.
            if await pw_input.count() == 0:
                return None
        await asyncio.sleep(0.25)

    return BrowserActionResult(
        ok=False,
        error_code="session_expired",
        error_message="TopOn portal auto-login timed out before establishing verified session",
    )


async def run_topon_action(
    *,
    action: str,
    params: dict[str, Any],
    storage_state: dict[str, Any] | None = None,
    credentials: dict[str, Any] | None = None,
    headless: bool = True,
    timeout_seconds: float = 60.0,
    browser_channel: str | None = "msedge",
) -> BrowserActionResult:
    """Execute TopOn portal browser action with in-memory `storage_state` and fail-closed login."""
    from aumo.platforms.browser_runtime import BrowserActionResult

    if action not in _SUPPORTED_ACTIONS:
        return BrowserActionResult(
            ok=False,
            error_code="unsupported_action",
            error_message=f"Unsupported TopOn browser action: {action!r}",
        )

    has_state = is_valid_storage_state(storage_state)
    login_creds = extract_login_credentials(credentials)
    if not has_state and login_creds is None:
        return BrowserActionResult(
            ok=False,
            error_code="session_expired",
            error_message="TopOn browser_session storage_state is missing; re-login required",
        )

    from playwright.async_api import async_playwright

    probe_endpoint = str(params.get("probe_endpoint") or _DEFAULT_PROBE_ENDPOINT)

    async with async_playwright() as pw:
        launch_kwargs: dict[str, Any] = {"headless": headless}
        if browser_channel:
            launch_kwargs["channel"] = browser_channel
        browser = await pw.chromium.launch(**launch_kwargs)
        try:
            ctx_kwargs: dict[str, Any] = {
                "service_workers": "block",
                "accept_downloads": False,
                "locale": "en-US",
            }
            if has_state:
                ctx_kwargs["storage_state"] = cast(Any, storage_state)
            context = await browser.new_context(**ctx_kwargs)
            context.set_default_timeout(timeout_seconds * 1000.0)
            page = await context.new_page()
            refreshed_state: dict[str, Any] | None = None
            try:
                session_ok = False
                if has_state:
                    await page.goto(f"{TOPON_ORIGIN}{TOPON_HOME_PATH}", wait_until="domcontentloaded")
                    if await _has_challenge(page):
                        return BrowserActionResult(
                            ok=False,
                            error_code="captcha_required",
                            error_message="TopOn portal requires CAPTCHA/human verification; failing closed",
                        )
                    if not _is_topon_login_url(page.url):
                        session_ok, st, body = await _probe_topon_session(page, probe_endpoint)
                        if not session_ok and st not in (0, 401, 403):
                            err_code, err_msg = _classify_topon_auth_error(st, body)
                            if err_code == "captcha_required":
                                return BrowserActionResult(ok=False, error_code=err_code, error_message=err_msg)

                if not session_ok:
                    if login_creds is None:
                        return BrowserActionResult(
                            ok=False,
                            error_code="session_expired",
                            error_message="TopOn portal session expired; re-login required",
                        )
                    login_err = await _topon_auto_login(
                        page,
                        login_creds,
                        timeout_seconds=timeout_seconds,
                        probe_endpoint=probe_endpoint,
                    )
                    if login_err is not None:
                        return login_err
                    refreshed_state = dict(await context.storage_state())

                if action == "login":
                    state_out = refreshed_state or dict(await context.storage_state())
                    return BrowserActionResult(
                        ok=True,
                        data={"session_verified": True, "relogged_in": refreshed_state is not None},
                        storage_state=state_out,
                    )

                # action == "create_shared_placement"
                app_id = str(params.get("app_id") or "").strip()
                name = str(params.get("name") or "").strip()
                adformat = str(params.get("adformat") or "").strip()
                placement_ids = list(params.get("placement_ids") or [])
                if not app_id or not name or not adformat or not placement_ids:
                    return BrowserActionResult(
                        ok=False,
                        error_code="validation_blocked",
                        error_message="TopOn shared placement requires app_id, name, adformat, and placement_ids",
                        storage_state=refreshed_state,
                    )

                # Check for challenge gate before issuing portal request.
                if await _has_challenge(page):
                    return BrowserActionResult(
                        ok=False,
                        error_code="captcha_required",
                        error_message="TopOn portal requires CAPTCHA/human verification; failing closed",
                        storage_state=refreshed_state,
                    )

                reply = await page.evaluate(
                    """async (body) => {
                        const r = await fetch('/v3/shared_placement', {
                            method: 'POST',
                            credentials: 'include',
                            headers: {'Content-Type': 'application/json'},
                            body: JSON.stringify(body),
                        });
                        let data = null;
                        try { data = await r.json(); } catch {}
                        return {status: r.status, data};
                    }""",
                    {
                        "app_id": app_id,
                        "name": name,
                        "adformat": adformat,
                        "placement_ids": placement_ids,
                        "unbind_others_on_share": 0,
                    },
                )
                r_status = int(reply.get("status") or 0) if isinstance(reply, dict) else 0
                r_data = reply.get("data") if isinstance(reply, dict) and isinstance(reply.get("data"), dict) else None
                code = r_data.get("code") if r_data is not None else None
                pid = str(((r_data or {}).get("data") or {}).get("placement_id") or "").strip()
                if r_status == 200 and r_data is not None and code in (None, 0, 200, "0", "200") and pid:
                    return BrowserActionResult(
                        ok=True,
                        data={"placement_id": pid},
                        storage_state=dict(await context.storage_state()),
                    )
                err_code, err_msg = _classify_topon_auth_error(r_status, r_data)
                if err_code == "topon_portal_error" and not pid:
                    err_code = "topon_shared_placement_unverified"
                return BrowserActionResult(
                    ok=False,
                    error_code=err_code,
                    error_message=err_msg,
                    storage_state=refreshed_state,
                )
            finally:
                await page.close()
                await context.close()
        finally:
            await browser.close()
