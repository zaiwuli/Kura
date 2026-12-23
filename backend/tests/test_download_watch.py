import unittest
from types import SimpleNamespace
from unittest.mock import patch

try:
    import p115_sqlite_compat  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover
    from tests import p115_sqlite_compat  # noqa: F401

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models.download_watch import DownloadWatch
from app.modules.downloadclient import download_watch as dw


class FakeFile:
    def __init__(self, name="", status=0, percendDone=0.0, url="", infoHash=""):
        self.name, self.status, self.percendDone = name, status, percendDone
        self.url, self.infoHash = url, infoHash


class FakeStub:
    def __init__(self, offline, subfiles, subfiles_error=False):
        self.offline, self.subfiles, self.subfiles_error = offline, subfiles, subfiles_error

    def ListAllOfflineFiles(self, req, metadata=None):
        assert req.cloudName == '115'
        return SimpleNamespace(offlineFiles=self.offline, pageNo=1, pageCount=1, pageRowCount=len(self.offline), totalCount=len(self.offline))

    def GetSubFiles(self, req, metadata=None):
        if self.subfiles_error:
            raise RuntimeError("boom")
        yield SimpleNamespace(subFiles=self.subfiles)


def make_watch(link="magnet:?xt=urn:btih:abc", save_path="/dl"):
    return DownloadWatch(link=link, save_path=save_path, downloader="Downloader.clouddrive")


class PureFunctionTests(unittest.TestCase):
    def test_is_offline_finished(self):
        self.assertTrue(dw.is_offline_finished(FakeFile(status=2, percendDone=100.0)))
        self.assertFalse(dw.is_offline_finished(FakeFile(status=2, percendDone=99.9)))
        self.assertFalse(dw.is_offline_finished(FakeFile(status=1, percendDone=100.0)))

    def test_find_archive_names(self):
        names = ["a.zip", "b.mp4", "c.part1.rar", "d.rar", "e.7z.001", "f.txt", "g.r00"]
        self.assertEqual(dw.find_archive_names(names), ["a.zip", "c.part1.rar", "d.rar", "e.7z.001", "g.r00"])

    def test_should_watch_and_backoff(self):
        self.assertTrue(dw.should_watch("clouddrive", {}))
        self.assertFalse(dw.should_watch("qbittorrent", {}))
        self.assertFalse(dw.should_watch("clouddrive", {"auto_extract_downloader": []}))
        self.assertTrue(dw.should_watch("qbittorrent", {"auto_extract_downloader": ["Downloader.qbittorrent"]}))
        self.assertEqual([dw.next_backoff(i) for i in range(5)], [5.0, 10.0, 20.0, 40.0, 60.0])
        self.assertEqual(dw.next_backoff(10), 60.0)


class CheckWatchTests(unittest.TestCase):
    def test_not_finished_stays_pending(self):
        stub = FakeStub([FakeFile(url="magnet:?xt=urn:btih:abc", status=1, percendDone=50)], [])
        self.assertEqual(dw.check_watch(make_watch(), stub, []), "pending")

    def test_no_match_stays_pending(self):
        stub = FakeStub([FakeFile(url="other", status=2, percendDone=100)], [])
        self.assertEqual(dw.check_watch(make_watch(), stub, []), "pending")

    def test_finished_archive_done_and_triggers(self):
        stub = FakeStub([FakeFile(url="magnet:?xt=urn:btih:abc", status=2, percendDone=100)],
                        [SimpleNamespace(name="x.zip", isDirectory=False)])
        with patch.object(dw, "_trigger_extract", return_value=True) as t:
            self.assertEqual(dw.check_watch(make_watch(), stub, [], trigger_extract=dw._trigger_extract), "done")
        t.assert_called_once_with("/dl")

    def test_finished_non_archive_skipped(self):
        stub = FakeStub([FakeFile(url="magnet:?xt=urn:btih:abc", status=2, percendDone=100)],
                        [SimpleNamespace(name="movie.mp4", isDirectory=False)])
        self.assertEqual(dw.check_watch(make_watch(), stub, []), "skipped")

    def test_finished_no_files_failed(self):
        stub = FakeStub([FakeFile(url="magnet:?xt=urn:btih:abc", status=2, percendDone=100)], [])
        self.assertEqual(dw.check_watch(make_watch(), stub, []), "failed")

    def test_subfiles_error_failed(self):
        stub = FakeStub([FakeFile(url="magnet:?xt=urn:btih:abc", status=2, percendDone=100)], [], subfiles_error=True)
        self.assertEqual(dw.check_watch(make_watch(), stub, []), "failed")

    def test_offline_error_even_100_percent_skipped(self):
        stub = FakeStub([FakeFile(url="magnet:?xt=urn:btih:abc", status=3, percendDone=100)],
                        [SimpleNamespace(name="x.zip", isDirectory=False)])
        self.assertEqual(dw.check_watch(make_watch(), stub, []), "skipped")


class ProcessPendingTests(unittest.TestCase):
    def setUp(self):
        dw._fail_counts.clear()
        self.engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        DownloadWatch.__table__.create(self.engine)
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)

    def tearDown(self):
        dw._fail_counts.clear()

    def _scope(self):
        from contextlib import contextmanager

        @contextmanager
        def scope():
            s = self.Session()
            try:
                yield s
                s.commit()
            finally:
                s.close()

        return scope

    def test_status_transition_pending_to_done(self):
        from unittest.mock import MagicMock

        scope = self._scope()
        with scope() as s:
            s.add(DownloadWatch(link="magnet:?xt=urn:btih:abc", save_path="/dl",
                                downloader="Downloader.clouddrive", status="pending"))
        channel = MagicMock()
        stub = FakeStub([FakeFile(url="magnet:?xt=urn:btih:abc", status=2, percendDone=100)],
                        [SimpleNamespace(name="x.zip", isDirectory=False)])
        with patch.object(dw, "session_scope", scope), \
             patch.object(dw, "_read_cd2_config", return_value={"url": "http://x:19798", "token": "t"}), \
             patch.object(dw, "_make_client", return_value=(channel, stub, [])):
            self.assertEqual(dw.process_pending(trigger_extract=lambda p: True), 1)
        channel.close.assert_called_once()
        with self.Session() as s:
            self.assertEqual(s.query(DownloadWatch).one().status, "done")

    def test_channel_closed_on_exception(self):
        from unittest.mock import MagicMock

        scope = self._scope()
        with scope() as s:
            s.add(DownloadWatch(link="magnet:?xt=urn:btih:abc", save_path="/dl",
                                downloader="Downloader.clouddrive", status="pending"))
        channel = MagicMock()
        stub = FakeStub([FakeFile(url="magnet:?xt=urn:btih:abc", status=2, percendDone=100)],
                        [SimpleNamespace(name="x.zip", isDirectory=False)])
        with patch.object(dw, "session_scope", scope), \
             patch.object(dw, "_read_cd2_config", return_value={"url": "http://x:19798", "token": "t"}), \
             patch.object(dw, "_make_client", return_value=(channel, stub, [])), \
             patch.object(dw, "check_watch", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                dw.process_pending(trigger_extract=lambda p: True)
        channel.close.assert_called_once()

    def test_failed_retries_capped_and_skipped(self):
        from unittest.mock import MagicMock

        scope = self._scope()
        with scope() as s:
            s.add(DownloadWatch(link="magnet:?xt=urn:btih:abc", save_path="/dl",
                                downloader="Downloader.clouddrive", status="pending"))
        stub = FakeStub([FakeFile(url="magnet:?xt=urn:btih:abc", status=2, percendDone=100)], [])
        with patch.object(dw, "session_scope", scope), \
             patch.object(dw, "_read_cd2_config", return_value={"url": "http://x:19798", "token": "t"}), \
             patch.object(dw, "_make_client", side_effect=lambda cfg: (MagicMock(), stub, [])):
            for _ in range(dw.MAX_FAILED_RETRIES - 1):
                self.assertEqual(dw.process_pending(trigger_extract=lambda p: True), 0)
                with self.Session() as s:
                    self.assertEqual(s.query(DownloadWatch).one().status, "failed")
            self.assertEqual(dw.process_pending(trigger_extract=lambda p: True), 1)
        with self.Session() as s:
            self.assertEqual(s.query(DownloadWatch).one().status, "skipped")


class WatchLoopFallbackTests(unittest.TestCase):
    def test_is_unimplemented(self):
        import grpc
        class Err(Exception):
            def code(self): return grpc.StatusCode.UNIMPLEMENTED
            def details(self): return "not implemented"
        self.assertTrue(dw._is_unimplemented(Err()))
        self.assertFalse(dw._is_unimplemented(RuntimeError("boom")))

    def test_unimplemented_falls_back_to_poll_and_retries_stream(self):
        import threading
        calls = {"stream": 0, "poll": 0}
        class FakeEvent(threading.Event):
            def wait(self, timeout=None):
                # 第一个 wait(POLL) 后让 poll 触发一次，随后结束循环
                if timeout == dw.POLL_INTERVAL_SECONDS:
                    calls["poll"] += 1
                    if calls["poll"] >= 2:
                        self.set()
                        return True
                return False
        class UnimplStub:
            def PushTaskChange(self, req, metadata=None):
                calls["stream"] += 1
                raise RuntimeError("UNIMPLEMENTED: not implemented")
        from unittest.mock import MagicMock
        orig_event = dw._stop_event
        channels = []
        def make_client(_cfg):
            ch = MagicMock()
            channels.append(ch)
            return ch, UnimplStub(), []
        try:
            dw._stop_event = FakeEvent()
            with patch.object(dw, "_read_cd2_config", return_value={"url": "http://x:19798", "token": "t"}), \
                 patch.object(dw, "_make_client", side_effect=make_client), \
                 patch.object(dw, "process_pending", return_value=0) as pp:
                dw._watch_loop()
            self.assertGreaterEqual(calls["stream"], 2)  # 轮询后重试推送流
            self.assertEqual(pp.call_count, 1)  # 首次兜底核对一次，第二次 wait 收到停止信号后退出
            for ch in channels:
                ch.close.assert_called_once()
        finally:
            dw._stop_event = orig_event

    def test_poll_fallback_delegates_to_process_pending(self):
        with patch.object(dw, "process_pending", return_value=3) as pp:
            self.assertEqual(dw._poll_fallback(), 3)
            pp.assert_called_once_with()


class TriggerExtractScopeTests(unittest.TestCase):
    def test_unmatched_save_path_skips_scan(self):
        from app.modules.p115_extract.services import archive_service

        with patch.object(dw, "_resolve_source_ids", return_value=[]), \
             patch.object(archive_service.p115ArchiveService, "scan_enabled_sources") as scan_mock:
            self.assertEqual(dw._trigger_extract("/unmanaged/dir"), "skipped")
        scan_mock.assert_not_called()

    def test_resolve_source_ids_returns_empty_when_missing_storage(self):
        from contextlib import contextmanager

        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        from app.models import Config
        Config.__table__.create(engine)
        Session = sessionmaker(bind=engine, expire_on_commit=False)

        @contextmanager
        def scope():
            s = Session()
            try:
                yield s
                s.commit()
            finally:
                s.close()

        with patch.object(dw, "session_scope", scope):
            self.assertEqual(dw._resolve_source_ids("/any/path"), [])

    def test_resolve_source_ids_prefers_cd2_path_and_falls_back_to_path(self):
        import json
        from contextlib import contextmanager

        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        from app.models import Config
        Config.__table__.create(engine)
        Session = sessionmaker(bind=engine, expire_on_commit=False)

        @contextmanager
        def scope():
            s = Session()
            try:
                yield s
                s.commit()
            finally:
                s.close()

        sources = [
            {"id": "src-cd2", "cd2_path": "/cd2/downloads", "path": "/115/downloads"},
            {"id": "src-cd2-sub", "cd2_path": "/cd2/downloads/anime", "path": "/115/anime"},
            {"id": "src-fallback", "cd2_path": "", "path": "/115/manual"},
        ]
        with scope() as s:
            s.add(Config(key="Storage.p115", content=json.dumps({"managed_sources": sources})))

        with patch.object(dw, "session_scope", scope):
            self.assertEqual(dw._resolve_source_ids("/cd2/downloads/item"), ["src-cd2"])
            self.assertEqual(dw._resolve_source_ids("/cd2/downloads/anime/ep1"), ["src-cd2-sub"])
            self.assertEqual(dw._resolve_source_ids("/115/downloads/item"), [])
            self.assertEqual(dw._resolve_source_ids("/115/manual/pkg"), ["src-fallback"])

    def test_check_watch_unmatched_save_path_returns_skipped(self):
        stub = FakeStub(
            [FakeFile(url="magnet:?xt=urn:btih:abc", status=2, percendDone=100)],
            [SimpleNamespace(name="x.zip", isDirectory=False)],
        )
        with patch.object(dw, "_resolve_source_ids", return_value=[]):
            self.assertEqual(
                dw.check_watch(make_watch(save_path="/unmanaged/dir"), stub, []),
                "skipped",
            )


if __name__ == "__main__":
    unittest.main()
