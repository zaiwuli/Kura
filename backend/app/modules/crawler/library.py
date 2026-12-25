import re

from app.core.config import config_manager
from app.utils import safe_get, safe_post
from app.utils.log import logger
from pyquery import PyQuery as pq

DEFAULT_MOSTWANTED_FALLBACK_URL = 'https://mostwanted.gentlewind2391.workers.dev/mostwanted'
MOSTWANTED_FALLBACK_TIMEOUT = 15


def get_mostwanted_fallback_url() -> str:
    """获取 JavLibrary 最想要榜兜底接口地址。

    - 未配置（None）时使用默认 Worker 地址；
    - 显式保存为空字符串（"" 或纯空白）时视为关闭兜底。
    """
    raw = getattr(config_manager.get(), 'LIBRARY_MOSTWANTED_FALLBACK_URL', None)
    if raw is None:
        return DEFAULT_MOSTWANTED_FALLBACK_URL
    return str(raw).strip()


def _parse_rank_key(item: dict, index: int) -> tuple[int, float, int]:
    rank = item.get('rank')
    if isinstance(rank, (int, float)) and not isinstance(rank, bool):
        return (0, float(rank), index)
    if isinstance(rank, str):
        try:
            return (0, float(rank.strip()), index)
        except ValueError:
            pass
    return (1, float('inf'), index)


def parse_mostwanted_fallback_payload(payload) -> tuple[list[dict], dict]:
    """解析最想要榜兜底 JSON 响应并映射为 Movie 同步字段。

    顶层字段：source, list, language, mode, mode_label, fetched_at, count,
              pages_fetched, max_items, items
    items[i]：rank, id, title, url, cover, cover_fallback, video_key, page
    """
    if not isinstance(payload, dict):
        return [], {}

    raw_items = payload.get('items')
    if not isinstance(raw_items, list):
        return [], {
            'source': payload.get('source'),
            'fetched_at': payload.get('fetched_at'),
            'count': payload.get('count'),
            'pages_fetched': payload.get('pages_fetched'),
        }

    indexed_items = [
        (idx, item)
        for idx, item in enumerate(raw_items)
        if isinstance(item, dict) and str(item.get('id') or '').strip()
    ]
    indexed_items.sort(key=lambda pair: _parse_rank_key(pair[1], pair[0]))

    movies: list[dict] = []
    for _, item in indexed_items:
        number = str(item.get('id') or '').strip()
        title = str(item.get('title') or '').strip()
        cover = str(item.get('cover') or '').strip()
        cover_fallback = str(item.get('cover_fallback') or '').strip()
        poster = cover or cover_fallback
        banner = cover.replace('ps.jpg', 'pl.jpg') if cover and 'ps.jpg' in cover else poster
        movies.append({
            'number': number,
            'title': title,
            'poster': poster,
            'banner': banner,
        })

    meta = {
        'source': payload.get('source'),
        'fetched_at': payload.get('fetched_at'),
        'count': payload.get('count'),
        'pages_fetched': payload.get('pages_fetched'),
    }
    return movies, meta


class Library:
    domain = 'https://www.javlibrary.com'
    BESTRATED = 'vl_bestrated'
    MOSTWANTED = 'vl_mostwanted'
    STAR_MOSTFAV = 'star_mostfav'

    def crawler_html(self, url, session):
        flare_solver_url = config_manager.get().FLARE_SOLVERR_URL
        if not flare_solver_url:
            logger.warning("未配置 FlareSolverr，无法抓取 JavLibrary 页面")
            return None
        flare_url = flare_solver_url.rstrip('/')
        flare_url = flare_url if flare_url.endswith("/v1") else f"{flare_url}/v1"
        max_timeout_ms = 60000
        http_timeout = max_timeout_ms // 1000 + 15
        payload = {
            "cmd": "request.get",
            "url": url,
            "maxTimeout": max_timeout_ms,
            "session": session,
            "tabs_till_verify": 8
        }
        res = safe_post(flare_url,
                        headers={"Content-Type": "application/json"},
                        timeout=http_timeout,
                        json=payload)
        if not res:
            logger.error(f"FlareSolverr 请求失败或超时（请检查 FlareSolverr 地址/连通性及代理） url={url} flare_url={flare_url}")
            return None
        try:
            result = res.json()
        except Exception as exc:
            logger.error(f"FlareSolverr 响应 JSON 解析失败 url={url} error={exc}")
            return None
        if result.get("status") not in (None, "ok"):
            logger.warning(
                f"FlareSolverr 过盾失败或返回异常 url={url} status={result.get('status')} message={result.get('message')}"
            )
            return None
        solution = result.get("solution", {})
        status = solution.get("status")
        if status == 200:
            return solution.get("response")
        logger.warning(f"FlareSolverr 返回非 200 状态 url={url} solution_status={status}")
        return None

    def get_top_movie(self, rank_type, page, session):
        top_url = f"{self.domain}/cn/{rank_type}.php?page={page}"
        html = self.crawler_html(top_url, session)
        movies = []
        if html:
            doc = pq(html)
            for item in doc(".video").items():
                raw_number = item.find(".id").text().strip()
                raw_number = re.sub(r'^\d+([A-Za-z])', r'\1', raw_number) if raw_number else raw_number
                movies.append({
                    "number": raw_number,
                    "title": item.find(".title").text().strip(),
                    "banner": (item.find("img").attr("src") or "").replace("ps.jpg", "pl.jpg"),
                    "poster": item.find("img").attr("src")
                })

        return movies

    def get_mostwanted_fallback(self, fallback_url: str | None = None) -> list[dict]:
        """当 FlareSolverr/Byparr 抓取 vl_mostwanted 失败或为空时请求兜底 JSON 接口。"""
        effective_url = (
            str(fallback_url).strip()
            if fallback_url is not None and str(fallback_url).strip()
            else get_mostwanted_fallback_url()
        )
        if not effective_url:
            return []
        fallback_url = effective_url

        proxy = (getattr(config_manager.get(), 'PROXY', None) or '').strip()
        proxies = {'http': proxy, 'https': proxy} if proxy else None
        try:
            res = safe_get(
                fallback_url,
                proxies=proxies,
                timeout=MOSTWANTED_FALLBACK_TIMEOUT,
            )
            if not res:
                logger.warning(f"JavLibrary 最想要榜兜底接口请求失败或超时 url={fallback_url}")
                return []
            status_code = getattr(res, 'status_code', None)
            if status_code is not None and status_code != 200:
                logger.warning(f"JavLibrary 最想要榜兜底接口返回非 200 状态 url={fallback_url} status={status_code}")
                return []
            payload = res.json()
        except Exception as exc:
            logger.warning(f"JavLibrary 最想要榜兜底接口异常 url={fallback_url} error={exc}")
            return []

        movies, meta = parse_mostwanted_fallback_payload(payload)
        if not movies:
            logger.warning(f"JavLibrary 最想要榜兜底接口未返回有效条目 url={fallback_url}")
            return []

        display_count = meta.get('count') if meta.get('count') is not None else len(movies)
        logger.info(
            f"JavLibrary 最想要榜兜底接口抓取成功 fetched_at={meta.get('fetched_at')} count={display_count}"
        )
        return movies

    def get_top_actor(self, session):
        top_url = f"{self.domain}/cn/{self.STAR_MOSTFAV}.php"
        html = self.crawler_html(top_url, session)
        if not html:
            return []
        doc = pq(html)
        stars = []

        for item in doc(".starbox .searchitem").items():
            img = item.find("img")

            name = img.attr("title")
            avatar = img.attr("src")

            if avatar and avatar.startswith("//"):
                avatar = "https:" + avatar

            stars.append({
                "name": name,
                "avatar": avatar
            })
        return stars


library = Library()
