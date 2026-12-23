from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from app.modules.crawler import javdb, javdb_web


class _FakeResp:
    def __init__(self, text: str = '', status_code: int = 200, json_data=None):
        self.text = text
        self.status_code = status_code
        self._json = json_data

    def json(self):
        if self._json is None:
            raise ValueError('not json')
        return self._json


class TestJavDBWebAuthAndAnon(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.session_file = os.path.join(self.tmpdir.name, 'javdb_session.json')
        self.patch_file = patch.object(javdb_web, 'SESSION_FILE', self.session_file)
        self.patch_file.start()
        javdb_web.reset_cooldown()

    def tearDown(self):
        self.patch_file.stop()
        self.tmpdir.cleanup()
        javdb_web.reset_cooldown()

    def _write_state(self, data: dict):
        with open(self.session_file, 'w', encoding='utf-8') as fp:
            json.dump(data, fp)

    def _read_state(self) -> dict:
        if not os.path.exists(self.session_file):
            return {}
        with open(self.session_file, 'r', encoding='utf-8') as fp:
            return json.load(fp)

    def test_expired_cookie_discarded_and_fallback_anonymous(self):
        self._write_state({'cookie': 'old=expired'})
        probe_session = MagicMock()
        probe_session.headers = {}
        probe_session.get.return_value = _FakeResp(text='<html>请登录</html>', status_code=200)
        anon_session = MagicMock()
        anon_session.headers = {}

        with patch.object(javdb_web, '_new_session', side_effect=[probe_session, anon_session]):
            session = javdb_web._authed_session(allow_anonymous=True)

        self.assertIs(session, anon_session)
        self.assertNotIn('cookie', self._read_state())
        self.assertNotIn('Cookie', session.headers)

    def test_favorites_without_login_raises(self):
        self._write_state({})
        with self.assertRaises(javdb_web.JavDBBlockedError):
            javdb_web._authed_session(allow_anonymous=False)

    def test_fetch_favorite_numbers_relogs_at_most_once(self):
        self._write_state({'cookie': 'alive=1'})
        first_session = MagicMock()
        first_session.headers = {}
        first_session.get.return_value = _FakeResp(text='<html>请先登录</html>', status_code=200)

        second_session = MagicMock()
        second_session.headers = {}
        second_session.get.return_value = _FakeResp(text='<html>仍然未登录</html>', status_code=200)

        with patch.object(javdb_web, '_authed_session', side_effect=[first_session, second_session]) as mock_auth:
            numbers = javdb_web.fetch_favorite_numbers(max_page=3)

        self.assertEqual(numbers, [])
        self.assertEqual(mock_auth.call_count, 2)
        self.assertFalse(mock_auth.call_args_list[0].kwargs.get('force', False))
        self.assertTrue(mock_auth.call_args_list[1].kwargs.get('force', False))

    def test_403_429_throttle_retry_does_not_trip_circuit(self):
        self.assertFalse(javdb_web.check_blocked(_FakeResp(status_code=403), label='search', throttle_retry=True))
        self.assertFalse(javdb_web.check_blocked(_FakeResp(status_code=429), label='search', throttle_retry=True))
        self.assertEqual(javdb_web.cooling_down(), 0)

    def test_region_blocked_raises_immediately(self):
        with self.assertRaises(javdb_web.JavDBBlockedError):
            javdb_web.check_blocked(
                _FakeResp(text='<html>版權限制 region_blocked</html>', status_code=200),
                label='detail',
                throttle_retry=True,
            )

    def test_age_confirm_modal_not_region_blocked(self):
        html = (
            '<html><body>'
            '<div class="modal">請確認您已滿18歲或您所在地區的法定成年年齡</div>'
            '<div class="movie-list"><div class="item">x</div></div>'
            '</body></html>'
        )
        resp = _FakeResp(text=html, status_code=200)
        self.assertFalse(javdb_web._is_region_blocked(resp))
        self.assertTrue(javdb_web.check_blocked(resp, label='ranking', throttle_retry=True))

    def test_parse_ranking_movies(self):
        html = '''
        <div class="movie-list h cols-4 vcols-8">
          <div class="item">
            <a class="box" href="/v/abc">
              <div class="cover"><img src="https://c0.jdbstatic.com/covers/ab/ABC-001.jpg" /></div>
              <div class="video-title"><strong>ABC-001</strong> 示例标题一</div>
              <div class="meta">2026-12-01</div>
            </a>
          </div>
          <div class="item">
            <a class="box" href="/v/def">
              <div class="cover"><img data-src="https://c0.jdbstatic.com/covers/de/DEF-002.jpg" /></div>
              <div class="video-title"><strong>DEF-002</strong> 示例标题二</div>
              <div class="meta">发布 2026-11-20</div>
            </a>
          </div>
        </div>
        '''
        movies = javdb_web._parse_ranking_movies(html)
        self.assertEqual(len(movies), 2)
        self.assertEqual(movies[0], {
            'number': 'ABC-001',
            'title': '示例标题一',
            'banner': 'https://c0.jdbstatic.com/covers/ab/ABC-001.jpg',
            'poster': 'https://c0.jdbstatic.com/covers/ab/ABC-001.jpg',
            'release_date': '2026-12-01',
        })
        self.assertEqual(movies[1]['number'], 'DEF-002')
        self.assertEqual(movies[1]['release_date'], '2026-11-20')
        self.assertEqual(movies[1]['banner'], 'https://c0.jdbstatic.com/covers/de/DEF-002.jpg')

    def test_cooldown_ladder_and_no_repeat_escalation(self):
        w1 = javdb_web.cool_down('403')
        self.assertEqual(w1, 120)
        # 冷却期内重复触发不应升级
        w1_repeat = javdb_web.cool_down('403 again')
        self.assertLessEqual(w1_repeat, 120)

        javdb_web._cooldown_state['until'] = 0
        self.assertEqual(javdb_web.cool_down('403 round 2'), 240)
        javdb_web._cooldown_state['until'] = 0
        self.assertEqual(javdb_web.cool_down('403 round 3'), 480)
        javdb_web._cooldown_state['until'] = 0
        with self.assertRaises(javdb_web.JavDBBlockedError):
            javdb_web.cool_down('403 round 4')

    def test_login_gate1_alive_cookie_zero_requests(self):
        self._write_state({'cookie': 'good=1'})
        with patch.object(javdb_web, '_cookie_alive', return_value=True), \
             patch.object(javdb_web, '_new_session') as mock_sess:
            cookie = javdb_web.login(force=False)
        self.assertEqual(cookie, 'good=1')
        mock_sess.assert_not_called()

    def test_login_gate2_rate_guards(self):
        # 熔断期内
        self._write_state({'banned_until': time.time() + 600, 'ban_reason': 'test'})
        with self.assertRaises(javdb_web.JavDBBlockedError):
            javdb_web._guard_login_rate()

        # 24 小时次数超限
        now = time.time()
        self._write_state({'login_history': [now - i for i in range(javdb_web._MAX_LOGINS_PER_24H)]})
        with self.assertRaises(javdb_web.JavDBBlockedError):
            javdb_web._guard_login_rate()

        # 间隔过短
        self._write_state({'last_login_attempt': now - 10})
        with self.assertRaises(javdb_web.JavDBBlockedError):
            javdb_web._guard_login_rate()

    def test_login_gate3_banned_account_6h_and_bad_credentials(self):
        fake_session = MagicMock()
        fake_session.headers = {}
        fake_session.cookies = {}
        fake_session.get.return_value = _FakeResp(
            text='<meta name="csrf-token" content="tok123">'
        )
        fake_session.post.return_value = _FakeResp(text='{"error":"账号已被封禁"}')

        with patch.object(javdb_web, '_new_session', return_value=fake_session):
            with self.assertRaises(javdb_web.JavDBBlockedError):
                javdb_web.login(force=True, username='u', password='p')
        state = self._read_state()
        self.assertGreater(state.get('banned_until', 0) - time.time(), 21000)

        # 账号或密码错误：不设 6 小时封禁，立即终止
        self._write_state({})
        fake_session.post.return_value = _FakeResp(text='{"error":"账号或密码错误"}')
        with patch.object(javdb_web, '_new_session', return_value=fake_session):
            with self.assertRaises(javdb_web.JavDBBlockedError) as ctx:
                javdb_web.login(force=True, username='u', password='wrong')
        self.assertIn('账号或密码错误', str(ctx.exception))
        self.assertNotIn('banned_until', self._read_state())

    def test_get_base_url_normalization(self):
        fake_cfg = MagicMock()

        with patch.object(javdb_web.config_manager, 'get', return_value=fake_cfg):
            fake_cfg.JAVDB_WEB_HOST = None
            self.assertEqual(javdb_web.get_base_url(), 'https://javdb.com')

            fake_cfg.JAVDB_WEB_HOST = '   '
            self.assertEqual(javdb_web.get_base_url(), 'https://javdb.com')

            fake_cfg.JAVDB_WEB_HOST = '  javdb521.com/  '
            self.assertEqual(javdb_web.get_base_url(), 'https://javdb521.com')

            fake_cfg.JAVDB_WEB_HOST = 'https://mirror.example.org///'
            self.assertEqual(javdb_web.get_base_url(), 'https://mirror.example.org')

            fake_cfg.JAVDB_WEB_HOST = 'http://127.0.0.1:8080/'
            self.assertEqual(javdb_web.get_base_url(), 'http://127.0.0.1:8080')

    def test_fetch_ranking_movies_uses_custom_web_host(self):
        fake_cfg = MagicMock()
        fake_cfg.JAVDB_WEB_HOST = 'javdb521.com/'
        fake_cfg.PROXY = None
        fake_session = MagicMock()
        fake_session.get.return_value = _FakeResp(
            text='<div class="movie-list"><div class="item"><div class="video-title"><strong>XYZ-001</strong> 测试</div></div></div>',
            status_code=200,
        )

        with patch.object(javdb_web.config_manager, 'get', return_value=fake_cfg), \
             patch.object(javdb_web, '_new_session', return_value=fake_session):
            movies = javdb_web.fetch_ranking_movies('0', 'daily')

        self.assertEqual(len(movies), 1)
        self.assertEqual(movies[0]['number'], 'XYZ-001')
        called_url = fake_session.get.call_args.args[0]
        self.assertEqual(called_url, 'https://javdb521.com/rankings/movies?p=daily&t=censored')


class TestJavDBAppApiIsolation(unittest.TestCase):
    def setUp(self):
        javdb._api_block_until = 0.0
        javdb._api_block_reason = ''

    def tearDown(self):
        javdb._api_block_until = 0.0
        javdb._api_block_reason = ''

    def test_rankings_block_does_not_affect_actors_recommend(self):
        javdb._block_api('接口要求登录', hours=6)
        self.assertIsNone(javdb._request_json('https://api.btyjscl.com/api/v1/rankings?type=0&period=daily'))
        self.assertIsNone(javdb._request_json('https://api.btyjscl.com/api/v2/search?q=ABC-123'))

        ok_resp = _FakeResp(status_code=200, json_data={'data': {'new_actors': []}})
        with patch.object(javdb, 'safe_get', return_value=ok_resp) as mock_get:
            res = javdb._request_json('https://api.btyjscl.com/api/v1/actors/recommend')
        self.assertEqual(res, {'data': {'new_actors': []}})
        mock_get.assert_called_once()


if __name__ == '__main__':
    unittest.main()
