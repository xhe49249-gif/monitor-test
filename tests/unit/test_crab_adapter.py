from decimal import Decimal

import pytest

from src.infrastructure.adapters.crab import CrabAdapter, CrabConversionError


@pytest.fixture
def sample(load_json_fixture):
    return load_json_fixture("crab_public_detail_sample.json")


def test_maps_confirmed_raw_listing_fields(sample):
    account = CrabAdapter().normalize(sample)

    assert account.platform == "pangxie"
    assert account.source == "pangxie:offline:v1"
    assert account.platform_item_id == "2536123685438431400"
    assert account.display_code == "WKILS1224"
    assert str(account.url) == sample["source_url"]
    assert account.title == sample["raw"]["summary_excerpt"]
    assert account.price == Decimal("6014")
    assert (account.server, account.os) == ("qq", "ios")
    assert (account.skin_count, account.honor_collection_count) == (532, 13)
    assert account.wushuang_count == 0
    assert account.premium_wushuang_count is None
    assert account.legendary_count == 56
    assert account.premium_legendary_count == 0
    assert (account.hero_count, account.nobility_level, account.current_rank) == (133, 9, "非凡王者")
    assert account.field_sources["platform_item_id"] == ["raw.path_item_id"]
    assert account.field_sources["display_code"] == ["raw.public_display_code"]
    assert account.field_sources["price"] == ["raw.price_text"]
    assert account.field_sources["wushuang_count"] == ["raw.report_summary.无双皮肤数量"]


@pytest.mark.parametrize("item_id", [2536123685438431400, Decimal("2536123685438431400"), "WKILS1224"])
def test_requires_string_representation_of_numeric_product_id(sample, item_id):
    sample["raw"]["path_item_id"] = item_id

    with pytest.raises(CrabConversionError):
        CrabAdapter().normalize(sample)


@pytest.mark.parametrize("amount", ["6014.1250", "0.00"])
def test_converts_explicit_price_using_decimal_even_when_coupon_is_present(sample, amount):
    sample["raw"]["price_text"] = f"￥{amount}"
    sample["raw"]["coupon_text"] = "优惠券300元"

    account = CrabAdapter().normalize(sample)

    assert account.price.as_tuple() == Decimal(amount).as_tuple()


def test_price_remains_unknown_when_only_coupon_amount_is_present(sample):
    sample["raw"]["price_text"] = None
    sample["raw"]["coupon_text"] = "优惠券300元"

    account = CrabAdapter().normalize(sample)

    assert account.price is None
    assert "price" not in account.field_sources


def test_preserves_both_epic_count_values_and_their_source_paths(sample):
    account = CrabAdapter().normalize(sample)

    assert account.epic_count is None
    conflict = account.field_conflicts["epic_count"]
    assert conflict.values == {"raw.summary_excerpt": 185, "raw.skin_groups.5.owned": 184}
    assert conflict.reason == "商品简介与验号报告的史诗皮肤数量不一致。"
    assert set(account.field_sources["epic_count"]) == set(conflict.values)


def test_maps_only_sampled_skins_and_keeps_group_names(sample):
    account = CrabAdapter().normalize(sample)

    assert account.skins_complete is False
    assert [(skin.name, skin.quality) for skin in account.skins] == [
        ("全息碎影", "荣耀典藏"),
        ("倪克斯神谕", "荣耀典藏"),
        ("妄想食味", "珍宝阁"),
        ("异界灵契", "传说皮肤"),
        ("寅虎瑞焰", "传说皮肤"),
        ("无双飞将", "传说皮肤"),
        ("旅行日记", "史诗皮肤"),
        ("蔬乡物语", "史诗皮肤"),
    ]
    assert account.skins[5].aliases == ["马超无双飞将"]


def test_uses_raw_evidence_when_normalized_example_and_observations_disagree(sample):
    sample["normalized_example"].update({
        "platform_item_id": "7",
        "price": "1.00",
        "published_at": "2026-12-01T08:00:00+08:00",
        "status": "active",
        "epic_count": 432,
        "skins_complete": True,
    })
    sample["observations"].update({
        "explicitly_labeled_sale_status": "active",
        "epic_count_conflict": {"summary": 432, "report_group": 432, "normalized": 432},
        "page_skin_list_complete": True,
        "sample_skins_are_excerpt": False,
    })

    account = CrabAdapter().normalize(sample)

    assert account.platform_item_id == "2536123685438431400"
    assert account.price == Decimal("6014")
    assert account.published_at_text == "3分钟内发布"
    assert account.published_at is None
    assert account.status is None
    assert account.epic_count is None
    assert account.field_conflicts["epic_count"].values == {
        "raw.summary_excerpt": 185,
        "raw.skin_groups.5.owned": 184,
    }
    assert account.skins_complete is False
