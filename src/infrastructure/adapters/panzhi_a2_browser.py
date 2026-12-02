"""Visible browser session for one explicitly bounded Panzhi acceptance run."""

import os
import re
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error, TimeoutError as PlaywrightTimeout, sync_playwright

from src.infrastructure.adapters.panzhi_inventory import (
    IncompleteInventory,
    LoginNeeded,
    VerificationNeeded,
    _account_header,
    _challenge,
    _close_browser_resource,
    _displayed,
    _EMPTY,
    _FAILED,
    _ids,
    _LOGIN_GATE,
    _LOGIN_REJECTED,
    _official_url,
    _RETRY_CHALLENGE,
    _VERIFY,
)
from src.infrastructure.adapters.panzhi_web import BASE, DETAIL_PATH, LIST_URL


MAX_DETAILS = 10
LOGIN_WAIT_SECONDS = 900
AUTO_LOGIN_WAIT_SECONDS = 15
LOGIN_CONTROL_WAIT_SECONDS = 5
LOGIN_ACTION_TIMEOUT_MS = 3000
LIST_WAIT_SECONDS = 30
POLL_INTERVAL_MS = 250
_PRODUCT_DOCUMENT = re.compile(r"^https://www\.pzds\.com/(?:goodsList|goodsDetails)(?:[/?#]|$)")
_LOGIN_VERIFICATION = re.compile(
    r"^(?:(?:请)?(?:输入|填写)(?:图片|短信|图形)?验证码|(?:请)?完成(?:图片|图形|人机|身份|安全)?验证|"
    r"请拖动滑块(?:完成验证)?|滑块验证|验证码错误)[。！!]?$"
)
_FORM_SELECTOR = "form.login-ruleForm"
_OWNED_LOGIN_INPUT = """input => input instanceof HTMLInputElement &&
    input.form !== null && input.form === input.closest("form.login-ruleForm")"""
_LOGIN_DESTINATION = """button => {
    const form = button.closest("form.login-ruleForm");
    if (!form || !(button instanceof HTMLButtonElement) || button.form !== form) {
        return null;
    }
    return {
        action: form.action,
        formHasAction: Boolean((form.getAttribute("action") || "").trim()),
        actionMatchesDocument: form.action === form.ownerDocument.URL,
        method: form.method,
        target: form.target,
        buttonType: button.type,
        buttonAction: button.hasAttribute("formaction") ? button.formAction : null,
        buttonMethod: button.hasAttribute("formmethod") ? button.formMethod : null,
        buttonTarget: button.hasAttribute("formtarget") ? button.formTarget : null,
    };
}"""


class PageHttpError(IncompleteInventory):
    def __init__(self, status: int | None, *, reason="page_http_error"):
        super().__init__(f"盼之页面返回 HTTP {status or '未知'}。", reason=reason)
        self.http_status = status


class AccountBrowser:
    def __init__(self, page, context):
        self._page = page
        self._context = context
        self._signed_in = False
        self._login_attempted = False
        self._listing_requested = False
        self._selected = deque()
        self._detail_page = None
        self._http_stop = None
        self._navigation_stop = None
        self._permitted_document = None
        context.on("response", self._observe_response)
        context.route(_PRODUCT_DOCUMENT, self._check_product_document)

    def _check_product_document(self, route):
        request = route.request
        if request.resource_type != "document" or request.frame.parent_frame is not None:
            route.continue_()
            return
        if request.url == self._permitted_document:
            self._permitted_document = None
            route.continue_()
            return
        self._navigation_stop = IncompleteInventory("检测到本轮范围外的盼之商品页面导航。", reason="listing_invalid")
        route.abort()

    def _observe_response(self, response):
        if self._http_stop is not None or not _official_url(response.url):
            return
        status = response.status
        if status in (403, 429):
            self._http_stop = PageHttpError(status, reason="access_restricted")
        elif self._signed_in and status == 401:
            self._http_stop = PageHttpError(status, reason="login_expired")
        elif self._listing_requested and status >= 400 and response.request.resource_type in {"document", "xhr", "fetch"}:
            self._http_stop = PageHttpError(status)

    def _inspect(self, page):
        if self._navigation_stop is not None:
            raise self._navigation_stop
        if not _official_url(page.url):
            raise IncompleteInventory("浏览器页面已离开盼之官网。")
        required = _challenge(page, _VERIFY) or _challenge(page, _LOGIN_VERIFICATION)
        if _challenge(page, _FAILED) or (required and _challenge(page, _RETRY_CHALLENGE)):
            raise VerificationNeeded("盼之提示验证失败。", reason="verification_failed")
        if required:
            raise VerificationNeeded("盼之要求验证，本轮已停止。")
        if self._http_stop is not None:
            raise self._http_stop

    def _goto(self, page, url):
        if _PRODUCT_DOCUMENT.match(url):
            self._permitted_document = url
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
        except Error:
            if self._navigation_stop is not None:
                raise self._navigation_stop from None
            raise
        finally:
            self._permitted_document = None
        self._inspect(page)
        status = response.status if response is not None else None
        if status == 401:
            reason = "login_expired" if self._signed_in else "login_failed"
            raise PageHttpError(status, reason=reason)
        if status in (403, 429):
            raise PageHttpError(status, reason="access_restricted")
        if status != 200:
            raise PageHttpError(status)

    def open_login_page(self):
        self._goto(self._page, BASE)
        if _PRODUCT_DOCUMENT.match(self._page.url):
            raise IncompleteInventory("登录准备阶段打开了商品页面。", reason="listing_invalid")

    def wait_for_login(self):
        """Observe manual login while keeping product navigation behind the approval gate."""
        self._wait_for_signed_in(LOGIN_WAIT_SECONDS)

    def _confirm_signed_in(self, *, rejection_reason="login_failed"):
        self._inspect(self._page)
        if _challenge(self._page, _LOGIN_REJECTED):
            raise LoginNeeded("盼之未接受本次登录。", reason=rejection_reason)
        if _account_header(self._page) == "signed_in" and not _challenge(self._page, _LOGIN_GATE):
            self._signed_in = True
            return True
        return False

    def _wait_for_signed_in(self, seconds, *, rejection_reason="login_failed", timeout_reason="login_failed"):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._confirm_signed_in(rejection_reason=rejection_reason):
                return
            self._page.wait_for_timeout(POLL_INTERVAL_MS)
        raise LoginNeeded("等待盼之登录确认超时。", reason=timeout_reason)

    def _wait_for_one_login_control(self, locator):
        deadline = time.monotonic() + LOGIN_CONTROL_WAIT_SECONDS
        while time.monotonic() < deadline:
            self._inspect(self._page)
            count = locator.count()
            if count == 1:
                return
            if count > 1:
                break
            self._page.wait_for_timeout(POLL_INTERVAL_MS)
        raise LoginNeeded("无法唯一确认盼之官方登录控件。", reason="login_form_unavailable")

    def _check_login_form(self, form, username, password, submit):
        self._inspect(self._page)
        if (
            any(control.count() != 1 for control in (form, username, password, submit))
            or username.evaluate(_OWNED_LOGIN_INPUT, timeout=LOGIN_ACTION_TIMEOUT_MS) is not True
            or password.evaluate(_OWNED_LOGIN_INPUT, timeout=LOGIN_ACTION_TIMEOUT_MS) is not True
            or not _safe_login_destination(submit.evaluate(_LOGIN_DESTINATION, timeout=LOGIN_ACTION_TIMEOUT_MS))
        ):
            raise LoginNeeded("无法安全确认盼之官方密码登录表单或提交目标。", reason="login_form_unavailable")

    def login_with_credentials(self, username: str, password: str):
        """Reuse an existing session or submit the official password form once."""
        if self._login_attempted:
            raise LoginNeeded("本轮已执行账号登录。", reason="login_failed")
        self._login_attempted = True
        if self._confirm_signed_in(rejection_reason="login_rejected"):
            return
        debug = os.environ.get("DEBUG", "").lower()
        if os.environ.get("PWDEBUG", "") not in ("", "0") or "pw:" in debug or "*" in debug:
            raise LoginNeeded("请关闭 Playwright 调试后再发起账号登录。", reason="login_failed")
        if not username or not password:
            raise LoginNeeded("盼之账号登录凭据不完整。", reason="login_failed")

        page = self._page
        try:
            header = page.locator(".header-right-inner").filter(visible=True)
            login = header.get_by_text("登录/注册", exact=True).filter(visible=True)
            self._wait_for_one_login_control(login)
            login.click(timeout=LOGIN_ACTION_TIMEOUT_MS)
            password_login = page.get_by_text("密码登录", exact=True).filter(visible=True)
            self._wait_for_one_login_control(password_login)
            password_login.click(timeout=LOGIN_ACTION_TIMEOUT_MS)

            form = page.locator(_FORM_SELECTOR).filter(visible=True)
            username_input = form.get_by_placeholder("请输入绑定手机号", exact=True).filter(visible=True)
            password_input = form.locator('input[type="password"]').filter(visible=True)
            submit = form.get_by_role("button", name="登录", exact=True).filter(visible=True)
            self._wait_for_one_login_control(form)
            self._check_login_form(form, username_input, password_input, submit)
            username_input.fill(username, timeout=LOGIN_ACTION_TIMEOUT_MS)
            self._check_login_form(form, username_input, password_input, submit)
            password_input.fill(password, timeout=LOGIN_ACTION_TIMEOUT_MS)
            self._check_login_form(form, username_input, password_input, submit)
            if not submit.is_enabled(timeout=LOGIN_ACTION_TIMEOUT_MS):
                raise LoginNeeded("盼之官方登录按钮当前不可用。", reason="login_form_unavailable")
            submit.click(timeout=LOGIN_ACTION_TIMEOUT_MS)
            self._wait_for_signed_in(
                AUTO_LOGIN_WAIT_SECONDS, rejection_reason="login_rejected", timeout_reason="login_not_confirmed",
            )
        except Error:
            try:
                self._inspect(page)
            except Error:
                pass
            raise LoginNeeded("盼之官方密码登录未能完成。", reason="login_failed") from None

    def _require_current_login(self, page, *, require_header):
        self._inspect(page)
        header = _account_header(page)
        if _challenge(page, _LOGIN_GATE) or header == "guest" or (require_header and header != "signed_in"):
            raise LoginNeeded("盼之登录状态已失效或无法确认。", reason="login_expired")

    def _inspect_first_page(self):
        self._require_current_login(self._page, require_header=True)
        url = urlsplit(self._page.url)
        if url.path.rstrip("/") != urlsplit(LIST_URL).path or url.query:
            raise IncompleteInventory("无法确认页面仍是王者荣耀商品列表第一页。", reason="listing_invalid")

    def read_first_page(self, limit: int) -> list[str]:
        if not 1 <= limit <= MAX_DETAILS:
            raise ValueError(f"商品详情上限需在 1 到 {MAX_DETAILS} 之间。")
        if not self._signed_in or self._listing_requested:
            raise IncompleteInventory("当前不能开始读取商品列表。")
        self._require_current_login(self._page, require_header=True)
        self._listing_requested = True
        self._goto(self._page, LIST_URL)
        sort = self._page.locator(".sort-item").filter(
            has=self._page.get_by_text("发布时间", exact=True),
        ).filter(visible=True)
        deadline = time.monotonic() + LIST_WAIT_SECONDS
        before_sort = None
        while time.monotonic() < deadline:
            self._inspect_first_page()
            if sort.count() == 1:
                active = "sort-item_active" in (sort.get_attribute("class") or "").split()
                descending = active and sort.locator(".icon-bottom").count() > 0
                if not descending and before_sort is None:
                    before_sort = self._listing_snapshot()
                    self._click_sort_in_viewport(sort)
                elif descending:
                    snapshot = self._listing_snapshot()
                    # The active style may change ahead of the response that replaces the old cards.
                    if snapshot != before_sort and (snapshot[0] or snapshot[1]):
                        items = snapshot[0][:limit]
                        self._selected.extend(items)
                        return items
            self._page.wait_for_timeout(POLL_INTERVAL_MS)
        raise IncompleteInventory("无法确认按发布时间降序载入的商品列表第一页。", reason="listing_invalid")

    def _listing_snapshot(self):
        return _ids(self._page), _displayed(self._page, _EMPTY)

    def _click_sort_in_viewport(self, sort):
        point = sort.evaluate("""element => {
            const rect = element.getBoundingClientRect();
            const x = rect.left + rect.width / 2;
            const y = rect.top + rect.height / 2;
            const hit = document.elementFromPoint(x, y);
            return hit && element.contains(hit) ? [x, y] : null;
        }""")
        if point is None:
            raise IncompleteInventory("发布时间排序控件当前不可直接点击。", reason="listing_invalid")
        self._page.mouse.click(*point)

    def read_detail(self, item: str) -> str:
        if not self._selected or item != self._selected[0]:
            raise IncompleteInventory("商品不在本轮待处理的首页清单中。")
        self._selected.popleft()
        self._inspect_first_page()
        if self._detail_page is None:
            self._detail_page = self._context.new_page()
        detail = self._detail_page
        self._goto(detail, f"{BASE}/goodsDetails/{item}/6")
        self._require_current_login(detail, require_header=False)
        url = urlsplit(detail.url)
        match = DETAIL_PATH.fullmatch(url.path)
        if not match or match[1] != item or url.query:
            raise IncompleteInventory("盼之详情页与请求的商品编号不一致。", reason="detail_failed")
        return detail.content()


def _safe_login_destination(destination):
    if not isinstance(destination, dict):
        return False
    # A non-submit button never uses the implicit document URL as a native form action.
    implicit_button_action = (
        destination.get("buttonType") == "button"
        and destination.get("formHasAction") is False
        and destination.get("actionMatchesDocument") is True
        and all(destination.get(key) is None for key in ("buttonAction", "buttonMethod", "buttonTarget"))
    )
    urls = [destination.get("action")]
    if destination.get("buttonAction") is not None:
        urls.append(destination["buttonAction"])
    for index, url in enumerate(urls):
        if not isinstance(url, str) or not _official_url(url):
            return False
        parsed = urlsplit(url)
        if parsed.fragment or _PRODUCT_DOCUMENT.match(url):
            return False
        if parsed.query and not (index == 0 and implicit_button_action):
            return False
    targets = (destination.get("target"), destination.get("buttonTarget"))
    if any(target not in (None, "", "_self") for target in targets):
        return False
    if destination.get("buttonType") == "button":
        # An explicit button lets the official UI handle submission without a native GET.
        return True
    return (
        destination.get("buttonType") == "submit"
        and destination.get("method") == "post"
        and destination.get("buttonMethod") in (None, "post")
    )


@contextmanager
def open_account_browser(profile: Path, *, defer_login_page=False):
    """Reuse the existing persistent account profile and release it on exit."""
    if not profile.is_dir():
        raise LoginNeeded("原有盼之账号浏览器目录不存在。", reason="account_profile_missing")
    try:
        with sync_playwright() as playwright:
            is_windows = os.name == "nt"
            context = playwright.chromium.launch_persistent_context(
                str(profile), channel="chrome" if is_windows else "chromium",
                headless=False, locale="zh-CN", chromium_sandbox=is_windows,
            )
            try:
                page = context.pages[0] if context.pages else context.new_page()
                browser = AccountBrowser(page, context)
                if not defer_login_page:
                    browser.open_login_page()
                yield browser
            finally:
                _close_browser_resource(context)
    except PlaywrightTimeout:
        raise IncompleteInventory("盼之页面或浏览器响应超时。", reason="browser_timeout") from None
    except Error:
        raise IncompleteInventory("盼之窗口已关闭或页面加载异常。", reason="browser_closed") from None
