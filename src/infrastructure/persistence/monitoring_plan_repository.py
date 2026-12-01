"""SQLite persistence for active plans and append-only evaluation history."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Iterator

from src.domain.models.account_rule import (
    MatchResult,
    MonitoringPlan,
    MonitoringPlanInput,
    MonitoringPlanMatch,
    MonitoringPlanMatches,
    MonitoringPlanVersion,
    RuleReason,
    Truth,
)
from src.domain.models.game_account import GameAccount
from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage
from src.infrastructure.persistence.sqlite_connection import sqlite_connection


class InvalidTaskAssignment(ValueError):
    """The task is absent or already has an active monitoring plan."""


_SELECT_PLAN = """
    SELECT p.id, p.name, p.task_id, p.version, p.created_at, p.updated_at,
           v.unknown_policy, v.rule_json, v.preferred_skins_json
    FROM monitoring_plans p
    JOIN monitoring_plan_versions v ON v.plan_id = p.id AND v.version = p.version
    WHERE p.archived_at IS NULL
"""


@contextmanager
def monitoring_plan_write() -> Iterator[sqlite3.Connection]:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        yield conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _dump_rule(plan: MonitoringPlanInput) -> str:
    return json.dumps(plan.rule.model_dump(mode="json") if plan.rule is not None else None, ensure_ascii=False, sort_keys=True)


def _rule_row_values(row: sqlite3.Row) -> dict:
    values = dict(row)
    values["rule"] = json.loads(values.pop("rule_json"))
    values["preferred_skins"] = json.loads(values.pop("preferred_skins_json"))
    return values


def _read_plan(conn: sqlite3.Connection, plan_id: int) -> MonitoringPlan | None:
    row = conn.execute(_SELECT_PLAN + " AND p.id = ?", (plan_id,)).fetchone()
    return MonitoringPlan.model_validate(_rule_row_values(row)) if row is not None else None


def get_plan(plan_id: int, *, conn: sqlite3.Connection | None = None) -> MonitoringPlan | None:
    if conn is not None:
        return _read_plan(conn, plan_id)
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn:
        return _read_plan(conn, plan_id)


def list_plans(*, conn: sqlite3.Connection | None = None) -> list[MonitoringPlan]:
    if conn is not None:
        rows = conn.execute(_SELECT_PLAN + " ORDER BY p.id")
        return [MonitoringPlan.model_validate(_rule_row_values(row)) for row in rows]
    bootstrap_sqlite_storage()
    with sqlite_connection() as owned_conn:
        return list_plans(conn=owned_conn)


def has_matching_history(conn: sqlite3.Connection, plan_id: int, account_id: int) -> bool:
    return conn.execute(
        """
        SELECT 1 FROM monitoring_plan_matches
        WHERE plan_id = ? AND account_id = ? AND result = 'match' LIMIT 1
        """,
        (plan_id, account_id),
    ).fetchone() is not None


def _validate_task(conn: sqlite3.Connection, task_id: int | None, plan_id: int | None = None) -> None:
    if task_id is None:
        return
    if conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone() is None:
        raise InvalidTaskAssignment("所选监控任务不存在。")
    assigned = conn.execute(
        "SELECT id FROM monitoring_plans WHERE task_id = ? AND archived_at IS NULL",
        (task_id,),
    ).fetchone()
    if assigned is not None and assigned["id"] != plan_id:
        raise InvalidTaskAssignment("该任务已有一份启用的账号筛选方案。")


def _save_version(
    conn: sqlite3.Connection,
    plan_id: int,
    version: int,
    plan: MonitoringPlanInput,
    rule_json: str,
    timestamp: str,
) -> None:
    conn.execute(
        """
        INSERT INTO monitoring_plan_versions(plan_id, version, unknown_policy, rule_json, preferred_skins_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (plan_id, version, plan.unknown_policy, rule_json, json.dumps(plan.preferred_skins, ensure_ascii=False), timestamp),
    )


def create_plan(plan: MonitoringPlanInput) -> MonitoringPlan:
    with monitoring_plan_write() as conn:
        _validate_task(conn, plan.task_id)
        timestamp = _now()
        cursor = conn.execute(
            "INSERT INTO monitoring_plans(name, task_id, version, created_at, updated_at) VALUES (?, ?, 1, ?, ?)",
            (plan.name, plan.task_id, timestamp, timestamp),
        )
        assert cursor.lastrowid is not None
        plan_id = cursor.lastrowid
        _save_version(conn, plan_id, 1, plan, _dump_rule(plan), timestamp)
        return MonitoringPlan(
            **plan.model_dump(), id=plan_id, version=1, created_at=timestamp, updated_at=timestamp,
        )


def update_plan(plan_id: int, plan: MonitoringPlanInput) -> MonitoringPlan | None:
    with monitoring_plan_write() as conn:
        existing = _read_plan(conn, plan_id)
        if existing is None:
            return None
        _validate_task(conn, plan.task_id, plan_id)
        timestamp = _now()
        version = existing.version
        rule_json = _dump_rule(plan)
        if "preferred_skins" not in plan.model_fields_set:
            plan = plan.model_copy(update={"preferred_skins": existing.preferred_skins})
        if (existing.unknown_policy != plan.unknown_policy or _dump_rule(existing) != rule_json
                or existing.preferred_skins != plan.preferred_skins):
            version += 1
            _save_version(conn, plan_id, version, plan, rule_json, timestamp)
        conn.execute(
            "UPDATE monitoring_plans SET name = ?, task_id = ?, version = ?, updated_at = ? WHERE id = ?",
            (plan.name, plan.task_id, version, timestamp, plan_id),
        )
        return MonitoringPlan(
            **plan.model_dump(),
            id=plan_id,
            version=version,
            created_at=existing.created_at,
            updated_at=timestamp,
        )


def archive_plan(plan_id: int) -> bool:
    with monitoring_plan_write() as conn:
        return conn.execute(
            "UPDATE monitoring_plans SET archived_at = ? WHERE id = ? AND archived_at IS NULL",
            (_now(), plan_id),
        ).rowcount > 0


def list_versions(plan_id: int) -> list[MonitoringPlanVersion] | None:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn:
        rows = conn.execute(
            """
            SELECT plan_id, version, unknown_policy, rule_json, preferred_skins_json, created_at
            FROM monitoring_plan_versions WHERE plan_id = ? ORDER BY version DESC
            """,
            (plan_id,),
        ).fetchall()
        if not rows:
            return None
        return [MonitoringPlanVersion.model_validate(_rule_row_values(row)) for row in rows]


def save_match(
    conn: sqlite3.Connection,
    plan: MonitoringPlan,
    account: GameAccount,
    truth: Truth,
    result: MatchResult,
    reasons: list[RuleReason],
) -> MonitoringPlanMatch:
    evaluated_at = _now()
    reasons_json = json.dumps(
        [reason.model_dump(mode="json") for reason in reasons],
        ensure_ascii=False,
    )
    cursor = conn.execute(
        """
        INSERT INTO monitoring_plan_matches(
            plan_id, task_id, version, account_id, account_title, observation_id,
            result, truth, reasons_json, evaluated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            plan.id, plan.task_id, plan.version, account.id, account.title, account.observation_id,
            result, truth, reasons_json, evaluated_at,
        ),
    )
    assert cursor.lastrowid is not None
    return MonitoringPlanMatch(
        id=cursor.lastrowid,
        plan_id=plan.id,
        task_id=plan.task_id,
        version=plan.version,
        account_id=account.id,
        account_title=account.title,
        observation_id=account.observation_id,
        result=result,
        truth=truth,
        reasons=reasons,
        evaluated_at=evaluated_at,
    )


def list_matches(plan_id: int, offset: int, limit: int) -> MonitoringPlanMatches | None:
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN")
        if conn.execute("SELECT 1 FROM monitoring_plans WHERE id = ?", (plan_id,)).fetchone() is None:
            return None
        total = conn.execute(
            "SELECT COUNT(*) FROM monitoring_plan_matches WHERE plan_id = ?",
            (plan_id,),
        ).fetchone()[0]
        rows = conn.execute(
            """
            SELECT * FROM monitoring_plan_matches WHERE plan_id = ?
            ORDER BY id DESC LIMIT ? OFFSET ?
            """,
            (plan_id, limit, offset),
        )
        items = []
        for row in rows:
            payload = dict(row)
            payload["reasons"] = json.loads(payload.pop("reasons_json"))
            items.append(MonitoringPlanMatch.model_validate(payload))
        return MonitoringPlanMatches(items=items, total=total, limit=limit, offset=offset)
