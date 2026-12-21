"""文章搜索查询解析、多词组过滤与相关性排序模块。

对齐 shiliu 仓库的多词组搜索与 LIKE 通配符转义习惯，并扩展支持：
- 空白符分隔的多词组 AND 全匹配；
- 引号短语匹配（如 `"东京 热"`）；
- 排除词过滤（如 `-无码` 或 `-"东京 热"`）；
- 番号归一化匹配（如 `ssis001` 命中 `SSIS-001`）；
- 跨字段匹配（title / match_number / section / category / website）；
- 关键词命中完整度相关性排序（兼顾分页稳定）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Tuple

from sqlalchemy import and_, case, func, literal, not_, or_

from app.models.article import Article
from app.utils.movie_number import extract_primary_movie_number

MAX_SEARCH_TERMS = 20

# 匹配可选负号 + 双引号/单引号短语 或 普通空白分隔词
_TOKEN_PATTERN = re.compile(r'(-?)"([^"]*)"|(-?)\'([^\']*)\'|(\S+)')


@dataclass(frozen=True)
class ParsedSearchQuery:
    """解析后的搜索查询结构。"""

    include_terms: Tuple[str, ...] = field(default_factory=tuple)
    exclude_terms: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_empty(self) -> bool:
        return not self.include_terms and not self.exclude_terms


def escape_like(value: str) -> str:
    """转义 SQL LIKE/ILIKE 中的通配符，防止用户输入触发意外通配。"""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def normalize_search_movie_number(token: str) -> str | None:
    """将无连字符番号（如 ssis001）归一化为匹配模式（如 SSIS-001）。"""
    text = (token or "").strip()
    if not text:
        return None
    extracted = extract_primary_movie_number(text)
    if extracted:
        return extracted.upper()
    compact = re.fullmatch(r"([A-Za-z]{2,6})(\d{2,5})", text)
    if compact:
        return f"{compact.group(1).upper()}-{compact.group(2)}"
    return None


def parse_search_query(keyword: str | None) -> ParsedSearchQuery:
    """将搜索字符串解析为包含词与排除词列表（保留顺序并去重）。"""
    raw = str(keyword or "").strip()
    if not raw:
        return ParsedSearchQuery()

    includes: list[str] = []
    excludes: list[str] = []
    seen_inc: set[str] = set()
    seen_exc: set[str] = set()

    for match in _TOKEN_PATTERN.finditer(raw):
        dq_neg, dq_val, sq_neg, sq_val, bare = match.groups()
        if dq_val is not None:
            is_exclude = bool(dq_neg)
            term = dq_val.strip()
        elif sq_val is not None:
            is_exclude = bool(sq_neg)
            term = sq_val.strip()
        else:
            bare_text = (bare or "").strip()
            if bare_text.startswith("-") and len(bare_text) > 1:
                is_exclude = True
                term = bare_text[1:].strip()
            elif bare_text == "-":
                # 忽略孤立的排除符号
                continue
            else:
                is_exclude = False
                term = bare_text

        if not term:
            continue

        norm_key = term.casefold()
        if is_exclude:
            if norm_key not in seen_exc:
                seen_exc.add(norm_key)
                excludes.append(term)
        else:
            if norm_key not in seen_inc:
                seen_inc.add(norm_key)
                includes.append(term)

        if len(includes) + len(excludes) >= MAX_SEARCH_TERMS:
            break

    return ParsedSearchQuery(
        include_terms=tuple(includes),
        exclude_terms=tuple(excludes),
    )


def _term_match_expr(term: str):
    """构造单个词组在关键字段上的匹配表达式。"""
    escaped = escape_like(term)
    pattern = f"%{escaped}%"
    clauses = [
        func.coalesce(Article.title, "").ilike(pattern, escape="\\"),
        func.coalesce(Article.match_number, "").ilike(pattern, escape="\\"),
        func.coalesce(Article.section, "").ilike(pattern, escape="\\"),
        func.coalesce(Article.category, "").ilike(pattern, escape="\\"),
        func.coalesce(Article.website, "").ilike(pattern, escape="\\"),
    ]
    movie_number = normalize_search_movie_number(term)
    if movie_number and movie_number.casefold() != term.casefold():
        escaped_num = escape_like(movie_number)
        clauses.append(
            func.coalesce(Article.match_number, "").ilike(f"%{escaped_num}%", escape="\\")
        )
    return or_(*clauses)


def apply_keyword_filters(q, keyword: str | None):
    """按解析后的包含词（AND）与排除词（NOT）过滤文章查询。"""
    parsed = parse_search_query(keyword)
    if parsed.is_empty:
        return q

    conditions = [_term_match_expr(term) for term in parsed.include_terms]
    conditions.extend(not_(_term_match_expr(term)) for term in parsed.exclude_terms)
    return q.filter(and_(*conditions))


def build_relevance_order(keyword: str | None):
    """生成相关性排序表达式；空查询返回 None 以保持默认排序与大表性能。"""
    parsed = parse_search_query(keyword)
    if not parsed.include_terms:
        return None

    score_expr = literal(0)
    for term in parsed.include_terms:
        escaped = escape_like(term)
        pattern = f"%{escaped}%"
        movie_number = normalize_search_movie_number(term)

        if movie_number:
            escaped_num = escape_like(movie_number)
            score_expr = score_expr + case(
                (func.coalesce(Article.match_number, "").ilike(f"%{escaped_num}%", escape="\\"), 10),
                else_=0,
            )
        else:
            score_expr = score_expr + case(
                (func.coalesce(Article.match_number, "").ilike(pattern, escape="\\"), 8),
                else_=0,
            )

        score_expr = score_expr + case(
            (func.coalesce(Article.title, "").ilike(pattern, escape="\\"), 4),
            else_=0,
        )
        score_expr = score_expr + case(
            (func.coalesce(Article.section, "").ilike(pattern, escape="\\"), 1),
            else_=0,
        )
        score_expr = score_expr + case(
            (func.coalesce(Article.category, "").ilike(pattern, escape="\\"), 1),
            else_=0,
        )
        score_expr = score_expr + case(
            (func.coalesce(Article.website, "").ilike(pattern, escape="\\"), 1),
            else_=0,
        )

    return score_expr.desc()
