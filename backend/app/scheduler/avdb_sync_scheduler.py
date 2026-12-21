from __future__ import annotations

import base64
import csv
import hashlib
import json
import os
import re
import tempfile
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests
from Crypto.Cipher import AES
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.config import config_manager
from app.core.database import session_scope
from app.models.article import Article
from app.models.config import Config
from app.utils.movie_number import extract_primary_movie_number
from app.utils.log import logger
from app.utils.wrapper import task_monitor

# AVdb 资源包加密格式常量（与 AVdb/huiliu 保持严格一致）
RESOURCE_MANIFEST_NAME = "avdb-resource-library.json"
RESOURCE_FORMAT_NAME = "avdb-resource-library"
RESOURCE_FORMAT_VERSION = 1
DEFAULT_KDF_ITERATIONS = 200_000
STREAM_CHUNK_SIZE = 64 * 1024
DEFAULT_BATCH_SIZE = 500
_PASSWORD_DIGEST_HEX = "ca42e687df5818e2e88da0ff5b9fd2c60f7e22721f682b66c3e50485a00d06d5"
_RESOURCE_PASSWORD_DIGEST = bytes.fromhex(_PASSWORD_DIGEST_HEX)

# 默认上游仓库
DEFAULT_GITHUB_REPO_URL = "https://github.com/li-peifeng/AVdb-Only"
DEFAULT_GITEE_REPO_URL = "https://gitee.com/avdb/avdb-only"

DEFAULT_WEBSITES = ("sehuatang", "x1080x", "ltx", "ltxjav")
SYNC_WATERMARK_PREFIX = "KuraSync."

# Article 表字符串列宽上限，入库前安全截断防止 PostgreSQL 报错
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
    "x1080x": "x1080x",
    "ltx": "ltx",
    "ltx破解": "ltx",
    "ltxjav": "ltxjav",
}

_ALL_SCOPE_PATTERNS = {
    "ltxjav": re.compile(r"(?i)^[（(]?All_LTXJAV[-_](\d+)[-_](\d{4}-\d{2}-\d{2}(?:-\d{2}-\d{2}-\d{2})?)\.zip[)）]?$"),
    "ltx": re.compile(r"(?i)^[（(]?All_LTX[-_](\d+)[-_](\d{4}-\d{2}-\d{2}(?:-\d{2}-\d{2}-\d{2})?)\.zip[)）]?$"),
    "sehuatang": re.compile(r"(?i)^[（(]?All_(?:色花堂|sehuatang)[-_](\d+)[-_](\d{4}-\d{2}-\d{2}(?:-\d{2}-\d{2}-\d{2})?)\.zip[)）]?$"),
    "x1080x": re.compile(r"(?i)^[（(]?All_X1080X[-_](\d+)[-_](\d{4}-\d{2}-\d{2}(?:-\d{2}-\d{2}-\d{2})?)\.zip[)）]?$"),
}
_RECENT_30D_PATTERN = re.compile(
    r"(?i)^[（(]?30D(?:[-_](色花堂|sehuatang|x1080x|ltx|ltxjav))?[-_](\d{4}-\d{2}-\d{2}(?:-\d{2}-\d{2}-\d{2})?)\.zip[)）]?$"
)


class AvdbSyncError(RuntimeError):
    """AVdb 云端库同步异常。"""


def normalize_website(raw: str | None) -> str:
    """将站点别名归一化为标准标识。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    return _WEBSITE_ALIAS_MAP.get(text) or _WEBSITE_ALIAS_MAP.get(text.lower()) or ""


def _watermark_key(website: str) -> str:
    return f"{SYNC_WATERMARK_PREFIX}{website}"


def _build_proxies(source: str) -> dict[str, str] | None:
    """GitHub 遵循全局代理设置，Gitee 镜像直连。"""
    if source == "gitee":
        return None
    proxy = str(getattr(config_manager.get(), "PROXY", "") or "").strip()
    if not proxy:
        return None
    return {"http": proxy, "https": proxy}


def _parse_repo_owner_and_name(repo_url: str) -> tuple[str, str]:
    parsed = urlparse(str(repo_url or "").strip())
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        raise AvdbSyncError(f"无效的仓库地址: {repo_url}")
    owner = parts[0]
    repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    return owner, repo


def _normalize_timestamp(raw: str) -> str:
    text = str(raw or "").strip()
    if len(text) == 10:
        return f"{text}-00-00-00"
    return text


def pick_latest_assets(entries: list[dict[str, Any]], release_kind: str) -> dict[str, dict[str, Any]]:
    """从 Release 附件列表中按站点筛选最新的增量(30D)或全量(All)资源包。"""
    picked: dict[str, dict[str, Any]] = {}
    for entry in entries:
        name = str(entry.get("name") or "").strip()
        download_url = str(entry.get("download_url") or "").strip()
        source = str(entry.get("source") or "").strip()
        if not name or not download_url:
            continue

        if release_kind == "recent":
            match = _RECENT_30D_PATTERN.match(name)
            if not match:
                continue
            site = normalize_website(match.group(1))
            if not site:
                continue
            ts = _normalize_timestamp(match.group(2))
            prev = picked.get(site)
            if not prev or ts > prev["sort_timestamp"]:
                picked[site] = {
                    "website": site,
                    "name": name,
                    "timestamp": match.group(2),
                    "sort_timestamp": ts,
                    "download_url": download_url,
                    "source": source,
                }
        else:
            for site, pattern in _ALL_SCOPE_PATTERNS.items():
                match = pattern.match(name)
                if not match:
                    continue
                count = int(match.group(1))
                ts = _normalize_timestamp(match.group(2))
                prev = picked.get(site)
                if not prev or ts > prev["sort_timestamp"] or (
                    ts == prev["sort_timestamp"] and count > prev.get("count", 0)
                ):
                    picked[site] = {
                        "website": site,
                        "name": name,
                        "count": count,
                        "timestamp": match.group(2),
                        "sort_timestamp": ts,
                        "download_url": download_url,
                        "source": source,
                    }
    return picked


def _fetch_github_release_assets(github_token: str = "", repo_url: str = DEFAULT_GITHUB_REPO_URL) -> list[dict[str, Any]]:
    owner, repo = _parse_repo_owner_and_name(repo_url)
    api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Kura-AVdb-Sync",
    }
    if github_token:
        headers["Authorization"] = f"Bearer {github_token.strip()}"
    resp = requests.get(api_url, headers=headers, proxies=_build_proxies("github"), timeout=30)
    if not resp.ok:
        raise AvdbSyncError(f"GitHub Release 接口请求失败: HTTP {resp.status_code}")
    payload = resp.json()
    assets = []
    for item in payload.get("assets") or []:
        name = str(item.get("name") or "").strip()
        dl = str(item.get("url") or item.get("browser_download_url") or "").strip()
        if name and dl:
            assets.append({"name": name, "download_url": dl, "source": "github"})
    return assets


def _fetch_gitee_release_assets(repo_url: str = DEFAULT_GITEE_REPO_URL) -> list[dict[str, Any]]:
    owner, repo = _parse_repo_owner_and_name(repo_url)
    api_url = f"https://gitee.com/api/v5/repos/{owner}/{repo}/releases/latest"
    headers = {
        "Accept": "application/json",
        "Cache-Control": "no-cache",
        "User-Agent": "Kura-AVdb-Sync",
    }
    resp = requests.get(api_url, headers=headers, proxies=_build_proxies("gitee"), timeout=30)
    if not resp.ok:
        raise AvdbSyncError(f"Gitee Release 接口请求失败: HTTP {resp.status_code}")
    payload = resp.json()
    tag_name = str(payload.get("tag_name") or "").strip()
    assets = []
    for item in payload.get("assets") or []:
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        dl = str(item.get("browser_download_url") or "").strip()
        if not dl and tag_name:
            dl = f"{DEFAULT_GITEE_REPO_URL}/releases/download/{quote(tag_name, safe='')}/{quote(name, safe='')}"
        if dl:
            assets.append({"name": name, "download_url": dl, "source": "gitee"})
    return assets


def fetch_latest_assets(
    websites: list[str],
    source_mode: str = "auto",
    force_full: bool = False,
    github_token: str = "",
) -> tuple[str, dict[str, dict[str, Any]]]:
    """按 source_mode 获取各站点最新资源包；强制全量时固定使用 GitHub。"""
    release_kind = "all" if force_full else "recent"
    if force_full:
        sources = ["github"]
    else:
        mode = str(source_mode or "auto").strip().lower()
        if mode == "github":
            sources = ["github"]
        elif mode == "gitee":
            sources = ["gitee"]
        else:
            sources = ["github", "gitee"]

    errors: list[str] = []
    for source in sources:
        try:
            raw_assets = (
                _fetch_github_release_assets(github_token=github_token)
                if source == "github"
                else _fetch_gitee_release_assets()
            )
            picked = pick_latest_assets(raw_assets, release_kind)
            if picked:
                return source, picked
            errors.append(f"{source}: 未找到可用的 {release_kind} 资源包")
        except Exception as exc:
            logger.warning(f"AVdb 同步从 {source} 获取 Release 失败，准备切换备用源 | error={exc}")
            errors.append(f"{source}: {exc}")

    raise AvdbSyncError("所有同步源均不可用: " + "; ".join(errors))


def download_asset(asset: dict[str, Any], temp_dir: str, github_token: str = "") -> Path:
    """流式下载远程资源包到临时目录。"""
    source = str(asset.get("source") or "github")
    url = str(asset["download_url"])
    headers = {"User-Agent": "Kura-AVdb-Sync"}
    if source == "github":
        if github_token:
            headers["Authorization"] = f"Bearer {github_token.strip()}"
        if "api.github.com/repos/" in url and "/releases/assets/" in url:
            headers["Accept"] = "application/octet-stream"

    resp = requests.get(
        url,
        headers=headers,
        proxies=_build_proxies(source),
        stream=True,
        timeout=(15, 300),
    )
    try:
        if not resp.ok:
            raise AvdbSyncError(f"下载资源包失败 {asset['name']}: HTTP {resp.status_code}")
        fd, tmp_path = tempfile.mkstemp(prefix="kura-avdb-dl-", suffix=".zip", dir=temp_dir)
        os.close(fd)
        target = Path(tmp_path)
        size = 0
        with target.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=STREAM_CHUNK_SIZE):
                if chunk:
                    fh.write(chunk)
                    size += len(chunk)
        if size <= 0:
            target.unlink(missing_ok=True)
            raise AvdbSyncError(f"下载的资源包为空: {asset['name']}")
        return target
    finally:
        resp.close()


def _select_preferred_csv(zf: zipfile.ZipFile) -> zipfile.ZipInfo:
    candidates = [
        info for info in zf.infolist()
        if not info.is_dir() and info.filename.strip().lower().endswith(".csv")
    ]
    if not candidates:
        raise AvdbSyncError("资源包中未找到 CSV 文件")
    candidates.sort(key=lambda info: (info.filename.count("/"), len(info.filename), info.filename))
    return candidates[0]


def extract_csv_from_package(outer_zip_path: Path, temp_dir: str) -> tuple[Path, list[Path]]:
    """流式解密 AVdb 加密包（兼容普通 ZIP），返回解压后的 CSV 路径和待清理临时文件列表。"""
    temp_files: list[Path] = []
    with zipfile.ZipFile(outer_zip_path, "r") as outer_zip:
        names = set(outer_zip.namelist())
        if RESOURCE_MANIFEST_NAME not in names:
            csv_info = _select_preferred_csv(outer_zip)
            fd, csv_tmp = tempfile.mkstemp(prefix="kura-avdb-csv-", suffix=".csv", dir=temp_dir)
            os.close(fd)
            csv_path = Path(csv_tmp)
            temp_files.append(csv_path)
            with outer_zip.open(csv_info, "r") as src, csv_path.open("wb") as dst:
                while True:
                    chunk = src.read(STREAM_CHUNK_SIZE)
                    if not chunk:
                        break
                    dst.write(chunk)
            return csv_path, temp_files

        manifest = json.loads(outer_zip.read(RESOURCE_MANIFEST_NAME).decode("utf-8"))
        if manifest.get("format") != RESOURCE_FORMAT_NAME:
            raise AvdbSyncError(f"不支持的资源包格式: {manifest.get('format')}")
        if int(manifest.get("version") or 0) != RESOURCE_FORMAT_VERSION:
            raise AvdbSyncError(f"不支持的资源包版本: {manifest.get('version')}")

        payload_name = str(manifest.get("payload") or "").strip()
        if not payload_name or payload_name not in names:
            raise AvdbSyncError(f"资源包缺少密文条目: {payload_name}")

        salt = base64.b64decode(manifest["salt"])
        nonce = base64.b64decode(manifest["nonce"])
        tag = base64.b64decode(manifest["tag"])
        iterations = int(manifest.get("iterations") or DEFAULT_KDF_ITERATIONS)
        if len(salt) != 16 or len(nonce) != 12 or len(tag) != 16:
            raise AvdbSyncError("资源包加密元数据无效（salt/nonce/tag 长度错误）")

        key = hashlib.pbkdf2_hmac("sha256", _RESOURCE_PASSWORD_DIGEST, salt, iterations, dklen=32)
        cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)

        fd, inner_tmp = tempfile.mkstemp(prefix="kura-avdb-inner-", suffix=".zip", dir=temp_dir)
        os.close(fd)
        inner_zip_path = Path(inner_tmp)
        temp_files.append(inner_zip_path)

        try:
            with outer_zip.open(payload_name, "r") as src, inner_zip_path.open("wb") as dst:
                while True:
                    chunk = src.read(STREAM_CHUNK_SIZE)
                    if not chunk:
                        break
                    dst.write(cipher.decrypt(chunk))
            cipher.verify(tag)
        except Exception as exc:
            for p in temp_files:
                p.unlink(missing_ok=True)
            raise AvdbSyncError(f"资源包 AES-256-GCM 解密或校验失败: {exc}") from exc

    with zipfile.ZipFile(inner_zip_path, "r") as inner_zip:
        csv_info = _select_preferred_csv(inner_zip)
        fd, csv_tmp = tempfile.mkstemp(prefix="kura-avdb-csv-", suffix=".csv", dir=temp_dir)
        os.close(fd)
        csv_path = Path(csv_tmp)
        temp_files.append(csv_path)
        with inner_zip.open(csv_info, "r") as src, csv_path.open("wb") as dst:
            while True:
                chunk = src.read(STREAM_CHUNK_SIZE)
                if not chunk:
                    break
                dst.write(chunk)

    return csv_path, temp_files


def _truncate(value: str | None, max_len: int) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:max_len]


def _parse_int(raw: Any) -> int | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        try:
            val = float(text)
            return int(val) if val.is_integer() else None
        except ValueError:
            return None


def _parse_date(raw: Any) -> date | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_pg_array(inner: str) -> list[str]:
    result: list[str] = []
    token: list[str] = []
    in_quote = False
    escaped = False
    for ch in inner:
        if escaped:
            token.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_quote:
            escaped = True
            continue
        if ch == '"':
            in_quote = not in_quote
            continue
        if ch == "," and not in_quote:
            val = "".join(token).strip()
            if val and val.upper() != "NULL":
                result.append(val)
            token = []
            continue
        token.append(ch)
    if token:
        val = "".join(token).strip()
        if val and val.upper() != "NULL":
            result.append(val)
    return result


def _parse_string_list(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    text = str(raw).strip()
    if not text:
        return []
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except json.JSONDecodeError:
            pass
    if text.startswith("{") and text.endswith("}"):
        return _parse_pg_array(text[1:-1])
    if text.lower().startswith(("magnet:?", "ed2k://")):
        return [text]
    return [part.strip() for part in text.split(",") if part.strip() and part.strip().upper() != "NULL"]


def _is_truthy(raw: Any) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in {"true", "1", "yes", "t"}


def _normalize_public_image_url(raw: Any) -> str | None:
    """清洗单张图片链接：过滤 telegram 本地代理路径及非公网相对路径，并将 // 规范化为 https://。"""
    text = str(raw or "").strip()
    if not text:
        return None
    if text.startswith("/api/v1/img-proxy/telegram/"):
        return None
    if text.startswith("//"):
        return f"https:{text}"
    if text.startswith(("http://", "https://")):
        return text
    return None


def _merge_public_image_urls(raw_preview: Any, raw_original: Any) -> list[str]:
    """合并清洗后的 preview_images 与 original_images，去重并保持原始顺序。"""
    merged: list[str] = []
    seen: set[str] = set()
    for item in _parse_string_list(raw_preview) + _parse_string_list(raw_original):
        cleaned = _normalize_public_image_url(item)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            merged.append(cleaned)
    return merged


def _split_magnet_and_edk(raw_magnet: Any, raw_edk: Any) -> tuple[list[str], list[str]]:
    """合并解析 magnet 与 edk 两列，将 ed2k:// 分流至 edk 列表，其余留在 magnet，去重保序。"""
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


def map_csv_row_to_article(row: dict[str, Any], allowed_websites: set[str] | None = None) -> dict[str, Any] | None:
    """将 AVdb CSV 单行映射为 immortal Article 表插入字典，并安全截断超长列。"""
    norm_row = {str(k or "").strip().lstrip("\ufeff").lower(): v for k, v in row.items()}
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
    preview_images = _merge_public_image_urls(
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


def _get_sync_watermark(website: str) -> str | None:
    key = _watermark_key(website)
    with session_scope() as session:
        cfg = session.query(Config).filter(Config.key == key).first()
        if not cfg or not cfg.content:
            return None
        try:
            data = json.loads(cfg.content)
            return str(data.get("remote_filename") or "").strip() or None
        except json.JSONDecodeError:
            return str(cfg.content).strip() or None


def _save_sync_watermark(website: str, remote_filename: str, source: str, inserted: int) -> None:
    key = _watermark_key(website)
    payload = json.dumps(
        {
            "remote_filename": remote_filename,
            "source": source,
            "inserted": inserted,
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


def _flush_batch(session, batch: list[dict[str, Any]]) -> int:
    if not batch:
        return 0
    stmt = (
        pg_insert(Article)
        .values(batch)
        .on_conflict_do_nothing(index_elements=["tid", "website"])
    )
    result = session.execute(stmt)
    return int(result.rowcount or 0) if result.rowcount is not None and result.rowcount >= 0 else len(batch)


def stream_import_csv(
    csv_path: Path,
    allowed_websites: set[str] | None = None,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> tuple[int, int]:
    """流式读取 CSV 并按批次独立事务幂等入库（避免长事务锁大表），返回 (新增数, 跳过数)。"""
    inserted = 0
    skipped = 0
    batch: list[dict[str, Any]] = []

    with csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            mapped = map_csv_row_to_article(row, allowed_websites=allowed_websites)
            if mapped is None:
                skipped += 1
                continue
            batch.append(mapped)
            if len(batch) >= batch_size:
                with session_scope() as session:
                    added = _flush_batch(session, batch)
                inserted += added
                skipped += len(batch) - added
                batch.clear()
        if batch:
            with session_scope() as session:
                added = _flush_batch(session, batch)
            inserted += added
            skipped += len(batch) - added
            batch.clear()
    return inserted, skipped


@task_monitor
def sync_avdb_library(
    websites: list[str] | None = None,
    source_mode: str = "auto",
    force_full: bool = False,
    github_token: str = "",
) -> dict[str, Any]:
    """AVdb 云端资源库同步任务（支持双源切换、流式解密与幂等入库）。"""
    selected_sites = [normalize_website(w) or str(w).strip().lower() for w in (websites or list(DEFAULT_WEBSITES))]
    selected_sites = [w for w in selected_sites if w]
    if not selected_sites:
        selected_sites = list(DEFAULT_WEBSITES)

    logger.info(
        f"开始执行 AVdb 云端库同步 | websites={selected_sites}, source_mode={source_mode}, force_full={force_full}"
    )

    source, remote_assets = fetch_latest_assets(
        websites=selected_sites,
        source_mode=source_mode,
        force_full=bool(force_full),
        github_token=str(github_token or ""),
    )

    summary: dict[str, Any] = {
        "source": source,
        "force_full": bool(force_full),
        "total_inserted": 0,
        "total_skipped": 0,
        "sites": {},
    }

    for site in selected_sites:
        asset = remote_assets.get(site)
        if not asset:
            summary["sites"][site] = {"status": "missing", "error": "远端未找到对应资源包"}
            continue

        remote_filename = asset["name"]
        if not force_full:
            last_filename = _get_sync_watermark(site)
            if last_filename == remote_filename:
                logger.info(f"AVdb 站点无更新，跳过同步 | website={site}, remote={remote_filename}")
                summary["sites"][site] = {
                    "status": "skipped",
                    "remote_filename": remote_filename,
                    "inserted": 0,
                    "skipped": 0,
                }
                continue

        temp_dir = tempfile.mkdtemp(prefix=f"kura-avdb-{site}-")
        dl_path: Path | None = None
        extracted_temps: list[Path] = []
        try:
            dl_path = download_asset(asset, temp_dir, github_token=str(github_token or ""))
            csv_path, extracted_temps = extract_csv_from_package(dl_path, temp_dir)
            inserted, skipped = stream_import_csv(csv_path, allowed_websites={site})
            _save_sync_watermark(site, remote_filename, source, inserted)
            summary["total_inserted"] += inserted
            summary["total_skipped"] += skipped
            summary["sites"][site] = {
                "status": "ok",
                "remote_filename": remote_filename,
                "inserted": inserted,
                "skipped": skipped,
            }
            logger.info(
                f"AVdb 站点同步完成 | website={site}, remote={remote_filename}, inserted={inserted}, skipped={skipped}"
            )
        except Exception as exc:
            logger.exception(f"AVdb 站点同步失败 | website={site}, remote={remote_filename}, error={exc}")
            summary["sites"][site] = {
                "status": "failed",
                "remote_filename": remote_filename,
                "error": str(exc),
            }
        finally:
            if dl_path:
                dl_path.unlink(missing_ok=True)
            for p in extracted_temps:
                p.unlink(missing_ok=True)
            try:
                Path(temp_dir).rmdir()
            except OSError:
                pass

    summary["saved_count"] = summary["total_inserted"]
    site_parts = []
    for site, info in summary["sites"].items():
        status = info.get("status")
        if status == "ok":
            site_parts.append(f"{site}:+{info.get('inserted', 0)}")
        elif status == "skipped":
            site_parts.append(f"{site}:跳过")
        else:
            site_parts.append(f"{site}:{status}")
    summary["message"] = (
        f"AVdb 同步完成（源：{source}，新增 {summary['total_inserted']} 条，"
        f"跳过 {summary['total_skipped']} 条）"
        + (f" | {'，'.join(site_parts)}" if site_parts else "")
    )
    return summary
