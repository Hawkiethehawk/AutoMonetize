"""Native Python Playwright browser handlers for portal-only workflows.

Replaces legacy Node.js `.cjs` scripts with clean, typed, in-memory handlers:
- `pangle`: `create_app`, `create_placement`, `probe_session`
- `bigo`: `create_app_gp_import`, `probe_session`

All handlers lazy-import Playwright, keep `storage_state` strictly in memory,
never pin minified frontend bundle chunk hashes, and fail-closed on session
expiry or CAPTCHA/human-verification gates (never attempting bypass).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from aumo.platforms.browser_handlers.bigo import run_bigo_action
from aumo.platforms.browser_handlers.pangle import run_pangle_action

BrowserHandlerFn = Callable[..., Awaitable[Any]]

_HANDLERS: dict[tuple[str, str], BrowserHandlerFn] = {
    ("pangle", "probe_session"): run_pangle_action,
    ("pangle", "create_app"): run_pangle_action,
    ("pangle", "create_placement"): run_pangle_action,
    ("bigo", "probe_session"): run_bigo_action,
    ("bigo", "create_app_gp_import"): run_bigo_action,
}


def get_browser_handler(platform: str, action: str) -> BrowserHandlerFn | None:
    """Resolve registered native Python browser handler for `(platform, action)`."""
    return _HANDLERS.get((platform.strip().lower(), action.strip()))


def list_registered_browser_handlers() -> list[tuple[str, str]]:
    """Return sorted list of registered `(platform, action)` browser handlers."""
    return sorted(_HANDLERS.keys())
