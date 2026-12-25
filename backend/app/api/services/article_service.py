import datetime
import io
import json
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from typing import Dict, List
from urllib.parse import parse_qs, quote, unquote
from sqlalchemy import func, exists, or_, select
from sqlalchemy.orm import Session
from starlette.responses import StreamingResponse

from app.api.services.article_search import (
    apply_keyword_filters,
    build_relevance_order,
    normalize_search_movie_number,
)
from app.api.services.subscribe_service import build_article_push_fields
from app.core.database import session_scope, engine
from app.enums import DownloadClientEnum, SubscribeStatus
from app.models import Config, DownloadLog, Rule, Filter, Movie, Subscribe
from app.models.article import Article
from app.utils.db_lock import acquire_subscribe_write_lock
from app.modules.downloadclient.download_watch import register_watch, is_auto_extract_enabled, is_save_path_auto_extract, parse_auto_extract
from app.modules.downloadclient.manager import downloadManager
from app.modules.notification.manager import pushManager
from app.schemas.article import ArticleQuery
from app.api.services import rule_service
from app.api.services.article_match_service import has_chinese, has_uc, matches_article_filter, has_uhd
from app.schemas.response import success, error
import pandas as pd
import re

from app.utils.movie_number import extract_movie_numbers, extract_primary_movie_number
from app.utils import logger

ARRAY_FIELDS = {"magnet", "edk", "preview_images"}
ARTICLE_SUBSCRIBE_COMPLETED_MESSAGE = '已命中资源并创建下载任务'
IMG_PROXY_PREFIX = '/api/v1/img-proxy/?url='
INVALID_TELEGRAM_PROXY_PREFIX = '/api/v1/img-proxy/telegram/'


def _wrap_img_proxy_url(raw_url: str | None) -> str | None:
    """将有效公网图片地址统一规范化并封装为本地图片代理地址，过滤失效路径。"""
    text = str(raw_url or '').strip()
    if not text or text.startswith(INVALID_TELEGRAM_PROXY_PREFIX):
        return None
    if text.startswith(IMG_PROXY_PREFIX):
        return text
    if text.startswith('//'):
        text = f'https:{text}'
    if text.startswith(('http://', 'https://')):
        return f'{IMG_PROXY_PREFIX}{quote(text, safe="")}'
    return None


def _build_article_img_list(preview_images) -> list[str]:
    """清洗文章预览图列表并去重保序，全部公网外链统一走图片代理。"""
    if not preview_images:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for raw in preview_images:
        wrapped = _wrap_img_proxy_url(raw)
        if wrapped and wrapped not in seen:
            seen.add(wrapped)
            result.append(wrapped)
    return result


def _fetch_fallback_covers(db: Session, match_numbers: list[str]) -> dict[str, str]:
    """按番号批量查询 Movie 封面及同番号其他 Article 有效图片，避免 N+1 查询。"""
    if not match_numbers:
        return {}
    fallback_map: dict[str, str] = {}

    # 1. 优先从 Movie 表批量读取 poster / banner
    movie_rows = (
        db.query(Movie.number, Movie.poster, Movie.banner)
        .filter(Movie.number.in_(match_numbers))
        .all()
    )
    for number, poster, banner in movie_rows:
        if not number or number in fallback_map:
            continue
        cover = _wrap_img_proxy_url(poster) or _wrap_img_proxy_url(banner)
        if cover:
            fallback_map[number] = cover

    # 2. 对仍缺图的番号，批量从同番号 Article 中查找一张有效公网图
    remaining = [n for n in match_numbers if n not in fallback_map]
    if remaining:
        article_rows = (
            db.query(Article.match_number, Article.preview_images)
            .filter(
                Article.match_number.in_(remaining),
                Article.preview_images.isnot(None),
            )
            .order_by(Article.id.desc())
            .all()
        )
        for number, preview_images in article_rows:
            if not number or number in fallback_map or not preview_images:
                continue
            for raw in preview_images:
                cover = _wrap_img_proxy_url(raw)
                if cover:
                    fallback_map[number] = cover
                    break

    # 3. 对仍缺图的番号，只读查询 AVdb 共享卷 r18_video 封面兜底
    still_missing = [n for n in match_numbers if n not in fallback_map]
    if still_missing:
        from app.scheduler.avdb_sync_scheduler import query_avdb_r18_videos

        r18_hits = query_avdb_r18_videos(still_missing)
        for number in still_missing:
            hit = r18_hits.get(str(number).strip().upper())
            if not hit:
                continue
            cover = _wrap_img_proxy_url(hit.get('poster') or hit.get('banner'))
            if cover:
                fallback_map[number] = cover

    return fallback_map


def _extract_article_movie_numbers(title: str | None) -> list[str]:
    return extract_movie_numbers((title or '').strip())


def _extract_article_match_number(title: str | None) -> str | None:
    return extract_primary_movie_number(title)


def _hydrate_article_match_number_row(row: dict) -> dict:
    row['match_number'] = _extract_article_match_number(row.get('title'))
    return row


def _update_subscribe_state_after_article_download(article: Article) -> None:
    article_numbers = _extract_article_movie_numbers(article.title)
    if not article_numbers:
        return

    with session_scope() as db:
        acquire_subscribe_write_lock(db)
        rows = (
            db.query(Subscribe, Movie, Filter)
            .join(Movie, Movie.id == Subscribe.movie_id)
            .outerjoin(Filter, Filter.id == Subscribe.filter_id)
            .filter(
                Subscribe.status == SubscribeStatus.ACTIVE.value,
                Movie.number.in_(article_numbers),
            )
            .order_by(Subscribe.id.asc())
            .all()
        )

        completed_push_payloads: list[tuple[int, int]] = []
        for subscribe, movie, filter_obj in rows:
            if matches_article_filter(article, filter_obj):
                subscribe.status = SubscribeStatus.COMPLETED.value
                subscribe.pre_download_enabled = False
                completed_push_payloads.append((subscribe.id, movie.id))
                continue

            if subscribe.pre_download_enabled:
                subscribe.pre_download_enabled = False

    if not rows or not completed_push_payloads:
        return

    from app.api.services.subscribe_service import _push_subscribe_completed

    with session_scope() as db:
        article_in_db = db.get(Article, article.id)
        for subscribe_id, movie_id in completed_push_payloads:
            subscribe = db.get(Subscribe, subscribe_id)
            movie = db.get(Movie, movie_id)
            if not subscribe or not movie:
                continue
            _push_subscribe_completed(
                subscribe,
                movie,
                article=article_in_db,
                completion_source='download',
                db=db,
            )


def _normalize_search_movie_number(token: str) -> str | None:
    """将无连字符番号（如 ssis001）归一化为匹配模式（如 SSIS-001）。"""
    return normalize_search_movie_number(token)


def _apply_keyword_filters(q, keyword: str | None):
    """支持多词组 AND、引号短语、排除词与番号归一化匹配。"""
    return apply_keyword_filters(q, keyword)


def _build_article_library_lookup(rows, timeout_seconds: float = 3.0) -> tuple[dict[int, list[str]], dict[str, bool]]:
    article_numbers_map: dict[int, list[str]] = {}
    movie_numbers: set[str] = set()

    for article, _ in rows:
        if not article:
            continue
        numbers = _extract_article_movie_numbers(article.title)
        article_numbers_map[article.id] = numbers
        movie_numbers.update(numbers)

    in_library_map: dict[str, bool] = {}
    if not movie_numbers:
        return article_numbers_map, in_library_map

    max_workers = min(8, len(movie_numbers))
    executor = ThreadPoolExecutor(max_workers=max_workers)
    try:
        future_to_number = {
            executor.submit(lambda _number: False, number): number
            for number in movie_numbers
        }
        try:
            for future in as_completed(future_to_number, timeout=timeout_seconds):
                number = future_to_number[future]
                try:
                    in_library_map[number] = bool(future.result(timeout=0.5))
                except Exception:
                    in_library_map[number] = False
        except FuturesTimeoutError:
            logger.warning(f"媒体库在库状态查询超时（>{timeout_seconds}s），已降级返回部分结果")
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    return article_numbers_map, in_library_map


def _parse_pg_text_array(value: str) -> list[str | None]:
    text = value.strip()
    if text == '{}':
        return []
    if not (text.startswith('{') and text.endswith('}')):
        raise ValueError('invalid postgres array text')

    items: list[str | None] = []
    token: list[str] = []
    in_quotes = False
    escaped = False

    for ch in text[1:-1]:
        if escaped:
            token.append(ch)
            escaped = False
            continue

        if in_quotes:
            if ch == '\\':
                escaped = True
            elif ch == '"':
                in_quotes = False
            else:
                token.append(ch)
            continue

        if ch == ',':
            raw = ''.join(token).strip()
            items.append(None if raw == 'NULL' else raw)
            token = []
            continue

        if ch == '"':
            in_quotes = True
            continue

        token.append(ch)

    if escaped or in_quotes:
        raise ValueError('unterminated postgres array text')

    raw = ''.join(token).strip()
    items.append(None if raw == 'NULL' else raw)
    return items


def _normalize_array_field(value):
    if value is None:
        return None
    if isinstance(value, list):
        return value
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith('[') and text.endswith(']'):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, list):
                return parsed
        if text.startswith('{') and text.endswith('}'):
            return _parse_pg_text_array(text)
        return [text]
    return value


def _normalize_import_row(row: dict) -> dict:
    normalized = dict(row)
    for field in ARRAY_FIELDS:
        if field in normalized:
            normalized[field] = _normalize_array_field(normalized[field])
    return _hydrate_article_match_number_row(normalized)


def get_article_list(db: Session, query: ArticleQuery) -> Dict:
    in_stock_expr = exists().where(
        DownloadLog.article_id == Article.id
    )
    q = db.query(Article, in_stock_expr.label("in_stock"))
    if query.website:
        q = q.filter(Article.website == query.website)
    if query.keyword:
        q = _apply_keyword_filters(q, query.keyword)
    if query.section:
        q = q.filter(Article.section == query.section)
    if query.category:
        q = q.filter(Article.category == query.category)
    if query.date_range and query.date_range.get('from') and query.date_range.get('to'):
        q = q.filter(Article.publish_date.between(query.date_range.get('from'), query.date_range.get('to')))
    total = q.count()
    page = query.page
    offset = (page - 1) * query.page_size
    order_clauses = []
    relevance_order = build_relevance_order(query.keyword)
    if relevance_order is not None:
        order_clauses.append(relevance_order)
    order_clauses.extend([Article.publish_date.desc(), Article.create_time.desc(), Article.id.desc()])
    rows = (
        q.order_by(*order_clauses)
        .offset(offset)
        .limit(query.page_size)
        .all()
    )
    article_numbers_map, in_library_map = _build_article_library_lookup(rows)
    items = []
    missing_cover_numbers: list[str] = []
    seen_missing: set[str] = set()
    for article, in_stock in rows:
        setattr(article, "in_stock", in_stock)
        article_numbers = article_numbers_map.get(article.id, [])
        setattr(article, "in_library", any(in_library_map.get(number, False) for number in article_numbers))
        img_list = _build_article_img_list(article.preview_images)
        setattr(article, "img_list", img_list)
        if not img_list:
            number = str(getattr(article, "match_number", "") or "").strip()
            if number and number not in seen_missing:
                seen_missing.add(number)
                missing_cover_numbers.append(number)
        items.append(article)

    if missing_cover_numbers:
        fallback_covers = _fetch_fallback_covers(db, missing_cover_numbers)
        for article in items:
            if not getattr(article, "img_list", None):
                number = str(getattr(article, "match_number", "") or "").strip()
                cover = fallback_covers.get(number)
                if cover:
                    setattr(article, "img_list", [cover])
    has_more = len(items) == query.page_size
    return success({
        "page": page,
        "pageSize": query.page_size,
        "total": total,
        "items": items,
        "hasMore": has_more
    })


def get_torrents(keyword, db: Session) -> Dict:
    articles = _apply_keyword_filters(db.query(Article), keyword).all()
    torrents = []
    for article in articles:
        magnet_list = article.magnet or []
        edk_list = article.edk or []
        download_url = magnet_list[0] if magnet_list else (edk_list[0] if edk_list else '')

        torrent = {
            'id': article.tid,
            'site': article.website,
            'size_mb': article.size or 0,
            'seeders': 66,
            'title': article.title,
            'download_url': download_url,
            'free': True,
            'chinese': has_chinese(f"{article.title}{article.section}"),
            'uc': has_uc(f"{article.title}{article.section}"),
            'uhd': has_uhd(f"{article.title}{article.section}")
        }
        torrents.append(torrent)
    return success(torrents)


def get_category(db: Session):
    item_count = func.count(Article.id).label("item_count")
    result = (
        db.query(Article.website, Article.section, Article.category, item_count)
        .filter(Article.website.isnot(None), Article.website != '', Article.section.isnot(None), Article.section != '')
        .group_by(Article.website, Article.section, Article.category)
        .order_by(item_count.desc())
        .all()
    )

    websites = {}
    for website, section, category, count in result:
        website_key = website or ''
        if website_key not in websites:
            websites[website_key] = {
                "name": website_key,
                "count": 0,
                "sections": {},
            }

        website_item = websites[website_key]
        section_map = website_item["sections"]
        if section not in section_map:
            section_map[section] = {
                "name": section,
                "count": 0,
                "categories": [],
            }

        section_item = section_map[section]
        if category:
            section_item["categories"].append({
                "name": category,
                "count": count,
            })

        section_item["count"] += count
        website_item["count"] += count

    items = []
    for website_name, website_item in sorted(websites.items(), key=lambda item: (-item[1]["count"], item[0])):
        sections = []
        for section_name, section_item in sorted(
                website_item["sections"].items(), key=lambda item: (-item[1]["count"], item[0])
        ):
            section_item["categories"] = sorted(
                section_item["categories"], key=lambda item: (-item["count"], item["name"])
            )
            sections.append(section_item)
        items.append({
            "name": website_name,
            "count": website_item["count"],
            "sections": sections,
        })

    return success(items)


def calc_score(rule, website, section, category, title):
    score = 0

    if rule_service.rule_matches_option(rule.website, website):
        website_values = rule_service.normalize_rule_values(rule.website)
        score += 10 if rule_service.ALL_VALUE not in website_values else 1
    else:
        return 0

    if rule_service.rule_matches_option(rule.section, section):
        section_values = rule_service.normalize_rule_values(rule.section)
        score += 10 if rule_service.ALL_VALUE not in section_values else 1
    else:
        return 0

    if rule_service.rule_matches_option(rule.category, category):
        category_values = rule_service.normalize_rule_values(rule.category)
        score += 5 if rule_service.ALL_VALUE not in category_values else 1
    else:
        return 0

    rule_regex = rule.regex

    if rule_regex:
        try:
            if re.search(rule_regex, title):
                score += 20
            else:
                return 0
        except re.error as e:
            # 脏数据兜底：跳过该 rule，避免一条坏 regex 把整批订阅搞挂
            from app.utils import logger
            logger.warning(
                f"Rule 正则无效，已跳过该规则 | rule_id={getattr(rule, 'id', '?')}, regex={rule_regex!r}, err={e}"
            )
            return 0
    else:
        score += 1
    return score


def match_best_rules(rules, website, section, category, title):
    best_score = 0
    best_rules = []

    for rule in rules:
        score = calc_score(rule, website, section, category, title)
        if score == 0:
            continue

        if score > best_score:
            best_score = score
            best_rules = [rule]
        elif score == best_score:
            best_rules.append(rule)

    return best_rules


def convert_save_path(article: Article, original_save_path):
    current_date = datetime.date.today()
    save_path = original_save_path.format(section=article.section,
                                          category=article.category or '未分类',
                                          publish_date=article.publish_date,
                                          current_date=current_date
                                          )
    return save_path


def download_magnet(article: Article, downloader, save_path, auto_extract: bool | None = None):
    save_path = convert_save_path(article, save_path)
    auto_extract = bool(auto_extract) or is_save_path_auto_extract(save_path, downloader)
    success_count = 0
    errors = []
    succeeded_links = []
    if article.magnet:
        for magnet in article.magnet:
            is_success, err = downloadManager.download(f'Downloader.{downloader}', magnet, save_path)
            if is_success:
                success_count += 1
                succeeded_links.append(magnet)
            elif err:
                errors.append(err)
    if article.edk and f'Downloader.{downloader}' == DownloadClientEnum.CLOUDDRIVE.value:
        for edk in article.edk:
            is_success, err = downloadManager.download(f'Downloader.{downloader}', edk, save_path)
            if is_success:
                success_count += 1
                succeeded_links.append(edk)
            elif err:
                errors.append(err)

    title_preview = str(getattr(article, 'title', '') or '')[:60]
    if success_count > 0:
        with session_scope() as db:
            download_log = DownloadLog()
            download_log.article_id = article.id
            download_log.save_path = save_path
            download_log.downloader = downloader
            db.add(download_log)
        for link in succeeded_links:
            register_watch(link, save_path, downloader, article_id=article.id, auto_extract=auto_extract)
        logger.info(
            f'文章下载任务已提交 | article_id={article.id}, title={title_preview}, '
            f'downloader={downloader}, save_path={save_path}, links={success_count}, auto_extract={auto_extract}'
        )
        return True, None
    error_msg = errors[0] if errors else '下载失败'
    logger.warning(
        f'文章下载任务提交失败 | article_id={article.id}, title={title_preview}, '
        f'downloader={downloader}, save_path={save_path}, error={error_msg}'
    )
    return False, error_msg


def _build_manual_download_event(link: str, downloader: str, save_path: str, auto_extract: bool | None) -> dict:
    name = ''
    ed2k = re.match(r'ed2k://\|file\|([^|]+)\|', link, re.I)
    if ed2k:
        name = unquote(ed2k.group(1)).strip()
    elif link.lower().startswith('magnet:'):
        name = parse_qs(link.partition('?')[2]).get('dn', [''])[0].strip()
    name = name or link[:80]
    extract_label = '是' if is_auto_extract_enabled(downloader, manual=True, auto_extract=auto_extract) else '否'
    return {
        'manual_link': link,
        'manual_link_preview': link[:160] + ('…' if len(link) > 160 else ''),
        'manual_link_name': name,
        'download_client': downloader,
        'download_save_path': save_path,
        'auto_extract_enabled': extract_label,
        'message': (
            f'📥 手动链接下载已提交\n名称：{name}\n下载器：{downloader}'
            f'\n保存路径：{save_path}\n自动云解压：{extract_label}'
        ),
    }


def download_link(magnet: str, downloader: str, save_path: str, auto_extract: bool | None = None):
    """Download a manual link using an explicit or inferred downloader and path."""
    magnet = (magnet or '').strip()
    downloader = (downloader or '').strip()
    save_path = (save_path or '').strip()
    if not magnet:
        return error('magnet 链接为空')
    if downloader in ('', 'auto') or save_path in ('', 'auto'):
        with session_scope() as db:
            rules = db.query(Rule).all()
            cd2_row = db.query(Config).filter(Config.key == DownloadClientEnum.CLOUDDRIVE.value).first()
            try:
                cd2 = json.loads(cd2_row.content) if cd2_row and cd2_row.content else {}
            except (ValueError, TypeError):
                cd2 = {}
            if not isinstance(cd2, dict):
                cd2 = {}
        usable = []
        placeholders = re.compile(r'\{(?:section|category|publish_date)\}')
        for rule in rules:
            websites = rule_service.normalize_rule_values(rule.website)
            sections = rule_service.normalize_rule_values(rule.section)
            if rule_service.ALL_VALUE not in websites or rule_service.ALL_VALUE not in sections:
                continue
            if placeholders.search(rule.save_path or ''):
                continue
            if rule.regex:
                try:
                    if re.search(rule.regex, magnet):
                        score = 2
                    else:
                        continue
                except re.error:
                    continue
            else:
                score = 1
            usable.append((score, rule))
        usable.sort(key=lambda item: item[0], reverse=True)
        if usable:
            rule = usable[0][1]
            downloader = downloader if downloader not in ('', 'auto') else rule.downloader
            save_path = save_path if save_path not in ('', 'auto') else rule.save_path.format(current_date=datetime.date.today())
            rule_auto_extract = parse_auto_extract(rule.auto_extract)
        else:
            configured_paths = cd2.get('save_paths')
            if not isinstance(configured_paths, list):
                configured_paths = []
            paths = [
                p for p in configured_paths
                if isinstance(p, dict) and isinstance(p.get('path'), str) and p['path']
                and not placeholders.search(p['path'])
            ]
            if downloader in ('', 'auto'):
                downloader = 'clouddrive'
            if save_path in ('', 'auto') and paths:
                for entry in paths:
                    try:
                        save_path = entry['path'].format(current_date=datetime.date.today())
                        break
                    except (KeyError, ValueError, IndexError):
                        continue
            rule_auto_extract = False
    else:
        rule_auto_extract = False
    if not downloader or downloader == 'auto' or not save_path or save_path == 'auto':
        logger.warning(f'手动链接下载跳过：未找到可用保存目录 | downloader={downloader}, save_path={save_path}')
        return error('未找到可用的默认保存目录，请先在下载器设置中添加保存目录')
    is_success, err = downloadManager.download(f'Downloader.{downloader}', magnet, save_path)
    if not is_success:
        logger.warning(
            f'手动链接下载失败 | downloader={downloader}, save_path={save_path}, error={err or "创建下载任务失败"}'
        )
        return error(err or '创建下载任务失败')
    if auto_extract is None:
        directory_auto_extract = is_save_path_auto_extract(save_path, downloader)
        effective = True if rule_auto_extract or parse_auto_extract(directory_auto_extract) else None
    else:
        effective = parse_auto_extract(auto_extract)
    register_watch(magnet, save_path, downloader, article_id=None, manual=True, auto_extract=effective)
    logger.info(
        f'手动链接下载已提交 | link={magnet[:80]}, downloader={downloader}, '
        f'save_path={save_path}, auto_extract={effective}'
    )
    try:
        pushManager.send_event('manual_download', _build_manual_download_event(magnet, downloader, save_path, effective))
    except Exception:
        logger.exception('手动链接下载通知失败')
    return success(
        data={'save_path': save_path, 'downloader': downloader, 'auto_extract': effective},
        message=f'成功创建下载任务（保存至 {save_path}）',
    )


def convert_message_data(article: Article, downloader: str, save_path: str):
    payload = {
        'download_client': downloader,
        'download_save_path': save_path,
        'image': article.preview_images[0] if article.preview_images else None

    }
    payload.update(build_article_push_fields(article))
    return payload


def _normalize_article_id(article_id) -> int:
    try:
        return int(article_id)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'Invalid article id: {article_id}') from exc


def download_article(article_id: int, update_subscribe_state: bool = True):
    article_id = _normalize_article_id(article_id)
    with session_scope() as db:
        article = db.get(Article, article_id)
        rules = db.query(Rule).all()

    if not article:
        return error('文章不存在')

    if not rules:
        return error('未配置下载规则')

    success_count = 0
    website = article.website
    section = article.section
    category = article.category
    best_rules = match_best_rules(rules, website, section, category, article.title)
    if not best_rules:
        logger.warning(f'规则下载未匹配到合适路径 | article_id={article_id}, website={website}, section={section}')
        return error("未匹配到合适的下载路径")

    last_error = None
    for rule in best_rules:
        is_success, err = download_magnet(article, rule.downloader, rule.save_path, auto_extract=rule.auto_extract)
        if is_success:
            pushManager.send_event('download', convert_message_data(article, rule.downloader, rule.save_path))
            success_count += 1
        else:
            last_error = err

    if success_count > 0:
        if update_subscribe_state:
            _update_subscribe_state_after_article_download(article)
        return success(message="成功创建下载任务")
    return error(last_error or "创建下载任务失败")


def manul_download(article_id, downloader, save_path, update_subscribe_state: bool = True, auto_extract: bool | None = None):
    article_id = _normalize_article_id(article_id)
    with session_scope() as db:
        article = db.get(Article, article_id)
        rules = db.query(Rule).all()

    if not article:
        return error('文章不存在')

    if auto_extract is None:
        matched = match_best_rules(rules, article.website, article.section, article.category, article.title)
        auto_extract = any(bool(rule.auto_extract) for rule in matched)
    is_success, err = download_magnet(article, downloader, save_path, auto_extract=auto_extract)
    if is_success:
        pushManager.send_event('download', convert_message_data(article, downloader, save_path))
        if update_subscribe_state:
            _update_subscribe_state_after_article_download(article)
        return success(message="成功创建下载任务")
    return error(err or "创建下载任务失败")


def _batch_download_worker(article_id_list):
    results = []
    success_count = 0
    fail_count = 0

    for raw_article_id in article_id_list:
        try:
            article_id = _normalize_article_id(raw_article_id)
            resp = download_article(article_id)
            item_success = isinstance(resp, dict) and resp.get('code') == 0
            if item_success:
                success_count += 1
            else:
                fail_count += 1
            results.append({
                'article_id': article_id,
                'success': item_success,
                'message': resp.get('message') if isinstance(resp, dict) else None,
            })
        except Exception as exc:
            fail_count += 1
            logger.exception(f'批量下载失败 | article_id={raw_article_id}')
            results.append({
                'article_id': raw_article_id,
                'success': False,
                'message': str(exc),
            })

    logger.info(
        f'批量下载处理完成 | total={len(results)}, success_count={success_count}, fail_count={fail_count}'
    )
    return {
        'total': len(results),
        'success_count': success_count,
        'fail_count': fail_count,
        'items': results,
    }


def batch_download(article_id_list):
    article_ids = [str(article_id).strip() for article_id in (article_id_list or []) if str(article_id).strip()]
    if not article_ids:
        return error('article_id_list is empty')

    if len(article_ids) == 1:
        article_id = _normalize_article_id(article_ids[0])
        return download_article(article_id)

    threading.Thread(
        target=_batch_download_worker,
        kwargs={'article_id_list': article_ids},
        name='article-batch-download',
        daemon=True,
    ).start()
    return success({
        'total': len(article_ids),
    }, message='批量下载任务已提交，正在后台处理')


def _batch_manul_download_worker(article_id_list, downloader, save_path):
    results = []
    success_count = 0
    fail_count = 0

    for raw_article_id in article_id_list:
        try:
            article_id = _normalize_article_id(raw_article_id)
            resp = manul_download(article_id, downloader, save_path)
            item_success = isinstance(resp, dict) and resp.get('code') == 0
            if item_success:
                success_count += 1
            else:
                fail_count += 1
            results.append({
                'article_id': article_id,
                'success': item_success,
                'message': resp.get('message') if isinstance(resp, dict) else None,
            })
        except Exception as exc:
            fail_count += 1
            logger.exception(f'批量手动下载失败 | article_id={raw_article_id}')
            results.append({
                'article_id': raw_article_id,
                'success': False,
                'message': str(exc),
            })

    logger.info(
        f'批量手动下载处理完成 | total={len(results)}, success_count={success_count}, fail_count={fail_count}, downloader={downloader}'
    )
    return {
        'total': len(results),
        'success_count': success_count,
        'fail_count': fail_count,
        'items': results,
    }


def batch_manul_download(article_id_list, downloader, save_path):
    article_ids = [str(article_id).strip() for article_id in (article_id_list or []) if str(article_id).strip()]
    if not article_ids:
        return error('article_id_list is empty')

    if len(article_ids) == 1:
        article_id = _normalize_article_id(article_ids[0])
        return manul_download(article_id, downloader, save_path)

    threading.Thread(
        target=_batch_manul_download_worker,
        kwargs={
            'article_id_list': article_ids,
            'downloader': downloader,
            'save_path': save_path,
        },
        name='article-batch-manual-download',
        daemon=True,
    ).start()
    return success({
        'total': len(article_ids),
        'downloader': downloader,
        'save_path': save_path,
    }, message='批量手动下载任务已提交，正在后台处理')


CHUNK_SIZE = 5000


async def import_excel(file, db: Session):
    contents = await file.read()
    filename = file.filename.lower()
    try:
        if filename.endswith(".xlsx"):
            df = pd.read_excel(io.BytesIO(contents), engine="openpyxl")
        elif filename.endswith(".xls"):
            df = pd.read_excel(io.BytesIO(contents), engine="xlrd")
        elif filename.endswith(".csv"):
            df = pd.read_csv(io.BytesIO(contents))
        else:
            logger.info("不支持的文件格式")
            return error("不支持的文件格式")
    except Exception as e:
        logger.exception("")
        return error(f"解析文件失败: {e}")

    df = df.astype(object).where(pd.notnull(df), None)

    cols = ["publish_date", "size", "category"]
    for col in cols:
        if col in df.columns:
            df[col] = df[col].where(pd.notna(df[col]), None)

    rows = df.to_dict(orient="records")
    del df

    total_inserted = 0
    total_skipped = 0

    for i in range(0, len(rows), CHUNK_SIZE):
        chunk = rows[i: i + CHUNK_SIZE]

        valid_chunk = [
            row for row in chunk
            if row.get("tid") is not None and row.get("website") is not None
        ]
        total_skipped += len(chunk) - len(valid_chunk)

        if not valid_chunk:
            continue

        pairs = list({(int(row["tid"]), str(row["website"])) for row in valid_chunk})

        try:
            tid_list = list({p[0] for p in pairs})
            result = db.execute(
                select(Article.tid, Article.website).where(
                    Article.tid.in_(tid_list)
                )
            )
            existing = {(row[0], row[1]) for row in result}
        except Exception as e:
            db.rollback()
            logger.exception("")
            return error(f"查询失败: {e}")

        new_rows = [
            row for row in valid_chunk
            if (int(row["tid"]), str(row["website"])) not in existing
        ]
        total_skipped += len(valid_chunk) - len(new_rows)
        logger.info(f"已完成同步 {i + len(chunk)}/{len(rows)}")
        if not new_rows:
            continue

        objects = [
            Article(**{key: value for key, value in _normalize_import_row(row).items() if key != "id"})
            for row in new_rows
        ]
        db.bulk_save_objects(objects)
        total_inserted += len(objects)

    logger.info(f"插入: {total_inserted} 条，跳过: {total_skipped} 条")
    return success({
        "inserted": total_inserted,
        "skipped": total_skipped,
    })


def generate_csv():
    buffer = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024, mode="w+b")
    conn = None
    cursor = None
    try:
        conn = engine.raw_connection()
        cursor = conn.cursor()
        cursor.copy_expert(
            "COPY article TO STDOUT WITH CSV HEADER",
            buffer
        )
        buffer.seek(0)
        while True:
            chunk = buffer.read(8192)
            if not chunk:
                break
            yield chunk
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
        buffer.close()


def export_article():
    return StreamingResponse(
        generate_csv(),
        media_type="text/csv",
        headers={
            "Content-Disposition": "attachment; filename=article.csv"
        }
    )
