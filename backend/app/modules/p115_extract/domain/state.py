"""115 云解压 13 态枚举与合法状态机跃迁定义。"""

from __future__ import annotations

from enum import Enum


class ExtractTaskStatus(str, Enum):
    """任务 13 态枚举。"""

    DISCOVERED = "discovered"
    WAITING_VOLUMES = "waiting_volumes"
    CLOUD_QUEUED = "cloud_queued"
    CLOUD_RUNNING = "cloud_running"
    CLOUD_RETRY_WAIT = "cloud_retry_wait"
    NEED_PASSWORD = "need_password"
    AWAITING_CONFIRM = "awaiting_confirm"
    LOCAL_QUEUED = "local_queued"
    LOCAL_RUNNING = "local_running"
    FINALIZING = "finalizing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


# 合法状态跃迁图
ALLOWED_TRANSITIONS: dict[ExtractTaskStatus, frozenset[ExtractTaskStatus]] = {
    ExtractTaskStatus.DISCOVERED: frozenset(
        {
            ExtractTaskStatus.WAITING_VOLUMES,
            ExtractTaskStatus.CLOUD_QUEUED,
            ExtractTaskStatus.NEED_PASSWORD,
            ExtractTaskStatus.AWAITING_CONFIRM,
            ExtractTaskStatus.LOCAL_QUEUED,
            ExtractTaskStatus.FAILED,
            ExtractTaskStatus.CANCELLED,
        }
    ),
    ExtractTaskStatus.WAITING_VOLUMES: frozenset(
        {
            ExtractTaskStatus.DISCOVERED,
            ExtractTaskStatus.CLOUD_QUEUED,
            ExtractTaskStatus.FAILED,
            ExtractTaskStatus.CANCELLED,
        }
    ),
    ExtractTaskStatus.CLOUD_QUEUED: frozenset(
        {
            ExtractTaskStatus.CLOUD_RUNNING,
            ExtractTaskStatus.CLOUD_RETRY_WAIT,
            ExtractTaskStatus.NEED_PASSWORD,
            ExtractTaskStatus.AWAITING_CONFIRM,
            ExtractTaskStatus.FINALIZING,
            ExtractTaskStatus.COMPLETED,
            ExtractTaskStatus.FAILED,
            ExtractTaskStatus.CANCELLED,
        }
    ),
    ExtractTaskStatus.CLOUD_RUNNING: frozenset(
        {
            ExtractTaskStatus.CLOUD_RETRY_WAIT,
            ExtractTaskStatus.NEED_PASSWORD,
            ExtractTaskStatus.AWAITING_CONFIRM,
            ExtractTaskStatus.FINALIZING,
            ExtractTaskStatus.COMPLETED,
            ExtractTaskStatus.FAILED,
            ExtractTaskStatus.CANCELLED,
        }
    ),
    ExtractTaskStatus.CLOUD_RETRY_WAIT: frozenset(
        {
            ExtractTaskStatus.CLOUD_QUEUED,
            ExtractTaskStatus.CLOUD_RUNNING,
            ExtractTaskStatus.AWAITING_CONFIRM,
            ExtractTaskStatus.FAILED,
            ExtractTaskStatus.CANCELLED,
        }
    ),
    ExtractTaskStatus.NEED_PASSWORD: frozenset(
        {
            ExtractTaskStatus.CLOUD_QUEUED,
            ExtractTaskStatus.LOCAL_QUEUED,
            ExtractTaskStatus.AWAITING_CONFIRM,
            ExtractTaskStatus.FAILED,
            ExtractTaskStatus.CANCELLED,
        }
    ),
    ExtractTaskStatus.AWAITING_CONFIRM: frozenset(
        {
            ExtractTaskStatus.CLOUD_QUEUED,
            ExtractTaskStatus.LOCAL_QUEUED,
            ExtractTaskStatus.FAILED,
            ExtractTaskStatus.CANCELLED,
        }
    ),
    ExtractTaskStatus.LOCAL_QUEUED: frozenset(
        {
            ExtractTaskStatus.LOCAL_RUNNING,
            ExtractTaskStatus.FAILED,
            ExtractTaskStatus.CANCELLED,
        }
    ),
    ExtractTaskStatus.LOCAL_RUNNING: frozenset(
        {
            ExtractTaskStatus.FINALIZING,
            ExtractTaskStatus.COMPLETED,
            ExtractTaskStatus.FAILED,
            ExtractTaskStatus.CANCELLED,
        }
    ),
    ExtractTaskStatus.FINALIZING: frozenset(
        {
            ExtractTaskStatus.COMPLETED,
            ExtractTaskStatus.FAILED,
            ExtractTaskStatus.CANCELLED,
        }
    ),
    ExtractTaskStatus.COMPLETED: frozenset(),
    ExtractTaskStatus.FAILED: frozenset(
        {
            ExtractTaskStatus.CLOUD_QUEUED,
            ExtractTaskStatus.LOCAL_QUEUED,
            ExtractTaskStatus.CANCELLED,
        }
    ),
    ExtractTaskStatus.CANCELLED: frozenset(
        {
            ExtractTaskStatus.CLOUD_QUEUED,
            ExtractTaskStatus.DISCOVERED,
        }
    ),
}

ACTIVE_STATUSES: frozenset[str] = frozenset(
    {
        ExtractTaskStatus.CLOUD_QUEUED.value,
        ExtractTaskStatus.CLOUD_RUNNING.value,
        ExtractTaskStatus.LOCAL_QUEUED.value,
        ExtractTaskStatus.LOCAL_RUNNING.value,
        ExtractTaskStatus.FINALIZING.value,
    }
)

TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        ExtractTaskStatus.COMPLETED.value,
        ExtractTaskStatus.FAILED.value,
        ExtractTaskStatus.CANCELLED.value,
    }
)


def can_transition(current: str | ExtractTaskStatus, target: str | ExtractTaskStatus) -> bool:
    """校验状态跃迁是否合法。"""
    cur_enum = current if isinstance(current, ExtractTaskStatus) else ExtractTaskStatus(current)
    tgt_enum = target if isinstance(target, ExtractTaskStatus) else ExtractTaskStatus(target)
    return tgt_enum in ALLOWED_TRANSITIONS.get(cur_enum, frozenset())


def assert_transition(current: str | ExtractTaskStatus, target: str | ExtractTaskStatus) -> None:
    """断言状态跃迁合法，非法时抛出 ValueError。"""
    if not can_transition(current, target):
        raise ValueError(f"非法任务状态跃迁: {current} -> {target}")
