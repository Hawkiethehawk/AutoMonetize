"""Playwright for Python browser runtime abstraction.

Replaces all 72 legacy Node.js `.cjs` scripts with a single clean Python protocol.
- Lazy-imports `playwright.async_api` only when a browser action actually runs.
- Passes credentials and `storageState` strictly in-memory (no temp plaintext files).
- Never pins minified JS bundle chunk hashes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

CHALLENGE_SELECTOR = (
    'input[autocomplete="one-time-code"]:visible,'
    'input[name="passCode"]:visible,'
    'input[name*="captcha" i]:visible,'
    'input[id*="captcha" i]:visible,'
    'input[name*="otp" i]:visible,'
    'iframe[src*="captcha" i]:visible,'
    'iframe[src*="challenge" i]:visible,'
    '.geetest_panel:visible,.geetest_holder:visible,'
    '.cf-turnstile:visible,'
    '[class*="captcha_verify"]:visible,'
    '[class*="secsdk-captcha"]:visible,'
    '[data-se="factor-list"]:visible,'
    '[data-se="o-form-input-code"]:visible'
)


def is_valid_storage_state(storage_state: dict[str, Any] | None) -> bool:
    """Return True when `storage_state` is an in-memory dict containing cookies."""
    return isinstance(storage_state, dict) and bool(storage_state.get("cookies"))


def extract_login_credentials(credentials: dict[str, Any] | None) -> tuple[str, str] | None:
    """Extract `(username, password)` from flat or nested secret dicts without logging."""
    if not isinstance(credentials, dict):
        return None
    candidates: list[dict[str, Any]] = [credentials]
    for key in ("login_password", "browser", "portal"):
        nested = credentials.get(key)
        if isinstance(nested, dict):
            candidates.append(nested)
    for item in candidates:
        user = str(item.get("email") or item.get("username") or item.get("account") or "").strip()
        password = item.get("password")
        if user and isinstance(password, str) and password:
            return user, password
    return None


def notify_session_refreshed(
    callback: Callable[[dict[str, Any]], None] | None,
    storage_state: dict[str, Any] | None,
) -> None:
    """Invoke `on_session_refreshed` when a non-empty refreshed `storage_state` is present."""
    if callback is not None and isinstance(storage_state, dict) and storage_state:
        callback(storage_state)


@dataclass(slots=True)
class BrowserActionResult:
    """Structured outcome returned by any browser automation action."""

    ok: bool
    data: dict[str, Any] = field(default_factory=dict)
    storage_state: dict[str, Any] | None = None
    error_code: str = ""
    error_message: str = ""


class BrowserDriver(Protocol):
    """Injectable browser execution protocol (real Playwright in prod, fake in tests)."""

    async def run_action(
        self,
        *,
        platform: str,
        action: str,
        params: dict[str, Any],
        storage_state: dict[str, Any] | None = None,
        credentials: dict[str, Any] | None = None,
        headless: bool = True,
        timeout_seconds: float = 60.0,
    ) -> BrowserActionResult: ...


class PlaywrightBrowserDriver:
    """Default Playwright for Python driver dispatching to registered native handlers."""

    def __init__(self, *, browser_channel: str | None = "msedge") -> None:
        self._channel = browser_channel

    async def run_action(
        self,
        *,
        platform: str,
        action: str,
        params: dict[str, Any],
        storage_state: dict[str, Any] | None = None,
        credentials: dict[str, Any] | None = None,
        headless: bool = True,
        timeout_seconds: float = 60.0,
    ) -> BrowserActionResult:
        from aumo.platforms.browser_handlers import get_browser_handler

        handler = get_browser_handler(platform, action)
        if handler is not None:
            result: BrowserActionResult = await handler(
                action=action,
                params=params,
                storage_state=storage_state,
                credentials=credentials,
                headless=headless,
                timeout_seconds=timeout_seconds,
                browser_channel=self._channel,
            )
            return result

        return BrowserActionResult(
            ok=False,
            error_code="browser_handler_not_bound",
            error_message=(
                f"Interactive Playwright handler for {platform}.{action} requires "
                "binding a live portal selector workflow"
            ),
        )
