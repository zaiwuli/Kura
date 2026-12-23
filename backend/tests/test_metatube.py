from __future__ import annotations

import json
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1 import config as config_api
from app.core.database import Base, get_db
from app.core.security import create_access_token
from app.models.cast import Cast
from app.models.config import Config
from app.models.user import User
from app.modules.crawler import metatube
from app.scheduler import FUNC_MAP, movie_scheduler


def _make_response(status_code: int, payload: dict | None = None, json_error: bool = False):
    resp = MagicMock()
    resp.status_code = status_code
    if json_error:
        resp.json.side_effect = ValueError('invalid json')
    else:
        resp.json.return_value = payload if payload is not None else {}
    return resp


def _make_session_ctx(responses: list):
    sess = MagicMock()
    sess.get.side_effect = responses
    ctx = MagicMock()
    ctx.__enter__.return_value = sess
    ctx.__exit__.return_value = False
    return ctx, sess


class TestMetaTubeClient(unittest.TestCase):
    def test_unconfigured_skips_all_calls(self):
        settings = SimpleNamespace(METATUBE_URL=None, METATUBE_TOKEN=None)
        with (
            patch.object(metatube.config_manager, 'get', return_value=settings),
            patch('app.modules.crawler.metatube.requests.Session') as mock_sess,
        ):
            self.assertFalse(metatube.is_configured())
            self.assertEqual(metatube.get_movie('SSIS-001'), ([], []))
            self.assertEqual(metatube.get_actor('测试演员'), (None, False))
            ok, info, msg = metatube.test_connection()
            self.assertFalse(ok)
            self.assertIsNone(info)
            self.assertTrue(msg)
        mock_sess.assert_not_called()

    def test_connection_success_and_failures(self):
        settings = SimpleNamespace(METATUBE_URL='http://metatube.test:8080/', METATUBE_TOKEN='test-token')

        ctx_ok, sess_ok = _make_session_ctx([
            _make_response(200, {'data': {'app': 'metatube', 'version': '1.4.1'}}),
        ])
        with (
            patch.object(metatube.config_manager, 'get', return_value=settings),
            patch('app.modules.crawler.metatube.requests.Session', return_value=ctx_ok),
        ):
            ok, info, msg = metatube.test_connection()
        self.assertTrue(ok)
        self.assertEqual(info, {'app': 'metatube', 'version': '1.4.1'})
        self.assertIn('1.4.1', msg)
        self.assertFalse(sess_ok.trust_env)
        _, kwargs = sess_ok.get.call_args
        self.assertEqual(kwargs['headers']['Authorization'], 'Bearer test-token')

        ctx_401, _ = _make_session_ctx([_make_response(401, {})])
        with (
            patch.object(metatube.config_manager, 'get', return_value=settings),
            patch('app.modules.crawler.metatube.requests.Session', return_value=ctx_401),
        ):
            ok, info, msg = metatube.test_connection(url='http://metatube.test:8080', token='wrong')
        self.assertFalse(ok)
        self.assertIsNone(info)
        self.assertIn('401', msg)

        ctx_err = MagicMock()
        sess_err = MagicMock()
        sess_err.get.side_effect = requests.ConnectionError('boom')
        ctx_err.__enter__.return_value = sess_err
        ctx_err.__exit__.return_value = False
        with (
            patch.object(metatube.config_manager, 'get', return_value=settings),
            patch('app.modules.crawler.metatube.requests.Session', return_value=ctx_err),
        ):
            ok, _, msg = metatube.test_connection(url='http://metatube.test:8080', token='')
        self.assertFalse(ok)
        self.assertIn('boom', msg)

    def test_get_movie_maps_detail_and_filters_non_public_and_now_printing(self):
        settings = SimpleNamespace(METATUBE_URL='http://metatube.test:8080', METATUBE_TOKEN='')
        search_resp = _make_response(
            200,
            {
                'data': [
                    {
                        'id': 'ssis00001',
                        'number': 'SSIS-001',
                        'title': '搜索标题',
                        'provider': 'FANZA',
                        'thumb_url': 'https://pics.dmm.co.jp/mono/movie/n/now_printing.jpg',
                        'cover_url': 'https://pics.dmm.co.jp/digital/video/ssis00001/ssis00001pl.jpg',
                    }
                ]
            },
        )
        detail_resp = _make_response(
            200,
            {
                'data': {
                    'id': 'ssis00001',
                    'number': 'SSIS-001',
                    'title': '详情标题',
                    'summary': '影片简介',
                    'provider': 'FANZA',
                    'actors': ['三上悠亜', '三上悠亜'],
                    'thumb_url': 'http://metatube.test:8080/v1/images/proxy.jpg',
                    'big_thumb_url': 'https://pics.dmm.co.jp/digital/video/ssis00001/ssis00001ps.jpg',
                    'cover_url': 'http://192.168.1.99:8080/v1/images/local.jpg',
                    'big_cover_url': 'https://pics.dmm.co.jp/digital/video/ssis00001/ssis00001pl.jpg',
                    'preview_images': [
                        'https://pics.dmm.co.jp/now_printing.jpg',
                        'http://127.0.0.1:8080/local.jpg',
                        'https://pics.dmm.co.jp/digital/video/ssis00001/jp-1.jpg',
                    ],
                    'maker': 'S1',
                    'label': 'S1 NO.1 STYLE',
                    'series': '测试系列',
                    'genres': ['剧情', '剧情'],
                    'runtime': 125,
                    'release_date': '2021-01-19T00:00:00Z',
                }
            },
        )
        ctx1, sess1 = _make_session_ctx([search_resp])
        ctx2, sess2 = _make_session_ctx([detail_resp])

        with (
            patch.object(metatube.config_manager, 'get', return_value=settings),
            patch('app.modules.crawler.metatube.requests.Session', side_effect=[ctx1, ctx2]),
        ):
            movies, casts = metatube.get_movie('SSIS-001')

        self.assertEqual(len(movies), 1)
        m = movies[0]
        self.assertEqual(m['number'], 'SSIS-001')
        self.assertEqual(m['title'], '详情标题')
        self.assertEqual(m['description'], '影片简介')
        self.assertEqual(m['release_date'], date(2021, 1, 19))
        self.assertEqual(m['duration'], 125)
        self.assertEqual(m['poster'], 'https://pics.dmm.co.jp/digital/video/ssis00001/ssis00001ps.jpg')
        self.assertEqual(m['banner'], 'https://pics.dmm.co.jp/digital/video/ssis00001/ssis00001pl.jpg')
        self.assertEqual(m['still_photos'], ['https://pics.dmm.co.jp/digital/video/ssis00001/jp-1.jpg'])
        self.assertEqual(m['producer'], 'S1')
        self.assertEqual(m['publisher'], 'S1 NO.1 STYLE')
        self.assertEqual(m['series'], '测试系列')
        self.assertEqual(m['cast_names'], ['三上悠亜'])
        self.assertEqual(casts, [{'name': '三上悠亜', 'former_name': [], 'avatar': None}])
        self.assertNotIn('Authorization', sess1.get.call_args[1]['headers'])
        self.assertFalse(sess2.trust_env)

    def test_get_actor_alias_hit_404_and_5xx_distinction(self):
        settings = SimpleNamespace(METATUBE_URL='http://metatube.test:8080', METATUBE_TOKEN='tok')

        # 主名 404，别名命中并补充 detail aliases
        ctxs = [
            _make_session_ctx([_make_response(404)])[0],
            _make_session_ctx([
                _make_response(
                    200,
                    {'data': [{'id': 'a1', 'name': '新有菜', 'provider': 'AVBASE', 'images': ['https://example.com/a1.jpg']}]},
                )
            ])[0],
            _make_session_ctx([
                _make_response(
                    200,
                    {
                        'data': {
                            'id': 'a1',
                            'name': '新有菜',
                            'aliases': ['橋本ありな', '新有菜'],
                            'images': ['https://example.com/a1_hd.jpg'],
                        }
                    },
                )
            ])[0],
        ]
        with (
            patch.object(metatube.config_manager, 'get', return_value=settings),
            patch('app.modules.crawler.metatube.requests.Session', side_effect=ctxs),
        ):
            actor, definitive_miss = metatube.get_actor('未知主名', aliases=['新有菜', '未知主名'])
        self.assertFalse(definitive_miss)
        self.assertEqual(
            actor,
            {'name': '新有菜', 'avatar': 'https://example.com/a1_hd.jpg', 'former_name': ['橋本ありな']},
        )

        # 全部 404 -> (None, True)
        ctxs_404 = [
            _make_session_ctx([_make_response(404)])[0],
            _make_session_ctx([_make_response(404)])[0],
        ]
        with (
            patch.object(metatube.config_manager, 'get', return_value=settings),
            patch('app.modules.crawler.metatube.requests.Session', side_effect=ctxs_404),
        ):
            actor, definitive_miss = metatube.get_actor('不存在', aliases=['别名不存在'])
        self.assertIsNone(actor)
        self.assertTrue(definitive_miss)

        # 遇到 500 -> (None, False)
        ctxs_500 = [
            _make_session_ctx([_make_response(404)])[0],
            _make_session_ctx([_make_response(500)])[0],
        ]
        with (
            patch.object(metatube.config_manager, 'get', return_value=settings),
            patch('app.modules.crawler.metatube.requests.Session', side_effect=ctxs_500),
        ):
            actor, definitive_miss = metatube.get_actor('不存在', aliases=['触发500'])
        self.assertIsNone(actor)
        self.assertFalse(definitive_miss)


class TestMetaTubeConfigEndpoint(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            'sqlite:///:memory:',
            connect_args={'check_same_thread': False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(bind=self.engine, tables=[User.__table__])
        self.Session = sessionmaker(bind=self.engine)
        db = self.Session()
        db.add(User(id=1, username='admin', hashed_password='pw'))
        db.commit()
        db.close()

        app = FastAPI()

        def override_get_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        app.include_router(config_api.router, prefix='/api/v1/config')
        self.client = TestClient(app)
        self.headers = {'Authorization': f'Bearer {create_access_token({"sub": "admin"})}'}

    def tearDown(self):
        self.engine.dispose()

    def test_auth_required_and_test_endpoint_responses(self):
        self.assertEqual(self.client.post('/api/v1/config/metatube/test', json={}).status_code, 401)

        with patch(
            'app.api.v1.config.metatube.test_connection',
            return_value=(True, {'app': 'metatube', 'version': '1.4.1'}, '连接成功：metatube v1.4.1'),
        ) as mock_test:
            resp = self.client.post(
                '/api/v1/config/metatube/test',
                json={'url': 'http://metatube.test:8080', 'token': 'secret'},
                headers=self.headers,
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body['code'], 0)
        self.assertEqual(body['data'], {'app': 'metatube', 'version': '1.4.1'})
        mock_test.assert_called_once_with(url='http://metatube.test:8080', token='secret')

        with patch(
            'app.api.v1.config.metatube.test_connection',
            return_value=(False, None, '连接失败：timeout'),
        ):
            resp_fail = self.client.post(
                '/api/v1/config/metatube/test',
                json={},
                headers=self.headers,
            )
        self.assertEqual(resp_fail.status_code, 200)
        self.assertEqual(resp_fail.json()['code'], 1)
        self.assertEqual(resp_fail.json()['message'], '连接失败：timeout')


class TestSchedulerFallbackAndCastAvatars(unittest.TestCase):
    def test_func_map_replaced_r18_with_cast_avatar_task(self):
        names = [item['func_name'] for item in FUNC_MAP]
        self.assertNotIn('sync_r18_posters', names)
        self.assertIn('sync_missing_cast_avatars', names)

    def test_sync_movies_fallback_chain_avbase_metatube_javdb(self):
        incomplete = SimpleNamespace(number='SSIS-100')
        saved_movies: list[dict] = []

        @contextmanager
        def fake_scope():
            yield MagicMock()

        with (
            patch('app.scheduler.movie_scheduler.session_scope', fake_scope),
            patch('app.scheduler.movie_scheduler.get_incomplete_movies', return_value=[incomplete]),
            patch('app.scheduler.movie_scheduler.av_base.get_movie', return_value=([{'number': 'SSIS-100', 'title': 'AvBase标题'}], [])),
            patch('app.scheduler.movie_scheduler.metatube.is_configured', return_value=True),
            patch(
                'app.scheduler.movie_scheduler.metatube.get_movie',
                return_value=(
                    [{'number': 'SSIS-100', 'release_date': date(2024, 2, 1), 'banner': 'https://example.com/b.jpg'}],
                    [{'name': '演员A', 'avatar': None, 'former_name': []}],
                ),
            ) as mock_mt,
            patch('app.scheduler.movie_scheduler.javdb.get_movie') as mock_javdb,
            patch('app.scheduler.movie_scheduler.sync_casts'),
            patch('app.scheduler.movie_scheduler.upsert_movie', side_effect=lambda _s, m: saved_movies.append(m)),
        ):
            res = movie_scheduler.sync_movies.__wrapped__()

        self.assertEqual(res['completed'], 1)
        mock_mt.assert_called_once_with('SSIS-100')
        mock_javdb.assert_not_called()
        self.assertEqual(saved_movies[0]['title'], 'AvBase标题')
        self.assertEqual(saved_movies[0]['banner'], 'https://example.com/b.jpg')
        self.assertEqual(saved_movies[0]['cast_names'], ['演员A'])

        # 若 MetaTube 仍不全，则继续走 JavDB
        with (
            patch('app.scheduler.movie_scheduler.session_scope', fake_scope),
            patch('app.scheduler.movie_scheduler.get_incomplete_movies', return_value=[incomplete]),
            patch('app.scheduler.movie_scheduler.av_base.get_movie', return_value=([], [])),
            patch('app.scheduler.movie_scheduler.metatube.is_configured', return_value=True),
            patch('app.scheduler.movie_scheduler.metatube.get_movie', return_value=([{'number': 'SSIS-100', 'title': 'MT标题'}], [])),
            patch(
                'app.scheduler.movie_scheduler.javdb.get_movie',
                return_value=(
                    [{'number': 'SSIS-100', 'release_date': date(2024, 2, 1), 'banner': 'https://example.com/j.jpg'}],
                    [{'name': '演员B', 'avatar': 'https://example.com/b.jpg'}],
                ),
            ) as mock_javdb2,
            patch('app.scheduler.movie_scheduler.sync_casts'),
            patch('app.scheduler.movie_scheduler.upsert_movie'),
        ):
            movie_scheduler.sync_movies.__wrapped__()
        mock_javdb2.assert_called_once_with('SSIS-100')

    def test_sync_missing_cast_avatars_update_cooldown_and_error(self):
        c1 = Cast(id=1, name='命中演员', cn_name='命中中文', former_name=['旧名'], avatar=None)
        c2 = Cast(id=2, name='确认404演员', cn_name=None, former_name=[], avatar='')
        c3 = Cast(id=3, name='网络报错演员', cn_name=None, former_name=[], avatar=None)
        c4 = Cast(id=4, name='冷却中演员', cn_name=None, former_name=[], avatar=None)

        recent_ts = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        expired_ts = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
        configs: dict[str, Config] = {
            movie_scheduler.AVATAR_MISS_CACHE_KEY: Config(
                key=movie_scheduler.AVATAR_MISS_CACHE_KEY,
                content=json.dumps({'4': recent_ts, '2': expired_ts, '999': recent_ts}),
            )
        }
        casts_by_id = {c.id: c for c in [c1, c2, c3, c4]}

        class _FakeSession:
            def query(self, entity):
                q = MagicMock()
                if entity is Config:
                    q.filter.return_value.first.side_effect = lambda: configs.get(movie_scheduler.AVATAR_MISS_CACHE_KEY)
                elif entity is Cast:
                    def _filter(expr):
                        right = getattr(expr, 'right', None)
                        val = getattr(right, 'value', None)
                        fq = MagicMock()
                        fq.order_by.return_value.all.return_value = [c1, c2, c3, c4]
                        fq.first.return_value = casts_by_id.get(val)
                        return fq
                    q.filter.side_effect = _filter
                return q

            def add(self, obj):
                if isinstance(obj, Config):
                    configs[obj.key] = obj

        @contextmanager
        def fake_scope():
            yield _FakeSession()

        def fake_mt_actor(name, aliases=None):
            if name == '命中演员':
                return {'name': '命中演员', 'avatar': 'https://example.com/c1.jpg', 'former_name': ['新别名', '旧名', '命中演员']}, False
            if name == '确认404演员':
                return None, True
            if name == '网络报错演员':
                return None, False
            raise AssertionError(f'unexpected call for {name}')

        with (
            patch('app.scheduler.movie_scheduler.session_scope', fake_scope),
            patch('app.scheduler.movie_scheduler.metatube.is_configured', return_value=True),
            patch('app.scheduler.movie_scheduler.av_base.get_talent', return_value=None),
            patch('app.scheduler.movie_scheduler.metatube.get_actor', side_effect=fake_mt_actor),
        ):
            res = movie_scheduler.sync_missing_cast_avatars.__wrapped__(limit=10, cooldown_days=7)

        self.assertEqual(res['scanned'], 3)
        self.assertEqual(res['updated'], 1)
        self.assertEqual(res['cooled_down'], 1)
        self.assertEqual(res['skipped_cooldown'], 1)
        self.assertEqual(res['failed'], 1)
        self.assertEqual(c1.avatar, 'https://example.com/c1.jpg')
        self.assertEqual(c1.former_name, ['旧名', '新别名'])

        saved_cache = json.loads(configs[movie_scheduler.AVATAR_MISS_CACHE_KEY].content)
        self.assertIn('2', saved_cache)
        self.assertIn('4', saved_cache)
        self.assertNotIn('3', saved_cache)
        self.assertNotIn('999', saved_cache)
        self.assertNotIn('1', saved_cache)


if __name__ == '__main__':
    unittest.main()
