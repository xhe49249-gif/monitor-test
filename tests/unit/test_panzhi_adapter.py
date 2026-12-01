from copy import deepcopy
from datetime import timedelta
from decimal import Decimal

import pytest

from src.infrastructure.adapters.panzhi import PanzhiAdapter, PanzhiConversionError


def test_normalizes_listing_and_preserves_separate_skin_categories():
    record = {
        "商品编号": "0009007199254740993",
        "商品标题": "合成挂牌",
        "商品描述": "仅供测试的王者荣耀账号",
        "挂牌价格": "￥1,234.50",
        "区服": "苹果QQ143区",
        "皮肤总数": 235,
        "荣耀典藏": 1,
        "无双": 2,
        "珍品无双": 3,
        "传说": 4,
        "珍品传说": 5,
        "史诗": 6,
        "星传说": 7,
        "英雄数量": 80,
        "贵族等级": 8,
        "当前段位": "最强王者",
        "历史最高段位": "荣耀王者",
        "皮肤明细": {
            "珍品无双": ["合成皮肤甲"],
            "传说": ["合成皮肤乙"],
            "珍品传说": ["合成皮肤丙"],
            "星传说": ["合成皮肤丁"],
        },
        "商品状态": "在售",
        "商品链接": "https://example.test/listings/synthetic",
        "额外字段": {"说明": "待人工核对"},
    }
    original = deepcopy(record)

    account = PanzhiAdapter().normalize(record)

    assert record == original
    assert account.platform == "panzhi"
    assert account.source == "panzhi:offline:v1"
    assert account.platform_item_id == "0009007199254740993"
    assert account.title == "合成挂牌"
    assert account.description == "仅供测试的王者荣耀账号"
    assert account.price == Decimal("1234.50")
    assert (account.server, account.os) == ("qq", "ios")
    assert account.skin_count == 235
    assert account.honor_collection_count == 1
    assert account.wushuang_count == 2
    assert account.premium_wushuang_count == 3
    assert account.legendary_count == 4
    assert account.premium_legendary_count == 5
    assert account.epic_count == 6
    assert account.star_legendary_count == 7
    assert account.hero_count == 80
    assert account.nobility_level == 8
    assert (account.current_rank, account.highest_rank) == ("最强王者", "荣耀王者")
    assert {skin.name: skin.quality for skin in account.skins} == {
        "合成皮肤甲": "珍品无双",
        "合成皮肤乙": "传说",
        "合成皮肤丙": "珍品传说",
        "合成皮肤丁": "星传说",
    }
    assert account.skins_complete is not True
    assert account.status == "active"
    assert str(account.url) == "https://example.test/listings/synthetic"


@pytest.mark.parametrize(("region", "server", "os"), [
    ("安卓QQ143区", "qq", "android"),
    ("苹果QQ", "qq", "ios"),
    ("安卓微信", "wechat", "android"),
    ("苹果微信", "wechat", "ios"),
    ("微信", "wechat", None),
    ("安卓", None, "android"),
])
def test_separates_server_and_operating_system(region, server, os):
    account = PanzhiAdapter().normalize({"商品编号": "CASE", "区服": region})

    assert (account.server, account.os) == (server, os)


@pytest.mark.parametrize(("price", "expected"), [
    ("1,234.50元", "1234.50"),
    ("¥900,719,925,474,099.31", "900719925474099.31"),
    ("CNY 0.00", "0.00"),
    (Decimal("12.345600"), "12.345600"),
    (0, "0"),
])
def test_keeps_exact_decimal_price(price, expected):
    account = PanzhiAdapter().normalize({"商品编号": "PRICE", "价格": price})

    assert account.price.as_tuple() == Decimal(expected).as_tuple()


@pytest.mark.parametrize("price", ["12,34", "50-70元", "到手价90元", "-1", "NaN", True])
def test_rejects_ambiguous_or_invalid_listing_price(price):
    with pytest.raises(ValueError):
        PanzhiAdapter().normalize({"商品编号": "INVALID-PRICE", "挂牌价格": price})


def test_missing_values_remain_null_and_explicit_zero_is_retained():
    adapter = PanzhiAdapter()
    missing = adapter.normalize({"商品编号": "UNKNOWN", "皮肤数": "", "荣耀典藏": None})
    zero = adapter.normalize({
        "商品编号": "ZERO",
        "皮肤总数": "0",
        "荣耀典藏": 0,
        "英雄数量": 0,
        "皮肤明细": [],
        "皮肤清单完整": True,
    })

    assert missing.skin_count is None
    assert missing.honor_collection_count is None
    assert missing.hero_count is None
    assert missing.price is None
    assert missing.skins is None
    assert missing.skins_complete is None
    assert (zero.skin_count, zero.honor_collection_count, zero.hero_count) == (0, 0, 0)
    assert zero.premium_legendary_count is None
    assert zero.skins == []
    assert zero.skins_complete is True


def test_structured_details_retain_original_classification_and_partial_list():
    account = PanzhiAdapter().normalize({
        "商品编号": "PARTIAL",
        "皮肤总数": 3,
        "皮肤清单完整": True,
        "皮肤明细": [{
            "皮肤ID": "00017",
            "皮肤名称": "合成皮肤",
            "分类": "珍品无双",
            "稀有度": "活动",
            "限定": False,
            "别名": ["合成别名"],
        }],
    })

    assert account.skins_complete is False
    assert len(account.skins) == 1
    skin = account.skins[0]
    assert skin.id == "00017"
    assert skin.name == "合成皮肤"
    assert skin.quality == "珍品无双"
    assert skin.rarity == "活动"
    assert skin.limited is False
    assert skin.aliases == ["合成别名"]


def test_keeps_published_fraction_and_utc_offset():
    account = PanzhiAdapter().normalize({
        "商品编号": "TIMESTAMP",
        "发布时间": "2026-12-01T12:32:19.456789+05:30",
    })

    assert account.published_at.isoformat() == "2026-12-01T12:32:19.456789+05:30"
    assert account.published_at.utcoffset() == timedelta(hours=5, minutes=30)


@pytest.mark.parametrize("published_at", [
    "2026-12-01", "1分钟内发布", "2026-12-01T12:32:19.4567891Z",
])
def test_unrepresentable_publication_time_stays_unknown(published_at):
    account = PanzhiAdapter().normalize({"商品编号": "TIME-UNKNOWN", "发布时间": published_at})

    assert account.published_at is None


def test_rejects_invalid_timezone_offset_instead_of_normalizing_it():
    with pytest.raises(PanzhiConversionError, match="无效的时区偏移"):
        PanzhiAdapter().normalize({
            "商品编号": "TIME-INVALID", "发布时间": "2026-12-01T12:32:19+08:90",
        })


@pytest.mark.parametrize(("raw_status", "status"), [
    ("在售", "active"),
    ("已售", "sold"),
    ("已下架", "delisted"),
    ("未知状态", None),
])
def test_maps_only_recognized_statuses(raw_status, status):
    account = PanzhiAdapter().normalize({"商品编号": "STATUS", "商品状态": raw_status})

    assert account.status == status


def test_large_integer_listing_id_becomes_a_lossless_string():
    account = PanzhiAdapter().normalize({"商品编号": 900719925474099312345})

    assert account.platform_item_id == "900719925474099312345"


@pytest.mark.parametrize("item_id", [None, "  ", True, Decimal("123.0"), 123.0])
def test_rejects_missing_or_imprecise_listing_ids(item_id):
    with pytest.raises(ValueError):
        PanzhiAdapter().normalize({"商品编号": item_id})
