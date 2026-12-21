"""藏经阁多词组搜索与相关性排序单元测试。"""

import datetime
import unittest

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.api.services.article_search import (
    apply_keyword_filters,
    build_relevance_order,
    escape_like,
    normalize_search_movie_number,
    parse_search_query,
)
from app.models.article import Article


class TestArticleSearch(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        with self.engine.begin() as conn:
            conn.execute(
                text(
                    """
                    CREATE TABLE article (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        tid INTEGER,
                        title TEXT,
                        match_number TEXT,
                        website TEXT,
                        section TEXT,
                        category TEXT,
                        publish_date DATE,
                        create_time DATETIME,
                        update_time DATETIME,
                        detail_url TEXT,
                        size INTEGER,
                        preview_images TEXT,
                        magnet TEXT,
                        edk TEXT,
                        in_stock BOOLEAN
                    )
                    """
                )
            )
            conn.execute(
                text(
                    """
                    INSERT INTO article (tid, title, match_number, website, section, category, publish_date, create_time)
                    VALUES
                        (1, 'SSIS-001 东京 热 经典收藏', 'SSIS-001', 'sht', '高清中文字幕', '有码', '2026-01-10', '2026-01-10 12:00:00'),
                        (2, 'SSIS-002 东京 浪漫物语 无码', 'SSIS-002', 'sht', '无码破解', '无码', '2026-01-11', '2026-01-11 12:00:00'),
                        (3, 'ABP-123 100%_测试 标题', 'ABP-123', 'x1080x', '国产原创', '合集', '2026-01-12', '2026-01-12 12:00:00')
                    """
                )
            )
        self.Session = sessionmaker(bind=self.engine)
        self.db = self.Session()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_parse_search_query_basic_and_edges(self):
        parsed = parse_search_query('  东京   "东京 热"  -无码  -   东京  ')
        self.assertEqual(parsed.include_terms, ("东京", "东京 热"))
        self.assertEqual(parsed.exclude_terms, ("无码",))
        self.assertTrue(parse_search_query("   ").is_empty)
        self.assertTrue(parse_search_query("-").is_empty)

    def test_escape_like_wildcards(self):
        self.assertEqual(escape_like(r"100%_a\b"), r"100\%\_a\\b")

    def test_normalize_movie_number(self):
        self.assertEqual(normalize_search_movie_number("ssis001"), "SSIS-001")
        self.assertEqual(normalize_search_movie_number("SSIS-001"), "SSIS-001")
        self.assertIsNone(normalize_search_movie_number("东京"))

    def test_multi_term_and_filter(self):
        q = apply_keyword_filters(self.db.query(Article), "东京 经典")
        rows = q.all()
        self.assertEqual([r.tid for r in rows], [1])

    def test_quoted_phrase_and_exclude(self):
        q = apply_keyword_filters(self.db.query(Article), '"东京 热"')
        self.assertEqual([r.tid for r in q.all()], [1])

        q_exc = apply_keyword_filters(self.db.query(Article), "东京 -无码")
        self.assertEqual([r.tid for r in q_exc.all()], [1])

    def test_movie_number_normalization_and_cross_field_match(self):
        q_num = apply_keyword_filters(self.db.query(Article), "ssis001")
        self.assertEqual([r.tid for r in q_num.all()], [1])

        q_field = apply_keyword_filters(self.db.query(Article), "x1080x 合集")
        self.assertEqual([r.tid for r in q_field.all()], [3])

    def test_like_wildcard_is_literal(self):
        q = apply_keyword_filters(self.db.query(Article), "100%_测试")
        self.assertEqual([r.tid for r in q.all()], [3])

    def test_relevance_order_puts_number_hit_first(self):
        self.assertIsNone(build_relevance_order(""))
        order_expr = build_relevance_order("ssis001")
        self.assertIsNotNone(order_expr)
        q = apply_keyword_filters(self.db.query(Article), "ssis001")
        rows = q.order_by(order_expr, Article.publish_date.desc(), Article.id.desc()).all()
        self.assertEqual([r.tid for r in rows], [1])


if __name__ == "__main__":
    unittest.main()
