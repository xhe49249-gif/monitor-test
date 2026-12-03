"""Persist account notification settings and deliverable events in SQLite."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from src.domain.models.account_notification import (
    AccountNotificationAttempt,
    AccountNotificationDeliveryState,
    AccountNotificationEvent,
    AccountNotificationGlobalSettings,
    AccountPlanNotificationSettings,
)
from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage
from src.infrastructure.persistence.sqlite_connection import sqlite_connection


_EVENT_COLUMNS = """
id, plan_id, account_id, observation_id, event_type, title, body, url,
created_at, status, attempt_count, last_error
"""
_EXPIRY_MESSAGE = "发送过程已中断，送达情况未知。"
_DELIVERY_PAUSE_KEY = "notifications:account_bark_delivery_paused"


class AccountNotificationNotRetryable(ValueError):
    """Only a failed event can be queued for another attempt."""


@contextmanager
def _notification_write():
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def get_global_settings(conn: sqlite3.Connection | None = None) -> AccountNotificationGlobalSettings:
    if conn is None:
        bootstrap_sqlite_storage()
        with sqlite_connection() as owned_conn:
            return get_global_settings(owned_conn)
    row = conn.execute("SELECT enabled FROM account_notification_global_settings WHERE id = 1").fetchone()
    return AccountNotificationGlobalSettings(enabled=bool(row["enabled"]) if row else False)


def set_global_settings(settings: AccountNotificationGlobalSettings) -> AccountNotificationGlobalSettings:
    with _notification_write() as conn:
        conn.execute(
            """
            INSERT INTO account_notification_global_settings (id, enabled) VALUES (1, ?)
            ON CONFLICT (id) DO UPDATE SET enabled = excluded.enabled
            """,
            (settings.enabled,),
        )
    return settings


def _delivery_paused(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM app_metadata WHERE key = ?", (_DELIVERY_PAUSE_KEY,)).fetchone()
    return row is not None and row["value"] == "1"


def _delivery_state(conn: sqlite3.Connection) -> AccountNotificationDeliveryState:
    paused = _delivery_paused(conn)
    in_flight = conn.execute("SELECT count(*) FROM account_notification_events WHERE status = 'sending'").fetchone()[0]
    return AccountNotificationDeliveryState(paused=paused, in_flight=in_flight)


def get_delivery_state() -> AccountNotificationDeliveryState:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN")
        return _delivery_state(conn)


def set_delivery_paused(paused: bool) -> AccountNotificationDeliveryState:
    with _notification_write() as conn:
        conn.execute(
            """
            INSERT INTO app_metadata (key, value) VALUES (?, ?)
            ON CONFLICT (key) DO UPDATE SET value = excluded.value
            """,
            (_DELIVERY_PAUSE_KEY, "1" if paused else "0"),
        )
        return _delivery_state(conn)


def get_plan_settings(
    plan_id: int, conn: sqlite3.Connection | None = None,
) -> AccountPlanNotificationSettings:
    if conn is None:
        bootstrap_sqlite_storage()
        with sqlite_connection() as owned_conn:
            return get_plan_settings(plan_id, owned_conn)
    row = conn.execute(
        """
        SELECT enabled, notify_first_match, notify_price_drop, min_drop_amount,
               min_drop_percent, target_price, important_fields_json
        FROM account_plan_notification_settings WHERE plan_id = ?
        """,
        (plan_id,),
    ).fetchone()
    if row is None:
        return AccountPlanNotificationSettings()
    values = dict(row)
    values["important_fields"] = json.loads(values.pop("important_fields_json"))
    return AccountPlanNotificationSettings.model_validate(values)


def set_plan_settings(
    plan_id: int, settings: AccountPlanNotificationSettings,
) -> AccountPlanNotificationSettings | None:
    with _notification_write() as conn:
        if conn.execute(
            "SELECT 1 FROM monitoring_plans WHERE id = ? AND archived_at IS NULL", (plan_id,),
        ).fetchone() is None:
            return None
        values = settings.model_dump(mode="json")
        conn.execute(
            """
            INSERT INTO account_plan_notification_settings (
                plan_id, enabled, notify_first_match, notify_price_drop,
                min_drop_amount, min_drop_percent, target_price, important_fields_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (plan_id) DO UPDATE SET
                enabled = excluded.enabled,
                notify_first_match = excluded.notify_first_match,
                notify_price_drop = excluded.notify_price_drop,
                min_drop_amount = excluded.min_drop_amount,
                min_drop_percent = excluded.min_drop_percent,
                target_price = excluded.target_price,
                important_fields_json = excluded.important_fields_json
            """,
            (
                plan_id, settings.enabled, settings.notify_first_match, settings.notify_price_drop,
                values["min_drop_amount"], values["min_drop_percent"], values["target_price"],
                json.dumps(values["important_fields"]),
            ),
        )
    return settings


def enqueue_event(
    conn: sqlite3.Connection,
    *,
    plan_id: int,
    account_id: int,
    observation_id: int,
    event_type: str,
    dedupe_key: str,
    title: str,
    body: str,
    url: str | None,
) -> bool:
    return conn.execute(
        """
        INSERT INTO account_notification_events (
            plan_id, account_id, observation_id, event_type, dedupe_key, title, body, url, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (plan_id, account_id, event_type, dedupe_key) DO NOTHING
        """,
        (
            plan_id, account_id, observation_id, event_type, dedupe_key, title, body, url,
            datetime.now(timezone.utc).isoformat(),
        ),
    ).rowcount == 1


def _read_event(conn: sqlite3.Connection, event_id: int) -> AccountNotificationEvent | None:
    row = conn.execute(
        f"SELECT {_EVENT_COLUMNS} FROM account_notification_events WHERE id = ?", (event_id,),
    ).fetchone()
    return AccountNotificationEvent.model_validate(dict(row)) if row is not None else None


def list_events(offset: int, limit: int) -> tuple[list[AccountNotificationEvent], int]:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN")
        total = conn.execute("SELECT count(*) FROM account_notification_events").fetchone()[0]
        rows = list(conn.execute(
            f"SELECT {_EVENT_COLUMNS} FROM account_notification_events ORDER BY id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ))
    return [AccountNotificationEvent.model_validate(dict(row)) for row in rows], total


def list_attempts(event_id: int) -> list[AccountNotificationAttempt] | None:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN")
        if conn.execute("SELECT 1 FROM account_notification_events WHERE id = ?", (event_id,)).fetchone() is None:
            return None
        rows = conn.execute(
            """
            SELECT attempt_number, started_at, finished_at, success, message
            FROM account_notification_attempts WHERE event_id = ? ORDER BY attempt_number
            """,
            (event_id,),
        )
        return [AccountNotificationAttempt.model_validate(dict(row)) for row in rows]


def _expire_claims(conn: sqlite3.Connection, now: str) -> None:
    # An interrupted HTTP request may already have reached Bark. Require an explicit retry.
    conn.execute(
        """
        UPDATE account_notification_attempts
        SET finished_at = ?, success = 0, message = ?
        WHERE finished_at IS NULL AND event_id IN (
            SELECT id FROM account_notification_events WHERE status = 'sending' AND lease_until <= ?
        )
        """,
        (now, _EXPIRY_MESSAGE, now),
    )
    conn.execute(
        """
        UPDATE account_notification_events
        SET status = 'failed', lease_until = NULL, last_error = ?
        WHERE status = 'sending' AND lease_until <= ?
        """,
        (_EXPIRY_MESSAGE, now),
    )


def claim_next_event() -> AccountNotificationEvent | None:
    with _notification_write() as conn:
        if _delivery_paused(conn):
            return None
        now = datetime.now(timezone.utc)
        _expire_claims(conn, now.isoformat())
        if not get_global_settings(conn).enabled:
            return None
        row = conn.execute(
            """
            SELECT event.id, event.attempt_count
            FROM account_notification_events AS event
            JOIN account_plan_notification_settings AS settings ON settings.plan_id = event.plan_id
            JOIN monitoring_plans AS plan ON plan.id = event.plan_id
            JOIN game_accounts AS account ON account.id = event.account_id
            WHERE event.status = 'pending' AND settings.enabled = 1
              AND plan.archived_at IS NULL AND account.archived_at IS NULL
              AND ((event.event_type = 'first_match' AND settings.notify_first_match = 1)
                OR (event.event_type = 'price_drop' AND settings.notify_price_drop = 1)
                OR (event.event_type = 'important_change' AND settings.important_fields_json <> '[]'))
            ORDER BY event.id LIMIT 1
            """,
        ).fetchone()
        if row is None:
            return None
        event_id = row["id"]
        attempt = row["attempt_count"] + 1
        conn.execute(
            """
            UPDATE account_notification_events SET status = 'sending', attempt_count = ?, lease_until = ?
            WHERE id = ?
            """,
            (attempt, (now + timedelta(minutes=2)).isoformat(), event_id),
        )
        conn.execute(
            """
            INSERT INTO account_notification_attempts (event_id, attempt_number, started_at)
            VALUES (?, ?, ?)
            """,
            (event_id, attempt, now.isoformat()),
        )
        return _read_event(conn, event_id)


def authorize_event_delivery(event_id: int, attempt_number: int) -> bool:
    """Recheck the delivery gate while the claim still reserves this attempt."""
    with _notification_write() as conn:
        now = datetime.now(timezone.utc).isoformat()
        active = conn.execute(
            """
            SELECT 1 FROM account_notification_events
            WHERE id = ? AND status = 'sending' AND attempt_count = ? AND lease_until > ?
            """,
            (event_id, attempt_number, now),
        ).fetchone()
        if active is None:
            return False
        if not _delivery_paused(conn) and get_global_settings(conn).enabled:
            return True

        # Nothing has been sent. Preserve the event and its previous attempt history.
        conn.execute(
            """
            UPDATE account_notification_events
            SET status = 'pending', attempt_count = attempt_count - 1, lease_until = NULL
            WHERE id = ?
            """,
            (event_id,),
        )
        conn.execute(
            "DELETE FROM account_notification_attempts WHERE event_id = ? AND attempt_number = ?",
            (event_id, attempt_number),
        )
        return False


def finish_event(event_id: int, attempt_number: int, *, success: bool, message: str) -> bool:
    with _notification_write() as conn:
        updated = conn.execute(
            """
            UPDATE account_notification_events SET status = ?, last_error = ?, lease_until = NULL
            WHERE id = ? AND status = 'sending' AND attempt_count = ?
            """,
            ("sent" if success else "failed", None if success else message, event_id, attempt_number),
        ).rowcount
        if not updated:
            return False
        conn.execute(
            """
            UPDATE account_notification_attempts
            SET finished_at = ?, success = ?, message = ? WHERE event_id = ? AND attempt_number = ?
            """,
            (datetime.now(timezone.utc).isoformat(), success, message, event_id, attempt_number),
        )
        return True


def retry_event(event_id: int) -> AccountNotificationEvent | None:
    with _notification_write() as conn:
        _expire_claims(conn, datetime.now(timezone.utc).isoformat())
        event = _read_event(conn, event_id)
        if event is None:
            return None
        if event.status != "failed":
            raise AccountNotificationNotRetryable("只有发送失败的通知可以重试。")
        conn.execute("UPDATE account_notification_events SET status = 'pending' WHERE id = ?", (event_id,))
        return _read_event(conn, event_id)
