import asyncio
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from src.infrastructure.adapters.xianyu import XianyuAdapter, XianyuConversionError
from src.parsers import _parse_search_results_json


def test_normalizes_legacy_result_and_retains_field_sources():
    record = {
        "爬取时间": "2026-01-03T12:00:00+08:00",
        "商品信息": {
            "商品ID": "0009007199254740993",
            "商品标题": "合成的王者荣耀账号",
            "商品描述": "供测试的商品说明",
            "当前售价": "¥1,234.567800",
            "商品原价": "¥2,000",
            "发货地区": "广东 深圳",
            "商品链接": "https://example.test/item?id=0009007199254740993",
            "商品图片列表": ["https://img.example.test/main.png", "https://img.example.test/detail.png"],
            "发布时间": "2026-01-02 19:30",
        },
    }
    original = deepcopy(record)

    account = XianyuAdapter().normalize(record)

    assert record == original
    assert account.platform == "xianyu"
    assert account.source == "xianyu:offline:v1"
    assert account.platform_item_id == "0009007199254740993"
    assert account.title == "合成的王者荣耀账号"
    assert account.description == "供测试的商品说明"
    assert account.price.as_tuple() == Decimal("1234.567800").as_tuple()
    assert account.shipping_region == "广东 深圳"
    assert account.server is None
    assert account.os is None
    assert str(account.url) == record["商品信息"]["商品链接"]
    assert [str(url) for url in account.image_urls] == record["商品信息"]["商品图片列表"]
    assert account.published_at == datetime(2026, 1, 2, 19, 30)
    assert account.published_at_text == "2026-01-02 19:30"
    assert account.field_sources["platform_item_id"] == ["商品信息.商品ID"]
    assert account.field_sources["price"] == ["商品信息.当前售价"]
    assert account.field_sources["description"] == ["商品信息.商品描述"]
    assert account.field_sources["shipping_region"] == ["商品信息.发货地区"]
    assert account.field_sources["image_urls"] == ["商品信息.商品图片列表"]
    assert account.field_sources["published_at"] == ["商品信息.发布时间"]
    assert "server" not in account.field_sources
    assert "os" not in account.field_sources


def test_accepts_flat_output_from_legacy_parser(load_json_fixture):
    raw = load_json_fixture("search_results.json")
    [legacy] = asyncio.run(_parse_search_results_json(raw, source="local fixture"))

    account = XianyuAdapter().normalize(legacy)

    assert account.platform_item_id == legacy["商品ID"]
    assert account.title == legacy["商品标题"]
    assert account.price == Decimal("13999")
    assert account.published_at == datetime.fromisoformat(legacy["发布时间"])
    assert account.published_at.utcoffset() is None
    assert account.image_urls is None
    assert account.description is None


@pytest.mark.parametrize("publish_time", ["1767225600123", 1767225600123])
def test_normalizes_raw_search_item_without_losing_fractional_price_or_milliseconds(publish_time):
    record = {"data": {"item": {"main": {
        "exContent": {
            "itemId": 900719925474099312345,
            "title": "合成的王者荣耀账号",
            "price": [{"text": "当前价"}, {"text": "¥"}, {"text": "1.23456789万"}],
            "oriPrice": "¥15999",
            "area": "上海",
            "picUrl": "https://img.example.test/main.png",
        },
        "clickParam": {"args": {"publishTime": publish_time}},
        "targetUrl": "fleamarket://item?id=900719925474099312345",
    }}}}

    account = XianyuAdapter().normalize(record)

    assert account.platform_item_id == "900719925474099312345"
    assert account.title == "合成的王者荣耀账号"
    assert account.price == Decimal("12345.6789")
    assert account.shipping_region == "上海"
    assert account.description is None
    assert account.server is None
    assert account.os is None
    assert [str(url) for url in account.image_urls] == ["https://img.example.test/main.png"]
    assert str(account.url) == "https://www.goofish.com/item?id=900719925474099312345"
    assert account.published_at == datetime(2026, 1, 1, 0, 0, 0, 123000, tzinfo=timezone.utc)
    assert account.published_at_text == str(publish_time)
    assert account.field_sources["platform_item_id"] == ["data.item.main.exContent.itemId"]
    assert account.field_sources["price"] == ["data.item.main.exContent.price"]
    assert account.field_sources["image_urls"] == ["data.item.main.exContent.picUrl"]
    assert account.field_sources["published_at"] == ["data.item.main.clickParam.args.publishTime"]


@pytest.mark.parametrize(("game_server", "operating_system", "server", "os"), [
    (None, None, None, None),
    ("QQ", "安卓", "qq", "android"),
    ("微信", "苹果", "wechat", "ios"),
    ("安卓QQ", None, "qq", "android"),
    ("苹果微信", None, "wechat", "ios"),
])
def test_only_explicit_game_fields_supply_server_and_operating_system(game_server, operating_system, server, os):
    account = XianyuAdapter().normalize({
        "商品ID": "region-fixture",
        "商品标题": "文案写安卓 QQ",
        "商品描述": "描述提及苹果微信",
        "发货地区": "苹果微信",
        "游戏区服": game_server,
        "操作系统": operating_system,
    })

    assert account.shipping_region == "苹果微信"
    assert (account.server, account.os) == (server, os)
    if server is not None:
        assert account.field_sources["server"] == ["游戏区服"]
    if os is not None:
        assert account.field_sources["os"] == ["操作系统" if operating_system else "游戏区服"]


def test_missing_legacy_values_stay_unknown_and_do_not_fall_back_to_original_price():
    account = XianyuAdapter().normalize({
        "商品ID": "unknown-values",
        "商品标题": "未知标题",
        "当前售价": "价格异常",
        "商品原价": "¥100",
        "发布时间": "未知时间",
        "发货地区": "地区未知",
    })

    assert account.title is None
    assert account.description is None
    assert account.price is None
    assert account.shipping_region is None
    assert account.published_at is None
    assert account.image_urls is None
    assert account.skin_count is None
    assert account.skins is None
    assert account.skins_complete is None
    assert account.hero_count is None
    assert "price" not in account.field_sources


def test_seller_listing_preserves_explicit_zero_and_uses_its_main_image():
    account = XianyuAdapter().normalize({
        "商品ID": "zero-price",
        "商品价格": 0,
        "商品主图": "https://img.example.test/seller-main.png",
    })

    assert account.price == Decimal("0")
    assert [str(url) for url in account.image_urls] == ["https://img.example.test/seller-main.png"]
    assert account.field_sources["price"] == ["商品价格"]
    assert account.field_sources["image_urls"] == ["商品主图"]


@pytest.mark.parametrize("price", ["¥100～200", "¥12,34", "到手价90元", True])
def test_rejects_ambiguous_or_invalid_listing_price(price):
    with pytest.raises(XianyuConversionError):
        XianyuAdapter().normalize({"商品ID": "bad-price", "当前售价": price})


@pytest.mark.parametrize("item_id", [None, "  ", "未知ID", True, 123.0, Decimal("123.0")])
def test_rejects_missing_or_imprecise_listing_ids(item_id):
    with pytest.raises(XianyuConversionError):
        XianyuAdapter().normalize({
            "商品ID": item_id,
            "商品链接": "https://example.test/item?id=synthetic",
        })
