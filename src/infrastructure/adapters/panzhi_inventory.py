"""Traverse the public Panzhi listing UI, including pages loaded on scroll."""
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import Error, sync_playwright

from src.infrastructure.adapters.panzhi_web import BASE, DETAIL_PATH, LIST_URL
from src.infrastructure.config.settings import get_panzhi_login


class IncompleteInventory(Exception):
    """The source has not confirmed the end of the inventory."""


class VerificationNeeded(IncompleteInventory):
    pass


class LoginNeeded(IncompleteInventory):
    pass


_END = re.compile(r"^\s*[-—\s]*(?:已(?:经)?到底[了啦]?|到底[了啦]|(?:暂无|没有|已无)更多(?:商品|数据|内容)?[了啦]?|全部(?:商品)?(?:已)?加载完毕|没有更多商品了)[-—~～。！!\s]*$")
_VERIFY = re.compile(r"^(?:访问验证|请按住滑块，拖动到最右边|请完成安全验证|登录后查看更多商品)$")
_FAILED = re.compile(r"^(?:安全验证失败|验证失败|验证未通过|校验失败|验证出错|验证错误|滑块验证失败|滑动验证失败)(?:$|[，,。！!：:\s].{0,100}$)")
_RETRY_CHALLENGE = re.compile(r"^(?:错误|失败|请重试|点击重试|重新验证|(?:验证|操作|滑动)(?:失败|错误).{0,45}(?:重试|重来))[。！!！]?$")
_NEXT = re.compile(r"^下一页$")


def _displayed(page, pattern):
    return page.get_by_text(pattern).filter(visible=True).count() > 0


def _challenge(page, pattern):
    return any(_displayed(frame, pattern) for frame in page.frames if not frame.is_detached())


def _ids(page):
    hrefs = page.locator("a[href*='/goodsDetails/']").evaluate_all("(els) => els.map(el => el.href)")
    items = {}
    for href in hrefs:
        url = urlsplit(href)
        match = DETAIL_PATH.fullmatch(url.path)
        if url.hostname == "www.pzds.com" and match:
            items[match[1]] = None
    return list(items)


@contextmanager
def listing_browser(interactive):
    """Open the site's normal listing in a browser profile dedicated to this installation."""
    profile = Path(os.getenv("APP_DATABASE_FILE", "data/app.sqlite3")).resolve().parent / "panzhi-browser"
    with sync_playwright() as pw:
        try:
            ctx = pw.chromium.launch_persistent_context(
                str(profile), channel="chrome" if os.name == "nt" else "chromium",
                headless=not interactive, locale="zh-CN",
            )
        except Error as exc:
            raise IncompleteInventory("无法打开采集浏览器，请检查 Chrome 是否已安装以及浏览器窗口是否已关闭。") from exc
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(LIST_URL, wait_until="domcontentloaded", timeout=45000)
            yield page
        except Error as exc:
            raise IncompleteInventory("盼之窗口已关闭或页面加载失败，已保留入库进度。") from exc
        finally:
            ctx.close()


def browse_inventory(*, interactive, on_items, on_status):
    with listing_browser(interactive) as page:
        _follow_pages(page, interactive, on_items, on_status)


def _account_header(page):
    header = page.locator(".header-right-inner").filter(visible=True).first
    if not header.count() or not header.get_by_text("个人中心", exact=True).count():
        return "unknown"
    if header.get_by_text("登录/注册", exact=True).filter(visible=True).count():
        return "guest"
    return "signed_in"


def _check_access(page):
    if urlsplit(page.url).hostname != "www.pzds.com":
        raise LoginNeeded("官网页面已离开盼之商品页，请重新连接盼之账号。")
    if _challenge(page, _FAILED) or _challenge(page, _VERIFY):
        raise VerificationNeeded("盼之要求访问验证，已保留进度。请在采集窗口完成网站要求的验证。")


def _wait_for_login(page, interactive, on_status):
    # An absent or unrendered header does not establish that a visitor is authenticated.
    until = time.monotonic() + (900 if interactive else 15)
    prompt_opened = False
    submitted = False
    login = get_panzhi_login()
    while time.monotonic() < until:
        url = urlsplit(page.url)
        if (url.scheme, url.netloc) != ("https", "www.pzds.com"):
            raise LoginNeeded("登录页面离开了盼之官网，已停止采集。")
        if _challenge(page, _FAILED):
            raise VerificationNeeded("官网验证未通过，已停止自动登录。")
        if _challenge(page, _VERIFY):
            if not interactive:
                raise VerificationNeeded("官网要求人工验证，请打开盼之采集窗口。")
            _wait_for_verification(page, on_status)
            continue
        state = _account_header(page)
        if state == "signed_in":
            return
        if state == "guest" and not prompt_opened:
            if not (login.username and login.password) and not interactive:
                break
            page.locator(".header-right-inner").get_by_text("登录/注册", exact=True).first.click(timeout=5000)
            prompt_opened = True
            if login.username and login.password:
                # Only submit the site's explicit existing-account password form, once per run.
                page.get_by_text("密码登录", exact=True).filter(visible=True).first.click(timeout=5000)
                form = page.locator("form.login-ruleForm").filter(has=page.locator("input[type=password]")).filter(visible=True)
                if urlsplit(page.url).netloc != "www.pzds.com" or form.count() != 1:
                    raise LoginNeeded("无法识别盼之官网的密码登录表单，已中止。")
                form.get_by_placeholder("请输入绑定手机号", exact=True).fill(login.username.get_secret_value())
                form.locator("input[type=password]").fill(login.password.get_secret_value())
                form.get_by_role("button", name="登录", exact=True).click()
                submitted = True
        if submitted and page.get_by_text(re.compile(r"(?:密码错误|密码不正确|账号或密码.{0,5}(?:错误|不正确)|账户不存在|账号不存在|操作频繁|登录失败)")).filter(visible=True).count():
            raise LoginNeeded("盼之未接受本次登录。请检查 .env.local 中的账号配置或官网提示。")
        on_status("login", "等待盼之确认登录。若官网要求短信、安全验证或确认条款，请在采集窗口完成。")
        page.wait_for_timeout(800)
    raise LoginNeeded("盼之登录尚未确认或已过期。请点「登录盼之并采集」继续。")


def _select_latest(page, interactive, on_status):
    sort = page.locator(".sort-item").filter(has=page.get_by_text("发布时间", exact=True)).filter(visible=True).first
    sort.wait_for(state="visible", timeout=10000)
    if sort.locator(".icon-bottom").count() and "sort-item_active" in (sort.get_attribute("class") or "").split():
        return
    sort.click(timeout=5000)
    # Sorting is asynchronous. Ignore stale cards while the website loads its response.
    page.wait_for_timeout(900)
    until = time.monotonic() + 30
    while time.monotonic() < until:
        if _challenge(page, _FAILED):
            raise VerificationNeeded("盼之验证失败，已停止本次采集并保留进度。")
        if _challenge(page, _VERIFY):
            if not interactive:
                raise VerificationNeeded("盼之要求访问验证，已暂停账号刷新。")
            _wait_for_verification(page, on_status)
            until = time.monotonic() + 30
        elif sort.locator(".icon-bottom").count() and "sort-item_active" in (sort.get_attribute("class") or "").split() and _ids(page):
            return
        page.wait_for_timeout(700)
        on_status("reading", "")
    raise IncompleteInventory("官网未返回可确认的最新发布列表，已保留进度。")


def _wait_for_verification(page, on_status):
    message = "请在打开的盼之窗口完成网站验证，完成后会自动继续采集。"
    until = time.monotonic() + 900
    while _challenge(page, _VERIFY):
        if _challenge(page, _FAILED) or _challenge(page, _RETRY_CHALLENGE) or time.monotonic() >= until:
            raise VerificationNeeded("盼之验证未通过，已保存进度。")
        on_status("verification", message)
        page.wait_for_timeout(1000)
    on_status("reading", "")


@contextmanager
def account_source(*, interactive, on_status, latest=False):
    with listing_browser(interactive) as page:
        try:
            _wait_for_login(page, interactive, on_status)
        except Error as exc:
            raise LoginNeeded("盼之的登录步骤未完成，账号采集已暂停。") from exc
        if latest:
            _select_latest(page, interactive, on_status)
        on_status("reading", "")
        detail = page.context.new_page()

        def read_detail(item):
            result = detail.goto(f"{BASE}/goodsDetails/{item}/6", wait_until="domcontentloaded", timeout=30000)
            if not result or result.status != 200:
                raise IncompleteInventory(f"盼之商品详情返回 HTTP {result.status if result else '未知'}，已保留进度。")
            _check_access(detail)
            if _account_header(detail) == "guest":
                # SSR may initially render the visitor header before hydration.
                detail.wait_for_timeout(800)
                if _account_header(detail) == "guest":
                    raise LoginNeeded("商品详情页显示未登录，请重新核对盼之账号状态。")
            return detail.content()

        if interactive:
            page.bring_to_front()
        yield page, read_detail


def _follow_pages(page, interactive, on_items, on_status, *, signed_in=False):
    seen = set()
    deadline = time.monotonic() + 28
    advanced = False
    while True:
        if signed_in and _account_header(page) == "guest":
            raise LoginNeeded("盼之登录状态已失效，登录后可继续。")
        if _challenge(page, _FAILED):
            raise VerificationNeeded("盼之提示验证失败，本轮已暂停，已保存进度。")
        if _challenge(page, _VERIFY):
            if not interactive:
                raise VerificationNeeded("盼之要求人工验证，请点「继续完整采集」打开验证窗口。")
            _wait_for_verification(page, on_status)
            # Let the site's outstanding page request finish after its dialog closes.
            advanced = True
            deadline = time.monotonic() + 28

        if urlsplit(page.url).hostname != "www.pzds.com":
            raise IncompleteInventory("列表已离开盼之，请检查网页状态。")
        items = _ids(page)
        fresh = [item for item in items if item not in seen]
        if fresh:
            on_items(fresh)
            seen.update(fresh)
            advanced = False
            deadline = time.monotonic() + 28
        end = _displayed(page, _END)
        next_page = page.get_by_role("button", name=_NEXT).or_(page.get_by_role("link", name=_NEXT)).first
        has_next_control = next_page.count() and next_page.is_visible()
        if end or (has_next_control and next_page.is_disabled()):
            if not seen and not _displayed(page, re.compile(r"^(暂无商品|没有在售商品)$")):
                raise IncompleteInventory("列表未展示商品，无法核实库存。")
            return
        if time.monotonic() >= deadline:
            raise IncompleteInventory("官网没有继续返回新商品，也没有显示列表末尾，尚未确认完整。")
        if items and not advanced:
            if has_next_control:
                next_page.click(timeout=5000)
            else:
                page.locator("a[href*='/goodsDetails/']").last.scroll_into_view_if_needed()
                page.mouse.wheel(0, 1800)
            advanced = True
        page.wait_for_timeout(700)
        on_status("reading", "")
