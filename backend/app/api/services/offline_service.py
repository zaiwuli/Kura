"""Offline import adapters for Shortcuts, clipboard text and external tools."""

import copy
import hashlib
import json
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future

from fastapi import HTTPException, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser

from app.api.services import article_service
from app.schemas.response import success
from app.utils.link_parser import MAX_LINKS, extract_links, torrent_to_magnet
from app.utils import logger

MAX_UPLOAD_BYTES = 4 * 1024 * 1024
IDEMPOTENCY_TTL = 600
IDEMPOTENCY_CAPACITY = 512
_cache_lock = threading.Lock()
_cache: OrderedDict = OrderedDict()
_LINK_FIELDS = ('text', 'url', 'link', 'magnet', 'urls', 'links')


async def _read_payload(request: Request) -> tuple[dict, list[str]]:
    # Bound streamed/chunked bodies too, before the multipart parser allocates files.
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_UPLOAD_BYTES + 64 * 1024:
            raise HTTPException(413, '单次上传总大小不能超过 4MB')
        chunks.append(chunk)
    request._body = b''.join(chunks)
    media = request.headers.get('content-type', '').split(';', 1)[0].strip().lower()
    if media == 'application/json':
        if size > MAX_UPLOAD_BYTES:
            raise HTTPException(413, '单次上传总大小不能超过 4MB')
        try:
            payload = json.loads(request._body)
        except (ValueError, UnicodeError) as exc:
            raise HTTPException(400, 'JSON 请求体无效') from exc
        if not isinstance(payload, dict):
            raise HTTPException(400, 'JSON 请求体必须为对象')
        return payload, []
    if media != 'multipart/form-data':
        raise HTTPException(415, '请使用 application/json 或 multipart/form-data')
    payload, torrents, total = {}, [], 0
    # Starlette 0.41 does not expose max_part_size through Request.form.
    # Use its existing parser instance so the limit works across supported versions.
    parser = MultiPartParser(request.headers, request.stream(), max_files=1000, max_fields=2048)
    parser.max_part_size = MAX_UPLOAD_BYTES
    try:
        form = await parser.parse()
    except MultiPartException as exc:
        raise HTTPException(400, 'multipart 表单无效或字段过多') from exc
    try:
        for name, value in form.multi_items():
            if isinstance(value, UploadFile):
                content = await value.read(MAX_UPLOAD_BYTES + 1)
                total += len(content)
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, '单次上传总大小不能超过 4MB')
                filename = (value.filename or '').lower()
                try:
                    if filename.endswith('.torrent'):
                        torrents.append(torrent_to_magnet(content))
                    elif filename.endswith('.txt'):
                        payload.setdefault('text', []).append(content.decode('utf-8-sig'))
                    else:
                        raise ValueError('仅支持 .txt 或 .torrent 文件')
                except (ValueError, UnicodeError) as exc:
                    raise HTTPException(400, str(exc)) from exc
            else:
                total += len(value.encode('utf-8'))
                if total > MAX_UPLOAD_BYTES:
                    raise HTTPException(413, '单次上传总大小不能超过 4MB')
                if name in _LINK_FIELDS:
                    payload.setdefault(name, []).append(value)
                elif name in ('save_path', 'downloader', 'auto_extract'):
                    if name in payload and payload[name] != value:
                        raise HTTPException(400, f'{name} 不能重复设置不同值')
                    payload[name] = value
    finally:
        await form.close()
    return payload, torrents


def _normalize_payload(payload: dict, torrents: list[str]) -> dict:
    texts = []
    for field in _LINK_FIELDS:
        value = payload.get(field)
        if value is None:
            continue
        values = value if isinstance(value, list) else [value]
        for item in values:
            if not isinstance(item, str):
                raise HTTPException(400, f'{field} 只能包含文本')
            if field in ('urls', 'links') and item.lstrip().startswith('['):
                try:
                    array = json.loads(item)
                except ValueError as exc:
                    raise HTTPException(400, f'{field} 数组无效') from exc
                if not isinstance(array, list) or any(not isinstance(v, str) for v in array):
                    raise HTTPException(400, f'{field} 必须为文本数组')
                texts.extend(array)
            else:
                texts.append(item)
    options = {}
    for field in ('save_path', 'downloader'):
        value = payload.get(field)
        if value is not None and not isinstance(value, str):
            raise HTTPException(400, f'{field} 必须为文本')
        options[field] = (value or '').strip() or 'auto'
    auto = payload.get('auto_extract')
    if isinstance(auto, str):
        auto = {'true': True, 'false': False, '1': True, '0': False}.get(auto.strip().lower(), 'invalid')
    if auto is not None and not isinstance(auto, bool):
        raise HTTPException(400, 'auto_extract 必须为 true 或 false')
    options['auto_extract'] = auto
    items, seen, duplicated = [], set(), 0
    try:
        # Decode each input separately so an ordinary form link cannot suppress
        # the Shortcuts fallback for a separately uploaded Base64 text file.
        for text in texts + torrents:
            parsed = extract_links(text)
            duplicated += parsed['duplicated']
            for item in parsed['items']:
                if item['key'] in seen:
                    duplicated += 1
                else:
                    seen.add(item['key'])
                    items.append(item)
                    if len(items) > MAX_LINKS:
                        raise ValueError(f'单次最多提交 {MAX_LINKS} 条链接')
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not items:
        raise HTTPException(400, '未解析到支持的链接，请检查剪贴板或上传文件')
    return {**options, 'items': items, 'duplicated': duplicated}


def _submit(normalized: dict) -> dict:
    items, submitted = [], 0
    options = {key: normalized[key] for key in ('save_path', 'downloader', 'auto_extract')}
    for parsed in normalized['items']:
        item = {key: parsed[key] for key in ('link', 'protocol')}
        if 'error' in parsed:
            item.update(status='failed', error=parsed['error'])
        else:
            try:
                result = article_service.download_link(
                    parsed['link'], options['downloader'], options['save_path'], options['auto_extract'],
                )
                if result['code'] == 0:
                    submitted += 1
                    item.update(status='submitted', error=None)
                    if isinstance(result.get('data'), dict):
                        item.update(result['data'])
                else:
                    item.update(status='failed', error=result.get('message') or '创建下载任务失败')
            except Exception:
                # A downloader failure must not abort the remaining batch or
                # expose its credentials in a Shortcuts popup.
                logger.exception('离线提交下载器处理失败')
                item.update(status='failed', error='下载器处理失败，请查看服务日志')
        items.append(item)
    failed = len(items) - submitted
    duplicated = normalized['duplicated']
    total = len(items) + duplicated
    data = {**options, 'total': total, 'submitted': submitted, 'duplicated': duplicated,
            'failed': failed, 'items': items}
    for field in options:
        resolved = {item[field] for item in items if item['status'] == 'submitted' and field in item}
        if len(resolved) == 1:
            data[field] = resolved.pop()
    return success(data, f'共解析 {total} 条，已提交 {submitted} 条，跳过重复 {duplicated} 条，失败 {failed} 条')


def import_offline_links(text: str) -> dict:
    """Import direct bot links through the existing parser and CD2 submit path."""
    return _submit(_normalize_payload({"text": text}, []))


def _submit_idempotent(normalized: dict, key: str | None, scope) -> dict:
    if key is None:
        return _submit(normalized)
    fingerprint = hashlib.sha256(json.dumps(normalized, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    cache_key = (scope, key)
    with _cache_lock:
        now = time.monotonic()
        for old_key, entry in list(_cache.items()):
            if entry['future'].done() and entry['expires'] <= now:
                del _cache[old_key]
        entry = _cache.get(cache_key)
        owner = entry is None
        if entry is not None:
            if entry['fingerprint'] != fingerprint:
                raise HTTPException(409, 'Idempotency-Key 已用于不同的请求内容')
            _cache.move_to_end(cache_key)
        else:
            if len(_cache) >= IDEMPOTENCY_CAPACITY:
                evict = next((k for k, v in _cache.items() if v['future'].done()), None)
                if evict is None:
                    raise HTTPException(503, '离线提交繁忙，请稍后重试')
                del _cache[evict]
            entry = {'fingerprint': fingerprint, 'future': Future(), 'expires': float('inf')}
            _cache[cache_key] = entry
    if owner:
        try:
            result = _submit(normalized)
        except Exception as exc:
            with _cache_lock:
                entry['expires'] = time.monotonic() + IDEMPOTENCY_TTL
                entry['future'].set_exception(exc)
            raise
        with _cache_lock:
            entry['expires'] = time.monotonic() + IDEMPOTENCY_TTL
            entry['future'].set_result(result)
    return copy.deepcopy(entry['future'].result())


async def import_request(request: Request, user) -> dict:
    key = request.headers.get('idempotency-key')
    if key is not None:
        try:
            # ASGI exposes header bytes through a Latin-1 view. Recover UTF-8
            # before enforcing the documented byte length and matching keys.
            key = key.encode('latin-1').decode('utf-8')
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    if key is not None and len(key.encode('utf-8')) > 256:
        raise HTTPException(400, 'Idempotency-Key 的 UTF-8 长度不能超过 256 字节')
    payload, torrents = await _read_payload(request)
    normalized = _normalize_payload(payload, torrents)
    scope = str(getattr(user, 'id', None) or getattr(user, 'username', ''))
    return await run_in_threadpool(_submit_idempotent, normalized, key, scope)
