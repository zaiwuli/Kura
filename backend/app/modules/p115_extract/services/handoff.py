"""`handoff/v1` 原子故障恢复清单服务（Phase 3）。

设计要点：
- Schema 标识：`kura.handoff/v1`；
- 时间有序 ID：`YYYYMMDDTHHMMSSmmmZ_<8hex>`；
- 路径脱敏为 `cloud:/...` 与 `work:/...` 别名，**绝不写入宿主机敏感绝对路径**；
- 严格执行 `.tmp -> flush + fsync -> os.replace` 原子落盘到 `data/p115_handoff/`；
- 按 `handoff_retention_days`（7~90 天，默认 30 天）清理过期清单与孤儿 `.tmp` 文件。
"""

from __future__ import annotations

import json
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

HANDOFF_SCHEMA_V1 = "kura.handoff/v1"
DEFAULT_HANDOFF_DIR = Path("data/p115_handoff")
DEFAULT_RETENTION_DAYS = 30
MIN_RETENTION_DAYS = 7
MAX_RETENTION_DAYS = 90

_SAFE_MANIFEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def clamp_retention_days(days: Any) -> int:
    try:
        val = int(days)
    except Exception:
        val = DEFAULT_RETENTION_DAYS
    return max(MIN_RETENTION_DAYS, min(MAX_RETENTION_DAYS, val))


def new_manifest_id(now: Optional[datetime] = None) -> str:
    """生成字典序时间递增的清单 ID。"""
    ts = now or _utcnow()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc)
    ms = ts.microsecond // 1000
    stamp = ts.strftime("%Y%m%dT%H%M%S") + f"{ms:03d}Z"
    return f"{stamp}_{secrets.token_hex(4)}"


def sanitize_cloud_path(path: str) -> str:
    """脱敏云端路径为 `cloud:/...` 别名。"""
    raw = str(path or "").replace("\\", "/").strip()
    if raw.startswith("cloud:"):
        return raw
    raw = "/" + raw.lstrip("/") if raw else "/"
    return f"cloud:{raw}"


def sanitize_work_path(path: str) -> str:
    """脱敏本地临时工作路径为 `work:/...` 别名，绝不暴露宿主机绝对路径。"""
    raw = str(path or "").replace("\\", "/").strip()
    if not raw:
        return "work:/"
    if raw.startswith("work:"):
        return raw
    # 仅保留任务目录或文件名相对尾段
    marker = "task-"
    idx = raw.find(marker)
    if idx != -1:
        return f"work:/{raw[idx:].lstrip('/')}"
    name = Path(raw).name
    return f"work:/{name}" if name else "work:/"


_HOST_ABS_PREFIXES = ("/tmp/", "/var/", "/home/", "/data/", "/app/", "/opt/", "/mnt/")


def _sanitize_file_entries(files: list[str] | None) -> list[str]:
    result: list[str] = []
    for item in files or []:
        text = str(item or "").replace("\\", "/").strip()
        if not text:
            continue
        # 禁止宿主机盘符或常见容器/NAS 绝对系统路径泄漏
        if re.match(r"^[A-Za-z]:/", text) or text.startswith(_HOST_ABS_PREFIXES):
            result.append(sanitize_work_path(text))
        else:
            result.append(text.lstrip("/"))
    return result


def write_handoff_manifest(
    *,
    task_id: int,
    identity: str,
    file_name: str,
    route_decision: str,
    output_cid: str,
    output_path: str,
    source_type: str = "cloud_scan",
    work_path: str = "",
    files: Optional[list[str]] = None,
    name_mapping: Optional[dict[str, str]] = None,
    postprocess: Optional[dict[str, Any]] = None,
    base_dir: Path | str = DEFAULT_HANDOFF_DIR,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """原子落盘一份 `kura.handoff/v1` 清单 JSON。"""
    ts = now or _utcnow()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc)

    manifest_id = new_manifest_id(ts)
    target_dir = Path(base_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    manifest: dict[str, Any] = {
        "schema": HANDOFF_SCHEMA_V1,
        "manifest_id": manifest_id,
        "created_at": ts.isoformat(),
        "task_id": int(task_id),
        "identity": str(identity or ""),
        "source_type": str(source_type or "cloud_scan"),
        "file_name": str(file_name or ""),
        "route_decision": str(route_decision or "cloud"),
        "output": {
            "cid": str(output_cid or ""),
            "path": sanitize_cloud_path(output_path),
            "work_ref": sanitize_work_path(work_path) if work_path else "",
        },
        "files": _sanitize_file_entries(files),
        "name_mapping": dict(name_mapping or {}),
        "postprocess": dict(postprocess or {}),
        "status": "ready",
    }

    final_path = target_dir / f"{manifest_id}.json"
    tmp_path = target_dir / f"{manifest_id}.json.tmp"
    encoded = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

    # 严格执行 .tmp -> flush + fsync -> os.replace 原子落盘
    with tmp_path.open("wb") as fp:
        fp.write(encoded)
        fp.flush()
        os.fsync(fp.fileno())
    os.replace(tmp_path, final_path)

    return manifest


def list_handoff_manifests(
    *,
    base_dir: Path | str = DEFAULT_HANDOFF_DIR,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """按时间倒序读取 `handoff/v1` 清单摘要列表。"""
    target_dir = Path(base_dir)
    if not target_dir.exists() or not target_dir.is_dir():
        return []
    files = sorted(
        (p for p in target_dir.iterdir() if p.is_file() and p.suffix == ".json"),
        key=lambda p: p.name,
        reverse=True,
    )
    items: list[dict[str, Any]] = []
    for path in files[: max(1, min(200, int(limit or 50)))]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            items.append(
                {
                    "manifest_id": str(data.get("manifest_id") or path.stem),
                    "schema": str(data.get("schema") or HANDOFF_SCHEMA_V1),
                    "created_at": str(data.get("created_at") or ""),
                    "task_id": data.get("task_id"),
                    "file_name": str(data.get("file_name") or ""),
                    "route_decision": str(data.get("route_decision") or ""),
                    "output_cid": str((data.get("output") or {}).get("cid") or ""),
                    "output_path": str((data.get("output") or {}).get("path") or ""),
                    "file_count": len(data.get("files") or []),
                    "renamed_count": len(data.get("name_mapping") or {}),
                    "status": str(data.get("status") or "ready"),
                }
            )
        except Exception:
            continue
    return items


def get_handoff_manifest(
    manifest_id: str,
    *,
    base_dir: Path | str = DEFAULT_HANDOFF_DIR,
) -> Optional[dict[str, Any]]:
    """读取单份 `handoff/v1` 清单详情（严格拦截路径穿越字符）。"""
    mid = str(manifest_id or "").strip()
    if not _SAFE_MANIFEST_ID_RE.fullmatch(mid):
        return None
    target_path = Path(base_dir) / f"{mid}.json"
    if not target_path.exists() or not target_path.is_file():
        return None
    try:
        data = json.loads(target_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def cleanup_handoff_dir(
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    base_dir: Path | str = DEFAULT_HANDOFF_DIR,
    now: Optional[datetime] = None,
) -> dict[str, int]:
    """清理过期清单与孤儿 `.tmp` 文件。"""
    target_dir = Path(base_dir)
    if not target_dir.exists() or not target_dir.is_dir():
        return {"removed_manifests": 0, "removed_tmp": 0}

    days = clamp_retention_days(retention_days)
    ts = now or _utcnow()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    else:
        ts = ts.astimezone(timezone.utc)
    cutoff_ts = (ts - timedelta(days=days)).timestamp()

    removed_manifests = 0
    removed_tmp = 0
    for path in list(target_dir.iterdir()):
        if not path.is_file():
            continue
        if path.name.endswith(".tmp"):
            try:
                path.unlink()
                removed_tmp += 1
            except OSError:
                continue
            continue
        if path.suffix != ".json":
            continue
        try:
            if path.stat().st_mtime < cutoff_ts:
                path.unlink()
                removed_manifests += 1
        except OSError:
            continue

    return {"removed_manifests": removed_manifests, "removed_tmp": removed_tmp}
