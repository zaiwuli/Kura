from __future__ import annotations

import gzip
import json
import shutil
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests

from app.api.services.r18_service import (
    is_valid_public_image_url,
    normalize_movie_number,
    upsert_r18_movie,
)
from app.core.config import config_manager
from app.core.database import session_scope
from app.models.article import Article
from app.models.config import Config
from app.models.movie import Movie
from app.utils.log import logger
from app.utils.wrapper import task_monitor

DEFAULT_GITHUB_OTA_REPO = "https://github.com/li-peifeng/R18-OTA"
DEFAULT_GITEE_OTA_REPO = "https://gitee.com/avdb/r18-ota"
R18_OTA_MANIFEST_FILENAME = "r18-update-manifest.json"
R18_OTA_WATERMARK_KEY = "KuraSync.r18_ota"
_SCAN_FETCH_SIZE = 5000
_UPSERT_BATCH_SIZE = 500
_DOWNLOAD_CHUNK_SIZE = 1024 * 1024


class R18OtaSyncError(RuntimeError):
    """R18 OTA 离线补全异常。"""


def _build_proxies(source: str) -> dict[str, str] | None:
    """GitHub 遵循全局代理，Gitee 镜像直连。"""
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
        raise R18OtaSyncError(f"无效的 R18 OTA 仓库地址：{repo_url}")
    owner = parts[0]
    repo = parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    return owner, repo


def _load_watermark() -> dict[str, Any]:
    with session_scope() as session:
        row = session.query(Config).filter(Config.key == R18_OTA_WATERMARK_KEY).first()
        if not row or not row.content:
            return {}
        try:
            data = json.loads(row.content)
            return data if isinstance(data, dict) else {}
        except (TypeError, ValueError):
            return {}


def _save_watermark(version: str, package_name: str, source: str) -> None:
    payload = json.dumps(
        {
            "version": version,
            "package_name": package_name,
            "source": source,
            "synced_at": datetime.now(timezone.utc).isoformat(),
        },
        ensure_ascii=False,
    )
    with session_scope() as session:
        row = session.query(Config).filter(Config.key == R18_OTA_WATERMARK_KEY).first()
        if row is None:
            session.add(Config(key=R18_OTA_WATERMARK_KEY, content=payload))
        else:
            row.content = payload


def _collect_target_numbers(only_missing: bool = True) -> set[str]:
    """收集本地需要补全封面的归一化番号集合。"""
    targets: set[str] = set()
    existing_with_poster: set[str] = set()
    with session_scope() as session:
        for (match_number,) in session.query(Article.match_number).filter(Article.match_number.isnot(None)).all():
            norm = normalize_movie_number(match_number)
            if norm:
                targets.add(norm)
        for number, poster, banner in session.query(Movie.number, Movie.poster, Movie.banner).all():
            norm = normalize_movie_number(number)
            if not norm:
                continue
            targets.add(norm)
            if is_valid_public_image_url(poster) or is_valid_public_image_url(banner):
                existing_with_poster.add(norm)
    if only_missing:
        targets -= existing_with_poster
    return targets


def _extract_release_package(release: dict[str, Any], source: str, headers: dict[str, str]) -> dict[str, str]:
    """从 Release JSON 中解析最新可用的 sqlite.gz 更新包信息。"""
    assets = release.get("assets") or []
    if not isinstance(assets, list):
        raise R18OtaSyncError(f"{source} Release 缺少 assets 列表")

    assets_by_name: dict[str, dict[str, Any]] = {}
    for asset in assets:
        if isinstance(asset, dict) and asset.get("name"):
            assets_by_name[str(asset["name"]).strip()] = asset

    tag_name = str(release.get("tag_name") or "").strip()
    manifest_asset = assets_by_name.get(R18_OTA_MANIFEST_FILENAME)
    if manifest_asset:
        manifest_url = str(manifest_asset.get("browser_download_url") or manifest_asset.get("url") or "").strip()
        if manifest_url:
            resp = requests.get(
                manifest_url,
                headers=headers,
                proxies=_build_proxies(source),
                timeout=20,
            )
            if resp.ok:
                manifest = resp.json() or {}
                packages = manifest.get("packages") or []
                if isinstance(packages, list) and packages:
                    pkg = packages[0]
                    asset_name = str(pkg.get("asset_name") or pkg.get("filename") or "").strip()
                    target_asset = assets_by_name.get(asset_name)
                    if target_asset:
                        dl_url = str(
                            target_asset.get("browser_download_url") or target_asset.get("url") or ""
                        ).strip()
                        if dl_url:
                            version = str(
                                pkg.get("version") or manifest.get("latest_version") or tag_name
                            ).strip()
                            return {
                                "source": source,
                                "version": version,
                                "package_name": asset_name,
                                "download_url": dl_url,
                            }

    for asset_name, asset in assets_by_name.items():
        if asset_name.lower().endswith(".sqlite.gz") or asset_name.lower().endswith(".db.gz"):
            dl_url = str(asset.get("browser_download_url") or asset.get("url") or "").strip()
            if not dl_url and source == "gitee" and tag_name:
                dl_url = f"{DEFAULT_GITEE_OTA_REPO}/releases/download/{quote(tag_name, safe='')}/{quote(asset_name, safe='')}"
            if dl_url:
                return {
                    "source": source,
                    "version": tag_name or asset_name,
                    "package_name": asset_name,
                    "download_url": dl_url,
                }

    raise R18OtaSyncError(f"{source} Release 中未找到可用的 R18 OTA sqlite.gz 包")


def _discover_latest_package(source_mode: str = "auto", github_token: str = "") -> dict[str, str]:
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
            if source == "github":
                owner, repo = _parse_repo_owner_and_name(DEFAULT_GITHUB_OTA_REPO)
                api_url = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
                headers = {
                    "Accept": "application/vnd.github+json",
                    "User-Agent": "Kura-R18-OTA-Sync",
                }
                if github_token:
                    headers["Authorization"] = f"Bearer {github_token.strip()}"
            else:
                owner, repo = _parse_repo_owner_and_name(DEFAULT_GITEE_OTA_REPO)
                api_url = f"https://gitee.com/api/v5/repos/{owner}/{repo}/releases/latest"
                headers = {
                    "Accept": "application/json",
                    "User-Agent": "Kura-R18-OTA-Sync",
                }

            resp = requests.get(api_url, headers=headers, proxies=_build_proxies(source), timeout=20)
            if not resp.ok:
                raise R18OtaSyncError(f"{source} Release 接口请求失败：HTTP {resp.status_code}")
            release = resp.json() or {}
            return _extract_release_package(release, source, headers)
        except Exception as exc:
            logger.warning(f"[R18 OTA] 从 {source} 发现更新包失败，尝试备用源 | error={exc}")
            errors.append(f"{source}: {exc}")

    raise R18OtaSyncError("全部 R18 OTA 更新源不可用：" + "; ".join(errors))


def _download_and_decompress_package(
    download_url: str,
    source: str,
    temp_dir: Path,
    github_token: str = "",
) -> Path:
    gz_path = temp_dir / "r18-ota.sqlite.gz"
    sqlite_path = temp_dir / "r18-ota.sqlite"
    headers = {"User-Agent": "Kura-R18-OTA-Sync"}
    if source == "github" and github_token:
        headers["Authorization"] = f"Bearer {github_token.strip()}"

    with requests.get(
        download_url,
        headers=headers,
        proxies=_build_proxies(source),
        stream=True,
        timeout=(15, 180),
    ) as resp:
        if not resp.ok:
            raise R18OtaSyncError(f"下载 R18 OTA 更新包失败：HTTP {resp.status_code}")
        with gz_path.open("wb") as out:
            for chunk in resp.iter_content(chunk_size=_DOWNLOAD_CHUNK_SIZE):
                if chunk:
                    out.write(chunk)

    with gzip.open(gz_path, "rb") as src, sqlite_path.open("wb") as dst:
        shutil.copyfileobj(src, dst, length=_DOWNLOAD_CHUNK_SIZE)

    gz_path.unlink(missing_ok=True)
    return sqlite_path


def _scan_sqlite_for_targets(
    sqlite_path: Path,
    target_numbers: set[str],
) -> tuple[int, dict[str, dict[str, Any]]]:
    """流式遍历 SQLite 包，仅保留命中 target_numbers 的记录（同番号优先 digital）。"""
    scanned = 0
    matched: dict[str, dict[str, Any]] = {}
    conn = sqlite3.connect(str(sqlite_path))
    conn.row_factory = sqlite3.Row
    try:
        tables = {
            str(row[0]).strip().lower()
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        table_name = "r18_video" if "r18_video" in tables else ("derived_video" if "derived_video" in tables else "")
        if not table_name:
            raise R18OtaSyncError("R18 OTA SQLite 包中未找到 r18_video 或 derived_video 表")

        if table_name == "r18_video":
            cursor = conn.execute("SELECT * FROM r18_video")
        else:
            cursor = conn.execute("SELECT * FROM derived_video")
        col_names = [desc[0].strip().lower() for desc in (cursor.description or ())]
        if "dvd_id" not in col_names:
            raise R18OtaSyncError(f"表 {table_name} 缺少 dvd_id 列")
        selected_cols = set(col_names)
        while True:
            rows = cursor.fetchmany(_SCAN_FETCH_SIZE)
            if not rows:
                break
            for row in rows:
                scanned += 1
                raw_dvd_id = row["dvd_id"]
                norm_number = normalize_movie_number(raw_dvd_id)
                if not norm_number or norm_number not in target_numbers:
                    continue

                poster_raw = row["jacket_full_url"] if "jacket_full_url" in selected_cols else ""
                poster = str(poster_raw or "").strip() if is_valid_public_image_url(poster_raw) else ""
                stills: list[str] = []
                for gallery_col in ("gallery_full_first_url", "gallery_full_last_url"):
                    if gallery_col in selected_cols:
                        g_url = str(row[gallery_col] or "").strip()
                        if is_valid_public_image_url(g_url) and g_url not in stills:
                            stills.append(g_url)

                if not poster and not stills:
                    continue

                service_code = (
                    str(row["service_code"] or "").strip().lower()
                    if "service_code" in selected_cols
                    else ""
                )
                prev = matched.get(norm_number)
                if prev is not None and prev.get("service_code") == "digital" and service_code != "digital":
                    continue

                title_ja = str(row["title_ja"] or "").strip() if "title_ja" in selected_cols else ""
                title_en = str(row["title_en"] or "").strip() if "title_en" in selected_cols else ""
                release_date = str(row["release_date"] or "").strip() if "release_date" in selected_cols else ""
                matched[norm_number] = {
                    "number": norm_number,
                    "service_code": service_code,
                    "title": title_ja or title_en or None,
                    "release_date": release_date or None,
                    "poster": poster or None,
                    "banner": poster or None,
                    "still_photos": stills,
                }
    finally:
        conn.close()

    return scanned, matched


def _apply_matched_records(matched: dict[str, dict[str, Any]]) -> tuple[int, int]:
    """按 500 条分批独立 session_scope 回填 movie 表。"""
    items = list(matched.values())
    inserted = 0
    updated = 0
    for idx in range(0, len(items), _UPSERT_BATCH_SIZE):
        batch = items[idx : idx + _UPSERT_BATCH_SIZE]
        with session_scope() as session:
            for item in batch:
                _, action = upsert_r18_movie(session, item, force_refresh=False)
                if action == "inserted":
                    inserted += 1
                elif action == "updated":
                    updated += 1
    return inserted, updated


@task_monitor
def sync_r18_posters(
    source_mode: str = "auto",
    only_missing: bool = True,
    force_full: bool = False,
    github_token: str = "",
):
    """R18 OTA 流式按需过滤回填任务。"""
    target_numbers = _collect_target_numbers(only_missing=bool(only_missing))
    if not target_numbers:
        return {
            "saved_count": 0,
            "inserted": 0,
            "updated": 0,
            "scanned": 0,
            "matched": 0,
            "version": "",
            "message": "没有需要补全封面的本地番号，已跳过下载",
        }

    package_info = _discover_latest_package(source_mode=source_mode, github_token=github_token)
    version = package_info["version"]
    package_name = package_info["package_name"]
    source = package_info["source"]

    watermark = _load_watermark()
    if (
        not force_full
        and watermark.get("version") == version
        and watermark.get("package_name") == package_name
    ):
        return {
            "saved_count": 0,
            "inserted": 0,
            "updated": 0,
            "scanned": 0,
            "matched": 0,
            "version": version,
            "message": f"R18 OTA 版本 {version} 已同步，无更新可跳过",
        }

    temp_dir = Path(tempfile.mkdtemp(prefix="kura_r18_ota_"))
    try:
        sqlite_path = _download_and_decompress_package(
            package_info["download_url"],
            source=source,
            temp_dir=temp_dir,
            github_token=github_token,
        )
        scanned, matched = _scan_sqlite_for_targets(sqlite_path, target_numbers)
        inserted, updated = _apply_matched_records(matched)
        _save_watermark(version=version, package_name=package_name, source=source)
        saved_count = inserted + updated
        return {
            "saved_count": saved_count,
            "inserted": inserted,
            "updated": updated,
            "scanned": scanned,
            "matched": len(matched),
            "version": version,
            "message": (
                f"R18 OTA 离线补全完成（{source} {version}）："
                f"扫描 {scanned} 条，命中 {len(matched)} 条，新增 {inserted} 条，更新 {updated} 条"
            ),
        }
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
