"""115 云解压融合 Phase 2 单元测试（Range 预探测 / 智能路由 / 本地 7zzs 安全解压 / 人工放行）。"""

from __future__ import annotations

import io
import json
import os
import re
import struct
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

try:
    import p115_sqlite_compat  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - tests.* 导入方式
    from tests import p115_sqlite_compat  # noqa: F401

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.services import p115_extract_service
from app.core.database import Base
from app.models.config import Config
from app.models.p115_extract_task import P115ExtractTask
from app.models.p115_operation_journal import P115OperationJournal
from app.modules.p115_extract.domain.state import ExtractTaskStatus
from app.modules.p115_extract.engine.extract_worker import (
    _build_extract_command,
    _build_list_command,
    map_long_name,
    parse_method_dict_mb,
    run_local_extract,
    validate_archive_paths,
)
from app.modules.p115_extract.engine.router import (
    ROUTE_CLOUD,
    ROUTE_LOCAL_7ZZ,
    decide_route,
)
from app.modules.p115_extract.engine.zip_range import (
    MAX_RANGE_READ_BYTES,
    RangeReadLimitError,
    RangeSeekableReader,
    ZipProbeResult,
    parse_content_range_total,
    probe_remote_zip,
)
from app.modules.p115_extract.services.fallback_service import (
    SETTINGS_CONFIG_KEY,
    P115FallbackService,
)


def _build_zip_bytes(entries: list[tuple[str, bytes]], *, encrypted: bool = False, utf8_flag: bool = True) -> bytes:
    """构造真实 ZIP 字节流，支持模拟加密标志位 (0x1) 与非 UTF-8 文件名 (0x800 == 0)。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        for name, data in entries:
            info = zipfile.ZipInfo(name)
            zf.writestr(info, data)
    raw = bytearray(buf.getvalue())

    # 精确改写本地文件头与中央目录的 general purpose bit flag
    pos = 0
    while pos < len(raw) - 30:
        sig = raw[pos : pos + 4]
        if sig == b"PK\x03\x04":
            flags = struct.unpack_from("<H", raw, pos + 6)[0]
            if encrypted:
                flags |= 0x1
            if not utf8_flag:
                flags &= ~0x800
            struct.pack_into("<H", raw, pos + 6, flags)
            pos += 30
        elif sig == b"PK\x01\x02":
            flags = struct.unpack_from("<H", raw, pos + 8)[0]
            if encrypted:
                flags |= 0x1
            if not utf8_flag:
                flags &= ~0x800
            struct.pack_into("<H", raw, pos + 8, flags)
            pos += 46
        else:
            pos += 1
    return bytes(raw)


def _build_non_utf8_zip_bytes(raw_name_bytes: bytes, content: bytes = b"hello") -> bytes:
    """构造真实未置 0x800 且含非 ASCII 字节（如 GBK 中文）的 ZIP 字节流。"""
    import zlib

    crc = zlib.crc32(content) & 0xFFFFFFFF
    size = len(content)
    flags = 0  # 未置 UTF-8 flag (0x800)
    local_header = struct.pack(
        "<4sHHHHHIIIHH",
        b"PK\x03\x04",
        20,
        flags,
        0,
        0,
        0,
        crc,
        size,
        size,
        len(raw_name_bytes),
        0,
    )
    local_part = local_header + raw_name_bytes + content
    cd_offset = len(local_part)
    cd_header = struct.pack(
        "<4sHHHHHHIIIHHHHHII",
        b"PK\x01\x02",
        20,
        20,
        flags,
        0,
        0,
        0,
        crc,
        size,
        size,
        len(raw_name_bytes),
        0,
        0,
        0,
        0,
        0,
        0,
    )
    cd_part = cd_header + raw_name_bytes
    eocd = struct.pack(
        "<4sHHHHIIH",
        b"PK\x05\x06",
        0,
        0,
        1,
        1,
        len(cd_part),
        cd_offset,
        0,
    )
    return local_part + cd_part + eocd


class _FakeRangeResponse:
    def __init__(self, status_code: int, body: bytes, headers: dict[str, str]) -> None:
        self.status_code = status_code
        self._body = body
        self.headers = headers

    @property
    def content(self) -> bytes:
        return self._body

    def iter_content(self, chunk_size: int = 65536):
        for i in range(0, len(self._body), chunk_size):
            yield self._body[i : i + chunk_size]

    def close(self) -> None:
        pass


class _FakeRangeSession:
    def __init__(self, payload: bytes, *, support_range: bool = True) -> None:
        self.payload = payload
        self.support_range = support_range
        self.requests: list[str] = []

    def get(self, url: str, headers=None, timeout=None, stream=True):
        range_hdr = (headers or {}).get("Range", "")
        self.requests.append(range_hdr)
        if not self.support_range:
            return _FakeRangeResponse(200, self.payload[:16], {})
        m = re.match(r"bytes=(\d+)-(\d+)", range_hdr)
        if not m:
            return _FakeRangeResponse(416, b"", {})
        start = int(m.group(1))
        end = min(int(m.group(2)), len(self.payload) - 1)
        chunk = self.payload[start : end + 1]
        return _FakeRangeResponse(
            206,
            chunk,
            {"Content-Range": f"bytes {start}-{end}/{len(self.payload)}"},
        )

    def close(self) -> None:
        pass


class _FakeGateway:
    def __init__(self, client=None) -> None:
        self.client = client

    def execute(self, priority, fn):
        return fn(self.client)


class _FakeClient:
    def __init__(self) -> None:
        self.moved: list[tuple[list[str], str]] = []
        self.uploaded: list[tuple[str, str, str]] = []

    def get_download_url(self, pickcode: str) -> str:
        return f"https://example.test/dl/{pickcode}"

    def move_files(self, fids, target_cid):
        self.moved.append((list(fids), str(target_cid)))
        return len(fids)

    def ensure_folder_path(self, base_cid, segments):
        return f"{base_cid}-{'-'.join(segments)}"

    def upload_file(self, local_path, target_cid, file_name=""):
        self.uploaded.append((local_path, target_cid, file_name))
        return {"state": True}


class TestZipRangeProbe(unittest.TestCase):
    def test_parse_content_range_total(self) -> None:
        self.assertEqual(parse_content_range_total("bytes 0-0/1024"), 1024)
        self.assertIsNone(parse_content_range_total("bytes 0-0/*"))
        self.assertIsNone(parse_content_range_total("invalid"))

    def test_probe_unencrypted_zip(self) -> None:
        payload = _build_zip_bytes([("docs/readme.txt", b"hello world"), ("img/a.png", b"\x89PNG")])
        sess = _FakeRangeSession(payload)
        res = probe_remote_zip("https://example.test/a.zip", session=sess)
        self.assertTrue(res.supported)
        self.assertEqual(res.total_size, len(payload))
        self.assertEqual(res.entry_count, 2)
        self.assertFalse(res.is_encrypted)
        self.assertFalse(res.non_utf8)
        self.assertEqual(sess.requests[0], "bytes=0-0")
        self.assertGreater(res.bytes_read, 0)

    def test_probe_encrypted_zip(self) -> None:
        payload = _build_zip_bytes([("secret.txt", b"ciphertext")], encrypted=True)
        sess = _FakeRangeSession(payload)
        res = probe_remote_zip("https://example.test/sec.zip", session=sess)
        self.assertTrue(res.supported)
        self.assertTrue(res.is_encrypted)
        self.assertTrue(res.entries[0].encrypted)

    def test_probe_non_utf8_zip(self) -> None:
        gbk_name = "测试文件.txt".encode("gbk")
        payload = _build_non_utf8_zip_bytes(gbk_name, b"data")
        sess = _FakeRangeSession(payload)
        res = probe_remote_zip("https://example.test/gbk.zip", session=sess)
        self.assertTrue(res.supported)
        self.assertTrue(res.non_utf8)

    def test_probe_non_206_graceful_fallback(self) -> None:
        payload = _build_zip_bytes([("a.txt", b"1")])
        sess = _FakeRangeSession(payload, support_range=False)
        res = probe_remote_zip("https://example.test/norange.zip", session=sess)
        self.assertFalse(res.supported)
        self.assertIn("206", res.reason)

    def test_range_read_16mib_circuit_breaker(self) -> None:
        # 模拟超过 16 MiB 的读取直接触发硬熔断
        reader = RangeSeekableReader(
            "https://example.test/huge.zip",
            total_size=MAX_RANGE_READ_BYTES * 2,
            session=_FakeRangeSession(b"0" * 1024),
            max_read_bytes=MAX_RANGE_READ_BYTES,
        )
        with self.assertRaises(RangeReadLimitError):
            reader.read(MAX_RANGE_READ_BYTES + 1)
        reader.close()


class TestSmartRouter(unittest.TestCase):
    def test_multipart_routes_local(self) -> None:
        decision = decide_route("movie.part1.rar", is_multipart=True, password_count=0)
        self.assertEqual(decision.route, ROUTE_LOCAL_7ZZ)

    def test_oversized_routes_local(self) -> None:
        size_21_gib = 21 * 1024 * 1024 * 1024
        decision = decide_route("big.zip", size_bytes=size_21_gib, max_cloud_size_gb=20)
        self.assertEqual(decision.route, ROUTE_LOCAL_7ZZ)

    def test_unencrypted_zip_prioritizes_cloud_even_with_10_passwords(self) -> None:
        probe = ZipProbeResult(supported=True, total_size=1024, entry_count=2, is_encrypted=False, non_utf8=False)
        decision = decide_route(
            "safe.zip",
            size_bytes=1024,
            password_count=10,
            cloud_password_limit=3,
            probe=probe,
        )
        self.assertEqual(decision.route, ROUTE_CLOUD)

    def test_non_utf8_routes_local(self) -> None:
        probe = ZipProbeResult(supported=True, total_size=1024, entry_count=1, is_encrypted=False, non_utf8=True)
        decision = decide_route("gbk.zip", size_bytes=1024, password_count=0, probe=probe)
        self.assertEqual(decision.route, ROUTE_LOCAL_7ZZ)

    def test_encrypted_with_too_many_passwords_routes_local(self) -> None:
        probe = ZipProbeResult(supported=True, total_size=1024, entry_count=1, is_encrypted=True, non_utf8=False)
        decision = decide_route(
            "enc.zip",
            size_bytes=1024,
            password_count=4,
            cloud_password_limit=3,
            probe=probe,
        )
        self.assertEqual(decision.route, ROUTE_LOCAL_7ZZ)


class TestExtractWorkerSecurity(unittest.TestCase):
    def test_parse_method_dict_mb(self) -> None:
        self.assertEqual(parse_method_dict_mb("Method = LZMA2:24"), 16.0)
        self.assertEqual(parse_method_dict_mb("Method = LZMA2:28"), 256.0)
        self.assertEqual(parse_method_dict_mb("Method = 7zAES:19 LZMA2:29"), 512.0)
        self.assertEqual(parse_method_dict_mb("Method = LZMA2:512m"), 512.0)

    def test_validate_archive_paths_blocks_traversal_and_symlink(self) -> None:
        slt = "\n".join(
            [
                "Path = ../evil.txt",
                "Path = /etc/passwd",
                "Symbolic Link = ../../escape",
                "Path = safe/ok.txt",
            ]
        )
        violations = validate_archive_paths(slt)
        self.assertEqual(len(violations), 3)

    def test_map_long_name_truncates_and_preserves_ext(self) -> None:
        long_stem = "中" * 100  # 300 UTF-8 bytes
        long_name = f"{long_stem}.mkv"
        mapped, changed = map_long_name(long_name, max_bytes=240)
        self.assertTrue(changed)
        self.assertTrue(mapped.endswith(".mkv"))
        self.assertIn("~", mapped)
        self.assertLessEqual(len(mapped.encode("utf-8")), 240)

        short_name, changed_short = map_long_name("normal.mkv", max_bytes=240)
        self.assertFalse(changed_short)
        self.assertEqual(short_name, "normal.mkv")

    def test_command_never_contains_plaintext_password(self) -> None:
        secret = "SuperSecretPwd#999"
        extract_cmd = _build_extract_command("7zzs", Path("a.7z"), Path("out"), has_password=True)
        list_cmd = _build_list_command("7zzs", Path("a.7z"), has_password=True)
        self.assertNotIn(secret, " ".join(extract_cmd))
        self.assertNotIn(secret, " ".join(list_cmd))
        self.assertIn("-mmt=1", extract_cmd)
        self.assertIn("-spd", extract_cmd)
        self.assertIn("-snl", extract_cmd)
        self.assertIn("-sccUTF-8", extract_cmd)

    def test_run_local_extract_blocks_oversized_dict_and_passes_password_stdin(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            archive = Path(tmpdir) / "sample.7z"
            archive.write_bytes(b"fake")
            out_dir = Path(tmpdir) / "out"

            fake_list_proc = mock.MagicMock(
                returncode=0,
                stdout="Method = LZMA2:29\nPath = ok.txt\n",
                stderr="",
            )
            with mock.patch("subprocess.run", return_value=fake_list_proc) as run_mock:
                res = run_local_extract(
                    archive,
                    out_dir,
                    password="MySecretPassword",
                    bin_path="7zzs",
                    max_dict_mb=256,
                )
            self.assertFalse(res.ok)
            self.assertEqual(res.max_dict_mb, 512.0)
            self.assertIn("超过安全上限", res.error_message)
            # 确认密码通过 stdin 传入，而非出现在命令行参数中
            args_called = run_mock.call_args.args[0]
            self.assertNotIn("MySecretPassword", " ".join(args_called))
            self.assertEqual(run_mock.call_args.kwargs["input"], "MySecretPassword\n")

    def test_run_local_extract_staging_bomb_abort(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            archive = Path(tmpdir) / "bomb.7z"
            archive.write_bytes(b"fake")
            out_dir = Path(tmpdir) / "out"
            out_dir.mkdir(parents=True, exist_ok=True)
            # 预先写入超过上限的文件模拟解压炸弹
            (out_dir / "big.bin").write_bytes(b"x" * 2048)

            fake_list_proc = mock.MagicMock(
                returncode=0,
                stdout="Method = LZMA2:20\nPath = big.bin\n",
                stderr="",
            )
            fake_popen = mock.MagicMock()
            fake_popen.returncode = -15

            def _slow_communicate(input=None, timeout=None):
                import time

                time.sleep(0.25)
                return ("", "")

            fake_popen.communicate.side_effect = _slow_communicate

            with mock.patch("subprocess.run", return_value=fake_list_proc), mock.patch(
                "subprocess.Popen", return_value=fake_popen
            ):
                res = run_local_extract(
                    archive,
                    out_dir,
                    bin_path="7zzs",
                    max_staging_bytes=1024,
                    monitor_interval=0.05,
                )
            self.assertFalse(res.ok)
            self.assertIn("熔断中止", res.error_message)
            fake_popen.terminate.assert_called_once()
            self.assertFalse(out_dir.exists())


class TestFallbackAndApiFlow(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine("sqlite:///:memory:", future=True)
        Base.metadata.create_all(
            self.engine,
            tables=[
                Config.__table__,
                P115ExtractTask.__table__,
                P115OperationJournal.__table__,
            ],
        )
        self.SessionLocal = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.client = _FakeClient()
        self.gateway = _FakeGateway(self.client)

        @contextmanager
        def _session_scope():
            session = self.SessionLocal()
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()

        self.session_scope = _session_scope
        self.fallback = P115FallbackService(
            gateway=self.gateway,
            session_provider=self.session_scope,
        )

    def _create_task(self, status: str = ExtractTaskStatus.CLOUD_RUNNING.value) -> int:
        with self.session_scope() as session:
            task = P115ExtractTask(
                identity="id-phase2-1",
                file_name="demo.zip",
                fid="fid-1",
                cid="cid-1",
                pickcode="pc-1",
                size_bytes=1024,
                status=status,
                output_cid="out-0",
                output_path="/2026-12-21/demo/",
            )
            session.add(task)
            session.flush()
            return task.id

    def test_confirm_local_policy_and_approval_flow(self) -> None:
        tid = self._create_task()
        with mock.patch("app.modules.p115_extract.services.fallback_service._notify") as notify_mock:
            res = self.fallback.handle_cloud_failure(tid, "云解压不支持此分卷")
        self.assertEqual(res["status"], ExtractTaskStatus.AWAITING_CONFIRM.value)
        notify_mock.assert_called_once()

        approve_res = self.fallback.confirm_local(tid)
        self.assertTrue(approve_res["ok"])
        self.assertEqual(approve_res["status"], ExtractTaskStatus.LOCAL_QUEUED.value)
        self.assertEqual(approve_res["route_decision"], ROUTE_LOCAL_7ZZ)

    def test_move_failed_policy_moves_file(self) -> None:
        with self.session_scope() as session:
            session.add(Config(key=SETTINGS_CONFIG_KEY, content=json.dumps({"failure_policy": "move_failed"})))
            session.add(
                Config(
                    key="Storage.p115",
                    content=json.dumps({"default_failed_dir": {"cid": "fail-99", "name": "failed", "path": "/failed"}}),
                )
            )
        tid = self._create_task()
        with mock.patch("app.modules.p115_extract.services.fallback_service._notify"):
            res = self.fallback.handle_cloud_failure(tid, "致命错误")
        self.assertEqual(res["status"], ExtractTaskStatus.FAILED.value)
        self.assertTrue(res["moved"])
        self.assertEqual(self.client.moved, [(["fid-1"], "fail-99")])

    def test_peek_archive_api_service(self) -> None:
        tid = self._create_task(status=ExtractTaskStatus.DISCOVERED.value)
        fake_probe = ZipProbeResult(
            supported=True,
            total_size=2048,
            entry_count=1,
            is_encrypted=False,
            non_utf8=False,
            bytes_read=128,
        )
        with self.session_scope() as session, mock.patch.object(
            p115_extract_service, "p115Gateway", self.gateway
        ):
            resp = p115_extract_service.peek_archive(
                {"task_id": tid},
                session,
                probe_fn=lambda url: fake_probe,
            )
        self.assertEqual(resp["code"], 0)
        self.assertEqual(resp["data"]["route_decision"], ROUTE_CLOUD)
        self.assertEqual(resp["data"]["entry_count"], 1)


if __name__ == "__main__":
    unittest.main()
