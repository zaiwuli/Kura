"""115 云解压核心闭环服务（Phase 1）。

特性：
- 全局单活锁（同一时刻仅运行一个云解压推进批次）
- 双层防散落目录：`YYYY-MM-DD/<stem>/`
- 密码候选优先使用路径 `{{pwd}}` 内嵌密码，最多自动尝试前 3 个
- 4 档退避重试：`15s / 60s / 180s / 300s`，兼容 `51012` 重试与 `990009` 不熔断
- `p115_operation_journal` 外部操作幂等记录
- `p115_archive_ignore` 删除防复活检查
- 熔断 / 完成 / 需人工确认时复用 `pushManager.send` 推送通知
"""

from __future__ import annotations

import json
import threading
from collections import deque
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from sqlalchemy import func, or_, select

from app.core.database import session_scope
from app.core.secret_box import encrypt_secret
from app.enums import StorageEnum
from app.models.p115_archive_ignore import P115ArchiveIgnore
from app.models.p115_extract_task import P115ExtractTask
from app.models.p115_operation_journal import P115OperationJournal
from app.modules.p115_extract.adapter.client import P115RemoteError
from app.modules.p115_extract.adapter.gateway import P115Gateway, P115Priority, p115Gateway
from app.modules.p115_extract.adapter.governor import P115BudgetExceededError, P115CircuitOpenError
from app.modules.p115_extract.domain.paths import (
    build_output_path,
    build_output_relative_parts,
    extract_embedded_passwords,
    p115_path_to_cd2_path,
)
from app.modules.p115_extract.domain.state import ACTIVE_STATUSES, ExtractTaskStatus
from app.modules.p115_extract.domain.volumes import group_remote_volumes
from app.modules.p115_extract.services.cloud_flatten import flatten_output_root
from app.modules.p115_extract.services.retention import apply_source_retention
from .scan_policy import (
    clamp_scan_depth,
    empty_scan_result,
    excluded_scan_directory,
    normalize_scan_dir,
    normalize_scan_path,
)
from ._common import (
    PASSWORDS_CONFIG_KEY,
    SETTINGS_CONFIG_KEY,
    ensure_utc,
    load_passwords as _load_passwords,
    notify as _notify,
    read_config_json as _read_config_json,
    record_journal as _record_journal,
    utcnow as _utcnow,
    write_config_json,
)
from app.utils.log import logger

MAX_CLOUD_PASSWORD_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = (15, 60, 180, 300)
# 一个轮询批次会在持锁时调用同样受保护的单任务入口。
_SINGLE_FLIGHT_LOCK = threading.RLock()
_STARTABLE = (ExtractTaskStatus.DISCOVERED.value, ExtractTaskStatus.CLOUD_RETRY_WAIT.value)
_POLLABLE = (*_STARTABLE, ExtractTaskStatus.CLOUD_RUNNING.value)


def _due(now: datetime):
    return or_(P115ExtractTask.next_poll_at.is_(None), P115ExtractTask.next_poll_at <= ensure_utc(now))


def _cloud_busy(session, *, exclude_id: int | None = None) -> bool:
    query = session.query(P115ExtractTask.id).filter(P115ExtractTask.status.in_(ACTIVE_STATUSES))
    if exclude_id is not None:
        query = query.filter(P115ExtractTask.id != exclude_id)
    return query.first() is not None


class P115ArchiveService:
    """115 云解压核心业务服务。"""

    def __init__(
        self,
        *,
        gateway: Optional[P115Gateway] = None,
        session_provider: Optional[Callable] = None,
        now_fn: Callable[[], datetime] = _utcnow,
    ) -> None:
        self.gateway = gateway or p115Gateway
        self._session_provider = session_provider or session_scope
        self._now = now_fn

    def scan_enabled_sources(
        self,
        *,
        priority: P115Priority = P115Priority.P2Background,
        source_ids: Optional[list[str]] = None,
        directory: tuple[str, str] | None = None,
        max_depth: int = 0,
        max_dirs: int = 30,
    ) -> dict[str, Any]:
        """扫描解压插件已勾选的系统级受管来源目录（可选仅定向扫描指定 `source_ids`）。"""
        with self._session_provider() as session:
            storage_cfg = _read_config_json(session, StorageEnum.P115.value, default={}) or {}
            mapping = storage_cfg.get("mount_mapping") or {}
            exclusions = [storage_cfg.get(key) or {} for key in ("default_archive_dir", "default_failed_dir")]
            if directory:
                targets = [{"id": "mount", "cid": str(directory[0]), "path": str(directory[1])}]
            elif mapping:
                targets = [{"id": "mount", "cid": str(mapping.get("p115_cid") or "0"), "path": str(mapping.get("p115_path") or "/")}]
            else:
                targets = []

            ignored_set = {
                row.identity
                for row in session.query(P115ArchiveIgnore.identity).all()
            }
            existing_set = {
                row.identity
                for row in session.query(P115ExtractTask.identity).all()
            }

        created = 0
        ignored = 0
        waiting = 0
        scanned_sources = 0

        max_depth = clamp_scan_depth(max_depth)
        max_dirs = max(1, int(max_dirs))
        queue = deque((str(src["cid"]).strip(), normalize_scan_path(src.get("path") or "/"), 0) for src in targets)
        visited_cids: set[str] = set()
        truncated = False
        while queue:
            src_cid, out_path, depth = queue.popleft()
            if src_cid in visited_cids or excluded_scan_directory(src_cid, out_path, exclusions):
                continue
            if scanned_sources >= max_dirs:
                truncated = True
                break
            visited_cids.add(src_cid)
            out_cid = src_cid
            use_date_subdir = False
            try:
                listing = {}
                if depth < max_depth:
                    listing = self.gateway.execute(priority, lambda client, c=src_cid: client.list_folders(c))
                    crumbs = listing.get("breadcrumbs") or []
                    if any(excluded_scan_directory(str(item.get("cid") or ""), "/", exclusions) for item in crumbs):
                        continue
                    if crumbs and str(crumbs[-1].get("cid")) == src_cid:
                        out_path = normalize_scan_path("/" + "/".join(
                            item["name"] for item in crumbs if str(item.get("cid")) != "0"
                        ))
                        if excluded_scan_directory(src_cid, out_path, exclusions):
                            continue
                files = self.gateway.execute(
                    priority,
                    lambda client, c=src_cid: client.list_files(c, offset=0, limit=115),
                )
            except (P115CircuitOpenError, P115BudgetExceededError, P115RemoteError) as exc:
                if isinstance(exc, (P115CircuitOpenError, P115BudgetExceededError)):
                    _notify("115 云解压风控暂停", f"目录扫描已暂停 {exc}")
                return {
                    "scanned_sources": scanned_sources,
                    "created": created,
                    "ignored": ignored,
                    "waiting_volumes": waiting,
                    "truncated": truncated,
                    "error": str(exc),
                }
            scanned_sources += 1
            files = [entry for entry in files if not excluded_scan_directory(
                src_cid, normalize_scan_path(entry.path or out_path), exclusions,
            )]
            groups = group_remote_volumes(files)

            with self._session_provider() as session:
                for grp in groups:
                    if grp.identity in ignored_set:
                        ignored += 1
                        continue
                    if grp.identity in existing_set:
                        continue
                    route_value = "cloud"
                    if not grp.complete:
                        status = ExtractTaskStatus.WAITING_VOLUMES.value
                        waiting += 1
                    else:
                        status = ExtractTaskStatus.DISCOVERED.value
                    target_path = build_output_path(
                        out_path,
                        grp.name,
                        use_date_subdir=use_date_subdir,
                        now=self._now(),
                    )
                    task = P115ExtractTask(
                        identity=grp.identity,
                        source_type="cloud_scan",
                        status=status,
                        file_name=grp.name,
                        fid=grp.main.fid,
                        cid=grp.main.cid,
                        pickcode=grp.main.pickcode,
                        size_bytes=grp.total_size,
                        sha1=grp.main.sha1,
                        route_decision=route_value,
                        output_cid=out_cid,
                        output_path=target_path,
                        error_message=grp.missing_reason,
                    )
                    session.add(task)
                    session.flush()
                    _record_journal(
                        session,
                        task_id=task.id,
                        op_key=f"{grp.identity}:route:init",
                        op_type="route_decision",
                        state="completed",
                        payload={"route": route_value, "reason": "115 cloud extraction"},
                    )
                    existing_set.add(grp.identity)
                    created += 1

            if depth < max_depth:
                for folder in listing.get("folders", []):
                    child_cid = str(folder.get("fid") or folder.get("cid") or "").strip()
                    child_path = normalize_scan_path(out_path.rstrip("/") + "/" + str(folder.get("name") or ""))
                    if child_cid and child_cid not in visited_cids and not excluded_scan_directory(child_cid, child_path, exclusions):
                        queue.append((child_cid, child_path, depth + 1))

        return {
            "scanned_sources": scanned_sources,
            "created": created,
            "ignored": ignored,
            "waiting_volumes": waiting,
            "truncated": truncated,
        }

    def scan_directory(
        self, *, cid: str, source_path: str, priority: P115Priority = P115Priority.P1Triggered,
        max_depth: int = 0, max_dirs: int = 30,
    ) -> dict[str, Any]:
        """Scan a bounded directory tree without changing config."""
        return self.scan_enabled_sources(
            priority=priority, directory=(str(cid), source_path or "/"),
            max_depth=max_depth, max_dirs=max_dirs,
        )

    def resolve_scan_path(
        self, path: str, *, priority: P115Priority = P115Priority.P2Background,
    ) -> tuple[str, str]:
        """Resolve an existing absolute 115 path without creating directories."""
        normalized = normalize_scan_path(path)
        cid = "0"
        for part in normalized.strip("/").split("/") if normalized != "/" else []:
            listing = self.gateway.execute(priority, lambda client, c=cid: client.list_folders(c))
            folder = next((item for item in listing.get("folders", []) if item.get("name") == part), None)
            if folder is None:
                raise ValueError(f"115 扫描目录不存在（或未在目录列表中找到） {normalized}")
            cid = str(folder.get("fid") or folder.get("cid") or "").strip()
            if not cid or cid == "0":
                raise ValueError(f"115 扫描目录 CID 无效 {normalized}")
        return cid, normalized

    def scan_configured_sources(
        self, *, cid: str | None = None, path: str | None = None, max_depth: int | None = None,
        priority: P115Priority = P115Priority.P2Background,
    ) -> dict[str, Any]:
        """Use an explicit target, the scan policy, then the storage mapping."""
        with self._session_provider() as session:
            settings = _read_config_json(session, SETTINGS_CONFIG_KEY, default={}) or {}
            storage = _read_config_json(session, StorageEnum.P115.value, default={}) or {}
        depth = clamp_scan_depth(settings.get("scan_max_depth", 3) if max_depth is None else max_depth)
        target = normalize_scan_dir({"cid": cid, "path": path})
        if not (target["cid"] or target["path"]):
            target = normalize_scan_dir(settings.get("scan_dir"))
        if not (target["cid"] or target["path"]):
            mapping = storage.get("mount_mapping") or {}
            if not mapping:
                return empty_scan_result()
            target = normalize_scan_dir({"cid": mapping.get("p115_cid"), "path": mapping.get("p115_path")})
        try:
            if not target["cid"]:
                target["cid"], target["path"] = self.resolve_scan_path(target["path"], priority=priority)
            elif not target["path"]:
                if target["cid"] == "0":
                    target["path"] = "/"
                else:
                    listing = self.gateway.execute(priority, lambda client: client.list_folders(target["cid"]))
                    crumbs = listing.get("breadcrumbs") or []
                    if not crumbs or str(crumbs[-1].get("cid")) != target["cid"]:
                        raise ValueError("115 扫描目录路径无法确认，请重新选择目录")
                    target["path"] = "/" + "/".join(item["name"] for item in crumbs if str(item.get("cid")) != "0")
            return self.scan_directory(
                cid=target["cid"], source_path=target["path"], max_depth=depth, priority=priority,
            )
        except (ValueError, P115RemoteError, P115CircuitOpenError, P115BudgetExceededError) as exc:
            return empty_scan_result(error=str(exc))

    def start_cloud_extract_task(
        self,
        task_id: int,
        *,
        priority: P115Priority = P115Priority.P1ActiveTask,
    ) -> dict[str, Any]:
        """推进单个任务发起云解压：建双层目录 + 密码候选最多试 3 个 + 幂等日志。"""
        if not _SINGLE_FLIGHT_LOCK.acquire(blocking=False):
            return {"status": "busy", "message": "已有云解压任务正在推进中"}
        try:
            with self._session_provider() as session:
                # PostgreSQL 多进程共享这段短事务，提交 queued 后再访问 115。
                if session.get_bind().dialect.name == "postgresql" and not session.scalar(
                    select(func.pg_try_advisory_xact_lock(func.hashtext("p115_extract_start")))
                ):
                    return {"status": "busy", "message": "已有云解压任务正在启动"}
                task = session.get(P115ExtractTask, task_id)
                if task is None:
                    return {"status": "not_found", "message": "任务不存在"}
                if task.status in ACTIVE_STATUSES or _cloud_busy(session, exclude_id=task_id):
                    return {"status": "busy", "message": "已有云解压任务排队或运行中"}
                if task.status not in _STARTABLE or (
                    task.next_poll_at and ensure_utc(task.next_poll_at) > ensure_utc(self._now())
                ):
                    return {"status": task.status, "message": "任务当前不可启动"}

                task.status = ExtractTaskStatus.CLOUD_QUEUED.value
                use_date_subdir = False
                password_book = _load_passwords(session)
                embedded = extract_embedded_passwords(task.file_name, task.output_path)
                candidates = list(dict.fromkeys([*embedded, *password_book]))[:MAX_CLOUD_PASSWORD_ATTEMPTS]
                base_output_cid = task.output_cid or "0"
                # 已启动的任务保存的是目标子目录，重试仍从原父目录确认路径。
                mkdir = session.query(P115OperationJournal).filter_by(task_id=task_id, op_type="mkdir").first()
                if mkdir and mkdir.remote_ref == base_output_cid:
                    base_output_cid = json.loads(mkdir.payload_json or "{}").get("base_cid") or base_output_cid
                rel_parts = build_output_relative_parts(
                    task.file_name,
                    use_date_subdir=use_date_subdir,
                    now=self._now(),
                )
                pickcode = task.pickcode
                fid = task.fid
                cid = task.cid
                size_bytes = task.size_bytes
                sha1 = task.sha1
                identity = task.identity
                cloud_retries = int(task.cloud_retries or 0)
                is_encrypted = bool(task.is_encrypted)

            try:
                # 1. 创建/确保双层防散落目录 YYYY-MM-DD/<stem>/
                target_cid = self.gateway.execute(
                    priority,
                    lambda client: client.ensure_folder_path(base_output_cid, rel_parts),
                )
                with self._session_provider() as session:
                    _record_journal(
                        session,
                        task_id=task_id,
                        op_key=f"{identity}:mkdir:{'/'.join(rel_parts)}",
                        op_type="mkdir",
                        state="completed",
                        remote_ref=target_cid,
                        payload={"base_cid": base_output_cid, "segments": rel_parts},
                    )
                    task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
                    if task is None or task.status != ExtractTaskStatus.CLOUD_QUEUED.value:
                        return {"status": task.status if task else "not_found"}

                # 2. 若已标记加密且有候选密码则逐个尝试（最多 3 个）；否则先空密码发起，遇到需要密码/密码错误再尝试候选密码
                if is_encrypted and candidates:
                    attempt_list = [pwd for pwd in candidates[:MAX_CLOUD_PASSWORD_ATTEMPTS] if pwd]
                    if not attempt_list:
                        attempt_list = [""]
                else:
                    attempt_list = [""]

                last_error: Optional[P115RemoteError] = None
                extract_id = ""
                tried_passwords: set[str] = set()
                max_total_attempts = (
                    MAX_CLOUD_PASSWORD_ATTEMPTS if is_encrypted else MAX_CLOUD_PASSWORD_ATTEMPTS + 1
                )
                idx = 0
                while idx < len(attempt_list) and len(tried_passwords) < max_total_attempts:
                    pwd = attempt_list[idx]
                    idx += 1
                    if pwd in tried_passwords:
                        continue
                    tried_passwords.add(pwd)
                    try:
                        res = self.gateway.execute(
                            priority,
                            lambda client, pc=pickcode, oc=target_cid, pw=pwd: client.start_cloud_extract(pc, oc, pw),
                        )
                        extract_id = str(res.get("extract_id") or "")
                        if not extract_id:
                            raise P115RemoteError("115 未返回解压任务 ID")
                        last_error = None
                        break
                    except P115RemoteError as exc:
                        last_error = exc
                        if exc.code in ("990009",) or "密码" in str(exc):
                            if pwd == "" and candidates:
                                for cand in candidates[:MAX_CLOUD_PASSWORD_ATTEMPTS]:
                                    if cand and cand not in tried_passwords and cand not in attempt_list:
                                        attempt_list.append(cand)
                            continue
                        raise

                non_empty_attempts = sum(1 for pwd in tried_passwords if pwd)
                with self._session_provider() as session:
                    task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
                    if task is None:
                        return {"status": "not_found"}
                    if task.status != ExtractTaskStatus.CLOUD_QUEUED.value:
                        return {"status": task.status}
                    task.password_attempts = int(task.password_attempts or 0) + non_empty_attempts
                    if last_error is not None:
                        task.is_encrypted = True
                        task.status = ExtractTaskStatus.NEED_PASSWORD.value
                        task.error_code = last_error.code
                        task.error_message = "解压密码未命中（已尝试前 3 个候选密码），请补充密码后重试"
                        logger.warning(
                            "115 云解压需要补充密码 | task_id={}, file={}, attempts={}",
                            task_id, task.file_name, non_empty_attempts,
                        )
                        _notify("115 云解压需人工确认", f"任务「{task.file_name}」需要补充解压密码。", event="need_password", task=task)
                        return {"status": task.status, "message": task.error_message}

                    task.output_cid = target_cid
                    task.status = ExtractTaskStatus.CLOUD_RUNNING.value
                    task.error_code = ""
                    task.error_message = ""
                    task.next_poll_at = self._now() + timedelta(seconds=RETRY_BACKOFF_SECONDS[0])
                    # 相同压缩包重试会复用 push 句柄，每次启动都要成为最新记录。
                    previous_id = session.query(func.max(P115OperationJournal.id)).filter_by(
                        task_id=task_id, op_type="extract_start",
                    ).scalar()
                    _record_journal(
                        session,
                        task_id=task_id,
                        op_key=f"{identity}:extract:after:{previous_id or 0}",
                        op_type="extract_start",
                        state="running",
                        remote_ref=extract_id,
                        payload={"fid": fid, "cid": cid, "size": size_bytes, "sha1": sha1, "output_cid": target_cid},
                    )
                    logger.info(
                        "115 云解压任务已启动 | task_id={}, file={}, extract_id={}, output_cid={}",
                        task_id, task.file_name, extract_id, target_cid,
                    )
                    return {"status": task.status, "extract_id": extract_id, "output_cid": target_cid}

            except (P115CircuitOpenError, P115BudgetExceededError) as exc:
                logger.warning("115 云解压触发风控/预算暂停 | task_id={}, error={}", task_id, exc)
                with self._session_provider() as session:
                    task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
                    if task:
                        task.status = ExtractTaskStatus.CLOUD_RETRY_WAIT.value
                        task.error_message = str(exc)
                        task.next_poll_at = self._now() + timedelta(seconds=RETRY_BACKOFF_SECONDS[-1])
                _notify("115 云解压风控暂停", f"任务暂停：{exc}", event="circuit_open", error_message=str(exc))
                return {"status": ExtractTaskStatus.CLOUD_RETRY_WAIT.value, "message": str(exc)}
            except P115RemoteError as exc:
                return self._handle_cloud_retry_or_fail(task_id, exc, cloud_retries)
            except Exception as exc:
                logger.exception("云解压启动异常 | task_id={}", task_id)
                self._mark_cloud_failed(task_id, str(exc))
                return {"status": ExtractTaskStatus.FAILED.value, "message": str(exc)}
        finally:
            _SINGLE_FLIGHT_LOCK.release()

    def _handle_cloud_retry_or_fail(self, task_id: int, exc: P115RemoteError, current_retries: int) -> dict[str, Any]:
        # 51012 或其他可重试云端错误使用 4 档退避
        if exc.code == "51012" or exc.uncertain:
            if current_retries < len(RETRY_BACKOFF_SECONDS):
                delay = RETRY_BACKOFF_SECONDS[current_retries]
                with self._session_provider() as session:
                    task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
                    if task:
                        task.cloud_retries = current_retries + 1
                        task.status = ExtractTaskStatus.CLOUD_RETRY_WAIT.value
                        task.error_code = exc.code
                        task.error_message = f"{exc}（将在 {delay}s 后第 {task.cloud_retries} 次重试）"
                        task.next_poll_at = self._now() + timedelta(seconds=delay)
                logger.warning(
                    "115 云解压进入退避重试 | task_id={}, code={}, retry={}, delay={}s, error={}",
                    task_id, exc.code, current_retries + 1, delay, exc,
                )
                return {"status": ExtractTaskStatus.CLOUD_RETRY_WAIT.value, "retry_in": delay}

        self._mark_cloud_failed(task_id, str(exc), exc.code)
        return {"status": ExtractTaskStatus.FAILED.value, "message": str(exc)}

    def _mark_cloud_failed(self, task_id: int, message: str, error_code: str = "") -> None:
        with self._session_provider() as session:
            task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
            if task is None:
                return
            identity, fid, cid = task.identity, task.fid, task.cid
            file_name = task.file_name
            storage = _read_config_json(session, StorageEnum.P115.value, default={}) or {}
            settings = _read_config_json(session, SETTINGS_CONFIG_KEY, default={}) or {}
        if settings.get("failure_policy") == "move_to_failed" and fid:
            failed = storage.get("default_failed_dir") or {}
            parent = str(failed.get("cid") or "0").strip() or "0"
            folder = str(failed.get("path") or "/").strip("/")
            stem = file_name.rsplit(".", 1)[0]
            parts = ([stem] if parent not in ("", "0") else
                     [part for part in folder.split("/") if part] + [stem] if folder else [])
            try:
                target_cid = (self.gateway.execute(P115Priority.P1ActiveTask,
                    lambda client: client.ensure_folder_path(parent, parts)) if parts else "")
                if target_cid:
                    self.gateway.execute(P115Priority.P1ActiveTask,
                        lambda client: client.move_files([fid], target_cid))
            except Exception as exc:
                logger.warning("云解压失败原包移动失败 | task_id={} error={}", task_id, exc)
        with self._session_provider() as session:
            task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
            if task:
                task.status = ExtractTaskStatus.FAILED.value
                task.error_code = error_code
                task.error_message = message
                task.next_poll_at = None
                failed_task = task
            else:
                failed_task = None
        if failed_task is not None:
            logger.warning(
                "115 云解压任务失败 | task_id={}, file={}, code={}, error={}",
                task_id, file_name, error_code, message,
            )
            _notify("115 云解压失败", f"任务「{file_name}」解压失败：{message}", event="failed", task=failed_task,
                    error_code=error_code, error_message=message)

    def _post_process_cloud(self, *, task_id: int, identity: str, file_name: str, fid: str,
                            cid: str, size_bytes: int, sha1: str, output_cid: str,
                            output_path: str) -> dict[str, Any]:
        with self._session_provider() as session:
            settings = _read_config_json(session, SETTINGS_CONFIG_KEY, default={}) or {}
            storage = _read_config_json(session, StorageEnum.P115.value, default={}) or {}
        if bool(settings.get("flatten_single_dir", True)):
            flatten_output_root(gateway=self.gateway, task_id=task_id, identity=identity,
                                file_name=file_name, output_cid=output_cid,
                                session_provider=self._session_provider,
                                priority=P115Priority.P1ActiveTask)
        archive = storage.get("default_archive_dir") or {}
        cleanup = str(settings.get("source_cleanup_policy") or "archive_move")
        result = apply_source_retention(
            gateway=self.gateway, task_id=task_id, identity=identity, file_name=file_name,
            fid=fid, cid=cid, size_bytes=size_bytes, sha1=sha1,
            source_cleanup_policy=cleanup, archive_cid=str(archive.get("cid") or "0"),
            archive_path=str(archive.get("path") or "/"),
            delay_delete_days=int(7 if settings.get("delay_delete_days") is None else settings["delay_delete_days"]),
            session_provider=self._session_provider, now_fn=self._now,
            priority=P115Priority.P1ActiveTask,
        )

        try:
            cd2_path = p115_path_to_cd2_path(output_path, storage.get("mount_mapping"))
            if cd2_path:
                from app.modules.downloadclient.download_watch import refresh_cd2_path

                refresh_cd2_path(cd2_path)
        except Exception as exc:
            logger.warning("云解压后刷新 CD2 失败 | task_id={} error={}", task_id, exc)
        return result

    def next_poll_delay(self) -> float | None:
        """运行中的任务独占名额，排队者无需提前唤醒。无可推进任务时返回 None。"""
        with self._session_provider() as session:
            row = (
                session.query(P115ExtractTask.next_poll_at)
                .filter(P115ExtractTask.status.in_(_POLLABLE))
                .order_by(
                    (P115ExtractTask.status == ExtractTaskStatus.CLOUD_RUNNING.value).desc(),
                    P115ExtractTask.next_poll_at.asc().nulls_first(),
                )
                .first()
            )
        if row is None:
            return None
        if row.next_poll_at is None:
            return 0.0
        return max(0.0, (ensure_utc(row.next_poll_at) - ensure_utc(self._now())).total_seconds())

    def poll_active_tasks(self) -> dict[str, Any]:
        """守卫和定时调度共用非阻塞入口，避免重复轮询与后处理。"""
        if not _SINGLE_FLIGHT_LOCK.acquire(blocking=False):
            return {"started": 0, "completed": 0, "failed": 0}
        try:
            return self._poll_active_tasks()
        finally:
            _SINGLE_FLIGHT_LOCK.release()

    def _poll_active_tasks(self) -> dict[str, Any]:
        with self._session_provider() as session:
            running_tasks = (
                session.query(P115ExtractTask.id, P115ExtractTask.pickcode,
                              P115ExtractTask.file_name, P115ExtractTask.cloud_retries)
                .filter(P115ExtractTask.status == ExtractTaskStatus.CLOUD_RUNNING.value, _due(self._now()))
                .order_by(P115ExtractTask.id.asc())
                .all()
            )

        started = completed = failed = 0
        for tid, pickcode, file_name, retries in running_tasks:
            with self._session_provider() as session:
                journal = (
                    session.query(P115OperationJournal)
                    .filter(
                        P115OperationJournal.task_id == tid,
                        P115OperationJournal.op_type == "extract_start",
                    )
                    .order_by(P115OperationJournal.id.desc())
                    .first()
                )
                extract_id = journal.remote_ref if (journal and journal.remote_ref) else pickcode
                journal_id = journal.id if journal else None
            try:
                poll_res = self.gateway.execute(
                    P115Priority.P1ActiveTask,
                    lambda client, eid=extract_id: client.poll_cloud_extract(eid),
                )
            except (P115CircuitOpenError, P115BudgetExceededError) as exc:
                _notify("115 云解压风控暂停", f"轮询暂停：{exc}", event="circuit_open", error_message=str(exc))
                break
            except P115RemoteError as exc:
                if exc.code == "990009" or "密码" in str(exc):
                    poll_res = {"status": "need_password", "error_code": "990009", "error_message": str(exc)}
                else:
                    result = self._handle_cloud_retry_or_fail(tid, exc, retries)
                    failed += int(result["status"] == ExtractTaskStatus.FAILED.value)
                    continue
            except Exception as exc:
                logger.exception("云解压轮询异常 | task_id={}", tid)
                self._mark_cloud_failed(tid, str(exc))
                failed += 1
                continue

            status = poll_res.get("status")
            with self._session_provider() as session:
                task = session.query(P115ExtractTask).filter(P115ExtractTask.id == tid).first()
                if not task or task.status != ExtractTaskStatus.CLOUD_RUNNING.value:
                    continue
                next_id = poll_res.get("next_extract_id")
                if next_id and journal_id is not None:
                    # 与 next_poll_at 一起提交，重启后直接查询目标目录解压进度。
                    session.query(P115OperationJournal).filter_by(
                        id=journal_id, task_id=tid, remote_ref=extract_id,
                    ).update({"remote_ref": str(next_id)})
                if status == "completed":
                    task.status = ExtractTaskStatus.COMPLETED.value
                    task.error_code = ""
                    task.error_message = ""
                    task.next_poll_at = None
                    completed_info = (
                        task.id,
                        task.identity,
                        task.file_name,
                        task.fid,
                        task.cid,
                        int(task.size_bytes or 0),
                        str(task.sha1 or ""),
                        str(task.route_decision or "cloud"),
                        str(task.source_type or "cloud_scan"),
                        str(task.output_cid or ""),
                        str(task.output_path or ""),
                    )
                    completed += 1
                elif status == "need_password":
                    task.is_encrypted = True
                    task.status = ExtractTaskStatus.NEED_PASSWORD.value
                    task.error_code = str(poll_res.get("error_code") or "990009")
                    task.error_message = str(poll_res.get("error_message") or "需要解压密码")
                    task.next_poll_at = None
                    logger.warning("115 云解压轮询发现需要密码 | task_id={}, file={}", tid, file_name)
                    _notify("115 云解压需密码", f"任务「{file_name}」需要解压密码，请在解印阁补充后重试。", event="need_password", task=task)
                elif status == "failed":
                    err_code = str(poll_res.get("error_code") or "")
                    err_msg = str(poll_res.get("error_message") or "云解压失败")
                    failed += 1
                else:
                    task.next_poll_at = self._now() + timedelta(seconds=RETRY_BACKOFF_SECONDS[0])
                    completed_info = None

            if status == "failed":
                self._mark_cloud_failed(tid, err_msg, err_code)

            if status == "completed" and completed_info is not None:
                (
                    c_tid,
                    c_identity,
                    c_name,
                    c_fid,
                    c_cid,
                    c_size,
                    c_sha1,
                    c_route,
                    c_src_type,
                    c_out_cid,
                    c_out_path,
                ) = completed_info
                try:
                    self._post_process_cloud(
                        task_id=c_tid, identity=c_identity, file_name=c_name, fid=c_fid,
                        cid=c_cid, size_bytes=c_size, sha1=c_sha1, output_cid=c_out_cid,
                        output_path=c_out_path,
                    )
                except Exception as exc:
                    logger.warning("云解压后处理失败 | task_id={} error={}", c_tid, exc)
                logger.info(
                    "115 云解压任务完成 | task_id={}, file={}, output_path={}",
                    c_tid, c_name, c_out_path,
                )
                _notify(
                    "115 云解压完成",
                    f"任务「{c_name}」已解压至：{c_out_path}",
                    event="completed", task={"file_name": c_name, "output_path": c_out_path, "size_bytes": c_size},
                )

        # 轮询可能刚释放名额，也可能仍有未到轮询时间的任务占用名额。
        with self._session_provider() as session:
            candidate = None
            if not _cloud_busy(session):
                candidate = (
                    session.query(P115ExtractTask.id)
                    .filter(P115ExtractTask.status.in_(_STARTABLE), _due(self._now()))
                    .order_by(P115ExtractTask.id.asc())
                    .first()
                )
        if candidate is not None:
            result = self.start_cloud_extract_task(candidate.id, priority=P115Priority.P1ActiveTask)
            started = int(result["status"] == ExtractTaskStatus.CLOUD_RUNNING.value)
            failed += int(result["status"] == ExtractTaskStatus.FAILED.value)
        return {"started": started, "completed": completed, "failed": failed}

    def delete_task(self, task_id: int, *, ignore: bool = True) -> dict[str, Any]:
        """删除任务记录，默认同时写入 `p115_archive_ignore` 防止重扫复活。"""
        with self._session_provider() as session:
            task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
            if task is None:
                return {"deleted": False, "reason": "not_found"}
            if ignore and task.identity:
                existing_ignore = (
                    session.query(P115ArchiveIgnore)
                    .filter(P115ArchiveIgnore.identity == task.identity)
                    .first()
                )
                if existing_ignore is None:
                    session.add(
                        P115ArchiveIgnore(
                            identity=task.identity,
                            reason="user_deleted",
                            file_name=task.file_name,
                        )
                    )
            session.query(P115OperationJournal).filter(P115OperationJournal.task_id == task_id).delete()
            session.delete(task)
            return {"deleted": True, "ignored": bool(ignore)}

    def retry_task(self, task_id: int, password: Optional[str] = None) -> dict[str, Any]:
        with self._session_provider() as session:
            task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
            if task is None:
                return {"ok": False, "message": "任务不存在"}
            if task.status in ACTIVE_STATUSES:
                return {"ok": False, "message": "任务正在排队或运行中，请勿重复启动"}
            text = str(password or "").strip()
            if text:
                items = list(dict.fromkeys([text, *_load_passwords(session)]))
                write_config_json(session, PASSWORDS_CONFIG_KEY, {"items": [encrypt_secret(item) for item in items]})
                task.is_encrypted = True
            task.status = ExtractTaskStatus.DISCOVERED.value
            task.error_code = ""
            task.error_message = ""
            task.next_poll_at = None
        return {"ok": True, "status": ExtractTaskStatus.DISCOVERED.value}

    def cancel_task(self, task_id: int) -> dict[str, Any]:
        with self._session_provider() as session:
            task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
            if task is None:
                return {"ok": False, "message": "任务不存在"}
            if task.status in ACTIVE_STATUSES or task.status in (
                ExtractTaskStatus.DISCOVERED.value,
                ExtractTaskStatus.WAITING_VOLUMES.value,
                ExtractTaskStatus.CLOUD_RETRY_WAIT.value,
                ExtractTaskStatus.NEED_PASSWORD.value,
            ):
                task.status = ExtractTaskStatus.CANCELLED.value
                task.next_poll_at = None
                return {"ok": True, "status": task.status}
            return {"ok": False, "message": f"当前状态 {task.status} 无法取消"}


p115ArchiveService = P115ArchiveService()
