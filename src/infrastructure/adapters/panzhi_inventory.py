"""Traverse the public Panzhi listing UI, including pages loaded on scroll."""
import os
import re
import time
from contextlib import contextmanager, ExitStack
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error, TimeoutError as PlaywrightTimeout, sync_playwright

from src.infrastructure.adapters.panzhi_web import BASE, DETAIL_PATH, LIST_URL


class IncompleteInventory(Exception):
    """The source has not confirmed the end of the inventory."""

    reason = "collection_failed"

    def __init__(self, message, *, reason=None):
        super().__init__(message)
        if reason is not None:
            self.reason = reason


class VerificationNeeded(IncompleteInventory):
    reason = "verification_required"


class LoginNeeded(IncompleteInventory):
    reason = "login_required"


class ListingUnavailable(ValueError):
    """The official detail page confirms the listing no longer exists."""


_END = re.compile(r"^\s*[-—\s]*(?:已(?:经)?到底[了啦]?|到底[了啦]|(?:暂无|没有|已无)更多(?:商品|数据|内容)?[了啦]?|全部(?:商品)?(?:已)?加载完毕|没有更多商品了)[-—~～。！!\s]*$")
_EMPTY = re.compile(r"^(暂无商品|没有在售商品)$")
_LOGIN_GATE = re.compile(r"^(?:登录后查看更多商品|请先登录)[。！!]?$")
_LOGIN_REJECTED = re.compile(r"^(?:密码错误|密码不正确|账号或密码.{0,5}(?:错误|不正确)|账户不存在|账号不存在|操作频繁|登录失败)(?:$|[，,。！!：:\s].{0,100}$)")
_VERIFY = re.compile(r"^(?:访问验证|请按住滑块，拖动到最右边|请完成安全验证)$")
_FAILED = re.compile(r"^(?:安全验证失败|验证失败|验证未通过|校验失败|验证出错|验证错误|滑块验证失败|滑动验证失败)(?:$|[，,。！!：:\s].{0,100}$)")
_RETRY_CHALLENGE = re.compile(r"^(?:错误|失败|请重试|点击重试|重新验证|(?:验证|操作|滑动)(?:失败|错误).{0,45}(?:重试|重来))[。！!！]?$")
_NEXT = re.compile(r"^下一页$")


def _displayed(page, pattern):
    return page.get_by_text(pattern).filter(visible=True).count() > 0


def _challenge(page, pattern):
    return any(_displayed(frame, pattern) for frame in page.frames if not frame.is_detached())


def _official_url(url):
    parsed = urlsplit(url)
    return parsed.scheme == "https" and parsed.netloc == "www.pzds.com"


def _listing_links(page):
    return page.locator("a[href*='/goodsDetails/']").filter(visible=True)


def _ids(page):
    hrefs = _listing_links(page).evaluate_all("(els) => els.map(el => el.href)")
    items = {}
    for href in hrefs:
        url = urlsplit(href)
        match = DETAIL_PATH.fullmatch(url.path)
        if url.hostname == "www.pzds.com" and match:
            items[match[1]] = None
    return list(items)


@contextmanager
def listing_browser(interactive, *, use_account=False):
    with sync_playwright() as pw, ExitStack() as resources:
        is_windows = os.name == "nt"
        options = {
            "channel": "chrome" if is_windows else "chromium",
            "headless": not interactive,
            "chromium_sandbox": is_windows,
        }
        try:
            if use_account:
                profile = Path(os.getenv("APP_DATABASE_FILE", "data/app.sqlite3")).resolve().parent / "panzhi-browser"
                ctx = pw.chromium.launch_persistent_context(str(profile), locale="zh-CN", **options)
            else:
                browser = pw.chromium.launch(**options)
                resources.callback(_close_browser_resource, browser)
                ctx = browser.new_context(locale="zh-CN")
            resources.callback(_close_browser_resource, ctx)
        except PlaywrightTimeout:
            raise IncompleteInventory("采集浏览器启动超时，请重试。", reason="browser_timeout") from None
        except Error:
            raise IncompleteInventory(
                "无法打开采集浏览器，请检查 Chrome 是否已安装。", reason="browser_closed"
            ) from None
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            response = page.goto(LIST_URL, wait_until="domcontentloaded", timeout=45000)
            if not _official_url(page.url):
                raise IncompleteInventory("列表已离开盼之官网，已停止采集。")
            if response and response.status != 200 and not any(
                _challenge(page, pattern) for pattern in (_LOGIN_GATE, _VERIFY, _FAILED)
            ):
                if response.status != 401:
                    raise _http_failure("列表", response.status)
                if not use_account or _account_header(page) != "guest":
                    raise LoginNeeded("盼之要求登录才能继续，请手动打开账号采集窗口登录。")
            yield page
        except PlaywrightTimeout:
            raise IncompleteInventory("盼之页面响应超时，已保留入库进度。", reason="browser_timeout") from None
        except Error:
            raise IncompleteInventory(
                "盼之窗口已关闭或页面加载失败，已保留入库进度。", reason="browser_closed"
            ) from None


def _close_browser_resource(resource):
    try:
        resource.close()
    except Error:
        pass


def _http_failure(page_name, status):
    return IncompleteInventory(
        f"盼之{page_name}返回 HTTP {status or '未知'}，本轮已停止。",
        reason="access_restricted" if status in (403, 429) else None,
    )


def _account_header(page):
    header = page.locator(".header-right-inner").filter(visible=True).first
    if not header.count():
        return "unknown"
    if header.get_by_text("登录/注册", exact=True).filter(visible=True).count():
        return "guest"
    if header.get_by_text("个人中心", exact=True).filter(visible=True).count():
        return "signed_in"
    return "unknown"


def _verify_access(page, interactive, on_status):
    required = _challenge(page, _VERIFY)
    if _challenge(page, _FAILED) or (required and _challenge(page, _RETRY_CHALLENGE)):
        raise VerificationNeeded("盼之提示验证失败，本轮已停止，已保留进度。", reason="verification_failed")
    if not required:
        return False
    if not interactive:
        raise VerificationNeeded("盼之要求人工验证，请手动启动采集并在浏览器窗口完成验证。")
    page.bring_to_front()
    _wait_for_verification(page, on_status)
    return True


def _require_login(page, signed_in, *, unauthorized=False):
    if unauthorized or _challenge(page, _LOGIN_GATE):
        if signed_in:
            raise LoginNeeded("盼之登录状态已过期，请重新登录。", reason="login_expired")
        raise LoginNeeded("盼之要求登录才能继续，请切换到账号模式并手动登录。")
    if signed_in and _account_header(page) == "guest":
        # The initial header can be rendered before the page restores the account session.
        page.wait_for_timeout(800)
        if _account_header(page) == "guest":
            raise LoginNeeded("盼之登录状态已过期，请重新登录。", reason="login_expired")


def _check_collection_access(page, interactive, on_status, *, signed_in=False):
    if not _official_url(page.url):
        raise IncompleteInventory("页面已离开盼之官网，已停止采集。")
    verified = _verify_access(page, interactive, on_status)
    if not _official_url(page.url):
        raise IncompleteInventory("验证页面已离开盼之官网，已停止采集。")
    _require_login(page, signed_in)
    if verified:
        on_status("reading", "")
    return verified


def _wait_for_login(page, interactive, on_status):
    until = time.monotonic() + (900 if interactive else 15)
    prompt_opened = False
    guest_seen = False
    while time.monotonic() < until:
        if not _official_url(page.url):
            raise LoginNeeded("登录页面已离开盼之官网，已停止采集。", reason="login_failed")
        if _verify_access(page, interactive, on_status):
            continue
        if interactive and _challenge(page, _LOGIN_REJECTED):
            raise LoginNeeded("盼之未接受本次登录，请重新发起登录。", reason="login_failed")
        state = _account_header(page)
        gated = _challenge(page, _LOGIN_GATE)
        if state == "signed_in" and not gated:
            return
        if state == "guest" and not guest_seen and not gated:
            # An initial guest header can disappear when the saved session is restored.
            guest_seen = True
            page.wait_for_timeout(800)
            continue
        if not interactive and (state == "guest" or gated):
            break
        if interactive:
            on_status("login", "请在盼之采集窗口登录，并按官网提示完成验证。")
            if state == "guest" and not prompt_opened:
                try:
                    page.locator(".header-right-inner").filter(visible=True).first.get_by_text(
                        "登录/注册", exact=True
                    ).filter(visible=True).first.click(timeout=5000)
                except PlaywrightTimeout:
                    raise LoginNeeded("无法打开盼之登录表单，请重新发起登录。", reason="login_failed") from None
                prompt_opened = True
        page.wait_for_timeout(800)
    if interactive:
        raise LoginNeeded("等待盼之登录超时，请重新发起登录。", reason="login_failed")
    raise LoginNeeded("盼之未确认有效登录，请手动打开采集窗口登录。")


def _select_latest(page, interactive, on_status, *, signed_in=False):
    sort = page.locator(".sort-item").filter(has=page.get_by_text("发布时间", exact=True)).filter(visible=True).first
    until = time.monotonic() + 30
    clicked = False
    while time.monotonic() < until:
        if _check_collection_access(page, interactive, on_status, signed_in=signed_in):
            until = time.monotonic() + 30
        elif sort.count():
            descending = (
                sort.locator(".icon-bottom").count()
                and "sort-item_active" in (sort.get_attribute("class") or "").split()
            )
            if descending and (_ids(page) or _displayed(page, _EMPTY)):
                return
            if not clicked and not descending:
                sort.click(timeout=5000)
                clicked = True
                # Let the asynchronous sort replace the original cards before reading.
                page.wait_for_timeout(900)
                continue
        page.wait_for_timeout(700)
        on_status("reading", "")
    raise IncompleteInventory("官网未返回可确认的最新发布列表，已保留进度。")


def _wait_for_verification(page, on_status):
    message = "请在打开的盼之窗口完成网站验证，完成后会自动继续采集。"
    until = time.monotonic() + 900
    while _challenge(page, _VERIFY):
        if _challenge(page, _FAILED) or _challenge(page, _RETRY_CHALLENGE) or time.monotonic() >= until:
            raise VerificationNeeded("盼之验证未通过或已超时，本轮已停止。", reason="verification_failed")
        on_status("verification", message)
        page.wait_for_timeout(1000)
    if _challenge(page, _FAILED) or _challenge(page, _RETRY_CHALLENGE):
        raise VerificationNeeded("盼之验证未通过，本轮已停止。", reason="verification_failed")


def _detail_reader(page, interactive, on_status, *, signed_in=False):
    detail = page.context.new_page()
    if interactive:
        page.bring_to_front()

    def read_detail(item):
        url = f"{BASE}/goodsDetails/{item}/6"
        response = detail.goto(url, wait_until="domcontentloaded", timeout=30000)
        if _check_collection_access(detail, interactive, on_status, signed_in=signed_in):
            page.bring_to_front()
            if response and response.status == 403:
                # A successful manual verification can leave the original blocked response in place.
                response = detail.goto(url, wait_until="domcontentloaded", timeout=30000)
                _check_collection_access(detail, False, on_status, signed_in=signed_in)
        status = response.status if response else None
        if status == 401:
            _require_login(detail, signed_in, unauthorized=True)
        path = DETAIL_PATH.fullmatch(urlsplit(detail.url).path)
        if status in (404, 410) and path and path[1] == item:
            raise ListingUnavailable(f"盼之商品已不可访问（HTTP {status}）")
        if status != 200:
            raise _http_failure("商品详情", status)
        if not path or path[1] != item:
            raise IncompleteInventory("盼之未返回请求的商品详情，本轮已停止。")
        return detail.content()

    return read_detail


@contextmanager
def _source(*, use_account, interactive, on_status, latest):
    with listing_browser(interactive, use_account=use_account) as page:
        if use_account:
            _wait_for_login(page, interactive, on_status)
            on_status("reading", "")
        elif not latest:
            _check_collection_access(page, interactive, on_status)
        if latest:
            _select_latest(page, interactive, on_status, signed_in=use_account)
        if not use_account:
            on_status("reading", "")
        yield page, _detail_reader(page, interactive, on_status, signed_in=use_account)


def account_source(*, interactive, on_status, latest=False):
    return _source(use_account=True, interactive=interactive, on_status=on_status, latest=latest)


def inventory_source(*, use_account, interactive, on_status):
    if use_account:
        return account_source(interactive=interactive, on_status=on_status)
    return _source(use_account=False, interactive=interactive, on_status=on_status, latest=False)


def recent_source(*, use_account, interactive, on_status):
    if use_account:
        return account_source(interactive=interactive, on_status=on_status, latest=True)
    return _source(use_account=False, interactive=interactive, on_status=on_status, latest=True)


def _follow_pages(page, interactive, on_items, on_status, *, signed_in=False, stop_at=()):
    """Pass ordered unseen IDs to the caller before advancing the listing UI.

    Finish at a checkpoint ID, the site's confirmed end, or a boundary confirmed by the caller returning False.
    Raise if the site stops without confirming any of those conditions.
    """
    stop_at = set(stop_at)
    seen = set()
    deadline = time.monotonic() + 28
    advanced = False
    while True:
        if _check_collection_access(page, interactive, on_status, signed_in=signed_in):
            # Let the site's outstanding page request finish after its dialog closes.
            advanced = True
            deadline = time.monotonic() + 28
            continue
        items = _ids(page)
        fresh = []
        reached_checkpoint = False
        for item in items:
            if item in stop_at:
                reached_checkpoint = True
                break
            if item not in seen:
                fresh.append(item)
        if fresh:
            if on_items(fresh) is False:
                return
            seen.update(fresh)
            advanced = False
            deadline = time.monotonic() + 28
        if reached_checkpoint:
            return
        if not advanced and not items and _displayed(page, _EMPTY):
            return
        end = _displayed(page, _END)
        next_page = page.get_by_role("button", name=_NEXT).or_(page.get_by_role("link", name=_NEXT)).first
        has_next_control = next_page.count() and next_page.is_visible()
        # The control may be temporarily disabled while a requested page is loading.
        if end or (not advanced and has_next_control and next_page.is_disabled()):
            if not seen:
                raise IncompleteInventory("列表未展示商品，无法核实库存。")
            return
        if time.monotonic() >= deadline:
            raise IncompleteInventory("官网没有继续返回新商品，也没有显示列表末尾，尚未确认完整。")
        if items and not advanced:
            if has_next_control:
                next_page.click(timeout=5000)
            else:
                _listing_links(page).last.scroll_into_view_if_needed()
                page.mouse.wheel(0, 1800)
            advanced = True
        page.wait_for_timeout(700)
        on_status("reading", "")
