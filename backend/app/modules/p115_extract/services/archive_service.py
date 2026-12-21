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
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from sqlalchemy.orm import Session

from app.core.database import session_scope
from app.core.secret_box import decrypt_secret, is_encrypted_secret
from app.enums import StorageEnum
from app.models.config import Config
from app.models.p115_archive_ignore import P115ArchiveIgnore
from app.models.p115_extract_task import P115ExtractTask
from app.models.p115_operation_journal import P115OperationJournal
from app.modules.notification.manager import pushManager
from app.modules.p115_extract.adapter.client import P115RemoteError
from app.modules.p115_extract.adapter.gateway import P115Gateway, P115Priority, p115Gateway
from app.modules.p115_extract.adapter.governor import P115BudgetExceededError, P115CircuitOpenError
from app.modules.p115_extract.domain.paths import (
    build_output_path,
    build_output_relative_parts,
    extract_embedded_passwords,
)
from app.modules.p115_extract.domain.state import ACTIVE_STATUSES, ExtractTaskStatus
from app.modules.p115_extract.domain.volumes import group_remote_volumes
from app.modules.p115_extract.engine.router import (
    DEFAULT_CLOUD_PASSWORD_LIMIT,
    DEFAULT_MAX_CLOUD_SIZE_GB,
    ROUTE_LOCAL_7ZZ,
    decide_route,
)
from app.modules.p115_extract.services.fallback_service import p115FallbackService, run_post_process_pipeline
from app.utils.log import logger

SETTINGS_CONFIG_KEY = "P115Extract.settings"
PASSWORDS_CONFIG_KEY = "P115Extract.passwords"
MAX_CLOUD_PASSWORD_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = (15, 60, 180, 300)
_SINGLE_FLIGHT_LOCK = threading.Lock()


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


def _load_passwords(session: Session) -> list[str]:
    raw = _read_config_json(session, PASSWORDS_CONFIG_KEY, default={})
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


def _notify(title: str, message: str) -> None:
    try:
        pushManager.send(message=message, title=title)
    except Exception as exc:
        logger.warning(f"115 云解压通知发送失败 | title={title}, error={exc}")


def _resolve_target_for_source(
    storage_cfg: dict[str, Any],
    settings_cfg: dict[str, Any],
    source_id: str,
) -> tuple[str, str]:
    """解析某来源目录最终生效的输出根目录 `(cid, path)`。"""
    overrides = settings_cfg.get("source_output_overrides") or {}
    if isinstance(overrides, dict):
        override = overrides.get(source_id)
        if isinstance(override, dict) and str(override.get("cid") or "").strip():
            return str(override["cid"]).strip(), str(override.get("path") or "/")
    default_out = storage_cfg.get("default_output_dir") or {}
    return str(default_out.get("cid") or "0"), str(default_out.get("path") or "/")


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
    ) -> dict[str, Any]:
        """扫描解压插件已勾选的系统级受管来源目录（可选仅定向扫描指定 `source_ids`）。"""
        with self._session_provider() as session:
            storage_cfg = _read_config_json(session, StorageEnum.P115.value, default={}) or {}
            settings_cfg = _read_config_json(session, SETTINGS_CONFIG_KEY, default={}) or {}
            managed_sources = storage_cfg.get("managed_sources") or []
            enabled_ids = set(str(x) for x in (settings_cfg.get("enabled_source_ids") or []))
            if source_ids is not None:
                target_filter = set(str(x) for x in source_ids if str(x).strip())
                enabled_ids = enabled_ids & target_filter
            targets = [s for s in managed_sources if isinstance(s, dict) and str(s.get("id") or "") in enabled_ids and str(s.get("cid") or "").strip()]
            if not targets:
                return {"scanned_sources": 0, "created": 0, "ignored": 0, "waiting_volumes": 0}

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

        for src in targets:
            src_cid = str(src["cid"]).strip()
            src_id = str(src.get("id") or src_cid)
            out_cid, out_path = _resolve_target_for_source(storage_cfg, settings_cfg, src_id)
            use_date_subdir = bool(settings_cfg.get("use_date_subdir", True))
            try:
                files = self.gateway.execute(
                    priority,
                    lambda client, c=src_cid: client.list_files(c, offset=0, limit=115),
                )
            except (P115CircuitOpenError, P115BudgetExceededError) as exc:
                _notify("115 云解压风控暂停", f"目录扫描已暂停：{exc}")
                return {
                    "scanned_sources": scanned_sources,
                    "created": created,
                    "ignored": ignored,
                    "waiting_volumes": waiting,
                    "error": str(exc),
                }
            scanned_sources += 1
            groups = group_remote_volumes(files)

            with self._session_provider() as session:
                pwd_count = len(_load_passwords(session))
                max_cloud_size_gb = float(settings_cfg.get("max_cloud_size_gb") or DEFAULT_MAX_CLOUD_SIZE_GB)
                cloud_password_limit = int(
                    settings_cfg.get("cloud_password_limit")
                    if settings_cfg.get("cloud_password_limit") is not None
                    else DEFAULT_CLOUD_PASSWORD_LIMIT
                )
                for grp in groups:
                    if grp.identity in ignored_set:
                        ignored += 1
                        continue
                    if grp.identity in existing_set:
                        continue
                    decision = decide_route(
                        grp.name,
                        size_bytes=grp.total_size,
                        is_multipart=(grp.family != "single"),
                        password_count=pwd_count,
                        max_cloud_size_gb=max_cloud_size_gb,
                        cloud_password_limit=cloud_password_limit,
                        known_encrypted=False if pwd_count == 0 else None,
                    )
                    if not grp.complete:
                        status = ExtractTaskStatus.WAITING_VOLUMES.value
                        waiting += 1
                    elif decision.route == ROUTE_LOCAL_7ZZ:
                        policy = str(settings_cfg.get("failure_policy") or "confirm_local").strip()
                        status = (
                            ExtractTaskStatus.LOCAL_QUEUED.value
                            if policy == "auto_local"
                            else ExtractTaskStatus.AWAITING_CONFIRM.value
                        )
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
                        route_decision=decision.route,
                        output_cid=out_cid,
                        output_path=target_path,
                        error_message=grp.missing_reason or (decision.reason if decision.route == ROUTE_LOCAL_7ZZ else ""),
                    )
                    session.add(task)
                    session.flush()
                    _record_journal(
                        session,
                        task_id=task.id,
                        op_key=f"{grp.identity}:route:init",
                        op_type="route_decision",
                        state="completed",
                        payload={"route": decision.route, "reason": decision.reason},
                    )
                    existing_set.add(grp.identity)
                    created += 1

        return {
            "scanned_sources": scanned_sources,
            "created": created,
            "ignored": ignored,
            "waiting_volumes": waiting,
        }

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
                task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
                if task is None:
                    return {"status": "not_found", "message": "任务不存在"}
                if task.status in (
                    ExtractTaskStatus.COMPLETED.value,
                    ExtractTaskStatus.CANCELLED.value,
                ):
                    return {"status": task.status, "message": "任务已结束"}

                settings_cfg = _read_config_json(session, SETTINGS_CONFIG_KEY, default={}) or {}
                use_date_subdir = bool(settings_cfg.get("use_date_subdir", True))
                password_book = _load_passwords(session)
                embedded = extract_embedded_passwords(task.file_name, task.output_path)
                candidates = list(dict.fromkeys([*embedded, *password_book]))[:MAX_CLOUD_PASSWORD_ATTEMPTS]
                base_output_cid = task.output_cid or "0"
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
                    if task:
                        task.output_cid = target_cid
                        task.status = ExtractTaskStatus.CLOUD_QUEUED.value

                # 2. 若有候选密码则逐个尝试（最多 3 个），无候选则以空密码发起
                attempt_list = candidates if (task and task.is_encrypted and candidates) else [""]
                if not attempt_list:
                    attempt_list = [""]

                last_error: Optional[P115RemoteError] = None
                extract_id = ""
                attempts_used = 0
                for idx, pwd in enumerate(attempt_list[:MAX_CLOUD_PASSWORD_ATTEMPTS]):
                    attempts_used = idx + 1
                    try:
                        res = self.gateway.execute(
                            priority,
                            lambda client, pc=pickcode, oc=target_cid, pw=pwd: client.start_cloud_extract(pc, oc, pw),
                        )
                        extract_id = str(res.get("extract_id") or pickcode)
                        last_error = None
                        break
                    except P115RemoteError as exc:
                        last_error = exc
                        if exc.code in ("990009",) or "密码" in str(exc):
                            continue
                        raise

                with self._session_provider() as session:
                    task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
                    if task is None:
                        return {"status": "not_found"}
                    task.password_attempts = int(task.password_attempts or 0) + (attempts_used if any(attempt_list) else 0)
                    if last_error is not None:
                        task.is_encrypted = True
                        task.status = ExtractTaskStatus.NEED_PASSWORD.value
                        task.error_code = last_error.code
                        task.error_message = "解压密码未命中（已尝试前 3 个候选密码），请补充密码后重试"
                        _notify("115 云解压需人工确认", f"任务「{task.file_name}」需要补充解压密码。")
                        return {"status": task.status, "message": task.error_message}

                    task.status = ExtractTaskStatus.CLOUD_RUNNING.value
                    task.error_code = ""
                    task.error_message = ""
                    task.next_poll_at = self._now() + timedelta(seconds=RETRY_BACKOFF_SECONDS[0])
                    _record_journal(
                        session,
                        task_id=task_id,
                        op_key=f"{identity}:extract:{extract_id}",
                        op_type="extract_start",
                        state="running",
                        remote_ref=extract_id,
                        payload={"fid": fid, "cid": cid, "size": size_bytes, "sha1": sha1, "output_cid": target_cid},
                    )
                    return {"status": task.status, "extract_id": extract_id, "output_cid": target_cid}

            except (P115CircuitOpenError, P115BudgetExceededError) as exc:
                with self._session_provider() as session:
                    task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
                    if task:
                        task.status = ExtractTaskStatus.CLOUD_RETRY_WAIT.value
                        task.error_message = str(exc)
                        task.next_poll_at = self._now() + timedelta(seconds=RETRY_BACKOFF_SECONDS[-1])
                _notify("115 云解压风控暂停", f"任务暂停：{exc}")
                return {"status": ExtractTaskStatus.CLOUD_RETRY_WAIT.value, "message": str(exc)}
            except P115RemoteError as exc:
                return self._handle_cloud_retry_or_fail(task_id, exc, cloud_retries)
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
                return {"status": ExtractTaskStatus.CLOUD_RETRY_WAIT.value, "retry_in": delay}

        return p115FallbackService.handle_cloud_failure(task_id, str(exc), error_code=exc.code)

    def poll_active_tasks(self) -> dict[str, Any]:
        """推进所有待执行/轮询中的云解压任务（供定时任务 `p115_extract_poll` 调用）。"""
        now = self._now()
        with self._session_provider() as session:
            tasks = (
                session.query(P115ExtractTask)
                .filter(
                    P115ExtractTask.status.in_(
                        [
                            ExtractTaskStatus.DISCOVERED.value,
                            ExtractTaskStatus.CLOUD_RETRY_WAIT.value,
                            ExtractTaskStatus.CLOUD_RUNNING.value,
                        ]
                    )
                )
                .order_by(P115ExtractTask.id.asc())
                .all()
            )
            task_ids_to_start = [
                t.id
                for t in tasks
                if t.status in (ExtractTaskStatus.DISCOVERED.value, ExtractTaskStatus.CLOUD_RETRY_WAIT.value)
                and (t.next_poll_at is None or t.next_poll_at <= now)
            ]
            running_tasks = [
                (t.id, t.identity, t.pickcode, t.file_name, int(t.cloud_retries or 0))
                for t in tasks
                if t.status == ExtractTaskStatus.CLOUD_RUNNING.value
                and (t.next_poll_at is None or t.next_poll_at <= now)
            ]

        started = 0
        completed = 0
        failed = 0

        for tid in task_ids_to_start[:1]:
            res = self.start_cloud_extract_task(tid, priority=P115Priority.P1ActiveTask)
            if res.get("status") == ExtractTaskStatus.CLOUD_RUNNING.value:
                started += 1

        for tid, _identity, pickcode, file_name, retries in running_tasks:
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
            try:
                poll_res = self.gateway.execute(
                    P115Priority.P1ActiveTask,
                    lambda client, eid=extract_id: client.poll_cloud_extract(eid),
                )
            except (P115CircuitOpenError, P115BudgetExceededError) as exc:
                _notify("115 云解压风控暂停", f"轮询暂停：{exc}")
                break
            except P115RemoteError as exc:
                self._handle_cloud_retry_or_fail(tid, exc, retries)
                failed += 1
                continue

            status = poll_res.get("status")
            with self._session_provider() as session:
                task = session.query(P115ExtractTask).filter(P115ExtractTask.id == tid).first()
                if not task:
                    continue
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
                    _notify("115 云解压需密码", f"任务「{file_name}」需要解压密码，请在解印阁补充后重试。")
                elif status == "failed":
                    err_code = str(poll_res.get("error_code") or "")
                    err_msg = str(poll_res.get("error_message") or "云解压失败")
                    failed += 1
                    p115FallbackService.handle_cloud_failure(tid, err_msg, error_code=err_code)
                else:
                    task.next_poll_at = self._now() + timedelta(seconds=RETRY_BACKOFF_SECONDS[0])
                    completed_info = None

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
                post_summary = run_post_process_pipeline(
                    gateway=self.gateway,
                    session_provider=self._session_provider,
                    task_id=c_tid,
                    identity=c_identity,
                    file_name=c_name,
                    fid=c_fid,
                    cid=c_cid,
                    size_bytes=c_size,
                    sha1=c_sha1,
                    route_decision=c_route,
                    source_type=c_src_type,
                    output_cid=c_out_cid,
                    output_path=c_out_path,
                    now_fn=self._now,
                    priority=P115Priority.P1ActiveTask,
                )
                _notify(
                    "115 云解压完成",
                    f"任务「{c_name}」已解压至：{c_out_path}"
                    + (f"（清单 {post_summary['manifest_id']}）" if post_summary.get("manifest_id") else ""),
                )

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

    def retry_task(self, task_id: int) -> dict[str, Any]:
        with self._session_provider() as session:
            task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
            if task is None:
                return {"ok": False, "message": "任务不存在"}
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
                ExtractTaskStatus.AWAITING_CONFIRM.value,
            ):
                task.status = ExtractTaskStatus.CANCELLED.value
                task.next_poll_at = None
                return {"ok": True, "status": task.status}
            return {"ok": False, "message": f"当前状态 {task.status} 无法取消"}


p115ArchiveService = P115ArchiveService()
