import json
from typing import Any

import requests
from fastapi import HTTPException
from sqlalchemy.orm import Session
from starlette.responses import Response

from app.enums import SystemConfigEnum
from app.models import Config
from app.utils.proxy import build_requests_proxies

DEFAULT_PAGE_AGENT_CONFIG = {
    "enabled": False,
    "base_url": "",
    "api_key": "",
    "model": "",
    "language": "zh-CN",
    "max_agent_rounds": 3,
}
MAX_AGENT_ROUNDS_MIN = 1
MAX_AGENT_ROUNDS_MAX = 10


def _int_in_range(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        normalized = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, normalized))


def normalize_page_agent_config(payload: Any) -> dict[str, Any]:
    payload = payload if isinstance(payload, dict) else {}
    return {
        "enabled": bool(payload.get("enabled", False)),
        "base_url": str(payload.get("base_url") or "").strip(),
        "api_key": str(payload.get("api_key") or "").strip(),
        "model": str(payload.get("model") or "").strip(),
        "language": str(payload.get("language") or "").strip() or "zh-CN",
        "max_agent_rounds": _int_in_range(
            payload.get("max_agent_rounds"),
            DEFAULT_PAGE_AGENT_CONFIG["max_agent_rounds"],
            MAX_AGENT_ROUNDS_MIN,
            MAX_AGENT_ROUNDS_MAX,
        ),
    }


def load_page_agent_config(db: Session) -> dict[str, Any]:
    config = db.query(Config).filter(Config.key == SystemConfigEnum.PAGE_AGENT_CONFIG.value).first()
    if not config or not config.content:
        return dict(DEFAULT_PAGE_AGENT_CONFIG)
    try:
        payload = json.loads(str(config.content))
    except Exception:
        return dict(DEFAULT_PAGE_AGENT_CONFIG)
    normalized = normalize_page_agent_config(payload)
    return {**DEFAULT_PAGE_AGENT_CONFIG, **normalized}


def get_page_agent_public_config(db: Session) -> dict[str, Any]:
    config = load_page_agent_config(db)
    enabled = bool(
        config.get("enabled")
        and config.get("base_url")
        and config.get("api_key")
        and config.get("model")
    )
    return {
        "enabled": enabled,
        "model": config.get("model"),
        "language": config.get("language") or "zh-CN",
    }


def proxy_chat_completion(payload: dict[str, Any], db: Session) -> Response:
    config = load_page_agent_config(db)
    if not (
        config.get("enabled")
        and config.get("base_url")
        and config.get("api_key")
        and config.get("model")
    ):
        raise HTTPException(status_code=503, detail="Page Agent is not configured")

    try:
        response = requests.post(
            f"{str(config['base_url']).rstrip('/')}/chat/completions",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {config['api_key']}",
            },
            json=payload,
            proxies=build_requests_proxies(),
            timeout=120,
        )
    except requests.RequestException as exc:
        raise HTTPException(status_code=502, detail=f"Page Agent upstream request failed: {exc}") from exc

    return Response(
        content=response.content,
        status_code=response.status_code,
        media_type=response.headers.get("content-type", "application/json"),
    )
