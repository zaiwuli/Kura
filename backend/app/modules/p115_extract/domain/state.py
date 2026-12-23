"""Cloud extraction task states."""

from enum import Enum


class ExtractTaskStatus(str, Enum):
    DISCOVERED = "discovered"
    WAITING_VOLUMES = "waiting_volumes"
    CLOUD_QUEUED = "cloud_queued"
    CLOUD_RUNNING = "cloud_running"
    CLOUD_RETRY_WAIT = "cloud_retry_wait"
    NEED_PASSWORD = "need_password"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


ACTIVE_STATUSES = frozenset({
    ExtractTaskStatus.CLOUD_QUEUED.value,
    ExtractTaskStatus.CLOUD_RUNNING.value,
})

TERMINAL_STATUSES = frozenset({
    ExtractTaskStatus.COMPLETED.value,
    ExtractTaskStatus.FAILED.value,
    ExtractTaskStatus.CANCELLED.value,
})
