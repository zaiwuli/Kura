"""115 云解压智能路由决策引擎。

严格对齐 `Loom/internal/extract/router.go` 决策优先级：
1. 分卷包 → `local_7zz`
2. 超大单包（默认 > 20 GiB）→ `local_7zz`
3. ZIP 优先 Range 探测（关键：在密码本数量判断之前！）
   - 若探测确认 `is_encrypted=False` 且 `non_utf8=False`，即使密码本有 10+ 个密码仍走 `cloud`
4. 编码风险（`non_utf8=True`）→ `local_7zz`
5. 多密码防 WAF：已加密（或非 ZIP/未探测出未加密）且候选密码数量 > `cloud_password_limit`（默认 3）→ `local_7zz`
6. 默认 → `cloud`
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

from app.modules.p115_extract.engine.zip_range import ZipProbeResult, probe_remote_zip

ROUTE_CLOUD = "cloud"
ROUTE_LOCAL_7ZZ = "local_7zz"

DEFAULT_MAX_CLOUD_SIZE_GB = 20
DEFAULT_CLOUD_PASSWORD_LIMIT = 3
_GIB = 1024 * 1024 * 1024


@dataclass(frozen=True)
class RouteDecision:
    """路由决策结果。"""

    route: str
    reason: str
    probe: Optional[ZipProbeResult] = None

    def to_dict(self) -> dict[str, object]:
        return {
            "route": self.route,
            "reason": self.reason,
            "probe": self.probe.to_dict() if self.probe else None,
        }


def decide_route(
    file_name: str,
    *,
    size_bytes: int = 0,
    is_multipart: bool = False,
    password_count: int = 0,
    max_cloud_size_gb: float = DEFAULT_MAX_CLOUD_SIZE_GB,
    cloud_password_limit: int = DEFAULT_CLOUD_PASSWORD_LIMIT,
    probe: Optional[ZipProbeResult] = None,
    probe_url: Optional[str] = None,
    probe_fn: Callable[[str], ZipProbeResult] = probe_remote_zip,
    known_encrypted: Optional[bool] = None,
    known_non_utf8: bool = False,
) -> RouteDecision:
    """根据包特征、Range 预探测结果与风控阈值决定 `cloud` 或 `local_7zz`。"""
    lower_name = str(file_name or "").strip().lower()
    size_val = max(0, int(size_bytes or 0))
    pwd_count = max(0, int(password_count or 0))
    size_limit_bytes = int(max(1.0, float(max_cloud_size_gb or DEFAULT_MAX_CLOUD_SIZE_GB)) * _GIB)
    pwd_limit = max(0, int(cloud_password_limit if cloud_password_limit is not None else DEFAULT_CLOUD_PASSWORD_LIMIT))

    # 1. 分卷包优先走本地 7zzs
    if is_multipart:
        return RouteDecision(
            route=ROUTE_LOCAL_7ZZ,
            reason="识别为多分卷压缩包，路由至本地 7zzs 合并安全解压",
            probe=probe,
        )

    # 2. 超大单包（默认 > 20 GiB）
    if size_val > size_limit_bytes:
        size_gb = size_val / _GIB
        return RouteDecision(
            route=ROUTE_LOCAL_7ZZ,
            reason=f"单包体积 {size_gb:.1f} GiB 超过云端阈值 {max_cloud_size_gb} GiB，路由至本地 7zzs",
            probe=probe,
        )

    # 3. ZIP 优先执行 HTTP Range 预探测（必须在密码本数量判断之前！）
    active_probe = probe
    if lower_name.endswith(".zip") and active_probe is None and probe_url:
        active_probe = probe_fn(probe_url)

    if active_probe is not None and active_probe.supported:
        if not active_probe.is_encrypted and not active_probe.non_utf8:
            return RouteDecision(
                route=ROUTE_CLOUD,
                reason="ZIP Range 预探测确认未加密且编码安全，优先使用 115 云解压",
                probe=active_probe,
            )

    # 4. 非 UTF-8 编码风险
    if (active_probe is not None and active_probe.supported and active_probe.non_utf8) or known_non_utf8:
        return RouteDecision(
            route=ROUTE_LOCAL_7ZZ,
            reason="检测到非 UTF-8 文件名编码，为避免 115 云解压乱码路由至本地 7zzs",
            probe=active_probe,
        )

    # 5. 多密码防 WAF（已加密或未探测出未加密的非 ZIP / 不可探测包，且密码本数量 > 阈值）
    if active_probe is not None and active_probe.supported:
        may_be_encrypted = active_probe.is_encrypted
    elif known_encrypted is not None:
        may_be_encrypted = bool(known_encrypted)
    else:
        may_be_encrypted = True

    if may_be_encrypted and pwd_count > pwd_limit:
        return RouteDecision(
            route=ROUTE_LOCAL_7ZZ,
            reason=f"压缩包可能加密且候选密码数（{pwd_count}）超过云端试探上限（{pwd_limit}），路由至本地 7zzs 防触发 WAF",
            probe=active_probe,
        )

    # 6. 默认走云解压
    return RouteDecision(
        route=ROUTE_CLOUD,
        reason="未命中本地兜底条件，默认使用 115 云解压",
        probe=active_probe,
    )
