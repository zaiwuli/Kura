"""原压缩包保留策略、延迟审批删除队列与留存清理服务（Phase 3）。

策略三态：
- `archive`（默认）：移动原包（含多分卷兄弟卷）至系统级「默认原包归档目录」；
- `keep`：原位保留；
- `delete`：**必须同时开启 `delete_approved=True` 且超过 `delete_delay_hours`（默认 24h）**，
  删前复核 `verify_locator` 且无其他活跃任务引用，否则仅登记待延迟删除队列，由 `p115_retention_cleanup` 到期执行。
"""

from __future__ import annotations

import json
import shutil
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from app.core.database import session_scope
from app.enums import StorageEnum
from app.models.config import Config
from app.models.p115_extract_task import P115ExtractTask
from app.models.p115_operation_journal import P115OperationJournal
from app.modules.p115_extract.adapter.gateway import P115Gateway, P115Priority, p115Gateway
from app.modules.p115_extract.domain.state import ACTIVE_STATUSES
from app.modules.p115_extract.domain.volumes import RemoteFileEntry, group_remote_volumes
from app.modules.p115_extract.services.handoff import (
    DEFAULT_HANDOFF_DIR,
    DEFAULT_RETENTION_DAYS,
    cleanup_handoff_dir,
)
from app.utils.log import logger

SETTINGS_CONFIG_KEY = "P115Extract.settings"
DEFAULT_DELETE_DELAY_HOURS = 24


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _read_config_json(session: Session, key: str, default: Any = None) -> Any:
    row = session.query(Config).filter(Config.key == key).first()
    if not row or not row.content:
        return default
    try:
        return json.loads(str(row.content))
    except Exception:
        return default


def _record_journal(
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


def collect_source_volume_entries(
    gateway: P115Gateway,
    *,
    cid: str,
    fid: str,
    file_name: str,
    size_bytes: int = 0,
    sha1: str = "",
    priority: P115Priority = P115Priority.P1ActiveTask,
) -> list[RemoteFileEntry]:
    """收集原包及其全部多分卷兄弟卷条目（用于移动归档或延迟删除）。"""
    fallback = [
        RemoteFileEntry(
            fid=str(fid),
            cid=str(cid),
            name=str(file_name),
            path=f"/{file_name}",
            size=int(size_bytes or 0),
            sha1=str(sha1 or ""),
            is_dir=False,
        )
    ]
    if not cid or cid == "0":
        return fallback
    try:
        files = gateway.execute(
            priority,
            lambda client, c=cid: client.list_files(c, offset=0, limit=500),
        )
        groups = group_remote_volumes(files)
        for grp in groups:
            if any(p.fid == str(fid) for p in grp.parts) or grp.name.casefold() == str(file_name).casefold():
                return list(grp.parts)
    except Exception as exc:
        logger.warning(f"收集兄弟分卷失败，回退单卷处理 | fid={fid}, error={exc}")
    return fallback


def _has_other_active_task_referencing(session: Session, fids: list[str], exclude_task_id: int) -> bool:
    if not fids:
        return False
    count = (
        session.query(P115ExtractTask)
        .filter(
            P115ExtractTask.id != exclude_task_id,
            P115ExtractTask.fid.in_(fids),
            P115ExtractTask.status.in_(list(ACTIVE_STATUSES)),
        )
        .count()
    )
    return count > 0


def apply_source_retention(
    *,
    gateway: Optional[P115Gateway] = None,
    task_id: int,
    identity: str,
    file_name: str,
    fid: str,
    cid: str,
    size_bytes: int = 0,
    sha1: str = "",
    source_policy: str = "archive",
    archive_cid: str = "0",
    delete_approved: bool = False,
    delete_delay_hours: int = DEFAULT_DELETE_DELAY_HOURS,
    session_provider: Optional[Callable] = None,
    now_fn: Callable[[], datetime] = _utcnow,
    priority: P115Priority = P115Priority.P1ActiveTask,
) -> dict[str, Any]:
    """根据 `source_policy` 处理解压完成后的原压缩包（含多分卷全部兄弟卷）。"""
    gw = gateway or p115Gateway
    sp = session_provider or session_scope
    policy = str(source_policy or "archive").strip()

    if policy == "keep":
        with sp() as session:
            _record_journal(
                session,
                task_id=task_id,
                op_key=f"{identity}:retention:keep",
                op_type="retention",
                state="completed",
                remote_ref=str(fid),
                payload={"policy": "keep"},
            )
        return {"ok": True, "policy": "keep", "action": "kept"}

    entries = collect_source_volume_entries(
        gw,
        cid=cid,
        fid=fid,
        file_name=file_name,
        size_bytes=size_bytes,
        sha1=sha1,
        priority=priority,
    )
    fids = [e.fid for e in entries if e.fid]

    if policy == "archive":
        target_cid = str(archive_cid or "0").strip()
        if not target_cid or target_cid == "0" or target_cid == str(cid):
            with sp() as session:
                _record_journal(
                    session,
                    task_id=task_id,
                    op_key=f"{identity}:retention:archive_skipped",
                    op_type="retention",
                    state="skipped",
                    remote_ref=target_cid,
                    payload={"policy": "archive", "reason": "archive_dir_unconfigured_or_same"},
                )
            return {"ok": True, "policy": "archive", "action": "skipped", "reason": "archive_dir_unconfigured"}

        moved = gw.execute(
            priority,
            lambda client, ids=fids, dst=target_cid: client.move_files(ids, dst),
        )
        with sp() as session:
            _record_journal(
                session,
                task_id=task_id,
                op_key=f"{identity}:retention:archive",
                op_type="retention",
                state="completed",
                remote_ref=target_cid,
                payload={"policy": "archive", "moved": moved, "fids": fids},
            )
        return {"ok": True, "policy": "archive", "action": "archived", "moved": moved, "fids": fids}

    if policy == "delete":
        if not delete_approved:
            with sp() as session:
                _record_journal(
                    session,
                    task_id=task_id,
                    op_key=f"{identity}:retention:delete_blocked",
                    op_type="retention",
                    state="blocked_unapproved",
                    remote_ref=str(fid),
                    payload={"policy": "delete", "reason": "未开启审批删除开关 delete_approved"},
                )
            return {"ok": True, "policy": "delete", "action": "blocked_unapproved"}

        delay_hours = max(0, int(delete_delay_hours))
        now = now_fn()
        items_payload = [
            {"fid": e.fid, "cid": e.cid, "size": int(e.size or 0), "sha1": e.sha1, "name": e.name}
            for e in entries
            if e.fid
        ]
        if delay_hours > 0:
            execute_after = now + timedelta(hours=delay_hours)
            with sp() as session:
                _record_journal(
                    session,
                    task_id=task_id,
                    op_key=f"{identity}:retention:delete_pending",
                    op_type="retention_delete_pending",
                    state="pending",
                    remote_ref=str(cid),
                    payload={
                        "policy": "delete",
                        "execute_after": execute_after.isoformat(),
                        "items": items_payload,
                        "fids": fids,
                    },
                )
            return {
                "ok": True,
                "policy": "delete",
                "action": "scheduled_delete",
                "execute_after": execute_after.isoformat(),
                "fids": fids,
            }

        # delay_hours == 0 时仍强制校验无活跃任务引用与 verify_locator
        with sp() as session:
            if _has_other_active_task_referencing(session, fids, task_id):
                return {"ok": False, "policy": "delete", "action": "blocked_referenced"}

        for item in items_payload:
            gw.execute(
                priority,
                lambda client, c=item["cid"], f=item["fid"], sz=item["size"], sh=item["sha1"]: client.verify_locator(
                    c, f, expected_size=sz, expected_sha1=sh
                ),
            )
        deleted = gw.execute(priority, lambda client, ids=fids: client.delete_files(ids))
        with sp() as session:
            _record_journal(
                session,
                task_id=task_id,
                op_key=f"{identity}:retention:delete_done",
                op_type="retention",
                state="completed",
                remote_ref=str(cid),
                payload={"policy": "delete", "deleted": deleted, "fids": fids},
            )
        return {"ok": True, "policy": "delete", "action": "deleted", "deleted": deleted, "fids": fids}

    return {"ok": True, "policy": policy, "action": "noop"}


def run_retention_cleanup(
    *,
    gateway: Optional[P115Gateway] = None,
    session_provider: Optional[Callable] = None,
    now_fn: Callable[[], datetime] = _utcnow,
    handoff_dir: Path | str = DEFAULT_HANDOFF_DIR,
    local_temp_dir: Optional[Path | str] = None,
    priority: P115Priority = P115Priority.P2Background,
) -> dict[str, Any]:
    """执行到期延迟删除队列、过期临时缓存与过期 `handoff/v1` 清单清理。"""
    gw = gateway or p115Gateway
    sp = session_provider or session_scope
    now = now_fn()

    with sp() as session:
        settings_cfg = _read_config_json(session, SETTINGS_CONFIG_KEY, default={}) or {}
        storage_cfg = _read_config_json(session, StorageEnum.P115.value, default={}) or {}
        delete_approved = bool(settings_cfg.get("delete_approved", False))
        handoff_days = int(settings_cfg.get("handoff_retention_days") or DEFAULT_RETENTION_DAYS)
        temp_root = Path(str(local_temp_dir or storage_cfg.get("local_temp_dir") or "/tmp/kura-p115-extract"))
        pending_rows = (
            session.query(P115OperationJournal)
            .filter(
                P115OperationJournal.op_type == "retention_delete_pending",
                P115OperationJournal.state == "pending",
            )
            .all()
        )
        pending_list = [
            (row.id, row.task_id, row.op_key, row.payload_json)
            for row in pending_rows
        ]

    deleted_batches = 0
    skipped_batches = 0
    for row_id, task_id, _op_key, payload_json in pending_list:
        try:
            payload = json.loads(payload_json or "{}")
        except Exception:
            payload = {}
        execute_after_raw = str(payload.get("execute_after") or "")
        if not execute_after_raw:
            skipped_batches += 1
            continue
        try:
            execute_after = datetime.fromisoformat(execute_after_raw)
            if execute_after.tzinfo is None:
                execute_after = execute_after.replace(tzinfo=timezone.utc)
        except Exception:
            skipped_batches += 1
            continue
        if now < execute_after:
            continue
        if not delete_approved:
            skipped_batches += 1
            continue

        items = payload.get("items") or []
        fids = [str(x.get("fid") or "") for x in items if isinstance(x, dict) and x.get("fid")]
        with sp() as session:
            if _has_other_active_task_referencing(session, fids, task_id):
                skipped_batches += 1
                continue

        try:
            for item in items:
                if not isinstance(item, dict) or not item.get("fid"):
                    continue
                gw.execute(
                    priority,
                    lambda client, c=str(item.get("cid") or "0"), f=str(item["fid"]), sz=int(
                        item.get("size") or 0
                    ), sh=str(item.get("sha1") or ""): client.verify_locator(
                        c, f, expected_size=sz, expected_sha1=sh
                    ),
                )
            gw.execute(priority, lambda client, ids=fids: client.delete_files(ids))
            with sp() as session:
                row = session.query(P115OperationJournal).filter(P115OperationJournal.id == row_id).first()
                if row:
                    row.state = "completed"
            deleted_batches += 1
        except Exception as exc:
            logger.warning(f"延迟删除执行失败 | task_id={task_id}, error={exc}")
            with sp() as session:
                row = session.query(P115OperationJournal).filter(P115OperationJournal.id == row_id).first()
                if row:
                    row.state = "failed"

    # 清理过期本地临时缓存目录（> 24h）
    cleaned_temp_dirs = 0
    if temp_root.exists() and temp_root.is_dir():
        cutoff_ts = time.time() - 24 * 3600
        for child in temp_root.iterdir():
            if not child.is_dir() or not child.name.startswith("task-"):
                continue
            try:
                if child.stat().st_mtime < cutoff_ts:
                    shutil.rmtree(child, ignore_errors=True)
                    cleaned_temp_dirs += 1
            except OSError:
                continue

    # 清理过期 handoff 清单与孤儿 .tmp 文件
    handoff_res = cleanup_handoff_dir(
        retention_days=handoff_days,
        base_dir=handoff_dir,
        now=now,
    )

    return {
        "deleted_batches": deleted_batches,
        "skipped_batches": skipped_batches,
        "cleaned_temp_dirs": cleaned_temp_dirs,
        "handoff_removed": handoff_res.get("removed_manifests", 0),
        "handoff_tmp_removed": handoff_res.get("removed_tmp", 0),
    }
