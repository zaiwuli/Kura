import copy
import json
import re

from apscheduler.events import EVENT_JOB_ERROR
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from app.core.config import config_manager
from app.core.database import session_scope
from app.models.task import Task
from app.modules.crawler.javdb import javdb
from app.modules.crawler.library import DEFAULT_MOSTWANTED_FALLBACK_URL, library
from app.scheduler.actor_mapping_scheduler import sync_actor_mapping
from app.scheduler.avdb_sync_scheduler import sync_avdb_library
from app.scheduler.cleanup_scheduler import cleanup_small_files
from app.scheduler.download_scheduler import download_by_route
from app.scheduler.javdb_subscribe_scheduler import sync_javdb_by_subscribe
from app.scheduler.movie_scheduler import sync_missing_cast_avatars, sync_movies
from app.scheduler.p115_extract_scheduler import p115_cloud_scan, p115_retention_cleanup
from app.scheduler.rank_scheduler import DEFAULT_LIBRARY_MAX_PAGE, DEFAULT_RANK_TARGETS, sync_ranks
from app.scheduler.report_scheduler import push_subscription_report
from app.scheduler.sht_sheduler import sht_section_list, sync_sht_by_max_page
from app.scheduler.subscribe_scheduler import (
    execute_cast_subscribe,
    execute_rank_subscribe,
    execute_subscribe,
)
from app.utils import logger

scheduler = AsyncIOScheduler()

INTERVAL_EXPR_RE = re.compile(r"^interval:(\d+)h$", re.IGNORECASE)

# 已合并或退役的旧定时任务函数名（启动/读取时自动收敛清理）
LEGACY_RANK_FUNCS = frozenset({
    "sync_javdb_top_movie",
    "sync_library_top_movie",
    "sync_library_top_cast",
})
DEPRECATED_TASK_FUNCS = frozenset({
    "p115_extract_poll",
    "execute_general_subscribe",
    "sync_avbase_daily",
    "sync_avbase_recent",
    "sync_x1080_by_max_page",
})


def redact_sensitive_fields(value):
    sensitive_parts = ("token", "password", "secret", "cookie", "key", "authorization")
    if isinstance(value, dict):
        return {
            key: "****" if any(part in str(key).lower() for part in sensitive_parts)
            else redact_sensitive_fields(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact_sensitive_fields(item) for item in value]
    return value


def job_error_listener(event):
    if event.exception:
        logger.error(f"任务 {event.job_id} 执行异常: {event.exception}")


scheduler.add_listener(job_error_listener, EVENT_JOB_ERROR)

MOVIE_RANK_NAME_OPTIONS = [
    {"label": "图书馆-最想要", "value": f"library-{library.MOSTWANTED}"},
    {"label": "JavDB-有码日榜", "value": f"javdb-0-{javdb.DAILY}"},
    {"label": "JavDB-有码周榜", "value": f"javdb-0-{javdb.WEEKLY}"},
    {"label": "JavDB-有码月榜", "value": f"javdb-0-{javdb.MONTHLY}"},
    {"label": "JavDB-无码日榜", "value": f"javdb-1-{javdb.DAILY}"},
    {"label": "JavDB-无码周榜", "value": f"javdb-1-{javdb.WEEKLY}"},
    {"label": "JavDB-无码月榜", "value": f"javdb-1-{javdb.MONTHLY}"},
    {"label": "JavDB-FC2日榜", "value": f"javdb-3-{javdb.DAILY}"},
    {"label": "JavDB-FC2周榜", "value": f"javdb-3-{javdb.WEEKLY}"},
    {"label": "JavDB-FC2月榜", "value": f"javdb-3-{javdb.MONTHLY}"},
]

UNIFIED_RANK_TARGET_OPTIONS = [
    {"label": "JavDB 有码日榜", "value": f"javdb-0-{javdb.DAILY}"},
    {"label": "JavDB 有码周榜", "value": f"javdb-0-{javdb.WEEKLY}"},
    {"label": "JavDB 有码月榜", "value": f"javdb-0-{javdb.MONTHLY}"},
    {"label": "图书馆 最想要榜", "value": f"library-{library.MOSTWANTED}"},
    {"label": "图书馆 高评分榜", "value": f"library-{library.BESTRATED}"},
    {"label": "图书馆 演员榜（女修榜）", "value": "cast-popular"},
    {"label": "JavDB 无码日榜", "value": f"javdb-1-{javdb.DAILY}"},
    {"label": "JavDB 无码周榜", "value": f"javdb-1-{javdb.WEEKLY}"},
    {"label": "JavDB 无码月榜", "value": f"javdb-1-{javdb.MONTHLY}"},
    {"label": "JavDB FC2日榜", "value": f"javdb-3-{javdb.DAILY}"},
    {"label": "JavDB FC2周榜", "value": f"javdb-3-{javdb.WEEKLY}"},
    {"label": "JavDB FC2月榜", "value": f"javdb-3-{javdb.MONTHLY}"},
]

FUNC_MAP = [
    # ── 数据与榜单 ──
    {
        "func_name": "sync_avdb_library",
        "func_label": "AVdb 本地库同步",
        "category": "data",
        "description": "驱动内网 AVdb Sidecar 拉取上游（含每日/失败 OTA）并增量入库",
        "default_enable": True,
        "default_hours": 4,
        "default_args": {
            "websites": ["sehuatang", "ltxjav", "ltx"],
            "trigger_remote_update": True,
            "force_full": False,
            "lookback_hours": 48,
        },
        "func": sync_avdb_library,
        "func_args_rule": [
            {
                "label": "同步站点（留空沿用系统设置）",
                "key": "websites",
                "require": False,
                "type": "multi-select",
                "options": [
                    {"label": "色花堂", "value": "sehuatang"},
                    {"label": "LTXJAV", "value": "ltxjav"},
                    {"label": "LTX", "value": "ltx"},
                ],
            },
            {
                "label": "先驱动 AVdb 拉取上游（默认开启）",
                "key": "trigger_remote_update",
                "require": False,
                "type": "boolean",
            },
            {
                "label": "强制全量同步（忽略增量水位）",
                "key": "force_full",
                "require": False,
                "type": "boolean",
            },
            {
                "label": "增量回看窗口（小时，默认 48）",
                "key": "lookback_hours",
                "require": False,
                "type": "number",
            },
        ],
    },
    {
        "func_name": "sync_ranks",
        "func_label": "榜单同步",
        "category": "data",
        "description": "统一同步 JavDB 影片榜、图书馆影片榜与图书馆演员榜（抓取失败时使用 API 兜底）",
        "default_enable": True,
        "default_hours": 12,
        "default_args": {
            "rank_targets": list(DEFAULT_RANK_TARGETS),
            "javdb_web_host": "",
            "library_mostwanted_fallback_url": DEFAULT_MOSTWANTED_FALLBACK_URL,
            "library_max_page": 5,
        },
        "func": sync_ranks,
        "func_args_rule": [
            {
                "label": "同步榜单列表",
                "key": "rank_targets",
                "require": False,
                "type": "multi-select",
                "options": UNIFIED_RANK_TARGET_OPTIONS,
            },
            {
                "label": "图书馆榜单最大页码",
                "key": "library_max_page",
                "require": False,
                "type": "number",
            },
            {
                "label": "JavDB 网页地址（留空默认 https://javdb.com）",
                "key": "javdb_web_host",
                "require": False,
                "type": "string",
                "placeholder": "https://javdb.com",
            },
            {
                "label": "图书馆最想要榜兜底地址（留空使用默认）",
                "key": "library_mostwanted_fallback_url",
                "require": False,
                "type": "string",
                "placeholder": DEFAULT_MOSTWANTED_FALLBACK_URL,
            },
        ],
    },
    {
        "func_name": "sync_actor_mapping",
        "func_label": "演员映射表同步",
        "category": "data",
        "description": "同步演员简/繁/日文名与别名映射关系",
        "default_enable": True,
        "default_hours": 24,
        "default_args": {"force_refresh": False, "github_token": "", "source_url": ""},
        "func": sync_actor_mapping,
        "func_args_rule": [
            {"label": "强制刷新（忽略水位）", "key": "force_refresh", "require": False, "type": "boolean"},
            {"label": "GitHub Token（可选）", "key": "github_token", "require": False, "type": "string"},
            {"label": "自定义 actor-mapping.xml 地址（可选）", "key": "source_url", "require": False, "type": "string"},
        ],
    },
    {
        "func_name": "sync_movies",
        "func_label": "完善影片元数据",
        "category": "data",
        "description": "补全本地影片缺失的标题、发行日、封面与演员信息",
        "default_enable": True,
        "default_hours": 12,
        "default_args": {},
        "func": sync_movies,
        "func_args_rule": [],
    },
    {
        "func_name": "sync_missing_cast_avatars",
        "func_label": "补全缺失演员头像",
        "category": "data",
        "description": "按 AvBase → Gfriends 顺序补全缺失的演员头像",
        "default_enable": True,
        "default_hours": 24,
        "default_args": {"limit": 100, "cooldown_days": 7},
        "func": sync_missing_cast_avatars,
        "func_args_rule": [
            {"label": "单次处理上限(默认100)", "key": "limit", "require": False, "type": "number"},
            {"label": "未命中冷却天数(默认7)", "key": "cooldown_days", "require": False, "type": "number"},
        ],
    },
    # ── 订阅执行 ──
    {
        "func_name": "execute_subscribe",
        "func_label": "订阅下载执行",
        "category": "subscribe",
        "description": "为已订阅影片匹配资源库磁链/电驴并推送至下载器",
        "default_enable": True,
        "default_hours": 2,
        "default_args": {},
        "func": execute_subscribe,
        "func_args_rule": [],
    },
    {
        "func_name": "execute_cast_subscribe",
        "func_label": "演员订阅同步",
        "category": "subscribe",
        "description": "拉取已订阅演员的新作品并自动加入影片订阅",
        "default_enable": True,
        "default_hours": 12,
        "default_args": {},
        "func": execute_cast_subscribe,
        "func_args_rule": [],
    },
    {
        "func_name": "execute_rank_subscribe",
        "func_label": "榜单订阅同步",
        "category": "subscribe",
        "description": "按所选榜单自动将前 N 部影片加入订阅队列",
        "default_enable": False,
        "default_hours": 12,
        "default_args": {"rank_name_list": [f"javdb-0-{javdb.DAILY}"], "limit": 20},
        "func": execute_rank_subscribe,
        "func_args_rule": [
            {
                "label": "榜单列表",
                "key": "rank_name_list",
                "require": True,
                "type": "multi-select",
                "options": MOVIE_RANK_NAME_OPTIONS,
            },
            {"label": "订阅数量", "key": "limit", "require": False, "type": "number"},
        ],
    },
    {
        "func_name": "download_by_route",
        "func_label": "规则自动入库",
        "category": "subscribe",
        "description": "按已配置的秩序规则自动推送资源库内最新资源",
        "default_enable": False,
        "default_hours": 6,
        "default_args": {"offset_days": 1, "rule_id_list": []},
        "func": download_by_route,
        "func_args_rule": [
            {"label": "发布日期偏移量", "key": "offset_days", "require": True, "type": "number"},
            {"label": "规则ID列表", "key": "rule_id_list", "require": True, "type": "multi-select"},
        ],
    },
    # ── 补充与维护 ──
    {
        "func_name": "sync_sht_by_max_page",
        "func_label": "色花堂爬虫补全",
        "category": "maintenance",
        "description": "按指定板块抓取色花堂，用于补充 AVdb 未覆盖的板块",
        "default_enable": False,
        "default_hours": 12,
        "default_args": {"start_page": 1, "max_page": 5, "section_id_list": []},
        "func": sync_sht_by_max_page,
        "func_args_rule": [
            {"label": "起始页码(默认1)", "key": "start_page", "require": False, "type": "number"},
            {"label": "最大页码(默认100)", "key": "max_page", "require": False, "type": "number"},
            {
                "label": "板块列表",
                "key": "section_id_list",
                "require": False,
                "type": "multi-select",
                "options": sht_section_list,
            },
        ],
    },
    {
        "func_name": "sync_javdb_by_subscribe",
        "func_label": "JavDB 订阅补抓",
        "category": "maintenance",
        "description": "针对已订阅但库内尚无磁链的番号定向去 JavDB 补抓",
        "default_enable": False,
        "default_hours": 12,
        "default_args": {"limit": 100, "sleep_sec": 3},
        "func": sync_javdb_by_subscribe,
        "func_args_rule": [
            {"label": "单次处理上限(默认100)", "key": "limit", "require": False, "type": "number"},
            {"label": "基础间隔秒数(默认3)", "key": "sleep_sec", "require": False, "type": "number"},
        ],
    },
    {
        "func_name": "p115_cloud_scan",
        "func_label": "115 云解压目录扫描",
        "category": "maintenance",
        "description": "定时递归补漏扫描 115 目录中的压缩包",
        "default_enable": False,
        "default_hours": 6,
        "default_args": {"scan_path": "", "max_depth": 3},
        "func": p115_cloud_scan,
        "func_args_rule": [
            {
                "label": "115 扫描目录路径，例如 /最近接收/Kura；留空使用云解压策略默认扫描目录",
                "key": "scan_path",
                "require": False,
                "type": "string",
            },
            {
                "label": "最大递归深度（0=仅当前目录，默认 3，范围 0–5）",
                "key": "max_depth",
                "require": False,
                "type": "number",
            },
        ],
    },
    {
        "func_name": "p115_retention_cleanup",
        "func_label": "115 解压留存清理",
        "category": "maintenance",
        "description": "清理已到期的 115 云解压源包延迟删除队列",
        "default_enable": False,
        "default_hours": 24,
        "default_args": {},
        "func": p115_retention_cleanup,
        "func_args_rule": [],
    },
    {
        "func_name": "cleanup_small_files",
        "func_label": "清理目录小文件",
        "category": "maintenance",
        "description": "按大小与时间条件清理指定目录下的临时/小文件",
        "default_enable": False,
        "default_hours": 24,
        "default_args": {"target_dir": "", "max_size_kb": 1024, "dry_run": True},
        "func": cleanup_small_files,
        "func_args_rule": [
            {"label": "目标目录", "key": "target_dir", "require": True, "type": "directory", "description": "要扫描和清理的小文件目录"},
            {"label": "最大文件大小(KB)", "key": "max_size_kb", "require": True, "type": "number", "description": "小于等于该大小的文件会进入候选集"},
            {"label": "递归子目录", "key": "recursive", "require": False, "type": "boolean", "description": "开启后会继续扫描子目录"},
            {"label": "最小文件年龄(小时)", "key": "min_age_hours", "require": False, "type": "number", "description": "只处理多少小时前创建或修改的文件"},
            {"label": "最大文件年龄(小时)", "key": "max_age_hours", "require": False, "type": "number", "description": "仅处理最近 N 小时内的文件"},
            {"label": "仅包含后缀", "key": "include_exts", "require": False, "type": "string", "description": "多个后缀用逗号分隔，例如 .tmp,.log"},
            {"label": "排除后缀", "key": "exclude_exts", "require": False, "type": "string", "description": "多个后缀用逗号分隔"},
            {"label": "排除目录关键字", "key": "exclude_dir_keywords", "require": False, "type": "string", "description": "目录路径包含这些关键字时跳过"},
            {"label": "文件名包含", "key": "filename_contains", "require": False, "type": "string", "description": "只处理文件名中包含这些关键字的文件"},
            {"label": "单次处理上限", "key": "limit", "require": False, "type": "number", "description": "每次最多处理多少个候选文件，0 表示不限制"},
            {"label": "仅预演不删除", "key": "dry_run", "require": False, "type": "boolean", "description": "开启后只统计匹配结果，不会真的删除文件"},
            {"label": "删除空目录", "key": "delete_empty_dirs", "require": False, "type": "boolean", "description": "删除完文件后尝试清理空目录"},
            {"label": "剩余空间阈值(MB)", "key": "min_free_space_mb", "require": False, "type": "number", "description": "仅当磁盘剩余空间低于该值时才执行清理"},
            {"label": "每目录保留最新文件数", "key": "keep_latest_count", "require": False, "type": "number", "description": "每个目录至少保留最近 N 个候选文件"},
            {"label": "最大扫描深度", "key": "max_depth", "require": False, "type": "number", "description": "0 表示仅当前目录，1 表示包含一层子目录"},
        ],
    },
    {
        "func_name": "push_subscription_report",
        "func_label": "订阅报表推送",
        "category": "maintenance",
        "description": "定期汇总订阅完成与下载情况并推送通知",
        "default_enable": False,
        "default_hours": 24,
        "default_args": {"report_period": "daily"},
        "func": push_subscription_report,
        "func_args_rule": [
            {
                "label": "报表周期",
                "key": "report_period",
                "require": True,
                "type": "select",
                "options": [
                    {"label": "日报", "value": "daily"},
                    {"label": "周报", "value": "weekly"},
                    {"label": "月报", "value": "monthly"},
                ],
            }
        ],
    },
]

PRESET_ORDER = {item["func_name"]: idx for idx, item in enumerate(FUNC_MAP)}


def find_func(func_name):
    for func in FUNC_MAP:
        if func["func_name"] == func_name:
            return func
    return None


def parse_interval_hours(expr: str | None) -> int | None:
    """将 `interval:<N>h` 或常见小时级 cron 转为小时数。"""
    text = str(expr or "").strip()
    if not text:
        return None
    m = INTERVAL_EXPR_RE.match(text)
    if m:
        return max(1, int(m.group(1)))
    parts = text.split()
    if len(parts) == 5:
        _min, hour, dom, mon, dow = parts
        if dom == "*" and mon == "*" and dow == "*":
            if hour == "*":
                return 1
            if hour.startswith("*/") and hour[2:].isdigit():
                return max(1, int(hour[2:]))
            if hour.isdigit():
                return 24
    return None


def build_trigger(expr: str):
    """兼容 `interval:<N>h`（按小时轮询）与历史 5 段 Cron 表达式。"""
    text = str(expr or "").strip()
    m = INTERVAL_EXPR_RE.match(text)
    if m:
        hours = max(1, int(m.group(1)))
        return IntervalTrigger(hours=hours)
    return CronTrigger.from_crontab(expr=text)


def ensure_preset_tasks(session=None) -> bool:
    """幂等补齐全部预设任务，并平滑收敛旧榜单/已退役任务；绝不覆盖用户已改过的配置。"""
    changed = False

    def _run(db):
        nonlocal changed
        rows = db.query(Task).order_by(Task.id.asc()).all()
        by_func: dict[str, list[Task]] = {}
        for row in rows:
            by_func.setdefault(row.task_func, []).append(row)

        # 1. 移除已退役的旧任务（如 p115_extract_poll / execute_general_subscribe / avbase 上新）
        for deprecated_fn in DEPRECATED_TASK_FUNCS:
            for old_row in by_func.pop(deprecated_fn, []):
                logger.info(f"自动清理已退役定时任务 | task_id={old_row.id}, func={deprecated_fn}")
                db.delete(old_row)
                changed = True

        # 2. 将旧的 3 个榜单任务收敛为统一的 sync_ranks
        legacy_rank_rows: list[Task] = []
        for legacy_fn in LEGACY_RANK_FUNCS:
            legacy_rank_rows.extend(by_func.pop(legacy_fn, []))

        if legacy_rank_rows:
            if "sync_ranks" not in by_func:
                any_enabled = any(bool(r.enable) for r in legacy_rank_rows)
                sys_cfg = config_manager.get()
                javdb_host = str(getattr(sys_cfg, "JAVDB_WEB_HOST", "") or "").strip()
                fallback_url = getattr(sys_cfg, "LIBRARY_MOSTWANTED_FALLBACK_URL", None)
                args_payload = {
                    "rank_targets": list(DEFAULT_RANK_TARGETS),
                    "javdb_web_host": javdb_host,
                    "library_mostwanted_fallback_url": (
                        DEFAULT_MOSTWANTED_FALLBACK_URL if fallback_url is None else str(fallback_url).strip()
                    ),
                    "library_max_page": DEFAULT_LIBRARY_MAX_PAGE,
                }
                new_rank_task = Task(
                    task_name="榜单同步",
                    task_func="sync_ranks",
                    task_args=json.dumps(args_payload, ensure_ascii=False),
                    task_cron="interval:12h",
                    enable=any_enabled,
                    push_enable=False,
                    push_title_template="",
                    push_message_template="",
                )
                db.add(new_rank_task)
                by_func["sync_ranks"] = [new_rank_task]
                logger.info(f"已将 {len(legacy_rank_rows)} 个旧榜单任务合并迁移为统一「榜单同步」")
            for old_row in legacy_rank_rows:
                db.delete(old_row)
            changed = True

        # 3. 将历史 5 段 Cron 中每小时/小于 1 小时的过于频繁任务平滑迁移为 interval:8h
        #    （不覆盖用户主动通过下拉/弹窗保存的 interval:Nh 配置）
        for fn, task_rows in by_func.items():
            for row in task_rows:
                raw_cron = str(row.task_cron or "").strip()
                if not raw_cron or INTERVAL_EXPR_RE.match(raw_cron):
                    continue
                if parse_interval_hours(raw_cron) == 1:
                    logger.info(
                        f"已将历史高频 Cron 任务默认周期调整为 8 小时 | func={fn}, old_cron={raw_cron}"
                    )
                    row.task_cron = "interval:8h"
                    changed = True

        # 4. 补齐缺失的预设任务（已存在的任务保持用户设置不变）
        sys_cfg = config_manager.get()
        for spec in FUNC_MAP:
            fn = spec["func_name"]
            if fn in by_func:
                continue
            default_args = copy.deepcopy(spec.get("default_args") or {})
            if fn == "sync_ranks":
                javdb_host = str(getattr(sys_cfg, "JAVDB_WEB_HOST", "") or "").strip()
                fallback_url = getattr(sys_cfg, "LIBRARY_MOSTWANTED_FALLBACK_URL", None)
                if javdb_host:
                    default_args["javdb_web_host"] = javdb_host
                if fallback_url is not None:
                    default_args["library_mostwanted_fallback_url"] = str(fallback_url).strip()
            preset = Task(
                task_name=spec["func_label"],
                task_func=fn,
                task_args=json.dumps(default_args, ensure_ascii=False),
                task_cron=f"interval:{int(spec.get('default_hours') or 12)}h",
                enable=bool(spec.get("default_enable", False)),
                push_enable=False,
                push_title_template="",
                push_message_template="",
            )
            db.add(preset)
            changed = True

        if changed:
            db.flush()

    if session is not None:
        _run(session)
        return changed

    with session_scope() as db:
        _run(db)
    return changed


def list_task():
    with session_scope() as session:
        tasks = session.query(Task).filter(Task.enable == True).all()
    return tasks


def _load_task_kwargs(task: Task) -> dict | None:
    if not task.task_args:
        return {}
    try:
        kwargs = json.loads(task.task_args)
    except json.JSONDecodeError as exc:
        logger.exception(
            f"定时任务装载跳过，参数不是合法 JSON | task_id={task.id}, func_name={task.task_func}, error={exc}"
        )
        return None
    if not isinstance(kwargs, dict):
        logger.error(f"定时任务装载跳过，参数不是 JSON 对象 | task_id={task.id}, func_name={task.task_func}")
        return None
    return kwargs


def push_job():
    tasks = list_task()
    logger.info(f"开始装载定时任务 | count={len(tasks)}")
    for task in tasks:
        try:
            kwargs = _load_task_kwargs(task)
            if kwargs is None:
                continue
            task_args = copy.deepcopy(kwargs)
            kwargs["_task_context"] = {
                "task_id": task.id,
                "task_name": task.task_name,
                "task_func": task.task_func,
                "task_cron": task.task_cron,
                "task_args": task_args,
                "push_enable": bool(task.push_enable),
                "push_title_template": task.push_title_template,
                "push_message_template": task.push_message_template,
            }
            func = find_func(task.task_func)
            if func:
                trigger = build_trigger(task.task_cron)
                scheduler.add_job(
                    func["func"],
                    kwargs=kwargs,
                    trigger=trigger,
                    max_instances=1,
                    coalesce=True,
                    misfire_grace_time=600,
                )
                logger.info(
                    f"定时任务装载成功 | func_name={task.task_func}, schedule={task.task_cron}, kwargs={redact_sensitive_fields(kwargs)}"
                )
            else:
                logger.warning(f"定时任务装载跳过，未找到函数映射 | task_id={task.id}, func_name={task.task_func}")
        except Exception:
            logger.exception(f"定时任务装载失败，已跳过当前任务 | task_id={task.id}, func_name={task.task_func}")


def start_scheduler():
    logger.info("开始启动调度器")
    try:
        ensure_preset_tasks()
    except Exception:
        logger.exception("初始化预设定时任务失败")
    push_job()
    scheduler.start()
    logger.info("调度器启动完成")


def restart_scheduler():
    logger.info("开始重载调度器任务")
    scheduler.remove_all_jobs()
    push_job()
    logger.info("调度器任务重载完成")
