"""Contract tests for TopOn, AdMob, and MAX aggregator adapters (100% mocked)."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
import pytest
import respx

from aumo.core.config import WritePolicyConfig
from aumo.core.errors import ExternalBlockerError, ExternalBlockerKind, ValidationBlockedError
from aumo.core.models import AdFormat, MixFormat
from aumo.core.rate_limit import TokenBucketRateLimiter
from aumo.platforms.aggregators.admob import AdMobAdapter
from aumo.platforms.aggregators.max import (
    MAX_API_BASE,
    MAX_WAVE_ROLE_ORDER,
    MaxAdapter,
    format_max_delivery_blocks,
    format_max_units_copyable_block,
    validate_max_path_allowed,
)
from aumo.platforms.aggregators.topon import (
    TOPON_OPEN_API_BASE,
    TopOnAdapter,
    build_topon_auth_content,
)
from aumo.platforms.base import (
    AdapterContext,
    AppCreateRequest,
    AppUpdateRequest,
    MaxBidFloorSpec,
    MaxNetworkBindingSpec,
    MediationGroupPatchRequest,
    MediationLinePatch,
    PlacementCreateRequest,
    SourceSpec,
)

PLACEHOLDER_PUB = "pub-0000000000000000"
PLACEHOLDER_APP = "ca-app-pub-0000000000000000~1111111111"
PLACEHOLDER_UNIT = "ca-app-pub-0000000000000000/2222222222"


def _ctx(creds: dict[str, Any] | None = None, *, write: bool = True) -> AdapterContext:
    return AdapterContext(
        account_id=1,
        credentials=creds or {},
        write_policy=WritePolicyConfig(enabled=write),
        rate_limiter=TokenBucketRateLimiter(requests_per_minute=600, min_interval_seconds=0.0),
    )


# ---------------- TopOn ----------------


@pytest.mark.asyncio
@respx.mock
async def test_topon_list_apps_607_and_full_put_passthrough() -> None:
    respx.post(f"{TOPON_OPEN_API_BASE}/v1/apps").mock(
        return_value=httpx.Response(200, json={"code": 607, "msg": "empty"})
    )
    put_route = respx.put(f"{TOPON_OPEN_API_BASE}/v3/apps").mock(
        return_value=httpx.Response(200, json={"code": 0, "data": {}})
    )
    adapter = TopOnAdapter(_ctx({"publisher_key": "pk-test"}))
    assert await adapter.list_apps() == []

    await adapter.update_app(
        AppUpdateRequest(external_app_id="h123", icon_url="https://lh3.googleusercontent.com/icon"),
        current_app={"app_id": "h123", "platform": 1, "package_name": "com.example.a", "wx_app_openid": "keep-me"},
    )
    sent = json.loads(put_route.calls[0].request.content.decode())
    assert "platform" not in sent
    assert sent["wx_app_openid"] == "keep-me"
    assert sent["icon_url"] == "https://lh3.googleusercontent.com/icon"


@pytest.mark.asyncio
@respx.mock
async def test_topon_guards_sub_dime_setup_sw_adx_and_non_json() -> None:
    adapter = TopOnAdapter(_ctx({"publisher_key": "pk-test"}))

    # Non-JSON Chinese error must raise ValidationBlockedError (never silently pass).
    respx.post(f"{TOPON_OPEN_API_BASE}/v1/deal_placement").mock(
        return_value=httpx.Response(200, text="请求参数错误")
    )
    with pytest.raises(ValidationBlockedError, match="non-JSON"):
        await adapter.create_placement(
            PlacementCreateRequest(external_app_id="h1", name="google_int（N）", ad_format=AdFormat.INTERSTITIAL)
        )

    # Sub-dime waterfall floor rejected.
    with pytest.raises(ValidationBlockedError, match="forbidden"):
        adapter.validate_source_batch(
            [
                SourceSpec(
                    placement_id="p1",
                    nw_firm_id=6,
                    unit_name="mtg_01",
                    header_bidding_switch=1,
                    setup_sw=1,
                    floor_usd=0.01,
                    remote_unit={"unit_id": "u1"},
                )
            ]
        )

    # Disabled setup_sw=2 rejected.
    with pytest.raises(ValidationBlockedError, match="setup_sw=1"):
        adapter.validate_source_batch(
            [SourceSpec(placement_id="p1", nw_firm_id=6, unit_name="mtg_off", setup_sw=2)]
        )

    # ADX(66) stripped & mix_format preserved.
    filtered = adapter.filter_managed_sources(
        [{"nw_firm_id": 66, "unit_id": "adx"}, {"nw_firm_id": 91}, {"nw_firm_id": 6, "unit_id": "ok"}]
    )
    assert [s["nw_firm_id"] for s in filtered] == [6]

    # Binding builder validates exact required fields.
    assert build_topon_auth_content(12, {"game_id": "123", "application_id": "uuid"}) == {
        "game_id": "123",
        "application_id": "uuid",
    }
    assert build_topon_auth_content(6, {"appid": "a", "appkey": "k"}) == {"appid": "a", "appkey": "k"}

    # Native mix_format valid ladder passes.
    adapter.validate_source_batch(
        [
            SourceSpec(
                placement_id="p1",
                nw_firm_id=6,
                unit_name="mtg_wf_hi",
                header_bidding_switch=1,
                floor_usd=50.0,
                mix_format=MixFormat.SPLASH_MIX_INTERSTITIAL,
                remote_unit={"unit_id": "u10"},
            ),
            SourceSpec(
                placement_id="p1",
                nw_firm_id=6,
                unit_name="mtg_wf_fb",
                header_bidding_switch=1,
                floor_usd=0.0,
                mix_format=MixFormat.SPLASH_MIX_INTERSTITIAL,
                remote_unit={"unit_id": "u11"},
            ),
        ]
    )


# ---------------- AdMob ----------------


@pytest.mark.asyncio
@respx.mock
async def test_admob_no_browser_waterfall_toggle_and_general_patch() -> None:
    respx.post("https://oauth2.googleapis.com/token").mock(
        return_value=httpx.Response(200, json={"access_token": "tok-1", "expires_in": 3600})
    )
    respx.post(f"https://admob.googleapis.com/v1beta/accounts/{PLACEHOLDER_PUB}/apps").mock(
        return_value=httpx.Response(200, json={"appId": PLACEHOLDER_APP, "appApprovalState": "IN_REVIEW"})
    )
    respx.get(f"https://admob.googleapis.com/v1beta/accounts/{PLACEHOLDER_PUB}/mediationGroups").mock(
        return_value=httpx.Response(
            200,
            json={
                "mediationGroups": [
                    {
                        "name": f"accounts/{PLACEHOLDER_PUB}/mediationGroups/g1",
                        "mediationGroupId": "g1",
                        "mediationGroupLines": {
                            "keep_line": {"adSourceId": "s1", "state": "ENABLED", "cpmMode": "LIVE"},
                            "old_line": {"adSourceId": "s2", "state": "ENABLED", "cpmMode": "MANUAL", "cpmMicros": "1000000"},
                        },
                    }
                ]
            },
        )
    )
    patch_route = respx.patch(
        re.compile(rf"https://admob\.googleapis\.com/v1beta/accounts/{PLACEHOLDER_PUB}/mediationGroups/g1.*")
    ).mock(return_value=httpx.Response(200, json={"name": "g1"}))

    adapter = AdMobAdapter(
        _ctx({"refresh_token": "rt", "client_id": "cid", "client_secret_value": "sec"}),
        publisher_id=PLACEHOLDER_PUB,
        enable_v1alpha_google_bidding=False,
    )
    rcpt = await adapter.create_app(AppCreateRequest(package_name="com.example.a", app_name="Example"))
    assert rcpt.external_app_id == PLACEHOLDER_APP

    # Standard unit rejects floor.
    with pytest.raises(ValidationBlockedError, match="minimum eCPM"):
        await adapter.create_standard_unit(
            PlacementCreateRequest(
                external_app_id=PLACEHOLDER_APP,
                name="main",
                ad_format=AdFormat.INTERSTITIAL,
                floor_usd=10.0,
            )
        )

    # Descending waterfall rejected.
    with pytest.raises(ValidationBlockedError, match="ascending"):
        await adapter.batch_create_waterfall_units(
            app_id=PLACEHOLDER_APP,
            primary_ad_unit_id=PLACEHOLDER_UNIT,
            ad_format=AdFormat.INTERSTITIAL,
            tiers_usd=[500.0, 60.0],
            name_prefix="wf",
        )

    # v1alpha Google Bidding off -> scoped manual blocker.
    with pytest.raises(ExternalBlockerError) as exc_info:
        await adapter.batch_create_google_bidding_units(
            app_id=PLACEHOLDER_APP,
            units=[
                PlacementCreateRequest(
                    external_app_id=PLACEHOLDER_APP, name="b1", ad_format=AdFormat.INTERSTITIAL
                )
            ],
        )
    assert exc_info.value.kind == ExternalBlockerKind.ADMOB_MANUAL_UNITS

    # General PATCH preserves untouched line, reprices existing, adds new.
    await adapter.patch_mediation_group(
        MediationGroupPatchRequest(
            mediation_group_id="g1",
            lines=[
                MediationLinePatch(action="reprice", line_key="old_line", cpm_usd=25.5),
                MediationLinePatch(action="add", line_key="bigo_line", ad_source_id="s9", cpm_mode="LIVE"),
            ],
        )
    )
    patched_body = json.loads(patch_route.calls[0].request.content.decode())
    assert "keep_line" in patched_body["mediationGroupLines"]
    assert patched_body["mediationGroupLines"]["old_line"]["cpmMicros"] == "25500000"
    assert patched_body["mediationGroupLines"]["bigo_line"]["adSourceId"] == "s9"


# ---------------- MAX ----------------


@pytest.mark.asyncio
@respx.mock
async def test_max_api_auto_waves_allowlist_and_merge_with_fallback() -> None:
    # Explicit allowlist permits POST /mediation/v1/ad_unit/{id}.
    validate_max_path_allowed("POST", "/mediation/v1/ad_unit/u-123")
    with pytest.raises(ValidationBlockedError):
        validate_max_path_allowed("DELETE", "/mediation/v1/ad_unit/u-123")

    units_state: dict[str, dict[str, Any]] = {}
    counter = 0

    def list_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=list(units_state.values()))

    def create_handler(req: httpx.Request) -> httpx.Response:
        nonlocal counter
        body = json.loads(req.content.decode())
        # Enforce MAX single-active-per-format constraint!
        for u in units_state.values():
            if (
                u["package_name"] == body["package_name"]
                and u["ad_format"] == body["ad_format"]
                and not u["disabled"]
            ):
                return httpx.Response(400, json={"error": "duplicate"})
        counter += 1
        uid = f"u{counter}"
        obj = {**body, "id": uid, "disabled": False, "ad_network_settings": []}
        units_state[uid] = obj
        return httpx.Response(200, json=obj)

    def unit_get_handler(req: httpx.Request) -> httpx.Response:
        uid = req.url.path.rsplit("/", 1)[-1]
        return httpx.Response(200, json=units_state[uid])

    def unit_post_handler(req: httpx.Request) -> httpx.Response:
        uid = req.url.path.rsplit("/", 1)[-1]
        body = json.loads(req.content.decode())
        units_state[uid] = {**units_state[uid], **body}
        return httpx.Response(200, json=units_state[uid])

    respx.get(f"{MAX_API_BASE}/mediation/v1/ad_units").mock(side_effect=list_handler)
    respx.post(f"{MAX_API_BASE}/mediation/v1/ad_unit").mock(side_effect=create_handler)
    respx.get(re.compile(rf"{MAX_API_BASE}/mediation/v1/ad_unit/[^/]+$")).mock(side_effect=unit_get_handler)
    respx.post(re.compile(rf"{MAX_API_BASE}/mediation/v1/ad_unit/[^/]+$")).mock(side_effect=unit_post_handler)

    adapter = MaxAdapter(_ctx({"api_key": "max-key"}), backoff_seconds=(0.01,))
    created, toggled = await adapter.create_units_with_api_auto(
        package_name="com.example.game",
        units=[
            PlacementCreateRequest(external_app_id="", package_name="com.example.game", name="int_old", ad_format=AdFormat.INTERSTITIAL),
            PlacementCreateRequest(external_app_id="", package_name="com.example.game", name="int_new", ad_format=AdFormat.INTERSTITIAL),
            PlacementCreateRequest(external_app_id="", package_name="com.example.game", name="native", ad_format=AdFormat.NATIVE),
        ],
    )
    assert len(created) == 3
    assert len(toggled) == 1
    assert all(not u["disabled"] for u in units_state.values())
    native_unit = next(u for u in units_state.values() if u["ad_format"] == "NATIVE")
    assert native_unit["template_size"] == "custom_template_1"

    # Re-running api_auto with 3 existing + 1 new unit reuses the 3 existing by name and creates only the 4th.
    created2, _toggled2 = await adapter.create_units_with_api_auto(
        package_name="com.example.game",
        units=[
            PlacementCreateRequest(external_app_id="", package_name="com.example.game", name="int_old", ad_format=AdFormat.INTERSTITIAL),
            PlacementCreateRequest(external_app_id="", package_name="com.example.game", name="int_new", ad_format=AdFormat.INTERSTITIAL),
            PlacementCreateRequest(external_app_id="", package_name="com.example.game", name="intopen_old", ad_format=AdFormat.INTERSTITIAL),
            PlacementCreateRequest(external_app_id="", package_name="com.example.game", name="native", ad_format=AdFormat.NATIVE),
        ],
    )
    assert len(created2) == 4
    assert len(units_state) == 4
    assert sum(1 for r in created2 if r.reused) == 3
    assert all(not u["disabled"] for u in units_state.values())

    # Unity placement UUID guard.
    with pytest.raises(ValidationBlockedError, match="not placement UUID"):
        await adapter.bind_network_sources(
            [
                MaxNetworkBindingSpec(
                    ad_unit_id="u1",
                    audience_role="int_old",
                    network_key="UNITY_BIDDING",
                    ad_network_app_id="12345",
                    ad_network_ad_unit_id="7f5b720b-a48c-428f-9c46-4ac4055e60f5",
                )
            ]
        )

    # Cross-audience reuse guard.
    with pytest.raises(ValidationBlockedError, match="Cross-audience"):
        await adapter.bind_network_sources(
            [
                MaxNetworkBindingSpec(
                    ad_unit_id="u1",
                    audience_role="int_old",
                    network_key="UNITY_BIDDING",
                    ad_network_app_id="12345",
                    ad_network_ad_unit_id="same-id",
                ),
                MaxNetworkBindingSpec(
                    ad_unit_id="u2",
                    audience_role="int_new",
                    network_key="UNITY_BIDDING",
                    ad_network_app_id="12345",
                    ad_network_ad_unit_id="same-id",
                ),
            ]
        )

    # Full Waterfall + bid_floors binding uses official MAX array ad_network_settings with network-level app_id.
    res = await adapter.bind_network_sources(
        [
            MaxNetworkBindingSpec(
                ad_unit_id="u1",
                audience_role="int_old",
                network_key="FYBER_NETWORK",
                ad_network_app_id="20001",
                ad_network_ad_unit_id="wf-1",
                cpm=12.5,
                bid_floors=[MaxBidFloorSpec(name="us_floor", cpm=15.0)],
            )
        ]
    )
    assert res["updated_units"] == ["u1"]
    settings_list = units_state["u1"]["ad_network_settings"]
    assert isinstance(settings_list, list)
    settings_map = {k: v for entry in settings_list for k, v in entry.items()}
    assert "FYBER_NETWORK" in settings_map
    assert settings_map["FYBER_NETWORK"]["ad_network_app_id"] == "20001"
    assert settings_map["FYBER_NETWORK"]["ad_network_ad_units"][0]["ad_network_ad_unit_id"] == "wf-1"

    # Two-block plain-text delivery receipt.
    text = format_max_delivery_blocks(PLACEHOLDER_APP, created)
    assert "=== AdMob App ID ===" in text
    assert PLACEHOLDER_APP in text
    assert "=== MAX Ad Units ===" in text


def test_format_max_units_copyable_block_wave_order_and_extras() -> None:
    # Provide roles intentionally scrambled plus 2 extra custom roles.
    scrambled = [
        ("custom_b", "GP_custom_b", "rid-cb"),
        ("intopen_100_new", "GP_intopen_100_new", "rid-io100n"),
        ("inter_old", "GP_int_old", "rid-io"),
        ("open_old", "GP_open_old", "rid-oo"),
        ("native", "GP_native", "rid-nat"),
        ("rw_old", "GP_rw_old", "rid-rwo"),
        ("openmix_new", "GP_openmix_new", "rid-omn"),
        ("intopen_50_old", "GP_intopen_50_old", "rid-io50o"),
        ("openmix_old", "GP_openmix_old", "rid-omo"),
        ("intopen_new", "GP_intopen_new", "rid-ion"),
        ("open_50_new", "GP_open_50_new", "rid-o50n"),
        ("intopen_old", "GP_intopen_old", "rid-ioo"),
        ("open_30_old", "GP_open_30_old", "rid-o30o"),
        ("rw_new", "GP_rw_new", "rid-rwn"),
        ("inter_new", "GP_int_new", "rid-in"),
        ("open_new", "GP_open_new", "rid-on"),
        ("custom_a", "GP_custom_a", "rid-ca"),
    ]
    block = format_max_units_copyable_block(scrambled)
    lines = block.splitlines()
    assert len(lines) == len(scrambled) * 2

    expected_role_seq = list(MAX_WAVE_ROLE_ORDER) + ["custom_b", "custom_a"]
    by_role = {role: (name, rid) for role, name, rid in scrambled}
    expected_lines: list[str] = []
    for role in expected_role_seq:
        name, rid = by_role[role]
        expected_lines.extend([name, rid])
    assert lines == expected_lines

    # Also accepts dict mapping `{role: (name, rid)}`.
    block_from_map = format_max_units_copyable_block(by_role)
    assert block_from_map == block
