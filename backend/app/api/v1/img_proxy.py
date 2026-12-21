import hashlib
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from urllib.parse import urlparse

import requests
from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.core.config import config_manager
from app.utils.log import logger

router = APIRouter()

# 简单的内存缓存（生产环境建议用 Redis）
IMAGE_CACHE = {}
CACHE_TTL = 86400 * 7  # 24小时


@lru_cache(maxsize=1000)
def generate_etag(url: str) -> str:
    """生成 ETag"""
    return f'"{hashlib.md5(url.encode()).hexdigest()}"'


def get_cached_image(url: str):
    """从缓存获取图片"""
    if url in IMAGE_CACHE:
        cache_data = IMAGE_CACHE[url]
        # 检查是否过期
        if datetime.now(timezone.utc).timestamp() - cache_data['timestamp'] < CACHE_TTL:
            return cache_data
    return None


def set_cached_image(url: str, content: bytes, content_type: str):
    """缓存图片"""
    IMAGE_CACHE[url] = {
        'content': content,
        'content_type': content_type,
        'timestamp': datetime.now(timezone.utc).timestamp()
    }

    # 简单的缓存清理：超过1000个就清空
    if len(IMAGE_CACHE) > 1000:
        IMAGE_CACHE.clear()


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def normalize_image_url(url: str) -> str:
    """将 // 开头的无协议图片地址补全为 https:。"""
    text = str(url or "").strip()
    if text.startswith("//"):
        return f"https:{text}"
    return text


def build_dynamic_referer(url: str) -> str:
    """根据目标图片 URL 动态生成 scheme://host/ 作为 Referer。"""
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}/"
    return ""


def _is_html_error_page(content_type: str, content: bytes) -> bool:
    """判断响应内容是否为 HTML 错误页，避免将错误页写入图片缓存。"""
    if 'text/html' in (content_type or '').lower():
        return True
    head = (content or b'')[:256].lstrip().lower()
    return head.startswith(b'<!doctype html') or head.startswith(b'<html')


@router.get("/")
def image_proxy(url: str, request: Request):
    target_url = normalize_image_url(url)
    etag = generate_etag(target_url)

    # 1. 检查客户端缓存（304）
    if_none_match = request.headers.get('if-none-match')
    if if_none_match == etag:
        return Response(
            status_code=304,
            headers={'ETag': etag}
        )

    # 2. 检查服务端内存缓存
    cached = get_cached_image(target_url)
    if cached:
        return Response(
            content=cached['content'],
            media_type=cached['content_type'],
            headers={
                'Cache-Control': 'public, max-age=31536000, immutable',
                'ETag': etag,
                'X-Cache': 'HIT',
                'Access-Control-Allow-Origin': '*',
            }
        )

    # 3. 从源站获取（动态 Referer + 最多 2 次网络重试）
    proxy_url = config_manager.get().PROXY
    proxies = {"http": proxy_url, "https": proxy_url} if proxy_url else None
    headers = {
        'User-Agent': DEFAULT_USER_AGENT,
    }
    referer = build_dynamic_referer(target_url)
    if referer:
        headers['Referer'] = referer

    last_error = None
    response = None
    for attempt in range(3):
        try:
            response = requests.get(target_url, proxies=proxies, headers=headers, timeout=10)
            if response.ok:
                break
            if response.status_code >= 500 and attempt < 2:
                continue
            break
        except requests.RequestException as exc:
            last_error = exc
            if attempt < 2:
                continue

    # 上游返回 403/401 且本次携带了 Referer 时，追加一次不带 Referer 的回退请求
    if response is not None and response.status_code in (401, 403) and 'Referer' in headers:
        fallback_headers = {k: v for k, v in headers.items() if k != 'Referer'}
        try:
            fallback_resp = requests.get(target_url, proxies=proxies, headers=fallback_headers, timeout=10)
            if fallback_resp.ok:
                response = fallback_resp
        except requests.RequestException as exc:
            last_error = exc

    if response is None:
        logger.error(f"下载图片失败（网络异常）：{last_error}")
        return Response(content=f"Error: {str(last_error)}", status_code=500)

    if response.ok:
        content_type = response.headers.get('content-type', 'image/jpeg')
        content = response.content

        # 仅在非 HTML 错误页时写入缓存
        if not _is_html_error_page(content_type, content):
            set_cached_image(target_url, content, content_type)

        expires = datetime.now(timezone.utc) + timedelta(days=365)

        return Response(
            content=content,
            media_type=content_type,
            headers={
                'Cache-Control': 'public, max-age=31536000, immutable',
                'ETag': etag,
                'Last-Modified': datetime.now(timezone.utc).strftime('%a, %d %b %Y %H:%M:%S GMT'),
                'Expires': expires.strftime('%a, %d %b %Y %H:%M:%S GMT'),
                'X-Cache': 'MISS',
                'Access-Control-Allow-Origin': '*',
            }
        )

    logger.error(f"下载图片失败：{response.status_code}")
    return Response(content="Image fetch failed", status_code=response.status_code)
