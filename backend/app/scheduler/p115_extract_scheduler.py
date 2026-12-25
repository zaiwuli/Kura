"""115 云解压定时任务注册函数（复用系统调度器与 `@task_monitor`）。"""

from __future__ import annotations

from app.modules.p115_extract.adapter.gateway import P115Priority
from app.modules.p115_extract.services.archive_service import p115ArchiveService
from app.modules.p115_extract.services.extract_poller import wake_extract_poller
from app.modules.p115_extract.services.retention import run_retention_cleanup
from app.utils.log import logger
from app.utils.wrapper import task_monitor


@task_monitor
def p115_extract_poll():
    """轮询并推进待执行 / 进行中的 115 云解压与本地兜底任务（强串行）。"""
    result = p115ArchiveService.poll_active_tasks()
    started = result.get("started", 0)
    completed = result.get("completed", 0)
    failed = result.get("failed", 0)
    if started or completed or failed:
        logger.info(
            f"115 云解压定时轮询完成 | started={started}, completed={completed}, failed={failed}"
        )
    return {
        "started": started,
        "completed": completed,
        "failed": failed,
        "message": (
            f"启动 {started} 个，"
            f"完成 {completed} 个，"
            f"失败 {failed} 个"
        ),
    }


@task_monitor
def p115_cloud_scan(scan_path: str = "", max_depth: int | None = None):
    """按指定路径或云解压策略执行有界递归补漏扫描。"""
    result = p115ArchiveService.scan_configured_sources(
        path=scan_path, max_depth=max_depth, priority=P115Priority.P2Background,
    )
    if result.get("created"):
        wake_extract_poller()
    summary = (
        f"扫描 {result.get('scanned_sources', 0)} 个目录，"
        f"新增 {result.get('created', 0)} 个任务，"
        f"忽略 {result.get('ignored', 0)} 个，"
        + ("已达单次 30 个目录上限，剩余目录未扫描" if result.get("truncated") else "未触发目录上限")
        + (f"，扫描中止 {result['error']}" if result.get("error") else "")
    )
    logger.info(f"115 云解压定时扫描完成 | scan_path={scan_path or '(默认策略)'}, {summary}")
    return {
        **result,
        "scanned_sources": result.get("scanned_sources", 0),
        "count": result.get("created", 0),
        "ignored": result.get("ignored", 0),
        "waiting_volumes": result.get("waiting_volumes", 0),
        "message": summary,
    }


@task_monitor
def p115_retention_cleanup():
    """执行到期延迟删除队列。"""
    result = run_retention_cleanup(priority=P115Priority.P2Background)
    deleted_batches = result.get("deleted_batches", 0)
    skipped_batches = result.get("skipped_batches", 0)
    if deleted_batches or skipped_batches:
        logger.info(
            f"115 云解压留存清理完成 | deleted_batches={deleted_batches}, skipped_batches={skipped_batches}"
        )
    return {
        **result,
        "message": (
            f"延迟删除批次 {deleted_batches}，"
            f"跳过批次 {skipped_batches}"
        ),
    }
