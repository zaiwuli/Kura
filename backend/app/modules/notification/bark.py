from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import requests

from app.enums import PusherEnum
from app.modules.notification.base import BaseSender
from app.utils.log import logger
from app.utils.proxy import build_requests_proxies

DEFAULT_SERVER_URL = "https://api.day.app"
DEFAULT_GROUP = "Kura"
VALID_LEVELS = ("active", "timeSensitive", "passive")


def parse_bark_server_and_key(server_url: str | None, device_key: str | None) -> tuple[str, str]:
    """解析 Bark 服务地址与 Device Key，兼容用户直接粘贴完整推送 URL。"""
    raw_server = str(server_url or "").strip().rstrip("/")
    raw_key = str(device_key or "").strip()

    # 兼容用户直接把完整 URL 贴入 device_key
    if raw_key.startswith(("http://", "https://")):
        parsed = urlparse(raw_key)
        parts = [p for p in parsed.path.split("/") if p]
        if parts and parts[-1].lower() == "push":
            parts = parts[:-1]
        if parts:
            extracted_key = parts[-1]
            prefix = "/".join(parts[:-1])
            base = f"{parsed.scheme}://{parsed.netloc}" + (f"/{prefix}" if prefix else "")
            return base.rstrip("/"), extracted_key
        return f"{parsed.scheme}://{parsed.netloc}".rstrip("/"), ""

    # 兼容用户把 https://api.day.app/YOUR_KEY 贴入 server_url
    if raw_server.startswith(("http://", "https://")):
        parsed = urlparse(raw_server)
        parts = [p for p in parsed.path.split("/") if p]
        if parts and parts[-1].lower() == "push":
            parts = parts[:-1]
        if parts and not raw_key:
            extracted_key = parts[-1]
            prefix = "/".join(parts[:-1])
            base = f"{parsed.scheme}://{parsed.netloc}" + (f"/{prefix}" if prefix else "")
            return base.rstrip("/"), extracted_key
        return raw_server, raw_key

    base = raw_server or DEFAULT_SERVER_URL
    return base.rstrip("/"), raw_key


class BarkNotifier(BaseSender):
    conf: dict
    name = PusherEnum.BARK.value

    def __init__(self, conf: dict):
        self.conf = conf or {}

    def _build_request_url(self, server_url: str) -> str:
        return f"{server_url.rstrip('/')}/push"

    def _build_payload(
        self,
        device_key: str,
        message: str | None,
        image_url: str | None = None,
        title: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        body = str(message or "").strip()
        if image_url and image_url not in body:
            body = f"{body}\n图片: {image_url}" if body else f"图片: {image_url}"

        payload: dict[str, Any] = {
            "device_key": device_key,
            "title": str(title or kwargs.get("title") or "Kura 通知").strip() or "Kura 通知",
            "body": body,
        }

        group = str(self.conf.get("group") or DEFAULT_GROUP).strip()
        if group:
            payload["group"] = group

        sound = str(self.conf.get("sound") or "").strip()
        if sound:
            payload["sound"] = sound

        icon = str(self.conf.get("icon") or image_url or "").strip()
        if icon:
            payload["icon"] = icon

        level = str(self.conf.get("level") or "").strip()
        if level in VALID_LEVELS:
            payload["level"] = level

        if self.conf.get("is_archive"):
            payload["isArchive"] = 1

        link_url = str(kwargs.get("url") or "").strip()
        if link_url:
            payload["url"] = link_url

        return payload

    def send(self, message: str | None = None, image_url: str | None = None, title: str | None = None, **kwargs: Any):
        if self.conf.get("enable") is False:
            return
        if not message and not image_url:
            return

        server_url, device_key = parse_bark_server_and_key(
            self.conf.get("server_url"),
            self.conf.get("device_key"),
        )
        if not device_key:
            logger.warning("Bark 推送已跳过，未配置有效的 device_key")
            return

        url = self._build_request_url(server_url)
        payload = self._build_payload(
            device_key=device_key,
            message=message,
            image_url=image_url,
            title=title,
            **kwargs,
        )
        try:
            response = requests.post(
                url,
                json=payload,
                proxies=build_requests_proxies(),
                timeout=15,
            )
            if response is None or response.status_code >= 400:
                logger.error(
                    f"Bark 推送失败 | url={url}, status={getattr(response, 'status_code', None)}, "
                    f"body={getattr(response, 'text', '')[:200]}"
                )
        except Exception:
            logger.exception(f"Bark 推送请求异常 | url={url}")
