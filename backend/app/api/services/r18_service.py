from __future__ import annotations

import re
import threading
import time
from datetime import date
from typing import Any
from urllib.parse import quote

from sqlalchemy.orm import Session

from app.models.article import Article
from app.models.movie import Movie
from app.modules.crawler import metatube
from app.scheduler.avdb_sync_scheduler import query_avdb_r18_videos
from app.schemas.movie import MoviePosterBatchParam
from app.schemas.response import success
from app.utils.movie_number import extract_primary_movie_number

NEGATIVE_CACHE_TTL_SECONDS = 600
NEGATIVE_CACHE_MAX_SIZE = 2048

_COMPACT_NUMBER_PATTERN = re.compile(r'^([A-Za-z]{2,10})(\d{2,6})$')

_NEGATIVE_CACHE: dict[str, float] = {}
_NEGATIVE_CACHE_LOCK = threading.Lock()


def normalize_movie_number(raw: str | None) -> str:
    """将番号归一化为大写标准格式（如 ssis001 -> SSIS-001）。"""
    text = str(raw or '').strip()
    if not text:
        return ''
    primary = extract_primary_movie_number(text)
    if primary:
        return primary.upper()
    compact = _COMPACT_NUMBER_PATTERN.match(text)
    if compact:
        return f'{compact.group(1).upper()}-{compact.group(2)}'
    return text.upper()


def is_valid_public_image_url(url: str | None) -> bool:
    """校验是否为有效的公网图片地址，并过滤 now_printing 占位图。"""
    return metatube.is_valid_public_image_url(url)


def proxy_image_url(url: str | None) -> str:
    """将公网图片 URL 封装为 Kura 本地图片代理地址。"""
    text = str(url or '').strip()
    if not is_valid_public_image_url(text):
        return ''
    return f'/api/v1/img-proxy/?url={quote(text, safe="")}'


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


def _is_negatively_cached(number: str) -> bool:
    now = time.monotonic()
    with _NEGATIVE_CACHE_LOCK:
        expires_at = _NEGATIVE_CACHE.get(number)
        if expires_at is None:
            return False
        if now >= expires_at:
            _NEGATIVE_CACHE.pop(number, None)
            return False
        return True


def _set_negative_cache(number: str) -> None:
    now = time.monotonic()
    expires_at = now + NEGATIVE_CACHE_TTL_SECONDS
    with _NEGATIVE_CACHE_LOCK:
        if len(_NEGATIVE_CACHE) >= NEGATIVE_CACHE_MAX_SIZE:
            expired_keys = [k for k, v in _NEGATIVE_CACHE.items() if now >= v]
            for key in expired_keys:
                _NEGATIVE_CACHE.pop(key, None)
            if len(_NEGATIVE_CACHE) >= NEGATIVE_CACHE_MAX_SIZE:
                oldest_key = min(_NEGATIVE_CACHE, key=_NEGATIVE_CACHE.get)
                _NEGATIVE_CACHE.pop(oldest_key, None)
        _NEGATIVE_CACHE[number] = expires_at


def clear_negative_cache() -> None:
    """清空 MetaTube 在线查询负缓存（主要用于测试）。"""
    with _NEGATIVE_CACHE_LOCK:
        _NEGATIVE_CACHE.clear()


def _fetch_metatube_online(
    number: str,
    *,
    force_refresh: bool = False,
) -> dict[str, Any] | None:
    norm_number = normalize_movie_number(number)
    if not norm_number or not metatube.is_configured():
        return None
    if not force_refresh and _is_negatively_cached(norm_number):
        return None

    movies, casts = metatube.get_movie(norm_number)
    if not movies:
        _set_negative_cache(norm_number)
        return None

    movie = dict(movies[0])
    movie['number'] = normalize_movie_number(movie.get('number') or norm_number) or norm_number
    if not movie.get('cast_names') and casts:
        names: list[str] = []
        for cast in casts:
            name = (cast.get('name') or '').strip()
            if name and name not in names:
                names.append(name)
        movie['cast_names'] = names

    has_image = (
        is_valid_public_image_url(movie.get('poster'))
        or is_valid_public_image_url(movie.get('banner'))
        or any(is_valid_public_image_url(u) for u in (movie.get('still_photos') or []))
    )
    if not has_image:
        _set_negative_cache(norm_number)
        return None

    return movie


def _upsert_movie_metadata(
    db: Session,
    payload: dict[str, Any],
    *,
    force_refresh: bool = False,
) -> tuple[Movie | None, str]:
    """安全回填现有 movie 表；默认仅补空缺字段，不破坏已有完整数据。"""
    norm_number = normalize_movie_number(payload.get('number'))
    if not norm_number:
        return None, 'unchanged'

    poster = _truncate(payload.get('poster'), 255)
    if poster and not is_valid_public_image_url(poster):
        poster = None
    banner = _truncate(payload.get('banner'), 255)
    if banner and not is_valid_public_image_url(banner):
        banner = None
    still_photos = [
        str(url).strip()
        for url in (payload.get('still_photos') or [])
        if is_valid_public_image_url(str(url).strip())
    ]

    movie = db.query(Movie).filter(Movie.number == norm_number).first()
    if movie is None:
        movie = Movie(
            number=_truncate(norm_number, 255),
            title=payload.get('title') or None,
            description=payload.get('description') or None,
            release_date=_parse_release_date(payload.get('release_date')),
            duration=_parse_duration(payload.get('duration')),
            poster=poster,
            banner=banner,
            still_photos=still_photos or None,
            genres=payload.get('genres') or None,
            series=_truncate(payload.get('series'), 255),
            producer=_truncate(payload.get('producer'), 255),
            publisher=_truncate(payload.get('publisher'), 255),
            cast_names=payload.get('cast_names') or None,
        )
        db.add(movie)
        return movie, 'inserted'

    changed = False
    if poster and (force_refresh or not is_valid_public_image_url(movie.poster)):
        if movie.poster != poster:
            movie.poster = poster
            changed = True
    if banner and (force_refresh or not is_valid_public_image_url(movie.banner)):
        if movie.banner != banner:
            movie.banner = banner
            changed = True
    if still_photos and (force_refresh or not movie.still_photos):
        if list(movie.still_photos or []) != still_photos:
            movie.still_photos = still_photos
            changed = True

    scalar_fields = (
        ('title', payload.get('title')),
        ('description', payload.get('description')),
        ('release_date', _parse_release_date(payload.get('release_date'))),
        ('duration', _parse_duration(payload.get('duration'))),
        ('series', _truncate(payload.get('series'), 255)),
        ('producer', _truncate(payload.get('producer'), 255)),
        ('publisher', _truncate(payload.get('publisher'), 255)),
    )
    for field_name, new_value in scalar_fields:
        if new_value and not getattr(movie, field_name):
            setattr(movie, field_name, new_value)
            changed = True

    if payload.get('genres') and not movie.genres:
        movie.genres = list(payload['genres'])
        changed = True
    if payload.get('cast_names') and not movie.cast_names:
        movie.cast_names = list(payload['cast_names'])
        changed = True

    return movie, ('updated' if changed else 'unchanged')


def _build_poster_item(
    *,
    number: str,
    source: str,
    cached: bool,
    poster: str = '',
    banner: str = '',
    still_photos: list[str] | None = None,
    title: str | None = None,
    release_date: date | str | None = None,
    duration: int | None = None,
    producer: str | None = None,
    cast_names: list[str] | None = None,
    proxy_url: bool = True,
) -> dict[str, Any]:
    clean_poster = poster if is_valid_public_image_url(poster) else ''
    clean_banner = banner if is_valid_public_image_url(banner) else ''
    clean_stills = [
        str(u).strip()
        for u in (still_photos or [])
        if is_valid_public_image_url(str(u).strip())
    ]
    release_str = (
        release_date.isoformat()
        if isinstance(release_date, date)
        else (str(release_date).strip() if release_date else None)
    )
    return {
        'number': number,
        'source': source,
        'cached': cached,
        'poster': clean_poster,
        'banner': clean_banner,
        'still_photos': clean_stills,
        'proxied_poster': proxy_image_url(clean_poster) if proxy_url else '',
        'proxied_banner': proxy_image_url(clean_banner) if proxy_url else '',
        'proxied_still_photos': [proxy_image_url(u) for u in clean_stills] if proxy_url else [],
        'title': title,
        'release_date': release_str,
        'duration': duration,
        'producer': producer,
        'cast_names': list(cast_names or []),
    }


def _movie_to_poster_item(movie: Movie, *, source: str, cached: bool, proxy_url: bool) -> dict[str, Any]:
    return _build_poster_item(
        number=movie.number,
        source=source,
        cached=cached,
        poster=movie.poster or '',
        banner=movie.banner or '',
        still_photos=list(movie.still_photos or []),
        title=movie.title,
        release_date=movie.release_date,
        duration=movie.duration,
        producer=movie.producer,
        cast_names=list(movie.cast_names or []),
        proxy_url=proxy_url,
    )


def _article_valid_images(article: Article) -> list[str]:
    images: list[str] = []
    for url in (article.preview_images or []):
        text = str(url or '').strip()
        if is_valid_public_image_url(text) and text not in images:
            images.append(text)
    return images


def get_movie_poster(
    number: str,
    db: Session,
    fallback_online: bool = True,
    force_refresh: bool = False,
    proxy_url: bool = True,
):
    """按 local_movie -> local_article -> metatube -> not_found 顺序获取影片封面。"""
    norm_number = normalize_movie_number(number)
    if not norm_number:
        return success(
            _build_poster_item(
                number='',
                source='not_found',
                cached=False,
                proxy_url=proxy_url,
            )
        )

    if not force_refresh:
        movie = db.query(Movie).filter(Movie.number == norm_number).first()
        if movie and (is_valid_public_image_url(movie.poster) or is_valid_public_image_url(movie.banner)):
            return success(_movie_to_poster_item(movie, source='local_movie', cached=True, proxy_url=proxy_url))

        articles = db.query(Article).filter(Article.match_number == norm_number).all()
        for article in articles:
            images = _article_valid_images(article)
            if images:
                return success(
                    _build_poster_item(
                        number=norm_number,
                        source='local_article',
                        cached=True,
                        poster=images[0],
                        banner=images[0],
                        still_photos=images,
                        title=article.title,
                        proxy_url=proxy_url,
                    )
                )

        avdb_r18_hits = query_avdb_r18_videos([norm_number])
        r18_hit = avdb_r18_hits.get(norm_number)
        if r18_hit and r18_hit.get('poster'):
            return success(
                _build_poster_item(
                    number=norm_number,
                    source='avdb_r18',
                    cached=True,
                    poster=r18_hit.get('poster') or '',
                    banner=r18_hit.get('banner') or r18_hit.get('poster') or '',
                    still_photos=r18_hit.get('still_photos') or [],
                    title=r18_hit.get('title'),
                    release_date=r18_hit.get('release_date'),
                    proxy_url=proxy_url,
                )
            )

    if fallback_online and metatube.is_configured():
        online_data = _fetch_metatube_online(norm_number, force_refresh=force_refresh)
        if online_data:
            movie, _ = _upsert_movie_metadata(db, online_data, force_refresh=force_refresh)
            db.commit()
            if movie is not None:
                return success(_movie_to_poster_item(movie, source='metatube', cached=False, proxy_url=proxy_url))

    return success(
        _build_poster_item(
            number=norm_number,
            source='not_found',
            cached=False,
            proxy_url=proxy_url,
        )
    )


def get_movie_posters_batch(param: MoviePosterBatchParam, db: Session):
    """批量获取影片封面：先一次 SQL 批量查本地，再按上限通过 MetaTube 补查。"""
    normalized_numbers: list[str] = []
    seen: set[str] = set()
    for raw in param.numbers:
        norm = normalize_movie_number(raw)
        if norm and norm not in seen:
            seen.add(norm)
            normalized_numbers.append(norm)

    if not normalized_numbers:
        return success([])

    movies = db.query(Movie).filter(Movie.number.in_(normalized_numbers)).all()
    movie_map: dict[str, Movie] = {}
    for movie in movies:
        if is_valid_public_image_url(movie.poster) or is_valid_public_image_url(movie.banner):
            movie_map[movie.number] = movie

    missing_for_article = [n for n in normalized_numbers if n not in movie_map]
    article_map: dict[str, tuple[Article, list[str]]] = {}
    if missing_for_article:
        articles = db.query(Article).filter(Article.match_number.in_(missing_for_article)).all()
        for article in articles:
            key = normalize_movie_number(article.match_number)
            if key in article_map:
                continue
            images = _article_valid_images(article)
            if images:
                article_map[key] = (article, images)

    missing_for_r18 = [n for n in missing_for_article if n not in article_map]
    avdb_r18_map = query_avdb_r18_videos(missing_for_r18) if missing_for_r18 else {}

    max_online = min(max(int(param.max_online_lookups or 0), 0), 20)
    online_used = 0
    results: list[dict[str, Any]] = []
    dirty = False
    metatube_ready = metatube.is_configured()

    for norm_number in normalized_numbers:
        movie = movie_map.get(norm_number)
        if movie is not None:
            results.append(_movie_to_poster_item(movie, source='local_movie', cached=True, proxy_url=param.proxy_url))
            continue

        article_hit = article_map.get(norm_number)
        if article_hit is not None:
            article, images = article_hit
            results.append(
                _build_poster_item(
                    number=norm_number,
                    source='local_article',
                    cached=True,
                    poster=images[0],
                    banner=images[0],
                    still_photos=images,
                    title=article.title,
                    proxy_url=param.proxy_url,
                )
            )
            continue

        r18_hit = avdb_r18_map.get(norm_number)
        if r18_hit and r18_hit.get('poster'):
            results.append(
                _build_poster_item(
                    number=norm_number,
                    source='avdb_r18',
                    cached=True,
                    poster=r18_hit.get('poster') or '',
                    banner=r18_hit.get('banner') or r18_hit.get('poster') or '',
                    still_photos=r18_hit.get('still_photos') or [],
                    title=r18_hit.get('title'),
                    release_date=r18_hit.get('release_date'),
                    proxy_url=param.proxy_url,
                )
            )
            continue

        if param.fallback_online and metatube_ready and online_used < max_online:
            online_used += 1
            online_data = _fetch_metatube_online(norm_number)
            if online_data:
                saved_movie, action = _upsert_movie_metadata(db, online_data)
                if action in {'inserted', 'updated'}:
                    dirty = True
                if saved_movie is not None:
                    results.append(
                        _movie_to_poster_item(
                            saved_movie,
                            source='metatube',
                            cached=False,
                            proxy_url=param.proxy_url,
                        )
                    )
                    continue

        results.append(
            _build_poster_item(
                number=norm_number,
                source='not_found',
                cached=False,
                proxy_url=param.proxy_url,
            )
        )

    if dirty:
        db.commit()

    return success(results)
