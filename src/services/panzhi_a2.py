"""Run one manually confirmed, first-page Panzhi acceptance check."""

import argparse
import json
import os
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path
from secrets import token_hex

from dotenv import dotenv_values
from pydantic import SecretStr

from src.infrastructure.adapters.panzhi_a2_browser import open_account_browser
from src.infrastructure.adapters.panzhi_inventory import IncompleteInventory, VerificationNeeded
from src.infrastructure.adapters.panzhi_web import ITEM_ID, parse_detail
from src.infrastructure.persistence.game_account_repository import save_collected_account
from src.infrastructure.persistence.sqlite_connection import get_database_path
from src.services import panzhi_collection as collection
from src.services.account_notification_policy import evaluate_saved_accounts


DETAIL_LIMIT = 10
MESSAGES = {
    **collection.FAILURE_MESSAGES,
    "backup_invalid": "SQLite 备份无法读取、校验失败或与目标库相同。",
    "database_invalid": "无法核实目标 SQLite 数据库或其路径。",
    "database_failed": "SQLite 操作失败，本轮停止。",
    "state_write_failed": "未能写入本轮终态，请检查 SQLite 和执行占用。",
    "account_profile_missing": "未找到现有盼之账号会话目录。",
    "account_mode_required": "A2 需要已配置的盼之账号模式。",
    "login_credentials_missing": "本项目 .env 缺少可用的自动登录配置。",
    "login_credentials_unreadable": "无法读取本项目 .env 中的自动登录配置。",
    "login_form_unavailable": "无法确认盼之官方密码登录表单或其登录按钮。",
    "login_rejected": "盼之页面明确提示本次登录失败。",
    "login_not_confirmed": "已提交一次登录，盼之页面在等待期限内仍未确认登录成功。",
    "auto_enabled": "盼之自动采集已开启，本轮停止。",
    "other_task_running": "检测到其他采集任务正在运行，本轮停止。",
    "collection_busy": "盼之采集已被其他任务占用。",
    "listing_invalid": "首屏无法确认商品编号，本轮停止。",
    "detail_failed": "商品详情读取或解析失败，本轮停止。",
    "page_http_error": "盼之页面返回异常 HTTP 状态，本轮停止。",
    "not_confirmed": "未收到本轮启动确认。",
}


class TrialStopped(Exception):
    def __init__(self, reason, *, missing_env_keys=()):
        super().__init__(reason)
        self.reason = reason
        self.missing_env_keys = missing_env_keys


@dataclass
class TrialResult:
    status: str = "failed"
    reason: str | None = None
    discovered: int = 0
    details_read: int = 0
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    current_item: str | None = None
    http_status: int | None = None
    missing_env_keys: tuple[str, ...] = ()


def _read_login_credentials() -> tuple[SecretStr, SecretStr]:
    env_file = Path(".env")
    keys = ("PANZHI_USERNAME", "PANZHI_PASSWORD")
    try:
        values = dotenv_values(dotenv_path=env_file, encoding="utf-8-sig", interpolate=False)
    except (OSError, UnicodeError):
        raise TrialStopped("login_credentials_unreadable") from None
    missing = tuple(key for key in keys if not (values.get(key) or "").strip())
    if missing:
        raise TrialStopped("login_credentials_missing", missing_env_keys=missing)
    return SecretStr(values[keys[0]]), SecretStr(values[keys[1]])


@contextmanager
def _quiet_playwright(enabled):
    flags = ("DEBUG", "PWDEBUG")
    previous = {key: os.environ.pop(key) for key in flags if enabled and key in os.environ}
    try:
        yield
    finally:
        os.environ.update(previous)


def _guard(conn, state):
    if state.enabled:
        raise TrialStopped("auto_enabled")
    if not state.use_account:
        raise TrialStopped("account_mode_required")
    if conn.execute("SELECT 1 FROM tasks WHERE is_running = 1 LIMIT 1").fetchone():
        raise TrialStopped("other_task_running")


def _prepare(database: Path, backup: Path) -> Path:
    if (
        not database.is_absolute()
        or not database.is_file()
        or database.resolve() != Path(get_database_path()).resolve()
    ):
        raise TrialStopped("database_invalid")
    database = database.resolve()
    if not backup.is_absolute() or not backup.is_file() or backup.samefile(database):
        raise TrialStopped("backup_invalid")
    try:
        with closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise TrialStopped("backup_invalid")
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise TrialStopped("backup_invalid")
            conn.execute("SELECT 1 FROM game_accounts LIMIT 1").fetchone()
            conn.execute("SELECT 1 FROM game_account_observations LIMIT 1").fetchone()
            conn.execute("SELECT 1 FROM app_metadata LIMIT 1").fetchone()
    except sqlite3.Error:
        raise TrialStopped("backup_invalid") from None

    with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as conn:
        state = collection._read(conn)
        _guard(conn, state)
        if state.owner and state.lease_until > time.time():
            raise TrialStopped("collection_busy")

    profile = database.parent / "panzhi-browser"
    if not profile.is_dir():
        raise TrialStopped("account_profile_missing")
    return profile


def _confirm_start(confirm) -> bool:
    code = f"START A2 {token_hex(3).upper()}"
    try:
        return confirm(f"登录已确认。输入 {code} 启动本轮，其他输入将退出。\n> ").strip() == code
    except EOFError:
        return False


def _confirm_login(browser, credentials, result: TrialResult, confirm, report) -> bool:
    if credentials is None:
        browser.wait_for_login()
        return True
    try:
        browser.open_login_page()
        browser.login_with_credentials(*(credential.get_secret_value() for credential in credentials))
    except VerificationNeeded as exc:
        result.status, result.reason = "paused", exc.reason
        report("盼之要求人工安全验证，自动登录已暂停。请保留官方窗口查看提示。")
        try:
            confirm("按回车结束本次登录准备。此输入不会启动采集。\n> ")
        except (EOFError, KeyboardInterrupt):
            pass
        return False
    return True


def _collect_first_page(browser, state, database: str, result: TrialResult) -> None:
    ids = browser.read_first_page(DETAIL_LIMIT)[:DETAIL_LIMIT]
    if any(not isinstance(item, str) or not ITEM_ID.fullmatch(item) for item in ids):
        raise TrialStopped("listing_invalid")
    items = list(dict.fromkeys(ids))
    result.discovered = len(items)
    with collection._inventory_transaction(state.owner, database) as (conn, current):
        _guard(conn, current)
        current.account_seen = True
        current.account_login_state = "confirmed"
        current.recent.discovered = result.discovered

    on_saved = partial(evaluate_saved_accounts, notify=False, match_all_plans=True, first_match="disabled")
    for item in items:
        result.current_item = item
        with collection._inventory_transaction(state.owner, database) as (conn, current):
            _guard(conn, current)
        try:
            html = browser.read_detail(item)
            result.details_read += 1
            record, payload = parse_detail(item, html)
        except IncompleteInventory:
            raise
        except Exception:
            raise TrialStopped("detail_failed") from None
        with collection._inventory_transaction(state.owner, database) as (conn, current):
            _guard(conn, current)
            outcome = save_collected_account(conn, record, payload, on_saved=on_saved)
            setattr(current.recent, outcome, getattr(current.recent, outcome) + 1)
        setattr(result, outcome, getattr(result, outcome) + 1)
        result.current_item = None


def _result_message(result: TrialResult) -> str:
    if result.status == "paused" and result.reason is None:
        return collection.PAUSE_MESSAGE
    message = MESSAGES.get(result.reason, "A2 首屏验收完成。")
    if result.missing_env_keys:
        return f"{message} 缺少 {', '.join(result.missing_env_keys)}"
    if result.http_status is not None:
        return f"{message} HTTP {result.http_status}"
    return message


def _finish(state, database: str, result: TrialResult) -> None:
    with collection._state_transaction(database) as (conn, current, now):
        if current.owner != state.owner:
            result.status, result.reason = "failed", "interrupted"
            return
        if result.status == "completed" and current.pause_requested:
            result.status = "paused"
        report = current.recent
        message = _result_message(result)
        if result.status == "failed":
            report.errors.append(f"{result.current_item} · {message}" if result.current_item else message)
        previous_hold = current.schedule_blocked, current.schedule_reason
        collection._finish_run(conn, current, report, result.status, result.reason, message, now)
        if result.status == "completed":
            # A first-page check leaves the ordinary scan checkpoint and scheduling hold in place.
            current.schedule_blocked, current.schedule_reason = previous_hold
        collection._write(conn, current)


def run_once(database: Path, backup: Path, *, auto_login=False, confirm=input, report=print) -> int:
    """Prepare a visible login session, then run at most one confirmed first-page check."""
    state = None
    result = TrialResult()
    try:
        credentials = _read_login_credentials() if auto_login else None
        profile = _prepare(database, backup)
        target = str(database.resolve(strict=True))
        login_mode = "准备在官方浏览器窗口自动登录" if auto_login else "等待在官方浏览器窗口手动登录"
        report(f"A2 进程 {os.getpid()} {login_mode}。目标库 {database}")
        browser_session = open_account_browser(profile, defer_login_page=True) if auto_login else open_account_browser(profile)
        with _quiet_playwright(auto_login), browser_session as browser:
            if _confirm_login(browser, credentials, result, confirm, report):
                report("已确认盼之账号登录，等待本轮启动确认。")
                if _confirm_start(confirm):
                    state = collection._claim(False, precondition=_guard, db_path=target)
                    _collect_first_page(browser, state, target, result)
                else:
                    result.status, result.reason = "cancelled", "not_confirmed"
        if state is not None:
            result.status = "completed"
    except TrialStopped as exc:
        result.reason = exc.reason
        result.missing_env_keys = exc.missing_env_keys
    except collection.InventoryPaused:
        result.status = "paused"
    except collection.CollectionBusy:
        result.reason = "interrupted" if state is not None else "collection_busy"
    except IncompleteInventory as exc:
        result.reason = exc.reason if exc.reason in MESSAGES else "collection_failed"
        status = getattr(exc, "http_status", None)
        if type(status) is int and 100 <= status <= 599:
            result.http_status = status
    except sqlite3.Error:
        result.reason = "database_failed"
    except KeyboardInterrupt:
        result.status = "cancelled" if state is None else "failed"
        result.reason = "interrupted"
    except Exception:
        result.reason = "collection_failed"
    finally:
        if state is not None:
            try:
                _finish(state, target, result)
            except Exception:
                result.status, result.reason = "failed", "state_write_failed"
        summary = asdict(result)
        summary["message"] = _result_message(result)
        report(json.dumps(summary, ensure_ascii=False))

    if result.status == "completed":
        return 0
    return 2 if result.status == "cancelled" else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="盼之 A2 一次性人工确认首屏验收")
    parser.add_argument("--database", type=Path, required=True, help="本仓库正式 SQLite 库的绝对路径")
    parser.add_argument("--backup", type=Path, required=True, help="经核对的 SQLite 备份绝对路径")
    parser.add_argument("--auto-login", action="store_true", help="读取项目 .env 中的盼之账号密码，仅尝试一次登录")
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parents[2]
    if Path.cwd().resolve() != root or not args.database.is_absolute() or args.database.resolve() != root / "data" / "app.sqlite3":
        parser.error("请从本仓库根目录运行，并显式指定 data/app.sqlite3 的绝对路径。")
    if not sys.stdin.isatty():
        parser.error("A2 需要交互终端来接收登录后的人工确认。")
    os.environ["APP_DATABASE_FILE"] = str(args.database.resolve())
    return run_once(args.database, args.backup, auto_login=args.auto_login, report=partial(print, flush=True))


if __name__ == "__main__":
    raise SystemExit(main())
