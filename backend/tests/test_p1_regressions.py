"""P1 修复批次定向回归单元测试。"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

try:
    import p115_sqlite_compat  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover
    from tests import p115_sqlite_compat  # noqa: F401

from fastapi import FastAPI
from fastapi.testclient import TestClient
from jose import jwt
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.services import filter_service, priority_service, rule_service, user_service
from app.api.v1 import img_proxy, user as user_router
from app.core import database, security
from app.core.database import Base, get_db
from app.models.config import Config
from app.models.filter import Filter
from app.models.p115_extract_task import P115ExtractTask
from app.models.p115_operation_journal import P115OperationJournal
from app.models.priority import Priority
from app.models.rule import Rule
from app.models.user import User
from app.modules.crawler.sht import SHT
from app.modules.downloadclient.thunder import Thunder
from app.modules.p115_extract.adapter.client import P115RemoteError
from app.modules.p115_extract.adapter.gateway import P115Gateway, P115Priority
from app.modules.p115_extract.adapter.governor import P115Governor
from app.modules.p115_extract.domain.state import ExtractTaskStatus
from app.modules.p115_extract.domain.volumes import RemoteFileEntry, group_remote_volumes
from app.modules.p115_extract.services.archive_service import PASSWORDS_CONFIG_KEY, P115ArchiveService
from app.schemas.filter import UpdateFilterForm
from app.schemas.priority import UpdatePriorityForm
from app.utils import task_runtime, wrapper


class _FakeSession:
    def __init__(self, is_active: bool = False):
        self.is_active = is_active
        self.rolled_back = False
        self.closed = False
        self.expunged = False

    def commit(self):
        raise RuntimeError("commit failure")

    def rollback(self):
        self.rolled_back = True

    def expunge_all(self):
        self.expunged = True

    def close(self):
        self.closed = True


class _FakeStreamResponse:
    def __init__(self, status_code=200, headers=None, chunks=None):
        self.status_code = status_code
        self.ok = 200 <= status_code < 400
        self.headers = headers or {}
        self._chunks = list(chunks or [])
        self.closed = False

    def iter_content(self, chunk_size=65536):
        yield from self._chunks

    def close(self):
        self.closed = True


def _fake_addrinfo(ip: str):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 6, "", (ip, 80))]


class TestDatabaseSessionLifecycle(unittest.TestCase):
    def test_session_scope_rolls_back_and_closes_when_inactive(self):
        fake = _FakeSession(is_active=False)
        with mock.patch.object(database, "SessionLocal", return_value=fake):
            with self.assertRaises(RuntimeError):
                with database.session_scope():
                    raise RuntimeError("boom")
        self.assertTrue(fake.rolled_back)
        self.assertTrue(fake.expunged)
        self.assertTrue(fake.closed)

    def test_get_db_rolls_back_and_closes_on_exception(self):
        fake = _FakeSession(is_active=False)
        with mock.patch.object(database, "SessionLocal", return_value=fake):
            gen = database.get_db()
            session = next(gen)
            self.assertIs(session, fake)
            with self.assertRaises(ValueError):
                gen.throw(ValueError("bad input"))
        self.assertTrue(fake.rolled_back)
        self.assertTrue(fake.closed)


class TestSecurityAndUserContracts(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(
            bind=self.engine,
            tables=[User.__table__],
        )
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_jwt_secret_not_hardcoded_and_exp_always_set(self):
        self.assertNotEqual(security.SECRET_KEY, "RANDOM_SECRET_RANDOM")
        self.assertGreaterEqual(len(security.SECRET_KEY), 32)
        self.assertEqual(security.ACCESS_TOKEN_EXPIRE_MINUTES, 60 * 24)

        token = security.create_access_token({"sub": "admin"})
        payload = jwt.decode(token, security.SECRET_KEY, algorithms=[security.ALGORITHM])
        self.assertEqual(payload["sub"], "admin")
        self.assertIn("exp", payload)
        remaining = payload["exp"] - datetime.now(timezone.utc).timestamp()
        self.assertGreater(remaining, 23 * 3600)
        self.assertLessEqual(remaining, 24 * 3600 + 60)

    def test_load_jwt_secret_key_env_file_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "data" / ".jwt_secret_key"
            with mock.patch.dict(os.environ, {"JWT_SECRET_KEY": ""}, clear=False):
                k1 = security.load_jwt_secret_key(key_file)
                k2 = security.load_jwt_secret_key(key_file)
                self.assertEqual(k1, k2)
                self.assertGreaterEqual(len(k1), 64)
            with mock.patch.dict(os.environ, {"JWT_SECRET_KEY": "env-override-key-value"}, clear=False):
                self.assertEqual(security.load_jwt_secret_key(key_file), "env-override-key-value")
            with mock.patch.dict(os.environ, {"JWT_SECRET_KEY": ""}, clear=False):
                with mock.patch.object(Path, "mkdir", side_effect=OSError("readonly")):
                    fallback = security.load_jwt_secret_key(Path(tmp) / "ro" / ".jwt_secret_key")
                    self.assertGreaterEqual(len(fallback), 64)

    def test_clear_user_rejects_non_del_action_token(self):
        user = User(username="admin", hashed_password=security.get_password_hash("secret123"))
        self.db.add(user)
        self.db.commit()

        login_token = security.create_access_token({"sub": "admin"})
        res_bad = user_service.clear_user(self.db, login_token)
        self.assertNotEqual(res_bad["code"], 0)
        self.assertEqual(self.db.query(User).count(), 1)

        reset_token = security.create_access_token({"sub": "del_action"}, expires_delta=timedelta(hours=1))
        res_ok = user_service.clear_user(self.db, reset_token)
        self.db.commit()
        self.assertEqual(res_ok["code"], 0)
        self.assertEqual(self.db.query(User).count(), 0)

    def test_user_create_and_update_accept_json_body(self):
        app = FastAPI()

        def override_get_db():
            db = self.Session()
            try:
                yield db
                db.commit()
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        app.include_router(user_router.router, prefix="/api/v1/users")
        client = TestClient(app)

        r_create = client.post("/api/v1/users/", json={"username": "alice", "password": "pw1"})
        self.assertEqual(r_create.status_code, 200)
        self.assertEqual(r_create.json()["code"], 0)

        token = security.create_access_token({"sub": "alice"})
        r_update = client.put(
            "/api/v1/users/",
            json={"username": "bob", "password": "pw2"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(r_update.status_code, 200)
        self.assertEqual(r_update.json()["code"], 0)
        updated = self.db.query(User).first()
        self.db.refresh(updated)
        self.assertEqual(updated.username, "bob")

    def test_crud_null_guards(self):
        self.assertNotEqual(user_service.update_user(self.db, "x", "y")["code"], 0)
        fake_db = mock.Mock()
        fake_db.get.return_value = None
        self.assertNotEqual(rule_service.delete_rule(fake_db, 9999)["code"], 0)
        self.assertNotEqual(
            filter_service.update_filter(
                fake_db,
                UpdateFilterForm(id=9999, filter_name="f", keyword="k", regex="", is_default=False),
            )["code"],
            0,
        )
        self.assertNotEqual(
            priority_service.update_priority(
                fake_db,
                UpdatePriorityForm(
                    id=9999,
                    priority_name="p",
                    resolutions=[],
                    subtitles=[],
                    mosaic=[],
                    priority_sort=[],
                    is_default=False,
                ),
            )["code"],
            0,
        )


class TestWrapperSandboxAndUnlock(unittest.TestCase):
    def test_render_template_blocks_ssti(self):
        payload = "{{ ''.__class__.__mro__[1].__subclasses__() }}"
        rendered = wrapper._render_template(payload, {"task_name": "demo"}, "FALLBACK")
        self.assertEqual(rendered, "FALLBACK")

    def test_task_monitor_unmarks_running_when_log_and_push_fail(self):
        task_id = 987654

        @wrapper.task_monitor
        def sample_task():
            return {"ok": True}

        with (
            mock.patch.object(wrapper, "_resolve_task_meta", return_value={"func_name": "sample_task", "func_label": "sample"}),
            mock.patch.object(wrapper, "_persist_task_log", side_effect=RuntimeError("db down")),
            mock.patch.object(wrapper, "_handle_push", side_effect=RuntimeError("push down")),
        ):
            res = sample_task(_task_context={"task_id": task_id, "push_enable": True})
        self.assertEqual(res, {"ok": True})
        self.assertFalse(task_runtime.is_task_running(task_id))

    def test_task_monitor_async_unmarks_running_when_log_and_push_fail(self):
        task_id = 987655

        @wrapper.task_monitor_async
        async def sample_async_task():
            return {"ok": True}

        with (
            mock.patch.object(wrapper, "_resolve_task_meta", return_value={"func_name": "sample_async_task", "func_label": "sample"}),
            mock.patch.object(wrapper, "_persist_task_log", side_effect=RuntimeError("db down")),
            mock.patch.object(wrapper, "_handle_push", side_effect=RuntimeError("push down")),
        ):
            res = asyncio.run(sample_async_task(_task_context={"task_id": task_id, "push_enable": True}))
        self.assertEqual(res, {"ok": True})
        self.assertFalse(task_runtime.is_task_running(task_id))


class TestImageProxySecurity(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        app.include_router(img_proxy.router, prefix="/api/v1/img-proxy")
        self.client = TestClient(app)
        with img_proxy._CACHE_LOCK:
            img_proxy.IMAGE_CACHE.clear()
            img_proxy._CACHE_BYTES = 0

    def test_rejects_private_loopback_and_bad_scheme(self):
        r_scheme = self.client.get("/api/v1/img-proxy/", params={"url": "file:///etc/passwd"})
        self.assertEqual(r_scheme.status_code, 400)

        for blocked_ip in ("127.0.0.1", "10.0.0.1", "192.168.1.5", "169.254.169.254"):
            with mock.patch("app.api.v1.img_proxy.socket.getaddrinfo", return_value=_fake_addrinfo(blocked_ip)):
                r = self.client.get("/api/v1/img-proxy/", params={"url": "http://example.com/a.jpg"})
                self.assertEqual(r.status_code, 400, f"should block {blocked_ip}")

    def test_rejects_redirect_to_internal_ip(self):
        def fake_dns(host, port, type=0):
            if host == "public.example":
                return _fake_addrinfo("93.184.216.34")
            return _fake_addrinfo("127.0.0.1")

        redirect_resp = _FakeStreamResponse(302, headers={"location": "http://internal.local/secret.jpg"})
        with (
            mock.patch("app.api.v1.img_proxy.socket.getaddrinfo", side_effect=fake_dns),
            mock.patch("app.api.v1.img_proxy.requests.get", return_value=redirect_resp),
        ):
            r = self.client.get("/api/v1/img-proxy/", params={"url": "http://public.example/a.jpg"})
        self.assertEqual(r.status_code, 400)
        self.assertTrue(redirect_resp.closed)

    def test_rejects_non_image_content_type(self):
        resp = _FakeStreamResponse(200, headers={"content-type": "text/html; charset=utf-8"}, chunks=[b"<html>hi</html>"])
        with (
            mock.patch("app.api.v1.img_proxy.socket.getaddrinfo", return_value=_fake_addrinfo("93.184.216.34")),
            mock.patch("app.api.v1.img_proxy.requests.get", return_value=resp),
        ):
            r = self.client.get("/api/v1/img-proxy/", params={"url": "http://public.example/page"})
        self.assertEqual(r.status_code, 400)
        self.assertEqual(len(img_proxy.IMAGE_CACHE), 0)

    def test_rejects_oversized_image(self):
        big_chunk = b"x" * (img_proxy.MAX_IMAGE_BYTES + 10)
        resp = _FakeStreamResponse(200, headers={"content-type": "image/jpeg"}, chunks=[big_chunk])
        with (
            mock.patch("app.api.v1.img_proxy.socket.getaddrinfo", return_value=_fake_addrinfo("93.184.216.34")),
            mock.patch("app.api.v1.img_proxy.requests.get", return_value=resp),
        ):
            r = self.client.get("/api/v1/img-proxy/", params={"url": "http://public.example/huge.jpg"})
        self.assertEqual(r.status_code, 413)
        self.assertEqual(len(img_proxy.IMAGE_CACHE), 0)


class TestP115GatewayAndVolumesAndArchive(unittest.TestCase):
    def test_gateway_p2_holding_lock_with_p0_waiting_does_not_deadlock(self):
        dummy_gov = mock.Mock()
        dummy_gov.before_request.return_value = None
        dummy_gov.record_error.return_value = None
        gw = P115Gateway(governor=dummy_gov, min_interval_ms=0, jitter_ms=0)
        gw.set_client_for_test(object())

        p2_entered = threading.Event()
        p2_release = threading.Event()
        done_order: list[str] = []

        def run_p2():
            def fn(_client):
                p2_entered.set()
                p2_release.wait(timeout=2.0)
                done_order.append("p2")
                return "p2-ok"

            return gw.execute(P115Priority.P2Background, fn)

        def run_p0():
            p2_entered.wait(timeout=2.0)
            res = gw.execute(P115Priority.P0Interactive, lambda _c: (done_order.append("p0"), "p0-ok")[1])
            return res

        t2 = threading.Thread(target=run_p2)
        t0 = threading.Thread(target=run_p0)
        t2.start()
        t0.start()
        time.sleep(0.05)
        p2_release.set()
        t2.join(timeout=2.0)
        t0.join(timeout=2.0)
        self.assertFalse(t2.is_alive(), "P2 deadlocked while P0 waited")
        self.assertFalse(t0.is_alive(), "P0 deadlocked waiting for P2")
        self.assertEqual(done_order, ["p2", "p0"])

    def test_duplicate_volume_indices_do_not_raise_index_error(self):
        cases = [
            [
                RemoteFileEntry("1", "c", "movie.part1.rar", "/d/movie.part1.rar", 10),
                RemoteFileEntry("2", "c", "movie.part1.rar", "/d/movie.part1.rar", 10),
            ],
            [
                RemoteFileEntry("1", "c", "movie.zip.001", "/d/movie.zip.001", 10),
                RemoteFileEntry("2", "c", "movie.zip.001", "/d/movie.zip.001", 10),
            ],
            [
                RemoteFileEntry("0", "c", "movie.rar", "/d/movie.rar", 10),
                RemoteFileEntry("1", "c", "movie.r00", "/d/movie.r00", 10),
                RemoteFileEntry("2", "c", "movie.r00", "/d/movie.r00", 10),
            ],
            [
                RemoteFileEntry("0", "c", "movie.zip", "/d/movie.zip", 10),
                RemoteFileEntry("1", "c", "movie.z01", "/d/movie.z01", 10),
                RemoteFileEntry("2", "c", "movie.z01", "/d/movie.z01", 10),
            ],
        ]
        for entries in cases:
            groups = group_remote_volumes(entries)
            self.assertEqual(len(groups), 1)
            self.assertFalse(groups[0].complete)
            self.assertIn("重复", groups[0].missing_reason)

    def test_archive_service_tries_candidates_after_first_990009(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(
            bind=engine,
            tables=[Config.__table__, P115ExtractTask.__table__, P115OperationJournal.__table__],
        )
        SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)

        @contextmanager
        def scope():
            s = SessionLocal()
            try:
                yield s
                s.commit()
            except Exception:
                s.rollback()
                raise
            finally:
                s.close()

        with scope() as s:
            s.add(Config(key=PASSWORDS_CONFIG_KEY, content=json.dumps(["wrong1", "secret42"])))
            task = P115ExtractTask(
                identity="id-enc-first",
                file_name="demo.rar",
                fid="f1",
                cid="c1",
                pickcode="pc1",
                size_bytes=1024,
                output_cid="out0",
                output_path="/out",
                is_encrypted=False,
                status=ExtractTaskStatus.DISCOVERED.value,
            )
            s.add(task)
            s.flush()
            task_id = task.id

        tried: list[str] = []

        class FakeClient:
            def ensure_folder_path(self, base_cid, rel_parts):
                return "folder-1"

            def start_cloud_extract(self, pickcode, output_cid, password):
                tried.append(password)
                if password == "secret42":
                    return {"extract_id": "ext-42"}
                raise P115RemoteError("需要解压密码", code="990009")

        gw = P115Gateway(
            governor=P115Governor(hourly_budget=100, daily_budget=100, session_provider=scope),
            min_interval_ms=0,
            jitter_ms=0,
        )
        gw.set_client_for_test(FakeClient())
        svc = P115ArchiveService(gateway=gw, session_provider=scope)
        res = svc.start_cloud_extract_task(task_id)

        self.assertEqual(res["status"], ExtractTaskStatus.CLOUD_RUNNING.value)
        self.assertEqual(tried, ["", "wrong1", "secret42"])
        with scope() as s:
            refreshed = s.query(P115ExtractTask).filter(P115ExtractTask.id == task_id).first()
            self.assertEqual(refreshed.password_attempts, 2)
        engine.dispose()


class TestCrawlerThunderAndRouterImports(unittest.TestCase):
    def test_thunder_invalid_file_size_returns_tuple(self):
        client = Thunder.__new__(Thunder)
        client.config = {"url": "http://127.0.0.1"}
        client.device_id = "dev"
        client.build_log_context = lambda *a, **k: "ctx"
        client._request_with_reauth = mock.Mock(return_value=mock.Mock())
        client._parse_json_response = mock.Mock(
            return_value={
                "resources": [
                    {
                        "name": "sample.mp4",
                        "file_size": "bad-size",
                        "dir": {"resources": []},
                    }
                ]
            }
        )
        client._extract_primary_resource = lambda payload: payload["resources"][0]
        ok, msg = client.download("magnet:?xt=urn:btih:1234", "parent-id")
        self.assertFalse(ok)
        self.assertEqual(msg, "资源文件大小无效")

    def test_sht_instance_headers_and_error_guards(self):
        a = SHT()
        b = SHT()
        a.headers["X-Test"] = "1"
        self.assertNotIn("X-Test", b.headers)

        bad_resp = mock.Mock(status_code=500, content=b"internal error")
        with mock.patch("app.modules.crawler.sht.safe_get", return_value=bad_resp):
            self.assertIsNone(a.download_binary("https://example.com/a.torrent", "https://example.com/"))

        bad_json_resp = mock.Mock()
        bad_json_resp.json.side_effect = ValueError("not json")
        with (
            mock.patch("app.modules.crawler.sht.safe_post", return_value=bad_json_resp),
            mock.patch("app.modules.crawler.sht.config_manager.get", return_value=mock.Mock(FLARE_SOLVERR_URL="http://flare")),
        ):
            self.assertIsNone(a.bypass_cf("https://example.com/"))

    def test_api_registers_task_routes_without_circular_import(self):
        import app.api as api_pkg

        route_paths = {route.path for route in api_pkg.app.routes}
        self.assertIn("/api/v1/tasks/", route_paths)
        self.assertIn("/api/v1/tasks/funcs", route_paths)


if __name__ == "__main__":
    unittest.main()
