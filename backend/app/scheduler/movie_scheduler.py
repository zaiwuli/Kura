import json
from datetime import datetime, timedelta, timezone
from typing import Dict

from sqlalchemy import or_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.api.services.r18_service import is_valid_public_image_url
from app.core.database import session_scope
from app.models.cast import Cast
from app.models.cast_subscribe import CastSubscribe
from app.models.config import Config
from app.models.movie import Movie
from app.modules.crawler import gfriends
from app.modules.crawler.avbase import av_base
from app.modules.crawler.javdb import javdb
from app.scheduler.avdb_sync_scheduler import query_avdb_r18_videos
from app.utils import logger
from app.utils.db_lock import acquire_cast_movie_write_lock
from app.utils.wrapper import task_monitor

AVATAR_MISS_CACHE_KEY = 'Cast.avatar_miss_cache'


def get_incomplete_movies(db: Session) -> list[type[Movie]]:
    return (
        db.query(Movie)
        .filter(
            or_(
                Movie.title.is_(None),
                Movie.release_date.is_(None),
                Movie.banner.is_(None),
                Movie.casts.is_(None),
                Movie.cast_names.is_(None),
            )
        )
        .all()
    )


def _collect_cast_aliases(cast: dict) -> list[str]:
    values = [cast.get('name'), *(cast.get('former_name') or [])]
    aliases = []
    seen = set()
    for value in values:
        alias = (value or '').strip()
        if not alias:
            continue
        lowered = alias.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        aliases.append(alias)
    return aliases


def _deduplicate_api_casts(api_casts: list[dict]) -> list[dict]:
    deduplicated: dict[str, dict] = {}

    for cast in api_casts or []:
        name = (cast.get('name') or '').strip()
        if not name:
            continue

        current = deduplicated.get(name)
        if current is None:
            deduplicated[name] = {
                'name': name,
                'former_name': list(cast.get('former_name') or []),
                'avatar': cast.get('avatar'),
            }
            continue

        for alias in _collect_cast_aliases(cast):
            if alias not in current['former_name']:
                current['former_name'].append(alias)
        if not current.get('avatar') and cast.get('avatar'):
            current['avatar'] = cast.get('avatar')

    return list(deduplicated.values())


def _merge_cast_payload(base: dict, extra: dict | None) -> dict:
    if not extra:
        return base
    merged = {
        'name': (extra.get('name') or base.get('name') or '').strip() or base.get('name'),
        'former_name': [],
        'avatar': extra.get('avatar') or base.get('avatar'),
    }
    for alias in _collect_cast_aliases(base) + _collect_cast_aliases(extra):
        if alias not in merged['former_name']:
            merged['former_name'].append(alias)
    return merged


def _find_existing_cast_by_aliases(db: Session, aliases: list[str]) -> Cast | None:
    aliases = [alias for alias in aliases if alias]
    if not aliases:
        return None
    return (
        db.query(Cast)
        .filter(
            or_(
                Cast.name.in_(aliases),
                Cast.former_name.overlap(aliases),
            )
        )
        .order_by(Cast.id.asc())
        .first()
    )


def sync_casts(db: Session, api_casts: list[dict]):
    api_casts = _deduplicate_api_casts(api_casts)
    if not api_casts:
        return

    acquire_cast_movie_write_lock(db)

    all_aliases = []
    for item in api_casts:
        all_aliases.extend(_collect_cast_aliases(item))

    existing_casts = []
    if all_aliases:
        existing_casts = (
            db.query(Cast)
            .filter(
                or_(
                    Cast.name.in_(all_aliases),
                    Cast.former_name.overlap(all_aliases),
                )
            )
            .order_by(Cast.id.asc())
            .all()
        )

    alias_to_cast: dict[str, Cast] = {}
    for cast in existing_casts:
        for alias in [cast.name, cast.cn_name, *(cast.former_name or [])]:
            normalized = (alias or '').strip().lower()
            if normalized and normalized not in alias_to_cast:
                alias_to_cast[normalized] = cast

    payloads = []
    for item in api_casts:
        name = (item.get('name') or '').strip()
        if not name:
            continue

        aliases = _collect_cast_aliases(item)
        existing_cast = None
        for alias in aliases:
            existing_cast = alias_to_cast.get(alias.lower())
            if existing_cast is not None:
                break

        if existing_cast is None and not item.get('_avbase_checked'):
            talent = av_base.get_talent(name, fallback_avatar=item.get('avatar'))
            if not talent:
                logger.info(f'演员未命中 AvBase，按现有信息保存演员 | name={name}')
            else:
                item = _merge_cast_payload(item, talent)
                item['_avbase_checked'] = True
                aliases = _collect_cast_aliases(item)
                existing_cast = _find_existing_cast_by_aliases(db, aliases)
                if existing_cast is not None:
                    for alias in [existing_cast.name, *(existing_cast.former_name or [])]:
                        normalized = (alias or '').strip().lower()
                        if normalized:
                            alias_to_cast[normalized] = existing_cast

        if existing_cast is None:
            payloads.append(
                {
                    'name': item.get('name'),
                    'former_name': list(item.get('former_name') or []),
                    'avatar': item.get('avatar'),
                }
            )
            continue

        merged_aliases = list(existing_cast.former_name or [])
        for alias in aliases:
            if alias not in merged_aliases:
                merged_aliases.append(alias)
        existing_cast.former_name = merged_aliases
        if not existing_cast.avatar and item.get('avatar'):
            existing_cast.avatar = item.get('avatar')

        for alias in [existing_cast.name, *(existing_cast.former_name or [])]:
            normalized = (alias or '').strip().lower()
            if normalized:
                alias_to_cast[normalized] = existing_cast

    if payloads:
        stmt = insert(Cast).values(payloads)
        db.execute(
            stmt.on_conflict_do_nothing(
                index_elements=[Cast.name],
            )
        )
    db.flush()




def _should_update_movie_field(value) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    # if isinstance(value, (list, tuple, set)):
    #     return len(value) > 0
    return True



def upsert_movie(db: Session, movie: Dict):
    if not movie:
        return

    acquire_cast_movie_write_lock(db)

    payload = dict(movie)
    number = payload.get('number')
    if not number:
        return

    all_cast_names = [(name or '').strip() for name in (payload.get('cast_names') or []) if (name or '').strip()]

    cast_id_by_name: dict[str, int] = {}
    if all_cast_names:
        for cast in (
                db.query(Cast)
                        .filter(
                            or_(
                                Cast.name.in_(all_cast_names),
                                Cast.former_name.overlap(all_cast_names),
                            )
                        )
                        .order_by(Cast.id.asc())
                        .all()
        ):
            for alias in [cast.name, *(cast.former_name or [])]:
                alias_name = (alias or '').strip()
                if alias_name and alias_name not in cast_id_by_name:
                    cast_id_by_name[alias_name] = cast.id

    db_cast_ids: list[int] = []
    seen: set[int] = set()

    for cast_name in all_cast_names:
        cast_id = cast_id_by_name.get(cast_name)
        if not cast_id or cast_id in seen:
            continue
        seen.add(cast_id)
        db_cast_ids.append(cast_id)

    payload['casts'] = db_cast_ids

    exist_movie = db.query(Movie).filter(Movie.number == number).first()
    if exist_movie is None:
        stmt = insert(Movie).values(**payload)
        db.execute(
            stmt.on_conflict_do_nothing(
                index_elements=[Movie.number],
            )
        )
        return

    for field, value in payload.items():
        if field == 'number':
            continue
        if not _should_update_movie_field(value):
            continue
        setattr(exist_movie, field, value)


def _movie_needs_fallback(movie: dict | None, has_casts: bool) -> bool:
    if not movie:
        return True
    return not all([
        movie.get('title'),
        movie.get('release_date'),
        movie.get('banner'),
        has_casts,
    ])


def _merge_movie(primary_movie: dict | None, fallback_movie: dict | None) -> dict | None:
    if primary_movie is None:
        return fallback_movie
    if fallback_movie is None:
        return primary_movie

    merged = dict(primary_movie)
    for key in [
        'title',
        'description',
        'release_date',
        'duration',
        'poster',
        'banner',
        'still_photos',
        'genres',
        'series',
        'producer',
        'publisher',
    ]:
        if not merged.get(key) and fallback_movie.get(key):
            merged[key] = fallback_movie.get(key)

    return merged


def _ensure_cast_names(movie: dict | None, api_casts: list[dict]):
    if movie is None or movie.get('cast_names'):
        return
    names = []
    for cast in api_casts or []:
        name = (cast.get('name') or '').strip()
        if name and name not in names:
            names.append(name)
    if names:
        movie['cast_names'] = names


@task_monitor
def sync_movies():
    logger.info('开始执行影片元数据补全任务')
    with session_scope() as session:
        incomplete_movies = get_incomplete_movies(session)

    if not incomplete_movies:
        logger.info('影片元数据补全任务结束，无待补全影片')
        return {
            'total': 0,
            'completed': 0,
            'failed': 0,
            'message': '无待补全影片',
        }

    logger.info(f'待补全影片数量 | count={len(incomplete_movies)}')
    completed_count = 0

    for incomplete_movie in incomplete_movies:
        number = incomplete_movie.number
        logger.info(f'开始补全 {number} 的信息')

        avbase_movies, avbase_casts = av_base.get_movie(number)
        primary_movie = avbase_movies[0] if avbase_movies else None
        combined_casts = list(avbase_casts or [])

        if _movie_needs_fallback(primary_movie, bool(combined_casts)):
            r18_hit = query_avdb_r18_videos([number]).get(str(number or '').strip().upper())
            if r18_hit:
                primary_movie = _merge_movie(primary_movie, r18_hit)

        if _movie_needs_fallback(primary_movie, bool(combined_casts)):
            logger.info(f'信息仍不足，尝试使用 JavDB 兜底 | number={number}')
            javdb_movies, javdb_casts = javdb.get_movie(number)
            fallback_movie = javdb_movies[0] if javdb_movies else None
            primary_movie = _merge_movie(primary_movie, fallback_movie)
            combined_casts.extend(javdb_casts or [])

        _ensure_cast_names(primary_movie, combined_casts)

        if not primary_movie:
            logger.warning(f'影片元数据补全失败，未抓到有效信息 | number={number}')
            continue

        with session_scope() as session:
            sync_casts(session, combined_casts)
            upsert_movie(session, primary_movie)
        completed_count += 1
        logger.info(f'影片元数据补全完成 | number={number}')

    logger.info(f'影片元数据补全任务结束 | total={len(incomplete_movies)}, completed={completed_count}, failed={len(incomplete_movies) - completed_count}')
    return {
        'total': len(incomplete_movies),
        'completed': completed_count,
        'failed': len(incomplete_movies) - completed_count,
        'message': '影片元数据补全任务完成',
    }


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _load_avatar_miss_cache(session: Session) -> dict[str, str]:
    row = session.query(Config).filter(Config.key == AVATAR_MISS_CACHE_KEY).first()
    if not row or not row.content:
        return {}
    try:
        data = json.loads(str(row.content))
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}


def _save_avatar_miss_cache(session: Session, cache: dict[str, str]) -> None:
    payload = json.dumps(cache, ensure_ascii=False)
    row = session.query(Config).filter(Config.key == AVATAR_MISS_CACHE_KEY).first()
    if row is None:
        session.add(Config(key=AVATAR_MISS_CACHE_KEY, content=payload))
    else:
        row.content = payload


def _merge_cast_former_names(existing: list[str] | None, additions: list[str] | None, cast_name: str) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    main_key = (cast_name or '').strip().lower()
    for value in [*(existing or []), *(additions or [])]:
        alias = (value or '').strip()
        if not alias:
            continue
        lowered = alias.lower()
        if lowered == main_key or lowered in seen:
            continue
        seen.add(lowered)
        merged.append(alias)
    return merged


def backfill_missing_cast_avatars_from_gfriends(
    batch_size: int = 500,
) -> dict[str, int | bool]:
    """使用本地缓存的 Gfriends 索引全量毫秒级回填缺失演员头像（零额外图片占盘）。"""
    index, available = gfriends.load_index()
    if not available or not index:
        logger.warning('Gfriends 索引不可用，跳过本地全量头像回填')
        return {'available': False, 'scanned': 0, 'updated': 0}

    with session_scope() as session:
        rows = (
            session.query(Cast.id, Cast.name, Cast.cn_name, Cast.former_name)
            .filter(or_(Cast.avatar.is_(None), Cast.avatar == ''))
            .order_by(Cast.id.asc())
            .all()
        )

    updates: list[tuple[int, str]] = []
    for cast_id, name, cn_name, former_name in rows:
        cast_name = (name or '').strip()
        if not cast_name:
            continue
        aliases = [cn_name, *(former_name or [])]
        hit = gfriends.lookup_in_index(index, cast_name, aliases=aliases)
        if hit and is_valid_public_image_url(hit):
            updates.append((cast_id, hit[:255]))

    updated = 0
    step = max(1, int(batch_size or 500))
    for start in range(0, len(updates), step):
        chunk = updates[start : start + step]
        id_to_url = {cid: url for cid, url in chunk}
        with session_scope() as session:
            casts = session.query(Cast).filter(Cast.id.in_(list(id_to_url.keys()))).all()
            for cast_row in casts:
                if not (cast_row.avatar or '').strip():
                    cast_row.avatar = id_to_url[cast_row.id]
                    updated += 1

    logger.info(
        f'Gfriends 本地全量头像匹配完成 | scanned={len(rows)}, matched={len(updates)}, updated={updated}'
    )
    return {'available': True, 'scanned': len(rows), 'updated': updated}


def _collect_priority_cast_ids(session: Session) -> set[int]:
    """收集需要优先补全头像的演员 ID（已订阅演员 + 影片库关联演员）。"""
    priority_ids: set[int] = set()
    try:
        sub_rows = session.query(CastSubscribe.cast_id).all()
        priority_ids.update(int(cid) for (cid,) in sub_rows if cid)
    except Exception:
        pass
    try:
        movie_rows = session.query(Movie.casts).filter(Movie.casts.isnot(None)).all()
        for (cast_list,) in movie_rows:
            if isinstance(cast_list, (list, tuple)):
                priority_ids.update(int(cid) for cid in cast_list if cid)
    except Exception:
        pass
    return priority_ids


@task_monitor
def sync_missing_cast_avatars(limit: int = 100, cooldown_days: int = 7):
    logger.info(f'开始执行缺失演员头像补全任务 | limit={limit}, cooldown_days={cooldown_days}')
    max_items = max(0, int(limit or 0))
    cd_days = max(0, int(cooldown_days if cooldown_days is not None else 7))
    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(days=cd_days)

    # 第一步：先用本地缓存的 Gfriends 索引做全量毫秒级批量匹配（不受 limit 限制）
    gf_stats = backfill_missing_cast_avatars_from_gfriends()
    gfriends_updated = int(gf_stats.get('updated') or 0)
    gfriends_available = bool(gf_stats.get('available'))

    # 第二步：对仍缺头像的演员（已订阅/影片关联优先），按 limit 联网查询 AvBase 补漏
    with session_scope() as session:
        raw_cache = _load_avatar_miss_cache(session)
        priority_ids = _collect_priority_cast_ids(session)
        missing_rows = (
            session.query(Cast)
            .filter(or_(Cast.avatar.is_(None), Cast.avatar == ''))
            .order_by(Cast.id.asc())
            .all()
        )
        candidates = [
            {
                'id': cast.id,
                'name': cast.name,
                'cn_name': cast.cn_name,
                'former_name': list(cast.former_name or []),
                'priority': 0 if cast.id in priority_ids else 1,
            }
            for cast in missing_rows
        ]
    candidates.sort(key=lambda item: (item['priority'], item['id']))

    missing_id_keys = {str(item['id']) for item in candidates}
    miss_cache: dict[str, str] = {}
    cache_dirty = False

    # 清理已命中/已删除记录以及已过期的冷却项
    for key, ts_raw in raw_cache.items():
        if key not in missing_id_keys:
            cache_dirty = True
            continue
        ts = _parse_iso_utc(ts_raw)
        if ts is None or ts <= cutoff:
            cache_dirty = True
            continue
        miss_cache[key] = ts_raw

    scanned = 0
    avbase_updated = 0
    cooled_down = 0
    skipped_cooldown = 0
    failed = 0

    for item in candidates:
        cast_key = str(item['id'])
        if cast_key in miss_cache:
            skipped_cooldown += 1
            continue
        if scanned >= max_items:
            continue

        scanned += 1
        cast_name = (item['name'] or '').strip()
        if not cast_name:
            failed += 1
            continue

        found_avatar: str | None = None
        new_aliases: list[str] = []
        avbase_transient_error = False

        try:
            talent = av_base.get_talent(cast_name)
            if isinstance(talent, dict):
                candidate_avatar = (talent.get('avatar') or '').strip()
                if candidate_avatar and is_valid_public_image_url(candidate_avatar):
                    found_avatar = candidate_avatar
                new_aliases.extend(talent.get('former_name') or [])
        except Exception as exc:
            avbase_transient_error = True
            logger.warning(f'AvBase 演员头像查询异常 | name={cast_name}, error={exc}')

        if found_avatar:
            with session_scope() as session:
                cast_row = session.query(Cast).filter(Cast.id == item['id']).first()
                if cast_row is not None:
                    row_changed = False
                    if not (cast_row.avatar or '').strip():
                        cast_row.avatar = found_avatar[:255]
                        row_changed = True
                    merged_aliases = _merge_cast_former_names(
                        cast_row.former_name,
                        new_aliases,
                        cast_row.name,
                    )
                    if merged_aliases != list(cast_row.former_name or []):
                        cast_row.former_name = merged_aliases
                        row_changed = True
                    if row_changed:
                        avbase_updated += 1
            if cast_key in miss_cache:
                miss_cache.pop(cast_key, None)
                cache_dirty = True
            logger.info(f'演员头像补全成功 | name={cast_name}')
            continue

        if not avbase_transient_error and gfriends_available:
            miss_cache[cast_key] = now.isoformat()
            cache_dirty = True
            cooled_down += 1
            logger.info(f'演员头像未命中，已写入冷却 | name={cast_name}, cooldown_days={cd_days}')
        else:
            failed += 1

    if cache_dirty:
        with session_scope() as session:
            _save_avatar_miss_cache(session, miss_cache)

    total_updated = gfriends_updated + avbase_updated
    message = (
        f'缺失演员头像补全完成：Gfriends 本地全量匹配更新 {gfriends_updated} 条，'
        f'AvBase 联网扫描 {scanned} 条、更新 {avbase_updated} 条，'
        f'冷却 {cooled_down} 条，跳过冷却 {skipped_cooldown} 条，失败 {failed} 条'
    )
    logger.info(message)
    return {
        'gfriends_updated': gfriends_updated,
        'avbase_updated': avbase_updated,
        'scanned': scanned,
        'updated': total_updated,
        'cooled_down': cooled_down,
        'skipped_cooldown': skipped_cooldown,
        'failed': failed,
        'message': message,
    }
