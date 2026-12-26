import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from app.modules.crawler.library import (
    DEFAULT_MOSTWANTED_FALLBACK_URL,
    MOSTWANTED_FALLBACK_TIMEOUT,
    Library,
    get_mostwanted_fallback_url,
    parse_mostwanted_fallback_payload,
)
from app.scheduler import rank_scheduler


class TestLibraryCrawler(unittest.TestCase):
    def setUp(self):
        self.lib = Library()

    @patch("app.modules.crawler.library.logger")
    @patch("app.modules.crawler.library.safe_post")
    @patch("app.modules.crawler.library.config_manager")
    def test_unconfigured_trawl_returns_none_with_warning(self, mock_cfg, mock_post, mock_logger):
        mock_cfg.get.return_value = SimpleNamespace(TRAWL_URL="")
        result = self.lib.crawler_html("https://www.javlibrary.com/cn/vl_bestrated.php?page=1", "library_session")
        self.assertIsNone(result)
        mock_post.assert_not_called()
        mock_logger.warning.assert_called_once()

    @patch("app.modules.crawler.library.safe_post")
    @patch("app.modules.crawler.library.config_manager")
    def test_payload_and_timeout_buffer(self, mock_cfg, mock_post):
        mock_cfg.get.return_value = SimpleNamespace(TRAWL_URL="http://192.168.31.2:8191/")
        mock_res = MagicMock()
        mock_res.json.return_value = {
            "status": "ok",
            "solution": {"status": 200, "response": "<html>ok</html>"},
        }
        mock_post.return_value = mock_res

        html = self.lib.crawler_html("https://www.javlibrary.com/cn/vl_bestrated.php?page=1", "library_session")
        self.assertEqual(html, "<html>ok</html>")

        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], "http://192.168.31.2:8191/v1")
        payload = kwargs["json"]
        self.assertEqual(payload["cmd"], "request.get")
        self.assertEqual(payload["session"], "library_session")
        self.assertEqual(payload["tabs_till_verify"], 8)
        self.assertGreaterEqual(kwargs["timeout"], payload["maxTimeout"] / 1000 + 15)

    @patch("app.modules.crawler.library.logger")
    @patch("app.modules.crawler.library.safe_post")
    @patch("app.modules.crawler.library.config_manager")
    def test_connection_failure_logs_error(self, mock_cfg, mock_post, mock_logger):
        mock_cfg.get.return_value = SimpleNamespace(TRAWL_URL="http://192.168.31.2:8191/v1")
        mock_post.return_value = None

        html = self.lib.crawler_html("https://www.javlibrary.com/cn/vl_bestrated.php?page=1", "library_session")
        self.assertIsNone(html)
        mock_logger.error.assert_called_once()
        self.assertIn("TRAWL", mock_logger.error.call_args[0][0])

    @patch("app.modules.crawler.library.logger")
    @patch("app.modules.crawler.library.safe_post")
    @patch("app.modules.crawler.library.config_manager")
    def test_non_200_and_error_status_log_warning(self, mock_cfg, mock_post, mock_logger):
        mock_cfg.get.return_value = SimpleNamespace(TRAWL_URL="http://192.168.31.2:8191")

        mock_res_500 = MagicMock()
        mock_res_500.json.return_value = {"status": "ok", "solution": {"status": 503, "response": "cf"}}
        mock_post.return_value = mock_res_500
        self.assertIsNone(self.lib.crawler_html("https://www.javlibrary.com/cn/test", "s1"))
        mock_logger.warning.assert_called()

        mock_logger.reset_mock()
        mock_res_err = MagicMock()
        mock_res_err.json.return_value = {"status": "error", "message": "Timeout after 60000ms"}
        mock_post.return_value = mock_res_err
        self.assertIsNone(self.lib.crawler_html("https://www.javlibrary.com/cn/test", "s1"))
        mock_logger.warning.assert_called_once()
        self.assertIn("Timeout after 60000ms", mock_logger.warning.call_args[0][0])


class TestRankSchedulerLibrary(unittest.TestCase):
    @patch("app.scheduler.rank_scheduler.destroy_session")
    @patch("app.scheduler.rank_scheduler.create_session")
    @patch("app.scheduler.rank_scheduler.library")
    def test_sync_library_top_movie_reuses_session_and_breaks_on_empty_pages(
        self, mock_library, mock_create, mock_destroy
    ):
        mock_library.get_top_movie.return_value = []
        fn = getattr(rank_scheduler.sync_library_top_movie, "__wrapped__", rank_scheduler.sync_library_top_movie)
        results = fn(["vl_bestrated"], max_page=5)

        mock_create.assert_called_once_with("library_session")
        mock_destroy.assert_called_once_with("library_session")
        self.assertEqual(mock_library.get_top_movie.call_count, rank_scheduler.LIBRARY_EMPTY_PAGE_BREAK)
        self.assertEqual(results[0]["count"], 0)

    @patch("app.scheduler.rank_scheduler.javdb_web.fetch_popular_actors", return_value=[])
    @patch("app.scheduler.rank_scheduler.destroy_session")
    @patch("app.scheduler.rank_scheduler.create_session")
    @patch("app.scheduler.rank_scheduler.library")
    def test_sync_library_top_cast_reuses_and_destroys_session(
        self, mock_library, mock_create, mock_destroy, mock_fallback
    ):
        mock_library.get_top_actor.return_value = []
        fn = getattr(rank_scheduler.sync_library_top_cast, "__wrapped__", rank_scheduler.sync_library_top_cast)
        result = fn()

        mock_create.assert_called_once_with("library_cast_session")
        mock_destroy.assert_called_once_with("library_cast_session")
        self.assertEqual(result, [])


class TestMostwantedFallback(unittest.TestCase):
    def setUp(self):
        self.lib = Library()

    def test_get_mostwanted_fallback_url_none_vs_empty_vs_custom(self):
        with patch("app.modules.crawler.library.config_manager") as mock_cfg:
            mock_cfg.get.return_value = SimpleNamespace(LIBRARY_MOSTWANTED_FALLBACK_URL=None)
            self.assertEqual(get_mostwanted_fallback_url(), DEFAULT_MOSTWANTED_FALLBACK_URL)

            mock_cfg.get.return_value = SimpleNamespace(LIBRARY_MOSTWANTED_FALLBACK_URL="")
            self.assertEqual(get_mostwanted_fallback_url(), "")

            mock_cfg.get.return_value = SimpleNamespace(LIBRARY_MOSTWANTED_FALLBACK_URL="   ")
            self.assertEqual(get_mostwanted_fallback_url(), "")

            mock_cfg.get.return_value = SimpleNamespace(
                LIBRARY_MOSTWANTED_FALLBACK_URL="  https://custom.example/mw  "
            )
            self.assertEqual(get_mostwanted_fallback_url(), "https://custom.example/mw")

    def test_parse_mostwanted_fallback_payload_mapping_and_sorting(self):
        payload = {
            "source": "javlibrary",
            "list": "vl_mostwanted",
            "language": "cn",
            "mode": "all",
            "mode_label": "全部",
            "fetched_at": "2026-12-23T05:00:00Z",
            "count": 4,
            "pages_fetched": 3,
            "max_items": 50,
            "items": [
                {
                    "rank": 3,
                    "id": "CCC-003",
                    "title": "Third No ps",
                    "url": "https://example/3",
                    "cover": "https://pics.example/ccc/cover.jpg",
                    "cover_fallback": "https://pics.example/ccc/fb.jpg",
                    "video_key": "k3",
                    "page": 1,
                },
                {
                    "rank": 1,
                    "id": "AAA-001",
                    "title": "First",
                    "cover": "https://pics.example/aaa/ps.jpg",
                    "cover_fallback": "https://pics.example/aaa/fb.jpg",
                },
                {
                    "rank": 2,
                    "id": "BBB-002",
                    "title": "Second Fallback",
                    "cover": "",
                    "cover_fallback": "https://pics.example/bbb/fb.jpg",
                },
                {"rank": 4, "id": "", "title": "Missing ID"},
                {"rank": 5, "title": "No ID key"},
                "bad-item",
            ],
        }
        movies, meta = parse_mostwanted_fallback_payload(payload)
        self.assertEqual(meta["fetched_at"], "2026-12-23T05:00:00Z")
        self.assertEqual(meta["count"], 4)
        self.assertEqual([m["number"] for m in movies], ["AAA-001", "BBB-002", "CCC-003"])
        self.assertEqual(movies[0]["poster"], "https://pics.example/aaa/ps.jpg")
        self.assertEqual(movies[0]["banner"], "https://pics.example/aaa/pl.jpg")
        self.assertEqual(movies[1]["poster"], "https://pics.example/bbb/fb.jpg")
        self.assertEqual(movies[1]["banner"], "https://pics.example/bbb/fb.jpg")
        self.assertEqual(movies[2]["poster"], "https://pics.example/ccc/cover.jpg")
        self.assertEqual(movies[2]["banner"], "https://pics.example/ccc/cover.jpg")

    @patch("app.modules.crawler.library.safe_get")
    @patch("app.modules.crawler.library.config_manager")
    def test_empty_fallback_url_does_not_request(self, mock_cfg, mock_get):
        mock_cfg.get.return_value = SimpleNamespace(LIBRARY_MOSTWANTED_FALLBACK_URL="", PROXY="")
        self.assertEqual(self.lib.get_mostwanted_fallback(), [])
        mock_get.assert_not_called()

    @patch("app.modules.crawler.library.logger")
    @patch("app.modules.crawler.library.safe_get")
    @patch("app.modules.crawler.library.config_manager")
    def test_fallback_success_uses_proxy_timeout_and_logs_meta(self, mock_cfg, mock_get, mock_logger):
        mock_cfg.get.return_value = SimpleNamespace(
            LIBRARY_MOSTWANTED_FALLBACK_URL="https://worker.example/mostwanted",
            PROXY="http://127.0.0.1:7890",
        )
        mock_res = MagicMock(status_code=200)
        mock_res.json.return_value = {
            "fetched_at": "2026-12-23T06:00:00Z",
            "count": 50,
            "items": [
                {
                    "rank": 1,
                    "id": "SSIS-001",
                    "title": "Sample",
                    "cover": "https://cdn.example/ssis001ps.jpg",
                }
            ],
        }
        mock_get.return_value = mock_res

        movies = self.lib.get_mostwanted_fallback()
        self.assertEqual(len(movies), 1)
        mock_get.assert_called_once_with(
            "https://worker.example/mostwanted",
            proxies={"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"},
            timeout=MOSTWANTED_FALLBACK_TIMEOUT,
        )
        log_msg = mock_logger.info.call_args[0][0]
        self.assertIn("2026-12-23T06:00:00Z", log_msg)
        self.assertIn("50", log_msg)

    @patch("app.modules.crawler.library.logger")
    @patch("app.modules.crawler.library.safe_get")
    @patch("app.modules.crawler.library.config_manager")
    def test_fallback_failures_log_warning_and_degrade_safely(self, mock_cfg, mock_get, mock_logger):
        mock_cfg.get.return_value = SimpleNamespace(
            LIBRARY_MOSTWANTED_FALLBACK_URL="https://worker.example/mostwanted",
            PROXY=None,
        )

        # 请求返回 None（超时/网络错误）
        mock_get.return_value = None
        self.assertEqual(self.lib.get_mostwanted_fallback(), [])
        mock_logger.warning.assert_called()

        # 非 200
        mock_logger.reset_mock()
        mock_get.return_value = MagicMock(status_code=502)
        self.assertEqual(self.lib.get_mostwanted_fallback(), [])
        mock_logger.warning.assert_called()

        # 抛出异常 / JSON 解析异常
        mock_logger.reset_mock()
        mock_get.side_effect = RuntimeError("boom")
        self.assertEqual(self.lib.get_mostwanted_fallback(), [])
        mock_logger.warning.assert_called()

        mock_logger.reset_mock()
        mock_get.side_effect = None
        bad_res = MagicMock(status_code=200)
        bad_res.json.side_effect = ValueError("bad json")
        mock_get.return_value = bad_res
        self.assertEqual(self.lib.get_mostwanted_fallback(), [])
        mock_logger.warning.assert_called()

    @patch("app.scheduler.rank_scheduler.save_top_movie")
    @patch("app.scheduler.rank_scheduler.destroy_session")
    @patch("app.scheduler.rank_scheduler.create_session")
    @patch("app.scheduler.rank_scheduler.library")
    def test_scheduler_fallback_only_for_mostwanted_and_skips_count_check(
        self, mock_library, mock_create, mock_destroy, mock_save
    ):
        fallback_50 = [
            {"number": f"MW-{i:03d}", "title": f"Title {i}", "poster": f"p{i}", "banner": f"b{i}"}
            for i in range(1, 51)
        ]
        mock_library.get_top_movie.return_value = []
        mock_library.get_mostwanted_fallback.return_value = fallback_50
        mock_save.return_value = {"saved": True, "count": 50, "message": "ok"}

        fn = getattr(rank_scheduler.sync_library_top_movie, "__wrapped__", rank_scheduler.sync_library_top_movie)
        results = fn(["vl_mostwanted", "vl_bestrated"], max_page=5)

        mock_library.get_mostwanted_fallback.assert_called_once()
        mock_save.assert_called_once_with(fallback_50, "library-vl_mostwanted")
        self.assertEqual(results[0]["count"], 50)
        self.assertTrue(results[0]["saved"])
        self.assertEqual(results[1]["rank_name"], "library-vl_bestrated")
        self.assertEqual(results[1]["count"], 0)

    @patch("app.scheduler.rank_scheduler.save_top_movie")
    @patch("app.scheduler.rank_scheduler.session_scope")
    @patch("app.scheduler.rank_scheduler._sync_rank_movies", return_value=[1, 2])
    @patch("app.scheduler.rank_scheduler.destroy_session")
    @patch("app.scheduler.rank_scheduler.create_session")
    @patch("app.scheduler.rank_scheduler.library")
    def test_scheduler_primary_path_does_not_call_fallback_and_keeps_strict_count(
        self, mock_library, mock_create, mock_destroy, mock_sync_movies, mock_scope, mock_save
    ):
        mock_library.get_top_movie.side_effect = [
            [{"number": "A-1", "title": "t", "poster": "p", "banner": "b"}],
            [],
            [],
        ]
        mock_scope.return_value.__enter__.return_value = MagicMock()
        fn = getattr(rank_scheduler.sync_library_top_movie, "__wrapped__", rank_scheduler.sync_library_top_movie)
        results = fn(["vl_mostwanted"], max_page=3)

        mock_library.get_mostwanted_fallback.assert_not_called()
        mock_save.assert_not_called()
        self.assertFalse(results[0]["saved"])
        self.assertEqual(results[0]["count"], 1)


class TestCastRankJavdbFallback(unittest.TestCase):
    def test_parse_popular_actors_html(self):
        from app.modules.crawler.javdb_web import parse_popular_actors_html

        sample_html = """
        <div id="actors">
          <div class="box actor-box">
            <a href="/actors/kzx6" title="田中檸檬, 田中レモン, 楓カレン">
              <img src="https://c0.jdbstatic.com/avatars/kz/kzx6.jpg" />
              <strong>田中檸檬</strong>
            </a>
          </div>
          <div class="box actor-box">
            <a href="/actors/dup" title="田中檸檬, 枫花恋">
              <img src="//c0.jdbstatic.com/avatars/dup.jpg" />
              <strong>田中檸檬</strong>
            </a>
          </div>
          <div class="box actor-box">
            <a href="/actors/Av2e" title="三上悠亜, 鬼头桃菜">
              <img data-src="//c0.jdbstatic.com/avatars/av/Av2e.jpg" />
              <strong>三上悠亜</strong>
            </a>
          </div>
        </div>
        """
        actors = parse_popular_actors_html(sample_html)
        self.assertEqual(len(actors), 2)
        self.assertEqual(actors[0]["name"], "田中檸檬")
        self.assertEqual(actors[0]["former_name"], ["田中レモン", "楓カレン"])
        self.assertEqual(actors[0]["avatar"], "https://c0.jdbstatic.com/avatars/kz/kzx6.jpg")
        self.assertEqual(actors[1]["name"], "三上悠亜")
        self.assertEqual(actors[1]["former_name"], ["鬼头桃菜"])
        self.assertEqual(actors[1]["avatar"], "https://c0.jdbstatic.com/avatars/av/Av2e.jpg")

    @patch("app.scheduler.rank_scheduler.save_top_cast", return_value={"saved": True, "count": 2, "message": "ok"})
    @patch("app.scheduler.rank_scheduler.destroy_session")
    @patch("app.scheduler.rank_scheduler.create_session")
    @patch("app.scheduler.rank_scheduler.javdb_web.fetch_popular_actors")
    @patch("app.scheduler.rank_scheduler.library")
    def test_sync_library_top_cast_uses_javdb_fallback_when_library_empty(
        self, mock_library, mock_fetch, mock_create, mock_destroy, mock_save
    ):
        mock_library.STAR_MOSTFAV = "star_mostfav"
        mock_library.get_top_actor.return_value = []
        mock_fetch.return_value = [
            {"name": "田中檸檬", "former_name": ["楓カレン"], "avatar": "https://img/1.jpg"},
            {"name": "三上悠亜", "former_name": [], "avatar": "https://img/2.jpg"},
        ]

        fn = getattr(rank_scheduler.sync_library_top_cast, "__wrapped__", rank_scheduler.sync_library_top_cast)
        res = fn()

        mock_fetch.assert_called_once_with("censored")
        mock_save.assert_called_once()
        self.assertEqual(res["source"], "javdb_web_fallback")
        self.assertEqual(res["count"], 2)
        self.assertTrue(res["saved"])

    @patch("app.scheduler.rank_scheduler.save_top_cast", return_value={"saved": True, "count": 1, "message": "ok"})
    @patch("app.scheduler.rank_scheduler.destroy_session")
    @patch("app.scheduler.rank_scheduler.create_session")
    @patch("app.scheduler.rank_scheduler.javdb_web.fetch_popular_actors")
    @patch("app.scheduler.rank_scheduler.library")
    def test_sync_library_top_cast_skips_fallback_when_library_succeeds(
        self, mock_library, mock_fetch, mock_create, mock_destroy, mock_save
    ):
        mock_library.STAR_MOSTFAV = "star_mostfav"
        mock_library.get_top_actor.return_value = [{"name": "三上悠亜", "avatar": "https://img/2.jpg"}]

        fn = getattr(rank_scheduler.sync_library_top_cast, "__wrapped__", rank_scheduler.sync_library_top_cast)
        res = fn()

        mock_fetch.assert_not_called()
        self.assertEqual(res["source"], "library")
        self.assertEqual(res["count"], 1)


class TestUnifiedRankSchedulerLibrary(unittest.TestCase):
    @patch("app.scheduler.rank_scheduler.save_top_cast", return_value={"saved": True, "count": 2, "message": "ok"})
    @patch("app.scheduler.rank_scheduler.save_top_movie", return_value={"saved": True, "count": 20, "message": "ok"})
    @patch("app.scheduler.rank_scheduler.javdb_web.fetch_popular_actors")
    @patch("app.scheduler.rank_scheduler.library")
    @patch("app.scheduler.rank_scheduler.destroy_session")
    @patch("app.scheduler.rank_scheduler.create_session")
    def test_sync_ranks_uses_library_crawler_for_library_and_cast(
        self, mock_create, mock_destroy, mock_library, mock_fetch, mock_save_movie, mock_save_cast
    ):
        mock_library.MOSTWANTED = "vl_mostwanted"
        mock_library.BESTRATED = "vl_bestrated"
        mock_library.STAR_MOSTFAV = "star_mostfav"
        mock_library.get_top_movie.return_value = [
            {"number": f"ABP-{i:03d}", "title": "t", "poster": "p", "banner": "b"}
            for i in range(20)
        ]
        mock_library.get_top_actor.return_value = [
            {"name": "三上悠亜", "avatar": "https://img/1.jpg"},
            {"name": "田中檸檬", "avatar": "https://img/2.jpg"},
        ]

        fn = getattr(rank_scheduler.sync_ranks, "__wrapped__", rank_scheduler.sync_ranks)
        res = fn(
            rank_targets=["library-vl_mostwanted", "library-vl_bestrated", "cast-popular"],
            library_max_page=1,
        )

        self.assertEqual(mock_library.get_top_movie.call_count, 2)
        mock_library.get_top_actor.assert_called_once_with("library_cast_session")
        mock_library.get_mostwanted_fallback.assert_not_called()
        mock_fetch.assert_not_called()
        self.assertEqual(mock_save_cast.call_count, 1)
        self.assertEqual(mock_save_movie.call_count, 2)
        self.assertEqual([r["source"] for r in res["results"]], ["library", "library", "library"])
        self.assertEqual(res["synced_ranks"], 3)

    @patch("app.scheduler.rank_scheduler.save_top_cast", return_value={"saved": True, "count": 2, "message": "ok"})
    @patch("app.scheduler.rank_scheduler.save_top_movie", return_value={"saved": True, "count": 50, "message": "ok"})
    @patch("app.scheduler.rank_scheduler.javdb_web.fetch_popular_actors")
    @patch("app.scheduler.rank_scheduler.library")
    @patch("app.scheduler.rank_scheduler.destroy_session")
    @patch("app.scheduler.rank_scheduler.create_session")
    def test_sync_ranks_falls_back_only_for_mostwanted_and_cast(
        self, mock_create, mock_destroy, mock_library, mock_fetch, mock_save_movie, mock_save_cast
    ):
        fallback_50 = [
            {"number": f"MW-{i:03d}", "title": "t", "poster": "p", "banner": "b"}
            for i in range(50)
        ]
        mock_library.MOSTWANTED = "vl_mostwanted"
        mock_library.BESTRATED = "vl_bestrated"
        mock_library.STAR_MOSTFAV = "star_mostfav"
        mock_library.get_top_movie.return_value = []
        mock_library.get_top_actor.return_value = []
        mock_library.get_mostwanted_fallback.return_value = fallback_50
        mock_fetch.return_value = [
            {"name": "三上悠亜", "avatar": "https://img/1.jpg"},
            {"name": "田中檸檬", "avatar": "https://img/2.jpg"},
        ]

        fn = getattr(rank_scheduler.sync_ranks, "__wrapped__", rank_scheduler.sync_ranks)
        res = fn(
            rank_targets=["library-vl_mostwanted", "library-vl_bestrated", "cast-popular"],
            javdb_web_host="https://javdb.example",
            library_mostwanted_fallback_url="https://worker.example/mostwanted",
            library_max_page=1,
        )

        mock_library.get_mostwanted_fallback.assert_called_once_with(
            fallback_url="https://worker.example/mostwanted"
        )
        mock_fetch.assert_called_once_with("censored", base_url="https://javdb.example")
        mock_save_movie.assert_called_once_with(fallback_50, "library-vl_mostwanted")
        mock_save_cast.assert_called_once()
        self.assertEqual(
            [r["source"] for r in res["results"]],
            ["worker_fallback", "library", "javdb_web"],
        )
        self.assertEqual(res["results"][1]["count"], 0)
        self.assertFalse(res["results"][1]["saved"])

    @patch("app.scheduler.rank_scheduler.save_top_cast", return_value={"saved": True, "count": 1, "message": "ok"})
    @patch("app.scheduler.rank_scheduler.save_top_movie", return_value={"saved": True, "count": 1, "message": "ok"})
    @patch("app.scheduler.rank_scheduler.javdb_web.fetch_popular_actors")
    @patch("app.scheduler.rank_scheduler.library")
    @patch("app.scheduler.rank_scheduler.destroy_session")
    @patch("app.scheduler.rank_scheduler.create_session")
    def test_sync_ranks_falls_back_when_library_crawler_raises(
        self, mock_create, mock_destroy, mock_library, mock_fetch, mock_save_movie, mock_save_cast
    ):
        mock_library.MOSTWANTED = "vl_mostwanted"
        mock_library.BESTRATED = "vl_bestrated"
        mock_library.STAR_MOSTFAV = "star_mostfav"
        mock_library.get_top_movie.side_effect = RuntimeError("TRAWL timeout")
        mock_library.get_top_actor.side_effect = RuntimeError("TRAWL timeout")
        mock_library.get_mostwanted_fallback.return_value = [
            {"number": "MW-001", "title": "t", "poster": "p", "banner": "b"}
        ]
        mock_fetch.return_value = [{"name": "三上悠亜", "avatar": "https://img/1.jpg"}]

        fn = getattr(rank_scheduler.sync_ranks, "__wrapped__", rank_scheduler.sync_ranks)
        res = fn(
            rank_targets=["library-vl_mostwanted", "library-vl_bestrated", "cast-popular"],
            library_max_page=1,
        )

        mock_library.get_mostwanted_fallback.assert_called_once_with(fallback_url=None)
        mock_fetch.assert_called_once_with("censored", base_url=None)
        self.assertEqual(
            [r["source"] for r in res["results"]],
            ["worker_fallback", "library", "javdb_web"],
        )
        self.assertEqual(mock_save_movie.call_count, 1)
        self.assertEqual(mock_save_cast.call_count, 1)


if __name__ == "__main__":
    unittest.main()
