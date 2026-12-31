"""Tests for pluggable Tools Engine V3/V4/V5 compilers, 18 guards, and safe HTTP client."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

from aumo.core.config import ToolsEngineConfig, WritePolicyConfig
from aumo.core.errors import UncertainStateError, ValidationBlockedError
from aumo.core.models import AggregatorId, L2PlacementsReady, PlatformAppInfo
from aumo.tools_engine.client import ToolsEngineClient
from aumo.tools_engine.compilers.base import (
    ToolsCompileRequest,
    ToolsSpaceCard,
    config_identity_tuple,
    normalize_sub_id,
    orient_dict_options,
)
from aumo.tools_engine.compilers.registry import build_default_tools_registry


def _max_l2() -> L2PlacementsReady:
    return L2PlacementsReady(
        product_id="99001",
        package_name="com.example.maxgame",
        mediation_platforms=[AggregatorId.MAX],
        l2_units_by_role={
            "int_old": "u_int_old",
            "int_new": "u_int_new",
            "intopen_50_old": "u_mix_50_old",
            "intopen_old": "u_mix_old",
            "native": "u_native",
        },
        market_platforms=["applovin"],
    )


def _topon_l2() -> L2PlacementsReady:
    return L2PlacementsReady(
        product_id="99002",
        package_name="com.example.topongame",
        mediation_platforms=[AggregatorId.TOPON],
        platform_apps={
            "topon": PlatformAppInfo(platform=AggregatorId.TOPON, app_id="h111", app_key="ak111")
        },
        l2_units_by_role={"int": "b111"},
        market_platforms=["mintegral"],
    )


def test_v3_v4_v5_compilers_and_structural_invariants() -> None:
    reg = build_default_tools_registry()
    assert reg.supported_versions() == [3, 4, 5]

    # V3: 2-item ctl + grouped anchor space_type=" "
    v3_req = ToolsCompileRequest(
        l2=_topon_l2(),
        config_version=3,
        market_platform="mintegral",
        cards=[ToolsSpaceCard(primary_space_id="31000006", space_ids=["31000006", "31000007"], ad_type="plaque", rids=[{"rid_id": "b111"}])],
    )
    v3_payload = reg.get(3).compile_payload(v3_req)
    assert set(v3_payload["param_json"]["ctl"].keys()) == {"ccount", "sswait"}
    assert v3_payload["param_json"]["spaces"][0]["space_type"] == " "

    # V4: ext.stg="3", 5-item ctl, flat space_type="wf"
    v4_req = ToolsCompileRequest(
        l2=_topon_l2(),
        config_version=4,
        market_platform="mintegral",
        cards=[ToolsSpaceCard(primary_space_id="31000006", space_ids=["31000006", "31000007"], ad_type="plaque", rids=[{"rid_id": "b111"}])],
    )
    v4_payload = reg.get(4).compile_payload(v4_req)
    assert v4_payload["param_json"]["ext"]["stg"] == "3"
    assert len(v4_payload["param_json"]["ctl"]) == 5
    assert all(sp["space_type"] == "wf" for sp in v4_payload["param_json"]["spaces"])

    # V5: grouped anchors omit space_type & len(rid)==1; standalone single card sets space_type=" ".
    v5_req = ToolsCompileRequest(
        l2=_max_l2(),
        config_version=5,
        market_platform="applovin",
        max_sdk_key="sdk-key-1",
        rule_id=None,
        cards=[
            ToolsSpaceCard(
                primary_space_id="31000006",
                space_ids=["31000006", "31000007"],
                ad_type="plaque",
                rids=[{"rid_id": "u_mix_50_old"}, {"rid_id": "u_mix_old"}],
            ),
            ToolsSpaceCard(
                primary_space_id="49000001",
                space_ids=["49000001"],
                ad_type="msg",
                rids=[{"rid_id": "u_native"}],
            ),
        ],
    )
    v5_payload = reg.get(5).compile_payload(v5_req)
    pj = v5_payload["param_json"]
    assert v5_payload["group_by_type"] == 0 and v5_payload["country_codes"] == [] and v5_payload["new_user_type"] == 0
    assert pj["platforms"] == [{"platform_name": "max", "appid": "com.example.maxgame", "ak": "sdk-key-1"}]
    anchors = [s for s in pj["spaces"] if s["space_id"].startswith("31000006-")]
    assert len(anchors) == 2
    assert all("space_type" not in a and len(a["rid"]) == 1 and "ctl" in a for a in anchors)
    ref_row = next(s for s in pj["spaces"] if s["space_id"] == "31000006")
    assert ref_row["space_type"] == "ref"
    assert ref_row["rid"] == [{"rid_id": "31000006-1"}, {"rid_id": "31000006-2"}]
    native_card = next(s for s in pj["spaces"] if s["space_id"] == "49000001")
    assert native_card["space_type"] == " "


def test_tools_v5_pitfall_guards() -> None:
    reg = build_default_tools_registry()
    v5 = reg.get(5)

    # Audience isolation: rule_id=68 forbids _old unit.
    with pytest.raises(ValidationBlockedError, match="_old"):
        v5.compile_payload(
            ToolsCompileRequest(
                l2=_max_l2(),
                config_version=5,
                market_platform="applovin",
                max_sdk_key="sdk",
                rule_id=68,
                cards=[ToolsSpaceCard(primary_space_id="31000001", space_ids=["31000001"], ad_type="plaque", rids=[{"rid_id": "u_int_old"}])],
            )
        )

    # 31000006 anchor order: unfloored before floored rejected.
    with pytest.raises(ValidationBlockedError, match="anchor order"):
        v5.compile_payload(
            ToolsCompileRequest(
                l2=_max_l2(),
                config_version=5,
                market_platform="applovin",
                max_sdk_key="sdk",
                cards=[
                    ToolsSpaceCard(
                        primary_space_id="31000006",
                        space_ids=["31000006"],
                        ad_type="plaque",
                        rids=[{"rid_id": "u_mix_old"}, {"rid_id": "u_mix_50_old"}],
                    )
                ],
            )
        )

    # Copy mode forbids remote_id.
    with pytest.raises(ValidationBlockedError, match="Copy mode"):
        v5.compile_payload(
            ToolsCompileRequest(
                l2=_max_l2(),
                config_version=5,
                is_copy=True,
                remote_id="999",
                max_sdk_key="sdk",
            )
        )

    # Shared placement rejected.
    with pytest.raises(ValidationBlockedError, match="shared"):
        v5.compile_payload(
            ToolsCompileRequest(
                l2=_topon_l2(),
                config_version=5,
                shared_unit_ids=["sh1"],
                cards=[ToolsSpaceCard(primary_space_id="31000001", space_ids=["31000001"], ad_type="plaque", rids=[{"rid_id": "sh1"}])],
            )
        )

    # Organic splash collapses to grouped pure 31000003 while preserving standalone 31000007.
    organic = v5.compile_payload(
        ToolsCompileRequest(
            l2=_max_l2(),
            config_version=5,
            market_platform="",
            media_platform=None,
            max_sdk_key="sdk",
            cards=[
                ToolsSpaceCard(primary_space_id="31000003", space_ids=["31000003", "31000004", "39000001"], ad_type="splash", rids=[{"rid_id": "u_int_old"}]),
                ToolsSpaceCard(primary_space_id="31000007", space_ids=["31000007"], ad_type="plaque", rids=[{"rid_id": "u_int_old"}]),
            ],
        )
    )
    sp_ids = [s["space_id"] for s in organic["param_json"]["spaces"]]
    assert "31000003-1" in sp_ids and "31000003" in sp_ids
    assert "31000004" not in sp_ids and "39000001" not in sp_ids
    assert "31000007" in sp_ids
    assert "media_platform" not in organic["param_json"]

    # Utility helpers: sub_id normalization, dict orientation, mediation identity isolation.
    assert normalize_sub_id(None) == ""
    assert normalize_sub_id("0") == "0"
    assert orient_dict_options([{"key": "TopOn", "val": "topon"}]) == {"TopOn": "topon"}
    t_max = config_identity_tuple({"app_id": "1", "config_version": 5, "param_json": {"platforms": [{"platform_name": "max"}]}})
    t_tp = config_identity_tuple({"app_id": "1", "config_version": 5, "param_json": {"platforms": [{"platform_name": "topon"}]}})
    assert t_max != t_tp

    # Semantic readback ignores updated_at/version_tag & None vs "" sub_id.
    fetched = {**organic, "sub_id": None, "updated_at": "2026-12-30T12:00:00Z", "version_tag": 9}
    assert v5.semantic_readback_equal(organic, fetched)


@pytest.mark.asyncio
@respx.mock
async def test_tools_client_pagination_timeout_and_extensibility() -> None:
    cfg = ToolsEngineConfig(
        api_base_url="https://tools.example.internal",
        config_base_url="https://tools-sea.example.internal",
        verify_base_url="https://verify.example.internal",
    )
    respx.post("https://tools-sea.example.internal/api/business/oversea/ad/config/page").mock(
        return_value=httpx.Response(200, json={"data": {"total": 2, "list": [{"id": "1", "app_id": "99001"}]}})
    )
    client = ToolsEngineClient(cfg, write_policy=WritePolicyConfig(enabled=True), token="tok")
    with pytest.raises(ValidationBlockedError, match="Incomplete"):
        await client.list_ad_configs_for_app("99001")

    respx.post("https://tools-sea.example.internal/api/business/oversea/ad/config/save_or_update").mock(
        side_effect=httpx.ReadTimeout("timeout")
    )
    with pytest.raises(UncertainStateError):
        await client.save_or_update(
            ToolsCompileRequest(l2=_max_l2(), config_version=5, max_sdk_key="sdk", market_platform=""),
            existing_configs=[],
        )

    # Extensibility proof: registering a custom V6 compiler requires zero engine changes.
    class _V6Stub:
        version = 6

        def compile_payload(self, req: ToolsCompileRequest) -> dict[str, Any]:
            return {"config_version": 6, "app_id": req.l2.product_id}

        def fold_to_cards(self, spaces: list[dict[str, Any]]) -> list[ToolsSpaceCard]:
            return []

        def apply_organic_splash(self, cards: list[ToolsSpaceCard], **kwargs: Any) -> list[ToolsSpaceCard]:
            return cards

        def validate_payload(self, payload: dict[str, Any], req: ToolsCompileRequest) -> None:
            return None

        def semantic_readback_equal(self, sent: dict[str, Any], fetched: dict[str, Any]) -> bool:
            return sent == fetched

    reg = build_default_tools_registry()
    reg.register(_V6Stub())
    assert 6 in reg.supported_versions()


def test_tools_session_aes_gcm_roundtrip_and_wrong_aad(tmp_path: Any) -> None:
    from aumo.core.crypto import build_secrets_provider, generate_master_key_b64
    from aumo.core.errors import CryptoError
    from aumo.tools_engine.session import (
        load_tools_session,
        load_tools_session_token,
        save_tools_session,
    )

    secrets = build_secrets_provider("env", generate_master_key_b64())
    session_path = tmp_path / "tools-engine-session.enc"
    save_tools_session(session_path, {"token": "tok-abc", "version": 2}, secrets)
    raw = session_path.read_text(encoding="utf-8")
    assert "tok-abc" not in raw
    assert load_tools_session_token(session_path, secrets) == "tok-abc"
    assert load_tools_session(session_path, secrets)["version"] == 2
    with pytest.raises(CryptoError):
        load_tools_session_token(session_path, secrets, aad="wrong-aad")


def test_extract_remote_config_id_variants() -> None:
    from aumo.tools_engine.client import extract_remote_config_id

    assert extract_remote_config_id({"id": 4260}) == "4260"
    assert extract_remote_config_id({"id": "4261"}) == "4261"
    assert extract_remote_config_id({"config_id": 4262}) == "4262"
    assert extract_remote_config_id({"configId": "4263"}) == "4263"
    assert extract_remote_config_id({"record": {"remote_config_id": 4265}}) == "4265"
    assert extract_remote_config_id({"data": [{"id": 999}]}) == "999"
    assert extract_remote_config_id(12345) == "12345"
    assert extract_remote_config_id("67890") == "67890"
    assert extract_remote_config_id(None) == ""
    assert extract_remote_config_id(True) == ""
    assert extract_remote_config_id(False) == ""
    assert extract_remote_config_id({}) == ""
    assert extract_remote_config_id("true") == ""
    assert extract_remote_config_id("0") == ""
    assert extract_remote_config_id(0) == ""
    assert extract_remote_config_id({"code": 200, "msg": "ok"}) == ""


@pytest.mark.asyncio
@respx.mock
@pytest.mark.parametrize("empty_data", [None, True, False, {}, ""])
async def test_save_or_update_empty_data_reconciles_once_read_only(empty_data: Any) -> None:
    cfg = ToolsEngineConfig(
        api_base_url="https://tools.example.internal",
        config_base_url="https://tools-sea.example.internal",
        verify_base_url="https://verify.example.internal",
    )
    req = ToolsCompileRequest(
        l2=_max_l2(),
        config_version=5,
        max_sdk_key="sdk",
        market_platform="",
        cha="google",
    )
    save_route = respx.post("https://tools-sea.example.internal/api/business/oversea/ad/config/save_or_update").mock(
        return_value=httpx.Response(200, json={"code": 200, "msg": "ok", "data": empty_data})
    )
    page_route = respx.post("https://tools-sea.example.internal/api/business/oversea/ad/config/page").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 200,
                "data": {
                    "total": 1,
                    "records": [
                        {
                            "id": 7788,
                            "app_id": 99001,
                            "config_version": 5,
                            "cha": "google",
                            "sub_id": None,
                            "market_platform": "",
                            "rule_id": None,
                            "param_json": '{"platforms":[{"platform_name":"max"}]}',
                        }
                    ],
                },
            },
        )
    )
    client = ToolsEngineClient(cfg, write_policy=WritePolicyConfig(enabled=True), token="tok")
    result = await client.save_or_update(req, existing_configs=[])
    assert result["remote_config_id"] == "7788"
    assert result["reconciled_id"] is True
    assert result["verify_url"].endswith("?app_id=99001&config_id=7788")
    assert save_route.call_count == 1
    assert page_route.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_save_or_update_reconcile_ambiguous_or_error_never_replays() -> None:
    cfg = ToolsEngineConfig(
        api_base_url="https://tools.example.internal",
        config_base_url="https://tools-sea.example.internal",
        verify_base_url="https://verify.example.internal",
    )
    req = ToolsCompileRequest(l2=_max_l2(), config_version=5, max_sdk_key="sdk", market_platform="", cha="google")
    save_route = respx.post("https://tools-sea.example.internal/api/business/oversea/ad/config/save_or_update").mock(
        return_value=httpx.Response(200, json={"code": 200, "data": None})
    )
    # Case 1: duplicate matching rows -> ambiguous, return empty without replaying write.
    page_route = respx.post("https://tools-sea.example.internal/api/business/oversea/ad/config/page").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 200,
                "data": {
                    "total": 2,
                    "records": [
                        {
                            "id": 101,
                            "app_id": 99001,
                            "config_version": 5,
                            "cha": "google",
                            "market_platform": "",
                            "rule_id": None,
                            "param_json": '{"platforms":[{"platform_name":"max"}]}',
                        },
                        {
                            "id": 102,
                            "app_id": 99001,
                            "config_version": 5,
                            "cha": "google",
                            "market_platform": "",
                            "rule_id": None,
                            "param_json": '{"platforms":[{"platform_name":"max"}]}',
                        },
                    ],
                },
            },
        )
    )
    client = ToolsEngineClient(cfg, write_policy=WritePolicyConfig(enabled=True), token="tok")
    res_ambig = await client.save_or_update(req, existing_configs=[])
    assert res_ambig["remote_config_id"] == ""
    assert res_ambig["reconciled_id"] is False
    assert save_route.call_count == 1
    assert page_route.call_count == 1

    # Case 2: lookup returns 500 -> still reports saved, empty id, never replays write.
    page_route.mock(return_value=httpx.Response(500, json={"msg": "boom"}))
    res_err = await client.save_or_update(req, existing_configs=[])
    assert res_err["status"] == "saved"
    assert res_err["remote_config_id"] == ""
    assert res_err["reconciled_id"] is False
    assert save_route.call_count == 2


@pytest.mark.asyncio
@respx.mock
async def test_silent_reauth_strictly_read_only_never_on_write() -> None:
    from aumo.core.errors import ExternalBlockerError, ExternalBlockerKind

    cfg = ToolsEngineConfig(
        api_base_url="https://tools.example.internal",
        config_base_url="https://tools-sea.example.internal",
        verify_base_url="https://verify.example.internal",
    )
    refresh_calls = 0

    async def _fake_refresh() -> str:
        nonlocal refresh_calls
        refresh_calls += 1
        return "fresh-token"

    # Read path: 401 -> 1 silent refresh -> retry read succeeds.
    page_route = respx.post("https://tools-sea.example.internal/api/business/oversea/ad/config/page").mock(
        side_effect=[
            httpx.Response(401, json={"msg": "expired"}),
            httpx.Response(200, json={"code": 200, "data": {"total": 0, "records": []}}),
        ]
    )
    client = ToolsEngineClient(
        cfg,
        write_policy=WritePolicyConfig(enabled=True),
        token="stale-token",
        silent_reauth_callback=_fake_refresh,
    )
    rows = await client.list_ad_configs_for_app("99001")
    assert rows == []
    assert refresh_calls == 1
    assert page_route.call_count == 2
    assert page_route.calls[1].request.headers["token"] == "fresh-token"

    # Write path: 401 MUST NOT invoke silent refresh callback or replay write.
    save_route = respx.post("https://tools-sea.example.internal/api/business/oversea/ad/config/save_or_update").mock(
        return_value=httpx.Response(401, json={"msg": "expired"})
    )
    with pytest.raises(ExternalBlockerError) as exc_info:
        await client.save_or_update(
            ToolsCompileRequest(l2=_max_l2(), config_version=5, max_sdk_key="sdk", market_platform=""),
            existing_configs=[],
        )
    assert exc_info.value.kind == ExternalBlockerKind.TOOLS_FEISHU_QR
    assert refresh_calls == 1
    assert save_route.call_count == 1

    # Write path pre-check read (existing_configs=None) also enforces auto_refresh=False.
    page_route.mock(return_value=httpx.Response(401, json={"msg": "expired"}))
    with pytest.raises(ExternalBlockerError) as pre_exc:
        await client.save_or_update(
            ToolsCompileRequest(l2=_max_l2(), config_version=5, max_sdk_key="sdk", market_platform=""),
        )
    assert pre_exc.value.kind == ExternalBlockerKind.TOOLS_FEISHU_QR
    assert refresh_calls == 1

    # Write path 502 MUST raise UncertainStateError and NEVER replay.
    calls_before_502 = save_route.call_count
    save_route.mock(return_value=httpx.Response(502, text="Bad Gateway"))
    with pytest.raises(UncertainStateError):
        await client.save_or_update(
            ToolsCompileRequest(l2=_max_l2(), config_version=5, max_sdk_key="sdk", market_platform=""),
            existing_configs=[],
        )
    assert save_route.call_count - calls_before_502 == 1


def test_silent_auth_security_helpers() -> None:
    import json

    from aumo.tools_engine.auth import (
        derive_allowed_hosts,
        explicitly_requires_qr_text,
        is_oauth_callback_url,
        is_tools_engine_consent_text,
        is_valid_storage_state,
        parse_tools_user_info,
        prepare_storage_state,
        sha256_hex,
        trim_storage_state,
    )

    hosts = derive_allowed_hosts("https://tools.example.internal")
    assert "example.internal" in hosts
    assert "feishu.cn" in hosts
    assert "larksuite.com" in hosts

    good_state = {
        "cookies": [
            {"name": "sid", "value": "x", "domain": ".example.internal"},
            {"name": "lark", "value": "y", "domain": ".feishu.cn"},
        ],
        "origins": [
            {
                "origin": "https://tools.example.internal",
                "localStorage": [
                    {"name": "TOOLS_USER_INFO", "value": "{}"},
                    {"name": "TOOLS_DICT_INFO", "value": "big"},
                    {"name": "KEEP_ME", "value": "1"},
                ],
            }
        ],
    }
    assert is_valid_storage_state(good_state, hosts) is True
    assert is_valid_storage_state("/tmp/state.json", hosts) is False
    assert is_valid_storage_state(
        {"cookies": [{"name": "bad", "value": "1", "domain": "evil.test"}], "origins": []},
        hosts,
    ) is False

    prepared = prepare_storage_state(good_state, force_reauth=True, web_origin="https://tools.example.internal")
    assert prepared is not None
    ls_names = [i["name"] for i in prepared["origins"][0]["localStorage"]]
    assert "TOOLS_USER_INFO" not in ls_names
    assert "KEEP_ME" in ls_names

    trimmed = trim_storage_state(
        {
            "cookies": [
                {"name": "ok", "value": "1", "domain": ".feishu.cn"},
                {"name": "drop", "value": "2", "domain": "unrelated.invalid"},
            ],
            "origins": good_state["origins"],
        },
        hosts,
    )
    assert trimmed is not None
    assert [c["name"] for c in trimmed["cookies"]] == ["ok"]
    assert all(i["name"] != "TOOLS_DICT_INFO" for i in trimmed["origins"][0]["localStorage"])

    raw_ui = json.dumps({"state": {"userInfo": {"token": "new-valid-tok-123", "email": "u@example.test", "secret": "drop"}}})
    parsed = parse_tools_user_info(raw_ui, previous_token_sha256=sha256_hex("old-tok-123"))
    assert parsed is not None
    assert parsed["token"] == "new-valid-tok-123"
    assert "secret" not in parsed["user_info"]
    assert parse_tools_user_info(raw_ui, previous_token_sha256=sha256_hex("new-valid-tok-123")) is None

    assert explicitly_requires_qr_text("免扫码授权") is False
    assert explicitly_requires_qr_text("请使用飞书扫码登录") is True
    assert is_tools_engine_consent_text("ToolsEngine 请求使用以下账号进行授权") is True
    assert is_oauth_callback_url("https://tools.example.internal/tools-engine-web/login?code=abc") is True
    assert is_oauth_callback_url("https://tools.example.internal/tools-engine-web/login") is False


@pytest.mark.asyncio
async def test_refresh_tools_session_silent_boundaries(tmp_path: Any) -> None:
    from aumo.core.crypto import build_secrets_provider, generate_master_key_b64
    from aumo.core.errors import ExternalBlockerError, ExternalBlockerKind
    from aumo.tools_engine.auth import ToolsSilentAuthResult, refresh_tools_session_silent
    from aumo.tools_engine.session import load_tools_session, save_tools_session

    secrets = build_secrets_provider("env", generate_master_key_b64())
    session_path = tmp_path / "tools-engine-session.enc"
    cfg = ToolsEngineConfig(api_base_url="https://tools.example.internal")
    save_tools_session(
        session_path,
        {
            "version": 2,
            "token": "old-token-123",
            "user_info": {"email": "a@example.test"},
            "storage_state": {"cookies": [], "origins": []},
        },
        secrets,
    )

    reauth_called = 0

    async def _reauth_ok(state: Any, auth_cfg: Any) -> ToolsSilentAuthResult:
        nonlocal reauth_called
        reauth_called += 1
        return ToolsSilentAuthResult(
            ok=True,
            code="ok",
            message="ok",
            token="refreshed-token-456",
            user_info={"email": "a@example.test"},
            storage_state={"cookies": [{"name": "c", "value": "1", "domain": ".feishu.cn"}], "origins": []},
        )

    async def _verify_ok(tok: str) -> bool:
        return tok == "old-token-123"

    async def _verify_fail(tok: str) -> bool:
        return False

    # L1 valid -> skips headless browser completely.
    tok = await refresh_tools_session_silent(
        session_path, secrets, cfg, verify_token_fn=_verify_ok, reauth_fn=_reauth_ok
    )
    assert tok == "old-token-123"
    assert reauth_called == 0

    # L1 invalid -> headless silent refresh persists encrypted new token.
    tok2 = await refresh_tools_session_silent(
        session_path, secrets, cfg, verify_token_fn=_verify_fail, reauth_fn=_reauth_ok
    )
    assert tok2 == "refreshed-token-456"
    assert reauth_called == 1
    assert "refreshed-token-456" not in session_path.read_text(encoding="utf-8")
    assert load_tools_session(session_path, secrets)["token"] == "refreshed-token-456"

    # QR required -> fail-closed ExternalBlockerError(TOOLS_FEISHU_QR).
    async def _reauth_qr(state: Any, auth_cfg: Any) -> ToolsSilentAuthResult:
        return ToolsSilentAuthResult(ok=False, code="scan_required", message="QR required")

    with pytest.raises(ExternalBlockerError) as exc_info:
        await refresh_tools_session_silent(
            session_path, secrets, cfg, verify_token_fn=_verify_fail, reauth_fn=_reauth_qr
        )
    assert exc_info.value.kind == ExternalBlockerKind.TOOLS_FEISHU_QR
