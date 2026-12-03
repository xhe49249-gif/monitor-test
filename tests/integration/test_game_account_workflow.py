import csv
import json
from datetime import datetime, timezone
from decimal import Decimal
from io import StringIO
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.api import auth
from src.app import app
from src.infrastructure.persistence.sqlite_bootstrap import (
    GAME_ACCOUNT_MIGRATION_KEY,
    PANZHI_PREMIUM_SKINS_KEY,
    bootstrap_sqlite_storage,
)
from src.infrastructure.persistence.sqlite_connection import init_schema, sqlite_connection


ACCOUNTS = "/api/game-accounts"
PLANS = "/api/monitoring-plans"
CREDENTIALS = {"username": "workflow-admin", "password": "workflow-password"}


@pytest.fixture
def account_client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(tmp_path / "app.sqlite3"))
    monkeypatch.setattr(
        auth,
        "get_settings",
        lambda: SimpleNamespace(
            web_username=CREDENTIALS["username"],
            web_password=CREDENTIALS["password"],
            web_allowed_hosts="localhost",
        ),
    )
    with TestClient(app, base_url="http://localhost") as client:
        yield client


def _login(client):
    response = client.post("/auth/status", json=CREDENTIALS)
    assert response.status_code == 200, response.text


def _post(client, endpoint, payload):
    response = client.post(endpoint, json=payload)
    assert response.is_success, response.text
    return response.json()


def _condition(field, operator, value):
    return {"type": "condition", "field": field, "operator": operator, "value": value}


def _create_plan(client, name, rule, *, task_id=None):
    return _post(client, PLANS, {
        "name": name, "task_id": task_id, "unknown_policy": "review", "rule": rule,
    })


def _evaluate(client, plan, account):
    payload = _post(client, f"{PLANS}/{plan['id']}/evaluate", {"account_id": account["id"]})
    assert len(payload["items"]) == 1
    return payload["items"][0]


def test_skin_catalog_uses_latest_listings_and_matches_legacy_panzhi_spelling(account_client):
    client = account_client
    endpoint = f"{ACCOUNTS}/skin-catalog"
    assert client.get(endpoint).status_code == 401
    _login(client)
    old = {"platform": "panzhi", "platform_item_id": "first", "source": "panzhi:web:v1",
           "skins": [{"name": "英雄甲_皮肤甲 英雄乙_皮肤乙", "quality": "荣耀皮肤"}]}
    account = _post(client, ACCOUNTS, old)
    # The first listing is older than the selector's original 100-account page.
    rows = [{"platform": "pangxie", "platform_item_id": str(i),
             "skins": [{"name": "皮肤丙", "quality": "无双皮肤"}]} for i in range(101)]
    _post(client, f"{ACCOUNTS}/import", {"format": "json", "content": json.dumps(rows)})
    older = _post(client, ACCOUNTS, {"platform": "pangxie", "platform_item_id": "change",
                                    "skins": [{"name": "旧皮肤", "quality": "史诗"}]})
    _post(client, ACCOUNTS, {"platform": "pangxie", "platform_item_id": "change",
                             "skins": [{"name": "新皮肤", "quality": "史诗"}]})
    def catalog():
        return {g["quality"]: g["names"] for g in client.get(endpoint).json()}
    assert catalog() == {"荣耀典藏": ["皮肤乙", "皮肤甲"], "无双": ["皮肤丙"], "史诗": ["新皮肤"]}
    plan = _create_plan(client, "典藏皮肤", {"type": "and", "children": [
        _condition("skins", "all_of", ["皮肤甲", "皮肤乙"]), _condition("skin_qualities", "in", ["荣耀典藏"]),
    ]})
    assert _evaluate(client, plan, account)["result"] == "match"
    assert client.delete(f"{ACCOUNTS}/{older['id']}").status_code == 204
    assert "史诗" not in catalog()


def test_old_panzhi_premium_names_appear_in_picker_and_previously_evaluated_plan(account_client):
    client = account_client
    _login(client)
    old = {"platform": "panzhi", "platform_item_id": "P1", "source": "panzhi:web:v1",
           "description": "P1 号 【珍品无双】1 英雄甲_甲【珍品传说】1 英雄乙_乙【传说皮肤】1 英雄丙_丙",
           "skins": [{"quality": "传说", "name": "丙"}], "skins_complete": False}
    _post(client, f"{ACCOUNTS}/import", {"format": "json", "content": json.dumps([old], ensure_ascii=False)})
    plan = _create_plan(client, "包含珍品", _condition("skins", "all_of", ["甲", "乙"]))
    account = client.get(ACCOUNTS).json()["items"][0]
    assert _evaluate(client, plan, account)["result"] == "review"
    with sqlite_connection() as conn, conn:
        conn.execute("DELETE FROM app_metadata WHERE key=?", (PANZHI_PREMIUM_SKINS_KEY,))
    bootstrap_sqlite_storage()
    bootstrap_sqlite_storage()
    catalog = {g["quality"]: g["names"] for g in client.get(f"{ACCOUNTS}/skin-catalog").json()}
    assert catalog == {"珍品无双": ["甲"], "珍品传说": ["乙"], "传说": ["丙"]}
    assert client.get(f"{PLANS}/{plan['id']}/candidates").json()["total"] == 1
    recovered = client.get(f"{ACCOUNTS}/{account['id']}").json()
    assert (recovered["premium_wushuang_count"], recovered["premium_legendary_count"]) == (1, 1)
    with sqlite_connection() as conn:
        captures = conn.execute("SELECT received_at, raw_content FROM game_account_inputs ORDER BY id").fetchall()
        assert len(captures) == 2 and tuple(captures[0]) == tuple(captures[1])


def test_task_plans_match_same_account_independently_and_version_results(account_client):
    client = account_client
    assert client.get(ACCOUNTS).status_code == 401
    assert client.get(PLANS).status_code == 401
    _login(client)

    first_task = _post(client, "/api/tasks/", {
        "task_name": "Offline task A", "keyword": "demo", "enabled": False,
    })["task"]
    second_task = _post(client, "/api/tasks/", {
        "task_name": "Offline task B", "keyword": "demo", "enabled": False,
    })["task"]
    account = _post(client, ACCOUNTS, {
        "platform": "panzhi",
        "platform_item_id": "fixture-account",
        "title": "Offline test account",
        "price": "240.50",
        "server": "qq",
        "hero_count": 0,
        "skins_complete": True,
        "skins": [
            {"id": "skin-a", "name": "示例皮肤甲", "aliases": ["示例甲"]},
            {"id": "skin-b", "name": "示例皮肤乙"},
        ],
    })
    rule_a = {"type": "and", "children": [
        _condition("price", "range", {"min": 100, "max": 300}),
        {"type": "or", "children": [
            _condition("hero_count", "lte", 0),
            _condition("server", "in", ["wechat"]),
        ]},
        {"type": "not", "child": _condition("server", "in", ["wechat"])},
        _condition("skins", "all_of", ["示例甲", "skin-b"]),
    ]}
    rule_b = {"type": "and", "children": [
        _condition("price", "gte", 300),
        _condition("skins", "any_of", ["skin-a", "not-owned"]),
    ]}
    first = _create_plan(client, "方案甲", rule_a, task_id=first_task["id"])
    second = _create_plan(client, "方案乙", rule_b, task_id=second_task["id"])
    assert first["task_id"] != second["task_id"]

    old_match = _evaluate(client, first, account)
    assert (old_match["truth"], old_match["result"], old_match["version"]) == ("true", "match", 1)
    assert old_match["reasons"]
    failed = _evaluate(client, second, account)
    assert (failed["truth"], failed["result"]) == ("false", "no_match")

    replacement = _condition("skins", "all_of", ["skin-a", "not-owned"])
    response = client.put(f"{PLANS}/{first['id']}", json={
        "name": first["name"], "task_id": first_task["id"],
        "unknown_policy": "review", "rule": replacement,
    })
    assert response.is_success, response.text
    updated = response.json()
    assert updated["version"] == 2
    assert _evaluate(client, updated, account)["result"] == "no_match"

    history = client.get(f"{PLANS}/{first['id']}/matches")
    assert history.is_success, history.text
    records = history.json()["items"]
    assert {(row["version"], row["result"]) for row in records} == {
        (1, "match"), (2, "no_match"),
    }
    assert client.delete(f"/api/tasks/{first_task['id']}").is_success
    assert client.get(f"{PLANS}/{first['id']}").json()["task_id"] is None
    retained = client.get(f"{PLANS}/{first['id']}/matches").json()["items"]
    assert {row["task_id"] for row in retained} == {first_task["id"]}


def test_csv_and_json_import_distinguish_unknown_and_zero(account_client):
    client = account_client
    _login(client)
    csv_file = StringIO()
    writer = csv.writer(csv_file)
    writer.writerow(["platform", "platform_item_id", "title", "price", "hero_count", "skins"])
    writer.writerow(["xianyu", "same-id", "标题，包含逗号", "0.00", "0", "[]"])
    writer.writerow(["xianyu", "bad-id", "无效的数量", "20", "-1", "[]"])
    report = _post(client, f"{ACCOUNTS}/import", {"format": "csv", "content": csv_file.getvalue()})
    assert report["imported"] == 1
    assert len(report["errors"]) == 1 and report["errors"][0]["row"] == 3

    report = _post(client, f"{ACCOUNTS}/import", {
        "format": "json",
        "content": '[{"platform":"pangxie","platform_item_id":"same-id","hero_count":null}]',
    })
    assert report["imported"] == 1 and report["errors"] == []
    bad = client.post(f"{ACCOUNTS}/import", json={"format": "json", "content": "{invalid"})
    assert bad.status_code == 422

    result = client.get(ACCOUNTS).json()
    assert result["total"] == 2
    accounts = {record["platform"]: record for record in result["items"]}
    known = accounts["xianyu"]
    unknown = accounts["pangxie"]
    assert known["title"] == "标题，包含逗号"
    assert Decimal(str(known["price"])) == 0 and known["hero_count"] == 0
    assert unknown["price"] is None and unknown["hero_count"] is None
    plan = _create_plan(client, "明确为零", _condition("hero_count", "lte", 0))
    assert _evaluate(client, plan, known)["result"] == "match"
    review = _evaluate(client, plan, unknown)
    assert (review["truth"], review["result"]) == ("unknown", "review")

    # Editing and archiving a listing must leave earlier input and audit records intact.
    updated = client.put(f"{ACCOUNTS}/{known['id']}", json={
        "platform": "xianyu", "platform_item_id": "same-id", "price": "10.50",
    })
    assert updated.is_success, updated.text
    assert updated.json()["observation_id"] != known["observation_id"]
    assert client.delete(f"{ACCOUNTS}/{known['id']}").status_code == 204
    assert client.get(f"{ACCOUNTS}/{known['id']}").status_code == 404
    with sqlite_connection() as conn:
        raw_csv = conn.execute(
            "SELECT raw_content FROM game_account_inputs WHERE input_method = 'csv'"
        ).fetchone()[0]
        assert raw_csv == csv_file.getvalue().encode("utf-8")
        assert conn.execute(
            "SELECT count(*) FROM game_account_observations WHERE account_id = ?", (known["id"],)
        ).fetchone()[0] == 2
    saved_matches = client.get(f"{PLANS}/{plan['id']}/matches").json()["items"]
    previous_match = next(row for row in saved_matches if row["account_id"] == known["id"])
    assert previous_match["observation_id"] == known["observation_id"]


def test_account_search_accepts_platform_names_and_codes(account_client):
    client = account_client
    _login(client)
    platforms = [("闲鱼", "xianyu"), ("盼之", "panzhi"), ("螃蟹", "pangxie")]
    accounts = {}
    for name, code in platforms:
        account = _post(client, ACCOUNTS, {
            "platform": name, "platform_item_id": "fixture-id", "title": "示例商品",
        })
        assert account["platform"] == code
        accounts[code] = account["id"]

    for name, code in [*platforms, ("螃蟹账号", "pangxie")]:
        for query in (name, code.upper()):
            response = client.get(ACCOUNTS, params={"q": query})
            assert response.is_success, response.text
            page = response.json()
            assert page["total"] == 1
            assert [item["id"] for item in page["items"]] == [accounts[code]]

    title_match = _post(client, ACCOUNTS, {
        "platform": "xianyu", "platform_item_id": "title-match", "title": "曾在盼之挂牌",
    })
    id_match = _post(client, ACCOUNTS, {"platform": "xianyu", "platform_item_id": "盼之-123"})
    page = client.get(ACCOUNTS, params={"q": "盼之"}).json()
    assert page["total"] == 3
    assert {item["id"] for item in page["items"]} == {
        accounts["panzhi"], title_match["id"], id_match["id"],
    }


def test_dual_platform_search_filters_before_pagination(account_client):
    client = account_client
    assert client.post(f"{ACCOUNTS}/search", json={}).status_code == 401
    _login(client)

    shared = {
        "price": "120.123456789012345678",
        "server": "qq",
        "os": "ios",
        "skin_count": 15,
        "skins_complete": False,
    }
    panzhi = _post(client, ACCOUNTS, {
        **shared, "platform": "panzhi", "platform_item_id": "account-a", "title": "双平台甲",
        "skins": [{"name": "皮肤甲", "aliases": ["甲别名"], "quality": "传说"}],
    })
    crab = _post(client, ACCOUNTS, {
        **shared, "platform": "pangxie", "platform_item_id": "account-b", "title": "双平台乙",
        "skins": [{"name": "皮肤甲", "quality": "传说皮肤"}, {"id": "skin-b", "name": "皮肤乙"}],
    })
    unknown = _post(client, ACCOUNTS, {
        "platform": "pangxie", "platform_item_id": "unknown", "title": "双平台未知",
    })
    legacy = _post(client, ACCOUNTS, {
        **shared, "platform": "xianyu", "platform_item_id": "legacy", "title": "双平台旧记录",
        "skins": [{"name": "皮肤甲", "quality": "传说"}],
    })

    unfiltered = _post(client, f"{ACCOUNTS}/search", {})
    assert [item["id"] for item in unfiltered["items"]] == [unknown["id"], crab["id"], panzhi["id"]]
    assert legacy["id"] in {item["id"] for item in client.get(ACCOUNTS).json()["items"]}

    conditions = [
        _condition("price", "range", {"min": shared["price"], "max": shared["price"]}),
        _condition("server", "in", ["QQ"]),
        _condition("os", "in", ["ios"]),
        _condition("skin_count", "range", {"min": 15}),
        _condition("skin_qualities", "in", ["传说", "传说皮肤"]),
        _condition("skins", "any_of", ["皮肤甲", "不存在的皮肤"]),
    ]
    page = _post(client, f"{ACCOUNTS}/search", {"conditions": conditions, "limit": 1})
    assert page["total"] == 2
    assert [item["id"] for item in page["items"]] == [crab["id"]]

    next_page = _post(client, f"{ACCOUNTS}/search", {"conditions": conditions, "offset": 1, "limit": 1})
    assert next_page["total"] == 2
    assert [item["id"] for item in next_page["items"]] == [panzhi["id"]]

    all_skins = _post(client, f"{ACCOUNTS}/search", {
        "conditions": [*conditions[:-1], _condition("skins", "all_of", ["皮肤甲", "skin-b"])],
    })
    assert [item["id"] for item in all_skins["items"]] == [crab["id"]]

    by_platform = _post(client, f"{ACCOUNTS}/search", {
        "platform": "panzhi", "q": "盼之", "conditions": [_condition("skins", "all_of", ["甲别名"])],
    })
    assert [item["id"] for item in by_platform["items"]] == [panzhi["id"]]


@pytest.mark.parametrize("params", [
    {"platform": "xianyu"},
    {"conditions": [_condition("hero_count", "gte", 1)]},
    {"conditions": [_condition("price", "range", {"min": "900", "max": "100"})]},
])
def test_dual_platform_search_rejects_unsupported_platforms_and_invalid_conditions(account_client, params):
    client = account_client
    _login(client)

    assert client.post(f"{ACCOUNTS}/search", json=params).status_code == 422


def test_csv_import_distinguishes_signed_counts_from_invalid_or_missing_counts(account_client):
    client = account_client
    _login(client)
    report = _post(client, f"{ACCOUNTS}/import", {
        "format": "csv",
        "content": (
            "platform,platform_item_id,skin_count,hero_count\n"
            "xianyu,positive,7,+12\n"
            "xianyu,zero,0,0\n"
            "xianyu,negative,-1,-2\n"
            "xianyu,fraction,1.5,2.5\n"
            "xianyu,unknown,,\n"
        ),
    })
    assert report["imported"] == 3
    errors = {error["row"]: error["message"] for error in report["errors"]}
    assert set(errors) == {4, 5}
    for field in ("skin_count", "hero_count"):
        assert f"{field} 不能小于 0" in errors[4]
        assert f"{field} Input should be a valid integer" in errors[5]

    accounts = {
        item["platform_item_id"]: (item["skin_count"], item["hero_count"])
        for item in client.get(ACCOUNTS).json()["items"]
    }
    assert accounts == {"positive": (7, 12), "zero": (0, 0), "unknown": (None, None)}


def test_panzhi_import_preserves_inputs_and_evaluated_observations(account_client):
    client = account_client
    _login(client)
    rejected = client.post(f"{ACCOUNTS}/import", json={
        "format": "csv", "adapter": "panzhi", "content": "title\n合成挂牌\n",
    })
    assert rejected.status_code == 422
    assert client.get(ACCOUNTS).json()["total"] == 0

    item_id = "009007199254740993"
    unrelated = _post(client, ACCOUNTS, {
        "platform": "xianyu", "platform_item_id": item_id, "title": "另一平台商品",
    })
    plan = _create_plan(client, "盼之测试方案", {
        "type": "and", "children": [
            _condition("platform", "in", ["panzhi"]),
            _condition("price", "lte", 1300),
            _condition("skins", "all_of", ["合成皮肤甲"]),
        ],
    })

    initial = {
        "商品编号": item_id,
        "商品标题": "合成挂牌",
        "挂牌价格": "￥1,234.50",
        "区服": "安卓QQ143区",
        "皮肤数量": 12,
        "无双": 0,
        "珍品无双": 1,
        "珍品传说": 2,
        "星传说": 3,
        "皮肤明细": {"珍品无双": ["合成皮肤甲"]},
        "皮肤清单完整": False,
        "发布时间": "2026-12-01T12:34:56.456700+08:00",
        "商品状态": "在售",
        "额外原始字段": {"示例来源": "本地合成"},
    }
    first_content = "\ufeff" + json.dumps(
        [initial, {"商品标题": "无编号的商品"}], ensure_ascii=False, indent=2
    ) + "\n"
    report = _post(client, f"{ACCOUNTS}/import", {
        "format": "json", "adapter": "panzhi", "content": first_content,
    })
    assert report["imported"] == 1
    assert [error["row"] for error in report["errors"]] == [2]
    assert "商品编号" in report["errors"][0]["message"]
    page = client.get(ACCOUNTS).json()
    assert page["total"] == 2
    account = next(item for item in page["items"] if item["platform"] == "panzhi")
    assert account["id"] != unrelated["id"]
    assert (account["platform_item_id"], account["input_method"], account["source"]) == (
        item_id, "json", "panzhi:offline:v1",
    )
    assert (account["server"], account["os"], account["status"]) == ("qq", "android", "active")
    assert (account["wushuang_count"], account["premium_wushuang_count"]) == (0, 1)
    assert (account["premium_legendary_count"], account["star_legendary_count"]) == (2, 3)
    assert account["legendary_count"] is None
    assert Decimal(account["price"]) == Decimal("1234.50")
    assert account["published_at"] == initial["发布时间"]
    original_match = _evaluate(client, plan, account)
    assert (original_match["result"], original_match["observation_id"]) == (
        "match", account["observation_id"],
    )

    replacement = {**initial, "挂牌价格": "1500.00 元", "商品状态": "已售"}
    second_content = json.dumps(replacement, ensure_ascii=False)
    assert _post(client, f"{ACCOUNTS}/import", {
        "format": "json", "adapter": "panzhi", "content": second_content,
    }) == {"imported": 1, "errors": []}
    latest = client.get(f"{ACCOUNTS}/{account['id']}").json()
    assert latest["platform_item_id"] == item_id
    assert latest["observation_id"] != account["observation_id"]
    assert latest["status"] == "sold"
    assert client.get(ACCOUNTS).json()["total"] == 2
    assert _evaluate(client, plan, latest)["result"] == "no_match"

    history = client.get(f"{PLANS}/{plan['id']}/matches").json()["items"]
    assert [(row["observation_id"], row["result"]) for row in history] == [
        (latest["observation_id"], "no_match"), (account["observation_id"], "match"),
    ]
    with sqlite_connection() as conn:
        rows = conn.execute(
            """SELECT input.raw_content, observation.payload_json, observation.input_row
               FROM game_account_observations observation
               JOIN game_account_inputs input ON input.id = observation.input_id
               WHERE observation.account_id = ? ORDER BY observation.id""",
            (account["id"],),
        ).fetchall()
    assert [row["raw_content"] for row in rows] == [
        first_content.encode("utf-8"), second_content.encode("utf-8"),
    ]
    assert [row["input_row"] for row in rows] == [1, 1]
    snapshots = [json.loads(row["payload_json"]) for row in rows]
    assert [snapshot["status"] for snapshot in snapshots] == ["active", "sold"]
    assert {snapshot["source"] for snapshot in snapshots} == {"panzhi:offline:v1"}


def test_existing_account_edit_keeps_omitted_counts_and_accepts_explicit_null(account_client):
    client = account_client
    _login(client)
    report = _post(client, f"{ACCOUNTS}/import", {
        "format": "json", "adapter": "panzhi", "content": json.dumps({
            "商品编号": "fixture-edit", "商品标题": "编辑前",
            "珍品无双": 5, "珍品传说": 0, "星传说": 8,
        }),
    })
    assert report == {"imported": 1, "errors": []}
    account = client.get(ACCOUNTS).json()["items"][0]
    edit = {"platform": "panzhi", "platform_item_id": "fixture-edit", "title": "编辑后"}
    response = client.put(f"{ACCOUNTS}/{account['id']}", json=edit)
    assert response.is_success, response.text
    latest = response.json()
    assert latest["title"] == "编辑后"
    assert latest["premium_wushuang_count"] == 5
    assert latest["premium_legendary_count"] == 0
    assert latest["star_legendary_count"] == 8

    response = client.put(f"{ACCOUNTS}/{account['id']}", json={**edit, "premium_wushuang_count": None})
    assert response.is_success, response.text
    latest = response.json()
    assert latest["premium_wushuang_count"] is None
    assert latest["premium_legendary_count"] == 0
    assert latest["star_legendary_count"] == 8


def test_xianyu_imports_legacy_and_raw_records_with_provenance_and_observations(account_client):
    client = account_client
    _login(client)
    item_id = "009007199254740993"
    other = _post(client, ACCOUNTS, {
        "platform": "panzhi", "platform_item_id": item_id, "title": "其他平台的商品",
    })
    budget_plan = _create_plan(client, "闲鱼预算", {
        "type": "and", "children": [
            _condition("platform", "in", ["xianyu"]), _condition("price", "lte", 1000),
        ],
    })
    server_plan = _create_plan(client, "游戏区服核实", _condition("server", "in", ["qq", "wechat"]))

    listing_url = "https://example.test/listings/synthetic"
    images = ["https://example.test/listings/first.jpg", "https://example.test/listings/second.jpg"]
    legacy = {
        "爬取时间": "2026-12-01T14:00:00",
        "商品信息": {
            "商品ID": item_id,
            "商品标题": "合成挂牌（安卓QQ）",
            "商品描述": "用户另行提供的商品描述",
            "当前售价": "¥1,234.56",
            "商品原价": "¥1.00",
            "发货地区": "QQ／微信自提点",
            "商品链接": listing_url,
            "商品主图链接": images[0],
            "商品图片列表": images,
            "发布时间": "2026-12-01 13:21",
        },
        "额外原始字段": {"备注": "合成离线样本"},
    }
    legacy_line = json.dumps(legacy, ensure_ascii=False)
    invalid_line = '{"商品信息":{"商品标题":"缺少商品 ID"}}'
    legacy_content = f"\ufeff{legacy_line}\r\n\r\n{invalid_line}\r\n"
    report = _post(client, f"{ACCOUNTS}/import", {
        "format": "jsonl", "adapter": "xianyu", "content": legacy_content,
    })
    assert report["imported"] == 1
    assert [error["row"] for error in report["errors"]] == [3]
    assert "商品ID" in report["errors"][0]["message"]
    page = client.get(ACCOUNTS).json()
    assert page["total"] == 2
    first = next(item for item in page["items"] if item["platform"] == "xianyu")
    assert first["id"] != other["id"]
    assert (first["platform_item_id"], first["input_method"], first["source"]) == (
        item_id, "json", "xianyu:offline:v1",
    )
    assert first["title"] == legacy["商品信息"]["商品标题"]
    assert first["description"] == legacy["商品信息"]["商品描述"]
    assert Decimal(first["price"]) == Decimal("1234.56")
    assert (first["url"], first["image_urls"]) == (listing_url, images)
    assert first["shipping_region"] == legacy["商品信息"]["发货地区"]
    assert first["published_at_text"] == legacy["商品信息"]["发布时间"]
    assert datetime.fromisoformat(first["published_at"]) == datetime(2026, 12, 1, 13, 21)
    assert {field: first["field_sources"][field] for field in ("price", "shipping_region", "description")} == {
        "price": ["商品信息.当前售价"],
        "shipping_region": ["商品信息.发货地区"],
        "description": ["商品信息.商品描述"],
    }
    assert {"server", "os"}.isdisjoint(first["field_sources"])
    unknown_fields = ("server", "os", "skin_count", "hero_count", "skins", "skins_complete", "status")
    assert all(first[field] is None for field in unknown_fields)
    assert _evaluate(client, budget_plan, first)["result"] == "no_match"
    assert _evaluate(client, server_plan, first)["result"] == "review"

    epoch_ms = "1796102474567"
    raw_row = {"data": {"item": {"main": {
        "exContent": {
            "itemId": item_id, "title": "合成挂牌（苹果微信）", "area": "微信自提点",
            "price": [{"text": "当前价"}, {"text": "¥"}, {"text": "0.00"}],
            "oriPrice": "¥2000", "picUrl": images[0],
        },
        "clickParam": {"args": {"publishTime": epoch_ms}},
        "targetUrl": listing_url,
    }}}}
    raw_content = json.dumps({"data": {"resultList": [raw_row]}}, ensure_ascii=False, indent=2)
    assert _post(client, f"{ACCOUNTS}/import", {
        "format": "json", "adapter": "xianyu", "content": raw_content,
    }) == {"imported": 1, "errors": []}
    latest = client.get(f"{ACCOUNTS}/{first['id']}").json()
    assert client.get(ACCOUNTS).json()["total"] == 2
    assert latest["platform_item_id"] == item_id
    assert latest["observation_id"] != first["observation_id"]
    assert Decimal(latest["price"]) == Decimal("0.00")
    assert latest["description"] is None
    assert latest["image_urls"] == [images[0]]
    assert latest["published_at_text"] == epoch_ms
    assert datetime.fromisoformat(latest["published_at"]) == datetime(
        2026, 12, 1, 5, 21, 14, 567000, tzinfo=timezone.utc,
    )
    assert all(latest[field] is None for field in unknown_fields)
    assert any(path.endswith("exContent.price") for path in latest["field_sources"]["price"])
    assert any(path.endswith("args.publishTime") for path in latest["field_sources"]["published_at"])
    assert _evaluate(client, budget_plan, latest)["result"] == "match"

    history = client.get(f"{PLANS}/{budget_plan['id']}/matches").json()["items"]
    assert [(row["observation_id"], row["result"]) for row in history] == [
        (latest["observation_id"], "match"), (first["observation_id"], "no_match"),
    ]
    with sqlite_connection() as conn:
        rows = conn.execute(
            """SELECT input.raw_content, observation.payload_json, observation.input_row
               FROM game_account_observations observation
               JOIN game_account_inputs input ON input.id = observation.input_id
               WHERE observation.account_id = ? ORDER BY observation.id""",
            (first["id"],),
        ).fetchall()
    assert [row["raw_content"] for row in rows] == [legacy_content.encode("utf-8"), raw_content.encode("utf-8")]
    assert [row["input_row"] for row in rows] == [1, 1]
    snapshots = [json.loads(row["payload_json"]) for row in rows]
    assert [Decimal(snapshot["price"]) for snapshot in snapshots] == [Decimal("1234.56"), Decimal("0.00")]
    assert [snapshot["field_sources"] for snapshot in snapshots] == [first["field_sources"], latest["field_sources"]]


def test_xianyu_syntax_error_does_not_save_earlier_jsonl_lines(account_client):
    client = account_client
    _login(client)
    response = client.post(f"{ACCOUNTS}/import", json={
        "format": "jsonl", "adapter": "xianyu", "content": '{"商品ID":"first"}\n\n{"商品ID": "',
    })

    assert response.status_code == 422
    assert "第 3 行第" in response.json()["detail"]
    assert client.get(ACCOUNTS).json()["total"] == 0


def test_xianyu_manual_edit_retains_unmodified_import_provenance(account_client):
    client = account_client
    _login(client)
    _post(client, f"{ACCOUNTS}/import", {
        "format": "json", "adapter": "xianyu", "content": json.dumps({
            "商品ID": "edit", "商品标题": "合成商品", "当前售价": "100",
            "发货地区": "深圳", "商品主图链接": "https://example.test/image.png",
            "发布时间": "2026-12-01 13:21",
        }),
    })
    before = client.get(ACCOUNTS).json()["items"][0]
    # Old edit clients do not include image_urls, shipping_region or import provenance.
    edit = {
        "platform": "xianyu", "platform_item_id": "edit", "title": before["title"],
        "price": "90", "published_at": before["published_at"],
    }
    response = client.put(f"{ACCOUNTS}/{before['id']}", json=edit)
    assert response.is_success, response.text
    updated = response.json()
    assert updated["field_sources"] == {
        key: value for key, value in before["field_sources"].items() if key != "price"
    }
    assert updated["published_at_text"] == before["published_at_text"]
    assert (updated["shipping_region"], updated["image_urls"]) == (before["shipping_region"], before["image_urls"])

    response = client.put(f"{ACCOUNTS}/{before['id']}", json={**edit, "published_at": None})
    assert response.is_success, response.text
    after = response.json()
    assert after["published_at_text"] is None
    assert {"published_at", "published_at_text"}.isdisjoint(after["field_sources"])


def test_crab_import_records_conflicts_and_keeps_each_observation(account_client, fixtures_dir):
    client = account_client
    _login(client)
    original = (fixtures_dir / "crab_public_detail_sample.json").read_bytes()
    sample = json.loads(original)
    item_id = "2536123685438431400"
    other = _post(client, ACCOUNTS, {"platform": "panzhi", "platform_item_id": item_id})
    budget = _create_plan(client, "螃蟹挂牌预算", {
        "type": "and", "children": [
            _condition("price", "lte", 6014),
            _condition("wushuang_count", "lte", 0),
            _condition("skins", "all_of", ["马超无双飞将"]),
        ],
    })
    epic = _create_plan(client, "核对史诗计数", _condition("epic_count", "lte", 200))
    assert _post(client, f"{ACCOUNTS}/import", {
        "format": "json", "adapter": "crab", "content": original.decode("utf-8"),
    }) == {"imported": 1, "errors": []}

    first = next(item for item in client.get(ACCOUNTS).json()["items"] if item["platform"] == "pangxie")
    assert first["id"] != other["id"]
    assert (first["platform_item_id"], first["display_code"]) == (item_id, "WKILS1224")
    assert (first["input_method"], first["source"]) == ("json", "pangxie:offline:v1")
    assert Decimal(first["price"]) == Decimal("6014")
    assert (first["server"], first["os"]) == ("qq", "ios")
    assert first["wushuang_count"] == first["premium_legendary_count"] == 0
    assert first["skins_complete"] is False
    assert first["published_at_text"] == "3分钟内发布"
    assert first["published_at"] is first["status"] is first["epic_count"] is None
    epic_sources = {"raw.summary_excerpt": 185, "raw.skin_groups.5.owned": 184}
    assert first["field_conflicts"]["epic_count"] == {
        "values": epic_sources, "reason": "商品简介与验号报告的史诗皮肤数量不一致。",
    }
    assert set(first["field_sources"]["epic_count"]) == set(epic_sources)
    assert _evaluate(client, budget, first)["result"] == "match"
    epic_match = _evaluate(client, epic, first)
    assert (epic_match["truth"], epic_match["result"]) == ("unknown", "review")

    sample["raw"]["price_text"] = "￥6,014.01"
    second_content = json.dumps(sample, ensure_ascii=False, indent=2)
    assert _post(client, f"{ACCOUNTS}/import", {
        "format": "json", "adapter": "crab", "content": second_content,
    }) == {"imported": 1, "errors": []}
    latest = client.get(f"{ACCOUNTS}/{first['id']}").json()
    assert client.get(ACCOUNTS).json()["total"] == 2
    assert latest["observation_id"] != first["observation_id"]
    assert Decimal(latest["price"]) == Decimal("6014.01")
    assert latest["field_conflicts"] == first["field_conflicts"]
    assert _evaluate(client, budget, latest)["result"] == "no_match"

    history = client.get(f"{PLANS}/{budget['id']}/matches").json()["items"]
    assert [(row["observation_id"], row["result"]) for row in history] == [
        (latest["observation_id"], "no_match"), (first["observation_id"], "match"),
    ]
    with sqlite_connection() as conn:
        rows = conn.execute(
            """SELECT input.raw_content, observation.payload_json, observation.input_row
               FROM game_account_observations observation
               JOIN game_account_inputs input ON input.id = observation.input_id
               WHERE observation.account_id = ? ORDER BY observation.id""",
            (first["id"],),
        ).fetchall()
    assert [row["raw_content"] for row in rows] == [original, second_content.encode("utf-8")]
    assert [row["input_row"] for row in rows] == [1, 1]
    snapshots = [json.loads(row["payload_json"]) for row in rows]
    assert [Decimal(snapshot["price"]) for snapshot in snapshots] == [Decimal("6014"), Decimal("6014.01")]
    assert all(snapshot["field_conflicts"] == first["field_conflicts"] for snapshot in snapshots)


def test_crab_manual_edit_preserves_unmodified_display_code_and_conflict(account_client, fixtures_dir):
    client = account_client
    _login(client)
    _post(client, f"{ACCOUNTS}/import", {
        "format": "json", "adapter": "crab",
        "content": (fixtures_dir / "crab_public_detail_sample.json").read_text(encoding="utf-8"),
    })
    first = client.get(ACCOUNTS).json()["items"][0]
    edit = {"platform": "pangxie", "platform_item_id": first["platform_item_id"], "title": "手工标题"}
    preserved = client.put(f"{ACCOUNTS}/{first['id']}", json=edit)
    assert preserved.is_success, preserved.text
    assert preserved.json()["display_code"] == first["display_code"]
    assert preserved.json()["field_conflicts"] == first["field_conflicts"]

    resolved = client.put(f"{ACCOUNTS}/{first['id']}", json={**edit, "epic_count": 184})
    assert resolved.is_success, resolved.text
    account = resolved.json()
    assert account["epic_count"] == 184
    assert account["field_conflicts"] is None
    assert "epic_count" not in account["field_sources"]
    with sqlite_connection() as conn:
        original = conn.execute(
            "SELECT payload_json FROM game_account_observations WHERE id = ?", (first["observation_id"],)
        ).fetchone()[0]
    assert json.loads(original)["field_conflicts"] == first["field_conflicts"]


def test_dual_platform_import_scope_keeps_valid_rows_and_rejects_legacy_adapter(account_client):
    client = account_client
    _login(client)
    scoped = {"format": "json", "supported_platforms_only": True}
    legacy = client.post(f"{ACCOUNTS}/import", json={**scoped, "adapter": "xianyu", "content": "{}"})
    assert legacy.status_code == 422
    report = _post(client, f"{ACCOUNTS}/import", {**scoped, "content": json.dumps([
        {"platform": "盼之", "platform_item_id": "confirmed"},
        {"platform": "xianyu", "platform_item_id": "legacy"},
        {"title": "缺少平台"},
    ])})
    assert report["imported"] == 1
    assert [error["row"] for error in report["errors"]] == [2, 3]
    assert client.get(ACCOUNTS).json()["total"] == 1


def test_observation_history_keeps_exact_price_and_scopes_original_record(account_client):
    client = account_client
    assert client.get(f"{ACCOUNTS}/1/observations").status_code == 401
    _login(client)
    original = '{"platform":"panzhi","platform_item_id":"history","price":1234.567890123456789}'
    other = '{"platform":"pangxie","platform_item_id":"other","description":"unrelated"}'
    batch = {"format": "json", "supported_platforms_only": True}
    _post(client, f"{ACCOUNTS}/import", {**batch, "content": f"\ufeff[\n  {other},\n  {original}\n]"})
    records = {item["platform_item_id"]: item for item in client.get(ACCOUNTS).json()["items"]}
    account_id = records["history"]["id"]
    old_observation_id = records["history"]["observation_id"]
    later = '{"platform":"panzhi","platform_item_id":"history","price":0,"url":"https://example.test/item"}'
    _post(client, f"{ACCOUNTS}/import", {**batch, "content": later})

    endpoint = f"{ACCOUNTS}/{account_id}/observations"
    first_page = client.get(endpoint, params={"limit": 1}).json()
    next_page = client.get(endpoint, params={"offset": 1, "limit": 1}).json()
    assert first_page["total"] == next_page["total"] == 2
    assert first_page["items"][0]["price"] == "0"
    assert first_page["items"][0]["url"] == "https://example.test/item"
    old_observation = next_page["items"][0]
    assert old_observation["observation_id"] == old_observation_id
    assert old_observation["input_row"] == 2
    assert old_observation["price"] == "1234.567890123456789"
    original_response = client.get(f"{endpoint}/{old_observation_id}/raw").json()
    assert original_response["raw_content"] == original
    assert original_response["raw_format"] == "json"
    assert client.get(f"{ACCOUNTS}/{records['other']['id']}/observations/{old_observation_id}/raw").status_code == 404


def test_observation_source_extracts_multiline_csv_and_survives_archiving(account_client):
    client = account_client
    _login(client)
    header = "\ufeffplatform,platform_item_id,title,description\r\n"
    expected = 'panzhi,second,选中的商品,"含逗号,\r\n以及换行"\r\n'
    report = _post(client, f"{ACCOUNTS}/import", {
        "format": "csv", "content": header + 'pangxie,first,另一商品,"第一\r\n第二行"\r\n' + expected,
        "supported_platforms_only": True,
    })
    assert report == {"imported": 2, "errors": []}
    item = next(item for item in client.get(ACCOUNTS).json()["items"] if item["platform_item_id"] == "second")
    assert client.delete(f"{ACCOUNTS}/{item['id']}").status_code == 204
    source = client.get(f"{ACCOUNTS}/{item['id']}/observations/{item['observation_id']}/raw").json()
    assert source["input_row"] == 4 and source["raw_format"] == "csv"
    assert source["raw_content"] == header + expected


def test_account_migration_preserves_existing_result_and_price_data(tmp_path):
    path = str(tmp_path / "baseline.sqlite3")
    with sqlite_connection(path) as conn, conn:
        init_schema(conn)
        conn.executemany("INSERT INTO app_metadata(key, value) VALUES (?, ?)", [
            ("migration:keyword_tasks", "done"), ("sequence:task_id", "18"),
            ("bootstrap:legacy_tasks", "done"), ("bootstrap:legacy_results", "done"),
            ("bootstrap:legacy_price_snapshots", "done"),
        ])
        conn.execute(
            """INSERT INTO tasks (
                id, task_name, enabled, keyword, max_pages, personal_only, account_strategy,
                free_shipping, keyword_rules_json, is_running
            ) VALUES (18, 'task', 0, 'demo', 1, 0, 'auto', 0, '["demo"]', 0)"""
        )
        conn.execute(
            """INSERT INTO result_items (
                result_filename, keyword, task_name, crawl_time, link_unique_key,
                is_recommended, keyword_hit_count, raw_json
            ) VALUES ('demo.jsonl', 'demo', 'task', '2026-01-01', 'old-item', 0, 0, '{}')"""
        )
        conn.execute(
            """INSERT INTO price_snapshots (
                keyword_slug, keyword, task_name, snapshot_time, snapshot_day, run_id,
                item_id, price, tags_json
            ) VALUES ('demo', 'demo', 'task', '2026-01-01', '2026-01-01', 'old', 'old-item', 42, '[]')"""
        )

    bootstrap_sqlite_storage(path)
    bootstrap_sqlite_storage(path)
    with sqlite_connection(path) as conn:
        assert conn.execute(
            "SELECT value FROM app_metadata WHERE key = ?", (GAME_ACCOUNT_MIGRATION_KEY,)
        ).fetchone()[0] == "done"
        assert conn.execute("SELECT raw_json FROM result_items").fetchone()[0] == "{}"
        assert conn.execute("SELECT price FROM price_snapshots").fetchone()[0] == 42
        assert conn.execute(
            "SELECT value FROM app_metadata WHERE key = 'sequence:task_id'"
        ).fetchone()[0] == "18"
        assert conn.execute("SELECT keyword_rules_json FROM tasks WHERE id = 18").fetchone()[0] == '["demo"]'
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        assert {"game_accounts", "monitoring_plans"} <= names
