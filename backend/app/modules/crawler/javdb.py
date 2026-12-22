import re
import time
from hashlib import md5
from urllib.parse import quote, urlparse, urlunparse

from app.core.config import config_manager
from app.utils import logger, safe_get


def get_headers():
    timestamp = int(time.time())
    secret = '71cf27bb3c0bcdf207b64abecddc970098c7421ee7203b9cdae54478478a199e7d5a6e1a57691123c1a931c057842fb73ba3b3c83bcd69c17ccf174081e3d8aa'
    md5_str = md5(f'{timestamp}{secret}'.encode()).hexdigest()
    jdsignature = f'{timestamp}.lpw6vgqzsp.{md5_str}'
    return {
        'User-Agent': 'Dart/3.5 (dart:io)',
        'accept-language': 'zh-TW',
        'jdsignature': jdsignature,
    }


def convert_image_url(old_url):
    if not old_url:
        return old_url
    parsed = urlparse(old_url)
    path_parts = parsed.path.split('/')
    if len(path_parts) < 3:
        return old_url
    new_path = '/'.join(path_parts[0:1] + path_parts[2:])
    new_parsed = parsed._replace(netloc='c0.jdbstatic.com', path=new_path)
    return urlunparse(new_parsed)


def _get_proxies():
    return {
        'http': config_manager.get().PROXY,
        'https': config_manager.get().PROXY,
    }


def _get_api_host() -> str:
    return config_manager.get().JAVDB_API_HOST or 'https://api.btyjscl.com'


def _normalize_number(number: str | None) -> str:
    return re.sub(r'[^A-Z0-9]', '', (number or '').upper())


def _convert_casts(actors):
    actors = actors or []
    casts = []
    seen = set()
    for actor in actors:
        if actor.get('gender') != 0:
            continue
        name = (actor.get('name') or '').strip()
        if not name or name in seen:
            continue
        seen.add(name)
        casts.append({
            'name': name,
            'avatar': convert_image_url(actor.get('avatar_url')) if actor.get('avatar_url') else None,
        })
    return casts


def convert_movie(movie):
    preview_images = movie.get('preview_images') or []
    tags = movie.get('tags') or []
    still_photos = []
    seen_photos = set()
    for item in preview_images:
        large_url = item.get('large_url')
        if not large_url:
            continue
        photo = convert_image_url(large_url)
        if photo in seen_photos:
            continue
        seen_photos.add(photo)
        still_photos.append(photo)

    number = movie['number']
    number = re.sub(r'^\d+([A-Za-z])', r'\1', number) if number else number
    return {
        'number': number,
        'title': movie.get('title'),
        'banner': convert_image_url(movie.get('cover_url')) if movie.get('cover_url') else None,
        'poster': convert_image_url(movie.get('cover_url')) if movie.get('cover_url') else None,
        'release_date': movie.get('release_date') or None,
        'duration': movie.get('duration'),
        'still_photos': still_photos,
        'series': movie.get('series_name'),
        'producer': movie.get('maker_name'),
        'publisher': movie.get('publisher_name'),
        'genres': [tag.get('name') for tag in tags if tag.get('name')],
    }


_API_BLOCK_SECONDS = 21600
_api_block_until = 0.0
_api_block_reason = ''


class JavDBRequestError(RuntimeError):
    """仅 strict 模式下抛出：区分请求失败与真空未命中。"""


def _api_blocked(url: str) -> bool:
    """只有排行 / 搜索这两类接口要求登录；演员推荐等匿名接口不受影响。"""
    return '/rankings' in url or '/api/v2/search' in url


def _is_api_blocked_now(url: str) -> bool:
    return _api_blocked(url) and time.time() < _api_block_until


def _block_api(reason: str, hours: float = 6):
    global _api_block_until, _api_block_reason
    _api_block_until = time.time() + hours * 3600
    _api_block_reason = reason
    logger.warning(f'JavDB App API 排行/搜索暂停 {hours:g} 小时 | {reason}')


def _request_json(url: str, strict: bool = False):
    if _is_api_blocked_now(url):
        msg = f'JavDB App API 的搜索/排行接口已暂停（{_api_block_reason or "接口要求登录"}），本轮跳过该接口'
        logger.warning(msg)
        if strict:
            raise JavDBRequestError(msg)
        return None

    headers = get_headers()
    res = safe_get(url, proxies=_get_proxies(), headers=headers, allow_redirects=True, timeout=10)
    if not res:
        if _api_blocked(url):
            _block_api('接口不可达（DNS/连接超时）', hours=6)
        if strict:
            raise JavDBRequestError(f'JavDB API 请求失败 | url={url}')
        return None
    status_code = getattr(res, 'status_code', 200)
    if status_code >= 400:
        logger.warning(f'JavDB API HTTP {status_code} | url={url}')
        if _api_blocked(url) and status_code in (401, 403):
            _block_api(f'HTTP {status_code}', hours=6)
        if strict:
            raise JavDBRequestError(f'JavDB API HTTP {status_code} | url={url}')
        return None
    try:
        data = res.json()
    except Exception:
        logger.exception(f'JavDB API 响应解析失败 | url={url}')
        if strict:
            raise JavDBRequestError(f'JavDB API 响应解析失败 | url={url}')
        return None

    if isinstance(data, dict):
        msg = str(data.get('message') or '')
        if _api_blocked(url) and ('登录' in msg or '登入' in msg or 'login' in msg.lower()):
            _block_api(msg or '接口要求登录', hours=6)
            if strict:
                raise JavDBRequestError(msg or '接口要求登录')
            return None
    return data


def crawler_api(keyword: str, strict: bool = False):
    url = f'{_get_api_host()}/api/v2/search?q={quote(keyword)}'
    data = _request_json(url, strict=strict)
    if not data:
        return None

    movies = ((data.get('data') or {}).get('movies') or [])
    normalized_keyword = _normalize_number(keyword)
    for movie in movies:
        if _normalize_number(movie.get('number')) == normalized_keyword:
            movie_id = movie.get('id')
            if movie_id:
                return crawler_detail_api(movie_id, strict=strict)
    return None


def crawler_detail_api(movie_id: str, strict: bool = False):
    url = f'{_get_api_host()}/api/v4/movies/{movie_id}'
    data = _request_json(url, strict=strict)
    if not data:
        return None
    movie = ((data.get('data') or {}).get('movie') or None)
    if not movie:
        return None
    return movie


class JavDB:
    DAILY = 'daily'
    WEEKLY = 'weekly'
    MONTHLY = 'monthly'

    def get_top_movie(self, section_type, period):
        url = f'{_get_api_host()}/api/v1/rankings?type={section_type}&period={period}'
        try:
            data = _request_json(url)
            movies = ((data or {}).get('data') or {}).get('movies') or []
            if movies:
                return [convert_movie(movie) for movie in movies]
        except Exception:
            logger.exception('')
        return []

    def get_movie(self, number: str):
        try:
            movie = crawler_api(number)
            if not movie:
                return [], []
            casts = _convert_casts(movie.get('actors'))
            return [convert_movie(movie)], casts
        except Exception:
            logger.exception(f'JavDB 影片抓取失败 | number={number}')
            return [], []


javdb = JavDB()
