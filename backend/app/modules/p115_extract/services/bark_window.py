"""Bark 入站聚合触发器与 CD2 站内轻量联动（Phase 3）。

安全与防风控铁律：
- 入站密钥自动生成 `kura_<24hex>`，经 `secret_box` 加密存储于 `P115Extract.settings`；
- 鉴权强制采用 `hmac.compare_digest` 常量时间比对，日志脱敏 `device_key` / `Bearer`；
- 按最长前缀匹配受管来源目录（优先 `bark_prefix`，其次目录路径），限制相对层级 <= 5；
- 未命中任何已启用受管来源目录时直接静默忽略（`matched=False`），**零 115 API 调用，严禁回退全盘扫描**；
- 10~600s（默认 90s）时间窗内存聚合去重，单窗上限 15 个目标目录；
- 可选 `bark_forward_url` 异步转发（禁用自动重定向防 SSRF，失败不影响主流程）。
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import requests

from app.core.database import session_scope
from app.core.secret_box import decrypt_secret, encrypt_secret, is_encrypted_secret
from app.enums import StorageEnum
from app.models.config import Config
from app.utils.log import logger

SETTINGS_CONFIG_KEY = "P115Extract.settings"
BARK_KEY_FIELD = "bark_device_key_encrypted"
DEFAULT_WINDOW_SECONDS = 90
MIN_WINDOW_SECONDS = 10
MAX_WINDOW_SECONDS = 600
MAX_WINDOW_TARGETS = 15
MAX_RELATIVE_DEPTH = 5

_PATH_CANDIDATE_RE = re.compile(r"(/[^\s\"'<>|,;，；（）()\[\]]+)")
_REDACT_BEARER_RE = re.compile(r"(?i)(Bearer\s+)[^\s,;\"']+")
_REDACT_KURA_KEY_RE = re.compile(r"\bkura_[0-9a-fA-F]{12,64}\b")


def generate_bark_device_key() -> str:
    """生成格式为 `kura_<24hex>` 的入站设备密钥。"""
    return f"kura_{secrets.token_hex(12)}"


def _safe_decrypt(token: str) -> str:
    if not token:
        return ""
    if not is_encrypted_secret(token):
        return str(token)
    try:
        return decrypt_secret(token)
    except Exception:
        return ""


def get_plain_bark_key(settings_cfg: dict[str, Any] | None) -> str:
    """读取并解密配置中的 Bark 入站密钥，不存在则返回空字符串。"""
    if not isinstance(settings_cfg, dict):
        return ""
    return _safe_decrypt(str(settings_cfg.get(BARK_KEY_FIELD) or ""))


def ensure_bark_device_key(settings_cfg: dict[str, Any]) -> tuple[str, bool]:
    """确保配置中包含有效 `bark_device_key_encrypted`，返回 `(明文密钥, 是否新生成)`。"""
    plain = get_plain_bark_key(settings_cfg)
    if plain:
        return plain, False
    plain = generate_bark_device_key()
    settings_cfg[BARK_KEY_FIELD] = encrypt_secret(plain)
    return plain, True


def rotate_bark_device_key(settings_cfg: dict[str, Any]) -> str:
    """轮换生成新的入站设备密钥并写回密文字段。"""
    plain = generate_bark_device_key()
    settings_cfg[BARK_KEY_FIELD] = encrypt_secret(plain)
    return plain


def verify_bark_device_key(expected: str, provided: str) -> bool:
    """常量时间比对入站 `device_key`。"""
    exp = str(expected or "").strip()
    got = str(provided or "").strip()
    if not exp or not got:
        return False
    return hmac.compare_digest(exp, got)


def mask_sensitive_text(text: str) -> str:
    """脱敏日志文本中的 `device_key` 与 `Bearer` 凭证。"""
    s = str(text or "")
    s = _REDACT_KURA_KEY_RE.sub("kura_****", s)
    s = _REDACT_BEARER_RE.sub(r"\1****", s)
    return s


def _normalize_prefix(path: str) -> str:
    raw = str(path or "").replace("\\", "/").strip()
    if not raw:
        return ""
    if not raw.startswith("/"):
        raw = "/" + raw
    parts = [p for p in raw.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        return ""
    return "/" + "/".join(parts) if parts else "/"


def extract_paths_from_bark(
    title: str = "",
    body: str = "",
    extra: Optional[dict[str, Any]] = None,
) -> list[str]:
    """从 Bark 通知标题、正文及可选扩展字段提取候选路径片段。"""
    candidates: list[str] = []
    seen: set[str] = set()

    def _add(raw_path: str) -> None:
        norm = _normalize_prefix(raw_path)
        if norm and norm not in seen:
            seen.add(norm)
            candidates.append(norm)

    if isinstance(extra, dict):
        for key in ("path", "dir", "save_path", "folder"):
            val = extra.get(key)
            if isinstance(val, str) and val.strip():
                _add(val)

    for text in (title, body):
        if not text:
            continue
        for match in _PATH_CANDIDATE_RE.finditer(str(text)):
            _add(match.group(1).rstrip("。.,;；:："))

    return candidates


def match_managed_sources(
    paths: list[str],
    managed_sources: list[dict[str, Any]],
    enabled_source_ids: set[str],
    *,
    max_relative_depth: int = MAX_RELATIVE_DEPTH,
) -> list[dict[str, Any]]:
    """按最长前缀匹配已启用的受管来源目录（优先 `bark_prefix`，其次目录路径）。

    限制匹配路径相对于前缀的层级深度不超过 `max_relative_depth`（默认 5）。
    """
    if not paths or not managed_sources:
        return []

    prefixes: list[tuple[str, dict[str, Any]]] = []
    for src in managed_sources:
        if not isinstance(src, dict):
            continue
        src_id = str(src.get("id") or "").strip()
        if not src_id or src_id not in enabled_source_ids:
            continue
        if not str(src.get("cid") or "").strip():
            continue
        custom_prefix = _normalize_prefix(str(src.get("bark_prefix") or ""))
        if custom_prefix and custom_prefix != "/":
            prefixes.append((custom_prefix, src))
        fallback_path = _normalize_prefix(str(src.get("path") or ""))
        if fallback_path and fallback_path != "/":
            prefixes.append((fallback_path, src))

    if not prefixes:
        return []

    # 按前缀长度降序确保最长前缀优先
    prefixes.sort(key=lambda item: len(item[0]), reverse=True)

    matched_by_id: dict[str, dict[str, Any]] = {}
    for candidate in paths:
        norm_cand = _normalize_prefix(candidate)
        if not norm_cand or norm_cand == "/":
            continue
        for prefix, src in prefixes:
            if norm_cand == prefix or norm_cand.startswith(prefix + "/"):
                rel = norm_cand[len(prefix) :].strip("/")
                depth = len([p for p in rel.split("/") if p]) if rel else 0
                if depth > max_relative_depth:
                    continue
                src_id = str(src["id"])
                if src_id not in matched_by_id:
                    matched_by_id[src_id] = {
                        "source_id": src_id,
                        "label": str(src.get("label") or src_id),
                        "cid": str(src.get("cid") or ""),
                        "prefix": prefix,
                        "matched_path": norm_cand,
                        "relative_depth": depth,
                    }
                break
    return list(matched_by_id.values())


@dataclass
class _WindowEntry:
    source_id: str
    label: str
    cid: str
    prefix: str
    matched_path: str
    hit_count: int = 1
    first_seen: float = field(default_factory=time.monotonic)
    last_seen: float = field(default_factory=time.monotonic)


class BarkWindowAggregator:
    """线程安全的 Bark 通知时间窗内存聚合去重器。"""

    def __init__(self, *, clock_fn: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock_fn
        self._window_deadline: Optional[float] = None
        self._window_seconds: int = DEFAULT_WINDOW_SECONDS
        self._targets: dict[str, _WindowEntry] = {}

    @staticmethod
    def clamp_window_seconds(value: Any) -> int:
        try:
            sec = int(value)
        except Exception:
            sec = DEFAULT_WINDOW_SECONDS
        return max(MIN_WINDOW_SECONDS, min(MAX_WINDOW_SECONDS, sec))

    def enqueue(
        self,
        matched_sources: list[dict[str, Any]],
        *,
        window_seconds: int = DEFAULT_WINDOW_SECONDS,
        now: Optional[float] = None,
    ) -> dict[str, Any]:
        """将命中的受管目录加入当前聚合窗口（去重且单窗最多保留 15 个目标）。"""
        ts = self._clock() if now is None else float(now)
        sec = self.clamp_window_seconds(window_seconds)
        added = 0
        deduped = 0
        dropped = 0

        with self._lock:
            if not self._targets or self._window_deadline is None:
                self._window_seconds = sec
                self._window_deadline = ts + sec
            for item in matched_sources:
                src_id = str(item.get("source_id") or "").strip()
                if not src_id:
                    continue
                if src_id in self._targets:
                    entry = self._targets[src_id]
                    entry.hit_count += 1
                    entry.last_seen = ts
                    entry.matched_path = str(item.get("matched_path") or entry.matched_path)
                    deduped += 1
                    continue
                if len(self._targets) >= MAX_WINDOW_TARGETS:
                    dropped += 1
                    continue
                self._targets[src_id] = _WindowEntry(
                    source_id=src_id,
                    label=str(item.get("label") or src_id),
                    cid=str(item.get("cid") or ""),
                    prefix=str(item.get("prefix") or ""),
                    matched_path=str(item.get("matched_path") or ""),
                    first_seen=ts,
                    last_seen=ts,
                )
                added += 1

            return {
                "added": added,
                "deduped": deduped,
                "dropped": dropped,
                "pending_count": len(self._targets),
                "window_seconds": self._window_seconds,
                "deadline": self._window_deadline,
            }

    def flush_due(self, *, now: Optional[float] = None, force: bool = False) -> list[dict[str, Any]]:
        """若当前窗口已到期（或 force=True），取出并清空待扫描目标列表。"""
        ts = self._clock() if now is None else float(now)
        with self._lock:
            if not self._targets:
                self._window_deadline = None
                return []
            if not force and self._window_deadline is not None and ts < self._window_deadline:
                return []
            items = [
                {
                    "source_id": e.source_id,
                    "label": e.label,
                    "cid": e.cid,
                    "prefix": e.prefix,
                    "matched_path": e.matched_path,
                    "hit_count": e.hit_count,
                }
                for e in self._targets.values()
            ]
            self._targets.clear()
            self._window_deadline = None
            return items

    def status(self, *, now: Optional[float] = None) -> dict[str, Any]:
        ts = self._clock() if now is None else float(now)
        with self._lock:
            remaining = 0
            if self._window_deadline is not None and self._targets:
                remaining = max(0, int(self._window_deadline - ts))
            return {
                "pending_count": len(self._targets),
                "window_seconds": self._window_seconds,
                "remaining_seconds": remaining,
                "targets": [e.source_id for e in self._targets.values()],
            }


def _forward_bark_worker(forward_url: str, payload: dict[str, Any]) -> None:
    try:
        # 禁用自动重定向以防 SSRF 绕过
        requests.post(
            forward_url,
            json=payload,
            timeout=5,
            allow_redirects=False,
        )
    except Exception as exc:
        logger.warning(f"Bark 异步转发失败（已忽略，不影响主流程）| error={mask_sensitive_text(str(exc))}")


def forward_bark_async(forward_url: str, payload: dict[str, Any]) -> bool:
    """异步转发 Bark 通知到指定 URL（仅允许 http/https，禁用重定向）。"""
    url = str(forward_url or "").strip()
    if not url or not (url.startswith("http://") or url.startswith("https://")):
        return False
    t = threading.Thread(target=_forward_bark_worker, args=(url, payload), daemon=True)
    t.start()
    return True


def ingest_bark_signal(
    *,
    title: str = "",
    body: str = "",
    extra: Optional[dict[str, Any]] = None,
    managed_sources: list[dict[str, Any]],
    enabled_source_ids: set[str],
    window_seconds: int = DEFAULT_WINDOW_SECONDS,
    forward_url: str = "",
    aggregator: Optional[BarkWindowAggregator] = None,
    now: Optional[float] = None,
) -> dict[str, Any]:
    """处理一条已通过鉴权的 Bark/CD2 入站信号。"""
    agg = aggregator or barkWindowAggregator
    paths = extract_paths_from_bark(title=title, body=body, extra=extra)
    matched = match_managed_sources(paths, managed_sources, enabled_source_ids)

    if forward_url:
        forward_bark_async(
            forward_url,
            {"title": title, "body": body, "matched": bool(matched)},
        )

    if not matched:
        logger.debug(
            f"Bark 信号未命中任何已启用受管目录前缀，静默忽略（零 115 调用）| "
            f"paths={paths[:3]}, title={mask_sensitive_text(title[:60])}"
        )
        return {
            "matched": False,
            "matched_sources": [],
            "queued": False,
            "pending_count": agg.status(now=now)["pending_count"],
        }

    window_info = agg.enqueue(matched, window_seconds=window_seconds, now=now)
    logger.info(
        f"Bark 信号已命中受管目录并进入聚合窗口 | "
        f"sources={[m['source_id'] for m in matched]}, pending={window_info['pending_count']}, "
        f"window_s={window_info['window_seconds']}"
    )
    return {
        "matched": True,
        "matched_sources": matched,
        "queued": True,
        **window_info,
    }


def _read_config_json(session, key: str, default: Any = None) -> Any:
    row = session.query(Config).filter(Config.key == key).first()
    if not row or not row.content:
        return default
    try:
        return json.loads(str(row.content))
    except Exception:
        return default


def ingest_cd2_signal(
    save_path: str,
    *,
    session_provider: Optional[Callable] = None,
    aggregator: Optional[BarkWindowAggregator] = None,
) -> dict[str, Any]:
    """CD2 下载投递成功后的轻量站内联动钩子（异常完全隔离，绝不影响 CD2 正常返回）。"""
    try:
        clean_path = str(save_path or "").strip()
        if not clean_path:
            return {"matched": False, "queued": False, "reason": "empty_path"}
        sp = session_provider or session_scope
        with sp() as session:
            storage_cfg = _read_config_json(session, StorageEnum.P115.value, default={}) or {}
            settings_cfg = _read_config_json(session, SETTINGS_CONFIG_KEY, default={}) or {}
        managed_sources = storage_cfg.get("managed_sources") or []
        enabled_ids = set(str(x) for x in (settings_cfg.get("enabled_source_ids") or []))
        window_seconds = int(settings_cfg.get("bark_window_seconds") or DEFAULT_WINDOW_SECONDS)
        return ingest_bark_signal(
            title="CD2 离线下载投递",
            body=clean_path,
            extra={"save_path": clean_path},
            managed_sources=managed_sources,
            enabled_source_ids=enabled_ids,
            window_seconds=window_seconds,
            aggregator=aggregator,
        )
    except Exception as exc:
        logger.warning(f"CD2 站内联动入窗异常（已忽略）| error={mask_sensitive_text(str(exc))}")
        return {"matched": False, "queued": False, "error": str(exc)}


barkWindowAggregator = BarkWindowAggregator()
