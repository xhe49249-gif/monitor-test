"""Send a single explicit test using the saved Bark address."""

import asyncio

import requests

from src.infrastructure.external.notification_clients.bark_client import (
    BarkClient,
    BarkInvalidResponse,
    BarkRejectedPush,
)
from src.infrastructure.persistence.bark_test_repository import BarkTestOutcome, BarkTestResult, record_bark_test
from src.services.notification_config_service import load_notification_settings


class BarkTestNotConfigured(ValueError):
    """No push address is available in the server configuration."""


async def send_bark_test() -> BarkTestResult:
    bark_url = (await asyncio.to_thread(load_notification_settings)).bark_url
    if not bark_url:
        raise BarkTestNotConfigured

    outcome: BarkTestOutcome
    http_status = None
    try:
        await BarkClient(bark_url, pcurl_to_mobile=False).send({
            "商品链接": "",
            "notification_title": "王者账号监控测试",
            "notification_body": "Bark 推送连接正常。\n测试通知，不代表真实商品推荐。",
            "notification_group": "王者账号监控测试",
        }, "", require_acknowledgement=True)
    except requests.Timeout:
        outcome = "timeout"
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else None
        if status is not None and 300 <= status <= 599:
            outcome, http_status = "http_error", status
        else:
            outcome = "failed"
    except requests.RequestException:
        outcome = "failed"
    except BarkRejectedPush:
        outcome = "rejected"
    except BarkInvalidResponse:
        outcome = "invalid_response"
    else:
        outcome = "accepted"
    return await asyncio.to_thread(record_bark_test, outcome=outcome, http_status=http_status)
