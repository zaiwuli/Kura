from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from pydantic import ValidationError

from app.api.services import r18_service
from app.models.article import Article
from app.models.movie import Movie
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

    def query(self, *entities):
        if len(entities) == 1:
            entity = entities[0]
            if entity is Movie:
                return _MovieQuery(self)
            if entity is Article:
                return _ArticleQuery(self)
        return _FakeQuery([])

    def add(self, obj):
        if isinstance(obj, Movie):
            self.movies[obj.number] = obj
        elif isinstance(obj, Article):
            self.articles.append(obj)

    def commit(self):
        pass


class _MovieQuery(_FakeQuery):
    def __init__(self, store: _InMemoryStore):
        self._store = store
        self._numbers: set[str] | None = None

    def filter(self, expr):
        right = getattr(expr, 'right', None)
        val = getattr(right, 'value', None)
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
        right = getattr(expr, 'right', None)
        val = getattr(right, 'value', None)
        if isinstance(val, (list, tuple, set)):
            self._numbers = set(val)
        elif isinstance(val, str):
            self._numbers = {val}
        return self

    def all(self):
        if self._numbers is None:
            return list(self._store.articles)
        return [a for a in self._store.articles if a.match_number in self._numbers]


class TestR18PosterService(unittest.TestCase):
    def setUp(self):
        self.store = _InMemoryStore()

    def test_normalize_and_placeholder_filter(self):
        self.assertEqual(r18_service.normalize_movie_number('ssis001'), 'SSIS-001')
        self.assertEqual(r18_service.normalize_movie_number('ipx-123'), 'IPX-123')
        self.assertFalse(r18_service.is_valid_public_image_url('https://pics.dmm.co.jp/mono/movie/n/now_printing.jpg'))
        self.assertFalse(r18_service.is_valid_public_image_url('file:///tmp/a.jpg'))
        self.assertFalse(r18_service.is_valid_public_image_url('http://10.0.0.5:8080/v1/images/a.jpg'))
        self.assertTrue(r18_service.is_valid_public_image_url('https://pics.dmm.co.jp/digital/video/ssis00001/ssis00001pl.jpg'))

    def test_local_movie_and_article_hit_without_r18_lookup(self):
        self.store.add(
            Movie(
                number='SSIS-001',
                title='本地影片',
                poster='https://example.com/ssis001.jpg',
                banner='https://example.com/ssis001.jpg',
            )
        )
        self.store.add(
            Article(
                tid=1,
                title='本地资源',
                match_number='IPX-001',
                section='有码',
                preview_images=[
                    'https://example.com/now_printing.jpg',
                    'https://example.com/ipx001.jpg',
                ],
            )
        )

        with patch('app.api.services.r18_service.query_avdb_r18_videos') as mock_r18:
            resp_movie = r18_service.get_movie_poster('ssis001', self.store)
            resp_article = r18_service.get_movie_poster('IPX-001', self.store)

        mock_r18.assert_not_called()
        self.assertEqual(resp_movie['data']['source'], 'local_movie')
        self.assertTrue(resp_movie['data']['cached'])
        self.assertIn('/api/v1/img-proxy/?url=', resp_movie['data']['proxied_poster'])

        self.assertEqual(resp_article['data']['source'], 'local_article')
        self.assertEqual(resp_article['data']['poster'], 'https://example.com/ipx001.jpg')
        self.assertNotIn('now_printing', resp_article['data']['poster'])

    def test_avdb_r18_fallback_hit_and_batch(self):
        fake_r18 = {
            'SSIS-002': {
                'number': 'SSIS-002',
                'title': 'AVdb R18 标题',
                'release_date': '2024-01-15',
                'poster': 'https://example.com/ssis002_p.jpg',
                'banner': 'https://example.com/ssis002_p.jpg',
                'still_photos': ['https://example.com/s1.jpg'],
            }
        }
        with patch('app.api.services.r18_service.query_avdb_r18_videos', return_value=fake_r18):
            res = r18_service.get_movie_poster('SSIS-002', self.store)
            self.assertEqual(res['data']['source'], 'avdb_r18')
            self.assertTrue(res['data']['cached'])
            self.assertIn('/api/v1/img-proxy/?url=', res['data']['proxied_poster'])

            batch_param = MoviePosterBatchParam(numbers=['SSIS-002', 'MISS-001'])
            batch_res = r18_service.get_movie_posters_batch(batch_param, self.store)
            self.assertEqual(len(batch_res['data']), 2)
            self.assertEqual(batch_res['data'][0]['source'], 'avdb_r18')
            self.assertEqual(batch_res['data'][1]['source'], 'not_found')

    def test_batch_validation_limit(self):
        with self.assertRaises(ValidationError):
            MoviePosterBatchParam(numbers=[f'SSIS-{i:03d}' for i in range(101)])


if __name__ == '__main__':
    unittest.main()
