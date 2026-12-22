from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from app.modules.crawler import javdb_magnet, javdb_web
from app.scheduler import javdb_favorites_scheduler, javdb_subscribe_scheduler


class _FakeResp:
    def __init__(self, text: str = '', status_code: int = 200):
        self.text = text
        self.status_code = status_code


class TestJavDBMagnet(unittest.TestCase):
    def setUp(self):
        javdb_web.reset_cooldown()

    def tearDown(self):
        javdb_web.reset_cooldown()

    def test_parse_detail_filters_version_and_returns_none_without_magnets(self):
        html = '''
        <h2 class="title"><span class="current-title">ABC-123 Test</span></h2>
        <div id="magnets-content">
            <div class="item">
                <a href="magnet:?xt=urn:btih:111">dl</a>
                <span class="name">ABC-123.mp4</span>
                <span class="meta">1.5GB</span>
            </div>
            <div class="item">
                <a href="magnet:?xt=urn:btih:222">dl</a>
                <span class="name">ABC-123-C.mp4</span>
                <span class="meta">2.0GB</span>
                <div class="tags"><span class="tag">字幕</span></div>
            </div>
        </div>
        '''
        filtered = javdb_magnet.parse_detail(html, slug='xyz', number='ABC-123', magnets_version='cn')
        self.assertIsNotNone(filtered)
        self.assertEqual(filtered['magnet'], 'magnet:?xt=urn:btih:222')
        self.assertEqual(len(filtered['magnets']), 1)

        empty = javdb_magnet.parse_detail('<h2 class="title">ABC-123</h2>', slug='xyz', number='ABC-123')
        self.assertIsNone(empty)

    def test_fetch_movie_magnets_throttle_and_region_block(self):
        anon = MagicMock()
        anon.get.return_value = _FakeResp(status_code=403)
        with patch.object(javdb_web, '_new_session', return_value=anon), \
             patch.object(javdb_web, 'login') as mock_login:
            res = javdb_magnet.fetch_movie_magnets('abc123')
        self.assertIsNone(res)
        mock_login.assert_not_called()

        anon.get.return_value = _FakeResp(text='<html>版權限制 region_blocked</html>', status_code=200)
        with patch.object(javdb_web, '_new_session', return_value=anon):
            with self.assertRaises(javdb_web.JavDBBlockedError):
                javdb_magnet.fetch_movie_magnets('abc123')


class TestJavDBFavoritesScheduler(unittest.TestCase):
    def test_sync_javdb_favorites_raises_without_login(self):
        with patch.object(
            javdb_web,
            'fetch_favorite_numbers',
            side_effect=javdb_web.JavDBBlockedError('未登录'),
        ):
            with self.assertRaises(javdb_web.JavDBBlockedError):
                javdb_favorites_scheduler.sync_javdb_favorites.__wrapped__()


class TestJavDBSubscribeScheduler(unittest.TestCase):
    def test_adapt_sleep_3s_base_backoff_and_recovery(self):
        base = 3.0
        # 撞限流拉长
        widened = javdb_subscribe_scheduler._adapt_sleep(base, base, ok=False)
        self.assertGreater(widened, base)
        self.assertAlmostEqual(widened, 5.1, places=1)
        # 连续顺利逐步收回，但不低于 base
        recovered = javdb_subscribe_scheduler._adapt_sleep(widened, base, ok=True)
        self.assertLess(recovered, widened)
        self.assertGreaterEqual(recovered, base)
        floor = javdb_subscribe_scheduler._adapt_sleep(base, base, ok=True)
        self.assertEqual(floor, base)

    def test_backoff_grows_with_attempt(self):
        with patch('app.scheduler.javdb_subscribe_scheduler.random.uniform', return_value=18.0):
            self.assertEqual(javdb_subscribe_scheduler._backoff(0), 18.0)
            self.assertEqual(javdb_subscribe_scheduler._backoff(1), 36.0)
            self.assertEqual(javdb_subscribe_scheduler._backoff(2), 72.0)


if __name__ == '__main__':
    unittest.main()
