import asyncio

from src.services.item_analysis_dispatcher import ItemAnalysisDispatcher, ItemAnalysisJob


def _job(index: int, keyword: str = "个人闲置") -> ItemAnalysisJob:
    return ItemAnalysisJob(
        keyword="demo",
        keyword_rules=(keyword,),
        final_record={"商品信息": {"商品ID": str(index), "商品标题": "演示商品"}},
        seller_id=f"seller-{index}",
        zhima_credit_text="优秀",
        registration_duration_text="来闲鱼1年",
    )


def test_item_analysis_dispatcher_uses_bounded_concurrency():
    active_loads = 0
    max_active_loads = 0
    saved_records = []
    notifications = []

    async def seller_loader(user_id: str):
        nonlocal active_loads, max_active_loads
        active_loads += 1
        max_active_loads = max(max_active_loads, active_loads)
        await asyncio.sleep(0.005)
        active_loads -= 1
        return {"卖家ID": user_id, "卖家标签": "个人闲置"}

    async def notifier(item_data: dict, reason: str):
        notifications.append(item_data["商品ID"])

    async def saver(record: dict, keyword: str):
        saved_records.append((keyword, record))
        return True

    async def run():
        dispatcher = ItemAnalysisDispatcher(
            concurrency=2, seller_loader=seller_loader, notifier=notifier, saver=saver
        )
        for index in range(3):
            dispatcher.submit(_job(index))
        await dispatcher.join()
        return dispatcher

    dispatcher = asyncio.run(run())
    assert dispatcher.completed_count == 3
    assert len(saved_records) == 3
    assert sorted(notifications) == ["0", "1", "2"]
    assert max_active_loads == 2
    recommendation = saved_records[0][1]["recommendation"]
    assert recommendation["analysis_source"] == "keyword"
    assert recommendation["is_recommended"] is True


def test_item_analysis_dispatcher_requires_a_match_and_a_saved_record():
    notifications = []
    saved_records = []

    async def seller_loader(user_id: str):
        return {"卖家标签": "个人闲置"}

    async def notifier(item_data: dict, reason: str):
        notifications.append(item_data["商品ID"])

    async def saver(record: dict, keyword: str):
        saved_records.append(record)
        return record["商品信息"]["商品ID"] != "1"

    async def run():
        dispatcher = ItemAnalysisDispatcher(
            concurrency=1, seller_loader=seller_loader, notifier=notifier, saver=saver
        )
        dispatcher.submit(_job(0, keyword="缺失"))
        dispatcher.submit(_job(1))
        await dispatcher.join()
        return dispatcher

    dispatcher = asyncio.run(run())
    assert dispatcher.completed_count == 1
    assert len(saved_records) == 2
    assert notifications == []
