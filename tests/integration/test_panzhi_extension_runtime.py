import hashlib
import importlib
import json
import os
import shutil
import socket
import sqlite3
import subprocess
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi.testclient import TestClient

from src.api import auth
from src.domain.models.account_notification import AccountNotificationGlobalSettings, AccountPlanNotificationSettings
from src.domain.models.account_rule import MonitoringPlanInput
from src.infrastructure.persistence import account_notification_repository as notification_repository
from src.infrastructure.persistence.monitoring_plan_repository import create_plan
from src.services import account_notification_delivery as delivery


app_module = importlib.import_module("src.app")
OBSERVATIONS = "/api/collectors/panzhi/observations"
CONNECTION = "/api/collectors/panzhi/connection"
NOTIFICATIONS = "/api/account-notifications"
TOKEN = "fixture-extension-token-for-offline-runtime-only"
CREDENTIALS = {"username": "offline-runtime", "password": "offline-runtime-password"}


def _client():
    return TestClient(app_module.app, base_url="http://127.0.0.1", client=("127.0.0.1", 12345))


def _database_id(path):
    return hashlib.sha256(os.path.normcase(str(path.resolve())).encode("utf-8")).hexdigest()


def test_runtime_rejects_unexpected_database_before_bootstrap(tmp_path, monkeypatch):
    selected = tmp_path / "old-instance.sqlite3"
    monkeypatch.setenv("APP_RUNTIME_MODE", "normal")
    monkeypatch.setenv("APP_DATABASE_FILE", str(selected))
    monkeypatch.setenv("APP_EXPECTED_DATABASE_FILE", str(tmp_path / "expected.sqlite3"))
    monkeypatch.setattr(app_module, "bootstrap_sqlite_storage", lambda *_: pytest.fail("must not bootstrap"))

    with pytest.raises(RuntimeError, match="SQLite 路径与预期不符"), _client():
        pytest.fail("the mismatched API must not start")
    assert not selected.exists()


def test_inspection_health_reads_the_selected_database_without_writing(tmp_path, monkeypatch):
    path = tmp_path / "inspection.sqlite3"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("CREATE TABLE game_accounts (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO game_accounts VALUES (1)")
    before = path.read_bytes()
    monkeypatch.setenv("APP_RUNTIME_MODE", "inspection")
    monkeypatch.setenv("APP_DATABASE_FILE", str(path))
    monkeypatch.setenv("APP_EXPECTED_DATABASE_FILE", str(path))
    monkeypatch.setattr(app_module, "bootstrap_sqlite_storage", lambda *_: pytest.fail("must not bootstrap"))

    with _client() as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {
            "status": "healthy", "message": "服务正常运行", "mode": "inspection",
            "database": {"id": _database_id(path), "status": "ready", "mode": "read_only"},
        }
        assert client.post(OBSERVATIONS, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 503
        assert client.get(CONNECTION, headers={"Authorization": f"Bearer {TOKEN}"}).status_code == 503
        assert client.get("/api/game-accounts").status_code == 503
    assert path.read_bytes() == before


def test_connection_requires_token_and_database_id_without_recording_observations(tmp_path, monkeypatch):
    path = tmp_path / "connection.sqlite3"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(path))
    monkeypatch.setenv("APP_EXPECTED_DATABASE_FILE", str(path))
    monkeypatch.setenv("APP_RUNTIME_MODE", "normal")
    monkeypatch.setenv("APP_BARK_START_PAUSED", "1")
    monkeypatch.setenv("APP_SCHEDULER_START_PAUSED", "1")
    monkeypatch.setenv("PANZHI_EXTENSION_INGEST_TOKEN", TOKEN)
    headers = {"Authorization": f"Bearer {TOKEN}", "X-Panzhi-Database-Id": _database_id(path)}

    with _client() as client:
        assert client.get(CONNECTION).status_code == 401
        assert client.get(CONNECTION, headers={**headers, "Authorization": "Bearer invalid"}).status_code == 401
        assert client.get(CONNECTION, headers={**headers, "X-Panzhi-Database-Id": "0" * 64}).status_code == 412
        assert client.get(CONNECTION, headers={**headers, "Origin": "https://example.invalid"}).status_code == 403
        healthy = client.get(CONNECTION, headers={**headers, "Origin": f"chrome-extension://{'a' * 32}"})
        assert healthy.status_code == 204
        assert healthy.headers["cache-control"] == "no-store"
        assert healthy.content == b""

    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as database:
        for name in ("game_accounts", "game_account_inputs", "game_account_observations",
                     "panzhi_extension_receipts", "account_notification_events"):
            assert database.execute(f"SELECT count(*) FROM {name}").fetchone() == (0,)


@pytest.fixture
def mock_bark():
    requests = []
    received = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"code":200}')
            received.set()

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        try:
            yield SimpleNamespace(url=f"http://127.0.0.1:{server.server_port}/fixture-bark", requests=requests, received=received)
        finally:
            server.shutdown()
            thread.join()


def _authenticate(client):
    response = client.post("/auth/status", json=CREDENTIALS)
    assert response.status_code == 200, response.text


def _submit(client, submission_id, stage, record, *, time="2026-12-03T01:00:00Z"):
    headers = {
        "Authorization": f"Bearer {TOKEN}",
        "X-Panzhi-Database-Id": client.get("/health").json()["database"]["id"],
    }
    response = client.post(OBSERVATIONS, headers=headers, json={
        "submission_id": submission_id, "captured_at": time, "stage": stage, "record": record,
    })
    assert response.status_code == 200, response.text
    return response.json()


def _events(client):
    response = client.get(f"{NOTIFICATIONS}/events")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def test_extension_ingests_and_queues_through_an_api_restart(tmp_path, monkeypatch, mock_bark):
    path = tmp_path / "extension-runtime.sqlite3"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(path))
    monkeypatch.setenv("APP_EXPECTED_DATABASE_FILE", str(path))
    monkeypatch.setenv("APP_RUNTIME_MODE", "normal")
    monkeypatch.setenv("PANZHI_EXTENSION_INGEST_TOKEN", TOKEN)
    monkeypatch.setenv("APP_BARK_START_PAUSED", "1")
    monkeypatch.setattr(auth, "get_settings", lambda: SimpleNamespace(
        web_username=CREDENTIALS["username"], web_password=CREDENTIALS["password"], web_allowed_hosts="127.0.0.1",
    ))
    monkeypatch.setattr(delivery, "load_notification_settings", lambda: SimpleNamespace(bark_url=mock_bark.url))

    listing = {
        "商品编号": "OFFLINE-4A", "商品标题": "整改单测挂牌", "挂牌价格": "1200.00",
        "商品链接": "https://www.pzds.com/goodsDetails/OFFLINE-4A/6", "皮肤数量": 2,
        "区服": "qq", "系统": None,
    }
    detail = {
        "商品编号": "OFFLINE-4A", "挂牌价格": None, "英雄数量": 60, "皮肤数量": 2,
        "荣耀典藏": 1, "皮肤清单完整": False, "已读取皮肤名称数": 1,
        "皮肤明细": [{"分类": "荣耀典藏", "已拥有": 1, "分类总数": 20, "名称": ["离线皮肤"]}],
        "分类数量差异": [{"分类": "荣耀典藏", "商品标题": 2, "资产区": 1}],
    }

    with _client() as client:
        assert client.get("/health").json()["database"]["id"] == _database_id(path)
        _authenticate(client)
        assert client.get(f"{NOTIFICATIONS}/delivery").json() == {"paused": True, "in_flight": 0}
        pause = client.post(f"{NOTIFICATIONS}/delivery/pause")
        assert pause.status_code == 200
        assert pause.json() == {"paused": True, "in_flight": 0}
        assert client.put(f"{NOTIFICATIONS}/settings", json={"enabled": True}).status_code == 200
        plan = client.post("/api/monitoring-plans", json={
            "name": "离线扩展价格监控", "rule": {"type": "condition", "field": "price", "operator": "lte", "value": "2000"},
        })
        assert plan.status_code == 201, plan.text
        plan_id = plan.json()["id"]
        assert client.put(f"{NOTIFICATIONS}/plans/{plan_id}", json={
            "enabled": True, "notify_first_match": True, "notify_price_drop": True,
        }).status_code == 200

        first = _submit(client, "offline:list:1", "list", listing)
        enriched = _submit(client, "offline:detail:1", "detail", detail)
        repeated = _submit(client, "offline:list:2", "list", listing)
        cheaper = _submit(client, "offline:list:3", "list", {**listing, "挂牌价格": "900.00"}, time="2026-12-03T01:01:00Z")
        retry = _submit(client, "offline:list:3", "list", {**listing, "挂牌价格": "900.00"}, time="2026-12-03T01:01:00Z")
        account_id = first["account_id"]
        assert all(row["account_id"] == account_id for row in (enriched, repeated, cheaper, retry))
        assert len({row["observation_id"] for row in (first, enriched, repeated, cheaper)}) == 4
        assert retry["duplicate"] is True and retry["observation_id"] == cheaper["observation_id"]

        account = client.get(f"/api/game-accounts/{account_id}").json()
        assert account["price"] == "900.00"
        assert account["hero_count"] == 60
        assert account["os"] is None
        assert account["skins_complete"] is False
        observations = client.get(f"/api/game-accounts/{account_id}/observations").json()
        assert observations["total"] == 4
        pending = _events(client)
        assert {event["event_type"] for event in pending} == {"first_match", "price_drop"}
        assert all(event["status"] == "pending" and event["attempt_count"] == 0 for event in pending)
        assert mock_bark.requests == []

    assert notification_repository.set_delivery_paused(False).paused is False
    with _client() as paused_at_start:
        _authenticate(paused_at_start)
        assert paused_at_start.get(f"{NOTIFICATIONS}/delivery").json() == {"paused": True, "in_flight": 0}
        assert _events(paused_at_start) == pending
        assert not mock_bark.received.wait(0.2)

    monkeypatch.delenv("APP_BARK_START_PAUSED")
    with _client() as restarted:
        _authenticate(restarted)
        assert restarted.get("/health").json()["database"]["id"] == _database_id(path)
        assert restarted.get(f"/api/game-accounts/{account_id}/observations").json()["total"] == 4
        assert restarted.get(f"{NOTIFICATIONS}/delivery").json() == {"paused": True, "in_flight": 0}
        assert {event["id"] for event in _events(restarted)} == {event["id"] for event in pending}
        assert not mock_bark.received.wait(0.2)

        assert restarted.post(f"{NOTIFICATIONS}/delivery/resume").json()["paused"] is False
        assert mock_bark.received.wait(6), "the explicitly resumed worker did not contact mock Bark"
        deadline = monotonic() + 5
        while monotonic() < deadline and any(event["status"] != "sent" for event in _events(restarted)):
            sleep(0.03)
        assert all(event["status"] == "sent" for event in _events(restarted))
        assert len(mock_bark.requests) == len(pending) == 2


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for the Chrome extension fixture")
def test_headless_extension_submits_to_real_loopback_fastapi(tmp_path, monkeypatch, mock_bark):
    root = Path(__file__).resolve().parents[2]
    path = tmp_path / "chrome-loopback.sqlite3"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(path))
    monkeypatch.setenv("APP_EXPECTED_DATABASE_FILE", str(path))
    monkeypatch.setenv("APP_RUNTIME_MODE", "normal")
    monkeypatch.setenv("PANZHI_EXTENSION_INGEST_TOKEN", TOKEN)
    monkeypatch.setattr(delivery, "load_notification_settings", lambda: SimpleNamespace(bark_url=mock_bark.url))

    notification_repository.set_delivery_paused(True)
    notification_repository.set_global_settings(AccountNotificationGlobalSettings(enabled=True))
    plan = create_plan(MonitoringPlanInput.model_validate({
        "name": "无头 Chrome 离线联测", "rule": {"type": "condition", "field": "price", "operator": "lte", "value": "300"},
    }))
    notification_repository.set_plan_settings(plan.id, AccountPlanNotificationSettings(enabled=True))

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(64)
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app_module.app, lifespan="on", log_config=None, access_log=False))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 8
            while thread.is_alive() and not server.started and monotonic() < deadline:
                sleep(0.02)
            assert server.started, "the isolated loopback FastAPI instance did not start"
            result = subprocess.run(
                ["node", str(root / "chrome-extension-panzhi/tests/browser-ingest-loopback.mjs")],
                cwd=root,
                env={
                    **os.environ, "PANZHI_TEST_NO_SANDBOX": "1", "PANZHI_E2E_PORT": str(port),
                    "PANZHI_E2E_DATABASE_ID": _database_id(path), "PANZHI_E2E_TOKEN": TOKEN,
                },
                capture_output=True, encoding="utf-8", timeout=75, check=False,
            )
            if result.returncode == 77:
                pytest.skip("Chrome 不是可用的本地测试浏览器")
            assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
            print(result.stdout, end="")
            with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
                assert connection.execute("SELECT COUNT(*) FROM game_accounts").fetchone()[0] == 2
                assert connection.execute("SELECT COUNT(*) FROM game_account_observations").fetchone()[0] == 4
                assert connection.execute("SELECT stage, COUNT(*) FROM panzhi_extension_receipts GROUP BY stage ORDER BY stage").fetchall() == [
                    ("detail", 2), ("list", 2),
                ]
            pending, count = notification_repository.list_events(0, 20)
            assert count == 2
            assert all(event.status == "pending" and event.attempt_count == 0 for event in pending)
            assert mock_bark.requests == []
        finally:
            server.should_exit = True
            thread.join(timeout=8)
            assert not thread.is_alive(), "the isolated FastAPI test server failed to stop"
