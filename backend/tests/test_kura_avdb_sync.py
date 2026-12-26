import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests
from fastapi import Request
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.services import avdb_sidecar_service
from app.api.services.article_service import (
    _apply_keyword_filters,
    _build_article_img_list,
    _fetch_fallback_covers,
    _normalize_search_movie_number,
    _wrap_img_proxy_url,
)
from app.api.v1 import img_proxy
from app.core.database import Base
from app.core.secret_box import is_encrypted_secret
from app.migration.setup import ensure_article_title_trgm_index
from app.models.article import Article
from app.models.config import Config
from app.modules.avdb_client import AvdbClient, AvdbClientError
from app.scheduler import avdb_sync_scheduler


def _create_mock_avdb_sqlite(db_path: Path, rows: list[tuple]) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(
            """
            CREATE TABLE article (
                tid INTEGER PRIMARY KEY,
                website TEXT,
                number TEXT,
                title TEXT,
                publish_date TEXT,
                magnet TEXT,
                preview_images TEXT,
                original_images TEXT,
                detail_url TEXT,
                size INTEGER,
                size_bytes INTEGER,
                section TEXT,
                category TEXT,
                rejected INTEGER DEFAULT 0,
                create_time TEXT,
                update_time TEXT
            )
            """
        )
        conn.executemany(
            """
            INSERT INTO article (
                tid, website, number, title, publish_date, magnet, preview_images,
                original_images, detail_url, size, size_bytes, section, category,
                rejected, create_time, update_time
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.commit()
    finally:
        conn.close()


class _InMemoryKuraDB:
    """使用独立内存 SQLite 验证 Config 水位持久化，并以内存集合模拟 Article 幂等写入。"""

    def __init__(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine, tables=[Config.__table__])
        self.SessionLocal = sessionmaker(bind=self.engine)
        self.articles: dict[tuple[int, str], dict] = {}

    @contextmanager
    def session_scope(self):
        session = self.SessionLocal()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def flush_batch(self, _session, batch: list[dict]) -> int:
        added = 0
        for item in batch:
            key = (int(item["tid"]), str(item["website"]))
            if key not in self.articles:
                self.articles[key] = dict(item)
                added += 1
        return added


class TestAvdbSyncScheduler(unittest.TestCase):
    def test_sqlite_path_auto_detection_priority(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            fallback_db = root / "avdb.db"
            preferred_db = root / "avdb-go" / "avdb.db"
            _create_mock_avdb_sqlite(fallback_db, [])

            kind, target = avdb_sync_scheduler.resolve_avdb_db_source(str(root))
            self.assertEqual(kind, "sqlite")
            self.assertEqual(Path(target), fallback_db.resolve())

            _create_mock_avdb_sqlite(preferred_db, [])
            kind2, target2 = avdb_sync_scheduler.resolve_avdb_db_source(str(root))
            self.assertEqual(kind2, "sqlite")
            self.assertEqual(Path(target2), preferred_db.resolve())

            # 验证严格只读模式（拒绝写入）
            conn = avdb_sync_scheduler._open_readonly_sqlite(target2)
            try:
                with self.assertRaises(sqlite3.OperationalError):
                    conn.execute("DELETE FROM article")
            finally:
                conn.close()

    def test_avdb_real_schema_mappings_and_image_filtering(self):
        # 1. rejected=True / 1 跳过
        self.assertIsNone(
            avdb_sync_scheduler.map_source_row_to_article(
                {"tid": 1, "website": "ltx", "title": "SSIS-001 test", "rejected": 1}
            )
        )

        # 2. number 多番号回退 + ed2k 分流去重 + size_bytes 折算 + original_images 过滤内部相对路径
        row = {
            "tid": 999,
            "website": "ltxjav",
            "title": "无番号标题",
            "number": "SSIS-001,SSIS-002",
            "magnet": '["magnet:?xt=urn:btih:111", "ED2K://|file|a.mp4|100|abc|/", "magnet:?xt=urn:btih:111"]',
            "preview_images": "",
            "original_images": json.dumps([
                "/api/v1/img-proxy/telegram/internal.jpg",
                "//orig.example.com/1.jpg",
                "https://orig.example.com/2.jpg",
            ]),
            "size": 0,
            "size_bytes": 2048 * 1024 * 1024,
            "rejected": 0,
            "section": "jav",
        }
        mapped = avdb_sync_scheduler.map_source_row_to_article(row)
        self.assertIsNotNone(mapped)
        self.assertEqual(mapped["match_number"], "SSIS-001")
        self.assertEqual(mapped["magnet"], ["magnet:?xt=urn:btih:111"])
        self.assertEqual(mapped["edk"], ["ED2K://|file|a.mp4|100|abc|/"])
        self.assertEqual(
            mapped["preview_images"],
            ["https://orig.example.com/1.jpg", "https://orig.example.com/2.jpg"],
        )
        self.assertEqual(mapped["size"], 2048)

        # 3. preview_images 存在有效公网图时优先使用 preview_images，且 number 缺失时从 title 提取番号
        row2 = {
            "tid": 1001,
            "website": "色花堂",
            "title": "ABP-456 " + ("超长标题" * 100),
            "number": "",
            "preview_images": json.dumps([
                "/api/v1/img-proxy/telegram/bad.jpg",
                "https://c0.jdbstatic.com/covers/w7/w7wk7.jpg",
            ]),
            "original_images": json.dumps([
                "/api/v1/img-proxy/telegram/internal2.jpg",
                "https://should-not-append.example.com/x.jpg",
            ]),
            "detail_url": "https://example.com/" + ("a" * 300),
            "rejected": 0,
        }
        mapped2 = avdb_sync_scheduler.map_source_row_to_article(row2)
        self.assertIsNotNone(mapped2)
        self.assertEqual(mapped2["website"], "sehuatang")
        self.assertEqual(mapped2["match_number"], "ABP-456")
        self.assertEqual(len(mapped2["title"]), 255)
        self.assertEqual(len(mapped2["detail_url"]), 255)
        self.assertEqual(mapped2["preview_images"], ["https://c0.jdbstatic.com/covers/w7/w7wk7.jpg"])

    def test_incremental_sync_null_update_time_and_inverted_timestamps(self):
        now = datetime.now(timezone.utc)
        recent_create = (now - timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S")
        older_update = (now - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M:%S")

        kura_db = _InMemoryKuraDB()
        with tempfile.TemporaryDirectory() as tmpdir:
            avdb_file = Path(tmpdir) / "avdb-go" / "avdb.db"
            # 首批：sehuatang (update_time=NULL) + ltxjav (create_time > update_time) + rejected 行
            _create_mock_avdb_sqlite(
                avdb_file,
                [
                    (100, "sehuatang", "SSIS-100", "SSIS-100 title", "2026-12-24", "magnet:?xt=urn:btih:100", "https://img/1.jpg", "", "https://d/100", 1024, 0, "hd", "sub", 0, recent_create, None),
                    (200, "ltxjav", "SSIS-200", "SSIS-200 title", "2026-12-24", "ed2k://|file|a|1|b|/", "https://img/2.jpg", "/api/v1/img-proxy/telegram/x", "https://d/200", 0, 1024 * 1024 * 500, "jav", "sub", 0, recent_create, older_update),
                    (201, "ltxjav", "SSIS-201", "rejected row", "2026-12-24", "magnet:?xt=urn:btih:201", "", "", "", 100, 0, "jav", "sub", 1, recent_create, None),
                ],
            )

            fn = getattr(avdb_sync_scheduler.sync_avdb_library, "__wrapped__", avdb_sync_scheduler.sync_avdb_library)
            with (
                patch.object(avdb_sync_scheduler, "session_scope", kura_db.session_scope),
                patch.object(avdb_sync_scheduler, "_flush_batch", kura_db.flush_batch),
            ):
                # 首次同步（关闭远端触发与同步后清空，验证增量水位路径）
                res1 = fn(
                    websites=["sehuatang", "ltxjav"],
                    avdb_db_url=str(tmpdir),
                    trigger_remote_update=False,
                    clear_avdb_articles_after_sync=False,
                )
                self.assertEqual(res1["saved_count"], 2)
                self.assertEqual(res1["per_site"]["sehuatang"]["mode"], "full")
                self.assertEqual(res1["per_site"]["ltxjav"]["mode"], "full")

                # 第二次无变化，快照快速跳过
                res2 = fn(
                    websites=["sehuatang", "ltxjav"],
                    avdb_db_url=str(tmpdir),
                    trigger_remote_update=False,
                    clear_avdb_articles_after_sync=False,
                )
                self.assertEqual(res2["saved_count"], 0)
                self.assertEqual(res2["per_site"]["sehuatang"]["status"], "up_to_date")
                self.assertEqual(res2["per_site"]["ltxjav"]["status"], "up_to_date")

                # 向 AVdb 插入一条低 tid 但近期时间的新行（模拟倒挂时间戳补录）+ 一条高 tid 且 update_time=NULL 的新行
                conn = sqlite3.connect(str(avdb_file))
                try:
                    conn.execute(
                        """
                        INSERT INTO article (
                            tid, website, number, title, publish_date, magnet, preview_images,
                            original_images, detail_url, size, size_bytes, section, category,
                            rejected, create_time, update_time
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (101, "sehuatang", "SSIS-101", "SSIS-101 new", "2026-12-25", "magnet:?xt=urn:btih:101", "", "", "", 500, 0, "hd", "sub", 0, recent_create, None),
                    )
                    conn.execute(
                        """
                        INSERT INTO article (
                            tid, website, number, title, publish_date, magnet, preview_images,
                            original_images, detail_url, size, size_bytes, section, category,
                            rejected, create_time, update_time
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (150, "ltxjav", "SSIS-150", "SSIS-150 backfill", "2026-12-25", "magnet:?xt=urn:btih:150", "", "", "", 600, 0, "jav", "sub", 0, recent_create, older_update),
                    )
                    conn.commit()
                finally:
                    conn.close()

                res3 = fn(
                    websites=["sehuatang", "ltxjav"],
                    avdb_db_url=str(tmpdir),
                    trigger_remote_update=False,
                    lookback_hours=48,
                    clear_avdb_articles_after_sync=False,
                )
                self.assertEqual(res3["saved_count"], 2)
                self.assertEqual(res3["per_site"]["sehuatang"]["mode"], "incremental")
                self.assertEqual(res3["per_site"]["ltxjav"]["mode"], "incremental")

                tids = sorted(tid for tid, _site in kura_db.articles.keys())
                self.assertEqual(tids, [100, 101, 150, 200])

    def test_remote_trigger_auto_bootstrap_and_graceful_fallback(self):
        kura_db = _InMemoryKuraDB()
        with tempfile.TemporaryDirectory() as tmpdir:
            avdb_file = Path(tmpdir) / "avdb.db"
            _create_mock_avdb_sqlite(
                avdb_file,
                [
                    (300, "sehuatang", "SSIS-300", "SSIS-300 remote", "2026-12-25", "magnet:?xt=urn:btih:300", "", "", "", 100, 0, "hd", "sub", 0, "2026-12-25 10:00:00", None),
                ],
            )

            fn = getattr(avdb_sync_scheduler.sync_avdb_library, "__wrapped__", avdb_sync_scheduler.sync_avdb_library)

            # 1) 测试远端 API 失败时优雅降级继续读取本地库
            with (
                patch.object(avdb_sync_scheduler, "session_scope", kura_db.session_scope),
                patch.object(avdb_sync_scheduler, "_flush_batch", kura_db.flush_batch),
                patch.object(
                    avdb_sync_scheduler,
                    "_trigger_remote_avdb_update",
                    side_effect=AvdbClientError("connection refused"),
                ),
            ):
                res = fn(
                    websites=["sehuatang"],
                    avdb_db_url=str(avdb_file),
                    trigger_remote_update=True,
                    avdb_api_url="http://avdb:8000",
                )
                self.assertEqual(res["saved_count"], 1)
                self.assertFalse(res["remote_update"]["triggered"])
                self.assertIn("connection refused", res["remote_update"]["error"])

    def test_avdb_client_auto_bootstrap_and_poll(self):
        def _resp(payload, status_code=200):
            r = MagicMock()
            r.ok = 200 <= status_code < 300
            r.status_code = status_code
            r.json.return_value = payload
            r.text = json.dumps(payload)
            return r

        with AvdbClient("http://avdb:8000") as client:
            self.assertFalse(client.session.trust_env)
            with (
                patch.object(
                    client.session,
                    "get",
                    side_effect=[
                        _resp({"code": 0, "data": {"initialized": False}}),
                        _resp({"code": 0, "data": {"running": True, "done": False, "phase": "下载中", "progress": 1, "total": 3}}),
                        _resp({"code": 0, "data": {"running": False, "done": True, "phase": "完成", "progress": 3, "total": 3}}),
                    ],
                ),
                patch.object(
                    client.session,
                    "post",
                    side_effect=[
                        _resp({"code": 0, "data": {}}),  # bootstrap_admin
                        _resp({"code": 0, "data": {"access_token": "jwt-token-123"}}),  # login
                        _resp({"code": 0, "message": "已启动"}),  # trigger_online_update
                    ],
                ),
                patch.object(client.session, "patch", return_value=_resp({"code": 0})) as mock_patch,
                patch("app.modules.avdb_client.time.sleep"),
            ):
                token, new_creds = client.ensure_authenticated()
                self.assertEqual(token, "jwt-token-123")
                self.assertIsNotNone(new_creds)
                self.assertEqual(new_creds["username"], "kura_sync")
                self.assertTrue(new_creds["auto_managed"])

                warnings = client.sync_runtime_settings(
                    token,
                    proxy_url="http://127.0.0.1:7890",
                    github_token="ghp_test_token_123",
                    trawl_url="http://192.168.31.2:8191",
                    silence_sidecar_extras=True,
                )
                self.assertEqual(warnings, [])
                sys_patch_calls = [
                    c for c in mock_patch.call_args_list
                    if c.args[0].endswith("/api/v1/config/SystemConfig")
                ]
                self.assertEqual(len(sys_patch_calls), 1)
                self.assertEqual(
                    sys_patch_calls[0].kwargs["json"],
                    {
                        "PROXY": "http://127.0.0.1:7890",
                        "GITHUB_API_TOKEN": "ghp_test_token_123",
                        "TRAWL_URL": "http://192.168.31.2:8191",
                        "CF_BYPASS_PROVIDER": "trawl",
                    },
                )

                trig = client.trigger_online_update(token, websites=["sehuatang", "ltxjav"], force=False)
                self.assertTrue(trig["started"])

                wait_res = client.wait_for_update_completion(token, timeout_seconds=30, poll_interval=1.0)
                self.assertTrue(wait_res["completed"])
                self.assertFalse(wait_res["timed_out"])

    def test_sidecar_ota_and_r18_sync_push_trawl_url(self):
        from types import SimpleNamespace

        kura_db = _InMemoryKuraDB()
        fake_client = MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.__exit__.return_value = None
        fake_client.ensure_authenticated.return_value = ("tok-1", None)
        fake_client.check_and_apply_ota.return_value = {
            "checked": True,
            "has_update": False,
            "applied": False,
            "message": "已是最新",
        }
        fake_client.trigger_r18_sync.return_value = {
            "triggered": True,
            "mode": "dump_import",
            "message": "ok",
        }
        fake_cfg = SimpleNamespace(TRAWL_URL="http://192.168.31.2:8191")
        session = kura_db.SessionLocal()
        try:
            with (
                patch.object(avdb_sidecar_service, "AvdbClient", return_value=fake_client),
                patch.object(avdb_sidecar_service.config_manager, "get", return_value=fake_cfg),
            ):
                ota_res = avdb_sidecar_service.trigger_avdb_ota(
                    session,
                    {"api_url": "http://avdb:8000"},
                )
                r18_res = avdb_sidecar_service.trigger_avdb_r18_sync(
                    session,
                    {"api_url": "http://avdb:8000"},
                )
            self.assertEqual(ota_res["code"], 0)
            self.assertEqual(r18_res["code"], 0)
            self.assertEqual(fake_client.sync_runtime_settings.call_count, 2)
            for call in fake_client.sync_runtime_settings.call_args_list:
                self.assertEqual(call.kwargs["trawl_url"], "http://192.168.31.2:8191")
        finally:
            session.close()

    def test_sidecar_service_encrypts_password_and_masks_readback(self):
        kura_db = _InMemoryKuraDB()
        with kura_db.session_scope() as session:
            save_res = avdb_sidecar_service.save_sidecar_config(
                session,
                {
                    "api_url": "http://avdb:8000",
                    "username": "admin",
                    "password": "my-secret-password",
                    "github_token": "ghp_plain_visible",
                    "websites": ["sehuatang", "ltxjav"],
                },
            )
            self.assertEqual(save_res["code"], 0)
            self.assertTrue(save_res["data"]["has_password"])
            self.assertEqual(save_res["data"]["password"], "")
            self.assertEqual(save_res["data"]["github_token"], "ghp_plain_visible")

            raw_cfg = session.query(Config).filter(Config.key == "AvdbSidecarConfig").first()
            raw_json = json.loads(raw_cfg.content)
            self.assertTrue(is_encrypted_secret(raw_json["password"]))
            self.assertNotIn("my-secret-password", raw_cfg.content)

    def test_avdb_client_ota_check_apply_and_on_failure_retry(self):
        def _resp(payload, status_code=200):
            r = MagicMock()
            r.ok = 200 <= status_code < 300
            r.status_code = status_code
            r.json.return_value = payload
            r.text = json.dumps(payload)
            return r

        with AvdbClient("http://avdb:8000") as client:
            with (
                patch.object(
                    client.session,
                    "post",
                    side_effect=[
                        _resp({
                            "code": 0,
                            "data": {
                                "current_version": "go-20261224",
                                "latest_version": "go-20261225",
                                "has_update": True,
                            },
                        }),
                        _resp({"code": 0, "message": "已启动应用内更新"}),
                    ],
                ),
                patch.object(
                    client.session,
                    "get",
                    return_value=_resp({"code": 0, "data": {"initialized": True}}),
                ),
                patch("app.modules.avdb_client.time.sleep"),
            ):
                ota_res = client.check_and_apply_ota("jwt-1", wait_restart=True)
                self.assertTrue(ota_res["has_update"])
                self.assertTrue(ota_res["applied"])
                self.assertTrue(ota_res["restarted"])

        # 验证同步失败时自动触发 OTA 并在重启后自动重试一次远端更新
        kura_db = _InMemoryKuraDB()
        fake_client = MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.__exit__.return_value = None
        fake_client.ensure_authenticated.side_effect = [("tok-1", None), ("tok-2", None)]
        fake_client.sync_runtime_settings.return_value = []
        fake_client.trigger_online_update.side_effect = [
            AvdbClientError("MAC check failed"),
            {"started": True, "already_running": False, "message": "ok"},
        ]
        fake_client.wait_for_update_completion.return_value = {
            "completed": True,
            "timed_out": False,
            "error": "",
            "message": "done",
        }
        fake_client.check_and_apply_ota.return_value = {
            "checked": True,
            "has_update": True,
            "applied": True,
            "restarted": True,
            "current_version": "v1",
            "latest_version": "v2",
            "message": "upgraded",
        }

        with (
            patch.object(avdb_sync_scheduler, "session_scope", kura_db.session_scope),
            patch.object(avdb_sync_scheduler, "_is_daily_ota_due", return_value=False),
            patch.object(avdb_sync_scheduler, "AvdbClient", return_value=fake_client),
        ):
            res = avdb_sync_scheduler._trigger_remote_avdb_update(
                api_url="http://avdb:8000",
                websites=["sehuatang"],
                force_full=False,
                sidecar_cfg={"username": "kura_sync", "password": "pw", "auto_ota_enabled": True},
                poll_timeout_seconds=60,
            )
            self.assertTrue(res["triggered"])
            self.assertTrue(res["completed"])
            self.assertTrue(res["ota"]["applied"])
            self.assertEqual(fake_client.trigger_online_update.call_count, 2)

    def test_avdb_r18_readonly_lookup_and_gfriends_parser(self):
        from app.modules.crawler import gfriends

        with tempfile.TemporaryDirectory() as tmpdir:
            db_file = Path(tmpdir) / "avdb.db"
            conn = sqlite3.connect(str(db_file))
            try:
                conn.execute(
                    """
                    CREATE TABLE r18_video (
                        content_id TEXT,
                        service_code TEXT,
                        dvd_id TEXT,
                        title_ja TEXT,
                        title_en TEXT,
                        release_date TEXT,
                        jacket_full_url TEXT,
                        gallery_full_first_url TEXT,
                        gallery_full_last_url TEXT
                    )
                    """
                )
                conn.executemany(
                    "INSERT INTO r18_video VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        ("ssis00001_mono", "mono", "SSIS-001", "Mono Title", "", "2026-01-01", "https://r18.test/mono.jpg", "", ""),
                        ("ssis00001", "digital", "SSIS-001", "Digital Title", "", "2026-01-02", "https://r18.test/digital.jpg", "https://r18.test/g1.jpg", "https://r18.test/g2.jpg"),
                    ],
                )
                conn.commit()
            finally:
                conn.close()

            hits = avdb_sync_scheduler.query_avdb_r18_videos(["SSIS-001"], avdb_db_url=str(db_file), force=True)
            self.assertIn("SSIS-001", hits)
            self.assertEqual(hits["SSIS-001"]["poster"], "https://r18.test/digital.jpg")
            self.assertEqual(hits["SSIS-001"]["title"], "Digital Title")
            self.assertEqual(len(hits["SSIS-001"]["still_photos"]), 2)

        # 验证 Gfriends Filetree 解析与别名匹配
        parsed = gfriends._parse_filetree({
            "Content": {
                "S1": {
                    "三上悠亜.jpg": "AI-Fix-三上悠亜.jpg?t=123",
                }
            }
        })
        with patch.object(gfriends, "_load_index", return_value=(parsed, True)):
            url, ok = gfriends.lookup_avatar("三上悠亚", aliases=["三上悠亜"])
            self.assertTrue(ok)
            self.assertIn("AI-Fix-", url)

    def test_preset_tasks_migration_and_interval_trigger(self):
        from apscheduler.triggers.interval import IntervalTrigger
        from app.models.task import Task
        from app.scheduler import FUNC_MAP, build_trigger, ensure_preset_tasks, parse_interval_hours

        trigger = build_trigger("interval:12h")
        self.assertIsInstance(trigger, IntervalTrigger)
        self.assertEqual(parse_interval_hours("interval:12h"), 12)
        self.assertEqual(parse_interval_hours("0 */6 * * *"), 6)

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine, tables=[Task.__table__])
        SessionLocal = sessionmaker(bind=engine)
        session = SessionLocal()
        try:
            # 插入旧榜单任务、已退役任务、历史 1 小时高频任务，以及用户已修改的 AVDB 任务
            session.add_all([
                Task(task_name="旧JavDB榜", task_func="sync_javdb_top_movie", task_args="{}", task_cron="0 * * * *", enable=True),
                Task(task_name="旧图书馆榜", task_func="sync_library_top_movie", task_args="{}", task_cron="interval:12h", enable=False),
                Task(task_name="旧演员榜", task_func="sync_library_top_cast", task_args="{}", task_cron="interval:12h", enable=False),
                Task(task_name="旧轮询", task_func="p115_extract_poll", task_args="{}", task_cron="*/5 * * * *", enable=True),
                Task(task_name="影片元数据", task_func="sync_movies", task_args="{}", task_cron="0 * * * *", enable=True),
                Task(task_name="订阅执行", task_func="execute_subscribe", task_args="{}", task_cron="interval:1h", enable=True),
                Task(task_name="AVDB", task_func="sync_avdb_library", task_args="{}", task_cron="interval:8h", enable=False),
            ])
            session.commit()

            changed = ensure_preset_tasks(session)
            session.commit()
            self.assertTrue(changed)

            rows = session.query(Task).all()
            funcs = {r.task_func: r for r in rows}
            func_names = {spec["func_name"] for spec in FUNC_MAP}
            self.assertNotIn("sync_library_top_movie", func_names)
            self.assertNotIn("sync_library_top_cast", func_names)
            self.assertIn("sync_ranks", func_names)
            self.assertNotIn("sync_javdb_top_movie", funcs)
            self.assertNotIn("sync_library_top_movie", funcs)
            self.assertNotIn("sync_library_top_cast", funcs)
            self.assertNotIn("p115_extract_poll", funcs)
            self.assertIn("sync_ranks", funcs)
            self.assertTrue(funcs["sync_ranks"].enable)
            self.assertEqual(funcs["sync_ranks"].task_cron, "interval:12h")
            rank_args = json.loads(funcs["sync_ranks"].task_args)
            self.assertEqual(
                set(rank_args["rank_targets"]),
                {"javdb-0-daily", "javdb-0-weekly", "javdb-0-monthly", "library-vl_mostwanted", "library-vl_bestrated", "cast-popular"},
            )
            # 历史 5 段 1 小时 Cron 平滑迁移到 8 小时，但用户显式设置的 interval:1h 不覆盖
            self.assertEqual(funcs["sync_movies"].task_cron, "interval:8h")
            self.assertEqual(funcs["execute_subscribe"].task_cron, "interval:1h")
            # 用户已改过的 AVDB 任务保持原值不覆盖
            self.assertFalse(funcs["sync_avdb_library"].enable)
            self.assertEqual(funcs["sync_avdb_library"].task_cron, "interval:8h")
            # 所有预设任务均已补齐（含 cleanup_small_files 与 sync_sht_by_max_page）
            self.assertEqual(len(funcs), len(FUNC_MAP))
            self.assertIn("cleanup_small_files", funcs)
            self.assertIn("sync_sht_by_max_page", funcs)
        finally:
            session.close()

    def test_system_config_migrates_legacy_flaresolverr_url_to_trawl(self):
        from app.core.config import config_manager, normalize_system_config_payload

        self.assertEqual(
            normalize_system_config_payload(
                {"FLARE_SOLVERR_URL": " http://192.168.31.2:8191 ", "PROXY": "http://proxy:7890"}
            ),
            {"TRAWL_URL": "http://192.168.31.2:8191", "PROXY": "http://proxy:7890"},
        )
        self.assertEqual(
            normalize_system_config_payload(
                {"TRAWL_URL": "http://trawl:8191", "FLARE_SOLVERR_URL": "http://legacy:8191"}
            ),
            {"TRAWL_URL": "http://trawl:8191"},
        )
        self.assertEqual(
            normalize_system_config_payload(
                {"TRAWL_URL": " ", "FLARE_SOLVERR_URL": "http://legacy:8191"}
            ),
            {"TRAWL_URL": "http://legacy:8191"},
        )
        try:
            config_manager.reload({"FLARE_SOLVERR_URL": "http://legacy:8191"})
            self.assertEqual(config_manager.get().TRAWL_URL, "http://legacy:8191")
        finally:
            config_manager.reload({})

    def test_load_system_config_persists_migrated_trawl_key(self):
        import app.api as api_pkg
        from app.core.config import config_manager

        kura_db = _InMemoryKuraDB()
        with kura_db.session_scope() as session:
            session.add(
                Config(
                    key="SystemConfig",
                    content=json.dumps({"FLARE_SOLVERR_URL": "http://192.168.31.2:8191", "PROXY": "http://proxy:7890"}),
                )
            )
        try:
            with patch.object(api_pkg, "session_scope", kura_db.session_scope):
                api_pkg.load_system_config()
            with kura_db.session_scope() as session:
                stored = json.loads(
                    session.query(Config).filter(Config.key == "SystemConfig").first().content
                )
            self.assertEqual(
                stored,
                {"TRAWL_URL": "http://192.168.31.2:8191", "PROXY": "http://proxy:7890"},
            )
            self.assertEqual(config_manager.get().TRAWL_URL, "http://192.168.31.2:8191")
        finally:
            config_manager.reload({})

    def test_avdb_sync_passes_trawl_url_from_system_config(self):
        kura_db = _InMemoryKuraDB()
        fake_client = MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.__exit__.return_value = None
        fake_client.ensure_authenticated.return_value = ("tok-1", None)
        fake_client.sync_runtime_settings.return_value = []
        fake_client.trigger_online_update.return_value = {"started": True, "already_running": False, "message": "ok"}
        fake_client.wait_for_update_completion.return_value = {
            "completed": True,
            "timed_out": False,
            "error": "",
            "message": "done",
        }

        fake_cfg = MagicMock()
        fake_cfg.TRAWL_URL = "http://192.168.31.2:8191"
        fake_cfg.PROXY = "http://192.168.31.2:7890"
        with (
            patch.object(avdb_sync_scheduler, "session_scope", kura_db.session_scope),
            patch.object(avdb_sync_scheduler, "_is_daily_ota_due", return_value=False),
            patch.object(avdb_sync_scheduler, "AvdbClient", return_value=fake_client),
            patch.object(avdb_sync_scheduler.config_manager, "get", return_value=fake_cfg),
        ):
            res = avdb_sync_scheduler._trigger_remote_avdb_update(
                api_url="http://avdb:8000",
                websites=["sehuatang"],
                force_full=False,
                sidecar_cfg={"username": "kura_sync", "password": "pw", "auto_ota_enabled": True},
                poll_timeout_seconds=60,
            )
        self.assertTrue(res["triggered"])
        call_kwargs = fake_client.sync_runtime_settings.call_args.kwargs
        self.assertEqual(call_kwargs["trawl_url"], "http://192.168.31.2:8191")

    def test_clear_avdb_articles_after_sync(self):
        kura_db = _InMemoryKuraDB()
        with tempfile.TemporaryDirectory() as tmpdir:
            avdb_file = Path(tmpdir) / "avdb.db"
            _create_mock_avdb_sqlite(
                avdb_file,
                [
                    (501, "sehuatang", "SSIS-501", "SSIS-501 title", "2026-12-25", "magnet:?xt=urn:btih:501", "", "", "", 100, 0, "hd", "sub", 0, "2026-12-25 10:00:00", None),
                ],
            )
            fn = getattr(avdb_sync_scheduler.sync_avdb_library, "__wrapped__", avdb_sync_scheduler.sync_avdb_library)
            with (
                patch.object(avdb_sync_scheduler, "session_scope", kura_db.session_scope),
                patch.object(avdb_sync_scheduler, "_flush_batch", kura_db.flush_batch),
                patch.object(
                    avdb_sync_scheduler,
                    "_clear_avdb_staged_articles",
                    return_value={"cleared": True, "deleted": 1, "message": "ok"},
                ) as mock_clear,
            ):
                res = fn(
                    websites=["sehuatang"],
                    avdb_db_url=str(avdb_file),
                    avdb_api_url="http://avdb:8000",
                    trigger_remote_update=False,
                    clear_avdb_articles_after_sync=True,
                )
                self.assertEqual(res["saved_count"], 1)
                self.assertTrue(res["cleared_avdb_articles"]["cleared"])
                self.assertEqual(res["cleared_avdb_articles"]["deleted"], 1)
                mock_clear.assert_called_once()

        # 同时验证 AvdbClient.clear_all_articles HTTP 调用
        fake_resp = MagicMock()
        fake_resp.ok = True
        fake_resp.status_code = 200
        fake_resp.json.return_value = {"code": 0, "data": {"deleted": 42}, "message": "资源库已清空"}
        fake_resp.text = "{}"
        with AvdbClient("http://avdb:8000") as client:
            with patch.object(client.session, "delete", return_value=fake_resp) as mock_del:
                out = client.clear_all_articles("tok-1")
                self.assertTrue(out["cleared"])
                self.assertEqual(out["deleted"], 42)
                mock_del.assert_called_once()


class TestImgProxy(unittest.TestCase):
    def test_normalize_and_dynamic_referer_with_retry(self):
        self.assertEqual(
            img_proxy.normalize_image_url("//cdn.example.com/a/b.jpg"),
            "https://cdn.example.com/a/b.jpg",
        )
        self.assertEqual(
            img_proxy.build_dynamic_referer("https://cdn.example.com/a/b.jpg"),
            "https://cdn.example.com/",
        )

        img_proxy.IMAGE_CACHE.clear()
        ok_resp = MagicMock()
        ok_resp.ok = True
        ok_resp.status_code = 200
        ok_resp.headers = {"content-type": "image/jpeg"}
        ok_resp.iter_content.return_value = [b"imgbytes"]

        scope = {"type": "http", "headers": []}
        req = Request(scope)
        public_addr = [(2, 1, 6, "", ("93.184.216.34", 443))]

        with (
            patch.object(img_proxy.socket, "getaddrinfo", return_value=public_addr),
            patch.object(img_proxy.requests, "get", side_effect=[requests.Timeout("timeout"), ok_resp]) as mock_get,
        ):
            resp = img_proxy.image_proxy("//img.site-a.test/pic/1.jpg", req)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.body, b"imgbytes")
            self.assertEqual(mock_get.call_count, 2)
            called_headers = mock_get.call_args.kwargs["headers"]
            self.assertEqual(called_headers["Referer"], "https://img.site-a.test/")
            self.assertIn("Mozilla/5.0", called_headers["User-Agent"])

    def test_403_retry_without_referer_and_skip_html_cache(self):
        img_proxy.IMAGE_CACHE.clear()
        resp_403 = MagicMock()
        resp_403.ok = False
        resp_403.status_code = 403
        resp_403.headers = {"content-type": "text/html"}
        resp_403.iter_content.return_value = [b"<html>Forbidden</html>"]

        ok_resp = MagicMock()
        ok_resp.ok = True
        ok_resp.status_code = 200
        ok_resp.headers = {"content-type": "image/png"}
        ok_resp.iter_content.return_value = [b"pngbytes"]

        public_addr = [(2, 1, 6, "", ("93.184.216.34", 443))]
        req = Request({"type": "http", "headers": []})
        with (
            patch.object(img_proxy.socket, "getaddrinfo", return_value=public_addr),
            patch.object(img_proxy.requests, "get", side_effect=[resp_403, ok_resp]) as mock_get,
        ):
            resp = img_proxy.image_proxy("https://strict-cdn.example.com/cover.png", req)
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.body, b"pngbytes")
            self.assertEqual(mock_get.call_count, 2)
            self.assertIn("Referer", mock_get.call_args_list[0].kwargs["headers"])
            self.assertNotIn("Referer", mock_get.call_args_list[1].kwargs["headers"])

        # HTML 错误页（即便 200）必须被拒绝且不写入缓存
        img_proxy.IMAGE_CACHE.clear()
        html_ok = MagicMock()
        html_ok.ok = True
        html_ok.status_code = 200
        html_ok.headers = {"content-type": "text/html; charset=utf-8"}
        html_ok.iter_content.return_value = [b"<!DOCTYPE html><html>error</html>"]
        with (
            patch.object(img_proxy.socket, "getaddrinfo", return_value=public_addr),
            patch.object(img_proxy.requests, "get", return_value=html_ok),
        ):
            resp = img_proxy.image_proxy("https://broken-cdn.example.com/cover.jpg", req)
            self.assertEqual(resp.status_code, 400)
            self.assertEqual(len(img_proxy.IMAGE_CACHE), 0)


class TestArticleImageProxyAndFallback(unittest.TestCase):
    def test_wrap_and_build_img_list_all_sites(self):
        self.assertIsNone(_wrap_img_proxy_url("/api/v1/img-proxy/telegram/123.jpg"))
        self.assertIsNone(_wrap_img_proxy_url("/local/only.jpg"))
        already = "/api/v1/img-proxy/?url=https%3A%2F%2Fa.test%2F1.jpg"
        self.assertEqual(_wrap_img_proxy_url(already), already)

        imgs = _build_article_img_list([
            "/api/v1/img-proxy/telegram/123.jpg",
            "//cdn.site.test/1.jpg?a=1&b=2",
            "https://cdn.site.test/1.jpg?a=1&b=2",
            already,
        ])
        self.assertEqual(
            imgs,
            [
                "/api/v1/img-proxy/?url=https%3A%2F%2Fcdn.site.test%2F1.jpg%3Fa%3D1%26b%3D2",
                already,
            ],
        )

    def test_fetch_fallback_covers_movie_then_article(self):
        mock_db = MagicMock()
        movie_query = MagicMock()
        movie_query.filter.return_value.all.return_value = [
            ("SSIS-001", "https://movie.test/poster1.jpg", None),
        ]
        article_query = MagicMock()
        article_query.filter.return_value.order_by.return_value.all.return_value = [
            ("SSIS-002", ["/api/v1/img-proxy/telegram/bad.jpg", "https://art.test/2.jpg"]),
        ]
        mock_db.query.side_effect = [movie_query, article_query]

        covers = _fetch_fallback_covers(mock_db, ["SSIS-001", "SSIS-002"])
        self.assertEqual(
            covers,
            {
                "SSIS-001": "/api/v1/img-proxy/?url=https%3A%2F%2Fmovie.test%2Fposter1.jpg",
                "SSIS-002": "/api/v1/img-proxy/?url=https%3A%2F%2Fart.test%2F2.jpg",
            },
        )


class TestArticleSearch(unittest.TestCase):
    def test_normalize_movie_number(self):
        self.assertEqual(_normalize_search_movie_number("ssis001"), "SSIS-001")
        self.assertEqual(_normalize_search_movie_number("SSIS-001"), "SSIS-001")

    def test_multi_keyword_and_filter(self):
        fake_query = MagicMock()
        fake_query.filter.return_value = fake_query
        _apply_keyword_filters(fake_query, "ssis001 中文字幕")
        # 现以单次 filter(and_(*clauses)) 提交多词组 AND 条件
        fake_query.filter.assert_called_once()
        clause = fake_query.filter.call_args.args[0]
        compiled = clause.compile(compile_kwargs={"literal_binds": True})
        sql = str(compiled)
        self.assertIn(" AND ", sql)
        self.assertIn("SSIS-001", sql)
        self.assertIn("中文字幕", sql)


class TestTrgmMigrationSavepoint(unittest.TestCase):
    def test_uses_savepoint_and_swallows_ddl_error(self):
        fake_session = MagicMock()
        fake_bind = MagicMock()
        fake_bind.dialect.name = "postgresql"
        fake_session.get_bind.return_value = fake_bind
        nested_cm = MagicMock()
        nested_cm.__enter__.return_value = None
        nested_cm.__exit__.return_value = False
        fake_session.begin_nested.return_value = nested_cm
        fake_session.execute.side_effect = RuntimeError("permission denied")

        # 无权限时不应抛出异常，且必须通过 begin_nested() 隔离 DDL
        ensure_article_title_trgm_index(fake_session)
        fake_session.begin_nested.assert_called_once()
        fake_session.execute.assert_called_once()


class TestGfriendsBulkBackfillAndCastSort(unittest.TestCase):
    def test_bulk_backfill_and_search_casts_avatar_first(self):
        from sqlalchemy import BigInteger
        from sqlalchemy.dialects.postgresql import ARRAY
        from sqlalchemy.ext.compiler import compiles
        from app.api.services.cast_service import search_casts
        from app.models import Cast, CastSubscribe
        from app.scheduler.movie_scheduler import backfill_missing_cast_avatars_from_gfriends
        from app.schemas.cast import CastSearchParam

        @compiles(BigInteger, "sqlite")
        def _bi(_t, _c, **_kw):
            return "INTEGER"

        @compiles(ARRAY, "sqlite")
        def _ar(_t, _c, **_kw):
            return "JSON"

        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine, tables=[Cast.__table__, CastSubscribe.__table__])
        SessionLocal = sessionmaker(bind=engine)

        @contextmanager
        def _fake_scope():
            s = SessionLocal()
            try:
                yield s
                s.commit()
            finally:
                s.close()

        with _fake_scope() as s:
            s.add_all([
                Cast(name="河北彩花", cn_name="河北彩花", avatar=""),
                Cast(name="無名演員", cn_name="无名演员", avatar=""),
            ])

        fake_index = {"河北彩花": "https://raw.githubusercontent.com/gfriends/gfriends/master/Content/a.jpg"}
        with (
            patch("app.scheduler.movie_scheduler.session_scope", _fake_scope),
            patch("app.modules.crawler.gfriends.load_index", return_value=(fake_index, True)),
        ):
            stats = backfill_missing_cast_avatars_from_gfriends()
            self.assertEqual(stats, {"available": True, "scanned": 2, "updated": 1})

        with _fake_scope() as s:
            res = search_casts(CastSearchParam(page=1, pageSize=10), s)
            names = [item["name"] for item in res["data"]["items"]]
            # 有头像的演员排在前面，即使 id 更小
            self.assertEqual(names, ["河北彩花", "無名演員"])


if __name__ == "__main__":
    unittest.main()
