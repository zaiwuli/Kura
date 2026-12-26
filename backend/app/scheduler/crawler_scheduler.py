import random
import time

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.core.config import config_manager
from app.core.database import session_scope
from app.models import Article
from app.utils.movie_number import extract_primary_movie_number
from app.utils import logger, safe_post


def _extract_article_match_number(title: str | None) -> str | None:
    return extract_primary_movie_number(title)


def sync_article_common(
        site_name: str,
        section_id: str,
        section_map: dict,
        get_tid_list_func,
        get_detail_func,
        start_page=1,
        max_page=100,
        use_stop_threshold=True
):
    section_id = str(section_id)
    max_page = int(max_page)
    start_page = int(start_page)
    section = section_map[section_id]

    fail_id_list = []
    page = start_page
    success_count = 0
    stop_tid = 0
    if use_stop_threshold:
        with session_scope() as session:
            stop_tid = (
                    session.query(func.max(Article.tid))
                    .filter(Article.section == section)
                    .filter(Article.website == site_name)
                    .scalar() or 0
            )
        logger.info(f"[{site_name}][{section}] 数据库最大TID: {stop_tid}")

    while page <= max_page:
        time.sleep(1)
        logger.info(f"[{site_name}][{section}] 抓取第 {page} 页")

        tid_list = []
        articles = []

        # 页面级重试
        for retry in range(3):
            try:
                tid_list = get_tid_list_func(section_id, page)
                if tid_list:
                    logger.info(
                        f"[{site_name}][{section}] 抓取到TID列表: {tid_list}"
                    )
                    break
            except Exception:
                logger.exception(
                    f"[{site_name}][{section}] 第{page}页抓取异常 | retry={retry + 1}"
                )
            time.sleep(5)

        if not tid_list:
            logger.warning(
                f"[{site_name}][{section}] 连续3次抓取第{page}页失败，退出"
            )
            break

        min_tid = min(tid_list)
        logger.info(f"[{site_name}][{section}] 当前页最小TID: {min_tid}")

        # 查询已存在
        with session_scope() as session:
            existing_article_tids = set(
                session.execute(
                    select(Article.tid)
                    .filter(Article.tid.in_(tid_list))
                    .filter(Article.website == site_name)
                ).scalars().all()
            )
        un_existing_ids = list(set(tid_list) - existing_article_tids)
        logger.info(f"[{site_name}][{section}] 尚未抓取的TID列表: {un_existing_ids}")

        for tid in tid_list:
            if tid in existing_article_tids:
                continue

            try:
                data = get_detail_func(tid)
                if not data:
                    fail_id_list.append(tid)
                    continue

                data.update({
                    "tid": tid,
                    "section": section,
                    "website": site_name,
                    "match_number": _extract_article_match_number(data.get('title')),
                })

                articles.append(Article(**data))
                success_count += 1
                time.sleep(1)

            except Exception:
                logger.exception(
                    f"[{site_name}][{section}] TID:{tid} 抓取异常 | page={page}"
                )
                fail_id_list.append(tid)
        if articles:
            try:
                save_articles(articles)
            except Exception:
                logger.exception(
                    f"[{site_name}][{section}] 第{page}页批量入库异常"
                )

        # 终止条件
        if use_stop_threshold and min_tid <= stop_tid:
            logger.info(
                f"[{site_name}][{section}] 到达历史最大TID，任务结束"
            )
            break

        page += 1

    retry_fail_id_list = retry_fail(site_name, section_id, section_map, get_detail_func, fail_id_list)
    return success_count, page, retry_fail_id_list


def retry_fail(
        site_name: str,
        section_id: str,
        section_map: dict,
        get_detail_func,
        fail_id_list: list,
):
    fail_id_list = list(set(fail_id_list))
    if not fail_id_list:
        return []

    section_id = str(section_id)
    section = section_map[section_id]

    logger.info(
        f"[{site_name}][{section}] 开始补抓失败ID，共 {len(fail_id_list)} 条"
    )

    articles = []
    remain_fail_ids = []

    for tid in fail_id_list:
        try:
            data = get_detail_func(tid)
            if not data:
                remain_fail_ids.append(tid)
                continue

            data.update({
                "tid": tid,
                "section": section,
                "website": site_name,
                "match_number": _extract_article_match_number(data.get('title')),
            })

            articles.append(Article(**data))
            time.sleep(random.uniform(2, 3))

        except Exception:
            logger.exception(
                f"[{site_name}][{section}] TID {tid} 二次抓取仍失败"
            )
            remain_fail_ids.append(tid)

    # 批量入库
    if articles:
        try:
            save_articles(articles)
        except Exception:
            logger.exception(
                f"[{site_name}][{section}] 补抓批量入库异常"
            )
    logger.info(
        f"[{site_name}][{section}] 最终失败列表: {remain_fail_ids}"
    )

    return remain_fail_ids


def save_articles(articles):
    with session_scope() as session:
        stmt = insert(Article).values([
            {"tid": a.tid,
             "title": a.title,
             "website": a.website,
             "match_number": a.match_number,
             "publish_date": a.publish_date,
             "magnet":a.magnet,
             "edk":a.edk,
             "preview_images":a.preview_images,
             "detail_url":a.detail_url,
             "size":a.size,
             "section":a.section,
             "category":a.category
             }
            for a in articles
        ])

        stmt = stmt.on_conflict_do_nothing(
            index_elements=["tid", "website"]
        )

        session.execute(stmt)


def create_session(session):
    trawl_solver_url = config_manager.get().TRAWL_URL
    if trawl_solver_url:
        trawl_url = trawl_solver_url.rstrip('/')
        trawl_url = trawl_url if trawl_url.endswith("/v1") else f"{trawl_url}/v1"
        payload = {
            "cmd": "sessions.create",
            "session": session,
            "proxy": {"url": config_manager.get().PROXY}
        }
        safe_post(trawl_url,
                  headers={"Content-Type": "application/json"},
                  json=payload)


def destroy_session(session):
    trawl_solver_url = config_manager.get().TRAWL_URL
    if trawl_solver_url:
        trawl_url = trawl_solver_url.rstrip('/')
        trawl_url = trawl_url if trawl_url.endswith("/v1") else f"{trawl_url}/v1"
        payload = {
            "cmd": "sessions.destroy",
            "session": session
        }
        safe_post(trawl_url,
                  headers={"Content-Type": "application/json"},
                  json=payload)
