"""基于 HTTP Range 的远端 ZIP 零整包预探测引擎。

设计要点（对齐 `Loom/internal/extract/zip_range.go`）：
- 复用已安装的 `requests`，不引入 `httpx`
- 首次请求发送 `Range: bytes=0-0` 校验 `206 Partial Content` 与 `Content-Range` 总字节数
- 实现 `RangeSeekableReader`（`seek` / `read` / `tell`），直供标准库 `zipfile.ZipFile`
- 累计网络读取硬熔断上限 `MAX_RANGE_READ_BYTES = 16 MiB`
- 输出结构化 `ZipProbeResult`（最多返回 500 项文件清单）
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any, Optional

import requests

MAX_RANGE_READ_BYTES = 16 * 1024 * 1024  # 16 MiB 硬熔断
MAX_ZIP_ENTRIES = 500
DEFAULT_RANGE_TIMEOUT = 20

_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)


class RangeReadLimitError(RuntimeError):
    """HTTP Range 累计读取字节数超过硬熔断上限。"""


@dataclass(frozen=True)
class ZipEntryInfo:
    """ZIP 包内单个文件/目录条目摘要。"""

    name: str
    size: int = 0
    compressed_size: int = 0
    is_dir: bool = False
    encrypted: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "size": int(self.size),
            "compressed_size": int(self.compressed_size),
            "is_dir": bool(self.is_dir),
            "encrypted": bool(self.encrypted),
        }


@dataclass(frozen=True)
class ZipProbeResult:
    """远端 ZIP 预探测结构化结果。"""

    supported: bool
    total_size: int = 0
    entry_count: int = 0
    entries: tuple[ZipEntryInfo, ...] = field(default_factory=tuple)
    is_encrypted: bool = False
    non_utf8: bool = False
    total_uncompressed_bytes: int = 0
    bytes_read: int = 0
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "supported": bool(self.supported),
            "total_size": int(self.total_size),
            "entry_count": int(self.entry_count),
            "entries": [entry.to_dict() for entry in self.entries],
            "is_encrypted": bool(self.is_encrypted),
            "non_utf8": bool(self.non_utf8),
            "total_uncompressed_bytes": int(self.total_uncompressed_bytes),
            "bytes_read": int(self.bytes_read),
            "reason": self.reason,
        }


def parse_content_range_total(header_value: str) -> Optional[int]:
    """从 `Content-Range: bytes 0-0/12345` 中解析总字节数。"""
    text = str(header_value or "").strip()
    if not text:
        return None
    match = _CONTENT_RANGE_RE.match(text)
    if not match:
        return None
    total_str = match.group(3)
    if total_str == "*":
        return None
    try:
        total = int(total_str)
    except ValueError:
        return None
    return total if total >= 0 else None


def _entry_has_non_utf8_name(info: zipfile.ZipInfo) -> bool:
    """判断 ZIP 条目文件名是否未置 UTF-8 标志位（bit 11）且含非 ASCII 字节。"""
    if info.flag_bits & 0x800:
        return False
    # Python zipfile 对未置 0x800 的文件名默认按 cp437 解码
    try:
        raw_bytes = info.filename.encode("cp437")
    except UnicodeEncodeError:
        return True
    return any(b >= 0x80 for b in raw_bytes)


class RangeSeekableReader(io.RawIOBase):
    """基于 HTTP Range 的可随机定位只读流，供 `zipfile.ZipFile` 直接读取远端目录。"""

    def __init__(
        self,
        url: str,
        total_size: int,
        *,
        session: Optional[requests.Session] = None,
        headers: Optional[dict[str, str]] = None,
        max_read_bytes: int = MAX_RANGE_READ_BYTES,
        timeout: int = DEFAULT_RANGE_TIMEOUT,
    ) -> None:
        super().__init__()
        self.url = url
        self.total_size = max(0, int(total_size))
        self._session = session or requests.Session()
        self._owns_session = session is None
        self._headers = dict(headers or {})
        self.max_read_bytes = max(1, int(max_read_bytes))
        self.timeout = timeout
        self._pos = 0
        self.bytes_read = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            target = offset
        elif whence == io.SEEK_CUR:
            target = self._pos + offset
        elif whence == io.SEEK_END:
            target = self.total_size + offset
        else:
            raise ValueError(f"不支持的 seek 模式: {whence}")
        if target < 0:
            raise ValueError(f"非法 seek 偏移量: {target}")
        self._pos = min(target, self.total_size)
        return self._pos

    def read(self, size: int = -1) -> bytes:
        if self._pos >= self.total_size:
            return b""
        if size is None or size < 0:
            to_read = self.total_size - self._pos
        else:
            if size == 0:
                return b""
            to_read = min(int(size), self.total_size - self._pos)

        # 读取前先按请求大小预检查硬熔断上限
        if self.bytes_read + to_read > self.max_read_bytes:
            raise RangeReadLimitError(
                f"HTTP Range 预探测读取超过硬熔断上限 {self.max_read_bytes} 字节"
            )

        start = self._pos
        end = start + to_read - 1
        req_headers = dict(self._headers)
        req_headers["Range"] = f"bytes={start}-{end}"

        resp = self._session.get(
            self.url,
            headers=req_headers,
            timeout=self.timeout,
            stream=True,
        )
        try:
            if resp.status_code != 206:
                raise IOError(f"远端服务器不支持 Range 206 响应（状态码={resp.status_code}）")

            chunks: list[bytes] = []
            received = 0
            for chunk in resp.iter_content(chunk_size=64 * 1024):
                if not chunk:
                    continue
                received += len(chunk)
                self.bytes_read += len(chunk)
                if self.bytes_read > self.max_read_bytes:
                    raise RangeReadLimitError(
                        f"HTTP Range 预探测累计读取超过硬熔断上限 {self.max_read_bytes} 字节"
                    )
                chunks.append(chunk)
                if received >= to_read:
                    break

            data = b"".join(chunks)[:to_read]
            self._pos += len(data)
            return data
        finally:
            resp.close()

    def close(self) -> None:
        if self._owns_session:
            try:
                self._session.close()
            except Exception:
                pass
        super().close()


def probe_remote_zip(
    url: str,
    *,
    session: Optional[requests.Session] = None,
    headers: Optional[dict[str, str]] = None,
    max_read_bytes: int = MAX_RANGE_READ_BYTES,
    max_entries: int = MAX_ZIP_ENTRIES,
    timeout: int = DEFAULT_RANGE_TIMEOUT,
) -> ZipProbeResult:
    """对远端 ZIP 链接执行 HTTP Range 预探测（零整包下载）。"""
    target_url = str(url or "").strip()
    if not target_url:
        return ZipProbeResult(supported=False, reason="缺少有效的下载直链")

    owns_session = session is None
    sess = session or requests.Session()
    req_headers = dict(headers or {})
    req_headers["Range"] = "bytes=0-0"

    bytes_read = 0
    total_size = 0
    try:
        resp = sess.get(target_url, headers=req_headers, timeout=timeout, stream=True)
        try:
            if resp.status_code != 206:
                return ZipProbeResult(
                    supported=False,
                    bytes_read=bytes_read,
                    reason=f"远端不支持 HTTP Range 206（状态码={resp.status_code}）",
                )
            total_parsed = parse_content_range_total(resp.headers.get("Content-Range", ""))
            if total_parsed is None or total_parsed <= 0:
                return ZipProbeResult(
                    supported=False,
                    bytes_read=bytes_read,
                    reason="响应头缺少有效的 Content-Range 总字节数",
                )
            total_size = total_parsed
            first_byte = resp.content[:1] if hasattr(resp, "content") else b""
            bytes_read += len(first_byte)
        finally:
            resp.close()

        remaining_budget = max(1, int(max_read_bytes) - bytes_read)
        reader = RangeSeekableReader(
            target_url,
            total_size,
            session=sess,
            headers=headers,
            max_read_bytes=remaining_budget,
            timeout=timeout,
        )
        try:
            with zipfile.ZipFile(reader, mode="r") as zf:
                infos = zf.infolist()
                entries: list[ZipEntryInfo] = []
                is_encrypted = False
                non_utf8 = False
                total_uncompressed = 0

                for idx, info in enumerate(infos):
                    encrypted = bool(info.flag_bits & 0x1)
                    if encrypted:
                        is_encrypted = True
                    if _entry_has_non_utf8_name(info):
                        non_utf8 = True
                    total_uncompressed += max(0, int(info.file_size or 0))
                    if idx < max_entries:
                        entries.append(
                            ZipEntryInfo(
                                name=info.filename,
                                size=int(info.file_size or 0),
                                compressed_size=int(info.compress_size or 0),
                                is_dir=bool(info.is_dir()),
                                encrypted=encrypted,
                            )
                        )

                total_read = bytes_read + reader.bytes_read
                return ZipProbeResult(
                    supported=True,
                    total_size=total_size,
                    entry_count=len(infos),
                    entries=tuple(entries),
                    is_encrypted=is_encrypted,
                    non_utf8=non_utf8,
                    total_uncompressed_bytes=total_uncompressed,
                    bytes_read=total_read,
                    reason="",
                )
        finally:
            bytes_read += reader.bytes_read
            reader.close()
    except RangeReadLimitError as exc:
        return ZipProbeResult(
            supported=False,
            total_size=total_size,
            bytes_read=bytes_read,
            reason=str(exc),
        )
    except (zipfile.BadZipFile, OSError, requests.RequestException) as exc:
        return ZipProbeResult(
            supported=False,
            total_size=total_size,
            bytes_read=bytes_read,
            reason=f"ZIP Range 预探测失败：{exc}",
        )
    finally:
        if owns_session:
            try:
                sess.close()
            except Exception:
                pass
