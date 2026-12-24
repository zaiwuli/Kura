"""Shared defaults and path boundaries for bounded 115 scans."""

import posixpath
from typing import Any


def clamp_scan_depth(value: Any = 3) -> int:
    try:
        return max(0, min(5, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 3


def normalize_scan_path(path: str) -> str:
    text = str(path or "").strip().replace("\\", "/")
    if not text.startswith("/"):
        raise ValueError("115 扫描目录必须使用绝对路径")
    if ".." in text.split("/"):
        raise ValueError("115 扫描目录不能包含父目录跳转")
    return "/" + posixpath.normpath(text).lstrip("/")


def normalize_scan_dir(raw: Any) -> dict[str, str]:
    raw = raw if isinstance(raw, dict) else {}
    return {key: str(raw.get(key) or "").strip() for key in ("cid", "name", "path")}


def excluded_scan_directory(cid: str, path: str, exclusions: list[dict]) -> bool:
    for ref in exclusions:
        excluded_cid = str(ref.get("cid") or "").strip()
        if excluded_cid and excluded_cid != "0" and cid == excluded_cid:
            return True
        raw_path = str(ref.get("path") or "").strip()
        if not raw_path:
            continue
        excluded_path = normalize_scan_path(raw_path)
        # The storage defaults use '/' for an unset archive/failed directory.
        if excluded_path != "/" and (path == excluded_path or path.startswith(excluded_path + "/")):
            return True
    return False


def empty_scan_result(**extra) -> dict[str, Any]:
    return {
        "scanned_sources": 0, "created": 0, "ignored": 0,
        "waiting_volumes": 0, "truncated": False, **extra,
    }
