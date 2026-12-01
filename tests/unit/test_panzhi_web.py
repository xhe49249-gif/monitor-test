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
