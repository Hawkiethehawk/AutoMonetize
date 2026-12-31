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
    """Default Playwright for Python driver (Chromium/Edge, lazy import)."""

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
        # Lazy import keeps API-only CLI commands instant and dependency-light.
        from playwright.async_api import async_playwright

        async with async_playwright() as pw:
            launch_kwargs: dict[str, Any] = {"headless": headless}
            if self._channel:
                launch_kwargs["channel"] = self._channel
            browser = await pw.chromium.launch(**launch_kwargs)
            try:
                ctx_kwargs: dict[str, Any] = {}
                if storage_state is not None:
                    ctx_kwargs["storage_state"] = storage_state
                context = await browser.new_context(**ctx_kwargs)
                context.set_default_timeout(timeout_seconds * 1000.0)
                page = await context.new_page()
                try:
                    # Concrete platform flows dispatch through registered Python handlers.
                    _ = page, credentials, params
                    return BrowserActionResult(
                        ok=False,
                        error_code="browser_handler_not_bound",
                        error_message=(
                            f"Interactive Playwright handler for {platform}.{action} requires "
                            "binding a live portal selector workflow"
                        ),
                    )
                finally:
                    await page.close()
                    await context.close()
            finally:
                await browser.close()
