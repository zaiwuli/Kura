import base64
import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests
from Crypto.Cipher import AES
from fastapi import Request

from app.api.services.article_service import (
    _apply_keyword_filters,
    _build_article_img_list,
    _fetch_fallback_covers,
    _normalize_search_movie_number,
    _wrap_img_proxy_url,
)
from app.api.v1 import img_proxy
from app.migration.setup import ensure_article_title_trgm_index
from app.scheduler import avdb_sync_scheduler


def _build_encrypted_avdb_zip(outer_path: Path, csv_content: str, csv_name: str = "data.csv") -> None:
    """构造与 AVdb 格式一致的 AES-256-GCM 加密测试包。"""
    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w", compression=zipfile.ZIP_DEFLATED) as inner_zf:
        inner_zf.writestr(csv_name, csv_content.encode("utf-8-sig"))
    inner_bytes = inner_buf.getvalue()

    salt = os.urandom(16)
    nonce = os.urandom(12)
    iterations = 1000
    key = hashlib.pbkdf2_hmac(
        "sha256",
        avdb_sync_scheduler._RESOURCE_PASSWORD_DIGEST,
        salt,
        iterations,
        dklen=32,
    )
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    ciphertext, tag = cipher.encrypt_and_digest(inner_bytes)

    manifest = {
        "format": avdb_sync_scheduler.RESOURCE_FORMAT_NAME,
        "version": avdb_sync_scheduler.RESOURCE_FORMAT_VERSION,
        "algorithm": "AES-256-GCM",
        "kdf": "PBKDF2-HMAC-SHA256",
        "iterations": iterations,
        "salt": base64.b64encode(salt).decode("ascii"),
        "nonce": base64.b64encode(nonce).decode("ascii"),
        "tag": base64.b64encode(tag).decode("ascii"),
        "payload": "avdb-resource-library.bin",
    }

    with zipfile.ZipFile(outer_path, "w") as outer_zf:
        outer_zf.writestr(avdb_sync_scheduler.RESOURCE_MANIFEST_NAME, json.dumps(manifest))
        outer_zf.writestr("avdb-resource-library.bin", ciphertext)


class TestAvdbSyncScheduler(unittest.TestCase):
    def test_decrypt_and_map_csv_row(self):
        long_title = "SSIS-001 " + ("超长标题" * 100)
        csv_text = (
            "tid,website,title,match_number,publish_date,magnet,edk,preview_images,detail_url,size,section,category\n"
            f'12345,色花堂,"{long_title}",,2026-12-20,"magnet:?xt=urn:btih:abc","","https://img.example.com/1.jpg","https://example.com/t/12345",1024,"hd","sub"\n'
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            pkg_path = Path(tmpdir) / "30D_sehuatang_2026-12-20-00-00-00.zip"
            _build_encrypted_avdb_zip(pkg_path, csv_text)
            csv_path, temps = avdb_sync_scheduler.extract_csv_from_package(pkg_path, tmpdir)
            try:
                self.assertTrue(csv_path.exists())
                row = {
                    "tid": "12345",
                    "website": "色花堂",
                    "title": long_title,
                    "match_number": "",
                    "publish_date": "2026-12-20",
                    "magnet": '["magnet:?xt=urn:btih:abc"]',
                    "edk": "",
                    "preview_images": "https://img.example.com/1.jpg,https://img.example.com/2.jpg",
                    "detail_url": "https://example.com/" + ("a" * 300),
                    "size": "1024",
                    "section": "hd",
                    "category": "sub",
                }
                mapped = avdb_sync_scheduler.map_csv_row_to_article(row)
                self.assertIsNotNone(mapped)
                self.assertEqual(mapped["website"], "sehuatang")
                self.assertEqual(mapped["match_number"], "SSIS-001")
                self.assertEqual(len(mapped["title"]), 255)
                self.assertEqual(len(mapped["detail_url"]), 255)
                self.assertEqual(mapped["magnet"], ["magnet:?xt=urn:btih:abc"])
                self.assertEqual(len(mapped["preview_images"]), 2)
            finally:
                for p in temps:
                    p.unlink(missing_ok=True)

    def test_idempotent_skip_same_remote_filename(self):
        fake_asset = {
            "sehuatang": {
                "website": "sehuatang",
                "name": "30D_sehuatang_2026-12-20-00-00-00.zip",
                "download_url": "https://example.com/30D_sehuatang.zip",
                "source": "github",
            }
        }
        with (
            patch.object(avdb_sync_scheduler, "fetch_latest_assets", return_value=("github", fake_asset)),
            patch.object(
                avdb_sync_scheduler,
                "_get_sync_watermark",
                return_value="30D_sehuatang_2026-12-20-00-00-00.zip",
            ),
            patch.object(avdb_sync_scheduler, "download_asset") as mock_download,
        ):
            # 直接调用未包裹的逻辑（若被 @task_monitor 包装则取 __wrapped__）
            fn = getattr(avdb_sync_scheduler.sync_avdb_library, "__wrapped__", avdb_sync_scheduler.sync_avdb_library)
            result = fn(websites=["sehuatang"], source_mode="github", force_full=False)
            self.assertEqual(result["sites"]["sehuatang"]["status"], "skipped")
            mock_download.assert_not_called()

    def test_avdb_real_schema_mappings(self):
        # 1. rejected=True 跳过
        rejected_row = {"tid": "1", "website": "ltx", "title": "SSIS-001 test", "rejected": "True"}
        self.assertIsNone(avdb_sync_scheduler.map_csv_row_to_article(rejected_row))

        # 2. number 多番号回退 + ed2k 分流去重 + original_images 回退 + size_bytes 折算兜底
        row = {
            "tid": "999",
            "website": "ltxjav",
            "title": "无番号标题",
            "match_number": "",
            "number": "SSIS-001,SSIS-002",
            "magnet": '["magnet:?xt=urn:btih:111", "ED2K://|file|a.mp4|100|abc|/", "magnet:?xt=urn:btih:111"]',
            "edk": "ed2k://|file|b.mp4|200|def|/",
            "preview_images": "",
            "original_images": "https://orig.example.com/1.jpg,https://orig.example.com/2.jpg",
            "size": "0",
            "size_bytes": str(2048 * 1024 * 1024),
            "rejected": "0",
            "section": "jav",
        }
        mapped = avdb_sync_scheduler.map_csv_row_to_article(row)
        self.assertIsNotNone(mapped)
        self.assertEqual(mapped["match_number"], "SSIS-001")
        self.assertEqual(mapped["magnet"], ["magnet:?xt=urn:btih:111"])
        self.assertEqual(
            mapped["edk"],
            ["ED2K://|file|a.mp4|100|abc|/", "ed2k://|file|b.mp4|200|def|/"],
        )
        self.assertEqual(
            mapped["preview_images"],
            ["https://orig.example.com/1.jpg", "https://orig.example.com/2.jpg"],
        )
        self.assertEqual(mapped["size"], 2048)

    def test_image_cleaning_and_merge_original_images(self):
        row = {
            "tid": "1001",
            "website": "sehuatang",
            "title": "SSIS-888 图片清洗测试",
            "preview_images": json.dumps([
                "/api/v1/img-proxy/telegram/abc.jpg",
                "/relative/local.jpg",
                "//cdn.example.com/a.jpg",
                "https://img.example.com/b.jpg",
            ]),
            "original_images": json.dumps([
                "https://cdn.example.com/a.jpg",
                "/api/v1/img-proxy/telegram/def.jpg",
                "https://orig.example.com/c.jpg",
            ]),
        }
        mapped = avdb_sync_scheduler.map_csv_row_to_article(row)
        self.assertIsNotNone(mapped)
        self.assertEqual(
            mapped["preview_images"],
            [
                "https://cdn.example.com/a.jpg",
                "https://img.example.com/b.jpg",
                "https://orig.example.com/c.jpg",
            ],
        )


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


if __name__ == "__main__":
    unittest.main()
