import json
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from app.enums import StorageEnum
from app.models.rule import Rule
from app.api.services.rule_service import serialize_rule
from app.api.services import article_service
from app.modules.downloadclient import download_watch as watch
from app.modules.p115_extract.adapter.gateway import P115Priority
from app.modules.p115_extract.domain.paths import CD2PathMapper, p115_path_to_cd2_path, relative_mount_parts
from app.modules.p115_extract.domain.volumes import RemoteFileEntry
from app.modules.p115_extract.services import retention


class MappingTests(unittest.TestCase):
    def test_reverse_mapping_preserves_mount_boundaries(self):
        path = "/最近接收/Kura/综合讨论区"
        mapping = {"cd2_root": "/115open/", "p115_path": "/"}
        self.assertEqual(p115_path_to_cd2_path(path, mapping), "/115open" + path)
        mapping["p115_path"] = "/最近接收/"
        self.assertEqual(p115_path_to_cd2_path(path, mapping), "/115open/Kura/综合讨论区")
        self.assertEqual(p115_path_to_cd2_path("/最近接收", mapping), "/115open")
        for outside in ("/最近接收2", "/最近接收/../目录", "/其他"):
            self.assertIsNone(p115_path_to_cd2_path(outside, mapping))
        self.assertIsNone(p115_path_to_cd2_path(path, None))
        self.assertIsNone(p115_path_to_cd2_path(path, {}))

    def test_mount_mapping_parts_and_boundary(self):
        mapping = {"cd2_root": "/115open", "p115_cid": "0", "p115_path": "/"}
        self.assertEqual(relative_mount_parts("/115open", mapping), [])
        self.assertEqual(relative_mount_parts("/115open/a/b", mapping), ["a", "b"])
        self.assertIsNone(relative_mount_parts("/115opening/a", mapping))

    def test_ensures_nested_directories_and_process_cache(self):
        class Client:
            def __init__(self):
                self.calls = []

            def ensure_folder_path(self, cid, parts):
                self.calls.append((cid, parts))
                return "target-42"

        mapping = {"cd2_root": "/wave1-cache", "p115_cid": "0", "p115_path": "/"}
        first = Client()
        self.assertEqual(CD2PathMapper(first, mapping).resolve("/wave1-cache/a/b"), ("target-42", "/a/b"))
        self.assertEqual(CD2PathMapper(first, mapping).resolve("/wave1-cache/a/b"), ("target-42", "/a/b"))
        second = Client()
        self.assertEqual(CD2PathMapper(second, mapping).resolve("/wave1-cache/a/b"), ("target-42", "/a/b"))
        self.assertEqual(first.calls, [("0", ["a", "b"])])
        self.assertEqual(second.calls, [])


class RuleAndWatchTests(unittest.TestCase):
    def test_auto_extract_model_and_serialization(self):
        col = Rule.__table__.c.auto_extract
        self.assertFalse(col.nullable)
        self.assertIsNotNone(col.server_default)
        value = serialize_rule(SimpleNamespace(id=7, website=["ALL"], section=["ALL"], category=["ALL"],
                                               regex="", downloader="clouddrive", save_path="/x", auto_extract=True))
        self.assertTrue(value["auto_extract"])

    def test_download_magnet_forwards_rule_auto_extract_to_watch(self):
        class DB:
            def add(self, _row):
                pass

        @contextmanager
        def scope():
            yield DB()

        article = SimpleNamespace(id=1, magnet=["magnet:?xt=urn:btih:feed"], edk=[], section="x", category="", publish_date=None)
        for flag in (False, True):
            with (
                patch.object(article_service, "convert_save_path", return_value="/115open/x"),
                patch.object(article_service.downloadManager, "download", return_value=(True, None)),
                patch.object(article_service, "session_scope", scope),
                patch.object(article_service, "register_watch") as register,
            ):
                self.assertEqual(article_service.download_magnet(article, "clouddrive", "/x", auto_extract=flag), (True, None))
                register.assert_called_once()
                self.assertIs(register.call_args.kwargs["auto_extract"], flag)

    def test_explicit_watch_flag_and_mount_mapping_trigger(self):
        added = []

        class DB:
            def add(self, row):
                added.append(row)

        @contextmanager
        def scope():
            yield DB()

        settings = {"manual_link_auto_extract": True}
        with patch.object(watch, "session_scope", scope), patch.object(watch, "_read_settings", return_value=settings):
            self.assertFalse(watch.register_watch("m1", "/115open/a", "clouddrive", auto_extract=False))
            self.assertTrue(watch.register_watch("m2", "/115open/a", "clouddrive", auto_extract=True))
        self.assertEqual(len(added), 1)

        class ConfigQuery:
            def filter(self, *_):
                return self

            def first(self):
                return SimpleNamespace(content=json.dumps({"mount_mapping": {
                    "cd2_root": "/115open", "p115_cid": "0", "p115_path": "/"}}))

        class Session:
            def query(self, *_):
                return ConfigQuery()

        @contextmanager
        def config_scope():
            yield Session()

        class Client:
            def ensure_folder_path(self, cid, parts):
                self.parts = parts
                return "mapped-cid"

        class Gateway:
            def __init__(self):
                self.client = Client()

            def execute(self, priority, fn):
                self.priority = priority
                return fn(self.client)

        from app.modules.p115_extract.services.archive_service import p115ArchiveService
        gw = Gateway()
        with (
            patch.object(watch, "session_scope", config_scope),
            patch.object(p115ArchiveService, "gateway", gw),
            patch.object(p115ArchiveService, "scan_directory", return_value={"created": 1}) as scan,
            patch.object(p115ArchiveService, "poll_active_tasks") as poll,
        ):
            self.assertTrue(watch._trigger_extract("/115open/movies"))
        poll.assert_not_called()
        scan.assert_called_once_with(cid="mapped-cid", source_path="/movies", priority=P115Priority.P1Triggered)
        self.assertEqual(gw.client.parts, ["movies"])


class ArchiveMoveTests(unittest.TestCase):
    def test_archive_move_creates_date_directory_and_moves_all_volumes(self):
        class Client:
            def __init__(self):
                self.created = []
                self.moved = []

            def list_files(self, cid, offset=0, limit=115):
                return [
                    RemoteFileEntry(fid="part1", cid=cid, name="bundle.part1.rar", path="/src/bundle.part1.rar", size=2),
                    RemoteFileEntry(fid="part2", cid=cid, name="bundle.part2.rar", path="/src/bundle.part2.rar", size=2),
                ]

            def ensure_folder_path(self, cid, parts):
                self.created.append((cid, parts))
                return "date-cid"

            def move_files(self, ids, destination):
                self.moved.append((ids, destination))
                return len(ids)

        class Gateway:
            def __init__(self):
                self.client = Client()

            def execute(self, _priority, fn):
                return fn(self.client)

        @contextmanager
        def scope():
            yield object()

        gw = Gateway()
        with patch.object(retention, "_record_journal"):
            result = retention.apply_source_retention(
                gateway=gw, task_id=1, identity="identity", file_name="bundle.part1.rar",
                fid="part1", cid="source-cid", source_cleanup_policy="archive_move",
                archive_cid="archive-cid", archive_path="/archives", session_provider=scope,
                now_fn=lambda: __import__("datetime").datetime(2026, 12, 23),
            )
        self.assertEqual(gw.client.created, [("archive-cid", ["archives", "2026-12-23"])])
        self.assertEqual(gw.client.moved, [(["part1", "part2"], "date-cid")])
        self.assertEqual(result["action"], "archived")


if __name__ == "__main__":
    unittest.main()
