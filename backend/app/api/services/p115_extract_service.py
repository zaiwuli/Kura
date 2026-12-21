"""115 云解压融合 API 服务层。

严格区分：
- 系统级：`Storage.p115`（Cookie 密文、风控预算、熔断状态、受管来源目录池、默认输出/归档/失败/本地临时目录）
- 解压插件级：`P115Extract.settings`（勾选启用的系统来源目录、单目录输出覆写、日期子目录、失败/原包策略）与 `P115Extract.passwords`（加密存储、返回明文胶囊）
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Optional

from sqlalchemy.orm import Session

from app.core.secret_box import decrypt_secret, encrypt_secret, is_encrypted_secret
from app.enums import DownloadClientEnum, StorageEnum
from app.models import Config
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
from app.modules.p115_extract.engine.extract_worker import (
    DEFAULT_MAX_DICT_MB,
    DEFAULT_MAX_STAGING_GB,
)
from app.modules.p115_extract.engine.router import (
    DEFAULT_CLOUD_PASSWORD_LIMIT,
    DEFAULT_MAX_CLOUD_SIZE_GB,
    decide_route,
)
from app.modules.p115_extract.engine.zip_range import probe_remote_zip
from app.modules.p115_extract.services.archive_service import (
    PASSWORDS_CONFIG_KEY,
    SETTINGS_CONFIG_KEY,
    p115ArchiveService,
)
from app.modules.p115_extract.services.bark_window import (
    BARK_KEY_FIELD,
    DEFAULT_WINDOW_SECONDS,
    BarkWindowAggregator,
    ensure_bark_device_key,
    get_plain_bark_key,
    ingest_bark_signal,
    rotate_bark_device_key,
    verify_bark_device_key,
)
from app.modules.p115_extract.services.fallback_service import p115FallbackService
from app.modules.p115_extract.services.handoff import (
    DEFAULT_RETENTION_DAYS,
    clamp_retention_days,
    get_handoff_manifest as _get_handoff_manifest,
    list_handoff_manifests as _list_handoff_manifests,
)
from app.modules.p115_extract.services.output_cleanup import validate_cleanup_extensions
from app.modules.p115_extract.services.retention import DEFAULT_DELETE_DELAY_HOURS
from app.schemas.response import error, success


def _default_dir(path: str = "/") -> dict[str, str]:
    return {"cid": "0", "name": "", "path": path}


def _default_storage_config() -> dict[str, Any]:
    return {
        "cookie_encrypted": "",
        "hourly_budget": DEFAULT_HOURLY_BUDGET,
        "daily_budget": DEFAULT_DAILY_BUDGET,
        "managed_sources": [],
        "default_output_dir": _default_dir("/"),
        "default_archive_dir": _default_dir("/"),
        "default_failed_dir": _default_dir("/"),
        "local_temp_dir": "/tmp/kura-p115-extract",
    }


def _default_settings_config() -> dict[str, Any]:
    return {
        "enabled_source_ids": [],
        "source_output_overrides": {},
        "use_date_subdir": True,
        "failure_policy": "confirm_local",  # confirm_local | auto_local | move_failed
        "source_policy": "archive",  # archive | keep | delete
        "max_cloud_size_gb": DEFAULT_MAX_CLOUD_SIZE_GB,
        "cloud_password_limit": DEFAULT_CLOUD_PASSWORD_LIMIT,
        "max_dict_mb": DEFAULT_MAX_DICT_MB,
        "max_staging_gb": DEFAULT_MAX_STAGING_GB,
        # Phase 3 自动化收口配置
        "flatten_enabled": True,
        "cleanup_extensions": [],
        "delete_approved": False,
        "delete_delay_hours": DEFAULT_DELETE_DELAY_HOURS,
        "bark_window_seconds": DEFAULT_WINDOW_SECONDS,
        "bark_forward_url": "",
        "handoff_retention_days": DEFAULT_RETENTION_DAYS,
    }


def _read_json(db: Session, key: str, default: Any) -> Any:
    row = db.query(Config).filter(Config.key == key).first()
    if not row or not row.content:
        return default
    try:
        return json.loads(str(row.content))
    except Exception:
        return default


def _write_json(db: Session, key: str, value: Any) -> None:
    serialized = json.dumps(value, ensure_ascii=False)
    row = db.query(Config).filter(Config.key == key).first()
    if row is None:
        db.add(Config(key=key, content=serialized))
    else:
        row.content = serialized


def _mask_cookie(plain_cookie: str) -> str:
    text = str(plain_cookie or "").strip()
    if not text:
        return ""
    if len(text) <= 10:
        return "****"
    return f"{text[:4]}****{text[-4:]}"


def _safe_decrypt(token: str) -> str:
    if not token:
        return ""
    if not is_encrypted_secret(token):
        return str(token)
    try:
        return decrypt_secret(token)
    except Exception:
        return ""


def _normalize_managed_sources(raw_sources: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_sources, list):
        return []
    result: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in raw_sources:
        if not isinstance(item, dict):
            continue
        source_id = str(item.get("id") or "").strip() or uuid.uuid4().hex[:12]
        if source_id in seen_ids:
            continue
        seen_ids.add(source_id)
        result.append(
            {
                "id": source_id,
                "label": str(item.get("label") or item.get("name") or "未命名目录").strip(),
                "cid": str(item.get("cid") or "").strip(),
                "path": str(item.get("path") or "/").strip() or "/",
                "cd2_path": str(item.get("cd2_path") or "").strip(),
                "bark_prefix": str(item.get("bark_prefix") or "").strip(),
                "origin": str(item.get("origin") or "manual").strip(),
            }
        )
    return result


def _normalize_dir_obj(raw: Any, fallback_path: str = "/") -> dict[str, str]:
    if not isinstance(raw, dict):
        return _default_dir(fallback_path)
    return {
        "cid": str(raw.get("cid") or "0").strip() or "0",
        "name": str(raw.get("name") or "").strip(),
        "path": str(raw.get("path") or fallback_path).strip() or fallback_path,
    }


def _load_task_extras(db: Session, task_ids: list[int]) -> dict[int, dict[str, Any]]:
    """从操作日志提取任务的 `route_reason` 与 `name_mapping`（零 Schema 破坏）。"""
    if not task_ids:
        return {}
    rows = (
        db.query(P115OperationJournal)
        .filter(
            P115OperationJournal.task_id.in_(task_ids),
            P115OperationJournal.op_type.in_(["route_decision", "local_extract"]),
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
        elif row.op_type == "local_extract" and isinstance(payload, dict):
            nm = payload.get("name_mapping")
            if isinstance(nm, dict):
                info["name_mapping"] = nm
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
        cfg.update(raw)
    plain_cookie = _safe_decrypt(str(cfg.get("cookie_encrypted") or ""))
    gov = p115Gateway.status()
    return success(
        {
            "has_cookie": bool(cfg.get("cookie_encrypted")),
            "cookie_preview": _mask_cookie(plain_cookie),
            "hourly_budget": int(cfg.get("hourly_budget") or DEFAULT_HOURLY_BUDGET),
            "daily_budget": int(cfg.get("daily_budget") or DEFAULT_DAILY_BUDGET),
            "managed_sources": _normalize_managed_sources(cfg.get("managed_sources")),
            "default_output_dir": _normalize_dir_obj(cfg.get("default_output_dir")),
            "default_archive_dir": _normalize_dir_obj(cfg.get("default_archive_dir")),
            "default_failed_dir": _normalize_dir_obj(cfg.get("default_failed_dir")),
            "local_temp_dir": str(cfg.get("local_temp_dir") or "/tmp/kura-p115-extract"),
            "governor": gov,
        }
    )


def save_storage(payload: dict[str, Any], db: Session):
    raw = _read_json(db, StorageEnum.P115.value, default={})
    cfg = _default_storage_config()
    if isinstance(raw, dict):
        cfg.update(raw)

    # Cookie 留空不覆盖已有密文
    new_cookie = payload.get("cookie")
    if isinstance(new_cookie, str) and new_cookie.strip():
        cfg["cookie_encrypted"] = encrypt_secret(new_cookie.strip())

    if payload.get("hourly_budget") is not None:
        cfg["hourly_budget"] = max(10, int(payload["hourly_budget"]))
    if payload.get("daily_budget") is not None:
        cfg["daily_budget"] = max(50, int(payload["daily_budget"]))
    if "managed_sources" in payload:
        cfg["managed_sources"] = _normalize_managed_sources(payload.get("managed_sources"))
    if "default_output_dir" in payload:
        cfg["default_output_dir"] = _normalize_dir_obj(payload.get("default_output_dir"))
    if "default_archive_dir" in payload:
        cfg["default_archive_dir"] = _normalize_dir_obj(payload.get("default_archive_dir"))
    if "default_failed_dir" in payload:
        cfg["default_failed_dir"] = _normalize_dir_obj(payload.get("default_failed_dir"))
    if isinstance(payload.get("local_temp_dir"), str) and payload["local_temp_dir"].strip():
        cfg["local_temp_dir"] = payload["local_temp_dir"].strip()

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
    return success(p115Gateway.reset_circuit(), message="熔断状态已解除")


def list_folders(cid: str = "0"):
    try:
        res = p115Gateway.execute(
            P115Priority.P0Interactive,
            lambda client: client.list_folders(cid),
        )
        return success(res)
    except (P115CircuitOpenError, P115BudgetExceededError, P115RemoteError) as exc:
        return error(str(exc))


def list_cd2_paths(db: Session):
    raw = _read_json(db, DownloadClientEnum.CLOUDDRIVE.value, default={})
    if not isinstance(raw, dict):
        return success([])
    save_paths = raw.get("save_paths") or []
    result: list[dict[str, str]] = []
    if isinstance(save_paths, list):
        for item in save_paths:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "").strip()
            if not path:
                continue
            label = str(item.get("label") or path).strip()
            result.append({"label": label, "path": path})
    return success(result)


def _public_settings_view(cfg: dict[str, Any], plain_bark_key: str) -> dict[str, Any]:
    view = {k: v for k, v in cfg.items() if k != BARK_KEY_FIELD}
    view["bark_device_key"] = plain_bark_key
    view["bark_webhook_path"] = f"/api/v1/p115-extract/bark/{plain_bark_key}" if plain_bark_key else ""
    return view


def get_settings(db: Session):
    raw = _read_json(db, SETTINGS_CONFIG_KEY, default={})
    cfg = _default_settings_config()
    if isinstance(raw, dict):
        cfg.update(raw)
    plain_key, created = ensure_bark_device_key(cfg)
    if created:
        _write_json(db, SETTINGS_CONFIG_KEY, cfg)
        db.commit()
    return success(_public_settings_view(cfg, plain_key))


def save_settings(payload: dict[str, Any], db: Session):
    raw = _read_json(db, SETTINGS_CONFIG_KEY, default={})
    cfg = _default_settings_config()
    if isinstance(raw, dict):
        cfg.update(raw)
    plain_key, _ = ensure_bark_device_key(cfg)

    if "enabled_source_ids" in payload and isinstance(payload["enabled_source_ids"], list):
        cfg["enabled_source_ids"] = [str(x).strip() for x in payload["enabled_source_ids"] if str(x).strip()]
    if "source_output_overrides" in payload and isinstance(payload["source_output_overrides"], dict):
        normalized_overrides: dict[str, dict[str, str]] = {}
        for k, v in payload["source_output_overrides"].items():
            if isinstance(v, dict) and str(v.get("cid") or "").strip():
                normalized_overrides[str(k)] = _normalize_dir_obj(v)
        cfg["source_output_overrides"] = normalized_overrides
    if "use_date_subdir" in payload:
        cfg["use_date_subdir"] = bool(payload["use_date_subdir"])
    if payload.get("failure_policy") in ("confirm_local", "auto_local", "move_failed"):
        cfg["failure_policy"] = payload["failure_policy"]
    if payload.get("source_policy") in ("archive", "keep", "delete"):
        cfg["source_policy"] = payload["source_policy"]
    if payload.get("max_cloud_size_gb") is not None:
        cfg["max_cloud_size_gb"] = max(1, int(payload["max_cloud_size_gb"]))
    if payload.get("cloud_password_limit") is not None:
        cfg["cloud_password_limit"] = max(0, int(payload["cloud_password_limit"]))
    if payload.get("max_dict_mb") is not None:
        cfg["max_dict_mb"] = max(16, int(payload["max_dict_mb"]))
    if payload.get("max_staging_gb") is not None:
        cfg["max_staging_gb"] = max(1, int(payload["max_staging_gb"]))
    if "flatten_enabled" in payload:
        cfg["flatten_enabled"] = bool(payload["flatten_enabled"])
    if "cleanup_extensions" in payload:
        try:
            cfg["cleanup_extensions"] = validate_cleanup_extensions(payload.get("cleanup_extensions"))
        except ValueError as exc:
            return error(str(exc))
    if "delete_approved" in payload:
        cfg["delete_approved"] = bool(payload["delete_approved"])
    if payload.get("delete_delay_hours") is not None:
        cfg["delete_delay_hours"] = max(0, min(720, int(payload["delete_delay_hours"])))
    if payload.get("bark_window_seconds") is not None:
        cfg["bark_window_seconds"] = BarkWindowAggregator.clamp_window_seconds(payload["bark_window_seconds"])
    if "bark_forward_url" in payload:
        fwd = str(payload.get("bark_forward_url") or "").strip()
        if fwd and not (fwd.startswith("http://") or fwd.startswith("https://")):
            return error("Bark 转发 URL 必须以 http:// 或 https:// 开头")
        cfg["bark_forward_url"] = fwd
    if payload.get("handoff_retention_days") is not None:
        cfg["handoff_retention_days"] = clamp_retention_days(payload["handoff_retention_days"])

    _write_json(db, SETTINGS_CONFIG_KEY, cfg)
    db.commit()
    return success(_public_settings_view(cfg, plain_key))


def rotate_bark_key(db: Session):
    """轮换 Bark 入站 device_key（加密存储于 P115Extract.settings）。"""
    raw = _read_json(db, SETTINGS_CONFIG_KEY, default={})
    cfg = _default_settings_config()
    if isinstance(raw, dict):
        cfg.update(raw)
    new_key = rotate_bark_device_key(cfg)
    _write_json(db, SETTINGS_CONFIG_KEY, cfg)
    db.commit()
    return success(
        {
            "bark_device_key": new_key,
            "bark_webhook_path": f"/api/v1/p115-extract/bark/{new_key}",
        },
        message="已轮换 Bark 入站密钥",
    )


def handle_bark_webhook(
    device_key: str,
    payload: dict[str, Any],
    db: Session,
    *,
    aggregator: Optional[BarkWindowAggregator] = None,
) -> tuple[int, dict[str, Any]]:
    """校验 Bark 入站 device_key 并执行最长前缀匹配入窗。

    返回 `(http_status_code, response_body)`。密钥不匹配固定返回 401。
    """
    raw_settings = _read_json(db, SETTINGS_CONFIG_KEY, default={}) or {}
    expected_key = get_plain_bark_key(raw_settings)
    if not verify_bark_device_key(expected_key, device_key):
        return 401, error("Bark device_key 无效", code=401)

    storage_cfg = _read_json(db, StorageEnum.P115.value, default={}) or {}
    managed_sources = storage_cfg.get("managed_sources") or []
    enabled_ids = set(str(x) for x in (raw_settings.get("enabled_source_ids") or []))
    window_seconds = int(raw_settings.get("bark_window_seconds") or DEFAULT_WINDOW_SECONDS)
    forward_url = str(raw_settings.get("bark_forward_url") or "").strip()

    title = str(payload.get("title") or "")
    body = str(payload.get("body") or payload.get("content") or payload.get("message") or "")
    res = ingest_bark_signal(
        title=title,
        body=body,
        extra=payload,
        managed_sources=managed_sources,
        enabled_source_ids=enabled_ids,
        window_seconds=window_seconds,
        forward_url=forward_url,
        aggregator=aggregator,
    )
    return 200, success(res, message="已进入聚合窗口" if res.get("queued") else "未命中受管目录，已忽略")


def list_handoff_manifests(limit: int = 50):
    items = _list_handoff_manifests(limit=limit)
    return success({"items": items, "total": len(items)})


def get_handoff_manifest(manifest_id: str):
    data = _get_handoff_manifest(manifest_id)
    if data is None:
        return error("交接清单不存在或 ID 非法")
    return success(data)


def _read_password_items(db: Session) -> list[str]:
    raw = _read_json(db, PASSWORDS_CONFIG_KEY, default={"items": []})
    items = raw.get("items") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
    result: list[str] = []
    for item in items:
        plain = _safe_decrypt(str(item or ""))
        if plain:
            result.append(plain)
    return result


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
    if status and status != "all":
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


def confirm_local_task(task_id: int):
    res = p115FallbackService.confirm_local(task_id)
    if not res.get("ok"):
        return error(res.get("message") or "切换本地 7zzs 解压失败")
    return success(res, message="已确认切换至本地 7zzs 解压队列")


def peek_archive(payload: dict[str, Any], db: Session, *, probe_fn=probe_remote_zip):
    """通过 HTTP Range 零整包预探测压缩包内容与智能路由建议。"""
    task_id = payload.get("task_id")
    pickcode = str(payload.get("pickcode") or "").strip()
    file_name = str(payload.get("file_name") or "").strip()
    size_bytes = int(payload.get("size_bytes") or 0)
    task = None

    if task_id is not None:
        task = db.query(P115ExtractTask).filter(P115ExtractTask.id == int(task_id)).first()
        if task is None:
            return error("任务不存在")
        pickcode = pickcode or str(task.pickcode or "")
        file_name = file_name or str(task.file_name or "")
        size_bytes = size_bytes or int(task.size_bytes or 0)

    if not pickcode:
        return error("缺少 pickcode，无法获取预探测直链")

    try:
        dl_url = p115Gateway.execute(
            P115Priority.P0Interactive,
            lambda client, pc=pickcode: client.get_download_url(pc),
        )
    except (P115CircuitOpenError, P115BudgetExceededError, P115RemoteError) as exc:
        return error(f"获取预探测直链失败：{exc}")

    settings_cfg = _read_json(db, SETTINGS_CONFIG_KEY, default={}) or {}
    merged = _default_settings_config()
    if isinstance(settings_cfg, dict):
        merged.update(settings_cfg)
    pwd_count = len(_read_password_items(db))

    probe = probe_fn(dl_url)
    decision = decide_route(
        file_name or "archive.zip",
        size_bytes=size_bytes or probe.total_size,
        password_count=pwd_count,
        max_cloud_size_gb=float(merged.get("max_cloud_size_gb") or DEFAULT_MAX_CLOUD_SIZE_GB),
        cloud_password_limit=int(
            merged.get("cloud_password_limit")
            if merged.get("cloud_password_limit") is not None
            else DEFAULT_CLOUD_PASSWORD_LIMIT
        ),
        probe=probe,
    )

    if task is not None and probe.supported:
        task.is_encrypted = bool(probe.is_encrypted)
        task.non_utf8 = bool(probe.non_utf8)
        task.route_decision = decision.route
        db.commit()

    return success(
        {
            "file_name": file_name,
            "supported": probe.supported,
            "total_size": probe.total_size,
            "entry_count": probe.entry_count,
            "entries": [entry.to_dict() for entry in probe.entries],
            "is_encrypted": probe.is_encrypted,
            "non_utf8": probe.non_utf8,
            "total_uncompressed_bytes": probe.total_uncompressed_bytes,
            "bytes_read": probe.bytes_read,
            "reason": probe.reason,
            "route_decision": decision.route,
            "route_reason": decision.reason,
        }
    )


def retry_task(task_id: int):
    res = p115ArchiveService.retry_task(task_id)
    if not res.get("ok"):
        return error(res.get("message") or "重试失败")
    return success(res, message="已重新加入云解压队列")


def cancel_task(task_id: int):
    res = p115ArchiveService.cancel_task(task_id)
    if not res.get("ok"):
        return error(res.get("message") or "取消失败")
    return success(res, message="任务已取消")


def delete_task(task_id: int, ignore: bool = True):
    res = p115ArchiveService.delete_task(task_id, ignore=ignore)
    if not res.get("deleted"):
        return error("任务不存在")
    return success(res, message="任务已删除并写入忽略表" if ignore else "任务已删除")


def scan_sources():
    res = p115ArchiveService.scan_enabled_sources(priority=P115Priority.P0Interactive)
    if res.get("error"):
        return error(res["error"])
    return success(res, message=f"扫描完成，发现 {res['created']} 个新任务")
