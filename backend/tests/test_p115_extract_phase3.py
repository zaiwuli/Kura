"""115 云解压融合 Phase 3 单元测试（Bark 窗口 / CD2 联动 / 套娃拍平 / 垃圾清理 / 留存策略 / 分卷兜底 / Handoff 清单）。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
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
from app.enums import StorageEnum
from app.models.config import Config
from app.models.p115_extract_task import P115ExtractTask
from app.models.p115_operation_journal import P115OperationJournal
from app.modules.p115_extract.domain.state import ExtractTaskStatus
from app.modules.p115_extract.domain.volumes import RemoteFileEntry
from app.modules.p115_extract.engine.extract_worker import LocalExtractResult
from app.modules.p115_extract.services.cloud_flatten import flatten_output_root
from app.modules.p115_extract.services.fallback_service import (
    SETTINGS_CONFIG_KEY,
    P115FallbackService,
)
from app.modules.p115_extract.services.handoff import (
    HANDOFF_SCHEMA_V1,
    cleanup_handoff_dir,
    get_handoff_manifest,
    list_handoff_manifests,
    write_handoff_manifest,
)
from app.modules.p115_extract.services.retention import (
    apply_source_retention,
    run_retention_cleanup,
)


class _FakeGateway:
    def __init__(self, client) -> None:
        self.client = client
        self.calls = 0

    def execute(self, priority, fn):
        self.calls += 1
        return fn(self.client)


class _FakeCloudClient:
    def __init__(self) -> None:
        self.dirs: dict[str, list[RemoteFileEntry]] = {}
        self.files: dict[str, list[RemoteFileEntry]] = {}
        self.moved: list[tuple[list[str], str]] = []
        self.renamed: list[tuple[str, str]] = []
        self.deleted: list[list[str]] = []
        self.verified: list[tuple[str, str]] = []
        self.uploaded: list[tuple[str, str, str]] = []
        self.list_dir_calls: list[str] = []

    def list_dir(self, cid: str, offset: int = 0, limit: int = 100):
        self.list_dir_calls.append(cid)
        items = self.dirs.get(cid, [])
        return items[offset : offset + limit]

    def list_files(self, cid: str, offset: int = 0, limit: int = 115):
        items = self.files.get(cid, [])
        return items[offset : offset + limit]

    def move_files(self, fids, target_cid):
        self.moved.append((list(fids), str(target_cid)))
        # 模拟移动后更新目录树
        fid_set = set(fids)
        for src_cid, entries in list(self.dirs.items()):
            remaining = []
            for e in entries:
                if e.fid in fid_set:
                    self.dirs.setdefault(str(target_cid), []).append(
                        RemoteFileEntry(
                            fid=e.fid,
                            cid=str(target_cid),
                            name=e.name,
                            path=f"/{e.name}",
                            size=e.size,
                            is_dir=e.is_dir,
                        )
                    )
                else:
                    remaining.append(e)
            self.dirs[src_cid] = remaining
        return len(fids)

    def rename_file(self, fid: str, new_name: str):
        self.renamed.append((str(fid), str(new_name)))
        return {"state": True}

    def delete_files(self, fids):
        self.deleted.append(list(fids))
        return len(fids)

    def verify_locator(self, cid: str, fid: str, expected_size: int = 0, expected_sha1: str = ""):
        self.verified.append((str(cid), str(fid)))
        return RemoteFileEntry(fid=fid, cid=cid, name="demo.zip", path="/demo.zip", size=expected_size, sha1=expected_sha1)

    def get_download_url(self, pickcode: str) -> str:
        return f"https://example.test/dl/{pickcode}"

    def ensure_folder_path(self, base_cid, segments):
        return f"{base_cid}-{'-'.join(segments)}"

    def upload_file(self, local_path, target_cid, file_name=""):
        self.uploaded.append((local_path, target_cid, file_name))
        return {"state": True}


class _BaseDBTestCase(unittest.TestCase):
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
        self.client = _FakeCloudClient()
        self.gateway = _FakeGateway(self.client)


class TestCloudFlatten(_BaseDBTestCase):
    def test_flatten_nested_collision_rename_shell(self) -> None:
        # 根目录下有同名壳目录 movie (fid=shell1)，内部包含同名文件 movie (fid=f1) 与 video.mkv (fid=f2)
        self.client.dirs = {
            "root": [RemoteFileEntry(fid="shell1", cid="root", name="movie", path="/movie", is_dir=True)],
            "shell1": [
                RemoteFileEntry(fid="f1", cid="shell1", name="movie", path="/movie/movie", size=100, is_dir=False),
                RemoteFileEntry(fid="f2", cid="shell1", name="video.mkv", path="/movie/video.mkv", size=200, is_dir=False),
            ],
        }
        res = flatten_output_root(
            gateway=self.gateway,
            task_id=1,
            identity="id-flat-1",
            file_name="movie.zip",
            output_cid="root",
            session_provider=self.session_scope,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["flattened"], 1)
        # 必须先将壳目录重命名为 .kura_shell_<ns>
        self.assertEqual(len(self.client.renamed), 1)
        self.assertEqual(self.client.renamed[0][0], "shell1")
        self.assertTrue(self.client.renamed[0][1].startswith(".kura_shell_"))
        self.assertEqual(self.client.deleted, [["shell1"]])

    def test_flatten_aborts_delete_when_second_list_dir_non_empty(self) -> None:
        self.client.dirs = {
            "root": [RemoteFileEntry(fid="shell2", cid="root", name="album", path="/album", is_dir=True)],
            "shell2": [RemoteFileEntry(fid="f9", cid="shell2", name="a.jpg", path="/album/a.jpg", size=10, is_dir=False)],
        }
        # 重写 move_files 模拟未真正搬空，验证删前二次复核阻止删除
        self.client.move_files = lambda fids, target_cid: len(fids)

        res = flatten_output_root(
            gateway=self.gateway,
            task_id=2,
            identity="id-flat-2",
            file_name="album.zip",
            output_cid="root",
            session_provider=self.session_scope,
        )
        self.assertEqual(res["flattened"], 0)
        self.assertEqual(res["aborted_non_empty"], ["shell2"])
        self.assertEqual(self.client.deleted, [])


class TestRetention(_BaseDBTestCase):
    def test_retention_archive_and_delayed_delete_gate(self) -> None:
        # 归档模式同时移动多分卷兄弟卷
        self.client.files = {
            "src": [
                RemoteFileEntry(fid="p1", cid="src", name="pack.part1.rar", path="/pack.part1.rar", size=100, sha1="aaa"),
                RemoteFileEntry(fid="p2", cid="src", name="pack.part2.rar", path="/pack.part2.rar", size=100, sha1="bbb"),
            ]
        }
        res_arch = apply_source_retention(
            gateway=self.gateway,
            task_id=20,
            identity="id-ret-1",
            file_name="pack.part1.rar",
            fid="p1",
            cid="src",
            source_policy="archive",
            archive_cid="arch-99",
            session_provider=self.session_scope,
        )
        self.assertEqual(res_arch["action"], "archived")
        self.assertEqual(self.client.moved, [(["p1", "p2"], "arch-99")])

        # 删除模式未审批时禁止删除
        res_blk = apply_source_retention(
            gateway=self.gateway,
            task_id=21,
            identity="id-ret-2",
            file_name="pack.part1.rar",
            fid="p1",
            cid="src",
            source_policy="delete",
            delete_approved=False,
            session_provider=self.session_scope,
        )
        self.assertEqual(res_blk["action"], "blocked_unapproved")
        self.assertEqual(self.client.deleted, [])

        # 开启审批且延迟 24h 时仅入队不立即删除；到期后由 run_retention_cleanup 执行
        base_now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
        res_sched = apply_source_retention(
            gateway=self.gateway,
            task_id=22,
            identity="id-ret-3",
            file_name="pack.part1.rar",
            fid="p1",
            cid="src",
            source_policy="delete",
            delete_approved=True,
            delete_delay_hours=24,
            session_provider=self.session_scope,
            now_fn=lambda: base_now,
        )
        self.assertEqual(res_sched["action"], "scheduled_delete")
        self.assertEqual(self.client.deleted, [])

        with self.session_scope() as session:
            session.add(Config(key=SETTINGS_CONFIG_KEY, content=json.dumps({"delete_approved": True, "handoff_retention_days": 30})))

        with tempfile.TemporaryDirectory() as tmpdir:
            # 未到期不删除
            early = run_retention_cleanup(
                gateway=self.gateway,
                session_provider=self.session_scope,
                now_fn=lambda: base_now + timedelta(hours=12),
                handoff_dir=tmpdir,
                local_temp_dir=tmpdir,
            )
            self.assertEqual(early["deleted_batches"], 0)
            # 到期后先 verify_locator 再删除
            due = run_retention_cleanup(
                gateway=self.gateway,
                session_provider=self.session_scope,
                now_fn=lambda: base_now + timedelta(hours=25),
                handoff_dir=tmpdir,
                local_temp_dir=tmpdir,
            )
            self.assertEqual(due["deleted_batches"], 1)
            self.assertTrue(len(self.client.verified) >= 2)
            self.assertEqual(self.client.deleted, [["p1", "p2"]])


class TestMultipartFallbackAndHandoff(_BaseDBTestCase):
    def test_fallback_downloads_all_multipart_sibling_volumes(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.session_scope() as session:
                session.add(
                    Config(
                        key=StorageEnum.P115.value,
                        content=json.dumps({"local_temp_dir": tmpdir}),
                    )
                )
                session.add(
                    Config(
                        key=SETTINGS_CONFIG_KEY,
                        content=json.dumps({"flatten_enabled": False, "source_policy": "keep"}),
                    )
                )
                task = P115ExtractTask(
                    identity="id-mp-1",
                    file_name="series.part1.rar",
                    fid="vp1",
                    cid="cid-mp",
                    pickcode="pc1",
                    size_bytes=2048,
                    status=ExtractTaskStatus.LOCAL_QUEUED.value,
                    output_cid="out-root",
                    output_path="/2026-12-21/series",
                )
                session.add(task)
                session.flush()
                tid = task.id

            self.client.files = {
                "cid-mp": [
                    RemoteFileEntry(fid="vp1", cid="cid-mp", name="series.part1.rar", path="/series.part1.rar", size=1024, pickcode="pc1"),
                    RemoteFileEntry(fid="vp2", cid="cid-mp", name="series.part2.rar", path="/series.part2.rar", size=1024, pickcode="pc2"),
                ]
            }
            downloaded: list[tuple[str, str]] = []

            def _fake_downloader(url: str, target_path: Path) -> int:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_bytes(b"part")
                downloaded.append((url, target_path.name))
                return 4

            def _fake_extract(archive_path: Path, out_dir: Path, **kwargs):
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / "ep1.mkv").write_bytes(b"video")
                return LocalExtractResult(
                    ok=True,
                    extracted_files=1,
                    extracted_file_paths=["ep1.mkv"],
                    name_mapping={},
                )

            fallback = P115FallbackService(
                gateway=self.gateway,
                session_provider=self.session_scope,
                downloader=_fake_downloader,
            )
            with mock.patch("app.modules.p115_extract.services.fallback_service.run_local_extract", side_effect=_fake_extract), mock.patch(
                "app.modules.p115_extract.services.fallback_service._notify"
            ):
                res = fallback.execute_local_fallback(tid)

            self.assertTrue(res["ok"])
            # 确认全部兄弟分卷均已下载至临时目录
            self.assertEqual(
                downloaded,
                [
                    ("https://example.test/dl/pc1", "series.part1.rar"),
                    ("https://example.test/dl/pc2", "series.part2.rar"),
                ],
            )
            self.assertEqual(len(self.client.uploaded), 1)
            manifest_id = res["postprocess"]["manifest_id"]
            self.assertTrue(manifest_id)
            manifest = get_handoff_manifest(manifest_id)
            self.assertIsNotNone(manifest)
            self.assertEqual(manifest["files"], ["ep1.mkv"])

    def test_fallback_rejects_multipart_volume_missing_pickcode(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.session_scope() as session:
                session.add(
                    Config(
                        key=StorageEnum.P115.value,
                        content=json.dumps({"local_temp_dir": tmpdir}),
                    )
                )
                session.add(
                    Config(
                        key=SETTINGS_CONFIG_KEY,
                        content=json.dumps({"flatten_enabled": False, "source_policy": "keep"}),
                    )
                )
                task = P115ExtractTask(
                    identity="id-mp-missing-pc",
                    file_name="series.part1.rar",
                    fid="vp1",
                    cid="cid-mp",
                    pickcode="pc1",
                    size_bytes=2048,
                    status=ExtractTaskStatus.LOCAL_QUEUED.value,
                    output_cid="out-root",
                    output_path="/2026-12-21/series",
                )
                session.add(task)
                session.flush()
                tid = task.id

            self.client.files = {
                "cid-mp": [
                    RemoteFileEntry(fid="vp1", cid="cid-mp", name="series.part1.rar", path="/series.part1.rar", size=1024, pickcode="pc1"),
                    RemoteFileEntry(fid="vp2", cid="cid-mp", name="series.part2.rar", path="/series.part2.rar", size=1024, pickcode=""),
                ]
            }
            downloaded: list[tuple[str, str]] = []

            def _fake_downloader(url: str, target_path: Path) -> int:
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_bytes(b"part")
                downloaded.append((url, target_path.name))
                return 4

            fallback = P115FallbackService(
                gateway=self.gateway,
                session_provider=self.session_scope,
                downloader=_fake_downloader,
            )
            with mock.patch("app.modules.p115_extract.services.fallback_service._notify"):
                res = fallback.execute_local_fallback(tid)

            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], ExtractTaskStatus.FAILED.value)
            self.assertIn("series.part2.rar", res["message"])
            self.assertIn("pickcode", res["message"])
            self.assertEqual(downloaded, [("https://example.test/dl/pc1", "series.part1.rar")])

    def test_handoff_atomic_write_sanitize_and_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
            m = write_handoff_manifest(
                task_id=42,
                identity="id-ho-1",
                file_name="demo.zip",
                route_decision="local_7zz",
                output_cid="out-1",
                output_path="/2026-12-21/demo",
                work_path="/var/lib/kura/tmp/task-42",
                files=[
                    "movie.mkv",
                    "/tmp/kura-p115-extract/task-42/note.txt",
                    "/data/kura/task-42/a.mkv",
                    "/app/work/task-42/b.mkv",
                    "/opt/cache/task-42/c.mkv",
                    "/mnt/nas/task-42/d.mkv",
                ],
                name_mapping={"a" * 300: "a~1234.mkv"},
                base_dir=base,
                now=now,
            )
            self.assertEqual(m["schema"], HANDOFF_SCHEMA_V1)
            self.assertEqual(m["output"]["path"], "cloud:/2026-12-21/demo")
            self.assertTrue(m["output"]["work_ref"].startswith("work:/task-42"))
            self.assertNotIn("/var/lib/kura", json.dumps(m))
            self.assertTrue(m["files"][1].startswith("work:/task-42"))
            for idx, prefix in enumerate(("/data/", "/app/", "/opt/", "/mnt/"), start=2):
                self.assertTrue(m["files"][idx].startswith("work:/task-42"))
                self.assertNotIn(prefix, m["files"][idx])

            # 读取列表与详情 + 拦截非法穿越 ID
            items = list_handoff_manifests(base_dir=base)
            self.assertEqual(len(items), 1)
            detail = get_handoff_manifest(m["manifest_id"], base_dir=base)
            self.assertIsNotNone(detail)
            self.assertIsNone(get_handoff_manifest("../secret", base_dir=base))

            # 写入孤儿 .tmp 与过期清单并执行清理
            orphan_tmp = base / "orphan.json.tmp"
            orphan_tmp.write_text("partial", encoding="utf-8")
            old_manifest = base / "20200101T000000000Z_deadbeef.json"
            old_manifest.write_text("{}", encoding="utf-8")
            old_ts = (now - timedelta(days=45)).timestamp()
            os.utime(old_manifest, (old_ts, old_ts))

            clean_res = cleanup_handoff_dir(retention_days=30, base_dir=base, now=now)
            self.assertEqual(clean_res["removed_tmp"], 1)
            self.assertEqual(clean_res["removed_manifests"], 1)
            self.assertFalse(orphan_tmp.exists())
            self.assertFalse(old_manifest.exists())
            self.assertEqual(len(list_handoff_manifests(base_dir=base)), 1)


if __name__ == "__main__":
    unittest.main()
