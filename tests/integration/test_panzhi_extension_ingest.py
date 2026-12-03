import json
from datetime import datetime, timezone
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routes.panzhi_extension_ingest import MAX_OBSERVATION_BYTES, router
from src.domain.models.account_notification import AccountNotificationGlobalSettings, AccountPlanNotificationSettings
from src.domain.models.account_rule import MonitoringPlanInput
from src.infrastructure.adapters.panzhi_extension import DETAIL_SOURCE, LIST_SOURCE
from src.infrastructure.persistence import account_notification_repository as notifications
from src.infrastructure.persistence.game_account_repository import (
    get_account_observation_source,
    list_account_observations,
    list_accounts,
)
from src.infrastructure.persistence.monitoring_plan_repository import create_plan, list_matches
from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.infrastructure.persistence.sqlite_runtime import SqliteRuntime
from src.services import panzhi_extension_ingest


ENDPOINT = "/api/collectors/panzhi/observations"
TOKEN = "fixture-only-extension-secret-00000"
ITEM = "TEST_EXTENSION_01"
LINK = f"https://www.pzds.com/goodsDetails/{ITEM}/6"


@pytest.fixture()
def receiver(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(tmp_path / "extension-receiver.sqlite3"))
    monkeypatch.delenv("APP_EXPECTED_DATABASE_FILE", raising=False)
    monkeypatch.delenv("APP_RUNTIME_MODE", raising=False)
    monkeypatch.setenv("PANZHI_EXTENSION_INGEST_TOKEN", TOKEN)
    app = FastAPI()
    app.state.sqlite_runtime = SqliteRuntime.from_environment()
    app.include_router(router)
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)), {
        "Authorization": f"Bearer {TOKEN}",
        "X-Panzhi-Database-Id": app.state.sqlite_runtime.database_id,
    }


def _listing(price="900.00", **changes):
    return {
        "商品编号": ITEM, "商品标题": "本地测试 2 件皮肤", "商品链接": LINK,
        "挂牌价格": price, "区服": "qq", "系统": "android", "皮肤数量": 2, "荣耀典藏": 1,
        **changes,
    }


def _body(key, stage, row, *, second=0):
    return {
        "submission_id": key, "captured_at": f"2026-12-03T01:00:{second:02d}Z", "stage": stage, "record": row,
    }


def _submit(receiver, *args, **kwargs):
    client, headers = receiver
    response = client.post(ENDPOINT, json=_body(*args, **kwargs), headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def test_independent_authenticated_observations_append_and_preserve_evidence(receiver):
    first_raw = _listing()
    first = _submit(receiver, "test:1:list", "list", first_raw)
    assert first["duplicate"] is False
    assert _submit(receiver, "test:1:list", "list", first_raw) == {**first, "duplicate": True}

    detail_raw = {
        "商品编号": ITEM, "挂牌价格": "910.00", "区服": None, "系统": None, "英雄数量": 56,
        "皮肤数量": 2, "荣耀典藏": 2, "已读取皮肤名称数": 1, "皮肤清单完整": True,
        "皮肤明细": [{"分类": "荣耀典藏", "名称": ["模拟皮肤"], "已拥有": 2, "分类总数": 10}],
        "分类数量差异": [{"分类": "荣耀典藏", "商品标题": 1, "资产区": 2}],
    }
    detail = _submit(receiver, "test:1:detail", "detail", detail_raw, second=1)
    accounts, count = list_accounts()
    assert count == 1
    current = accounts[0]
    assert current.id == detail["account_id"] == first["account_id"]
    assert current.observation_id == detail["observation_id"] != first["observation_id"]
    assert (current.price, current.server, current.os, current.hero_count) == (Decimal("900.00"), "qq", "android", 56)
    assert (current.honor_collection_count, current.skins_complete) == (None, False)
    assert list(current.field_conflicts) == ["honor_collection_count"]
    assert [skin.name for skin in current.skins] == ["模拟皮肤"]

    lowered = _submit(receiver, "test:2:list", "list", _listing("850.00", 皮肤数量=None), second=4)
    repeated = _submit(receiver, "test:3:list", "list", _listing("850.00", 皮肤数量=None), second=5)
    late = _submit(receiver, "test:late:list", "list", _listing("950.00"), second=2)
    assert len({first["observation_id"], detail["observation_id"], lowered["observation_id"],
                repeated["observation_id"], late["observation_id"]}) == 5
    latest = list_accounts()[0][0]
    assert latest.id == first["account_id"]
    assert (latest.price, latest.skin_count, latest.hero_count) == (Decimal("850.00"), 2, 56)

    history, observations = list_account_observations(current.id, 0, 10)
    assert observations == 5
    assert [record.price for record in history] == [950, 850, 850, 910, 900]
    saved_detail, observed_detail, original_detail = get_account_observation_source(current.id, detail["observation_id"])
    assert (saved_detail.capture_stage, saved_detail.source) == ("detail", DETAIL_SOURCE)
    assert saved_detail.captured_at == datetime(2026, 12, 3, 1, 0, 1, tzinfo=timezone.utc)
    assert json.loads(original_detail) == detail_raw
    assert (observed_detail.server, observed_detail.os, observed_detail.honor_collection_count) == (None, None, None)
    assert observed_detail.skins_complete is False
    assert observed_detail.field_conflicts["honor_collection_count"].values == {
        "分类数量差异.0.商品标题": 1, "分类数量差异.0.资产区": 2,
    }
    saved_list, observed_list, original_list = get_account_observation_source(current.id, first["observation_id"])
    assert (saved_list.capture_stage, saved_list.source) == ("list", LIST_SOURCE)
    assert json.loads(original_list) == first_raw
    assert observed_list.price == Decimal("900.00")


def test_ingest_keeps_filter_and_notification_events_during_delivery_pause(receiver):
    rule = {"type": "condition", "field": "price", "operator": "lte", "value": "950"}
    enabled_plan = create_plan(MonitoringPlanInput(name="本地通知筛选", rule=rule))
    other_plan = create_plan(MonitoringPlanInput(name="本地独立筛选", rule=rule))
    notifications.set_global_settings(AccountNotificationGlobalSettings(enabled=True))
    notifications.set_plan_settings(enabled_plan.id, AccountPlanNotificationSettings(enabled=True, notify_price_drop=True))
    notifications.set_delivery_paused(True)

    first = _submit(receiver, "events:first", "list", _listing(), second=1)
    decreased = _submit(receiver, "events:decrease", "list", _listing("850.00"), second=2)
    assert _submit(receiver, "events:decrease", "list", _listing("850.00"), second=2)["duplicate"]
    _submit(receiver, "events:repeated", "list", _listing("850.00"), second=3)
    _submit(receiver, "events:rebound", "list", _listing("900.00"), second=4)
    _submit(receiver, "events:decrease-again", "list", _listing("850.0"), second=5)
    for plan in (enabled_plan, other_plan):
        history = list_matches(plan.id, 0, 10)
        assert history.total == 5
        assert all(item.result == "match" for item in history.items)
    events, count = notifications.list_events(0, 10)
    assert count == 2
    assert {(event.event_type, event.observation_id, event.status) for event in events} == {
        ("first_match", first["observation_id"], "pending"),
        ("price_drop", decreased["observation_id"], "pending"),
    }
    assert notifications.claim_next_event() is None


def test_incomplete_ingest_follows_each_plan_policy_until_detail_supplies_the_skin(receiver):
    rule = {"type": "condition", "field": "skins", "operator": "any_of", "value": ["待确认皮肤"]}
    policy_results = {"reject": "no_match", "review": "review", "accept": "match"}
    plans = {
        policy: create_plan(MonitoringPlanInput(name=policy, rule=rule, unknown_policy=policy))
        for policy in policy_results
    }
    notifications.set_global_settings(AccountNotificationGlobalSettings(enabled=True))
    notifications.set_delivery_paused(True)
    for plan in plans.values():
        notifications.set_plan_settings(plan.id, AccountPlanNotificationSettings(enabled=True))

    first = _submit(receiver, "unknown:list", "list", _listing())
    detail = {
        "商品编号": ITEM, "皮肤数量": 2, "已读取皮肤名称数": 1, "皮肤清单完整": False,
        "皮肤明细": [{"分类": "史诗", "名称": ["已读取皮肤"], "已拥有": 2, "分类总数": 10}],
    }
    partial = _submit(receiver, "unknown:partial", "detail", detail, second=1)
    complete = _submit(receiver, "unknown:complete", "detail", {
        **detail, "已读取皮肤名称数": 2, "皮肤清单完整": True,
        "皮肤明细": [{"分类": "史诗", "名称": ["已读取皮肤", "待确认皮肤"], "已拥有": 2, "分类总数": 10}],
    }, second=2)

    for policy, plan in plans.items():
        history = list_matches(plan.id, 0, 10)
        assert [(row.observation_id, row.truth, row.result) for row in history.items] == [
            (complete["observation_id"], "true", "match"),
            (partial["observation_id"], "unknown", policy_results[policy]),
            (first["observation_id"], "unknown", policy_results[policy]),
        ]
    events, count = notifications.list_events(0, 10)
    assert count == 3
    assert {(event.plan_id, event.observation_id, event.event_type, event.status) for event in events} == {
        (plans["accept"].id, first["observation_id"], "first_match", "pending"),
        (plans["reject"].id, complete["observation_id"], "first_match", "pending"),
        (plans["review"].id, complete["observation_id"], "first_match", "pending"),
    }
    assert notifications.claim_next_event() is None


def test_complete_detail_can_fill_a_prior_partial_skin_list_without_discarding_valid_names(receiver):
    def details(*names):
        return {
            "商品编号": ITEM, "皮肤数量": 2, "已读取皮肤名称数": len(names), "皮肤清单完整": len(names) == 2,
            "皮肤明细": [{"分类": "史诗", "名称": list(names), "已拥有": 2, "分类总数": 10}],
        }

    _submit(receiver, "skins:list", "list", _listing())
    _submit(receiver, "skins:partial", "detail", details("原已见皮肤"), second=1)
    _submit(receiver, "skins:different", "detail", details("另一皮肤", "新皮肤"), second=2)
    partial = list_accounts()[0][0]
    assert partial.skins_complete is False
    assert [skin.name for skin in partial.skins] == ["原已见皮肤"]

    _submit(receiver, "skins:complete", "detail", details("原已见皮肤", "新皮肤"), second=3)
    complete = list_accounts()[0][0]
    assert complete.skins_complete is True
    assert [skin.name for skin in complete.skins] == ["原已见皮肤", "新皮肤"]


def test_receiver_rejects_unpaired_remote_mismatched_oversize_and_conflicting_submissions(receiver, monkeypatch):
    client, headers = receiver
    data = _body("test:unique", "list", _listing())
    assert client.post(ENDPOINT, json=data).status_code == 401
    assert client.post(ENDPOINT, json=data, headers={**headers, "X-Panzhi-Database-Id": "0" * 64}).status_code == 412
    assert client.post(ENDPOINT, json=data, headers={**headers, "Origin": "https://example.test"}).status_code == 403
    remote = TestClient(client.app, base_url="http://127.0.0.1", client=("192.0.2.1", 50000))
    assert remote.post(ENDPOINT, json=data, headers=headers).status_code == 403
    assert client.post(ENDPOINT, content=b" " * (MAX_OBSERVATION_BYTES + 1), headers=headers).status_code == 413
    assert client.post(ENDPOINT, json={**data, "captured_at": "2026-12-03T01:00:00"}, headers=headers).status_code == 422
    assert list_accounts()[1] == 0

    assert _submit(receiver, "test:unique", "list", _listing())["duplicate"] is False
    assert client.post(ENDPOINT, json={**data, "record": _listing("899.00")}, headers=headers).status_code == 409
    monkeypatch.setenv("PANZHI_EXTENSION_INGEST_TOKEN", "short")
    assert client.post(ENDPOINT, json=data, headers=headers).status_code == 503


def test_evaluation_failure_rolls_back_receipt_and_observation(receiver, monkeypatch):
    client, headers = receiver
    data = _body("transaction:rollback", "list", _listing())

    def fail_evaluation(*_args, **_kwargs):
        raise RuntimeError("isolated evaluation failure")

    with monkeypatch.context() as patch:
        patch.setattr(panzhi_extension_ingest, "evaluate_saved_accounts", fail_evaluation)
        failing = TestClient(client.app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000),
                             raise_server_exceptions=False)
        assert failing.post(ENDPOINT, json=data, headers=headers).status_code == 500
    with sqlite_connection() as conn:
        assert conn.execute("SELECT count(*) FROM panzhi_extension_receipts").fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM game_account_observations").fetchone()[0] == 0
    assert _submit(receiver, "transaction:rollback", "list", _listing())["duplicate"] is False
