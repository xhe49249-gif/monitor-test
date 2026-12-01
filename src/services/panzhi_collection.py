"""Discover public Panzhi listings and periodically refresh previously matched accounts."""
import logging
import time
from contextlib import contextmanager, ExitStack
from threading import Thread
from functools import partial
from uuid import uuid4

import requests
from pydantic import BaseModel, Field

from src.infrastructure.adapters.panzhi_inventory import (
    IncompleteInventory, LoginNeeded, VerificationNeeded, account_source, browse_inventory, _follow_pages, _ids,
)
from src.infrastructure.adapters.panzhi_web import BASE, ITEM_ID, LIST_URL, ListingLinks, parse_detail
from src.infrastructure.persistence.game_account_repository import save_collected_account
from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.services.account_notification_policy import evaluate_saved_accounts

logger = logging.getLogger(__name__)
ITEM_DELAY = 0.3
STATE_KEY = "collector:panzhi:v1"


class CollectionSettings(BaseModel):
    enabled: bool = False
    interval_minutes: int = Field(default=10, ge=5, le=1440)


class RunReport(BaseModel):
    finished_at: float = 0
    discovered: int = 0
    rechecked: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    errors: list[str] = Field(default_factory=list)


class InventoryProgress(BaseModel):
    with_account: bool = False
    login_confirmed: bool = False
    stage: str = "reading"
    discovered: int = 0
    processed: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    message: str = ""
    finished_at: float = 0


class CollectionState(CollectionSettings):
    use_account: bool = False
    full: InventoryProgress | None = None
    pause_requested: bool = False
    purpose: str = "recent"
    owner: str = ""
    lease_until: float = 0
    cursor: int = 0
    initialized: bool = False
    last: RunReport | None = None


class InventoryPaused(Exception):
    pass


class CollectionBusy(Exception):
    pass


def _read(conn):
    row = conn.execute("SELECT value FROM app_metadata WHERE key = ?", (STATE_KEY,)).fetchone()
    return CollectionState.model_validate_json(row[0]) if row else CollectionState()


def _write(conn, state):
    conn.execute("INSERT OR REPLACE INTO app_metadata(key, value) VALUES (?, ?)", (STATE_KEY, state.model_dump_json()))


def status():
    with sqlite_connection() as conn:
        state = _read(conn)
    running = state.lease_until > time.time()
    if state.full and state.full.stage == "reading" and not (running and state.purpose == "full"):
        state.full.stage = "incomplete"
        state.full.message = "上次采集中断，可以从已保存的商品继续。"
    return {
        **state.model_dump(include={"enabled", "interval_minutes", "last", "full", "use_account"}),
        "pause_requested": running and state.pause_requested,
        "running": running, "scope": state.purpose if running else None,
    }


def configure(settings: CollectionSettings):
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        state = _read(conn)
        state.enabled = settings.enabled
        state.interval_minutes = settings.interval_minutes
        _write(conn, state)
    return status()


def _claim(scheduled, purpose="recent"):
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        state = _read(conn)
        now = time.time()
        if scheduled and (not state.enabled or (state.last and now < state.last.finished_at + state.interval_minutes * 60)):
            return None
        if state.lease_until > now:
            if scheduled:
                return None
            raise CollectionBusy()
        state.pause_requested = False
        state.purpose = purpose
        state.owner = uuid4().hex
        state.lease_until = now + 600
        _write(conn, state)
        return state


def _watchlist(cursor):
    # Look up at most four matches per pass, cycling over active plans and non-archived accounts.
    with sqlite_connection() as conn:
        return conn.execute("""
            SELECT a.id, a.platform_item_id FROM game_accounts a
            WHERE a.platform = 'panzhi' AND a.archived_at IS NULL AND EXISTS (
                SELECT 1 FROM monitoring_plan_matches m JOIN monitoring_plans p ON p.id = m.plan_id
                WHERE m.account_id = a.id AND p.archived_at IS NULL AND p.version = m.version
                    AND m.result = 'match'
            )
            ORDER BY (a.id <= ?), a.id LIMIT 4
        """, (cursor,)).fetchall()


def _page(session, url):
    response = session.get(url, timeout=(4, 8), allow_redirects=False)
    if response.status_code != 200:
        raise ValueError(f"盼之返回 HTTP {response.status_code}")
    return response.content.decode("utf-8")


def _fetch(state, report, records):
    with ExitStack() as stack:
        if state.use_account:
            page, read_detail = stack.enter_context(account_source(interactive=False, on_status=lambda *_: None, latest=True))
            items = _ids(page)
        else:
            session = stack.enter_context(requests.Session())
            listing = ListingLinks()
            listing.feed(_page(session, LIST_URL))
            items = list(listing.items)
            def read_detail(item):
                return _page(session, f"{BASE}/goodsDetails/{item}/6")
        if not items:
            raise ValueError("列表中没有可识别的商品链接，请检查来源页")
        report.discovered = len(items)
        watched = _watchlist(state.cursor)
        for row in watched:
            item = row["platform_item_id"]
            if item and ITEM_ID.fullmatch(item) and item not in items:
                items.append(item)
                report.rechecked += 1
        for item in items:
            try:
                html = read_detail(item)
                records.append(parse_detail(item, html))
            except (requests.RequestException, ValueError) as exc:
                report.errors.append(f"{item} · {_reason(exc)}")
                if isinstance(exc, requests.RequestException) or str(exc).endswith(("HTTP 429", "HTTP 403")):
                    break
            time.sleep(0.3)
        return watched[-1]["id"] if watched else 0


def _reason(exc):
    if isinstance(exc, requests.Timeout):
        return "连接盼之超时"
    if isinstance(exc, requests.RequestException):
        return "无法连接盼之"
    return str(exc).splitlines()[0][:150]


def collect(*, scheduled=False):
    state = _claim(scheduled)
    if state is None:
        return
    report = RunReport()
    records = []
    cursor = state.cursor
    blocked_stage = ""
    try:
        cursor = _fetch(state, report, records)
    except IncompleteInventory as exc:
        blocked_stage = "login" if isinstance(exc, LoginNeeded) else "verification" if isinstance(exc, VerificationNeeded) else "incomplete"
        report.errors.append(str(exc))
    except (requests.RequestException, ValueError) as exc:
        report.errors.append(_reason(exc))
    except Exception:
        logger.exception("读取盼之商品失败")
        report.errors.append("读取商品失败，请检查服务日志")
    try:
        with sqlite_connection() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            current = _read(conn)
            if current.owner != state.owner:
                raise CollectionBusy()
            on_saved = partial(evaluate_saved_accounts, notify=current.initialized, match_all_plans=True)
            for record, payload in records:
                result = save_collected_account(conn, record, payload, on_saved=on_saved)
                setattr(report, result, getattr(report, result) + 1)
            report.finished_at = time.time()
            current.initialized = current.initialized or bool(records)
            current.last = report
            if blocked_stage and current.full:
                current.full.stage = blocked_stage
                current.full.message = report.errors[-1]
            current.cursor = cursor
            current.owner = ""
            current.lease_until = 0
            _write(conn, current)
    except CollectionBusy:
        raise
    except Exception:
        logger.exception("保存盼之商品失败")
        with sqlite_connection() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            current = _read(conn)
            if current.owner == state.owner:
                current.last = RunReport(finished_at=time.time(), errors=["入库失败，本轮写入已撤销"])
                current.owner = ""
                current.lease_until = 0
                _write(conn, current)
        raise
    return status()


@contextmanager
def _inventory_transaction(owner):
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        state = _read(conn)
        if state.owner != owner:
            raise CollectionBusy()
        if state.pause_requested:
            raise InventoryPaused()
        state.lease_until = time.time() + 90
        yield conn, state
        _write(conn, state)


def _begin_full(state, login=False):
    with _inventory_transaction(state.owner) as (conn, current):
        conn.execute("""CREATE TABLE IF NOT EXISTS panzhi_inventory_queue (
            item TEXT PRIMARY KEY, outcome TEXT
        )""")
        current.use_account = current.use_account or login
        state.use_account = current.use_account
        if current.full is None or current.full.stage == "complete" or current.full.with_account != current.use_account:
            conn.execute("DELETE FROM panzhi_inventory_queue")
            current.full = InventoryProgress(with_account=current.use_account)
        current.full.stage = "reading"
        current.full.login_confirmed = False
        current.full.message = ""
        current.full.finished_at = 0


def _run_full(state, interactive):
    owner = state.owner
    stage, message = "incomplete", ""
    last_progress = 0.0
    current_stage = "reading"
    errors = []

    def progress(new_stage, note):
        nonlocal current_stage, last_progress
        now = time.monotonic()
        if new_stage != current_stage or now - last_progress > 10:
            with _inventory_transaction(owner) as (_, current):
                current.full.stage, current.full.message = new_stage, note
            current_stage, last_progress = new_stage, now

    try:
        with ExitStack() as stack:
            if state.use_account:
                page, read_detail = stack.enter_context(account_source(interactive=interactive, on_status=progress))
                with _inventory_transaction(owner) as (_, current):
                    current.full.login_confirmed = True
            else:
                session = stack.enter_context(requests.Session())
                def read_detail(item):
                    return _page(session, f"{BASE}/goodsDetails/{item}/6")

            def process(items):
                for item in items:
                    try:
                        html = read_detail(item)
                        record, payload = parse_detail(item, html)
                    except (ValueError, requests.RequestException) as exc:
                        reason = _reason(exc)
                        if isinstance(exc, requests.RequestException) or reason.endswith(("HTTP 429", "HTTP 403")):
                            raise IncompleteInventory(f"{item} · {reason}，已保留待处理商品。") from exc
                        if len(errors) < 3:
                            errors.append(f"{item} · {reason}")
                        progress("reading", "")
                    else:
                        with _inventory_transaction(owner) as (conn, current):
                            outcome = save_collected_account(conn, record, payload,
                                on_saved=partial(evaluate_saved_accounts, notify=state.initialized, match_all_plans=True))
                            conn.execute("UPDATE panzhi_inventory_queue SET outcome=? WHERE item=?", (outcome, item))
                            scan = current.full
                            scan.processed += 1
                            setattr(scan, outcome, getattr(scan, outcome) + 1)
                    time.sleep(ITEM_DELAY)

            def on_items(items):
                pending = []
                with _inventory_transaction(owner) as (conn, current):
                    for item in items:
                        if conn.execute("INSERT OR IGNORE INTO panzhi_inventory_queue(item) VALUES (?)", (item,)).rowcount:
                            pending.append(item)
                    current.full.discovered += len(pending)
                process(pending)

            with sqlite_connection() as conn:
                pending = [r[0] for r in conn.execute("SELECT item FROM panzhi_inventory_queue WHERE outcome IS NULL")]
            process(pending)
            if state.use_account:
                _follow_pages(page, interactive, on_items, progress, signed_in=True)
            else:
                browse_inventory(interactive=interactive, on_items=on_items, on_status=progress)
            if not errors:
                stage = "complete"
    except LoginNeeded as exc:
        stage, message = "login", str(exc)
    except InventoryPaused:
        if state.use_account and current_stage in ("login", "verification"):
            stage, message = current_stage, "盼之登录或验证尚未完成。账号采集已暂停，等待手动恢复。"
        else:
            stage, message = "paused", "本轮已暂停，已处理的商品和待处理的编号都已保存。"
    except VerificationNeeded as exc:
        stage, message = "verification", str(exc)
    except IncompleteInventory as exc:
        message = str(exc)
    except CollectionBusy:
        return
    except Exception:
        logger.exception("完整采集盼之库存失败")
        message = "采集意外中断，已保留进度，请继续采集。"
    finally:
        with sqlite_connection() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            current = _read(conn)
            if current.owner == owner:
                scan = current.full
                if stage == "complete" and scan.discovered != scan.processed:
                    stage = "incomplete"
                scan.stage = stage
                scan.message = " ".join(filter(None, [message, *errors]))
                scan.finished_at = time.time()
                current.owner, current.lease_until = "", 0
                current.initialized = current.initialized or stage == "complete"
                _write(conn, current)


def pause_full():
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        state = _read(conn)
        if state.purpose == "full" and state.lease_until > time.time():
            state.pause_requested = True
            _write(conn, state)
    return status()


def start_full(*, login=False):
    state = _claim(False, "full")
    _begin_full(state, login)
    Thread(target=_run_full, args=(state, True), name="panzhi-inventory", daemon=True).start()
    return status()


def collect_scheduled(*, scheduled=True):
    with sqlite_connection() as conn:
        current = _read(conn)
    scan = current.full
    if current.use_account and scan and scan.stage in ("login", "verification", "paused"):
        return  # Wait for an interactive sign-in or verification instead of retrying credentials.
    if scan and scan.stage in ("paused", "verification", "incomplete"):
        # Retain the inventory checkpoint while checking fresh listings and known matches.
        return collect(scheduled=scheduled)
    if scan and scan.finished_at and time.time() < scan.finished_at + current.interval_minutes * 60:
        return
    state = _claim(scheduled, "full")
    if state is not None:
        _begin_full(state)
        _run_full(state, False)
