import unittest
from types import SimpleNamespace
from contextlib import nullcontext
import json
from unittest.mock import Mock, patch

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
from app.api.services import article_service as article_service
from app.models import Config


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
        self.sub_request = req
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

    def test_save_path_auto_extract_static_dynamic_and_disabled(self):
        cfg = {'save_paths': [{'path': '/dl', 'auto_extract': True}, {'path': '/archive/{section}/{current_date}', 'auto_extract': True}, {'path': '/off', 'auto_extract': False}]}
        self.assertTrue(dw.is_save_path_auto_extract('/dl', 'clouddrive', cfg))
        self.assertTrue(dw.is_save_path_auto_extract('/dl/child', 'clouddrive', cfg))
        self.assertTrue(dw.is_save_path_auto_extract('/archive/movies/2026-12-24/sub', 'clouddrive', cfg))
        self.assertFalse(dw.is_save_path_auto_extract('/off', 'clouddrive', cfg))
        self.assertFalse(dw.is_save_path_auto_extract('/other', 'clouddrive', cfg))

    def test_should_watch_and_backoff(self):
        self.assertTrue(dw.should_watch("clouddrive", {}))
        self.assertFalse(dw.should_watch("qbittorrent", {}))
        self.assertFalse(dw.should_watch("clouddrive", {"auto_extract_downloader": []}))
        self.assertTrue(dw.should_watch("qbittorrent", {"auto_extract_downloader": ["Downloader.qbittorrent"]}))
        self.assertEqual([dw.next_backoff(i) for i in range(5)], [5.0, 10.0, 20.0, 40.0, 60.0])
        self.assertEqual(dw.next_backoff(10), 60.0)


class CheckWatchTests(unittest.TestCase):
    def test_ed2k_hash_finds_encoded_filename_and_info_hash(self):
        digest = "0123456789abcdef" * 2
        link = f"ed2k://|file|中文.zip|123|{digest}|/"
        encoded = f"ed2k://|file|%E4%B8%AD%E6%96%87.zip|123|{digest.upper()}|/"
        for file in (FakeFile(url=encoded), FakeFile(infoHash=digest.upper())):
            file.percendDone, file.status = 100, 2
            stub = FakeStub([file], [SimpleNamespace(name="中文.zip", isDirectory=False)])
            self.assertEqual(dw.check_watch(make_watch(link), stub, [], trigger_extract=lambda _: True), "done")
            self.assertTrue(stub.sub_request.forceRefresh)
            self.assertEqual(stub.sub_request.path, "/dl")
        exact = FakeFile(url=link)
        self.assertIs(dw._match_offline_file([file, exact], link), exact)
        self.assertIsNone(dw._match_offline_file([file], link.replace(digest, digest + "0")))
        self.assertIsNone(dw._match_offline_file([file], link.replace(digest, "0" * 32)))
        self.assertIs(dw._match_offline_file([file], "magnet:?xt=urn:btih:" + digest), file)

    def test_refresh_drains_stream_and_closes_even_on_failure(self):
        channel, stub = Mock(), Mock()
        config = {"url": "cd2", "token": "test"}
        with patch.object(dw, "_read_cd2_config", return_value=config) as read, \
                patch.object(dw, "_make_client", return_value=(channel, stub, [])) as make:
            stream = iter([1, 2, 3])
            stub.GetSubFiles.return_value = stream
            self.assertTrue(dw.refresh_cd2_path("/out"))
            self.assertEqual(list(stream), [])
            req = stub.GetSubFiles.call_args.args[0]
            self.assertTrue(req.forceRefresh)
            self.assertEqual(req.path, "/out")
            channel.close.assert_called_once()
            stub.GetSubFiles.side_effect = OSError("unavailable")
            self.assertFalse(dw.refresh_cd2_path("/out"))
            self.assertEqual(channel.close.call_count, 2)
            read.return_value = {}
            self.assertFalse(dw.refresh_cd2_path("/out"))
            self.assertEqual(make.call_count, 2)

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
        self.assertTrue(stub.sub_request.forceRefresh)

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
    def test_watch_loop_polls_without_connecting_cd2_when_idle(self):
        import threading
        waits = {"n": 0}
        class FakeEvent(threading.Event):
            def wait(self, timeout=None):
                waits["n"] += 1
                if waits["n"] >= 2:
                    self.set()
                    return True
                return False
        orig_event = dw._stop_event
        try:
            dw._stop_event = FakeEvent()
            with patch.object(dw, "_make_client") as mk, \
                 patch.object(dw, "process_pending", return_value=0) as pp:
                dw._watch_loop()
            mk.assert_not_called()
            self.assertEqual(pp.call_count, 2)
        finally:
            dw._stop_event = orig_event

    def test_poll_fallback_delegates_to_process_pending(self):
        with patch.object(dw, "process_pending", return_value=3) as pp:
            self.assertEqual(dw._poll_fallback(), 3)
            pp.assert_called_once_with()


class TriggerExtractScopeTests(unittest.TestCase):
    def _mapping_scope(self):
        db = Mock()
        db.query.return_value.filter.return_value.first.return_value = SimpleNamespace(
            content=json.dumps({"mount_mapping": {"cd2_root": "/115open", "p115_cid": "10", "p115_path": "/downloads"}})
        )
        return nullcontext(db)

    def test_unmatched_save_path_skips_scan(self):
        from app.modules.p115_extract.services import archive_service

        with patch.object(dw, "session_scope", return_value=self._mapping_scope()), \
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

        with scope() as s:
            s.add(Config(key="Storage.p115", content=json.dumps({"mount_mapping": {"cd2_root": "/cd2/downloads", "p115_cid": "500", "p115_path": "/115/downloads"}})))

        with patch.object(dw, "session_scope", scope):
            self.assertEqual(dw._resolve_source_ids("/cd2/downloads/item"), ["/cd2/downloads"])
            self.assertEqual(dw._resolve_source_ids("/cd2/downloads/anime/ep1"), ["/cd2/downloads"])
            self.assertEqual(dw._resolve_source_ids("/115/downloads/item"), [])
            self.assertEqual(dw._resolve_source_ids("/115/manual/pkg"), [])

    def test_check_watch_unmatched_save_path_returns_skipped(self):
        stub = FakeStub(
            [FakeFile(url="magnet:?xt=urn:btih:abc", status=2, percendDone=100)],
            [SimpleNamespace(name="x.zip", isDirectory=False)],
        )
        with patch.object(dw, "session_scope", return_value=self._mapping_scope()):
            self.assertEqual(
                dw.check_watch(make_watch(save_path="/unmanaged/dir"), stub, []),
                "skipped",
            )


if __name__ == "__main__":
    unittest.main()


class ArticleDownloadAutoExtractTests(unittest.TestCase):
    def _session_for(self, rules=(), configs=()):
        db = SimpleNamespace(add=lambda _obj: None)
        class Query:
            def __init__(self, model):
                self.items = list(rules if model.__name__ == 'Rule' else configs)

            def all(self):
                return self.items

            def filter(self, *_):
                return self

            def first(self):
                return self.items[0] if self.items else None

        db.query = Query
        return nullcontext(db)

    def test_download_link_auto_selects_matching_general_rule(self):
        rule = SimpleNamespace(website='ALL', section='ALL', category='ALL', save_path='/rule/{current_date}', downloader='clouddrive', regex='btih', auto_extract=True)
        with patch.object(article_service, 'session_scope', return_value=self._session_for([rule], [])), patch.object(article_service.downloadManager, 'download', return_value=(True, None)), patch.object(article_service, 'is_save_path_auto_extract', return_value=False), patch.object(article_service, 'register_watch') as register:
            result = article_service.download_link('magnet:?xt=btih:abc', 'auto', 'auto')
        self.assertEqual(result['code'], 0)
        self.assertIn('/rule/', result['message'])
        register.assert_called_once()
        self.assertTrue(register.call_args.kwargs['auto_extract'])

    def test_download_link_falls_back_to_first_cd2_path(self):
        cfg = Config(key='Downloader.clouddrive', content=json.dumps({'save_paths': [{'path': '/fallback', 'label': 'main'}]}))
        with patch.object(article_service, 'session_scope', return_value=self._session_for([], [cfg])), patch.object(article_service.downloadManager, 'download', return_value=(True, None)) as download, patch.object(article_service, 'is_save_path_auto_extract', return_value=False), patch.object(article_service, 'register_watch'):
            result = article_service.download_link('magnet:?x', 'auto', 'auto')
        self.assertEqual(result['code'], 0)
        self.assertEqual(download.call_args.args[2], '/fallback')

    def test_download_link_without_default_config_returns_clear_error(self):
        with patch.object(article_service, 'session_scope', return_value=self._session_for([], [])):
            result = article_service.download_link('magnet:?x', 'auto', 'auto')
        self.assertNotEqual(result['code'], 0)
        self.assertIn('未找到可用的默认保存目录', result['message'])

    def test_download_link_directory_auto_extract_registers_watch(self):
        with patch.object(article_service, 'session_scope', return_value=self._session_for([], [])), patch.object(article_service.downloadManager, 'download', return_value=(True, None)), patch.object(article_service, 'is_save_path_auto_extract', return_value=True), patch.object(article_service, 'register_watch') as register:
            result = article_service.download_link('magnet:?x', 'clouddrive', '/autounzip')
        self.assertEqual(result['code'], 0)
        self.assertTrue(register.call_args.kwargs['auto_extract'])

    def test_download_magnet_directory_auto_extract_registers_watch(self):
        article = SimpleNamespace(id=8, magnet=['magnet:?x'], edk=None, section='s', category=None, publish_date='today')
        with patch.object(article_service, 'session_scope', return_value=self._session_for()), patch.object(article_service.downloadManager, 'download', return_value=(True, None)), patch.object(article_service, 'is_save_path_auto_extract', return_value=True), patch.object(article_service, 'register_watch') as register:
            ok, _ = article_service.download_magnet(article, 'clouddrive', '/autounzip')
        self.assertTrue(ok)
        self.assertTrue(register.call_args.kwargs['auto_extract'])
