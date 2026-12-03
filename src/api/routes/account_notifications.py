"""Settings and delivery history for account-plan Bark notifications."""

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from src.domain.models.account_notification import (
    AccountNotificationAttempt,
    AccountNotificationDeliveryState,
    AccountNotificationEvent,
    AccountNotificationGlobalSettings,
    AccountPlanNotificationSettings,
)
from src.infrastructure.persistence import account_notification_repository as notifications
from src.infrastructure.persistence.monitoring_plan_repository import get_plan


router = APIRouter(prefix="/api/account-notifications", tags=["account-notifications"])
PLAN_NOT_FOUND = "监控方案不存在。"


class AccountNotificationEventPage(BaseModel):
    items: list[AccountNotificationEvent]
    total: int


@router.get("/settings")
def get_notification_settings() -> AccountNotificationGlobalSettings:
    return notifications.get_global_settings()


@router.put("/settings")
def update_notification_settings(settings: AccountNotificationGlobalSettings) -> AccountNotificationGlobalSettings:
    return notifications.set_global_settings(settings)


@router.get("/delivery")
def get_notification_delivery() -> AccountNotificationDeliveryState:
    return notifications.get_delivery_state()


@router.post("/delivery/pause")
def pause_notification_delivery() -> AccountNotificationDeliveryState:
    return notifications.set_delivery_paused(True)


@router.post("/delivery/resume")
def resume_notification_delivery() -> AccountNotificationDeliveryState:
    return notifications.set_delivery_paused(False)


@router.get("/plans/{plan_id}")
def get_plan_notification_settings(plan_id: int) -> AccountPlanNotificationSettings:
    if get_plan(plan_id) is None:
        raise HTTPException(status_code=404, detail=PLAN_NOT_FOUND)
    return notifications.get_plan_settings(plan_id)


@router.put("/plans/{plan_id}")
def update_plan_notification_settings(
    plan_id: int, settings: AccountPlanNotificationSettings,
) -> AccountPlanNotificationSettings:
    updated = notifications.set_plan_settings(plan_id, settings)
    if updated is None:
        raise HTTPException(status_code=404, detail=PLAN_NOT_FOUND)
    return updated


@router.get("/events")
def list_notification_events(
    offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
) -> AccountNotificationEventPage:
    items, total = notifications.list_events(offset, limit)
    return AccountNotificationEventPage(items=items, total=total)


@router.get("/events/{event_id}/attempts")
def list_notification_attempts(event_id: int) -> list[AccountNotificationAttempt]:
    attempts = notifications.list_attempts(event_id)
    if attempts is None:
        raise HTTPException(status_code=404, detail="通知事件不存在。")
    return attempts


@router.post("/events/{event_id}/retry")
def retry_notification_event(event_id: int) -> AccountNotificationEvent:
    try:
        event = notifications.retry_event(event_id)
    except notifications.AccountNotificationNotRetryable as exc:
        raise HTTPException(status_code=409, detail="只有发送失败的通知可以重试。") from exc
    if event is None:
        raise HTTPException(status_code=404, detail="通知事件不存在。")
    return event
