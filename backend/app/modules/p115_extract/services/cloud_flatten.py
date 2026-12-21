"""云端套娃拍平服务（Phase 3）。

合并 `115tools` 幂等性 + `Loom` 碰撞安全策略：
- 剥离冗余单层或与压缩包 `stem[:80]` 同名的嵌套目录（上限 8 层，单目录翻页上限 30 页防风控）；
- 遇同名文件/目录碰撞时，先将壳目录安全重命名为 `.kura_shell_<ns>` 再提升内部条目；
- 逐项写 `p115_operation_journal` 幂等日志；
- **删除空壳目录前必须二次 `list_dir` 复核确认目录确实为空**，非空绝不删除！
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from app.core.database import session_scope
from app.models.p115_operation_journal import P115OperationJournal
from app.modules.p115_extract.adapter.gateway import P115Gateway, P115Priority, p115Gateway
from app.modules.p115_extract.domain.paths import extract_archive_stem
from app.modules.p115_extract.domain.volumes import RemoteFileEntry
from app.utils.log import logger

MAX_FLATTEN_DEPTH = 8
MAX_LIST_PAGES = 30
LIST_PAGE_SIZE = 100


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


def list_dir_bounded(
    gateway: P115Gateway,
    cid: str,
    *,
    priority: P115Priority = P115Priority.P1ActiveTask,
    max_pages: int = MAX_LIST_PAGES,
    page_size: int = LIST_PAGE_SIZE,
) -> list[RemoteFileEntry]:
    """安全分页列目录（超过 `max_pages` 页立即中止，防风控）。"""
    results: list[RemoteFileEntry] = []
    offset = 0
    for _ in range(max_pages):
        page = gateway.execute(
            priority,
            lambda client, c=cid, off=offset, lim=page_size: client.list_dir(c, offset=off, limit=lim),
        )
        results.extend(page)
        if len(page) < page_size:
            return results
        offset += len(page)
    raise RuntimeError(f"云端目录翻页超过安全上限（{max_pages} 页），已中止拍平以防风控")


def _is_redundant_shell(entries: list[RemoteFileEntry], stem_prefix: str) -> Optional[RemoteFileEntry]:
    """判断当前目录是否仅含一个可拍平的单层/同名嵌套壳目录。"""
    if len(entries) != 1:
        return None
    only = entries[0]
    if not only.is_dir:
        return None
    if stem_prefix and only.name[:80] == stem_prefix:
        return only
    # 任意单层冗余嵌套目录同样允许剥离
    return only


def flatten_output_root(
    *,
    gateway: Optional[P115Gateway] = None,
    task_id: int,
    identity: str,
    file_name: str,
    output_cid: str,
    session_provider: Optional[Callable] = None,
    priority: P115Priority = P115Priority.P1ActiveTask,
    max_depth: int = MAX_FLATTEN_DEPTH,
    max_pages: int = MAX_LIST_PAGES,
) -> dict[str, Any]:
    """剥离云解压输出目录的冗余套娃壳目录。"""
    gw = gateway or p115Gateway
    sp = session_provider or session_scope
    root_cid = str(output_cid or "").strip()
    if not root_cid or root_cid == "0":
        return {"ok": True, "flattened": 0, "skipped": True, "reason": "invalid_output_cid"}

    stem_prefix = extract_archive_stem(file_name)[:80]
    flattened = 0
    renamed_shells: list[str] = []
    aborted_non_empty: list[str] = []

    for depth in range(max_depth):
        op_key = f"{identity}:flatten:depth:{depth}"
        with sp() as session:
            existing = session.query(P115OperationJournal).filter(P115OperationJournal.op_key == op_key).first()
            if existing and existing.state == "completed":
                continue

        root_entries = list_dir_bounded(gw, root_cid, priority=priority, max_pages=max_pages)
        shell = _is_redundant_shell(root_entries, stem_prefix)
        if shell is None:
            break

        children = list_dir_bounded(gw, shell.fid, priority=priority, max_pages=max_pages)
        if not children:
            # 空目录壳，直接走二次复核删除
            pass

        # 碰撞安全检测：若内部存在与壳目录同名的文件/目录，先将壳重命名为 .kura_shell_<ns>
        has_collision = any(child.name == shell.name for child in children)
        shell_display_name = shell.name
        if has_collision:
            safe_temp_name = f".kura_shell_{time.time_ns()}"
            gw.execute(
                priority,
                lambda client, fid=shell.fid, nn=safe_temp_name: client.rename_file(fid, nn),
            )
            renamed_shells.append(safe_temp_name)
            shell_display_name = safe_temp_name
            with sp() as session:
                _record_journal(
                    session,
                    task_id=task_id,
                    op_key=f"{identity}:flatten:rename:{shell.fid}:{depth}",
                    op_type="flatten_rename",
                    state="completed",
                    remote_ref=shell.fid,
                    payload={"from": shell.name, "to": safe_temp_name},
                )

        # 提升子条目至输出根目录（逐项幂等日志）
        child_fids = [c.fid for c in children if c.fid]
        for child in children:
            if not child.fid:
                continue
            move_key = f"{identity}:flatten:move:{shell.fid}:{child.fid}"
            with sp() as session:
                mv_existing = (
                    session.query(P115OperationJournal)
                    .filter(P115OperationJournal.op_key == move_key)
                    .first()
                )
                if mv_existing and mv_existing.state == "completed":
                    continue
                _record_journal(
                    session,
                    task_id=task_id,
                    op_key=move_key,
                    op_type="flatten_move",
                    state="pending",
                    remote_ref=child.fid,
                    payload={"name": child.name, "from_cid": shell.fid, "to_cid": root_cid},
                )
            gw.execute(
                priority,
                lambda client, fid=child.fid, dst=root_cid: client.move_files([fid], dst),
            )
            with sp() as session:
                _record_journal(
                    session,
                    task_id=task_id,
                    op_key=move_key,
                    op_type="flatten_move",
                    state="completed",
                    remote_ref=child.fid,
                    payload={"name": child.name, "from_cid": shell.fid, "to_cid": root_cid},
                )

        # 删空壳目录前必须二次 list_dir 复核确认确实为空，非空绝不删除！
        verify_children = gw.execute(
            priority,
            lambda client, c=shell.fid: client.list_dir(c, offset=0, limit=10),
        )
        if verify_children:
            aborted_non_empty.append(shell.fid)
            logger.warning(
                f"云端拍平删前复核发现壳目录仍非空，已中止删除 | "
                f"task_id={task_id}, shell_fid={shell.fid}, name={shell_display_name}, remaining={len(verify_children)}"
            )
            with sp() as session:
                _record_journal(
                    session,
                    task_id=task_id,
                    op_key=op_key,
                    op_type="flatten",
                    state="aborted_non_empty",
                    remote_ref=shell.fid,
                    payload={"remaining_count": len(verify_children), "shell_name": shell_display_name},
                )
            break

        gw.execute(
            priority,
            lambda client, fid=shell.fid: client.delete_files([fid]),
        )
        with sp() as session:
            _record_journal(
                session,
                task_id=task_id,
                op_key=op_key,
                op_type="flatten",
                state="completed",
                remote_ref=shell.fid,
                payload={"moved_count": len(child_fids), "shell_name": shell_display_name},
            )
        flattened += 1

    return {
        "ok": True,
        "flattened": flattened,
        "renamed_shells": renamed_shells,
        "aborted_non_empty": aborted_non_empty,
    }
