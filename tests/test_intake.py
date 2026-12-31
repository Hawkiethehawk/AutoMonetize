"""Tests for read-only Feishu normalization and Google Play HTML scraping."""

from __future__ import annotations

from aumo.intake.feishu import FeishuIntakeClient, classify_category, normalize_demand_record
from aumo.intake.google_play import parse_google_play_html


def test_feishu_client_has_no_write_methods() -> None:
    write_prefixes = ("create", "update", "delete", "write", "patch", "post", "put")
    public_methods = [m for m in dir(FeishuIntakeClient) if not m.startswith("_")]
    for m in public_methods:
        assert not m.lower().startswith(write_prefixes), f"Unexpected write method: {m}"


def test_classify_category_and_normalize_record() -> None:
    assert classify_category("STD-H5-game-999-gp") == "regular_game"
    assert classify_category("RWD-unity-wz-game-999-gp") == "reward_game"
    assert classify_category("WZB-200", "") == "reward_game"
    assert classify_category("STD-PDF-999-gp") == "utility"

    rec = normalize_demand_record(
        "rec_1",
        {
            "内部编号": "STD-H5-game-999-gp",
            "产品ID": "99001",
            "产品名称": "Sample Match",
            "GP链接": {"link": "https://play.google.com/store/apps/details?id=com.example.match"},
            "投放平台": "apl, mtg, bigo",
            "变现平台": "MAX",
            "max账户": "team-a-max",
        },
    )
    assert rec.package_name == "com.example.match"
    assert rec.product_id == "99001"
    assert rec.category == "regular_game"
    assert rec.market_platforms == ["applovin", "mintegral", "bigo"]
    assert rec.mediation_platforms == ["max"]
    assert rec.max_account_hint == "team-a-max"

    rec_real_cols = normalize_demand_record(
        "rec_2",
        {
            "内部编号": "WZB-200",
            "产品ID": "99002",
            "产品名称": "Sample Coin",
            "商店链接（下方商店链接禁止随意打开！）": "https://play.google.com/store/apps/details?id=com.example.coin",
            "项目组": ["iaa游戏（B）"],
            "广告配置备注": ["常规游戏"],
            "投放平台": ["mtg"],
            "变现备注": "Topon聚合，先不配置Applovin",
        },
    )
    assert rec_real_cols.package_name == "com.example.coin"
    assert rec_real_cols.category == "reward_game"
    assert rec_real_cols.market_platforms == ["mintegral"]
    assert rec_real_cols.mediation_platforms == ["topon"]


def test_google_play_parser_rejects_privacy_url_as_website() -> None:
    sample_html = """
    <html>
      <head>
        <meta property="og:title" content="Sample Puzzle - Apps on Google Play" />
        <meta property="og:image" content="https://play-lh.googleusercontent.com/abc123" />
      </head>
      <body>
        <a href="https://example.org/privacy-policy">Privacy policy</a>
        <a href="https://developer.example.com/">Website</a>
        <a href="https://policies.google.com/terms">Terms</a>
      </body>
    </html>
    """
    meta = parse_google_play_html(
        "com.example.puzzle",
        "https://play.google.com/store/apps/details?id=com.example.puzzle",
        sample_html,
    )
    assert meta.app_name == "Sample Puzzle"
    assert meta.icon_url == "https://play-lh.googleusercontent.com/abc123"
    assert meta.domain == "developer.example.com"
    assert "privacy" not in meta.domain
