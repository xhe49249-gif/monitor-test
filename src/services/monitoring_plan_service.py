"""Evaluate a specific saved rule version against saved account observations."""

from src.domain.models.account_rule import EvaluateMonitoringPlanInput, MonitoringPlanMatches
from src.infrastructure.persistence.game_account_repository import count_accounts, get_account, iter_accounts
from src.infrastructure.persistence.monitoring_plan_repository import get_plan, monitoring_plan_write, save_match
from src.services.account_rule_engine import evaluate_account_rule


class EvaluationTargetNotFound(LookupError):
    """The requested plan or account is absent or archived."""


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
            truth, result, reasons = evaluate_account_rule(plan.rule, account, plan.unknown_policy)
            items.append(save_match(conn, plan, account, truth, result, reasons))
        return MonitoringPlanMatches(items=items, total=total, limit=request.limit, offset=offset)
