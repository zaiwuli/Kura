"""115 云解压定时任务注册函数（复用系统调度器与 `@task_monitor`）。"""

from __future__ import annotations

from app.modules.p115_extract.adapter.gateway import P115Priority
from app.modules.p115_extract.services.archive_service import p115ArchiveService
from app.modules.p115_extract.services.fallback_service import p115FallbackService
from app.utils.wrapper import task_monitor


@task_monitor
def p115_extract_poll():
    """轮询并推进待执行 / 进行中的 115 云解压与本地兜底任务（强串行）。"""
    result = p115ArchiveService.poll_active_tasks()
    local_result = p115FallbackService.process_next_local_task()
    local_done = 1 if (local_result and local_result.get("ok")) else 0
    local_failed = 1 if (local_result and not local_result.get("ok")) else 0
    return {
        "started": result.get("started", 0),
        "completed": result.get("completed", 0) + local_done,
        "failed": result.get("failed", 0) + local_failed,
        "message": (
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
