import json
import re
from typing import Any

from sqlalchemy.orm import Session

from app.enums import PusherEnum, SystemConfigEnum
from app.models import Config

DEFAULT_WECOM_BOT_CONFIG = {
    'enabled': False,
    'allowed_user_ids': [],
    'system_prompt': '',
}


def normalize_allowed_user_ids(values: Any) -> list[str]:
    if values in [None, '']:
        return []

    if isinstance(values, str):
        candidates = re.split(r'[\s,;，；、]+', values)
    elif isinstance(values, (list, tuple, set)):
        candidates = list(values)
    else:
        candidates = [values]

    normalized_values: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        normalized = str(candidate or '').strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        normalized_values.append(normalized)
    return normalized_values


def normalize_wecom_bot_config(payload: Any) -> dict[str, Any]:
    payload = payload if isinstance(payload, dict) else {}
    return {
        'enabled': bool(payload.get('enabled', False)),
        'allowed_user_ids': normalize_allowed_user_ids(payload.get('allowed_user_ids')),
        'system_prompt': str(payload.get('system_prompt') or '').strip(),
    }


def get_wecom_bot_config(db: Session) -> dict[str, Any]:
    config = db.query(Config).filter(Config.key == SystemConfigEnum.WECOM_BOT_CONFIG.value).first()
    if not config or not config.content:
        return dict(DEFAULT_WECOM_BOT_CONFIG)
    try:
        payload = json.loads(str(config.content))
    except Exception:
        return dict(DEFAULT_WECOM_BOT_CONFIG)
    normalized = normalize_wecom_bot_config(payload)
    return {**DEFAULT_WECOM_BOT_CONFIG, **normalized}


def get_wechat_notification_config(db: Session) -> dict[str, Any]:
    config = db.query(Config).filter(Config.key == PusherEnum.WECHAT.value).first()
    if not config or not config.content:
        return {}
    try:
        payload = json.loads(str(config.content))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}
