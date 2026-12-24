"""115 云解压按需轮询。只有应用 lifespan 负责线程的启停。"""

import threading

from app.modules.p115_extract.services.archive_service import p115ArchiveService
from app.utils.log import logger

_lock = threading.Lock()
_wake = threading.Event()
_stop = threading.Event()
_thread: threading.Thread | None = None


def _circuit_delay() -> float:
    status = p115ArchiveService.gateway.governor.status()
    if status["circuit_open"]:
        return max(1, status["remaining_seconds"])
    return 0


def _advance() -> float | None:
    # 启动和事件唤醒先查一次队列。重复唤醒时不会轮询已结束的任务。
    delay = p115ArchiveService.next_poll_delay()
    if delay is None:
        return None
    pause = _circuit_delay()
    if pause:
        return pause
    if delay <= 0:
        p115ArchiveService.poll_active_tasks()
        delay = p115ArchiveService.next_poll_delay()
        if delay is None:
            return None
        pause = _circuit_delay()
        if pause:
            return pause
    return min(60, max(5, delay))


def _run() -> None:
    while not _stop.is_set():
        # 在读取队列之前清除信号，处理期间发生的新事件留给下一轮。
        _wake.clear()
        if _stop.is_set():
            break
        try:
            delay = _advance()
        except Exception:
            logger.exception("115 云解压轮询异常，稍后重试")
            delay = 30
        _wake.wait(delay)


def start_extract_poller() -> None:
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        _stop.clear()
        _thread = threading.Thread(target=_run, name="p115-extract-poller", daemon=True)
        _thread.start()


def wake_extract_poller() -> None:
    _wake.set()


def stop_extract_poller() -> None:
    with _lock:
        _stop.set()
        _wake.set()
        if _thread and _thread.is_alive():
            _thread.join(timeout=15)
            if _thread.is_alive():
                logger.warning("115 云解压轮询仍在结束当前操作")
