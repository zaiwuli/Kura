"""115 云解压本地 7zzs 兜底与 `confirm_local` 人工放行服务（Phase 2）。

特性：
- 策略三态分流：`confirm_local` / `auto_local` / `move_failed`
- 经 `p115Gateway` 获取下载直链并使用 `requests` 流式下载至系统级 `Storage.p115.local_temp_dir`
- 调用 `extract_worker.run_local_extract` 串行安全解压（字典上限 / 路径穿越拦截 / stdin 传密 / staging 熔断）
- 将解压产物上传回传至目标 115 目录（`YYYY-MM-DD/<stem>/`）
- `try/finally` 强制清理本地临时目录，零残留
- 将 `name_mapping` 与路由决策原因记录到 `p115_operation_journal` 供前端详情展示
"""

from __future__ import annotations

import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import requests
from sqlalchemy.orm import Session

from app.core.database import session_scope
from app.core.secret_box import decrypt_secret, is_encrypted_secret
from app.enums import StorageEnum
from app.models.config import Config
from app.models.p115_extract_task import P115ExtractTask
from app.models.p115_operation_journal import P115OperationJournal
from app.modules.notification.manager import pushManager
from app.modules.p115_extract.adapter.client import P115RemoteError
from app.modules.p115_extract.adapter.gateway import P115Gateway, P115Priority, p115Gateway
from app.modules.p115_extract.adapter.governor import P115BudgetExceededError, P115CircuitOpenError
from app.modules.p115_extract.domain.paths import build_output_relative_parts, extract_embedded_passwords
from app.modules.p115_extract.domain.state import ExtractTaskStatus
from app.modules.p115_extract.domain.volumes import RemoteFileEntry, group_remote_volumes
from app.modules.p115_extract.engine.extract_worker import (
    DEFAULT_MAX_DICT_MB,
    DEFAULT_MAX_STAGING_GB,
    run_local_extract,
)
from app.modules.p115_extract.engine.router import (
    DEFAULT_CLOUD_PASSWORD_LIMIT,
    DEFAULT_MAX_CLOUD_SIZE_GB,
    ROUTE_LOCAL_7ZZ,
)
from app.modules.p115_extract.services.cloud_flatten import flatten_output_root
from app.modules.p115_extract.services.handoff import DEFAULT_HANDOFF_DIR, write_handoff_manifest
from app.modules.p115_extract.services.output_cleanup import cleanup_output_dir
from app.modules.p115_extract.services.retention import DEFAULT_DELETE_DELAY_HOURS, apply_source_retention
from app.utils.log import logger

SETTINGS_CONFIG_KEY = "P115Extract.settings"
PASSWORDS_CONFIG_KEY = "P115Extract.passwords"
DEFAULT_LOCAL_TEMP_DIR = "/tmp/kura-p115-extract"
_GIB = 1024 * 1024 * 1024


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


def stream_download_file(url: str, target_path: Path, *, timeout: int = 1800) -> int:
    """使用 `requests` 流式下载远端文件到本地临时路径。"""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with requests.get(url, stream=True, timeout=timeout) as resp:
        resp.raise_for_status()
        with target_path.open("wb") as fp:
            for chunk in resp.iter_content(chunk_size=1024 * 1024):
                if chunk:
                    fp.write(chunk)
                    total += len(chunk)
    return total


def run_post_process_pipeline(
    *,
    gateway: P115Gateway,
    session_provider: Callable,
    task_id: int,
    identity: str,
    file_name: str,
    fid: str,
    cid: str,
    size_bytes: int,
    sha1: str,
    route_decision: str,
    source_type: str,
    output_cid: str,
    output_path: str,
    work_path: str = "",
    files: Optional[list[str]] = None,
    name_mapping: Optional[dict[str, str]] = None,
    now_fn: Callable[[], datetime] = _utcnow,
    priority: P115Priority = P115Priority.P1ActiveTask,
    handoff_dir: Path | str = DEFAULT_HANDOFF_DIR,
) -> dict[str, Any]:
    """统一后处理流水线：云端拍平 → 垃圾后缀清理 → 原包保留策略 → handoff/v1 清单。"""
    with session_provider() as session:
        settings_cfg = _read_config_json(session, SETTINGS_CONFIG_KEY, default={}) or {}
        storage_cfg = _read_config_json(session, StorageEnum.P115.value, default={}) or {}

    flatten_enabled = bool(settings_cfg.get("flatten_enabled", True))
    cleanup_exts = settings_cfg.get("cleanup_extensions") or []
    source_policy = str(settings_cfg.get("source_policy") or "archive").strip()
    archive_dir = storage_cfg.get("default_archive_dir") or {}
    archive_cid = str(archive_dir.get("cid") or "0").strip()
    delete_approved = bool(settings_cfg.get("delete_approved", False))
    delete_delay_hours = int(
        settings_cfg.get("delete_delay_hours")
        if settings_cfg.get("delete_delay_hours") is not None
        else DEFAULT_DELETE_DELAY_HOURS
    )

    summary: dict[str, Any] = {
        "flatten": None,
        "cleanup": None,
        "retention": None,
        "manifest_id": "",
    }

    if flatten_enabled and output_cid and output_cid != "0":
        try:
            summary["flatten"] = flatten_output_root(
                gateway=gateway,
                task_id=task_id,
                identity=identity,
                file_name=file_name,
                output_cid=output_cid,
                session_provider=session_provider,
                priority=priority,
            )
        except Exception as exc:
            logger.warning(f"云端套娃拍平失败（不阻断任务完成）| task_id={task_id}, error={exc}")
            summary["flatten"] = {"ok": False, "error": str(exc)}

    if cleanup_exts and output_cid and output_cid != "0":
        try:
            summary["cleanup"] = cleanup_output_dir(
                gateway=gateway,
                task_id=task_id,
                identity=identity,
                output_cid=output_cid,
                extensions=list(cleanup_exts),
                session_provider=session_provider,
                priority=priority,
            )
        except Exception as exc:
            logger.warning(f"垃圾后缀清理失败（不阻断任务完成）| task_id={task_id}, error={exc}")
            summary["cleanup"] = {"ok": False, "error": str(exc)}

    try:
        summary["retention"] = apply_source_retention(
            gateway=gateway,
            task_id=task_id,
            identity=identity,
            file_name=file_name,
            fid=fid,
            cid=cid,
            size_bytes=size_bytes,
            sha1=sha1,
            source_policy=source_policy,
            archive_cid=archive_cid,
            delete_approved=delete_approved,
            delete_delay_hours=delete_delay_hours,
            session_provider=session_provider,
            now_fn=now_fn,
            priority=priority,
        )
    except Exception as exc:
        logger.warning(f"原包保留策略执行失败（不阻断任务完成）| task_id={task_id}, error={exc}")
        summary["retention"] = {"ok": False, "error": str(exc)}

    try:
        manifest = write_handoff_manifest(
            task_id=task_id,
            identity=identity,
            file_name=file_name,
            route_decision=route_decision,
            output_cid=output_cid,
            output_path=output_path,
            source_type=source_type,
            work_path=work_path,
            files=files,
            name_mapping=name_mapping,
            postprocess=summary,
            base_dir=handoff_dir,
            now=now_fn(),
        )
        summary["manifest_id"] = manifest.get("manifest_id", "")
    except Exception as exc:
        logger.warning(f"写入 handoff/v1 清单失败 | task_id={task_id}, error={exc}")

    return summary


class P115FallbackService:
    """本地 7zzs 兜底回传与 `confirm_local` 策略分流服务。"""

    def __init__(
        self,
        *,
        gateway: Optional[P115Gateway] = None,
        session_provider: Optional[Callable] = None,
        now_fn: Callable[[], datetime] = _utcnow,
        downloader: Callable[[str, Path], int] = stream_download_file,
    ) -> None:
        self.gateway = gateway or p115Gateway
        self._session_provider = session_provider or session_scope
        self._now = now_fn
        self._downloader = downloader

    def handle_cloud_failure(
        self,
        task_id: int,
        reason: str,
        *,
        error_code: str = "",
        priority: P115Priority = P115Priority.P1ActiveTask,
    ) -> dict[str, Any]:
        """云解压失败或初始路由命中本地兜底时，按策略三态分流。"""
        with self._session_provider() as session:
            task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
            if task is None:
                return {"status": "not_found", "message": "任务不存在"}
            settings_cfg = _read_config_json(session, SETTINGS_CONFIG_KEY, default={}) or {}
            storage_cfg = _read_config_json(session, StorageEnum.P115.value, default={}) or {}
            policy = str(settings_cfg.get("failure_policy") or "confirm_local").strip()
            file_name = task.file_name
            fid = task.fid
            identity = task.identity
            failed_dir = storage_cfg.get("default_failed_dir") or {}
            failed_cid = str(failed_dir.get("cid") or "0").strip()

            task.error_code = str(error_code or "")
            task.error_message = str(reason or "云解压失败")
            task.next_poll_at = None

            if policy == "auto_local":
                task.route_decision = ROUTE_LOCAL_7ZZ
                task.status = ExtractTaskStatus.LOCAL_QUEUED.value
                _record_journal(
                    session,
                    task_id=task_id,
                    op_key=f"{identity}:route:auto_local",
                    op_type="route_decision",
                    state="completed",
                    payload={"route": ROUTE_LOCAL_7ZZ, "reason": reason, "policy": "auto_local"},
                )
                return {"status": task.status, "policy": "auto_local", "route_decision": ROUTE_LOCAL_7ZZ}

            if policy == "move_failed":
                task.status = ExtractTaskStatus.FAILED.value
            else:
                task.route_decision = ROUTE_LOCAL_7ZZ
                task.status = ExtractTaskStatus.AWAITING_CONFIRM.value
                _record_journal(
                    session,
                    task_id=task_id,
                    op_key=f"{identity}:route:confirm_local",
                    op_type="route_decision",
                    state="waiting_confirm",
                    payload={"route": ROUTE_LOCAL_7ZZ, "reason": reason, "policy": "confirm_local"},
                )
                _notify(
                    "115 解压待人工确认",
                    f"任务「{file_name}」建议切换本地 7zzs 解压：{reason}",
                )
                return {"status": task.status, "policy": "confirm_local", "route_decision": ROUTE_LOCAL_7ZZ}

        # move_failed：若系统级失败隔离目录已配置，则尝试移动原包
        moved = False
        if failed_cid and failed_cid != "0" and fid:
            try:
                self.gateway.execute(priority, lambda client: client.move_files([fid], failed_cid))
                moved = True
            except Exception as exc:
                logger.warning(f"移动失败隔离目录异常 | task_id={task_id}, error={exc}")
        _notify(
            "115 云解压已失败",
            f"任务「{file_name}」已失败（{'已移入隔离目录' if moved else '未配置隔离目录'}）：{reason}",
        )
        return {"status": ExtractTaskStatus.FAILED.value, "policy": "move_failed", "moved": moved}

    def confirm_local(self, task_id: int) -> dict[str, Any]:
        """人工放行等待确认的任务转入本地 7zzs 队列执行。"""
        with self._session_provider() as session:
            task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
            if task is None:
                return {"ok": False, "message": "任务不存在"}
            if task.status not in (
                ExtractTaskStatus.AWAITING_CONFIRM.value,
                ExtractTaskStatus.NEED_PASSWORD.value,
                ExtractTaskStatus.FAILED.value,
                ExtractTaskStatus.DISCOVERED.value,
            ):
                return {"ok": False, "message": f"当前状态 {task.status} 不允许切换本地 7zzs 解压"}
            task.status = ExtractTaskStatus.LOCAL_QUEUED.value
            task.route_decision = ROUTE_LOCAL_7ZZ
            task.error_code = ""
            task.error_message = ""
            task.next_poll_at = None
            _record_journal(
                session,
                task_id=task_id,
                op_key=f"{task.identity}:confirm_local:{int(self._now().timestamp())}",
                op_type="confirm_local",
                state="queued",
                payload={"route": ROUTE_LOCAL_7ZZ, "confirmed_by": "user"},
            )
            return {
                "ok": True,
                "status": task.status,
                "route_decision": task.route_decision,
            }

    def execute_local_fallback(
        self,
        task_id: int,
        *,
        priority: P115Priority = P115Priority.P1ActiveTask,
    ) -> dict[str, Any]:
        """执行单个本地 7zzs 兜底任务：下载 → 安全解压 → 回传 115 → `finally` 清理。"""
        with self._session_provider() as session:
            task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
            if task is None:
                return {"ok": False, "status": "not_found", "message": "任务不存在"}
            storage_cfg = _read_config_json(session, StorageEnum.P115.value, default={}) or {}
            settings_cfg = _read_config_json(session, SETTINGS_CONFIG_KEY, default={}) or {}
            local_temp_root = Path(str(storage_cfg.get("local_temp_dir") or DEFAULT_LOCAL_TEMP_DIR))
            max_dict_mb = float(settings_cfg.get("max_dict_mb") or DEFAULT_MAX_DICT_MB)
            max_staging_gb = float(settings_cfg.get("max_staging_gb") or DEFAULT_MAX_STAGING_GB)
            use_date_subdir = bool(settings_cfg.get("use_date_subdir", True))
            password_book = _load_passwords(session)
            embedded = extract_embedded_passwords(task.file_name, task.output_path)
            candidates = list(dict.fromkeys([*embedded, *password_book]))
            pickcode = task.pickcode
            fid = task.fid
            cid = task.cid
            size_bytes = int(task.size_bytes or 0)
            sha1 = str(task.sha1 or "")
            file_name = task.file_name
            identity = task.identity
            source_type = task.source_type
            output_path = task.output_path
            base_output_cid = task.output_cid or "0"
            rel_parts = build_output_relative_parts(
                file_name,
                use_date_subdir=use_date_subdir,
                now=self._now(),
            )
            task.status = ExtractTaskStatus.LOCAL_RUNNING.value
            task.route_decision = ROUTE_LOCAL_7ZZ
            task.error_code = ""
            task.error_message = ""

        work_dir = local_temp_root / f"task-{task_id}"
        download_dir = work_dir / "download"
        extract_dir = work_dir / "extracted"
        archive_path = download_dir / (os.path.basename(file_name) or f"archive-{task_id}.bin")

        try:
            # 1. 多分卷兄弟卷发现与全量流式下载至同一临时目录
            volume_entries: list[RemoteFileEntry] = []
            if cid and cid != "0":
                try:
                    dir_files = self.gateway.execute(
                        priority,
                        lambda client, c=cid: client.list_files(c, offset=0, limit=500),
                    )
                    groups = group_remote_volumes(dir_files)
                    for grp in groups:
                        if (
                            any(p.fid == fid or p.pickcode == pickcode for p in grp.parts)
                            or grp.name.casefold() == file_name.casefold()
                        ):
                            volume_entries = list(grp.parts)
                            break
                except Exception as scan_exc:
                    logger.warning(f"本地兜底扫描兄弟分卷失败，回退单卷下载 | task_id={task_id}, error={scan_exc}")

            if volume_entries and len(volume_entries) > 1:
                download_dir.mkdir(parents=True, exist_ok=True)
                downloaded_paths: list[Path] = []
                for vol in volume_entries:
                    if not vol.pickcode:
                        raise P115RemoteError(
                            f"分卷「{vol.name}」(fid={vol.fid}) 缺少 pickcode，已中止下载以避免重复下载首卷"
                        )
                    vol_pc = vol.pickcode
                    dl_url = self.gateway.execute(
                        priority,
                        lambda client, pc=vol_pc: client.get_download_url(pc),
                    )
                    part_path = download_dir / (os.path.basename(vol.name) or f"part-{vol.fid}.bin")
                    self._downloader(dl_url, part_path)
                    downloaded_paths.append(part_path)
                # 解压入口取首卷
                archive_path = downloaded_paths[0]
            else:
                dl_url = self.gateway.execute(
                    priority,
                    lambda client, pc=pickcode: client.get_download_url(pc),
                )
                self._downloader(dl_url, archive_path)

            # 2. 本地 7zzs 安全解压（先空密码，如失败再依次尝试候选密码）
            attempt_passwords = [""] + [p for p in candidates if p]
            last_result = None
            for pwd in attempt_passwords:
                if extract_dir.exists():
                    shutil.rmtree(extract_dir, ignore_errors=True)
                res = run_local_extract(
                    archive_path,
                    extract_dir,
                    password=pwd,
                    max_dict_mb=max_dict_mb,
                    max_staging_bytes=int(max_staging_gb * _GIB),
                )
                last_result = res
                if res.ok:
                    break
                # 安全红线命中（字典超限、路径穿越、空间不足）不重试密码
                if any(k in res.error_message for k in ("字典大小", "安全风险", "可用空间不足", "超过安全上限")):
                    break

            if last_result is None or not last_result.ok:
                err_msg = last_result.error_message if last_result else "本地 7zzs 解压失败"
                with self._session_provider() as session:
                    task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
                    if task:
                        task.status = ExtractTaskStatus.FAILED.value
                        task.error_message = err_msg
                _notify("本地 7zzs 解压失败", f"任务「{file_name}」失败：{err_msg}")
                return {"ok": False, "status": ExtractTaskStatus.FAILED.value, "message": err_msg}

            # 3. 上传回传至 115 目标目录（YYYY-MM-DD/<stem>/）
            target_cid = self.gateway.execute(
                priority,
                lambda client: client.ensure_folder_path(base_output_cid, rel_parts),
            )
            uploaded_count = 0
            for dirpath, _dirnames, filenames in os.walk(extract_dir):
                rel_dir = Path(dirpath).relative_to(extract_dir)
                sub_parts = [p for p in rel_dir.parts if p and p != "."]
                upload_cid = target_cid
                if sub_parts:
                    upload_cid = self.gateway.execute(
                        priority,
                        lambda client, base=target_cid, segs=sub_parts: client.ensure_folder_path(base, segs),
                    )
                for fname in filenames:
                    local_fp = str(Path(dirpath) / fname)
                    self.gateway.execute(
                        priority,
                        lambda client, lp=local_fp, cid=upload_cid, fn=fname: client.upload_file(lp, cid, fn),
                    )
                    uploaded_count += 1

            with self._session_provider() as session:
                task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
                if task:
                    task.output_cid = target_cid
                    task.status = ExtractTaskStatus.COMPLETED.value
                    task.error_code = ""
                    task.error_message = ""
                _record_journal(
                    session,
                    task_id=task_id,
                    op_key=f"{identity}:local_extract:done",
                    op_type="local_extract",
                    state="completed",
                    remote_ref=target_cid,
                    payload={
                        "max_dict_mb": last_result.max_dict_mb,
                        "extracted_files": last_result.extracted_files,
                        "uploaded_files": uploaded_count,
                        "name_mapping": last_result.name_mapping,
                    },
                )
            post_summary = run_post_process_pipeline(
                gateway=self.gateway,
                session_provider=self._session_provider,
                task_id=task_id,
                identity=identity,
                file_name=file_name,
                fid=fid,
                cid=cid,
                size_bytes=size_bytes,
                sha1=sha1,
                route_decision=ROUTE_LOCAL_7ZZ,
                source_type=source_type,
                output_cid=target_cid,
                output_path=output_path,
                work_path=str(work_dir),
                files=list(last_result.extracted_file_paths or []),
                name_mapping=last_result.name_mapping,
                now_fn=self._now,
                priority=priority,
            )

            _notify(
                "本地 7zzs 解压完成",
                f"任务「{file_name}」已完成并回传 {uploaded_count} 个文件"
                + (f"（清单 {post_summary['manifest_id']}）" if post_summary.get("manifest_id") else "。"),
            )
            return {
                "ok": True,
                "status": ExtractTaskStatus.COMPLETED.value,
                "uploaded_files": uploaded_count,
                "name_mapping": last_result.name_mapping,
                "postprocess": post_summary,
            }
        except (P115CircuitOpenError, P115BudgetExceededError, P115RemoteError, requests.RequestException, OSError) as exc:
            err_msg = str(exc)
            with self._session_provider() as session:
                task = session.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
                if task:
                    task.status = ExtractTaskStatus.FAILED.value
                    task.error_message = err_msg
            _notify("本地 7zzs 兜底异常", f"任务「{file_name}」执行失败：{err_msg}")
            return {"ok": False, "status": ExtractTaskStatus.FAILED.value, "message": err_msg}
        finally:
            # 强制清理临时目录，防止 NAS 磁盘残留
            shutil.rmtree(work_dir, ignore_errors=True)

    def process_next_local_task(self) -> Optional[dict[str, Any]]:
        """按序消费 1 个处于 `local_queued` 状态的任务（保持全局串行）。"""
        with self._session_provider() as session:
            next_task = (
                session.query(P115ExtractTask)
                .filter(P115ExtractTask.status == ExtractTaskStatus.LOCAL_QUEUED.value)
                .order_by(P115ExtractTask.id.asc())
                .first()
            )
            if next_task is None:
                return None
            task_id = next_task.id
        return self.execute_local_fallback(task_id, priority=P115Priority.P1ActiveTask)


p115FallbackService = P115FallbackService()
