from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.infrastructure.adapters import panzhi_inventory as inventory


def test_recent_listing_processes_each_page_in_order_and_stops_at_checkpoint(monkeypatch):
    page = Mock(url=inventory.LIST_URL, frames=[])
    next_page = page.get_by_role.return_value.or_.return_value.first
    next_page.count.return_value = 1
    next_page.is_visible.return_value = True
    next_page.is_disabled.return_value = False
    pages = iter((["new-4", "new-3"], ["new-3", "new-2", "previous", "older"]))
    events = []
    next_page.click.side_effect = lambda **_: events.append("next")
    monkeypatch.setattr(inventory, "_ids", lambda _: next(pages))
    monkeypatch.setattr(inventory, "_verify_access", lambda *_: False)
    monkeypatch.setattr(inventory, "_displayed", lambda *_: False)

    inventory._follow_pages(page, False, events.append, Mock(), stop_at={"previous"})

    assert events == [["new-4", "new-3"], "next", ["new-2"]]


def test_recent_walk_waits_while_next_page_is_temporarily_disabled(monkeypatch):
    page = Mock(url=inventory.LIST_URL, frames=[])
    next_page = page.get_by_role.return_value.or_.return_value.first
    next_page.count.return_value = 1
    next_page.is_visible.return_value = True
    snapshots = iter(((False, ["new-2"]), (True, ["new-2"]), (False, ["new-1", "previous"])))
    batches = []

    def ids(_):
        disabled, visible_ids = next(snapshots)
        next_page.is_disabled.return_value = disabled
        return visible_ids

    monkeypatch.setattr(inventory, "_ids", ids)
    monkeypatch.setattr(inventory, "_verify_access", lambda *_: False)
    monkeypatch.setattr(inventory, "_displayed", lambda *_: False)

    inventory._follow_pages(page, False, batches.append, Mock(), stop_at={"previous"})

    assert batches == [["new-2"], ["new-1"]]
    next_page.click.assert_called_once()


def test_recent_walk_accepts_caller_confirmed_boundary_before_next_page(monkeypatch):
    page = Mock(url=inventory.LIST_URL, frames=[])
    items = Mock(return_value=False)
    monkeypatch.setattr(inventory, "_ids", lambda _: ["new-2", "new-1"])
    monkeypatch.setattr(inventory, "_verify_access", lambda *_: False)

    inventory._follow_pages(page, False, items, Mock())

    items.assert_called_once_with(["new-2", "new-1"])
    page.get_by_role.assert_not_called()


def test_recent_walk_reports_unconfirmed_end(monkeypatch):
    page = Mock(url=inventory.LIST_URL, frames=[])
    page.get_by_role.return_value.or_.return_value.first.count.return_value = 0
    items = Mock()
    clock = iter((0, 29))
    monkeypatch.setattr(inventory.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(inventory, "_ids", lambda _: [])
    monkeypatch.setattr(inventory, "_verify_access", lambda *_: False)
    monkeypatch.setattr(inventory, "_displayed", lambda *_: False)

    with pytest.raises(inventory.IncompleteInventory, match="列表末尾"):
        inventory._follow_pages(page, False, items, Mock(), stop_at={"previous"})

    items.assert_not_called()


def test_latest_sort_surfaces_verification_before_sort_controls_load(monkeypatch):
    page = Mock(url=inventory.LIST_URL, frames=[])
    monkeypatch.setattr(inventory, "_challenge", lambda _, pattern: pattern is inventory._VERIFY)

    with pytest.raises(inventory.VerificationNeeded, match="人工验证"):
        inventory._select_latest(page, False, Mock())

    page.wait_for_timeout.assert_not_called()


@pytest.mark.parametrize("interactive", [False, True])
def test_detail_challenge_stops_scheduled_attempt_or_waits_for_manual_verification(monkeypatch, interactive):
    page = Mock(url=inventory.LIST_URL, frames=[])
    detail = page.context.new_page.return_value
    detail.url = f"{inventory.BASE}/goodsDetails/P1/6"
    detail.goto.side_effect = [SimpleNamespace(status=403), SimpleNamespace(status=200)]
    detail.content.return_value = "detail"
    manual_verification_completed = False
    on_status = Mock()

    def wait_for_verification(active_page, callback):
        nonlocal manual_verification_completed
        assert active_page is detail and callback is on_status
        detail.bring_to_front.assert_called_once_with()
        detail.goto.assert_called_once()
        detail.content.assert_not_called()
        manual_verification_completed = True

    monkeypatch.setattr(inventory, "_challenge", lambda _, pattern: pattern is inventory._VERIFY and not manual_verification_completed)
    monkeypatch.setattr(inventory, "_wait_for_verification", wait_for_verification)
    read_detail = inventory._detail_reader(page, interactive, on_status)

    if interactive:
        assert read_detail("P1") == "detail"
        assert manual_verification_completed
        assert detail.goto.call_count == 2
    else:
        with pytest.raises(inventory.VerificationNeeded):
            read_detail("P1")
        assert not manual_verification_completed
        assert detail.goto.call_count == 1
        detail.content.assert_not_called()


@pytest.mark.parametrize("status, expected", [
    (404, inventory.ListingUnavailable),
    (410, inventory.ListingUnavailable),
    (403, inventory.IncompleteInventory),
    (429, inventory.IncompleteInventory),
])
def test_detail_separates_unavailable_listings_from_retryable_http_failures(monkeypatch, status, expected):
    page = Mock(url=inventory.LIST_URL, frames=[])
    detail = page.context.new_page.return_value
    detail.url = f"{inventory.BASE}/goodsDetails/P1/6"
    detail.frames = []
    detail.goto.return_value = SimpleNamespace(status=status)
    monkeypatch.setattr(inventory, "_verify_access", lambda *_: False)

    with pytest.raises(expected, match=f"HTTP {status}") as error:
        inventory._detail_reader(page, False, Mock())("P1")
    if status in (403, 429):
        assert error.value.reason == "access_restricted"
    detail.goto.assert_called_once()


@pytest.fixture
def browser_pages(monkeypatch, tmp_path):
    chromium = Mock()
    listing = Mock(url=inventory.LIST_URL, frames=[])
    details = Mock(url=f"{inventory.BASE}/goodsDetails/P1/6", frames=[])
    for page in (listing, details):
        page.goto.return_value = SimpleNamespace(status=200)
    details.content.return_value = "detail"
    for ctx in (
        chromium.launch.return_value.new_context.return_value,
        chromium.launch_persistent_context.return_value,
    ):
        ctx.pages = []
        ctx.new_page.side_effect = [listing, details]

    @contextmanager
    def start_playwright():
        yield SimpleNamespace(chromium=chromium)

    monkeypatch.setenv("APP_DATABASE_FILE", str(tmp_path / "collector.sqlite3"))
    monkeypatch.setattr(inventory, "sync_playwright", start_playwright)
    return chromium, listing, details


@pytest.fixture(params=[("nt", "chrome", True), ("posix", "chromium", False)])
def browser_platform(request, monkeypatch):
    platform, channel, sandbox = request.param
    monkeypatch.setattr(inventory, "os", SimpleNamespace(name=platform, getenv=inventory.os.getenv))
    return channel, sandbox


def test_guest_uses_fresh_context_for_listing_and_details(browser_pages, browser_platform):
    chromium, listing, details = browser_pages
    browser = chromium.launch.return_value
    listing.context = browser.new_context.return_value

    with inventory.inventory_source(use_account=False, interactive=False, on_status=Mock()) as source:
        page, read_detail = source
        assert page is listing
        assert read_detail("P1") == "detail"

    chromium.launch_persistent_context.assert_not_called()
    channel, sandbox = browser_platform
    chromium.launch.assert_called_once_with(channel=channel, headless=True, chromium_sandbox=sandbox)
    browser.new_context.assert_called_once_with(locale="zh-CN")
    listing.goto.assert_called_once()
    details.goto.assert_called_once()
    listing.context.close.assert_called_once()
    browser.close.assert_called_once()


def test_account_login_requires_manual_input_and_reuses_profile_after_verification(
    browser_pages, browser_platform, monkeypatch, tmp_path,
):
    chromium, listing, details = browser_pages
    listing.context = chromium.launch_persistent_context.return_value
    on_status = Mock()
    state = "guest"
    login = listing.locator.return_value.filter.return_value.first.get_by_text.return_value.filter.return_value.first

    def wait_for_user(ms):
        nonlocal state
        if ms == 1000:
            state = "signed_in"
        elif login.click.called:
            state = "challenge"

    listing.wait_for_timeout.side_effect = wait_for_user
    monkeypatch.setattr(inventory, "_account_header", lambda _: state)
    monkeypatch.setattr(inventory, "_challenge", lambda _, pattern: pattern is inventory._VERIFY and state == "challenge")

    with inventory.inventory_source(use_account=True, interactive=True, on_status=on_status) as source:
        assert source[0] is listing
        assert source[1]("P1") == "detail"

    chromium.launch.assert_not_called()
    channel, sandbox = browser_platform
    chromium.launch_persistent_context.assert_called_once_with(
        str(tmp_path / "panzhi-browser"), channel=channel, headless=False,
        chromium_sandbox=sandbox, locale="zh-CN",
    )
    login.click.assert_called_once_with(timeout=5000)
    listing.get_by_placeholder.assert_not_called()
    assert [call.args[0] for call in on_status.call_args_list] == ["login", "verification", "reading"]
    details.goto.assert_called_once()


@pytest.mark.parametrize("reported_state", ["guest", "unknown"])
def test_scheduled_account_login_does_not_open_form(browser_pages, monkeypatch, reported_state):
    _, listing, _ = browser_pages
    clock = iter((0, 1, 2, 16))
    monkeypatch.setattr(inventory, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    monkeypatch.setattr(inventory, "_account_header", lambda _: reported_state)

    with pytest.raises(inventory.LoginNeeded) as error:
        with inventory.inventory_source(use_account=True, interactive=False, on_status=Mock()):
            pytest.fail("Collected without confirmed login")

    assert error.value.reason == "login_required"
    listing.locator.assert_not_called()


def test_scheduled_account_login_waits_for_saved_session_to_restore(browser_pages, monkeypatch):
    chromium, listing, details = browser_pages
    listing.context = chromium.launch_persistent_context.return_value
    monkeypatch.setattr(inventory, "_account_header", lambda _: (
        "signed_in" if listing.wait_for_timeout.called else "guest"
    ))
    on_status = Mock()

    with inventory.inventory_source(use_account=True, interactive=False, on_status=on_status) as source:
        assert source[1]("P1") == "detail"

    listing.locator.assert_not_called()
    listing.wait_for_timeout.assert_called_once_with(800)
    on_status.assert_called_once_with("reading", "")
    details.goto.assert_called_once()


def test_manual_login_reports_site_rejection_and_can_be_opened_again(browser_pages, monkeypatch):
    _, listing, _ = browser_pages
    rejected = False
    login = listing.locator.return_value.filter.return_value.first.get_by_text.return_value.filter.return_value.first

    def wait_for_user(_):
        nonlocal rejected
        rejected = login.click.called

    listing.wait_for_timeout.side_effect = wait_for_user
    monkeypatch.setattr(inventory, "_account_header", lambda _: "guest")
    monkeypatch.setattr(inventory, "_challenge", lambda _, pattern: pattern is inventory._LOGIN_REJECTED and rejected)

    with pytest.raises(inventory.LoginNeeded, match="未接受") as error:
        inventory._wait_for_login(listing, True, Mock())

    assert error.value.reason == "login_failed"
    rejected = False
    login.click.reset_mock()
    with pytest.raises(inventory.LoginNeeded):
        inventory._wait_for_login(listing, True, Mock())
    login.click.assert_called_once_with(timeout=5000)


@pytest.mark.parametrize("use_account", [False, True])
def test_detail_login_gate_stops_without_retry(monkeypatch, use_account):
    page = Mock(url=inventory.LIST_URL, frames=[])
    detail = page.context.new_page.return_value
    detail.url = f"{inventory.BASE}/goodsDetails/P1/6"
    detail.goto.return_value = SimpleNamespace(status=401)
    monkeypatch.setattr(inventory, "_challenge", lambda _, pattern: pattern is inventory._LOGIN_GATE)

    with pytest.raises(inventory.LoginNeeded) as error:
        inventory._detail_reader(page, False, Mock(), signed_in=use_account)("P1")

    assert error.value.reason == ("login_expired" if use_account else "login_required")
    detail.goto.assert_called_once()
    detail.content.assert_not_called()


@pytest.mark.parametrize("retry_only", [False, True])
def test_failed_manual_verification_stops_detail_without_retry(monkeypatch, retry_only):
    page = Mock(url=inventory.LIST_URL, frames=[])
    detail = page.context.new_page.return_value
    detail.url = f"{inventory.BASE}/goodsDetails/P1/6"
    detail.goto.return_value = SimpleNamespace(status=403)
    detail.wait_for_timeout.side_effect = lambda _: setattr(detail, "rejected", True)
    detail.rejected = False
    def challenge(_, pattern):
        if pattern is inventory._VERIFY:
            return not retry_only or not detail.rejected
        failure = inventory._RETRY_CHALLENGE if retry_only else inventory._FAILED
        return detail.rejected and pattern is failure

    monkeypatch.setattr(inventory, "_challenge", challenge)
    on_status = Mock()

    with pytest.raises(inventory.VerificationNeeded) as error:
        inventory._detail_reader(page, True, on_status)("P1")

    assert error.value.reason == "verification_failed"
    assert [call.args[0] for call in on_status.call_args_list] == ["verification"]
    detail.goto.assert_called_once()
    detail.content.assert_not_called()


@pytest.mark.parametrize("status", [403, 429])
def test_blocked_listing_does_not_open_details(browser_pages, status):
    chromium, listing, details = browser_pages
    listing.goto.return_value = SimpleNamespace(status=status)
    listing.context = chromium.launch.return_value.new_context.return_value

    with pytest.raises(inventory.IncompleteInventory, match=f"HTTP {status}") as error:
        with inventory.inventory_source(use_account=False, interactive=False, on_status=Mock()):
            pytest.fail("Collected details after the listing was blocked")

    assert error.value.reason == "access_restricted"
    listing.goto.assert_called_once()
    listing.context.new_page.assert_called_once()
    details.goto.assert_not_called()


@pytest.mark.parametrize(("exception", "reason"), [
    (inventory.Error, "browser_closed"),
    (inventory.PlaywrightTimeout, "browser_timeout"),
])
def test_browser_failure_reports_safe_reason_and_releases_context(browser_pages, exception, reason):
    chromium, listing, _ = browser_pages
    listing.goto.side_effect = exception("sensitive-browser-output")
    context = chromium.launch.return_value.new_context.return_value
    context.close.side_effect = inventory.Error("already closed")

    with pytest.raises(inventory.IncompleteInventory) as error:
        with inventory.inventory_source(use_account=False, interactive=False, on_status=Mock()):
            pytest.fail("Collected after the browser closed")

    assert error.value.reason == reason
    assert "sensitive-browser-output" not in str(error.value)
    assert error.value.__suppress_context__
    context.close.assert_called_once()
    chromium.launch.return_value.close.assert_called_once()
