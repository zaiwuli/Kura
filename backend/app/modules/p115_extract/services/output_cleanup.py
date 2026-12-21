"""云端输出垃圾后缀清理服务（Phase 3）。

特性：
- 严格校验自定义后缀白名单（上限 50 个，格式必须满足 `^\\.[a-zA-Z0-9]{1,12}$`）；
- 解压及拍平完成后遍历输出目录，删除匹配文件并写入 `p115_operation_journal`。
"""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from app.core.database import session_scope
from app.models.p115_operation_journal import P115OperationJournal
from app.modules.p115_extract.adapter.gateway import P115Gateway, P115Priority, p115Gateway
from app.modules.p115_extract.services.cloud_flatten import list_dir_bounded
from app.utils.log import logger

MAX_CLEANUP_EXTENSIONS = 50
_EXT_RE = re.compile(r"^\.[a-zA-Z0-9]{1,12}$")


def validate_cleanup_extensions(raw_exts: Any) -> list[str]:
    """校验并返回规范化（小写去重）的垃圾后缀白名单。"""
    if raw_exts is None:
        return []
    if isinstance(raw_exts, str):
        items = [seg.strip() for seg in re.split(r"[,，\s;；]+", raw_exts) if seg.strip()]
    elif isinstance(raw_exts, list):
        items = [str(seg or "").strip() for seg in raw_exts if str(seg or "").strip()]
    else:
        raise ValueError("垃圾后缀白名单必须为字符串列表")

    if len(items) > MAX_CLEANUP_EXTENSIONS:
        raise ValueError(f"垃圾后缀白名单数量超过上限（最多 {MAX_CLEANUP_EXTENSIONS} 个）")

    normalized: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not _EXT_RE.fullmatch(item):
            raise ValueError(f"非法后缀格式：{item}（必须如 .txt、.url、.nfo）")
        low = item.lower()
        if low not in seen:
            seen.add(low)
            normalized.append(low)
    return normalized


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


def cleanup_output_dir(
    *,
    gateway: Optional[P115Gateway] = None,
    task_id: int,
    identity: str,
    output_cid: str,
    extensions: list[str],
    session_provider: Optional[Callable] = None,
    priority: P115Priority = P115Priority.P1ActiveTask,
    max_dirs: int = 200,
) -> dict[str, Any]:
    """遍历输出目录按白名单后缀删除垃圾文件并记录幂等日志。"""
    clean_exts = validate_cleanup_extensions(extensions)
    if not clean_exts:
        return {"ok": True, "matched": 0, "deleted": 0, "files": []}

    root_cid = str(output_cid or "").strip()
    if not root_cid or root_cid == "0":
        return {"ok": True, "matched": 0, "deleted": 0, "files": [], "skipped": True}

    gw = gateway or p115Gateway
    sp = session_provider or session_scope
    ext_set = set(clean_exts)

    queue: list[tuple[str, str]] = [(root_cid, "")]
    visited: set[str] = set()
    matched_files: list[dict[str, str]] = []

    while queue:
        cur_cid, prefix = queue.pop(0)
        if cur_cid in visited:
            continue
        if len(visited) >= max_dirs:
            logger.warning(f"输出清理目录遍历达到安全上限（{max_dirs}），停止继续下钻 | task_id={task_id}")
            break
        visited.add(cur_cid)
        entries = list_dir_bounded(gw, cur_cid, priority=priority)
        for entry in entries:
            rel_path = f"{prefix}/{entry.name}" if prefix else entry.name
            if entry.is_dir:
                if entry.fid:
                    queue.append((entry.fid, rel_path))
                continue
            suffix = PurePosixPath(entry.name).suffix.lower()
            if suffix in ext_set and entry.fid:
                matched_files.append({"fid": entry.fid, "cid": cur_cid, "name": entry.name, "path": rel_path})

    if not matched_files:
        return {"ok": True, "matched": 0, "deleted": 0, "files": []}

    fids = [f["fid"] for f in matched_files]
    deleted_count = gw.execute(
        priority,
        lambda client, ids=fids: client.delete_files(ids),
    )
    with sp() as session:
        _record_journal(
            session,
            task_id=task_id,
            op_key=f"{identity}:output_cleanup:{len(matched_files)}:{','.join(sorted(ext_set))}",
            op_type="output_cleanup",
            state="completed",
            remote_ref=root_cid,
            payload={
                "extensions": clean_exts,
                "matched": len(matched_files),
                "deleted": deleted_count,
                "files": [f["path"] for f in matched_files[:100]],
            },
        )
    return {
        "ok": True,
        "matched": len(matched_files),
        "deleted": deleted_count,
        "files": [f["path"] for f in matched_files],
    }
