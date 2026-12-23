"""115 云解压完整分卷识别与连续性检查。

合并 `115tools` 与 `Loom` 规则：
- `.partN.rar`
- `.7z.NNN` / `.zip.NNN` / `.rar.NNN` / `.tar.NNN`
- 老式 RAR 分卷：`.rar`（首卷回收）+ `.rNN` / `.rNNN`
- 老式 ZIP 分卷：`.zip`（首卷回收）+ `.zNN` / `.zNNN`
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Iterable, Sequence

ARCHIVE_EXTENSIONS = (".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".iso")

_PART_RAR_RE = re.compile(r"(?i)^(.+)\.part(\d+)\.rar$")
_SPLIT_NUM_RE = re.compile(r"(?i)^(.+\.(?:7z|zip|rar|tar))\.(\d{3})$")
_OLD_RAR_RE = re.compile(r"(?i)^(.+)\.r(\d{2,3})$")
_OLD_ZIP_RE = re.compile(r"(?i)^(.+)\.z(\d{2,3})$")


@dataclass(frozen=True)
class RemoteFileEntry:
    """远端或本地扫描得到的轻量文件描述符。"""

    fid: str
    cid: str
    name: str
    path: str
    size: int = 0
    pickcode: str = ""
    sha1: str = ""
    is_dir: bool = False


@dataclass(frozen=True)
class VolumeGroup:
    """识别后的分卷组（或单卷归档）。"""

    identity: str
    name: str
    family: str  # single | part | split | old_rar | old_zip
    main: RemoteFileEntry
    parts: tuple[RemoteFileEntry, ...]
    complete: bool
    missing_reason: str = ""

    @property
    def total_size(self) -> int:
        return sum(max(0, int(p.size or 0)) for p in self.parts)


def is_archive_name(name: str) -> bool:
    """判断文件名是否为压缩包或分卷成员。"""
    base = PurePosixPath(str(name or "").replace("\\", "/")).name
    lower = base.lower()
    if any(lower.endswith(ext) for ext in ARCHIVE_EXTENSIONS):
        return True
    return bool(
        _PART_RAR_RE.match(base)
        or _SPLIT_NUM_RE.match(base)
        or _OLD_RAR_RE.match(base)
        or _OLD_ZIP_RE.match(base)
    )


def _match_volume_part(name: str) -> tuple[str, str, int] | None:
    """返回 `(family, base_name, sort_index)`，非分卷尾/编号卷返回 None。"""
    m = _PART_RAR_RE.match(name)
    if m:
        return ("part", m.group(1) + ".rar", int(m.group(2)))
    m = _SPLIT_NUM_RE.match(name)
    if m:
        return ("split", m.group(1), int(m.group(2)))
    m = _OLD_RAR_RE.match(name)
    if m:
        # 老式 .r00 从索引 1 开始，主卷 .rar 占索引 0
        return ("old_rar", m.group(1) + ".rar", int(m.group(2)) + 1)
    m = _OLD_ZIP_RE.match(name)
    if m:
        # 老式 .z01 从索引 1 开始，主卷 .zip 占索引 0
        return ("old_zip", m.group(1) + ".zip", int(m.group(2)))
    return None


def _compute_identity(parts: Sequence[RemoteFileEntry], family: str, base_name: str) -> str:
    payload = "|".join(
        f"{p.cid}:{p.fid}:{p.name}:{p.size}:{p.sha1}"
        for p in sorted(parts, key=lambda item: (item.fid, item.name))
    )
    digest = hashlib.sha256(f"{family}|{base_name}|{payload}".encode("utf-8")).hexdigest()
    return digest[:32]


def group_remote_volumes(files: Iterable[RemoteFileEntry]) -> list[VolumeGroup]:
    """对远端文件列表进行完整分卷分组、老式首卷回收与连续性校验。"""
    buckets: dict[tuple[str, str, str], list[tuple[int, RemoteFileEntry]]] = {}
    singles: list[RemoteFileEntry] = []

    for entry in files:
        if entry.is_dir:
            continue
        if not is_archive_name(entry.name):
            continue
        parent = str(PurePosixPath(entry.path.replace("\\", "/")).parent) if entry.path else entry.cid
        matched = _match_volume_part(entry.name)
        if matched is None:
            singles.append(entry)
            continue
        family, base_name, index = matched
        key = (parent, base_name.casefold(), family)
        buckets.setdefault(key, []).append((index, entry))

    results: list[VolumeGroup] = []
    consumed_single_keys: set[tuple[str, str]] = set()

    for (parent, base_fold, family), indexed_items in buckets.items():
        base_display = indexed_items[0][1].name
        matched0 = _match_volume_part(base_display)
        if matched0:
            base_display = matched0[1]

        main_override: RemoteFileEntry | None = None
        if family in ("old_rar", "old_zip"):
            for candidate in singles:
                cand_parent = (
                    str(PurePosixPath(candidate.path.replace("\\", "/")).parent)
                    if candidate.path
                    else candidate.cid
                )
                if cand_parent == parent and candidate.name.casefold() == base_fold:
                    main_override = candidate
                    consumed_single_keys.add((cand_parent, candidate.fid or candidate.name.casefold()))
                    break
            if main_override is not None:
                indexed_items.append((0, main_override))

        ordered = sorted(indexed_items, key=lambda item: item[0])
        indices = [idx for idx, _ in ordered]

        has_duplicates = len(indices) != len(set(indices))
        complete = True
        missing_reason = ""
        if family == "part":
            expected = list(range(1, indices[-1] + 1))
            if has_duplicates:
                complete = False
                missing_reason = "存在重复分卷编号"
            elif indices[0] != 1:
                complete = False
                missing_reason = "缺少首卷 .part1.rar"
            elif indices != expected:
                missing = sorted(set(expected) - set(indices))
                complete = False
                missing_reason = f"分卷不连续，缺少 part {missing[0]}" if missing else "存在重复分卷编号"
            elif len(indices) < 2:
                complete = False
                missing_reason = "分卷数量不足，等待 .part2.rar"
        elif family == "split":
            expected = list(range(1, indices[-1] + 1))
            if has_duplicates:
                complete = False
                missing_reason = "存在重复分卷编号"
            elif indices[0] != 1:
                complete = False
                missing_reason = "缺少首卷 .001"
            elif indices != expected:
                missing = sorted(set(expected) - set(indices))
                complete = False
                missing_reason = f"分卷不连续，缺少 .{missing[0]:03d}" if missing else "存在重复分卷编号"
            elif len(indices) < 2:
                complete = False
                missing_reason = "分卷数量不足，等待 .002"
        elif family == "old_rar":
            if main_override is None:
                complete = False
                missing_reason = "缺少主卷 .rar"
            elif has_duplicates:
                complete = False
                missing_reason = "存在重复分卷编号"
            else:
                expected = list(range(0, indices[-1] + 1))
                if indices != expected:
                    missing = sorted(set(expected) - set(indices))
                    complete = False
                    missing_reason = f"缺少老式 RAR 分卷 .r{missing[0] - 1:02d}" if missing else "存在重复分卷编号"
        elif family == "old_zip":
            if main_override is None:
                complete = False
                missing_reason = "缺少主卷 .zip"
            elif has_duplicates:
                complete = False
                missing_reason = "存在重复分卷编号"
            else:
                expected = list(range(0, indices[-1] + 1))
                if indices != expected:
                    missing = sorted(set(expected) - set(indices))
                    complete = False
                    missing_reason = f"缺少老式 ZIP 分卷 .z{missing[0]:02d}" if missing else "存在重复分卷编号"

        parts = tuple(entry for _, entry in ordered)
        main = ordered[0][1]
        identity = _compute_identity(parts, family, base_display)
        results.append(
            VolumeGroup(
                identity=identity,
                name=base_display,
                family=family,
                main=main,
                parts=parts,
                complete=complete,
                missing_reason=missing_reason,
            )
        )

    for entry in singles:
        parent = str(PurePosixPath(entry.path.replace("\\", "/")).parent) if entry.path else entry.cid
        single_key = (parent, entry.fid or entry.name.casefold())
        if single_key in consumed_single_keys:
            continue
        identity = _compute_identity((entry,), "single", entry.name)
        results.append(
            VolumeGroup(
                identity=identity,
                name=entry.name,
                family="single",
                main=entry,
                parts=(entry,),
                complete=True,
                missing_reason="",
            )
        )

    return results
