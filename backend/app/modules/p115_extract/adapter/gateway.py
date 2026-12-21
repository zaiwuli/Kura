"""全局 `p115Gateway` 单例：三级优先级调度、P0 到达让步、抖动限速与配置热重载。"""

from __future__ import annotations

import heapq
import itertools
import random
import threading
import time
from enum import IntEnum
from typing import Any, Callable, Optional, TypeVar

from app.core.secret_box import decrypt_secret, is_encrypted_secret
from app.modules.p115_extract.adapter.client import P115ClientAdapter, P115RemoteError
from app.modules.p115_extract.adapter.governor import P115Governor
from app.utils.log import logger

T = TypeVar("T")


class P115Priority(IntEnum):
    """请求优先级（数值越小优先级越高）。"""

    P0Interactive = 0
    P1ActiveTask = 1
    P2Background = 2


class _PriorityTicket:
    __slots__ = ("priority", "seq", "event", "cancelled")

    def __init__(self, priority: int, seq: int) -> None:
        self.priority = priority
        self.seq = seq
        self.event = threading.Event()
        self.cancelled = False

    def __lt__(self, other: "_PriorityTicket") -> bool:
        return (self.priority, self.seq) < (other.priority, other.seq)


class P115Gateway:
    """115 统一请求网关。"""

    def __init__(
        self,
        *,
        governor: Optional[P115Governor] = None,
        min_interval_ms: int = 1500,
        jitter_ms: int = 450,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
        rand_fn: Callable[[int, int], int] = random.randint,
    ) -> None:
        self.governor = governor or P115Governor()
        self.min_interval_ms = int(min_interval_ms)
        self.jitter_ms = int(jitter_ms)
        self._sleep = sleep_fn
        self._clock = clock_fn
        self._rand = rand_fn

        self._config_lock = threading.RLock()
        self._config: dict[str, Any] = {}
        self._cookie: str = ""
        self._client: Optional[P115ClientAdapter] = None

        self._sched_lock = threading.Lock()
        self._queue: list[_PriorityTicket] = []
        self._busy = False
        self._seq = itertools.count()
        self._next_allowed_at = 0.0
        self._p0_waiting = 0

    def _decrypt_cookie(self, raw_value: str) -> str:
        if not raw_value:
            return ""
        text = str(raw_value).strip()
        if not text:
            return ""
        if is_encrypted_secret(text):
            return decrypt_secret(text)
        return text

    def reload(self, config: dict[str, Any] | None) -> None:
        """热重载 `Storage.p115` 系统配置。"""
        with self._config_lock:
            self._config = dict(config or {})
            hourly = self._config.get("hourly_budget")
            daily = self._config.get("daily_budget")
            self.governor.configure(
                hourly_budget=int(hourly) if hourly else None,
                daily_budget=int(daily) if daily else None,
            )
            cookie_cipher = str(self._config.get("cookie_encrypted") or self._config.get("cookie") or "")
            try:
                self._cookie = self._decrypt_cookie(cookie_cipher)
            except Exception as exc:
                logger.warning(f"115 Cookie 解密失败，请重新保存凭证 | error={exc}")
                self._cookie = ""
            self._client = P115ClientAdapter(self._cookie) if self._cookie else None
            logger.info(f"p115Gateway 配置已热重载 | has_cookie={bool(self._cookie)}")

    def get_config(self) -> dict[str, Any]:
        with self._config_lock:
            return dict(self._config)

    def has_cookie(self) -> bool:
        with self._config_lock:
            return bool(self._cookie)

    def set_client_for_test(self, client: Any) -> None:
        """仅用于单元测试注入 Mock 客户端。"""
        with self._config_lock:
            self._client = client
            self._cookie = "mock-cookie"

    def get_client(self) -> P115ClientAdapter:
        with self._config_lock:
            if self._client is None:
                raise P115RemoteError("尚未配置 115 Cookie，请先前往设置中心「115 网盘」完成配置", code="AUTH_REQUIRED")
            return self._client

    def status(self) -> dict[str, Any]:
        gov_status = self.governor.status()
        with self._config_lock:
            gov_status["has_cookie"] = bool(self._cookie)
        with self._sched_lock:
            gov_status["queue_depth"] = len(self._queue)
            gov_status["p0_waiting"] = self._p0_waiting
        return gov_status

    def reset_circuit(self) -> dict[str, Any]:
        return self.governor.reset_circuit()

    def _acquire(self, priority: P115Priority) -> _PriorityTicket:
        ticket = _PriorityTicket(int(priority), next(self._seq))
        with self._sched_lock:
            if priority == P115Priority.P0Interactive:
                self._p0_waiting += 1
            if not self._busy and not self._queue:
                self._busy = True
                return ticket
            heapq.heappush(self._queue, ticket)
        ticket.event.wait()
        return ticket

    def _release(self, ticket: _PriorityTicket) -> None:
        with self._sched_lock:
            if ticket.priority == P115Priority.P0Interactive and self._p0_waiting > 0:
                self._p0_waiting -= 1
            if self._queue:
                nxt = heapq.heappop(self._queue)
                nxt.event.set()
            else:
                self._busy = False

    def _wait_rate_limit(self, priority: P115Priority) -> None:
        # P2 后台请求遇到有 P0 交互请求等待时主动让步
        if priority == P115Priority.P2Background:
            while True:
                with self._sched_lock:
                    if self._p0_waiting <= 0:
                        break
                self._sleep(0.05)

        if self.min_interval_ms <= 0 and self.jitter_ms <= 0:
            return
        now = self._clock()
        wait_seconds = max(0.0, self._next_allowed_at - now)
        if wait_seconds > 0:
            self._sleep(wait_seconds)
        jitter = self._rand(0, max(0, self.jitter_ms - 1)) if self.jitter_ms > 0 else 0
        self._next_allowed_at = self._clock() + (self.min_interval_ms + jitter) / 1000.0

    def execute(
        self,
        priority: P115Priority,
        fn: Callable[[Any], T],
        *,
        count_budget: bool = True,
    ) -> T:
        """按优先级排队执行 115 调用，并经过熔断器与抖动限速。"""
        ticket = self._acquire(priority)
        try:
            self.governor.before_request(count_budget=count_budget)
            self._wait_rate_limit(priority)
            client = self.get_client()
            try:
                return fn(client)
            except P115RemoteError as exc:
                self.governor.record_error(
                    error_code=exc.code,
                    http_status=exc.http_status,
                    message=str(exc),
                )
                raise
        finally:
            self._release(ticket)


p115Gateway = P115Gateway()
