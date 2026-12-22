import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from app.modules.crawler.library import Library
from app.scheduler import rank_scheduler


class TestLibraryCrawler(unittest.TestCase):
    def setUp(self):
        self.lib = Library()

    @patch("app.modules.crawler.library.logger")
    @patch("app.modules.crawler.library.safe_post")
    @patch("app.modules.crawler.library.config_manager")
    def test_unconfigured_flaresolverr_returns_none_with_warning(self, mock_cfg, mock_post, mock_logger):
        mock_cfg.get.return_value = SimpleNamespace(FLARE_SOLVERR_URL="")
        result = self.lib.crawler_html("https://www.javlibrary.com/cn/vl_bestrated.php?page=1", "library_session")
        self.assertIsNone(result)
        mock_post.assert_not_called()
        mock_logger.warning.assert_called_once()

    @patch("app.modules.crawler.library.safe_post")
    @patch("app.modules.crawler.library.config_manager")
    def test_payload_and_timeout_buffer(self, mock_cfg, mock_post):
        mock_cfg.get.return_value = SimpleNamespace(FLARE_SOLVERR_URL="http://192.168.31.2:8191/")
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
        mock_cfg.get.return_value = SimpleNamespace(FLARE_SOLVERR_URL="http://192.168.31.2:8191/v1")
        mock_post.return_value = None

        html = self.lib.crawler_html("https://www.javlibrary.com/cn/vl_bestrated.php?page=1", "library_session")
        self.assertIsNone(html)
        mock_logger.error.assert_called_once()
        self.assertIn("FlareSolverr", mock_logger.error.call_args[0][0])

    @patch("app.modules.crawler.library.logger")
    @patch("app.modules.crawler.library.safe_post")
    @patch("app.modules.crawler.library.config_manager")
    def test_non_200_and_error_status_log_warning(self, mock_cfg, mock_post, mock_logger):
        mock_cfg.get.return_value = SimpleNamespace(FLARE_SOLVERR_URL="http://192.168.31.2:8191")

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

    @patch("app.scheduler.rank_scheduler.destroy_session")
    @patch("app.scheduler.rank_scheduler.create_session")
    @patch("app.scheduler.rank_scheduler.library")
    def test_sync_library_top_cast_reuses_and_destroys_session(
        self, mock_library, mock_create, mock_destroy
    ):
        mock_library.get_top_actor.return_value = []
        fn = getattr(rank_scheduler.sync_library_top_cast, "__wrapped__", rank_scheduler.sync_library_top_cast)
        result = fn()

        mock_create.assert_called_once_with("library_cast_session")
        mock_destroy.assert_called_once_with("library_cast_session")
        self.assertEqual(result, [])


if __name__ == "__main__":
    unittest.main()
