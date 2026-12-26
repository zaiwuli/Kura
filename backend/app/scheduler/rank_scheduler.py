from sqlalchemy import or_, select
from sqlalchemy.dialects.postgresql import insert

from app.core.database import session_scope
from app.models import Movie, RankMovie, Cast, RankCast
from app.modules.crawler.javdb import javdb
from app.modules.crawler import javdb_web
from app.modules.crawler.library import Library, library
from app.scheduler.crawler_scheduler import create_session, destroy_session
from app.scheduler.movie_scheduler import _collect_cast_aliases, sync_casts
from app.utils import logger
from app.utils.db_lock import acquire_cast_movie_write_lock
from app.utils.wrapper import task_monitor


def _get_latest_rank_movie(session, rank_name: str):
    return (
        session.query(RankMovie)
        .filter(RankMovie.rank_name == rank_name)
        .order_by(RankMovie.create_time.desc(), RankMovie.id.desc())
        .first()
    )


def _get_latest_rank_cast(session, rank_name: str):
    return (
        session.query(RankCast)
        .filter(RankCast.rank_name == rank_name)
        .order_by(RankCast.create_time.desc(), RankCast.id.desc())
        .first()
    )


def _sync_rank_movies(session, top_movie) -> list[int]:
    top_numbers = [movie["number"] for movie in top_movie]
    if not top_numbers:
        return []

    acquire_cast_movie_write_lock(session)
    stmt = insert(Movie).values(top_movie)
    stmt = stmt.on_conflict_do_nothing(
        index_elements=[Movie.number]
    )
    session.execute(stmt)
    movies = session.execute(
        select(Movie.id, Movie.number)
        .where(Movie.number.in_(top_numbers))
    ).all()
    movie_map = {m.number: m.id for m in movies}
    return [
        movie_map[num]
        for num in top_numbers
        if num in movie_map
    ]


def save_top_movie(top_movie, rank_name):
    with session_scope() as session:
        ordered_movie_ids = _sync_rank_movies(session, top_movie)
        latest_rank = _get_latest_rank_movie(session, rank_name)
        if latest_rank and list(latest_rank.movie_ids or []) == ordered_movie_ids:
            return {
                'saved': False,
                'count': len(ordered_movie_ids),
                'message': '榜单无变化，跳过保存',
            }
        session.add(RankMovie(rank_name=rank_name, movie_ids=ordered_movie_ids))
        return {
            'saved': True,
            'count': len(ordered_movie_ids),
            'message': '榜单同步完成',
        }


def _resolve_ordered_cast_ids(session, top_casts) -> tuple[list[int], list[str]]:
    if not top_casts:
        return [], []

    cast_aliases = []
    for row in top_casts:
        cast_aliases.extend(_collect_cast_aliases(row))
    cast_aliases = [alias for alias in cast_aliases if alias]
    if not cast_aliases:
        return [], []

    sync_casts(session, top_casts)

    casts = (
        session.query(Cast)
        .filter(
            or_(
                Cast.name.in_(cast_aliases),
                Cast.former_name.overlap(cast_aliases),
            )
        )
        .order_by(Cast.id.asc())
        .all()
    )

    cast_map = {}
    for cast in casts:
        for alias in [cast.name, cast.cn_name, *(cast.former_name or [])]:
            alias_name = (alias or '').strip()
            if alias_name and alias_name not in cast_map:
                cast_map[alias_name] = cast.id

    ordered_cast_ids = []
    seen_cast_ids = set()
    missing_names = []
    for row in top_casts:
        matched_cast_id = None
        for alias in _collect_cast_aliases(row):
            matched_cast_id = cast_map.get(alias)
            if matched_cast_id is not None:
                break
        if matched_cast_id is None:
            name = (row.get('name') or '').strip()
            if name:
                missing_names.append(name)
            continue
        if matched_cast_id in seen_cast_ids:
            continue
        seen_cast_ids.add(matched_cast_id)
        ordered_cast_ids.append(matched_cast_id)

    return ordered_cast_ids, missing_names


def _save_rank_cast_ids(session, rank_name: str, cast_ids: list[int]):
    if not cast_ids:
        return {
            'saved': False,
            'count': 0,
            'message': '榜单无结果',
        }
    latest_rank = _get_latest_rank_cast(session, rank_name)
    if latest_rank and list(latest_rank.cast_ids or []) == cast_ids:
        return {
            'saved': False,
            'count': len(cast_ids),
            'message': '榜单无变化，跳过保存',
        }
    session.add(RankCast(rank_name=rank_name, cast_ids=cast_ids))
    return {
        'saved': True,
        'count': len(cast_ids),
        'message': '榜单同步完成',
    }


def save_top_cast(top_casts, rank_name):
    if not top_casts:
        return {
            'saved': False,
            'count': 0,
            'message': '榜单无结果',
        }

    with session_scope() as session:
        ordered_cast_ids, _ = _resolve_ordered_cast_ids(session, top_casts)
        return _save_rank_cast_ids(session, rank_name, ordered_cast_ids)


@task_monitor
def sync_library_top_cast():
    create_session('library_cast_session')
    try:
        logger.info("女修榜同步开始")
        top_casts = library.get_top_actor('library_cast_session') or []
        used_fallback = False
        if not top_casts:
            logger.warning("图书馆演员榜抓取为空，尝试走 JavDB 匿名热门演员页兜底")
            try:
                top_casts = javdb_web.fetch_popular_actors('censored') or []
                used_fallback = bool(top_casts)
            except Exception as exc:
                logger.warning(f"JavDB 热门演员页兜底失败，安全降级为空 | error={exc}")
                top_casts = []

        if not top_casts:
            logger.info("女修榜同步结果为空")
            return []

        rank_name = f'library-{library.STAR_MOSTFAV}'
        save_result = save_top_cast(top_casts, rank_name)
        logger.info(
            f"女修榜同步完成 rank={rank_name} source={'javdb_web_fallback' if used_fallback else 'library'} "
            f"total={len(top_casts)} saved={save_result.get('saved')}"
        )
        return {
            'rank_name': rank_name,
            'count': len(top_casts),
            'saved': save_result.get('saved', False),
            'saved_count': save_result.get('count', 0),
            'source': 'javdb_web_fallback' if used_fallback else 'library',
            'message': save_result.get('message') or '女修榜同步完成',
        }
    finally:
        destroy_session('library_cast_session')


LIBRARY_EMPTY_PAGE_BREAK = 2
DEFAULT_LIBRARY_MAX_PAGE = 5


def _crawl_library_top_movie(rank_type, max_page, session_name='library_session'):
    top_movie = []
    empty_pages = 0
    try:
        page_limit = max(0, int(max_page))
    except (TypeError, ValueError):
        page_limit = DEFAULT_LIBRARY_MAX_PAGE
    for page in range(1, page_limit + 1):
        top = library.get_top_movie(rank_type, page, session_name)
        if top:
            empty_pages = 0
            top_movie.extend(top)
        else:
            empty_pages += 1
            logger.warning(
                f"图书馆榜单抓取为空 rank={rank_type} page={page} consecutive_empty={empty_pages}/{LIBRARY_EMPTY_PAGE_BREAK}"
            )
            if empty_pages >= LIBRARY_EMPTY_PAGE_BREAK:
                logger.warning(
                    f"图书馆榜单连续 {empty_pages} 页为空，提前终止 rank={rank_type}"
                )
                break
    return top_movie


@task_monitor
def sync_library_top_movie(rank_type_list, max_page):
    create_session('library_session')
    try:
        results = []
        for rank_type in rank_type_list:
            logger.info(f"图书馆榜单同步开始 rank={rank_type} pages={max_page}")
            top_movie = []
            expected_count = int(max_page) * 20
            top_movie = _crawl_library_top_movie(rank_type, max_page, 'library_session')
            if top_movie:
                used_fallback = False
            elif rank_type == Library.MOSTWANTED:
                fallback_movies = library.get_mostwanted_fallback() or []
                if fallback_movies:
                    top_movie = fallback_movies
                    used_fallback = True
                else:
                    used_fallback = False
            else:
                used_fallback = False

            if top_movie:
                rank_name = f'library-{rank_type}'
                if not used_fallback and len(top_movie) != expected_count:
                    with session_scope() as session:
                        synced_movie_ids = _sync_rank_movies(session, top_movie)
                    logger.warning(
                        f"图书馆榜单数量不完整，跳过保存 rank={rank_name} expected={expected_count} actual={len(top_movie)} synced_movies={len(synced_movie_ids)}"
                    )
                    results.append({
                        'rank_name': rank_name,
                        'count': len(top_movie),
                        'saved': False,
                        'saved_count': 0,
                        'message': '图书馆榜单数量不完整，已同步影片但跳过保存榜单',
                    })
                    continue
                save_result = save_top_movie(top_movie, rank_name)
                logger.info(
                    f"图书馆榜单同步完成 rank={rank_name} total={len(top_movie)} saved={save_result.get('saved')}")
                results.append({
                    'rank_name': rank_name,
                    'count': len(top_movie),
                    'saved': save_result.get('saved', False),
                    'saved_count': save_result.get('count', 0),
                    'message': '图书馆榜单同步完成' if save_result.get('saved', False) else save_result.get('message',
                                                                                                            '榜单无变化，跳过保存'),
                })
            else:
                logger.info(f"图书馆榜单无结果 rank={rank_type}")
                results.append({
                    'rank_name': f'library-{rank_type}',
                    'count': 0,
                    'message': '图书馆榜单无结果',
                })
        return results
    finally:
        destroy_session('library_session')


@task_monitor
def sync_javdb_top_movie(rank_type_list):
    results = []
    for rank_type in rank_type_list:
        type_arr = rank_type.split('-')
        section_type = type_arr[0]
        period = type_arr[1]
        logger.info(f"JavDB榜单同步开始 rank={rank_type} section={section_type} period={period}")
        top_movies = javdb.get_top_movie(section_type, period)
        if not top_movies:
            logger.info(f"JavDB API榜单为空，尝试匿名网页榜单兜底 rank={rank_type}")
            top_movies = javdb_web.fetch_ranking_movies(section_type, period)
        if top_movies:
            rank_name = f'javdb-{rank_type}'
            save_result = save_top_movie(top_movies, rank_name)
            logger.info(f"JavDB榜单同步完成 rank={rank_name} total={len(top_movies)} saved={save_result.get('saved')}")
            results.append({
                'rank_name': rank_name,
                'count': len(top_movies),
                'saved': save_result.get('saved', False),
                'saved_count': save_result.get('count', 0),
                'message': 'JavDB榜单同步完成' if save_result.get('saved', False) else save_result.get('message',
                                                                                                       '榜单无变化，跳过保存'),
            })
        else:
            logger.info(f"JavDB榜单无结果 rank={rank_type}")
            results.append({
                'rank_name': f'javdb-{rank_type}',
                'count': 0,
                'message': 'JavDB榜单无结果',
            })
    return results


DEFAULT_RANK_TARGETS = [
    f'javdb-0-{javdb.DAILY}',
    f'javdb-0-{javdb.WEEKLY}',
    f'javdb-0-{javdb.MONTHLY}',
    f'library-{Library.MOSTWANTED}',
    f'library-{Library.BESTRATED}',
    'cast-popular',
]


def _resolve_library_max_page(library_max_page) -> int:
    try:
        value = int(library_max_page)
    except (TypeError, ValueError):
        return DEFAULT_LIBRARY_MAX_PAGE
    return max(1, min(value, 50))


def _fetch_library_rank_movies(rank_type: str, max_page: int, fallback_url: str | None) -> tuple[list[dict], str]:
    """优先走 JavLibrary 爬虫，抓取为空或异常时仅对最想要榜走兜底接口。"""
    top_movie: list[dict] = []
    create_session('library_session')
    try:
        top_movie = _crawl_library_top_movie(rank_type, max_page, 'library_session') or []
    except Exception as exc:
        logger.warning(f"图书馆榜单爬虫异常，尝试兜底 | rank={rank_type} error={exc}")
        top_movie = []
    finally:
        destroy_session('library_session')
    if top_movie:
        return top_movie, 'library'
    if rank_type == Library.MOSTWANTED:
        fallback_movies = library.get_mostwanted_fallback(fallback_url=fallback_url) or []
        if fallback_movies:
            return fallback_movies, 'worker_fallback'
    return [], 'library'


def _fetch_library_rank_casts(javdb_web_host: str | None) -> tuple[list[dict], str]:
    """优先走 JavLibrary 演员榜爬虫，抓取为空或异常时回退 JavDB 匿名热门演员页。"""
    top_casts: list[dict] = []
    create_session('library_cast_session')
    try:
        top_casts = library.get_top_actor('library_cast_session') or []
    except Exception as exc:
        logger.warning(f"图书馆演员榜爬虫异常，尝试 JavDB 兜底 | error={exc}")
        top_casts = []
    finally:
        destroy_session('library_cast_session')
    if top_casts:
        return top_casts, 'library'
    logger.warning("图书馆演员榜抓取为空，尝试走 JavDB 匿名热门演员页兜底")
    try:
        top_casts = javdb_web.fetch_popular_actors('censored', base_url=javdb_web_host) or []
    except Exception as exc:
        logger.warning(f"JavDB 匿名热门演员页抓取失败 | error={exc}")
        top_casts = []
    if top_casts:
        return top_casts, 'javdb_web'
    return [], 'javdb_web'


@task_monitor
def sync_ranks(
    rank_targets: list[str] | None = None,
    javdb_web_host: str | None = None,
    library_mostwanted_fallback_url: str | None = None,
    library_max_page: int | None = None,
):
    """统一榜单同步任务：合并 JavDB 影片榜、图书馆影片/演员榜与 JavDB 兜底源。"""
    targets = [str(item).strip() for item in (rank_targets or DEFAULT_RANK_TARGETS) if str(item).strip()]
    if not targets:
        targets = list(DEFAULT_RANK_TARGETS)

    clean_javdb_host = str(javdb_web_host or '').strip() or None
    clean_fallback_url = str(library_mostwanted_fallback_url or '').strip() or None
    effective_library_max_page = _resolve_library_max_page(library_max_page)

    results: list[dict] = []
    synced_count = 0
    total_items = 0

    for target in targets:
        if target == 'cast-popular':
            logger.info(
                f"统一榜单同步：开始抓取图书馆演员榜 | javdb_host={clean_javdb_host or '(默认)'}"
            )
            try:
                top_casts, source = _fetch_library_rank_casts(clean_javdb_host)
            except Exception as exc:
                logger.warning(f"图书馆演员榜抓取异常，已安全降级为空 | error={exc}")
                top_casts, source = [], 'library'
            rank_name = f'library-{library.STAR_MOSTFAV}'
            if top_casts:
                save_result = save_top_cast(top_casts, rank_name)
                synced_count += 1
                total_items += len(top_casts)
                results.append({
                    'rank_name': rank_name,
                    'count': len(top_casts),
                    'saved': save_result.get('saved', False),
                    'saved_count': save_result.get('count', 0),
                    'source': source,
                    'message': save_result.get('message') or '女修榜同步完成',
                })
            else:
                results.append({'rank_name': rank_name, 'count': 0, 'saved': False, 'source': source, 'message': '热门演员榜无结果'})
            continue

        if target in (f'library-{Library.MOSTWANTED}', f'library-{Library.BESTRATED}'):
            rank_type = target.split('-', 1)[1]
            logger.info(
                f"统一榜单同步：开始抓取图书馆榜单 | rank={target} pages={effective_library_max_page} "
                f"fallback_url={clean_fallback_url or '(默认)'}"
            )
            try:
                top_movie, source = _fetch_library_rank_movies(rank_type, effective_library_max_page, clean_fallback_url)
            except Exception as exc:
                logger.warning(f"图书馆榜单抓取异常，已安全降级为空 | rank={target} error={exc}")
                top_movie, source = [], 'library'
            if top_movie:
                save_result = save_top_movie(top_movie, target)
                synced_count += 1
                total_items += len(top_movie)
                results.append({
                    'rank_name': target,
                    'count': len(top_movie),
                    'saved': save_result.get('saved', False),
                    'saved_count': save_result.get('count', 0),
                    'source': source,
                    'message': save_result.get('message') or '图书馆榜单同步完成',
                })
            else:
                results.append({'rank_name': target, 'count': 0, 'saved': False, 'source': source, 'message': '图书馆榜单无结果'})
            continue

        if target.startswith('javdb-'):
            parts = target.split('-')
            if len(parts) == 3:
                _, section_type, period = parts
                logger.info(f"统一榜单同步：开始抓取 JavDB 榜单 | rank={target}")
                top_movies = javdb.get_top_movie(section_type, period)
                if not top_movies:
                    top_movies = javdb_web.fetch_ranking_movies(
                        section_type, period, base_url=clean_javdb_host
                    )
                if top_movies:
                    save_result = save_top_movie(top_movies, target)
                    synced_count += 1
                    total_items += len(top_movies)
                    results.append({
                        'rank_name': target,
                        'count': len(top_movies),
                        'saved': save_result.get('saved', False),
                        'saved_count': save_result.get('count', 0),
                        'message': save_result.get('message') or '榜单同步完成',
                    })
                else:
                    results.append({'rank_name': target, 'count': 0, 'saved': False, 'message': 'JavDB 榜单无结果'})
            continue

        logger.warning(f"统一榜单同步跳过未知目标 | target={target}")

    message = f"榜单同步完成：成功 {synced_count}/{len(targets)} 个榜单，共处理 {total_items} 条"
    logger.info(message)
    return {
        'count': total_items,
        'synced_ranks': synced_count,
        'results': results,
        'message': message,
    }
