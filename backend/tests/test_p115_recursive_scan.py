"""Bounded scans use fake 115 clients and isolated in-memory databases."""

import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

try:
    from test_p115_extract_phase1 import _make_sqlite_session_factory
except ModuleNotFoundError:
    from tests.test_p115_extract_phase1 import _make_sqlite_session_factory

from app.api.deps import get_current_user
from app.api.services import p115_extract_service as api
from app.api.v1.p115_extract import router
from app.enums import StorageEnum
from app.models.p115_archive_ignore import P115ArchiveIgnore
from app.models.p115_extract_task import P115ExtractTask
from app.modules.p115_extract.adapter.gateway import P115Priority
from app.modules.p115_extract.adapter.governor import P115BudgetExceededError, P115CircuitOpenError
from app.modules.p115_extract.domain.volumes import RemoteFileEntry, group_remote_volumes
from app.modules.p115_extract.services._common import SETTINGS_CONFIG_KEY, write_config_json
from app.modules.p115_extract.services.archive_service import P115ArchiveService
from app.scheduler import FUNC_MAP
from app.scheduler import p115_extract_scheduler as scheduler


class TreeClient:
    def __init__(self):
        self.paths = {"0": "/", "10": "/最近接收", "20": "/最近接收/Kura"}
        self.children = {"0": ["10"], "10": ["20"]}
        self.files = {}
        self.calls = []
        self.failures = {}

    def add(self, parent, cid, name):
        self.paths[cid] = self.paths[parent].rstrip("/") + "/" + name
        self.children.setdefault(parent, []).append(cid)

    def archive(self, cid, name=None):
        name = name or f"pack-{cid}.zip"
        self.files.setdefault(cid, []).append(RemoteFileEntry(
            fid="file-" + cid + name, cid=cid, name=name,
            path=self.paths[cid].rstrip("/") + "/" + name, size=100,
        ))

    def call(self, kind, cid):
        self.calls.append((kind, cid))
        if (kind, cid) in self.failures:
            raise self.failures[(kind, cid)]

    def list_files(self, cid, offset=0, limit=115):
        self.call("files", cid)
        return self.files.get(cid, [])

    def list_folders(self, cid):
        self.call("folders", cid)
        ancestors = [(key, path) for key, path in self.paths.items()
                     if path == "/" or path == self.paths[cid] or self.paths[cid].startswith(path + "/")]
        ancestors.sort(key=lambda pair: len(pair[1]))
        return {
            "cid": cid,
            "breadcrumbs": [{"cid": key, "name": path.rsplit("/", 1)[-1]} for key, path in ancestors],
            "folders": [{"fid": key, "cid": key, "name": self.paths[key].rsplit("/", 1)[-1]}
                        for key in self.children.get(cid, [])],
        }


class Gateway:
    def __init__(self, client):
        self.client = client
        self.priorities = []

    def execute(self, priority, operation):
        self.priorities.append(priority)
        return operation(self.client)


class RecursiveScanTests(unittest.TestCase):
    def setUp(self):
        self.sessions, self.scope = _make_sqlite_session_factory()
        self.addCleanup(self.sessions.kw["bind"].dispose)
        self.client = TreeClient()
        self.gateway = Gateway(self.client)
        self.service = P115ArchiveService(gateway=self.gateway, session_provider=self.scope)
        self.storage = {"mount_mapping": {"p115_cid": "20", "p115_path": "/最近接收/Kura"}}
        self.config(StorageEnum.P115.value, self.storage)
        notification = patch("app.modules.p115_extract.services.archive_service._notify")
        notification.start()
        self.addCleanup(notification.stop)

    def config(self, key, value):
        with self.scope() as db:
            write_config_json(db, key, value)

    def nested(self):
        parent = "20"
        for depth in range(1, 7):
            cid = str(20 + depth)
            self.client.add(parent, cid, f"level{depth}")
            parent = cid
        for cid in [str(value) for value in range(20, 27)]:
            self.client.archive(cid)

    def test_depth_zero_scans_only_current_directory(self):
        self.nested()
        result = self.service.scan_enabled_sources(max_depth=0)
        self.assertEqual((result["created"], result["scanned_sources"]), (1, 1))
        self.assertEqual(self.client.calls, [("files", "20")])

    def test_depth_one_scans_immediate_children(self):
        self.nested()
        result = self.service.scan_enabled_sources(max_depth=1)
        self.assertEqual((result["created"], result["scanned_sources"]), (2, 2))
        self.assertNotIn(("files", "22"), self.client.calls)

    def test_depth_three_and_bfs_output_directory(self):
        self.nested()
        self.client.add("20", "sibling", "sibling")
        self.client.archive("sibling")
        result = self.service.scan_enabled_sources(max_depth=3)
        self.assertEqual((result["created"], result["scanned_sources"]), (5, 5))
        self.assertEqual([cid for kind, cid in self.client.calls if kind == "files"],
                         ["20", "21", "sibling", "22", "23"])
        with self.scope() as db:
            task = db.query(P115ExtractTask).filter(P115ExtractTask.cid == "23").one()
            self.assertEqual(task.output_cid, "23")
            self.assertTrue(task.output_path.startswith(self.client.paths["23"] + "/"))

    def test_depth_is_clamped_to_zero_and_five(self):
        self.nested()
        self.assertEqual(self.service.scan_enabled_sources(max_depth=-9)["scanned_sources"], 1)
        self.assertEqual(self.service.scan_enabled_sources(max_depth=99)["scanned_sources"], 6)
        self.assertNotIn(("files", "26"), self.client.calls)

    def test_archive_and_failed_directory_cids_and_paths_are_pruned(self):
        for cid, name in (("a", "archive"), ("f", "failed"), ("ok", "archive-copy")):
            self.client.add("20", cid, name)
            self.client.add(cid, cid + "-child", "nested")
            self.client.archive(cid)
            self.client.archive(cid + "-child")
        self.storage.update({
            "default_archive_dir": {"cid": "a", "path": "/old-archive"},
            "default_failed_dir": {"cid": "stale-failed-id", "path": "/最近接收//Kura/failed/"},
        })
        self.config(StorageEnum.P115.value, self.storage)
        result = self.service.scan_enabled_sources(max_depth=3)
        self.assertEqual(result["created"], 2)
        for kind, cid in self.client.calls:
            self.assertNotIn(cid, ["a", "a-child", "f", "f-child"])

    def test_starting_inside_excluded_subtree_makes_no_remote_calls(self):
        self.storage["default_archive_dir"] = {"cid": "a", "path": "/最近接收/Kura/archive"}
        self.storage["default_failed_dir"] = {"cid": "f", "path": "/最近接收/Kura/failed"}
        self.config(StorageEnum.P115.value, self.storage)
        for cid, path in (("a", "/moved"), ("child", "/最近接收/Kura/archive/day"),
                          ("f", "/moved-failed"), ("child", "/最近接收/Kura/failed/day")):
            result = self.service.scan_directory(cid=cid, source_path=path, max_depth=3)
            self.assertEqual(result["scanned_sources"], 0)
        self.assertEqual(self.client.calls, [])

    def test_unset_root_exclusions_do_not_block_root_scan(self):
        self.storage.update(default_archive_dir={"cid": "0", "path": "/"}, default_failed_dir={"cid": "", "path": ""})
        self.config(StorageEnum.P115.value, self.storage)
        self.client.archive("0")
        result = self.service.scan_directory(cid="0", source_path="/", max_depth=0)
        self.assertEqual(result["created"], 1)

    def test_remote_breadcrumbs_prune_moved_excluded_subtree(self):
        self.client.add("20", "a", "archive")
        self.client.add("a", "child", "nested")
        self.client.archive("child")
        self.storage["default_archive_dir"] = {"cid": "a", "path": "/old-archive"}
        self.config(StorageEnum.P115.value, self.storage)
        result = self.service.scan_directory(cid="child", source_path="/stale-path", max_depth=3)
        self.assertEqual(result["created"], 0)
        self.assertNotIn(("files", "child"), self.client.calls)

    def test_relative_or_parent_traversal_paths_are_rejected(self):
        for path in ("最近接收/Kura", "/missing/.."):
            result = self.service.scan_configured_sources(path=path)
            self.assertTrue(result["error"])
        self.assertEqual(self.client.calls, [])

    def test_directory_limit_and_cycles(self):
        for index in range(40):
            self.client.add("20", f"child-{index}", f"child-{index}")
        self.client.children["20"] += ["20", "child-0"]
        result = self.service.scan_enabled_sources(max_depth=3)
        self.assertEqual(result["scanned_sources"], 30)
        self.assertTrue(result["truncated"])
        visited = [cid for kind, cid in self.client.calls if kind == "files"]
        self.assertEqual(len(visited), len(set(visited)))
        self.client.calls.clear()
        result = self.service.scan_enabled_sources(max_depth=3, max_dirs=2)
        self.assertEqual(result["scanned_sources"], 2)
        self.assertTrue(result["truncated"])

    def test_exact_limit_with_no_remaining_directories_is_not_truncated(self):
        self.client.add("20", "21", "child")
        result = self.service.scan_enabled_sources(max_depth=1, max_dirs=2)
        self.assertFalse(result["truncated"])

    def test_existing_ignored_and_waiting_volumes_statistics(self):
        self.client.archive("20", "ignored.zip")
        self.client.archive("20", "incomplete.part2.rar")
        identity = group_remote_volumes(self.client.files["20"][:1])[0].identity
        with self.scope() as db:
            db.add(P115ArchiveIgnore(identity=identity))
        result = self.service.scan_enabled_sources()
        self.assertEqual((result["created"], result["ignored"], result["waiting_volumes"]), (1, 1, 1))
        self.assertEqual(self.service.scan_enabled_sources()["created"], 0)

    def test_circuit_and_budget_abort_with_partial_statistics_and_priority(self):
        for exception in (P115CircuitOpenError, P115BudgetExceededError):
            for operation, cid in (("files", "21"), ("folders", "21")):
                with self.subTest(exception=exception, operation=operation):
                    client = TreeClient()
                    client.add("20", "21", "child")
                    client.archive("20", exception.__name__ + operation + ".zip")
                    client.failures[(operation, cid)] = exception("scan paused")
                    gateway = Gateway(client)
                    service = P115ArchiveService(gateway=gateway, session_provider=self.scope)
                    result = service.scan_enabled_sources(max_depth=3, priority=P115Priority.P0Interactive)
                    self.assertEqual((result["scanned_sources"], result["created"]), (1, 1))
                    self.assertEqual(result["error"], "scan paused")
                    self.assertEqual(len(gateway.priorities), len(client.calls))
                    self.assertTrue(all(p == P115Priority.P0Interactive for p in gateway.priorities))

    def test_configured_target_precedence_and_default_depth(self):
        self.config(SETTINGS_CONFIG_KEY, {"scan_dir": {"cid": "custom", "path": "/custom"}, "scan_max_depth": 1})
        with patch.object(self.service, "scan_directory", return_value={}) as scan:
            self.service.scan_configured_sources()
            self.assertEqual((scan.call_args.kwargs["cid"], scan.call_args.kwargs["max_depth"]), ("custom", 1))
            self.service.scan_configured_sources(cid="0", path="/", max_depth=0)
            self.assertEqual((scan.call_args.kwargs["cid"], scan.call_args.kwargs["max_depth"]), ("0", 0))
            self.config(SETTINGS_CONFIG_KEY, {"scan_dir": {"cid": "", "path": ""}})
            self.service.scan_configured_sources()
            self.assertEqual((scan.call_args.kwargs["cid"], scan.call_args.kwargs["max_depth"]), ("20", 3))
            self.config(SETTINGS_CONFIG_KEY, {"scan_dir": {"path": "/最近接收/Kura"}, "scan_max_depth": 99})
            self.service.scan_configured_sources()
            self.assertEqual((scan.call_args.kwargs["cid"], scan.call_args.kwargs["max_depth"]), ("20", 5))

    def test_cid_only_uses_breadcrumb_path(self):
        with patch.object(self.service, "scan_directory", return_value={}) as scan:
            self.service.scan_configured_sources(cid="20")
            self.assertEqual(scan.call_args.kwargs["source_path"], "/最近接收/Kura")

    def test_root_path_resolution_makes_no_request(self):
        self.assertEqual(self.service.resolve_scan_path("/"), ("0", "/"))
        self.assertEqual(self.client.calls, [])

    def test_settings_save_normalizes_scan_fields_and_clear(self):
        with self.scope() as db:
            default = api.get_settings(db)["data"]
            self.assertEqual(default["scan_dir"], {"cid": "", "name": "", "path": ""})
            self.assertEqual(default["scan_max_depth"], 3)
            saved = api.save_settings({"scan_dir": {"cid": "20", "name": "Kura", "path": "/最近接收/Kura"}, "scan_max_depth": 99}, db)["data"]
            self.assertEqual(saved["scan_max_depth"], 5)
            self.assertEqual(api.get_settings(db)["data"], saved)
            cleared = api.save_settings({"scan_dir": {}, "scan_max_depth": -1}, db)["data"]
            self.assertEqual(cleared["scan_dir"]["cid"], "")
            self.assertEqual(cleared["scan_max_depth"], 0)

    def test_post_scan_explicit_target_path_cid_depth_and_empty_bodies(self):
        app = FastAPI()
        app.include_router(router, prefix="/api/v1/p115-extract")
        app.dependency_overrides[get_current_user] = lambda: object()
        self.config(SETTINGS_CONFIG_KEY, {"scan_dir": {"cid": "20", "path": "/最近接收/Kura"}, "scan_max_depth": 1})
        with TestClient(app) as client, patch.object(api, "p115ArchiveService", self.service), patch.object(api, "wake_extract_poller") as wake, patch.object(self.service, "scan_directory", return_value={"scanned_sources": 2, "created": 1}) as scan:
            cases = [
                ({"json": {"cid": "0", "path": "/", "max_depth": 99}}, "0", "/", 5),
                ({"json": {"path": "/最近接收/Kura", "max_depth": 0}}, "20", "/最近接收/Kura", 0),
                ({"json": {"cid": "20", "max_depth": -2}}, "20", "/最近接收/Kura", 0),
                ({"json": {}}, "20", "/最近接收/Kura", 1),
                ({"content": "null"}, "20", "/最近接收/Kura", 1),
                ({}, "20", "/最近接收/Kura", 1),
            ]
            for kwargs, cid, path, depth in cases:
                with self.subTest(kwargs=kwargs):
                    response = client.post("/api/v1/p115-extract/scan", **kwargs)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["code"], 0)
                    scan.assert_called_with(cid=cid, source_path=path, max_depth=depth, priority=P115Priority.P0Interactive)
            self.assertEqual(wake.call_count, len(cases))
            self.config(SETTINGS_CONFIG_KEY, {})
            client.post("/api/v1/p115-extract/scan")
            scan.assert_called_with(cid="20", source_path="/最近接收/Kura", max_depth=3, priority=P115Priority.P0Interactive)

    def test_api_preserves_partial_results_and_wakes_on_error(self):
        with patch.object(api, "p115ArchiveService", self.service), patch.object(api, "wake_extract_poller") as wake:
            with patch.object(self.service, "scan_configured_sources", return_value={"scanned_sources": 2, "created": 1, "error": "budget"}):
                result = api.scan_sources()
                self.assertEqual(result["code"], 1)
                self.assertEqual(result["data"]["scanned_sources"], 2)
                wake.assert_called_once()

    def test_scheduler_explicit_path_depth_resolution_and_wake(self):
        self.client.archive("20")
        with patch.object(scheduler, "p115ArchiveService", self.service), patch.object(scheduler, "wake_extract_poller") as wake:
            result = scheduler.p115_cloud_scan.__wrapped__(scan_path="/最近接收/Kura", max_depth=2)
            self.assertEqual((result["scanned_sources"], result["count"]), (1, 1))
            self.assertIn("扫描 1 个目录", result["message"])
            self.assertIn("未触发目录上限", result["message"])
            wake.assert_called_once()
        self.assertEqual(self.client.calls[:2], [("folders", "0"), ("folders", "10")])
        self.assertTrue(all(p == P115Priority.P2Background for p in self.gateway.priorities))

    def test_scheduler_missing_path_reports_error_without_scanning_root(self):
        self.client.archive("0")
        with patch.object(scheduler, "p115ArchiveService", self.service), patch.object(scheduler, "wake_extract_poller") as wake:
            result = scheduler.p115_cloud_scan.__wrapped__(scan_path="/missing", max_depth=2)
            self.assertIn("不存在", result["error"])
            self.assertEqual(result["scanned_sources"], 0)
            self.assertFalse(any(kind == "files" for kind, _ in self.client.calls))
            wake.assert_not_called()

    def test_scheduler_default_policy_and_explicit_depth_clamping(self):
        self.config(SETTINGS_CONFIG_KEY, {"scan_dir": {"path": "/最近接收/Kura"}, "scan_max_depth": 4})
        with patch.object(scheduler, "p115ArchiveService", self.service), patch.object(self.service, "scan_directory", return_value={"created": 0, "truncated": True}) as scan:
            result = scheduler.p115_cloud_scan.__wrapped__()
            self.assertEqual((scan.call_args.kwargs["cid"], scan.call_args.kwargs["max_depth"]), ("20", 4))
            self.assertIn("上限", result["message"])
            scheduler.p115_cloud_scan.__wrapped__(max_depth=99)
            self.assertEqual(scan.call_args.kwargs["max_depth"], 5)
            scheduler.p115_cloud_scan.__wrapped__(max_depth=-1)
            self.assertEqual(scan.call_args.kwargs["max_depth"], 0)

    def test_resolution_governor_errors_stop_without_root_fallback(self):
        for exception in (P115BudgetExceededError, P115CircuitOpenError):
            with self.subTest(exception=exception):
                self.client.calls.clear()
                self.client.failures[("folders", "10")] = exception("paused")
                result = self.service.scan_configured_sources(path="/最近接收/Kura")
                self.assertEqual(result["error"], "paused")
                self.assertFalse(any(kind == "files" for kind, _ in self.client.calls))

    def test_scheduler_registers_optional_scan_arguments(self):
        meta = next(item for item in FUNC_MAP if item["func_name"] == "p115_cloud_scan")
        self.assertEqual([item["key"] for item in meta["func_args_rule"]], ["scan_path", "max_depth"])
        self.assertTrue(all(not item["require"] for item in meta["func_args_rule"]))
