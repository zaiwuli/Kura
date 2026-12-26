"""Kura × AVdb 本地库增量同步与 Sidecar 联动调度器。

架构（方案 A）：
1. 阶段 A（可选，默认开启）：通过内网 HTTP API 驱动官方 `leolitaly/avdb:latest` Sidecar
   - 首次遇到未初始化实例时自动创建托管管理员并加密持久化凭证（无需打开 AVdb 网页）
   - 自动同步 Kura 代理配置给 AVdb
   - 触发 `/api/v1/database/articles/online/update` 并轮询至完成（异常/超时优雅降级不阻断阶段 B）
2. 阶段 B（核心）：代码层严格只读打开共享卷 SQLite（自动探测 `avdb-go/avdb.db` → `avdb.db`）或外部 PostgreSQL，
   游标分页按站增量扫描，清洗映射后幂等写入 Kura `article` 表（`ON CONFLICT (tid, website) DO NOTHING`）。
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from sqlalchemy import create_engine, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.config import config_manager
from app.core.database import session_scope
from app.core.secret_box import decrypt_secret, encrypt_secret, is_encrypted_secret
from app.enums import SystemConfigEnum
from app.models.article import Article
from app.models.config import Config
from app.modules.avdb_client import AvdbClient, AvdbClientError
from app.utils.log import logger
from app.utils.movie_number import extract_primary_movie_number
from app.utils.wrapper import task_monitor

DEFAULT_WEBSITES = ("sehuatang", "ltxjav", "ltx")
DEFAULT_AVDB_DATA_DIR = "/avdb-data"
DEFAULT_LOOKBACK_HOURS = 48
DEFAULT_POLL_TIMEOUT_SECONDS = 300
DEFAULT_FETCH_BATCH_SIZE = 2000
DEFAULT_INSERT_BATCH_SIZE = 500
DEFAULT_OTA_INTERVAL_HOURS = 24
SYNC_WATERMARK_PREFIX = "KuraSync."
OTA_WATERMARK_KEY = "KuraSync.avdb_ota"
R18_WATERMARK_KEY = "KuraSync.avdb_r18"

ARTICLE_COLUMN_MAX_LENGTHS: dict[str, int] = {
    "title": 255,
    "match_number": 64,
    "detail_url": 255,
    "section": 255,
    "category": 255,
    "website": 32,
}

_WEBSITE_ALIAS_MAP = {
    "sehuatang": "sehuatang",
    "色花堂": "sehuatang",
    "ltx": "ltx",
    "ltx破解": "ltx",
    "ltxjav": "ltxjav",
}

_SQLITE_SELECT_COLUMNS = (
    "tid, website, number, title, publish_date, magnet, preview_images, "
    "original_images, detail_url, size, size_bytes, section, category, "
    "rejected, create_time, update_time"
)

_SQLITE_SNAPSHOT_SQL = (
    "SELECT COUNT(*), COALESCE(MAX(tid), 0), "
    "MAX(COALESCE(update_time, create_time)) "
    "FROM article "
    "WHERE LOWER(website) = ? AND COALESCE(rejected, 0) = 0"
)
_SQLITE_FULL_PAGE_SQL = (
    f"SELECT {_SQLITE_SELECT_COLUMNS} FROM article "
    "WHERE LOWER(website) = ? AND COALESCE(rejected, 0) = 0 AND tid > ? "
    "ORDER BY tid ASC LIMIT ?"
)
_SQLITE_INCR_PAGE_SQL = (
    f"SELECT {_SQLITE_SELECT_COLUMNS} FROM article "
    "WHERE LOWER(website) = ? AND COALESCE(rejected, 0) = 0 AND tid > ? "
    "AND (tid > ? OR COALESCE(update_time, create_time) >= ?) "
    "ORDER BY tid ASC LIMIT ?"
)
_SQLITE_STATS_SQL = (
    "SELECT LOWER(website), COUNT(*) FROM article "
    "WHERE COALESCE(rejected, 0) = 0 GROUP BY LOWER(website)"
)
_SQLITE_R18_COUNT_SQL = "SELECT COUNT(*) FROM r18_video"
_SQLITE_R18_LOOKUP_SQL = (
    "SELECT dvd_id, service_code, title_ja, title_en, release_date, "
    "jacket_full_url, gallery_full_first_url, gallery_full_last_url "
    "FROM r18_video WHERE UPPER(dvd_id) = ? "
    "ORDER BY CASE WHEN LOWER(COALESCE(service_code, '')) = 'digital' THEN 0 ELSE 1 END ASC "
    "LIMIT 1"
)

_PG_SNAPSHOT_SQL = text(
    "SELECT COUNT(*), COALESCE(MAX(tid), 0), "
    "MAX(COALESCE(update_time, create_time)) "
    "FROM article "
    "WHERE LOWER(website) = :website AND COALESCE(rejected, FALSE) = FALSE"
)
_PG_FULL_PAGE_SQL = text(
    f"SELECT {_SQLITE_SELECT_COLUMNS} FROM article "
    "WHERE LOWER(website) = :website AND COALESCE(rejected, FALSE) = FALSE AND tid > :cursor_tid "
    "ORDER BY tid ASC LIMIT :limit"
)
_PG_INCR_PAGE_SQL = text(
    f"SELECT {_SQLITE_SELECT_COLUMNS} FROM article "
    "WHERE LOWER(website) = :website AND COALESCE(rejected, FALSE) = FALSE AND tid > :cursor_tid "
    "AND (tid > :last_max_tid OR COALESCE(update_time, create_time) >= :cutoff) "
    "ORDER BY tid ASC LIMIT :limit"
)
_PG_STATS_SQL = text(
    "SELECT LOWER(website), COUNT(*) FROM article "
    "WHERE COALESCE(rejected, FALSE) = FALSE GROUP BY LOWER(website)"
)
_PG_R18_COUNT_SQL = text("SELECT COUNT(*) FROM r18_video")
_PG_R18_LOOKUP_SQL = text(
    "SELECT dvd_id, service_code, title_ja, title_en, release_date, "
    "jacket_full_url, gallery_full_first_url, gallery_full_last_url "
    "FROM r18_video WHERE UPPER(dvd_id) = :dvd_id "
    "ORDER BY CASE WHEN LOWER(COALESCE(service_code, '')) = 'digital' THEN 0 ELSE 1 END ASC "
    "LIMIT 1"
)
_PG_SET_READ_ONLY_SQL = text("SET TRANSACTION READ ONLY")


class AvdbSyncError(RuntimeError):
    """AVdb 本地库同步异常。"""


def normalize_website(raw: str | None) -> str:
    """将站点别名归一化为标准标识。"""
    text_val = str(raw or "").strip()
    if not text_val:
        return ""
    return _WEBSITE_ALIAS_MAP.get(text_val) or _WEBSITE_ALIAS_MAP.get(text_val.lower()) or ""


def _watermark_key(website: str) -> str:
    return f"{SYNC_WATERMARK_PREFIX}{website}"


def _truncate(value: Any, max_len: int) -> str | None:
    if value is None:
        return None
    text_val = str(value).strip()
    if not text_val:
        return None
    return text_val[:max_len]


def _parse_int(raw: Any) -> int | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw)
    text_val = str(raw).strip()
    if not text_val:
        return None
    try:
        return int(float(text_val))
    except (TypeError, ValueError):
        return None


def _parse_date(raw: Any) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    text_val = str(raw).strip()
    if not text_val:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text_val[:19], fmt).date()
        except ValueError:
            continue
    try:
        return date.fromisoformat(text_val[:10])
    except ValueError:
        return None


def _parse_pg_array(inner: str) -> list[str]:
    result: list[str] = []
    cur: list[str] = []
    in_quotes = False
    escaped = False
    for ch in inner:
        if escaped:
            cur.append(ch)
            escaped = False
        elif ch == "\\" and in_quotes:
            escaped = True
        elif ch == '"':
            in_quotes = not in_quotes
        elif ch == "," and not in_quotes:
            token = "".join(cur).strip()
            if token and token.upper() != "NULL":
                result.append(token)
            cur = []
        else:
            cur.append(ch)
    tail = "".join(cur).strip()
    if tail and tail.upper() != "NULL":
        result.append(tail)
    return result


def _parse_string_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()]
    text_val = str(raw).strip()
    if not text_val or text_val in {"[]", "{}"}:
        return []
    if text_val.startswith("[") and text_val.endswith("]"):
        try:
            parsed = json.loads(text_val)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            pass
    if text_val.startswith("{") and text_val.endswith("}"):
        return _parse_pg_array(text_val[1:-1])
    if text_val.lower().startswith(("magnet:?", "ed2k://")):
        return [text_val]
    if "\n" in text_val:
        return [part.strip() for part in text_val.splitlines() if part.strip()]
    return [part.strip() for part in text_val.split(",") if part.strip() and part.strip().upper() != "NULL"]


def _is_truthy(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return raw != 0
    return str(raw or "").strip().lower() in {"true", "1", "yes", "t"}


def _normalize_public_image_url(raw: Any) -> str | None:
    """清洗单张图片链接：过滤相对路径（如 /api/v1/img-proxy/...），规范化 // 为 https://。"""
    text_val = str(raw or "").strip()
    if not text_val:
        return None
    if text_val.startswith("//"):
        return f"https:{text_val}"
    if text_val.startswith(("http://", "https://")):
        return text_val
    # 所有以 / 开头的 AVdb 内部相对路径或非法协议一律过滤，避免前端 404 裂图
    return None


def _select_public_image_urls(raw_preview: Any, raw_original: Any) -> list[str]:
    """优先解析 preview_images；仅当 preview_images 无有效公网图时回退 original_images（过滤相对路径）。"""
    preview_urls: list[str] = []
    seen: set[str] = set()
    for item in _parse_string_list(raw_preview):
        cleaned = _normalize_public_image_url(item)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            preview_urls.append(cleaned)
    if preview_urls:
        return preview_urls

    fallback_urls: list[str] = []
    for item in _parse_string_list(raw_original):
        cleaned = _normalize_public_image_url(item)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            fallback_urls.append(cleaned)
    return fallback_urls


def _split_magnet_and_edk(raw_magnet: Any, raw_edk: Any = None) -> tuple[list[str], list[str]]:
    """合并解析 magnet 与 edk，将 ed2k:// 分流至 edk 列表，其余留在 magnet，去重保序。"""
    magnets: list[str] = []
    edks: list[str] = []
    seen_magnet: set[str] = set()
    seen_edk: set[str] = set()

    for item in _parse_string_list(raw_magnet) + _parse_string_list(raw_edk):
        if item.lower().startswith("ed2k://"):
            if item not in seen_edk:
                seen_edk.add(item)
                edks.append(item)
        else:
            if item not in seen_magnet:
                seen_magnet.add(item)
                magnets.append(item)
    return magnets, edks


def map_source_row_to_article(
    row: dict[str, Any],
    allowed_websites: set[str] | None = None,
) -> dict[str, Any] | None:
    """将 AVdb article 表记录映射为 Kura Article 插入字典，并安全截断超长列。"""
    norm_row = {str(k or "").strip().lower(): v for k, v in row.items()}
    if _is_truthy(norm_row.get("rejected")):
        return None

    tid = _parse_int(norm_row.get("tid"))
    if not tid:
        return None

    raw_site = str(norm_row.get("website") or "").strip()
    website = normalize_website(raw_site) or raw_site.lower()
    website = _truncate(website, ARTICLE_COLUMN_MAX_LENGTHS["website"]) or ""
    if not website:
        return None
    if allowed_websites and website not in allowed_websites:
        return None

    title = _truncate(norm_row.get("title"), ARTICLE_COLUMN_MAX_LENGTHS["title"]) or ""
    if not title:
        return None

    match_number = _truncate(norm_row.get("match_number"), ARTICLE_COLUMN_MAX_LENGTHS["match_number"])
    if not match_number:
        raw_number = str(norm_row.get("number") or "").strip()
        if raw_number:
            first_number = next((part.strip() for part in raw_number.split(",") if part.strip()), "")
            match_number = _truncate(first_number, ARTICLE_COLUMN_MAX_LENGTHS["match_number"])
    if not match_number:
        extracted = extract_primary_movie_number(title)
        match_number = _truncate(extracted, ARTICLE_COLUMN_MAX_LENGTHS["match_number"])

    section = _truncate(norm_row.get("section"), ARTICLE_COLUMN_MAX_LENGTHS["section"]) or "default"
    category = _truncate(norm_row.get("category"), ARTICLE_COLUMN_MAX_LENGTHS["category"])
    detail_url = _truncate(norm_row.get("detail_url"), ARTICLE_COLUMN_MAX_LENGTHS["detail_url"])

    size = _parse_int(norm_row.get("size"))
    if size is not None and size < 0:
        size = None
    if size is None or size <= 0:
        size_bytes = _parse_int(norm_row.get("size_bytes"))
        if size_bytes is not None and size_bytes > 0:
            size = (size_bytes + 512 * 1024) // (1024 * 1024)

    magnets, edks = _split_magnet_and_edk(norm_row.get("magnet"), norm_row.get("edk"))
    preview_images = _select_public_image_urls(
        norm_row.get("preview_images"),
        norm_row.get("original_images"),
    )

    return {
        "tid": tid,
        "website": website,
        "title": title,
        "match_number": match_number,
        "publish_date": _parse_date(norm_row.get("publish_date")),
        "magnet": magnets,
        "edk": edks,
        "preview_images": preview_images,
        "detail_url": detail_url,
        "size": size,
        "section": section,
        "category": category,
    }


def _detect_sqlite_file_in_dir(directory: Path) -> Path | None:
    """按优先级探测 AVdb SQLite 文件：avdb-go/avdb.db → avdb.db。"""
    candidates = (
        directory / "avdb-go" / "avdb.db",
        directory / "avdb.db",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def resolve_avdb_db_source(avdb_db_url: str | None = None) -> tuple[str, str]:
    """解析 AVdb 源数据库连接。

    返回 `("sqlite", abs_file_path)` 或 `("postgresql", sqlalchemy_url)`。
    """
    raw = str(avdb_db_url or "").strip()
    if not raw:
        raw = str(os.environ.get("AVDB_DATABASE_URL") or "").strip()

    if raw:
        lower = raw.lower()
        if lower.startswith(("postgresql://", "postgresql+", "postgres://")):
            pg_url = "postgresql://" + raw[len("postgres://") :] if lower.startswith("postgres://") else raw
            return "postgresql", pg_url
        if lower.startswith("sqlite:///"):
            path_part = raw[len("sqlite:///") :]
            # 兼容 sqlite:////data/avdb.db（绝对路径）与 sqlite:///C:/...
            if path_part.startswith("/") or (len(path_part) >= 2 and path_part[1] == ":"):
                target = Path(path_part)
            else:
                target = Path("/") / path_part
            if target.is_dir():
                detected = _detect_sqlite_file_in_dir(target)
                if detected:
                    return "sqlite", str(detected.resolve())
                raise AvdbSyncError(f"在目录 {target} 中未找到 AVdb SQLite 数据库（avdb-go/avdb.db 或 avdb.db）")
            if not target.is_file():
                raise AvdbSyncError(f"AVdb SQLite 数据库文件不存在: {target}")
            return "sqlite", str(target.resolve())

        target = Path(raw)
        if target.is_dir():
            detected = _detect_sqlite_file_in_dir(target)
            if detected:
                return "sqlite", str(detected.resolve())
            raise AvdbSyncError(f"在目录 {target} 中未找到 AVdb SQLite 数据库（avdb-go/avdb.db 或 avdb.db）")
        if target.is_file():
            return "sqlite", str(target.resolve())
        raise AvdbSyncError(f"无法识别或未找到 AVdb 数据库路径: {raw}")

    data_dir = Path(str(os.environ.get("AVDB_DATA_DIR") or DEFAULT_AVDB_DATA_DIR).strip() or DEFAULT_AVDB_DATA_DIR)
    detected = _detect_sqlite_file_in_dir(data_dir)
    if detected:
        return "sqlite", str(detected.resolve())
    raise AvdbSyncError(
        f"未检测到 AVdb 数据库文件（已自动探测 {data_dir / 'avdb-go' / 'avdb.db'} 与 {data_dir / 'avdb.db'}），"
        "请确认 avdb 容器已启动并挂载共享卷，或在设置中手动指定源库地址"
    )


def _open_readonly_sqlite(db_path: str) -> sqlite3.Connection:
    """以严格只读 URI 模式打开 SQLite（兼容 WAL 并发读，零写入）。"""
    uri = Path(db_path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def _normalize_timestamp_str(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return str(value).strip()


class _AvdbSourceReader:
    """统一只读读取层：同时兼容 SQLite 与 PostgreSQL 源库。"""

    def __init__(self, kind: str, target: str):
        self.kind = kind
        self.target = target
        self._sqlite_conn: sqlite3.Connection | None = None
        self._pg_engine = None
        self._pg_conn = None

    def __enter__(self) -> _AvdbSourceReader:
        if self.kind == "sqlite":
            self._sqlite_conn = _open_readonly_sqlite(self.target)
        else:
            self._pg_engine = create_engine(
                self.target,
                pool_pre_ping=True,
                pool_size=1,
                max_overflow=0,
            )
            self._pg_conn = self._pg_engine.connect()
            self._pg_conn.execute(_PG_SET_READ_ONLY_SQL)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._sqlite_conn is not None:
            try:
                self._sqlite_conn.close()
            finally:
                self._sqlite_conn = None
        if self._pg_conn is not None:
            try:
                self._pg_conn.close()
            finally:
                self._pg_conn = None
        if self._pg_engine is not None:
            try:
                self._pg_engine.dispose()
            finally:
                self._pg_engine = None

    def get_site_counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        if self.kind == "sqlite":
            assert self._sqlite_conn is not None
            rows = self._sqlite_conn.execute(_SQLITE_STATS_SQL).fetchall()
            for site, total in rows:
                norm = normalize_website(site) or str(site or "").lower()
                if norm:
                    counts[norm] = counts.get(norm, 0) + int(total or 0)
            return counts
        assert self._pg_conn is not None
        rows = self._pg_conn.execute(_PG_STATS_SQL).fetchall()
        for site, total in rows:
            norm = normalize_website(site) or str(site or "").lower()
            if norm:
                counts[norm] = counts.get(norm, 0) + int(total or 0)
        return counts

    def get_site_snapshot(self, website: str) -> dict[str, Any]:
        site = website.lower()
        if self.kind == "sqlite":
            assert self._sqlite_conn is not None
            row = self._sqlite_conn.execute(_SQLITE_SNAPSHOT_SQL, (site,)).fetchone()
        else:
            assert self._pg_conn is not None
            row = self._pg_conn.execute(_PG_SNAPSHOT_SQL, {"website": site}).fetchone()
        if not row:
            return {"count": 0, "max_tid": 0, "max_ts": ""}
        return {
            "count": int(row[0] or 0),
            "max_tid": int(row[1] or 0),
            "max_ts": _normalize_timestamp_str(row[2]),
        }

    def iter_site_rows(
        self,
        website: str,
        *,
        full_scan: bool,
        last_max_tid: int,
        cutoff_dt: datetime,
        page_size: int = DEFAULT_FETCH_BATCH_SIZE,
    ) -> Iterator[dict[str, Any]]:
        site = website.lower()
        cursor_tid = 0
        cutoff_str = cutoff_dt.strftime("%Y-%m-%d %H:%M:%S")

        while True:
            if self.kind == "sqlite":
                assert self._sqlite_conn is not None
                if full_scan:
                    rows = self._sqlite_conn.execute(
                        _SQLITE_FULL_PAGE_SQL,
                        (site, cursor_tid, page_size),
                    ).fetchall()
                else:
                    rows = self._sqlite_conn.execute(
                        _SQLITE_INCR_PAGE_SQL,
                        (site, cursor_tid, last_max_tid, cutoff_str, page_size),
                    ).fetchall()
                if not rows:
                    break
                for row in rows:
                    item = dict(row)
                    cursor_tid = max(cursor_tid, int(item.get("tid") or 0))
                    yield item
            else:
                assert self._pg_conn is not None
                if full_scan:
                    res = self._pg_conn.execute(
                        _PG_FULL_PAGE_SQL,
                        {"website": site, "cursor_tid": cursor_tid, "limit": page_size},
                    )
                else:
                    res = self._pg_conn.execute(
                        _PG_INCR_PAGE_SQL,
                        {
                            "website": site,
                            "cursor_tid": cursor_tid,
                            "last_max_tid": last_max_tid,
                            "cutoff": cutoff_dt.replace(tzinfo=None),
                            "limit": page_size,
                        },
                    )
                rows = res.mappings().all()
                if not rows:
                    break
                for row in rows:
                    item = dict(row)
                    cursor_tid = max(cursor_tid, int(item.get("tid") or 0))
                    yield item


    def get_r18_count(self) -> int:
        try:
            if self.kind == "sqlite":
                assert self._sqlite_conn is not None
                row = self._sqlite_conn.execute(_SQLITE_R18_COUNT_SQL).fetchone()
            else:
                assert self._pg_conn is not None
                row = self._pg_conn.execute(_PG_R18_COUNT_SQL).fetchone()
            return int(row[0] or 0) if row else 0
        except Exception:
            return 0

    def lookup_r18_video(self, dvd_id_upper: str) -> dict[str, Any] | None:
        try:
            if self.kind == "sqlite":
                assert self._sqlite_conn is not None
                row = self._sqlite_conn.execute(_SQLITE_R18_LOOKUP_SQL, (dvd_id_upper,)).fetchone()
                return dict(row) if row is not None else None
            assert self._pg_conn is not None
            row = self._pg_conn.execute(_PG_R18_LOOKUP_SQL, {"dvd_id": dvd_id_upper}).mappings().first()
            return dict(row) if row is not None else None
        except Exception:
            return None


def probe_avdb_db_stats(avdb_db_url: str | None = None) -> dict[str, Any]:
    """只读探测 AVdb 源库路径及各站点文章统计与 R18 封面库条数，供设置页状态展示。"""
    kind, target = resolve_avdb_db_source(avdb_db_url)
    with _AvdbSourceReader(kind, target) as reader:
        counts = reader.get_site_counts()
        r18_count = reader.get_r18_count()
    return {
        "db_kind": kind,
        "db_target": target if kind == "sqlite" else "postgresql://***",
        "site_counts": counts,
        "total_articles": sum(counts.values()),
        "r18_count": r18_count,
    }


def query_avdb_r18_videos(
    numbers: list[str],
    *,
    avdb_db_url: str | None = None,
    force: bool = False,
) -> dict[str, dict[str, Any]]:
    """从 AVdb 共享卷只读查询 r18_video 本地高清封面与元数据（不向 Kura 搬表）。"""
    cleaned_numbers: list[str] = []
    seen: set[str] = set()
    for raw in numbers or []:
        norm = str(raw or "").strip().upper()
        if norm and norm not in seen:
            seen.add(norm)
            cleaned_numbers.append(norm)
    if not cleaned_numbers:
        return {}

    sidecar_cfg = _load_sidecar_config_raw()
    if not force and not bool(sidecar_cfg.get("r18_cover_enabled", True)):
        return {}

    effective_db_url = str(avdb_db_url or "").strip() or str(sidecar_cfg.get("db_url") or "").strip()
    try:
        kind, target = resolve_avdb_db_source(effective_db_url)
    except AvdbSyncError:
        return {}

    results: dict[str, dict[str, Any]] = {}
    try:
        with _AvdbSourceReader(kind, target) as reader:
            for norm in cleaned_numbers:
                compact = norm.replace("-", "")
                candidates = [norm] if compact == norm else [norm, compact]
                hit = None
                for cand in candidates:
                    hit = reader.lookup_r18_video(cand)
                    if hit:
                        break
                if not hit:
                    continue
                jacket = _normalize_public_image_url(hit.get("jacket_full_url"))
                stills: list[str] = []
                for key in ("gallery_full_first_url", "gallery_full_last_url"):
                    cleaned = _normalize_public_image_url(hit.get(key))
                    if cleaned and cleaned not in stills:
                        stills.append(cleaned)
                poster = jacket or (stills[0] if stills else "")
                if not poster and not hit.get("title_ja") and not hit.get("title_en"):
                    continue
                results[norm] = {
                    "number": norm,
                    "title": str(hit.get("title_ja") or hit.get("title_en") or "").strip() or None,
                    "release_date": _parse_date(hit.get("release_date")),
                    "poster": poster,
                    "banner": poster,
                    "still_photos": stills,
                }
    except Exception as exc:
        logger.warning(f"只读查询 AVdb r18_video 异常，已安全跳过 | error={exc}")
        return {}
    return results


def _get_sync_watermark(website: str) -> dict[str, Any]:
    key = _watermark_key(website)
    with session_scope() as session:
        cfg = session.query(Config).filter(Config.key == key).first()
        if not cfg or not cfg.content:
            return {}
        try:
            data = json.loads(cfg.content)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}


def _save_sync_watermark(
    website: str,
    *,
    snapshot: dict[str, Any],
    source_kind: str,
    inserted: int,
) -> None:
    key = _watermark_key(website)
    payload = json.dumps(
        {
            "source_kind": source_kind,
            "count": int(snapshot.get("count") or 0),
            "max_tid": int(snapshot.get("max_tid") or 0),
            "max_ts": str(snapshot.get("max_ts") or ""),
            "inserted": int(inserted),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        },
        ensure_ascii=False,
    )
    with session_scope() as session:
        cfg = session.query(Config).filter(Config.key == key).first()
        if cfg:
            cfg.content = payload
        else:
            session.add(Config(key=key, content=payload))


def _load_sidecar_config_raw() -> dict[str, Any]:
    try:
        with session_scope() as session:
            cfg = (
                session.query(Config)
                .filter(Config.key == SystemConfigEnum.AVDB_SIDECAR_CONFIG.value)
                .first()
            )
            if not cfg or not cfg.content:
                return {}
            data = json.loads(cfg.content)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _persist_managed_credentials(username: str, password: str, auto_managed: bool) -> None:
    encrypted_password = encrypt_secret(password) if password else ""
    with session_scope() as session:
        cfg = (
            session.query(Config)
            .filter(Config.key == SystemConfigEnum.AVDB_SIDECAR_CONFIG.value)
            .first()
        )
        data: dict[str, Any] = {}
        if cfg and cfg.content:
            try:
                parsed = json.loads(cfg.content)
                if isinstance(parsed, dict):
                    data = parsed
            except json.JSONDecodeError:
                data = {}
        data["username"] = username
        data["password"] = encrypted_password
        data["auto_managed"] = bool(auto_managed)
        serialized = json.dumps(data, ensure_ascii=False)
        if cfg:
            cfg.content = serialized
        else:
            session.add(
                Config(
                    key=SystemConfigEnum.AVDB_SIDECAR_CONFIG.value,
                    content=serialized,
                )
            )


def _decrypt_stored_password(raw_password: str) -> str:
    text_val = str(raw_password or "").strip()
    if not text_val:
        return ""
    if is_encrypted_secret(text_val):
        try:
            return decrypt_secret(text_val)
        except Exception as exc:
            logger.warning(f"解密已保存的 AVdb 密码失败: {exc}")
            return ""
    return text_val


def _resolve_proxy_for_avdb(sidecar_cfg: dict[str, Any]) -> str | None:
    if not sidecar_cfg.get("sync_proxy", True):
        return None
    override = str(sidecar_cfg.get("proxy_override") or "").strip()
    if override:
        return override
    global_proxy = str(getattr(config_manager.get(), "PROXY", "") or "").strip()
    return global_proxy


def _resolve_trawl_url_for_avdb() -> str | None:
    raw = getattr(config_manager.get(), "TRAWL_URL", None)
    if raw is None:
        return None
    cleaned = str(raw).strip()
    return cleaned or None


def _get_ota_state() -> dict[str, Any]:
    with session_scope() as session:
        cfg = session.query(Config).filter(Config.key == OTA_WATERMARK_KEY).first()
        if not cfg or not cfg.content:
            return {}
        try:
            data = json.loads(cfg.content)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}


def _save_ota_state(ota_result: dict[str, Any]) -> None:
    payload = json.dumps(
        {
            "last_checked_at": datetime.now(timezone.utc).isoformat(),
            "current_version": str(ota_result.get("current_version") or ""),
            "latest_version": str(ota_result.get("latest_version") or ""),
            "applied": bool(ota_result.get("applied")),
            "message": str(ota_result.get("message") or ""),
        },
        ensure_ascii=False,
    )
    with session_scope() as session:
        cfg = session.query(Config).filter(Config.key == OTA_WATERMARK_KEY).first()
        if cfg:
            cfg.content = payload
        else:
            session.add(Config(key=OTA_WATERMARK_KEY, content=payload))


def _is_daily_ota_due(ota_state: dict[str, Any], interval_hours: int = DEFAULT_OTA_INTERVAL_HOURS) -> bool:
    raw_ts = str(ota_state.get("last_checked_at") or "").strip()
    if not raw_ts:
        return True
    try:
        last_dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
        if last_dt.tzinfo is None:
            last_dt = last_dt.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - last_dt >= timedelta(hours=max(1, interval_hours))
    except ValueError:
        return True


def _run_ota_safely(
    client: AvdbClient,
    token: str,
    *,
    reason: str,
) -> dict[str, Any]:
    try:
        logger.info(f"触发 AVdb OTA 检查 | reason={reason}")
        res = client.check_and_apply_ota(token, wait_restart=True)
        _save_ota_state(res)
        logger.info(
            f"AVdb OTA 检查完成 | reason={reason}, has_update={res.get('has_update')}, applied={res.get('applied')}, msg={res.get('message')}"
        )
        return res
    except (AvdbClientError, Exception) as exc:
        logger.warning(f"AVdb OTA 检查失败（忽略并继续同步） | reason={reason}, error={exc}")
        return {"checked": False, "applied": False, "error": str(exc)}


def _get_r18_sync_state() -> dict[str, Any]:
    with session_scope() as session:
        cfg = session.query(Config).filter(Config.key == R18_WATERMARK_KEY).first()
        if not cfg or not cfg.content:
            return {}
        try:
            data = json.loads(cfg.content)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}


def _save_r18_sync_state(info: dict[str, Any]) -> None:
    payload = json.dumps(
        {
            "last_checked_at": datetime.now(timezone.utc).isoformat(),
            "mode": str(info.get("mode") or ""),
            "message": str(info.get("message") or ""),
        },
        ensure_ascii=False,
    )
    with session_scope() as session:
        cfg = session.query(Config).filter(Config.key == R18_WATERMARK_KEY).first()
        if cfg:
            cfg.content = payload
        else:
            session.add(Config(key=R18_WATERMARK_KEY, content=payload))


def _trigger_remote_avdb_update(
    *,
    api_url: str,
    websites: list[str],
    force_full: bool,
    sidecar_cfg: dict[str, Any],
    poll_timeout_seconds: int,
) -> dict[str, Any]:
    """阶段 A：通过 AVdb Sidecar HTTP API 触发上游更新并等待完成。

    若开启 `auto_ota_enabled`（默认开启）：
    - 距离上次 OTA 检查 >= 24 小时时，在拉取前自动检查并应用 OTA；
    - 拉取触发或执行报异常/失败时，若本次尚未跑过 OTA，自动尝试 OTA 升级并重试一次拉取。
    若开启 `r18_cover_enabled`（默认开启）：
    - 每 24 小时顺带驱动 AVdb 执行一次 R18.dev 封面库导入/增量更新（非阻塞，失败不阻断主同步）。
    """
    username = str(sidecar_cfg.get("username") or "").strip()
    password = _decrypt_stored_password(str(sidecar_cfg.get("password") or ""))
    auto_managed = bool(sidecar_cfg.get("auto_managed"))
    auto_ota_enabled = bool(sidecar_cfg.get("auto_ota_enabled", True))
    r18_cover_enabled = bool(sidecar_cfg.get("r18_cover_enabled", True))

    with AvdbClient(api_url) as client:
        token, new_creds = client.ensure_authenticated(username=username, password=password)
        if new_creds:
            username = new_creds["username"]
            password = new_creds["password"]
            _persist_managed_credentials(
                username,
                password,
                bool(new_creds.get("auto_managed", True)),
            )
            auto_managed = True

        proxy_url = _resolve_proxy_for_avdb(sidecar_cfg)
        github_token = (
            str(sidecar_cfg.get("github_token") or "").strip()
            if "github_token" in sidecar_cfg
            else None
        )
        client.sync_runtime_settings(
            token,
            proxy_url=proxy_url,
            github_token=github_token,
            trawl_url=_resolve_trawl_url_for_avdb(),
            silence_sidecar_extras=auto_managed and bool(new_creds),
            auto_ota_enabled=auto_ota_enabled,
        )

        ota_info: dict[str, Any] | None = None
        ota_attempted = False
        if auto_ota_enabled and _is_daily_ota_due(_get_ota_state()):
            ota_attempted = True
            ota_info = _run_ota_safely(client, token, reason="daily")
            if ota_info.get("applied") and ota_info.get("restarted"):
                token, _ = client.ensure_authenticated(username=username, password=password)

        def _do_trigger_and_wait(current_token: str) -> tuple[dict[str, Any], dict[str, Any]]:
            t_info = client.trigger_online_update(
                current_token,
                websites=websites,
                force=force_full,
            )
            w_info = client.wait_for_update_completion(
                current_token,
                timeout_seconds=poll_timeout_seconds,
            )
            return t_info, w_info

        trigger_error: Exception | None = None
        trigger_info: dict[str, Any] = {}
        wait_info: dict[str, Any] = {}
        try:
            trigger_info, wait_info = _do_trigger_and_wait(token)
        except (AvdbClientError, Exception) as exc:
            trigger_error = exc

        sync_failed = trigger_error is not None or bool(wait_info.get("error"))
        if sync_failed and auto_ota_enabled and not ota_attempted:
            ota_attempted = True
            ota_info = _run_ota_safely(client, token, reason="on_sync_failure")
            if ota_info.get("applied") and ota_info.get("restarted"):
                logger.info("AVdb OTA 更新已完成，正在重新登录并重试一次上游拉取")
                token, _ = client.ensure_authenticated(username=username, password=password)
                trigger_error = None
                trigger_info, wait_info = _do_trigger_and_wait(token)

        if trigger_error is not None:
            raise trigger_error

        r18_info: dict[str, Any] | None = None
        if r18_cover_enabled and _is_daily_ota_due(_get_r18_sync_state()):
            try:
                r18_info = client.trigger_r18_sync(token)
                _save_r18_sync_state(r18_info)
                logger.info(
                    f"已顺带触发 AVdb R18 封面库同步 | mode={r18_info.get('mode')}, msg={r18_info.get('message')}"
                )
            except (AvdbClientError, Exception) as exc:
                logger.warning(f"顺带触发 AVdb R18 封面库同步失败（忽略不影响主流程） | error={exc}")
                r18_info = {"triggered": False, "error": str(exc)}

        return {
            "triggered": True,
            "bootstrapped": bool(new_creds),
            "already_running": bool(trigger_info.get("already_running")),
            "completed": bool(wait_info.get("completed")),
            "timed_out": bool(wait_info.get("timed_out")),
            "error": str(wait_info.get("error") or ""),
            "message": str(wait_info.get("message") or trigger_info.get("message") or ""),
            "ota": ota_info,
            "r18": r18_info,
        }


def _flush_batch(session, batch: list[dict[str, Any]]) -> int:
    if not batch:
        return 0
    bind = session.get_bind()
    dialect_name = getattr(getattr(bind, "dialect", None), "name", "postgresql")
    if dialect_name == "sqlite":
        stmt = (
            sqlite_insert(Article)
            .values(batch)
            .on_conflict_do_nothing(index_elements=["tid", "website"])
        )
    else:
        stmt = (
            pg_insert(Article)
            .values(batch)
            .on_conflict_do_nothing(index_elements=["tid", "website"])
        )
    result = session.execute(stmt)
    return int(result.rowcount or 0) if result.rowcount is not None and result.rowcount >= 0 else len(batch)


def _normalize_website_list(websites: Any, fallback: list[str] | tuple[str, ...]) -> list[str]:
    raw_list = websites if websites is not None else fallback
    if isinstance(raw_list, str):
        raw_list = [part.strip() for part in raw_list.split(",") if part.strip()]
    normalized: list[str] = []
    seen: set[str] = set()
    for item in raw_list or []:
        site = normalize_website(item) or str(item or "").strip().lower()
        if site and site not in seen:
            seen.add(site)
            normalized.append(site)
    return normalized or list(DEFAULT_WEBSITES)


def _clear_avdb_staged_articles(
    *,
    api_url: str,
    sidecar_cfg: dict[str, Any],
) -> dict[str, Any]:
    """确认全部入库成功后，调用 AVdb API 清空临时 article 表。"""
    username = str(sidecar_cfg.get("username") or "").strip()
    password = _decrypt_stored_password(str(sidecar_cfg.get("password") or ""))
    with AvdbClient(api_url) as client:
        token, _ = client.ensure_authenticated(username=username, password=password)
        return client.clear_all_articles(token)


@task_monitor
def sync_avdb_library(
    websites: list[str] | None = None,
    avdb_db_url: str | None = None,
    force_full: bool = False,
    lookback_hours: int | None = None,
    trigger_remote_update: bool | None = None,
    avdb_api_url: str | None = None,
    poll_timeout_seconds: int | None = None,
    clear_avdb_articles_after_sync: bool | None = None,
    **kwargs,
) -> dict[str, Any]:
    """从 AVdb Sidecar 拉取上游并增量同步本地库到 Kura Article 表。"""
    _ = kwargs
    sidecar_cfg = _load_sidecar_config_raw()

    default_sites = sidecar_cfg.get("websites") or list(DEFAULT_WEBSITES)
    target_websites = _normalize_website_list(websites, default_sites)

    effective_lookback = int(
        lookback_hours
        if lookback_hours is not None
        else (sidecar_cfg.get("lookback_hours") or DEFAULT_LOOKBACK_HOURS)
    )
    effective_lookback = max(1, effective_lookback)

    effective_poll_timeout = int(
        poll_timeout_seconds
        if poll_timeout_seconds is not None
        else (sidecar_cfg.get("poll_timeout_seconds") or DEFAULT_POLL_TIMEOUT_SECONDS)
    )

    effective_api_url = (
        str(avdb_api_url or "").strip()
        or str(sidecar_cfg.get("api_url") or "").strip()
        or str(os.environ.get("AVDB_API_URL") or "").strip()
    )
    effective_db_url = (
        str(avdb_db_url or "").strip()
        or str(sidecar_cfg.get("db_url") or "").strip()
    )
    should_trigger_remote = (
        bool(trigger_remote_update)
        if trigger_remote_update is not None
        else bool(sidecar_cfg.get("trigger_remote_update", True))
    )
    should_clear_after = (
        bool(clear_avdb_articles_after_sync)
        if clear_avdb_articles_after_sync is not None
        else bool(sidecar_cfg.get("clear_avdb_articles_after_sync", True))
    )

    # 阶段 A：联动触发 AVdb Sidecar 更新上游（失败仅告警降级，不阻断本地读取）
    remote_result: dict[str, Any] = {"triggered": False, "skipped_reason": ""}
    if should_trigger_remote and effective_api_url:
        try:
            logger.info(
                f"开始通过 AVdb Sidecar 触发上游更新 | api_url={effective_api_url}, websites={target_websites}, force_full={force_full}"
            )
            remote_result = _trigger_remote_avdb_update(
                api_url=effective_api_url,
                websites=target_websites,
                force_full=bool(force_full),
                sidecar_cfg=sidecar_cfg,
                poll_timeout_seconds=effective_poll_timeout,
            )
            if remote_result.get("error"):
                logger.warning(f"AVdb 远端更新结束但存在告警，继续读取本地库 | detail={remote_result['error']}")
        except (AvdbClientError, Exception) as exc:
            logger.warning(f"触发 AVdb 远端更新失败，降级为直接读取本地库 | error={exc}")
            remote_result = {"triggered": False, "error": str(exc)}
    else:
        remote_result["skipped_reason"] = (
            "未配置 AVDB_API_URL" if should_trigger_remote else "已关闭远端触发"
        )

    # 阶段 B：只读连接 AVdb 源库并按站点游标增量入库
    source_kind, source_target = resolve_avdb_db_source(effective_db_url)
    logger.info(
        f"开始同步 AVdb 本地库 | kind={source_kind}, websites={target_websites}, force_full={force_full}, lookback_hours={effective_lookback}"
    )

    total_saved = 0
    total_skipped = 0
    total_source_rows = 0
    per_site: dict[str, dict[str, Any]] = {}
    cutoff_dt = datetime.now(timezone.utc) - timedelta(hours=effective_lookback)

    with _AvdbSourceReader(source_kind, source_target) as reader:
        for site in target_websites:
            snapshot = reader.get_site_snapshot(site)
            total_source_rows += int(snapshot.get("count") or 0)
            prev_wm = _get_sync_watermark(site)

            if should_clear_after and int(snapshot.get("count") or 0) == 0:
                per_site[site] = {
                    "status": "up_to_date",
                    "saved": 0,
                    "skipped": 0,
                    "source_count": 0,
                }
                continue

            if (
                not force_full
                and not should_clear_after
                and prev_wm
                and int(prev_wm.get("count", -1)) == snapshot["count"]
                and int(prev_wm.get("max_tid", -1)) == snapshot["max_tid"]
                and str(prev_wm.get("max_ts", "")) == snapshot["max_ts"]
            ):
                per_site[site] = {
                    "status": "up_to_date",
                    "saved": 0,
                    "skipped": 0,
                    "source_count": snapshot["count"],
                }
                continue

            has_watermark = bool(prev_wm and int(prev_wm.get("max_tid") or 0) > 0)
            # 开启“同步后清空”时 AVdb 内仅存本轮新拉取的中转批，直接全扫并依赖 ON CONFLICT DO NOTHING 去重，避免水位错位
            use_full_scan = bool(force_full) or should_clear_after or not has_watermark
            last_max_tid = int(prev_wm.get("max_tid") or 0) if has_watermark else 0

            site_saved = 0
            site_skipped = 0
            batch: list[dict[str, Any]] = []

            for raw_row in reader.iter_site_rows(
                site,
                full_scan=use_full_scan,
                last_max_tid=last_max_tid,
                cutoff_dt=cutoff_dt,
            ):
                mapped = map_source_row_to_article(raw_row, allowed_websites={site})
                if mapped is None:
                    site_skipped += 1
                    continue
                batch.append(mapped)
                if len(batch) >= DEFAULT_INSERT_BATCH_SIZE:
                    with session_scope() as session:
                        added = _flush_batch(session, batch)
                    site_saved += added
                    site_skipped += len(batch) - added
                    batch.clear()

            if batch:
                with session_scope() as session:
                    added = _flush_batch(session, batch)
                site_saved += added
                site_skipped += len(batch) - added
                batch.clear()

            _save_sync_watermark(
                site,
                snapshot=snapshot,
                source_kind=source_kind,
                inserted=site_saved,
            )
            total_saved += site_saved
            total_skipped += site_skipped
            per_site[site] = {
                "status": "synced",
                "mode": "full" if use_full_scan else "incremental",
                "saved": site_saved,
                "skipped": site_skipped,
                "source_count": snapshot["count"],
            }

    clear_result: dict[str, Any] | None = None
    if should_clear_after and effective_api_url and total_source_rows > 0:
        try:
            refreshed_cfg = _load_sidecar_config_raw()
            clear_result = _clear_avdb_staged_articles(
                api_url=effective_api_url,
                sidecar_cfg=refreshed_cfg or sidecar_cfg,
            )
            logger.info(
                f"已清理 AVdb 临时文章表 | deleted={clear_result.get('deleted', 0)}, message={clear_result.get('message')}"
            )
        except (AvdbClientError, Exception) as exc:
            logger.warning(f"同步完成后清理 AVdb 临时文章表失败（不影响已入库数据） | error={exc}")
            clear_result = {"cleared": False, "error": str(exc)}

    site_summary = ", ".join(
        f"{site}:+{info['saved']}({info['status']})" for site, info in per_site.items()
    )
    clear_suffix = (
        f" | 已清理 AVdb 临时文章 {clear_result.get('deleted', 0)} 条"
        if clear_result and clear_result.get("cleared")
        else ""
    )
    message = f"AVdb 本地库同步完成 | 新增 {total_saved} 条，跳过 {total_skipped} 条 | {site_summary}{clear_suffix}"
    logger.info(message)
    return {
        "saved_count": total_saved,
        "skipped_count": total_skipped,
        "source_kind": source_kind,
        "remote_update": remote_result,
        "cleared_avdb_articles": clear_result,
        "per_site": per_site,
        "message": message,
    }
