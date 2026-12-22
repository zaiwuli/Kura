"""按订阅番号定向补抓 JavDB 磁力。

- 复用现有 `Article` 与 `crawler_scheduler.save_articles`。
- 基础间隔 `3s` 起步，撞限流自动拉长退避、连续顺利逐步收回。
- 公开搜索与详情抓取一律走 `javdb_web._new_session()`，禁止触发登录。
"""

from __future__ import annotations

import random
import re
import time
from urllib.parse import quote

from pyquery import PyQuery

from app.core.database import session_scope
from app.models.article import Article
from app.models.movie import Movie
from app.models.subscribe import Subscribe
from app.modules.crawler import javdb_magnet, javdb_web
from app.modules.crawler.javdb_web import JavDBBlockedError
from app.scheduler.crawler_scheduler import save_articles
from app.utils import logger
from app.utils.wrapper import task_monitor


def _norm(s: str | None) -> str:
    return re.sub(r'[^A-Z0-9]', '', (s or '').upper())


def _backoff(attempt: int) -> float:
    """限流退避：第 1 次约 15~21 秒，后续指数拉长并带抖动。"""
    base = random.uniform(15.0, 21.0)
    return base * (2 ** max(0, attempt))


def _adapt_sleep(cur: float, base: float, ok: bool) -> float:
    """撞限流就拉长间隔（x1.7，上限 30s），顺畅了再慢慢收回来（x0.92，不低于 base）。"""
    if ok:
        return max(base, cur * 0.92)
    return min(30.0, cur * 1.7)


def _get(session, proxies: dict, url: str, label: str = '', retry: int = 2):
    """带退避的 GET。返回 response；限流重试耗尽返回 None。地区封锁直接抛 JavDBBlockedError。"""
    for attempt in range(retry + 1):
        try:
            resp = session.get(url, proxies=proxies, timeout=45)
        except JavDBBlockedError:
            raise
        except Exception as exc:
            logger.warning(f'JavDB 订阅补抓请求异常 | {label} | {exc}')
            if attempt >= retry:
                return None
            time.sleep(_backoff(attempt))
            continue

        ok = javdb_web.check_blocked(resp, label=label, throttle_retry=True)
        if ok:
            return resp
        if attempt >= retry:
            logger.warning(f'JavDB 订阅补抓仍受限 | {label} | HTTP {getattr(resp, "status_code", 0)}')
            return None
        wait = _backoff(attempt)
        logger.warning(f'JavDB 订阅补抓退避 {wait:.1f}s 后重试 | {label}')
        time.sleep(wait)
    return None


def _pick_slug(session, proxies: dict, number: str) -> tuple[str, bool]:
    """站内搜索番号，返回 (slug, 是否被限流)。"""
    url = f'{javdb_web.BASE_URL}/search?q={quote(number)}&f=all'
    resp = _get(session, proxies, url, label=f'搜索 {number}')
    if resp is None:
        return '', True
    key = _norm(number)
    doc = PyQuery(getattr(resp, 'text', '') or '')
    for item in doc('.movie-list .item').items():
        title_key = _norm(item('.video-title').text())
        if key and key in title_key:
            href = (item('a').attr('href') or '').strip()
            if '/v/' in href:
                slug = href.split('/v/')[-1].split('/')[0].split('?')[0]
                if slug:
                    return slug, False
    return '', False


def _guess_section(html: str, title: str, number: str) -> str:
    up = (number or '').upper()
    if up.startswith('FC2'):
        return 'fc2'
    if '無碼' in (html or '') or '无码' in (title or ''):
        return 'uncensored'
    return 'all'


@task_monitor
def sync_javdb_by_subscribe(limit: int = 100, min_age_days: int = 0, sleep_sec: float = 3.0):
    """按订阅番号搜索补抓磁力。默认基础间隔 3.0s，撞限流自动拉长退避。"""
    lim = max(1, int(limit))
    base_sleep = max(3.0, float(sleep_sec or 3.0))
    cur_sleep = base_sleep

    logger.info(f'开始订阅番号补抓 | limit={lim}, min_age_days={min_age_days}, sleep_sec={base_sleep}')
    with session_scope() as db:
        rows = (
            db.query(Movie.number)
            .join(Subscribe, Subscribe.movie_id == Movie.id)
            .limit(lim)
            .all()
        )
        numbers = [r[0] for r in rows if r and r[0]]

    if not numbers:
        logger.info('订阅待补番号 0 个')
        return {'scanned': 0, 'hit': 0, 'saved': 0, 'no_magnet': 0, 'not_found': 0, 'throttled': 0}

    session = javdb_web._new_session()
    proxies = javdb_web._proxies()
    stats = {'scanned': 0, 'hit': 0, 'saved': 0, 'no_magnet': 0, 'not_found': 0, 'throttled': 0}
    articles: list[dict] = []

    for number in numbers:
        stats['scanned'] += 1
        slug, throttled = _pick_slug(session, proxies, number)
        if throttled:
            stats['throttled'] += 1
            cur_sleep = _adapt_sleep(cur_sleep, base_sleep, ok=False)
            logger.warning(f'订阅补抓搜索受限，间隔拉到 {cur_sleep:.1f}s | {number}')
            time.sleep(cur_sleep)
            continue
        if not slug:
            stats['not_found'] += 1
            cur_sleep = _adapt_sleep(cur_sleep, base_sleep, ok=True)
            time.sleep(cur_sleep)
            continue

        detail_url = f'{javdb_web.BASE_URL}/v/{slug}'
        resp = _get(session, proxies, detail_url, label=f'详情 {number}')
        if resp is None:
            stats['throttled'] += 1
            cur_sleep = _adapt_sleep(cur_sleep, base_sleep, ok=False)
            logger.warning(f'订阅补抓详情受限，间隔拉到 {cur_sleep:.1f}s | {number}')
            time.sleep(cur_sleep)
            continue

        html = getattr(resp, 'text', '') or ''
        section = _guess_section(html, '', number)
        article = javdb_magnet._parse_detail(html, slug=slug, section=section, number=number)
        if not article:
            stats['no_magnet'] += 1
            logger.info(f'订阅补抓无磁力 | {number}')
        else:
            stats['hit'] += 1
            articles.append(article)

        cur_sleep = _adapt_sleep(cur_sleep, base_sleep, ok=True)
        time.sleep(cur_sleep)

    if articles:
        try:
            save_articles(articles)
            stats['saved'] = len(articles)
        except Exception:
            logger.exception('订阅补抓批量入库异常')

    return stats
