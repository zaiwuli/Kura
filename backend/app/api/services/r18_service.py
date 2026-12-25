from __future__ import annotations

import ipaddress
import re
from datetime import date
from typing import Any
from urllib.parse import quote, urlparse

from sqlalchemy.orm import Session

from app.models.article import Article
from app.models.movie import Movie
from app.scheduler.avdb_sync_scheduler import query_avdb_r18_videos
from app.schemas.movie import MoviePosterBatchParam
from app.schemas.response import success
from app.utils.movie_number import extract_primary_movie_number

_COMPACT_NUMBER_PATTERN = re.compile(r'^([A-Za-z]{2,10})(\d{2,6})$')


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


def _is_non_public_host(hostname: str) -> bool:
    host = (hostname or '').strip().lower()
    if not host or host in {'localhost', '127.0.0.1', '::1', '0.0.0.0'}:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return not ip.is_global
    except ValueError:
        return False


def is_valid_public_image_url(url: str | None) -> bool:
    """校验是否为有效的公网 http/https 图片地址，并过滤 now_printing 占位图与内网地址。"""
    text = str(url or '').strip()
    if not text:
        return False
    if 'now_printing' in text.lower():
        return False
    parsed = urlparse(text)
    if parsed.scheme.lower() not in {'http', 'https'}:
        return False
    if _is_non_public_host(parsed.hostname or ''):
        return False
    return True


def proxy_image_url(url: str | None) -> str:
    """将公网图片 URL 封装为 Kura 本地图片代理地址。"""
    text = str(url or '').strip()
    if not is_valid_public_image_url(text):
        return ''
    return f'/api/v1/img-proxy/?url={quote(text, safe="")}'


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
    """按 local_movie -> local_article -> avdb_r18 -> not_found 顺序获取影片封面。"""
    _ = fallback_online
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

    return success(
        _build_poster_item(
            number=norm_number,
            source='not_found',
            cached=False,
            proxy_url=proxy_url,
        )
    )


def get_movie_posters_batch(param: MoviePosterBatchParam, db: Session):
    """批量获取影片封面：按 local_movie -> local_article -> avdb_r18 顺序零外网命中。"""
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

    results: list[dict[str, Any]] = []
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

        results.append(
            _build_poster_item(
                number=norm_number,
                source='not_found',
                cached=False,
                proxy_url=param.proxy_url,
            )
        )

    return success(results)
