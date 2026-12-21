import json
import os
import re
from pathlib import Path
import threading
import time
from datetime import datetime, timezone

import requests

from app.core.config import root_path
from app.utils.log import logger
from app.utils.proxy import build_requests_proxies

DOCKER_HUB_NAMESPACE = os.getenv('IMMORTAL_DOCKER_NAMESPACE', 'envyafish').strip() or 'envyafish'
DOCKER_HUB_REPOSITORY = os.getenv('IMMORTAL_DOCKER_REPOSITORY', 'immortal').strip() or 'immortal'
DOCKER_HUB_REPOSITORY_URL = f'https://hub.docker.com/r/{DOCKER_HUB_NAMESPACE}/{DOCKER_HUB_REPOSITORY}'
DOCKER_HUB_TAGS_API_URL = (
    f'https://hub.docker.com/v2/namespaces/{DOCKER_HUB_NAMESPACE}/repositories/{DOCKER_HUB_REPOSITORY}/tags?page_size=100'
)
PUBLIC_RELEASES_REPOSITORY_URL = os.getenv('IMMORTAL_PUBLIC_RELEASES_URL',
                                           'https://github.com/envyafish/Immortal').strip() or 'https://github.com/envyafish/Immortal'
PUBLIC_RELEASES_LATEST_JSON_URL = os.getenv(
    'IMMORTAL_PUBLIC_RELEASES_LATEST_JSON_URL',
    'https://raw.githubusercontent.com/envyafish/Immortal/master/latest.json',
).strip() or 'https://raw.githubusercontent.com/envyafish/Immortal/master/latest.json'
UPDATE_CHECK_CACHE_TTL_SECONDS = 300

_update_cache_lock = threading.Lock()
_update_cache_data = None
_update_cache_expires_at = 0.0


def get_current_version() -> str:
    version_file = Path(root_path) / 'app' / '.immortal_version'
    if version_file.exists():
        version = version_file.read_text(encoding='utf-8').strip()
        if version:
            return version

    version = os.getenv('IMMORTAL_VERSION', '1.0.0').strip()
    return version or '1.0.0'


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _normalize_version_tag(value: str | None) -> tuple[int, ...] | None:
    if not value:
        return None
    normalized = value.strip().lstrip('vV')
    if not re.fullmatch(r'\d+(?:\.\d+)*', normalized):
        return None
    return tuple(int(part) for part in normalized.split('.'))


def _fetch_tags() -> list[dict]:
    response = requests.get(
        DOCKER_HUB_TAGS_API_URL,
        timeout=15,
        proxies=build_requests_proxies(),
    )
    response.raise_for_status()
    payload = response.json()
    results = payload.get('results')
    if not isinstance(results, list):
        return []
    return [item for item in results if isinstance(item, dict)]


def _decode_json_response(response: requests.Response) -> dict | None:
    payload = json.loads(response.content.decode('utf-8-sig'))
    return payload if isinstance(payload, dict) else None


def _fetch_release_metadata() -> tuple[dict | None, str | None]:
    errors: list[str] = []
    for url in [PUBLIC_RELEASES_LATEST_JSON_URL]:
        try:
            response = requests.get(
                url,
                timeout=15,
                proxies=build_requests_proxies(),
            )
            response.raise_for_status()
            return _decode_json_response(response), url
        except requests.RequestException as exc:
            errors.append(f'{url} -> {exc}')
        except Exception as exc:
            errors.append(f'{url} -> {exc}')

    raise requests.RequestException(' | '.join(errors))


def _pick_latest_release_tag(tags: list[dict]) -> dict | None:
    version_candidates: list[tuple[tuple[int, ...], str, dict]] = []
    fallback_candidates: list[tuple[str, dict]] = []
    for item in tags:
        name = str(item.get('name') or '').strip()
        if not name or name == 'latest':
            continue
        pushed_at = str(item.get('tag_last_pushed') or item.get('last_updated') or '')
        parsed = _normalize_version_tag(name)
        if parsed is not None:
            version_candidates.append((parsed, pushed_at, item))
        fallback_candidates.append((pushed_at, item))

    if version_candidates:
        version_candidates.sort(key=lambda candidate: (candidate[0], candidate[1]), reverse=True)
        return version_candidates[0][2]

    if fallback_candidates:
        fallback_candidates.sort(key=lambda candidate: candidate[0], reverse=True)
        return fallback_candidates[0][1]

    return None


def _base_payload(error_message: str | None = None) -> dict:
    return {
        'current_version': get_current_version(),
        'latest_version': None,
        'latest_pushed_at': None,
        'checked_at': _now_iso(),
        'has_update': False,
        'comparable': False,
        'docker_hub_url': DOCKER_HUB_REPOSITORY_URL,
        'pull_command': None,
        'error': error_message,
        'release_notes_version': None,
        'release_notes': [],
        'release_notes_url': None,
        'release_metadata_url': None,
        'release_repository_url': PUBLIC_RELEASES_REPOSITORY_URL,
        'release_metadata_matches_latest': None,
    }


def _merge_release_metadata(payload: dict, release_metadata: dict | None, metadata_url: str | None):
    payload['release_metadata_url'] = metadata_url
    if not release_metadata:
        return

    notes = release_metadata.get('notes')
    payload['release_notes_version'] = str(release_metadata.get('version') or '').strip() or None
    payload['release_notes'] = [str(item).strip() for item in notes if str(item).strip()] if isinstance(notes,
                                                                                                        list) else []
    payload['release_notes_url'] = str(release_metadata.get('changelog_url') or '').strip() or None

    latest_version = payload.get('latest_version')
    release_notes_version = payload.get('release_notes_version')
    if latest_version and release_notes_version:
        payload['release_metadata_matches_latest'] = latest_version == release_notes_version


def _build_update_payload(error_message: str | None = None) -> dict:
    payload = _base_payload(error_message=error_message)

    release_metadata = None
    release_metadata_url = None
    release_metadata_error = None
    try:
        release_metadata, release_metadata_url = _fetch_release_metadata()
    except requests.RequestException as exc:
        logger.warning(f'公开更新元数据获取失败 | reason={exc}')
        release_metadata_error = '获取公开更新日志失败'
    except Exception as exc:
        logger.exception(f'公开更新元数据解析异常 | reason={exc}')
        release_metadata_error = '公开更新日志解析失败'

    _merge_release_metadata(payload, release_metadata, release_metadata_url)

    if error_message:
        if release_metadata_error and not payload['error']:
            payload['error'] = release_metadata_error
        return payload

    tags = _fetch_tags()
    latest_release = _pick_latest_release_tag(tags)
    if latest_release is None:
        payload['error'] = '未找到可用的镜像版本标签'
        if release_metadata_error and payload['release_notes']:
            payload['error'] = payload['error'] + '；' + release_metadata_error
        return payload

    latest_version = str(latest_release.get('name') or '').strip() or None
    latest_pushed_at = latest_release.get('tag_last_pushed') or latest_release.get('last_updated')
    payload['latest_version'] = latest_version
    payload['latest_pushed_at'] = latest_pushed_at
    if latest_version:
        payload['pull_command'] = f'docker pull {DOCKER_HUB_NAMESPACE}/{DOCKER_HUB_REPOSITORY}:{latest_version}'

    current_parsed = _normalize_version_tag(payload['current_version'])
    latest_parsed = _normalize_version_tag(latest_version)
    if current_parsed is not None and latest_parsed is not None:
        payload['comparable'] = True
        payload['has_update'] = current_parsed < latest_parsed

    if release_metadata_error and not payload['release_notes']:
        payload['error'] = release_metadata_error

    _merge_release_metadata(payload, release_metadata, release_metadata_url)
    return payload


def check_update(force_refresh: bool = False) -> dict:
    global _update_cache_data, _update_cache_expires_at

    now = time.time()
    with _update_cache_lock:
        if not force_refresh and _update_cache_data is not None and now < _update_cache_expires_at:
            cached_payload = dict(_update_cache_data)
            cached_payload['cached'] = True
            return cached_payload

    try:
        payload = _build_update_payload()
    except requests.RequestException as exc:
        logger.warning(f'Docker Hub 更新检查失败 | reason={exc}')
        payload = _build_update_payload(error_message='连接 Docker Hub 失败，请稍后重试')
    except Exception as exc:
        logger.exception(f'Docker Hub 更新检查异常 | reason={exc}')
        payload = _base_payload(error_message='更新检查异常，请查看服务端日志')

    payload['cached'] = False
    with _update_cache_lock:
        _update_cache_data = dict(payload)
        _update_cache_expires_at = time.time() + UPDATE_CHECK_CACHE_TTL_SECONDS
    return payload
