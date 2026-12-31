"""Bounded, read-only collection from the AppLovin MAX Reporting API."""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from contextlib import suppress
from datetime import date
from decimal import Decimal, InvalidOperation
from http.client import IncompleteRead
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, quote_plus, urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from aumo.monety.redaction import REDACTED, scrub_secrets

MAX_REPORT_URL = "https://r.applovin.com/maxReport"
PAGE_TIMEOUT = 30
MAX_PAGE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 50 * 1024 * 1024
MAX_PAGES = 50

# MAX rejects delivery metrics (attempts/responses/fill_rate) with max_placement.
NETWORK_COLUMNS: tuple[str, ...] = (
    "day",
    "application",
    "package_name",
    "ad_format",
    "max_ad_unit",
    "max_ad_unit_id",
    "network",
    "network_placement",
    "country",
    "impressions",
    "attempts",
    "responses",
    "fill_rate",
    "estimated_revenue",
    "ecpm",
    "max_ad_unit_test",
)
PLACEMENT_COLUMNS: tuple[str, ...] = (
    "day",
    "application",
    "package_name",
    "ad_format",
    "max_ad_unit_id",
    "max_placement",
    "impressions",
    "estimated_revenue",
    "ecpm",
)

_COUNT_COLUMNS = frozenset({"impressions", "attempts", "responses"})
_FLOAT_COLUMNS = frozenset({"estimated_revenue", "ecpm", "fill_rate"})
_MESSAGES: dict[str, str] = {
    "rejected": "MAX Reporting API rejected the request; verify Report Key and parameters",
    "rate_limited": "MAX Reporting API rate limit exceeded",
    "timeout": "MAX Reporting API request timed out",
    "network": "Unable to reach MAX Reporting API",
    "redirect": "Rejected redirect from MAX Reporting API",
    "invalid_response": "Invalid MAX report parameters or response payload",
    "incomplete_list": "MAX report exceeded page or byte limit; partial data withheld",
    "unavailable": "MAX Reporting API temporarily unavailable",
}

TransportFn = Callable[..., tuple[int, bytes]]


class MaxReportError(RuntimeError):
    """Public MAX report failure with a stable machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(scrub_secrets(message))


class _NoRedirect(HTTPRedirectHandler):
    def http_error_302(
        self, req: Any, fp: Any, code: Any, msg: Any, headers: Any
    ) -> Any:
        return None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _make_https_transport(proxies: dict[str, str] | None = None) -> TransportFn:
    urllib_proxies: dict[str, str] = {}
    if proxies:
        for key, value in proxies.items():
            urllib_proxies[key.rstrip(":/")] = value

    def _https_get(request: Request, *, timeout: int, max_bytes: int) -> tuple[int, bytes]:
        opener = build_opener(ProxyHandler(urllib_proxies), _NoRedirect())
        with opener.open(request, timeout=timeout) as response:
            if response.status != 200:
                return int(response.status), b""
            raw: bytes = response.read(max_bytes + 1)
            content_length = response.headers.get("Content-Length")
            if len(raw) <= max_bytes and content_length is not None and int(content_length) != len(raw):
                raise IncompleteRead(raw)
            return 200, raw

    return _https_get


def _status_error(status: object) -> str:
    if isinstance(status, int) and not isinstance(status, bool):
        if 300 <= status < 400:
            return "redirect"
        if status == 408:
            return "timeout"
        if status == 429:
            return "rate_limited"
        if 400 <= status < 500:
            return "rejected"
        if 500 <= status < 600:
            return "unavailable"
    return "invalid_response"


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(value: str) -> Any:
    raise ValueError(f"non-standard JSON constant: {value}")


def _metric(column: str, value: Any) -> int | float | None:
    if value is None:
        return None
    if type(value) not in (str, int, Decimal):
        raise ValueError("invalid metric type")
    if column in _COUNT_COLUMNS:
        count = Decimal(value)
        if not count.is_finite() or not 0 <= count <= 2**63 - 1 or count != count.to_integral_value():
            raise ValueError("invalid count metric")
        return int(count)
    metric = float(value)
    if not math.isfinite(metric):
        raise ValueError("non-finite float metric")
    return metric


def _is_test(value: Any) -> bool:
    if value is None:
        return False
    if type(value) in (bool, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        marker = value.strip().casefold()
        if marker in ("true", "1", "yes"):
            return True
        if marker in ("false", "0", "no", "", "control"):
            # AppLovin MAX Reporting API returns "Control" for baseline non-test traffic.
            return False
    raise ValueError("invalid max_ad_unit_test marker")


class MaxReportAdapter:
    """Reporting-only client with bounded pagination, no redirects, and strict key scrubbing."""

    def __init__(
        self,
        report_key: str,
        *,
        transport: TransportFn | None = None,
        proxies: dict[str, str] | None = None,
        page_limit: int = 5000,
        max_pages: int = 50,
    ) -> None:
        if (
            type(report_key) is not str
            or not report_key.strip()
            or report_key != report_key.strip()
            or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in report_key)
        ):
            raise MaxReportError("rejected", _MESSAGES["rejected"])
        try:
            self._key_forms = tuple(
                sorted(
                    {report_key, quote(report_key, safe=""), quote_plus(report_key)},
                    key=len,
                    reverse=True,
                )
            )
        except UnicodeError:
            raise MaxReportError("rejected", _MESSAGES["rejected"]) from None
        if type(page_limit) is not int or page_limit < 1 or type(max_pages) is not int or not 1 <= max_pages <= MAX_PAGES:
            raise self._error("invalid_response")
        self._report_key = report_key
        self._transport: TransportFn = _make_https_transport(proxies) if transport is None else transport
        self._page_limit = page_limit
        self._max_pages = max_pages

    def _error(self, code: str) -> MaxReportError:
        message = _MESSAGES[code]
        for secret in self._key_forms:
            message = message.replace(secret, "")
        return MaxReportError(code, message)

    def _public_text(self, value: str) -> str:
        low = value.casefold()
        if MAX_REPORT_URL.casefold() in low or "api_key" in low:
            return REDACTED
        for secret in self._key_forms:
            value = value.replace(secret, REDACTED)
        return scrub_secrets(value)

    def fetch_network_report(
        self,
        packages: list[str],
        start_date: str,
        end_date: str,
        *,
        include_test: bool = False,
    ) -> list[dict[str, Any]]:
        rows, _ = self.fetch_network_report_with_meta(
            packages, start_date, end_date, include_test=include_test
        )
        return rows

    def fetch_network_report_with_meta(
        self,
        packages: list[str],
        start_date: str,
        end_date: str,
        *,
        include_test: bool = False,
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        return self._fetch(NETWORK_COLUMNS, packages, start_date, end_date, include_test=include_test)

    def fetch_placement_report(
        self,
        packages: list[str],
        start_date: str,
        end_date: str,
        *,
        include_test: bool = False,
    ) -> list[dict[str, Any]]:
        rows, _ = self._fetch(PLACEMENT_COLUMNS, packages, start_date, end_date, include_test=include_test)
        return rows

    def _read_page(self, params: dict[str, Any], max_bytes: int) -> bytes:
        try:
            url = f"{MAX_REPORT_URL}?{urlencode(params)}"
            request = Request(url, method="GET", headers={"Accept": "application/json"})
            result = self._transport(request, timeout=PAGE_TIMEOUT, max_bytes=max_bytes)
        except HTTPError as exc:
            code = _status_error(exc.code)
            with suppress(Exception):
                exc.close()
        except TimeoutError:
            code = "timeout"
        except URLError as exc:
            code = "timeout" if isinstance(exc.reason, TimeoutError) else "network"
        except (ValueError, IncompleteRead):
            code = "invalid_response"
        except Exception:
            code = "network"
        else:
            if type(result) is not tuple or len(result) != 2:
                raise self._error("invalid_response")
            status, raw = result
            if type(status) is not int or status != 200:
                raise self._error(_status_error(status))
            if type(raw) is not bytes:
                raise self._error("invalid_response")
            if len(raw) > max_bytes:
                raise self._error("incomplete_list")
            return raw
        raise self._error(code)

    def _parse_page(self, raw: bytes, columns: tuple[str, ...], limit: int) -> list[dict[str, Any]]:
        code = "invalid_response"
        try:
            body: Any = json.loads(
                raw.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
                parse_float=Decimal,
            )
            if isinstance(body, dict):
                status = body.get("code")
                if type(status) is not int or status != 200:
                    code = _status_error(status)
                    raise ValueError("non-200 JSON code")
                body = body.get("results")
            if not isinstance(body, list) or len(body) > limit:
                raise ValueError("invalid page body")
            rows: list[dict[str, Any]] = []
            for item in body:
                if not isinstance(item, dict):
                    raise ValueError("invalid row type")
                row: dict[str, Any] = {}
                for column in columns:
                    if column not in item:
                        continue
                    value = item[column]
                    if column in _COUNT_COLUMNS or column in _FLOAT_COLUMNS:
                        row[column] = _metric(column, value)
                    elif column == "max_ad_unit_test":
                        row[column] = _is_test(value)
                    elif isinstance(value, str):
                        row[column] = self._public_text(value)
                    elif value is None:
                        row[column] = None
                    else:
                        raise ValueError("invalid column value")
                if not row:
                    raise ValueError("empty row")
                rows.append(row)
            return rows
        except (ValueError, RecursionError, InvalidOperation, OverflowError, UnicodeDecodeError):
            pass
        raise self._error(code)

    def _fetch(
        self,
        columns: tuple[str, ...],
        packages: list[str],
        start_date: str,
        end_date: str,
        *,
        include_test: bool,
    ) -> tuple[list[dict[str, Any]], dict[str, int]]:
        if not isinstance(packages, (list, tuple)):
            raise self._error("invalid_response")
        try:
            start, end = date.fromisoformat(start_date), date.fromisoformat(end_date)
            dates_valid = start.isoformat() == start_date and end.isoformat() == end_date and start <= end
        except (TypeError, ValueError):
            dates_valid = False
        if not dates_valid or not packages or any(type(p) is not str or not p.strip() or "," in p for p in packages):
            raise self._error("invalid_response")

        params: dict[str, Any] = {
            "api_key": self._report_key,
            "start": start_date,
            "end": end_date,
            "format": "json",
            "columns": ",".join(columns),
            "filter_package_name": ",".join(dict.fromkeys(p.strip() for p in packages)),
            "limit": self._page_limit,
            "not_zero": "1",
        }
        rows: list[dict[str, Any]] = []
        total_bytes = 0
        test_filtered_rows = 0
        for page_index in range(self._max_pages):
            remaining = MAX_TOTAL_BYTES - total_bytes
            if remaining <= 0:
                break
            params["offset"] = page_index * self._page_limit
            raw = self._read_page(params, min(MAX_PAGE_BYTES, remaining))
            total_bytes += len(raw)
            page = self._parse_page(raw, columns, self._page_limit)
            for row in page:
                if not include_test and row.get("max_ad_unit_test") is True:
                    test_filtered_rows += 1
                else:
                    rows.append(row)
            # Paginate on the raw page size, not the post-filter count.
            if len(page) < self._page_limit:
                return rows, {"test_filtered_rows": test_filtered_rows}
        raise self._error("incomplete_list")
