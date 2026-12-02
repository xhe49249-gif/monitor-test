from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from src.infrastructure.adapters import panzhi_a2_browser as browser


@pytest.fixture
def account_session(tmp_path, monkeypatch):
    profile = tmp_path / "saved-profile"
    profile.mkdir()
    (profile / "profile-marker").write_text("keep")
    page = Mock(url=browser.BASE)
    details = Mock(url=browser.BASE)
    context = Mock(pages=[page])
    context.new_page.return_value = details
    chromium = Mock()
    chromium.launch_persistent_context.return_value = context

    def goto(current, url, **_):
        current.url = url
        return SimpleNamespace(status=200)

    for current in (page, details):
        current.goto.side_effect = lambda *args, target=current, **kwargs: goto(target, *args, **kwargs)

    sort = page.locator.return_value.filter.return_value.filter.return_value
    sort.count.return_value = 1
    sort.get_attribute.return_value = "sort-item sort-item_active"
    sort.locator.return_value.count.return_value = 1
    details.content.return_value = "<html>mock details</html>"

    @contextmanager
    def playwright():
        yield SimpleNamespace(chromium=chromium)

    monkeypatch.setattr(browser, "sync_playwright", playwright)
    monkeypatch.setattr(browser, "_challenge", Mock(return_value=False))
    monkeypatch.setattr(browser, "_account_header", Mock(return_value="signed_in"))
    monkeypatch.setattr(browser, "_ids", Mock(return_value=["P1", "P2"]))
    monkeypatch.setattr(browser, "_displayed", Mock(return_value=False))

    return SimpleNamespace(
        profile=profile, page=page, details=details, context=context,
        chromium=chromium, sort=sort,
    )


@pytest.mark.parametrize("platform, channel, sandbox", [("nt", "chrome", True), ("posix", "chromium", False)])
def test_prepare_manual_login_reuses_profile_and_only_opens_home(
    account_session, monkeypatch, platform, channel, sandbox,
):
    monkeypatch.setattr(browser, "os", SimpleNamespace(name=platform))
    session = account_session
    browser._account_header.side_effect = ["guest", "signed_in"]

    with browser.open_account_browser(session.profile) as account:
        account.wait_for_login()
        session.page.goto.assert_called_once_with(browser.BASE, wait_until="domcontentloaded", timeout=30000)
        session.page.wait_for_timeout.assert_called_once_with(browser.POLL_INTERVAL_MS)
        session.page.mouse.click.assert_not_called()
        session.page.locator.assert_not_called()
        browser._ids.assert_not_called()
        session.context.new_page.assert_not_called()

    session.chromium.launch_persistent_context.assert_called_once_with(
        str(session.profile), channel=channel, headless=False, chromium_sandbox=sandbox, locale="zh-CN",
    )
    assert (session.profile / "profile-marker").read_text() == "keep"
    session.context.close.assert_called_once_with()


@pytest.fixture
def password_form(account_session, monkeypatch):
    session = account_session

    def visible_control():
        locator = Mock()
        locator.count.return_value = 1
        locator.filter.return_value = locator
        return locator

    header, login, mode, form, username, password, submit = [visible_control() for _ in range(7)]
    session.page.locator.side_effect = {".header-right-inner": header, browser._FORM_SELECTOR: form}.__getitem__
    header.get_by_text.return_value = login
    session.page.get_by_text.return_value = mode
    form.get_by_placeholder.return_value = username
    form.locator.return_value = password
    form.get_by_role.return_value = submit
    username.evaluate.return_value = True
    password.evaluate.return_value = True
    submit.is_enabled.return_value = True
    submit.evaluate.return_value = {
        "action": browser.BASE + "/", "target": "", "method": "get",
        "formHasAction": False, "actionMatchesDocument": True,
        "buttonType": "button", "buttonAction": None, "buttonMethod": None, "buttonTarget": None,
    }
    submit.click.side_effect = lambda **_: setattr(browser._account_header, "return_value", "signed_in")
    browser._account_header.return_value = "guest"
    monkeypatch.delenv("DEBUG", raising=False)
    monkeypatch.delenv("PWDEBUG", raising=False)
    return SimpleNamespace(
        session=session, header=header, login=login, mode=mode,
        form=form, username=username, password=password, submit=submit,
    )


def test_auto_login_fills_only_the_official_password_form_once(password_form):
    f = password_form
    with browser.open_account_browser(f.session.profile) as account:
        account.login_with_credentials("mock-user", "mock-password")
        with pytest.raises(browser.LoginNeeded):
            account.login_with_credentials("mock-user", "mock-password")

    f.header.get_by_text.assert_called_once_with("登录/注册", exact=True)
    f.session.page.get_by_text.assert_called_once_with("密码登录", exact=True)
    f.form.get_by_placeholder.assert_called_once_with("请输入绑定手机号", exact=True)
    f.form.locator.assert_called_once_with('input[type="password"]')
    f.form.get_by_role.assert_called_once_with("button", name="登录", exact=True)
    f.login.click.assert_called_once()
    f.mode.click.assert_called_once()
    f.username.fill.assert_called_once_with("mock-user", timeout=browser.LOGIN_ACTION_TIMEOUT_MS)
    f.password.fill.assert_called_once_with("mock-password", timeout=browser.LOGIN_ACTION_TIMEOUT_MS)
    f.submit.click.assert_called_once()
    f.session.page.goto.assert_called_once()
    f.session.context.new_page.assert_not_called()
    browser._ids.assert_not_called()


def test_auto_login_preserves_an_active_account_session(password_form):
    f = password_form
    browser._account_header.return_value = "signed_in"
    with browser.open_account_browser(f.session.profile) as account:
        account.login_with_credentials("mock-user", "mock-password")

    f.session.page.locator.assert_not_called()
    f.username.fill.assert_not_called()
    f.password.fill.assert_not_called()
    f.submit.click.assert_not_called()


@pytest.mark.parametrize(
    "unsafe_destination",
    [
        {"action": None},
        {"action": "http://www.pzds.com/"},
        {"action": "https://other.invalid/"},
        {"action": browser.BASE + "/?redirect=other", "actionMatchesDocument": False},
        {"action": browser.LIST_URL},
        {"buttonAction": "https://other.invalid/"},
        {"buttonTarget": "_blank"},
        {"buttonType": "submit"},
        {"buttonType": "submit", "method": "post", "buttonMethod": "get"},
    ],
)
def test_auto_login_refuses_unverified_form_destination_without_filling(password_form, unsafe_destination):
    f = password_form
    f.submit.evaluate.return_value.update(unsafe_destination)
    with browser.open_account_browser(f.session.profile) as account:
        with pytest.raises(browser.LoginNeeded) as error:
            account.login_with_credentials("mock-user", "mock-password")

    assert error.value.reason == "login_form_unavailable"
    f.username.fill.assert_not_called()
    f.password.fill.assert_not_called()
    f.submit.click.assert_not_called()


def test_auto_login_accepts_verified_same_origin_native_post(password_form):
    f = password_form
    f.submit.evaluate.return_value.update(buttonType="submit", method="post", buttonMethod="post")
    with browser.open_account_browser(f.session.profile) as account:
        account.login_with_credentials("mock-user", "mock-password")
    f.submit.click.assert_called_once()


def test_auto_login_accepts_default_current_document_action_with_query_for_spa_button(password_form):
    f = password_form
    login_document = browser.BASE + "/?source=login"
    f.mode.click.side_effect = lambda **_: setattr(f.session.page, "url", login_document)
    f.submit.evaluate.return_value.update(action=login_document)

    with browser.open_account_browser(f.session.profile) as account:
        account.login_with_credentials("mock-user", "mock-password")

    f.username.fill.assert_called_once()
    f.password.fill.assert_called_once()
    f.submit.click.assert_called_once()
    f.session.page.goto.assert_called_once()
    browser._ids.assert_not_called()


@pytest.mark.parametrize(
    "destination_overrides",
    [
        pytest.param({"formHasAction": True}, id="explicit-form-action"),
        pytest.param({"actionMatchesDocument": False}, id="different-document"),
        pytest.param({"buttonType": "submit", "method": "post"}, id="native-post-submit"),
        pytest.param({"buttonAction": browser.BASE + "/"}, id="button-action-override"),
        pytest.param({"buttonMethod": "post"}, id="button-method-override"),
        pytest.param({"buttonTarget": "_self"}, id="button-target-override"),
        pytest.param({"action": browser.BASE + "/?source=login#fragment"}, id="fragment"),
    ],
)
def test_auto_login_rejects_query_action_without_all_default_spa_conditions(password_form, destination_overrides):
    f = password_form
    f.submit.evaluate.return_value.update({"action": browser.BASE + "/?source=login", **destination_overrides})

    with browser.open_account_browser(f.session.profile) as account:
        with pytest.raises(browser.LoginNeeded) as error:
            account.login_with_credentials("mock-user", "mock-password")

    assert error.value.reason == "login_form_unavailable"
    f.username.fill.assert_not_called()
    f.password.fill.assert_not_called()
    f.submit.click.assert_not_called()


def test_auto_login_does_not_pick_from_multiple_visible_password_form_controls(password_form):
    f = password_form
    f.password.count.return_value = 2
    with browser.open_account_browser(f.session.profile) as account:
        with pytest.raises(browser.LoginNeeded) as error:
            account.login_with_credentials("mock-user", "mock-password")

    assert error.value.reason == "login_form_unavailable"
    f.username.fill.assert_not_called()
    f.password.fill.assert_not_called()
    f.submit.click.assert_not_called()


def test_auto_login_does_not_enable_disabled_submit_or_click_terms(password_form):
    f = password_form
    f.submit.is_enabled.return_value = False
    with browser.open_account_browser(f.session.profile) as account:
        with pytest.raises(browser.LoginNeeded) as error:
            account.login_with_credentials("mock-user", "mock-password")

    assert error.value.reason == "login_form_unavailable"
    f.form.get_by_role.assert_called_once_with("button", name="登录", exact=True)
    f.submit.click.assert_not_called()


def test_auto_login_refuses_to_fill_with_playwright_debug_logging_enabled(password_form, monkeypatch):
    f = password_form
    monkeypatch.setenv("DEBUG", "pw:api")
    with browser.open_account_browser(f.session.profile) as account:
        with pytest.raises(browser.LoginNeeded, match="关闭 Playwright 调试"):
            account.login_with_credentials("mock-user", "mock-password")

    f.login.click.assert_not_called()
    f.username.fill.assert_not_called()
    f.password.fill.assert_not_called()


def test_auto_login_stops_before_password_if_verification_appears_after_username(password_form):
    f = password_form
    browser._challenge.side_effect = lambda _, pattern: pattern is browser._VERIFY and f.username.fill.called
    with browser.open_account_browser(f.session.profile) as account:
        with pytest.raises(browser.VerificationNeeded):
            account.login_with_credentials("mock-user", "mock-password")

    f.username.fill.assert_called_once()
    f.password.fill.assert_not_called()
    f.submit.click.assert_not_called()


def test_auto_login_stops_on_verification_after_submit_without_retry(password_form):
    f = password_form
    f.submit.click.side_effect = None
    browser._challenge.side_effect = lambda _, pattern: pattern is browser._LOGIN_VERIFICATION and f.submit.click.called
    with browser.open_account_browser(f.session.profile) as account:
        with pytest.raises(browser.VerificationNeeded):
            account.login_with_credentials("mock-user", "mock-password")

    f.submit.click.assert_called_once()
    f.session.page.wait_for_timeout.assert_not_called()
    f.session.page.goto.assert_called_once()


@pytest.mark.parametrize(
    ("visible_rejection", "reason"),
    [(True, "login_rejected"), (False, "login_not_confirmed")],
)
def test_auto_login_reports_rejection_or_confirmation_timeout_without_retry(password_form, monkeypatch, visible_rejection, reason):
    f = password_form
    f.submit.click.side_effect = None
    if visible_rejection:
        browser._challenge.side_effect = lambda _, pattern: pattern is browser._LOGIN_REJECTED and f.submit.click.called
    else:
        monkeypatch.setattr(browser, "AUTO_LOGIN_WAIT_SECONDS", 0)
    with browser.open_account_browser(f.session.profile) as account:
        with pytest.raises(browser.LoginNeeded) as error:
            account.login_with_credentials("mock-user", "mock-password")

    assert error.value.reason == reason
    f.submit.click.assert_called_once()
    f.session.page.goto.assert_called_once()


def test_auto_login_removes_playwright_details_that_might_contain_credentials(password_form):
    f = password_form
    f.password.fill.side_effect = browser.Error("internal detail: mock-password")
    with browser.open_account_browser(f.session.profile) as account:
        with pytest.raises(browser.LoginNeeded) as error:
            account.login_with_credentials("mock-user", "mock-password")

    assert "mock-password" not in str(error.value)
    assert error.value.__suppress_context__
    f.submit.click.assert_not_called()


def test_deferred_login_navigation_can_stop_for_manual_verification_while_window_is_open(account_session):
    session = account_session
    browser._challenge.side_effect = lambda _, pattern: pattern is browser._VERIFY
    with browser.open_account_browser(session.profile, defer_login_page=True) as account:
        session.page.goto.assert_not_called()
        with pytest.raises(browser.VerificationNeeded):
            account.open_login_page()
        session.context.close.assert_not_called()

    session.page.goto.assert_called_once_with(browser.BASE, wait_until="domcontentloaded", timeout=30000)
    session.context.close.assert_called_once()


def test_prepare_requires_existing_account_profile(account_session):
    session = account_session
    with pytest.raises(browser.LoginNeeded):
        with browser.open_account_browser(session.profile / "missing"):
            pytest.fail("opened a new profile")
    session.chromium.launch_persistent_context.assert_not_called()


def _document_route(url):
    return Mock(request=SimpleNamespace(
        url=url, resource_type="document", frame=SimpleNamespace(parent_frame=None),
    ))


def test_blocks_product_document_during_manual_login(account_session):
    session = account_session
    with browser.open_account_browser(session.profile) as account:
        intercept = session.context.route.call_args.args[1]
        product = _document_route(browser.LIST_URL)
        intercept(product)
        with pytest.raises(browser.IncompleteInventory) as error:
            account.wait_for_login()

    assert error.value.reason == "listing_invalid"
    product.abort.assert_called_once()
    product.continue_.assert_not_called()
    session.page.goto.assert_called_once()
    browser._ids.assert_not_called()


def test_permits_only_the_single_explicit_product_navigation_and_leaves_resources_alone(account_session):
    session = account_session
    with browser.open_account_browser(session.profile) as account:
        account.wait_for_login()
        intercept = session.context.route.call_args.args[1]
        api_request = Mock(request=SimpleNamespace(url=browser.LIST_URL, resource_type="xhr"))
        intercept(api_request)
        api_request.continue_.assert_called_once()
        original_goto = session.page.goto.side_effect
        first_page = _document_route(browser.LIST_URL)

        def navigate(url, **kwargs):
            intercept(first_page)
            return original_goto(url, **kwargs)

        session.page.goto.side_effect = navigate
        assert account.read_first_page(10) == ["P1", "P2"]
        first_page.continue_.assert_called_once()
        first_page.abort.assert_not_called()

        second_page = _document_route(browser.LIST_URL + "?page=2")
        intercept(second_page)
        second_page.abort.assert_called_once()
        with pytest.raises(browser.IncompleteInventory) as error:
            account.read_detail("P1")

    assert error.value.reason == "listing_invalid"
    session.context.new_page.assert_not_called()


def test_login_preparation_stops_if_verification_is_visible(account_session):
    session = account_session
    browser._challenge.side_effect = lambda _, pattern: pattern is browser._VERIFY
    with pytest.raises(browser.VerificationNeeded) as error:
        with browser.open_account_browser(session.profile):
            pytest.fail("continued after a verification prompt")
    assert error.value.reason == "verification_required"
    session.page.goto.assert_called_once()
    session.page.wait_for_timeout.assert_not_called()
    session.context.close.assert_called_once_with()


@pytest.mark.parametrize("signal", ["guest", "verification"])
def test_rechecks_login_and_verification_before_any_list_navigation(account_session, signal):
    session = account_session
    with browser.open_account_browser(session.profile) as account:
        account.wait_for_login()
        if signal == "guest":
            browser._account_header.return_value = "guest"
        else:
            browser._challenge.side_effect = lambda _, pattern: pattern is browser._VERIFY
        with pytest.raises(browser.IncompleteInventory) as error:
            account.read_first_page(10)
    assert error.value.reason == ("login_expired" if signal == "guest" else "verification_required")
    session.page.goto.assert_called_once()
    browser._ids.assert_not_called()


def test_first_page_reads_at_most_ten_without_pagination_or_scroll(account_session):
    session = account_session
    items = [f"P{i}" for i in range(1, 13)]
    browser._ids.return_value = items
    with browser.open_account_browser(session.profile) as account:
        account.wait_for_login()
        with pytest.raises(ValueError):
            account.read_first_page(11)
        assert account.read_first_page(10) == items[:10]
        for item in items[:10]:
            assert account.read_detail(item) == "<html>mock details</html>"
        with pytest.raises(browser.IncompleteInventory):
            account.read_detail(items[10])
        with pytest.raises(browser.IncompleteInventory):
            account.read_first_page(10)
    assert [call.args[0] for call in session.page.goto.call_args_list] == [browser.BASE, browser.LIST_URL]
    assert [call.args[0] for call in session.details.goto.call_args_list] == [
        f"{browser.BASE}/goodsDetails/{item}/6" for item in items[:10]
    ]
    browser._ids.assert_called_once_with(session.page)
    session.context.new_page.assert_called_once_with()
    session.page.mouse.click.assert_not_called()
    session.page.mouse.wheel.assert_not_called()
    session.page.get_by_role.assert_not_called()


def test_sort_clicks_once_without_scroll_and_waits_for_new_cards(account_session):
    session = account_session
    session.sort.get_attribute.side_effect = ["sort-item", "sort-item_active", "sort-item_active"]
    session.sort.evaluate.return_value = [100, 50]
    browser._ids.side_effect = [["stale"], ["stale"], ["recent", "older"]]
    with browser.open_account_browser(session.profile) as account:
        account.wait_for_login()
        assert account.read_first_page(10) == ["recent", "older"]

    session.page.mouse.click.assert_called_once_with(100, 50)
    session.sort.click.assert_not_called()
    session.sort.scroll_into_view_if_needed.assert_not_called()
    session.page.mouse.wheel.assert_not_called()
    session.page.get_by_role.assert_not_called()
    session.context.new_page.assert_not_called()


def test_sort_control_outside_viewport_ends_without_click(account_session):
    session = account_session
    session.sort.get_attribute.return_value = "sort-item"
    session.sort.evaluate.return_value = None
    with browser.open_account_browser(session.profile) as account:
        account.wait_for_login()
        with pytest.raises(browser.IncompleteInventory, match="不可直接点击"):
            account.read_first_page(10)
    session.page.mouse.click.assert_not_called()
    session.sort.click.assert_not_called()
    session.page.mouse.wheel.assert_not_called()


def test_refuses_a_landing_page_with_a_pagination_parameter(account_session):
    session = account_session
    original_goto = session.page.goto.side_effect

    def paginated(url, **kwargs):
        return original_goto(url + "?page=2" if url == browser.LIST_URL else url, **kwargs)

    session.page.goto.side_effect = paginated
    with browser.open_account_browser(session.profile) as account:
        account.wait_for_login()
        with pytest.raises(browser.IncompleteInventory, match="第一页"):
            account.read_first_page(10)
    browser._ids.assert_not_called()
    session.context.new_page.assert_not_called()


@pytest.mark.parametrize(
    ("status", "reason"),
    [(401, "login_expired"), (403, "access_restricted"), (429, "access_restricted"),
     (404, "page_http_error"), (500, "page_http_error")],
)
def test_http_failure_stops_detail_without_retry_or_content_read(account_session, status, reason):
    session = account_session

    def denied(url, **_):
        session.details.url = url
        return SimpleNamespace(status=status)

    session.details.goto.side_effect = denied
    with browser.open_account_browser(session.profile) as account:
        account.wait_for_login()
        assert account.read_first_page(10) == ["P1", "P2"]
        with pytest.raises(browser.IncompleteInventory) as error:
            account.read_detail("P1")
    assert error.value.reason == reason
    assert error.value.http_status == status
    session.details.goto.assert_called_once()
    session.details.content.assert_not_called()


@pytest.mark.parametrize("pattern", [browser._VERIFY, browser._FAILED, browser._LOGIN_GATE])
def test_detail_verification_or_login_failure_ends_immediately(account_session, pattern):
    session = account_session
    browser._challenge.side_effect = lambda page, candidate: page is session.details and candidate is pattern
    with browser.open_account_browser(session.profile) as account:
        account.wait_for_login()
        account.read_first_page(10)
        with pytest.raises(browser.IncompleteInventory) as error:
            account.read_detail("P1")
    assert error.value.reason in {"verification_required", "verification_failed", "login_expired"}
    session.details.goto.assert_called_once()
    session.details.wait_for_timeout.assert_not_called()
    session.details.content.assert_not_called()


def test_async_access_restriction_aborts_sort_without_retry(account_session):
    session = account_session
    session.sort.get_attribute.return_value = "sort-item"
    session.sort.evaluate.return_value = [100, 50]
    with browser.open_account_browser(session.profile) as account:
        account.wait_for_login()
        response = session.context.on.call_args.args[1]
        session.page.mouse.click.side_effect = lambda *_: response(SimpleNamespace(
            url=browser.BASE, status=429,
        ))
        with pytest.raises(browser.IncompleteInventory) as error:
            account.read_first_page(10)
    assert error.value.reason == "access_restricted"
    assert error.value.http_status == 429
    session.page.mouse.click.assert_called_once_with(100, 50)
    session.context.new_page.assert_not_called()


def test_detail_redirect_does_not_return_unrelated_page(account_session):
    session = account_session

    def wrong_item(*_, **__):
        session.details.url = f"{browser.BASE}/goodsDetails/WRONG/6"
        return SimpleNamespace(status=200)

    session.details.goto.side_effect = wrong_item
    with browser.open_account_browser(session.profile) as account:
        account.wait_for_login()
        account.read_first_page(10)
        with pytest.raises(browser.IncompleteInventory, match="商品编号不一致"):
            account.read_detail("P1")
    session.details.goto.assert_called_once()
    session.details.content.assert_not_called()


def test_browser_failure_surfaces_safe_reason_and_releases_existing_profile(account_session):
    session = account_session
    session.page.goto.side_effect = browser.Error("sensitive-browser-output")
    with pytest.raises(browser.IncompleteInventory) as error:
        with browser.open_account_browser(session.profile):
            pytest.fail("continued after browser failure")
    assert error.value.reason == "browser_closed"
    assert "sensitive-browser-output" not in str(error.value)
    session.context.close.assert_called_once_with()
