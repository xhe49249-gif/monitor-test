import io
import json
import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from unittest.mock import Mock

import pytest

from src.domain.models.account_rule import MonitoringPlanInput
from src.infrastructure.adapters.panzhi_a2_browser import PageHttpError
from src.infrastructure.adapters.panzhi_inventory import (
    IncompleteInventory, ListingUnavailable, LoginNeeded, VerificationNeeded,
)
from src.infrastructure.adapters.panzhi_web import parse_detail
from src.infrastructure.persistence.game_account_repository import save_collected_account
from src.infrastructure.persistence.monitoring_plan_repository import create_plan
from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage
from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.services import panzhi_a2 as trial
from src.services import panzhi_collection as collector


MOCK_USERNAME = "fixture-user-134d"
MOCK_PASSWORD = "fixture-pass-77b8"


def _detail(item):
    return f'<meta name="description" content="王者荣耀，商品编号{item}，售价：328元"><h1>测试商品 {item}</h1>'


def _confirmation(prompt):
    token = re.search(r"START A2 [0-9A-F]{6}", prompt)
    assert token is not None
    return token.group()


def _saved_ids(database):
    with sqlite_connection(str(database)) as conn:
        return [row[0] for row in conn.execute("SELECT platform_item_id FROM game_accounts ORDER BY id")]


def _state(database):
    with sqlite_connection(str(database)) as conn:
        return collector._read(conn)


def _write_state(database, **changes):
    with sqlite_connection(str(database)) as conn, conn:
        state = collector._read(conn)
        collector._write(conn, state.model_copy(update=changes))


@pytest.fixture
def storage(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    database = tmp_path / "app.sqlite3"
    backup = tmp_path / "verified-backup.sqlite3"
    profile = tmp_path / "panzhi-browser"
    profile.mkdir()
    (profile / "existing-profile.marker").write_text("mock profile", encoding="utf-8")
    monkeypatch.setenv("APP_DATABASE_FILE", str(database))
    bootstrap_sqlite_storage(legacy_config_file=None)
    _write_state(database, use_account=True, enabled=False)
    with closing(sqlite3.connect(database)) as source, closing(sqlite3.connect(backup)) as target:
        source.backup(target)
    return database, backup, profile


@pytest.fixture
def browser(storage, monkeypatch):
    _, _, profile = storage
    operations = []
    detail = Mock(side_effect=_detail)
    view = Mock()
    view.open_login_page.side_effect = lambda: operations.append("login_page")
    view.login_with_credentials.side_effect = lambda *_: operations.append("auto_login")
    view.wait_for_login.side_effect = lambda: operations.append("login")
    view.read_first_page.side_effect = lambda limit: (operations.append(("list", limit)) or ["P1", "P2", "P3"])
    view.read_detail.side_effect = detail

    @contextmanager
    def open_mock(used_profile, *, defer_login_page=False):
        assert used_profile == profile
        operations.append("open_deferred" if defer_login_page else "open")
        try:
            yield view
        finally:
            operations.append("close")

    monkeypatch.setattr(trial, "open_account_browser", open_mock)
    return view, detail, operations


def _run(storage, confirm=_confirmation):
    database, backup, _ = storage
    reports = []
    exit_code = trial.run_once(database, backup, confirm=confirm, report=reports.append)
    return exit_code, json.loads(reports[-1])


def _run_auto(storage, confirm):
    database, backup, _ = storage
    reports = []
    exit_code = trial.run_once(database, backup, auto_login=True, confirm=confirm, report=reports.append)
    return exit_code, json.loads(reports[-1]), reports


def _write_mock_credentials(storage):
    database, _, _ = storage
    (database.parent / ".env").write_text(
        f"PANZHI_USERNAME={MOCK_USERNAME}\nPANZHI_PASSWORD={MOCK_PASSWORD}\n", encoding="utf-8",
    )


def test_login_waits_for_confirmation_then_reads_at_most_ten_details(storage, browser):
    database, _, profile = storage
    view, detail, operations = browser
    items = [f"P{index}" for index in range(1, 13)]
    view.read_first_page.side_effect = None
    view.read_first_page.return_value = items

    def confirm(prompt):
        assert operations == ["open", "login"]
        view.read_first_page.assert_not_called()
        view.read_detail.assert_not_called()
        assert _saved_ids(database) == []
        return _confirmation(prompt)

    exit_code, result = _run(storage, confirm)

    assert exit_code == 0
    assert operations == ["open", "login", "close"]
    view.read_first_page.assert_called_once_with(10)
    assert [call.args[0] for call in detail.call_args_list] == items[:10]
    assert _saved_ids(database) == items[:10]
    assert (result["discovered"], result["details_read"], result["added"]) == (10, 10, 10)
    assert (profile / "existing-profile.marker").read_text(encoding="utf-8") == "mock profile"


@pytest.mark.parametrize("answer", ["", "START A2", "start a2", "START A2 12345", None])
def test_unconfirmed_or_closed_prompt_does_not_start_collection(storage, browser, answer):
    database, _, _ = storage
    view, _, operations = browser
    before = _state(database)

    def confirm(prompt):
        _confirmation(prompt)
        if answer is None:
            raise EOFError
        return answer

    exit_code, _ = _run(storage, confirm)

    assert exit_code == 2
    assert operations == ["open", "login", "close"]
    view.read_first_page.assert_not_called()
    view.read_detail.assert_not_called()
    assert _saved_ids(database) == []
    assert _state(database) == before


@pytest.mark.parametrize("error", (
    VerificationNeeded("mock CAPTCHA"),
    LoginNeeded("mock expired login", reason="login_expired"),
    IncompleteInventory("mock blocked request", reason="access_restricted"),
    IncompleteInventory("mock closed window", reason="browser_closed"),
    ListingUnavailable("mock unavailable detail"),
    None,
))
def test_first_detail_or_parse_failure_stops_and_keeps_committed_items(storage, browser, error):
    database, _, _ = storage
    view, detail, _ = browser
    failed_detail = error if error is not None else "<h1>Mock detail with missing metadata</h1>"
    detail.side_effect = [_detail("P1"), failed_detail]

    exit_code, result = _run(storage)

    assert exit_code == 1
    view.read_first_page.assert_called_once_with(10)
    assert [call.args[0] for call in detail.call_args_list] == ["P1", "P2"]
    assert _saved_ids(database) == ["P1"]
    assert result["added"] == 1
    assert result["details_read"] == (1 if error is not None else 2)
    assert result["current_item"] == "P2"
    assert result["reason"]
    assert not _state(database).owner


def test_verification_during_login_stops_before_prompt_or_list(storage, browser):
    database, _, _ = storage
    view, _, operations = browser
    view.wait_for_login.side_effect = VerificationNeeded("mock CAPTCHA")
    confirm = Mock(return_value="START A2")

    exit_code, result = _run(storage, confirm)

    assert exit_code == 1
    assert result["reason"] == "verification_required"
    assert operations == ["open", "close"]
    view.wait_for_login.assert_called_once()
    confirm.assert_not_called()
    view.read_first_page.assert_not_called()
    view.read_detail.assert_not_called()
    assert _saved_ids(database) == []


def test_auto_login_uses_local_credentials_and_waits_for_second_confirmation(storage, browser, monkeypatch, capsys):
    database, _, _ = storage
    view, detail, operations = browser
    before = _state(database)
    _write_mock_credentials(storage)
    monkeypatch.setenv("PANZHI_USERNAME", "unused-host-user")
    monkeypatch.setenv("PANZHI_PASSWORD", "unused-host-password")
    monkeypatch.setenv("DEBUG", "pw:api")
    monkeypatch.setenv("PWDEBUG", "1")

    def login_without_debug(*_):
        assert "DEBUG" not in os.environ and "PWDEBUG" not in os.environ
        operations.append("auto_login")

    view.login_with_credentials.side_effect = login_without_debug

    def confirm(prompt):
        assert operations == ["open_deferred", "login_page", "auto_login"]
        view.login_with_credentials.assert_called_once_with(MOCK_USERNAME, MOCK_PASSWORD)
        view.wait_for_login.assert_not_called()
        view.read_first_page.assert_not_called()
        view.read_detail.assert_not_called()
        assert _state(database) == before
        assert _saved_ids(database) == []
        assert MOCK_USERNAME not in prompt and MOCK_PASSWORD not in prompt
        return _confirmation(prompt)

    exit_code, result, reports = _run_auto(storage, confirm)

    assert exit_code == 0
    assert operations == ["open_deferred", "login_page", "auto_login", ("list", 10), "close"]
    view.read_first_page.assert_called_once_with(10)
    assert [call.args[0] for call in detail.call_args_list] == ["P1", "P2", "P3"]
    assert result["added"] == 3
    assert os.environ["DEBUG"] == "pw:api" and os.environ["PWDEBUG"] == "1"
    output = capsys.readouterr()
    rendered = "\n".join([*reports, output.out, output.err])
    assert MOCK_USERNAME not in rendered and MOCK_PASSWORD not in rendered


@pytest.mark.parametrize(("contents", "missing"), [
    (None, ["PANZHI_USERNAME", "PANZHI_PASSWORD"]),
    (f"PANZHI_USERNAME={MOCK_USERNAME}\n", ["PANZHI_PASSWORD"]),
    ("PANZHI_PASSWORD=\n", ["PANZHI_USERNAME", "PANZHI_PASSWORD"]),
])
def test_auto_login_rejects_incomplete_local_credentials_without_host_fallback(
    storage, browser, monkeypatch, capsys, contents, missing,
):
    database, _, _ = storage
    view, _, operations = browser
    if contents is not None:
        (database.parent / ".env").write_text(contents, encoding="utf-8")
    monkeypatch.setenv("PANZHI_USERNAME", MOCK_USERNAME)
    monkeypatch.setenv("PANZHI_PASSWORD", MOCK_PASSWORD)
    confirm = Mock()

    exit_code, result, reports = _run_auto(storage, confirm)

    assert exit_code == 1
    assert result["reason"] == "login_credentials_missing"
    assert result["missing_env_keys"] == missing
    assert operations == []
    confirm.assert_not_called()
    view.login_with_credentials.assert_not_called()
    view.read_first_page.assert_not_called()
    output = capsys.readouterr()
    rendered = "\n".join([*reports, output.out, output.err])
    assert MOCK_USERNAME not in rendered and MOCK_PASSWORD not in rendered


@pytest.mark.parametrize("stage", ["open_login_page", "login_with_credentials"])
def test_auto_login_pauses_on_verification_and_exit_prompt_cannot_start_collection(
    storage, browser, capsys, stage,
):
    database, _, _ = storage
    view, _, operations = browser
    before = _state(database)
    _write_mock_credentials(storage)
    getattr(view, stage).side_effect = VerificationNeeded(f"{MOCK_USERNAME} {MOCK_PASSWORD}")
    prompts = []

    def acknowledge_pause(prompt):
        assert "close" not in operations
        assert "START A2" not in prompt
        assert MOCK_USERNAME not in prompt and MOCK_PASSWORD not in prompt
        prompts.append(prompt)
        return "START A2 ABCDEF"

    exit_code, result, reports = _run_auto(storage, acknowledge_pause)

    assert exit_code != 0
    assert (result["status"], result["reason"]) == ("paused", "verification_required")
    assert len(prompts) == 1
    assert operations[-1] == "close"
    view.wait_for_login.assert_not_called()
    view.read_first_page.assert_not_called()
    view.read_detail.assert_not_called()
    assert _state(database) == before
    assert _saved_ids(database) == []
    output = capsys.readouterr()
    rendered = "\n".join([*reports, output.out, output.err])
    assert MOCK_USERNAME not in rendered and MOCK_PASSWORD not in rendered


def test_auto_login_rejected_credentials_do_not_leak_or_prompt_for_collection(storage, browser, capsys):
    database, _, _ = storage
    view, _, _ = browser
    _write_mock_credentials(storage)
    view.login_with_credentials.side_effect = LoginNeeded(
        f"{MOCK_USERNAME} {MOCK_PASSWORD}", reason="login_failed",
    )
    confirm = Mock()

    exit_code, result, reports = _run_auto(storage, confirm)

    assert exit_code == 1 and result["reason"] == "login_failed"
    confirm.assert_not_called()
    view.login_with_credentials.assert_called_once_with(MOCK_USERNAME, MOCK_PASSWORD)
    view.read_first_page.assert_not_called()
    assert _saved_ids(database) == []
    output = capsys.readouterr()
    rendered = "\n".join([*reports, output.out, output.err])
    assert MOCK_USERNAME not in rendered and MOCK_PASSWORD not in rendered


@pytest.mark.parametrize("blocked_state", [
    {"enabled": True},
    {"use_account": False},
    {"owner": "other-job", "lease_until": 2_000_000_000_000},
])
def test_preflight_rejects_unsafe_target_before_browser_opens(storage, browser, blocked_state):
    database, _, _ = storage
    _, _, operations = browser
    _write_state(database, **blocked_state)
    confirm = Mock(return_value="START A2")

    exit_code, _ = _run(storage, confirm)

    assert exit_code == 1
    assert operations == []
    assert _state(database).model_dump(include=set(blocked_state)) == blocked_state
    confirm.assert_not_called()


def test_bad_backup_is_rejected_before_browser_opens(storage, browser):
    _, backup, _ = storage
    _, _, operations = browser
    backup.write_text("invalid SQLite backup", encoding="utf-8")

    exit_code, _ = _run(storage)

    assert exit_code == 1
    assert operations == []


def test_target_state_is_checked_again_after_explicit_confirmation(storage, browser):
    database, _, _ = storage
    view, _, _ = browser

    def turn_on_schedule_at_the_prompt(prompt):
        _write_state(database, enabled=True)
        return _confirmation(prompt)

    exit_code, _ = _run(storage, turn_on_schedule_at_the_prompt)

    assert exit_code == 1
    view.read_first_page.assert_not_called()
    view.read_detail.assert_not_called()
    assert _saved_ids(database) == []
    assert _state(database).enabled
    assert not _state(database).owner


def test_a2_database_binding_survives_environment_change_at_confirmation(storage, browser, monkeypatch):
    database, _, _ = storage
    view, _, _ = browser
    alternate = database.with_name("other.sqlite3")
    with closing(sqlite3.connect(database)) as source, closing(sqlite3.connect(alternate)) as target:
        source.backup(target)
    before = _state(alternate)

    def redirect_database_at_the_prompt(prompt):
        monkeypatch.setenv("APP_DATABASE_FILE", str(alternate))
        return _confirmation(prompt)

    exit_code, result = _run(storage, redirect_database_at_the_prompt)

    assert exit_code == 0
    assert result["added"] == 3
    view.read_first_page.assert_called_once_with(10)
    assert _saved_ids(database) == ["P1", "P2", "P3"]
    assert _state(database).last.stage == "completed"
    assert not _state(database).owner
    assert _saved_ids(alternate) == []
    assert _state(alternate) == before


def test_a2_reports_typed_http_status_without_raw_exception_text(storage, browser):
    database, _, _ = storage
    _, detail, _ = browser
    restriction = PageHttpError(403, reason="access_restricted")
    sentinel = "mock-secret-cookie-marker"
    restriction.args = (sentinel,)
    detail.side_effect = restriction

    exit_code, result = _run(storage)

    assert exit_code == 1
    assert (result["reason"], result["http_status"], result["current_item"]) == ("access_restricted", 403, "P1")
    assert "HTTP 403" in result["message"]
    assert sentinel not in json.dumps(result, ensure_ascii=False)
    stored_report = _state(database).last.model_dump_json()
    assert "HTTP 403" in stored_report
    assert sentinel not in stored_report
    detail.assert_called_once_with("P1")
    assert _saved_ids(database) == []


def test_a2_keeps_history_and_checkpoints_and_evaluates_without_notifying(storage, browser):
    database, _, _ = storage
    view, _, _ = browser
    view.read_first_page.side_effect = None
    view.read_first_page.return_value = ["P1"]
    stamp = time.time() - 60
    previous = collector.RunReport(
        stage="completed", with_account=True, run_id="preexisting-run", started_at=stamp, finished_at=stamp + 1,
    )
    checkpoints = {
        "cursor": 24,
        "initialized": True,
        "recent_anchors": ["OLDER"],
        "recent_checkpoint_at": stamp,
        "recent_by_mode": {"guest": collector.RecentCheckpoint(anchors=["GUEST"], checked_at=stamp - 60)},
        "full": collector.InventoryProgress(stage="completed", scan_id="earlier-scan", processed=12),
    }
    _write_state(database, recent=previous, last=previous, **checkpoints)
    with sqlite_connection(str(database)) as conn, conn:
        collector._archive_run(conn, "recent", previous)
        record, payload = parse_detail("OLD", _detail("OLD"))
        save_collected_account(conn, record, payload, on_saved=lambda *_: None)
    plan = create_plan(MonitoringPlanInput(name="A2 模拟筛选", rule=None, preferred_skins=["测试皮肤"]))
    with sqlite_connection(str(database)) as conn, conn:
        conn.execute(
            """INSERT INTO account_plan_notification_settings
                (plan_id, enabled, notify_first_match, notify_price_drop, important_fields_json)
                VALUES (?, 1, 1, 1, '[]')""",
            (plan.id,),
        )

    exit_code, _ = _run(storage)

    assert exit_code == 0
    state = _state(database)
    assert {key: getattr(state, key) for key in checkpoints} == checkpoints
    assert not state.enabled and not state.owner
    assert _saved_ids(database) == ["OLD", "P1"]
    with sqlite_connection(str(database)) as conn:
        history = conn.execute(
            "SELECT value FROM app_metadata WHERE key=?",
            (f"{collector.STATE_KEY}:history:recent:{previous.run_id}",),
        ).fetchone()
        assert collector.RunReport.model_validate_json(history[0]) == previous
        assert conn.execute("SELECT COUNT(*) FROM game_account_observations").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM monitoring_plan_matches").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM account_notification_events").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM account_notification_attempts").fetchone()[0] == 0
        source = conn.execute(
            """SELECT i.raw_content FROM game_account_inputs i
               JOIN game_account_observations o ON o.input_id=i.id JOIN game_accounts a ON a.id=o.account_id
               WHERE a.platform='panzhi' AND a.platform_item_id='P1'""",
        ).fetchone()[0]
        assert json.loads(source) == parse_detail("P1", _detail("P1"))[0]


def test_cli_rejects_redirected_confirmation_input(storage, monkeypatch, capsys):
    database, backup, _ = storage
    invoked = Mock(return_value=0)
    monkeypatch.setattr(trial, "run_once", invoked)
    monkeypatch.setattr(trial.sys, "stdin", io.StringIO("START A2 123ABC\n"))
    root = database.parent
    monkeypatch.setattr(trial, "__file__", str(root / "src" / "services" / "panzhi_a2.py"))

    with pytest.raises(SystemExit) as rejected:
        trial.main(["--database", str(root / "data" / "app.sqlite3"), "--backup", str(backup)])

    assert rejected.value.code != 0
    assert "交互终端" in capsys.readouterr().err
    invoked.assert_not_called()


@pytest.mark.parametrize(("flags", "expected"), [([], False), (["--auto-login"], True)])
def test_cli_only_selects_auto_login_with_explicit_flag(storage, monkeypatch, flags, expected):
    database, backup, _ = storage
    root = database.parent
    target = root / "data" / "app.sqlite3"
    invoked = Mock(return_value=0)
    monkeypatch.setattr(trial, "run_once", invoked)
    monkeypatch.setattr(trial, "__file__", str(root / "src" / "services" / "panzhi_a2.py"))
    monkeypatch.setattr(trial.sys, "stdin", Mock(isatty=Mock(return_value=True)))

    assert trial.main(["--database", str(target), "--backup", str(backup), *flags]) == 0

    invoked.assert_called_once()
    assert invoked.call_args.args == (target, backup)
    assert invoked.call_args.kwargs["auto_login"] is expected
