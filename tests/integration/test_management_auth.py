from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from src.api import auth
from src.app import app
from src.infrastructure.persistence import management_sessions


ORIGIN = "http://localhost:8123"
WS_URL = "ws://localhost:8123/ws"
CREDENTIALS = {"username": "test-admin", "password": "test-password"}


@pytest.fixture
def management_client(tmp_path, monkeypatch):
    @asynccontextmanager
    async def no_runtime(_app):
        yield

    monkeypatch.setattr(app.router, "lifespan_context", no_runtime)
    monkeypatch.setenv("APP_DATABASE_FILE", str(tmp_path / "auth.sqlite3"))
    monkeypatch.setattr(
        auth,
        "get_settings",
        lambda: SimpleNamespace(
            web_username=CREDENTIALS["username"],
            web_password=CREDENTIALS["password"],
            web_allowed_hosts="localhost,127.0.0.1,::1",
        ),
    )
    monkeypatch.setenv("ACCOUNT_STATE_DIR", str(tmp_path / "accounts"))
    monkeypatch.chdir(tmp_path)
    with TestClient(app, base_url=ORIGIN) as client:
        yield client


def _login(client):
    result = client.post("/auth/status", json=CREDENTIALS, headers={"origin": ORIGIN})
    assert result.status_code == 200
    return result


def test_manage_requires_session_and_logout_revokes_it(management_client):
    client = management_client
    assert client.get("/health").status_code == 200
    for path in (
        "/api/tasks",
        "/api/dashboard/summary",
        "/api/results/files",
        "/api/logs",
        "/api/accounts",
        "/api/settings/notifications",
        "/auth/status",
    ):
        assert client.get(path).status_code == 401, path
    assert client.post("/api/settings/notifications/test", json={}).status_code == 401
    assert client.post("/auth/status", json={**CREDENTIALS, "password": "incorrect"}).status_code == 401

    login = _login(client)
    cookie_info = login.headers["set-cookie"].lower()
    assert "httponly" in cookie_info
    assert "samesite=strict" in cookie_info
    assert "cache-control" in login.headers
    assert client.get("/auth/status").json() == {
        "authenticated": True,
        "username": CREDENTIALS["username"],
    }
    assert client.get("/api/accounts").status_code == 200
    assert client.get("/api/settings/ai").status_code == 404

    token = client.cookies[auth.SESSION_COOKIE]
    assert client.post("/auth/logout", headers={"origin": ORIGIN}).status_code == 204
    assert client.get(
        "/api/accounts", headers={"cookie": f"{auth.SESSION_COOKIE}={token}"}
    ).status_code == 401


def test_manage_rejects_cross_origin_and_untrusted_host(management_client):
    client = management_client
    assert client.post(
        "/auth/status", json=CREDENTIALS, headers={"origin": "https://external.invalid"}
    ).status_code == 403
    assert client.post(
        "/auth/status", json=CREDENTIALS, headers={"host": "untrusted.invalid:8123"}
    ).status_code == 403
    assert client.post(
        "/auth/status", json=CREDENTIALS, headers={"origin": "http://localhost:9999"}
    ).status_code == 403
    _login(client)
    assert client.post(
        "/api/accounts",
        json={"name": "demo", "content": "{}"},
        headers={"origin": "http://localhost:9999"},
    ).status_code == 403
    assert client.get("/api/accounts").json() == []


def test_https_cookie_is_secure(management_client):
    client = management_client
    origin = "https://localhost:8123"
    response = client.post(
        f"{origin}/auth/status", json=CREDENTIALS, headers={"origin": origin}
    )
    assert response.status_code == 200
    assert "; secure" in response.headers["set-cookie"].lower()
    assert client.get(f"{origin}/auth/status").status_code == 200
    assert client.get("/auth/status").status_code == 401


def test_session_survives_restart_and_renews_browser_cookie(management_client, monkeypatch):
    client = management_client
    start = 1700000000
    monkeypatch.setattr(management_sessions, "time", lambda: start)
    response = _login(client)
    assert f"Max-Age={auth.COOKIE_MAX_AGE}" in response.headers["set-cookie"]
    token = client.cookies[auth.SESSION_COOKIE]

    fresh_app = FastAPI()
    auth.install_authentication(fresh_app)
    with TestClient(fresh_app, base_url=ORIGIN) as reopened:
        reopened.cookies.set(auth.SESSION_COOKIE, token, domain="localhost.local", path="/")
        monkeypatch.setattr(management_sessions, "time", lambda: start + 90 * 24 * 3600)
        result = reopened.get("/auth/status")
        assert result.status_code == 200
        assert f"Max-Age={auth.COOKIE_MAX_AGE}" in result.headers["set-cookie"]
        assert "set-cookie" not in reopened.get("/auth/status").headers
        assert reopened.post("/auth/logout").status_code == 204
    assert client.get("/auth/status").status_code == 401


def test_logins_are_independent_and_bound_to_current_credentials(management_client, monkeypatch):
    client = management_client
    _login(client)
    with TestClient(app, base_url=ORIGIN) as other:
        _login(other)
        assert other.post("/auth/logout").status_code == 204
    assert client.get("/auth/status").status_code == 200
    settings = auth.get_settings()
    settings.web_password = "changed-password"
    monkeypatch.setattr(auth, "get_settings", lambda: settings)
    assert client.get("/auth/status").status_code == 401


def test_websocket_requires_session_and_closes_on_logout(management_client):
    client = management_client
    with pytest.raises(WebSocketDisconnect) as denied:
        with client.websocket_connect(WS_URL, headers={"origin": ORIGIN}):
            pytest.fail("Accepted an unauthenticated connection.")
    assert denied.value.code == 1008

    _login(client)
    with pytest.raises(WebSocketDisconnect) as wrong_origin:
        with client.websocket_connect(WS_URL, headers={"origin": "http://localhost:9999"}):
            pytest.fail("Accepted a cross-origin connection.")
    assert wrong_origin.value.code == 1008

    with client.websocket_connect(WS_URL, headers={"origin": ORIGIN}) as socket:
        assert client.post("/auth/logout", headers={"origin": ORIGIN}).status_code == 204
        with pytest.raises(WebSocketDisconnect) as expired:
            socket.receive_json()
        assert expired.value.code == 1008


def test_account_snapshots_are_write_only(management_client, tmp_path):
    client = management_client
    snapshot = '{"cookies":[{"value":"private-browser-token"}]}'
    data = {"name": "demo", "content": snapshot}
    assert client.post("/api/accounts", json=data).status_code == 401
    assert client.post("/api/login-state", json={"content": snapshot}).status_code == 401
    assert not (tmp_path / "accounts").exists()

    _login(client)
    result = client.post("/api/accounts", json=data)
    assert result.status_code == 200
    detail = client.get("/api/accounts/demo")
    assert detail.status_code == 200
    assert "content" not in detail.json()
    assert "private-browser-token" not in detail.text

    updated = '{"cookies":[]}'
    assert client.put("/api/accounts/demo", json={"content": updated}).status_code == 200
    assert (tmp_path / "accounts" / "demo.json").read_text(encoding="utf-8") == updated
    assert client.post("/api/login-state", json={"content": snapshot}).status_code == 200
    assert (tmp_path / "xianyu_state.json").read_text(encoding="utf-8") == snapshot
