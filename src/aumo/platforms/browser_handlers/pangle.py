"""Native Python Playwright handler for Pangle Publisher Console.

Uses Playwright's in-memory `APIRequestContext` with saved `storage_state` cookies
against Pangle's official publisher console endpoints (`/media/api/*`), with:
- Zero minified JS bundle chunk-hash pinning.
- Read-only session verification & idempotent existing-resource reuse.
- Explicit structured blockers on expired session, CAPTCHA/human gates, or code `50007`.
- Zero credential/cookie persistence to disk or logs.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import parse_qs, urlparse

if TYPE_CHECKING:
    from aumo.platforms.browser_runtime import BrowserActionResult

PANGLE_ORIGIN = "https://www.pangleglobal.com"
PANGLE_CONSOLE_PATH = "/publisher/application"
_PACKAGE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+$")
_FORMAT_STYLE_ID: dict[int, int] = {
    1: 8,   # native
    2: 14,  # banner
    3: 13,  # app_open
    5: 9,   # rewarded
    6: 12,  # interstitial
}
_PAGE_SIZE = 30
_MAX_PAGES = 350


def _pangle_code(body: dict[str, Any]) -> Any:
    return body.get("code") if "code" in body else body.get("Code")


def _pangle_data(body: dict[str, Any]) -> Any:
    return body.get("data") if "data" in body else body.get("Data")


def _is_pangle_success(code_val: Any) -> bool:
    return code_val in ("PG0000", 0, "0")


def _extract_play_package(url: str) -> str:
    try:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.netloc != "play.google.com":
            return ""
        if parsed.path != "/store/apps/details":
            return ""
        ids = parse_qs(parsed.query).get("id") or []
        if len(ids) == 1 and _PACKAGE_RE.fullmatch(ids[0]):
            return ids[0]
    except ValueError:
        return ""
    return ""


def build_pangle_app_payload(
    *,
    app_name: str,
    download_url: str,
    category_code: int,
    mask_rule_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Build `/media/api/site/batch_create` request body."""
    pkg = _extract_play_package(download_url)
    data_index = hashlib.sha256(
        json.dumps([pkg or download_url, app_name], separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:32]
    return {
        "site_list": [
            {
                "data_index": data_index,
                "name": app_name,
                "os": "android",
                "status": 2,
                "site_detail_url": download_url,
                "mask_rule_ids": list(mask_rule_ids or []),
                "app_category_code": int(category_code),
            }
        ]
    }


def build_pangle_slot_payload(
    *,
    site_id: int | str,
    ad_slot_name: str,
    ad_slot_type: int,
    bidding_type: int = 1,
    currency: str = "usd",
    origin_type: int = 1,
    use_origin: int | None = None,
    orientation: int = 1,
    accept_material_type: int = 3,
    ad_categories: list[int] | None = None,
    reward_name: str = "reward",
    reward_count: int = 1,
    reward_is_callback: int = 0,
    include_reward_skip: bool = False,
    cpm: float | None = None,
    mask_rule_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Build `/media/api/code/create` request body aligned with Pangle console schema."""
    effective_use_origin = (
        use_origin
        if use_origin is not None
        else (1 if ad_slot_type in (1, 2) or origin_type == 1 else 0)
    )
    style_info: dict[str, Any] = {
        "origin_type": origin_type,
        "use_origin": effective_use_origin,
    }
    price_info: dict[str, Any] = {
        "is_bidding": int(bidding_type),
        "currency": currency,
    }
    if int(bidding_type) == 0:
        price_info["global_cpm"] = float(cpm) if cpm is not None else -1

    slot: dict[str, Any] = {
        "site_id": int(site_id),
        "app_code_type": int(ad_slot_type),
        "code_name": ad_slot_name,
        "price_info": price_info,
        "code_mask_rule_info": {"mask_rule_ids": list(mask_rule_ids or [])},
        "style_info": style_info,
    }
    if ad_slot_type in (3, 5, 6):
        style_info["orientation"] = int(orientation)
    if ad_slot_type == 1:
        style_info["ad_categories"] = list(ad_categories or [4])
    if ad_slot_type in (3, 6):
        slot["accept_material_type"] = int(accept_material_type)
    if ad_slot_type == 5:
        reward_info: dict[str, Any] = {
            "reward_name": reward_name,
            "reward_count": int(reward_count),
            "reward_is_callback": int(reward_is_callback),
        }
        if include_reward_skip:
            reward_info["reward_skip"] = 2
        slot["reward_info"] = reward_info
    return {"code_info": slot}


def classify_pangle_error(http_status: int, body: dict[str, Any] | None) -> tuple[str, str]:
    """Classify Pangle portal HTTP/JSON error into a structured blocker code."""
    if http_status in (401, 403):
        return "session_expired", f"Pangle session expired (HTTP {http_status}); manual re-login required"
    if not isinstance(body, dict):
        return "native_response_invalid", f"Unexpected non-JSON Pangle response (HTTP {http_status})"
    raw_code = str(_pangle_code(body) or "")
    msg = str(body.get("message") or body.get("msg") or "")
    if raw_code == "50007":
        return "50007", "Pangle returned 50007 (async server check); reconcile only, never replay"
    low = f"{raw_code} {msg}".lower()
    if any(tok in low for tok in ("captcha", "verify", "slider", "challenge", "robot")):
        return "captcha_required", f"Pangle captcha/human verification required ({msg or raw_code})"
    if any(tok in low for tok in ("login", "unauth", "session", "expired", "token")):
        return "session_expired", f"Pangle session expired ({msg or raw_code}); manual re-login required"
    return "pangle_portal_error", f"Pangle portal rejected request: code={raw_code} msg={msg}"


def _resolve_origin_from_styles(style_data: dict[str, Any], ad_slot_type: int) -> tuple[int, list[int]]:
    style_id = _FORMAT_STYLE_ID.get(ad_slot_type)
    second = [r for r in (style_data.get("second_level") or []) if isinstance(r, dict) and r.get("status") == 3]
    third = [r for r in (style_data.get("third_level") or []) if isinstance(r, dict) and r.get("status") == 3]
    origins = [r for r in second if r.get("parent_style_id") == style_id]
    chosen: dict[str, Any] | None = None
    if ad_slot_type == 1:
        chosen = next((r for r in origins if r.get("origin_type") == 2), None)
    elif ad_slot_type == 2:
        chosen = next((r for r in origins if r.get("origin_type") == 1), None)
    elif origins:
        chosen = origins[0]
    if chosen is None:
        return (2 if ad_slot_type == 1 else 1), [4]
    origin_type = int(chosen.get("origin_type") or (2 if ad_slot_type == 1 else 1))
    chosen_style_id = chosen.get("style_id")
    cats = [
        int(r["ad_category"])
        for r in third
        if r.get("parent_style_id") == chosen_style_id and r.get("ad_category") is not None
    ]
    return origin_type, (cats or [4])


async def run_pangle_action(
    *,
    action: str,
    params: dict[str, Any],
    storage_state: dict[str, Any] | None = None,
    credentials: dict[str, Any] | None = None,
    headless: bool = True,
    timeout_seconds: float = 60.0,
    browser_channel: str | None = "msedge",
) -> BrowserActionResult:
    """Execute Pangle browser-session action via Playwright `APIRequestContext`."""
    from aumo.platforms.browser_runtime import BrowserActionResult

    _ = credentials, headless, browser_channel
    if not isinstance(storage_state, dict) or not storage_state.get("cookies"):
        return BrowserActionResult(
            ok=False,
            error_code="session_expired",
            error_message="Pangle browser_session storage_state is missing; re-login required",
        )

    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        req_ctx = await pw.request.new_context(storage_state=cast(Any, storage_state))
        csrf_token = ""
        try:
            async def _fetch(
                path: str,
                *,
                query: dict[str, Any] | None = None,
                body: dict[str, Any] | None = None,
                write: bool = False,
            ) -> tuple[int, dict[str, Any] | None]:
                headers: dict[str, str] = {
                    "Referer": f"{PANGLE_ORIGIN}{PANGLE_CONSOLE_PATH}",
                    "X-Pangle-Lng": "en",
                    "X-Pangle-Source": "1",
                    "X-Mediation-Request-Source": "1",
                }
                if csrf_token:
                    headers["x-csrf-token"] = csrf_token
                resp = await req_ctx.fetch(
                    f"{PANGLE_ORIGIN}{path}",
                    method="GET" if body is None else "POST",
                    params=query,
                    data=body,
                    headers=headers,
                    max_redirects=0,
                    max_retries=0,
                    timeout=(max(timeout_seconds, 90.0) if write else timeout_seconds) * 1000.0,
                )
                try:
                    status = resp.status
                    if path == "/media/api/csrf_token" and status in (200, 204):
                        return status, {}
                    raw_text = await resp.text()
                    try:
                        parsed = json.loads(raw_text) if raw_text.strip() else {}
                    except json.JSONDecodeError:
                        return status, None
                    return status, parsed if isinstance(parsed, dict) else None
                finally:
                    await resp.dispose()

            async def _refresh_csrf() -> str:
                await _fetch("/media/api/csrf_token")
                cur_state = await req_ctx.storage_state()
                host = urlparse(PANGLE_ORIGIN).hostname or ""
                vals = {
                    str(c.get("value") or "")
                    for c in (cur_state.get("cookies") or [])
                    if c.get("name") == "csrftoken"
                    and c.get("value")
                    and (
                        host == str(c.get("domain") or "").lstrip(".")
                        or host.endswith("." + str(c.get("domain") or "").lstrip("."))
                    )
                }
                return next(iter(vals)) if len(vals) == 1 else ""

            # 1. Verify active session (read-only)
            u_status, u_body = await _fetch("/media/api/query_user_info")
            if u_status != 200 or not isinstance(u_body, dict) or not _is_pangle_success(_pangle_code(u_body)):
                err_code, err_msg = classify_pangle_error(u_status, u_body)
                return BrowserActionResult(ok=False, error_code=err_code, error_message=err_msg)

            user_info = (_pangle_data(u_body) or {}).get("user_info") or {}
            media_info = user_info.get("media_info") or {}
            currency = str(media_info.get("currency") or "usd")
            features = list(user_info.get("function_list") or [])

            if action == "probe_session":
                return BrowserActionResult(
                    ok=True,
                    data={"session_verified": True, "currency": currency},
                )

            if action == "create_app":
                app_name = str(params.get("app_name") or "").strip()
                download_url = str(params.get("download_url") or "").strip()
                target_pkg = _extract_play_package(download_url)
                cat_raw = params.get("app_category_code") or params.get("category") or 121333
                try:
                    cat_code = int(str(cat_raw))
                except ValueError:
                    cat_code = 121333

                # Idempotent reuse check via paginated site/list
                for page_no in range(1, _MAX_PAGES + 1):
                    st, res = await _fetch(
                        "/media/api/site/list",
                        query={"keyword": "", "current": page_no, "page_size": _PAGE_SIZE},
                    )
                    if st != 200 or not isinstance(res, dict) or not _is_pangle_success(_pangle_code(res)):
                        err_code, err_msg = classify_pangle_error(st, res)
                        return BrowserActionResult(ok=False, error_code=err_code, error_message=err_msg)
                    pdata = _pangle_data(res) or {}
                    items = list(pdata.get("site_info_list") or [])
                    for item in items:
                        if str(item.get("os") or "").lower() != "android":
                            continue
                        item_pkg = str(item.get("package_name") or _extract_play_package(str(item.get("site_details_url") or "")))
                        if target_pkg and item_pkg == target_pkg:
                            return BrowserActionResult(
                                ok=True,
                                data={"site_id": str(item.get("id") or ""), "reused": True},
                            )
                    total = int((pdata.get("pagination") or {}).get("total") or 0)
                    if not items or page_no * _PAGE_SIZE >= total:
                        break

                csrf_token = await _refresh_csrf()
                if not csrf_token:
                    return BrowserActionResult(
                        ok=False,
                        error_code="session_expired",
                        error_message="Pangle csrftoken unavailable; re-login required",
                    )

                # Verify GP store detail before create
                d_st, d_body = await _fetch("/media/api/app/detail", body={"site_details_url": download_url})
                if d_st != 200 or not isinstance(d_body, dict) or not _is_pangle_success(_pangle_code(d_body)):
                    err_code, err_msg = classify_pangle_error(d_st, d_body)
                    return BrowserActionResult(ok=False, error_code=err_code, error_message=err_msg)

                create_body = build_pangle_app_payload(
                    app_name=app_name,
                    download_url=download_url,
                    category_code=cat_code,
                )
                c_st, c_body = await _fetch("/media/api/site/batch_create", body=create_body, write=True)
                if isinstance(c_body, dict) and str(_pangle_code(c_body) or "") == "50007":
                    return BrowserActionResult(
                        ok=False,
                        data={"code": "50007"},
                        error_code="50007",
                        error_message="Pangle returned 50007 (async check); reconcile only",
                    )
                if c_st != 200 or not isinstance(c_body, dict) or not _is_pangle_success(_pangle_code(c_body)):
                    err_code, err_msg = classify_pangle_error(c_st, c_body)
                    return BrowserActionResult(ok=False, error_code=err_code, error_message=err_msg)
                rows = (_pangle_data(c_body) or {}).get("sites_res") or []
                if not rows or not _is_pangle_success(_pangle_code(rows[0])):
                    err_code, err_msg = classify_pangle_error(c_st, rows[0] if rows else c_body)
                    return BrowserActionResult(ok=False, error_code=err_code, error_message=err_msg)
                site_id = str((rows[0].get("app_info") or {}).get("id") or "")
                new_state = await req_ctx.storage_state()
                return BrowserActionResult(
                    ok=True,
                    data={"site_id": site_id},
                    storage_state=dict(new_state),
                )

            if action == "create_placement":
                site_id_str = str(params.get("site_id") or params.get("app_id") or "").strip()
                slot_name = str(params.get("ad_slot_name") or "").strip()
                slot_type = int(params.get("ad_slot_type") or 0)
                bidding_type = int(params.get("bidding_type", 1))

                # Idempotent reuse check via codes_by_page
                for page_no in range(1, _MAX_PAGES + 1):
                    st, res = await _fetch(
                        "/media/api/code/codes_by_page",
                        query={
                            "site_id": int(site_id_str),
                            "app_code_type": slot_type,
                            "current": page_no,
                            "page_size": _PAGE_SIZE,
                        },
                    )
                    if st != 200 or not isinstance(res, dict) or not _is_pangle_success(_pangle_code(res)):
                        err_code, err_msg = classify_pangle_error(st, res)
                        return BrowserActionResult(ok=False, error_code=err_code, error_message=err_msg)
                    pdata = _pangle_data(res) or {}
                    items = list(pdata.get("code_info_list") or [])
                    for item in items:
                        if str(item.get("code_name") or "") == slot_name:
                            return BrowserActionResult(
                                ok=True,
                                data={"ad_slot_id": str(item.get("id") or ""), "reused": True},
                            )
                    total = int((pdata.get("pagination") or {}).get("total") or 0)
                    if not items or page_no * _PAGE_SIZE >= total:
                        break

                st_s, s_body = await _fetch("/media/api/style/style_control/query")
                style_data = _pangle_data(s_body) if (st_s == 200 and isinstance(s_body, dict)) else {}
                origin_type, avail_cats = _resolve_origin_from_styles(
                    style_data if isinstance(style_data, dict) else {},
                    slot_type,
                )

                csrf_token = await _refresh_csrf()
                if not csrf_token:
                    return BrowserActionResult(
                        ok=False,
                        error_code="session_expired",
                        error_message="Pangle csrftoken unavailable; re-login required",
                    )

                raw_cats = params.get("ad_categories")
                ad_cats = (
                    [int(x) for x in raw_cats]
                    if isinstance(raw_cats, list) and raw_cats
                    else ([4] if 4 in avail_cats else avail_cats[:1])
                )
                slot_body = build_pangle_slot_payload(
                    site_id=site_id_str,
                    ad_slot_name=slot_name,
                    ad_slot_type=slot_type,
                    bidding_type=bidding_type,
                    currency=currency,
                    origin_type=origin_type,
                    orientation=int(params.get("orientation", 1)),
                    accept_material_type=int(params.get("accept_material_type", 3)),
                    ad_categories=ad_cats,
                    reward_name=str(params.get("reward_name") or "reward"),
                    reward_count=int(params.get("reward_count", 1)),
                    reward_is_callback=int(params.get("reward_is_callback", 0)),
                    include_reward_skip="reward_skip" in features,
                    cpm=(float(params["cpm"]) if params.get("cpm") is not None else None),
                )
                c_st, c_body = await _fetch("/media/api/code/create", body=slot_body, write=True)
                if isinstance(c_body, dict) and str(_pangle_code(c_body) or "") == "50007":
                    return BrowserActionResult(
                        ok=False,
                        data={"code": "50007"},
                        error_code="50007",
                        error_message="Pangle returned 50007 (async check); reconcile only",
                    )
                if c_st != 200 or not isinstance(c_body, dict) or not _is_pangle_success(_pangle_code(c_body)):
                    err_code, err_msg = classify_pangle_error(c_st, c_body)
                    return BrowserActionResult(ok=False, error_code=err_code, error_message=err_msg)
                slot_id = str((_pangle_data(c_body) or {}).get("id") or "")
                new_state = await req_ctx.storage_state()
                return BrowserActionResult(
                    ok=True,
                    data={"ad_slot_id": slot_id},
                    storage_state=dict(new_state),
                )

            return BrowserActionResult(
                ok=False,
                error_code="unsupported_action",
                error_message=f"Unsupported Pangle browser action: {action!r}",
            )
        finally:
            await req_ctx.dispose()
