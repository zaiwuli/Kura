import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, call, patch

try:
    import p115_sqlite_compat  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - tests.* 导入方式
    from tests import p115_sqlite_compat  # noqa: F401

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.services import p115_extract_service
from app.core.database import Base
from app.core.secret_box import (
    decrypt_secret,
    encrypt_secret,
    get_master_key,
    is_encrypted_secret,
)
from app.enums import StorageEnum
from app.models.config import Config
from app.models.p115_archive_ignore import P115ArchiveIgnore
from app.models.p115_extract_task import P115ExtractTask
from app.models.p115_idempotency import P115Idempotency
from app.models.p115_operation_journal import P115OperationJournal
from app.modules.p115_extract.adapter.client import P115ClientAdapter, P115RemoteError
from app.modules.p115_extract.adapter.gateway import P115Gateway, P115Priority
from app.modules.p115_extract.adapter.governor import (
    AUTH_WAF_BREAK_SECONDS,
    P115CircuitOpenError,
    P115Governor,
)
from app.modules.p115_extract.domain.volumes import RemoteFileEntry, group_remote_volumes
from app.modules.p115_extract.services.archive_service import P115ArchiveService


def _make_sqlite_session_factory():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(
        bind=engine,
        tables=[
            Config.__table__,
            P115ExtractTask.__table__,
            P115OperationJournal.__table__,
            P115ArchiveIgnore.__table__,
            P115Idempotency.__table__,
        ],
    )
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, expire_on_commit=False)

    @contextmanager
    def scope():
        session = SessionLocal()
        try:
            yield session
            session.commit()
        finally:
            session.close()

    return SessionLocal, scope


class _FakeRaw115Client:
    def __init__(self, folders_response=None):
        self._folders_response = folders_response or {
            "state": True,
            "path": [{"cid": "0", "name": "根目录"}, {"cid": "100", "name": "父目录"}],
            "data": [
                {"fid": "2001", "cid": "100", "pid": "100", "n": "子目录A", "fc": "0"},
                {"fid": "2002", "cid": "100", "pid": "100", "n": "子目录B", "fc": "0"},
                {"fid": "3001", "cid": "100", "pid": "100", "n": "demo.zip", "fc": "1", "s": 123, "sha": "abc"},
            ],
        }

    def fs_files(self, params):
        return self._folders_response

    def user_my_info(self):
        return {"state": True, "data": {"uname": "测试账号", "uid": "42"}}


class _FakeExtractClient:
    def __init__(self):
        self.created_paths = []
        self.started_extracts = []
        self.files_by_cid = {}

    def list_files(self, cid, offset=0, limit=115):
        return self.files_by_cid.get(str(cid), [])

    def ensure_folder_path(self, base_cid, segments):
        self.created_paths.append((str(base_cid), list(segments)))
        return "out-999"

    def start_cloud_extract(self, pickcode, output_cid, password=""):
        self.started_extracts.append((pickcode, output_cid, password))
        return {"extract_id": f"ext-{pickcode}"}


class CloudExtractProtocolTests(unittest.TestCase):
    def setUp(self):
        self.raw = Mock(spec=["extract_push", "extract_push_progress", "extract_file", "extract_progress"])
        self.adapter = P115ClientAdapter("", raw_client=self.raw)
        self.raw.extract_push.return_value = {"state": True, "data": {"unzip_status": 1}}
        self.raw.extract_push_progress.return_value = {"state": True, "data": {"unzip_status": 4}}
        self.raw.extract_file.return_value = {"state": True, "data": {"extract_id": 987}}
        self.raw.extract_progress.return_value = {"state": True, "data": {"percent": "100"}}

    def test_ready_push_submits_all_files_then_polls_real_id(self):
        self.raw.extract_push.return_value = {"data": {"unzip_status": "4"}}
        start = self.adapter.start_cloud_extract("pc", "42")
        self.assertEqual(start, {"phase": "extract", "extract_id": "987", "raw": self.raw.extract_file.return_value})
        result = self.adapter.poll_cloud_extract(start["extract_id"])
        self.assertEqual(result, {"status": "completed", "percent": 100, "error_code": "", "error_message": ""})
        self.assertEqual(self.raw.mock_calls, [
            call.extract_push({"pick_code": "pc"}),
            call.extract_file("pc", to_pid="42"),
            call.extract_progress({"extract_id": "987"}),
        ])

    def test_pending_or_empty_push_is_nonblocking_and_does_not_store_password(self):
        for data in (None, [], {}, {"unzip_status": 0}, {"unzip_status": "1"}):
            with self.subTest(data=data):
                self.raw.extract_push.return_value = self.raw.extract_push_progress.return_value = {"data": data}
                start = self.adapter.start_cloud_extract("pc", "0", "pw")
                self.raw.extract_push.assert_called_with({"pick_code": "pc", "secret": "pw"})
                self.assertEqual(start["phase"], "push")
                self.assertEqual(start["extract_id"], "push:pc:0")
                self.assertEqual(self.adapter.poll_cloud_extract(start["extract_id"]), {
                    "status": "running", "percent": 0, "error_code": "", "error_message": "",
                })
        self.raw.extract_file.assert_not_called()
        self.raw.extract_progress.assert_not_called()

    def test_push_password_errors_are_recognized_before_status_defaults(self):
        for response in (
            {"data": {"unzip_status": "6"}},
            {"state": False, "errno": 990009},
            {"state": True, "data": {"unzip_status": 1, "error_code": "990009"}},
            {"state": False, "error": "密码不正确"},
            {"data": {"extract_status": {"unzip_status": 6}}},
        ):
            with self.subTest(response=response):
                self.raw.extract_push.return_value = self.raw.extract_push_progress.return_value = response
                with self.assertRaisesRegex(P115RemoteError, "解压密码错误或需要密码") as caught:
                    self.adapter.start_cloud_extract("pc", "42")
                self.assertEqual(caught.exception.code, "990009")
                result = self.adapter.poll_cloud_extract("push:pc:42")
                self.assertEqual(result["status"], "need_password")
                self.assertEqual(result["error_code"], "990009")
                self.assertIn("密码", result["error_message"])
        self.raw.extract_file.assert_not_called()

    def test_failed_push_never_submits(self):
        for status in (2, 3, 5, -1):
            with self.subTest(status=status):
                data = {"unzip_status": status, "err_code": 123}
                self.raw.extract_push.return_value = self.raw.extract_push_progress.return_value = {"data": data}
                with self.assertRaisesRegex(P115RemoteError, f"unzip_status={status}") as caught:
                    self.adapter.start_cloud_extract("pc", "42")
                self.assertEqual(caught.exception.code, "123")
                result = self.adapter.poll_cloud_extract("push:pc:42")
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error_code"], "123")
                self.assertIn(f"unzip_status={status}", result["error_message"])
        self.raw.extract_file.assert_not_called()

    def test_empty_archive_or_missing_task_id_never_polls_pickcode(self):
        self.raw.extract_push.return_value = {"data": {"unzip_status": 4}}
        for response in ({"data": None}, {"data": []}, {"data": {"list": []}},
                         {"state": False, "errno": 990002, "error": "参数错误"}):
            with self.subTest(response=response):
                self.raw.extract_file.return_value = response
                with self.assertRaisesRegex(P115RemoteError, "可解压的文件"):
                    self.adapter.start_cloud_extract("pc", "42")
        self.raw.extract_progress.assert_not_called()

    def test_progress_status_mapping(self):
        for data, expected in (({"percent": 33}, "running"), ({"extract_status": 4}, "completed"),
                               ({"extract_status": 2}, "failed"), ({"errno": 990009}, "need_password")):
            self.raw.extract_progress.return_value = {"data": data}
            self.assertEqual(self.adapter.poll_cloud_extract("987")["status"], expected)

    def _prepare_task(self):
        _, self.scope = _make_sqlite_session_factory()
        self.now = datetime(2026, 12, 24, tzinfo=timezone.utc)
        self.gateway = P115Gateway(governor=P115Governor(session_provider=self.scope), min_interval_ms=0, jitter_ms=0)
        self.gateway.set_client_for_test(self.adapter)
        self.ensure_folder = self.enterContext(patch.object(self.adapter, "ensure_folder_path", return_value="42"))
        self.enterContext(patch("app.modules.p115_extract.services.archive_service._notify"))
        self.enterContext(patch.object(P115ArchiveService, "_post_process_cloud"))
        with self.scope() as session:
            session.add(P115ExtractTask(id=1, identity="archive", file_name="book.zip", pickcode="pc", output_cid="10"))
        return self._service()

    def _service(self):
        return P115ArchiveService(gateway=self.gateway, session_provider=self.scope, now_fn=lambda: self.now)

    def test_async_push_persists_handoff_and_resumes_after_restart(self):
        service = self._prepare_task()
        self.raw.extract_push_progress.side_effect = [{"data": {"unzip_status": 1}}, {"data": {"unzip_status": 4}}]
        self.assertEqual(service.start_cloud_extract_task(1)["extract_id"], "push:pc:42")
        for expected in ("push:pc:42", "987"):
            self.now += timedelta(minutes=1)
            service.poll_active_tasks()
            with self.scope() as session:
                journal = session.query(P115OperationJournal).filter_by(op_type="extract_start").one()
                self.assertEqual(journal.remote_ref, expected)
                self.assertEqual(session.get(P115ExtractTask, 1).status, "cloud_running")
        self.now += timedelta(minutes=1)
        self.assertEqual(self._service().poll_active_tasks()["completed"], 1)
        with self.scope() as session:
            self.assertEqual(session.get(P115ExtractTask, 1).status, "completed")
        self.assertEqual(self.raw.mock_calls, [
            call.extract_push({"pick_code": "pc"}),
            call.extract_push_progress({"pick_code": "pc"}),
            call.extract_push_progress({"pick_code": "pc"}),
            call.extract_file("pc", to_pid="42"),
            call.extract_progress({"extract_id": "987"}),
        ])

    def test_password_book_retries_on_push_and_stops_at_success(self):
        service = self._prepare_task()
        self.raw.extract_push.side_effect = [
            {"data": {"unzip_status": 6}}, {"state": False, "errno": 990009}, {"data": {"unzip_status": 4}},
        ]
        with patch("app.modules.p115_extract.services.archive_service._load_passwords", return_value=["bad", "good"]):
            self.assertEqual(service.start_cloud_extract_task(1)["extract_id"], "987")
        self.assertEqual(self.raw.extract_push.call_args_list, [
            call({"pick_code": "pc"}), call({"pick_code": "pc", "secret": "bad"}),
            call({"pick_code": "pc", "secret": "good"}),
        ])
        self.raw.extract_file.assert_called_once_with("pc", to_pid="42")

    def test_password_during_poll_or_submission_and_retry_uses_same_directory(self):
        service = self._prepare_task()
        self.raw.extract_push_progress.side_effect = [{"data": {"unzip_status": 6}}, {"data": {"unzip_status": 4}}]
        self.raw.extract_file.return_value = {"state": False, "errno": 990009, "error": "密码错误"}
        for _ in range(2):
            self.assertEqual(service.start_cloud_extract_task(1)["extract_id"], "push:pc:42")
            self.now += timedelta(minutes=1)
            self.assertEqual(service.poll_active_tasks()["failed"], 0)
            with self.scope() as session:
                task = session.get(P115ExtractTask, 1)
                self.assertEqual(task.status, "need_password")
                self.assertTrue(task.is_encrypted)
                self.assertEqual(task.error_code, "990009")
                self.assertIsNone(task.next_poll_at)
            self.assertTrue(service.retry_task(1)["ok"])
        self.assertEqual(self.ensure_folder.call_args_list, [call("10", ["book"])] * 2)
        self.raw.extract_file.assert_called_once_with("pc", to_pid="42")

    def test_circuit_pause_keeps_pending_handle_until_recovery(self):
        service = self._prepare_task()
        service.start_cloud_extract_task(1)
        self.now += timedelta(minutes=1)
        with patch.object(self.gateway.governor, "before_request", side_effect=P115CircuitOpenError("暂停")):
            self.assertEqual(service.poll_active_tasks()["failed"], 0)
        self.raw.extract_file.assert_not_called()
        with self.scope() as session:
            self.assertEqual(session.get(P115ExtractTask, 1).status, "cloud_running")
            self.assertEqual(session.query(P115OperationJournal).filter_by(op_type="extract_start").one().remote_ref,
                             "push:pc:42")
        service.poll_active_tasks()
        self.raw.extract_file.assert_called_once_with("pc", to_pid="42")

    def test_submission_remote_error_preserves_retry_policy(self):
        service = self._prepare_task()
        service.start_cloud_extract_task(1)
        self.now += timedelta(minutes=1)
        self.raw.extract_file.return_value = {"state": False, "errno": 51012, "error": "稍后重试"}
        service.poll_active_tasks()
        with self.scope() as session:
            task = session.get(P115ExtractTask, 1)
            self.assertEqual(task.status, "cloud_retry_wait")
            self.assertEqual(task.cloud_retries, 1)
            self.assertEqual(task.error_code, "51012")


class P115ExtractPhase1Tests(unittest.TestCase):
    def test_secret_box_roundtrip_and_key_persistence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            key_path = Path(tmpdir) / "data" / ".secret_master_key"
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SECRET_MASTER_KEY", None)
                key1 = get_master_key(key_path=key_path)
                key2 = get_master_key(key_path=key_path)
                self.assertTrue(key_path.exists())
                self.assertEqual(len(key1), 32)
                self.assertEqual(key1, key2)

                cipher = encrypt_secret("UID=abc;CID=def;SEID=ghi;", key=key1)
                self.assertTrue(is_encrypted_secret(cipher))
                self.assertNotIn("UID=abc", cipher)
                self.assertEqual(decrypt_secret(cipher, key=key2), "UID=abc;CID=def;SEID=ghi;")

    def test_volumes_grouping_all_formats(self):
        files = [
            # .partN.rar
            RemoteFileEntry("1", "10", "alpha.part1.rar", "/in/alpha.part1.rar", 100),
            RemoteFileEntry("2", "10", "alpha.part2.rar", "/in/alpha.part2.rar", 100),
            # .zip.NNN
            RemoteFileEntry("3", "10", "beta.zip.001", "/in/beta.zip.001", 50),
            RemoteFileEntry("4", "10", "beta.zip.002", "/in/beta.zip.002", 50),
            # .tar.NNN（不连续）
            RemoteFileEntry("5", "10", "gamma.tar.001", "/in/gamma.tar.001", 30),
            RemoteFileEntry("6", "10", "gamma.tar.003", "/in/gamma.tar.003", 30),
            # 老式 RAR 首卷回收：.rar + .r00 + .r01
            RemoteFileEntry("7", "10", "delta.rar", "/in/delta.rar", 40),
            RemoteFileEntry("8", "10", "delta.r00", "/in/delta.r00", 40),
            RemoteFileEntry("9", "10", "delta.r01", "/in/delta.r01", 40),
            # 老式 ZIP 首卷回收：.zip + .z01
            RemoteFileEntry("10", "10", "omega.zip", "/in/omega.zip", 20),
            RemoteFileEntry("11", "10", "omega.z01", "/in/omega.z01", 20),
        ]
        groups = {g.name: g for g in group_remote_volumes(files)}
        self.assertEqual(len(groups), 5)

        self.assertTrue(groups["alpha.rar"].complete)
        self.assertEqual(groups["alpha.rar"].main.name, "alpha.part1.rar")
        self.assertEqual(groups["alpha.rar"].total_size, 200)

        self.assertTrue(groups["beta.zip"].complete)
        self.assertEqual(len(groups["beta.zip"].parts), 2)

        self.assertFalse(groups["gamma.tar"].complete)
        self.assertIn("002", groups["gamma.tar"].missing_reason)

        self.assertTrue(groups["delta.rar"].complete)
        self.assertEqual(groups["delta.rar"].main.name, "delta.rar")
        self.assertEqual(len(groups["delta.rar"].parts), 3)

        self.assertTrue(groups["omega.zip"].complete)
        self.assertEqual(groups["omega.zip"].main.name, "omega.zip")
        self.assertEqual(len(groups["omega.zip"].parts), 2)

    def test_governor_990009_does_not_trip_vs_auth_trip_and_reset(self):
        _SessionLocal, scope = _make_sqlite_session_factory()
        now_box = [1000.0]
        gov = P115Governor(session_provider=scope, clock=lambda: now_box[0])

        # 990009 仅退避不熔断
        res_990009 = gov.record_error(error_code="990009", message="密码错误")
        self.assertFalse(res_990009["tripped"])
        gov.before_request()

        # 401 熔断 45 分钟
        res_401 = gov.record_error(error_code="401", message="未登录")
        self.assertTrue(res_401["tripped"])
        self.assertEqual(res_401["break_seconds"], AUTH_WAF_BREAK_SECONDS)
        with self.assertRaises(P115CircuitOpenError):
            gov.before_request()

        # 手动重置
        gov.reset_circuit()
        self.assertFalse(gov.status()["circuit_open"])
        gov.before_request()

        # 911 同样触发熔断
        res_911 = gov.record_error(error_code="911", message="需要验证")
        self.assertTrue(res_911["tripped"])
        self.assertTrue(gov.status()["circuit_open"])

    def test_gateway_p0_preempts_p2(self):
        _SessionLocal, scope = _make_sqlite_session_factory()
        gov = P115Governor(session_provider=scope)
        gw = P115Gateway(governor=gov, min_interval_ms=0, jitter_ms=0)
        gw.set_client_for_test(object())

        order = []
        gate = threading.Event()

        def holder():
            gw.execute(P115Priority.P1ActiveTask, lambda _c: gate.wait(timeout=2))

        t_hold = threading.Thread(target=holder)
        t_hold.start()
        time.sleep(0.05)

        t_p2 = threading.Thread(
            target=lambda: gw.execute(P115Priority.P2Background, lambda _c: order.append("P2"))
        )
        t_p2.start()
        time.sleep(0.03)

        t_p0 = threading.Thread(
            target=lambda: gw.execute(P115Priority.P0Interactive, lambda _c: order.append("P0"))
        )
        t_p0.start()
        time.sleep(0.03)

        gate.set()
        t_hold.join(timeout=2)
        t_p2.join(timeout=2)
        t_p0.join(timeout=2)

        self.assertEqual(order, ["P0", "P2"])

    def test_list_folders_returns_real_child_fid_not_parent_cid(self):
        adapter = P115ClientAdapter(cookie="dummy", raw_client=_FakeRaw115Client())
        result = adapter.list_folders(cid="100")
        self.assertEqual(len(result["folders"]), 2)
        self.assertEqual(result["folders"][0]["fid"], "2001")
        self.assertEqual(result["folders"][0]["cid"], "2001")
        self.assertNotEqual(result["folders"][0]["cid"], "100")
        self.assertEqual(result["folders"][1]["fid"], "2002")

    def test_archive_service_lifecycle_journal_and_ignore_prevents_resurrection(self):
        SessionLocal, scope = _make_sqlite_session_factory()
        gov = P115Governor(session_provider=scope)
        gw = P115Gateway(governor=gov, min_interval_ms=0, jitter_ms=0)
        fake_client = _FakeExtractClient()
        fake_client.files_by_cid["500"] = [
            RemoteFileEntry(
                fid="f1",
                cid="500",
                name="movie_pack.zip",
                path="/downloads/movie_pack.zip",
                size=1024,
                pickcode="pc-1",
                sha1="sha-1",
            )
        ]
        gw.set_client_for_test(fake_client)

        fixed_now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
        service = P115ArchiveService(gateway=gw, session_provider=scope, now_fn=lambda: fixed_now)

        # 写入系统级配置与插件级配置
        with scope() as session:
            session.add(
                Config(
                    key=StorageEnum.P115.value,
                    content=json.dumps(
                        {
                            "mount_mapping": {"cd2_root": "/115open", "p115_cid": "500", "p115_path": "/downloads"},
                        }
                    ),
                )
            )
            session.add(
                Config(
                    key="P115Extract.settings",
                    content=json.dumps(
                        {
                        }
                    ),
                )
            )

        # 1. 扫描创建任务
        scan_res = service.scan_enabled_sources(priority=P115Priority.P0Interactive)
        self.assertEqual(scan_res["created"], 1)

        with scope() as session:
            task = session.query(P115ExtractTask).first()
            self.assertIsNotNone(task)
            self.assertEqual(task.output_path, "/downloads/movie_pack")
            task_id = task.id

        # 2. 发起云解压 -> 双层目录 + operation_journal
        start_res = service.start_cloud_extract_task(task_id)
        self.assertEqual(start_res["status"], "cloud_running")
        self.assertEqual(fake_client.created_paths, [("500", ["movie_pack"])])
        self.assertEqual(fake_client.started_extracts, [("pc-1", "out-999", "")])

        with scope() as session:
            journals = session.query(P115OperationJournal).filter_by(task_id=task_id).all()
            op_types = {j.op_type for j in journals}
            self.assertIn("mkdir", op_types)
            self.assertIn("extract_start", op_types)

        # 3. 删除并写忽略表 -> 重扫不复活
        del_res = service.delete_task(task_id, ignore=True)
        self.assertTrue(del_res["deleted"])
        self.assertTrue(del_res["ignored"])

        with scope() as session:
            self.assertEqual(session.query(P115ArchiveIgnore).count(), 1)

        rescan = service.scan_enabled_sources(priority=P115Priority.P0Interactive)
        self.assertEqual(rescan["created"], 0)
        self.assertEqual(rescan["ignored"], 1)

    def test_api_service_masked_storage_and_password_capsules_crud(self):
        SessionLocal, _scope = _make_sqlite_session_factory()
        db = SessionLocal()
        try:
            with (
                patch("app.api.services.p115_extract_service.p115Gateway.reload") as mock_reload,
                patch(
                    "app.api.services.p115_extract_service.p115Gateway.status",
                    return_value={
                        "circuit_open": False,
                        "open_until": 0.0,
                        "remaining_seconds": 0,
                        "reason": "",
                        "error_code": "",
                        "trip_count": 0,
                        "hour_count": 0,
                        "hourly_budget": 600,
                        "day_count": 0,
                        "daily_budget": 4000,
                        "has_cookie": True,
                        "queue_depth": 0,
                        "p0_waiting": 0,
                    },
                ),
            ):
                save_res = p115_extract_service.save_storage(
                    {
                        "cookie": "UID=123456;CID=abcdef;SEID=xyz987;",
                        "hourly_budget": 500,
                        "daily_budget": 3000,
                    },
                    db,
                )
                self.assertEqual(save_res["code"], 0)
                self.assertTrue(save_res["data"]["has_cookie"])
                self.assertIn("****", save_res["data"]["cookie_preview"])
                self.assertNotIn("abcdef", save_res["data"]["cookie_preview"])
                mock_reload.assert_called_once()

                # 留空 cookie 不覆盖原密文
                save_res2 = p115_extract_service.save_storage({"cookie": "", "hourly_budget": 600}, db)
                self.assertTrue(save_res2["data"]["has_cookie"])
                self.assertEqual(save_res2["data"]["hourly_budget"], 600)

            # 密码本明文胶囊 CRUD（密文落盘）
            add_res = p115_extract_service.add_password("pass123", db)
            self.assertEqual(add_res["data"], ["pass123"])
            p115_extract_service.add_password("中文密码", db)
            list_res = p115_extract_service.list_passwords(db)
            self.assertEqual(list_res["data"], ["pass123", "中文密码"])

            raw_row = db.query(Config).filter(Config.key == "P115Extract.passwords").first()
            raw_json = json.loads(raw_row.content)
            self.assertTrue(all(is_encrypted_secret(x) for x in raw_json["items"]))

            del_res = p115_extract_service.delete_password(0, db)
            self.assertEqual(del_res["data"], ["中文密码"])
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()
