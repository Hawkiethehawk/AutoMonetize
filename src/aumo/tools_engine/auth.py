"""Headless silent Feishu SSO re-auth helper for Tools Engine (read/probe paths ONLY).

Ported from the legacy `toolsengine-auth.cjs` protocol with pure Python:
- Zero hardcoded company domains (origin & allowed hosts derive from `ToolsEngineConfig`).
- Zero plaintext credentials or `storage_state` written to disk (in-memory dicts only).
- Strictly fail-closed on QR scan prompts, missing sessions, or invalid origins.
- MUST ONLY be used for read paths or session probes; mutating writes (`save_or_update`)
  keep `auto_refresh=False` and NEVER trigger silent re-auth or replay.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from aumo.core.config import ToolsEngineConfig
from aumo.core.crypto import SecretsProvider
from aumo.core.errors import AuthError, ExternalBlockerError, ExternalBlockerKind
from aumo.tools_engine.session import (
    TOOLS_SESSION_AAD,
    load_tools_session,
    save_tools_session,
)

DEFAULT_FEISHU_SSO_HOSTS: tuple[str, ...] = ("feishu.cn", "larksuite.com")
DEFAULT_LOGIN_PATH = "/tools-engine-web/login"
DEFAULT_TARGET_PATH = "/tools-engine-web/realizationCenter/adRealizationCenterManage/multiPlatformConfig"

_ALLOWED_USER_FIELDS: tuple[str, ...] = (
    "id",
    "user_id",
    "real_name",
    "nickname",
    "email",
    "role",
    "role_id",
    "avatar",
    "status",
)
_TRIMMED_LS_KEYS = frozenset({"TOOLS_DICT_INFO"})
_CTRL_OR_WS_RE = re.compile(r"[\s\x00-\x1f\x7f]")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$", re.IGNORECASE)
_LOGIN_PATH_RE = re.compile(r"^/tools-engine-web/login(?:/|$)", re.IGNORECASE)
_FREE_LOGIN_TEXT_RE = re.compile(r"免扫码(?:授权|登录)?")
_QR_PROMPT_RE = re.compile(
    r"(?:扫码|扫描|扫一扫).{0,16}(?:登录|授权|验证)"
    r"|(?:二维码|QR码).{0,16}(?:登录|授权|验证)"
    r"|(?:登录|授权|验证).{0,16}(?:二维码|QR码)"
    r"|请使用飞书.{0,12}(?:扫码|扫描)"
    r"|scan.{0,16}(?:qr|code|log\s*in|sign\s*in)",
    re.IGNORECASE,
)
_CONSENT_EN_RE = re.compile(
    r"request(?:s|ing)?\s+(?:access|authorization|to\s+authorize)|authorize\s+with\s+the\s+following\s+account",
    re.IGNORECASE,
)
_HASH_CODE_RE = re.compile(r"[?#&]code=[^&#]+")
_FREE_LOGIN_BTN_RE = re.compile(r"免扫码授权")
_CONSENT_BTN_RE = re.compile(r"^(?:确认授权|允许|同意授权|Authorize|Allow)$", re.IGNORECASE)


@dataclass(frozen=True)
class ToolsSilentAuthConfig:
    """Configuration for headless silent Feishu SSO refresh."""

    web_origin: str
    login_url: str = ""
    target_url: str = ""
    allowed_hosts: tuple[str, ...] = ()
    previous_token_sha256: str | None = None
    force_reauth: bool = True
    timeout_ms: int = 45_000
    channel: str | None = "msedge"
    fixture_origin: str | None = None
    qr_settle_ms: int = 1200
    poll_interval_ms: int = 250
    login_render_grace_ms: int = 5000
    redirect_grace_ms: int = 10_000
    callback_grace_ms: int = 15_000

    def resolved_origin(self) -> str:
        return (self.fixture_origin or self.web_origin).rstrip("/")

    def resolved_entry_url(self) -> str:
        origin = self.resolved_origin()
        default_login = f"{origin}{DEFAULT_LOGIN_PATH}"
        default_target = f"{origin}{DEFAULT_TARGET_PATH}"
        if self.login_url:
            return self.login_url
        return default_login if self.force_reauth else (self.target_url or default_target)

    def resolved_allowed_hosts(self) -> tuple[str, ...]:
        if self.allowed_hosts:
            return self.allowed_hosts
        return derive_allowed_hosts(self.web_origin)


@dataclass
class ToolsSilentAuthResult:
    """Structured result from a silent re-auth attempt."""

    ok: bool
    code: str
    message: str
    token: str = ""
    user_info: dict[str, Any] = field(default_factory=dict)
    storage_state: dict[str, Any] | None = None


class AuthRequiredError(AuthError):
    """Raised when interactive Tools Engine login cannot complete or times out."""

    error_code = "auth_required"


ToolsAuthConfig = ToolsSilentAuthConfig


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _extract_root_domain(host: str) -> str:
    parts = [p for p in host.lower().strip(".").split(".") if p]
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return host.lower().strip(".")


def derive_allowed_hosts(
    web_origin: str,
    *,
    extra_hosts: tuple[str, ...] = DEFAULT_FEISHU_SSO_HOSTS,
) -> tuple[str, ...]:
    """Derive allowed cookie/origin hosts from configured `web_origin` + SSO hosts."""
    hosts: list[str] = []
    parsed = urlparse(web_origin)
    if parsed.hostname:
        root = _extract_root_domain(parsed.hostname)
        if root and root not in hosts:
            hosts.append(root)
    for h in extra_hosts:
        norm = h.lower().strip(".")
        if norm and norm not in hosts:
            hosts.append(norm)
    return tuple(hosts)


def is_allowed_auth_host(host: str | None, allowed_hosts: tuple[str, ...]) -> bool:
    if not isinstance(host, str) or not host:
        return False
    lower = host.lower().strip(".")
    return any(lower == base or lower.endswith(f".{base}") for base in allowed_hosts if base)


def is_feishu_host(host: str | None) -> bool:
    return is_allowed_auth_host(host, DEFAULT_FEISHU_SSO_HOSTS)


def _is_valid_fixture_origin(origin: str | None) -> bool:
    if not origin:
        return False
    parsed = urlparse(origin)
    if parsed.scheme != "http" or parsed.hostname != "127.0.0.1":
        return False
    if parsed.username or parsed.password:
        return False
    rebuilt = f"{parsed.scheme}://{parsed.netloc}"
    return rebuilt == origin


def is_allowed_origin(
    value: Any,
    allowed_hosts: tuple[str, ...],
    *,
    fixture_origin: str | None = None,
) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    if not parsed.scheme or not parsed.netloc:
        return False
    rebuilt = f"{parsed.scheme}://{parsed.netloc}"
    if rebuilt != value or parsed.username or parsed.password:
        return False
    if fixture_origin and value == fixture_origin:
        return True
    return parsed.scheme == "https" and parsed.port is None and is_allowed_auth_host(parsed.hostname, allowed_hosts)


def is_valid_storage_state(
    state: Any,
    allowed_hosts: tuple[str, ...],
    *,
    fixture_origin: str | None = None,
) -> bool:
    """Validate an in-memory Playwright `storage_state` dict (never accepts file paths)."""
    if not isinstance(state, dict):
        return False
    if set(state.keys()) - {"cookies", "origins"}:
        return False
    cookies = state.get("cookies")
    origins = state.get("origins")
    if not isinstance(cookies, list) or not isinstance(origins, list):
        return False

    fixture_host = urlparse(fixture_origin).hostname if fixture_origin else None
    for cookie in cookies:
        if not isinstance(cookie, dict):
            return False
        if "url" in cookie:
            return False
        domain = cookie.get("domain")
        if not isinstance(domain, str) or not domain:
            return False
        norm_domain = domain.lstrip(".")
        domain_ok = (bool(fixture_host) and norm_domain == fixture_host) or is_allowed_auth_host(
            norm_domain, allowed_hosts
        )
        if not domain_ok:
            return False
        if "partitionKey" in cookie and not is_allowed_origin(
            cookie["partitionKey"], allowed_hosts, fixture_origin=fixture_origin
        ):
            return False

    for entry in origins:
        if not isinstance(entry, dict):
            return False
        if not is_allowed_origin(entry.get("origin"), allowed_hosts, fixture_origin=fixture_origin):
            return False
    return True


def prepare_storage_state(
    state: dict[str, Any] | None,
    *,
    force_reauth: bool = True,
    web_origin: str,
) -> dict[str, Any] | None:
    """Clone `storage_state`; strip `TOOLS_USER_INFO` when `force_reauth=True`."""
    if not state:
        return None
    cloned: dict[str, Any] = json.loads(json.dumps(state))
    if not force_reauth:
        return cloned
    norm_origin = web_origin.rstrip("/")
    new_origins: list[dict[str, Any]] = []
    for entry in cloned.get("origins") or []:
        if (
            isinstance(entry, dict)
            and entry.get("origin") == norm_origin
            and isinstance(entry.get("localStorage"), list)
        ):
            new_origins.append(
                {
                    **entry,
                    "localStorage": [
                        item
                        for item in entry["localStorage"]
                        if isinstance(item, dict) and item.get("name") != "TOOLS_USER_INFO"
                    ],
                }
            )
        else:
            new_origins.append(entry)
    cloned["origins"] = new_origins
    return cloned


def trim_storage_state(
    state: Any,
    allowed_hosts: tuple[str, ...],
    *,
    fixture_origin: str | None = None,
) -> dict[str, Any] | None:
    """Strip cookies/origins outside allowed hosts and bulky cache keys."""
    if not isinstance(state, dict):
        return None
    fixture_host = urlparse(fixture_origin).hostname if fixture_origin else None
    cookies = []
    raw_cookies = state.get("cookies")
    for cookie in raw_cookies if isinstance(raw_cookies, list) else []:
        if not isinstance(cookie, dict) or "url" in cookie:
            continue
        domain = cookie.get("domain")
        if not isinstance(domain, str) or not domain:
            continue
        norm_domain = domain.lstrip(".")
        if (bool(fixture_host) and norm_domain == fixture_host) or is_allowed_auth_host(norm_domain, allowed_hosts):
            if "partitionKey" in cookie and not is_allowed_origin(
                cookie["partitionKey"], allowed_hosts, fixture_origin=fixture_origin
            ):
                continue
            cookies.append(cookie)

    origins = []
    raw_origins = state.get("origins")
    for entry in raw_origins if isinstance(raw_origins, list) else []:
        if not isinstance(entry, dict):
            continue
        if not is_allowed_origin(entry.get("origin"), allowed_hosts, fixture_origin=fixture_origin):
            continue
        if isinstance(entry.get("localStorage"), list):
            origins.append(
                {
                    **entry,
                    "localStorage": [
                        item
                        for item in entry["localStorage"]
                        if isinstance(item, dict) and item.get("name") not in _TRIMMED_LS_KEYS
                    ],
                }
            )
        else:
            origins.append(entry)
    return {"cookies": cookies, "origins": origins}


def sanitize_user_info(raw_user_info: Any) -> dict[str, Any]:
    if not isinstance(raw_user_info, dict):
        return {}
    result: dict[str, Any] = {}
    for key in _ALLOWED_USER_FIELDS:
        val = raw_user_info.get(key)
        if val is None or isinstance(val, (str, int, float, bool)):
            result[key] = val
    return result


def parse_tools_user_info(
    raw_json: str | None,
    previous_token_sha256: str | None = None,
) -> dict[str, Any] | None:
    """Extract and validate token + sanitized user info from `TOOLS_USER_INFO` JSON."""
    if not isinstance(raw_json, str) or not raw_json:
        return None
    try:
        parsed = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    state = parsed.get("state")
    user_info = state.get("userInfo") if isinstance(state, dict) else None
    if user_info is None:
        user_info = parsed.get("userInfo")
    if not isinstance(user_info, dict):
        return None
    token_raw = user_info.get("token")
    token = token_raw.strip() if isinstance(token_raw, str) else ""
    if not token or len(token) < 8 or len(token) > 16384 or _CTRL_OR_WS_RE.search(token):
        return None
    if previous_token_sha256 and sha256_hex(token) == previous_token_sha256.lower():
        return None
    return {"token": token, "user_info": sanitize_user_info(user_info)}


def is_tools_engine_consent_text(text: str | None) -> bool:
    if not isinstance(text, str) or not text:
        return False
    return "ToolsEngine" in text and (
        "请重新授权" in text
        or "以下账号进行授权" in text
        or "授权登录" in text
        or "应用授权" in text
        or bool(_CONSENT_EN_RE.search(text))
    )


def explicitly_requires_qr_text(text: str | None) -> bool:
    if not isinstance(text, str) or not text:
        return False
    compact = re.sub(r"\s+", "", text)
    compact = _FREE_LOGIN_TEXT_RE.sub("", compact)
    return bool(_QR_PROMPT_RE.search(compact))


def is_oauth_callback_url(url_value: str) -> bool:
    try:
        parsed = urlparse(url_value)
    except ValueError:
        return False
    if parse_qs(parsed.query).get("code"):
        return True
    return bool(parsed.fragment and _HASH_CODE_RE.search(parsed.fragment))


def is_login_pathname(pathname: str | None) -> bool:
    return isinstance(pathname, str) and bool(_LOGIN_PATH_RE.match(pathname))


async def _visible_enabled_first(locator: Any) -> Any:
    try:
        count = await locator.count()
    except Exception:
        return None
    for idx in range(count):
        item = locator.nth(idx)
        try:
            if not await item.is_visible():
                continue
            if not await item.is_disabled(timeout=300):
                return item
        except Exception:
            continue
    return None


async def _visible_first(locator: Any) -> Any:
    try:
        count = await locator.count()
    except Exception:
        return None
    for idx in range(count):
        item = locator.nth(idx)
        try:
            if await item.is_visible():
                return item
        except Exception:
            continue
    return None


async def _find_free_login_button(page: Any) -> Any:
    return (
        await _visible_enabled_first(page.get_by_role("button", name="免扫码授权", exact=True))
        or await _visible_enabled_first(page.get_by_role("button", name=_FREE_LOGIN_BTN_RE))
        or await _visible_enabled_first(page.get_by_role("link", name=_FREE_LOGIN_BTN_RE))
        or await _visible_first(page.get_by_text("免扫码授权", exact=True))
    )


async def _find_consent_approve_button(page: Any) -> Any:
    return (
        await _visible_enabled_first(page.get_by_role("button", name="授权", exact=True))
        or await _visible_enabled_first(page.get_by_role("button", name=_CONSENT_BTN_RE))
    )


async def _read_authenticated_info(page: Any, web_origin: str, previous_token_sha256: str | None) -> dict[str, Any] | None:
    try:
        parsed = urlparse(page.url)
        rebuilt = f"{parsed.scheme}://{parsed.netloc}"
        if rebuilt != web_origin or is_login_pathname(parsed.path):
            return None
        raw = await page.evaluate(
            "() => { try { return window.localStorage.getItem('TOOLS_USER_INFO'); } catch { return null; } }"
        )
        return parse_tools_user_info(raw, previous_token_sha256)
    except Exception:
        return None


def _is_feishu_page_url(url_value: str, fixture_origin: str | None) -> bool:
    try:
        parsed = urlparse(url_value)
    except ValueError:
        return False
    rebuilt = f"{parsed.scheme}://{parsed.netloc}"
    return is_feishu_host(parsed.hostname) or (
        bool(fixture_origin) and rebuilt == fixture_origin and parsed.path.startswith("/feishu/")
    )


async def _is_tools_engine_consent_page(page: Any, fixture_origin: str | None) -> bool:
    if not _is_feishu_page_url(page.url, fixture_origin):
        return False
    try:
        text = await page.locator("body").inner_text(timeout=1000)
        return is_tools_engine_consent_text(text)
    except Exception:
        return False


async def _page_requires_qr(page: Any, web_origin: str, fixture_origin: str | None) -> bool:
    try:
        parsed = urlparse(page.url)
        rebuilt = f"{parsed.scheme}://{parsed.netloc}"
        if not (
            rebuilt == web_origin
            or is_feishu_host(parsed.hostname)
            or (fixture_origin and rebuilt == fixture_origin)
        ):
            return False
        text = await page.locator("body").inner_text(timeout=1000)
        return explicitly_requires_qr_text(text)
    except Exception:
        return False


async def silent_reauth_tools_engine(
    storage_state: dict[str, Any] | None,
    config: ToolsSilentAuthConfig,
    *,
    chromium: Any = None,
) -> ToolsSilentAuthResult:
    """Attempt headless silent Feishu SSO refresh for Tools Engine (never pops UI, never bypasses QR)."""
    if config.fixture_origin and not _is_valid_fixture_origin(config.fixture_origin):
        return ToolsSilentAuthResult(ok=False, code="invalid_config", message="Invalid fixture origin")
    if config.previous_token_sha256 is not None and not _SHA256_RE.match(config.previous_token_sha256):
        return ToolsSilentAuthResult(ok=False, code="invalid_config", message="Invalid previous_token_sha256")
    if not isinstance(config.timeout_ms, int) or not (500 <= config.timeout_ms <= 1_800_000):
        return ToolsSilentAuthResult(ok=False, code="invalid_config", message="Invalid timeout_ms")

    web_origin = config.resolved_origin()
    allowed_hosts = config.resolved_allowed_hosts()
    if not is_allowed_origin(web_origin, allowed_hosts, fixture_origin=config.fixture_origin):
        return ToolsSilentAuthResult(ok=False, code="invalid_config", message="Invalid Tools Engine web_origin")

    if not storage_state:
        return ToolsSilentAuthResult(
            ok=False,
            code="scan_required",
            message="No saved Feishu session available; QR login required",
        )
    if not is_valid_storage_state(storage_state, allowed_hosts, fixture_origin=config.fixture_origin):
        return ToolsSilentAuthResult(
            ok=False,
            code="invalid_config",
            message="Saved storage_state failed host/origin allowlist check",
        )

    prepared_state = prepare_storage_state(storage_state, force_reauth=config.force_reauth, web_origin=web_origin)
    entry_url = config.resolved_entry_url()
    deadline = time.monotonic() + (config.timeout_ms / 1000.0)

    def _remaining_ms() -> int:
        return max(1, int((deadline - time.monotonic()) * 1000))

    pw_ctx = None
    browser = None
    context = None
    try:
        if chromium is None:
            try:
                from playwright.async_api import async_playwright
            except ImportError:
                return ToolsSilentAuthResult(
                    ok=False,
                    code="browser_unavailable",
                    message="Playwright is not installed for silent Tools Engine refresh",
                )
            pw_ctx = await async_playwright().start()
            chromium_obj = pw_ctx.chromium
        else:
            chromium_obj = chromium

        launch_kwargs: dict[str, Any] = {
            "headless": True,
            "timeout": min(20_000, _remaining_ms()),
        }
        if config.channel:
            launch_kwargs["channel"] = config.channel
        try:
            browser = await chromium_obj.launch(**launch_kwargs)
        except Exception:
            return ToolsSilentAuthResult(
                ok=False,
                code="browser_unavailable",
                message="Unable to launch headless browser for Tools Engine silent refresh",
            )

        context_kwargs: dict[str, Any] = {
            "viewport": {"width": 1440, "height": 960},
            "accept_downloads": False,
            "service_workers": "block",
        }
        if prepared_state is not None:
            context_kwargs["storage_state"] = prepared_state
        context = await browser.new_context(**context_kwargs)
        page = await context.new_page()
        page.set_default_timeout(15_000)
        await page.goto(entry_url, wait_until="domcontentloaded", timeout=min(45_000, _remaining_ms()))

        free_login_retry_delay_ms = min(2500, max(250, config.redirect_grace_ms // 3))
        consent_retry_delay_ms = max(config.qr_settle_ms * 4, 1500)
        page_states: dict[int, dict[str, Any]] = {}

        def _get_state(target: Any) -> dict[str, Any]:
            pid = id(target)
            if pid not in page_states:
                page_states[pid] = {
                    "login_first_seen_ms": None,
                    "free_login_clicks": 0,
                    "free_login_clicked_ms": None,
                    "left_login_for_feishu": False,
                    "consent_clicks": 0,
                    "consent_clicked_ms": None,
                    "callback_first_seen_ms": None,
                    "returned_without_code_ms": None,
                    "feishu_qr_first_seen_ms": None,
                }
            return page_states[pid]

        while time.monotonic() < deadline:
            if not browser.is_connected():
                return ToolsSilentAuthResult(ok=False, code="window_closed", message="Browser disconnected")
            pages = [p for p in context.pages if not p.is_closed()]
            if not pages:
                return ToolsSilentAuthResult(ok=False, code="window_closed", message="Browser pages closed")

            has_feishu_page = any(_is_feishu_page_url(p.url, config.fixture_origin) for p in pages)
            for candidate in pages:
                auth = await _read_authenticated_info(candidate, web_origin, config.previous_token_sha256)
                if auth:
                    raw_state = await asyncio.wait_for(context.storage_state(indexed_db=True), timeout=10.0)
                    return ToolsSilentAuthResult(
                        ok=True,
                        code="ok",
                        message="Silent Feishu SSO refresh succeeded",
                        token=auth["token"],
                        user_info=auth["user_info"],
                        storage_state=trim_storage_state(
                            raw_state, allowed_hosts, fixture_origin=config.fixture_origin
                        ),
                    )

                try:
                    parsed = urlparse(candidate.url)
                    rebuilt = f"{parsed.scheme}://{parsed.netloc}"
                except ValueError:
                    continue

                state = _get_state(candidate)
                now_ms = int(time.monotonic() * 1000)

                if rebuilt == web_origin and is_login_pathname(parsed.path):
                    state["feishu_qr_first_seen_ms"] = None
                    if has_feishu_page:
                        continue

                    if is_oauth_callback_url(candidate.url) or state["consent_clicked_ms"] is not None:
                        if state["callback_first_seen_ms"] is None:
                            state["callback_first_seen_ms"] = now_ms
                        if (
                            now_ms - state["callback_first_seen_ms"] >= config.callback_grace_ms
                            and await _page_requires_qr(candidate, web_origin, config.fixture_origin)
                        ):
                            return ToolsSilentAuthResult(
                                ok=False,
                                code="scan_required",
                                message="OAuth callback did not complete login; Feishu QR login required",
                            )
                        continue

                    if state["left_login_for_feishu"]:
                        if state["returned_without_code_ms"] is None:
                            state["returned_without_code_ms"] = now_ms
                        if (
                            now_ms - state["returned_without_code_ms"] >= config.qr_settle_ms
                            and await _page_requires_qr(candidate, web_origin, config.fixture_origin)
                        ):
                            return ToolsSilentAuthResult(
                                ok=False,
                                code="scan_required",
                                message="Returned to login without OAuth code; Feishu QR login required",
                            )
                        continue

                    if state["login_first_seen_ms"] is None:
                        state["login_first_seen_ms"] = now_ms
                    if state["free_login_clicks"] == 0 or (
                        state["free_login_clicks"] == 1
                        and now_ms - state["free_login_clicked_ms"] >= free_login_retry_delay_ms
                    ):
                        free_btn = await _find_free_login_button(candidate)
                        if free_btn is not None:
                            state["free_login_clicks"] += 1
                            state["free_login_clicked_ms"] = now_ms
                            with contextlib.suppress(Exception):
                                await free_btn.click(timeout=min(3000, _remaining_ms()))
                            continue

                    timed_out_redirect = (
                        state["free_login_clicks"] > 0
                        and now_ms - state["free_login_clicked_ms"] >= config.redirect_grace_ms
                    )
                    timed_out_button = (
                        state["free_login_clicks"] == 0
                        and now_ms - state["login_first_seen_ms"] >= config.login_render_grace_ms
                    )
                    if (timed_out_redirect or timed_out_button) and await _page_requires_qr(
                        candidate, web_origin, config.fixture_origin
                    ):
                        return ToolsSilentAuthResult(
                            ok=False,
                            code="scan_required",
                            message="Tools Engine requires Feishu QR scan; silent refresh stopped",
                        )
                    continue

                if await _is_tools_engine_consent_page(candidate, config.fixture_origin):
                    state["left_login_for_feishu"] = True
                    state["feishu_qr_first_seen_ms"] = None
                    state["returned_without_code_ms"] = None
                    if state["consent_clicks"] == 0 or (
                        state["consent_clicks"] == 1
                        and now_ms - state["consent_clicked_ms"] >= consent_retry_delay_ms
                    ):
                        approve_btn = await _find_consent_approve_button(candidate)
                        if approve_btn is not None:
                            state["consent_clicks"] += 1
                            state["consent_clicked_ms"] = now_ms
                            with contextlib.suppress(Exception):
                                await approve_btn.click(timeout=min(3000, _remaining_ms()))
                            continue
                    continue

                if _is_feishu_page_url(candidate.url, config.fixture_origin):
                    state["left_login_for_feishu"] = True
                    if await _page_requires_qr(candidate, web_origin, config.fixture_origin):
                        if state["feishu_qr_first_seen_ms"] is None:
                            state["feishu_qr_first_seen_ms"] = now_ms
                        if now_ms - state["feishu_qr_first_seen_ms"] >= config.qr_settle_ms:
                            return ToolsSilentAuthResult(
                                ok=False,
                                code="scan_required",
                                message="Feishu session expired and requires QR login",
                            )
                    else:
                        state["feishu_qr_first_seen_ms"] = None
                else:
                    state["feishu_qr_first_seen_ms"] = None

            await asyncio.sleep(min(config.poll_interval_ms, _remaining_ms()) / 1000.0)

        return ToolsSilentAuthResult(
            ok=False,
            code="timeout",
            message="Headless silent refresh timed out; manual Feishu QR login required",
        )
    except Exception:
        return ToolsSilentAuthResult(
            ok=False,
            code="auth_failed",
            message="Silent Tools Engine refresh did not complete",
        )
    finally:
        if context is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(context.close(), timeout=2.0)
        if browser is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(browser.close(), timeout=3.0)
        if pw_ctx is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(pw_ctx.stop(), timeout=2.0)


ReauthRunner = Callable[[dict[str, Any] | None, ToolsSilentAuthConfig], Awaitable[ToolsSilentAuthResult]]


async def refresh_tools_session_silent(
    session_path: Path,
    secrets: SecretsProvider,
    tools_config: ToolsEngineConfig,
    *,
    verify_token_fn: Callable[[str], Awaitable[bool]] | None = None,
    reauth_fn: ReauthRunner | None = None,
    aad: str = TOOLS_SESSION_AAD,
    timeout_ms: int = 45_000,
    channel: str | None = "msedge",
) -> str:
    """L1 verify -> L2 headless silent SSO refresh -> atomic encrypted persist.

    Intended strictly for read paths or session probes; NEVER call on mutating writes.
    Raises `ExternalBlockerError(TOOLS_FEISHU_QR)` when silent recovery cannot proceed.
    """
    if not session_path.exists():
        raise ExternalBlockerError(
            ExternalBlockerKind.TOOLS_FEISHU_QR,
            "Tools Engine session file missing; Feishu QR login required",
            platform="tools_engine",
        )
    session_data = load_tools_session(session_path, secrets, aad=aad)
    current_token = session_data.get("token")
    current_token = current_token.strip() if isinstance(current_token, str) else ""

    if current_token and verify_token_fn is not None and await verify_token_fn(current_token):
        return current_token

    origin_source = tools_config.api_base_url or tools_config.config_base_url
    if not origin_source:
        raise ExternalBlockerError(
            ExternalBlockerKind.TOOLS_FEISHU_QR,
            "Tools Engine origin not configured for silent refresh",
            platform="tools_engine",
        )
    parsed = urlparse(origin_source)
    web_origin = f"{parsed.scheme}://{parsed.netloc}"
    prev_sha = sha256_hex(current_token) if current_token else None
    storage_state = session_data.get("storage_state")
    if not isinstance(storage_state, dict):
        raise ExternalBlockerError(
            ExternalBlockerKind.TOOLS_FEISHU_QR,
            "Tools Engine session lacks saved Feishu storage_state; QR login required",
            platform="tools_engine",
        )

    auth_cfg = ToolsSilentAuthConfig(
        web_origin=web_origin,
        allowed_hosts=derive_allowed_hosts(web_origin),
        previous_token_sha256=prev_sha,
        force_reauth=True,
        timeout_ms=timeout_ms,
        channel=channel,
    )
    runner = reauth_fn or silent_reauth_tools_engine
    result = await runner(storage_state, auth_cfg)
    if not result.ok or not result.token:
        raise ExternalBlockerError(
            ExternalBlockerKind.TOOLS_FEISHU_QR,
            result.message or "Tools Engine silent refresh failed; Feishu QR login required",
            platform="tools_engine",
            details={"auth_code": result.code},
        )

    now_iso = datetime.now(UTC).isoformat(timespec="seconds")
    updated_payload = {
        **session_data,
        "version": int(session_data.get("version") or 2),
        "token": result.token,
        "user_info": result.user_info or session_data.get("user_info") or {},
        "storage_state": result.storage_state if isinstance(result.storage_state, dict) else storage_state,
        "updated_at": now_iso,
    }
    save_tools_session(session_path, updated_payload, secrets, aad=aad)
    return result.token


async def interactive_login_tools_engine(
    config: ToolsAuthConfig,
    session_path: Path,
    secrets: SecretsProvider,
    *,
    timeout_seconds: int = 180,
    proxy: str | None = None,
    aad: str = TOOLS_SESSION_AAD,
    chromium: Any = None,
) -> dict[str, Any]:
    """Launch a visible Chromium window for interactive Feishu QR login and save encrypted session.

    Never writes plaintext tokens/storage_state to disk and never returns the raw token.
    Raises `AuthRequiredError` on timeout, closed browser window, or invalid configuration.
    """
    if config.fixture_origin and not _is_valid_fixture_origin(config.fixture_origin):
        raise AuthRequiredError("Invalid fixture origin for Tools Engine interactive login")
    if timeout_seconds < 1 or timeout_seconds > 1800:
        raise AuthRequiredError("timeout_seconds must be between 1 and 1800")

    web_origin = config.resolved_origin()
    allowed_hosts = config.resolved_allowed_hosts()
    if not is_allowed_origin(web_origin, allowed_hosts, fixture_origin=config.fixture_origin):
        raise AuthRequiredError("Invalid Tools Engine web_origin")

    entry_url = config.resolved_entry_url()
    deadline = time.monotonic() + float(timeout_seconds)

    def _remaining_ms() -> int:
        return max(1, int((deadline - time.monotonic()) * 1000))

    pw_ctx = None
    browser = None
    context = None
    try:
        if chromium is None:
            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                raise AuthRequiredError(
                    "Playwright is not installed; run `pip install playwright && playwright install chromium`"
                ) from exc
            pw_ctx = await async_playwright().start()
            chromium_obj = pw_ctx.chromium
        else:
            chromium_obj = chromium

        launch_kwargs: dict[str, Any] = {
            "headless": False,
            "timeout": min(30_000, _remaining_ms()),
        }
        cleaned_proxy = proxy.strip() if isinstance(proxy, str) else ""
        if cleaned_proxy:
            launch_kwargs["proxy"] = {"server": cleaned_proxy}

        if config.channel:
            try:
                browser = await chromium_obj.launch(**launch_kwargs, channel=config.channel)
            except Exception:
                browser = await chromium_obj.launch(**launch_kwargs)
        else:
            browser = await chromium_obj.launch(**launch_kwargs)

        context = await browser.new_context(
            viewport={"width": 1280, "height": 860},
            accept_downloads=False,
        )
        page = await context.new_page()
        page.set_default_timeout(15_000)
        await page.goto(entry_url, wait_until="domcontentloaded", timeout=min(45_000, _remaining_ms()))

        while time.monotonic() < deadline:
            if not browser.is_connected():
                raise AuthRequiredError("Browser disconnected before Tools Engine login completed")
            pages = [p for p in context.pages if not p.is_closed()]
            if not pages:
                raise AuthRequiredError("Browser window closed before Tools Engine login completed")

            for candidate in pages:
                auth = await _read_authenticated_info(candidate, web_origin, config.previous_token_sha256)
                if auth:
                    raw_state = await asyncio.wait_for(context.storage_state(indexed_db=True), timeout=10.0)
                    trimmed_state = trim_storage_state(
                        raw_state,
                        allowed_hosts,
                        fixture_origin=config.fixture_origin,
                    )
                    sanitized_user = sanitize_user_info(auth["user_info"])
                    now_iso = datetime.now(UTC).isoformat(timespec="seconds")
                    payload: dict[str, Any] = {
                        "version": 2,
                        "token": auth["token"],
                        "user_info": sanitized_user,
                        "storage_state": trimmed_state,
                        "updated_at": now_iso,
                    }
                    save_tools_session(session_path, payload, secrets, aad=aad)
                    return {
                        "session_path": str(session_path),
                        "has_storage_state": trimmed_state is not None,
                        "user": sanitized_user,
                        "updated_at": now_iso,
                    }

            await asyncio.sleep(min(config.poll_interval_ms, _remaining_ms()) / 1000.0)

        raise AuthRequiredError(
            f"Timed out after {timeout_seconds}s waiting for Tools Engine Feishu QR login"
        )
    except AuthRequiredError:
        raise
    except Exception as exc:
        raise AuthRequiredError(f"Interactive Tools Engine login failed: {exc}") from exc
    finally:
        if context is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(context.close(), timeout=2.0)
        if browser is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(browser.close(), timeout=3.0)
        if pw_ctx is not None:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(pw_ctx.stop(), timeout=2.0)
