"""Pure clipboard link parsing and raw-info torrent hashing, without network I/O."""

import base64
import binascii
import hashlib
import re
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

MAX_LINKS = 1000
_CANDIDATE = re.compile(
    r'ed2k://\|file\|[^\r\n]*?\|/|(?:magnet:|https?://|ftp://)[^\s<>"\'，。；、【】]+',
    re.IGNORECASE,
)
_UNRESERVED = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~')


def _percent_normalize(value: str) -> str:
    def replace(match):
        char = chr(int(match[1], 16))
        return char if char in _UNRESERVED else '%' + match[1].upper()
    return re.sub(r'%([0-9a-fA-F]{2})', replace, value)


def normalize_link(raw: str) -> dict:
    """Return a validated link and a stable deduplication key."""
    protocol = raw.split(':', 1)[0].lower()
    if protocol == 'magnet':
        pairs = parse_qsl(urlsplit(raw).query, keep_blank_values=True)
        hashes = []
        for name, value in pairs:
            if name.lower() != 'xt' or not value.lower().startswith('urn:btih:'):
                continue
            token = value[9:]
            if re.fullmatch(r'[0-9a-fA-F]{40}', token):
                hashes.append(token.lower())
            elif re.fullmatch(r'[a-zA-Z2-7]{32}', token):
                hashes.append(base64.b32decode(token.upper()).hex())
            else:
                raise ValueError('magnet 的 btih 必须是 40 位 hex 或 32 位 base32')
        if not hashes or len(set(hashes)) != 1:
            raise ValueError('magnet 缺少有效或唯一的 btih')
        digest = hashes[0]
        pairs = [(k, 'urn:btih:' + digest if k.lower() == 'xt' and v.lower().startswith('urn:btih:') else v)
                 for k, v in pairs]
        link = 'magnet:?' + urlencode(pairs, doseq=True, safe=':')
        key = 'btih:' + digest
    elif protocol == 'ed2k':
        parts = raw.split('|')
        if (len(parts) < 6 or parts[0].lower() != 'ed2k://' or parts[1].lower() != 'file'
                or parts[-1] != '/' or not re.fullmatch(r'[0-9]+', parts[3])
                or int(parts[3]) <= 0 or not re.fullmatch(r'[a-fA-F0-9]{32}', parts[4])):
            raise ValueError('ed2k 文件链接的大小或 MD4 无效')
        name = unquote(parts[2], errors='replace')
        if not name:
            raise ValueError('ed2k 文件名为空')
        size, digest = str(int(parts[3])), parts[4].lower()
        parts[0:5] = ['ed2k://', 'file', quote(name, safe=''), size, digest]
        link = '|'.join(parts)
        key = f'ed2k:{size}:{digest}'
    elif protocol in ('http', 'https', 'ftp'):
        url = urlsplit(raw)
        if url.username is not None or url.password is not None or '@' in url.netloc:
            raise ValueError('不支持包含用户名或密码的 URL')
        if not url.hostname or any(ord(c) < 33 for c in raw) or '\\' in raw:
            raise ValueError('URL 地址无效')
        host = url.hostname.encode('idna').decode('ascii').lower()
        if ':' in host:
            host = '[' + host + ']'
        port = url.port
        if port is not None and port != {'http': 80, 'https': 443, 'ftp': 21}[protocol]:
            host += f':{port}'
        path = _percent_normalize(quote(url.path or '/', safe="/%:@!$&'()*+,;=-._~"))
        query = _percent_normalize(url.query)
        link = urlunsplit((protocol, host, path, query, ''))
        key = link
    else:
        raise ValueError('不支持的链接协议')
    return {'link': link, 'protocol': protocol, 'key': key}


def _extract(text: str) -> list[dict]:
    items = []
    # Keep rejected candidates so the caller can explain partial failures.
    for match in _CANDIDATE.finditer(text):
        raw = match[0].rstrip('.,;!，。；！）】}')
        while raw.endswith(')') and raw.count(')') > raw.count('('):
            raw = raw[:-1]
        try:
            items.append(normalize_link(raw))
        except (ValueError, UnicodeError, binascii.Error) as exc:
            credentials = '@' in raw.split('://', 1)[-1].split('/', 1)[0]
            items.append({'link': '<含凭据 URL 已隐藏>' if credentials else raw,
                          'protocol': raw.split(':', 1)[0].lower(),
                          'key': 'invalid:' + raw, 'error': str(exc)})
    return items


def extract_links(text: str, limit: int = MAX_LINKS) -> dict:
    """Extract direct links, then try URL decoding and Base64 shortcut input.

    The limit applies to unique candidates including rejected links. Overflow is
    explicit so automation never silently loses part of a batch.
    """
    limit = max(0, min(limit, MAX_LINKS))
    items = _extract(text)
    if not any('error' not in item for item in items):
        decoded = unquote(text, errors='replace')
        fallback = _extract(decoded)
        if fallback:
            items = fallback
        if not any('error' not in item for item in items):
            compact = re.sub(r'\s+', '', text.lstrip('\ufeff'))
            try:
                raw = base64.b64decode(compact + '=' * (-len(compact) % 4), altchars=b'-_', validate=True)
                decoded = raw.decode('utf-8-sig')
                fallback = _extract(decoded)
                if not any('error' not in item for item in fallback):
                    fallback = _extract(unquote(decoded, errors='replace')) or fallback
                items = fallback or items
            except (ValueError, UnicodeError, binascii.Error):
                pass
    unique, seen, duplicated = [], set(), 0
    for item in items:
        if item['key'] in seen:
            duplicated += 1
            continue
        seen.add(item['key'])
        if len(unique) >= limit:
            raise ValueError(f'单次最多提交 {limit} 条链接')
        unique.append(item)
    return {'items': unique, 'duplicated': duplicated}


def torrent_to_magnet(data: bytes) -> str:
    """Hash the original info dictionary slice, preserving its exact encoding."""
    def string_at(pos):
        end = data.find(b':', pos)
        token = data[pos:end] if end >= 0 else b''
        if not token.isdigit() or len(token) > 10 or (len(token) > 1 and token.startswith(b'0')):
            raise ValueError('种子字符串长度无效')
        start = end + 1
        finish = start + int(token)
        if finish > len(data):
            raise ValueError('种子文件不完整')
        return data[start:finish], finish

    def skip(pos, depth=0):
        if depth > 64 or pos >= len(data):
            raise ValueError('种子嵌套过深或文件不完整')
        kind = data[pos:pos + 1]
        if kind == b'i':
            end = data.find(b'e', pos + 1)
            token = data[pos + 1:end] if end >= 0 else b''
            if not re.fullmatch(rb'0|-?[1-9][0-9]*', token):
                raise ValueError('种子整数无效')
            return end + 1
        if kind in (b'd', b'l'):
            pos += 1
            keys = set()
            while data[pos:pos + 1] != b'e':
                if kind == b'd':
                    key, pos = string_at(pos)
                    if key in keys:
                        raise ValueError('种子字典包含重复键')
                    keys.add(key)
                pos = skip(pos, depth + 1)
            return pos + 1
        return string_at(pos)[1]

    if not data.startswith(b'd'):
        raise ValueError('种子顶层必须是字典')
    pos, info, keys = 1, None, set()
    while data[pos:pos + 1] != b'e':
        key, pos = string_at(pos)
        if key in keys:
            raise ValueError('种子顶层包含重复键')
        keys.add(key)
        end = skip(pos)
        if key == b'info':
            if data[pos:pos + 1] != b'd':
                raise ValueError('种子 info 必须是字典')
            info = data[pos:end]
        pos = end
    if pos + 1 != len(data) or info is None:
        raise ValueError('种子缺少 info 或含多余数据')
    return 'magnet:?xt=urn:btih:' + hashlib.sha1(info).hexdigest()
