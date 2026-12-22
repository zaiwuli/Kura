"""JavDB 个人收藏同步调度任务。

- 复用现有 `Movie`、`Subscribe`、`subscribe_service.sub_movie` 与 `movie_scheduler` 方法。
- 调用 `javdb_web.fetch_favorite_numbers()`：无登录态显式抛错，分页掉线最多 `force=True` 重登一次。
"""

from __future__ import annotations

from app.api.services.subscribe_service import sub_movie
from app.core.database import session_scope
from app.models.movie import Movie
from app.models.subscribe import Subscribe
from app.modules.crawler import javdb_web
from app.modules.crawler.javdb import javdb
from app.scheduler.movie_scheduler import sync_casts, upsert_movie
from app.schemas.subscribe import SubscribeParam
from app.utils import logger
from app.utils.wrapper import task_monitor


def _ensure_movie(db, number: str) -> Movie | None:
    """返回本地 Movie；本地没有就尝试抓元数据补全。"""
    movie = db.query(Movie).filter(Movie.number == number).first()
    if movie is not None:
        return movie
    movies, casts = javdb.get_movie(number)
    if not movies:
        return None
    item = movies[0]
    if casts:
        sync_casts(db, casts)
        if not item.get('cast_names'):
            item['cast_names'] = [c.get('name') for c in casts if c.get('name')]
    upsert_movie(db, item)
    db.flush()
    return db.query(Movie).filter(Movie.number == number).first()


def _subscribe_number(db, number: str) -> dict:
    movie = _ensure_movie(db, number)
    if movie is None:
        return {'number': number, 'status': 'not_found'}
    exist = db.query(Subscribe).filter(Subscribe.movie_id == movie.id).first()
    if exist is not None:
        return {'number': number, 'status': 'already', 'subscribe_id': exist.id}
    result = sub_movie(SubscribeParam(movie_id=movie.id), db)
    data = result.get('data') if isinstance(result, dict) else None
    subscribe_id = data.get('subscribe_id') if isinstance(data, dict) else None
    return {'number': number, 'status': 'subscribed', 'subscribe_id': subscribe_id}


@task_monitor
def sync_javdb_favorites(max_page: int = 5, limit: int = 20, source: str = 'want_watch'):
    """同步 JavDB 个人收藏番号到本地订阅。

    未登录或登录态失效时，`fetch_favorite_numbers` 会显式抛出 `JavDBBlockedError`。
    """
    numbers = javdb_web.fetch_favorite_numbers(max_page=max_page, source=source)
    if not numbers:
        logger.info('JavDB 收藏同步：未抓到任何番号')
        return {'total': 0, 'subscribed': 0, 'results': []}

    targets = numbers[: max(1, int(limit))]
    results = []
    with session_scope() as db:
        for number in targets:
            try:
                item = _subscribe_number(db, number)
                results.append(item)
                logger.info(f'JavDB 收藏同步 | {number} -> {item.get("status")}')
            except Exception:
                logger.exception(f'JavDB 收藏同步失败 | number={number}')
                results.append({'number': number, 'status': 'failed'})

    subscribed = sum(1 for r in results if r.get('status') == 'subscribed')
    logger.info(f'JavDB 收藏同步完成 | 新增订阅 {subscribed} / 处理 {len(results)}')
    return {'total': len(results), 'subscribed': subscribed, 'results': results}
