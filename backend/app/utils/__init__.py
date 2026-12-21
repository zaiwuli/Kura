import json
import re
import secrets
import string
from typing import Any
from urllib.parse import urlparse

from curl_cffi import requests
from curl_cffi.requests import exceptions

from app.utils.log import logger


def format_date(value):
    if hasattr(value, 'strftime'):
        return value.strftime('%Y-%m-%d')
    return ''


def format_datetime(value):
    if hasattr(value, 'strftime'):
        return value.strftime('%Y-%m-%d %H:%M:%S')
    return ''


def get_host_and_port(url):
    parsed_url = urlparse(url)
    host = parsed_url.hostname
    port = parsed_url.port

    # 如果端口号为空，则根据方案设置默认端口
    if port is None:
        if parsed_url.scheme == 'http':
            port = 80
        elif parsed_url.scheme == 'https':
            port = 443

    return host, port


def serialize_result(result: Any) -> str:
    """
    将 dict / list[dict] 安全序列化为字符串，用于数据库存储
    """

    try:
        return json.dumps(
            result,
            ensure_ascii=False,  # 支持中文
            default=str,  # datetime / Decimal 等兜底转字符串
        )
    except Exception as e:
        # 理论上不会发生，但作为最后保险
        return json.dumps(
            {"_serialize_error": str(e)},
            ensure_ascii=False
        )


def generate_secure_random_string(length: int) -> str:
    # 选择字符集（包括字母和数字）
    characters = string.ascii_letters + string.digits
    return ''.join(secrets.choice(characters) for _ in range(length))


def get_host_port(url):
    parsed_url = urlparse(url)
    return parsed_url.netloc


def extract_infohash(magnet: str) -> str | None:
    m = re.search(r'urn:btih:([a-fA-F0-9]{40}|[a-zA-Z0-9]{32})', magnet)
    if not m:
        return None
    return m.group(1).lower()


def safe_get(url, **kwargs):
    return safe_request(url, "GET", **kwargs)


def safe_post(url, **kwargs):
    return safe_request(url, "POST", **kwargs)


def safe_request(url, method='GET', **kwargs):
    try:
        if method.upper() == 'GET':
            response = requests.get(url, impersonate="chrome110", **kwargs)
        elif method.upper() == 'POST':
            response = requests.post(url, impersonate="chrome110", **kwargs)
        else:
            raise ValueError(f"Unsupported method: {method}")
        return response
    except exceptions.Timeout as e:
        logger.error(f"{url}请求超时: {e}")
    except exceptions.TooManyRedirects as e:
        logger.error(f"{url}重定向次数过多: {e}")
    except exceptions.HTTPError as e:
        logger.error(f"{url}HTTP 错误: {e}")
    except exceptions.ConnectionError as e:
        logger.error(f"{url}连接错误: {e}")
    except exceptions.URLRequired as e:
        logger.error(f"{url}URL格式错误: {e}")
    except exceptions.RequestException as e:
        logger.error(f"{url}请求异常: {e}")
    except Exception as e:
        logger.error(f"{url}发生未知错误: {e}")
    return None