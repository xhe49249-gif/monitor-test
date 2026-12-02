"""
Bark 通知客户端
"""
import asyncio
import logging
from contextvars import ContextVar
from functools import partial
from typing import Dict

import requests

from .base import NotificationClient


_sending_bark_request = ContextVar("sending_bark_request", default=False)
# urllib3's debug access log includes the path, which can contain the Bark device key.
logging.getLogger("urllib3.connectionpool").addFilter(lambda _: not _sending_bark_request.get())


class BarkRejectedPush(RuntimeError):
    """Bark returned a protocol response that rejected the push."""


class BarkInvalidResponse(RuntimeError):
    """The endpoint did not return a Bark acknowledgement."""


def _post_bark(url: str, payload: dict, *, allow_redirects: bool) -> requests.Response:
    context = _sending_bark_request.set(True)
    try:
        return requests.post(
            url,
            json=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
            timeout=10,
            allow_redirects=allow_redirects,
        )
    finally:
        _sending_bark_request.reset(context)


class BarkClient(NotificationClient):
    """Bark 通知客户端"""

    channel_key = "bark"
    display_name = "Bark"

    def __init__(self, bark_url: str = None, pcurl_to_mobile: bool = True):
        super().__init__(enabled=bool(bark_url), pcurl_to_mobile=pcurl_to_mobile)
        self.bark_url = bark_url

    async def send(self, product_data: Dict, reason: str, *, require_acknowledgement: bool = False) -> None:
        """发送 Bark 通知"""
        if not self.is_enabled():
            raise RuntimeError("Bark 未启用")

        message = self._build_message(product_data, reason)
        bark_payload = {
            "title": product_data.get("notification_title", message.notification_title),
            "body": product_data.get("notification_body", message.content),
            "level": "timeSensitive",
        }
        if "notification_group" in product_data:
            bark_payload["group"] = product_data["notification_group"]
        link = message.mobile_link or message.desktop_link
        if link and link != "#":
            bark_payload["url"] = link

        if message.image_url:
            bark_payload["icon"] = message.image_url

        loop = asyncio.get_running_loop()
        response = await loop.run_in_executor(
            None, partial(_post_bark, self.bark_url, bark_payload, allow_redirects=not require_acknowledgement),
        )
        response.raise_for_status()
        if require_acknowledgement:
            if not 200 <= response.status_code < 300:
                raise requests.HTTPError("Bark push endpoint did not return HTTP 2xx", response=response)
            try:
                reply = response.json()
            except ValueError:
                raise BarkInvalidResponse from None
            code = reply.get("code") if isinstance(reply, dict) else None
            if type(code) is not int:
                raise BarkInvalidResponse
            if code != 200:
                raise BarkRejectedPush
