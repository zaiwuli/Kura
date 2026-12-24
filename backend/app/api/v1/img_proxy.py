import hashlib
import ipaddress
import socket
import threading
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from urllib.parse import urljoin, urlparse

import requests
from fastapi import APIRouter, Request
from fastapi.responses import Response

from app.core.config import config_manager
from app.utils.log import logger

router = APIRouter()

# 简单的内存缓存（生产环境建议用 Redis）
IMAGE_CACHE = {}
CACHE_TTL = 86400 * 7  # 7天
MAX_CACHE_ENTRIES = 1000
MAX_CACHE_TOTAL_BYTES = 128 * 1024 * 1024  # 128 MB
MAX_IMAGE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_REDIRECTS = 5
ALLOWED_SCHEMES = {"http", "https"}

_CACHE_LOCK = threading.Lock()
_CACHE_BYTES = 0


@lru_cache(maxsize=1000)
def generate_etag(url: str) -> str:
    """生成 ETag"""
    return f'"{hashlib.md5(url.encode()).hexdigest()}"'


def get_cached_image(url: str):
    """从缓存获取图片"""
    now = datetime.now(timezone.utc).timestamp()
    with _CACHE_LOCK:
        cache_data = IMAGE_CACHE.get(url)
        if cache_data is None:
            return None
        if now - cache_data['timestamp'] < CACHE_TTL:
            return cache_data
        # 顺手清理过期项
        global _CACHE_BYTES
        IMAGE_CACHE.pop(url, None)
        _CACHE_BYTES = max(0, _CACHE_BYTES - len(cache_data.get('content') or b''))
        return None


def set_cached_image(url: str, content: bytes, content_type: str):
    """缓存图片（线程安全，带条数和总字节上限）"""
    size = len(content)
    if size > MAX_IMAGE_BYTES or size > MAX_CACHE_TOTAL_BYTES:
        return
    global _CACHE_BYTES
    with _CACHE_LOCK:
        old = IMAGE_CACHE.pop(url, None)
        if old is not None:
            _CACHE_BYTES = max(0, _CACHE_BYTES - len(old.get('content') or b''))

        while IMAGE_CACHE and (
            len(IMAGE_CACHE) >= MAX_CACHE_ENTRIES
            or _CACHE_BYTES + size > MAX_CACHE_TOTAL_BYTES
        ):
            oldest_key = next(iter(IMAGE_CACHE))
            evicted = IMAGE_CACHE.pop(oldest_key)
            _CACHE_BYTES = max(0, _CACHE_BYTES - len(evicted.get('content') or b''))

        IMAGE_CACHE[url] = {
            'content': content,
            'content_type': content_type,
            'timestamp': datetime.now(timezone.utc).timestamp()
        }
        _CACHE_BYTES += size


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


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """判断 IP 是否属于回环、私网、链路本地、组播、保留或未指定地址。"""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
        or (isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in ipaddress.ip_network('100.64.0.0/10'))
    )


def validate_public_image_url(url: str) -> str:
    """校验图片代理 URL 协议与目标 IP，拦截 SSRF。"""
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise ValueError(f"不支持的 URL 协议: {scheme or 'empty'}")
    hostname = parsed.hostname
    if not hostname:
        raise ValueError("URL 缺少有效主机名")

    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise ValueError(f"域名解析失败: {hostname}") from exc

    if not addr_infos:
        raise ValueError(f"域名无可用解析结果: {hostname}")

    for info in addr_infos:
        ip_text = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(ip_text)
        except ValueError as exc:
            raise ValueError(f"解析到无效 IP 地址: {ip_text}") from exc
        if _is_forbidden_ip(ip_obj):
            raise ValueError(f"禁止访问内网或保留地址: {ip_text}")

    return url


def build_dynamic_referer(url: str) -> str:
    """根据目标图片 URL 动态生成 scheme://host/ 作为 Referer。"""
    parsed = urlparse(url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}/"
    return ""


def _is_image_content_type(content_type: str) -> bool:
    media_type = (content_type or "").split(";", 1)[0].strip().lower()
    return media_type.startswith("image/") and media_type != "image/svg+xml"


def _is_html_error_page(content_type: str, content: bytes) -> bool:
    """判断响应内容是否为 HTML 错误页，避免将错误页写入图片缓存。"""
    if 'text/html' in (content_type or '').lower():
        return True
    head = (content or b'')[:256].lstrip().lower()
    return head.startswith(b'<!doctype html') or head.startswith(b'<html')


def _read_streamed_image(response: requests.Response) -> tuple[bytes | None, str, int | None, str | None]:
    """流式校验 Content-Type 并读取响应体，超过上限立即中止。"""
    content_type = response.headers.get('content-type', '')
    if not _is_image_content_type(content_type):
        return None, content_type, 400, f"Invalid content type: {content_type or 'unknown'}"

    content_length = response.headers.get('content-length')
    if content_length is not None:
        try:
            if int(content_length) > MAX_IMAGE_BYTES:
                return None, content_type, 413, "Image too large"
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    for chunk in response.iter_content(chunk_size=65536):
        if not chunk:
            continue
        total += len(chunk)
        if total > MAX_IMAGE_BYTES:
            return None, content_type, 413, "Image too large"
        chunks.append(chunk)

    return b"".join(chunks), content_type, None, None


def _get_with_redirect_guard(url: str, *, proxies, headers: dict, timeout: int = 10) -> requests.Response:
    """禁用自动重定向并逐跳校验目标 URL，防止重定向绕过 SSRF 校验。"""
    current_url = url
    for _ in range(MAX_REDIRECTS + 1):
        validate_public_image_url(current_url)
        resp = requests.get(
            current_url,
            proxies=proxies,
            headers=headers,
            timeout=timeout,
            allow_redirects=False,
            stream=True,
        )
        if resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get('location')
            resp.close()
            if not location:
                raise requests.RequestException("重定向响应缺少 Location")
            current_url = normalize_image_url(urljoin(current_url, location))
            continue
        return resp
    raise requests.RequestException("重定向次数过多")


@router.get("/")
def image_proxy(url: str, request: Request):
    target_url = normalize_image_url(url)
    try:
        validate_public_image_url(target_url)
    except ValueError as exc:
        logger.warning(f"拦截不安全的图片代理请求 | url={target_url}, reason={exc}")
        return Response(content=str(exc), status_code=400)

    etag = generate_etag(target_url)

    # 1. 检查客户端缓存（304）
    if_none_match = request.headers.get('if-none-match')
    if if_none_match == etag:
        return Response(
            status_code=304,
            headers={'ETag': etag, 'X-Content-Type-Options': 'nosniff'}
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
                'X-Content-Type-Options': 'nosniff',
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
            response = _get_with_redirect_guard(target_url, proxies=proxies, headers=headers, timeout=10)
            if response.ok:
                break
            if response.status_code >= 500 and attempt < 2:
                response.close()
                response = None
                continue
            break
        except ValueError as exc:
            logger.warning(f"拦截不安全的重定向目标 | url={target_url}, reason={exc}")
            return Response(content=str(exc), status_code=400)
        except requests.RequestException as exc:
            last_error = exc
            if attempt < 2:
                continue

    # 上游返回 403/401 且本次携带了 Referer 时，追加一次不带 Referer 的回退请求
    if response is not None and response.status_code in (401, 403) and 'Referer' in headers:
        fallback_headers = {k: v for k, v in headers.items() if k != 'Referer'}
        try:
            fallback_resp = _get_with_redirect_guard(target_url, proxies=proxies, headers=fallback_headers, timeout=10)
            if fallback_resp.ok:
                response.close()
                response = fallback_resp
            else:
                fallback_resp.close()
        except ValueError as exc:
            response.close()
            logger.warning(f"拦截不安全的重定向目标 | url={target_url}, reason={exc}")
            return Response(content=str(exc), status_code=400)
        except requests.RequestException as exc:
            last_error = exc

    if response is None:
        logger.error(f"下载图片失败（网络异常）：{last_error}")
        return Response(content="Image fetch failed", status_code=500)

    try:
        if response.ok:
            content, content_type, err_status, err_msg = _read_streamed_image(response)
            if err_status is not None or content is None:
                logger.warning(f"拒绝缓存/返回非图片或超限响应 | url={target_url}, status={err_status}, reason={err_msg}")
                return Response(content=err_msg or "Invalid image", status_code=err_status or 400)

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
                    'X-Content-Type-Options': 'nosniff',
                    'Access-Control-Allow-Origin': '*',
                }
            )

        logger.error(f"下载图片失败：{response.status_code}")
        return Response(content="Image fetch failed", status_code=response.status_code)
    finally:
        response.close()
