from __future__ import annotations

from urllib.parse import urlparse

from app.core.config import config_manager

try:
    import aiohttp
except ImportError:  # pragma: no cover - runtime dependency
    aiohttp = None

try:
    import socks  # noqa: F401
except ImportError:  # pragma: no cover - runtime dependency
    socks = None


SOCKS_PROXY_SCHEMES = {'socks4', 'socks4a', 'socks5', 'socks5h'}
HTTP_PROXY_SCHEMES = {'http', 'https'}


def get_proxy_url() -> str | None:
    proxy = str(config_manager.get().PROXY or '').strip()
    return proxy or None


def get_proxy_scheme(proxy: str | None = None) -> str | None:
    proxy_url = proxy or get_proxy_url()
    if not proxy_url:
        return None
    parsed = urlparse(proxy_url)
    return (parsed.scheme or '').lower() or None


def is_socks_proxy(proxy: str | None = None) -> bool:
    return (get_proxy_scheme(proxy) or '') in SOCKS_PROXY_SCHEMES


def is_http_proxy(proxy: str | None = None) -> bool:
    return (get_proxy_scheme(proxy) or '') in HTTP_PROXY_SCHEMES


def build_requests_proxies(proxy: str | None = None) -> dict[str, str] | None:
    proxy_url = proxy or get_proxy_url()
    if not proxy_url:
        return None
    if is_socks_proxy(proxy_url) and socks is None:
        raise RuntimeError('当前配置了 SOCKS 代理，但运行环境缺少 PySocks 依赖')
    return {'http': proxy_url, 'https': proxy_url}


def build_telebot_proxy(proxy: str | None = None) -> dict[str, str] | None:
    return build_requests_proxies(proxy)


def build_aiohttp_proxy_auth(proxy: str | None = None):
    proxy_url = proxy or get_proxy_url()
    if not proxy_url or aiohttp is None or not is_http_proxy(proxy_url):
        return None
    parsed = urlparse(proxy_url)
    if parsed.username and parsed.password:
        return aiohttp.BasicAuth(parsed.username, parsed.password)
    return None
