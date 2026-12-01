import asyncio
import importlib
import json
from collections import deque
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from src.api import auth
from src.services import account_notification_delivery as delivery


app_module = importlib.import_module("src.app")
NOTIFICATIONS = "/api/account-notifications"
ACCOUNTS = "/api/game-accounts"
CREDENTIALS = {"username": "notification-test", "password": "isolated-test-password"}


@pytest.fixture
def mock_bark():
    calls = []
    statuses = deque()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(statuses.popleft() if statuses else 200)
            self.end_headers()

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}/push", calls=calls, statuses=statuses)
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def local_app(tmp_path, monkeypatch, mock_bark):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(tmp_path / "notifications.sqlite3"))
    monkeypatch.setattr(auth, "get_settings", lambda: SimpleNamespace(
        web_username=CREDENTIALS["username"], web_password=CREDENTIALS["password"], web_allowed_hosts="localhost",
    ))
    monkeypatch.setattr(delivery, "load_notification_settings", lambda: SimpleNamespace(bark_url=mock_bark.url))

    async def controlled_worker():
        await asyncio.Event().wait()

    # Drive delivery explicitly to make requests deterministic while still using the mock HTTP server.
    monkeypatch.setattr(app_module, "run_account_notification_worker", controlled_worker)

    @contextmanager
    def session():
        with TestClient(app_module.app, base_url="http://localhost") as client:
            assert client.post("/auth/status", json=CREDENTIALS).status_code == 200
            yield client

    return session


def _put(client, path, data):
    response = client.put(path, json=data)
    assert response.status_code == 200, response.text
    return response.json()


def _plan(client, name, notification_settings, rule=None):
    response = client.post("/api/monitoring-plans", json={
        "name": name, "rule": rule or {"type": "condition", "field": "price", "operator": "lte", "value": "2000"},
    })
    assert response.status_code == 201, response.text
    plan_id = response.json()["id"]
    _put(client, f"{NOTIFICATIONS}/plans/{plan_id}", notification_settings)
    return plan_id


def _record(item_id, price, **changes):
    return {
        "platform": "panzhi", "platform_item_id": item_id, "title": f"合成账号 {item_id}",
        "url": "https://example.test/listing", "price": price, "server": "qq", "os": "ios",
        "skin_count": 15, "skins": [{"name": "合成指定皮肤"}], **changes,
    }


def _import(client, *records):
    response = client.post(f"{ACCOUNTS}/import", json={
        "format": "json", "content": json.dumps(records, ensure_ascii=False), "supported_platforms_only": True,
    })
    assert response.status_code == 200, response.text
    assert response.json() == {"imported": len(records), "errors": []}


def _events(client):
    response = client.get(f"{NOTIFICATIONS}/events")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _deliver():
    asyncio.run(delivery.deliver_pending_account_notifications())


def test_panzhi_collection_baseline_rechecks_and_notifies_once(local_app, mock_bark, monkeypatch):
    from src.services import panzhi_collection as collector

    prices = {"A1": 800, "B2": 600}
    visible = ["A1"]

    def public_page(_session, url):
        if url == collector.LIST_URL:
            return "".join(f'<a href="/goodsDetails/{item}/6?from=list">挂牌</a>' for item in visible)
        item = url.split("/")[-2]
        return (
            f'<meta name="description" content="王者荣耀，商品编号{item}，售价：{prices[item]}，">'
            f'<h1>{item} 号 商品</h1><span>{item} 号 【区服】苹果QQ【皮肤数量】12</span>'
        )

    monkeypatch.setattr(collector, "_page", public_page)
    endpoint = "/api/collectors/panzhi"
    with local_app() as client:
        plan = _plan(client, "价格监控", {"enabled": True, "notify_price_drop": True, "min_drop_amount": "30"})
        _put(client, f"{NOTIFICATIONS}/settings", {"enabled": True})
        _put(client, endpoint, {"enabled": True, "interval_minutes": 10})
        first = collector.collect(scheduled=True)["last"]
        assert first["added"] == 1 and first["errors"] == []
        assert collector.collect(scheduled=True) is None
        assert _events(client) == []
        visible[:] = ["B2"]
        prices["A1"] = 700
        second = collector.collect()["last"]
        assert (second["added"], second["updated"], second["rechecked"]) == (1, 1, 1)
        third = collector.collect()["last"]
        assert third["unchanged"] == 2
        page = client.get(ACCOUNTS).json()
        assert page["total"] == 2
        assert all(item["first_seen_at"] and item["server"] == "qq" and item["skin_count"] == 12 for item in page["items"])
        _deliver()
        assert {(event["plan_id"], event["event_type"]) for event in _events(client)} == {
            (plan, "first_match"), (plan, "price_drop"),
        }
        assert len(mock_bark.calls) == 2
        visible.clear()
        failed = collector.collect()
        assert failed["last"]["errors"] and not failed["running"]
        assert client.get(ACCOUNTS).json()["total"] == 2


def test_full_inventory_resumes_across_pages_and_matches_before_pagination(local_app, monkeypatch):
    from src.services import panzhi_collection as collector
    endpoint, plans = "/api/collectors/panzhi", "/api/monitoring-plans"
    verified = False
    read = []

    def browse(*, interactive, on_items, on_status):
        assert interactive
        on_items([f"A{i}" for i in range(10)])
        if not verified:
            raise collector.VerificationNeeded("需要人工验证")
        on_items([f"A{i}" for i in range(8, 22)])
        on_items([f"A{i}" for i in range(20, 36)])

    def detail(session, url):
        item = url.split("/")[-2]
        read.append(item)
        price = 100 if item in ("A31", "A35") else 4000
        return f'<meta name="description" content="王者荣耀，商品编号{item}，售价：{price}元"><h1>{item}</h1>'

    monkeypatch.setattr(collector, "browse_inventory", browse)
    monkeypatch.setattr(collector, "_page", detail)
    monkeypatch.setattr(collector, "ITEM_DELAY", 0)
    with local_app() as client:
        def run():
            assert client.post(endpoint + "/run").status_code == 202
            end = monotonic() + 10
            while monotonic() < end:
                state = client.get(endpoint).json()
                if not state["running"]:
                    return state["full"]
                sleep(0.03)
            pytest.fail("collector did not finish")

        plan_id = _plan(client, "全库匹配", {"enabled": False})
        first = run()
        assert (first["stage"], first["discovered"], first["processed"]) == ("verification", 10, 10)
        verified = True
        full = run()
        assert (full["stage"], full["discovered"], full["processed"], full["added"]) == ("complete", 36, 36, 36)
        assert len(read) == len(set(read)) == 36
        assert client.get(ACCOUNTS).json()["total"] == 36
        target = f"{plans}/{plan_id}"
        page = client.get(target + "/candidates?limit=1&offset=1").json()
        assert page["total"] == 2 and page["items"][0]["title"] == "A31"
        assert client.get(target + "/matches").json()["total"] == 36
        _put(client, target, {"name": "新条件", "rule": {"type":"condition","field":"price","operator":"gte","value":4000}})
        assert client.get(target + "/candidates").json()["total"] == 34
        assert not _events(client)


def test_waiting_inventory_can_pause_and_resume_without_losing_counts(local_app, monkeypatch):
    from src.services import panzhi_collection as collector
    waiting = False

    def browse(*, interactive, on_items, on_status):
        nonlocal waiting
        on_status("verification", "等待网站验证")
        waiting = True
        while True:
            with collector.sqlite_connection() as conn:
                if collector._read(conn).pause_requested:
                    break
            sleep(0.01)
        on_status("reading", "")

    monkeypatch.setattr(collector, "browse_inventory", browse)
    endpoint = "/api/collectors/panzhi"
    with local_app() as client:
        assert client.post(endpoint + "/run").status_code == 202
        until = monotonic() + 4
        while not waiting and monotonic() < until:
            sleep(0.01)
        assert waiting
        assert client.post(endpoint + "/pause").status_code == 200
        while client.get(endpoint).json()["running"] and monotonic() < until:
            sleep(0.01)
        assert client.get(endpoint).json()["full"]["stage"] == "paused"


def test_import_notifies_first_match_once_and_respects_scoped_switches(local_app, mock_bark):
    rule = {"type": "and", "children": [
        {"type": "condition", "field": "price", "operator": "lte", "value": "1000"},
        {"type": "condition", "field": "skins", "operator": "all_of", "value": ["合成指定皮肤"]},
    ]}
    with local_app() as client:
        assert client.get(f"{NOTIFICATIONS}/settings").json() == {"enabled": False}
        enabled = _plan(client, "预算方案", {"enabled": True}, rule)
        disabled = _plan(client, "静音方案", {"enabled": False}, rule)
        _import(client, _record("global-off", "800"))
        _deliver()
        assert _events(client) == [] and mock_bark.calls == []

        _put(client, f"{NOTIFICATIONS}/settings", {"enabled": True})
        _import(client, _record("unmatched", "1001"))
        eligible = _record("eligible", "950")
        _import(client, eligible, eligible)
        _deliver()
        _import(client, eligible)
        _deliver()
        [event] = _events(client)
        assert (event["plan_id"], event["event_type"], event["status"]) == (enabled, "first_match", "sent")
        assert len(mock_bark.calls) == 1
        [message] = mock_bark.calls
        assert message["url"] == "https://example.test/listing"
        for text in ("王者荣耀", "盼之", "预算方案", "合成账号 eligible", "950", "合成指定皮肤"):
            assert text in message["title"] + message["body"]

        _put(client, f"{NOTIFICATIONS}/plans/{disabled}", {"enabled": True, "notify_first_match": False})
        _import(client, _record("second", "900"))
        _deliver()
        assert {item["plan_id"] for item in _events(client)} == {enabled}
        assert len(mock_bark.calls) == 2


def test_preferred_skins_annotate_matches_without_filtering_or_triggering_alerts(local_app, mock_bark):
    with local_app() as client:
        plans = "/api/monitoring-plans"
        _put(client, f"{NOTIFICATIONS}/settings", {"enabled": True})
        plan_id = _plan(client, "偏好测试", {"enabled": True, "notify_first_match": True})
        path = f"{plans}/{plan_id}"
        budget = {"type": "condition", "field": "price", "operator": "lte", "value": 2000}
        config = {"name": "偏好测试", "rule": budget, "unknown_policy": "reject"}
        prefs = ["无相", "倪克斯神谕"]
        updated = _put(client, path, {**config, "preferred_skins": prefs})
        assert updated["version"] == 2
        assert _put(client, path, config)["preferred_skins"] == prefs
        skins = [{"name": "武则天_倪克斯神谕", "aliases": ["无相"]}]
        _import(client, _record("owned", 1900, source="panzhi:web:v1", skins=skins),
                _record("absent", 1900, skins=[], skins_complete=True),
                _record("unknown", 1900, skins=None),
                _record("over-budget", 2100, source="panzhi:web:v1", skins=skins))
        page = client.post(path + "/evaluate", json={}).json()["items"]
        by_title = {item["account_title"]: item for item in page}
        expected = {"owned": ("match", "true"), "absent": ("match", "false"),
                    "unknown": ("match", "unknown"), "over-budget": ("no_match", "true")}
        for key, (result, ownership) in expected.items():
            item = by_title[f"合成账号 {key}"]
            assert item["result"] == result
            [reason] = [r for r in item["reasons"] if r["field"] == "preferred_skins"]
            assert reason["truth"] == ownership and "无相、倪克斯神谕" in reason["message"]
        _deliver()
        assert len(mock_bark.calls) == 3
        for text in ("已拥有", "未拥有", "清单未确认"):
            assert any(f"偏好皮肤 · {text} 无相、倪克斯神谕" in msg["body"] for msg in mock_bark.calls)
        assert not any("over-budget" in msg["body"] for msg in mock_bark.calls)
        only = _put(client, path, {**config, "rule": None, "preferred_skins": prefs})
        assert only["version"] == 3
        assert {r["result"] for r in client.post(path + "/evaluate", json={}).json()["items"]} == {"match"}
        assert client.put(path, json={**config, "rule": None, "preferred_skins": []}).status_code == 422
        history = client.get(path + "/versions").json()
        assert [v["preferred_skins"] for v in history] == [prefs, prefs, []]
        cleared = _put(client, path, {**config, "preferred_skins": []})
        assert cleared["version"] == 4 and not cleared["preferred_skins"]


def test_price_alert_requires_a_new_decline_and_all_thresholds(local_app, mock_bark):
    with local_app() as client:
        _put(client, f"{NOTIFICATIONS}/settings", {"enabled": True})
        _plan(client, "降价方案", {
            "enabled": True, "notify_first_match": False, "notify_price_drop": True,
            "min_drop_amount": "50", "min_drop_percent": "5", "target_price": "1000",
        })
        for price, expected in [("1250", 0), ("1100", 0), ("1000", 1), ("1000.00", 1),
                                ("1100", 1), ("1000", 1), ("940", 2), ("930", 2)]:
            _import(client, _record("price", price))
            _deliver()
            assert len(mock_bark.calls) == expected, price
        assert {event["event_type"] for event in _events(client)} == {"price_drop"}
        assert "1100" in mock_bark.calls[0]["body"] and "1000" in mock_bark.calls[0]["body"]
        assert "%" in mock_bark.calls[0]["body"]


def test_only_configured_important_changes_for_matched_account_notify(local_app, mock_bark):
    with local_app() as client:
        _put(client, f"{NOTIFICATIONS}/settings", {"enabled": True})
        _plan(client, "重要变更方案", {"enabled": True, "notify_first_match": False, "important_fields": ["server"]})
        _import(client, _record("important", "700"))
        _import(client, _record("important", "700", title="不监听标题"))
        _deliver()
        assert mock_bark.calls == []
        _import(client, _record("important", "700", title="不监听标题", server="wechat"))
        _deliver()
        [event] = _events(client)
        assert event["event_type"] == "important_change" and event["status"] == "sent"
        assert len(mock_bark.calls) == 1
        _import(client, _record("important", "2001", title="不再匹配", server="qq"))
        _deliver()
        assert len(_events(client)) == len(mock_bark.calls) == 1


def test_failed_delivery_can_retry_after_restart_and_keeps_deduplication(local_app, mock_bark):
    mock_bark.statuses.extend([503, 200])
    product = _record("restart", "700")
    with local_app() as client:
        _put(client, f"{NOTIFICATIONS}/settings", {"enabled": True})
        _plan(client, "重启方案", {"enabled": True})
        _import(client, product)
        _deliver()
        [failed] = _events(client)
        assert (failed["status"], failed["attempt_count"], failed["last_error"]) == ("failed", 1, "HTTP 503")
        assert len(mock_bark.calls) == 1

    with local_app() as client:
        retry = f"{NOTIFICATIONS}/events/{failed['id']}/retry"
        assert client.post(retry).json()["status"] == "pending"
        _deliver()
        _import(client, product, product)
        _deliver()
        [sent] = _events(client)
        assert (sent["id"], sent["status"], sent["attempt_count"]) == (failed["id"], "sent", 2)
        assert len(mock_bark.calls) == 2
        attempts = client.get(f"{NOTIFICATIONS}/events/{sent['id']}/attempts").json()
        assert [(item["attempt_number"], item["success"], item["message"]) for item in attempts] == [
            (1, False, "HTTP 503"), (2, True, "发送成功"),
        ]
        assert client.post(retry).status_code == 409


def test_lifespan_worker_sends_queued_alerts_for_both_platforms(local_app, mock_bark, monkeypatch):
    monkeypatch.setattr(app_module, "run_account_notification_worker", delivery.run_account_notification_worker)
    with local_app() as client:
        _put(client, f"{NOTIFICATIONS}/settings", {"enabled": True})
        _plan(client, "双平台方案", {"enabled": True})
        _import(client, _record("same-id", "700"), _record("same-id", "700", platform="pangxie"))
        deadline = monotonic() + 8
        while monotonic() < deadline:
            events = _events(client)
            if len(events) == 2 and all(event["status"] == "sent" for event in events):
                break
            sleep(0.05)
        else:
            pytest.fail(f"后台发送未完成: {_events(client)}")
        assert len({event["account_id"] for event in events}) == 2
        assert len(mock_bark.calls) == 2
        assert any("平台 · 盼之" in message["body"] for message in mock_bark.calls)
        assert any("平台 · 螃蟹账号" in message["body"] for message in mock_bark.calls)
