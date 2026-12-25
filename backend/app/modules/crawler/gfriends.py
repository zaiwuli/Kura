"""Gfriends 免费开源演员头像索引（只读静态 Filetree.json，本地缓存 24 小时）。

上游仓库：https://github.com/gfriends/gfriends
- 无需 API Key、无需额外容器；
- 自动复用 Kura 全局代理（`SystemConfig.PROXY`）；
- 首次查询拉取并缓存到 `data/gfriends_filetree.json`，24 小时内直接走内存索引毫秒命中。
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Iterable
from urllib.parse import quote

import requests

from app.core.config import config_manager, data_path
from app.utils.log import logger

GFRIENDS_FILETREE_URL = (
    "https://raw.githubusercontent.com/gfriends/gfriends/master/Filetree.json"
)
GFRIENDS_CONTENT_BASE = (
    "https://raw.githubusercontent.com/gfriends/gfriends/master/Content"
)
CACHE_TTL_SECONDS = 24 * 3600
FAILURE_COOLDOWN_SECONDS = 15 * 60

_CACHE_LOCK = threading.Lock()
_INDEX: dict[str, str] = {}
_INDEX_LOADED_AT: float = 0.0
_LAST_FAIL_AT: float = 0.0


def _cache_file_path() -> Path:
    return Path(data_path) / "gfriends_filetree.json"


def _normalize_actor_key(name: str | None) -> str:
    text = str(name or "").strip().lower()
    if not text:
        return ""
    return "".join(ch for ch in text if not ch.isspace())


def _build_proxies() -> dict[str, str] | None:
    proxy = str(getattr(config_manager.get(), "PROXY", "") or "").strip()
    if not proxy:
        return None
    return {"http": proxy, "https": proxy}


def _parse_filetree(payload: dict) -> dict[str, str]:
    """解析 Gfriends Filetree.json 为 {normalized_name: raw_image_url}。"""
    content = payload.get("Content") if isinstance(payload, dict) else None
    if not isinstance(content, dict):
        return {}

    index: dict[str, str] = {}
    for company, files in content.items():
        if not isinstance(files, dict):
            continue
        company_seg = quote(str(company), safe="")
        for filename, rel_path in files.items():
            stem = Path(str(filename)).stem.strip()
            key = _normalize_actor_key(stem)
            if not key or key in index:
                continue
            rel = str(rel_path or filename).strip()
            # rel_path 常见格式："AI-Fix-xxx.jpg?t=123456"
            path_part, _, query_part = rel.partition("?")
            encoded_file = quote(path_part.lstrip("/"), safe="/")
            url = f"{GFRIENDS_CONTENT_BASE}/{company_seg}/{encoded_file}"
            if query_part:
                url = f"{url}?{query_part}"
            index[key] = url
    return index


def _load_index() -> tuple[dict[str, str], bool]:
    """加载（或刷新）Gfriends 索引，返回 (index_dict, is_available)。"""
    global _INDEX, _INDEX_LOADED_AT, _LAST_FAIL_AT

    now = time.time()
    with _CACHE_LOCK:
        if _INDEX and (now - _INDEX_LOADED_AT) < CACHE_TTL_SECONDS:
            return _INDEX, True

        cache_file = _cache_file_path()
        if cache_file.is_file():
            try:
                mtime = cache_file.stat().st_mtime
                if (now - mtime) < CACHE_TTL_SECONDS:
                    payload = json.loads(cache_file.read_text(encoding="utf-8"))
                    parsed = _parse_filetree(payload)
                    if parsed:
                        _INDEX = parsed
                        _INDEX_LOADED_AT = mtime
                        return _INDEX, True
            except Exception as exc:
                logger.warning(f"读取本地 Gfriends 索引缓存失败，准备重新拉取 | error={exc}")

        if _LAST_FAIL_AT and (now - _LAST_FAIL_AT) < FAILURE_COOLDOWN_SECONDS:
            return _INDEX, bool(_INDEX)

        try:
            resp = requests.get(
                GFRIENDS_FILETREE_URL,
                proxies=_build_proxies(),
                headers={"User-Agent": "Kura-Gfriends/1.0"},
                timeout=20,
            )
            if not resp.ok:
                raise RuntimeError(f"HTTP {resp.status_code}")
            payload = resp.json()
            parsed = _parse_filetree(payload)
            if not parsed:
                raise RuntimeError("Gfriends Filetree.json 解析为空")
            _INDEX = parsed
            _INDEX_LOADED_AT = now
            _LAST_FAIL_AT = 0.0
            try:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                tmp = cache_file.with_suffix(".tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, cache_file)
            except OSError as exc:
                logger.warning(f"写入本地 Gfriends 缓存文件失败 | error={exc}")
            logger.info(f"Gfriends 演员头像索引加载完成 | count={len(_INDEX)}")
            return _INDEX, True
        except Exception as exc:
            _LAST_FAIL_AT = now
            logger.warning(f"拉取 Gfriends 演员头像索引失败，已跳过 | error={exc}")
            return _INDEX, bool(_INDEX)


def load_index() -> tuple[dict[str, str], bool]:
    """对外暴露：加载（或刷新）Gfriends 静态头像索引，返回 `(index_dict, is_available)`。"""
    return _load_index()


def lookup_in_index(
    index: dict[str, str],
    name: str,
    aliases: Iterable[str | None] | None = None,
) -> str | None:
    """使用已加载的内存索引按演员名及别名查找头像 URL（纯内存毫秒级）。"""
    if not index:
        return None
    seen: set[str] = set()
    for raw in [name, *(aliases or [])]:
        key = _normalize_actor_key(raw)
        if not key or key in seen:
            continue
        seen.add(key)
        hit = index.get(key)
        if hit:
            return hit
    return None


def lookup_avatar(
    name: str,
    aliases: Iterable[str | None] | None = None,
) -> tuple[str | None, bool]:
    """按演员名及别名查找 Gfriends 头像 URL。

    返回 `(avatar_url_or_None, index_available)`。
    """
    index, available = _load_index()
    if not available or not index:
        return None, False

    return lookup_in_index(index, name, aliases=aliases), True
