"""Native Python Playwright handler for BIGO Ads Publisher Portal (L1 GP Import).

Enforces BIGO's permanent architectural rules:
- L1 app creation MUST use the portal Google Play import flow (never `/open/app/add`).
- Keeps `storage_state` strictly in memory; never pins JS bundle hashes.
- Fails closed on expired sessions, CAPTCHA/human-verification gates, or bundle conflicts.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from aumo.platforms.browser_runtime import BrowserActionResult

BIGO_ORIGIN = "https://www.bigossp.com"
_APP_ID_RE = re.compile(r"^[1-9][0-9]{3,16}$")


def normalize_bigo_mediation_labels(raw_mediations: list[str] | None) -> list[str]:
    """Normalize mediation platform identifiers to BIGO portal dropdown labels."""
    mapping = {
        "max": "MAX",
        "applovin": "MAX",
        "topon": "TopOn",
        "admob": "AdMob",
    }
    labels: list[str] = []
    for item in raw_mediations or []:
        label = mapping.get(str(item).strip().lower())
        if label and label not in labels:
            labels.append(label)
    return labels or ["MAX"]


def parse_bigo_create_response(http_status: int, payload: dict[str, Any] | None) -> tuple[bool, str, str, str]:
    """Parse `/union/app/add` response into `(ok, app_code, error_code, error_message)`."""
    if http_status in (401, 403):
        return False, "", "session_expired", f"BIGO session expired (HTTP {http_status})"
    if not isinstance(payload, dict):
        return False, "", "native_response_invalid", f"Unexpected BIGO response (HTTP {http_status})"
    if payload.get("code") in ("passport_illegal", "passport_timeout"):
        return False, "", "session_expired", f"BIGO session expired ({payload.get('code')})"
    if payload.get("status") == -1 and payload.get("code") == "bundle_exist":
        return False, "", "bigo_bundle_exist", "BIGO reports package already exists under another app"
    res = payload.get("result")
    candidate = (
        res.get("appCode") or res.get("appId")
        if isinstance(res, dict)
        else (payload.get("appCode") or res)
    )
    app_code = str(candidate or "").strip()
    if http_status == 200 and payload.get("status") == 0 and _APP_ID_RE.fullmatch(app_code):
        return True, app_code, "", ""
    return (
        False,
        "",
        "bigo_create_failed",
        f"BIGO /union/app/add rejected: status={payload.get('status')} code={payload.get('code')} msg={payload.get('msg') or payload.get('message')}",
    )


async def run_bigo_action(
    *,
    action: str,
    params: dict[str, Any],
    storage_state: dict[str, Any] | None = None,
    credentials: dict[str, Any] | None = None,
    headless: bool = True,
    timeout_seconds: float = 60.0,
    browser_channel: str | None = "msedge",
) -> BrowserActionResult:
    """Execute BIGO portal action via Playwright Chromium/Edge with in-memory `storage_state`."""
    from aumo.platforms.browser_runtime import BrowserActionResult

    _ = credentials
    if not isinstance(storage_state, dict) or not storage_state.get("cookies"):
        return BrowserActionResult(
            ok=False,
            error_code="session_expired",
            error_message="BIGO browser_session storage_state is missing; re-login required",
        )
    if action not in ("probe_session", "create_app_gp_import"):
        return BrowserActionResult(
            ok=False,
            error_code="unsupported_action",
            error_message=f"Unsupported BIGO browser action: {action!r}",
        )

    from playwright.async_api import async_playwright

    async with async_playwright() as pw:
        launch_kwargs: dict[str, Any] = {"headless": headless}
        if browser_channel:
            launch_kwargs["channel"] = browser_channel
        browser = await pw.chromium.launch(**launch_kwargs)
        try:
            context = await browser.new_context(
                storage_state=cast(Any, storage_state),
                service_workers="block",
                accept_downloads=False,
                locale="en-US",
            )
            context.set_default_timeout(timeout_seconds * 1000.0)
            page = await context.new_page()

            profile_headers: dict[str, str] = {}
            session_error: list[tuple[str, str]] = []
            imported_meta: dict[str, Any] = {}
            create_reply: dict[str, Any] = {}

            async def _on_response(resp: Any) -> None:
                url = str(resp.url)
                if "/union/account/getAccountInfo" in url:
                    if resp.status in (401, 403):
                        session_error.append(("session_expired", f"BIGO profile HTTP {resp.status}"))
                        return
                    try:
                        payload = await resp.json()
                    except Exception:
                        return
                    if isinstance(payload, dict) and payload.get("code") in ("passport_illegal", "passport_timeout"):
                        session_error.append(("session_expired", f"BIGO session expired ({payload.get('code')})"))
                        return
                    if isinstance(payload, dict) and payload.get("status") == 0:
                        req_hdrs = await resp.request.all_headers()
                        for k in ("content-type", "accept", "accept-language", "bigo-ads-uid", "x-xsrf-token"):
                            if k in req_hdrs:
                                profile_headers[k] = req_hdrs[k]
                elif "/union/app/importFromStore" in url:
                    try:
                        payload = await resp.json()
                    except Exception:
                        return
                    if isinstance(payload, dict) and payload.get("status") == 0 and isinstance(payload.get("result"), dict):
                        imported_meta.update(payload["result"])
                elif "/union/app/add" in url and resp.request.method == "POST":
                    try:
                        payload = await resp.json()
                    except Exception:
                        payload = None
                    create_reply["http_status"] = resp.status
                    create_reply["payload"] = payload

            page.on("response", _on_response)
            try:
                await page.goto(f"{BIGO_ORIGIN}/media/app", wait_until="domcontentloaded")
                for _ in range(120):
                    if profile_headers or session_error:
                        break
                    cur_url = page.url.lower()
                    if "login" in cur_url or "passport" in cur_url:
                        session_error.append(("session_expired", "BIGO redirected to login page; re-login required"))
                        break
                    await asyncio.sleep(0.25)

                if session_error:
                    err_code, err_msg = session_error[0]
                    return BrowserActionResult(ok=False, error_code=err_code, error_message=err_msg)
                if not profile_headers:
                    return BrowserActionResult(
                        ok=False,
                        error_code="session_expired",
                        error_message="BIGO account session not verified; re-login required",
                    )

                if action == "probe_session":
                    return BrowserActionResult(ok=True, data={"session_verified": True})

                pkg_name = str(params.get("pkgName") or "").strip()
                app_name = str(params.get("name") or "").strip()
                domain = str(params.get("domain") or "").strip().lower()
                store_url = f"https://play.google.com/store/apps/details?id={pkg_name}"
                coppa_is_child = int(params.get("coppaOption", 2)) == 1
                is_landscape = int(params.get("screenDirection", 0)) == 1
                med_labels = normalize_bigo_mediation_labels(params.get("mediationPlatform"))

                # Idempotent readback check via /union/app/list
                existing = await page.evaluate(
                    """async ({headers, pkg, storeUrl}) => {
                        for (let pageNo = 1; pageNo <= 20; pageNo++) {
                            const r = await fetch('/union/app/list', {
                                method: 'POST', headers, credentials: 'include',
                                body: JSON.stringify({source: 2, pageNo, pageSize: 100, nameIdLike: '', mediaTypes: [1]})
                            });
                            const p = await r.json();
                            if (!r.ok || p.status !== 0 || !p.result || !Array.isArray(p.result.list)) return null;
                            for (const row of p.result.list) {
                                const pkgs = [row.pkgNameDisplay, row.pkgName].filter(Boolean);
                                if (pkgs.includes(pkg) || row.storeUrl === storeUrl) {
                                    return {appCode: String(row.appCode || ''), status: String(row.status ?? '1')};
                                }
                            }
                            if (pageNo * 100 >= (p.result.total || 0)) break;
                        }
                        return null;
                    }""",
                    {"headers": profile_headers, "pkg": pkg_name, "storeUrl": store_url},
                )
                if isinstance(existing, dict) and existing.get("appCode"):
                    return BrowserActionResult(
                        ok=True,
                        data={
                            "appCode": str(existing["appCode"]),
                            "status": str(existing.get("status") or "1"),
                            "reused": True,
                        },
                    )

                # Semantic GP import form flow (aligned with verified BIGO console DOM)
                await page.locator("button:visible").filter(
                    has_text=re.compile(r"^(Add|Add App|New App|Create App|新\s*建|新增应用|添加应用|新建应用)$", re.I)
                ).first.click()
                modal = page.locator(".app-modal:visible")
                await modal.locator("label:visible").filter(has_text=re.compile(r"^Android$", re.I)).first.click()
                await modal.locator(".gp-load:visible").first.click()

                importer = page.locator(".ant-modal:visible").filter(has=page.locator("input[id=storeUrl]")).last
                await importer.locator("input[id=storeUrl]").fill(store_url)
                await importer.get_by_role(
                    "button",
                    name=re.compile(r"^(OK|Confirm|确\s*认|确\s*定|Import|导\s*入)$", re.I),
                ).click()

                for _ in range(200):
                    if imported_meta:
                        break
                    await asyncio.sleep(0.15)
                if not imported_meta.get("appIconUrl"):
                    return BrowserActionResult(
                        ok=False,
                        error_code="gp_import_unverified",
                        error_message="BIGO Google Play store import did not return verified icon/category",
                    )

                await modal.locator("input[id=name]").fill(app_name)
                await modal.locator("input[id=pkgName]").fill(pkg_name)

                async def _choose_dropdown(field_id: str, pattern: re.Pattern[str]) -> None:
                    field = modal.locator(f"input[id={field_id}]")
                    options = page.locator('[class*="-select-item-option-content"]:visible').filter(has_text=pattern)
                    if await options.count() == 0:
                        selector = field.locator('xpath=ancestor::*[contains(@class,"select-selector")][1]')
                        target = selector if await selector.count() == 1 else field
                        await target.click()
                    await options.first.click()

                await _choose_dropdown("appStore", re.compile(r"^Google Play( Store)?$", re.I))
                domain_input = modal.locator("input[id=domain]")
                await domain_input.fill(domain)
                for label in med_labels:
                    pat = (
                        re.compile(r"^(?:AppLovin\s+)?MAX$", re.I)
                        if label == "MAX"
                        else re.compile(rf"^{re.escape(label)}$", re.I)
                    )
                    await _choose_dropdown("mediationPlatformNew", pat)
                await domain_input.click()

                dir_pat = (
                    re.compile(r"^(Landscape|Horizontal|横屏)$", re.I)
                    if is_landscape
                    else re.compile(r"^(Portrait|Vertical|竖屏)$", re.I)
                )
                dir_loc = modal.locator("label:visible").filter(has_text=dir_pat)
                if await dir_loc.count() > 0:
                    await dir_loc.first.click()

                coppa_val = "2" if coppa_is_child else "1"
                coppa_item = (
                    modal.locator(".ant-form-item:visible")
                    .filter(has=page.locator("label:visible").filter(has_text=re.compile(r"COPPA", re.I)))
                    .filter(has=page.locator(".ant-radio-group:visible"))
                    .last
                )
                await coppa_item.locator(f'label:visible:has(input[type="radio"][value="{coppa_val}"])').first.click()

                await modal.locator("button:visible").filter(
                    has_text=re.compile(r"^(Submit|提交审核|提\s*交)$", re.I)
                ).first.click()

                for _ in range(200):
                    if create_reply:
                        break
                    await asyncio.sleep(0.15)

                ok, app_code, err_code, err_msg = parse_bigo_create_response(
                    int(create_reply.get("http_status") or 0),
                    create_reply.get("payload"),
                )
                if not ok:
                    return BrowserActionResult(ok=False, error_code=err_code, error_message=err_msg)
                new_state = await context.storage_state()
                return BrowserActionResult(
                    ok=True,
                    data={"appCode": app_code, "status": "1"},
                    storage_state=dict(new_state),
                )
            finally:
                await page.close()
                await context.close()
        finally:
            await browser.close()
