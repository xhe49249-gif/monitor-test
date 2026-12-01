from unittest.mock import Mock

from src.infrastructure.config.settings import get_panzhi_login
from src.services import panzhi_collection as collector
from contextlib import contextmanager

import pytest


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


@pytest.mark.parametrize("stage", ["login", "verification", "paused"])
def test_account_scheduler_waits_for_manual_resume(monkeypatch, stage):
    from contextlib import nullcontext
    state = collector.CollectionState(enabled=True, use_account=True,
                                      full=collector.InventoryProgress(with_account=True, stage=stage))
    monkeypatch.setattr(collector, "sqlite_connection", lambda: nullcontext(None))
    monkeypatch.setattr(collector, "_read", lambda _: state)
    monkeypatch.setattr(collector, "_claim", lambda *_: pytest.fail("unexpected login retry"))
    monkeypatch.setattr(collector, "collect", lambda **_: pytest.fail("unexpected fallback"))
    assert collector.collect_scheduled() is None


def test_recent_account_mode_reads_listing_and_details_in_the_same_session(monkeypatch):
    page = object()
    fetch = Mock(return_value="detail")
    @contextmanager
    def signed_in(**options):
        assert options["latest"] and not options["interactive"]
        yield page, fetch

    monkeypatch.setattr(collector, "account_source", signed_in)
    monkeypatch.setattr(collector, "_ids", lambda active: ["A1"] if active is page else [])
    monkeypatch.setattr(collector, "_watchlist", lambda _: [])
    monkeypatch.setattr(collector, "parse_detail", lambda item, html: (item, html))
    monkeypatch.setattr(collector.time, "sleep", lambda _: None)
    records = []
    report = collector.RunReport()
    collector._fetch(collector.CollectionState(use_account=True), report, records)
    assert records == [("A1", "detail")]
    assert report.discovered == 1
    fetch.assert_called_once_with("A1")

