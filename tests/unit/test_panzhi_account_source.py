import json
from contextlib import contextmanager
from unittest.mock import Mock

import pytest

from src.infrastructure.adapters import panzhi_inventory as inventory
from src.infrastructure.config.settings import get_panzhi_login
from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage
from src.services import panzhi_collection as collector


def test_local_login_config_precedence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for key in ("PANZHI_USERNAME", "PANZHI_PASSWORD"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / ".env").write_text("PANZHI_USERNAME=base-user\nPANZHI_PASSWORD=base-password\n")
    (tmp_path / ".env.local").write_text("PANZHI_USERNAME=local-user\nPANZHI_PASSWORD=local-password\n")
    creds = get_panzhi_login()
    assert creds.username.get_secret_value() == "local-user"
    assert creds.password.get_secret_value() == "local-password"
    assert "local-password" not in repr(creds)


@pytest.mark.parametrize("stage", ["login", "verification"])
def test_account_scheduler_waits_for_manual_resume(tmp_path, monkeypatch, stage):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(tmp_path / "collector.sqlite3"))
    bootstrap_sqlite_storage(legacy_config_file=None)
    legacy_state = {"enabled": True, "use_account": True, "purpose": "full",
                    "full": {"with_account": True, "stage": stage, "finished_at": 1}}
    with collector.sqlite_connection() as conn, conn:
        conn.execute("INSERT INTO app_metadata (key, value) VALUES (?, ?)",
                     (collector.STATE_KEY, json.dumps(legacy_state)))
    monkeypatch.setattr(collector, "_run_recent", lambda *_: pytest.fail("unexpected login retry"))
    status = collector.status()
    assert status["phase"] == "failed"
    assert status["required_action"] == stage
    assert status["schedule_blocked"]
    assert collector.collect_scheduled() is None


def test_paused_inventory_does_not_pause_latest_schedule(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("APP_DATABASE_FILE", str(tmp_path / "collector.sqlite3"))
    bootstrap_sqlite_storage(legacy_config_file=None)
    legacy_state = {"enabled": True, "use_account": True, "purpose": "full",
                    "full": {"with_account": True, "stage": "paused", "finished_at": 1}}
    with collector.sqlite_connection() as conn, conn:
        conn.execute("INSERT INTO app_metadata (key, value) VALUES (?, ?)",
                     (collector.STATE_KEY, json.dumps(legacy_state)))

    @contextmanager
    def account_recent(*, use_account, interactive, on_status):
        assert use_account and not interactive
        yield [], Mock()

    monkeypatch.setattr(collector, "recent_source", account_recent)
    monkeypatch.setattr(collector, "_follow_pages", Mock())
    state = collector.collect_scheduled()
    assert state["recent"]["stage"] == "completed"
    assert state["full"]["stage"] == "paused"


def test_recent_account_mode_reads_listing_and_details_in_the_same_session(monkeypatch):
    page = object()
    fetch = Mock(return_value="detail")

    @contextmanager
    def signed_in(**options):
        assert options["latest"] and not options["interactive"]
        yield page, fetch

    monkeypatch.setattr(inventory, "account_source", signed_in)
    with inventory.recent_source(use_account=True, interactive=False, on_status=Mock()) as (listing, read_detail):
        assert listing is page
        assert read_detail("A1") == "detail"
    fetch.assert_called_once_with("A1")

