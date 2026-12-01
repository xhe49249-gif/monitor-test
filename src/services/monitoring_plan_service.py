"""Evaluate a specific saved rule version against saved account observations."""

import json

from src.domain.models.account_rule import CurrentCandidate, CurrentCandidates, EvaluateMonitoringPlanInput, MonitoringPlanMatches
from src.domain.models.game_account import GameAccount, MANAGED_ACCOUNT_PLATFORMS
from src.infrastructure.persistence.sqlite_bootstrap import bootstrap_sqlite_storage
from src.infrastructure.persistence.sqlite_connection import sqlite_connection
from src.infrastructure.persistence.game_account_repository import count_accounts, get_account, iter_accounts
from src.infrastructure.persistence.monitoring_plan_repository import get_plan, monitoring_plan_write, save_match
from src.services.account_rule_engine import evaluate_plan_account


class EvaluationTargetNotFound(LookupError):
    """The requested plan or account is absent or archived."""


def current_candidates(plan_id: int, offset: int, limit: int) -> CurrentCandidates:
    """Filter latest observations across the inventory before paginating. This read never queues alerts."""
    bootstrap_sqlite_storage()
    with sqlite_connection() as conn, conn:
        conn.execute("BEGIN")
        plan = get_plan(plan_id, conn=conn)
        if plan is None:
            raise EvaluationTargetNotFound("监控方案不存在。")
        rows = conn.execute("""
            SELECT a.id, a.title, o.id AS observation_id, i.input_method, m.result, m.reasons_json,
                   CASE WHEN m.id IS NULL THEN o.payload_json END AS payload,
                   json_extract(o.payload_json, '$.url') AS url, json_extract(o.payload_json, '$.price') AS price
            FROM game_accounts a
            JOIN game_account_observations o ON o.id = (SELECT MAX(id) FROM game_account_observations WHERE account_id=a.id)
            JOIN game_account_inputs i ON i.id = o.input_id
            LEFT JOIN monitoring_plan_matches m ON m.id = (
                SELECT id FROM monitoring_plan_matches WHERE plan_id=? AND version=?
                AND account_id=a.id AND observation_id=o.id ORDER BY id DESC LIMIT 1)
            WHERE a.archived_at IS NULL AND a.platform IN (?, ?) AND (m.id IS NULL OR m.result='match')
            ORDER BY a.id DESC
        """, (plan.id, plan.version, *MANAGED_ACCOUNT_PLATFORMS))
        items = []
        total = 0
        for row in rows:
            if row["result"] is None:
                account = GameAccount(**json.loads(row["payload"]), id=row["id"], observation_id=row["observation_id"],
                                      input_method=row["input_method"])
                _, result, reasons = evaluate_plan_account(plan, account)
                if result != "match":
                    continue
                preferences = [r.message for r in reasons if r.field == "preferred_skins"]
            elif offset <= total < offset + limit:
                preferences = [r["message"] for r in json.loads(row["reasons_json"]) if r["field"] == "preferred_skins"]
            if offset <= total < offset + limit:
                items.append(CurrentCandidate(account_id=row["id"], title=row["title"], price=row["price"],
                                              url=row["url"], preferences=preferences))
            total += 1
    return CurrentCandidates(items=items, total=total, limit=limit, offset=offset)


def evaluate_monitoring_plan(plan_id: int, request: EvaluateMonitoringPlanInput) -> MonitoringPlanMatches:
    with monitoring_plan_write() as conn:
        plan = get_plan(plan_id, conn=conn)
        if plan is None:
            raise EvaluationTargetNotFound("监控方案不存在。")

        if request.account_id is not None:
            account = get_account(request.account_id, conn=conn)
            if account is None:
                raise EvaluationTargetNotFound("账号商品不存在。")
            accounts = (account,)
            total = 1
            offset = 0
        else:
            offset = request.offset
            total = count_accounts(conn=conn)
            accounts = iter_accounts(conn=conn, offset=offset, limit=request.limit)

        items = []
        for account in accounts:
            truth, result, reasons = evaluate_plan_account(plan, account)
            items.append(save_match(conn, plan, account, truth, result, reasons))
        return MonitoringPlanMatches(items=items, total=total, limit=request.limit, offset=offset)
