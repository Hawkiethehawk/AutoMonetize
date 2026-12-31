"""Playwright for Python browser runtime abstraction.

Replaces all 72 legacy Node.js `.cjs` scripts with a single clean Python protocol.
- Lazy-imports `playwright.async_api` only when a browser action actually runs.
- Passes credentials and `storageState` strictly in-memory (no temp plaintext files).
- Never pins minified JS bundle chunk hashes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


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
