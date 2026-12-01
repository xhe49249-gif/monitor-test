import asyncio
import json
import logging
import sqlite3
from collections import deque
from contextlib import closing
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
import requests
from fastapi.testclient import TestClient

import src.app as app_module
from src.api import auth
from src.infrastructure.config.env_manager import env_manager
from src.infrastructure.external.notification_clients import bark_client
from src.infrastructure.persistence.account_notification_repository import claim_next_event, finish_event


TEST_ENDPOINT = "/api/settings/notifications/bark/test"
ACCOUNT_NOTIFICATIONS = "/api/account-notifications"
LOCAL_TEST_KEY = "synthetic-bark-device-key"
CREDENTIALS = {"username": "bark-test-admin", "password": "local-fixture-password"}
app = app_module.app
PRODUCTION_TABLES = (
    "game_accounts",
    "game_account_inputs",
    "game_account_observations",
    "monitoring_plans",
    "monitoring_plan_matches",
    "account_notification_events",
    "account_notification_attempts",
)


@pytest.fixture
def mock_bark():
    requests = []
    replies = deque()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append((self.path, self.headers["Content-Type"], raw))
            status, body = replies.popleft() if replies else (200, {"code": 200, "message": "success"})
            response = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
            self.send_response(status)
            if status == 302:
                self.send_header("Location", "/redirected")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def do_GET(self):
            requests.append((self.path, None, b""))
            self.send_error(405)

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield SimpleNamespace(
                url=f"http://127.0.0.1:{server.server_port}/{LOCAL_TEST_KEY}/",
                requests=requests,
                replies=replies,
            )
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def local_settings(tmp_path, monkeypatch, mock_bark):
    env_file = tmp_path / ".env"
    env_file.write_text(f"BARK_URL={mock_bark.url}\n", encoding="utf-8")
    database = tmp_path / "app.sqlite3"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(database))
    monkeypatch.delenv("BARK_URL", raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setattr(env_manager, "env_file", env_file)
    monkeypatch.setattr(auth, "get_settings", lambda: SimpleNamespace(
        web_username=CREDENTIALS["username"],
        web_password=CREDENTIALS["password"],
        web_allowed_hosts="localhost",
    ))

    async def idle_worker():
        await asyncio.Event().wait()

    monkeypatch.setattr(app_module, "run_account_notification_worker", idle_worker)
    return SimpleNamespace(env_file=env_file, database=database)


def _login(client):
    assert client.post("/auth/status", json=CREDENTIALS).status_code == 200


def _seed_production_records(client):
    assert client.put(f"{ACCOUNT_NOTIFICATIONS}/settings", json={"enabled": True}).status_code == 200
    plan = client.post("/api/monitoring-plans", json={
        "name": "正式通知隔离样本",
        "rule": {"type": "condition", "field": "price", "operator": "lte", "value": "1000"},
    })
    assert plan.status_code == 201, plan.text
    plan_id = plan.json()["id"]
    assert client.put(f"{ACCOUNT_NOTIFICATIONS}/plans/{plan_id}", json={"enabled": True}).status_code == 200
    account = client.post("/api/game-accounts", json={
        "platform": "panzhi", "platform_item_id": "fixture-listing", "price": "900.25",
        "title": "合成商品数据", "url": "https://example.test/fixture",
    })
    assert account.status_code == 201, account.text
    event = claim_next_event()
    assert event is not None
    assert finish_event(event.id, event.attempt_count, success=False, message="合成正式发送失败")


def _snapshot_production_rows(database):
    with closing(sqlite3.connect(database)) as conn:
        return {
            table: conn.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall()
            for table in PRODUCTION_TABLES
        }


def _test_rows(database):
    with closing(sqlite3.connect(database)) as conn:
        return conn.execute("SELECT outcome, http_status FROM bark_push_tests ORDER BY id").fetchall()


def test_bark_test_requires_authentication_and_saved_address(local_settings, mock_bark):
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get(TEST_ENDPOINT).status_code == 401
        assert client.post(TEST_ENDPOINT).status_code == 401
        _login(client)
        assert client.get(TEST_ENDPOINT).json() == {"latest": None}
        local_settings.env_file.write_text("", encoding="utf-8")
        response = client.post(TEST_ENDPOINT)
        assert response.status_code == 409
        assert LOCAL_TEST_KEY not in response.text
        assert client.get(TEST_ENDPOINT).json() == {"latest": None}
        assert _test_rows(local_settings.database) == []
        assert mock_bark.requests == []


def test_bark_test_sends_only_test_payload_and_preserves_production_rows(local_settings, mock_bark):
    with TestClient(app, base_url="http://localhost") as client:
        _login(client)
        _seed_production_records(client)
        production_before = _snapshot_production_rows(local_settings.database)
        configuration_before = local_settings.env_file.read_bytes()

        settings = client.get("/api/settings/notifications")
        assert settings.json()["BARK_URL_SET"] is True
        assert settings.json()["BARK_URL"] == ""
        assert mock_bark.requests == []

        response = client.post(TEST_ENDPOINT)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["success"] is True
        assert datetime.fromisoformat(result["tested_at"]).tzinfo is not None
        assert client.get(TEST_ENDPOINT).json() == {"latest": result}
        assert LOCAL_TEST_KEY not in response.text
        assert mock_bark.url not in response.text

        [(path, content_type, raw_message)] = mock_bark.requests
        assert path == f"/{LOCAL_TEST_KEY}/"
        assert content_type == "application/json; charset=utf-8"
        payload = json.loads(raw_message.decode("utf-8"))
        assert payload["title"] == "王者账号监控测试"
        assert payload["body"] == "Bark 推送连接正常。\n测试通知，不代表真实商品推荐。"
        assert payload["group"] == "王者账号监控测试"
        assert not payload.get("url")
        assert _test_rows(local_settings.database) == [("accepted", None)]
        assert _snapshot_production_rows(local_settings.database) == production_before
        assert local_settings.env_file.read_bytes() == configuration_before


def test_bark_test_failure_is_redacted_and_explicit_retry_adds_a_result(local_settings, mock_bark, caplog):
    caplog.set_level(logging.DEBUG, logger="urllib3.connectionpool")
    mock_bark.replies.append((503, {"message": f"service failure contained {LOCAL_TEST_KEY}"}))
    with TestClient(app, base_url="http://localhost") as client:
        _login(client)
        response = client.post(TEST_ENDPOINT)
        assert response.status_code == 200, response.text
        failed = response.json()
        assert failed["success"] is False
        assert "503" in failed["message"]
        assert LOCAL_TEST_KEY not in response.text
        assert LOCAL_TEST_KEY not in caplog.text
        assert _test_rows(local_settings.database) == [("http_error", 503)]
        assert len(mock_bark.requests) == 1

    with TestClient(app, base_url="http://localhost") as client:
        _login(client)
        assert client.get(TEST_ENDPOINT).json() == {"latest": failed}
        assert len(mock_bark.requests) == 1
        response = client.post(TEST_ENDPOINT)
        assert response.status_code == 200, response.text
        sent = response.json()
        assert sent["success"] is True
        assert client.get(TEST_ENDPOINT).json() == {"latest": sent}
        assert LOCAL_TEST_KEY not in response.text
        assert len(mock_bark.requests) == 2
        assert _test_rows(local_settings.database) == [("http_error", 503), ("accepted", None)]


@pytest.mark.parametrize(
    ("status", "reply", "expected"),
    [
        (200, {"code": 401, "message": LOCAL_TEST_KEY}, ("rejected", None)),
        (200, f"Invalid JSON contains {LOCAL_TEST_KEY}".encode("utf-8"), ("invalid_response", None)),
        (302, {"code": 200, "message": LOCAL_TEST_KEY}, ("http_error", 302)),
    ],
)
def test_bark_test_requires_valid_acknowledgement_and_does_not_follow_redirects(
    local_settings, mock_bark, status, reply, expected,
):
    mock_bark.replies.append((status, reply))
    with TestClient(app, base_url="http://localhost") as client:
        _login(client)
        response = client.post(TEST_ENDPOINT)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["success"] is False
        assert LOCAL_TEST_KEY not in response.text
        assert client.get(TEST_ENDPOINT).json() == {"latest": result}
        assert _test_rows(local_settings.database) == [expected]
        [(original_path, _, _)] = mock_bark.requests
        assert original_path == f"/{LOCAL_TEST_KEY}/"


def test_bark_test_timeout_is_recorded_without_retrying_or_exposing_url(
    local_settings, mock_bark, monkeypatch, caplog,
):
    attempted_urls = []

    def time_out(url, **_):
        attempted_urls.append(url)
        raise requests.Timeout(f"Network error from {url}")

    monkeypatch.setattr(bark_client.requests, "post", time_out)
    with TestClient(app, base_url="http://localhost") as client:
        _login(client)
        response = client.post(TEST_ENDPOINT)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["success"] is False and "超时" in result["message"]
        assert LOCAL_TEST_KEY not in response.text
        assert LOCAL_TEST_KEY not in caplog.text
        assert client.get(TEST_ENDPOINT).json() == {"latest": result}
        assert attempted_urls == [mock_bark.url]
        assert mock_bark.requests == []
        assert _test_rows(local_settings.database) == [("timeout", None)]
