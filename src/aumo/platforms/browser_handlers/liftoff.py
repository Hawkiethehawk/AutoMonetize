"""Native Python Playwright handler for Liftoff (Vungle) Publisher Portal.

Supports:
- `login`: verifies existing `storage_state` or executes official Okta password sign-in
  aligned with archived `liftoff-login.cjs`.
- `create_app`: creates an Android app using authenticated publisher session (never replays
  mutating requests on timeout/5xx).

Security rules:
- Keeps `storage_state` strictly in memory; zero disk persistence or secret logging.
- Never pins minified JS bundle chunk hashes.
- Immediately fails closed with `MFA_REQUIRED` / `captcha_required` on Okta MFA,
  OTP, factor-list, or CAPTCHA challenges (never attempts bypass).
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any, cast

from aumo.platforms.browser_runtime import (
    CHALLENGE_SELECTOR,
    extract_login_credentials,
    is_valid_storage_state,
)

if TYPE_CHECKING:
    from aumo.platforms.browser_runtime import BrowserActionResult

LIFTOFF_APP_ORIGIN = "https://app.vungle.com"
LIFTOFF_IDP_ORIGIN = "https://login.vungle.com"
LIFTOFF_AUTH_ORIGIN = "https://auth-api.vungle.com"
LIFTOFF_PUB_ORIGIN = "https://publisher.vungle.com"
LIFTOFF_API_BASE = "https://publisher-api.vungle.com"

_MFA_STATUSES = frozenset({
    "MFA_REQUIRED",
    "MFA_CHALLENGE",
    "MFA_ENROLL",
    "MFA_ENROLL_ACTIVATE",
})
_AUTHN_FAILURE_MAP: dict[str, str] = {
    "PASSWORD_EXPIRED": "password_expired",
    "PASSWORD_WARN": "password_warning",
    "LOCKED_OUT": "account_locked",
    "PASSWORD_RESET": "password_reset_required",
    "RECOVERY": "account_recovery_required",
    "RECOVERY_CHALLENGE": "recovery_challenge_required",
    "UNAUTHENTICATED": "unauthenticated",
}
_SUPPORTED_ACTIONS = frozenset({"login", "create_app"})


def classify_liftoff_authn_status(status: str | None) -> tuple[bool, str, str]:
    """Classify Okta `/api/v1/authn` status into `(ok, error_code, error_message)`."""
    norm = str(status or "").strip().upper()
    if norm == "SUCCESS":
        return True, "", ""
    if norm in _MFA_STATUSES:
        return (
            False,
            "MFA_REQUIRED",
            f"Liftoff Okta MFA required ({norm}); manual 6-digit OTP verification needed",
        )
    mapped = _AUTHN_FAILURE_MAP.get(norm)
    if mapped:
        return False, "login_failed", f"Liftoff Okta authentication blocked ({mapped})"
    return False, "login_failed", f"Liftoff Okta authentication rejected (status={norm or 'unknown'})"


def _normalize_category(raw: str) -> str:
    val = raw.strip().lower()
    if val in ("games", "game") or any(k in val for k in ("game", "puzzle", "casual", "arcade")):
        return "Games"
    return "Non-Gaming"


async def _has_challenge(page: Any) -> bool:
    return bool(await page.locator(CHALLENGE_SELECTOR).count() > 0)


async def _extract_publisher_token(context: Any, page: Any) -> str:
    cookies = await context.cookies(LIFTOFF_PUB_ORIGIN)
    for c in cookies:
        if c.get("name") == "_ps_token" and c.get("value"):
            return str(c["value"])
    try:
        tok = await page.evaluate(
            """() => {
                try {
                    const raw = localStorage.getItem('authUser');
                    if (!raw) return '';
                    const parsed = JSON.parse(raw);
                    return String(parsed.token || parsed.accessToken || '');
                } catch { return ''; }
            }"""
        )
        return str(tok or "").strip()
    except Exception:
        return ""


async def _liftoff_auto_login(
    page: Any,
    context: Any,
    login_creds: tuple[str, str],
    *,
    timeout_seconds: float,
) -> BrowserActionResult | None:
    """Drive official Okta login -> publisher handoff; return None on success or failure result."""
    from aumo.platforms.browser_runtime import BrowserActionResult

    username, password = login_creds
    authn_error: list[tuple[str, str]] = []
    publisher_ready: list[bool] = []

    async def _on_response(resp: Any) -> None:
        url = str(resp.url)
        if url.startswith(f"{LIFTOFF_IDP_ORIGIN}/api/v1/authn"):
            if resp.status != 200:
                authn_error.append(("login_failed", f"Liftoff Okta authn HTTP {resp.status}"))
                return
            try:
                body = await resp.json()
            except Exception:
                return
            if isinstance(body, dict):
                ok, err_code, err_msg = classify_liftoff_authn_status(body.get("status"))
                if not ok:
                    authn_error.append((err_code, err_msg))
        elif (
            url.startswith(f"{LIFTOFF_AUTH_ORIGIN}/auth")
            and resp.request.method == "POST"
            and resp.status == 200
        ):
            publisher_ready.append(True)

    page.on("response", _on_response)
    try:
        await page.goto(f"{LIFTOFF_APP_ORIGIN}/login", wait_until="domcontentloaded")
        if await _has_challenge(page):
            return BrowserActionResult(
                ok=False,
                error_code="MFA_REQUIRED",
                error_message="Liftoff Okta MFA/CAPTCHA challenge detected; failing closed",
            )

        pw_input = page.locator("#okta-signin-password:visible")
        await pw_input.first.wait_for(state="visible", timeout=timeout_seconds * 1000.0)
        if await _has_challenge(page):
            return BrowserActionResult(
                ok=False,
                error_code="MFA_REQUIRED",
                error_message="Liftoff Okta MFA/CAPTCHA challenge detected; failing closed",
            )

        user_input = page.locator("#okta-signin-username:visible")
        submit_btn = page.locator("#okta-signin-submit:visible")
        if await user_input.count() != 1 or await pw_input.count() != 1 or await submit_btn.count() != 1:
            return BrowserActionResult(
                ok=False,
                error_code="login_form_unavailable",
                error_message="Liftoff Okta login form controls not uniquely visible",
            )

        await user_input.fill(username)
        await pw_input.fill(password)
        if await _has_challenge(page):
            return BrowserActionResult(
                ok=False,
                error_code="MFA_REQUIRED",
                error_message="Liftoff Okta MFA/CAPTCHA challenge detected; failing closed",
            )

        await submit_btn.click()

        max_polls = max(1, int(timeout_seconds / 0.25))
        for _ in range(max_polls):
            if authn_error:
                err_code, err_msg = authn_error[0]
                return BrowserActionResult(ok=False, error_code=err_code, error_message=err_msg)
            if await _has_challenge(page):
                return BrowserActionResult(
                    ok=False,
                    error_code="MFA_REQUIRED",
                    error_message="Liftoff Okta MFA/OTP challenge triggered; manual verification required",
                )
            # Handle optional platform selector after Okta exchange.
            if page.url.startswith(f"{LIFTOFF_APP_ORIGIN}/login"):
                chooser = page.locator('[data-testid="publisher-selfserve-redirect"]:visible')
                if await chooser.count() == 1:
                    await chooser.click()
            if (
                page.url.startswith(LIFTOFF_PUB_ORIGIN)
                and (publisher_ready or await _extract_publisher_token(context, page))
                and await page.locator('input[type="password"]:visible').count() == 0
            ):
                return None
            await asyncio.sleep(0.25)

        return BrowserActionResult(
            ok=False,
            error_code="session_expired",
            error_message="Liftoff Okta login timed out before publisher session handoff",
        )
    finally:
        page.remove_listener("response", _on_response)


async def run_liftoff_action(
    *,
    action: str,
    params: dict[str, Any],
    storage_state: dict[str, Any] | None = None,
    credentials: dict[str, Any] | None = None,
    headless: bool = True,
    timeout_seconds: float = 60.0,
    browser_channel: str | None = "msedge",
) -> BrowserActionResult:
    """Execute Liftoff portal browser action with in-memory `storage_state` and fail-closed Okta login."""
    from aumo.platforms.browser_runtime import BrowserActionResult

    if action not in _SUPPORTED_ACTIONS:
        return BrowserActionResult(
            ok=False,
            error_code="unsupported_action",
            error_message=f"Unsupported Liftoff browser action: {action!r}",
        )

    has_state = is_valid_storage_state(storage_state)
    login_creds = extract_login_credentials(credentials)
    if not has_state and login_creds is None:
        return BrowserActionResult(
            ok=False,
            error_code="session_expired",
            error_message="Liftoff browser_session storage_state is missing; re-login required",
        )

    from playwright.async_api import async_playwright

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
                pub_token = ""
                if has_state:
                    await page.goto(f"{LIFTOFF_PUB_ORIGIN}/", wait_until="domcontentloaded")
                    if await _has_challenge(page):
                        return BrowserActionResult(
                            ok=False,
                            error_code="MFA_REQUIRED",
                            error_message="Liftoff portal requires Okta MFA/CAPTCHA verification; failing closed",
                        )
                    if "login" not in page.url.lower():
                        pub_token = await _extract_publisher_token(context, page)

                if not pub_token:
                    if login_creds is None:
                        return BrowserActionResult(
                            ok=False,
                            error_code="session_expired",
                            error_message="Liftoff publisher session expired; re-login required",
                        )
                    login_err = await _liftoff_auto_login(
                        page,
                        context,
                        login_creds,
                        timeout_seconds=timeout_seconds,
                    )
                    if login_err is not None:
                        return login_err
                    refreshed_state = dict(await context.storage_state())
                    pub_token = await _extract_publisher_token(context, page)

                if action == "login":
                    state_out = refreshed_state or dict(await context.storage_state())
                    return BrowserActionResult(
                        ok=True,
                        data={"session_verified": True, "relogged_in": refreshed_state is not None},
                        storage_state=state_out,
                    )

                # action == "create_app"
                package_name = str(params.get("package_name") or "").strip()
                app_name = str(params.get("app_name") or params.get("name") or "").strip()
                store_url = str(
                    params.get("store_url")
                    or (f"https://play.google.com/store/apps/details?id={package_name}" if package_name else "")
                ).strip()
                if not package_name or not app_name:
                    return BrowserActionResult(
                        ok=False,
                        error_code="validation_blocked",
                        error_message="Liftoff create_app requires package_name and app_name",
                        storage_state=refreshed_state,
                    )
                if not pub_token:
                    return BrowserActionResult(
                        ok=False,
                        error_code="session_expired",
                        error_message="Liftoff publisher token unavailable after login",
                        storage_state=refreshed_state,
                    )

                body = {
                    "platform": "android",
                    "name": app_name,
                    "isCoppa": bool(params.get("coppa", False)),
                    "store": {
                        "id": package_name,
                        "category": _normalize_category(str(params.get("category") or "")),
                        "url": store_url,
                    },
                }
                headers = {
                    "Authorization": f"Bearer {pub_token}",
                    "Content-Type": "application/json",
                }
                # Idempotent read-only check before issuing create.
                existing_resp = await context.request.get(
                    f"{LIFTOFF_API_BASE}/api/v1/applications",
                    headers=headers,
                    timeout=timeout_seconds * 1000.0,
                )
                try:
                    if existing_resp.status == 401:
                        return BrowserActionResult(
                            ok=False,
                            error_code="session_expired",
                            error_message="Liftoff publisher token rejected (HTTP 401)",
                            storage_state=refreshed_state,
                        )
                    if existing_resp.status == 200:
                        raw_list = await existing_resp.text()
                        apps = json.loads(raw_list) if raw_list.strip() else []
                        if isinstance(apps, list):
                            for item in apps:
                                store = item.get("store") if isinstance(item, dict) else None
                                if isinstance(store, dict) and str(store.get("id") or "") == package_name:
                                    app_id = str(item.get("id") or item.get("vungleAppId") or "")
                                    return BrowserActionResult(
                                        ok=True,
                                        data={"id": app_id, "reused": True},
                                        storage_state=refreshed_state or dict(await context.storage_state()),
                                    )
                finally:
                    await existing_resp.dispose()

                # Dispatch single create request (90s timeout, never replay on failure).
                create_resp = await context.request.post(
                    f"{LIFTOFF_API_BASE}/api/v1/applications",
                    headers=headers,
                    data=body,
                    timeout=max(timeout_seconds, 90.0) * 1000.0,
                )
                try:
                    c_status = create_resp.status
                    c_text = await create_resp.text()
                finally:
                    await create_resp.dispose()

                if c_status == 401:
                    return BrowserActionResult(
                        ok=False,
                        error_code="session_expired",
                        error_message="Liftoff publisher session expired during create_app (HTTP 401)",
                        storage_state=refreshed_state,
                    )
                if c_status == 400:
                    return BrowserActionResult(
                        ok=False,
                        error_code="liftoff_app_ads_txt",
                        error_message=c_text[:8192].strip(),
                        data={"http_status": c_status, "body": c_text[:8192]},
                        storage_state=refreshed_state,
                    )
                if c_status >= 400:
                    return BrowserActionResult(
                        ok=False,
                        error_code="liftoff_create_failed",
                        error_message=f"Liftoff create_app HTTP {c_status}: {re.sub(r'\s+', ' ', c_text)[:300]}",
                        storage_state=refreshed_state,
                    )
                parsed = json.loads(c_text) if c_text.strip() else {}
                new_id = str(parsed.get("id") or parsed.get("vungleAppId") or "") if isinstance(parsed, dict) else ""
                return BrowserActionResult(
                    ok=True,
                    data={"id": new_id, "reused": False},
                    storage_state=dict(await context.storage_state()),
                )
            finally:
                await page.close()
                await context.close()
        finally:
            await browser.close()
