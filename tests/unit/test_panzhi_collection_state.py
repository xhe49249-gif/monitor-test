import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routes import panzhi_collection as routes
from src.infrastructure.adapters.panzhi_inventory import IncompleteInventory, LoginNeeded, VerificationNeeded
from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage
from src.services import panzhi_collection as collector


ENDPOINT = "/api/collectors/panzhi"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(tmp_path / "panzhi-test.sqlite3"))
    bootstrap_sqlite_storage(legacy_config_file=None)
    monkeypatch.setattr(collector, "ITEM_DELAY", 0)

    def unexpected_source(**_):
        pytest.fail("collector tried to launch an unstubbed browser source")

    monkeypatch.setattr(collector, "recent_source", unexpected_source)
    monkeypatch.setattr(collector, "inventory_source", unexpected_source)
    monkeypatch.setattr(collector, "_follow_pages", _follow_fake_page)
    app = FastAPI()
    app.include_router(routes.router)
    with TestClient(app) as api:
        yield api


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=time.time())
    monkeypatch.setattr(collector, "time", SimpleNamespace(
        time=lambda: clock.now, monotonic=time.monotonic, sleep=time.sleep,
    ))
    return clock


def _follow_fake_page(page, interactive, on_items, on_status, *, signed_in=False, stop_at=()):
    visible = []
    for item in page:
        if item in stop_at:
            break
        visible.append(item)
    if visible:
        on_items(visible)


def _detail(item):
    return f'<meta name="description" content="王者荣耀，商品编号{item}，售价：980元"><h1>模拟商品 {item}</h1>'


def _status(client):
    response = client.get(ENDPOINT)
    assert response.status_code == 200, response.text
    return response.json()


def _configure(client, **settings):
    response = client.put(ENDPOINT, json={"enabled": False, "interval_minutes": 5, **settings})
    assert response.status_code == 200, response.text
    return response.json()


def _start(client, **query):
    response = client.post(f"{ENDPOINT}/run", params=query)
    assert response.status_code == 202, response.text


def _wait_for_end(client):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        status = _status(client)
        if not status["running"]:
            return status
        time.sleep(0.01)
    pytest.fail("collector did not release its claim")


def _legacy_state(**state):
    with collector.sqlite_connection() as conn, conn:
        conn.execute("INSERT INTO app_metadata (key, value) VALUES (?, ?)",
                     (collector.STATE_KEY, json.dumps(state)))


def test_mode_setting_is_explicit_and_preserved_by_old_request_bodies(client):
    initial = _status(client)
    assert (initial["phase"], initial["login_state"], initial["last_run"]) == ("idle", "guest", None)
    assert not initial["use_account"] and not initial["enabled"]

    account = _configure(client, use_account=True)
    assert account["use_account"] and account["login_state"] == "unconfirmed"
    assert _configure(client, interval_minutes=8)["use_account"]

    guest = _configure(client, use_account=False)
    assert not guest["use_account"] and guest["login_state"] == "guest"
    assert not guest["running"] and guest["last_run"] is None


def test_disabled_and_failed_schedule_stay_quiet_until_successful_manual_retry(client, clock, monkeypatch):
    attempts = []
    failing = True

    @contextmanager
    def open_browser(*, use_account, interactive, on_status):
        attempts.append((use_account, interactive))
        if failing:
            raise IncompleteInventory("模拟列表加载失败")
        yield ["G1"], _detail

    monkeypatch.setattr(collector, "recent_source", open_browser)
    assert collector.collect_scheduled() is None
    assert attempts == []

    _configure(client, enabled=True)
    failed = collector.collect_scheduled()
    assert failed["phase"] == "failed" and failed["schedule_blocked"]
    assert failed["schedule_reason"] and failed["last_run"]["message"]
    assert failed["last_run"]["scope"] == "recent"
    assert failed["last_run"]["started_at"] <= failed["last_run"]["finished_at"]
    for _ in range(3):
        clock.now += 600
        assert collector.collect_scheduled() is None
    assert attempts == [(False, False)]

    _configure(client, enabled=False)
    assert _configure(client, enabled=True)["schedule_blocked"]
    _start(client, recent=True)
    assert _wait_for_end(client)["schedule_blocked"]
    assert collector.collect_scheduled() is None

    failing = False
    _start(client, recent=True)
    recovered = _wait_for_end(client)
    assert recovered["phase"] == "completed"
    assert not recovered["schedule_blocked"] and recovered["required_action"] is None
    assert recovered["last_run"]["discovered"] == 1
    assert collector.collect_scheduled() is None
    clock.now += 600
    assert collector.collect_scheduled()["phase"] == "completed"
    assert attempts == [(False, False), (False, True), (False, True), (False, False)]


def test_account_login_can_retry_then_detect_expiry_in_scheduled_check(client, clock, monkeypatch):
    waiting_for_login = Event()
    finish_login = Event()
    launches = []
    login_error = "login_failed"

    @contextmanager
    def open_browser(*, use_account, interactive, on_status):
        launches.append((use_account, interactive))
        if interactive and login_error:
            on_status("login", "正在等待人工登录")
            waiting_for_login.set()
            assert finish_login.wait(timeout=4)
        if login_error:
            raise LoginNeeded("模拟账号会话不可用", reason=login_error)
        on_status("reading", "")
        yield ["A1"], _detail

    monkeypatch.setattr(collector, "recent_source", open_browser)
    _configure(client, enabled=True)
    _start(client, login=True, recent=True)
    try:
        assert waiting_for_login.wait(timeout=4)
        waiting = _status(client)
        assert waiting["running"] and waiting["phase"] == "login" and waiting["use_account"]
        assert waiting["required_action"] == "login"
    finally:
        finish_login.set()

    failed = _wait_for_end(client)
    assert (failed["phase"], failed["login_state"], failed["required_action"]) == ("failed", "failed", "login")
    assert failed["last_run"]["reason"] == "login_failed" and failed["schedule_blocked"]
    assert collector.collect_scheduled() is None

    login_error = None
    _start(client, login=True, recent=True)
    recovered = _wait_for_end(client)
    assert (recovered["phase"], recovered["login_state"]) == ("completed", "confirmed")
    assert recovered["last_run"]["with_account"] and recovered["last_run"]["discovered"] == 1
    assert not recovered["schedule_blocked"]

    login_error = "login_expired"
    clock.now += 600
    expired = collector.collect_scheduled()
    assert (expired["phase"], expired["login_state"], expired["required_action"]) == ("failed", "expired", "login")
    assert expired["last_run"]["reason"] == "login_expired" and expired["schedule_blocked"]
    clock.now += 600
    assert collector.collect_scheduled() is None
    assert launches == [(True, True), (True, True), (True, False)]


def test_new_full_auth_failure_blocks_schedule_after_an_older_recent_success(client, clock, monkeypatch):
    @contextmanager
    def recent_browser(**_):
        yield [], _detail

    def full_browser(**_):
        raise LoginNeeded("模拟全量需要登录")

    monkeypatch.setattr(collector, "recent_source", recent_browser)
    monkeypatch.setattr(collector, "inventory_source", full_browser)
    _configure(client, enabled=True, use_account=True)
    assert collector.collect_scheduled()["recent"]["stage"] == "completed"
    clock.now += 600
    _start(client)
    failed = _wait_for_end(client)
    assert failed["recent"]["stage"] == "completed"
    assert failed["last_run"]["scope"] == "full" and failed["last_run"]["stage"] == "failed"
    assert failed["required_action"] == "login" and failed["schedule_blocked"]
    clock.now += 600
    assert collector.collect_scheduled() is None


def test_recent_preserves_discovered_count_when_first_detail_requires_verification(client, monkeypatch):
    def require_verification(item):
        raise VerificationNeeded("模拟详情需要人工验证")

    @contextmanager
    def open_browser(**_):
        yield ["G1", "G2"], require_verification

    monkeypatch.setattr(collector, "recent_source", open_browser)
    failed = collector.collect()
    assert (failed["phase"], failed["required_action"]) == ("failed", "verification")
    assert (failed["recent"]["discovered"], failed["recent"]["added"]) == (2, 0)
    assert _status(client)["last_run"]["discovered"] == 2


@pytest.mark.parametrize("first", ["manual", "scheduled"])
def test_manual_full_and_scheduled_recent_share_single_claim(client, monkeypatch, first):
    entered = Event()
    release = Event()
    launches = []

    @contextmanager
    def open_browser(*, use_account, interactive, on_status):
        launches.append(interactive)
        entered.set()
        assert release.wait(timeout=4)
        yield [], _detail

    monkeypatch.setattr(collector, "recent_source", open_browser)
    monkeypatch.setattr(collector, "inventory_source", open_browser)
    _configure(client, enabled=True)

    with ThreadPoolExecutor(max_workers=1) as executor:
        scheduled = None
        try:
            if first == "manual":
                _start(client)
            else:
                scheduled = executor.submit(collector.collect_scheduled)
            assert entered.wait(timeout=4)
            waiting = _status(client)
            assert waiting["phase"] == "running" and waiting["running"]
            assert waiting["scope"] == ("full" if first == "manual" else "recent")
            response = client.put(ENDPOINT, json={"enabled": True, "interval_minutes": 5, "use_account": True})
            assert response.status_code == 409, response.text
            if first == "manual":
                assert collector.collect_scheduled() is None
            else:
                assert client.post(f"{ENDPOINT}/run").status_code == 409
                with pytest.raises(collector.CollectionBusy):
                    collector._claim(False, "full")
                pause = client.post(f"{ENDPOINT}/pause")
                assert pause.status_code == 200 and pause.json()["pause_requested"]
        finally:
            release.set()
        if scheduled:
            paused = scheduled.result(timeout=5)
            assert paused["phase"] == "paused" and paused["schedule_blocked"]
    assert launches == [first == "manual"]

    if first == "scheduled":
        assert collector.collect_scheduled() is None
        _start(client, recent=True)
        assert not _wait_for_end(client)["schedule_blocked"]
    assert _wait_for_end(client)["phase"] == "completed"


def test_expired_legacy_run_is_persisted_as_recoverable_failure(client, clock, monkeypatch):
    _legacy_state(enabled=True, purpose="recent", owner="abandoned-worker", lease_until=clock.now - 1,
                  recent={"stage": "reading", "started_at": clock.now - 600, "discovered": 3})

    failed = _status(client)
    assert (failed["phase"], failed["running"], failed["schedule_blocked"]) == ("failed", False, True)
    assert failed["last_run"]["discovered"] == 3 and failed["last_run"]["finished_at"] > 0
    with collector.sqlite_connection() as conn:
        row = conn.execute("SELECT value FROM app_metadata WHERE key = ?", (collector.STATE_KEY,)).fetchone()
        persisted = json.loads(row[0])
    assert not persisted["owner"] and persisted["lease_until"] == 0
    assert persisted["recent"]["stage"] == "failed"
    assert collector.collect_scheduled() is None

    @contextmanager
    def open_browser(**_):
        yield [], _detail

    monkeypatch.setattr(collector, "recent_source", open_browser)
    assert collector.collect()["phase"] == "completed"
    assert not _status(client)["schedule_blocked"]


def test_inactive_legacy_wait_does_not_replace_newer_run_status(client, clock):
    _legacy_state(
        enabled=True, purpose="recent",
        recent={"stage": "complete", "finished_at": clock.now - 60},
        full={"stage": "verification", "finished_at": clock.now - 120},
    )

    status = _status(client)
    assert status["phase"] == "completed" and not status["schedule_blocked"]
    assert status["last_run"]["scope"] == "recent"
    assert status["full"]["stage"] == "failed"
    assert status["full"]["reason"] == "verification_failed"


def test_closed_window_releases_active_verification_run_without_exposing_exception(client, monkeypatch):
    def open_browser(*, use_account, interactive, on_status):
        on_status("verification", "")
        raise IncompleteInventory("private browser diagnostic", reason="browser_closed")

    monkeypatch.setattr(collector, "inventory_source", open_browser)
    _configure(client, enabled=True)
    _start(client)

    failed = _wait_for_end(client)
    assert failed["phase"] == "failed" and failed["schedule_blocked"]
    assert failed["last_run"]["reason"] == "browser_closed"
    assert "private browser diagnostic" not in json.dumps(failed)
    assert collector.collect_scheduled() is None
    with collector.sqlite_connection() as conn:
        assert not collector._read(conn).owner


def test_worker_start_failure_releases_claim_and_allows_retry(client, monkeypatch):
    thread = Mock()
    thread.start.side_effect = RuntimeError("simulated launch error")
    with monkeypatch.context() as patch:
        patch.setattr(collector, "Thread", Mock(return_value=thread))
        response = client.post(f"{ENDPOINT}/run")
    assert response.status_code == 202, response.text
    thread.start.assert_called_once()
    failed = _status(client)
    assert failed["phase"] == "failed" and not failed["running"]
    assert failed["last_run"]["scope"] == "full" and failed["last_run"]["reason"] == "worker_start_failed"

    @contextmanager
    def open_browser(**_):
        yield [], _detail

    monkeypatch.setattr(collector, "inventory_source", open_browser)
    _start(client)
    assert _wait_for_end(client)["phase"] == "completed"


def test_switching_modes_does_not_mix_or_clear_full_inventory_progress(client, monkeypatch):
    account_login_expired = True
    reads = []

    @contextmanager
    def open_browser(*, use_account, interactive, on_status):
        def read_detail(item):
            reads.append((use_account, item))
            if item == "A2" and account_login_expired:
                raise LoginNeeded("模拟详情页会话失效", reason="login_expired")
            return _detail(item)

        yield (["A1", "A2"] if use_account else ["G1"]), read_detail

    monkeypatch.setattr(collector, "inventory_source", open_browser)
    _configure(client, use_account=True)
    _start(client)
    failed = _wait_for_end(client)
    assert failed["required_action"] == "login"
    assert failed["full"]["discovered"] == 2 and failed["full"]["processed"] == 1

    _configure(client, use_account=False)
    _start(client)
    guest = _wait_for_end(client)
    assert (guest["phase"], guest["full"]["discovered"], guest["full"]["processed"]) == ("completed", 1, 1)
    assert reads == [(True, "A1"), (True, "A2"), (False, "G1")]

    account_login_expired = False
    _configure(client, use_account=True)
    _start(client)
    account = _wait_for_end(client)
    assert (account["phase"], account["full"]["discovered"], account["full"]["processed"]) == ("completed", 2, 2)
    assert reads[-1:] == [(True, "A2")]
    assert len(reads) == 4
    with collector.sqlite_connection() as conn:
        stored = conn.execute("SELECT platform_item_id FROM game_accounts WHERE platform='panzhi'").fetchall()
        history = conn.execute(
            "SELECT value FROM app_metadata WHERE key LIKE ?",
            (f"{collector.STATE_KEY}:history:full:%",),
        ).fetchall()
    assert {row[0] for row in stored} == {"A1", "A2", "G1"}
    reports = [json.loads(row[0]) for row in history]
    assert {(report["with_account"], report["stage"], report["processed"]) for report in reports} == {
        (True, "failed", 1), (True, "completed", 2), (False, "completed", 1),
    }


def test_legacy_full_queue_can_resume_with_original_outcomes_intact(client, monkeypatch):
    _legacy_state(purpose="full", full={"stage": "incomplete", "discovered": 2, "processed": 1,
                                        "added": 1, "finished_at": 1})
    with collector.sqlite_connection() as conn, conn:
        conn.execute("CREATE TABLE panzhi_inventory_queue (item TEXT PRIMARY KEY, outcome TEXT)")
        conn.executemany("INSERT INTO panzhi_inventory_queue VALUES (?, ?)", [("G1", "added"), ("G2", None)])
    read_detail = Mock(side_effect=_detail)

    @contextmanager
    def open_browser(**_):
        yield ["G1", "G2"], read_detail

    monkeypatch.setattr(collector, "inventory_source", open_browser)
    _start(client)
    done = _wait_for_end(client)
    assert (done["phase"], done["full"]["discovered"], done["full"]["processed"]) == ("completed", 2, 2)
    read_detail.assert_called_once_with("G2")
    with collector.sqlite_connection() as conn:
        old_rows = conn.execute("SELECT item, outcome FROM panzhi_inventory_queue ORDER BY item").fetchall()
    assert [tuple(row) for row in old_rows] == [("G1", "added"), ("G2", None)]


def test_recent_checkpoint_remains_scoped_to_access_mode(client, monkeypatch):
    listings = {False: ["G1"], True: ["A1"]}
    reads = []

    @contextmanager
    def open_browser(*, use_account, interactive, on_status):
        def read_detail(item):
            reads.append((use_account, item))
            return _detail(item)

        yield listings[use_account], read_detail

    monkeypatch.setattr(collector, "recent_source", open_browser)
    assert collector.collect()["recent"]["discovered"] == 1
    _configure(client, use_account=True)
    assert collector.collect()["recent"]["discovered"] == 1
    listings = {False: ["G2", "G1", "A1"], True: ["A2", "A1", "G1"]}

    _configure(client, use_account=False)
    assert collector.collect()["recent"]["discovered"] == 1
    _configure(client, use_account=True)
    assert collector.collect()["recent"]["discovered"] == 1
    assert reads == [(False, "G1"), (True, "A1"), (False, "G2"), (True, "A2")]
