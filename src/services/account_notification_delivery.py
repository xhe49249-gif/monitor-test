"""Dispatch persisted account alerts through Bark only."""

import asyncio
import logging

from src.infrastructure.external.notification_clients.bark_client import BarkClient
from src.infrastructure.persistence.account_notification_repository import (
    authorize_event_delivery,
    claim_next_event,
    finish_event,
    get_delivery_state,
    get_global_settings,
)
from src.services.notification_config_service import load_notification_settings
from src.services.notification_service import NotificationService


logger = logging.getLogger(__name__)


async def deliver_pending_account_notifications(limit: int = 20) -> int:
    """Attempt delivery for a bounded batch of pending events."""
    if (await asyncio.to_thread(get_delivery_state)).paused or not (await asyncio.to_thread(get_global_settings)).enabled:
        return 0
    bark_url = (await asyncio.to_thread(load_notification_settings)).bark_url
    if not bark_url:
        return 0
    service = NotificationService([BarkClient(bark_url, pcurl_to_mobile=False)])

    attempted = 0
    for _ in range(limit):
        event = await asyncio.to_thread(claim_next_event)
        if event is None:
            break
        if not await asyncio.to_thread(authorize_event_delivery, event.id, event.attempt_count):
            break
        results = await service.send_notification({
            "商品链接": event.url or "",
            "notification_title": event.title,
            "notification_body": event.body,
            "notification_group": "王者荣耀账号监控",
        }, "")
        result = results.get("bark", {})
        await asyncio.to_thread(
            finish_event,
            event.id,
            event.attempt_count,
            success=result.get("success") is True,
            message=str(result.get("message", "未收到 Bark 发送结果。")),
        )
        attempted += 1
    return attempted


async def run_account_notification_worker() -> None:
    """Continue draining account notifications across application runs."""
    while True:
        try:
            await deliver_pending_account_notifications()
        except Exception as exc:
            # Do not log an exception's URL, which can contain the device key.
            logger.warning("账号 Bark 通知处理失败 (%s)", type(exc).__name__)
        await asyncio.sleep(3)
