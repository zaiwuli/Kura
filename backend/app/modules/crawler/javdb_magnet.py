"""JavDB 公开磁力抓取模块：彻底匿名化，复用 javdb_web 的限流/封锁判定。

- 公开列表/详情磁力抓取一律走 `javdb_web._new_session()`，禁止触发登录。
- 复用 `check_blocked(..., throttle_retry=True)` 与 `cool_down`（120/240/480s 阶梯）。
- 地区封锁立即抛 `JavDBBlockedError`。
- 保留 `magnets_version` 筛选；无磁力返回 `None`（不脏库）。
"""

from __future__ import annotations

import re
from typing import Optional

from pyquery import PyQuery

from app.modules.crawler import javdb_web
from app.modules.crawler.javdb_web import JavDBBlockedError
from app.utils import logger


def _extract_magnets(doc: PyQuery) -> list[dict]:
    magnets: list[dict] = []
    for item in doc('#magnets-content .item').items():
        href = (item('a').attr('href') or '').strip()
        if not href.startswith('magnet:'):
            continue
        name = (item('.name').text() or '').strip()
        meta = (item('.meta').text() or '').strip()
        tags = [(t.text() or '').strip() for t in item('.tags .tag').items() if (t.text() or '').strip()]
        magnets.append({
            'magnet': href,
            'name': name,
            'meta': meta,
            'tags': tags,
        })
    return magnets


def _filter_magnets_by_version(magnets: list[dict], magnets_version: str = '') -> list[dict]:
    """按版本筛选磁力（如 'cn'/'中字'、'uncensored'/'无码'、'hd'/'高清'），为空则返回全部。"""
    if not magnets_version:
        return magnets
    key = magnets_version.strip().lower()
    if key in ('all', ''):
        return magnets

    def _match(m: dict) -> bool:
        haystack = ' '.join([m.get('name') or '', m.get('meta') or '', ' '.join(m.get('tags') or [])]).lower()
        if key in ('cn', 'zh', 'sub', '中字', '字幕'):
            return any(tok in haystack for tok in ('字幕', '中字', '-c', '_c', 'sub'))
        if key in ('uncensored', 'uc', '无码', '無碼', '破解'):
            return any(tok in haystack for tok in ('無碼', '无码', '破解', 'uncensored', '-uc', '-u'))
        if key in ('hd', '1080p', '4k', '高清'):
            return any(tok in haystack for tok in ('高清', 'hd', '1080', '4k'))
        return key in haystack

    return [m for m in magnets if _match(m)]


def _parse_detail(
    html: str,
    slug: str,
    section: str = 'all',
    number: str = '',
    magnets_version: str = '',
) -> Optional[dict]:
    """解析 JavDB 详情页磁力。无磁力返回 None，避免空记录污染数据库。"""
    if not html:
        return None
    doc = PyQuery(html)
    title = (doc('h2.title .current-title').text() or doc('h2.title').text() or '').strip()
    if not number:
        m = re.search(r'([A-Za-z]{2,8}-?\d{2,6})', title)
        number = m.group(1).upper() if m else ''

    magnets = _extract_magnets(doc)
    magnets = _filter_magnets_by_version(magnets, magnets_version=magnets_version)
    if not magnets:
        return None

    best = magnets[0]
    release_match = re.search(r'(\d{4}-\d{2}-\d{2})', doc('.panel-block').text() or '')
    publish_date = release_match.group(1) if release_match else None

    return {
        'tid': f'javdb:{slug}',
        'website': 'javdb',
        'section': section or 'all',
        'title': title or number or slug,
        'number': number,
        'match_number': number,
        'magnet': best['magnet'],
        'magnets': magnets,
        'publish_date': publish_date,
        'detail_url': f'{javdb_web.get_base_url()}/v/{slug}',
    }


def parse_detail(
    html: str,
    slug: str,
    section: str = 'all',
    number: str = '',
    magnets_version: str = '',
) -> Optional[dict]:
    return _parse_detail(html, slug, section=section, number=number, magnets_version=magnets_version)


def fetch_movie_magnets(
    slug: str,
    section: str = 'all',
    number: str = '',
    magnets_version: str = '',
) -> Optional[dict]:
    """匿名抓取单个详情页磁力。

    - 始终使用 `javdb_web._new_session()`，禁止触发登录。
    - 地区封锁立即抛 `JavDBBlockedError`。
    - 403/429 限流调用 `cool_down` 后返回 `None`，不触发熔断（除非冷却耗尽 3 轮）。
    - 无磁力返回 `None`。
    """
    session = javdb_web._new_session()
    proxies = javdb_web._proxies()
    url = f'{javdb_web.get_base_url()}/v/{slug}'
    try:
        resp = session.get(url, proxies=proxies, timeout=20)
    except JavDBBlockedError:
        raise
    except Exception as exc:
        logger.warning(f'JavDB 磁力详情请求异常 | slug={slug} | {exc}')
        return None

    ok = javdb_web.check_blocked(resp, label=f'detail {slug}', throttle_retry=True)
    if not ok:
        javdb_web.cool_down(f'detail {slug} HTTP {getattr(resp, "status_code", 0)}')
        return None

    return _parse_detail(
        getattr(resp, 'text', '') or '',
        slug=slug,
        section=section,
        number=number,
        magnets_version=magnets_version,
    )
