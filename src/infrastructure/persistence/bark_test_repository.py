"""Store test push results separately from account alerts and their retry history."""

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel

from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage
from src.infrastructure.persistence.sqlite_connection import sqlite_connection


BarkTestOutcome = Literal["accepted", "http_error", "timeout", "failed", "rejected", "invalid_response"]

_OUTCOME_MESSAGES = {
    "accepted": "Bark 服务已受理测试通知，请在 iPhone 上确认是否收到。",
    "timeout": "等待 Bark 服务响应超时，请确认手机是否收到后再重试。",
    "failed": "测试通知发送失败，请检查 Bark 配置和网络连接。",
    "rejected": "Bark 服务拒绝了测试通知，请检查 Bark 配置。",
    "invalid_response": "Bark 服务响应格式异常，请检查服务地址。",
}


class BarkTestResult(BaseModel):
    tested_at: datetime
    success: bool
    message: str


def _format_result(tested_at: datetime, outcome: BarkTestOutcome, http_status: int | None) -> BarkTestResult:
    message = f"Bark 服务返回 HTTP {http_status}。" if outcome == "http_error" else _OUTCOME_MESSAGES[outcome]
    return BarkTestResult(tested_at=tested_at, success=outcome == "accepted", message=message)


def get_latest_bark_test() -> BarkTestResult | None:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn:
        row = conn.execute(
            "SELECT tested_at, outcome, http_status FROM bark_push_tests ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return None
    return _format_result(datetime.fromisoformat(row["tested_at"]), row["outcome"], row["http_status"])


def record_bark_test(*, outcome: BarkTestOutcome, http_status: int | None = None) -> BarkTestResult:
    """Accept only a fixed outcome and an optional numeric HTTP status from the caller."""
    if outcome == "http_error":
        if type(http_status) is not int or not 300 <= http_status <= 599:
            raise ValueError("Invalid Bark test HTTP status")
    elif outcome not in _OUTCOME_MESSAGES or http_status is not None:
        raise ValueError("Invalid Bark test outcome")

    tested_at = datetime.now(timezone.utc)
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn, conn:
        conn.execute(
            "INSERT INTO bark_push_tests (tested_at, outcome, http_status) VALUES (?, ?, ?)",
            (tested_at.isoformat(), outcome, http_status),
        )
    return _format_result(tested_at, outcome, http_status)
