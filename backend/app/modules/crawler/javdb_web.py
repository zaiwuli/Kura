"""JavDB 网页端客户端：匿名公开会话 + Cookie 验活 + 登录三道防护闸 + 收藏列表抓取。

核心原则：
- 公开抓取（列表、详情、搜索、磁力）彻底匿名化，只用 `_new_session()`，禁止触发 `login()`。
- Cookie 宁可不用也不能带过期的：复用缓存 cookie 前必须经 `_cookie_alive()` 验活（仅以正文包含「登出」为有效判据）。
- 仅个人收藏同步（`/users/want_watch_videos`、`/users/collection_codes`）允许使用登录态。
- 反爬限流（403/429）与地区封锁（region_blocked）分离：限流走退避重试且不计入熔断。
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Optional

import requests

from app.core.config import config_manager, data_path
from app.utils import logger

BASE_URL = 'https://javdb.com'
SESSION_FILE = os.path.join(data_path, 'javdb_session.json')

_DEFAULT_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/124.0.0.0 Safari/537.36'
)

_COOLDOWN_STEPS = (120, 240, 480)
_BAN_SECONDS = 21600  # 6 小时
_MIN_LOGIN_INTERVAL = 3600  # 60 分钟
_MAX_LOGINS_PER_24H = 6

_cooldown_state = {
    'until': 0.0,
    'hits': 0,
}

_FAVORITE_PATHS = {
    'want_watch': '/users/want_watch_videos',
    'collection_codes': '/users/collection_codes',
}


class JavDBBlockedError(RuntimeError):
    """出口被站点地区封锁 / 反爬熔断 / 登录被拦，本轮不应继续发请求。"""


def _load_state() -> dict:
    if not os.path.exists(SESSION_FILE):
        return {}
    try:
        with open(SESSION_FILE, 'r', encoding='utf-8') as fp:
            data = json.load(fp)
            return data if isinstance(data, dict) else {}
    except Exception:
        logger.warning(f'JavDB 会话状态文件读取失败，按空状态处理 | path={SESSION_FILE}')
        return {}


def _save_state(state: dict) -> None:
    parent = os.path.dirname(SESSION_FILE)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(SESSION_FILE, 'w', encoding='utf-8') as fp:
        json.dump(state, fp, ensure_ascii=False, indent=2)


def get_base_url(override: str | None = None) -> str:
    """获取 JavDB 网页基址，优先使用显式参数，未配置时回退系统配置或默认 BASE_URL。"""
    raw = (
        str(override).strip().rstrip('/')
        if override is not None and str(override).strip()
        else (getattr(config_manager.get(), 'JAVDB_WEB_HOST', None) or '').strip().rstrip('/')
    )
    if not raw:
        return BASE_URL
    if not raw.lower().startswith(('http://', 'https://')):
        raw = f'https://{raw}'
    return raw


def _proxies() -> dict:
    proxy = getattr(config_manager.get(), 'PROXY', None)
    if not proxy:
        return {}
    return {'http': proxy, 'https': proxy}


def _new_session() -> requests.Session:
    """创建带浏览器指纹的干净匿名会话。"""
    session = requests.Session()
    session.headers.update({
        'User-Agent': _DEFAULT_UA,
        'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    })
    return session


def _cookie_alive(cookie: str, proxies: Optional[dict] = None) -> bool:
    """复用缓存 cookie 前验活：携带 Cookie 请求首页，仅以正文含「登出」判为有效。"""
    if not cookie or not cookie.strip():
        return False
    session = _new_session()
    session.headers['Cookie'] = cookie
    try:
        resp = session.get(f'{get_base_url()}/', proxies=proxies if proxies is not None else _proxies(), timeout=20)
        text = getattr(resp, 'text', '') or ''
        return '登出' in text
    except Exception as exc:
        logger.warning(f'JavDB cookie 验活请求异常，按失效处理 | {exc}')
        return False


def _ban_login(reason: str, seconds: int = _BAN_SECONDS) -> None:
    state = _load_state()
    state['banned_until'] = time.time() + seconds
    state['ban_reason'] = reason
    _save_state(state)
    logger.warning(f'JavDB 登录熔断 {seconds // 60} 分钟 | {reason}')


def _guard_login_rate() -> None:
    """登录第二道闸：检查熔断期、最小尝试间隔、24 小时次数上限。"""
    now = time.time()
    state = _load_state()

    banned_until = float(state.get('banned_until') or 0)
    if now < banned_until:
        wait = int(banned_until - now)
        reason = state.get('ban_reason') or '已熔断'
        raise JavDBBlockedError(f'JavDB 登录已熔断，{wait} 秒内不再尝试 | {reason}')

    history = [float(t) for t in (state.get('login_history') or []) if now - float(t) < 86400]
    if len(history) >= _MAX_LOGINS_PER_24H:
        raise JavDBBlockedError(
            f'JavDB 24 小时内已登录 {len(history)} 次，超过上限 {_MAX_LOGINS_PER_24H}，暂停登录'
        )

    last_attempt = float(state.get('last_login_attempt') or 0)
    if last_attempt and now - last_attempt < _MIN_LOGIN_INTERVAL:
        wait = int(_MIN_LOGIN_INTERVAL - (now - last_attempt))
        raise JavDBBlockedError(
            f'距上次登录尝试不足 {_MIN_LOGIN_INTERVAL // 60} 分钟，{wait} 秒后再试'
        )


def _extract_csrf_and_mode(html: str) -> tuple[str, str]:
    """兼容新版 <meta name="csrf-token"> (/auth/signin) 与老版 /user_sessions 表单。"""
    meta = re.search(r'<meta[^>]+name=["\']csrf-token["\'][^>]+content=["\']([^"\']+)["\']', html, re.I)
    if meta:
        return meta.group(1), 'signin_json'
    inp = re.search(r'<input[^>]+name=["\']authenticity_token["\'][^>]+value=["\']([^"\']+)["\']', html, re.I)
    if inp:
        return inp.group(1), 'legacy_form'
    return '', 'legacy_form'


def _format_cookie_header(session: requests.Session) -> str:
    return '; '.join(f'{k}={v}' for k, v in session.cookies.items())


def _is_banned_message(text: str) -> bool:
    return '禁用' in text or '封禁' in text


def _is_bad_credentials_message(text: str) -> bool:
    return (
        '帳號或密碼錯誤' in text
        or '账号或密码错误' in text
        or '密碼錯誤' in text
        or '密码错误' in text
        or 'invalid email or password' in text.lower()
    )


def login(force: bool = False, username: str = '', password: str = '') -> str:
    """登录三道防护闸，成功返回有效 cookie 字符串。"""
    state = _load_state()

    # 第一道闸：缓存先验活，命中直接复用（零登录请求）
    if not force:
        cached = (state.get('cookie') or '').strip()
        if cached:
            if _cookie_alive(cached):
                return cached
            state.pop('cookie', None)
            _save_state(state)

    # 第二道闸：频率闸（熔断期 / 最小间隔 / 24h 上限）
    _guard_login_rate()

    # 记录本次尝试时间
    now = time.time()
    state = _load_state()
    state['last_login_attempt'] = now
    history = [float(t) for t in (state.get('login_history') or []) if now - float(t) < 86400]
    history.append(now)
    state['login_history'] = history
    _save_state(state)

    # 第三道闸：兼容改版 + 异常熔断
    session = _new_session()
    proxies = _proxies()
    login_page = session.get(f'{get_base_url()}/login', proxies=proxies, timeout=20)
    html = getattr(login_page, 'text', '') or ''
    token, mode = _extract_csrf_and_mode(html)

    if mode == 'signin_json':
        headers = {
            'X-CSRF-Token': token,
            'X-Requested-With': 'XMLHttpRequest',
            'Accept': 'application/json',
        }
        payload = {
            'email': username,
            'password': password,
            'remember': 1,
        }
        resp = session.post(f'{get_base_url()}/auth/signin', json=payload, headers=headers, proxies=proxies, timeout=20)
        body = getattr(resp, 'text', '') or ''
        if _is_banned_message(body):
            _ban_login(body, seconds=_BAN_SECONDS)
            raise JavDBBlockedError(f'JavDB 账号被禁用/封禁，已熔断 6 小时：{body}')
        if _is_bad_credentials_message(body):
            raise JavDBBlockedError(f'JavDB 账号或密码错误，立即终止登录：{body}')
    else:
        data = {
            'authenticity_token': token,
            'email': username,
            'password': password,
            'remember': '1',
        }
        resp = session.post(f'{get_base_url()}/user_sessions', data=data, proxies=proxies, timeout=20)
        body = getattr(resp, 'text', '') or ''
        if _is_banned_message(body):
            _ban_login(body, seconds=_BAN_SECONDS)
            raise JavDBBlockedError(f'JavDB 账号被禁用/封禁，已熔断 6 小时：{body}')
        if _is_bad_credentials_message(body):
            raise JavDBBlockedError(f'JavDB 账号或密码错误，立即终止登录：{body}')

    cookie = _format_cookie_header(session)
    if not cookie or not _cookie_alive(cookie, proxies=proxies):
        raise JavDBBlockedError('JavDB 登录未获得有效登录态')

    state = _load_state()
    state['cookie'] = cookie
    _save_state(state)
    return cookie


def _authed_session(force: bool = False, allow_anonymous: bool = True) -> requests.Session:
    """双模会话回落：
    - `allow_anonymous=True`（公开场景）：拿不到有效 cookie 时回落到 `_new_session()`，不抛错、不带失效 cookie。
    - `allow_anonymous=False`（个人收藏页）：拿不到有效登录态直接抛 JavDBBlockedError。
    """
    state = _load_state()
    cached = (state.get('cookie') or '').strip()

    if not force and cached:
        if _cookie_alive(cached):
            session = _new_session()
            session.headers['Cookie'] = cached
            return session
        # 失效立即丢弃并回写会话状态文件
        logger.warning('JavDB 缓存 cookie 已失效，立即丢弃并更新会话状态')
        state.pop('cookie', None)
        _save_state(state)

    if force:
        try:
            cookie = login(force=True)
            session = _new_session()
            session.headers['Cookie'] = cookie
            return session
        except Exception as exc:
            if allow_anonymous:
                logger.warning(f'JavDB 强制重登失败，公开场景回落匿名会话 | {exc}')
                return _new_session()
            raise JavDBBlockedError(f'JavDB 未获取到有效登录态 | {exc}') from exc

    if allow_anonymous:
        logger.info('JavDB 无有效登录 cookie，公开场景回落到匿名会话')
        return _new_session()

    raise JavDBBlockedError('JavDB 个人收藏需要有效登录态，当前无可用 cookie')


def cooling_down() -> int:
    """还剩多少秒冷却，0 表示可以发请求。"""
    left = _cooldown_state['until'] - time.time()
    return max(0, int(left))


def reset_cooldown() -> None:
    _cooldown_state['until'] = 0.0
    _cooldown_state['hits'] = 0


def cool_down(reason: str = '') -> int:
    """触发或升级冷却，阶梯固定为 (120, 240, 480) 秒。

    冷却期内重复调用不会继续升级；升满 3 轮仍未恢复直接抛 JavDBBlockedError。
    """
    left = cooling_down()
    if left > 0:
        return left

    hits = _cooldown_state['hits']
    if hits >= len(_COOLDOWN_STEPS):
        total = sum(_COOLDOWN_STEPS)
        raise JavDBBlockedError(
            f'JavDB 连续冷却 {len(_COOLDOWN_STEPS)} 轮（累计 {total}s）仍未恢复，本轮放弃：{reason}'
        )

    wait = _COOLDOWN_STEPS[hits]
    _cooldown_state['hits'] = hits + 1
    _cooldown_state['until'] = time.time() + wait
    logger.warning(f'JavDB 撞上反爬限流（{reason or "403/429"}），冷却 {wait}s 后继续')
    return wait


def _is_region_blocked(resp) -> bool:
    text = getattr(resp, 'text', '') or ''
    lowered = text.lower()
    if 'movie-list' in lowered:
        return False
    markers = (
        'region_blocked',
        '由於版權限制',
        '由于版权限制',
        '版權限制',
        '版权限制',
        'not available in your country',
    )
    return any(m.lower() in lowered for m in markers)


def check_blocked(resp, label: str = '', throttle_retry: bool = False) -> bool:
    """检查响应是否被地区封锁或反爬限流。

    - 只有 `region_blocked`（地区/版权封锁页）立刻抛 `JavDBBlockedError`。
    - `403 / 429` 属于频率限制：当 `throttle_retry=True` 时返回 `False`，交由调用方退避重试且不计入熔断。
    """
    if _is_region_blocked(resp):
        raise JavDBBlockedError(f'JavDB 地区/版权封锁 | {label}')

    status_code = getattr(resp, 'status_code', 200)
    if status_code in (403, 429):
        if throttle_retry:
            return False
        raise JavDBBlockedError(f'JavDB 频率限制 HTTP {status_code} | {label}')

    return True


_RANKING_SECTION_MAP = {
    '0': 'censored',
    '1': 'uncensored',
    '3': 'fc2',
}


def _parse_ranking_movies(html_text: str) -> list[dict]:
    """从匿名榜单 HTML 的 `.movie-list .item` 提取影片字典列表。"""
    import html as html_lib

    text = html_text or ''
    start = text.find('movie-list')
    if start == -1:
        return []
    section = text[start:]

    item_pattern = re.compile(
        r'<div[^>]+class=["\'][^"\']*\bitem\b[^"\']*["\'][^>]*>(.*?)(?=<div[^>]+class=["\'][^"\']*\bitem\b[^"\']*["\']|$)',
        re.S | re.I,
    )
    movies: list[dict] = []
    for match in item_pattern.finditer(section):
        block = match.group(1)

        title_match = re.search(
            r'<div[^>]+class=["\'][^"\']*\bvideo-title\b[^"\']*["\'][^>]*>(.*?)</div>',
            block,
            re.S | re.I,
        )
        if not title_match:
            continue
        title_html = title_match.group(1)

        strong_match = re.search(r'<strong[^>]*>(.*?)</strong>', title_html, re.S | re.I)
        if not strong_match:
            continue
        number = html_lib.unescape(re.sub(r'<[^>]+>', '', strong_match.group(1))).strip()
        if not number:
            continue

        full_title = html_lib.unescape(re.sub(r'<[^>]+>', ' ', title_html))
        full_title = re.sub(r'\s+', ' ', full_title).strip()
        title = full_title[len(number):].strip() if full_title.startswith(number) else full_title

        img_match = re.search(r'<img[^>]+>', block, re.I)
        cover = None
        if img_match:
            img_tag = img_match.group(0)
            src_match = re.search(r'data-src=["\']([^"\']+)["\']', img_tag, re.I) or re.search(
                r'src=["\']([^"\']+)["\']', img_tag, re.I
            )
            if src_match:
                cover = html_lib.unescape(src_match.group(1)).strip() or None

        meta_match = re.search(
            r'<div[^>]+class=["\'][^"\']*\bmeta\b[^"\']*["\'][^>]*>(.*?)</div>',
            block,
            re.S | re.I,
        )
        release_date = None
        if meta_match:
            meta_text = html_lib.unescape(re.sub(r'<[^>]+>', ' ', meta_match.group(1)))
            date_match = re.search(r'\d{4}-\d{2}-\d{2}', meta_text)
            release_date = date_match.group(0) if date_match else None

        movies.append({
            'number': number,
            'title': title or number,
            'banner': cover,
            'poster': cover,
            'release_date': release_date,
        })
    return movies


def fetch_ranking_movies(section_type: str, period: str, base_url: str | None = None) -> list[dict]:
    """匿名抓取 JavDB 网页端榜单。"""
    t = _RANKING_SECTION_MAP.get(str(section_type))
    if not t:
        logger.warning(f'JavDB 网页榜单不支持的分区类型 | section_type={section_type}')
        return []

    url = f'{get_base_url(base_url)}/rankings/movies?p={period}&t={t}'
    session = _new_session()
    resp = session.get(url, proxies=_proxies(), timeout=20)
    if not check_blocked(resp, label=f'ranking {t} {period}', throttle_retry=True):
        return []
    if getattr(resp, 'status_code', 200) != 200:
        logger.warning(f'JavDB 网页榜单请求失败 | url={url} status={getattr(resp, "status_code", None)}')
        return []
    return _parse_ranking_movies(getattr(resp, 'text', '') or '')


def parse_popular_actors_html(html: str) -> list[dict]:
    """解析 JavDB 热门演员页（/actors/censored 等）HTML，返回演员列表。"""
    if not html:
        return []
    from pyquery import PyQuery as pq

    doc = pq(html)
    actors: list[dict] = []
    seen: set[str] = set()
    for box in doc('.actor-box').items():
        link = box('a')
        raw_name = (box('strong').text() or '').strip()
        raw_title = (link.attr('title') or '').strip()
        title_aliases = [part.strip() for part in raw_title.replace('，', ',').split(',') if part.strip()]
        name = raw_name or (title_aliases[0] if title_aliases else '')
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)

        former_name: list[str] = []
        for alias in title_aliases:
            if alias != name and alias not in former_name:
                former_name.append(alias)

        img = box('img')
        avatar = (img.attr('src') or img.attr('data-src') or '').strip()
        if avatar.startswith('//'):
            avatar = f'https:{avatar}'
        elif avatar and not avatar.startswith(('http://', 'https://')):
            avatar = ''

        actors.append({
            'name': name,
            'former_name': former_name,
            'avatar': avatar or None,
        })
    return actors


def fetch_popular_actors(category: str = 'censored', timeout: int = 20, base_url: str | None = None) -> list[dict]:
    """匿名抓取 JavDB 热门演员榜（默认有码 /actors/censored）。"""
    path = f'/actors/{category}' if category else '/actors'
    url = f'{get_base_url(base_url)}{path}'
    try:
        with _new_session() as session:
            resp = session.get(url, proxies=_proxies(), timeout=timeout)
    except Exception as exc:
        logger.warning(f'JavDB 热门演员榜请求异常 | url={url} error={exc}')
        return []
    if not check_blocked(resp, label=f'actors {category}', throttle_retry=True):
        return []
    if getattr(resp, 'status_code', 200) != 200:
        logger.warning(f'JavDB 热门演员榜请求失败 | url={url} status={getattr(resp, "status_code", None)}')
        return []
    actors = parse_popular_actors_html(getattr(resp, 'text', '') or '')
    logger.info(f'JavDB 热门演员榜抓取完成 | url={url} count={len(actors)}')
    return actors


def _parse_favorite_numbers(html: str) -> list[str]:
    return re.findall(r'<div[^>]+class=["\']uid["\'][^>]*>\s*([^<]+?)\s*</div>', html or '')


def fetch_favorite_numbers(max_page: int = 5, source: str = 'want_watch') -> list[str]:
    """抓取个人收藏番号列表。

    分页期间若检测到页面缺失「登出」，最多触发一次 `force=True` 重登；重登后仍未登录则放弃本轮。
    """
    path = _FAVORITE_PATHS.get(source, _FAVORITE_PATHS['want_watch'])
    session = _authed_session(allow_anonymous=False)
    proxies = _proxies()
    numbers: list[str] = []
    relogged = False

    for page in range(1, max_page + 1):
        url = f'{get_base_url()}{path}?page={page}'
        resp = session.get(url, proxies=proxies, timeout=20)
        check_blocked(resp, label=f'{source} page={page}')
        html = getattr(resp, 'text', '') or ''

        if '登出' not in html:
            if relogged:
                logger.warning('JavDB 重登后页面仍缺失「登出」，放弃本轮收藏同步')
                break
            relogged = True
            logger.warning(f'JavDB 收藏页缺失「登出」，尝试最多一次强制重登 | page={page}')
            session = _authed_session(force=True, allow_anonymous=False)
            resp = session.get(url, proxies=proxies, timeout=20)
            check_blocked(resp, label=f'{source} page={page} retry')
            html = getattr(resp, 'text', '') or ''
            if '登出' not in html:
                logger.warning('JavDB 强制重登后仍未登录，放弃本轮收藏同步')
                break

        page_numbers = _parse_favorite_numbers(html)
        if not page_numbers:
            break
        numbers.extend(page_numbers)

    return numbers
