"""115 云解压定时任务注册函数（复用系统调度器与 `@task_monitor`）。"""

from __future__ import annotations

from app.modules.p115_extract.adapter.gateway import P115Priority
from app.modules.p115_extract.services.archive_service import p115ArchiveService
from app.modules.p115_extract.services.bark_window import barkWindowAggregator
from app.modules.p115_extract.services.fallback_service import p115FallbackService
from app.modules.p115_extract.services.retention import run_retention_cleanup
from app.utils.wrapper import task_monitor


def p115_bark_flush() -> dict:
    """消费已到期的 Bark/CD2 聚合窗口并触发定向目录扫描（未命中时零 115 调用）。"""
    due = barkWindowAggregator.flush_due()
    if not due:
        return {"flushed": 0, "scanned_sources": 0, "created": 0}
    target_ids = [item["source_id"] for item in due if item.get("source_id")]
    scan_res = p115ArchiveService.scan_enabled_sources(
        priority=P115Priority.P2Background,
        source_ids=target_ids,
    )
    return {
        "flushed": len(due),
        "scanned_sources": scan_res.get("scanned_sources", 0),
        "created": scan_res.get("created", 0),
    }


@task_monitor
def p115_extract_poll():
    """轮询并推进待执行 / 进行中的 115 云解压、到期 Bark 聚合窗口与本地兜底任务（强串行）。"""
    bark_res = p115_bark_flush()
    result = p115ArchiveService.poll_active_tasks()
    local_result = p115FallbackService.process_next_local_task()
    local_done = 1 if (local_result and local_result.get("ok")) else 0
    local_failed = 1 if (local_result and not local_result.get("ok")) else 0
    return {
        "bark_flushed": bark_res.get("flushed", 0),
        "started": result.get("started", 0),
        "completed": result.get("completed", 0) + local_done,
        "failed": result.get("failed", 0) + local_failed,
        "message": (
            f"Bark 定向 {bark_res.get('flushed', 0)} 个，"
            f"启动 {result.get('started', 0)} 个，"
            f"完成 {result.get('completed', 0) + local_done} 个，"
            f"失败 {result.get('failed', 0) + local_failed} 个"
        ),
    }


@task_monitor
def p115_cloud_scan():
    """扫描已勾选的系统级受管 115 来源目录。"""
    result = p115ArchiveService.scan_enabled_sources(priority=P115Priority.P2Background)
    return {
        "scanned_sources": result.get("scanned_sources", 0),
        "count": result.get("created", 0),
        "ignored": result.get("ignored", 0),
        "waiting_volumes": result.get("waiting_volumes", 0),
        "message": result.get("error") or (
            f"扫描 {result.get('scanned_sources', 0)} 个目录，"
            f"新增 {result.get('created', 0)} 个任务，"
            f"忽略 {result.get('ignored', 0)} 个"
        ),
    }


@task_monitor
def p115_retention_cleanup():
    """执行到期延迟删除、过期本地临时缓存与过期 handoff/v1 清单清理。"""
    result = run_retention_cleanup(priority=P115Priority.P2Background)
    return {
        **result,
        "message": (
            f"延迟删除批次 {result.get('deleted_batches', 0)}，"
            f"清理临时目录 {result.get('cleaned_temp_dirs', 0)}，"
            f"清理交接清单 {result.get('handoff_removed', 0)}，"
            f"清理孤儿 tmp {result.get('handoff_tmp_removed', 0)}"
        ),
    }
