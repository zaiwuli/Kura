"""115 云解压融合 API 服务层。

严格区分：
- 系统级：`Storage.p115`（Cookie 密文、风控预算、熔断状态、受管来源目录池、默认输出/归档/失败/本地临时目录）
- 解压插件级：`P115Extract.settings`（勾选启用的系统来源目录、单目录输出覆写、日期子目录、失败/原包策略）与 `P115Extract.passwords`（加密存储、返回明文胶囊）
"""

from __future__ import annotations

import json
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.core.secret_box import encrypt_secret
from app.enums import StorageEnum
from app.models.p115_extract_task import P115ExtractTask
from app.models.p115_operation_journal import P115OperationJournal
from app.modules.p115_extract.adapter.client import P115RemoteError
from app.modules.p115_extract.adapter.gateway import P115Priority, p115Gateway
from app.modules.p115_extract.adapter.governor import (
    DEFAULT_DAILY_BUDGET,
    DEFAULT_HOURLY_BUDGET,
    P115BudgetExceededError,
    P115CircuitOpenError,
)
from app.modules.p115_extract.services._common import (
    load_passwords,
    read_config_json,
    safe_decrypt,
    write_config_json,
)
from app.modules.p115_extract.services.archive_service import (
    PASSWORDS_CONFIG_KEY,
    SETTINGS_CONFIG_KEY,
    p115ArchiveService,
)
from app.modules.p115_extract.services.extract_poller import wake_extract_poller
from app.modules.p115_extract.services.scan_policy import clamp_scan_depth, normalize_scan_dir
from app.schemas.response import error, success
from app.utils.log import logger


def _default_dir(path: str = "/") -> dict[str, str]:
    return {"cid": "0", "name": "", "path": path}


def _default_storage_config() -> dict[str, Any]:
    return {
        "cookie_encrypted": "",
        "hourly_budget": DEFAULT_HOURLY_BUDGET,
        "daily_budget": DEFAULT_DAILY_BUDGET,
        "mount_mapping": {"cd2_root": "/115open", "p115_cid": "0", "p115_path": "/"},
        "default_archive_dir": _default_dir("/"),
        "default_failed_dir": _default_dir("/"),
    }


def _default_settings_config() -> dict[str, Any]:
    return {
        "manual_link_auto_extract": True,
        "source_cleanup_policy": "archive_move",
        "delay_delete_days": 7,
        "failure_policy": "mark_only",
        "flatten_single_dir": True,
        "scan_dir": {"cid": "", "name": "", "path": ""},
        "scan_max_depth": 3,
        # Phase 3 自动化收口配置
    }


def _read_json(db: Session, key: str, default: Any) -> Any:
    return read_config_json(db, key, default=default)


def _write_json(db: Session, key: str, value: Any) -> None:
    write_config_json(db, key, value)


def _mask_cookie(plain_cookie: str) -> str:
    text = str(plain_cookie or "").strip()
    if not text:
        return ""
    if len(text) <= 10:
        return "****"
    return f"{text[:4]}****{text[-4:]}"


def _safe_decrypt(token: str) -> str:
    return safe_decrypt(token)


def _normalize_dir_obj(raw: Any, fallback_path: str = "/") -> dict[str, str]:
    if not isinstance(raw, dict):
        return _default_dir(fallback_path)
    return {
        "cid": str(raw.get("cid") or "0").strip() or "0",
        "name": str(raw.get("name") or "").strip(),
        "path": str(raw.get("path") or fallback_path).strip() or fallback_path,
    }


def _normalize_mount_mapping(raw: Any) -> dict[str, str]:
    raw = raw if isinstance(raw, dict) else {}
    return {
        "cd2_root": str(raw.get("cd2_root") or "/115open").strip() or "/115open",
        "p115_cid": str(raw.get("p115_cid") or "0").strip() or "0",
        "p115_path": str(raw.get("p115_path") or "/").strip() or "/",
    }


def _load_task_extras(db: Session, task_ids: list[int]) -> dict[int, dict[str, Any]]:
    """从操作日志提取任务的 `route_reason` 与 `name_mapping`（零 Schema 破坏）。"""
    if not task_ids:
        return {}
    rows = (
        db.query(P115OperationJournal)
        .filter(
            P115OperationJournal.task_id.in_(task_ids),
            P115OperationJournal.op_type == "route_decision",
        )
        .order_by(P115OperationJournal.id.asc())
        .all()
    )
    extras: dict[int, dict[str, Any]] = {}
    for row in rows:
        info = extras.setdefault(row.task_id, {"route_reason": "", "name_mapping": {}})
        try:
            payload = json.loads(row.payload_json or "{}")
        except Exception:
            payload = {}
        if row.op_type == "route_decision" and isinstance(payload, dict):
            if payload.get("reason"):
                info["route_reason"] = str(payload["reason"])
    return extras


def _serialize_task(task: P115ExtractTask, extras: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    extra = extras or {}
    return {
        "id": task.id,
        "identity": task.identity,
        "source_type": task.source_type,
        "status": task.status,
        "file_name": task.file_name,
        "fid": task.fid,
        "cid": task.cid,
        "pickcode": task.pickcode,
        "size_bytes": int(task.size_bytes or 0),
        "sha1": task.sha1,
        "route_decision": task.route_decision,
        "route_reason": str(extra.get("route_reason") or ""),
        "name_mapping": extra.get("name_mapping") or {},
        "is_encrypted": bool(task.is_encrypted),
        "non_utf8": bool(task.non_utf8),
        "password_attempts": int(task.password_attempts or 0),
        "cloud_retries": int(task.cloud_retries or 0),
        "output_cid": task.output_cid,
        "output_path": task.output_path,
        "error_code": task.error_code,
        "error_message": task.error_message,
        "next_poll_at": task.next_poll_at.isoformat() if task.next_poll_at else None,
        "create_time": task.create_time.isoformat() if task.create_time else None,
        "update_time": task.update_time.isoformat() if task.update_time else None,
    }


def get_storage(db: Session):
    raw = _read_json(db, StorageEnum.P115.value, default={})
    cfg = _default_storage_config()
    if isinstance(raw, dict):
        cfg.update({key: value for key, value in raw.items() if key in cfg})
    plain_cookie = _safe_decrypt(str(cfg.get("cookie_encrypted") or ""))
    gov = p115Gateway.status()
    return success(
        {
            "has_cookie": bool(cfg.get("cookie_encrypted")),
            "cookie_preview": _mask_cookie(plain_cookie),
            "hourly_budget": int(cfg.get("hourly_budget") or DEFAULT_HOURLY_BUDGET),
            "daily_budget": int(cfg.get("daily_budget") or DEFAULT_DAILY_BUDGET),
            "mount_mapping": _normalize_mount_mapping(cfg.get("mount_mapping")),
            "default_archive_dir": _normalize_dir_obj(cfg.get("default_archive_dir")),
            "default_failed_dir": _normalize_dir_obj(cfg.get("default_failed_dir")),
            "governor": gov,
        }
    )


def save_storage(payload: dict[str, Any], db: Session):
    raw = _read_json(db, StorageEnum.P115.value, default={})
    cfg = _default_storage_config()
    if isinstance(raw, dict):
        cfg.update({key: value for key, value in raw.items() if key in cfg})

    # Cookie 留空不覆盖已有密文
    new_cookie = payload.get("cookie")
    if isinstance(new_cookie, str) and new_cookie.strip():
        cfg["cookie_encrypted"] = encrypt_secret(new_cookie.strip())

    if payload.get("hourly_budget") is not None:
        cfg["hourly_budget"] = max(10, int(payload["hourly_budget"]))
    if payload.get("daily_budget") is not None:
        cfg["daily_budget"] = max(50, int(payload["daily_budget"]))
    if "mount_mapping" in payload:
        cfg["mount_mapping"] = _normalize_mount_mapping(payload.get("mount_mapping"))
    if "default_archive_dir" in payload:
        cfg["default_archive_dir"] = _normalize_dir_obj(payload.get("default_archive_dir"))
    if "default_failed_dir" in payload:
        cfg["default_failed_dir"] = _normalize_dir_obj(payload.get("default_failed_dir"))

    _write_json(db, StorageEnum.P115.value, cfg)
    db.commit()
    p115Gateway.reload(cfg)
    return get_storage(db)


def test_storage():
    try:
        res = p115Gateway.execute(P115Priority.P0Interactive, lambda client: client.check_auth())
        return success(res, message="115 登录态验证通过")
    except (P115CircuitOpenError, P115BudgetExceededError, P115RemoteError) as exc:
        return error(str(exc))


def reset_circuit():
    result = p115Gateway.reset_circuit()
    wake_extract_poller()
    return success(result, message="熔断状态已解除")


def list_folders(cid: str = "0"):
    try:
        res = p115Gateway.execute(
            P115Priority.P0Interactive,
            lambda client: client.list_folders(cid),
        )
        return success(res)
    except (P115CircuitOpenError, P115BudgetExceededError, P115RemoteError) as exc:
        return error(str(exc))


def _public_settings_view(cfg: dict[str, Any]) -> dict[str, Any]:
    keys = ("manual_link_auto_extract", "source_cleanup_policy", "delay_delete_days", "failure_policy", "flatten_single_dir")
    return {
        **{key: cfg.get(key) for key in keys},
        "scan_dir": normalize_scan_dir(cfg.get("scan_dir")),
        "scan_max_depth": clamp_scan_depth(cfg.get("scan_max_depth", 3)),
    }


def get_settings(db: Session):
    raw = _read_json(db, SETTINGS_CONFIG_KEY, default={})
    cfg = _default_settings_config()
    if isinstance(raw, dict):
        cfg.update({key: value for key, value in raw.items() if key in cfg})
    return success(_public_settings_view(cfg))


def save_settings(payload: dict[str, Any], db: Session):
    raw = _read_json(db, SETTINGS_CONFIG_KEY, default={})
    cfg = _default_settings_config()
    if isinstance(raw, dict):
        cfg.update({key: value for key, value in raw.items() if key in cfg})
    if payload.get("failure_policy") in ("mark_only", "move_to_failed"):
        cfg["failure_policy"] = payload["failure_policy"]
    if "manual_link_auto_extract" in payload:
        cfg["manual_link_auto_extract"] = bool(payload["manual_link_auto_extract"])
    if payload.get("source_cleanup_policy") in ("archive_move", "delay_delete", "keep"):
        cfg["source_cleanup_policy"] = payload["source_cleanup_policy"]
    if payload.get("delay_delete_days") is not None:
        cfg["delay_delete_days"] = max(0, min(3650, int(payload["delay_delete_days"])) )
    if "flatten_single_dir" in payload:
        cfg["flatten_single_dir"] = bool(payload["flatten_single_dir"])
    if "scan_dir" in payload:
        cfg["scan_dir"] = normalize_scan_dir(payload["scan_dir"])
    if payload.get("scan_max_depth") is not None:
        cfg["scan_max_depth"] = clamp_scan_depth(payload["scan_max_depth"])

    _write_json(db, SETTINGS_CONFIG_KEY, cfg)
    db.commit()
    return success(_public_settings_view(cfg))


def _read_password_items(db: Session) -> list[str]:
    return load_passwords(db)


def _write_password_items(db: Session, items: list[str]) -> None:
    encrypted = [encrypt_secret(x) for x in items if x]
    _write_json(db, PASSWORDS_CONFIG_KEY, {"items": encrypted})
    db.commit()


def list_passwords(db: Session):
    return success(_read_password_items(db))


def add_password(password: str, db: Session):
    text = str(password or "").strip()
    if not text:
        return error("密码不能为空")
    items = _read_password_items(db)
    if text not in items:
        items.append(text)
        _write_password_items(db, items)
    return success(items, message="已添加解压密码")


def delete_password(idx: int, db: Session):
    items = _read_password_items(db)
    if idx < 0 or idx >= len(items):
        return error("密码索引不存在")
    items.pop(idx)
    _write_password_items(db, items)
    return success(items, message="已删除解压密码")


def list_tasks(
    db: Session,
    *,
    status: Optional[str] = None,
    page: int = 1,
    page_size: int = 50,
):
    query = db.query(P115ExtractTask)
    if status in ("active", "running"):
        query = query.filter(P115ExtractTask.status.notin_(("completed", "failed", "cancelled")))
    elif status and status != "all":
        query = query.filter(P115ExtractTask.status == status)
    total = query.count()
    items = (
        query.order_by(P115ExtractTask.id.desc())
        .offset(max(0, (page - 1) * page_size))
        .limit(max(1, min(200, page_size)))
        .all()
    )
    extras_map = _load_task_extras(db, [t.id for t in items])
    return success({"items": [_serialize_task(t, extras_map.get(t.id)) for t in items], "total": total})


def get_task(task_id: int, db: Session):
    task = db.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
    if task is None:
        return error("任务不存在")
    extras_map = _load_task_extras(db, [task.id])
    return success(_serialize_task(task, extras_map.get(task.id)))


def retry_task(task_id: int, password: Optional[str] = None):
    res = p115ArchiveService.retry_task(task_id, password=password)
    if not res.get("ok"):
        logger.warning(f"115 云解压任务重试失败 | task_id={task_id}, message={res.get('message')}")
        return error(res.get("message") or "重试失败")
    logger.info(f"115 云解压任务已手动重试 | task_id={task_id}, with_password={bool(str(password or '').strip())}")
    wake_extract_poller()
    return success(res, message="已重新加入云解压队列")


def cancel_task(task_id: int):
    res = p115ArchiveService.cancel_task(task_id)
    if not res.get("ok"):
        logger.warning(f"115 云解压任务取消失败 | task_id={task_id}, message={res.get('message')}")
        return error(res.get("message") or "取消失败")
    logger.info(f"115 云解压任务已手动取消 | task_id={task_id}")
    return success(res, message="任务已取消")


def delete_task(task_id: int, ignore: bool = True):
    res = p115ArchiveService.delete_task(task_id, ignore=ignore)
    if not res.get("deleted"):
        return error("任务不存在")
    logger.info(f"115 云解压任务已手动删除 | task_id={task_id}, ignore={bool(ignore)}")
    return success(res, message="任务已删除并写入忽略表" if ignore else "任务已删除")


def scan_sources(payload: Optional[dict[str, Any]] = None):
    payload = payload or {}
    logger.info(
        f"手动触发 115 云解压目录扫描 | cid={payload.get('cid') or ''}, path={payload.get('path') or ''}, max_depth={payload.get('max_depth')}"
    )
    res = p115ArchiveService.scan_configured_sources(
        cid=payload.get("cid"), path=payload.get("path"), max_depth=payload.get("max_depth"),
        priority=P115Priority.P0Interactive,
    )
    if res.get("created"):
        wake_extract_poller()
    if res.get("error"):
        logger.warning(f"手动 115 云解压目录扫描异常 | error={res['error']}")
        return {**error(res["error"]), "data": res}
    message = f"扫描 {res.get('scanned_sources', 0)} 个目录，新增 {res.get('created', 0)} 个任务"
    if res.get("truncated"):
        message += "，已达单次 30 个目录上限，剩余目录未扫描"
    logger.info(f"手动 115 云解压目录扫描完成 | {message}, ignored={res.get('ignored', 0)}")
    return success(res, message=message)
