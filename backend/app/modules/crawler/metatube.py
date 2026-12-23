from __future__ import annotations

import ipaddress
import re
from datetime import date
from typing import Any
from urllib.parse import quote, urlparse

import requests

from app.core.config import config_manager
from app.utils.log import logger

DEFAULT_TIMEOUT = 15
_NUMBER_SPLIT_RE = re.compile(r'^([A-Za-z]+)(\d+)$')


def _normalize_base_url(raw: str | None) -> str:
    text = str(raw or '').strip().rstrip('/')
    if not text:
        return ''
    parsed = urlparse(text)
    if parsed.scheme.lower() not in {'http', 'https'} or not parsed.hostname:
        return ''
    return text


def _get_config(url: str | None = None, token: str | None = None) -> tuple[str, str]:
    settings = config_manager.get()
    raw_url = url if url is not None else getattr(settings, 'METATUBE_URL', None)
    raw_token = token if token is not None else getattr(settings, 'METATUBE_TOKEN', None)
    return _normalize_base_url(raw_url), str(raw_token or '').strip()


def is_configured() -> bool:
    base_url, _ = _get_config()
    return bool(base_url)


def _is_non_public_host(hostname: str) -> bool:
    host = (hostname or '').strip().lower()
    if not host or host == 'localhost' or host.endswith('.local'):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return not ip.is_global
    except ValueError:
        return False


def is_valid_public_image_url(url: str | None, *, exclude_netloc: str = '') -> bool:
    """仅允许公网 http/https 图片地址，过滤 now_printing 与 MetaTube 本机/内网地址。"""
    text = str(url or '').strip()
    if not text:
        return False
    if 'now_printing' in text.lower():
        return False
    parsed = urlparse(text)
    if parsed.scheme.lower() not in {'http', 'https'}:
        return False
    hostname = parsed.hostname or ''
    if _is_non_public_host(hostname):
        return False
    if exclude_netloc and parsed.netloc.lower() == exclude_netloc.lower():
        return False
    return True


def _clean_url(url: Any, *, exclude_netloc: str = '') -> str | None:
    text = str(url or '').strip()
    if not is_valid_public_image_url(text, exclude_netloc=exclude_netloc):
        return None
    return text


def _truncate(value: Any, max_length: int = 255) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    return text[:max_length]


def _parse_release_date(raw: Any) -> date | None:
    if isinstance(raw, date):
        return raw
    text = str(raw or '').strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _parse_duration(raw: Any) -> int | None:
    if raw is None or raw == '':
        return None
    try:
        value = int(raw)
        return value if value > 0 else None
    except (TypeError, ValueError):
        return None


def _normalize_number_key(raw: str | None) -> str:
    compact = re.sub(r'[^A-Za-z0-9]', '', str(raw or '').upper())
    compact = re.sub(r'^\d+([A-Z])', r'\1', compact)
    match = _NUMBER_SPLIT_RE.match(compact)
    if match:
        return f'{match.group(1)}{int(match.group(2))}'
    return compact


def _dedupe_strings(values: list[Any], *, exclude: str = '') -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    excluded_key = exclude.strip().lower()
    for raw in values:
        text = str(raw or '').strip()
        if not text:
            continue
        key = text.lower()
        if excluded_key and key == excluded_key:
            continue
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
    return result


def _build_headers(token: str) -> dict[str, str]:
    headers = {'Accept': 'application/json'}
    if token:
        headers['Authorization'] = f'Bearer {token}'
    return headers


def _request_json(
    path: str,
    *,
    params: dict[str, Any] | None = None,
    base_url: str | None = None,
    token: str | None = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> tuple[int, Any, bool]:
    """返回 (status_code, payload_json, is_transient_error)。"""
    resolved_base, resolved_token = _get_config(url=base_url, token=token)
    if not resolved_base:
        return 0, None, False
    full_url = f'{resolved_base}{path}'
    try:
        with requests.Session() as sess:
            sess.trust_env = False
            resp = sess.get(
                full_url,
                params=params,
                headers=_build_headers(resolved_token),
                timeout=timeout,
            )
    except requests.RequestException as exc:
        logger.warning(f'MetaTube 请求异常 | path={path}, error={exc}')
        return 0, None, True

    status = int(resp.status_code)
    if status == 404:
        return 404, None, False
    if status != 200:
        logger.warning(f'MetaTube 请求返回异常状态 | path={path}, status={status}')
        return status, None, True
    try:
        return 200, resp.json(), False
    except ValueError as exc:
        logger.warning(f'MetaTube 响应 JSON 解析失败 | path={path}, error={exc}')
        return 200, None, True


def test_connection(url: str | None = None, token: str | None = None) -> tuple[bool, dict[str, Any] | None, str]:
    """检测 MetaTube Server 连通性与鉴权。"""
    settings = config_manager.get()
    raw_url = url if url is not None else getattr(settings, 'METATUBE_URL', None)
    raw_token = token if token is not None else getattr(settings, 'METATUBE_TOKEN', None)
    base_url = _normalize_base_url(raw_url)
    resolved_token = str(raw_token or '').strip()

    if not base_url:
        return False, None, 'MetaTube Server 地址未配置或格式无效'

    try:
        with requests.Session() as sess:
            sess.trust_env = False
            resp = sess.get(
                f'{base_url}/',
                headers=_build_headers(resolved_token),
                timeout=DEFAULT_TIMEOUT,
            )
    except requests.RequestException as exc:
        return False, None, f'连接失败：{exc}'

    if resp.status_code in (401, 403):
        return False, None, f'鉴权失败（HTTP {resp.status_code}），请检查 MetaTube Token'
    if resp.status_code != 200:
        return False, None, f'连接失败（HTTP {resp.status_code}）'

    try:
        payload = resp.json() or {}
    except ValueError:
        return False, None, '连接失败：服务端返回非 JSON 响应'

    data = payload.get('data') if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return False, None, '连接失败：响应缺少 data 字段'

    app_name = str(data.get('app') or '').strip()
    version = str(data.get('version') or '').strip()
    info = {'app': app_name, 'version': version}
    version_text = f' {version if version.startswith("v") else "v" + version}' if version else ''
    return True, info, f'连接成功：{app_name or "metatube"}{version_text}'


def _pick_first_public_url(candidates: list[Any], *, exclude_netloc: str) -> str | None:
    for item in candidates:
        cleaned = _clean_url(item, exclude_netloc=exclude_netloc)
        if cleaned:
            return cleaned
    return None


def _extract_preview_images(raw_images: Any, *, exclude_netloc: str) -> list[str]:
    if not isinstance(raw_images, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in raw_images:
        candidate = ''
        if isinstance(item, str):
            candidate = item
        elif isinstance(item, dict):
            candidate = str(item.get('large_url') or item.get('url') or '').strip()
        cleaned = _clean_url(candidate, exclude_netloc=exclude_netloc)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def _convert_movie_and_casts(detail: dict[str, Any], fallback_number: str, *, exclude_netloc: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    raw_number = str(detail.get('number') or fallback_number or '').strip()
    number = re.sub(r'^\d+([A-Za-z])', r'\1', raw_number) if raw_number else fallback_number

    poster = _pick_first_public_url(
        [
            detail.get('thumb_url'),
            detail.get('big_thumb_url'),
            detail.get('cover_url'),
            detail.get('big_cover_url'),
        ],
        exclude_netloc=exclude_netloc,
    )
    banner = _pick_first_public_url(
        [
            detail.get('big_cover_url'),
            detail.get('cover_url'),
            detail.get('big_thumb_url'),
            detail.get('thumb_url'),
        ],
        exclude_netloc=exclude_netloc,
    )
    still_photos = _extract_preview_images(detail.get('preview_images'), exclude_netloc=exclude_netloc)

    cast_names: list[str] = []
    casts: list[dict[str, Any]] = []
    seen_cast_names: set[str] = set()
    for actor in (detail.get('actors') or []):
        if isinstance(actor, str):
            actor_name = actor.strip()
        elif isinstance(actor, dict):
            actor_name = str(actor.get('name') or '').strip()
        else:
            continue
        if not actor_name or actor_name in seen_cast_names:
            continue
        seen_cast_names.add(actor_name)
        cast_names.append(actor_name)
        casts.append({
            'name': actor_name,
            'former_name': [],
            'avatar': None,
        })

    genres = _dedupe_strings(list(detail.get('genres') or [])) if isinstance(detail.get('genres'), list) else []

    movie = {
        'number': _truncate(number, 255) or fallback_number,
        'title': str(detail.get('title') or '').strip() or None,
        'description': str(detail.get('summary') or '').strip() or None,
        'release_date': _parse_release_date(detail.get('release_date')),
        'duration': _parse_duration(detail.get('runtime')),
        'poster': _truncate(poster, 255),
        'banner': _truncate(banner, 255),
        'still_photos': still_photos,
        'series': _truncate(detail.get('series'), 255),
        'producer': _truncate(detail.get('maker'), 255),
        'publisher': _truncate(detail.get('label'), 255),
        'genres': genres,
        'cast_names': cast_names,
    }
    return movie, casts


def _select_movie_candidate(items: list[dict[str, Any]], target_number: str) -> dict[str, Any] | None:
    if not items:
        return None
    target_key = _normalize_number_key(target_number)
    matched = [item for item in items if isinstance(item, dict) and _normalize_number_key(item.get('number')) == target_key]
    pool = matched or [item for item in items if isinstance(item, dict)]
    if not pool:
        return None
    for item in pool:
        if item.get('cover_url') or item.get('thumb_url'):
            return item
    return pool[0]


def get_movie(number: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """按番号查询 MetaTube 影片元数据，返回与 av_base.get_movie 兼容的 (movies, casts)。"""
    query = str(number or '').strip()
    if not query:
        return [], []
    base_url, _ = _get_config()
    if not base_url:
        return [], []
    exclude_netloc = urlparse(base_url).netloc

    status, payload, transient = _request_json(
        '/v1/movies/search',
        params={'q': query, 'fallback': 'true'},
    )
    if status != 200 or transient or not isinstance(payload, dict):
        return [], []

    items = payload.get('data') or []
    if not isinstance(items, list) or not items:
        return [], []

    candidate = _select_movie_candidate(items, query)
    if not candidate:
        return [], []

    detail_data: dict[str, Any] = dict(candidate)
    provider = str(candidate.get('provider') or '').strip()
    movie_id = str(candidate.get('id') or '').strip()
    if provider and movie_id:
        d_status, d_payload, d_transient = _request_json(
            f'/v1/movies/{quote(provider, safe="")}/{quote(movie_id, safe="")}'
        )
        if d_status == 200 and not d_transient and isinstance(d_payload, dict):
            fetched = d_payload.get('data')
            if isinstance(fetched, dict):
                merged = dict(candidate)
                for key, value in fetched.items():
                    if value not in (None, '', []):
                        merged[key] = value
                detail_data = merged

    movie, casts = _convert_movie_and_casts(detail_data, query, exclude_netloc=exclude_netloc)
    return [movie], casts


def get_actor(name: str, aliases: list[str] | None = None) -> tuple[dict[str, Any] | None, bool]:
    """依次按 [name, *aliases] 去重查询演员头像。

    返回值: (actor_dict_or_none, definitive_miss)
    - 命中: ({'name': ..., 'avatar': ..., 'former_name': [...]}, False)
    - 全部明确 404/无图且无网络/5xx 异常: (None, True)
    - 遇到网络/5xx 异常或未配置: (None, False)
    """
    base_url, _ = _get_config()
    if not base_url:
        return None, False
    exclude_netloc = urlparse(base_url).netloc

    candidates = _dedupe_strings([name, *(aliases or [])])
    if not candidates:
        return None, False

    saw_transient_error = False
    saw_definitive_miss = False

    for query in candidates:
        status, payload, transient = _request_json(
            '/v1/actors/search',
            params={'q': query, 'fallback': 'true'},
        )
        if transient:
            saw_transient_error = True
            continue
        if status == 404:
            saw_definitive_miss = True
            continue
        if status != 200 or not isinstance(payload, dict):
            saw_transient_error = True
            continue

        items = payload.get('data') or []
        if not isinstance(items, list) or not items:
            saw_definitive_miss = True
            continue

        for item in items:
            if not isinstance(item, dict):
                continue
            actor_name = str(item.get('name') or query).strip() or query
            images = list(item.get('images') or []) if isinstance(item.get('images'), list) else []
            former_names: list[str] = []

            provider = str(item.get('provider') or '').strip()
            actor_id = str(item.get('id') or '').strip()
            if provider and actor_id:
                d_status, d_payload, d_transient = _request_json(
                    f'/v1/actors/{quote(provider, safe="")}/{quote(actor_id, safe="")}'
                )
                if d_status == 200 and not d_transient and isinstance(d_payload, dict):
                    detail = d_payload.get('data')
                    if isinstance(detail, dict):
                        actor_name = str(detail.get('name') or actor_name).strip() or actor_name
                        detail_images = detail.get('images')
                        if isinstance(detail_images, list) and detail_images:
                            images = list(detail_images) + images
                        raw_aliases = detail.get('aliases')
                        if isinstance(raw_aliases, list):
                            former_names = _dedupe_strings(raw_aliases, exclude=actor_name)
                elif d_transient:
                    saw_transient_error = True

            avatar = _pick_first_public_url(images, exclude_netloc=exclude_netloc)
            if avatar:
                return {
                    'name': actor_name,
                    'avatar': avatar,
                    'former_name': former_names,
                }, False

        saw_definitive_miss = True

    if saw_transient_error:
        return None, False
    return None, saw_definitive_miss
