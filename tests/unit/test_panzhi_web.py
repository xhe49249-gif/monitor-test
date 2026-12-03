from datetime import datetime, timedelta, timezone

import pytest

from src.infrastructure.adapters.panzhi_web import parse_detail


def test_space_separated_skin_pairs_remain_searchable_by_skin_name():
    page = """
        <meta name="description" content="王者荣耀，商品编号P1，售价：328，">
        <h1>P1 号 测试</h1>
        <span>P1 号 【区服】苹果QQ【史诗皮肤】 2 亚瑟_心灵战警 安琪拉_心灵骇客</span>
    """
    _, account = parse_detail("P1", page)
    assert [skin.name for skin in account.skins] == ["心灵战警", "心灵骇客"]
    assert account.skins[0].aliases == ["亚瑟_心灵战警"]
    assert account.skins[0].quality == "史诗"
    assert account.skins_complete is False
    assert account.epic_count == 2


def _detail_with(extra):
    return f"""
        <meta name="description" content="王者荣耀，商品编号P1，售价：328，">
        <h1>P1 号 测试</h1>
        {extra}
    """


@pytest.mark.parametrize("suffix", ["", "皮肤"])
def test_premium_sections_keep_names_counts_and_aliases(suffix):
    details = (f"<p>P1 号 【珍品无双{suffix}】 2 英雄甲_皮肤甲 英雄乙_皮肤乙"
               f"【珍品传说{suffix}】0【无双皮肤】1 英雄丙_皮肤丙【拥有天幕】1 特效甲</p>")
    _, account = parse_detail("P1", _detail_with(details))
    assert (account.premium_wushuang_count, account.premium_legendary_count, account.wushuang_count) == (2, 0, 1)
    assert [(skin.name, skin.quality) for skin in account.skins] == [
        ("皮肤甲", "珍品无双"), ("皮肤乙", "珍品无双"), ("皮肤丙", "无双"),
    ]
    assert account.skins[0].aliases == ["英雄甲_皮肤甲"]


@pytest.mark.parametrize(("details", "displayed", "published_at"), [
    (
        "<div><span>商品上架时间：</span><span>2026-12-01 21:42:13</span></div>",
        "2026-12-01 21:42:13",
        datetime(2026, 12, 1, 21, 42, 13, tzinfo=timezone(timedelta(hours=8))),
    ),
    (
        "<p>【发布时间】2026年12月1日 9:02</p>",
        "2026年12月1日 9:02",
        datetime(2026, 12, 1, 9, 2, tzinfo=timezone(timedelta(hours=8))),
    ),
    (
        '<p>上架时间: <time datetime="2026-12-01T01:02:03.456Z">2026-12-01T01:02:03.456Z</time></p>',
        "2026-12-01T01:02:03.456Z",
        datetime(2026, 12, 1, 1, 2, 3, 456000, tzinfo=timezone.utc),
    ),
    (
        "<p>商品发布时间：2026/12/1 09:02:00 +05:30</p>",
        "2026/12/1 09:02:00 +05:30",
        datetime(2026, 12, 1, 9, 2, tzinfo=timezone(timedelta(hours=5, minutes=30))),
    ),
])
def test_persists_explicit_listing_time_with_source_timezone(details, displayed, published_at):
    record, account = parse_detail("P1", _detail_with(details))

    assert record["上架时间"] == displayed
    assert account.published_at.isoformat() == published_at.isoformat()
    assert account.published_at_text == displayed


@pytest.mark.parametrize("details", [
    "<p>更新时间：2026-12-01 09:02:00</p><p>2026-12-01 09:02:00</p>",
    "<p>发布时间：3分钟前</p><p>上架日期：2026-12-01</p>",
    "<p>发布时间：2026-02-30 09:02:00</p><p>上架时间：2026-12-01T09:02:00+08:60</p>",
    "<p>发布时间：2026-12-01 09:02:00</p><p>上架时间：2026-12-02 09:02:00</p>",
    "<script>上架时间：2026-12-01 09:02:00</script><template><p>发布时间：2026-12-01 09:02:00</p></template>",
    "<p>P1 号 【区服】苹果QQ，发布时间：2026-12-01 09:02:00</p>",
])
def test_ignores_unverified_listing_time_without_rejecting_the_product(details):
    record, account = parse_detail("P1", _detail_with(details))

    assert "上架时间" not in record
    assert account.published_at is None
    assert account.published_at_text is None
