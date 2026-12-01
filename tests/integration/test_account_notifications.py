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
