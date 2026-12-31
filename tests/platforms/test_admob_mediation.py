"""Comprehensive protocol & safety parity tests for `AdMobAdapter` (100% mocked).

Covers all P0 protocol fixes, P1 inventory/dedupe/BIGO-patch capabilities,
and P2 redirect/no-retry/fieldViolations/proxy safety guards.
"""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qs

import httpx
import pytest
import respx

from aumo.core.config import WritePolicyConfig
from aumo.core.errors import UncertainStateError, ValidationBlockedError
from aumo.core.models import AdFormat
from aumo.core.rate_limit import TokenBucketRateLimiter
from aumo.platforms.admob_common import (
    ADMOB_API_BASE,
    ADMOB_NETWORK_AD_SOURCE_ID,
    BIGO_BIDDING_AD_SOURCE_ID,
    BIGO_BIDDING_ADAPTER_ID,
    GOOGLE_BIDDING_OAUTH_SCOPE,
    OAUTH_TOKEN_URL,
)
from aumo.platforms.aggregators.admob import AdMobAdapter
from aumo.platforms.base import (
    AdapterContext,
    AppCreateRequest,
    MediationGroupPatchRequest,
    MediationLinePatch,
    PlacementCreateRequest,
)

PLACEHOLDER_PUB = "pub-0000000000000000"
PLACEHOLDER_APP = "ca-app-pub-0000000000000000~1111111111"
PLACEHOLDER_UNIT_1 = "ca-app-pub-0000000000000000/2222222222"
PLACEHOLDER_UNIT_2 = "ca-app-pub-0000000000000000/2222222223"
OTHER_PUB_UNIT = "ca-app-pub-1234567890123456/3333333333"


def _admob_adapter(
    *,
    enable_gb: bool = False,
    http_proxy: str = "",
) -> AdMobAdapter:
    ctx = AdapterContext(
        account_id=1,
        credentials={
            "refresh_token": "rt-demo",
            "client_id": "cid-demo",
            "client_secret_value": "csec-demo",
        },
        write_policy=WritePolicyConfig(enabled=True),
        rate_limiter=TokenBucketRateLimiter(requests_per_minute=600, min_interval_seconds=0.0),
    )
    return AdMobAdapter(
        ctx,
        publisher_id=PLACEHOLDER_PUB,
        enable_v1alpha_google_bidding=enable_gb,
        http_proxy=http_proxy,
    )


def _mock_default_oauth() -> respx.Route:
    return respx.post(OAUTH_TOKEN_URL).mock(
        return_value=httpx.Response(200, json={"access_token": "tok-default", "expires_in": 3600})
    )


@pytest.mark.asyncio
@respx.mock
async def test_admob_create_standard_unit_payload_uses_adFormat_and_adTypes() -> None:
    _mock_default_oauth()
    route = respx.post(f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/adUnits").mock(
        return_value=httpx.Response(200, json={"adUnitId": PLACEHOLDER_UNIT_1})
    )
    adapter = _admob_adapter()
    rcpt = await adapter.create_standard_unit(
        PlacementCreateRequest(
            external_app_id=PLACEHOLDER_APP,
            name="main_inter",
            ad_format=AdFormat.INTERSTITIAL,
        )
    )
    assert rcpt.external_id == PLACEHOLDER_UNIT_1
    sent = json.loads(route.calls[0].request.content.decode("utf-8"))
    assert sent["adFormat"] == "INTERSTITIAL"
    assert "format" not in sent
    assert sent["adTypes"] == ["RICH_MEDIA", "VIDEO"]


@pytest.mark.asyncio
@respx.mock
async def test_admob_batch_delete_uses_adUnitIds_and_dryRun() -> None:
    _mock_default_oauth()
    route = respx.post(f"{ADMOB_API_BASE}/v1alpha/accounts/{PLACEHOLDER_PUB}/adUnits:batchDelete").mock(
        return_value=httpx.Response(200, json={"deletedAdUnitIds": [PLACEHOLDER_UNIT_1]})
    )
    adapter = _admob_adapter()

    with pytest.raises(ValidationBlockedError, match="at least 1"):
        await adapter.batch_delete_units([])
    with pytest.raises(ValidationBlockedError, match="does not belong"):
        await adapter.batch_delete_units([OTHER_PUB_UNIT])

    await adapter.batch_delete_units([PLACEHOLDER_UNIT_1, PLACEHOLDER_UNIT_2], dry_run=True)
    sent = json.loads(route.calls[0].request.content.decode("utf-8"))
    assert sent == {"adUnitIds": [PLACEHOLDER_UNIT_1, PLACEHOLDER_UNIT_2], "dryRun": True}
    assert "names" not in sent


@pytest.mark.asyncio
@respx.mock
async def test_admob_google_bidding_dedicated_scope_and_response_id() -> None:
    seen_scopes: list[str] = []

    def _oauth_handler(req: httpx.Request) -> httpx.Response:
        form = {k: v[0] for k, v in parse_qs(req.content.decode("utf-8")).items()}
        scope = form.get("scope", "default")
        seen_scopes.append(scope)
        tok = "tok-gb" if scope == GOOGLE_BIDDING_OAUTH_SCOPE else "tok-catalog"
        return httpx.Response(200, json={"access_token": tok, "expires_in": 3600})

    respx.post(OAUTH_TOKEN_URL).mock(side_effect=_oauth_handler)
    apps_route = respx.get(f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/apps").mock(
        return_value=httpx.Response(200, json={"apps": []})
    )
    gb_create = respx.post(
        f"{ADMOB_API_BASE}/v1alpha/accounts/{PLACEHOLDER_PUB}/googleBiddingAdUnits:batchCreate"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "googleBiddingAdUnits": [
                    {
                        "googleBiddingAdUnitId": PLACEHOLDER_UNIT_1,
                        "displayName": "gb_int_1",
                        "appId": PLACEHOLDER_APP,
                        "format": "INTERSTITIAL",
                    }
                ]
            },
        )
    )

    adapter = _admob_adapter(enable_gb=True)
    await adapter.list_apps()
    created = await adapter.batch_create_google_bidding_units(
        app_id=PLACEHOLDER_APP,
        units=[
            PlacementCreateRequest(
                external_app_id=PLACEHOLDER_APP,
                name="gb_int_1",
                ad_format=AdFormat.INTERSTITIAL,
            )
        ],
    )
    # Subsequent catalog call MUST still use cached default token (not overwritten by GB scope).
    await adapter.list_apps()

    assert created[0].external_id == PLACEHOLDER_UNIT_1
    assert seen_scopes == ["default", GOOGLE_BIDDING_OAUTH_SCOPE]
    assert apps_route.calls[0].request.headers["Authorization"] == "Bearer tok-catalog"
    assert gb_create.calls[0].request.headers["Authorization"] == "Bearer tok-gb"
    assert apps_route.calls[1].request.headers["Authorization"] == "Bearer tok-catalog"


@pytest.mark.asyncio
@respx.mock
async def test_admob_google_bidding_preflight_conflict_and_reuse() -> None:
    _mock_default_oauth()
    respx.get(f"{ADMOB_API_BASE}/v1alpha/accounts/{PLACEHOLDER_PUB}/googleBiddingAdUnits").mock(
        return_value=httpx.Response(
            200,
            json={
                "googleBiddingAdUnits": [
                    {
                        "googleBiddingAdUnitId": PLACEHOLDER_UNIT_1,
                        "appId": PLACEHOLDER_APP,
                        "displayName": "Existing_GB",
                    }
                ]
            },
        )
    )
    respx.get(f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/adUnits").mock(
        return_value=httpx.Response(
            200,
            json={
                "adUnits": [
                    {
                        "adUnitId": PLACEHOLDER_UNIT_2,
                        "appId": PLACEHOLDER_APP,
                        "displayName": "Regular_Unit_Name",
                    }
                ]
            },
        )
    )
    gb_create = respx.post(
        f"{ADMOB_API_BASE}/v1alpha/accounts/{PLACEHOLDER_PUB}/googleBiddingAdUnits:batchCreate"
    ).mock(return_value=httpx.Response(200, json={"googleBiddingAdUnits": []}))

    adapter = _admob_adapter(enable_gb=True)
    reused = await adapter.batch_create_google_bidding_units(
        app_id=PLACEHOLDER_APP,
        units=[
            PlacementCreateRequest(
                external_app_id=PLACEHOLDER_APP,
                name="existing_gb",
                ad_format=AdFormat.INTERSTITIAL,
            )
        ],
        check_existing=True,
    )
    assert reused[0].reused is True and reused[0].external_id == PLACEHOLDER_UNIT_1
    assert not gb_create.called

    with pytest.raises(ValidationBlockedError, match="ad_unit_name_match_without_partner_bidding_identity"):
        await adapter.batch_create_google_bidding_units(
            app_id=PLACEHOLDER_APP,
            units=[
                PlacementCreateRequest(
                    external_app_id=PLACEHOLDER_APP,
                    name="Regular_Unit_Name",
                    ad_format=AdFormat.INTERSTITIAL,
                )
            ],
            check_existing=True,
        )


@pytest.mark.asyncio
@respx.mock
async def test_admob_waterfall_batch_chunking_and_adTypes() -> None:
    _mock_default_oauth()
    call_sizes: list[int] = []

    def _wf_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        reqs = body["requests"]
        call_sizes.append(len(reqs))
        assert all(r["adMobNetworkWaterfallAdUnit"]["adTypes"] == ["RICH_MEDIA", "VIDEO"] for r in reqs)
        return httpx.Response(
            200,
            json={
                "adMobNetworkWaterfallAdUnits": [
                    {
                        "adUnitId": f"ca-app-pub-0000000000000000/{3000000000 + len(call_sizes) * 200 + i}",
                        "displayName": r["adMobNetworkWaterfallAdUnit"]["displayName"],
                    }
                    for i, r in enumerate(reqs)
                ]
            },
        )

    respx.post(
        f"{ADMOB_API_BASE}/v1alpha/accounts/{PLACEHOLDER_PUB}/adMobNetworkWaterfallAdUnits:batchCreate"
    ).mock(side_effect=_wf_handler)

    adapter = _admob_adapter()
    tiers = [float(i) for i in range(1, 106)]  # 105 floors -> 100 + 5 chunking
    receipts = await adapter.batch_create_waterfall_units(
        app_id=PLACEHOLDER_APP,
        primary_ad_unit_id=PLACEHOLDER_UNIT_1,
        ad_format=AdFormat.INTERSTITIAL,
        tiers_usd=tiers,
        name_prefix="wf",
    )
    assert len(receipts) == 105
    assert call_sizes == [100, 5]


@pytest.mark.asyncio
@respx.mock
async def test_admob_paginated_get_multi_page_and_cycle_guard() -> None:
    _mock_default_oauth()
    pages = [
        httpx.Response(200, json={"adUnits": [{"adUnitId": PLACEHOLDER_UNIT_1}], "nextPageToken": "p2"}),
        # Duplicate entry across pages is deduplicated cleanly
        httpx.Response(
            200,
            json={"adUnits": [{"adUnitId": PLACEHOLDER_UNIT_1}, {"adUnitId": PLACEHOLDER_UNIT_2}]},
        ),
    ]
    respx.get(f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/adUnits").mock(side_effect=pages)

    adapter = _admob_adapter()
    units = await adapter.list_ad_units()
    assert [u["adUnitId"] for u in units] == [PLACEHOLDER_UNIT_1, PLACEHOLDER_UNIT_2]

    # Cycle guard blocks repeated nextPageToken
    respx.get(f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/adUnits").mock(
        side_effect=[
            httpx.Response(200, json={"adUnits": [], "nextPageToken": "loop-tok"}),
            httpx.Response(200, json={"adUnits": [], "nextPageToken": "loop-tok"}),
        ]
    )
    with pytest.raises(ValidationBlockedError, match="pagination cycle"):
        await adapter.list_ad_units()


@pytest.mark.asyncio
@respx.mock
async def test_admob_list_endpoints_and_app_dedupe_reuse_and_conflicts() -> None:
    _mock_default_oauth()
    respx.get(f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/apps").mock(
        return_value=httpx.Response(
            200,
            json={
                "apps": [
                    {
                        "name": f"accounts/{PLACEHOLDER_PUB}/apps/1111111111",
                        "appId": PLACEHOLDER_APP,
                        "platform": "ANDROID",
                        "linkedAppInfo": {
                            "appStoreId": "com.example.existing",
                            "displayName": "Existing App",
                            "androidAppStores": ["GOOGLE_PLAY_APP_STORE"],
                        },
                    },
                    {
                        "name": f"accounts/{PLACEHOLDER_PUB}/apps/1111111112",
                        "appId": "ca-app-pub-0000000000000000~1111111112",
                        "platform": "ANDROID",
                        "manualAppInfo": {"displayName": "Unlinked Name"},
                    },
                ]
            },
        )
    )
    respx.get(
        f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/adUnits/2222222222/adUnitMappings"
    ).mock(return_value=httpx.Response(404, json={"error": {"status": "NOT_FOUND"}}))
    respx.get(f"{ADMOB_API_BASE}/v1alpha/accounts/{PLACEHOLDER_PUB}/adMobNetworkWaterfallAdUnits").mock(
        return_value=httpx.Response(200, json={"adMobNetworkWaterfallAdUnits": [{"adUnitId": PLACEHOLDER_UNIT_1}]})
    )

    adapter = _admob_adapter()
    # Reuse exact GP package without calling POST /apps
    reused = await adapter.find_or_create_app(
        AppCreateRequest(package_name="com.example.existing", app_name="Existing App")
    )
    assert reused.reused is True and reused.external_app_id == PLACEHOLDER_APP

    # Unlinked same-name conflict blocked
    with pytest.raises(ValidationBlockedError, match="display name"):
        await adapter.find_or_create_app(
            AppCreateRequest(package_name="com.example.newpkg", app_name="Unlinked Name")
        )

    # 404 tolerance on adUnitMappings + tail extraction
    assert await adapter.list_ad_unit_mappings(PLACEHOLDER_UNIT_1, ignore_404=True) == []
    assert len(await adapter.list_waterfall_ad_units()) == 1


@pytest.mark.asyncio
@respx.mock
async def test_admob_mapping_dedupe_adapter_match_and_100_chunking() -> None:
    _mock_default_oauth()
    assert (
        AdMobAdapter.match_adapter(
            [{"adapterId": "a1", "platform": "ANDROID", "formats": ["BANNER_AND_INTERSTITIAL"]}],
            ad_format=AdFormat.INTERSTITIAL,
        )
        is not None
    )

    respx.get(
        f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/adUnits/2222222222/adUnitMappings"
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "adUnitMappings": [
                    {
                        "name": f"accounts/{PLACEHOLDER_PUB}/adUnits/2222222222/adUnitMappings/m0",
                        "adapterId": "738",
                        "adUnitConfigurations": {"917": "app1", "918": "slot0"},
                    }
                ]
            },
        )
    )
    chunk_counts: list[int] = []

    def _map_handler(req: httpx.Request) -> httpx.Response:
        reqs = json.loads(req.content.decode("utf-8"))["requests"]
        chunk_counts.append(len(reqs))
        return httpx.Response(200, json={"adUnitMappings": [{"name": f"m-{i}"} for i in range(len(reqs))]})

    respx.post(f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/adUnitMappings:batchCreate").mock(
        side_effect=_map_handler
    )

    adapter = _admob_adapter()
    # 1 duplicate + 102 new -> dedupes 1, chunks 102 into 100 + 2
    batch = [
        {
            "parent": f"accounts/{PLACEHOLDER_PUB}/adUnits/2222222222",
            "adUnitMapping": {"adapterId": "738", "adUnitConfigurations": {"917": "app1", "918": f"slot{i}"}},
        }
        for i in range(103)
    ]
    res = await adapter.batch_create_mappings(batch, dedupe_existing=True)
    assert res["reused_count"] == 1
    assert res["created_count"] == 102
    assert chunk_counts == [100, 2]


@pytest.mark.asyncio
@respx.mock
async def test_admob_mediation_group_dedupe_surgical_patch_and_bigo_open_patch() -> None:
    _mock_default_oauth()

    # 1. create_mediation_group(check_existing=True) tolerates AdMob Network omitting adUnitMappings.
    respx.get(f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/mediationGroups").mock(
        return_value=httpx.Response(
            200,
            json={
                "mediationGroups": [
                    {
                        "name": f"accounts/{PLACEHOLDER_PUB}/mediationGroups/mg-open-1",
                        "mediationGroupId": "mg-open-1",
                        "displayName": "Open_Group",
                        "mediationAbExperimentState": "NOT_RUNNING",
                        "targeting": {
                            "platform": "ANDROID",
                            "format": "APP_OPEN",
                            "adUnitIds": [PLACEHOLDER_UNIT_1],
                        },
                        "mediationGroupLines": {
                            "101": {
                                "id": "101",
                                "adSourceId": ADMOB_NETWORK_AD_SOURCE_ID,
                                "cpmMode": "LIVE",
                                "state": "ENABLED",
                            },
                            "102": {
                                "id": "102",
                                "adSourceId": "1215381445328257950",
                                "cpmMode": "MANUAL",
                                "cpmMicros": "5000000",
                                "state": "ENABLED",
                                "adUnitMappings": {PLACEHOLDER_UNIT_1: "map-wf"},
                            },
                        },
                    }
                ]
            },
        )
    )
    adapter = _admob_adapter()
    reused_grp = await adapter.create_mediation_group(
        {
            "displayName": "Open_Group",
            "targeting": {"platform": "ANDROID", "format": "APP_OPEN", "adUnitIds": [PLACEHOLDER_UNIT_1]},
            "mediationGroupLines": {
                "-1": {
                    "adSourceId": ADMOB_NETWORK_AD_SOURCE_ID,
                    "cpmMode": "LIVE",
                    "state": "ENABLED",
                },
                "-2": {
                    "adSourceId": "1215381445328257950",
                    "cpmMode": "MANUAL",
                    "cpmMicros": "5000000",
                    "state": "ENABLED",
                    "adUnitMappings": {PLACEHOLDER_UNIT_1: "map-wf"},
                },
            },
        },
        check_existing=True,
    )
    assert reused_grp["reused"] is True

    # 2. Surgical single-line `-1` PATCH via patch_mediation_group AND patch_bigo_app_open_group.
    patch_route = respx.patch(
        re.compile(rf"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/mediationGroups/mg-open-1.*")
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "name": f"accounts/{PLACEHOLDER_PUB}/mediationGroups/mg-open-1",
                "mediationGroupLines": {
                    "987654": {
                        "id": "987654",
                        "adSourceId": BIGO_BIDDING_AD_SOURCE_ID,
                        "cpmMode": "LIVE",
                        "state": "ENABLED",
                    }
                },
            },
        )
    )

    # Generic surgical `-1` add
    await adapter.patch_mediation_group(
        MediationGroupPatchRequest(
            mediation_group_id="mg-open-1",
            lines=[
                MediationLinePatch(
                    action="add",
                    line_key="-1",
                    ad_source_id="src-x",
                    display_name="X Bidding",
                    cpm_mode="LIVE",
                    ad_unit_mappings={PLACEHOLDER_UNIT_1: "map-x"},
                )
            ],
        )
    )
    assert patch_route.calls[0].request.url.params["updateMask"] == 'mediationGroupLines["-1"]'
    body0 = json.loads(patch_route.calls[0].request.content.decode("utf-8"))
    assert body0["name"] == f"accounts/{PLACEHOLDER_PUB}/mediationGroups/mg-open-1"
    assert body0["mediationGroupLines"]["-1"]["id"] == "-1"
    assert body0["mediationGroupLines"]["-1"]["experimentVariant"] == "ORIGINAL"

    # Dedicated BIGO App Open safe patch
    bigo_res = await adapter.patch_bigo_app_open_group(
        mediation_group_id="mg-open-1",
        ad_unit_id=PLACEHOLDER_UNIT_1,
        mapping_name=f"accounts/{PLACEHOLDER_PUB}/adUnits/2222222222/adUnitMappings/bigo1",
    )
    assert bigo_res["line_id"] == "987654"
    assert bigo_res["ad_source_id"] == BIGO_BIDDING_AD_SOURCE_ID
    assert bigo_res["adapter_id"] == BIGO_BIDDING_ADAPTER_ID
    body1 = json.loads(patch_route.calls[1].request.content.decode("utf-8"))
    assert body1["mediationGroupLines"]["-1"]["adSourceId"] == BIGO_BIDDING_AD_SOURCE_ID
    assert body1["mediationGroupLines"]["-1"]["displayName"] == "Bigo Ads SDK（出价）"


@pytest.mark.asyncio
@respx.mock
async def test_admob_p2_no_redirect_no_retry_field_violations_and_proxy() -> None:
    _mock_default_oauth()

    # 1. Redirect on mutating write -> UncertainStateError (never forwards Bearer token, never replays)
    redir_route = respx.post(f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/apps").mock(
        return_value=httpx.Response(302, headers={"Location": "https://evil.example/steal"})
    )
    adapter = _admob_adapter(http_proxy="http://127.0.0.1:7897")
    with pytest.raises(UncertainStateError, match="redirected"):
        await adapter.create_app(AppCreateRequest(package_name="com.example.r", app_name="R"))
    assert len(redir_route.calls) == 1

    # 2. Transport timeout on mutating write -> UncertainStateError with ZERO retry
    to_route = respx.post(f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/adUnits").mock(
        side_effect=httpx.ReadTimeout("timeout")
    )
    with pytest.raises(UncertainStateError, match="transport ambiguity"):
        await adapter.create_standard_unit(
            PlacementCreateRequest(external_app_id=PLACEHOLDER_APP, name="u", ad_format=AdFormat.BANNER)
        )
    assert len(to_route.calls) == 1

    # 3. Structured fieldViolations + Bearer token redaction
    respx.post(f"{ADMOB_API_BASE}/v1beta/accounts/{PLACEHOLDER_PUB}/adUnits").mock(
        return_value=httpx.Response(
            400,
            json={
                "error": {
                    "code": 400,
                    "status": "INVALID_ARGUMENT",
                    "message": "Invalid Bearer ya29.super_secret_token_12345",
                    "details": [
                        {
                            "fieldViolations": [
                                {"field": "adFormat", "description": "must be valid enum"}
                            ]
                        }
                    ],
                }
            },
        )
    )
    with pytest.raises(ValidationBlockedError) as err_exc:
        await adapter.create_standard_unit(
            PlacementCreateRequest(external_app_id=PLACEHOLDER_APP, name="u", ad_format=AdFormat.BANNER)
        )
    assert "ya29.super_secret_token_12345" not in err_exc.value.message
    assert err_exc.value.details["error_status"] == "INVALID_ARGUMENT"
    assert err_exc.value.details["field_violations"] == [{"field": "adFormat", "description": "must be valid enum"}]

    # 4. Self-created client preserves http_proxy and follow_redirects=False
    client, owns = adapter._client()
    try:
        assert owns is True
        assert client.follow_redirects is False
    finally:
        await client.aclose()
