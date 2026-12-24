"""原压缩包归档、延迟删除和保留策略。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from app.core.database import session_scope
from app.models.p115_extract_task import P115ExtractTask
from app.models.p115_operation_journal import P115OperationJournal
from app.modules.p115_extract.adapter.gateway import P115Gateway, P115Priority, p115Gateway
from app.modules.p115_extract.domain.state import ACTIVE_STATUSES
from app.modules.p115_extract.domain.volumes import RemoteFileEntry, group_remote_volumes
from ._common import (
    SETTINGS_CONFIG_KEY,
    ensure_utc,
    read_config_json as _read_config_json,
    record_journal as _record_journal,
    utcnow as _utcnow,
)
from app.utils.log import logger

DEFAULT_DELETE_DELAY_HOURS = 24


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
    source_cleanup_policy: str = "archive_move",
    archive_cid: str = "0",
    archive_path: str = "/",
    delay_delete_days: int = 7,
    session_provider: Optional[Callable] = None,
    now_fn: Callable[[], datetime] = _utcnow,
    priority: P115Priority = P115Priority.P1ActiveTask,
) -> dict[str, Any]:
    """处理解压完成后的原压缩包及全部分卷。"""
    gw = gateway or p115Gateway
    sp = session_provider or session_scope
    policy = str(source_cleanup_policy or "archive_move").strip()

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

    if policy == "archive_move":
        target_cid = str(archive_cid or "").strip()
        configured_path = str(archive_path or "").strip().strip("/")
        if (target_cid in ("", "0") and not configured_path) or target_cid == str(cid):
            with sp() as session:
                _record_journal(
                    session, task_id=task_id,
                    op_key=f"{identity}:retention:archive_skipped",
                    op_type="retention", state="skipped", remote_ref=target_cid,
                    payload={"policy": policy, "reason": "archive_dir_unconfigured_or_same"},
                )
            return {"ok": True, "policy": policy, "action": "skipped", "reason": "archive_dir_unconfigured_or_same"}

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

    if policy == "archive_move":
        target_cid = str(archive_cid or "0").strip()
        archive_date = now_fn().strftime("%Y-%m-%d")
        if target_cid in ("", "0") or target_cid:
            segments = ([archive_date] if target_cid not in ("", "0") else
                        [part for part in str(archive_path or "/").split("/") if part] + [archive_date])
            target_cid = gw.execute(priority, lambda client: client.ensure_folder_path(target_cid or "0", segments))
        if not target_cid or target_cid == str(cid):
            with sp() as session:
                _record_journal(
                    session,
                    task_id=task_id,
                    op_key=f"{identity}:retention:archive_skipped",
                    op_type="retention",
                    state="skipped",
                    remote_ref=target_cid,
                    payload={"policy": policy, "reason": "archive_dir_unconfigured_or_same"},
                )
            return {"ok": True, "policy": policy, "action": "skipped", "reason": "archive_dir_unconfigured"}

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
                payload={"policy": policy, "moved": moved, "fids": fids},
            )
        return {"ok": True, "policy": policy, "action": "archived", "moved": moved, "fids": fids}

    if policy == "delay_delete":
        delay_hours = max(0, int(delay_delete_days) * 24)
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

        # Zero-day cleanup still verifies the source and checks active references.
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
    priority: P115Priority = P115Priority.P2Background,
) -> dict[str, Any]:
    """执行到期延迟删除队列。"""
    gw = gateway or p115Gateway
    sp = session_provider or session_scope
    now = now_fn()

    with sp() as session:
        _read_config_json(session, SETTINGS_CONFIG_KEY, default={})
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
            execute_after = ensure_utc(datetime.fromisoformat(execute_after_raw))
        except Exception:
            skipped_batches += 1
            continue
        if now < execute_after:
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

    return {
        "deleted_batches": deleted_batches,
        "skipped_batches": skipped_batches,
    }
