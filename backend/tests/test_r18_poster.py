from __future__ import annotations

import gzip
import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

from pydantic import ValidationError

from app.api.services import r18_service
from app.models.article import Article
from app.models.config import Config
from app.models.movie import Movie
from app.scheduler import r18_sync_scheduler
from app.schemas.movie import MoviePosterBatchParam


class _FakeQuery:
    def __init__(self, rows):
        self._rows = list(rows)

    def filter(self, *args, **kwargs):
        return self

    def first(self):
        return self._rows[0] if self._rows else None

    def all(self):
        return list(self._rows)


class _InMemoryStore:
    def __init__(self):
        self.movies: dict[str, Movie] = {}
        self.articles: list[Article] = []
        self.configs: dict[str, Config] = {}

    def query(self, *entities):
        if len(entities) == 1:
            entity = entities[0]
            if entity is Movie:
                return _MovieQuery(self)
            if entity is Article:
                return _ArticleQuery(self)
            if entity is Config:
                return _ConfigQuery(self)
        # Tuple projection queries used by _collect_target_numbers
        if entities[0] is Article.match_number:
            return _FakeQuery([(a.match_number,) for a in self.articles if a.match_number is not None])
        if entities[0] is Movie.number:
            return _FakeQuery([(m.number, m.poster, m.banner) for m in self.movies.values()])
        return _FakeQuery([])

    def add(self, obj):
        if isinstance(obj, Movie):
            self.movies[obj.number] = obj
        elif isinstance(obj, Article):
            self.articles.append(obj)
        elif isinstance(obj, Config):
            self.configs[obj.key] = obj

    def commit(self):
        pass


class _MovieQuery(_FakeQuery):
    def __init__(self, store: _InMemoryStore):
        self._store = store
        self._numbers: set[str] | None = None

    def filter(self, expr):
        right = getattr(expr, "right", None)
        val = getattr(right, "value", None)
        if isinstance(val, (list, tuple, set)):
            self._numbers = set(val)
        elif isinstance(val, str):
            self._numbers = {val}
        return self

    def _filtered(self):
        if self._numbers is None:
            return list(self._store.movies.values())
        return [m for k, m in self._store.movies.items() if k in self._numbers]

    def first(self):
        items = self._filtered()
        return items[0] if items else None

    def all(self):
        return self._filtered()


class _ArticleQuery(_FakeQuery):
    def __init__(self, store: _InMemoryStore):
        self._store = store
        self._numbers: set[str] | None = None

    def filter(self, expr):
        right = getattr(expr, "right", None)
        val = getattr(right, "value", None)
        if isinstance(val, (list, tuple, set)):
            self._numbers = set(val)
        elif isinstance(val, str):
            self._numbers = {val}
        return self

    def all(self):
        if self._numbers is None:
            return list(self._store.articles)
        return [a for a in self._store.articles if a.match_number in self._numbers]


class _ConfigQuery(_FakeQuery):
    def __init__(self, store: _InMemoryStore):
        self._store = store
        self._key: str | None = None

    def filter(self, expr):
        right = getattr(expr, "right", None)
        val = getattr(right, "value", None)
        if isinstance(val, str):
            self._key = val
        return self

    def first(self):
        if self._key is None:
            return None
        return self._store.configs.get(self._key)


class TestR18PosterService(unittest.TestCase):
    def setUp(self):
        r18_service.clear_negative_cache()
        self.store = _InMemoryStore()

    def test_normalize_and_placeholder_filter(self):
        self.assertEqual(r18_service.normalize_movie_number("ssis001"), "SSIS-001")
        self.assertEqual(r18_service.normalize_movie_number("ipx-123"), "IPX-123")
        self.assertFalse(r18_service.is_valid_public_image_url("https://pics.dmm.co.jp/mono/movie/n/now_printing.jpg"))
        self.assertFalse(r18_service.is_valid_public_image_url("file:///tmp/a.jpg"))
        self.assertTrue(r18_service.is_valid_public_image_url("https://pics.dmm.co.jp/digital/video/ssis00001/ssis00001pl.jpg"))

    def test_local_movie_and_article_hit_without_network(self):
        self.store.add(
            Movie(
                number="SSIS-001",
                title="本地影片",
                poster="https://example.com/ssis001.jpg",
                banner="https://example.com/ssis001.jpg",
            )
        )
        self.store.add(
            Article(
                tid=1,
                title="本地资源",
                match_number="IPX-001",
                section="有码",
                preview_images=[
                    "https://example.com/now_printing.jpg",
                    "https://example.com/ipx001.jpg",
                ],
            )
        )

        with patch("app.api.services.r18_service.requests.get") as mock_get:
            resp_movie = r18_service.get_movie_poster("ssis001", self.store, fallback_online=True)
            resp_article = r18_service.get_movie_poster("IPX-001", self.store, fallback_online=True)

        mock_get.assert_not_called()
        self.assertEqual(resp_movie["data"]["source"], "local_movie")
        self.assertTrue(resp_movie["data"]["cached"])
        self.assertIn("/api/v1/img-proxy/?url=", resp_movie["data"]["proxied_poster"])

        self.assertEqual(resp_article["data"]["source"], "local_article")
        self.assertEqual(resp_article["data"]["poster"], "https://example.com/ipx001.jpg")
        self.assertNotIn("now_printing", resp_article["data"]["poster"])

    def test_online_lookup_caches_to_movie_table(self):
        dvd_resp = MagicMock(status_code=200)
        dvd_resp.json.return_value = {"content_id": "ssis00002"}
        combined_resp = MagicMock(status_code=200)
        combined_resp.json.return_value = {
            "dvd_id": "SSIS-002",
            "title_ja": "在线标题",
            "release_date": "2024-01-15",
            "runtime_mins": 120,
            "jacket_full_url": "https://example.com/ssis002.jpg",
            "gallery": [{"image_full": "https://example.com/s1.jpg"}],
            "maker_name_ja": "S1",
            "actresses": [{"name_kanji": "测试演员"}],
        }

        with patch("app.api.services.r18_service.requests.get", side_effect=[dvd_resp, combined_resp]) as mock_get:
            first = r18_service.get_movie_poster("SSIS-002", self.store, fallback_online=True)
            self.assertEqual(first["data"]["source"], "r18_online")
            self.assertFalse(first["data"]["cached"])
            self.assertEqual(mock_get.call_count, 2)

            second = r18_service.get_movie_poster("SSIS-002", self.store, fallback_online=True)
            self.assertEqual(second["data"]["source"], "local_movie")
            self.assertTrue(second["data"]["cached"])
            self.assertEqual(mock_get.call_count, 2)

    def test_negative_cache_and_force_refresh(self):
        not_found_resp = MagicMock(status_code=404)
        with patch("app.api.services.r18_service.requests.get", return_value=not_found_resp) as mock_get:
            res1 = r18_service.get_movie_poster("MISS-001", self.store, fallback_online=True)
            res2 = r18_service.get_movie_poster("MISS-001", self.store, fallback_online=True)
            self.assertEqual(res1["data"]["source"], "not_found")
            self.assertEqual(res2["data"]["source"], "not_found")
            self.assertEqual(mock_get.call_count, 1)

            r18_service.get_movie_poster("MISS-001", self.store, fallback_online=True, force_refresh=True)
            self.assertEqual(mock_get.call_count, 2)

    def test_batch_validation_and_online_lookup_limit(self):
        with self.assertRaises(ValidationError):
            MoviePosterBatchParam(numbers=[f"SSIS-{i:03d}" for i in range(101)])

        param = MoviePosterBatchParam(
            numbers=["MISS-001", "MISS-002", "MISS-003"],
            fallback_online=True,
            max_online_lookups=1,
        )
        with patch("app.api.services.r18_service.fetch_r18_online", return_value=None) as mock_fetch:
            resp = r18_service.get_movie_posters_batch(param, self.store)

        self.assertEqual(mock_fetch.call_count, 1)
        self.assertEqual(len(resp["data"]), 3)
        self.assertTrue(all(item["source"] == "not_found" for item in resp["data"]))


class TestR18OtaSyncScheduler(unittest.TestCase):
    def setUp(self):
        self.store = _InMemoryStore()

    @contextmanager
    def _fake_session_scope(self):
        yield self.store

    def _build_temp_gz_sqlite(self, temp_dir: Path) -> Path:
        sqlite_path = temp_dir / "source.sqlite"
        gz_path = temp_dir / "r18-test.sqlite.gz"
        conn = sqlite3.connect(str(sqlite_path))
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
                    (
                        "ssis001dvd",
                        "mono",
                        "SSIS-001",
                        "Mono 标题",
                        "Mono",
                        "2024-01-01",
                        "https://example.com/mono.jpg",
                        "",
                        "",
                    ),
                    (
                        "ssis001dig",
                        "digital",
                        "ssis001",
                        "Digital 标题",
                        "Digital",
                        "2024-01-01",
                        "https://example.com/digital.jpg",
                        "https://example.com/st1.jpg",
                        "https://example.com/now_printing.jpg",
                    ),
                    (
                        "skip999",
                        "digital",
                        "SKIP-999",
                        "无关影片",
                        "Skip",
                        "2024-01-01",
                        "https://example.com/skip.jpg",
                        "",
                        "",
                    ),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        with sqlite_path.open("rb") as src, gzip.open(gz_path, "wb") as dst:
            dst.write(src.read())
        return gz_path

    def test_streaming_scan_prefers_digital_and_skips_same_watermark(self):
        self.store.add(Article(tid=1, title="资源1", match_number="SSIS-001", section="有码"))

        with tempfile.TemporaryDirectory() as tmp:
            gz_path = self._build_temp_gz_sqlite(Path(tmp))
            gz_bytes = gz_path.read_bytes()

            class _FakeStreamResp:
                ok = True
                status_code = 200

                def __enter__(self):
                    return self

                def __exit__(self, exc_type, exc, tb):
                    return False

                def iter_content(self, chunk_size=1024):
                    yield gz_bytes

            pkg_info = {
                "source": "github",
                "version": "2026-12-20",
                "package_name": "r18-delta-2026-12-19-to-2026-12-20.sqlite.gz",
                "download_url": "https://example.com/r18.sqlite.gz",
            }
            created_dirs: list[Path] = []
            orig_mkdtemp = tempfile.mkdtemp

            def _track_mkdtemp(*args, **kwargs):
                d = orig_mkdtemp(*args, **kwargs)
                created_dirs.append(Path(d))
                return d

            with (
                patch("app.scheduler.r18_sync_scheduler.session_scope", self._fake_session_scope),
                patch("app.scheduler.r18_sync_scheduler._discover_latest_package", return_value=pkg_info),
                patch("app.scheduler.r18_sync_scheduler.requests.get", return_value=_FakeStreamResp()),
                patch("app.scheduler.r18_sync_scheduler.tempfile.mkdtemp", side_effect=_track_mkdtemp),
            ):
                fn = getattr(r18_sync_scheduler.sync_r18_posters, "__wrapped__", r18_sync_scheduler.sync_r18_posters)
                result1 = fn()
                self.assertEqual(result1["saved_count"], 1)
                self.assertEqual(result1["inserted"], 1)
                self.assertEqual(result1["scanned"], 3)
                self.assertEqual(result1["matched"], 1)
                saved = self.store.movies["SSIS-001"]
                self.assertEqual(saved.poster, "https://example.com/digital.jpg")
                self.assertEqual(saved.still_photos, ["https://example.com/st1.jpg"])
                self.assertNotIn("SKIP-999", self.store.movies)
                self.assertTrue(all(not d.exists() for d in created_dirs))

                # 相同版本水位应幂等跳过
                result2 = fn(only_missing=False)
                self.assertEqual(result2["saved_count"], 0)
                self.assertIn("已同步", result2["message"])


if __name__ == "__main__":
    unittest.main()
