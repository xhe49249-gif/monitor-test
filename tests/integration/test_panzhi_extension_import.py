import json
from datetime import datetime
from decimal import Decimal

import pytest

from src.infrastructure.adapters.panzhi_extension import DETAIL_SOURCE, LIST_SOURCE
from src.infrastructure.persistence.game_account_repository import (
    get_account_observation_source,
    list_account_observations,
    list_accounts,
)
from src.services.game_account_import_service import (
    AccountImportRequest,
    import_game_accounts,
    original_account_input,
)


ITEM_ID = "LOCAL_B3_01"
LISTING_URL = f"https://www.pzds.com/goodsDetails/{ITEM_ID}/6"
LISTING_IMAGE = "https://example.com/list-preview.png"


@pytest.fixture(autouse=True)
def isolated_database(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(tmp_path / "panzhi-extension.sqlite3"))


def _import_records(records, *, adapter="panzhi_extension"):
    content = json.dumps(records, ensure_ascii=False, indent=2) + "\r\n"
    result = import_game_accounts(AccountImportRequest(format="json", content=content, adapter=adapter))
    return result, content.encode("utf-8")


def _listing(**changes):
    return {
        "商品编号": ITEM_ID,
        "商品标题": "回归挂牌原始标题",
        "挂牌价格": "899.00",
        "商品链接": LISTING_URL,
        "商品图片": LISTING_IMAGE,
        "区服": "qq",
        "系统": "android",
        "皮肤数量": 3,
        **changes,
    }


def test_extension_detail_enriches_same_listing_and_keeps_raw_observations():
    legacy_record = {
        "platform": "panzhi",
        "platform_item_id": ITEM_ID,
        "display_code": "本地旧来源编码",
        "field_sources": {"display_code": ["原系统编码"]},
    }
    legacy_result, legacy_raw = _import_records(legacy_record, adapter=None)
    assert (legacy_result.imported, legacy_result.errors) == (1, [])
    legacy = list_accounts(platforms=("panzhi",))[0][0]

    first_listing = _listing(荣耀典藏=2, 史诗=3)
    first_result, first_raw = _import_records([first_listing])
    assert (first_result.imported, first_result.errors) == (1, [])
    first = list_accounts(platforms=("panzhi",))[0][0]
    assert (first.honor_collection_count, first.epic_count) == (2, 3)

    other_result, _ = _import_records({"platform": "pangxie", "platform_item_id": ITEM_ID}, adapter=None)
    assert (other_result.imported, other_result.errors) == (1, [])

    detail = _listing(
        商品标题="回归详情的不同标题",
        挂牌价格="999.00",
        商品链接=f"{LISTING_URL}?from=detail",
        商品图片="https://example.com/detail-preview.png",
        区服=None,
        系统=None,
        英雄数量=42,
        贵族等级=8,
        段位="荣耀王者",
        发布时间="2026-11-19 22:38:28",
        荣耀典藏=1,
        史诗=2,
        分类数量来源={"荣耀典藏": "资产区", "史诗": "资产区"},
        分类数量差异=[
            {"分类": "荣耀典藏", "商品标题": 2, "资产区": 1},
            {"分类": "史诗", "商品标题": 3, "资产区": 2},
        ],
        已读取皮肤名称数=3,
        皮肤清单完整=True,
        皮肤明细=[
            {"分类": "荣耀典藏", "已拥有": 1, "分类总数": 20, "名称": ["回归同名"]},
            {"分类": "史诗", "已拥有": 2, "分类总数": 100, "名称": ["回归同名", "回归另一皮肤"]},
        ],
    )
    detail_result, detail_raw = _import_records(detail)
    assert (detail_result.imported, detail_result.errors) == (1, [])

    enriched = list_accounts(platforms=("panzhi",))[0][0]
    assert enriched.id == first.id == legacy.id
    assert enriched.observation_id != first.observation_id
    assert (enriched.title, enriched.price, str(enriched.url)) == (first.title, Decimal("899.00"), LISTING_URL)
    assert [str(url) for url in enriched.image_urls] == [LISTING_IMAGE]
    assert (enriched.server, enriched.os, enriched.skin_count) == ("qq", "android", 3)
    assert (enriched.hero_count, enriched.nobility_level, enriched.current_rank) == (42, 8, "荣耀王者")
    assert enriched.published_at == datetime(2026, 11, 19, 22, 38, 28)
    assert enriched.published_at_text == "2026-11-19 22:38:28"
    assert (enriched.honor_collection_count, enriched.epic_count) == (None, None)
    assert enriched.field_conflicts["honor_collection_count"].values == {
        "分类数量差异.0.商品标题": 2, "分类数量差异.0.资产区": 1,
    }
    assert enriched.field_conflicts["epic_count"].values == {
        "分类数量差异.1.商品标题": 3, "分类数量差异.1.资产区": 2,
    }
    assert enriched.field_sources["title"] == [f"{LIST_SOURCE}.商品标题"]
    assert enriched.field_sources["image_urls"] == [f"{LIST_SOURCE}.商品图片"]
    assert enriched.field_sources["skins"] == [f"{DETAIL_SOURCE}.皮肤明细"]
    assert enriched.field_sources["honor_collection_count"] == [
        f"{DETAIL_SOURCE}.{path}" for path in enriched.field_conflicts["honor_collection_count"].values
    ]
    assert [(skin.quality, skin.name) for skin in enriched.skins] == [
        ("荣耀典藏", "回归同名"), ("史诗", "回归同名"), ("史诗", "回归另一皮肤"),
    ]
    assert enriched.skins_complete is False

    updated_listing = _listing(挂牌价格="799.50", 荣耀典藏=1, 史诗=2)
    price_result, price_raw = _import_records([updated_listing])
    repeated_result, repeated_raw = _import_records([updated_listing])
    assert (price_result.imported, price_result.errors) == (1, [])
    assert (repeated_result.imported, repeated_result.errors) == (1, [])
    assert repeated_raw == price_raw

    all_accounts, total = list_accounts()
    assert total == 2
    assert {(account.platform, account.platform_item_id) for account in all_accounts} == {
        ("panzhi", ITEM_ID), ("pangxie", ITEM_ID),
    }
    latest = next(account for account in all_accounts if account.platform == "panzhi")
    assert latest.id == first.id
    assert latest.price == Decimal("799.50")
    assert (latest.skins, latest.field_conflicts, latest.published_at) == (
        enriched.skins, enriched.field_conflicts, enriched.published_at,
    )
    assert (latest.honor_collection_count, latest.epic_count, latest.hero_count) == (None, None, 42)
    assert latest.field_sources["honor_collection_count"] == enriched.field_sources["honor_collection_count"]
    assert latest.field_sources["epic_count"] == enriched.field_sources["epic_count"]
    assert (latest.display_code, latest.field_sources["display_code"]) == ("本地旧来源编码", ["原系统编码"])

    history, observations = list_account_observations(first.id, 0, 10)
    assert observations == 5
    assert [item.price for item in history] == [
        Decimal("799.50"), Decimal("799.50"), Decimal("899.00"), Decimal("899.00"), None,
    ]
    assert [item.observation_id for item in history[2:]] == [
        enriched.observation_id, first.observation_id, legacy.observation_id,
    ]
    expected = [
        (price_raw, updated_listing), (price_raw, updated_listing), (detail_raw, detail),
        (first_raw, first_listing), (legacy_raw, legacy_record),
    ]
    for observation, (raw, record) in zip(history, expected, strict=True):
        saved = get_account_observation_source(first.id, observation.observation_id)
        assert saved is not None and saved[2] == raw
        assert json.loads(original_account_input(saved[2], observation.input_method, observation.input_row)) == record


def test_extension_import_rejects_a_link_for_a_different_listing():
    valid = _listing()
    wrong_url = _listing(商品编号="LOCAL_B3_02")
    result, raw = _import_records([valid, wrong_url])

    assert result.imported == 1
    assert [(error.row, error.message) for error in result.errors] == [(2, "盼之扩展商品链接与商品编号不一致。")]
    accounts, total = list_accounts()
    assert total == 1
    listing = accounts[0]
    assert listing.platform_item_id == ITEM_ID
    observation, _, original = get_account_observation_source(listing.id, listing.observation_id)
    assert original == raw
    assert json.loads(original_account_input(original, observation.input_method, observation.input_row)) == valid


def test_background_export_imports_list_and_details_in_one_batch():
    second_id = "LOCAL_B3_02"
    listing_rows = [
        _listing(皮肤数量=1),
        _listing(商品编号=second_id, 商品链接=f"https://www.pzds.com/goodsDetails/{second_id}/6", 皮肤数量=1),
    ]
    detail_rows = [
        {
            "商品编号": listing["商品编号"],
            "挂牌价格": listing["挂牌价格"],
            "区服": "qq",
            "系统": "android",
            "英雄数量": 120,
            "皮肤数量": 1,
            "皮肤明细": [{"分类": "无双", "已拥有": 1, "分类总数": 2, "名称": ["本地模拟皮肤"]}],
            "已读取皮肤名称数": 1,
            "皮肤清单完整": True,
        }
        for listing in listing_rows
    ]

    result, _ = _import_records([*listing_rows, *detail_rows])
    assert not result.errors
    accounts, total = list_accounts(platforms=("panzhi",))
    assert total == 2
    assert {account.platform_item_id for account in accounts} == {ITEM_ID, second_id}
    for account in accounts:
        assert account.title == listing_rows[0]["商品标题"]
        assert account.hero_count == 120
        assert account.skins_complete is True
        assert [skin.name for skin in account.skins] == ["本地模拟皮肤"]
