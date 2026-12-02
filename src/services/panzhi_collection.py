"""Discover public Panzhi listings and periodically refresh previously matched accounts."""
import logging
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from functools import partial
from threading import Lock, Thread
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator

from src.infrastructure.adapters.panzhi_inventory import (
    IncompleteInventory, ListingUnavailable, inventory_source, recent_source, _follow_pages,
)
from src.infrastructure.adapters.panzhi_web import ITEM_ID, parse_detail
from src.infrastructure.persistence.game_account_repository import save_collected_account
from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.services.account_notification_policy import evaluate_saved_accounts

logger = logging.getLogger(__name__)
ITEM_DELAY = 0.3
STATE_KEY = "collector:panzhi:v1"
RECENT_ANCHOR_COUNT = 20
INITIAL_UNDATED_PAGES = 2
MAX_FIRST_MATCH_AGE = timedelta(days=1)
PUBLISH_TIME_OVERLAP = timedelta(minutes=1)
LEASE_SECONDS = 120
ACTIVE_STAGES = ("running", "login", "verification")
LOGIN_STATES = {"login_required": "required", "login_expired": "expired", "login_failed": "failed"}
VERIFICATION_REASONS = ("verification_required", "verification_failed")
FAILURE_MESSAGES = {
    "login_required": "盼之要求登录，请在官方浏览器窗口完成登录。",
    "login_expired": "盼之登录状态已过期，请重新登录。",
    "login_failed": "盼之登录未完成或失败，请重新登录。",
    "verification_required": "盼之要求人工验证，请打开采集窗口完成验证。",
    "verification_failed": "盼之验证未通过，请重新运行并完成验证。",
    "browser_closed": "盼之浏览器窗口已关闭或连接已断开，已保留采集进度。",
    "browser_timeout": "盼之页面加载超时，已保留采集进度。",
    "access_restricted": "盼之限制了本轮访问，已停止采集并保留进度。",
    "interrupted": "上次采集进程已中断，已保留采集进度。",
    "worker_start_failed": "无法启动盼之采集任务，请重试。",
    "collection_failed": "盼之采集未完成，已保留采集进度。",
    "detail_failed": "部分商品详情读取失败，已保留采集进度。",
}
PAUSE_MESSAGE = "本轮已暂停，已保留采集进度。"
Phase = Literal["idle", "running", "login", "verification", "failed", "paused", "completed"]
Scope = Literal["recent", "full"]
_execution_lock = Lock()


class CollectionSettings(BaseModel):
    enabled: bool = False
    interval_minutes: int = Field(default=10, ge=5, le=1440)
    use_account: bool = False


class ExecutionProgress(BaseModel):
    stage: Phase = "failed"
    with_account: bool = False
    run_id: str = ""
    message: str = ""
    reason: str | None = None
    started_at: float = 0
    finished_at: float = 0
    discovered: int = 0

    @field_validator("stage", mode="before")
    @classmethod
    def migrate_stage(cls, stage):
        return {"reading": "running", "incomplete": "failed", "complete": "completed"}.get(stage, stage)


class RunReport(ExecutionProgress):
    rechecked: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    errors: list[str] = Field(default_factory=list)


class InventoryProgress(ExecutionProgress):
    scan_id: str = ""
    login_confirmed: bool = False
    processed: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0


class RecentCheckpoint(BaseModel):
    anchors: list[str]
    checked_at: float


class CollectionState(CollectionSettings):
    full: InventoryProgress | None = None
    pause_requested: bool = False
    purpose: Scope = "recent"
    last_scope: Scope | None = None
    owner: str = ""
    lease_until: float = 0
    scheduled: bool = False
    schedule_blocked: bool = False
    schedule_reason: str = ""
    account_seen: bool = False
    account_login_state: Literal["unconfirmed", "confirmed", "required", "expired", "failed"] = "unconfirmed"
    cursor: int = 0
    initialized: bool = False
    full_by_mode: dict[str, InventoryProgress] = Field(default_factory=dict)
    recent_by_mode: dict[str, RecentCheckpoint] = Field(default_factory=dict)
    recent_anchors: list[str] = Field(default_factory=list)
    recent_checkpoint_at: float = 0
    recent: RunReport | None = None
    last: RunReport | None = None


class InventoryPaused(Exception):
    pass


class CollectionBusy(Exception):
    pass


def _read(conn):
    row = conn.execute("SELECT value FROM app_metadata WHERE key = ?", (STATE_KEY,)).fetchone()
    state = CollectionState.model_validate_json(row[0]) if row else CollectionState()
    for report in (state.recent, state.last):
        if report and "with_account" not in report.model_fields_set:
            report.with_account = state.use_account
    if "account_seen" not in state.model_fields_set and state.full and state.full.login_confirmed:
        state.account_seen = True
        state.account_login_state = "confirmed"
    return state


def _write(conn, state):
    conn.execute("INSERT OR REPLACE INTO app_metadata(key, value) VALUES (?, ?)", (STATE_KEY, state.model_dump_json()))


def _report_for(state, scope):
    return state.full if scope == "full" else (state.recent or state.last)


def _latest_scope(state):
    if state.owner:
        return state.purpose
    if state.last_scope:
        return state.last_scope
    # Older records kept the last requested scope in purpose.
    if _report_for(state, state.purpose):
        return state.purpose
    other = "full" if state.purpose == "recent" else "recent"
    return other if _report_for(state, other) else None


def _archive_run(conn, scope, report):
    if report is None or report.stage in ACTIVE_STAGES:
        return
    run_id = report.run_id or f"legacy:{report.started_at}:{report.finished_at}"
    conn.execute(
        "INSERT OR IGNORE INTO app_metadata(key, value) VALUES (?, ?)",
        (f"{STATE_KEY}:history:{scope}:{run_id}", report.model_dump_json()),
    )


def _finish_run(conn, state, report, stage, reason, message, finished_at):
    scope = state.purpose
    waiting = report.stage in ("login", "verification")
    report.stage, report.reason, report.message = stage, reason, message
    report.finished_at = finished_at
    state.last_scope = scope
    if scope == "recent":
        _archive_run(conn, scope, state.last)
        state.recent = state.last = report
    else:
        state.full = report
        if stage == "completed":
            state.initialized = True
    if report.with_account and reason in LOGIN_STATES:
        state.account_login_state = LOGIN_STATES[reason]
        if scope == "full":
            report.login_confirmed = False
    elif report.with_account and waiting and state.account_login_state == "required" and stage == "failed":
        state.account_login_state = "failed"
    if stage == "failed" or (stage == "paused" and (scope == "recent" or waiting)):
        state.schedule_blocked, state.schedule_reason = True, message
    elif stage == "completed" and not state.scheduled:
        state.schedule_blocked, state.schedule_reason = False, ""
    state.owner, state.lease_until, state.pause_requested = "", 0, False
    _archive_run(conn, scope, report)


def _recover_state(conn, state, now):
    scope = _latest_scope(state)
    if scope is None:
        return
    waiting_failures = {"login": "login_failed", "verification": "verification_failed"}
    other_scope = "full" if scope == "recent" else "recent"
    other = _report_for(state, other_scope)
    if other and other.stage in ACTIVE_STAGES:
        other.reason = waiting_failures.get(other.stage, "interrupted")
        other.stage = "failed"
        if not other.message or not other.finished_at:
            other.message = FAILURE_MESSAGES[other.reason]
        _archive_run(conn, other_scope, other)
        _write(conn, state)
    if state.owner and state.lease_until > now:
        return
    report = _report_for(state, scope)
    if state.owner:
        if report is None:
            model = InventoryProgress if scope == "full" else RunReport
            report = model(with_account=state.use_account, run_id=state.owner)
        elif report.stage not in ACTIVE_STAGES:
            _archive_run(conn, scope, report)
            report.run_id, report.finished_at = state.owner, 0
        reason = "interrupted"
    elif report and report.stage in ACTIVE_STAGES:
        reason = waiting_failures.get(report.stage, "interrupted")
    elif report and report.stage == "failed" and state.last_scope is None:
        reason = report.reason or "collection_failed"
    else:
        return
    state.purpose = scope
    _finish_run(conn, state, report, "failed", reason,
                report.message if report.finished_at and report.message
                else FAILURE_MESSAGES.get(reason, FAILURE_MESSAGES["collection_failed"]),
                report.finished_at or now)
    _write(conn, state)


@contextmanager
def _state_transaction(db_path=None):
    with sqlite_connection(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        state = _read(conn)
        now = time.time()
        _recover_state(conn, state, now)
        yield conn, state, now


def status():
    with _state_transaction() as (_, state, now):
        running = bool(state.owner and state.lease_until > now)
        scope = _latest_scope(state)
        report = _report_for(state, scope) if scope else None
        summary = ({"scope": scope, **report.model_dump(include={
            "stage", "started_at", "finished_at", "discovered", "message", "reason", "with_account",
        })} if report else None)
        login_state = state.account_login_state if state.use_account else "guest"
        required_action = None
        if report and report.with_account == state.use_account:
            if report.stage == "verification" or report.reason in VERIFICATION_REASONS:
                required_action = "verification"
            elif report.stage == "login" or report.reason in LOGIN_STATES:
                required_action = "login"
        if required_action is None and login_state in ("required", "expired", "failed"):
            required_action = "login"
        return {
            **state.model_dump(include={"enabled", "interval_minutes", "last", "full", "recent", "use_account",
                                        "schedule_blocked", "schedule_reason"}),
            "pause_requested": running and state.pause_requested,
            "running": running,
            "scope": scope if running else None,
            "phase": report.stage if report else ("running" if running else "idle"),
            "last_run": summary,
            "login_state": login_state,
            "required_action": required_action,
        }


def _mode_key(use_account):
    return "account" if use_account else "guest"


def _switch_mode(state, use_account):
    if state.use_account == use_account:
        return
    state.recent_by_mode[_mode_key(state.use_account)] = RecentCheckpoint(
        anchors=state.recent_anchors, checked_at=state.recent_checkpoint_at,
    )
    checkpoint = state.recent_by_mode.get(_mode_key(use_account))
    state.recent_anchors = checkpoint.anchors if checkpoint else []
    state.recent_checkpoint_at = checkpoint.checked_at if checkpoint else 0
    state.use_account = use_account


def configure(settings: CollectionSettings):
    with _state_transaction() as (conn, state, _):
        changes = settings.model_dump(exclude_unset=True)
        if "use_account" in changes and changes["use_account"] != state.use_account:
            if state.owner:
                raise CollectionBusy()
            _switch_mode(state, changes["use_account"])
        for name in ("enabled", "interval_minutes"):
            if name in changes:
                setattr(state, name, changes[name])
        if changes.get("enabled") is False and state.owner and state.scheduled:
            state.pause_requested = True
        _write(conn, state)
    return status()


def _claim(scheduled, purpose="recent", *, login=False, precondition=None, db_path=None):
    with _state_transaction(db_path) as (conn, state, now):
        if scheduled:
            scope = _latest_scope(state)
            latest = _report_for(state, scope)
            if scope == "full" and latest and latest.stage == "paused":
                latest = state.last
            previous_start = (latest.started_at or latest.finished_at) if latest else 0
            if not state.enabled or state.schedule_blocked or now < previous_start + state.interval_minutes * 60:
                return None
        if state.owner:
            if scheduled:
                return None
            raise CollectionBusy()
        if precondition is not None:
            precondition(conn, state)
        if login:
            _switch_mode(state, True)
        state.pause_requested = False
        state.purpose = state.last_scope = purpose
        state.scheduled = scheduled
        state.owner = uuid4().hex
        state.lease_until = now + LEASE_SECONDS
        if purpose == "recent":
            _archive_run(conn, "recent", state.recent)
            state.recent = RunReport(stage="running", with_account=state.use_account,
                                     started_at=now, run_id=state.owner)
        else:
            _prepare_full(conn, state, now)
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


@contextmanager
def _inventory_transaction(owner, db_path=None):
    with sqlite_connection(db_path) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        state = _read(conn)
        now = time.time()
        if state.owner != owner or state.lease_until <= now:
            raise CollectionBusy()
        if state.pause_requested:
            raise InventoryPaused()
        state.lease_until = now + LEASE_SECONDS
        yield conn, state
        _write(conn, state)


def _progress_callback(state):
    last_update = 0.0
    last_stage = None
    messages = {
        "login": "请在打开的盼之窗口完成登录。",
        "verification": "请在打开的盼之窗口完成人工验证。",
    }

    def progress(stage, _note):
        nonlocal last_update, last_stage
        stage = "running" if stage == "reading" else stage
        now = time.monotonic()
        if stage == last_stage and now - last_update <= 10:
            return
        with _inventory_transaction(state.owner) as (_, current):
            report = _report_for(current, state.purpose)
            if state.purpose == "recent":
                report = current.recent = state.recent
            report.stage, report.message = stage, messages.get(stage, "")
            if state.use_account and stage == "login":
                current.account_login_state = "required"
            if state.use_account and stage == "running":
                current.account_seen = True
                current.account_login_state = "confirmed"
                if state.purpose == "full":
                    report.login_confirmed = True
        last_stage, last_update = stage, now

    return progress


def _run_recent(state, interactive):
    report = state.recent
    progress = _progress_callback(state)
    started_at = datetime.fromtimestamp(report.started_at, timezone.utc)
    prior_scan = (datetime.fromtimestamp(state.recent_checkpoint_at, timezone.utc) if state.recent_checkpoint_at
                  else started_at - timedelta(minutes=state.interval_minutes))
    first_match_since = max(prior_scan - PUBLISH_TIME_OVERLAP, started_at - MAX_FIRST_MATCH_AGE)
    seen = {}
    undated_pages = 0

    def process(item, read_detail, *, watched_id=None):
        progress("running", "")
        published = None
        try:
            record, payload = parse_detail(item, read_detail(item))
        except ListingUnavailable:
            with _inventory_transaction(state.owner) as (_, current):
                report.skipped += 1
                if watched_id is not None:
                    current.cursor = watched_id
                current.recent = report
        except ValueError:
            if len(report.errors) < 10:
                report.errors.append(f"{item} · 商品详情读取失败")
        else:
            published = payload.published_at
            if published is not None and (published.utcoffset() is None or published > datetime.now(timezone.utc)):
                published = None
            fresh = watched_id is None and published is not None and published >= first_match_since

            def on_unchanged(conn, account):
                evaluate_saved_accounts(conn, None, [account], first_match="recent")

            with _inventory_transaction(state.owner) as (conn, current):
                outcome = save_collected_account(
                    conn, record, payload,
                    on_saved=partial(evaluate_saved_accounts, notify=state.initialized, match_all_plans=True,
                                     first_match="recent" if fresh else "disabled"),
                    on_unchanged=on_unchanged if fresh else None,
                )
                setattr(report, outcome, getattr(report, outcome) + 1)
                if watched_id is not None:
                    current.cursor = watched_id
                current.recent = report
        time.sleep(ITEM_DELAY)
        return published

    def on_items(items):
        nonlocal undated_pages
        seen.update(dict.fromkeys(items))
        report.discovered = len(seen)
        with _inventory_transaction(state.owner) as (_, current):
            current.recent = report
        timestamps = [process(item, read_detail) for item in items]
        if state.recent_anchors:
            return True
        dated = [published for published in timestamps if published is not None]
        if dated:
            undated_pages = 0
            return min(dated) >= first_match_since
        undated_pages += 1
        return undated_pages < INITIAL_UNDATED_PAGES

    watched = _watchlist(state.cursor)
    with recent_source(use_account=state.use_account, interactive=interactive, on_status=progress) as (page, read_detail):
        progress("running", "")
        _follow_pages(page, interactive, on_items, progress, signed_in=state.use_account,
                      stop_at=state.recent_anchors)
        for row in watched:
            item = row["platform_item_id"]
            if item and ITEM_ID.fullmatch(item) and item not in seen:
                report.rechecked += 1
                process(item, read_detail, watched_id=row["id"])
            else:
                with _inventory_transaction(state.owner) as (_, current):
                    current.cursor = row["id"]
    if report.errors:
        return "detail_failed"
    anchors = dict.fromkeys([*list(seen)[:RECENT_ANCHOR_COUNT], *state.recent_anchors])
    with _inventory_transaction(state.owner) as (_, current):
        current.recent = report
        current.recent_anchors = list(anchors)[:RECENT_ANCHOR_COUNT]
        current.recent_checkpoint_at = report.started_at
        current.initialized = True
    return None


def _prepare_full(conn, state, now):
    conn.execute("""CREATE TABLE IF NOT EXISTS panzhi_inventory_queue_by_scan (
        scan_id TEXT NOT NULL, item TEXT NOT NULL, outcome TEXT,
        PRIMARY KEY (scan_id, item)
    )""")
    if state.full is not None:
        if not state.full.scan_id:
            state.full.scan_id = uuid4().hex
            legacy_queue = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'panzhi_inventory_queue'"
            ).fetchone()
            if legacy_queue:
                conn.execute(
                    "INSERT INTO panzhi_inventory_queue_by_scan(scan_id, item, outcome) "
                    "SELECT ?, item, outcome FROM panzhi_inventory_queue", (state.full.scan_id,),
                )
        _archive_run(conn, "full", state.full)
        state.full_by_mode[_mode_key(state.full.with_account)] = state.full
    previous = state.full_by_mode.get(_mode_key(state.use_account))
    if previous is None or previous.stage == "completed":
        previous = InventoryProgress(scan_id=uuid4().hex, with_account=state.use_account)
    state.full = previous.model_copy(update={
        "run_id": state.owner, "stage": "running", "login_confirmed": False, "started_at": now,
        "finished_at": 0, "message": "", "reason": None,
    })


def _run_full(state, interactive):
    scan_id = state.full.scan_id
    progress = _progress_callback(state)
    detail_failed = False

    def process(items, read_detail):
        nonlocal detail_failed
        for item in items:
            progress("running", "")
            try:
                record, payload = parse_detail(item, read_detail(item))
            except ListingUnavailable:
                record, payload = None, None
            except ValueError:
                detail_failed = True
                continue
            with _inventory_transaction(state.owner) as (conn, current):
                outcome = "skipped" if record is None else save_collected_account(
                    conn, record, payload, on_saved=partial(
                        evaluate_saved_accounts, notify=state.initialized, match_all_plans=True, first_match="disabled",
                    ),
                )
                conn.execute(
                    "UPDATE panzhi_inventory_queue_by_scan SET outcome=? WHERE scan_id=? AND item=?",
                    (outcome, scan_id, item),
                )
                scan = current.full
                scan.processed += 1
                setattr(scan, outcome, getattr(scan, outcome) + 1)
            time.sleep(ITEM_DELAY)

    with inventory_source(use_account=state.use_account, interactive=interactive, on_status=progress) as (page, read_detail):
        progress("running", "")

        def on_items(items):
            pending = []
            with _inventory_transaction(state.owner) as (conn, current):
                for item in items:
                    if conn.execute(
                        "INSERT OR IGNORE INTO panzhi_inventory_queue_by_scan(scan_id, item) VALUES (?, ?)",
                        (scan_id, item),
                    ).rowcount:
                        pending.append(item)
                current.full.discovered += len(pending)
            process(pending, read_detail)

        with sqlite_connection() as conn:
            pending = [row[0] for row in conn.execute(
                "SELECT item FROM panzhi_inventory_queue_by_scan WHERE scan_id=? AND outcome IS NULL",
                (scan_id,),
            )]
        process(pending, read_detail)
        _follow_pages(page, interactive, on_items, progress, signed_in=state.use_account)
    return "detail_failed" if detail_failed else None


def _finalize(state, stage, reason=None):
    with _state_transaction() as (conn, current, now):
        if current.owner != state.owner:
            return
        report = current.full if state.purpose == "full" else state.recent
        if stage == "completed" and current.pause_requested:
            stage = "paused"
        if stage == "completed" and state.purpose == "full" and report.discovered != report.processed:
            stage, reason = "failed", "detail_failed"
        if reason == "login_required" and state.use_account and current.account_seen:
            reason = "login_expired"
        message = PAUSE_MESSAGE if stage == "paused" else FAILURE_MESSAGES.get(reason, "")
        if stage == "failed" and state.purpose == "recent" and not report.errors:
            report.errors.append(message)
        _finish_run(conn, current, report, stage, reason, message, now)
        _write(conn, current)


def _execute(state, interactive):
    stage, reason = "completed", None
    try:
        runner = _run_full if state.purpose == "full" else _run_recent
        reason = runner(state, interactive)
        if reason:
            stage = "failed"
    except InventoryPaused:
        stage = "paused"
    except CollectionBusy:
        stage, reason = "failed", "interrupted"
    except IncompleteInventory as exc:
        stage = "failed"
        reason = getattr(exc, "reason", None)
        if reason not in FAILURE_MESSAGES:
            reason = "collection_failed"
    except BaseException as exc:
        stage, reason = "failed", "collection_failed" if isinstance(exc, Exception) else "interrupted"
        logger.error("盼之采集任务意外中断")
        if not isinstance(exc, Exception):
            raise
    finally:
        _finalize(state, stage, reason)


def pause_full():
    with _state_transaction() as (conn, state, _):
        if state.owner:
            state.pause_requested = True
            _write(conn, state)
    return status()


def _worker(state):
    try:
        _execute(state, interactive=True)
    finally:
        _execution_lock.release()


def _start(purpose, login):
    if not _execution_lock.acquire(blocking=False):
        raise CollectionBusy()
    try:
        state = _claim(False, purpose, login=login)
    except BaseException:
        _execution_lock.release()
        raise
    try:
        Thread(target=_worker, args=(state,), name=f"panzhi-{purpose}", daemon=True).start()
    except BaseException as exc:
        try:
            _finalize(state, "failed", "worker_start_failed")
        finally:
            _execution_lock.release()
        logger.error("无法启动盼之采集任务")
        if not isinstance(exc, Exception):
            raise
    return status()


def start_full(*, login=False):
    return _start("full", login)


def start_recent(*, login=False):
    return _start("recent", login)


def collect(*, scheduled=False):
    if not _execution_lock.acquire(blocking=False):
        if scheduled:
            return None
        raise CollectionBusy()
    try:
        state = _claim(scheduled)
        if state is None:
            return None
        _execute(state, interactive=False)
        return status()
    finally:
        _execution_lock.release()


def collect_scheduled(*, scheduled=True):
    return collect(scheduled=scheduled)
