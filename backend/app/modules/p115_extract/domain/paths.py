"""115 云解压路径安全规范化、stem 提取与内嵌密码提取。"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import PurePosixPath

# 匹配 {{密码}} 格式的内嵌解压密码
_EMBEDDED_PWD_RE = re.compile(r"\{\{([^{}\r\n]{1,128})\}\}")
# 匹配分卷与常见归档后缀（顺序按长到短）
_ARCHIVE_STEM_PATTERNS = (
    re.compile(r"(?i)^(.+)\.part\d+\.rar$"),
    re.compile(r"(?i)^(.+)\.(?:7z|zip|rar|tar)\.\d{3}$"),
    re.compile(r"(?i)^(.+)\.(?:r\d{2,3}|z\d{2,3})$"),
    re.compile(r"(?i)^(.+)\.tar\.(?:gz|bz2|xz|zst)$"),
    re.compile(r"(?i)^(.+)\.(?:zip|rar|7z|tar|gz|tgz|bz2|xz|iso)$"),
)
_UNSAFE_SEGMENT_RE = re.compile(r'[<>:"|?*\x00-\x1f]')


def normalize_posix_path(path: str) -> str:
    """规范化 POSIX 云端路径，并拦截目录穿越 (`..`) 与非法空字节。"""
    if not path:
        return "/"
    raw = str(path).replace("\\", "/").strip()
    if "\x00" in raw:
        raise ValueError("路径包含非法空字节")
    parts: list[str] = []
    for part in raw.split("/"):
        seg = part.strip()
        if not seg or seg == ".":
            continue
        if seg == "..":
            raise ValueError("检测到非法目录穿越路径")
        parts.append(seg)
    return "/" + "/".join(parts) if parts else "/"


def sanitize_folder_name(name: str, fallback: str = "archive") -> str:
    """清洗单个目录名，避免非法字符与穿越段。"""
    text = str(name or "").strip()
    text = text.replace("/", "_").replace("\\", "_")
    text = _UNSAFE_SEGMENT_RE.sub("_", text)
    text = text.strip(" .")
    if not text or text in (".", ".."):
        return fallback
    return text[:180]


def extract_embedded_passwords(*texts: str) -> list[str]:
    """从文件名或路径文本中提取 `{{pwd}}` 内嵌密码并去重保序。"""
    found: list[str] = []
    seen: set[str] = set()
    for text in texts:
        if not text:
            continue
        for match in _EMBEDDED_PWD_RE.finditer(str(text)):
            pwd = match.group(1).strip()
            if pwd and pwd not in seen:
                seen.add(pwd)
                found.append(pwd)
    return found


def strip_embedded_passwords(name: str) -> str:
    """移除文件名中的 `{{pwd}}` 占位片段，得到更整洁的目录名。"""
    cleaned = _EMBEDDED_PWD_RE.sub("", str(name or ""))
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" ._-")
    return cleaned


def extract_archive_stem(file_name: str) -> str:
    """提取压缩包基础名（去掉分卷编号与扩展名，以及 `{{pwd}}`）。"""
    base = PurePosixPath(str(file_name or "").replace("\\", "/")).name
    if not base:
        return "archive"
    stem = base
    for pattern in _ARCHIVE_STEM_PATTERNS:
        match = pattern.match(base)
        if match:
            stem = match.group(1)
            break
    stripped = strip_embedded_passwords(stem)
    return sanitize_folder_name(stripped or stem, fallback="archive")


def build_output_relative_parts(
    file_name: str,
    *,
    use_date_subdir: bool = True,
    now: datetime | None = None,
) -> list[str]:
    """构造 `YYYY-MM-DD/<stem>/`（或 `<stem>/`）双层防散落输出目录段。"""
    stem = extract_archive_stem(file_name)
    if not use_date_subdir:
        return [stem]
    ts = now or datetime.now(timezone.utc)
    date_part = ts.strftime("%Y-%m-%d")
    return [date_part, stem]


def build_output_path(
    base_path: str,
    file_name: str,
    *,
    use_date_subdir: bool = True,
    now: datetime | None = None,
) -> str:
    """拼接安全的目标输出绝对路径。"""
    root = normalize_posix_path(base_path)
    rel_parts = build_output_relative_parts(file_name, use_date_subdir=use_date_subdir, now=now)
    if root == "/":
        return "/" + "/".join(rel_parts)
    return root.rstrip("/") + "/" + "/".join(rel_parts)
