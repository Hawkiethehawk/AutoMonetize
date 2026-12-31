"""Google Play Store metadata & developer website scraper.

Strictly rejects privacy policy URLs when extracting the developer website domain.
"""

from __future__ import annotations

import html
import re
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

_TITLE_RE = re.compile(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', re.I)
_TITLE_FALLBACK_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_ICON_RE = re.compile(
    r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
    re.I,
)
_CATEGORY_RE = re.compile(r'"genre"\s*:\s*"([^"]+)"', re.I)
_HREF_RE = re.compile(r'<a[^>]+href=["\'](https?://[^"\']+)["\'][^>]*>(.*?)</a>', re.I | re.S)
_TAG_RE = re.compile(r"<[^>]+>")

_PRIVACY_KEYWORDS = ("privacy", "policy", "terms", "tos", "legal", "gdpr", "cookies")
_GOOGLE_DOMAINS = (
    "play.google.com",
    "support.google.com",
    "policies.google.com",
    "accounts.google.com",
    "googleusercontent.com",
)


class StoreMetadata(BaseModel):
    """Normalized metadata scraped from a Google Play Store listing."""

    package_name: str
    store_url: str
    app_name: str = ""
    icon_url: str = ""
    website_url: str = ""
    domain: str = ""
    category: str = ""


def _is_privacy_url(url: str, anchor_text: str = "") -> bool:
    parsed = urlparse(url)
    path_and_query = f"{parsed.path} {parsed.query}".lower()
    text_l = anchor_text.lower()
    if any(kw in path_and_query for kw in _PRIVACY_KEYWORDS):
        return True
    return "privacy" in text_l or "policy" in text_l or "隐私" in text_l


def _is_google_internal(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in _GOOGLE_DOMAINS)


def extract_developer_website(page_html: str) -> str:
    """Extract the developer website URL while rejecting privacy policy and Google links."""
    website_candidates: list[str] = []
    fallback_candidates: list[str] = []

    for match in _HREF_RE.finditer(page_html):
        href = html.unescape(match.group(1)).strip()
        anchor_text = _TAG_RE.sub("", html.unescape(match.group(2))).strip()
        if _is_google_internal(href) or _is_privacy_url(href, anchor_text):
            continue
        label_l = anchor_text.lower()
        if "website" in label_l or "官网" in label_l or "网站" in label_l:
            website_candidates.append(href)
        else:
            parsed = urlparse(href)
            # Only consider root/clean developer domains as fallback.
            if parsed.scheme in ("http", "https") and parsed.hostname and parsed.path in ("", "/"):
                fallback_candidates.append(href)

    if website_candidates:
        return website_candidates[0]
    if fallback_candidates:
        return fallback_candidates[0]
    return ""


def parse_google_play_html(package_name: str, store_url: str, page_html: str) -> StoreMetadata:
    """Parse Google Play Store HTML into `StoreMetadata`."""
    app_name = ""
    m_title = _TITLE_RE.search(page_html)
    if m_title:
        app_name = html.unescape(m_title.group(1)).strip()
    else:
        m_fb = _TITLE_FALLBACK_RE.search(page_html)
        if m_fb:
            app_name = html.unescape(m_fb.group(1)).strip()
    app_name = re.sub(r"\s*[-–|]\s*Apps on Google Play\s*$", "", app_name, flags=re.I).strip()

    icon_url = ""
    m_icon = _ICON_RE.search(page_html)
    if m_icon:
        cand = html.unescape(m_icon.group(1)).strip()
        if "googleusercontent.com" in cand or cand.startswith("https://"):
            icon_url = cand

    category = ""
    m_cat = _CATEGORY_RE.search(page_html)
    if m_cat:
        category = html.unescape(m_cat.group(1)).strip()

    website_url = extract_developer_website(page_html)
    domain = (urlparse(website_url).hostname or "").lower() if website_url else ""

    return StoreMetadata(
        package_name=package_name,
        store_url=store_url,
        app_name=app_name,
        icon_url=icon_url,
        website_url=website_url,
        domain=domain,
        category=category,
    )


class GooglePlayFetcher:
    """Async Google Play Store metadata fetcher."""

    def __init__(self, *, proxies: dict[str, str] | None = None, timeout: float = 20.0) -> None:
        self._proxies = proxies
        self._timeout = timeout

    async def fetch(self, package_name: str) -> StoreMetadata:
        store_url = f"https://play.google.com/store/apps/details?id={package_name}&hl=en&gl=US"
        client_kwargs: dict[str, object] = {"timeout": self._timeout, "follow_redirects": True}
        if self._proxies:
            client_kwargs["proxy"] = self._proxies.get("https://") or self._proxies.get("http://")
        async with httpx.AsyncClient(**client_kwargs) as client:  # type: ignore[arg-type]
            resp = await client.get(store_url, headers={"Accept-Language": "en-US,en;q=0.9"})
            resp.raise_for_status()
            return parse_google_play_html(package_name, store_url, resp.text)
