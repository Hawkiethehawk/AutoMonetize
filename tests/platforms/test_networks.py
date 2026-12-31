"""Contract tests for all 9 active ad network adapters (100% mocked)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

from aumo.core.config import WritePolicyConfig
from aumo.core.errors import (
    ExternalBlockerError,
    ExternalBlockerKind,
    UncertainStateError,
    ValidationBlockedError,
)
from aumo.core.models import AdFormat, MixFormat
from aumo.core.rate_limit import TokenBucketRateLimiter
from aumo.platforms.base import AdapterContext, AppCreateRequest, PlacementCreateRequest
from aumo.platforms.browser_runtime import BrowserActionResult
from aumo.platforms.networks.admob_source import AdMobSourceAdapter
from aumo.platforms.networks.bidmachine import BIDMACHINE_API_BASE, BidMachineAdapter
from aumo.platforms.networks.bigo import BIGO_API_BASE, BigoAdapter
from aumo.platforms.networks.dt_exchange import DT_API_BASE, DtExchangeAdapter
from aumo.platforms.networks.kwai import KwaiAdapter
from aumo.platforms.networks.liftoff import (
    LIFTOFF_API_BASE,
    LiftoffAdapter,
    extract_app_ads_missing_line,
    extract_app_ads_required_lines,
)
from aumo.platforms.networks.mintegral import (
    MINTEGRAL_API_BASE,
    MintegralAdapter,
    map_coppa_api,
    map_coppa_ui,
    sanitize_app_detail,
    strip_package_prefix,
)
from aumo.platforms.networks.pangle import PANGLE_API_BASE, PangleAdapter
from aumo.platforms.networks.unity import UNITY_API_BASE, UnityAdapter
from aumo.platforms.registry import build_default_registry


def _ctx(creds: dict[str, Any] | None = None) -> AdapterContext:
    return AdapterContext(
        account_id=1,
        credentials=creds or {},
        write_policy=WritePolicyConfig(enabled=True),
        rate_limiter=TokenBucketRateLimiter(requests_per_minute=600, min_interval_seconds=0.0),
    )


class _FakeBrowser:
    def __init__(self, result: BrowserActionResult) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    async def run_action(self, **kwargs: Any) -> BrowserActionResult:
        self.calls.append(kwargs)
        return self.result


def test_default_registry_has_3_aggregators_and_9_networks() -> None:
    reg = build_default_registry()
    assert len(reg.list_platforms()) == 12
    assert "meta" not in reg.list_platforms()
    assert "moloco" not in reg.list_platforms()


@pytest.mark.asyncio
@respx.mock
async def test_mintegral_guards() -> None:
    assert map_coppa_api(False) == 0
    assert map_coppa_ui(False) == 2
    assert strip_package_prefix("id=com.example.x") == "com.example.x"
    assert sanitize_app_detail({"app_id": "1", "security_key": "secret"})["security_key"] == "<REDACTED>"

    # No /v2 on app create.
    app_route = respx.post(f"{MINTEGRAL_API_BASE}/app/open_api_create").mock(
        return_value=httpx.Response(200, json={"code": 200, "data": {"app_id": 11, "app_key": "ak"}})
    )
    pl_route = respx.post(f"{MINTEGRAL_API_BASE}/v2/placement/open_api_create").mock(
        return_value=httpx.Response(200, json={"code": 200, "data": {"placement_id": 22, "unit_ids": [33]}})
    )
    del_order: list[str] = []
    respx.post(f"{MINTEGRAL_API_BASE}/unit/open_api_delete").mock(
        side_effect=lambda _r: (del_order.append("unit"), httpx.Response(200, json={"code": 0}))[1]
    )
    respx.post(f"{MINTEGRAL_API_BASE}/v2/placement/open_api_delete").mock(
        side_effect=lambda _r: (del_order.append("placement"), httpx.Response(200, json={"code": 0}))[1]
    )

    mtg = MintegralAdapter(_ctx({"skey": "sk", "secret": "sc"}))
    rcpt = await mtg.create_app(AppCreateRequest(package_name="id=com.example.m", app_name="M"))
    assert app_route.called
    assert rcpt.package_name == "com.example.m"

    # Quota cap guard.
    with pytest.raises(ValidationBlockedError, match="quota exhausted"):
        await mtg.create_placement(
            PlacementCreateRequest(external_app_id="11", name="n", ad_format=AdFormat.APP_OPEN),
            existing_format_count=10,
        )

    pl_rcpt = await mtg.create_placement(
        PlacementCreateRequest(
            external_app_id="11",
            name="mix",
            ad_format=AdFormat.INTERSTITIAL,
            mix_format=MixFormat.SPLASH_MIX_INTERSTITIAL,
        )
    )
    assert "mix_format=3" in pl_route.calls[0].request.content.decode()
    assert pl_rcpt.external_id == "22"
    assert pl_rcpt.external_secondary_id == "33"

    await mtg.delete_placement_cascade(placement_id="22", unit_ids=["33"])
    assert del_order == ["unit", "placement"]


@pytest.mark.asyncio
@respx.mock
async def test_unity_privacy_formats_and_archive() -> None:
    respx.post(f"{UNITY_API_BASE}/org1/applications").mock(
        return_value=httpx.Response(200, json={"gameId": "999", "id": "uuid-app"})
    )
    pl_route = respx.post(f"{UNITY_API_BASE}/org1/applications/uuid-app/placements").mock(
        return_value=httpx.Response(200, json={"placementId": "ban_1", "id": "uuid-pl"})
    )
    respx.delete(f"{UNITY_API_BASE}/org1/applications/uuid-app/placements/uuid-pl").mock(
        return_value=httpx.Response(204)
    )
    respx.get(f"{UNITY_API_BASE}/org1/applications/uuid-app/placements").mock(
        return_value=httpx.Response(200, json=[])
    )

    unity = UnityAdapter(_ctx({"key_id": "k", "secret_key": "s"}), org_id="org1")
    app = await unity.create_app(AppCreateRequest(package_name="com.example.u", app_name="U"))
    assert app.external_app_id == "999" and app.external_secondary_id == "uuid-app"

    with pytest.raises(ValidationBlockedError, match="does not support"):
        await unity.create_placement(
            PlacementCreateRequest(external_app_id="uuid-app", name="open", ad_format=AdFormat.APP_OPEN)
        )

    await unity.create_placement(
        PlacementCreateRequest(external_app_id="uuid-app", name="ban_1", ad_format=AdFormat.BANNER)
    )
    assert json.loads(pl_route.calls[0].request.content.decode())["adFormatConfigurations"]["bannerRefreshRate"] == 30

    archived = await unity.archive_placement(app_uuid="uuid-app", placement_uuid="uuid-pl")
    assert archived["status"] == "archived"


@pytest.mark.asyncio
@respx.mock
async def test_pangle_hybrid_and_50007_guard() -> None:
    assert len(PangleAdapter.filter_dedup_apps([{"status": 6, "package_name": "", "download_url": ""}, {"status": 2}])) == 1
    fake_50007 = _FakeBrowser(BrowserActionResult(ok=False, error_code="50007", data={"code": "50007"}))
    pg = PangleAdapter(_ctx(), l2_mode="browser", browser_driver=fake_50007)
    with pytest.raises(UncertainStateError):
        await pg.create_app(AppCreateRequest(package_name="com.example.p", app_name="P", category="121333"))

    # Configurable L2 API mode works when enabled.
    respx.post(f"{PANGLE_API_BASE}/union/media/open_api/code/create").mock(
        return_value=httpx.Response(200, json={"code": 0, "data": {"ad_slot_id": "slot-9"}})
    )
    pg_api = PangleAdapter(_ctx({"api_key": "k"}), l2_mode="api")
    pl = await pg_api.create_placement(
        PlacementCreateRequest(external_app_id="1", name="open", ad_format=AdFormat.APP_OPEN, render_type=3)
    )
    assert pl.external_id == "slot-9"


@pytest.mark.asyncio
@respx.mock
async def test_bigo_api_app_banned_review_and_native_fields() -> None:
    fake = _FakeBrowser(BrowserActionResult(ok=True, data={"appCode": "b1", "status": "1"}))
    bigo = BigoAdapter(_ctx({"developer_id": "d1", "token": "t1"}), browser_driver=fake)

    with pytest.raises(ValidationBlockedError, match="permanently banned"):
        await bigo.create_app(AppCreateRequest(package_name="com.example.b", app_name="B", domain="example.com"), via_api=True)

    app = await bigo.create_app(AppCreateRequest(package_name="com.example.b", app_name="B", domain="example.com"))
    assert app.status == "pending_review"

    with pytest.raises(ExternalBlockerError) as exc_info:
        await bigo.create_placement(
            PlacementCreateRequest(external_app_id="b1", name="n", ad_format=AdFormat.NATIVE),
            app_status="1",
        )
    assert exc_info.value.kind == ExternalBlockerKind.BIGO_APP_REVIEW

    slot_route = respx.post(f"{BIGO_API_BASE}/open/slot/add").mock(
        return_value=httpx.Response(200, json={"status": 0, "code": "100", "result": {"slotCode": "b1-s1"}})
    )
    pl_rcpt = await bigo.create_placement(
        PlacementCreateRequest(external_app_id="b1", name="nat", ad_format=AdFormat.NATIVE, bidding=True),
        app_status="2",
    )
    assert pl_rcpt.external_id == "b1-s1"
    sent = json.loads(slot_route.calls[0].request.content.decode())
    assert sent["adSpecification"] == [1, 2]
    assert sent["videoAutoReplay"] == 2

    # Legacy `data` envelope fallback still works cleanly.
    respx.post(f"{BIGO_API_BASE}/open/slot/add").mock(
        return_value=httpx.Response(200, json={"code": 100, "data": {"slotCode": "b1-s2"}})
    )
    pl_rcpt2 = await bigo.create_placement(
        PlacementCreateRequest(external_app_id="b1", name="int", ad_format=AdFormat.INTERSTITIAL, bidding=True),
        app_status="2",
    )
    assert pl_rcpt2.external_id == "b1-s2"

    # BIGO code=105 app-auditing error maps cleanly to BIGO_APP_REVIEW blocker.
    respx.post(f"{BIGO_API_BASE}/open/slot/add").mock(
        return_value=httpx.Response(
            200,
            json={"status": -1, "code": "105", "msg": "app auditing|app audit fail, cannot create slot"},
        )
    )
    with pytest.raises(ExternalBlockerError) as audit_exc:
        await bigo.create_placement(
            PlacementCreateRequest(external_app_id="b1", name="rw", ad_format=AdFormat.REWARDED, bidding=True),
            app_status="2",
        )
    assert audit_exc.value.kind == ExternalBlockerKind.BIGO_APP_REVIEW


@pytest.mark.asyncio
@respx.mock
async def test_liftoff_app_ads_body_category_cap_and_okta_otp() -> None:
    from aumo.platforms.networks.liftoff import LIFTOFF_AUTH_BASE

    respx.get(f"{LIFTOFF_AUTH_BASE}/v2/auth").mock(return_value=httpx.Response(200, json={"token": "jwt"}))
    respx.post(f"{LIFTOFF_API_BASE}/api/v1/applications").mock(
        return_value=httpx.Response(400, text="Missing app-ads.txt line: vungle.com, pub123, DIRECT, c123")
    )
    fake_mfa = _FakeBrowser(BrowserActionResult(ok=False, error_code="MFA_REQUIRED"))
    lo = LiftoffAdapter(_ctx({"api_key": "vk"}), browser_driver=fake_mfa)

    with pytest.raises(ExternalBlockerError) as exc_info:
        await lo.create_app(AppCreateRequest(package_name="com.example.l", app_name="L", category="Puzzle"))
    assert exc_info.value.kind == ExternalBlockerKind.LIFTOFF_APP_ADS_TXT
    assert "vungle.com, pub123, DIRECT, c123" in exc_info.value.message
    assert "liftoff.ai, pub123, DIRECT, c123" in exc_info.value.message
    assert exc_info.value.details["app_ads_required_lines"] == [
        "vungle.com, pub123, DIRECT, c123",
        "liftoff.ai, pub123, DIRECT, c123",
    ]

    # Symmetric: extracting only `liftoff.ai` also returns both complete lines.
    assert extract_app_ads_required_lines("Missing: liftoff.ai, pub999, DIRECT, tag999") == [
        "vungle.com, pub999, DIRECT, tag999",
        "liftoff.ai, pub999, DIRECT, tag999",
    ]
    assert extract_app_ads_missing_line("Missing: liftoff.ai, pub999, DIRECT, tag999") == (
        "vungle.com, pub999, DIRECT, tag999\nliftoff.ai, pub999, DIRECT, tag999"
    )

    with pytest.raises(ExternalBlockerError) as cap_exc:
        await lo.create_placement(
            PlacementCreateRequest(external_app_id="a1", name="i", ad_format=AdFormat.INTERSTITIAL),
            existing_total_placements=20,
        )
    assert cap_exc.value.kind == ExternalBlockerKind.PLATFORM_QUOTA_EXCEEDED

    with pytest.raises(ExternalBlockerError) as otp_exc:
        await lo.create_placement(
            PlacementCreateRequest(external_app_id="a1", name="open", ad_format=AdFormat.APP_OPEN)
        )
    assert otp_exc.value.kind == ExternalBlockerKind.LIFTOFF_OKTA_OTP


@pytest.mark.asyncio
@respx.mock
async def test_bidmachine_bare_token_and_cache() -> None:
    respx.post(f"{BIDMACHINE_API_BASE}/auth").mock(return_value=httpx.Response(200, json={"token": "raw-tok"}))
    list_route = respx.get(f"{BIDMACHINE_API_BASE}/publisher/sources/1001/placements").mock(
        return_value=httpx.Response(200, json=[{"id": "p1"}])
    )
    bm = BidMachineAdapter(_ctx({"username": "u", "password": "p"}), source_id="1001", max_source_uuid="00000000-0000-0000-0000-000000000001")
    await bm.list_placements()
    await bm.list_placements()
    assert len(list_route.calls) == 1
    assert list_route.calls[0].request.headers["Authorization"] == "raw-tok"

    with pytest.raises(ValidationBlockedError):
        await bm.create_placement(
            PlacementCreateRequest(external_app_id="", name="o", ad_format=AdFormat.APP_OPEN)
        )


@pytest.mark.asyncio
async def test_kwai_minimal_body_and_format_guard() -> None:
    fake = _FakeBrowser(BrowserActionResult(ok=True, data={"posId": "kw-1"}))
    kwai = KwaiAdapter(_ctx(), publisher_id="pub-kw", browser_driver=fake)
    pl = await kwai.create_placement(
        PlacementCreateRequest(external_app_id="kapp", name="int1", ad_format=AdFormat.INTERSTITIAL)
    )
    assert pl.external_id == "kw-1"
    assert "accessType" not in fake.calls[0]["params"]
    assert pl.extra["publisher_id"] == "pub-kw"

    with pytest.raises(ValidationBlockedError):
        await kwai.create_placement(
            PlacementCreateRequest(external_app_id="kapp", name="nat", ad_format=AdFormat.NATIVE)
        )


@pytest.mark.asyncio
@respx.mock
async def test_dt_exchange_category_native_put_and_quota_breaker() -> None:
    respx.post(f"{DT_API_BASE}/api/v2/management/auth").mock(
        return_value=httpx.Response(200, json={"accessToken": "dt-tok"})
    )
    put_route = respx.put(f"{DT_API_BASE}/api/management/v1/placement").mock(
        return_value=httpx.Response(200, json={"placementId": "dt-p1"})
    )
    dt = DtExchangeAdapter(_ctx({"client_id": "c", "client_secret": "s"}), publisher_id="100")

    with pytest.raises(ValidationBlockedError, match="category1"):
        await dt.create_app(AppCreateRequest(package_name="com.example.d", app_name="D", category="Games"))
    with pytest.raises(ValidationBlockedError, match="Native"):
        await dt.create_placement(
            PlacementCreateRequest(external_app_id="200", name="nat", ad_format=AdFormat.NATIVE)
        )

    await dt.update_placement(placement_id="dt-p1", floor_usd=15.0)
    assert put_route.called

    # Daily quota circuit breaker.
    respx.post(f"{DT_API_BASE}/api/management/v1/app").mock(
        return_value=httpx.Response(400, text="daily api request limit exceeded")
    )
    with pytest.raises(ExternalBlockerError) as q_exc:
        await dt.create_app(AppCreateRequest(package_name="com.example.d", app_name="D", category="Puzzle"))
    assert q_exc.value.kind == ExternalBlockerKind.PLATFORM_QUOTA_EXCEEDED


def test_admob_source_operator_reported_validation() -> None:
    src = AdMobSourceAdapter(_ctx(), publisher_id="pub-0000000000000000")
    ok = src.accept_operator_reported_units(
        app_id="ca-app-pub-0000000000000000~1111111111",
        role_to_unit_id={"int_old": "ca-app-pub-0000000000000000/2222222222"},
    )
    assert "int_old" in ok
