"""115 持久化风控熔断器与请求预算治理。

规则：
- 状态持久化到 `config` 表（键名 `P115Extract.circuit`）
- 403 / 405 / WAF / `99` / `401` / `911` / `990001` -> 熔断 45 分钟
- 429 / `10001` / `10008` / `50038` -> 熔断 10 分钟
- `990009`（密码或解压业务瞬态码）-> 仅退避重试，**绝不触发熔断**
- 默认预算：每小时 600 次 / 每日 4000 次
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from app.core.database import session_scope
from app.models.config import Config
from app.utils.log import logger

CIRCUIT_CONFIG_KEY = "P115Extract.circuit"
DEFAULT_HOURLY_BUDGET = 600
DEFAULT_DAILY_BUDGET = 4000

AUTH_WAF_CODES = frozenset({"99", "401", "403", "405", "911", "990001"})
RATE_LIMIT_CODES = frozenset({"429", "10001", "10008", "50038"})
NON_TRIP_CODES = frozenset({"990009"})

AUTH_WAF_BREAK_SECONDS = 45 * 60
RATE_LIMIT_BREAK_SECONDS = 10 * 60


class P115CircuitOpenError(RuntimeError):
    """熔断开启时拒绝请求。"""


class P115BudgetExceededError(RuntimeError):
    """小时或每日请求预算耗尽。"""


def _default_state() -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {
        "open_until": 0.0,
        "reason": "",
        "error_code": "",
        "trip_count": 0,
        "hour_bucket": now.strftime("%Y%m%d%H"),
        "hour_count": 0,
        "day_bucket": now.strftime("%Y%m%d"),
        "day_count": 0,
    }


def _classify_break_seconds(error_code: str = "", http_status: int | None = None, message: str = "") -> int:
    code = str(error_code or "").strip()
    msg_upper = str(message or "").upper()
    if code in NON_TRIP_CODES:
        return 0
    if http_status in (403, 405, 401) or code in AUTH_WAF_CODES or "WAF" in msg_upper:
        return AUTH_WAF_BREAK_SECONDS
    if http_status == 429 or code in RATE_LIMIT_CODES:
        return RATE_LIMIT_BREAK_SECONDS
    return 0


class P115Governor:
    """持久化熔断器 + 小时/日预算计数器。"""

    def __init__(
        self,
        *,
        key: str = CIRCUIT_CONFIG_KEY,
        hourly_budget: int = DEFAULT_HOURLY_BUDGET,
        daily_budget: int = DEFAULT_DAILY_BUDGET,
        session_provider: Optional[Callable] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.key = key
        self.hourly_budget = int(hourly_budget or DEFAULT_HOURLY_BUDGET)
        self.daily_budget = int(daily_budget or DEFAULT_DAILY_BUDGET)
        self._session_provider = session_provider or session_scope
        self._clock = clock
        self._lock = threading.Lock()

    def configure(self, *, hourly_budget: int | None = None, daily_budget: int | None = None) -> None:
        with self._lock:
            if hourly_budget is not None and int(hourly_budget) > 0:
                self.hourly_budget = int(hourly_budget)
            if daily_budget is not None and int(daily_budget) > 0:
                self.daily_budget = int(daily_budget)

    def _load_state(self, session) -> dict[str, Any]:
        row = session.query(Config).filter(Config.key == self.key).first()
        state = _default_state()
        if row and row.content:
            try:
                loaded = json.loads(str(row.content))
                if isinstance(loaded, dict):
                    state.update(loaded)
            except Exception:
                pass
        return self._roll_buckets(state)

    def _save_state(self, session, state: dict[str, Any]) -> None:
        row = session.query(Config).filter(Config.key == self.key).first()
        serialized = json.dumps(state, ensure_ascii=False)
        if row is None:
            row = Config(key=self.key, content=serialized)
            session.add(row)
        else:
            row.content = serialized

    def _roll_buckets(self, state: dict[str, Any]) -> dict[str, Any]:
        now_dt = datetime.fromtimestamp(self._clock(), tz=timezone.utc)
        hour_bucket = now_dt.strftime("%Y%m%d%H")
        day_bucket = now_dt.strftime("%Y%m%d")
        if state.get("hour_bucket") != hour_bucket:
            state["hour_bucket"] = hour_bucket
            state["hour_count"] = 0
        if state.get("day_bucket") != day_bucket:
            state["day_bucket"] = day_bucket
            state["day_count"] = 0
        return state

    def status(self) -> dict[str, Any]:
        """读取当前熔断与预算状态。"""
        with self._lock:
            with self._session_provider() as session:
                state = self._load_state(session)
        now = self._clock()
        open_until = float(state.get("open_until") or 0.0)
        is_open = open_until > now
        return {
            "circuit_open": is_open,
            "open_until": open_until if is_open else 0.0,
            "remaining_seconds": max(0, int(open_until - now)) if is_open else 0,
            "reason": str(state.get("reason") or "") if is_open else "",
            "error_code": str(state.get("error_code") or "") if is_open else "",
            "trip_count": int(state.get("trip_count") or 0),
            "hour_count": int(state.get("hour_count") or 0),
            "hourly_budget": self.hourly_budget,
            "day_count": int(state.get("day_count") or 0),
            "daily_budget": self.daily_budget,
        }

    def before_request(self, *, count_budget: bool = True) -> None:
        """发起 115 请求前检查熔断与预算并递增计数。"""
        with self._lock:
            with self._session_provider() as session:
                state = self._load_state(session)
                now = self._clock()
                open_until = float(state.get("open_until") or 0.0)
                if open_until > now:
                    remain = max(1, int(open_until - now))
                    reason = state.get("reason") or state.get("error_code") or "风控保护"
                    raise P115CircuitOpenError(f"115 风控熔断中（剩余 {remain} 秒）：{reason}")
                if count_budget:
                    if int(state.get("hour_count") or 0) >= self.hourly_budget:
                        raise P115BudgetExceededError(
                            f"115 每小时请求预算已耗尽（{state.get('hour_count')}/{self.hourly_budget}）"
                        )
                    if int(state.get("day_count") or 0) >= self.daily_budget:
                        raise P115BudgetExceededError(
                            f"115 每日请求预算已耗尽（{state.get('day_count')}/{self.daily_budget}）"
                        )
                    state["hour_count"] = int(state.get("hour_count") or 0) + 1
                    state["day_count"] = int(state.get("day_count") or 0) + 1
                    self._save_state(session, state)

    def record_error(
        self,
        *,
        error_code: str = "",
        http_status: int | None = None,
        message: str = "",
    ) -> dict[str, Any]:
        """根据错误码与 HTTP 状态码决定是否触发熔断。

        返回 `{"tripped": bool, "break_seconds": int, "open_until": float}`。
        """
        break_seconds = _classify_break_seconds(
            error_code=error_code,
            http_status=http_status,
            message=message,
        )
        if break_seconds <= 0:
            return {"tripped": False, "break_seconds": 0, "open_until": 0.0}

        with self._lock:
            with self._session_provider() as session:
                state = self._load_state(session)
                open_until = self._clock() + break_seconds
                state["open_until"] = max(float(state.get("open_until") or 0.0), open_until)
                state["trip_count"] = int(state.get("trip_count") or 0) + 1
                state["error_code"] = str(error_code or http_status or "")
                state["reason"] = str(message or f"触发风控码 {state['error_code']}")[:200]
                self._save_state(session, state)
                logger.warning(
                    f"115 风控熔断已开启 | code={state['error_code']}, "
                    f"duration={break_seconds}s, reason={state['reason']}"
                )
                return {
                    "tripped": True,
                    "break_seconds": break_seconds,
                    "open_until": state["open_until"],
                }

    def reset_circuit(self) -> dict[str, Any]:
        """手动解除熔断状态（保留当前小时/日预算计数）。"""
        with self._lock:
            with self._session_provider() as session:
                state = self._load_state(session)
                state["open_until"] = 0.0
                state["reason"] = ""
                state["error_code"] = ""
                self._save_state(session, state)
        logger.info("115 风控熔断已手动解除")
        return self.status()
