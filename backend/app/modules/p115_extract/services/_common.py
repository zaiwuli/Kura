"""115 云解压服务层公共工具。

收口各服务模块中行为完全相同的重复实现，避免多处维护漂移：
配置读写、密码簿、幂等操作日志、推送通知、密钥解密与时间/整型归一化。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.core.secret_box import decrypt_secret, is_encrypted_secret
from app.models.config import Config
from app.models.p115_operation_journal import P115OperationJournal
from app.modules.notification.manager import pushManager
from app.utils.log import logger

SETTINGS_CONFIG_KEY = "P115Extract.settings"
PASSWORDS_CONFIG_KEY = "P115Extract.passwords"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    """将时间归一化为带 UTC 时区的时刻（无时区视为 UTC，有时区则换算为 UTC）。"""
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def clamp_int(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        val = int(value)
    except Exception:
        val = default
    return max(minimum, min(maximum, val))


def read_config_json(session: Session, key: str, default: Any = None) -> Any:
    row = session.query(Config).filter(Config.key == key).first()
    if not row or not row.content:
        return default
    try:
        return json.loads(str(row.content))
    except Exception:
        return default


def write_config_json(session: Session, key: str, value: Any) -> None:
    serialized = json.dumps(value, ensure_ascii=False)
    row = session.query(Config).filter(Config.key == key).first()
    if row is None:
        session.add(Config(key=key, content=serialized))
    else:
        row.content = serialized


def record_journal(
    session: Session,
    *,
    task_id: int,
    op_key: str,
    op_type: str,
    state: str,
    remote_ref: str = "",
    payload: Optional[dict[str, Any]] = None,
) -> P115OperationJournal:
    existing = session.query(P115OperationJournal).filter(P115OperationJournal.op_key == op_key).first()
    if existing:
        existing.state = state
        if remote_ref:
            existing.remote_ref = remote_ref
        if payload is not None:
            existing.payload_json = json.dumps(payload, ensure_ascii=False)
        return existing
    entry = P115OperationJournal(
        task_id=task_id,
        op_key=op_key,
        op_type=op_type,
        state=state,
        remote_ref=remote_ref,
        payload_json=json.dumps(payload or {}, ensure_ascii=False),
    )
    session.add(entry)
    return entry


def load_passwords(session: Session) -> list[str]:
    raw = read_config_json(session, PASSWORDS_CONFIG_KEY, default={})
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, dict):
        items = raw.get("items") or []
    else:
        items = []
    result: list[str] = []
    for item in items:
        text = str(item or "").strip()
        if not text:
            continue
        if is_encrypted_secret(text):
            try:
                text = decrypt_secret(text)
            except Exception:
                continue
        if text:
            result.append(text)
    return result


def readable_size(size: int | None) -> str:
    value = max(0, int(size or 0))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.2f} {unit}" if unit != "B" else f"{value} B"
        value /= 1024


def notify(title: str, message: str, *, event: str = "circuit_open", task=None,
           error_code: str = "", error_message: str = "", archive_action: str = "") -> None:
    labels = {"completed": "解压完成", "failed": "解压失败", "need_password": "需要密码", "circuit_open": "风控暂停"}
    get = task.get if isinstance(task, dict) else lambda key, default=None: getattr(task, key, default)
    payload = {
        "extract_event": event, "extract_status_label": labels.get(event, event), "extract_title": title,
        "extract_file_name": str(get("file_name", "") or ""), "extract_output_path": str(get("output_path", "") or ""),
        "extract_size": readable_size(get("size_bytes", 0)),
        "extract_error_code": error_code or str(get("error_code", "") or ""),
        "extract_error_message": error_message or str(get("error_message", "") or ""),
        "extract_archive_action": archive_action, "message": message,
    }
    try:
        pushManager.send_event("p115_extract", payload)
    except Exception as exc:
        logger.warning(f"115 云解压通知发送失败 | title={title}, error={exc}")


def safe_decrypt(token: str) -> str:
    if not token:
        return ""
    if not is_encrypted_secret(token):
        return str(token)
    try:
        return decrypt_secret(token)
    except Exception:
        return ""
