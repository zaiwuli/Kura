from __future__ import annotations

import base64
import hashlib
import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

import requests

from app.core.config import config_manager
from app.core.database import session_scope
from app.models.cast import Cast
from app.models.config import Config
from app.utils.log import logger
from app.utils.wrapper import task_monitor

# 默认演员映射表远程地址
DEFAULT_RAW_URL = "https://raw.githubusercontent.com/li-peifeng/Jav-Actors-Mapping/main/actor-mapping.xml"
GITHUB_CONTENTS_API_URL = (
    "https://api.github.com/repos/li-peifeng/Jav-Actors-Mapping/contents/actor-mapping.xml"
)
ACTOR_MAPPING_WATERMARK_KEY = "KuraSync.actor_mapping"
BATCH_SIZE = 500
MAX_NAME_LEN = 255


def _truncate(value: str | None, max_len: int = MAX_NAME_LEN) -> str:
    text = str(value or "").strip()
    if len(text) <= max_len:
        return text
    return text[:max_len]


def _build_proxies() -> dict[str, str] | None:
    proxy = str(getattr(config_manager.get(), "PROXY", "") or "").strip()
    if not proxy:
        return None
    return {"http": proxy, "https": proxy}


def _build_headers(github_token: str | None = None, accept: str | None = None) -> dict[str, str]:
    headers: dict[str, str] = {"User-Agent": "Kura-ActorMappingSync/1.0"}
    if accept:
        headers["Accept"] = accept
    token = str(github_token or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _fetch_actor_mapping_xml(
    source_url: str | None = None,
    github_token: str | None = None,
) -> tuple[bytes, str]:
    """拉取 actor-mapping.xml 原始内容，优先 raw 地址，必要时回退 GitHub API。"""
    proxies = _build_proxies()
    custom_url = str(source_url or "").strip()
    if custom_url:
        resp = requests.get(
            custom_url,
            headers=_build_headers(github_token),
            proxies=proxies,
            timeout=30,
        )
        resp.raise_for_status()
        return resp.content, custom_url

    try:
        resp = requests.get(
            DEFAULT_RAW_URL,
            headers=_build_headers(github_token),
            proxies=proxies,
            timeout=30,
        )
        resp.raise_for_status()
        return resp.content, DEFAULT_RAW_URL
    except Exception as raw_exc:
        logger.warning(f"拉取 raw actor-mapping.xml 失败，尝试回退 GitHub API: {raw_exc}")

    api_resp = requests.get(
        GITHUB_CONTENTS_API_URL,
        headers=_build_headers(github_token, accept="application/vnd.github+json"),
        proxies=proxies,
        timeout=30,
    )
    api_resp.raise_for_status()
    data = api_resp.json()
    encoded = data.get("content")
    if encoded and str(data.get("encoding") or "").lower() == "base64":
        return base64.b64decode(encoded), GITHUB_CONTENTS_API_URL

    download_url = str(data.get("download_url") or "").strip()
    if not download_url:
        raise RuntimeError("GitHub API 响应中未包含 content 或 download_url")
    dl_resp = requests.get(
        download_url,
        headers=_build_headers(github_token),
        proxies=proxies,
        timeout=30,
    )
    dl_resp.raise_for_status()
    return dl_resp.content, download_url


def _read_watermark(key: str = ACTOR_MAPPING_WATERMARK_KEY) -> dict[str, Any]:
    with session_scope() as session:
        row = session.query(Config).filter(Config.key == key).first()
        if not row or not row.content:
            return {}
        try:
            data = json.loads(row.content)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def _write_watermark(payload: dict[str, Any], key: str = ACTOR_MAPPING_WATERMARK_KEY) -> None:
    content = json.dumps(payload, ensure_ascii=False)
    with session_scope() as session:
        row = session.query(Config).filter(Config.key == key).first()
        if row is None:
            session.add(Config(key=key, content=content))
        else:
            row.content = content


def _split_aliases(raw: str | None) -> list[str]:
    if not raw:
        return []
    result: list[str] = []
    for part in str(raw).replace("，", ",").split(","):
        cleaned = _truncate(part)
        if cleaned and cleaned not in result:
            result.append(cleaned)
    return result


def _merge_former_names(
    existing: list[str] | None,
    incoming: list[str],
    primary_name: str,
) -> list[str]:
    """合并演员别名列表，去重保序并排除主名称。"""
    merged: list[str] = []
    seen: set[str] = set()
    primary = _truncate(primary_name)
    for item in [*(existing or []), *incoming]:
        cleaned = _truncate(item)
        if not cleaned or cleaned == primary or cleaned in seen:
            continue
        seen.add(cleaned)
        merged.append(cleaned)
    return merged


def parse_actor_mapping_xml(xml_bytes: bytes) -> list[dict[str, Any]]:
    """使用标准库解析 actor-mapping.xml，返回去重后的演员映射记录列表。"""
    root = ET.fromstring(xml_bytes)
    by_name: dict[str, dict[str, Any]] = {}

    nodes = root.findall(".//actor/a") or root.findall("./a") or list(root)
    for elem in nodes:
        attrib = {str(k).lower(): str(v).strip() for k, v in (elem.attrib or {}).items() if v}

        def _get(key: str) -> str:
            if attrib.get(key):
                return attrib[key]
            child = elem.find(key)
            if child is not None and child.text:
                return child.text.strip()
            return ""

        jp = _get("jp")
        zh = _get("zh_cn") or _get("zh") or _get("cn_name")
        tw = _get("zh_tw") or _get("tw")
        en = _get("en")
        raw_name = _get("name") or jp or tw or zh or en
        name = _truncate(raw_name)
        if not name:
            continue

        cn_name = _truncate(zh or tw) or None
        raw_aliases: list[str] = []
        for candidate in (jp, tw, zh, en, _get("alias")):
            raw_aliases.extend(_split_aliases(candidate))
        raw_aliases.extend(_split_aliases(_get("keyword")))
        aliases = _merge_former_names(None, raw_aliases, name)

        if name in by_name:
            entry = by_name[name]
            if cn_name and not entry.get("cn_name"):
                entry["cn_name"] = cn_name
            entry["aliases"] = _merge_former_names(entry.get("aliases"), aliases, name)
        else:
            by_name[name] = {
                "name": name,
                "cn_name": cn_name,
                "aliases": aliases,
            }

    return list(by_name.values())


@task_monitor
def sync_actor_mapping(
    force_refresh: bool = False,
    github_token: str | None = None,
    source_url: str | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """同步远程 actor-mapping.xml 到本地 cast 表。"""
    xml_bytes, resolved_url = _fetch_actor_mapping_xml(
        source_url=source_url,
        github_token=github_token,
    )
    sha256 = hashlib.sha256(xml_bytes).hexdigest()

    watermark = _read_watermark()
    if (
        not force_refresh
        and watermark.get("sha256") == sha256
        and int(watermark.get("record_count", 1) or 0) > 0
    ):
        logger.info(f"演员映射表未变化，跳过同步 | sha256={sha256}")
        return {
            "saved_count": 0,
            "inserted": 0,
            "updated": 0,
            "skipped": 0,
            "sha256": sha256,
            "message": f"演员映射表内容未变化（SHA256 一致），已跳过同步",
        }

    records = parse_actor_mapping_xml(xml_bytes)
    if not records:
        logger.warning(f"演员映射表解析结果为空，不写入水位 | sha256={sha256}, source={resolved_url}")
        return {
            "saved_count": 0,
            "inserted": 0,
            "updated": 0,
            "skipped": 0,
            "sha256": sha256,
            "message": "演员映射表解析结果为空（0 条），未更新水位",
        }
    inserted = 0
    updated = 0
    skipped = 0

    for start in range(0, len(records), BATCH_SIZE):
        batch = records[start : start + BATCH_SIZE]
        names = [item["name"] for item in batch]
        with session_scope() as session:
            existing_rows = session.query(Cast).filter(Cast.name.in_(names)).all()
            existing_map = {row.name: row for row in existing_rows}

            for item in batch:
                name = item["name"]
                cn_name = item["cn_name"]
                aliases = item["aliases"]
                row = existing_map.get(name)

                if row is None:
                    session.add(
                        Cast(
                            name=name,
                            cn_name=cn_name,
                            former_name=aliases or None,
                        )
                    )
                    inserted += 1
                    continue

                changed = False
                # 已存在的演员：不覆盖已有非空 avatar / photo
                if cn_name and row.cn_name != cn_name:
                    row.cn_name = cn_name
                    changed = True

                merged_aliases = _merge_former_names(row.former_name, aliases, name)
                if merged_aliases != list(row.former_name or []):
                    row.former_name = merged_aliases or None
                    changed = True

                if changed:
                    updated += 1
                else:
                    skipped += 1

    _write_watermark(
        {
            "sha256": sha256,
            "source_url": resolved_url,
            "record_count": len(records),
            "synced_at": datetime.now(timezone.utc).isoformat(),
        }
    )

    # 同步完演员映射表后，顺手用本地缓存的 Gfriends 索引全量回填缺失头像
    avatar_updated = 0
    try:
        from app.scheduler.movie_scheduler import backfill_missing_cast_avatars_from_gfriends

        gf_stats = backfill_missing_cast_avatars_from_gfriends()
        avatar_updated = int(gf_stats.get("updated") or 0)
    except Exception as exc:
        logger.warning(f"演员映射表同步后回填 Gfriends 头像失败（忽略不阻断）| error={exc}")

    saved_count = inserted + updated
    avatar_note = f"，本地 Gfriends 匹配补全头像 {avatar_updated} 条" if avatar_updated > 0 else ""
    message = (
        f"演员映射表同步完成：共解析 {len(records)} 条，"
        f"新增 {inserted} 条，更新 {updated} 条，跳过 {skipped} 条{avatar_note}"
    )
    logger.info(f"{message} | sha256={sha256}, source={resolved_url}")
    return {
        "saved_count": saved_count,
        "inserted": inserted,
        "updated": updated,
        "skipped": skipped,
        "avatar_updated": avatar_updated,
        "sha256": sha256,
        "message": message,
    }
