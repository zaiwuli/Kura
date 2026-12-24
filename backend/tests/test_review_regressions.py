"""Regression coverage for the consolidated P0 and P1 review fixes."""

import ast
import io
import ipaddress
import json
import os
import runpy
import tempfile
import threading
import unittest
from queue import Queue
from contextlib import contextmanager, nullcontext, redirect_stderr
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

try:
    import p115_sqlite_compat  # noqa: F401
except ModuleNotFoundError:
    from tests import p115_sqlite_compat  # noqa: F401

from fastapi import FastAPI
from fastapi.testclient import TestClient
from jinja2.exceptions import SecurityError
from jose import jwt
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user
from app.api.services import article_service, config_service, p115_extract_service, task_service, user_service
from app.api.v1 import img_proxy, p115_extract, user as user_router
from app.core import database, security
from app.core.database import Base, get_db
from app.core.secret_box import is_encrypted_secret
from app.enums import DownloadClientEnum, PusherEnum, StorageEnum, SystemConfigEnum
from app.models.config import Config
from app.models.p115_extract_task import P115ExtractTask
from app.models.p115_operation_journal import P115OperationJournal
from app.models.user import User
from app.modules.crawler.library import Library
from app.modules.downloadclient import download_watch as watch
from app.modules.notification.manager import PushManager
from app.modules.p115_extract.adapter.client import P115ClientAdapter, P115RemoteError
from app.modules.p115_extract.adapter.governor import P115BudgetExceededError, P115CircuitOpenError
from app.modules.p115_extract.services import archive_service, extract_poller, retention
from app.modules.p115_extract.services._common import PASSWORDS_CONFIG_KEY, SETTINGS_CONFIG_KEY, load_passwords
from app.schemas.filter import FilterForm


class DatabaseCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool
        )
        Base.metadata.create_all(self.engine, tables=[
            Config.__table__, User.__table__, P115ExtractTask.__table__, P115OperationJournal.__table__,
        ])
        self.Session = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.depth = 0
        self.max_depth = 0

    def tearDown(self):
        self.engine.dispose()

    @contextmanager
    def scope(self):
        self.depth += 1
        self.max_depth = max(self.depth, self.max_depth)
        session = self.Session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
            self.depth -= 1

    def config(self, key, value):
        with self.scope() as db:
            row = db.query(Config).filter(Config.key == key).first()
            if row:
                row.content = json.dumps(value)
            else:
                db.add(Config(key=key, content=json.dumps(value)))

    def task(self, status="cloud_running", **kwargs):
        with self.scope() as db:
            values = dict(identity=f"task-{db.query(P115ExtractTask).count()}", status=status,
                          file_name="bundle.rar", cid="source", fid="file", pickcode="pick",
                          output_cid="output", output_path="/output")
            values.update(kwargs)
            row = P115ExtractTask(**values)
            db.add(row)
            db.flush()
            return row.id

    def service(self, now=None):
        self.client = Mock()
        gateway = SimpleNamespace(execute=lambda _priority, fn: fn(self.client))
        return archive_service.P115ArchiveService(
            gateway=gateway, session_provider=self.scope,
            now_fn=lambda: now or datetime(2026, 12, 24, tzinfo=timezone.utc),
        )


class ExtractTaskTests(DatabaseCase):
    def test_active_and_running_aliases_exclude_only_terminal_tasks(self):
        active = ["discovered", "waiting_volumes", "need_password", "cloud_queued",
                  "cloud_running", "cloud_retry_wait"]
        for status in [*active, "completed", "failed", "cancelled"]:
            self.task(status)
        with self.scope() as db:
            for status in ("active", "running"):
                result = p115_extract_service.list_tasks(db, status=status)["data"]
                self.assertEqual(result["total"], len(active))
                self.assertEqual({row["status"] for row in result["items"]}, set(active))
            self.assertEqual(p115_extract_service.list_tasks(db, status="failed")["data"]["total"], 1)
            self.assertEqual(p115_extract_service.list_tasks(db, status="all")["data"]["total"], 9)

    def test_retry_password_is_encrypted_deduplicated_and_tried_first(self):
        self.config(PASSWORDS_CONFIG_KEY, ["wrong", "manual-password", "wrong"])
        tid = self.task("need_password", error_code="990009", error_message="password required",
                        next_poll_at=datetime.now(timezone.utc))
        service = self.service()
        self.assertTrue(service.retry_task(tid, password=" manual-password ")["ok"])
        with self.scope() as db:
            row = db.get(P115ExtractTask, tid)
            self.assertEqual((row.status, row.error_code, row.error_message, row.next_poll_at),
                             ("discovered", "", "", None))
            self.assertEqual(load_passwords(db), ["manual-password", "wrong"])
            stored = json.loads(db.query(Config).filter(Config.key == PASSWORDS_CONFIG_KEY).one().content)
            self.assertTrue(all(is_encrypted_secret(item) for item in stored["items"]))
        self.client.ensure_folder_path.return_value = "target"
        self.client.start_cloud_extract.return_value = {"extract_id": "extract"}
        service.start_cloud_extract_task(tid)
        self.assertEqual(self.client.start_cloud_extract.call_args.args[-1], "manual-password")

    def test_retry_without_password_preserves_password_book(self):
        self.config(PASSWORDS_CONFIG_KEY, ["existing"])
        tid = self.task("failed")
        self.assertTrue(self.service().retry_task(tid)["ok"])
        with self.scope() as db:
            self.assertEqual(load_passwords(db), ["existing"])

    def test_retry_api_accepts_password_empty_object_null_and_no_body(self):
        app = FastAPI()
        app.include_router(p115_extract.router)
        app.dependency_overrides[get_current_user] = lambda: object()
        with TestClient(app) as client, patch.object(p115_extract_service, "p115ArchiveService") as service:
            service.retry_task.return_value = {"ok": True}
            for kwargs, expected in (({"json": {"password": "abc"}}, "abc"),
                                     ({"json": {}}, None), ({"content": "null"}, None), ({}, None)):
                with self.subTest(kwargs=kwargs):
                    response = client.post("/tasks/123/retry", **kwargs)
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["code"], 0)
                    service.retry_task.assert_called_with(123, password=expected)

    def test_post_process_failure_does_not_stop_next_task_or_notifications(self):
        first, second = self.task(), self.task()
        service = self.service()
        self.client.poll_cloud_extract.return_value = {"status": "completed"}
        with patch.object(service, "_post_process_cloud", side_effect=RuntimeError("move failed")) as post, \
                patch.object(archive_service, "_notify") as notify:
            self.assertEqual(service.poll_active_tasks(), {"started": 0, "completed": 2, "failed": 0})
        self.assertEqual(post.call_count, 2)
        self.assertEqual(notify.call_count, 2)
        with self.scope() as db:
            self.assertEqual([db.get(P115ExtractTask, tid).status for tid in (first, second)],
                             ["completed", "completed"])

    def test_cloud_failure_move_error_still_persists_without_nested_session(self):
        tid = self.task()
        self.config(SETTINGS_CONFIG_KEY, {"failure_policy": "move_to_failed"})
        self.config(StorageEnum.P115.value, {"default_failed_dir": {"cid": "failed"}})
        service = self.service()
        self.client.poll_cloud_extract.return_value = {"status": "failed", "error_code": "bad",
                                                       "error_message": "cloud failed"}
        self.client.ensure_folder_path.return_value = "failed-folder"
        self.client.move_files.side_effect = OSError("network")
        self.assertEqual(service.poll_active_tasks()["failed"], 1)
        self.assertEqual(self.max_depth, 1)
        with self.scope() as db:
            row = db.get(P115ExtractTask, tid)
            self.assertEqual((row.status, row.error_code, row.error_message, row.next_poll_at),
                             ("failed", "bad", "cloud failed", None))

    def test_poll_normalizes_naive_due_dates_for_start_and_running_tasks(self):
        now = datetime(2026, 12, 24, 10, tzinfo=timezone(timedelta(hours=8)))
        due = datetime(2026, 12, 24, 1)
        start_id = self.task("cloud_retry_wait", next_poll_at=due)
        self.task("cloud_running", next_poll_at=due)
        self.task("cloud_running", next_poll_at=now.replace(tzinfo=None) + timedelta(days=1))
        service = self.service(now)
        self.client.poll_cloud_extract.return_value = {"status": "running"}
        with patch.object(service, "start_cloud_extract_task", return_value={"status": "cloud_running"}) as start:
            self.assertEqual(service.poll_active_tasks()["started"], 0)
            start.assert_not_called()
            with self.scope() as db:
                db.query(P115ExtractTask).filter_by(status="cloud_running").update({"status": "completed"})
            self.assertEqual(service.poll_active_tasks()["started"], 1)
            self.assertEqual(start.call_args.args[0], start_id)
        self.assertEqual(self.client.poll_cloud_extract.call_count, 1)

    def test_poll_accepts_naive_clock_with_aware_task(self):
        now = datetime(2026, 12, 24, 1)
        self.task(next_poll_at=now.replace(tzinfo=timezone.utc))
        service = self.service(now)
        self.client.poll_cloud_extract.return_value = {"status": "running"}
        self.assertEqual(service.poll_active_tasks()["failed"], 0)
        self.client.poll_cloud_extract.assert_called_once()

    def test_retention_delay_defaults_to_seven_and_preserves_zero(self):
        service = self.service()
        for settings, expected in (({}, 7), ({"delay_delete_days": None}, 7),
                                   ({"delay_delete_days": 0}, 0), ({"delay_delete_days": 3}, 3)):
            with self.subTest(settings=settings):
                self.config(SETTINGS_CONFIG_KEY, {"flatten_single_dir": False, **settings})
                with patch.object(archive_service, "apply_source_retention", return_value={}) as apply:
                    service._post_process_cloud(task_id=1, identity="a", file_name="a.rar", fid="f",
                                                cid="c", size_bytes=0, sha1="", output_cid="o", output_path="/o")
                self.assertEqual(apply.call_args.kwargs["delay_delete_days"], expected)

    def test_unconfigured_or_same_archive_directory_never_calls_remote(self):
        service = self.service()
        for archive_cid, archive_path in (("", ""), ("0", "/"), (" 0 ", " / "), ("source", "/archives")):
            with self.subTest(cid=archive_cid, path=archive_path):
                result = retention.apply_source_retention(
                    gateway=service.gateway, task_id=1, identity="archive", file_name="a.rar",
                    fid="f", cid="source", archive_cid=archive_cid, archive_path=archive_path,
                    session_provider=self.scope,
                )
                self.assertEqual(result["action"], "skipped")
        self.assertEqual(self.client.mock_calls, [])
        with self.scope() as db:
            self.assertEqual(db.query(P115OperationJournal).one().state, "skipped")

    def test_post_process_without_archive_config_never_creates_date_folder(self):
        self.config(SETTINGS_CONFIG_KEY, {"flatten_single_dir": False})
        service = self.service()
        result = service._post_process_cloud(task_id=1, identity="no-archive", file_name="a.rar",
                                            fid="f", cid="source", size_bytes=0, sha1="",
                                            output_cid="out", output_path="/out")
        self.assertEqual(result["action"], "skipped")
        self.assertEqual(self.client.mock_calls, [])


class CloudQueueTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.now = datetime(2026, 12, 24, tzinfo=timezone.utc)
        self.svc = self.service(self.now)
        self.client.ensure_folder_path.return_value = "target"
        self.client.start_cloud_extract.return_value = {"extract_id": "ext"}
        self.notify = self.enterContext(patch.object(archive_service, "_notify"))

    def test_future_running_and_queued_block_direct_and_scheduled_starts(self):
        waiting = self.task("discovered")
        for state in ("cloud_running", "cloud_queued"):
            with self.subTest(state=state):
                active = self.task(state, next_poll_at=self.now + timedelta(seconds=42))
                if state == "cloud_running":
                    self.assertEqual(self.svc.next_poll_delay(), 42)
                self.assertEqual(self.svc.poll_active_tasks()["started"], 0)
                self.assertEqual(self.svc.start_cloud_extract_task(waiting)["status"], "busy")
                self.assertEqual(self.svc.start_cloud_extract_task(active)["status"], "busy")
                self.assertFalse(self.svc.retry_task(active)["ok"])
                self.assertTrue(self.svc.cancel_task(active)["ok"])
        self.assertEqual(self.client.mock_calls, [])

    def test_poll_then_start_one_in_id_order_after_each_release(self):
        active = self.task()
        self.task("cancelled")
        self.task("cloud_retry_wait", next_poll_at=self.now + timedelta(minutes=1))
        for state in ("completed", "failed", "need_password", "cloud_retry_wait"):
            with self.subTest(state=state):
                self.client.reset_mock()
                if state == "cloud_retry_wait":
                    self.client.poll_cloud_extract.side_effect = P115RemoteError("retry", code="51012")
                else:
                    self.client.poll_cloud_extract.return_value = {"status": state}
                with self.scope() as db:
                    db.get(P115ExtractTask, active).next_poll_at = self.now
                first = self.task("discovered", pickcode="first")
                last = self.task("discovered", pickcode="last")
                with patch.object(self.svc, "_post_process_cloud"):
                    self.assertEqual(self.svc.poll_active_tasks()["started"], 1)
                self.client.poll_cloud_extract.assert_called_once()
                self.client.start_cloud_extract.assert_called_once_with("first", "target", "")
                with self.scope() as db:
                    self.assertEqual(db.get(P115ExtractTask, active).status, state)
                    self.assertEqual(db.get(P115ExtractTask, first).status, "cloud_running")
                    self.assertEqual(db.get(P115ExtractTask, last).status, "discovered")
                self.svc.cancel_task(last)
                active = first

    def test_start_exception_releases_slot_for_due_retry(self):
        first = self.task("discovered")
        self.task("cloud_retry_wait", next_poll_at=self.now, pickcode="retry")
        self.client.start_cloud_extract.side_effect = [RuntimeError("broken"), {"extract_id": "ext"}]
        self.assertEqual(self.svc.poll_active_tasks()["failed"], 1)
        with self.scope() as db:
            self.assertEqual(db.get(P115ExtractTask, first).status, "failed")
        self.assertEqual(self.svc.poll_active_tasks()["started"], 1)
        self.assertEqual(self.client.start_cloud_extract.call_args.args[0], "retry")

    def test_concurrent_scheduler_cannot_repeat_poll_or_start(self):
        self.task()
        waiting = self.task("discovered")
        entered, release = threading.Event(), threading.Event()

        def poll(_):
            entered.set()
            release.wait(5)
            return {"status": "running"}

        self.client.poll_cloud_extract.side_effect = poll
        worker = threading.Thread(target=self.svc.poll_active_tasks)
        worker.start()
        try:
            self.assertTrue(entered.wait(3))
            self.assertEqual(self.svc.poll_active_tasks()["started"], 0)
            self.assertEqual(self.svc.start_cloud_extract_task(waiting)["status"], "busy")
        finally:
            release.set()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.client.poll_cloud_extract.assert_called_once()
        self.client.start_cloud_extract.assert_not_called()

    def test_cd2_refresh_after_retention_isolated_from_completion(self):
        self.config(StorageEnum.P115.value, {"mount_mapping": {"p115_path": "/", "cd2_root": "/115open"}})
        self.task(output_path="/接收/电影")
        self.client.poll_cloud_extract.return_value = {"status": "completed"}
        calls = []

        def refresh(path):
            calls.append(path)
            raise OSError("CD2 unavailable")

        with (
            patch.object(archive_service, "flatten_output_root", side_effect=lambda **kw: calls.append("flatten")),
            patch.object(archive_service, "apply_source_retention", side_effect=lambda **kw: calls.append("retain")),
            patch.object(watch, "refresh_cd2_path", side_effect=refresh),
        ):
            self.assertEqual(self.svc.poll_active_tasks()["completed"], 1)
        self.assertEqual(calls, ["flatten", "retain", "/115open/接收/电影"])
        self.notify.assert_called_once()
        self.assertIsNone(self.svc.next_poll_delay())


class ExtractPollerTests(unittest.TestCase):
    def setUp(self):
        self.waits = Queue()
        waits = self.waits

        class ObservedEvent(threading.Event):
            def wait(self, timeout=None):
                waits.put(timeout)
                return super().wait(timeout)

        self.enterContext(patch.object(extract_poller, "_wake", ObservedEvent()))
        self.service = self.enterContext(patch.object(extract_poller, "p115ArchiveService"))
        self.service.gateway.governor.status.return_value = {"circuit_open": False}
        self.addCleanup(extract_poller.stop_extract_poller)

    def test_idle_wake_coalesces_and_returns_to_indefinite_wait(self):
        self.service.next_poll_delay.return_value = None
        extract_poller.start_extract_poller()
        extract_poller.start_extract_poller()
        self.assertIsNone(self.waits.get(timeout=3))
        self.service.next_poll_delay.assert_called_once()
        self.service.gateway.governor.status.assert_not_called()
        self.service.poll_active_tasks.assert_not_called()

        def finish():
            self.service.next_poll_delay.return_value = None
            for _ in range(10):
                extract_poller.wake_extract_poller()

        self.service.poll_active_tasks.side_effect = finish
        self.service.next_poll_delay.return_value = 0
        extract_poller.wake_extract_poller()
        self.assertIsNone(self.waits.get(timeout=3))
        self.assertIsNone(self.waits.get(timeout=3))
        self.service.poll_active_tasks.assert_called_once()
        self.assertEqual(self.service.next_poll_delay.call_count, 4)
        extract_poller.stop_extract_poller()
        self.assertFalse(extract_poller._thread.is_alive())

    def test_startup_resumes_after_interruptible_circuit_wait(self):
        self.service.next_poll_delay.side_effect = [0, 0, 17]
        governor = self.service.gateway.governor
        governor.status.return_value = {"circuit_open": True, "remaining_seconds": 7200}
        extract_poller.start_extract_poller()
        self.assertEqual(self.waits.get(timeout=3), 7200)
        self.service.poll_active_tasks.assert_not_called()
        governor.status.return_value = {"circuit_open": False}
        extract_poller.wake_extract_poller()
        self.assertEqual(self.waits.get(timeout=3), 17)
        self.service.poll_active_tasks.assert_called_once()

    def test_startup_due_and_bounded_delays(self):
        self.service.next_poll_delay.side_effect = [0, 0, 3600]
        extract_poller.start_extract_poller()
        self.assertEqual(self.waits.get(timeout=3), 5)
        self.service.poll_active_tasks.assert_called_once()
        extract_poller.wake_extract_poller()
        self.assertEqual(self.waits.get(timeout=3), 60)

    def test_api_wakes_after_scan_retry_password_and_circuit_reset(self):
        with (
            patch.object(p115_extract_service, "p115ArchiveService") as service,
            patch.object(p115_extract_service, "p115Gateway") as gateway,
            patch.object(p115_extract_service, "wake_extract_poller") as wake,
        ):
            service.scan_configured_sources.return_value = {"created": 0}
            service.retry_task.return_value = {"ok": False}
            p115_extract_service.scan_sources()
            p115_extract_service.retry_task(1)
            wake.assert_not_called()
            service.scan_configured_sources.return_value = {"created": 1}
            service.retry_task.return_value = {"ok": True}
            gateway.reset_circuit.return_value = {}
            p115_extract_service.scan_sources()
            p115_extract_service.retry_task(1)
            p115_extract_service.retry_task(1, "password")
            p115_extract_service.reset_circuit()
            self.assertEqual(wake.call_count, 4)


class HttpStatusTests(unittest.TestCase):
    def call_error(self, exc):
        raw = Mock()
        raw.fs_files.side_effect = exc
        with self.assertRaises(P115RemoteError) as caught:
            P115ClientAdapter("", raw_client=raw)._call("fs_files")
        return caught.exception.http_status

    def test_ids_timestamps_and_unrelated_three_digit_values_do_not_trip_circuit(self):
        for message in ("CID 140312345", "fid=42912345", "timestamp=1700405123", "CID=403", "file 401 missing"):
            with self.subTest(message=message):
                self.assertIsNone(self.call_error(RuntimeError(message)))

    def test_explicit_http_status_text_is_detected(self):
        for code in (401, 403, 405, 429):
            for message in (f"HTTP Error {code}: denied", f"HTTP/1.1 {code} denied", f"status code: {code}"):
                with self.subTest(message=message):
                    self.assertEqual(self.call_error(RuntimeError(message)), code)

    def test_structured_status_has_priority_and_non_risk_status_disables_text_fallback(self):
        for via_response in (True, False):
            for code in (401, 403, 405, 429, 500):
                exc = RuntimeError("HTTP 403 CID=429123")
                if via_response:
                    exc.response = SimpleNamespace(status_code=code)
                else:
                    exc.status_code = code
                with self.subTest(response=via_response, code=code):
                    self.assertEqual(self.call_error(exc), code if code != 500 else None)


class TriggerExtractTests(DatabaseCase):
    def setUp(self):
        super().setUp()
        self.config(StorageEnum.P115.value, {"mount_mapping": {
            "cd2_root": "/115open", "p115_cid": "10", "p115_path": "/source"}})

    def test_remote_governor_and_network_errors_remain_retryable(self):
        errors = [P115CircuitOpenError("open"), P115BudgetExceededError("budget"),
                  P115RemoteError("remote"), TimeoutError("timeout"), ConnectionError("network")]
        for exc in errors:
            with self.subTest(error=type(exc).__name__), patch.object(watch, "session_scope", self.scope), \
                    patch.object(archive_service.p115ArchiveService.gateway, "execute", side_effect=exc), \
                    patch.object(archive_service.p115ArchiveService, "poll_active_tasks") as poll:
                self.assertIs(watch._trigger_extract("/115open/sub"), False)
                poll.assert_not_called()

    def test_only_unconfigured_and_outside_mapping_are_skipped(self):
        with patch.object(watch, "session_scope", self.scope), \
                patch.object(archive_service.p115ArchiveService.gateway, "execute") as execute:
            self.assertEqual(watch._trigger_extract("/elsewhere"), "skipped")
            execute.assert_not_called()
            self.config(StorageEnum.P115.value, {})
            self.assertEqual(watch._trigger_extract("/115open"), "skipped")
            execute.assert_not_called()

    def test_database_failure_is_retryable(self):
        with patch.object(watch, "session_scope", side_effect=OSError("database temporarily down")):
            self.assertIs(watch._trigger_extract("/115open/sub"), False)

    def test_success_scans_only_resolved_directory_and_wakes_poller(self):
        with patch.object(watch, "session_scope", self.scope), \
                patch.object(archive_service.p115ArchiveService.gateway, "execute", return_value=("resolved", "/source/sub")), \
                patch.object(archive_service.p115ArchiveService, "scan_directory", return_value={"created": 1}) as scan, \
                patch.object(extract_poller, "wake_extract_poller") as wake:
            self.assertIs(watch._trigger_extract("/115open/sub"), True)
            self.assertEqual(scan.call_args.kwargs["cid"], "resolved")
            wake.assert_called_once()


class ArticleLinkTests(DatabaseCase):
    def test_fallback_skips_placeholders_and_ignores_unrelated_invalid_json(self):
        self.config(DownloadClientEnum.CLOUDDRIVE.value, {"save_paths": [
            {"path": "/downloads/{section}"}, {"path": "/downloads/{category}"},
            {"path": "/downloads/{publish_date}"}, {"path": "/downloads/{current_date}"}]})
        with self.scope() as db:
            db.add(Config(key="Unrelated", content="malformed json"))
        queried = Mock()
        with self.scope() as db:
            def query(model):
                if model is article_service.Rule:
                    return SimpleNamespace(all=lambda: [])
                queried(model)
                return db.query(model)

            with patch.object(article_service, "session_scope", return_value=nullcontext(SimpleNamespace(query=query))), \
                    patch.object(article_service.downloadManager, "download", return_value=(True, None)) as download, \
                    patch.object(article_service, "is_save_path_auto_extract", return_value=False), \
                    patch.object(article_service, "register_watch"):
                self.assertEqual(article_service.download_link("magnet:?x", "auto", "auto")["code"], 0)
            self.assertEqual(download.call_args.args[2], f"/downloads/{datetime.now().date()}")
            queried.assert_called_once_with(Config)

    def test_malformed_cd2_json_produces_clear_default_path_error(self):
        with self.scope() as db:
            db.add(Config(key=DownloadClientEnum.CLOUDDRIVE.value, content="{broken"))
        with self.scope() as db:
            def query(model):
                return SimpleNamespace(all=lambda: []) if model is article_service.Rule else db.query(model)
            with patch.object(article_service, "session_scope", return_value=nullcontext(SimpleNamespace(query=query))):
                result = article_service.download_link("magnet:?x", "auto", "auto")
        self.assertNotEqual(result["code"], 0)

    def test_explicit_false_overrides_directory_default(self):
        for explicit in (False, "false", "0"):
            with self.subTest(value=explicit), \
                    patch.object(article_service.downloadManager, "download", return_value=(True, None)), \
                    patch.object(article_service, "is_save_path_auto_extract", return_value=True), \
                    patch.object(article_service, "register_watch") as register:
                result = article_service.download_link("magnet:?x", "clouddrive", "/downloads", auto_extract=explicit)
                self.assertEqual(result["code"], 0)
                self.assertIs(register.call_args.kwargs["auto_extract"], False)

    def test_explicit_false_overrides_general_rule_default(self):
        rule = SimpleNamespace(website="ALL", section="ALL", save_path="/rule", regex="",
                               downloader="clouddrive", auto_extract=True)
        def query(model):
            if model is article_service.Rule:
                return SimpleNamespace(all=lambda: [rule])
            result = Mock()
            result.filter.return_value.first.return_value = None
            return result
        with patch.object(article_service, "session_scope", return_value=nullcontext(SimpleNamespace(query=query))), \
                patch.object(article_service.downloadManager, "download", return_value=(True, None)), \
                patch.object(article_service, "is_save_path_auto_extract", return_value=True), \
                patch.object(article_service, "register_watch") as register:
            self.assertEqual(article_service.download_link("magnet:?x", "auto", "auto", auto_extract=False)["code"], 0)
        self.assertIs(register.call_args.kwargs["auto_extract"], False)

    def test_directory_auto_extract_uses_strict_boolean_values(self):
        for value, expected in (("false", False), ("0", False), ("true", True),
                                ("1", True), (False, False), (True, True), ("other", False)):
            with self.subTest(value=value):
                cfg = {"save_paths": [{"path": "/downloads", "auto_extract": value}]}
                self.assertIs(watch.is_save_path_auto_extract("/downloads/sub", "clouddrive", cfg), expected)


class ImageProxyTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(img_proxy.router, prefix="/api/v1/img-proxy")
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        with img_proxy._CACHE_LOCK:
            img_proxy.IMAGE_CACHE.clear()
            img_proxy._CACHE_BYTES = 0
        self.url = "https://public.example/image.png"

    def test_cgnat_ipv4_and_mapped_ipv6_are_forbidden(self):
        for address in ("100.64.0.0", "100.127.255.255", "::ffff:100.64.1.2"):
            self.assertTrue(img_proxy._is_forbidden_ip(ipaddress.ip_address(address)))
        self.assertFalse(img_proxy._is_forbidden_ip(ipaddress.ip_address("100.128.0.1")))

    def test_svg_is_rejected(self):
        for content_type in ("image/svg+xml", "IMAGE/SVG+XML; charset=utf-8"):
            self.assertFalse(img_proxy._is_image_content_type(content_type))
        self.assertTrue(img_proxy._is_image_content_type("image/png"))

    def test_public_route_nosniff_on_origin_cache_and_304(self):
        response = Mock(ok=True, status_code=200, headers={"content-type": "image/png"})
        response.iter_content.return_value = iter([b"png-data"])
        with patch.object(img_proxy, "validate_public_image_url", side_effect=lambda url: url), \
                patch.object(img_proxy, "_get_with_redirect_guard", return_value=response) as fetch:
            first = self.client.get("/api/v1/img-proxy/", params={"url": self.url})
            second = self.client.get("/api/v1/img-proxy/", params={"url": self.url})
            third = self.client.get("/api/v1/img-proxy/", params={"url": self.url},
                                    headers={"if-none-match": first.headers["etag"]})
        self.assertEqual([first.status_code, second.status_code, third.status_code], [200, 200, 304])
        self.assertEqual(first.headers["x-cache"], "MISS")
        self.assertEqual(second.headers["x-cache"], "HIT")
        for result in (first, second, third):
            self.assertEqual(result.headers["x-content-type-options"], "nosniff")
        fetch.assert_called_once()

    def test_network_failure_response_does_not_reveal_exception(self):
        with patch.object(img_proxy, "validate_public_image_url", side_effect=lambda url: url), \
                patch.object(img_proxy, "_get_with_redirect_guard", side_effect=img_proxy.requests.RequestException("private-token-value")):
            response = self.client.get("/api/v1/img-proxy/", params={"url": self.url})
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.text, "Image fetch failed")


class NotificationTests(unittest.TestCase):
    def test_sandbox_blocks_attribute_access(self):
        manager = PushManager()
        self.addCleanup(manager._shutdown_executor)
        sender = SimpleNamespace(name="unsafe", conf={"template": "{{ ''.__class__.__mro__[1].__subclasses__() }}"})
        with self.assertRaises(SecurityError):
            manager._build_message(sender, {})

    def test_bad_template_does_not_interrupt_other_channels(self):
        manager = PushManager()
        self.addCleanup(manager._shutdown_executor)
        bad = SimpleNamespace(name="bad", conf={"enable": True, "template": "{{ ''.__class__.__mro__ }}"})
        good = SimpleNamespace(name="good", conf={"enable": True, "template": "Hello {{ name }}"})
        manager.senders = [bad, good]
        with patch.object(manager, "_submit_dispatch") as dispatch:
            manager.send_event("download", {"name": "reader"})
        dispatch.assert_called_once_with(good, "Hello reader", None)


class ResetTokenTests(DatabaseCase):
    def issue(self, db):
        output = io.StringIO()
        with redirect_stderr(output):
            token = user_service.issue_reset_token(db)
        self.assertIn(token, output.getvalue())
        return token

    def test_reset_token_has_jti_and_is_consumed_once_across_sessions(self):
        with self.scope() as db:
            db.add(User(username="first", hashed_password="hash"))
            token = self.issue(db)
        payload = jwt.decode(token, security.SECRET_KEY, algorithms=[security.ALGORITHM])
        self.assertTrue(payload["jti"])
        with self.scope() as db:
            self.assertEqual(user_service.clear_user(db, token)["code"], 0)
        with self.scope() as db:
            db.add(User(username="replacement", hashed_password="hash"))
        with self.scope() as db:
            self.assertNotEqual(user_service.clear_user(db, token)["code"], 0)
            self.assertEqual(db.query(User).one().username, "replacement")

    def test_new_token_invalidates_previous_and_legacy_token_is_rejected(self):
        with self.scope() as db:
            previous = self.issue(db)
            current = self.issue(db)
            legacy = security.create_access_token({"sub": "del_action"})
            self.assertNotEqual(user_service.clear_user(db, previous)["code"], 0)
            self.assertNotEqual(user_service.clear_user(db, legacy)["code"], 0)
            self.assertEqual(user_service.clear_user(db, current)["code"], 0)

    def test_reset_endpoint_writes_only_to_stderr_and_response_omits_token(self):
        app = FastAPI()
        app.include_router(user_router.router)
        def get_test_db():
            with self.scope() as db:
                yield db
        app.dependency_overrides[get_db] = get_test_db
        output = io.StringIO()
        with TestClient(app) as client, redirect_stderr(output), patch("builtins.print", wraps=print) as printer:
            response = client.get("/reset-token")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("jti", response.text)
        self.assertTrue(output.getvalue())
        self.assertEqual(printer.call_args.kwargs, {"file": output, "flush": True})


class ConfigurationTests(DatabaseCase):
    def test_delete_option_reloads_all_relevant_managers(self):
        cases = ((DownloadClientEnum.CLOUDDRIVE.value, config_service.downloadManager),
                 (PusherEnum.TELEGRAM.value, config_service.pushManager),
                 (SystemConfigEnum.SYSTEM_CONFIG.value, config_service.config_manager),
                 (StorageEnum.P115.value, config_service.p115Gateway))
        for key, manager in cases:
            with self.subTest(key=key):
                self.config(key, {"enable": True})
                with self.scope() as db, patch.object(manager, "reload") as reload:
                    self.assertEqual(config_service.delete_option(key, db)["code"], 0)
                    if manager in (config_service.config_manager, config_service.p115Gateway):
                        reload.assert_called_once_with({})
                    else:
                        reload.assert_called_once_with(key, {})
                with self.scope() as db:
                    self.assertIsNone(db.query(Config).filter(Config.key == key).first())

    def test_get_option_preserves_real_token_for_settings_form(self):
        self.config(DownloadClientEnum.CLOUDDRIVE.value, {"token": "real-token"})
        with self.scope() as db:
            self.assertEqual(config_service.get_option(DownloadClientEnum.CLOUDDRIVE.value, db)["data"]["token"], "real-token")

    def test_database_dsn_encodes_username_password_and_parses_on_python_311(self):
        source = Path(database.__file__).read_text(encoding="utf-8")
        ast.parse(source, feature_version=(3, 11))
        settings = SimpleNamespace(POSTGRES_HOST="db", POSTGRES_PORT="5432", POSTGRES_USER="user@/?:",
                                   POSTGRES_PASSWORD="p@ss:/?#%+", POSTGRES_DB="kura", DATABASE_URL=None)
        with patch.object(database.config_manager, "get", return_value=settings), \
                patch("sqlalchemy.create_engine") as create:
            runpy.run_path(database.__file__)
        url = make_url(create.call_args.args[0])
        self.assertEqual(url.username, settings.POSTGRES_USER)
        self.assertEqual(url.password, settings.POSTGRES_PASSWORD)

    def test_scheduler_redacts_nested_secrets_without_mutating_job_arguments(self):
        from app.scheduler import redact_sensitive_fields
        original = {"token": "token-value", "nested": [{"apiKey": "key-value", "password": "pw"}],
                    "_task_context": {"task_args": {"cookie": "cookie-value", "secret": "secret-value"}},
                    "page": 3}
        result = redact_sensitive_fields(original)
        self.assertEqual(result["page"], 3)
        self.assertEqual(result["nested"][0], {"apiKey": "****", "password": "****"})
        self.assertEqual(result["_task_context"]["task_args"]["cookie"], "****")
        self.assertEqual(original["token"], "token-value")

    def test_filter_keyword_optional_and_default_empty(self):
        self.assertEqual(FilterForm(filter_name="filter", is_default=False).keyword, "")
        self.assertIsNone(FilterForm(filter_name="filter", is_default=False, keyword=None).keyword)

    def test_cors_does_not_allow_credentials(self):
        from app.api import app
        client = TestClient(app, raise_server_exceptions=False)
        self.addCleanup(client.close)
        response = client.options("/api/v1/img-proxy/", headers={
            "Origin": "https://example.com", "Access-Control-Request-Method": "GET",
        })
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("access-control-allow-credentials", response.headers)

    def test_directory_browser_keeps_arbitrary_existing_directories_without_env(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.environ, {"BROWSE_ROOT_DIRS": ""}):
            child = Path(temporary) / "child"
            child.mkdir()
            result = task_service.browse_directories(temporary)
            self.assertEqual(result["code"], 0)
            self.assertEqual(result["data"]["items"], [{"name": "child", "path": str(child)}])

    def test_library_top_movie_handles_missing_image_src(self):
        library = Library()
        with patch.object(library, "crawler_html", return_value='<div class="video"><div class="id">ABC-123</div><div class="title">Title</div></div>'):
            movies = library.get_top_movie("best", 1, None)
        self.assertEqual(movies[0]["banner"], "")
        self.assertIsNone(movies[0]["poster"])

    def test_dockerfile_is_utf8_and_obsolete_backend_files_are_removed(self):
        root = Path(__file__).resolve().parents[2]
        dockerfile_text = (root / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("# 配置时区为 Asia/Shanghai", dockerfile_text)
        self.assertIn("FROM python:3.13-slim", dockerfile_text)
        self.assertIn("from p115client import P115Client", dockerfile_text)
        self.assertFalse((root / "backend" / "Dockerfile").exists())
        self.assertFalse((root / "backend" / "docker-compose.yml").exists())

    def test_p115_client_import_error_preserves_subdependency_detail(self):
        import builtins

        real_import = builtins.__import__

        def fake_missing(name, *args, **kwargs):
            if name == "p115client":
                raise ModuleNotFoundError("No module named 'p115client'", name="p115client")
            return real_import(name, *args, **kwargs)

        def fake_subdep_fail(name, *args, **kwargs):
            if name == "p115client":
                raise ImportError("cannot import name 'process_cpu_count' from 'os'")
            return real_import(name, *args, **kwargs)

        adapter = P115ClientAdapter("UID=1;CID=2;SEID=3")
        with patch.object(builtins, "__import__", side_effect=fake_missing):
            with self.assertRaises(P115RemoteError) as missing_ctx:
                adapter._ensure_client()
        self.assertIn("当前环境未安装 p115client", str(missing_ctx.exception))

        with patch.object(builtins, "__import__", side_effect=fake_subdep_fail):
            with self.assertRaises(P115RemoteError) as subdep_ctx:
                adapter._ensure_client()
        self.assertIn("process_cpu_count", str(subdep_ctx.exception))
        self.assertNotIn("未安装 p115client", str(subdep_ctx.exception))
