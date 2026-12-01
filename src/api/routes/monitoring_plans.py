"""Management endpoints for account rules and reproducible evaluation results."""

from fastapi import APIRouter, HTTPException, Query, Response

from src.domain.models.account_rule import (
    RULE_FIELDS,
    CurrentCandidates,
    EvaluateMonitoringPlanInput,
    MonitoringPlan,
    MonitoringPlanInput,
    MonitoringPlanMatches,
    MonitoringPlanVersion,
    RuleFieldsResponse,
)
from src.infrastructure.persistence import monitoring_plan_repository as plans
from src.services.monitoring_plan_service import EvaluationTargetNotFound, evaluate_monitoring_plan, current_candidates


router = APIRouter(prefix="/api/monitoring-plans", tags=["monitoring-plans"])
PLAN_NOT_FOUND = "监控方案不存在。"


@router.get("/fields")
def get_rule_fields() -> RuleFieldsResponse:
    return RuleFieldsResponse(fields=list(RULE_FIELDS.values()))


@router.get("")
def list_monitoring_plans() -> list[MonitoringPlan]:
    return plans.list_plans()


@router.post("", status_code=201)
def create_monitoring_plan(plan: MonitoringPlanInput) -> MonitoringPlan:
    try:
        return plans.create_plan(plan)
    except plans.InvalidTaskAssignment as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/{plan_id}")
def get_monitoring_plan(plan_id: int) -> MonitoringPlan:
    plan = plans.get_plan(plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail=PLAN_NOT_FOUND)
    return plan


@router.put("/{plan_id}")
def update_monitoring_plan(plan_id: int, plan: MonitoringPlanInput) -> MonitoringPlan:
    try:
        saved = plans.update_plan(plan_id, plan)
    except plans.InvalidTaskAssignment as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if saved is None:
        raise HTTPException(status_code=404, detail=PLAN_NOT_FOUND)
    return saved


@router.delete("/{plan_id}", status_code=204)
def archive_monitoring_plan(plan_id: int) -> Response:
    if not plans.archive_plan(plan_id):
        raise HTTPException(status_code=404, detail=PLAN_NOT_FOUND)
    return Response(status_code=204)


@router.get("/{plan_id}/versions")
def list_monitoring_plan_versions(plan_id: int) -> list[MonitoringPlanVersion]:
    versions = plans.list_versions(plan_id)
    if versions is None:
        raise HTTPException(status_code=404, detail=PLAN_NOT_FOUND)
    return versions


@router.get("/{plan_id}/candidates")
def get_candidates(plan_id: int, offset: int = Query(0, ge=0), limit: int = Query(25, ge=1, le=100)) -> CurrentCandidates:
    try:
        return current_candidates(plan_id, offset, limit)
    except EvaluationTargetNotFound as exc:
        raise HTTPException(status_code=404, detail=PLAN_NOT_FOUND) from exc


@router.post("/{plan_id}/evaluate")
def evaluate_plan(plan_id: int, request: EvaluateMonitoringPlanInput) -> MonitoringPlanMatches:
    try:
        return evaluate_monitoring_plan(plan_id, request)
    except EvaluationTargetNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{plan_id}/matches")
def list_monitoring_plan_matches(
    plan_id: int,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
) -> MonitoringPlanMatches:
    matches = plans.list_matches(plan_id, offset, limit)
    if matches is None:
        raise HTTPException(status_code=404, detail=PLAN_NOT_FOUND)
    return matches
