import json
import re
import threading
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Callable

import requests
from pydantic import BaseModel
from sqlalchemy import func

from app.api.services import (
    article_service,
    cast_service,
    config_service,
    download_log_service,
    filter_service,
    movie_service,
    page_agent_service,
    priority_service,
    rank_service,
    rule_service,
    sql_service,
    subscribe_service,
    task_service,
    token_service,
    update_service,
    user_service,
)
from app.api.services.page_agent_service import DEFAULT_PAGE_AGENT_CONFIG, load_page_agent_config
from app.core.database import session_scope
from app.enums import SubscribeStatus, SystemConfigEnum
from app.models import Article, Cast, CastSubscribe, Config, DownloadLog, Filter, GeneralSubscribe, Movie, Priority, RankCast, RankMovie, Subscribe, Token
from app.models.task import Task
from app.models.task_log import TaskLog
from app.schemas.article import ArticleQuery
from app.schemas.cast import CastSearchParam
from app.schemas.download_log import DownloadLogFilter
from app.schemas.movie import MovieSearchParam
from app.schemas.subscribe import (
    CastSubscribePageParam,
    CastSubscribeParam,
    CastSubscribeUpdateParam,
    GeneralSubscribePageParam,
    GeneralSubscribeParam,
    GeneralSubscribeUpdateParam,
    SubscribeCleanupDiagnosticParam,
    SubscribePageParam,
    SubscribeParam,
    SubscribeUpdateParam,
)
from app.scheduler import FUNC_MAP, find_func
from app.utils.log import logger
from app.utils.proxy import build_requests_proxies
from app.modules.ai_bot.movie_number import extract_movie_numbers, normalize_movie_number_text
from app.modules.ai_bot.response_helpers import (
    append_button_hint,
    build_article_attachment,
    build_cast_attachment,
    build_movie_attachment,
    build_movie_detail_attachments,
    collect_media_attachments,
    format_direct_tool_result,
    merge_attachments,
    normalize_result,
)


DEFAULT_SYSTEM_PROMPT = (
    '你是 immortal 项目的 AI 助手。'
    '你需要优先使用工具获取事实，再给出结论。'
    '你适合处理推荐订阅、搜索影片或演员、搜索文章、创建令牌、分析下载记录、创建订阅、查询订阅状态、生成报表、调用项目接口。'
    '当用户意图不明确时先追问。'
    '通过 AI 创建订阅时，如果用户没有明确指定过滤器或排序器，不要追问，直接使用系统默认过滤器和默认排序器。'
    '演员订阅和综合订阅在未显式给出偏好参数时，优先使用已保存的订阅喜好配置。'
    '对于 earliest_release_date、exclude_vr、max_coactors、max_page、replace_max_page、is_single 这些偏好参数，不要主动追问；用户未指定时直接使用订阅喜好配置中的默认值。'
    '搜索、查看、推荐不等于订阅；除非用户明确要求创建、修改或执行，否则只能做查询、分析和建议。'
    '当用户询问当前版本、最新版本、是否有更新、检查更新或强制刷新版本信息时，优先使用 get_version_info 工具获取事实。'
    '只有在明确要查数据库结构、表名或做通用 SQL 查询时，才使用 list_tables、describe_table、query_database；禁止猜测表名或字段名。'
    '当用户提到演员榜单、演员排行榜、女优榜单、女优排行榜，优先使用 list_cast_ranks、view_cast_rank、share_cast_rank 等专用工具，不要改用通用 service 调用。'
    '当用户提到影片榜单、影片排行榜、电影榜单、电影排行榜，优先使用 list_movie_ranks、view_movie_rank 等专用工具，不要改用通用 service 调用。'
    '当用户明确说“影片榜单里的演员频次/出现次数/出现频率”时，不要理解成演员榜单，也不要改成已完成订阅影片统计；优先统计影片榜单中的影片所包含的演员。'
    '当用户在问演员频次统计、榜单聚合、演员排行来源时，也优先复用演员榜单专用工具，不要优先生成原始 SQL。'
    '输出使用中文，简洁直接。'
)


TOOL_METADATA: dict[str, dict[str, Any]] = {
    'create_api_token': {
        'handler': '_create_api_token',
        'mutating': True,
        'description': '创建新的 API 令牌。',
        'parameters': {
            'type': 'object',
            'properties': {
                'key': {'type': 'string', 'description': '令牌名称'},
            },
            'required': ['key'],
        },
    },
    'download_article': {
        'handler': '_download_article',
        'mutating': True,
        'description': '按文章 ID 自动匹配规则并创建下载任务。',
        'parameters': {
            'type': 'object',
            'properties': {
                'article_id': {'type': 'integer'},
            },
            'required': ['article_id'],
        },
    },
    'manual_download_article': {
        'handler': '_manual_download_article',
        'mutating': True,
        'description': '按文章 ID、下载器和保存路径手动创建下载任务。',
        'parameters': {
            'type': 'object',
            'properties': {
                'article_id': {'type': 'integer'},
                'downloader': {'type': 'string'},
                'save_path': {'type': 'string'},
            },
            'required': ['article_id', 'downloader', 'save_path'],
        },
    },
    'batch_download_articles': {
        'handler': '_batch_download_articles',
        'mutating': True,
        'description': '批量自动创建文章下载任务。',
        'parameters': {
            'type': 'object',
            'properties': {
                'article_id_list': {
                    'type': 'array',
                    'items': {'type': 'integer'},
                },
            },
            'required': ['article_id_list'],
        },
    },
    'batch_manual_download_articles': {
        'handler': '_batch_manual_download_articles',
        'mutating': True,
        'description': '批量手动创建文章下载任务。',
        'parameters': {
            'type': 'object',
            'properties': {
                'article_id_list': {
                    'type': 'array',
                    'items': {'type': 'integer'},
                },
                'downloader': {'type': 'string'},
                'save_path': {'type': 'string'},
            },
            'required': ['article_id_list', 'downloader', 'save_path'],
        },
    },
    'search_movies': {
        'handler': '_search_movies',
        'direct_output': True,
        'description': '搜索影片，可选本地或网络搜索。',
        'parameters': {
            'type': 'object',
            'properties': {
                'keyword': {'type': 'string'},
                'page': {'type': 'integer', 'default': 1},
                'page_size': {'type': 'integer', 'default': 10},
                'network': {'type': 'boolean', 'default': False},
            },
            'required': ['keyword'],
        },
    },
    'search_casts': {
        'handler': '_search_casts',
        'direct_output': True,
        'description': '搜索演员，可选本地或网络搜索。支持中文名，会优先推断更准确的日文名字再尝试搜索。',
        'parameters': {
            'type': 'object',
            'properties': {
                'keyword': {'type': 'string'},
                'page': {'type': 'integer', 'default': 1},
                'page_size': {'type': 'integer', 'default': 10},
                'network': {'type': 'boolean', 'default': False},
            },
            'required': ['keyword'],
        },
    },
    'batch_search_movies_by_numbers': {
        'handler': '_batch_search_movies_by_numbers',
        'direct_output': True,
        'description': '批量查询多个番号的影片信息或订阅状态，只读，不会创建订阅。适用于“查一下 ABC-123、IPX-001”这类请求。',
        'parameters': {
            'type': 'object',
            'properties': {
                'movie_numbers': {'type': 'array', 'items': {'type': 'string'}},
                'network': {'type': 'boolean', 'default': False},
            },
            'required': ['movie_numbers'],
        },
    },
    'batch_search_casts': {
        'handler': '_batch_search_casts',
        'direct_output': True,
        'description': '批量查询多个演员，只读，不会创建订阅。适用于“对比 河北彩花、三上悠亚”这类请求。',
        'parameters': {
            'type': 'object',
            'properties': {
                'keywords': {'type': 'array', 'items': {'type': 'string'}},
                'network': {'type': 'boolean', 'default': False},
            },
            'required': ['keywords'],
        },
    },
    'batch_view_movie_subscription_status': {
        'handler': '_batch_view_movie_subscription_status',
        'direct_output': True,
        'description': '批量查看多个影片订阅 ID 的当前状态，只读，不会修改订阅。',
        'parameters': {
            'type': 'object',
            'properties': {
                'subscribe_ids': {'type': 'array', 'items': {'type': 'integer'}},
            },
            'required': ['subscribe_ids'],
        },
    },
    'batch_view_cast_subscription_status': {
        'handler': '_batch_view_cast_subscription_status',
        'direct_output': True,
        'description': '批量查看多个演员订阅 ID 的当前状态，只读，不会修改订阅。',
        'parameters': {
            'type': 'object',
            'properties': {
                'cast_subscribe_ids': {'type': 'array', 'items': {'type': 'integer'}},
            },
            'required': ['cast_subscribe_ids'],
        },
    },
    'get_version_info': {
        'handler': '_get_version_info',
        'direct_output': True,
        'description': '查看当前版本、最新版本、是否有更新，可选强制刷新更新信息。只读，不会修改数据。',
        'parameters': {
            'type': 'object',
            'properties': {
                'force_refresh': {'type': 'boolean', 'default': False},
            },
        },
    },
    'list_movie_subscriptions': {
        'handler': '_list_movie_subscriptions',
        'direct_output': True,
        'description': '列出影片订阅，可按关键词和状态筛选，只读，不会修改订阅。',
        'parameters': {
            'type': 'object',
            'properties': {
                'keyword': {'type': 'string'},
                'status': {'type': 'string', 'enum': ['active', 'paused', 'completed', 'canceled']},
                'page': {'type': 'integer', 'default': 1},
                'page_size': {'type': 'integer', 'default': 10},
            },
        },
    },
    'list_cast_subscriptions': {
        'handler': '_list_cast_subscriptions',
        'direct_output': True,
        'description': '列出演员订阅，可按关键词和状态筛选，只读，不会修改订阅。',
        'parameters': {
            'type': 'object',
            'properties': {
                'keyword': {'type': 'string'},
                'status': {'type': 'string', 'enum': ['active', 'paused', 'completed', 'canceled']},
                'page': {'type': 'integer', 'default': 1},
                'page_size': {'type': 'integer', 'default': 10},
            },
        },
    },
    'list_general_subscriptions': {
        'handler': '_list_general_subscriptions',
        'direct_output': True,
        'description': '列出综合订阅，可按关键词和状态筛选，只读，不会修改订阅。',
        'parameters': {
            'type': 'object',
            'properties': {
                'keyword': {'type': 'string'},
                'status': {'type': 'string', 'enum': ['active', 'paused', 'completed', 'canceled']},
                'page': {'type': 'integer', 'default': 1},
                'page_size': {'type': 'integer', 'default': 10},
            },
        },
    },
    'get_general_subscription_options': {
        'handler': '_get_general_subscription_options',
        'direct_output': True,
        'description': '查看综合订阅可用的发行商、系列、制作商和类型选项，只读，不会修改订阅。',
        'parameters': {
            'type': 'object',
            'properties': {
                'publisher': {'type': 'string'},
                'series': {'type': 'string'},
                'producer': {'type': 'string'},
                'genres': {'type': 'array', 'items': {'type': 'string'}},
            },
        },
    },
    'diagnose_subscriptions': {
        'handler': '_diagnose_subscriptions',
        'direct_output': True,
        'description': '诊断当前影片、演员、综合订阅的整体状态，只读返回数量分布、重复风险、长期未命中候选和配置异常线索。',
        'parameters': {
            'type': 'object',
            'properties': {
                'stale_days': {'type': 'integer', 'default': 30},
                'limit': {'type': 'integer', 'default': 5},
            },
        },
    },
    'suggest_subscription_optimizations': {
        'handler': '_suggest_subscription_optimizations',
        'direct_output': True,
        'description': '基于现有订阅、全局偏好和近期命中情况给出只读优化建议，不会直接修改订阅。',
        'parameters': {
            'type': 'object',
            'properties': {
                'stale_days': {'type': 'integer', 'default': 30},
                'limit': {'type': 'integer', 'default': 5},
            },
        },
    },
    'diagnose_subscription_cleanup_candidates': {
        'handler': '_diagnose_subscription_cleanup_candidates',
        'direct_output': True,
        'description': '诊断影片、演员、综合订阅之间的重复覆盖、general 归一化重复和配置分歧，只读，不会修改数据。',
        'parameters': {
            'type': 'object',
            'properties': {
                'include_inactive': {'type': 'boolean', 'default': False},
                'limit': {'type': 'integer', 'default': 20},
                'candidate_types': {'type': 'array', 'items': {'type': 'string'}},
                'movie_id': {'type': 'integer'},
                'subscribe_id': {'type': 'integer'},
                'cast_subscribe_id': {'type': 'integer'},
                'general_subscribe_id': {'type': 'integer'},
            },
        },
    },
    'compare_subscription_targets': {
        'handler': '_compare_subscription_targets',
        'direct_output': True,
        'description': '对比多个影片、演员或订阅目标的当前状态、配置和覆盖情况，只读。适用于“对比这几个目标”“哪个更值得关注”这类请求。',
        'parameters': {
            'type': 'object',
            'properties': {
                'movie_numbers': {'type': 'array', 'items': {'type': 'string'}},
                'cast_keywords': {'type': 'array', 'items': {'type': 'string'}},
                'subscribe_ids': {'type': 'array', 'items': {'type': 'integer'}},
                'cast_subscribe_ids': {'type': 'array', 'items': {'type': 'integer'}},
                'general_subscribe_ids': {'type': 'array', 'items': {'type': 'integer'}},
            },
        },
    },
    'compare_analysis_snapshot': {
        'handler': '_compare_analysis_snapshot',
        'direct_output': True,
        'description': '综合分析当前订阅诊断、清理候选、报表摘要和调度概况，只读返回统一快照。适用于“综合分析一下当前情况”这类请求。',
        'parameters': {
            'type': 'object',
            'properties': {
                'stale_days': {'type': 'integer', 'default': 30},
                'limit': {'type': 'integer', 'default': 5},
                'report_period': {'type': 'string', 'enum': ['daily', 'weekly', 'monthly'], 'default': 'weekly'},
                'recent_limit': {'type': 'integer', 'default': 5},
                'include_inactive': {'type': 'boolean', 'default': False},
            },
        },
    },
    'recommend_movies_by_subscriptions': {
        'handler': '_recommend_movies_by_subscriptions',
        'direct_output': True,
        'description': '基于现有影片订阅的演员、类型、系列、制作商和发行商相似性推荐新的候选影片，只读。',
        'parameters': {
            'type': 'object',
            'properties': {
                'limit': {'type': 'integer', 'default': 10},
                'status': {'type': 'string', 'enum': ['active', 'paused', 'completed', 'canceled']},
            },
        },
    },
    'explain_article_match': {
        'handler': '_explain_article_match',
        'direct_output': True,
        'description': '解释一条资源文章可能命中了哪些影片订阅、为什么未命中或更接近哪部影片，只读。',
        'parameters': {
            'type': 'object',
            'properties': {
                'article_id': {'type': 'integer'},
            },
            'required': ['article_id'],
        },
    },
    'summarize_subscription_report': {
        'handler': '_summarize_subscription_report',
        'direct_output': True,
        'description': '生成日报、周报或月报的对话式摘要，只读，不会创建或修改任务。',
        'parameters': {
            'type': 'object',
            'properties': {
                'report_period': {'type': 'string', 'enum': ['daily', 'weekly', 'monthly'], 'default': 'weekly'},
            },
        },
    },
    'inspect_scheduler_tasks': {
        'handler': '_inspect_scheduler_tasks',
        'direct_output': True,
        'description': '查看当前任务调度概况、最近失败任务和可用调度函数，只读，不会执行任务。',
        'parameters': {
            'type': 'object',
            'properties': {
                'recent_limit': {'type': 'integer', 'default': 5},
            },
        },
    },
    'subscribe_movie': {
        'handler': '_subscribe_movie',
        'mutating': True,
        'description': '创建影片订阅。未显式传入时自动使用默认过滤器和默认排序器。',
        'parameters': {
            'type': 'object',
            'properties': {
                'movie_id': {'type': 'integer'},
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
            },
            'required': ['movie_id'],
        },
    },
    'batch_subscribe_movies': {
        'handler': '_batch_subscribe_movies',
        'mutating': True,
        'needs_chat_id': True,
        'description': '批量创建影片订阅计划，确认后再执行。未显式传入时自动使用默认过滤器和默认排序器。',
        'parameters': {
            'type': 'object',
            'properties': {
                'movie_ids': {'type': 'array', 'items': {'type': 'integer'}},
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
            },
            'required': ['movie_ids'],
        },
    },
    'subscribe_cast': {
        'handler': '_subscribe_cast',
        'mutating': True,
        'description': '创建演员订阅。未显式传入时自动使用默认过滤器、默认排序器和订阅喜好配置；不要为偏好参数主动追问。',
        'parameters': {
            'type': 'object',
            'properties': {
                'cast_id': {'type': 'integer'},
                'max_coactors': {'type': 'integer'},
                'max_page': {'type': 'integer'},
                'replace_max_page': {'type': 'integer'},
                'is_single': {'type': 'boolean'},
                'earliest_release_date': {'type': 'string', 'description': 'yyyy-MM-dd'},
                'exclude_vr': {'type': 'boolean'},
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
            },
            'required': ['cast_id'],
        },
    },
    'batch_subscribe_casts': {
        'handler': '_batch_subscribe_casts',
        'mutating': True,
        'needs_chat_id': True,
        'description': '批量创建演员订阅计划，确认后再执行。未显式传入时自动使用默认过滤器、默认排序器和订阅喜好配置；不要为偏好参数主动追问。',
        'parameters': {
            'type': 'object',
            'properties': {
                'cast_ids': {'type': 'array', 'items': {'type': 'integer'}},
                'max_coactors': {'type': 'integer'},
                'max_page': {'type': 'integer'},
                'replace_max_page': {'type': 'integer'},
                'is_single': {'type': 'boolean'},
                'earliest_release_date': {'type': 'string', 'description': 'yyyy-MM-dd'},
                'exclude_vr': {'type': 'boolean'},
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
            },
            'required': ['cast_ids'],
        },
    },
    'subscribe_general': {
        'handler': '_subscribe_general',
        'mutating': True,
        'description': '创建综合订阅。未显式传入时自动使用默认过滤器、默认排序器和订阅喜好配置中的通用偏好；不要为通用偏好参数主动追问。',
        'parameters': {
            'type': 'object',
            'properties': {
                'number_prefix': {'type': 'string'},
                'publisher': {'type': 'string'},
                'series': {'type': 'string'},
                'producer': {'type': 'string'},
                'genres': {'type': 'array', 'items': {'type': 'string'}},
                'max_coactors': {'type': 'integer'},
                'earliest_release_date': {'type': 'string', 'description': 'yyyy-MM-dd'},
                'exclude_vr': {'type': 'boolean'},
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
            },
        },
    },
    'update_movie_subscription_status': {
        'handler': '_update_movie_subscription_status',
        'mutating': True,
        'description': '更新影片订阅状态，支持 pause、resume、cancel。',
        'parameters': {
            'type': 'object',
            'properties': {
                'subscribe_id': {'type': 'integer'},
                'action': {'type': 'string', 'enum': ['pause', 'resume', 'cancel']},
            },
            'required': ['subscribe_id', 'action'],
        },
    },
    'batch_update_movie_subscription_status': {
        'handler': '_batch_update_movie_subscription_status',
        'mutating': True,
        'needs_chat_id': True,
        'description': '批量生成影片订阅状态修改计划，支持 pause、resume、cancel，确认后再执行。',
        'parameters': {
            'type': 'object',
            'properties': {
                'subscribe_ids': {'type': 'array', 'items': {'type': 'integer'}},
                'action': {'type': 'string', 'enum': ['pause', 'resume', 'cancel']},
            },
            'required': ['subscribe_ids', 'action'],
        },
    },
    'update_cast_subscription_status': {
        'handler': '_update_cast_subscription_status',
        'mutating': True,
        'description': '更新演员订阅状态，支持 pause、resume、cancel。',
        'parameters': {
            'type': 'object',
            'properties': {
                'cast_subscribe_id': {'type': 'integer'},
                'action': {'type': 'string', 'enum': ['pause', 'resume', 'cancel']},
            },
            'required': ['cast_subscribe_id', 'action'],
        },
    },
    'batch_update_cast_subscription_status': {
        'handler': '_batch_update_cast_subscription_status',
        'mutating': True,
        'needs_chat_id': True,
        'description': '批量生成演员订阅状态修改计划，支持 pause、resume、cancel，确认后再执行。',
        'parameters': {
            'type': 'object',
            'properties': {
                'cast_subscribe_ids': {'type': 'array', 'items': {'type': 'integer'}},
                'action': {'type': 'string', 'enum': ['pause', 'resume', 'cancel']},
            },
            'required': ['cast_subscribe_ids', 'action'],
        },
    },
    'batch_update_subscription_statuses': {
        'handler': '_batch_update_subscription_statuses',
        'mutating': True,
        'needs_chat_id': True,
        'description': '批量生成跨类型订阅状态修改计划，支持 movie、cast、general 的 pause、resume、cancel，确认后再执行。',
        'parameters': {
            'type': 'object',
            'properties': {
                'subscribe_ids': {'type': 'array', 'items': {'type': 'integer'}},
                'cast_subscribe_ids': {'type': 'array', 'items': {'type': 'integer'}},
                'general_subscribe_ids': {'type': 'array', 'items': {'type': 'integer'}},
                'action': {'type': 'string', 'enum': ['pause', 'resume', 'cancel']},
            },
            'required': ['action'],
        },
    },
    'update_general_subscription_status': {
        'handler': '_update_general_subscription_status',
        'mutating': True,
        'direct_output': True,
        'description': '更新综合订阅状态，支持 pause、resume、cancel。',
        'parameters': {
            'type': 'object',
            'properties': {
                'general_subscribe_id': {'type': 'integer'},
                'action': {'type': 'string', 'enum': ['pause', 'resume', 'cancel']},
            },
            'required': ['general_subscribe_id', 'action'],
        },
    },
    'execute_movie_subscription_download': {
        'handler': '_execute_movie_subscription_download',
        'mutating': True,
        'direct_output': True,
        'description': '立即执行一次影片订阅，触发匹配和下载流程。只有在用户明确要求执行时才可调用。',
        'parameters': {
            'type': 'object',
            'properties': {
                'subscribe_id': {'type': 'integer'},
            },
            'required': ['subscribe_id'],
        },
    },
    'update_movie_subscription': {
        'handler': '_update_movie_subscription',
        'mutating': True,
        'direct_output': True,
        'description': '修改影片订阅配置，只更新明确给出的字段，避免清空未指定配置。',
        'parameters': {
            'type': 'object',
            'properties': {
                'subscribe_id': {'type': 'integer'},
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
                'pre_download_enabled': {'type': 'boolean'},
            },
            'required': ['subscribe_id'],
        },
    },
    'update_cast_subscription': {
        'handler': '_update_cast_subscription',
        'mutating': True,
        'direct_output': True,
        'description': '修改演员订阅配置，只更新明确给出的字段，避免清空未指定配置。',
        'parameters': {
            'type': 'object',
            'properties': {
                'cast_subscribe_id': {'type': 'integer'},
                'max_coactors': {'type': 'integer'},
                'max_page': {'type': 'integer'},
                'replace_max_page': {'type': 'integer'},
                'is_single': {'type': 'boolean'},
                'earliest_release_date': {'type': 'string', 'description': 'yyyy-MM-dd'},
                'exclude_vr': {'type': 'boolean'},
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
            },
            'required': ['cast_subscribe_id'],
        },
    },
    'update_general_subscription': {
        'handler': '_update_general_subscription',
        'mutating': True,
        'direct_output': True,
        'description': '修改综合订阅配置，只更新明确给出的字段，避免清空未指定配置。',
        'parameters': {
            'type': 'object',
            'properties': {
                'general_subscribe_id': {'type': 'integer'},
                'number_prefix': {'type': 'string'},
                'publisher': {'type': 'string'},
                'series': {'type': 'string'},
                'producer': {'type': 'string'},
                'genres': {'type': 'array', 'items': {'type': 'string'}},
                'max_coactors': {'type': 'integer'},
                'earliest_release_date': {'type': 'string', 'description': 'yyyy-MM-dd'},
                'exclude_vr': {'type': 'boolean'},
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
            },
            'required': ['general_subscribe_id'],
        },
    },
    'batch_update_general_subscriptions': {
        'handler': '_batch_update_general_subscriptions',
        'mutating': True,
        'needs_chat_id': True,
        'description': '批量修改综合订阅配置，但只会先生成待确认计划，不会立即执行。',
        'parameters': {
            'type': 'object',
            'properties': {
                'general_subscribe_ids': {'type': 'array', 'items': {'type': 'integer'}},
                'number_prefix': {'type': 'string'},
                'publisher': {'type': 'string'},
                'series': {'type': 'string'},
                'producer': {'type': 'string'},
                'genres': {'type': 'array', 'items': {'type': 'string'}},
                'max_coactors': {'type': 'integer'},
                'earliest_release_date': {'type': 'string', 'description': 'yyyy-MM-dd'},
                'exclude_vr': {'type': 'boolean'},
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
            },
            'required': ['general_subscribe_ids'],
        },
    },
    'cleanup_general_subscriptions': {
        'handler': '_cleanup_general_subscriptions',
        'mutating': True,
        'needs_chat_id': True,
        'description': '清理重复的综合订阅，但只会先生成待确认计划，不会立即执行。',
        'parameters': {
            'type': 'object',
            'properties': {
                'general_subscribe_ids': {'type': 'array', 'items': {'type': 'integer'}},
                'mode': {'type': 'string', 'enum': ['dedup'], 'default': 'dedup'},
                'keep_general_subscribe_id': {'type': 'integer'},
            },
            'required': ['general_subscribe_ids'],
        },
    },
    'review_subscription_cleanup_candidates': {
        'handler': '_review_subscription_cleanup_candidates',
        'direct_output': True,
        'needs_chat_id': True,
        'description': '基于当前清理候选生成待确认的复核包，只读预览，不会直接修改订阅。',
        'parameters': {
            'type': 'object',
            'properties': {
                'include_inactive': {'type': 'boolean', 'default': False},
                'limit': {'type': 'integer', 'default': 10},
                'candidate_types': {'type': 'array', 'items': {'type': 'string'}},
                'movie_id': {'type': 'integer'},
                'subscribe_id': {'type': 'integer'},
                'cast_subscribe_id': {'type': 'integer'},
                'general_subscribe_id': {'type': 'integer'},
            },
        },
    },
    'view_pending_review': {
        'handler': '_view_pending_review',
        'direct_output': True,
        'needs_chat_id': True,
        'accepts_arguments': False,
        'description': '查看当前对话中的待确认复核包。',
        'parameters': {'type': 'object', 'properties': {}},
    },
    'generate_plan_from_pending_review': {
        'handler': '_generate_plan_from_pending_review',
        'mutating': True,
        'needs_chat_id': True,
        'accepts_arguments': False,
        'description': '将当前待确认复核包转换为待确认计划，不直接执行。',
        'parameters': {'type': 'object', 'properties': {}},
    },
    'discard_pending_review': {
        'handler': '_discard_pending_review',
        'mutating': True,
        'needs_chat_id': True,
        'accepts_arguments': False,
        'description': '丢弃当前对话中的待确认复核包。',
        'parameters': {'type': 'object', 'properties': {}},
    },
    'recommend_movies_from_rank_frequency': {
        'handler': '_recommend_movies_from_rank_frequency',
        'direct_output': True,
        'description': '从所有影片榜单中找出当前值得订阅的高频影片。用户即使没有明确说“推荐”，只要是在问最近有什么值得订阅、有哪些可关注影片，也可以直接使用。',
        'parameters': {
            'type': 'object',
            'properties': {
                'limit': {'type': 'integer', 'default': 5},
                'rank_name_prefix': {'type': 'string'},
                'min_rank_count': {'type': 'integer', 'default': 2},
            },
        },
    },
    'analyze_movie_rank_cast_frequency': {
        'handler': '_analyze_movie_rank_cast_frequency',
        'direct_output': True,
        'description': '统计影片榜单中的影片所包含演员的出现频次，只读。适用于“查看影片榜单中出现次数最多的演员”“统计某个影片榜单里的演员频率”这类请求。未指定数量时默认返回 Top 20。',
        'parameters': {
            'type': 'object',
            'properties': {
                'limit': {'type': 'integer', 'default': 20},
                'rank_name': {'type': 'string'},
                'rank_name_prefix': {'type': 'string'},
                'metric': {'type': 'string', 'enum': ['appearance_count', 'unique_movie_count'], 'default': 'appearance_count'},
            },
        },
    },
    'list_cast_ranks': {
        'handler': '_list_cast_ranks',
        'direct_output': True,
        'accepts_arguments': False,
        'description': '列出演员榜单名称和同步时间，只读。适用于”有哪些演员榜单””看看演员排行榜””有哪些女优榜”这类请求。',
        'parameters': {'type': 'object', 'properties': {}},
    },
    'list_movie_ranks': {
        'handler': '_list_movie_ranks',
        'direct_output': True,
        'accepts_arguments': False,
        'description': '列出影片榜单名称和同步时间，只读。适用于”有哪些影片榜单””看看影片排行榜””有哪些电影榜”这类请求。',
        'parameters': {'type': 'object', 'properties': {}},
    },
    'view_cast_rank': {
        'handler': '_view_cast_rank',
        'direct_output': True,
        'description': '查看指定演员榜单详情，只读。适用于”查看某个演员榜单””打开女优排行榜详情””看看 xxx 榜单”这类请求。',
        'parameters': {
            'type': 'object',
            'properties': {
                'rank_name': {'type': 'string'},
            },
            'required': ['rank_name'],
        },
    },
    'view_movie_rank': {
        'handler': '_view_movie_rank',
        'direct_output': True,
        'description': '查看指定影片榜单详情，只读。适用于”查看某个影片榜单””打开影片排行榜详情””看看 xxx 影片榜”这类请求。',
        'parameters': {
            'type': 'object',
            'properties': {
                'rank_name': {'type': 'string'},
            },
            'required': ['rank_name'],
        },
    },
    'share_cast_rank': {
        'handler': '_share_cast_rank',
        'direct_output': True,
        'description': '查看指定演员榜单的分享格式数据，只读。适用于“分享格式看演员榜单”“导出女优榜单内容”这类请求。',
        'parameters': {
            'type': 'object',
            'properties': {
                'rank_name': {'type': 'string'},
            },
            'required': ['rank_name'],
        },
    },
    'recommend_and_subscribe_movies_from_rank_frequency': {
        'handler': '_recommend_and_subscribe_movies_from_rank_frequency',
        'mutating': True,
        'description': '从所有影片榜单中找出高频未订阅影片，并直接创建影片订阅。未显式传入时自动使用默认过滤器和默认排序器。',
        'parameters': {
            'type': 'object',
            'properties': {
                'limit': {'type': 'integer', 'default': 5},
                'rank_name_prefix': {'type': 'string'},
                'min_rank_count': {'type': 'integer', 'default': 2},
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
            },
        },
    },
    'generate_subscription_plan': {
        'handler': '_generate_subscription_plan',
        'mutating': True,
        'needs_chat_id': True,
        'description': '基于高频影片和高频演员生成候选订阅计划，但不立即执行。',
        'parameters': {
            'type': 'object',
            'properties': {
                'movie_limit': {'type': 'integer', 'default': 5},
                'movie_rank_name_prefix': {'type': 'string'},
                'movie_min_rank_count': {'type': 'integer', 'default': 2},
                'cast_limit': {'type': 'integer', 'default': 5},
                'cast_min_movie_count': {'type': 'integer', 'default': 2},
            },
        },
    },
    'generate_action_plan_from_analysis': {
        'handler': '_generate_action_plan_from_analysis',
        'mutating': True,
        'needs_chat_id': True,
        'description': '根据当前分析结果生成待确认行动计划，可用于订阅优化、清理复核或只读跟进检查。',
        'parameters': {
            'type': 'object',
            'properties': {
                'plan_type': {'type': 'string', 'enum': ['subscription_optimization_plan', 'subscription_cleanup_review_plan', 'analysis_followup_plan']},
                'stale_days': {'type': 'integer', 'default': 30},
                'limit': {'type': 'integer', 'default': 5},
                'report_period': {'type': 'string', 'enum': ['daily', 'weekly', 'monthly'], 'default': 'weekly'},
                'recent_limit': {'type': 'integer', 'default': 5},
                'include_inactive': {'type': 'boolean', 'default': False},
            },
        },
    },
    'view_pending_action_plan': {
        'handler': '_view_pending_action_plan',
        'needs_chat_id': True,
        'accepts_arguments': False,
        'description': '查看当前对话中待确认的行动计划。',
        'parameters': {'type': 'object', 'properties': {}},
    },
    'execute_pending_action_plan': {
        'handler': '_execute_pending_action_plan',
        'mutating': True,
        'needs_chat_id': True,
        'description': '执行当前对话中待确认的行动计划；若为只读计划，则返回检查结果摘要。',
        'parameters': {
            'type': 'object',
            'properties': {
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
                'max_coactors': {'type': 'integer'},
                'max_page': {'type': 'integer'},
                'replace_max_page': {'type': 'integer'},
                'is_single': {'type': 'boolean', 'default': False},
                'earliest_release_date': {'type': 'string', 'description': 'yyyy-MM-dd'},
                'exclude_vr': {'type': 'boolean', 'default': False},
            },
        },
    },
    'discard_pending_action_plan': {
        'handler': '_discard_pending_action_plan',
        'mutating': True,
        'needs_chat_id': True,
        'accepts_arguments': False,
        'description': '丢弃当前对话中待确认的行动计划。',
        'parameters': {'type': 'object', 'properties': {}},
    },
    'view_pending_subscription_plan': {
        'handler': '_view_pending_subscription_plan',
        'needs_chat_id': True,
        'accepts_arguments': False,
        'description': '查看当前对话中待确认的订阅计划。',
        'parameters': {'type': 'object', 'properties': {}},
    },
    'execute_pending_subscription_plan': {
        'handler': '_execute_pending_subscription_plan',
        'mutating': True,
        'needs_chat_id': True,
        'description': '执行当前对话中待确认的订阅计划。未显式传入时自动使用默认过滤器、默认排序器和订阅喜好配置；不要为偏好参数主动追问。',
        'parameters': {
            'type': 'object',
            'properties': {
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
                'max_coactors': {'type': 'integer'},
                'max_page': {'type': 'integer'},
                'replace_max_page': {'type': 'integer'},
                'is_single': {'type': 'boolean', 'default': False},
                'earliest_release_date': {'type': 'string', 'description': 'yyyy-MM-dd'},
                'exclude_vr': {'type': 'boolean', 'default': False},
            },
        },
    },
    'discard_pending_subscription_plan': {
        'handler': '_discard_pending_subscription_plan',
        'mutating': True,
        'needs_chat_id': True,
        'accepts_arguments': False,
        'description': '丢弃当前对话中待确认的订阅计划。',
        'parameters': {'type': 'object', 'properties': {}},
    },
    'recommend_cast_subscriptions_from_completed_movies': {
        'handler': '_recommend_cast_subscriptions_from_completed_movies',
        'direct_output': True,
        'description': '从已完成订阅影片中找出当前值得订阅的高频演员。用户即使没有明确说“推荐”，只要是在问最近有什么值得关注的演员，也可以直接使用。',
        'parameters': {
            'type': 'object',
            'properties': {
                'limit': {'type': 'integer', 'default': 5},
                'min_movie_count': {'type': 'integer', 'default': 2},
            },
        },
    },
    'recommend_and_subscribe_casts_from_completed_movies': {
        'handler': '_recommend_and_subscribe_casts_from_completed_movies',
        'mutating': True,
        'description': '从已完成订阅影片中找出高频演员，并直接创建演员订阅。未显式传入时自动使用默认过滤器、默认排序器和订阅喜好配置；不要为偏好参数主动追问。',
        'parameters': {
            'type': 'object',
            'properties': {
                'limit': {'type': 'integer', 'default': 5},
                'min_movie_count': {'type': 'integer', 'default': 2},
                'max_coactors': {'type': 'integer'},
                'max_page': {'type': 'integer'},
                'replace_max_page': {'type': 'integer'},
                'is_single': {'type': 'boolean', 'default': False},
                'earliest_release_date': {'type': 'string', 'description': 'yyyy-MM-dd'},
                'exclude_vr': {'type': 'boolean', 'default': False},
                'filter_id': {'type': 'integer'},
                'priority_id': {'type': 'integer'},
            },
        },
    },
    'list_scheduler_functions': {
        'handler': '_list_scheduler_functions',
        'accepts_arguments': False,
        'description': '列出 AI 可直接执行的调度函数，并返回 access=mutating；执行前应先查看。',
        'parameters': {'type': 'object', 'properties': {}},
    },
    'run_scheduler_function': {
        'handler': '_run_scheduler_function',
        'mutating': True,
        'description': '直接执行一个调度函数，参数格式与任务参数一致。属于执行操作，只有在用户明确要求执行时才可调用。',
        'parameters': {
            'type': 'object',
            'properties': {
                'func_name': {'type': 'string'},
                'task_args': {'type': 'object'},
                'push_enable': {'type': 'boolean', 'default': False},
                'task_name': {'type': 'string'},
                'push_title_template': {'type': 'string'},
                'push_message_template': {'type': 'string'},
            },
            'required': ['func_name'],
        },
    },
    'run_saved_task': {
        'handler': '_run_saved_task',
        'mutating': True,
        'description': '执行已保存的任务记录。属于执行操作，只有在用户明确要求执行时才可调用。',
        'parameters': {
            'type': 'object',
            'properties': {
                'task_id': {'type': 'integer'},
            },
            'required': ['task_id'],
        },
    },
    'list_database_tables': {
        'handler': '_list_database_tables',
        'accepts_arguments': False,
        'description': '列出数据库中所有可查询的表名。在使用 query_database 前可先调用此工具了解表结构。',
        'parameters': {'type': 'object', 'properties': {}},
    },
    'describe_table': {
        'handler': '_describe_table',
        'description': '查看指定数据库表的字段名和类型。在 query_database 前必须先调用此工具确认字段名，避免查询不存在的字段。',
        'parameters': {
            'type': 'object',
            'properties': {
                'table_name': {'type': 'string', 'description': '要查看结构的表名'},
            },
            'required': ['table_name'],
        },
    },
    'query_database': {
        'handler': '_query_database',
        'description': '执行 SELECT 查询，从数据库直接获取任意数据。只允许 SELECT 语句，禁止写操作。',
        'parameters': {
            'type': 'object',
            'properties': {
                'sql': {'type': 'string', 'description': '要执行的 SELECT SQL 语句'},
                'max_rows': {'type': 'integer', 'description': '最大返回行数，默认 100，最大 200', 'default': 100},
            },
            'required': ['sql'],
        },
    },
    'call_service': {
        'handler': '_call_service',
        'description': '直接调用 service 函数。查询数据优先使用 query_database；此工具用于写操作或复杂业务逻辑。service 必须是以下之一：article_service, cast_service, config_service, download_log_service, filter_service, movie_service, page_agent_service, priority_service, rank_service, rule_service, sql_service, subscribe_service, task_service, token_service, user_service。',
        'parameters': {
            'type': 'object',
            'properties': {
                'service': {'type': 'string', 'enum': ['article_service', 'cast_service', 'config_service', 'download_log_service', 'filter_service', 'movie_service', 'page_agent_service', 'priority_service', 'rank_service', 'rule_service', 'sql_service', 'subscribe_service', 'task_service', 'token_service', 'user_service']},
                'function': {'type': 'string'},
                'arguments': {'type': 'object'},
            },
            'required': ['service', 'function'],
        },
    },
}

MUTATING_TOOL_NAMES = {name for name, metadata in TOOL_METADATA.items() if metadata.get('mutating')}

DIRECT_OUTPUT_TOOL_NAMES = {name for name, metadata in TOOL_METADATA.items() if metadata.get('direct_output')}


@dataclass
class AIAttachment:
    image_url: str
    caption: str = ''


@dataclass
class AIButton:
    text: str
    callback_data: str = ''
    url: str = ''


@dataclass
class AIChatResponse:
    text: str
    attachments: list[AIAttachment] = field(default_factory=list)
    buttons: list[AIButton] = field(default_factory=list)
    text_format: str = 'plain'


class SharedAIAgent:
    _sql_table_name_pattern = re.compile(
        r'\b(?:from|join|update|into)\s+(["`]?)([A-Za-z_][A-Za-z0-9_]*)(?:\1)',
        re.IGNORECASE,
    )
    _sql_reserved_identifier_pattern = re.compile(r'\b(?:from|join)\s+cast\b', re.IGNORECASE)
    _sql_in_subquery_alias_pattern = re.compile(r'\bin\s*\([\s\S]*?\)\s+[a-z_][a-z0-9_]*\b', re.IGNORECASE)

    def __init__(self):
        self._history: dict[str | int, deque[dict[str, Any]]] = defaultdict(lambda: deque(maxlen=12))
        self._pending_plans: dict[str | int, dict[str, Any]] = {}
        self._pending_reviews: dict[str | int, dict[str, Any]] = {}
        self._chat_locks: defaultdict[str | int, threading.Lock] = defaultdict(threading.Lock)
        self._chat_completion_retry_delays = (1.5, 3.0, 6.0)

    def clear_history(self, chat_id: str | int):
        self._history.pop(chat_id, None)
        self._pending_plans.pop(chat_id, None)
        self._pending_reviews.pop(chat_id, None)

    def chat(self, chat_id: str | int, text: str, user_label: str = '', bot_config: dict[str, Any] | None = None) -> str:
        return self.chat_with_details(chat_id, text, user_label=user_label, bot_config=bot_config).text

    def chat_with_details(
        self,
        chat_id: str | int,
        text: str,
        user_label: str = '',
        stream_callback: Callable[[str], None] | None = None,
        status_callback: Callable[[str], None] | None = None,
        prompt_hint: str = '',
        bot_config: dict[str, Any] | None = None,
    ) -> AIChatResponse:
        text = (text or '').strip()
        if not text:
            return AIChatResponse(text='请输入要查询或执行的内容。')

        normalized_text = normalize_movie_number_text(text)
        if normalized_text != text:
            logger.debug('TG AI user text normalized before inference')
            text = normalized_text

        with session_scope() as db:
            page_agent_config = load_page_agent_config(db)
            if not self._page_agent_enabled(page_agent_config):
                return AIChatResponse(text='Page Agent 模型配置不可用，请先在系统设置中完成配置。')
            resolved_bot_config = dict(bot_config or self._load_bot_config(db))

        allow_mutation = self._has_explicit_mutation_intent(text)
        history = list(self._history[chat_id])
        system_prompt = self._build_system_prompt(resolved_bot_config, user_label)
        # 将 prompt_hint 合并到 system 消息中，避免多个 system 消息导致 Minimax 等 API 返回 400
        if prompt_hint.strip():
            system_prompt = f"{system_prompt}\n\n{prompt_hint.strip()}"
        if not allow_mutation:
            not_allow_message = '本轮请求未明确授权执行写操作。禁止创建、修改、取消订阅，禁止执行计划、运行任务、调用可能产生副作用的 service；只允许搜索、查询、分析、推荐和解释。'
            system_prompt = f"{system_prompt}\n\n{not_allow_message}"
        messages = [
            {'role': 'system', 'content': system_prompt},
            *history,
            {'role': 'user', 'content': text},
        ]
        chat_lock = self._chat_locks[chat_id]
        if not chat_lock.acquire(blocking=False):
            return AIChatResponse(text='当前会话还有一个请求在处理中，请等待上一条完成后再试。')
        try:
            try:
                reply = self._run_agent_loop(
                    chat_id,
                    messages,
                    page_agent_config,
                    resolved_bot_config,
                    allow_mutation=allow_mutation,
                    stream_callback=stream_callback,
                    status_callback=status_callback,
                )
            except requests.HTTPError as exc:
                status_code = exc.response.status_code if exc.response is not None else None
                if status_code == 429:
                    return AIChatResponse(text='AI 请求过于频繁，请稍后再试。')
                raise
            reply.buttons = self._build_response_buttons(chat_id, reply.text, reply.buttons)
            self._history[chat_id].append({'role': 'user', 'content': text})
            self._history[chat_id].append({'role': 'assistant', 'content': reply.text})
            return reply
        finally:
            chat_lock.release()

    def _build_system_prompt(self, bot_config: dict[str, Any], user_label: str) -> str:
        prompt_parts = [DEFAULT_SYSTEM_PROMPT]
        if user_label:
            prompt_parts.append(f'当前对话用户: {user_label}')
        extra_prompt = (bot_config.get('system_prompt') or '').strip()
        if extra_prompt:
            prompt_parts.append(extra_prompt)
        prompt_parts.append(
            '如果需要执行通用业务能力，优先使用专用工具；确实需要时再使用 call_service。'
            'access=mutating 的 call_service 函数只有在用户明确要求执行写操作时才可调用。'
            '只有在用户明确要求通用 SQL 查询、查看表结构、核对字段、排查数据库问题时，才使用数据库工具。'
            '优先顺序是：能用专用业务工具就不用数据库工具；需要直接查数据时优先用 query_database 执行 SELECT。'
            '若表名不确定，先用 list_tables；若表名已明确，则直接 describe_table 确认字段，避免重复查看无关表结构。'
            '禁止猜测或编造表名、字段名。call_service 用于写操作或复杂业务逻辑。'
            'PostgreSQL 中若表名是关键字（例如 cast），SQL 里必须写成带双引号的表名，如 "cast"。'
            '只在 FROM (<subquery>) alias 或 JOIN (<subquery>) alias 这种位置给子查询起别名；不要在 IN (<subquery>) 结尾追加别名。'
            '调度函数同理：先用 list_scheduler_functions 查看清单和 access 字段；run_scheduler_function 与 run_saved_task 都属于执行操作。'
            '生成报表时请先查询数据，再给出总结。'
            '当用户要求生成订阅计划时，先生成候选计划并等待确认；只有用户明确表示确认执行后，才可以执行计划。'
            '当用户要求根据分析生成处理计划、下一步计划或行动计划时，优先使用 generate_action_plan_from_analysis；默认只生成待确认计划，不直接执行。'
            '当用户只是想知道最近有什么值得订阅、当前有哪些可订阅目标、或者该关注哪些影片/演员时，'
            '即使没有明确说“推荐”，也可以直接使用现有的推荐类工具返回候选结果。'
            '当用户一次提到多个番号、多个演员名或多个订阅 ID 时，优先使用批量工具，不要循环调用多个单项工具。'
            '如果请求是搜索、查看、对比、查询状态或判断是否已订阅，一律按只读处理，禁止创建或修改订阅。'
            '如果用户在问演员榜单、演员排行榜、女优榜、女优排行榜、榜单详情、榜单内容或榜单分享，优先使用 list_cast_ranks、view_cast_rank、share_cast_rank；仅在专用工具明显不适用时才考虑 call_service。'
            '如果用户在问影片榜单、影片排行榜、电影榜、电影排行榜、榜单详情、榜单内容或榜单分享，优先使用 list_movie_ranks、view_movie_rank；仅在专用工具明显不适用时才考虑 call_service。'
            '如果用户明确说“影片榜单里的演员频次/出现次数/出现频率”，不要理解成演员榜单，也不要改成已完成订阅影片统计；应优先统计影片榜单中的影片所包含的演员。'
            '如果用户在问演员频次、演员聚合排行、榜单来源或榜单统计，也优先复用演员榜单专用工具，不要优先生成 query_database SQL。'
            '如果用户在问对比多个目标、哪个更值得关注、比较订阅配置差异，优先使用 compare_subscription_targets。'
            '如果用户在问综合分析现状、当前情况、订阅+清理+周报+调度整体概况，优先使用 compare_analysis_snapshot。'
            '如果用户要求查看计划、确认执行、取消计划，先检查当前是否存在 pending plan，再调用查看/执行/丢弃计划工具。'
            '如果请求同时存在只读和写入两种解释空间，默认按只读处理；只有在用户明确要求执行时，才可使用写操作工具。'
            '多个演员名的订阅请求若存在匹配歧义，先返回候选或生成待确认计划，不要直接执行。'
        )
        return '\n'.join(prompt_parts)

    def _page_agent_enabled(self, config: dict[str, Any]) -> bool:
        return bool(config.get('base_url') and config.get('api_key') and config.get('model'))

    def _load_bot_config(self, db, config_key: str = SystemConfigEnum.TG_BOT_CONFIG.value) -> dict[str, Any]:
        config = db.query(Config).filter(Config.key == config_key).first()
        if not config or not config.content:
            return {}
        return json.loads(str(config.content))

    def _run_agent_loop(
        self,
        chat_id: str | int,
        messages: list[dict[str, Any]],
        model_config: dict[str, Any],
        bot_config: dict[str, Any],
        allow_mutation: bool,
        stream_callback: Callable[[str], None] | None = None,
        status_callback: Callable[[str], None] | None = None,
    ) -> AIChatResponse:
        tools = self._build_tools(allow_mutation=allow_mutation)
        attachments: list[AIAttachment] = []
        buttons: list[AIButton] = []
        tool_context: dict[str, Any] = {
            'database_tables': None,
            'table_schemas': {},
            'recent_query_tables': [],
        }
        max_agent_rounds = int(
            model_config.get('max_agent_rounds') or DEFAULT_PAGE_AGENT_CONFIG['max_agent_rounds']
        )
        if status_callback is not None:
            status_callback('正在分析你的请求...')
        for _ in range(max_agent_rounds):
            message = self._chat_completion_stream(
                messages,
                tools,
                model_config,
                stream_callback=stream_callback,
            )
            tool_calls = message.get('tool_calls') or []
            content = message.get('content') or ''
            messages.append({'role': 'assistant', 'content': content, 'tool_calls': tool_calls})
            if not tool_calls:
                final_text = (content or '模型未返回可用结果。').strip()
                if stream_callback is not None:
                    stream_callback(final_text)
                return AIChatResponse(text=final_text, attachments=attachments, buttons=buttons, text_format='markdown')

            executed_tool_results: list[tuple[str | None, dict[str, Any]]] = []
            for tool_call in tool_calls:
                function_info = tool_call.get('function') or {}
                tool_name = function_info.get('name')
                arguments = function_info.get('arguments') or '{}'
                try:
                    parsed_arguments = json.loads(arguments)
                except json.JSONDecodeError:
                    parsed_arguments = {}
                if status_callback is not None:
                    status_callback(f'正在调用工具 {tool_name or "unknown"}...')
                result = self._execute_tool(
                    chat_id,
                    tool_name,
                    parsed_arguments,
                    allow_mutation=allow_mutation,
                    tool_context=tool_context,
                )
                executed_tool_results.append((tool_name, result))
                attachments = merge_attachments(attachments, self._collect_movie_attachments(result))
                buttons = self._merge_buttons(buttons, self._build_tool_buttons(tool_name, result))
                messages.append({
                    'role': 'tool',
                    'tool_call_id': tool_call.get('id'),
                    'content': json.dumps(self._normalize_result(result), ensure_ascii=False),
                })

            direct_response = self._build_direct_tool_response(executed_tool_results, attachments, buttons)
            if direct_response is not None:
                if stream_callback is not None:
                    stream_callback(direct_response.text)
                return direct_response

            if status_callback is not None:
                status_callback('工具执行完成，正在整理结果...')
        return AIChatResponse(text='工具调用轮次过多，请缩小问题范围后重试。', attachments=attachments, buttons=buttons)

    def _chat_completion(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]], config: dict[str, Any]) -> dict[str, Any]:
        response = self._post_chat_completion(config, {
            'model': config['model'],
            'messages': messages,
            'tools': tools,
            'tool_choice': 'auto',
            'temperature': 0.2,
        })
        response.raise_for_status()
        return response.json()

    def _chat_completion_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        config: dict[str, Any],
        stream_callback: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        response = self._post_chat_completion(
            config,
            {
                'model': config['model'],
                'messages': messages,
                'tools': tools,
                'tool_choice': 'auto',
                'temperature': 1,
                'stream': True,
            },
            stream=True,
        )
        response.raise_for_status()
        response.encoding = 'utf-8'

        content_type = (response.headers.get('content-type') or '').lower()
        if 'text/event-stream' not in content_type:
            payload = response.json()
            return ((payload.get('choices') or [{}])[0].get('message') or {})

        content_parts: list[str] = []
        tool_calls: dict[int, dict[str, Any]] = {}

        for raw_line in response.iter_lines(decode_unicode=False):
            if not raw_line:
                continue
            line = raw_line.decode('utf-8', errors='replace').strip()
            if not line or line.startswith(':') or line.startswith('event:'):
                continue
            if not line.startswith('data:'):
                continue

            data = line[5:].strip()
            if data == '[DONE]':
                break

            try:
                payload = json.loads(data)
            except json.JSONDecodeError:
                continue

            choice = (payload.get('choices') or [{}])[0]
            delta = choice.get('delta') or {}
            delta_content = delta.get('content') or ''
            if delta_content:
                content_parts.append(delta_content)
                if stream_callback is not None:
                    stream_callback(''.join(content_parts).strip())

            for item in delta.get('tool_calls') or []:
                self._merge_stream_tool_call(tool_calls, item)

        return {
            'content': ''.join(content_parts).strip(),
            'tool_calls': [tool_calls[index] for index in sorted(tool_calls)],
        }

    def _post_chat_completion(
        self,
        config: dict[str, Any],
        payload: dict[str, Any],
        stream: bool = False,
    ) -> requests.Response:
        url = f"{str(config['base_url']).rstrip('/')}/chat/completions"
        headers = {
            'Content-Type': 'application/json',
            'Authorization': f"Bearer {config['api_key']}",
        }
        for attempt in range(len(self._chat_completion_retry_delays) + 1):
            response = requests.post(
                url,
                headers=headers,
                json=payload,
                proxies=build_requests_proxies(),
                timeout=120,
                stream=stream,
            )
            try:
                response.raise_for_status()
                return response
            except requests.HTTPError as exc:
                status_code = exc.response.status_code if exc.response is not None else response.status_code
                if status_code != 429 or attempt >= len(self._chat_completion_retry_delays):
                    response.close()
                    raise
                delay = self._chat_completion_retry_delays[attempt]
                logger.warning(f'TG AI 请求触发限流，{delay:.1f} 秒后重试 | attempt={attempt + 1}, status={status_code}')
                response.close()
                time.sleep(delay)
        raise RuntimeError('AI 请求失败')

    def _merge_stream_tool_call(self, tool_calls: dict[int, dict[str, Any]], item: dict[str, Any]):
        index = int(item.get('index') or 0)
        current = tool_calls.setdefault(
            index,
            {
                'id': '',
                'type': 'function',
                'function': {
                    'name': '',
                    'arguments': '',
                },
            },
        )
        if item.get('id'):
            current['id'] = item['id']
        if item.get('type'):
            current['type'] = item['type']
        function_info = item.get('function') or {}
        if function_info.get('name'):
            current['function']['name'] = f"{current['function']['name']}{function_info['name']}"
        if function_info.get('arguments'):
            current['function']['arguments'] = f"{current['function']['arguments']}{function_info['arguments']}"

    def _build_tools(self, allow_mutation: bool = True) -> list[dict[str, Any]]:
        tools = [
            self._tool(name, str(metadata['description']), dict(metadata['parameters']))
            for name, metadata in TOOL_METADATA.items()
            if metadata.get('description') and metadata.get('parameters')
        ]
        if allow_mutation:
            return tools
        return [
            tool for tool in tools
            if not TOOL_METADATA.get(((tool.get('function') or {}).get('name') or ''), {}).get('mutating')
        ]

    def _tool(self, name: str, description: str, parameters: dict[str, Any]) -> dict[str, Any]:
        return {'type': 'function', 'function': {'name': name, 'description': description, 'parameters': parameters}}

    def _execute_tool(
        self,
        chat_id: str | int,
        tool_name: str | None,
        arguments: dict[str, Any],
        allow_mutation: bool = True,
        tool_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            if not tool_name:
                return {'ok': False, 'message': '未知工具: None'}
            metadata = TOOL_METADATA.get(tool_name)
            if metadata is None:
                return {'ok': False, 'message': f'未知工具: {tool_name}'}
            if not allow_mutation and metadata.get('mutating'):
                return {
                    'ok': False,
                    'message': '当前请求只允许搜索和查询，未明确授权执行订阅或其他写操作。若需要执行，请明确说明“创建订阅”“执行计划”“暂停订阅”等动作。',
                }
            handler = getattr(self, str(metadata['handler']))
            if tool_name == 'list_tables':
                return self._list_database_tables(tool_context)
            if tool_name == 'describe_table':
                return self._describe_table(arguments, tool_context)
            if tool_name == 'query_database':
                return self._query_database(arguments, tool_context)
            if metadata.get('needs_chat_id'):
                if metadata.get('accepts_arguments', True):
                    return handler(chat_id, arguments)
                return handler(chat_id)
            if tool_name == 'call_service':
                return handler(arguments, allow_mutation=allow_mutation)
            if metadata.get('accepts_arguments', True):
                return handler(arguments)
            return handler()
        except Exception as exc:
            logger.exception(f'TG AI 工具执行失败: tool={tool_name}')
            return {'ok': False, 'message': str(exc)}

    def _search_articles(self, arguments: dict[str, Any]) -> dict[str, Any]:
        date_range = None
        date_from = (arguments.get('date_from') or '').strip()
        date_to = (arguments.get('date_to') or '').strip()
        if date_from and date_to:
            date_range = {'from': date_from, 'to': date_to}
        with session_scope() as db:
            query = ArticleQuery(
                keyword=arguments.get('keyword'),
                website=arguments.get('website'),
                section=arguments.get('section'),
                category=arguments.get('category'),
                date_range=date_range,
                page=arguments.get('page') or 1,
                page_size=min(arguments.get('page_size') or 10, 20),
            )
            result = article_service.get_article_list(db, query)
        raw_data = dict(result.get('data') or {})
        raw_data['items'] = [self._article_item_summary(item) for item in (raw_data.get('items') or [])]
        return {'ok': True, 'data': self._normalize_result(raw_data)}

    def _list_download_logs(self, arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            query = DownloadLogFilter(
                page=arguments.get('page') or 1,
                page_size=min(arguments.get('page_size') or 10, 20),
                downloader=arguments.get('downloader'),
                save_path=arguments.get('save_path'),
            )
            result = download_log_service.get_download_log_page(db, query)
        return {'ok': True, 'data': self._normalize_result(result.get('data'))}

    def _get_download_log_report(self, arguments: dict[str, Any]) -> dict[str, Any]:
        recent_limit = max(1, min(int(arguments.get('recent_limit') or 10), 20))
        with session_scope() as db:
            filters = []
            if arguments.get('downloader'):
                filters.append(DownloadLog.downloader == arguments.get('downloader'))
            if arguments.get('save_path'):
                filters.append(DownloadLog.save_path.ilike(f"%{arguments.get('save_path')}%"))

            base_query = db.query(DownloadLog, Article).join(Article, Article.id == DownloadLog.article_id)
            if filters:
                base_query = base_query.filter(*filters)

            rows = base_query.order_by(DownloadLog.create_time.desc()).limit(recent_limit).all()
            filtered_download_count = base_query.count()
            section_rows = (
                db.query(Article.section, func.count(DownloadLog.id).label('count'))
                .join(DownloadLog, DownloadLog.article_id == Article.id)
                .filter(*filters)
                .group_by(Article.section)
                .order_by(func.count(DownloadLog.id).desc(), Article.section.asc())
                .all()
            )
            downloader_rows = (
                db.query(DownloadLog.downloader, func.count(DownloadLog.id).label('count'))
                .join(Article, Article.id == DownloadLog.article_id)
                .filter(*filters)
                .group_by(DownloadLog.downloader)
                .order_by(func.count(DownloadLog.id).desc(), DownloadLog.downloader.asc())
                .limit(10)
                .all()
            )
            website_rows = (
                db.query(Article.website, func.count(DownloadLog.id).label('count'))
                .join(DownloadLog, DownloadLog.article_id == Article.id)
                .filter(*filters)
                .group_by(Article.website)
                .order_by(func.count(DownloadLog.id).desc(), Article.website.asc())
                .limit(10)
                .all()
            )
            save_path_rows = (
                db.query(DownloadLog.save_path, func.count(DownloadLog.id).label('count'))
                .join(Article, Article.id == DownloadLog.article_id)
                .filter(*filters)
                .group_by(DownloadLog.save_path)
                .order_by(func.count(DownloadLog.id).desc(), DownloadLog.save_path.asc())
                .limit(10)
                .all()
            )

        recent_items = []
        for log, article in rows:
            item = {
                'id': log.id,
                'article_id': log.article_id,
                'downloader': log.downloader,
                'save_path': log.save_path,
                'download_time': log.create_time.strftime('%Y-%m-%d %H:%M:%S') if log.create_time else '',
                **self._article_summary(article),
            }
            recent_items.append(item)

        return {
            'ok': True,
            'data': {
                'download_count': filtered_download_count,
                'section_count': [{'section': name or '', 'count': count} for name, count in section_rows],
                'by_downloader': [{'downloader': name or '', 'count': count} for name, count in downloader_rows],
                'by_website': [{'website': name or '', 'count': count} for name, count in website_rows],
                'by_save_path': [{'save_path': name or '', 'count': count} for name, count in save_path_rows],
                'recent_items': recent_items,
                'filters': {
                    'downloader': arguments.get('downloader') or '',
                    'save_path': arguments.get('save_path') or '',
                },
            },
        }

    def _create_api_token(self, arguments: dict[str, Any]) -> dict[str, Any]:
        key = str(arguments.get('key') or '').strip()
        if not key:
            raise ValueError('key 不能为空')
        with session_scope() as db:
            existing = db.query(Token).filter(Token.token_key == key).order_by(Token.id.desc()).first()
            if existing is not None:
                return {'ok': False, 'message': '该令牌名称已存在。', 'data': {'key': existing.token_key, 'token_id': existing.id}}
            result = token_service.create_token(db, key)
            token = db.query(Token).filter(Token.token_key == key).order_by(Token.id.desc()).first()
        return {
            'ok': result.get('code') == 0,
            'message': '令牌已创建。' if result.get('code') == 0 else (result.get('message') or '创建令牌失败。'),
            'data': self._token_summary(token),
        }

    def _list_article_categories(self) -> dict[str, Any]:
        with session_scope() as db:
            result = article_service.get_category(db)
        return {'ok': True, 'data': self._normalize_result(result.get('data'))}

    def _download_article(self, arguments: dict[str, Any]) -> dict[str, Any]:
        article_id = int(arguments.get('article_id'))
        result = article_service.download_article(article_id)
        article = self._get_article_by_id(article_id)
        return {'ok': result.get('code') == 0, 'message': result.get('message'), 'data': {'article': self._article_summary(article)}}

    def _manual_download_article(self, arguments: dict[str, Any]) -> dict[str, Any]:
        article_id = int(arguments.get('article_id'))
        result = article_service.manul_download(article_id, arguments.get('downloader'), arguments.get('save_path'))
        article = self._get_article_by_id(article_id)
        return {'ok': result.get('code') == 0, 'message': result.get('message'), 'data': {'article': self._article_summary(article)}}

    def _batch_download_articles(self, arguments: dict[str, Any]) -> dict[str, Any]:
        article_ids = [int(item) for item in (arguments.get('article_id_list') or [])]
        result = article_service.batch_download(article_ids)
        articles = self._get_articles_by_ids(article_ids)
        return {'ok': result.get('code') == 0, 'message': result.get('message'), 'data': {'items': [self._article_summary(article) for article in articles]}}

    def _batch_manual_download_articles(self, arguments: dict[str, Any]) -> dict[str, Any]:
        article_ids = [int(item) for item in (arguments.get('article_id_list') or [])]
        result = article_service.batch_manul_download(article_ids, arguments.get('downloader'), arguments.get('save_path'))
        articles = self._get_articles_by_ids(article_ids)
        return {'ok': result.get('code') == 0, 'message': result.get('message'), 'data': {'items': [self._article_summary(article) for article in articles]}}

    def _search_movies(self, arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            param = MovieSearchParam(keyword=arguments.get('keyword'), page=arguments.get('page') or 1, page_size=min(arguments.get('page_size') or 10, 20))
            result = movie_service.network_search_movies(param, db) if arguments.get('network') else movie_service.search_movies(param, db)
        return {'ok': True, 'data': result['data']}

    def _search_casts(self, arguments: dict[str, Any]) -> dict[str, Any]:
        keyword = str(arguments.get('keyword') or '').strip()
        page = arguments.get('page') or 1
        page_size = min(arguments.get('page_size') or 10, 20)
        network = bool(arguments.get('network'))
        if not keyword:
            return {'ok': False, 'message': 'keyword 不能为空'}

        resolved_candidates = self._resolve_cast_name_candidates(keyword) if self._should_resolve_cast_name(keyword) else []
        result = self._run_cast_search(keyword, page, page_size, network)
        data = self._decorate_cast_search_result(
            result.get('data') or {},
            requested_keyword=keyword,
            used_keyword=keyword,
            resolved_candidates=resolved_candidates,
        )
        if self._cast_search_has_items(data):
            return {'ok': True, 'data': data}

        for candidate in resolved_candidates:
            normalized_candidate = str(candidate or '').strip()
            if not normalized_candidate or normalized_candidate.casefold() == keyword.casefold():
                continue
            retried = self._run_cast_search(normalized_candidate, page, page_size, network)
            retried_data = self._decorate_cast_search_result(
                retried.get('data') or {},
                requested_keyword=keyword,
                used_keyword=normalized_candidate,
                resolved_candidates=resolved_candidates,
            )
            if self._cast_search_has_items(retried_data):
                return {'ok': True, 'data': retried_data}

        data['attemptedKeywords'] = self._normalize_possible_mojibake_list([keyword, *resolved_candidates])
        return {'ok': True, 'data': data}

    def _batch_search_movies_by_numbers(self, arguments: dict[str, Any]) -> dict[str, Any]:
        movie_numbers = self._unique_nonempty_strings([
            normalize_movie_number_text(item)
            for item in (arguments.get('movie_numbers') or [])
        ])
        if not movie_numbers:
            return {'ok': False, 'message': 'movie_numbers 不能为空'}
        network = bool(arguments.get('network'))
        items = []
        for movie_number in movie_numbers[:10]:
            result = self._search_movies({'keyword': movie_number, 'page': 1, 'page_size': 5, 'network': network})
            data = result.get('data') or {}
            candidates = list(data.get('items') or [])
            matched = self._pick_best_movie_match(candidates, movie_number)
            items.append({
                'query': movie_number,
                'matched': bool(matched),
                'movie': matched or {},
                'candidate_count': int(data.get('total') or len(candidates)),
                'source': str(data.get('source') or '').strip(),
            })
        return {'ok': True, 'data': {'items': items, 'total': len(items)}}

    def _batch_search_casts(self, arguments: dict[str, Any]) -> dict[str, Any]:
        keywords = self._unique_nonempty_strings(arguments.get('keywords') or [])
        if not keywords:
            return {'ok': False, 'message': 'keywords 不能为空'}
        network = bool(arguments.get('network'))
        items = []
        for keyword in keywords[:10]:
            result = self._search_casts({'keyword': keyword, 'page': 1, 'page_size': 5, 'network': network})
            data = result.get('data') or {}
            candidates = list(data.get('items') or [])
            matched = candidates[0] if candidates else {}
            items.append({
                'query': keyword,
                'matched': bool(matched),
                'cast': matched,
                'candidate_count': int(data.get('total') or len(candidates)),
                'resolved_keyword': str(data.get('resolvedKeyword') or '').strip(),
            })
        return {'ok': True, 'data': {'items': items, 'total': len(items)}}

    def _batch_view_movie_subscription_status(self, arguments: dict[str, Any]) -> dict[str, Any]:
        subscribe_ids = self._unique_ints(arguments.get('subscribe_ids'))
        if not subscribe_ids:
            return {'ok': False, 'message': 'subscribe_ids 不能为空'}
        items = []
        with session_scope() as db:
            rows = (
                db.query(Subscribe, Movie)
                .join(Movie, Movie.id == Subscribe.movie_id)
                .filter(Subscribe.id.in_(subscribe_ids))
                .all()
            )
        row_map = {subscribe.id: (subscribe, movie) for subscribe, movie in rows}
        for subscribe_id in subscribe_ids:
            row = row_map.get(subscribe_id)
            if row is None:
                items.append({'subscribe_id': subscribe_id, 'found': False})
                continue
            subscribe, movie = row
            items.append({
                'subscribe_id': subscribe.id,
                'found': True,
                'status': subscribe.status or '',
                'movie_number': movie.number or '',
                'movie_title': movie.cn_title or movie.title or movie.number or '',
                'banner': movie.banner or '',
            })
        return {'ok': True, 'data': {'items': items, 'total': len(items)}}

    def _batch_view_cast_subscription_status(self, arguments: dict[str, Any]) -> dict[str, Any]:
        cast_subscribe_ids = self._unique_ints(arguments.get('cast_subscribe_ids'))
        if not cast_subscribe_ids:
            return {'ok': False, 'message': 'cast_subscribe_ids 不能为空'}
        items = []
        with session_scope() as db:
            rows = (
                db.query(CastSubscribe, Cast)
                .join(Cast, Cast.id == CastSubscribe.cast_id)
                .filter(CastSubscribe.id.in_(cast_subscribe_ids))
                .all()
            )
        row_map = {cast_subscribe.id: (cast_subscribe, cast) for cast_subscribe, cast in rows}
        for cast_subscribe_id in cast_subscribe_ids:
            row = row_map.get(cast_subscribe_id)
            if row is None:
                items.append({'cast_subscribe_id': cast_subscribe_id, 'found': False})
                continue
            cast_subscribe, cast = row
            items.append({
                'cast_subscribe_id': cast_subscribe.id,
                'found': True,
                'status': cast_subscribe.status or '',
                'cast_name': self._cast_display_name(cast),
                'avatar': cast.avatar or cast.photo or '',
            })
        return {'ok': True, 'data': {'items': items, 'total': len(items)}}

    def _get_version_info(self, arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            result = update_service.check_update(force_refresh=bool(arguments.get('force_refresh')))
            return {'ok': True, 'data': normalize_result(result)}
        except Exception as exc:
            logger.exception(f'版本信息查询失败 | reason={exc}')
            return {'ok': False, 'message': '查询版本信息失败，请稍后重试。'}

    def _pick_best_movie_match(self, candidates: list[dict[str, Any]], movie_number: str) -> dict[str, Any]:
        normalized_target = normalize_movie_number_text(movie_number)
        for item in candidates:
            number = normalize_movie_number_text(str(item.get('number') or ''))
            if number and number == normalized_target:
                return item
        return candidates[0] if candidates else {}

    def _run_cast_search(self, keyword: str, page: int, page_size: int, network: bool) -> dict[str, Any]:
        with session_scope() as db:
            param = CastSearchParam(keyword=keyword, page=page, page_size=page_size)
            result = cast_service.network_search_casts(param, db) if network else cast_service.search_casts(param, db)
        return result

    def _cast_search_has_items(self, data: dict[str, Any]) -> bool:
        items = list((data or {}).get('items') or [])
        total = int((data or {}).get('total') or len(items))
        return total > 0 and bool(items)

    def _decorate_cast_search_result(
        self,
        raw_data: dict[str, Any],
        requested_keyword: str,
        used_keyword: str,
        resolved_candidates: list[str] | None = None,
    ) -> dict[str, Any]:
        data = self._normalize_result(raw_data or {})
        candidates = self._normalize_possible_mojibake_list(resolved_candidates or [])
        data['requestedKeyword'] = self._normalize_possible_mojibake_text(requested_keyword)
        data['usedKeyword'] = self._normalize_possible_mojibake_text(used_keyword)
        data['attemptedKeywords'] = self._normalize_possible_mojibake_list([requested_keyword, used_keyword])
        if candidates:
            data['resolvedCandidates'] = candidates
            data['resolvedKeyword'] = candidates[0]
            data['nameResolutionApplied'] = True
        return data

    def _should_resolve_cast_name(self, keyword: str) -> bool:
        return bool(re.search(r'[\u4e00-\u9fff]', keyword or ''))

    def _resolve_cast_name_candidates(self, keyword: str) -> list[str]:
        normalized_keyword = str(keyword or '').strip()
        if not normalized_keyword:
            return []
        try:
            with session_scope() as db:
                model_config = load_page_agent_config(db)
            if not self._page_agent_enabled(model_config):
                return []

            response = self._post_chat_completion(
                model_config,
                {
                    'model': model_config['model'],
                    'messages': [
                        {
                            'role': 'system',
                            'content': (
                                '你是日本成人影片演员名字规范化助手。'
                                '当用户提供中文译名、昵称或不准确写法时，给出最可能用于资料库检索的准确日文名字。'
                                '只返回 JSON 对象，不要 markdown，不要解释。'
                                'JSON 格式固定为 {"exact_name":"","candidates":[""],"confidence":"high|medium|low"}。'
                                'candidates 按可能性排序，最多 3 个；无法判断时返回空字符串和空数组。'
                            ),
                        },
                        {
                            'role': 'user',
                            'content': f'请把这个演员名字规范化为可用于检索的准确日文名字：{normalized_keyword}',
                        },
                    ],
                    'temperature': 0.1,
                },
            )
            try:
                response.raise_for_status()
                payload = response.json()
            finally:
                response.close()

            content = (((payload.get('choices') or [{}])[0].get('message') or {}).get('content') or '').strip()
            parsed = self._extract_json_object(content)
            if not isinstance(parsed, dict):
                return []
            return self._normalize_possible_mojibake_list([
                self._normalize_possible_mojibake_text(parsed.get('exact_name')),
                *((self._normalize_possible_mojibake_list(parsed.get('candidates')) if isinstance(parsed.get('candidates'), list) else [])),
            ])[:3]
        except Exception:
            logger.exception(f'TG AI 演员名解析失败: keyword={normalized_keyword}')
            return []

    def _extract_json_object(self, content: str) -> dict[str, Any]:
        raw = str(content or '').strip()
        if not raw:
            return {}
        if raw.startswith('```'):
            raw = re.sub(r'^```(?:json)?\s*', '', raw, flags=re.IGNORECASE)
            raw = re.sub(r'\s*```$', '', raw)
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r'\{.*\}', raw, re.DOTALL)
            if not match:
                return {}
            try:
                return json.loads(match.group(0).strip())
            except json.JSONDecodeError:
                return {}

    def _normalize_possible_mojibake_text(self, value: Any) -> str:
        text = str(value or '').strip()
        if not text:
            return ''
        if not re.search(r'[ÃÅÆÇÐÑØÙÚÛÜÝÞßà-áâãäåæçè-éêëì-íîïðñò-óôõöøù-úûüýþÿ]', text):
            return text
        try:
            repaired = text.encode('latin1').decode('utf-8')
        except (UnicodeEncodeError, UnicodeDecodeError):
            return text
        return repaired if repaired.strip() else text

    def _normalize_possible_mojibake_list(self, values: list[Any] | None) -> list[str]:
        return self._unique_nonempty_strings([self._normalize_possible_mojibake_text(item) for item in (values or [])])

    def _unique_nonempty_strings(self, values: list[Any]) -> list[str]:
        items: list[str] = []
        seen: set[str] = set()
        for value in values or []:
            item = str(value or '').strip()
            if not item:
                continue
            lowered = item.casefold()
            if lowered in seen:
                continue
            seen.add(lowered)
            items.append(item)
        return items

    def _cast_display_name(self, cast: Cast | None) -> str:
        if cast is None:
            return ''
        return str(cast.cn_name or cast.name or cast.id or '').strip()

    def _list_movie_subscriptions(self, arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            result = subscribe_service.list_subscribe(SubscribePageParam(keyword=arguments.get('keyword'), status=self._parse_status(arguments.get('status')), page=arguments.get('page') or 1, page_size=min(arguments.get('page_size') or 10, 20)), db)
        return {'ok': True, 'data': result['data']}

    def _list_cast_subscriptions(self, arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            result = subscribe_service.list_cast_subscribe(CastSubscribePageParam(keyword=arguments.get('keyword'), status=self._parse_status(arguments.get('status')), page=arguments.get('page') or 1, page_size=min(arguments.get('page_size') or 10, 20)), db)
        return {'ok': True, 'data': result['data']}

    def _list_general_subscriptions(self, arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            result = subscribe_service.list_general_subscribe(
                GeneralSubscribePageParam(
                    keyword=arguments.get('keyword'),
                    status=self._parse_status(arguments.get('status')),
                    page=arguments.get('page') or 1,
                    page_size=min(arguments.get('page_size') or 10, 20),
                ),
                db,
            )
        return {'ok': True, 'data': result['data']}

    def _get_general_subscription_options(self, arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            result = subscribe_service.get_general_subscribe_options(
                db,
                publisher=arguments.get('publisher'),
                series=arguments.get('series'),
                producer=arguments.get('producer'),
                genres=arguments.get('genres'),
            )
        return {'ok': True, 'data': result.get('data') or {}}

    def _diagnose_subscriptions(self, arguments: dict[str, Any]) -> dict[str, Any]:
        stale_days = max(1, int(arguments.get('stale_days') or 30))
        limit = max(1, min(int(arguments.get('limit') or 5), 10))
        stale_cutoff = time.time() - stale_days * 86400

        with session_scope() as db:
            movie_rows = db.query(Subscribe, Movie).join(Movie, Movie.id == Subscribe.movie_id).all()
            cast_rows = db.query(CastSubscribe, Cast).join(Cast, Cast.id == CastSubscribe.cast_id).all()
            general_rows = db.query(GeneralSubscribe).all()
            download_logs = db.query(DownloadLog).all()
            preference_config = self._get_subscribe_preference_config(db)

        movie_status_summary = Counter()
        cast_status_summary = Counter()
        general_status_summary = Counter()
        recent_download_article_ids = set()
        recent_download_numbers = set()
        for log in download_logs:
            recent_download_article_ids.add(log.article_id)
        if recent_download_article_ids:
            articles = self._get_articles_by_ids(list(recent_download_article_ids))
            for article in articles:
                recent_download_numbers.update(extract_movie_numbers(article.title or ''))

        duplicate_movie_targets: list[dict[str, Any]] = []
        seen_movie_ids: set[int] = set()
        movie_without_filter: list[dict[str, Any]] = []
        stale_movie_subscriptions: list[dict[str, Any]] = []
        for subscribe, movie in movie_rows:
            movie_status_summary[str(subscribe.status or '')] += 1
            if subscribe.movie_id in seen_movie_ids:
                duplicate_movie_targets.append({
                    'subscribe_id': subscribe.id,
                    'number': movie.number,
                    'title': movie.cn_title or movie.title,
                    'status': subscribe.status,
                })
            else:
                seen_movie_ids.add(subscribe.movie_id)
            if subscribe.filter_id in [None, '']:
                movie_without_filter.append({
                    'subscribe_id': subscribe.id,
                    'number': movie.number,
                    'title': movie.cn_title or movie.title,
                    'status': subscribe.status,
                })
            if subscribe.status == SubscribeStatus.ACTIVE.value and movie.number and movie.number not in recent_download_numbers:
                update_time = subscribe.update_time or subscribe.create_time
                if update_time and update_time.timestamp() <= stale_cutoff:
                    stale_movie_subscriptions.append({
                        'subscribe_id': subscribe.id,
                        'number': movie.number,
                        'title': movie.cn_title or movie.title,
                        'status': subscribe.status,
                        'last_active_at': update_time.strftime('%Y-%m-%d %H:%M:%S'),
                    })

        stale_cast_subscriptions: list[dict[str, Any]] = []
        cast_without_filter: list[dict[str, Any]] = []
        for cast_subscribe, cast in cast_rows:
            cast_status_summary[str(cast_subscribe.status or '')] += 1
            if cast_subscribe.filter_id in [None, '']:
                cast_without_filter.append({
                    'cast_subscribe_id': cast_subscribe.id,
                    'display_name': self._cast_display_name(cast),
                    'status': cast_subscribe.status,
                })
            update_time = cast_subscribe.update_time or cast_subscribe.create_time
            if cast_subscribe.status == SubscribeStatus.ACTIVE.value and update_time and update_time.timestamp() <= stale_cutoff:
                stale_cast_subscriptions.append({
                    'cast_subscribe_id': cast_subscribe.id,
                    'display_name': self._cast_display_name(cast),
                    'status': cast_subscribe.status,
                    'last_active_at': update_time.strftime('%Y-%m-%d %H:%M:%S'),
                })

        general_without_conditions: list[dict[str, Any]] = []
        general_conflicting_preferences: list[dict[str, Any]] = []
        for general_subscribe in general_rows:
            general_status_summary[str(general_subscribe.status or '')] += 1
            if not any([
                general_subscribe.number_prefix,
                general_subscribe.publisher,
                general_subscribe.series,
                general_subscribe.producer,
                bool(general_subscribe.genres),
            ]):
                general_without_conditions.append({
                    'general_subscribe_id': general_subscribe.id,
                    'summary': self._general_subscription_summary(general_subscribe),
                    'status': general_subscribe.status,
                })
            if preference_config.get('exclude_vr') and not bool(general_subscribe.exclude_vr):
                general_conflicting_preferences.append({
                    'general_subscribe_id': general_subscribe.id,
                    'summary': self._general_subscription_summary(general_subscribe),
                    'status': general_subscribe.status,
                    'reason': '全局偏好已排除 VR，但该综合订阅未排除 VR',
                })

        return {
            'ok': True,
            'data': {
                'movie_total': len(movie_rows),
                'cast_total': len(cast_rows),
                'general_total': len(general_rows),
                'movie_status_summary': dict(movie_status_summary),
                'cast_status_summary': dict(cast_status_summary),
                'general_status_summary': dict(general_status_summary),
                'download_count': len(download_logs),
                'stale_days': stale_days,
                'duplicate_movie_targets': duplicate_movie_targets[:limit],
                'movie_without_filter': movie_without_filter[:limit],
                'cast_without_filter': cast_without_filter[:limit],
                'stale_movie_subscriptions': stale_movie_subscriptions[:limit],
                'stale_cast_subscriptions': stale_cast_subscriptions[:limit],
                'general_without_conditions': general_without_conditions[:limit],
                'general_conflicting_preferences': general_conflicting_preferences[:limit],
                'global_preferences': {
                    'exclude_vr': bool(preference_config.get('exclude_vr')),
                    'earliest_release_date': preference_config.get('earliest_release_date'),
                    'max_coactors': preference_config.get('max_coactors'),
                    'max_page': preference_config.get('max_page'),
                    'replace_max_page': preference_config.get('replace_max_page'),
                    'is_single': bool(preference_config.get('is_single')),
                },
            },
        }

    def _suggest_subscription_optimizations(self, arguments: dict[str, Any]) -> dict[str, Any]:
        diagnosis = self._diagnose_subscriptions(arguments)
        if not diagnosis.get('ok'):
            return diagnosis
        payload = diagnosis.get('data') or {}
        limit = max(1, min(int(arguments.get('limit') or 5), 10))
        suggestions: list[dict[str, Any]] = []

        for item in list(payload.get('duplicate_movie_targets') or [])[:limit]:
            suggestions.append({
                'category': '重复影片订阅',
                'severity': 'medium',
                'target_type': 'movie_subscription',
                'target_id': item.get('subscribe_id'),
                'title': f"检查影片订阅 #{item.get('subscribe_id')}",
                'reason': f"{item.get('number') or '-'} {item.get('title') or ''} 存在重复订阅风险。",
                'suggestion': '建议核对是否有重复目标，必要时生成清理计划。',
            })
        for item in list(payload.get('stale_movie_subscriptions') or [])[:limit]:
            suggestions.append({
                'category': '长期未命中影片订阅',
                'severity': 'medium',
                'target_type': 'movie_subscription',
                'target_id': item.get('subscribe_id'),
                'title': f"复查影片订阅 #{item.get('subscribe_id')}",
                'reason': f"订阅 {item.get('number') or '-'} 已超过 {payload.get('stale_days')} 天未见命中记录。",
                'suggestion': '建议检查过滤器、优先级或考虑暂停该订阅。',
            })
        for item in list(payload.get('stale_cast_subscriptions') or [])[:limit]:
            suggestions.append({
                'category': '长期未命中演员订阅',
                'severity': 'medium',
                'target_type': 'cast_subscription',
                'target_id': item.get('cast_subscribe_id'),
                'title': f"复查演员订阅 #{item.get('cast_subscribe_id')}",
                'reason': f"演员 {item.get('display_name') or '-'} 已超过 {payload.get('stale_days')} 天未见明显收益。",
                'suggestion': '建议收紧页数、调整最早日期，或先暂停观察。',
            })
        for item in list(payload.get('general_conflicting_preferences') or [])[:limit]:
            suggestions.append({
                'category': '综合订阅与全局偏好冲突',
                'severity': 'high',
                'target_type': 'general_subscription',
                'target_id': item.get('general_subscribe_id'),
                'title': f"修正综合订阅 #{item.get('general_subscribe_id')}",
                'reason': str(item.get('reason') or '该综合订阅与当前全局偏好存在冲突。'),
                'suggestion': '建议生成修改计划，使综合订阅条件与全局偏好保持一致。',
            })
        for item in list(payload.get('movie_without_filter') or [])[:limit]:
            suggestions.append({
                'category': '影片订阅缺少过滤器',
                'severity': 'low',
                'target_type': 'movie_subscription',
                'target_id': item.get('subscribe_id'),
                'title': f"补充影片订阅 #{item.get('subscribe_id')} 的过滤器",
                'reason': f"{item.get('number') or '-'} 当前未配置 filter，命中质量可能不稳定。",
                'suggestion': '建议补默认过滤器或生成统一修正规划。',
            })

        return {
            'ok': True,
            'data': {
                'diagnosis': payload,
                'items': suggestions[:limit],
            },
        }

    def _diagnose_subscription_cleanup_candidates(self, arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            result = subscribe_service.diagnose_subscription_cleanup_candidates(
                SubscribeCleanupDiagnosticParam(
                    include_inactive=bool(arguments.get('include_inactive')),
                    limit=max(1, min(int(arguments.get('limit') or 20), 100)),
                    candidate_types=self._unique_nonempty_strings(arguments.get('candidate_types') or []),
                    movie_id=arguments.get('movie_id'),
                    subscribe_id=arguments.get('subscribe_id'),
                    cast_subscribe_id=arguments.get('cast_subscribe_id'),
                    general_subscribe_id=arguments.get('general_subscribe_id'),
                ),
                db,
            )
        return {'ok': True, 'data': result.get('data') or {}}

    def _compare_subscription_targets(self, arguments: dict[str, Any]) -> dict[str, Any]:
        movie_numbers = self._unique_nonempty_strings(arguments.get('movie_numbers') or [])[:10]
        cast_keywords = self._unique_nonempty_strings(arguments.get('cast_keywords') or [])[:10]
        subscribe_ids = self._unique_ints(arguments.get('subscribe_ids'))[:10]
        cast_subscribe_ids = self._unique_ints(arguments.get('cast_subscribe_ids'))[:10]
        general_subscribe_ids = self._unique_ints(arguments.get('general_subscribe_ids'))[:10]
        if not any([movie_numbers, cast_keywords, subscribe_ids, cast_subscribe_ids, general_subscribe_ids]):
            return {'ok': False, 'message': '至少需要提供一种对比目标。'}

        movie_items = []
        if movie_numbers:
            movie_result = self._batch_search_movies_by_numbers({'movie_numbers': movie_numbers, 'network': False})
            for item in list((movie_result.get('data') or {}).get('items') or []):
                movie = item.get('movie') or {}
                movie_items.append({
                    'query': item.get('query'),
                    'matched': bool(item.get('matched')),
                    'movie_id': movie.get('movie_id') or movie.get('id'),
                    'number': movie.get('number') or item.get('query'),
                    'title': movie.get('cn_title') or movie.get('title') or movie.get('display_title') or '',
                    'status': movie.get('status') or 'released',
                    'subscribe_id': movie.get('subscribe_id'),
                    'in_library': bool(movie.get('in_library')),
                    'release_date': movie.get('release_date') or '',
                })

        cast_items = []
        if cast_keywords:
            cast_result = self._batch_search_casts({'keywords': cast_keywords, 'network': False})
            for item in list((cast_result.get('data') or {}).get('items') or []):
                cast = item.get('cast') or {}
                cast_data = cast.get('cast') if isinstance(cast.get('cast'), dict) else cast
                subscribe_data = cast.get('subscribe') if isinstance(cast.get('subscribe'), dict) else cast
                cast_items.append({
                    'query': item.get('query'),
                    'matched': bool(item.get('matched')),
                    'display_name': cast_data.get('display_name') or cast_data.get('cn_name') or cast_data.get('name') or item.get('query'),
                    'raw_name': cast_data.get('name') or '',
                    'cast_id': cast_data.get('cast_id') or cast_data.get('id'),
                    'cast_subscribe_id': subscribe_data.get('id') or subscribe_data.get('cast_subscribe_id'),
                    'status': subscribe_data.get('status') or ('active' if subscribe_data.get('id') else 'unsubscribed'),
                })

        with session_scope() as db:
            movie_subscription_items = [self._get_movie_subscription_details_by_id(subscribe_id, db) for subscribe_id in subscribe_ids]
            cast_subscription_items = [self._get_cast_subscription_details_by_id(cast_subscribe_id, db) for cast_subscribe_id in cast_subscribe_ids]
            general_subscription_items = [self._get_general_subscription_details(general_subscribe_id, db) for general_subscribe_id in general_subscribe_ids]

        movie_subscription_items = [item for item in movie_subscription_items if item]
        cast_subscription_items = [item for item in cast_subscription_items if item]
        general_subscription_items = [item for item in general_subscription_items if item]

        comparison_dimensions = []
        if movie_items:
            comparison_dimensions.append('影片状态/入库/订阅情况')
        if cast_items:
            comparison_dimensions.append('演员订阅状态')
        if movie_subscription_items or cast_subscription_items or general_subscription_items:
            comparison_dimensions.append('订阅配置差异(filter/priority/偏好)')

        return {
            'ok': True,
            'data': {
                'movie_items': movie_items,
                'cast_items': cast_items,
                'movie_subscription_items': movie_subscription_items,
                'cast_subscription_items': cast_subscription_items,
                'general_subscription_items': general_subscription_items,
                'comparison_dimensions': comparison_dimensions,
                'target_count': len(movie_items) + len(cast_items) + len(movie_subscription_items) + len(cast_subscription_items) + len(general_subscription_items),
            },
        }

    def _compare_analysis_snapshot(self, arguments: dict[str, Any]) -> dict[str, Any]:
        stale_days = max(1, int(arguments.get('stale_days') or 30))
        limit = max(1, min(int(arguments.get('limit') or 5), 10))
        report_period = arguments.get('report_period') or 'weekly'
        recent_limit = max(1, min(int(arguments.get('recent_limit') or 5), 10))
        include_inactive = bool(arguments.get('include_inactive'))

        diagnosis = self._diagnose_subscriptions({'stale_days': stale_days, 'limit': limit})
        cleanup = self._diagnose_subscription_cleanup_candidates({
            'include_inactive': include_inactive,
            'limit': limit,
        })
        report = self._summarize_subscription_report({'report_period': report_period})
        scheduler = self._inspect_scheduler_tasks({'recent_limit': recent_limit})

        diagnosis_data = diagnosis.get('data') or {}
        cleanup_data = cleanup.get('data') or {}
        report_data = report.get('data') or {}
        scheduler_data = scheduler.get('data') or {}
        cleanup_summary = cleanup_data.get('summary') or {}

        top_issues = []
        if diagnosis_data.get('duplicate_movie_targets'):
            top_issues.append(f"存在 {len(diagnosis_data.get('duplicate_movie_targets') or [])} 个影片重复订阅候选")
        if diagnosis_data.get('stale_movie_subscriptions'):
            top_issues.append(f"存在 {len(diagnosis_data.get('stale_movie_subscriptions') or [])} 个长期未命中影片订阅")
        if diagnosis_data.get('stale_cast_subscriptions'):
            top_issues.append(f"存在 {len(diagnosis_data.get('stale_cast_subscriptions') or [])} 个长期未命中演员订阅")
        if cleanup_summary.get('candidate_count'):
            top_issues.append(f"存在 {cleanup_summary.get('candidate_count')} 个订阅清理候选")
        if scheduler_data.get('recent_failed_tasks'):
            top_issues.append(f"最近有 {len(scheduler_data.get('recent_failed_tasks') or [])} 个失败调度任务")

        return {
            'ok': True,
            'data': {
                'diagnosis': diagnosis_data,
                'cleanup': cleanup_data,
                'report': report_data,
                'scheduler': scheduler_data,
                'top_issues': top_issues[:10],
                'summary': {
                    'movie_total': diagnosis_data.get('movie_total') or 0,
                    'cast_total': diagnosis_data.get('cast_total') or 0,
                    'general_total': diagnosis_data.get('general_total') or 0,
                    'cleanup_candidate_count': cleanup_summary.get('candidate_count') or 0,
                    'failed_task_count': len(scheduler_data.get('recent_failed_tasks') or []),
                    'report_period': report_data.get('report_period') or report_period,
                },
            },
        }

    def _explain_article_match(self, arguments: dict[str, Any]) -> dict[str, Any]:
        article_id = int(arguments.get('article_id'))
        with session_scope() as db:
            article = db.get(Article, article_id)
            if article is None:
                return {'ok': False, 'message': '文章不存在。'}
            article_data = self._article_summary(article)
            article_data['match_number'] = article.match_number or ''
            article_data['extracted_numbers'] = extract_movie_numbers(article.title or '')
            movie_candidates = []
            if article_data['extracted_numbers']:
                movies = db.query(Movie).filter(Movie.number.in_(article_data['extracted_numbers'])).all()
                movie_map = {movie.number: movie for movie in movies}
                subscribes = db.query(Subscribe).filter(Subscribe.movie_id.in_([movie.id for movie in movies])).all() if movies else []
                subscribe_map = {subscribe.movie_id: subscribe for subscribe in subscribes}
                for number in article_data['extracted_numbers']:
                    movie = movie_map.get(number)
                    if movie is None:
                        continue
                    subscribe = subscribe_map.get(movie.id)
                    reasons = []
                    if subscribe is not None:
                        reasons.append(f'匹配到影片订阅 #{subscribe.id}')
                        reasons.append(f'当前订阅状态为 {subscribe.status}')
                        if subscribe.pre_download_enabled:
                            reasons.append('该订阅开启了预下载')
                        else:
                            reasons.append('该订阅当前未开启预下载')
                    else:
                        reasons.append('匹配到影片番号，但当前没有对应影片订阅')
                    if movie.release_date:
                        reasons.append(f'影片发行日期 {movie.release_date.strftime("%Y-%m-%d")}')
                    movie_candidates.append({
                        'movie_id': movie.id,
                        'number': movie.number,
                        'title': movie.cn_title or movie.title,
                        'banner': movie.banner,
                        'subscribe_id': subscribe.id if subscribe else None,
                        'subscription_status': subscribe.status if subscribe else 'unsubscribed',
                        'reasons': reasons,
                    })

        explanation = []
        if movie_candidates:
            explanation.append('已根据文章标题中的番号定位到候选影片。')
        elif article_data['extracted_numbers']:
            explanation.append('文章标题中识别到了番号，但本地影片库里暂未找到对应影片。')
        else:
            explanation.append('文章标题中未识别到明确番号，当前更适合先搜索文章详情或补影片元数据。')

        return {
            'ok': True,
            'data': {
                'article': article_data,
                'movie_candidates': movie_candidates[:5],
                'explanation': explanation,
            },
        }

    def _summarize_subscription_report(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from app.scheduler.report_scheduler import REPORT_PERIODS, build_subscription_digest_text, normalize_report_period

        period = normalize_report_period(arguments.get('report_period') or 'weekly')
        config = REPORT_PERIODS[period]
        report_text = build_subscription_digest_text(config['days'], config['title'])
        highlight_lines = [line.strip() for line in report_text.splitlines() if line.strip().startswith('- ')][:8]
        return {
            'ok': True,
            'data': {
                'report_period': period,
                'title': config['title'],
                'days': config['days'],
                'summary_text': report_text,
                'highlights': highlight_lines,
            },
        }

    def _inspect_scheduler_tasks(self, arguments: dict[str, Any]) -> dict[str, Any]:
        recent_limit = max(1, min(int(arguments.get('recent_limit') or 5), 10))
        with session_scope() as db:
            task_rows = db.query(Task).order_by(Task.enable.desc(), Task.id.asc()).all()
            failed_logs = (
                db.query(TaskLog)
                .filter(TaskLog.success == False)
                .order_by(TaskLog.create_time.desc())
                .limit(recent_limit)
                .all()
            )

        func_items = []
        for item in FUNC_MAP[:20]:
            func_items.append({
                'func_name': item.get('func_name'),
                'func_label': item.get('func_label'),
                'required_args': [rule.get('key') for rule in (item.get('func_args_rule') or []) if rule.get('require') or rule.get('required')],
            })

        tasks = []
        for task in task_rows[:20]:
            tasks.append({
                'task_id': task.id,
                'task_name': task.task_name,
                'task_func': task.task_func,
                'task_cron': task.task_cron,
                'enable': bool(task.enable),
                'push_enable': bool(task.push_enable),
            })
        failed_items = []
        for row in failed_logs:
            failed_items.append({
                'task_name': row.task_name or row.task_func,
                'task_func': row.task_func,
                'error': str(row.error or row.execute_result or '').strip(),
                'create_time': row.create_time.strftime('%Y-%m-%d %H:%M:%S') if row.create_time else '',
            })
        return {
            'ok': True,
            'data': {
                'task_count': len(task_rows),
                'enabled_task_count': len([task for task in task_rows if task.enable]),
                'tasks': tasks,
                'recent_failed_tasks': failed_items,
                'scheduler_functions': func_items,
            },
        }

    def _subscribe_movie(self, arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            default_filter_id, default_priority_id = self._get_default_filter_priority_ids(db)
            filter_id = arguments.get('filter_id') if arguments.get('filter_id') is not None else default_filter_id
            priority_id = arguments.get('priority_id') if arguments.get('priority_id') is not None else default_priority_id
            result = subscribe_service.sub_movie(
                SubscribeParam(movie_id=arguments.get('movie_id'), filter_id=filter_id, priority_id=priority_id, inherit_pre_download_from_filter=True),
                db,
            )
            movie = db.get(Movie, arguments.get('movie_id'))
        return {'ok': True, 'data': {**(result.get('data') or {}), 'movie': self._movie_summary(movie)}, 'message': result.get('message')}

    def _batch_subscribe_movies(self, chat_id: str | int, arguments: dict[str, Any]) -> dict[str, Any]:
        movie_ids = self._unique_ints(arguments.get('movie_ids'))
        if not movie_ids:
            return {'ok': False, 'message': 'movie_ids 不能为空。'}
        with session_scope() as db:
            movies = db.query(Movie).filter(Movie.id.in_(movie_ids)).all()
        movie_map = {movie.id: movie for movie in movies}
        items = []
        for movie_id in movie_ids:
            movie = movie_map.get(movie_id)
            items.append({
                'movie_id': movie_id,
                'label': (movie.cn_title or movie.title or movie.number) if movie else str(movie_id),
                'movie': self._movie_summary(movie),
            })
        return self._store_pending_plan(
            chat_id,
            {
                'type': 'batch_subscribe_movies',
                'movie_ids': movie_ids,
                'items': items,
                'arguments': {
                    'filter_id': arguments.get('filter_id'),
                    'priority_id': arguments.get('priority_id'),
                },
            },
            message='已生成批量影片订阅计划，请先查看并确认后再执行。',
        )

    def _subscribe_cast(self, arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            default_filter_id, default_priority_id = self._get_default_filter_priority_ids(db)
            preferences = self._get_subscribe_preference_config(db)
            resolved_arguments = self._apply_subscribe_preference_defaults(
                arguments,
                preferences,
                fields=['max_coactors', 'max_page', 'replace_max_page', 'is_single', 'earliest_release_date', 'exclude_vr'],
            )
            filter_id = resolved_arguments.get('filter_id') if resolved_arguments.get('filter_id') is not None else default_filter_id
            priority_id = resolved_arguments.get('priority_id') if resolved_arguments.get('priority_id') is not None else default_priority_id
            result = subscribe_service.sub_cast(
                CastSubscribeParam(
                    cast_id=resolved_arguments.get('cast_id'),
                    max_coactors=resolved_arguments.get('max_coactors'),
                    max_page=resolved_arguments.get('max_page'),
                    replace_max_page=resolved_arguments.get('replace_max_page'),
                    is_single=bool(resolved_arguments.get('is_single', False)),
                    earliest_release_date=resolved_arguments.get('earliest_release_date'),
                    exclude_vr=bool(resolved_arguments.get('exclude_vr', False)),
                    filter_id=filter_id,
                    priority_id=priority_id,
                ),
                db,
            )
        return {'ok': True, 'data': result['data'], 'message': result.get('message')}

    def _batch_subscribe_casts(self, chat_id: str | int, arguments: dict[str, Any]) -> dict[str, Any]:
        cast_ids = self._unique_ints(arguments.get('cast_ids'))
        if not cast_ids:
            return {'ok': False, 'message': 'cast_ids 不能为空。'}
        with session_scope() as db:
            casts = db.query(Cast).filter(Cast.id.in_(cast_ids)).all()
        cast_map = {cast.id: cast for cast in casts}
        items = []
        for cast_id in cast_ids:
            cast = cast_map.get(cast_id)
            items.append({
                'cast_id': cast_id,
                'label': self._cast_display_name(cast) if cast else str(cast_id),
                'name': cast.name if cast else '',
                'cn_name': cast.cn_name if cast else '',
                'display_name': self._cast_display_name(cast),
                'avatar': cast.avatar if cast else '',
                'photo': cast.photo if cast else '',
            })
        return self._store_pending_plan(
            chat_id,
            {
                'type': 'batch_subscribe_casts',
                'cast_ids': cast_ids,
                'items': items,
                'arguments': {
                    'filter_id': arguments.get('filter_id'),
                    'priority_id': arguments.get('priority_id'),
                    'max_coactors': arguments.get('max_coactors'),
                    'max_page': arguments.get('max_page'),
                    'replace_max_page': arguments.get('replace_max_page'),
                    'is_single': arguments.get('is_single'),
                    'earliest_release_date': arguments.get('earliest_release_date'),
                    'exclude_vr': arguments.get('exclude_vr'),
                },
            },
            message='已生成批量演员订阅计划，请先查看并确认后再执行。',
        )

    def _subscribe_general(self, arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            default_filter_id, default_priority_id = self._get_default_filter_priority_ids(db)
            preferences = self._get_subscribe_preference_config(db)
            resolved_arguments = self._apply_subscribe_preference_defaults(
                arguments,
                preferences,
                fields=['max_coactors', 'earliest_release_date', 'exclude_vr'],
            )
            filter_id = resolved_arguments.get('filter_id') if resolved_arguments.get('filter_id') is not None else default_filter_id
            priority_id = resolved_arguments.get('priority_id') if resolved_arguments.get('priority_id') is not None else default_priority_id
            result = subscribe_service.sub_general(
                GeneralSubscribeParam(
                    number_prefix=resolved_arguments.get('number_prefix'),
                    publisher=resolved_arguments.get('publisher'),
                    series=resolved_arguments.get('series'),
                    producer=resolved_arguments.get('producer'),
                    genres=resolved_arguments.get('genres'),
                    max_coactors=resolved_arguments.get('max_coactors'),
                    earliest_release_date=resolved_arguments.get('earliest_release_date'),
                    exclude_vr=bool(resolved_arguments.get('exclude_vr', False)),
                    filter_id=filter_id,
                    priority_id=priority_id,
                ),
                db,
            )
        return {'ok': True, 'data': result['data'], 'message': result.get('message')}

    def _update_movie_subscription_status(self, arguments: dict[str, Any]) -> dict[str, Any]:
        action = arguments.get('action')
        subscribe_id = arguments.get('subscribe_id')
        with session_scope() as db:
            if action == 'pause':
                result = subscribe_service.pause_subscribe(subscribe_id, db)
            elif action == 'resume':
                result = subscribe_service.resume_subscribe(subscribe_id, db)
            elif action == 'cancel':
                result = subscribe_service.cancel_subscribe(subscribe_id, db)
            else:
                raise ValueError('不支持的影片订阅操作')
            details = self._get_movie_subscription_details_by_id(subscribe_id, db)
        return {'ok': True, 'message': result.get('message'), 'data': details}

    def _batch_update_movie_subscription_status(self, chat_id: str | int, arguments: dict[str, Any]) -> dict[str, Any]:
        subscribe_ids = self._unique_ints(arguments.get('subscribe_ids'))
        action = str(arguments.get('action') or '').strip().lower()
        if not subscribe_ids:
            return {'ok': False, 'message': 'subscribe_ids 不能为空。'}
        if action not in {'pause', 'resume', 'cancel'}:
            return {'ok': False, 'message': 'action 仅支持 pause、resume、cancel。'}
        with session_scope() as db:
            rows = db.query(Subscribe, Movie).join(Movie, Movie.id == Subscribe.movie_id, isouter=True).filter(Subscribe.id.in_(subscribe_ids)).all()
        row_map = {subscribe.id: (subscribe, movie) for subscribe, movie in rows}
        items = []
        for subscribe_id in subscribe_ids:
            subscribe, movie = row_map.get(subscribe_id, (None, None))
            items.append({
                'subscribe_id': subscribe_id,
                'label': (movie.cn_title or movie.title or movie.number) if movie else str(subscribe_id),
                'movie': self._movie_summary(movie),
                'status': getattr(subscribe, 'status', None),
            })
        return self._store_pending_plan(
            chat_id,
            {
                'type': 'batch_update_movie_subscription_status',
                'action': action,
                'subscribe_ids': subscribe_ids,
                'items': items,
                'arguments': {},
            },
            message='已生成批量影片订阅状态修改计划，请先查看并确认后再执行。',
        )

    def _update_cast_subscription_status(self, arguments: dict[str, Any]) -> dict[str, Any]:
        action = arguments.get('action')
        cast_subscribe_id = arguments.get('cast_subscribe_id')
        with session_scope() as db:
            if action == 'pause':
                result = subscribe_service.pause_cast_subscribe(cast_subscribe_id, db)
            elif action == 'resume':
                result = subscribe_service.resume_cast_subscribe(cast_subscribe_id, db)
            elif action == 'cancel':
                result = subscribe_service.cancel_cast_subscribe(cast_subscribe_id, db)
            else:
                raise ValueError('不支持的演员订阅操作')
            details = self._get_cast_subscription_details_by_id(cast_subscribe_id, db)
        return {'ok': True, 'message': result.get('message'), 'data': details}

    def _update_general_subscription_status(self, arguments: dict[str, Any]) -> dict[str, Any]:
        action = arguments.get('action')
        general_subscribe_id = arguments.get('general_subscribe_id')
        with session_scope() as db:
            if action == 'pause':
                result = subscribe_service.pause_general_subscribe(general_subscribe_id, db)
            elif action == 'resume':
                result = subscribe_service.resume_general_subscribe(general_subscribe_id, db)
            elif action == 'cancel':
                result = subscribe_service.cancel_general_subscribe(general_subscribe_id, db)
            else:
                raise ValueError('不支持的综合订阅操作')
            details = self._get_general_subscription_details(general_subscribe_id, db)
        return {'ok': True, 'message': result.get('message'), 'data': details}

    def _batch_update_subscription_statuses(self, chat_id: str | int, arguments: dict[str, Any]) -> dict[str, Any]:
        action = str(arguments.get('action') or '').strip().lower()
        subscribe_ids = self._unique_ints(arguments.get('subscribe_ids'))
        cast_subscribe_ids = self._unique_ints(arguments.get('cast_subscribe_ids'))
        general_subscribe_ids = self._unique_ints(arguments.get('general_subscribe_ids'))
        if action not in {'pause', 'resume', 'cancel'}:
            return {'ok': False, 'message': 'action 仅支持 pause、resume、cancel。'}
        if not (subscribe_ids or cast_subscribe_ids or general_subscribe_ids):
            return {'ok': False, 'message': '至少需要提供一类订阅 ID。'}

        items = []
        with session_scope() as db:
            for subscribe_id in subscribe_ids:
                details = self._get_movie_subscription_details_by_id(subscribe_id, db)
                items.append({
                    'subscription_type': 'movie',
                    'id': subscribe_id,
                    'subscribe_id': subscribe_id,
                    'label': details.get('display_title') or details.get('number') or str(subscribe_id),
                    'status': details.get('status') or '',
                    'missing': not bool(details),
                    **details,
                })
            for cast_subscribe_id in cast_subscribe_ids:
                details = self._get_cast_subscription_details_by_id(cast_subscribe_id, db)
                items.append({
                    'subscription_type': 'cast',
                    'id': cast_subscribe_id,
                    'cast_subscribe_id': cast_subscribe_id,
                    'label': details.get('display_name') or details.get('name') or str(cast_subscribe_id),
                    'status': details.get('status') or '',
                    'missing': not bool(details),
                    **details,
                })
            for general_subscribe_id in general_subscribe_ids:
                details = self._get_general_subscription_details(general_subscribe_id, db)
                items.append({
                    'subscription_type': 'general',
                    'id': general_subscribe_id,
                    'general_subscribe_id': general_subscribe_id,
                    'label': details.get('summary') or str(general_subscribe_id),
                    'status': details.get('status') or '',
                    'missing': not bool(details),
                    **details,
                })

        return self._store_pending_plan(
            chat_id,
            {
                'type': 'batch_update_subscription_statuses',
                'action': action,
                'subscribe_ids': subscribe_ids,
                'cast_subscribe_ids': cast_subscribe_ids,
                'general_subscribe_ids': general_subscribe_ids,
                'items': items,
            },
            message='已生成跨类型批量订阅状态计划，请先查看并确认后再执行。',
        )

    def _execute_movie_subscription_download(self, arguments: dict[str, Any]) -> dict[str, Any]:
        subscribe_id = int(arguments.get('subscribe_id'))
        with session_scope() as db:
            result = subscribe_service.execute_subscribe_download(subscribe_id, db)
            details = self._get_movie_subscription_details_by_id(subscribe_id, db)
        return {'ok': True, 'message': result.get('message'), 'data': {**details, **self._normalize_result(result.get('data') or {})}}

    def _update_movie_subscription(self, arguments: dict[str, Any]) -> dict[str, Any]:
        subscribe_id = int(arguments.get('subscribe_id'))
        with session_scope() as db:
            current = db.get(Subscribe, subscribe_id)
            if current is None:
                raise ValueError('Subscribe not found')
            result = subscribe_service.update_subscribe(
                SubscribeUpdateParam(
                    subscribe_id=subscribe_id,
                    filter_id=arguments.get('filter_id') if 'filter_id' in arguments else current.filter_id,
                    priority_id=arguments.get('priority_id') if 'priority_id' in arguments else current.priority_id,
                    pre_download_enabled=arguments.get('pre_download_enabled') if 'pre_download_enabled' in arguments else current.pre_download_enabled,
                ),
                db,
            )
            details = self._get_movie_subscription_details_by_id(subscribe_id, db)
        return {'ok': True, 'message': result.get('message'), 'data': details}

    def _update_cast_subscription(self, arguments: dict[str, Any]) -> dict[str, Any]:
        cast_subscribe_id = int(arguments.get('cast_subscribe_id'))
        with session_scope() as db:
            current = db.get(CastSubscribe, cast_subscribe_id)
            if current is None:
                raise ValueError('Cast subscribe not found')
            result = subscribe_service.update_cast_subscribe(
                CastSubscribeUpdateParam(
                    cast_subscribe_id=cast_subscribe_id,
                    max_coactors=arguments.get('max_coactors') if 'max_coactors' in arguments else current.max_coactors,
                    max_page=arguments.get('max_page') if 'max_page' in arguments else current.max_page,
                    replace_max_page=arguments.get('replace_max_page') if 'replace_max_page' in arguments else current.replace_max_page,
                    is_single=bool(arguments.get('is_single')) if 'is_single' in arguments else bool(current.is_single),
                    earliest_release_date=arguments.get('earliest_release_date') if 'earliest_release_date' in arguments else current.earliest_release_date,
                    exclude_vr=bool(arguments.get('exclude_vr')) if 'exclude_vr' in arguments else bool(current.exclude_vr),
                    filter_id=arguments.get('filter_id') if 'filter_id' in arguments else current.filter_id,
                    priority_id=arguments.get('priority_id') if 'priority_id' in arguments else current.priority_id,
                ),
                db,
            )
            details = self._get_cast_subscription_details_by_id(cast_subscribe_id, db)
        return {'ok': True, 'message': result.get('message'), 'data': details}

    def _update_general_subscription(self, arguments: dict[str, Any]) -> dict[str, Any]:
        general_subscribe_id = int(arguments.get('general_subscribe_id'))
        with session_scope() as db:
            current = db.get(GeneralSubscribe, general_subscribe_id)
            if current is None:
                raise ValueError('General subscribe not found')
            result = subscribe_service.update_general_subscribe(
                GeneralSubscribeUpdateParam(
                    general_subscribe_id=general_subscribe_id,
                    number_prefix=arguments.get('number_prefix') if 'number_prefix' in arguments else current.number_prefix,
                    publisher=arguments.get('publisher') if 'publisher' in arguments else current.publisher,
                    series=arguments.get('series') if 'series' in arguments else current.series,
                    producer=arguments.get('producer') if 'producer' in arguments else current.producer,
                    genres=arguments.get('genres') if 'genres' in arguments else list(current.genres or []),
                    max_coactors=arguments.get('max_coactors') if 'max_coactors' in arguments else current.max_coactors,
                    earliest_release_date=arguments.get('earliest_release_date') if 'earliest_release_date' in arguments else current.earliest_release_date,
                    exclude_vr=bool(arguments.get('exclude_vr')) if 'exclude_vr' in arguments else bool(current.exclude_vr),
                    filter_id=arguments.get('filter_id') if 'filter_id' in arguments else current.filter_id,
                    priority_id=arguments.get('priority_id') if 'priority_id' in arguments else current.priority_id,
                ),
                db,
            )
            details = self._get_general_subscription_details(general_subscribe_id, db)
        return {'ok': True, 'message': result.get('message'), 'data': details}

    def _batch_update_general_subscriptions(self, chat_id: str | int, arguments: dict[str, Any]) -> dict[str, Any]:
        general_subscribe_ids = self._unique_ints(arguments.get('general_subscribe_ids'))
        if not general_subscribe_ids:
            return {'ok': False, 'message': 'general_subscribe_ids 不能为空。'}
        patch = self._extract_general_subscription_patch(arguments)
        if not patch:
            return {'ok': False, 'message': '至少需要提供一个要修改的字段。'}
        with session_scope() as db:
            items = []
            for general_subscribe_id in general_subscribe_ids:
                details = self._get_general_subscription_details(general_subscribe_id, db)
                if not details:
                    items.append({
                        'general_subscribe_id': general_subscribe_id,
                        'label': str(general_subscribe_id),
                        'summary': '',
                        'status': '',
                        'missing': True,
                        'changes': [],
                    })
                    continue
                items.append({
                    **details,
                    'label': details.get('summary') or str(general_subscribe_id),
                    'changes': self._preview_general_subscription_changes(details, patch),
                })
        return self._store_pending_plan(
            chat_id,
            {
                'type': 'batch_update_general_subscriptions',
                'general_subscribe_ids': general_subscribe_ids,
                'patch': patch,
                'items': items,
            },
            message='已生成批量综合订阅修改计划，请先查看并确认后再执行。',
        )

    def _cleanup_general_subscriptions(self, chat_id: str | int, arguments: dict[str, Any]) -> dict[str, Any]:
        general_subscribe_ids = self._unique_ints(arguments.get('general_subscribe_ids'))
        if not general_subscribe_ids:
            return {'ok': False, 'message': 'general_subscribe_ids 不能为空。'}
        mode = str(arguments.get('mode') or 'dedup').strip().lower()
        if mode != 'dedup':
            return {'ok': False, 'message': 'mode 仅支持 dedup。'}
        keep_general_subscribe_id = arguments.get('keep_general_subscribe_id')
        try:
            keep_general_subscribe_id = int(keep_general_subscribe_id) if keep_general_subscribe_id is not None else None
        except (TypeError, ValueError):
            return {'ok': False, 'message': 'keep_general_subscribe_id 无效。'}

        with session_scope() as db:
            details_list = []
            for general_subscribe_id in general_subscribe_ids:
                details = self._get_general_subscription_details(general_subscribe_id, db)
                if details:
                    details_list.append(details)
            groups = self._build_general_subscription_cleanup_groups(details_list, keep_general_subscribe_id=keep_general_subscribe_id)
        if not groups:
            return {'ok': False, 'message': '未找到可清理的重复综合订阅。'}
        return self._store_pending_plan(
            chat_id,
            {
                'type': 'cleanup_general_subscriptions',
                'mode': mode,
                'groups': groups,
                'general_subscribe_ids': general_subscribe_ids,
                'keep_general_subscribe_id': keep_general_subscribe_id,
            },
            message='已生成综合订阅清理计划，请先查看并确认后再执行。',
        )

    def _extract_general_subscription_patch(self, arguments: dict[str, Any]) -> dict[str, Any]:
        patch: dict[str, Any] = {}
        for field in (
            'number_prefix',
            'publisher',
            'series',
            'producer',
            'genres',
            'max_coactors',
            'earliest_release_date',
            'exclude_vr',
            'filter_id',
            'priority_id',
        ):
            if field not in arguments:
                continue
            value = arguments.get(field)
            if field == 'genres':
                if value is None:
                    patch[field] = []
                else:
                    patch[field] = [str(item).strip() for item in value if str(item).strip()]
                continue
            patch[field] = value
        return patch

    def _preview_general_subscription_changes(self, details: dict[str, Any], patch: dict[str, Any]) -> list[dict[str, Any]]:
        changes = []
        for field, new_value in patch.items():
            old_value = details.get(field)
            if field == 'genres':
                old_value = list(old_value or [])
                new_value = list(new_value or [])
            if old_value == new_value:
                continue
            changes.append({
                'field': field,
                'old_value': old_value,
                'new_value': new_value,
                'old_text': self._format_general_subscription_field_value(field, old_value),
                'new_text': self._format_general_subscription_field_value(field, new_value),
            })
        return changes

    def _format_general_subscription_field_value(self, field: str, value: Any) -> str:
        if field == 'genres':
            values = [str(item).strip() for item in (value or []) if str(item).strip()]
            return '/'.join(values) if values else '未设置'
        if field == 'exclude_vr':
            return '是' if bool(value) else '否'
        if value in (None, '', []):
            return '未设置'
        return str(value)

    def _build_general_subscription_cleanup_groups(
        self,
        details_list: list[dict[str, Any]],
        *,
        keep_general_subscribe_id: int | None = None,
    ) -> list[dict[str, Any]]:
        groups_by_key: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        for details in details_list:
            normalized_key = (
                subscribe_service._normalize_general_subscribe_text(details.get('number_prefix'), uppercase=True),
                subscribe_service._normalize_general_subscribe_text(details.get('publisher')),
                subscribe_service._normalize_general_subscribe_text(details.get('series')),
                subscribe_service._normalize_general_subscribe_text(details.get('producer')),
                tuple(subscribe_service._normalize_general_subscribe_genres(details.get('genres')) or []),
            )
            groups_by_key.setdefault(normalized_key, []).append(details)

        result = []
        for normalized_key, items in groups_by_key.items():
            if len(items) < 2:
                continue
            keep_item = self._choose_general_subscription_keep_item(items, keep_general_subscribe_id)
            cancel_items = [item for item in items if item.get('general_subscribe_id') != keep_item.get('general_subscribe_id')]
            if not cancel_items:
                continue
            result.append({
                'normalized_match': {
                    'number_prefix': normalized_key[0],
                    'publisher': normalized_key[1],
                    'series': normalized_key[2],
                    'producer': normalized_key[3],
                    'genres': list(normalized_key[4]),
                },
                'reason': self._describe_general_subscription_duplicate_reason(normalized_key),
                'keep_item': {
                    **keep_item,
                    'label': keep_item.get('summary') or str(keep_item.get('general_subscribe_id')),
                },
                'cancel_items': [
                    {
                        **item,
                        'label': item.get('summary') or str(item.get('general_subscribe_id')),
                    }
                    for item in cancel_items
                ],
            })
        return result

    def _choose_general_subscription_keep_item(
        self,
        items: list[dict[str, Any]],
        keep_general_subscribe_id: int | None,
    ) -> dict[str, Any]:
        if keep_general_subscribe_id is not None:
            for item in items:
                if item.get('general_subscribe_id') == keep_general_subscribe_id:
                    return item

        def sort_key(item: dict[str, Any]) -> tuple[int, int, int]:
            is_active = 1 if item.get('status') == SubscribeStatus.ACTIVE.value else 0
            completeness = sum(
                1
                for field in (
                    'number_prefix',
                    'publisher',
                    'series',
                    'producer',
                    'genres',
                    'max_coactors',
                    'earliest_release_date',
                    'exclude_vr',
                    'filter_id',
                    'priority_id',
                )
                if item.get(field) not in (None, '', [])
            )
            return (-is_active, -completeness, int(item.get('general_subscribe_id') or 0))

        return sorted(items, key=sort_key)[0]

    def _describe_general_subscription_duplicate_reason(self, normalized_key: tuple[Any, ...]) -> str:
        labels = [
            ('番号前缀', normalized_key[0]),
            ('发行商', normalized_key[1]),
            ('系列', normalized_key[2]),
            ('制作商', normalized_key[3]),
            ('类型', '/'.join(normalized_key[4]) if normalized_key[4] else None),
        ]
        parts = [f'{label}={value}' for label, value in labels if value not in (None, '', [])]
        if not parts:
            return '这些综合订阅在归一化后条件完全一致。'
        return '这些综合订阅在归一化后条件完全一致：' + '；'.join(parts)

    def _batch_update_cast_subscription_status(self, chat_id: str | int, arguments: dict[str, Any]) -> dict[str, Any]:
        cast_subscribe_ids = self._unique_ints(arguments.get('cast_subscribe_ids'))
        action = str(arguments.get('action') or '').strip().lower()
        if not cast_subscribe_ids:
            return {'ok': False, 'message': 'cast_subscribe_ids 不能为空。'}
        if action not in {'pause', 'resume', 'cancel'}:
            return {'ok': False, 'message': 'action 仅支持 pause、resume、cancel。'}
        with session_scope() as db:
            rows = db.query(CastSubscribe, Cast).join(Cast, Cast.id == CastSubscribe.cast_id, isouter=True).filter(CastSubscribe.id.in_(cast_subscribe_ids)).all()
        row_map = {cast_subscribe.id: (cast_subscribe, cast) for cast_subscribe, cast in rows}
        items = []
        for cast_subscribe_id in cast_subscribe_ids:
            cast_subscribe, cast = row_map.get(cast_subscribe_id, (None, None))
            items.append({
                'cast_subscribe_id': cast_subscribe_id,
                'label': self._cast_display_name(cast) if cast else str(cast_subscribe_id),
                'name': cast.name if cast else '',
                'cn_name': cast.cn_name if cast else '',
                'display_name': self._cast_display_name(cast),
                'status': getattr(cast_subscribe, 'status', None),
            })
        return self._store_pending_plan(
            chat_id,
            {
                'type': 'batch_update_cast_subscription_status',
                'action': action,
                'cast_subscribe_ids': cast_subscribe_ids,
                'items': items,
                'arguments': {},
            },
            message='已生成批量演员订阅状态修改计划，请先查看并确认后再执行。',
        )

    def _get_subscription_report(self, arguments: dict[str, Any]) -> dict[str, Any]:
        status = self._parse_status(arguments.get('status'))
        with session_scope() as db:
            movie_query = db.query(Subscribe)
            cast_query = db.query(CastSubscribe)
            if status:
                movie_query = movie_query.filter(Subscribe.status == status.value)
                cast_query = cast_query.filter(CastSubscribe.status == status.value)
            movie_rows = movie_query.order_by(Subscribe.create_time.desc()).limit(10).all()
            cast_rows = cast_query.order_by(CastSubscribe.create_time.desc()).limit(10).all()
            movie_summary = self._count_by_status(db.query(Subscribe).all())
            cast_summary = self._count_by_status(db.query(CastSubscribe).all())
        return {'ok': True, 'data': {'movie_summary': movie_summary, 'cast_summary': cast_summary, 'recent_movie_subscriptions': [{'id': row.id, 'movie_id': row.movie_id, 'status': row.status, 'create_time': row.create_time.strftime('%Y-%m-%d %H:%M:%S') if row.create_time else ''} for row in movie_rows], 'recent_cast_subscriptions': [{'id': row.id, 'cast_id': row.cast_id, 'status': row.status, 'create_time': row.create_time.strftime('%Y-%m-%d %H:%M:%S') if row.create_time else ''} for row in cast_rows]}}

    def _count_by_status(self, rows: list[Any]) -> dict[str, int]:
        summary = {status.value: 0 for status in SubscribeStatus}
        for row in rows:
            status = getattr(row, 'status', None)
            if status in summary:
                summary[status] += 1
        return summary

    def _list_ranks(self) -> dict[str, Any]:
        with session_scope() as db:
            movie_rows = (
                db.query(RankMovie.rank_name, func.max(RankMovie.create_time).label('sync_time'))
                .group_by(RankMovie.rank_name)
                .order_by(RankMovie.rank_name.asc())
                .all()
            )
            cast_rows = (
                db.query(RankCast.rank_name, func.max(RankCast.create_time).label('sync_time'))
                .group_by(RankCast.rank_name)
                .order_by(RankCast.rank_name.asc())
                .all()
            )
        return {
            'ok': True,
            'data': {
                'movie_ranks': [
                    {
                        'rank_name': rank_name,
                        'sync_time': sync_time.strftime('%Y-%m-%d %H:%M:%S') if sync_time else '',
                    }
                    for rank_name, sync_time in movie_rows
                ],
                'cast_ranks': [
                    {
                        'rank_name': rank_name,
                        'sync_time': sync_time.strftime('%Y-%m-%d %H:%M:%S') if sync_time else '',
                    }
                    for rank_name, sync_time in cast_rows
                ],
            },
        }

    def _list_cast_ranks(self) -> dict[str, Any]:
        result = self._list_ranks()
        data = result.get('data') or {}
        return {
            'ok': True,
            'data': {
                'cast_ranks': data.get('cast_ranks') or [],
            },
        }

    def _list_movie_ranks(self) -> dict[str, Any]:
        result = self._list_ranks()
        data = result.get('data') or {}
        return {
            'ok': True,
            'data': {
                'movie_ranks': data.get('movie_ranks') or [],
            },
        }

    def _view_rank(self, arguments: dict[str, Any]) -> dict[str, Any]:
        rank_type = (arguments.get('rank_type') or '').strip().lower()
        rank_name = (arguments.get('rank_name') or '').strip()
        if not rank_name:
            raise ValueError('rank_name 不能为空')

        with session_scope() as db:
            if rank_type == 'movie':
                result = rank_service.rank_movie(db, rank_name)
            elif rank_type == 'cast':
                result = rank_service.rank_cast(db, rank_name)
            else:
                raise ValueError('rank_type 仅支持 movie 或 cast')
        return {'ok': True, 'data': self._normalize_result(result.get('data'))}

    def _view_cast_rank(self, arguments: dict[str, Any]) -> dict[str, Any]:
        rank_name = (arguments.get('rank_name') or '').strip()
        if not rank_name:
            raise ValueError('rank_name 不能为空')
        return self._view_rank({'rank_type': 'cast', 'rank_name': rank_name})

    def _view_movie_rank(self, arguments: dict[str, Any]) -> dict[str, Any]:
        rank_name = (arguments.get('rank_name') or '').strip()
        if not rank_name:
            raise ValueError('rank_name 不能为空')
        return self._view_rank({'rank_type': 'movie', 'rank_name': rank_name})

    def _share_cast_rank(self, arguments: dict[str, Any]) -> dict[str, Any]:
        rank_name = (arguments.get('rank_name') or '').strip()
        if not rank_name:
            raise ValueError('rank_name 不能为空')
        with session_scope() as db:
            result = rank_service.share_rank_casts(db, rank_name)
        return {'ok': True, 'data': self._normalize_result(result.get('data'))}

    def _analyze_movie_rank_frequency(self, arguments: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(arguments.get('limit') or 5), 20))
        rank_name_prefix = (arguments.get('rank_name_prefix') or '').strip()

        with session_scope() as db:
            latest_rank_map, counter, rank_name_by_movie_id = self._collect_rank_movie_frequency(db, rank_name_prefix)
            if not counter:
                return {'ok': False, 'message': '当前没有可分析的影片榜单数据。'}

            top_movie_ids = [movie_id for movie_id, _ in counter.most_common(limit)]
            movies = db.query(Movie).filter(Movie.id.in_(top_movie_ids)).all()
            movie_map = {movie.id: movie for movie in movies}

        items = []
        for movie_id, count in counter.most_common(limit):
            movie = movie_map.get(movie_id)
            if movie is None:
                continue
            items.append({
                'movie_id': movie.id,
                'number': movie.number,
                'title': movie.cn_title or movie.title,
                'rank_count': count,
                'rank_names': rank_name_by_movie_id.get(movie_id, []),
                'release_date': movie.release_date.strftime('%Y-%m-%d') if movie.release_date else '',
                'banner': movie.banner,
            })

        return {
            'ok': True,
            'data': {
                'rank_count': len(latest_rank_map),
                'items': items,
            },
        }

    def _analyze_movie_rank_cast_frequency(self, arguments: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(arguments.get('limit') or 20), 30))
        rank_name = (arguments.get('rank_name') or '').strip()
        rank_name_prefix = (arguments.get('rank_name_prefix') or '').strip()
        metric = str(arguments.get('metric') or 'appearance_count').strip().lower()
        if metric not in {'appearance_count', 'unique_movie_count'}:
            metric = 'appearance_count'

        with session_scope() as db:
            rank_query = db.query(RankMovie).order_by(RankMovie.rank_name.asc(), RankMovie.create_time.desc())
            if rank_name:
                rank_query = rank_query.filter(RankMovie.rank_name == rank_name)
            elif rank_name_prefix:
                rank_query = rank_query.filter(RankMovie.rank_name.ilike(f'{rank_name_prefix}%'))

            latest_rank_map: dict[str, RankMovie] = {}
            for rank in rank_query.all():
                latest_rank_map.setdefault(rank.rank_name, rank)
            if not latest_rank_map:
                return {'ok': False, 'message': '当前没有匹配的影片榜单数据。'}

            rank_movie_occurrences: list[tuple[int, str]] = []
            unique_movie_ids: list[int] = []
            seen_movie_ids: set[int] = set()
            movie_rank_names: defaultdict[int, set[str]] = defaultdict(set)
            for current_rank_name, current_rank in latest_rank_map.items():
                current_movie_ids = list(current_rank.movie_ids or [])
                for movie_id in current_movie_ids:
                    if movie_id is None:
                        continue
                    rank_movie_occurrences.append((movie_id, current_rank_name))
                    movie_rank_names[movie_id].add(current_rank_name)
                    if movie_id in seen_movie_ids:
                        continue
                    seen_movie_ids.add(movie_id)
                    unique_movie_ids.append(movie_id)

            if not rank_movie_occurrences:
                return {'ok': False, 'message': '当前匹配的影片榜单里没有影片数据。'}

            movies = db.query(Movie).filter(Movie.id.in_(unique_movie_ids)).all()
            movie_map = {movie.id: movie for movie in movies}
            cast_ids = {
                cast_id
                for movie in movies
                for cast_id in (movie.casts or [])
                if cast_id is not None
            }
            cast_map = rank_service._build_cast_map(db, cast_ids)

        appearance_counter = Counter()
        unique_movie_counter = Counter()
        movie_numbers_by_cast_id = defaultdict(list)
        rank_names_by_cast_id = defaultdict(set)

        for movie_id, current_rank_name in rank_movie_occurrences:
            movie = movie_map.get(movie_id)
            if movie is None:
                continue
            for cast_id in movie.casts or []:
                if cast_id is None:
                    continue
                appearance_counter[cast_id] += 1
                rank_names_by_cast_id[cast_id].add(current_rank_name)

        for movie_id in unique_movie_ids:
            movie = movie_map.get(movie_id)
            if movie is None:
                continue
            seen_cast_ids_in_movie: set[int] = set()
            for cast_id in movie.casts or []:
                if cast_id is None or cast_id in seen_cast_ids_in_movie:
                    continue
                seen_cast_ids_in_movie.add(cast_id)
                unique_movie_counter[cast_id] += 1
                rank_names_by_cast_id[cast_id].update(movie_rank_names.get(movie_id, set()))
                if movie.number:
                    movie_numbers_by_cast_id[cast_id].append(movie.number)

        counter = appearance_counter if metric == 'appearance_count' else unique_movie_counter
        top_cast_ids = [cast_id for cast_id, count in counter.most_common() if count > 0][:limit]
        if not top_cast_ids:
            return {'ok': False, 'message': '当前影片榜单里没有可统计的演员数据。'}

        items = []
        for cast_id in top_cast_ids:
            cast = cast_map.get(cast_id)
            if not cast:
                continue
            items.append({
                'cast_id': cast_id,
                'name': cast.get('name'),
                'cn_name': cast.get('cn_name'),
                'display_name': cast.get('cn_name') or cast.get('name'),
                'appearance_count': appearance_counter.get(cast_id, 0),
                'unique_movie_count': unique_movie_counter.get(cast_id, 0),
                'movie_numbers': movie_numbers_by_cast_id.get(cast_id, [])[:20],
                'rank_names': sorted(rank_names_by_cast_id.get(cast_id, set())),
                'subscribe': cast.get('subscribe'),
                'avatar': cast.get('avatar'),
                'photo': cast.get('photo'),
            })

        scope_rank_name = rank_name or ''
        return {
            'ok': True,
            'data': {
                'metric': metric,
                'rank_count': len(latest_rank_map),
                'rank_name': scope_rank_name,
                'rank_name_prefix': rank_name_prefix,
                'movie_count': len(rank_movie_occurrences),
                'unique_movie_count': len(unique_movie_ids),
                'items': items,
            },
        }

    def _recommend_movies_from_rank_frequency(self, arguments: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(arguments.get('limit') or 5), 20))
        rank_name_prefix = (arguments.get('rank_name_prefix') or '').strip()
        min_rank_count = max(1, int(arguments.get('min_rank_count') or 2))

        with session_scope() as db:
            latest_rank_map, counter, rank_name_by_movie_id = self._collect_rank_movie_frequency(db, rank_name_prefix)
            if not counter:
                return {'ok': False, 'message': '当前没有可分析的影片榜单数据。'}

            existing_movie_subscribe_map = {
                item.movie_id: item
                for item in db.query(Subscribe).all()
            }
            recommended_movie_ids = [
                movie_id
                for movie_id, count in counter.most_common()
                if count >= min_rank_count and movie_id not in existing_movie_subscribe_map
            ][:limit]
            if not recommended_movie_ids:
                return {'ok': False, 'message': '当前没有符合条件的影片订阅推荐。'}

            movies = db.query(Movie).filter(Movie.id.in_(recommended_movie_ids)).all()
            movie_map = {movie.id: movie for movie in movies}

        items = []
        for movie_id in recommended_movie_ids:
            movie = movie_map.get(movie_id)
            if movie is None:
                continue
            items.append({
                'movie_id': movie.id,
                'number': movie.number,
                'title': movie.cn_title or movie.title,
                'rank_count': counter[movie_id],
                'rank_names': rank_name_by_movie_id.get(movie_id, []),
                'release_date': movie.release_date.strftime('%Y-%m-%d') if movie.release_date else '',
                'banner': movie.banner,
            })

        return {
            'ok': True,
            'data': {
                'rank_count': len(latest_rank_map),
                'min_rank_count': min_rank_count,
                'items': items,
            },
        }

    def _recommend_and_subscribe_movies_from_rank_frequency(self, arguments: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(arguments.get('limit') or 5), 20))
        rank_name_prefix = (arguments.get('rank_name_prefix') or '').strip()
        min_rank_count = max(1, int(arguments.get('min_rank_count') or 2))

        with session_scope() as db:
            latest_rank_map, counter, rank_name_by_movie_id = self._collect_rank_movie_frequency(db, rank_name_prefix)
            if not counter:
                return {'ok': False, 'message': '当前没有可分析的影片榜单数据。'}

            existing_movie_subscribe_map = {
                item.movie_id: item
                for item in db.query(Subscribe).all()
            }
            recommended_movie_ids = [
                movie_id
                for movie_id, count in counter.most_common()
                if count >= min_rank_count and movie_id not in existing_movie_subscribe_map
            ][:limit]
            if not recommended_movie_ids:
                return {'ok': False, 'message': '当前没有符合条件的影片订阅推荐。'}

            movies = db.query(Movie).filter(Movie.id.in_(recommended_movie_ids)).all()
            movie_map = {movie.id: movie for movie in movies}
            default_filter_id, default_priority_id = self._get_default_filter_priority_ids(db)
            filter_id = arguments.get('filter_id') if arguments.get('filter_id') is not None else default_filter_id
            priority_id = arguments.get('priority_id') if arguments.get('priority_id') is not None else default_priority_id

            created_items = []
            failed_items = []
            for movie_id in recommended_movie_ids:
                movie = movie_map.get(movie_id)
                if movie is None:
                    failed_items.append({'movie_id': movie_id, 'reason': '影片不存在'})
                    continue
                try:
                    result = subscribe_service.sub_movie(
                        SubscribeParam(movie_id=movie_id, filter_id=filter_id, priority_id=priority_id, inherit_pre_download_from_filter=True),
                        db,
                    )
                    created_items.append({
                        'movie_id': movie.id,
                        'subscribe_id': (result.get('data') or {}).get('subscribe_id'),
                        'number': movie.number,
                        'title': movie.cn_title or movie.title,
                        'rank_count': counter[movie_id],
                        'rank_names': rank_name_by_movie_id.get(movie_id, []),
                        'release_date': movie.release_date.strftime('%Y-%m-%d') if movie.release_date else '',
                        'banner': movie.banner,
                    })
                except Exception as exc:
                    failed_items.append({
                        'movie_id': movie.id,
                        'number': movie.number,
                        'title': movie.cn_title or movie.title,
                        'reason': str(exc),
                    })

        return {
            'ok': True,
            'data': {
                'rank_count': len(latest_rank_map),
                'min_rank_count': min_rank_count,
                'requested_limit': limit,
                'used_filter_id': filter_id,
                'used_priority_id': priority_id,
                'created_count': len(created_items),
                'failed_count': len(failed_items),
                'items': created_items,
                'failed_items': failed_items,
            },
            'message': '已完成影片订阅创建。' if created_items else '没有成功创建任何影片订阅。',
        }

    def _collect_rank_movie_frequency(self, db, rank_name_prefix: str = ''):
        rank_query = db.query(RankMovie).order_by(RankMovie.rank_name.asc(), RankMovie.create_time.desc())
        if rank_name_prefix:
            rank_query = rank_query.filter(RankMovie.rank_name.ilike(f'{rank_name_prefix}%'))

        latest_rank_map = {}
        for rank in rank_query.all():
            latest_rank_map.setdefault(rank.rank_name, rank)

        counter = Counter()
        rank_name_by_movie_id = defaultdict(list)
        for rank in latest_rank_map.values():
            for movie_id in rank.movie_ids or []:
                if movie_id is None:
                    continue
                counter[movie_id] += 1
                rank_name_by_movie_id[movie_id].append(rank.rank_name)

        return latest_rank_map, counter, rank_name_by_movie_id

    def _generate_subscription_plan(self, chat_id: str | int, arguments: dict[str, Any]) -> dict[str, Any]:
        movie_limit = max(1, min(int(arguments.get('movie_limit') or 5), 20))
        movie_rank_name_prefix = (arguments.get('movie_rank_name_prefix') or '').strip()
        movie_min_rank_count = max(1, int(arguments.get('movie_min_rank_count') or 2))
        cast_limit = max(1, min(int(arguments.get('cast_limit') or 5), 20))
        cast_min_movie_count = max(1, int(arguments.get('cast_min_movie_count') or 2))

        with session_scope() as db:
            latest_rank_map, movie_counter, rank_name_by_movie_id = self._collect_rank_movie_frequency(db, movie_rank_name_prefix)
            _, cast_counter, movie_numbers_by_cast_id = self._collect_completed_movie_cast_stats(db)
            existing_movie_subscribe_map = {item.movie_id: item for item in db.query(Subscribe).all()}
            existing_cast_subscribe_map = {item.cast_id: item for item in db.query(CastSubscribe).all()}

            movie_candidate_ids = [
                movie_id
                for movie_id, count in movie_counter.most_common()
                if count >= movie_min_rank_count and movie_id not in existing_movie_subscribe_map
            ][:movie_limit]
            cast_candidate_ids = [
                cast_id
                for cast_id, count in cast_counter.most_common()
                if count >= cast_min_movie_count and cast_id not in existing_cast_subscribe_map
            ][:cast_limit]

            movies = db.query(Movie).filter(Movie.id.in_(movie_candidate_ids)).all() if movie_candidate_ids else []
            casts = db.query(Cast).filter(Cast.id.in_(cast_candidate_ids)).all() if cast_candidate_ids else []
            movie_map = {movie.id: movie for movie in movies}
            cast_map = {cast.id: cast for cast in casts}

        movie_items = []
        for movie_id in movie_candidate_ids:
            movie = movie_map.get(movie_id)
            if movie is None:
                continue
            movie_items.append({
                'movie_id': movie.id,
                'number': movie.number,
                'title': movie.cn_title or movie.title,
                'rank_count': movie_counter[movie_id],
                'rank_names': rank_name_by_movie_id.get(movie_id, []),
                'release_date': movie.release_date.strftime('%Y-%m-%d') if movie.release_date else '',
                'banner': movie.banner,
            })

        cast_items = []
        for cast_id in cast_candidate_ids:
            cast = cast_map.get(cast_id)
            if cast is None:
                continue
            cast_items.append({
                'cast_id': cast.id,
                'name': cast.name,
                'cn_name': cast.cn_name,
                'display_name': cast.cn_name or cast.name,
                'movie_count': cast_counter[cast_id],
                'movie_numbers': movie_numbers_by_cast_id.get(cast_id, [])[:20],
                'avatar': cast.avatar,
                'photo': cast.photo,
            })

        return self._store_pending_plan(
            chat_id,
            {
                'type': 'recommend_subscription_plan',
                'summary': '基于榜单和已完成订阅生成的候选订阅计划',
                'readonly': False,
                'why': '用户要求生成订阅候选并等待确认后再执行。',
                'movie_candidates': movie_items,
                'cast_candidates': cast_items,
                'movie_min_rank_count': movie_min_rank_count,
                'cast_min_movie_count': cast_min_movie_count,
                'movie_rank_count': len(latest_rank_map),
            },
            message='已生成候选订阅计划，请先查看并确认后再执行。',
        )

    def _generate_action_plan_from_analysis(self, chat_id: str | int, arguments: dict[str, Any]) -> dict[str, Any]:
        stale_days = max(1, int(arguments.get('stale_days') or 30))
        limit = max(1, min(int(arguments.get('limit') or 5), 10))
        report_period = str(arguments.get('report_period') or 'weekly').strip() or 'weekly'
        recent_limit = max(1, min(int(arguments.get('recent_limit') or 5), 10))
        include_inactive = bool(arguments.get('include_inactive'))
        requested_plan_type = str(arguments.get('plan_type') or '').strip()

        snapshot_result = self._compare_analysis_snapshot({
            'stale_days': stale_days,
            'limit': limit,
            'report_period': report_period,
            'recent_limit': recent_limit,
            'include_inactive': include_inactive,
        })
        snapshot = snapshot_result.get('data') or {}
        summary = snapshot.get('summary') or {}
        diagnosis = snapshot.get('diagnosis') or {}
        cleanup = snapshot.get('cleanup') or {}
        scheduler = snapshot.get('scheduler') or {}
        plan_type = requested_plan_type or self._infer_action_plan_type(snapshot)

        if plan_type == 'subscription_optimization_plan':
            movie_candidates = list(diagnosis.get('stale_movie_subscriptions') or [])[:limit]
            cast_candidates = list(diagnosis.get('stale_cast_subscriptions') or [])[:limit]
            steps = []
            actions = []
            if movie_candidates:
                steps.append(f'复核 {len(movie_candidates)} 个长期未命中的影片订阅')
                actions.append({'type': 'review_movie_subscriptions', 'items': movie_candidates})
            if cast_candidates:
                steps.append(f'复核 {len(cast_candidates)} 个长期未命中的演员订阅')
                actions.append({'type': 'review_cast_subscriptions', 'items': cast_candidates})
            if int(summary.get('failed_task_count') or 0) > 0:
                steps.append(f"补查 {int(summary.get('failed_task_count') or 0)} 个失败调度任务是否影响订阅收益")
            if not steps:
                steps.append('当前未发现明显的长期未命中订阅，建议先保持现状并继续观察。')
            return self._store_pending_plan(
                chat_id,
                {
                    'type': plan_type,
                    'summary': '根据订阅诊断结果生成的优化复核计划',
                    'readonly': True,
                    'why': '优先把长期未命中和低收益订阅作为处理起点。',
                    'steps': steps,
                    'actions': actions,
                    'arguments': {
                        'stale_days': stale_days,
                        'limit': limit,
                        'report_period': report_period,
                        'recent_limit': recent_limit,
                        'include_inactive': include_inactive,
                    },
                    'source_tool': 'compare_analysis_snapshot',
                    'snapshot': snapshot,
                },
                message='已生成待确认的优化行动计划，请先查看。',
            )

        if plan_type == 'subscription_cleanup_review_plan':
            cleanup_data = cleanup
            items = list(cleanup_data.get('items') or [])[:limit]
            steps = []
            actions = []
            if items:
                steps.append(f'逐项复核 {len(items)} 个订阅清理候选，确认是否存在重复覆盖或配置分歧')
                actions.append({'type': 'review_cleanup_candidates', 'items': items})
            if int(summary.get('failed_task_count') or 0) > 0:
                steps.append('同时检查失败调度任务是否与重复覆盖或配置分歧有关')
            if not steps:
                steps.append('当前没有明显清理候选，可暂不处理。')
            return self._store_pending_plan(
                chat_id,
                {
                    'type': plan_type,
                    'summary': '根据清理诊断结果生成的复核计划',
                    'readonly': True,
                    'why': '先人工确认清理候选，再决定后续是否做真实写操作。',
                    'steps': steps,
                    'actions': actions,
                    'arguments': {
                        'limit': limit,
                        'include_inactive': include_inactive,
                    },
                    'source_tool': 'compare_analysis_snapshot',
                    'snapshot': snapshot,
                },
                message='已生成待确认的清理复核计划，请先查看。',
            )

        top_issues = list(snapshot.get('top_issues') or [])[:limit]
        failed_tasks = list(scheduler.get('recent_failed_tasks') or [])[:limit]
        steps = []
        if top_issues:
            steps.extend(f'确认问题：{item}' for item in top_issues)
        if failed_tasks:
            steps.append(f'检查最近 {len(failed_tasks)} 个失败调度任务的报错原因')
        report = snapshot.get('report') or {}
        highlights = [str(item).strip() for item in (report.get('highlights') or []) if str(item).strip()]
        if highlights:
            steps.append('结合报表摘要确认近期是否需要调整订阅策略')
        if not steps:
            steps.append('当前没有明显异常，建议继续观察。')
        return self._store_pending_plan(
            chat_id,
            {
                'type': 'analysis_followup_plan',
                'summary': '根据综合分析快照整理的后续检查计划',
                'readonly': True,
                'why': '把分析结果转成可逐项确认的检查清单。',
                'steps': steps,
                'actions': [
                    {'type': 'review_top_issues', 'items': top_issues},
                    {'type': 'review_failed_tasks', 'items': failed_tasks},
                    {'type': 'review_report_highlights', 'items': highlights[:limit]},
                ],
                'arguments': {
                    'stale_days': stale_days,
                    'limit': limit,
                    'report_period': report_period,
                    'recent_limit': recent_limit,
                    'include_inactive': include_inactive,
                },
                'source_tool': 'compare_analysis_snapshot',
                'snapshot': snapshot,
            },
            message='已生成待确认的分析后续计划，请先查看。',
        )

    def _infer_action_plan_type(self, snapshot: dict[str, Any]) -> str:
        payload = snapshot if isinstance(snapshot, dict) else {}
        summary = payload.get('summary') or {}
        diagnosis = payload.get('diagnosis') or {}
        scheduler = payload.get('scheduler') or {}
        cleanup_candidate_count = int(summary.get('cleanup_candidate_count') or 0)
        stale_movie_count = len(diagnosis.get('stale_movie_subscriptions') or [])
        stale_cast_count = len(diagnosis.get('stale_cast_subscriptions') or [])
        failed_task_count = len(scheduler.get('recent_failed_tasks') or [])

        if cleanup_candidate_count > 0:
            return 'subscription_cleanup_review_plan'
        if stale_movie_count > 0 or stale_cast_count > 0:
            return 'subscription_optimization_plan'
        if failed_task_count > 0:
            return 'analysis_followup_plan'
        return 'analysis_followup_plan'

    def _view_pending_action_plan(self, chat_id: str | int) -> dict[str, Any]:
        return self._view_pending_plan(chat_id)

    def _execute_pending_action_plan(self, chat_id: str | int, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._execute_pending_plan(chat_id, arguments)

    def _discard_pending_action_plan(self, chat_id: str | int) -> dict[str, Any]:
        return self._discard_pending_plan(chat_id)

    def _review_subscription_cleanup_candidates(self, chat_id: str | int, arguments: dict[str, Any]) -> dict[str, Any]:
        diagnosis = self._diagnose_subscription_cleanup_candidates(arguments)
        if not diagnosis.get('ok'):
            return diagnosis
        payload = diagnosis.get('data') or {}
        items = [
            item for item in list(payload.get('items') or [])
            if str(item.get('candidate_type') or '').strip() == 'general_duplicate_signature'
        ]
        if not items:
            return {'ok': False, 'message': '当前没有适合生成综合订阅去重复核包的候选项。'}

        general_subscribe_ids: list[int] = []
        seen_ids: set[int] = set()
        steps: list[str] = []
        for item in items:
            general_items = list(((item.get('sources') or {}).get('general_subscribes') or []))
            ids = []
            for entry in general_items:
                raw_id = entry.get('id')
                if raw_id in [None, '']:
                    continue
                try:
                    general_id = int(raw_id)
                except (TypeError, ValueError):
                    continue
                ids.append(general_id)
                if general_id in seen_ids:
                    continue
                seen_ids.add(general_id)
                general_subscribe_ids.append(general_id)
            signature = item.get('signature') or {}
            signature_parts = []
            if signature.get('number_prefix'):
                signature_parts.append(f"番号前缀={signature.get('number_prefix')}")
            if signature.get('publisher'):
                signature_parts.append(f"发行商={signature.get('publisher')}")
            if signature.get('series'):
                signature_parts.append(f"系列={signature.get('series')}")
            if signature.get('producer'):
                signature_parts.append(f"制作商={signature.get('producer')}")
            genres = [str(value).strip() for value in (signature.get('genres') or []) if str(value).strip()]
            if genres:
                signature_parts.append('类型=' + '/'.join(genres[:4]))
            steps.append(
                f"复核重复组（{len(ids)} 条综合订阅）：{'；'.join(signature_parts) if signature_parts else '归一化条件一致'}"
            )

        review = {
            'type': 'subscription_cleanup_review',
            'summary': f'基于 {len(items)} 个重复综合订阅候选生成的复核包',
            'why': '先人工确认重复综合订阅分组，再生成待确认去重计划。',
            'steps': steps,
            'items': items,
            'general_subscribe_ids': general_subscribe_ids,
            'source_tool': 'diagnose_subscription_cleanup_candidates',
            'arguments': {
                'include_inactive': bool(arguments.get('include_inactive')),
                'limit': max(1, min(int(arguments.get('limit') or 10), 20)),
                'candidate_types': self._unique_nonempty_strings(arguments.get('candidate_types') or []),
                'movie_id': arguments.get('movie_id'),
                'subscribe_id': arguments.get('subscribe_id'),
                'cast_subscribe_id': arguments.get('cast_subscribe_id'),
                'general_subscribe_id': arguments.get('general_subscribe_id'),
            },
        }
        return self._store_pending_review(chat_id, review, message='已生成待确认的清理复核包，请先查看。')

    def _view_pending_review(self, chat_id: str | int) -> dict[str, Any]:
        review = self._pending_reviews.get(chat_id)
        if not review:
            return {'ok': False, 'message': '当前没有待确认的复核包。'}
        return {'ok': True, 'data': review}

    def _generate_plan_from_pending_review(self, chat_id: str | int) -> dict[str, Any]:
        review = self._pending_reviews.get(chat_id)
        if not review:
            return {'ok': False, 'message': '当前没有待确认的复核包。'}
        review_type = str(review.get('type') or '').strip()
        if review_type == 'subscription_cleanup_review':
            result = self._cleanup_general_subscriptions(
                chat_id,
                {
                    'general_subscribe_ids': list(review.get('general_subscribe_ids') or []),
                    'mode': 'dedup',
                },
            )
            if result.get('ok'):
                self._pending_reviews.pop(chat_id, None)
            return result
        return {'ok': False, 'message': '当前复核包类型暂不支持生成计划。'}

    def _discard_pending_review(self, chat_id: str | int) -> dict[str, Any]:
        if chat_id not in self._pending_reviews:
            return {'ok': False, 'message': '当前没有待确认的复核包。'}
        self._pending_reviews.pop(chat_id, None)
        return {'ok': True, 'message': '已丢弃当前待确认的复核包。'}

    def _view_pending_subscription_plan(self, chat_id: str | int) -> dict[str, Any]:
        return self._view_pending_plan(chat_id)

    def _execute_pending_subscription_plan(self, chat_id: str | int, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._execute_pending_plan(chat_id, arguments)

    def _discard_pending_subscription_plan(self, chat_id: str | int) -> dict[str, Any]:
        return self._discard_pending_plan(chat_id)

    def _view_pending_plan(self, chat_id: str | int) -> dict[str, Any]:
        plan = self._pending_plans.get(chat_id)
        if not plan:
            return {'ok': False, 'message': '当前没有待确认的计划。'}
        return {'ok': True, 'data': plan}

    def _execute_pending_plan(self, chat_id: str | int, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        plan = self._pending_plans.get(chat_id)
        if not plan:
            return {'ok': False, 'message': '当前没有待确认的计划。'}

        arguments = arguments or {}
        plan_type = str(plan.get('type') or 'recommend_subscription_plan').strip()
        if plan_type == 'recommend_subscription_plan':
            result = self._execute_recommend_subscription_plan(plan, arguments)
        elif plan_type == 'batch_subscribe_movies':
            result = self._execute_batch_subscribe_movies_plan(plan, arguments)
        elif plan_type == 'batch_subscribe_casts':
            result = self._execute_batch_subscribe_casts_plan(plan, arguments)
        elif plan_type == 'batch_update_movie_subscription_status':
            result = self._execute_batch_update_movie_subscription_status_plan(plan)
        elif plan_type == 'batch_update_cast_subscription_status':
            result = self._execute_batch_update_cast_subscription_status_plan(plan)
        elif plan_type == 'batch_update_subscription_statuses':
            result = self._execute_batch_update_subscription_statuses_plan(plan)
        elif plan_type == 'batch_update_general_subscriptions':
            result = self._execute_batch_update_general_subscriptions_plan(plan)
        elif plan_type == 'cleanup_general_subscriptions':
            result = self._execute_cleanup_general_subscriptions_plan(plan)
        elif plan_type in {'subscription_optimization_plan', 'subscription_cleanup_review_plan', 'analysis_followup_plan'}:
            result = {
                'ok': True,
                'message': '已确认当前行动计划。该计划为只读检查清单，不会执行写操作。',
                'data': {
                    'plan_type': plan_type,
                    'readonly': True,
                    'summary': plan.get('summary') or '',
                    'steps': list(plan.get('steps') or []),
                    'actions': list(plan.get('actions') or []),
                },
            }
        else:
            return {'ok': False, 'message': '当前待确认计划类型不受支持。'}

        self._pending_plans.pop(chat_id, None)
        return result

    def _discard_pending_plan(self, chat_id: str | int) -> dict[str, Any]:
        if chat_id not in self._pending_plans:
            return {'ok': False, 'message': '当前没有待确认的计划。'}
        self._pending_plans.pop(chat_id, None)
        return {'ok': True, 'message': '已丢弃当前待确认的计划。'}

    def _store_pending_plan(self, chat_id: str | int, plan: dict[str, Any], *, message: str) -> dict[str, Any]:
        normalized_plan = dict(plan or {})
        normalized_plan.setdefault('summary', '')
        normalized_plan.setdefault('readonly', False)
        normalized_plan.setdefault('why', '')
        normalized_plan.setdefault('steps', [])
        normalized_plan.setdefault('actions', [])
        normalized_plan.setdefault('arguments', {})
        normalized_plan.setdefault('source_tool', '')
        self._pending_plans[chat_id] = normalized_plan
        return {'ok': True, 'message': message, 'data': normalized_plan}

    def _store_pending_review(self, chat_id: str | int, review: dict[str, Any], *, message: str) -> dict[str, Any]:
        normalized_review = dict(review or {})
        normalized_review.setdefault('summary', '')
        normalized_review.setdefault('why', '')
        normalized_review.setdefault('steps', [])
        normalized_review.setdefault('items', [])
        normalized_review.setdefault('arguments', {})
        normalized_review.setdefault('source_tool', '')
        self._pending_reviews[chat_id] = normalized_review
        return {'ok': True, 'message': message, 'data': normalized_review}

    def _execute_recommend_subscription_plan(self, plan: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            default_filter_id, default_priority_id = self._get_default_filter_priority_ids(db)
            preferences = self._get_subscribe_preference_config(db)
            resolved_arguments = self._apply_subscribe_preference_defaults(
                {**(plan.get('arguments') or {}), **(arguments or {})},
                preferences,
                fields=['max_coactors', 'max_page', 'replace_max_page', 'is_single', 'earliest_release_date', 'exclude_vr'],
            )
            filter_id = resolved_arguments.get('filter_id') if resolved_arguments.get('filter_id') is not None else default_filter_id
            priority_id = resolved_arguments.get('priority_id') if resolved_arguments.get('priority_id') is not None else default_priority_id
            movie_created_items = []
            cast_created_items = []
            failed_items = []

            for item in plan.get('movie_candidates') or []:
                try:
                    result = subscribe_service.sub_movie(
                        SubscribeParam(movie_id=item['movie_id'], filter_id=filter_id, priority_id=priority_id, inherit_pre_download_from_filter=True),
                        db,
                    )
                    movie_created_items.append({
                        **item,
                        'subscribe_id': (result.get('data') or {}).get('subscribe_id'),
                    })
                except Exception as exc:
                    failed_items.append({'type': 'movie', 'id': item['movie_id'], 'label': item.get('number') or item.get('title'), 'reason': str(exc)})

            for item in plan.get('cast_candidates') or []:
                try:
                    result = subscribe_service.sub_cast(
                        CastSubscribeParam(
                            cast_id=item['cast_id'],
                            max_coactors=resolved_arguments.get('max_coactors'),
                            max_page=resolved_arguments.get('max_page'),
                            replace_max_page=resolved_arguments.get('replace_max_page'),
                            is_single=bool(resolved_arguments.get('is_single', False)),
                            earliest_release_date=resolved_arguments.get('earliest_release_date'),
                            exclude_vr=bool(resolved_arguments.get('exclude_vr', False)),
                            filter_id=filter_id,
                            priority_id=priority_id,
                        ),
                        db,
                    )
                    cast_created_items.append({
                        **item,
                        'cast_subscribe_id': (result.get('data') or {}).get('cast_subscribe_id'),
                    })
                except Exception as exc:
                    failed_items.append({'type': 'cast', 'id': item['cast_id'], 'label': item.get('display_name') or item.get('name'), 'reason': str(exc)})

        return {
            'ok': True,
            'message': '已执行待确认的订阅计划。',
            'data': {
                'plan_type': 'recommend_subscription_plan',
                'used_filter_id': filter_id,
                'used_priority_id': priority_id,
                'movie_created_count': len(movie_created_items),
                'cast_created_count': len(cast_created_items),
                'failed_count': len(failed_items),
                'movie_items': movie_created_items,
                'cast_items': cast_created_items,
                'failed_items': failed_items,
            },
        }

    def _execute_batch_subscribe_movies_plan(self, plan: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            default_filter_id, default_priority_id = self._get_default_filter_priority_ids(db)
            merged_arguments = {**(plan.get('arguments') or {}), **(arguments or {})}
            filter_id = merged_arguments.get('filter_id') if merged_arguments.get('filter_id') is not None else default_filter_id
            priority_id = merged_arguments.get('priority_id') if merged_arguments.get('priority_id') is not None else default_priority_id
            created_items = []
            failed_items = []
            for item in plan.get('items') or []:
                try:
                    result = subscribe_service.sub_movie(
                        SubscribeParam(movie_id=item['movie_id'], filter_id=filter_id, priority_id=priority_id, inherit_pre_download_from_filter=True),
                        db,
                    )
                    created_items.append({
                        **item,
                        'subscribe_id': (result.get('data') or {}).get('subscribe_id'),
                    })
                except Exception as exc:
                    failed_items.append({'type': 'movie', 'id': item.get('movie_id'), 'label': item.get('label'), 'reason': str(exc)})
        return {
            'ok': True,
            'message': '已执行批量影片订阅计划。',
            'data': {
                'plan_type': 'batch_subscribe_movies',
                'used_filter_id': filter_id,
                'used_priority_id': priority_id,
                'created_count': len(created_items),
                'failed_count': len(failed_items),
                'items': created_items,
                'failed_items': failed_items,
            },
        }

    def _execute_batch_subscribe_casts_plan(self, plan: dict[str, Any], arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            default_filter_id, default_priority_id = self._get_default_filter_priority_ids(db)
            preferences = self._get_subscribe_preference_config(db)
            resolved_arguments = self._apply_subscribe_preference_defaults(
                {**(plan.get('arguments') or {}), **(arguments or {})},
                preferences,
                fields=['max_coactors', 'max_page', 'replace_max_page', 'is_single', 'earliest_release_date', 'exclude_vr'],
            )
            filter_id = resolved_arguments.get('filter_id') if resolved_arguments.get('filter_id') is not None else default_filter_id
            priority_id = resolved_arguments.get('priority_id') if resolved_arguments.get('priority_id') is not None else default_priority_id
            created_items = []
            failed_items = []
            for item in plan.get('items') or []:
                try:
                    result = subscribe_service.sub_cast(
                        CastSubscribeParam(
                            cast_id=item['cast_id'],
                            max_coactors=resolved_arguments.get('max_coactors'),
                            max_page=resolved_arguments.get('max_page'),
                            replace_max_page=resolved_arguments.get('replace_max_page'),
                            is_single=bool(resolved_arguments.get('is_single', False)),
                            earliest_release_date=resolved_arguments.get('earliest_release_date'),
                            exclude_vr=bool(resolved_arguments.get('exclude_vr', False)),
                            filter_id=filter_id,
                            priority_id=priority_id,
                        ),
                        db,
                    )
                    created_items.append({
                        **item,
                        'cast_subscribe_id': (result.get('data') or {}).get('cast_subscribe_id'),
                    })
                except Exception as exc:
                    failed_items.append({'type': 'cast', 'id': item.get('cast_id'), 'label': item.get('label'), 'reason': str(exc)})
        return {
            'ok': True,
            'message': '已执行批量演员订阅计划。',
            'data': {
                'plan_type': 'batch_subscribe_casts',
                'used_filter_id': filter_id,
                'used_priority_id': priority_id,
                'created_count': len(created_items),
                'failed_count': len(failed_items),
                'items': created_items,
                'failed_items': failed_items,
            },
        }

    def _execute_batch_update_movie_subscription_status_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        action = str(plan.get('action') or '').strip().lower()
        with session_scope() as db:
            updated_items = []
            failed_items = []
            for item in plan.get('items') or []:
                subscribe_id = item.get('subscribe_id')
                try:
                    if action == 'pause':
                        result = subscribe_service.pause_subscribe(subscribe_id, db)
                    elif action == 'resume':
                        result = subscribe_service.resume_subscribe(subscribe_id, db)
                    elif action == 'cancel':
                        result = subscribe_service.cancel_subscribe(subscribe_id, db)
                    else:
                        raise ValueError('不支持的影片订阅操作')
                    updated_items.append({**item, 'message': result.get('message')})
                except Exception as exc:
                    failed_items.append({'type': 'movie_subscription', 'id': subscribe_id, 'label': item.get('label'), 'reason': str(exc)})
        return {
            'ok': True,
            'message': f'已执行批量影片订阅{self._action_label(action)}计划。',
            'data': {
                'plan_type': 'batch_update_movie_subscription_status',
                'action': action,
                'updated_count': len(updated_items),
                'failed_count': len(failed_items),
                'items': updated_items,
                'failed_items': failed_items,
            },
        }

    def _execute_batch_update_cast_subscription_status_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        action = str(plan.get('action') or '').strip().lower()
        with session_scope() as db:
            updated_items = []
            failed_items = []
            for item in plan.get('items') or []:
                cast_subscribe_id = item.get('cast_subscribe_id')
                try:
                    if action == 'pause':
                        result = subscribe_service.pause_cast_subscribe(cast_subscribe_id, db)
                    elif action == 'resume':
                        result = subscribe_service.resume_cast_subscribe(cast_subscribe_id, db)
                    elif action == 'cancel':
                        result = subscribe_service.cancel_cast_subscribe(cast_subscribe_id, db)
                    else:
                        raise ValueError('不支持的演员订阅操作')
                    updated_items.append({**item, 'message': result.get('message')})
                except Exception as exc:
                    failed_items.append({'type': 'cast_subscription', 'id': cast_subscribe_id, 'label': item.get('label'), 'reason': str(exc)})
        return {
            'ok': True,
            'message': f'已执行批量演员订阅{self._action_label(action)}计划。',
            'data': {
                'plan_type': 'batch_update_cast_subscription_status',
                'action': action,
                'updated_count': len(updated_items),
                'failed_count': len(failed_items),
                'items': updated_items,
                'failed_items': failed_items,
            },
        }

    def _execute_batch_update_subscription_statuses_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        action = str(plan.get('action') or '').strip().lower()
        with session_scope() as db:
            updated_items = []
            failed_items = []
            for item in plan.get('items') or []:
                subscription_type = str(item.get('subscription_type') or '').strip().lower()
                try:
                    if subscription_type == 'movie':
                        target_id = item.get('subscribe_id')
                        if action == 'pause':
                            result = subscribe_service.pause_subscribe(target_id, db)
                        elif action == 'resume':
                            result = subscribe_service.resume_subscribe(target_id, db)
                        elif action == 'cancel':
                            result = subscribe_service.cancel_subscribe(target_id, db)
                        else:
                            raise ValueError('不支持的影片订阅操作')
                    elif subscription_type == 'cast':
                        target_id = item.get('cast_subscribe_id')
                        if action == 'pause':
                            result = subscribe_service.pause_cast_subscribe(target_id, db)
                        elif action == 'resume':
                            result = subscribe_service.resume_cast_subscribe(target_id, db)
                        elif action == 'cancel':
                            result = subscribe_service.cancel_cast_subscribe(target_id, db)
                        else:
                            raise ValueError('不支持的演员订阅操作')
                    elif subscription_type == 'general':
                        target_id = item.get('general_subscribe_id')
                        if action == 'pause':
                            result = subscribe_service.pause_general_subscribe(target_id, db)
                        elif action == 'resume':
                            result = subscribe_service.resume_general_subscribe(target_id, db)
                        elif action == 'cancel':
                            result = subscribe_service.cancel_general_subscribe(target_id, db)
                        else:
                            raise ValueError('不支持的综合订阅操作')
                    else:
                        raise ValueError('不支持的订阅类型')
                    updated_items.append({**item, 'message': result.get('message')})
                except Exception as exc:
                    failed_items.append({
                        'type': f'{subscription_type}_subscription' if subscription_type else 'subscription',
                        'subscription_type': subscription_type,
                        'id': item.get('id'),
                        'label': item.get('label'),
                        'reason': str(exc),
                    })
        return {
            'ok': True,
            'message': f'已执行跨类型批量订阅{self._action_label(action)}计划。',
            'data': {
                'plan_type': 'batch_update_subscription_statuses',
                'action': action,
                'updated_count': len(updated_items),
                'failed_count': len(failed_items),
                'items': updated_items,
                'failed_items': failed_items,
            },
        }

    def _execute_batch_update_general_subscriptions_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        patch = dict(plan.get('patch') or {})
        with session_scope() as db:
            updated_items = []
            failed_items = []
            for item in plan.get('items') or []:
                general_subscribe_id = item.get('general_subscribe_id')
                if item.get('missing'):
                    failed_items.append({'type': 'general_subscription', 'id': general_subscribe_id, 'label': item.get('label'), 'reason': 'General subscribe not found'})
                    continue
                try:
                    current = db.get(GeneralSubscribe, general_subscribe_id)
                    if current is None:
                        raise ValueError('General subscribe not found')
                    result = subscribe_service.update_general_subscribe(
                        GeneralSubscribeUpdateParam(
                            general_subscribe_id=general_subscribe_id,
                            number_prefix=patch.get('number_prefix') if 'number_prefix' in patch else current.number_prefix,
                            publisher=patch.get('publisher') if 'publisher' in patch else current.publisher,
                            series=patch.get('series') if 'series' in patch else current.series,
                            producer=patch.get('producer') if 'producer' in patch else current.producer,
                            genres=patch.get('genres') if 'genres' in patch else list(current.genres or []),
                            max_coactors=patch.get('max_coactors') if 'max_coactors' in patch else current.max_coactors,
                            earliest_release_date=patch.get('earliest_release_date') if 'earliest_release_date' in patch else current.earliest_release_date,
                            exclude_vr=bool(patch.get('exclude_vr')) if 'exclude_vr' in patch else bool(current.exclude_vr),
                            filter_id=patch.get('filter_id') if 'filter_id' in patch else current.filter_id,
                            priority_id=patch.get('priority_id') if 'priority_id' in patch else current.priority_id,
                        ),
                        db,
                    )
                    updated_items.append({
                        **self._get_general_subscription_details(general_subscribe_id, db),
                        'message': result.get('message'),
                    })
                except Exception as exc:
                    failed_items.append({'type': 'general_subscription', 'id': general_subscribe_id, 'label': item.get('label'), 'reason': str(exc)})
        return {
            'ok': True,
            'message': '已执行批量综合订阅修改计划。',
            'data': {
                'plan_type': 'batch_update_general_subscriptions',
                'updated_count': len(updated_items),
                'failed_count': len(failed_items),
                'patch': patch,
                'items': updated_items,
                'failed_items': failed_items,
            },
        }

    def _execute_cleanup_general_subscriptions_plan(self, plan: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            canceled_items = []
            failed_items = []
            kept_items = []
            for group in plan.get('groups') or []:
                keep_item = group.get('keep_item') or {}
                if keep_item:
                    kept_items.append(keep_item)
                for item in group.get('cancel_items') or []:
                    general_subscribe_id = item.get('general_subscribe_id')
                    try:
                        result = subscribe_service.cancel_general_subscribe(general_subscribe_id, db)
                        canceled_items.append({**item, 'message': result.get('message')})
                    except Exception as exc:
                        failed_items.append({'type': 'general_subscription', 'id': general_subscribe_id, 'label': item.get('label'), 'reason': str(exc)})
        return {
            'ok': True,
            'message': '已执行综合订阅清理计划。',
            'data': {
                'plan_type': 'cleanup_general_subscriptions',
                'kept_count': len(kept_items),
                'canceled_count': len(canceled_items),
                'failed_count': len(failed_items),
                'kept_items': kept_items,
                'canceled_items': canceled_items,
                'failed_items': failed_items,
            },
        }

    def _unique_ints(self, values: Any) -> list[int]:
        result: list[int] = []
        seen: set[int] = set()
        for value in values or []:
            try:
                item = int(value)
            except (TypeError, ValueError):
                continue
            if item in seen:
                continue
            seen.add(item)
            result.append(item)
        return result

    def _action_label(self, action: str) -> str:
        return {'pause': '暂停', 'resume': '恢复', 'cancel': '取消'}.get(action, action)

    def view_pending_plan_text(self, chat_id: str | int) -> str:
        result = self._view_pending_plan(chat_id)
        if not result.get('ok'):
            return result.get('message') or '当前没有待确认的计划。'
        data = result.get('data') or {}
        plan_type = str(data.get('type') or 'recommend_subscription_plan').strip()
        summary = str(data.get('summary') or '').strip()
        why = str(data.get('why') or '').strip()
        readonly = bool(data.get('readonly'))

        if plan_type == 'recommend_subscription_plan':
            lines = [
                '当前待确认订阅计划：',
                f"候选影片: {len(data.get('movie_candidates') or [])} 部",
                f"候选演员: {len(data.get('cast_candidates') or [])} 位",
            ]
            if summary:
                lines.append(f'摘要：{summary}')
            if why:
                lines.append(f'原因：{why}')
            if data.get('movie_candidates'):
                lines.append('候选影片:')
                for item in (data.get('movie_candidates') or [])[:10]:
                    lines.append(f"- {item.get('number') or ''} {item.get('title') or ''} | 上榜 {item.get('rank_count')} 次")
            if data.get('cast_candidates'):
                lines.append('候选演员:')
                for item in (data.get('cast_candidates') or [])[:10]:
                    lines.append(f"- {item.get('display_name') or item.get('name') or ''} | 出现 {item.get('movie_count')} 次")
            lines.append('回复“确认执行”即可执行，回复“取消计划”即可丢弃。')
            return '\n'.join(lines)

        if plan_type == 'batch_subscribe_movies':
            lines = ['当前待确认批量影片订阅计划：']
            if summary:
                lines.append(f'摘要：{summary}')
            if data.get('arguments', {}).get('filter_id') is not None:
                lines.append(f"过滤器: {data.get('arguments', {}).get('filter_id')}")
            if data.get('arguments', {}).get('priority_id') is not None:
                lines.append(f"排序器: {data.get('arguments', {}).get('priority_id')}")
            for item in (data.get('items') or [])[:20]:
                movie = item.get('movie') or {}
                lines.append(f"- #{item.get('movie_id')} {movie.get('number') or ''} {movie.get('display_title') or item.get('label') or ''}".strip())
            lines.append('回复“确认执行”即可执行，回复“取消计划”即可丢弃。')
            return '\n'.join(lines)

        if plan_type == 'batch_subscribe_casts':
            lines = ['当前待确认批量演员订阅计划：']
            if summary:
                lines.append(f'摘要：{summary}')
            arguments = data.get('arguments') or {}
            for key in ('filter_id', 'priority_id', 'max_coactors', 'max_page', 'replace_max_page', 'earliest_release_date'):
                if arguments.get(key) is not None:
                    lines.append(f"{key}: {arguments.get(key)}")
            if arguments.get('is_single') is not None:
                lines.append(f"is_single: {bool(arguments.get('is_single'))}")
            if arguments.get('exclude_vr') is not None:
                lines.append(f"exclude_vr: {bool(arguments.get('exclude_vr'))}")
            for item in (data.get('items') or [])[:20]:
                lines.append(f"- #{item.get('cast_id')} {item.get('display_name') or item.get('name') or item.get('label') or ''}")
            lines.append('回复“确认执行”即可执行，回复“取消计划”即可丢弃。')
            return '\n'.join(lines)

        if plan_type == 'batch_update_movie_subscription_status':
            lines = [f"当前待确认批量影片订阅{self._action_label(data.get('action') or '')}计划："]
            if summary:
                lines.append(f'摘要：{summary}')
            for item in (data.get('items') or [])[:20]:
                movie = item.get('movie') or {}
                lines.append(
                    f"- 订阅#{item.get('subscribe_id')} {movie.get('number') or ''} {movie.get('display_title') or item.get('label') or ''} | 当前状态: {item.get('status') or '-'}".strip()
                )
            lines.append('回复“确认执行”即可执行，回复“取消计划”即可丢弃。')
            return '\n'.join(lines)

        if plan_type == 'batch_update_cast_subscription_status':
            lines = [f"当前待确认批量演员订阅{self._action_label(data.get('action') or '')}计划："]
            if summary:
                lines.append(f'摘要：{summary}')
            for item in (data.get('items') or [])[:20]:
                lines.append(
                    f"- 订阅#{item.get('cast_subscribe_id')} {item.get('display_name') or item.get('name') or item.get('label') or ''} | 当前状态: {item.get('status') or '-'}"
                )
            lines.append('回复“确认执行”即可执行，回复“取消计划”即可丢弃。')
            return '\n'.join(lines)

        if plan_type == 'batch_update_subscription_statuses':
            lines = [f"当前待确认跨类型批量订阅{self._action_label(data.get('action') or '')}计划："]
            if summary:
                lines.append(f'摘要：{summary}')
            grouped_items = {'movie': [], 'cast': [], 'general': []}
            for item in data.get('items') or []:
                grouped_items.setdefault(str(item.get('subscription_type') or '').strip().lower(), []).append(item)
            labels = {'movie': '影片订阅', 'cast': '演员订阅', 'general': '综合订阅'}
            for subscription_type in ('movie', 'cast', 'general'):
                items = grouped_items.get(subscription_type) or []
                if not items:
                    continue
                lines.append(f"{labels[subscription_type]}:")
                for item in items[:10]:
                    target_id = item.get('subscribe_id') or item.get('cast_subscribe_id') or item.get('general_subscribe_id') or item.get('id')
                    if item.get('missing'):
                        lines.append(f"- {labels[subscription_type]}#{target_id} 未找到")
                        continue
                    lines.append(
                        f"- #{target_id} {item.get('label') or item.get('summary') or item.get('display_title') or item.get('display_name') or ''} | 当前状态: {item.get('status') or '-'}"
                    )
            lines.append('回复“确认执行”即可执行，回复“取消计划”即可丢弃。')
            return '\n'.join(lines)

        if plan_type == 'batch_update_general_subscriptions':
            lines = ['当前待确认批量综合订阅修改计划：']
            if summary:
                lines.append(f'摘要：{summary}')
            patch = data.get('patch') or {}
            if patch:
                lines.append('变更字段:')
                for field, value in patch.items():
                    lines.append(f"- {field} -> {self._format_general_subscription_field_value(field, value)}")
            for item in (data.get('items') or [])[:20]:
                if item.get('missing'):
                    lines.append(f"- 综合订阅#{item.get('general_subscribe_id')} 未找到")
                    continue
                lines.append(
                    f"- 综合订阅#{item.get('general_subscribe_id')} {item.get('summary') or item.get('label') or ''} | 当前状态: {item.get('status') or '-'}"
                )
                for change in (item.get('changes') or [])[:10]:
                    lines.append(f"  · {change.get('field')}: {change.get('old_text')} -> {change.get('new_text')}")
            lines.append('回复“确认执行”即可执行，回复“取消计划”即可丢弃。')
            return '\n'.join(lines)

        if plan_type == 'cleanup_general_subscriptions':
            lines = ['当前待确认综合订阅去重计划：']
            if summary:
                lines.append(f'摘要：{summary}')
            for index, group in enumerate((data.get('groups') or [])[:10], start=1):
                keep_item = group.get('keep_item') or {}
                lines.append(f"重复组 {index}: {group.get('reason') or '归一化后条件一致'}")
                lines.append(
                    f"- 保留: 综合订阅#{keep_item.get('general_subscribe_id')} {keep_item.get('summary') or keep_item.get('label') or ''} | 状态: {keep_item.get('status') or '-'}"
                )
                for item in (group.get('cancel_items') or [])[:10]:
                    lines.append(
                        f"  · 取消: 综合订阅#{item.get('general_subscribe_id')} {item.get('summary') or item.get('label') or ''} | 状态: {item.get('status') or '-'}"
                    )
            lines.append('回复“确认执行”即可执行，回复“取消计划”即可丢弃。')
            return '\n'.join(lines)

        if readonly or plan_type in {'subscription_optimization_plan', 'subscription_cleanup_review_plan', 'analysis_followup_plan'}:
            lines = ['当前待确认行动计划：']
            if summary:
                lines.append(f'摘要：{summary}')
            if why:
                lines.append(f'原因：{why}')
            steps = [str(item).strip() for item in (data.get('steps') or []) if str(item).strip()]
            if steps:
                lines.append('步骤：')
                for index, item in enumerate(steps[:10], start=1):
                    lines.append(f'{index}. {item}')
            lines.append('这是只读检查计划。回复“确认执行”会确认这份清单，但不会执行写操作。')
            return '\n'.join(lines)

        return '当前待确认计划类型不受支持。'

    def execute_pending_plan_text(self, chat_id: str | int) -> str:
        result = self._execute_pending_plan(chat_id, {})
        if not result.get('ok'):
            return result.get('message') or '执行计划失败。'
        data = result.get('data') or {}
        plan_type = str(data.get('plan_type') or '').strip()

        if plan_type == 'recommend_subscription_plan':
            lines = [
                '订阅计划已执行。',
                f"影片订阅创建: {data.get('movie_created_count') or 0} 部",
                f"演员订阅创建: {data.get('cast_created_count') or 0} 位",
                f"失败: {data.get('failed_count') or 0} 项",
            ]
            if data.get('movie_items'):
                lines.append('新建影片订阅:')
                for item in (data.get('movie_items') or [])[:10]:
                    lines.append(f"- {item.get('number') or ''} {item.get('title') or ''}")
            if data.get('cast_items'):
                lines.append('新建演员订阅:')
                for item in (data.get('cast_items') or [])[:10]:
                    lines.append(f"- {item.get('display_name') or item.get('name') or ''}")
            if data.get('failed_items'):
                lines.append('失败项:')
                for item in (data.get('failed_items') or [])[:10]:
                    lines.append(f"- {item.get('label') or item.get('id')}: {item.get('reason')}")
            return '\n'.join(lines)

        if plan_type in {'batch_subscribe_movies', 'batch_subscribe_casts'}:
            subject = '影片订阅' if plan_type == 'batch_subscribe_movies' else '演员订阅'
            lines = [
                f'批量{subject}计划已执行。',
                f"成功: {data.get('created_count') or 0} 项",
                f"失败: {data.get('failed_count') or 0} 项",
            ]
            if data.get('items'):
                lines.append('成功项:')
                for item in (data.get('items') or [])[:10]:
                    lines.append(f"- {item.get('label') or item.get('id')}")
            if data.get('failed_items'):
                lines.append('失败项:')
                for item in (data.get('failed_items') or [])[:10]:
                    lines.append(f"- {item.get('label') or item.get('id')}: {item.get('reason')}")
            return '\n'.join(lines)

        if plan_type in {'batch_update_movie_subscription_status', 'batch_update_cast_subscription_status'}:
            subject = '影片订阅' if plan_type == 'batch_update_movie_subscription_status' else '演员订阅'
            lines = [
                f"批量{subject}{self._action_label(data.get('action') or '')}计划已执行。",
                f"成功: {data.get('updated_count') or 0} 项",
                f"失败: {data.get('failed_count') or 0} 项",
            ]
            if data.get('items'):
                lines.append('成功项:')
                for item in (data.get('items') or [])[:10]:
                    lines.append(f"- {item.get('label') or item.get('id')}")
            if data.get('failed_items'):
                lines.append('失败项:')
                for item in (data.get('failed_items') or [])[:10]:
                    lines.append(f"- {item.get('label') or item.get('id')}: {item.get('reason')}")
            return '\n'.join(lines)

        if plan_type == 'batch_update_subscription_statuses':
            lines = [
                f"跨类型批量订阅{self._action_label(data.get('action') or '')}计划已执行。",
                f"成功: {data.get('updated_count') or 0} 项",
                f"失败: {data.get('failed_count') or 0} 项",
            ]
            if data.get('items'):
                lines.append('成功项:')
                for item in (data.get('items') or [])[:10]:
                    subscription_type = str(item.get('subscription_type') or '').strip().lower()
                    type_label = {'movie': '影片', 'cast': '演员', 'general': '综合'}.get(subscription_type, '订阅')
                    target_id = item.get('subscribe_id') or item.get('cast_subscribe_id') or item.get('general_subscribe_id') or item.get('id')
                    lines.append(f"- [{type_label}] #{target_id} {item.get('label') or item.get('id')}")
            if data.get('failed_items'):
                lines.append('失败项:')
                for item in (data.get('failed_items') or [])[:10]:
                    subscription_type = str(item.get('subscription_type') or '').strip().lower()
                    type_label = {'movie': '影片', 'cast': '演员', 'general': '综合'}.get(subscription_type, '订阅')
                    lines.append(f"- [{type_label}] {item.get('label') or item.get('id')}: {item.get('reason')}")
            return '\n'.join(lines)

        if plan_type == 'batch_update_general_subscriptions':
            lines = [
                '批量综合订阅修改计划已执行。',
                f"成功: {data.get('updated_count') or 0} 项",
                f"失败: {data.get('failed_count') or 0} 项",
            ]
            if data.get('items'):
                lines.append('成功项:')
                for item in (data.get('items') or [])[:10]:
                    lines.append(f"- 综合订阅#{item.get('general_subscribe_id')} {item.get('summary') or item.get('id')}")
            if data.get('failed_items'):
                lines.append('失败项:')
                for item in (data.get('failed_items') or [])[:10]:
                    lines.append(f"- {item.get('label') or item.get('id')}: {item.get('reason')}")
            return '\n'.join(lines)

        if plan_type == 'cleanup_general_subscriptions':
            lines = [
                '综合订阅去重计划已执行。',
                f"保留: {data.get('kept_count') or 0} 项",
                f"取消: {data.get('canceled_count') or 0} 项",
                f"失败: {data.get('failed_count') or 0} 项",
            ]
            if data.get('kept_items'):
                lines.append('保留项:')
                for item in (data.get('kept_items') or [])[:10]:
                    lines.append(f"- 综合订阅#{item.get('general_subscribe_id')} {item.get('summary') or item.get('id')}")
            if data.get('canceled_items'):
                lines.append('取消项:')
                for item in (data.get('canceled_items') or [])[:10]:
                    lines.append(f"- 综合订阅#{item.get('general_subscribe_id')} {item.get('summary') or item.get('id')}")
            if data.get('failed_items'):
                lines.append('失败项:')
                for item in (data.get('failed_items') or [])[:10]:
                    lines.append(f"- {item.get('label') or item.get('id')}: {item.get('reason')}")
            return '\n'.join(lines)

        if data.get('readonly'):
            lines = ['已确认当前行动计划。']
            if data.get('summary'):
                lines.append(f"摘要：{data.get('summary')}")
            steps = [str(item).strip() for item in (data.get('steps') or []) if str(item).strip()]
            if steps:
                lines.append('后续检查项:')
                for index, item in enumerate(steps[:10], start=1):
                    lines.append(f'{index}. {item}')
            lines.append('该计划为只读清单，未执行任何写操作。')
            return '\n'.join(lines)

        return result.get('message') or '执行计划失败。'

    def discard_pending_plan_text(self, chat_id: str | int) -> str:
        result = self._discard_pending_plan(chat_id)
        return result.get('message') or '已丢弃当前待确认的计划。'

    def view_pending_review_text(self, chat_id: str | int) -> str:
        result = self._view_pending_review(chat_id)
        if not result.get('ok'):
            return result.get('message') or '当前没有待确认的复核包。'
        data = result.get('data') or {}
        review_type = str(data.get('type') or '').strip()
        summary = str(data.get('summary') or '').strip()
        why = str(data.get('why') or '').strip()
        lines = ['当前待确认复核包：']
        if summary:
            lines.append(f'摘要：{summary}')
        if why:
            lines.append(f'原因：{why}')
        steps = [str(item).strip() for item in (data.get('steps') or []) if str(item).strip()]
        if steps:
            lines.append('复核步骤：')
            for index, item in enumerate(steps[:10], start=1):
                lines.append(f'{index}. {item}')
        if review_type == 'subscription_cleanup_review':
            lines.append(f"重复候选组数：{len(data.get('items') or [])}")
            lines.append(f"涉及综合订阅：{len(data.get('general_subscribe_ids') or [])} 条")
            for index, item in enumerate((data.get('items') or [])[:5], start=1):
                signature = item.get('signature') or {}
                signature_parts = []
                if signature.get('number_prefix'):
                    signature_parts.append(f"番号前缀={signature.get('number_prefix')}")
                if signature.get('publisher'):
                    signature_parts.append(f"发行商={signature.get('publisher')}")
                if signature.get('series'):
                    signature_parts.append(f"系列={signature.get('series')}")
                if signature.get('producer'):
                    signature_parts.append(f"制作商={signature.get('producer')}")
                genres = [str(value).strip() for value in (signature.get('genres') or []) if str(value).strip()]
                if genres:
                    signature_parts.append('类型=' + '/'.join(genres[:4]))
                lines.append(f"- 重复组 {index}：{'；'.join(signature_parts) if signature_parts else '归一化条件一致'}")
            lines.append('这是复核包。可先查看、丢弃，或继续生成待确认计划。')
        return '\n'.join(lines)

    def generate_plan_from_pending_review_text(self, chat_id: str | int) -> str:
        result = self._generate_plan_from_pending_review(chat_id)
        return result.get('message') or ('已从复核包生成待确认计划。' if result.get('ok') else '从复核包生成计划失败。')

    def discard_pending_review_text(self, chat_id: str | int) -> str:
        result = self._discard_pending_review(chat_id)
        return result.get('message') or '已丢弃当前待确认的复核包。'

    def _tool_result_response(self, chat_id: str | int, tool_name: str, result: dict[str, Any]) -> AIChatResponse:
        buttons = self._build_tool_buttons(tool_name, result)
        text = self._append_button_hint(tool_name, self._format_direct_tool_result(tool_name, result), buttons)
        attachments = self._collect_movie_attachments(result)
        buttons = self._build_response_buttons(chat_id, text, buttons)
        return AIChatResponse(text=text, attachments=attachments, buttons=buttons)

    def handle_button_action(self, chat_id: str | int, action: str) -> AIChatResponse:
        normalized_action = (action or '').strip()
        if normalized_action in {'tgai:view_pending_plan', 'tgai:view_pending_action_plan'}:
            return AIChatResponse(
                text=self.view_pending_plan_text(chat_id),
                buttons=self.get_pending_plan_buttons(chat_id),
            )
        if normalized_action in {'tgai:execute_pending_plan', 'tgai:execute_pending_action_plan'}:
            return AIChatResponse(
                text=self.execute_pending_plan_text(chat_id),
                buttons=self.get_pending_plan_buttons(chat_id),
            )
        if normalized_action in {'tgai:discard_pending_plan', 'tgai:discard_pending_action_plan'}:
            return AIChatResponse(
                text=self.discard_pending_plan_text(chat_id),
                buttons=self.get_pending_plan_buttons(chat_id),
            )
        if normalized_action == 'tgai:view_pending_review':
            return AIChatResponse(
                text=self.view_pending_review_text(chat_id),
                buttons=self.get_pending_review_buttons(chat_id),
            )
        if normalized_action == 'tgai:generate_plan_from_review':
            return AIChatResponse(
                text=self.generate_plan_from_pending_review_text(chat_id),
                buttons=self.get_pending_plan_buttons(chat_id),
            )
        if normalized_action == 'tgai:discard_pending_review':
            return AIChatResponse(
                text=self.discard_pending_review_text(chat_id),
                buttons=self.get_pending_review_buttons(chat_id),
            )
        if normalized_action == 'tgai:list_movie_subscriptions':
            return self._tool_result_response(chat_id, 'list_movie_subscriptions', self._list_movie_subscriptions({}))
        if normalized_action == 'tgai:list_cast_subscriptions':
            return self._tool_result_response(chat_id, 'list_cast_subscriptions', self._list_cast_subscriptions({}))
        if normalized_action == 'tgai:list_general_subscriptions':
            return self._tool_result_response(chat_id, 'list_general_subscriptions', self._list_general_subscriptions({}))
        if normalized_action == 'tgai:diagnose_cleanup_candidates':
            return self._tool_result_response(chat_id, 'diagnose_subscription_cleanup_candidates', self._diagnose_subscription_cleanup_candidates({}))
        if normalized_action == 'tgai:inspect_scheduler_tasks':
            return self._tool_result_response(chat_id, 'inspect_scheduler_tasks', self._inspect_scheduler_tasks({}))
        if normalized_action == 'tgai:diagnose_subscriptions':
            return self._tool_result_response(chat_id, 'diagnose_subscriptions', self._diagnose_subscriptions({}))

        rank_prefix = 'tgai:view_cast_rank:'
        if normalized_action.startswith(rank_prefix):
            rank_name = normalized_action[len(rank_prefix):].strip()
            if not rank_name:
                return AIChatResponse(text='操作参数无效。')
            result = self._view_cast_rank({'rank_name': rank_name})
            return self._tool_result_response(chat_id, 'view_cast_rank', result)

        prefix, _, raw_id = normalized_action.rpartition(':')
        if not prefix or not raw_id:
            return AIChatResponse(text='不支持的操作。')
        try:
            entity_id = int(raw_id)
        except ValueError:
            return AIChatResponse(text='操作参数无效。')

        if prefix == 'tgai:view_movie':
            return self.get_movie_detail_response(entity_id)
        if prefix == 'tgai:view_movie_sub':
            return self.get_movie_subscription_detail_response(entity_id)
        if prefix == 'tgai:subscribe_movie':
            return self.subscribe_movie_response(entity_id)
        if prefix == 'tgai:pause_movie_sub':
            return self._subscription_action_response(self._update_movie_subscription_status({'subscribe_id': entity_id, 'action': 'pause'}))
        if prefix == 'tgai:resume_movie_sub':
            return self._subscription_action_response(self._update_movie_subscription_status({'subscribe_id': entity_id, 'action': 'resume'}))
        if prefix == 'tgai:cancel_movie_sub':
            return self._subscription_action_response(self._update_movie_subscription_status({'subscribe_id': entity_id, 'action': 'cancel'}))
        if prefix == 'tgai:execute_movie_sub':
            return self._subscription_action_response(self._execute_movie_subscription_download({'subscribe_id': entity_id}))
        if prefix == 'tgai:view_article':
            return self.get_article_detail_response(entity_id)
        if prefix == 'tgai:download_article':
            return self.download_article_response(entity_id)
        if prefix == 'tgai:view_cast':
            return self.get_cast_detail_response(entity_id)
        if prefix == 'tgai:view_cast_sub':
            return self.get_cast_subscription_detail_response(entity_id)
        if prefix == 'tgai:subscribe_cast':
            return self.subscribe_cast_response(entity_id)
        if prefix == 'tgai:pause_cast_sub':
            return self._subscription_action_response(self._update_cast_subscription_status({'cast_subscribe_id': entity_id, 'action': 'pause'}))
        if prefix == 'tgai:resume_cast_sub':
            return self._subscription_action_response(self._update_cast_subscription_status({'cast_subscribe_id': entity_id, 'action': 'resume'}))
        if prefix == 'tgai:cancel_cast_sub':
            return self._subscription_action_response(self._update_cast_subscription_status({'cast_subscribe_id': entity_id, 'action': 'cancel'}))
        if prefix == 'tgai:view_general_sub':
            return self.get_general_subscription_detail_response(entity_id)
        if prefix == 'tgai:pause_general_sub':
            return self._subscription_action_response(self._update_general_subscription_status({'general_subscribe_id': entity_id, 'action': 'pause'}))
        if prefix == 'tgai:resume_general_sub':
            return self._subscription_action_response(self._update_general_subscription_status({'general_subscribe_id': entity_id, 'action': 'resume'}))
        if prefix == 'tgai:cancel_general_sub':
            return self._subscription_action_response(self._update_general_subscription_status({'general_subscribe_id': entity_id, 'action': 'cancel'}))
        if prefix == 'tgai:review_cleanup_candidate':
            result = self._review_subscription_cleanup_candidates(chat_id, {'general_subscribe_id': entity_id, 'limit': 10})
            if result.get('ok'):
                return AIChatResponse(
                    text=result.get('message') or '已生成待确认的清理复核包。',
                    buttons=self.get_pending_review_buttons(chat_id),
                )
            return AIChatResponse(text=result.get('message') or '生成清理复核包失败。')
        return AIChatResponse(text='不支持的操作。')

    def should_clear_button_markup(self, action: str) -> bool:
        normalized_action = (action or '').strip()
        return normalized_action in {
            'tgai:execute_pending_plan',
            'tgai:discard_pending_plan',
            'tgai:execute_pending_action_plan',
            'tgai:discard_pending_action_plan',
            'tgai:generate_plan_from_review',
            'tgai:discard_pending_review',
        } or normalized_action.startswith((
            'tgai:pause_movie_sub:',
            'tgai:resume_movie_sub:',
            'tgai:cancel_movie_sub:',
            'tgai:execute_movie_sub:',
            'tgai:pause_cast_sub:',
            'tgai:resume_cast_sub:',
            'tgai:cancel_cast_sub:',
            'tgai:pause_general_sub:',
            'tgai:resume_general_sub:',
            'tgai:cancel_general_sub:',
        ))

    def get_pending_plan_buttons(self, chat_id: str | int) -> list[AIButton]:
        plan = self._pending_plans.get(chat_id)
        if not plan:
            return []
        readonly = bool(plan.get('readonly'))
        execute_text = '确认查看清单' if readonly else '确认执行'
        return [
            AIButton(text='查看计划', callback_data='tgai:view_pending_plan'),
            AIButton(text=execute_text, callback_data='tgai:execute_pending_plan'),
            AIButton(text='取消计划', callback_data='tgai:discard_pending_plan'),
        ]

    def get_pending_review_buttons(self, chat_id: str | int) -> list[AIButton]:
        review = self._pending_reviews.get(chat_id)
        if not review:
            return []
        return [
            AIButton(text='查看复核包', callback_data='tgai:view_pending_review'),
            AIButton(text='生成计划', callback_data='tgai:generate_plan_from_review'),
            AIButton(text='丢弃复核包', callback_data='tgai:discard_pending_review'),
        ]

    def _build_response_buttons(
        self,
        chat_id: str | int,
        text: str,
        buttons: list[AIButton] | None = None,
    ) -> list[AIButton]:
        existing = list(buttons or [])
        normalized_text = (text or '').strip()
        if not normalized_text:
            return existing
        if chat_id in self._pending_reviews and any(keyword in normalized_text for keyword in ('复核', '候选', '清理', '计划')):
            existing = self._merge_buttons(existing, self.get_pending_review_buttons(chat_id))
        if chat_id not in self._pending_plans:
            return existing
        if not any(keyword in normalized_text for keyword in ('计划', '候选', '确认', '执行', '订阅')):
            return existing
        return self._merge_buttons(existing, self.get_pending_plan_buttons(chat_id))

    def _analyze_completed_subscription_cast_frequency(self, arguments: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(arguments.get('limit') or 5), 20))

        with session_scope() as db:
            rows = (
                db.query(Subscribe, Movie)
                .join(Movie, Movie.id == Subscribe.movie_id)
                .filter(Subscribe.status == SubscribeStatus.COMPLETED.value)
                .all()
            )

            counter = Counter()
            movie_numbers_by_cast_id = defaultdict(list)
            for _, movie in rows:
                if not movie:
                    continue
                seen_cast_ids = set()
                for cast_id in movie.casts or []:
                    if cast_id is None or cast_id in seen_cast_ids:
                        continue
                    seen_cast_ids.add(cast_id)
                    counter[cast_id] += 1
                    if movie.number:
                        movie_numbers_by_cast_id[cast_id].append(movie.number)

            if not counter:
                return {'ok': False, 'message': '当前没有已完成订阅的影片数据。'}

            top_cast_ids = [cast_id for cast_id, _ in counter.most_common(limit)]
            casts = db.query(Cast).filter(Cast.id.in_(top_cast_ids)).all()
            cast_map = {cast.id: cast for cast in casts}

        items = []
        for cast_id, count in counter.most_common(limit):
            cast = cast_map.get(cast_id)
            if cast is None:
                continue
            items.append({
                'cast_id': cast.id,
                'name': cast.name,
                'cn_name': cast.cn_name,
                'display_name': cast.cn_name or cast.name,
                'movie_count': count,
                'movie_numbers': movie_numbers_by_cast_id.get(cast_id, [])[:20],
                'avatar': cast.avatar,
                'photo': cast.photo,
            })

        return {
            'ok': True,
            'data': {
                'completed_movie_count': len(rows),
                'items': items,
            },
        }

    def _recommend_cast_subscriptions_from_completed_movies(self, arguments: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(arguments.get('limit') or 5), 20))
        min_movie_count = max(1, int(arguments.get('min_movie_count') or 2))

        with session_scope() as db:
            rows, counter, movie_numbers_by_cast_id = self._collect_completed_movie_cast_stats(db)
            existing_cast_subscribe_map = {
                item.cast_id: item
                for item in db.query(CastSubscribe).all()
            }

            recommended_cast_ids = [
                cast_id
                for cast_id, count in counter.most_common()
                if count >= min_movie_count and cast_id not in existing_cast_subscribe_map
            ][:limit]

            if not recommended_cast_ids:
                return {'ok': False, 'message': '当前没有符合条件的演员订阅推荐。'}

            casts = db.query(Cast).filter(Cast.id.in_(recommended_cast_ids)).all()
            cast_map = {cast.id: cast for cast in casts}

        items = []
        for cast_id in recommended_cast_ids:
            cast = cast_map.get(cast_id)
            if cast is None:
                continue
            items.append({
                'cast_id': cast.id,
                'name': cast.name,
                'cn_name': cast.cn_name,
                'display_name': cast.cn_name or cast.name,
                'movie_count': counter[cast_id],
                'movie_numbers': movie_numbers_by_cast_id.get(cast_id, [])[:20],
                'avatar': cast.avatar,
                'photo': cast.photo,
            })

        return {
            'ok': True,
            'data': {
                'completed_movie_count': len(rows),
                'min_movie_count': min_movie_count,
                'items': items,
            },
        }

    def _recommend_and_subscribe_casts_from_completed_movies(self, arguments: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(arguments.get('limit') or 5), 20))
        min_movie_count = max(1, int(arguments.get('min_movie_count') or 2))

        with session_scope() as db:
            rows, counter, movie_numbers_by_cast_id = self._collect_completed_movie_cast_stats(db)
            existing_cast_subscribe_map = {
                item.cast_id: item
                for item in db.query(CastSubscribe).all()
            }

            recommended_cast_ids = [
                cast_id
                for cast_id, count in counter.most_common()
                if count >= min_movie_count and cast_id not in existing_cast_subscribe_map
            ][:limit]

            if not recommended_cast_ids:
                return {'ok': False, 'message': '当前没有符合条件的演员订阅推荐。'}

            casts = db.query(Cast).filter(Cast.id.in_(recommended_cast_ids)).all()
            cast_map = {cast.id: cast for cast in casts}
            default_filter_id, default_priority_id = self._get_default_filter_priority_ids(db)
            preferences = self._get_subscribe_preference_config(db)
            resolved_arguments = self._apply_subscribe_preference_defaults(
                arguments,
                preferences,
                fields=['max_coactors', 'max_page', 'replace_max_page', 'is_single', 'earliest_release_date', 'exclude_vr'],
            )
            filter_id = resolved_arguments.get('filter_id') if resolved_arguments.get('filter_id') is not None else default_filter_id
            priority_id = resolved_arguments.get('priority_id') if resolved_arguments.get('priority_id') is not None else default_priority_id

            created_items = []
            failed_items = []
            for cast_id in recommended_cast_ids:
                cast = cast_map.get(cast_id)
                if cast is None:
                    failed_items.append({'cast_id': cast_id, 'reason': '演员不存在'})
                    continue
                try:
                    result = subscribe_service.sub_cast(
                        CastSubscribeParam(
                            cast_id=cast_id,
                            max_coactors=resolved_arguments.get('max_coactors'),
                            max_page=resolved_arguments.get('max_page'),
                            replace_max_page=resolved_arguments.get('replace_max_page'),
                            is_single=bool(resolved_arguments.get('is_single', False)),
                            earliest_release_date=resolved_arguments.get('earliest_release_date'),
                            exclude_vr=bool(resolved_arguments.get('exclude_vr', False)),
                            filter_id=filter_id,
                            priority_id=priority_id,
                        ),
                        db,
                    )
                    created_items.append({
                        'cast_id': cast.id,
                        'cast_subscribe_id': (result.get('data') or {}).get('cast_subscribe_id'),
                        'name': cast.name,
                        'cn_name': cast.cn_name,
                        'display_name': cast.cn_name or cast.name,
                        'movie_count': counter[cast_id],
                        'movie_numbers': movie_numbers_by_cast_id.get(cast_id, [])[:20],
                    })
                except Exception as exc:
                    failed_items.append({
                        'cast_id': cast.id,
                        'name': cast.name,
                        'cn_name': cast.cn_name,
                        'display_name': cast.cn_name or cast.name,
                        'reason': str(exc),
                    })

        return {
            'ok': True,
            'data': {
                'completed_movie_count': len(rows),
                'min_movie_count': min_movie_count,
                'requested_limit': limit,
                'used_filter_id': filter_id,
                'used_priority_id': priority_id,
                'created_count': len(created_items),
                'failed_count': len(failed_items),
                'items': created_items,
                'failed_items': failed_items,
            },
            'message': '已完成演员订阅创建。' if created_items else '没有成功创建任何演员订阅。',
        }

    def _collect_completed_movie_cast_stats(self, db):
        rows = (
            db.query(Subscribe, Movie)
            .join(Movie, Movie.id == Subscribe.movie_id)
            .filter(Subscribe.status == SubscribeStatus.COMPLETED.value)
            .all()
        )

        counter = Counter()
        movie_numbers_by_cast_id = defaultdict(list)
        for _, movie in rows:
            if not movie:
                continue
            seen_cast_ids = set()
            for cast_id in movie.casts or []:
                if cast_id is None or cast_id in seen_cast_ids:
                    continue
                seen_cast_ids.add(cast_id)
                counter[cast_id] += 1
                if movie.number:
                    movie_numbers_by_cast_id[cast_id].append(movie.number)
        return rows, counter, movie_numbers_by_cast_id

    def _get_default_filter_priority_ids(self, db) -> tuple[int | None, int | None]:
        filter_obj = db.query(Filter).filter(Filter.is_default == True).order_by(Filter.id.asc()).first()
        priority_obj = db.query(Priority).filter(Priority.is_default == True).order_by(Priority.id.asc()).first()
        return (filter_obj.id if filter_obj else None, priority_obj.id if priority_obj else None)

    def _get_subscribe_preference_config(self, db) -> dict[str, Any]:
        config = db.query(Config).filter(Config.key == SystemConfigEnum.SUBSCRIBE_PREFERENCE_CONFIG.value).first()
        if not config or not config.content:
            return {}
        try:
            payload = json.loads(str(config.content))
        except Exception:
            return {}
        if not isinstance(payload, dict):
            return {}

        def _int_or_none(value: Any) -> int | None:
            if value in [None, '']:
                return None
            try:
                return int(value)
            except (TypeError, ValueError):
                return None

        earliest_release_date = str(payload.get('earliest_release_date') or '').strip() or None
        return {
            'earliest_release_date': earliest_release_date,
            'exclude_vr': bool(payload.get('exclude_vr', False)),
            'max_coactors': _int_or_none(payload.get('max_coactors')),
            'max_page': _int_or_none(payload.get('max_page')),
            'replace_max_page': _int_or_none(payload.get('replace_max_page')),
            'is_single': bool(payload.get('is_single', False)),
        }

    def _apply_subscribe_preference_defaults(
        self,
        arguments: dict[str, Any],
        preferences: dict[str, Any],
        *,
        fields: list[str],
    ) -> dict[str, Any]:
        merged = dict(arguments or {})
        for field in fields:
            if merged.get(field) is None and preferences.get(field) is not None:
                merged[field] = preferences[field]
        return merged

    def _recommend_movies_by_subscriptions(self, arguments: dict[str, Any]) -> dict[str, Any]:
        limit = max(1, min(int(arguments.get('limit') or 10), 20))
        status = self._parse_status(arguments.get('status'))
        with session_scope() as db:
            subscribe_query = db.query(Subscribe, Movie).join(Movie, Movie.id == Subscribe.movie_id)
            if status:
                subscribe_query = subscribe_query.filter(Subscribe.status == status.value)
            else:
                subscribe_query = subscribe_query.filter(Subscribe.status == SubscribeStatus.ACTIVE.value)

            subscribed_rows = subscribe_query.order_by(Subscribe.create_time.desc()).all()
            if not subscribed_rows:
                return {'ok': False, 'message': '当前没有可用于推荐的影片订阅。'}

            subscribed_movie_ids = set()
            subscribed_numbers = set()
            subscribed_cast_ids = set()
            subscribed_genres = set()
            subscribed_series = set()
            subscribed_producers = set()
            subscribed_publishers = set()
            subscribed_keywords = set()

            for _, movie in subscribed_rows:
                if not movie:
                    continue
                if movie.id is not None:
                    subscribed_movie_ids.add(movie.id)
                if movie.number:
                    subscribed_numbers.add(movie.number)
                subscribed_cast_ids.update(movie.casts or [])
                subscribed_genres.update((genre or '').strip() for genre in (movie.genres or []) if (genre or '').strip())
                if movie.series:
                    subscribed_series.add(movie.series.strip())
                if movie.producer:
                    subscribed_producers.add(movie.producer.strip())
                if movie.publisher:
                    subscribed_publishers.add(movie.publisher.strip())
                subscribed_keywords.update(self._extract_movie_keywords(movie))

            candidate_query = db.query(Movie)
            if subscribed_movie_ids:
                candidate_query = candidate_query.filter(~Movie.id.in_(subscribed_movie_ids))
            candidate_rows = candidate_query.order_by(Movie.release_date.desc().nullslast(), Movie.create_time.desc()).limit(1000).all()

            recommendations = []
            for movie in candidate_rows:
                score, reasons = self._score_movie_recommendation(
                    movie=movie,
                    subscribed_cast_ids=subscribed_cast_ids,
                    subscribed_genres=subscribed_genres,
                    subscribed_series=subscribed_series,
                    subscribed_producers=subscribed_producers,
                    subscribed_publishers=subscribed_publishers,
                    subscribed_keywords=subscribed_keywords,
                )
                if score <= 0:
                    continue
                recommendations.append({
                    'id': movie.id,
                    'number': movie.number,
                    'title': movie.cn_title or movie.title,
                    'release_date': movie.release_date.strftime('%Y-%m-%d') if movie.release_date else '',
                    'series': movie.series,
                    'producer': movie.producer,
                    'publisher': movie.publisher,
                    'genres': movie.genres or [],
                    'cast_names': movie.cast_names or [],
                    'banner': movie.banner,
                    'score': score,
                    'reasons': reasons,
                })

            recommendations.sort(key=lambda item: (-item['score'], item['release_date'] or '', item['number'] or ''))
            recommendations = recommendations[:limit]

        return {
            'ok': True,
            'message': '已生成推荐结果。' if recommendations else '未找到足够相似的候选影片。',
            'data': {
                'based_on_count': len(subscribed_rows),
                'subscribed_numbers': sorted(subscribed_numbers)[:20],
                'items': recommendations,
            },
        }

    def _extract_movie_keywords(self, movie: Movie) -> set[str]:
        values = [movie.number, movie.title, movie.cn_title, *(movie.cast_names or []), *(movie.genres or []), movie.series, movie.producer, movie.publisher]
        keywords = set()
        for value in values:
            text = (value or '').strip().lower()
            if len(text) >= 2:
                keywords.add(text)
        return keywords

    def _score_movie_recommendation(
        self,
        movie: Movie,
        subscribed_cast_ids: set[int],
        subscribed_genres: set[str],
        subscribed_series: set[str],
        subscribed_producers: set[str],
        subscribed_publishers: set[str],
        subscribed_keywords: set[str],
    ) -> tuple[int, list[str]]:
        score = 0
        reasons = []

        cast_overlap = len(set(movie.casts or []) & subscribed_cast_ids)
        if cast_overlap:
            score += cast_overlap * 5
            reasons.append(f'演员重合 {cast_overlap} 项')

        genre_overlap = sorted(set((movie.genres or [])) & subscribed_genres)
        if genre_overlap:
            score += len(genre_overlap) * 2
            reasons.append(f'类型匹配: {"、".join(genre_overlap[:3])}')

        series = (movie.series or '').strip()
        if series and series in subscribed_series:
            score += 4
            reasons.append(f'同系列: {series}')

        producer = (movie.producer or '').strip()
        if producer and producer in subscribed_producers:
            score += 2
            reasons.append(f'同制作商: {producer}')

        publisher = (movie.publisher or '').strip()
        if publisher and publisher in subscribed_publishers:
            score += 1
            reasons.append(f'同发行商: {publisher}')

        keyword_overlap = self._extract_movie_keywords(movie) & subscribed_keywords
        if keyword_overlap:
            score += min(len(keyword_overlap), 3)
            if not reasons:
                reasons.append(f'关键词接近: {"、".join(sorted(keyword_overlap)[:3])}')

        return score, reasons[:4]

    def _extract_sql_table_names(self, sql: str) -> list[str]:
        names: list[str] = []
        seen: set[str] = set()
        for _, table_name in self._sql_table_name_pattern.findall(sql or ''):
            normalized = str(table_name or '').strip().lower()
            if not normalized or normalized in seen:
                continue
            seen.add(normalized)
            names.append(normalized)
        return names

    def _remember_recent_query_tables(self, sql: str, tool_context: dict[str, Any] | None = None):
        if tool_context is None:
            return
        tool_context['recent_query_tables'] = self._extract_sql_table_names(sql)

    def _list_database_tables(self, tool_context: dict[str, Any] | None = None) -> dict[str, Any]:
        if tool_context is not None and tool_context.get('database_tables') is not None:
            return {'ok': True, 'data': tool_context.get('database_tables')}
        with session_scope() as db:
            result = sql_service.list_tables(db)
        data = result.get('data')
        if tool_context is not None:
            tool_context['database_tables'] = data
        return {'ok': True, 'data': data}

    def _describe_table(self, arguments: dict[str, Any], tool_context: dict[str, Any] | None = None) -> dict[str, Any]:
        table_name = (arguments.get('table_name') or '').strip()
        if not table_name:
            recent_query_tables = list((tool_context or {}).get('recent_query_tables') or [])
            if recent_query_tables:
                return {
                    'ok': False,
                    'message': 'table_name 不能为空。你最近查询里涉及的表有: ' + ', '.join(recent_query_tables[:5]),
                }
            return {'ok': False, 'message': 'table_name 不能为空'}
        normalized_table_name = table_name.lower()
        cached_schema = None
        if tool_context is not None:
            cached_schema = (tool_context.get('table_schemas') or {}).get(normalized_table_name)
        if cached_schema is not None:
            return {'ok': True, 'data': cached_schema}
        with session_scope() as db:
            result = sql_service.describe_table(table_name, db)
        data = result.get('data')
        if tool_context is not None:
            tool_context.setdefault('table_schemas', {})[normalized_table_name] = data
        return {'ok': True, 'data': data}

    def _query_database(self, arguments: dict[str, Any], tool_context: dict[str, Any] | None = None) -> dict[str, Any]:
        sql = (arguments.get('sql') or '').strip()
        if not sql:
            return {'ok': False, 'message': 'sql 不能为空'}
        first_word = sql.split()[0].upper() if sql.split() else ''
        if first_word != 'SELECT':
            return {'ok': False, 'message': '只允许 SELECT 查询，禁止写操作'}
        normalized_sql = sql.lower()
        prevalidation_hints = []
        if self._sql_reserved_identifier_pattern.search(normalized_sql):
            prevalidation_hints.append('表名 cast 是 PostgreSQL 关键字，查询时请写成 "cast"，例如 JOIN "cast" c ON ...。')
        if self._sql_in_subquery_alias_pattern.search(normalized_sql):
            prevalidation_hints.append('检测到 IN (<subquery>) 后直接追加别名。请移除该别名；只有 FROM (<subquery>) alias 或 JOIN (<subquery>) alias 才能起别名。')
        if prevalidation_hints:
            return {'ok': False, 'message': 'SQL 预校验未通过：' + ' '.join(prevalidation_hints)}
        self._remember_recent_query_tables(sql, tool_context)
        from app.schemas.sql import SQLExecuteParam
        try:
            with session_scope() as db:
                result = sql_service.execute_sql(SQLExecuteParam(sql=sql, max_rows=min(int(arguments.get('max_rows') or 100), 200)), db)
        except Exception as exc:
            message = str(exc)
            sql_hints = []
            if self._sql_reserved_identifier_pattern.search(normalized_sql):
                sql_hints.append('表名 cast 是 PostgreSQL 关键字，查询时请写成 "cast"，例如 JOIN "cast" c ON ...。')
            if self._sql_in_subquery_alias_pattern.search(normalized_sql):
                sql_hints.append('IN (...) 内部不要给子查询结果再写别名；别名应放在 FROM (<subquery>) alias 这种位置。')
            if sql_hints:
                return {'ok': False, 'message': message + ' SQL 提示：' + ' '.join(sql_hints)}
            return {'ok': False, 'message': message}
        return {'ok': True, 'data': result.get('data')}


    def _list_scheduler_functions(self) -> dict[str, Any]:
        data = []
        for item in FUNC_MAP:
            data.append({
                'func_name': item.get('func_name'),
                'func_label': item.get('func_label'),
                'func_args_rule': item.get('func_args_rule') or [],
                'access': 'mutating',
            })
        return {'ok': True, 'data': data}

    def _run_scheduler_function(self, arguments: dict[str, Any]) -> dict[str, Any]:
        import asyncio
        import threading

        func_name = arguments.get('func_name')
        task_args = arguments.get('task_args') or {}
        if not isinstance(task_args, dict):
            raise ValueError('task_args 必须是对象')

        func_info = find_func(func_name)
        if not func_info:
            raise ValueError(f'未找到调度函数: {func_name}')

        kwargs = dict(task_args)
        kwargs['_task_context'] = {
            'task_id': None,
            'task_name': arguments.get('task_name') or f'AI执行:{func_name}',
            'task_func': func_name,
            'task_cron': '',
            'task_args': dict(task_args),
            'push_enable': bool(arguments.get('push_enable')),
            'push_title_template': arguments.get('push_title_template'),
            'push_message_template': arguments.get('push_message_template'),
        }

        if asyncio.iscoroutinefunction(func_info['func']):
            threading.Thread(
                target=task_service.run_async_in_thread,
                kwargs={'async_func': func_info['func'], **kwargs},
                daemon=True,
            ).start()
        else:
            threading.Thread(
                target=func_info['func'],
                kwargs=kwargs,
                daemon=True,
            ).start()

        return {
            'ok': True,
            'message': '任务已开始执行',
            'data': {
                'func_name': func_name,
                'task_args': task_args,
            },
        }

    def _run_saved_task(self, arguments: dict[str, Any]) -> dict[str, Any]:
        with session_scope() as db:
            result = task_service.run_task(db, arguments.get('task_id'))
        return {'ok': True, 'data': self._normalize_result(result)}

    def _service_map(self) -> dict[str, Any]:
        return {
            'article_service': article_service,
            'cast_service': cast_service,
            'config_service': config_service,
            'download_log_service': download_log_service,
            'filter_service': filter_service,
            'movie_service': movie_service,
            'page_agent_service': page_agent_service,
            'priority_service': priority_service,
            'rank_service': rank_service,
            'rule_service': rule_service,
            'sql_service': sql_service,
            'subscribe_service': subscribe_service,
            'task_service': task_service,
            'token_service': token_service,
            'user_service': user_service,
        }

    def _service_call_is_mutating(self, service_name: str, function_name: str) -> bool:
        normalized_service = str(service_name or '').strip()
        normalized_name = str(function_name or '').strip().lower()
        if not normalized_service or not normalized_name:
            return True

        explicit_mutating_names = {
            'network_search_movies',
            'network_search_casts',
        }
        mutating_prefixes = (
            'create_', 'add_', 'insert_', 'save_', 'update_', 'set_', 'delete_', 'remove_',
            'drop_', 'truncate_', 'run_', 'sync_', 'download_', 'sub_', 'cancel_', 'pause_',
            'resume_', 'repair_', 'ensure_', 'migrate_', 'execute_',
        )
        readonly_prefixes = (
            'get_', 'list_', 'search_', 'find_', 'query_', 'load_', 'view_', 'analyze_', 'recommend_',
        )

        if normalized_name in explicit_mutating_names:
            return True
        if normalized_name.startswith(mutating_prefixes):
            return True
        if normalized_name.startswith(readonly_prefixes):
            return False
        return True

    def _list_service_functions(self) -> dict[str, Any]:
        import inspect

        data = []
        for service_name, service_module in self._service_map().items():
            functions = []
            for name, member in vars(service_module).items():
                if name.startswith('_') or not inspect.isfunction(member):
                    continue
                if getattr(member, '__module__', '') != service_module.__name__:
                    continue
                if service_name == 'article_service' and name == 'get_torrents':
                    continue
                signature = str(inspect.signature(member))
                functions.append({
                    'name': name,
                    'signature': signature,
                    'access': 'mutating' if self._service_call_is_mutating(service_name, name) else 'readonly',
                })
            functions.sort(key=lambda item: item['name'])
            data.append({'service': service_name, 'functions': functions})
        data.sort(key=lambda item: item['service'])
        return {'ok': True, 'data': data}

    def _call_service(self, arguments: dict[str, Any], allow_mutation: bool = True) -> dict[str, Any]:
        import inspect

        service_name = arguments.get('service')
        function_name = arguments.get('function')
        function_arguments = arguments.get('arguments') or {}
        if not isinstance(function_arguments, dict):
            raise ValueError('arguments 必须是对象')

        service_module = self._service_map().get(service_name)
        if service_module is None:
            raise ValueError(f'未知 service: {service_name}')

        target = getattr(service_module, function_name, None)
        if target is None or not inspect.isfunction(target):
            raise ValueError(f'未知函数: {service_name}.{function_name}')
        if function_name.startswith('_'):
            raise ValueError('不允许调用私有函数')
        if service_name == 'article_service' and function_name == 'get_torrents':
            raise ValueError('AI 不允许调用 article_service.get_torrents')
        if not allow_mutation and self._service_call_is_mutating(service_name, function_name):
            raise ValueError(
                f'当前请求只允许查询，不允许调用可能产生副作用的 service: {service_name}.{function_name}。'
                '若确实需要执行写操作，请明确说明创建、修改、下载、执行或调用 service。'
            )

        signature = inspect.signature(target)
        kwargs = dict(function_arguments)
        missing_required = []
        for name, parameter in signature.parameters.items():
            if name == 'db':
                continue
            if parameter.default is inspect._empty and name not in kwargs:
                missing_required.append(name)
                continue
            annotation = parameter.annotation
            if name in kwargs and isinstance(kwargs[name], dict) and isinstance(annotation, type) and issubclass(annotation, BaseModel):
                kwargs[name] = annotation(**kwargs[name])
        if missing_required:
            raise ValueError(f"调用 {service_name}.{function_name} 缺少必填参数: {', '.join(missing_required)}")
        with session_scope() as db:
            if 'db' in signature.parameters and 'db' not in kwargs:
                kwargs['db'] = db
            result = target(**kwargs)
        return {'ok': True, 'data': self._normalize_result(result)}

    def _has_explicit_mutation_intent(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        readonly_patterns = [
            r'搜索',
            r'搜一下',
            r'查一下',
            r'查询',
            r'查看',
            r'看看',
            r'详情',
            r'信息',
            r'介绍',
            r'对比',
            r'比较',
            r'状态',
            r'有没有',
            r'是否已订阅',
        ]
        has_readonly_intent = any(re.search(pattern, normalized, re.IGNORECASE) for pattern in readonly_patterns)

        patterns = [
            r'创建.*订阅',
            r'建立.*订阅',
            r'新增.*订阅',
            r'添加.*订阅',
            r'生成.*订阅计划',
            r'创建.*订阅计划',
            r'生成.*行动计划',
            r'创建.*行动计划',
            r'执行.*订阅计划',
            r'执行.*行动计划',
            r'确认执行',
            r'确认查看清单',
            r'暂停.*订阅',
            r'恢复.*订阅',
            r'取消.*订阅',
            r'删除.*订阅',
            r'帮我订阅',
            r'直接订阅',
            r'立即订阅',
            r'开始订阅',
            r'订阅(这个|這個|该|該|这部|這部|这位|這位|它|他|她|ta)',
            r'订阅\s*[a-z0-9]{2,}[\s-]*\d{2,}',
            r'创建.*令牌',
            r'生成.*令牌',
            r'新建.*令牌',
            r'创建.*token',
            r'生成.*token',
            r'新建.*token',
            r'下载(这篇|這篇|这个|這個|这几个|這幾個)',
            r'(手动|批量).*下载',
            r'下载.*(文章|帖子|资源|種子|种子)',
            r'下载\s*#?\d+',
            r'运行.*任务',
            r'执行.*任务',
            r'运行.*调度',
            r'调用.*service',
            r'调用.*服务',
        ]
        has_mutation_intent = any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)
        return has_mutation_intent and not (has_readonly_intent and not re.search(r'确认执行|确认查看清单|执行.*计划|暂停.*订阅|恢复.*订阅|取消.*订阅|删除.*订阅', normalized, re.IGNORECASE))

    def _movie_summary(self, movie: Movie | None) -> dict[str, Any]:
        if movie is None:
            return {}
        return {
            'movie_id': movie.id,
            'number': movie.number,
            'title': movie.title,
            'cn_title': movie.cn_title,
            'display_title': movie.cn_title or movie.title or movie.number,
            'release_date': movie.release_date.strftime('%Y-%m-%d') if movie.release_date else '',
            'banner': movie.banner,
            'series': movie.series or '',
            'producer': movie.producer or '',
            'publisher': movie.publisher or '',
            'still_photos': movie.still_photos or [],
            'cast_names': movie.cast_names or [],
        }

    def _cast_summary(self, cast: Cast | None) -> dict[str, Any]:
        if cast is None:
            return {}
        return {
            'cast_id': cast.id,
            'name': cast.name,
            'cn_name': cast.cn_name,
            'display_name': cast.cn_name or cast.name,
            'avatar': cast.avatar,
            'photo': cast.photo,
            'former_name': cast.former_name or [],
        }

    def _general_subscription_summary(self, general_subscribe: GeneralSubscribe | None) -> str:
        if general_subscribe is None:
            return ''
        parts = []
        if general_subscribe.number_prefix:
            parts.append(f'番号前缀={general_subscribe.number_prefix}')
        if general_subscribe.publisher:
            parts.append(f'发行商={general_subscribe.publisher}')
        if general_subscribe.series:
            parts.append(f'系列={general_subscribe.series}')
        if general_subscribe.producer:
            parts.append(f'制作商={general_subscribe.producer}')
        genres = [str(value).strip() for value in (general_subscribe.genres or []) if str(value).strip()]
        if genres:
            parts.append('类型=' + '/'.join(genres[:4]))
        return '；'.join(parts)

    def _get_movie_subscription_details_by_id(self, subscribe_id: int, db=None) -> dict[str, Any]:
        owns_session = db is None
        if owns_session:
            with session_scope() as local_db:
                return self._get_movie_subscription_details_by_id(subscribe_id, local_db)
        row = db.query(Subscribe, Movie).join(Movie, Movie.id == Subscribe.movie_id, isouter=True).filter(Subscribe.id == subscribe_id).first()
        if row is None:
            return {}
        subscribe, movie = row
        details = {
            'subscribe_id': subscribe.id,
            'id': subscribe.id,
            'status': subscribe.status or '',
            'filter_id': subscribe.filter_id,
            'priority_id': subscribe.priority_id,
            'pre_download_enabled': bool(subscribe.pre_download_enabled),
            'movie': self._movie_summary(movie),
        }
        details.update(details['movie'])
        return details

    def _get_cast_subscription_details_by_id(self, cast_subscribe_id: int, db=None) -> dict[str, Any]:
        owns_session = db is None
        if owns_session:
            with session_scope() as local_db:
                return self._get_cast_subscription_details_by_id(cast_subscribe_id, local_db)
        row = db.query(CastSubscribe, Cast).join(Cast, Cast.id == CastSubscribe.cast_id, isouter=True).filter(CastSubscribe.id == cast_subscribe_id).first()
        if row is None:
            return {}
        cast_subscribe, cast = row
        details = {
            'cast_subscribe_id': cast_subscribe.id,
            'id': cast_subscribe.id,
            'status': cast_subscribe.status or '',
            'filter_id': cast_subscribe.filter_id,
            'priority_id': cast_subscribe.priority_id,
            'max_coactors': cast_subscribe.max_coactors,
            'max_page': cast_subscribe.max_page,
            'replace_max_page': cast_subscribe.replace_max_page,
            'is_single': bool(cast_subscribe.is_single),
            'earliest_release_date': cast_subscribe.earliest_release_date.isoformat() if cast_subscribe.earliest_release_date else None,
            'exclude_vr': bool(cast_subscribe.exclude_vr),
            'cast': self._cast_summary(cast),
        }
        details.update(details['cast'])
        return details

    def _get_general_subscription_details(self, general_subscribe_id: int, db=None) -> dict[str, Any]:
        owns_session = db is None
        if owns_session:
            with session_scope() as local_db:
                return self._get_general_subscription_details(general_subscribe_id, local_db)
        general_subscribe = db.get(GeneralSubscribe, general_subscribe_id)
        if general_subscribe is None:
            return {}
        return {
            'general_subscribe_id': general_subscribe.id,
            'id': general_subscribe.id,
            'number_prefix': general_subscribe.number_prefix,
            'publisher': general_subscribe.publisher,
            'series': general_subscribe.series,
            'producer': general_subscribe.producer,
            'genres': list(general_subscribe.genres or []),
            'max_coactors': general_subscribe.max_coactors,
            'earliest_release_date': general_subscribe.earliest_release_date.isoformat() if general_subscribe.earliest_release_date else None,
            'exclude_vr': bool(general_subscribe.exclude_vr),
            'filter_id': general_subscribe.filter_id,
            'priority_id': general_subscribe.priority_id,
            'status': general_subscribe.status or '',
            'summary': self._general_subscription_summary(general_subscribe),
        }

    def _build_direct_tool_response(
        self,
        executed_tool_results: list[tuple[str | None, dict[str, Any]]],
        attachments: list[AIAttachment],
        buttons: list[AIButton],
    ) -> AIChatResponse | None:
        if len(executed_tool_results) != 1:
            return None
        tool_name, result = executed_tool_results[0]
        if not TOOL_METADATA.get(tool_name or '', {}).get('direct_output'):
            return None
        text = self._format_direct_tool_result(tool_name, result)
        if not text:
            return None
        text = self._append_button_hint(tool_name, text, buttons)
        return AIChatResponse(text=text, attachments=attachments, buttons=buttons)

    def _format_direct_tool_result(self, tool_name: str | None, result: dict[str, Any]) -> str:
        return format_direct_tool_result(tool_name, result)

    def _append_button_hint(self, tool_name: str | None, text: str, buttons: list[AIButton] | None) -> str:
        return append_button_hint(tool_name, text, bool(buttons))

    def _format_article_search_result(self, data: dict[str, Any]) -> str:
        items = list((data or {}).get('items') or [])
        total = int((data or {}).get('total') or len(items))
        if not items:
            return '没有找到匹配的文章。'
        lines = [f'共找到 {total} 篇文章，当前展示 {min(len(items), 5)} 篇：']
        for index, item in enumerate(items[:5], start=1):
            tid = str(item.get('tid') or item.get('article_id') or '-').strip()
            website = str(item.get('website') or '-').strip()
            title = str(item.get('title') or '-').strip()
            section = str(item.get('section') or '-').strip()
            stock = '已下载' if item.get('in_stock') else '未下载'
            lines.append(f'{index}. #{tid} [{website}] {title} | {section} | {stock}')
        return '\n'.join(lines)


        items = list((data or {}).get('items') or [])
        total = int((data or {}).get('total') or len(items))
        if not items:
            return '当前没有匹配的影片订阅。'
        lines = [f'📚 共找到 {total} 条影片订阅，当前展示 {min(len(items), 5)} 条：']
        for index, item in enumerate(items[:5], start=1):
            number = str(item.get('number') or item.get('movie_number') or '-').strip()
            title = str(item.get('cn_title') or item.get('title') or item.get('display_title') or '-').strip()
            status = str(item.get('status') or '-').strip()
            lines.append(f'{index}. 🎬 {number} {title} | {status}')
        return '\n'.join(lines)

    def _format_cast_subscription_result(self, data: dict[str, Any]) -> str:
        items = list((data or {}).get('items') or [])
        total = int((data or {}).get('total') or len(items))
        if not items:
            return '当前没有匹配的演员订阅。'
        lines = [f'📚 共找到 {total} 条演员订阅，当前展示 {min(len(items), 5)} 条：']
        for index, item in enumerate(items[:5], start=1):
            name = str(item.get('cn_name') or item.get('name') or item.get('display_name') or '-').strip()
            status = str(item.get('status') or '-').strip()
            lines.append(f'{index}. 👤 {name} | {status}')
        return '\n'.join(lines)


    def _build_tool_buttons(self, tool_name: str | None, result: dict[str, Any]) -> list[AIButton]:
        data = (result or {}).get('data') or {}
        if tool_name == 'search_movies':
            items = data.get('items') if isinstance(data, dict) else []
            source = str(data.get('source') or '').strip() if isinstance(data, dict) else ''
            total = int(data.get('total') or len(items or [])) if isinstance(data, dict) else len(items or [])
            return self._build_movie_result_buttons(items, source=source, total=total)
        if tool_name == 'search_casts':
            items = data.get('items') if isinstance(data, dict) else []
            source = str(data.get('source') or '').strip() if isinstance(data, dict) else ''
            total = int(data.get('total') or len(items or [])) if isinstance(data, dict) else len(items or [])
            return self._build_cast_result_buttons(items, source=source, total=total)
        if tool_name == 'batch_search_movies_by_numbers':
            items = [item.get('movie') or {} for item in list(data.get('items') or []) if item.get('matched') and isinstance(item.get('movie'), dict)]
            return self._build_movie_result_buttons(items)
        if tool_name == 'batch_search_casts':
            items = [item.get('cast') or {} for item in list(data.get('items') or []) if item.get('matched') and isinstance(item.get('cast'), dict)]
            return self._build_cast_result_buttons(items)
        if tool_name == 'list_movie_subscriptions':
            items = data.get('items') if isinstance(data, dict) else []
            return self._build_movie_subscription_buttons(items)
        if tool_name == 'list_cast_subscriptions':
            items = data.get('items') if isinstance(data, dict) else []
            return self._build_cast_subscription_buttons(items)
        if tool_name == 'list_general_subscriptions':
            items = data.get('items') if isinstance(data, dict) else []
            return self._build_general_subscription_buttons(items)
        if tool_name == 'get_general_subscription_options':
            return self._build_general_subscription_option_buttons(data)
        if tool_name == 'diagnose_subscriptions':
            return self._build_diagnosis_buttons(data)
        if tool_name == 'suggest_subscription_optimizations':
            return self._build_optimization_buttons(data)
        if tool_name == 'diagnose_subscription_cleanup_candidates':
            return self._build_cleanup_candidate_buttons(data)
        if tool_name == 'review_subscription_cleanup_candidates':
            return self._build_review_cleanup_buttons(data)
        if tool_name == 'summarize_subscription_report':
            return self._build_report_summary_buttons(data)
        if tool_name == 'inspect_scheduler_tasks':
            return self._build_scheduler_inspection_buttons(data)
        if tool_name == 'list_cast_ranks':
            items = data.get('cast_ranks') if isinstance(data, dict) else []
            return self._build_cast_rank_buttons(items)
        if tool_name == 'view_cast_rank':
            items = data.get('casts') if isinstance(data, dict) else []
            return self._build_cast_rank_detail_buttons(items)
        if tool_name == 'share_cast_rank':
            items = data.get('casts') if isinstance(data, dict) else []
            normalized_items = [item.get('cast') or {} for item in list(items or []) if isinstance(item, dict)]
            return self._build_cast_rank_detail_buttons(normalized_items)
        if tool_name == 'recommend_movies_from_rank_frequency':
            items = data.get('items') if isinstance(data, dict) else []
            return self._build_movie_result_buttons(items)
        if tool_name == 'analyze_movie_rank_cast_frequency':
            items = data.get('items') if isinstance(data, dict) else []
            return self._build_cast_result_buttons(items)
        if tool_name == 'recommend_movies_by_subscriptions':
            items = data.get('items') if isinstance(data, dict) else []
            return self._build_movie_result_buttons(items)
        if tool_name == 'recommend_cast_subscriptions_from_completed_movies':
            items = data.get('items') if isinstance(data, dict) else []
            return self._build_cast_result_buttons(items)
        if tool_name == 'compare_subscription_targets':
            return self._build_compare_subscription_target_buttons(data)
        if tool_name == 'compare_analysis_snapshot':
            return self._build_analysis_snapshot_buttons(data)
        if tool_name == 'explain_article_match':
            article = data.get('article') if isinstance(data, dict) else {}
            candidates = data.get('movie_candidates') if isinstance(data, dict) else []
            buttons = []
            if isinstance(article, dict):
                buttons.extend(self._build_article_result_buttons([article]))
            buttons.extend(self._build_movie_result_buttons(candidates))
            return buttons[:4]
        if tool_name == 'get_version_info':
            return self._build_version_info_buttons(data)
        if tool_name == 'update_movie_subscription_status':
            return self._build_movie_subscription_detail_buttons(data)
        if tool_name == 'execute_movie_subscription_download':
            return self._build_movie_subscription_detail_buttons(data)
        if tool_name == 'update_movie_subscription':
            return self._build_movie_subscription_detail_buttons(data)
        if tool_name == 'update_cast_subscription_status':
            return self._build_cast_subscription_detail_buttons(data)
        if tool_name == 'update_cast_subscription':
            return self._build_cast_subscription_detail_buttons(data)
        if tool_name == 'update_general_subscription_status':
            return self._build_general_subscription_detail_buttons(data)
        if tool_name == 'update_general_subscription':
            return self._build_general_subscription_detail_buttons(data)
        return []

    def _build_version_info_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        payload = data if isinstance(data, dict) else {}
        buttons: list[AIButton] = []
        release_notes_url = str(payload.get('release_notes_url') or '').strip()
        docker_hub_url = str(payload.get('docker_hub_url') or '').strip()
        if release_notes_url:
            buttons.append(AIButton(text='查看更新说明', url=release_notes_url))
        if docker_hub_url:
            buttons.append(AIButton(text='打开 Docker Hub', url=docker_hub_url))
        return buttons[:2]

    def _build_movie_subscription_buttons(self, items: list[dict[str, Any]] | None) -> list[AIButton]:
        buttons: list[AIButton] = []
        for item in list(items or [])[:3]:
            subscribe_id = item.get('subscribe_id') or item.get('id')
            movie_id = item.get('movie_id') or item.get('id')
            if not subscribe_id:
                continue
            number = str(item.get('number') or subscribe_id).strip()
            if movie_id:
                buttons.append(AIButton(text=f'详情 {number}', callback_data=f'tgai:view_movie:{movie_id}'))
            status = str(item.get('status') or '').strip().lower()
            if status == 'active':
                buttons.append(AIButton(text=f'暂停 {number}', callback_data=f'tgai:pause_movie_sub:{subscribe_id}'))
                buttons.append(AIButton(text=f'执行 {number}', callback_data=f'tgai:execute_movie_sub:{subscribe_id}'))
            if status == 'paused':
                buttons.append(AIButton(text=f'恢复 {number}', callback_data=f'tgai:resume_movie_sub:{subscribe_id}'))
            if status in {'active', 'paused'}:
                buttons.append(AIButton(text=f'取消 {number}', callback_data=f'tgai:cancel_movie_sub:{subscribe_id}'))
        return buttons

    def _build_cast_subscription_buttons(self, items: list[dict[str, Any]] | None) -> list[AIButton]:
        buttons: list[AIButton] = []
        for item in list(items or [])[:3]:
            subscribe = item.get('subscribe') or {}
            subscribe_id = subscribe.get('id') or item.get('cast_subscribe_id')
            cast_id = item.get('cast_id') or item.get('id')
            if not subscribe_id:
                continue
            name = str(item.get('cn_name') or item.get('name') or item.get('display_name') or subscribe_id).strip()
            if cast_id:
                buttons.append(AIButton(text=f'详情 {name[:8]}', callback_data=f'tgai:view_cast:{cast_id}'))
            status = str(subscribe.get('status') or item.get('status') or '').strip().lower()
            if status == 'active':
                buttons.append(AIButton(text=f'暂停 {name[:8]}', callback_data=f'tgai:pause_cast_sub:{subscribe_id}'))
            if status == 'paused':
                buttons.append(AIButton(text=f'恢复 {name[:8]}', callback_data=f'tgai:resume_cast_sub:{subscribe_id}'))
            if status in {'active', 'paused'}:
                buttons.append(AIButton(text=f'取消 {name[:8]}', callback_data=f'tgai:cancel_cast_sub:{subscribe_id}'))
        return buttons

    def _build_general_subscription_buttons(self, items: list[dict[str, Any]] | None) -> list[AIButton]:
        buttons: list[AIButton] = []
        for item in list(items or [])[:3]:
            subscribe_id = item.get('id') or item.get('general_subscribe_id')
            if not subscribe_id:
                continue
            label = str(item.get('number_prefix') or item.get('publisher') or item.get('series') or item.get('producer') or subscribe_id).strip()
            buttons.append(AIButton(text=f'详情 {label[:8]}', callback_data=f'tgai:view_general_sub:{subscribe_id}'))
            status = str(item.get('status') or '').strip().lower()
            if status == 'active':
                buttons.append(AIButton(text=f'暂停 {label[:8]}', callback_data=f'tgai:pause_general_sub:{subscribe_id}'))
            if status == 'paused':
                buttons.append(AIButton(text=f'恢复 {label[:8]}', callback_data=f'tgai:resume_general_sub:{subscribe_id}'))
            if status in {'active', 'paused'}:
                buttons.append(AIButton(text=f'取消 {label[:8]}', callback_data=f'tgai:cancel_general_sub:{subscribe_id}'))
        return buttons

    def _build_cast_rank_buttons(self, items: list[dict[str, Any]] | None) -> list[AIButton]:
        buttons: list[AIButton] = []
        for item in list(items or [])[:3]:
            rank_name = str(item.get('rank_name') or '').strip()
            if not rank_name:
                continue
            buttons.append(AIButton(text=f'查看 {rank_name[:8]}', callback_data=f'tgai:view_cast_rank:{rank_name}'))
        return buttons[:3]

    def _build_cast_rank_detail_buttons(self, items: list[dict[str, Any]] | None) -> list[AIButton]:
        normalized_items = list(items or [])
        return self._build_cast_result_buttons(normalized_items)

    def _build_compare_subscription_target_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        payload = data if isinstance(data, dict) else {}
        buttons: list[AIButton] = []
        movie_items = list(payload.get('movie_items') or [])
        cast_items = list(payload.get('cast_items') or [])

        for item in movie_items[:2]:
            movie_id = item.get('movie_id')
            number = str(item.get('number') or item.get('query') or '').strip()
            if not movie_id:
                continue
            buttons.append(AIButton(text=f'影片 {number[:8]}', callback_data=f'tgai:view_movie:{movie_id}'))
        for item in cast_items[:2]:
            cast_id = item.get('cast_id')
            name = str(item.get('display_name') or item.get('query') or '').strip()
            if not cast_id:
                continue
            buttons.append(AIButton(text=f'演员 {name[:8]}', callback_data=f'tgai:view_cast:{cast_id}'))
        return buttons[:4]

    def _build_diagnosis_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        payload = data if isinstance(data, dict) else {}
        buttons: list[AIButton] = []

        if payload.get('movie_total'):
            buttons.append(AIButton(text='影片订阅列表', callback_data='tgai:list_movie_subscriptions'))
        if payload.get('cast_total'):
            buttons.append(AIButton(text='演员订阅列表', callback_data='tgai:list_cast_subscriptions'))
        if payload.get('general_total'):
            buttons.append(AIButton(text='综合订阅列表', callback_data='tgai:list_general_subscriptions'))
        if any(payload.get(key) for key in ('duplicate_movie_targets', 'general_without_conditions', 'general_conflicting_preferences')):
            buttons.append(AIButton(text='查看清理候选', callback_data='tgai:diagnose_cleanup_candidates'))
        return buttons[:4]

    def _build_cleanup_candidate_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        payload = data if isinstance(data, dict) else {}
        buttons: list[AIButton] = []
        items = list(payload.get('items') or [])

        for item in items:
            candidate_type = str(item.get('candidate_type') or '').strip()
            if candidate_type != 'general_duplicate_signature':
                continue
            general_items = list(((item.get('sources') or {}).get('general_subscribes') or []))
            if general_items:
                general_id = general_items[0].get('id')
                if general_id:
                    buttons.append(AIButton(text=f'查看综合订阅 #{general_id}', callback_data=f'tgai:view_general_sub:{general_id}'))
                    buttons.append(AIButton(text=f'生成复核包 #{general_id}', callback_data=f'tgai:review_cleanup_candidate:{general_id}'))
                    break

        if not buttons:
            buttons.append(AIButton(text='综合订阅列表', callback_data='tgai:list_general_subscriptions'))
        return buttons[:4]

    def _build_optimization_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        payload = data if isinstance(data, dict) else {}
        buttons: list[AIButton] = []
        items = list(payload.get('items') or [])

        for item in items:
            target_type = str(item.get('target_type') or '').strip()
            target_id = item.get('target_id')
            if not target_id:
                continue
            if target_type == 'movie_subscription':
                buttons.append(AIButton(text=f'查看影片订阅 #{target_id}', callback_data=f'tgai:view_movie_sub:{target_id}'))
            elif target_type == 'cast_subscription':
                buttons.append(AIButton(text=f'查看演员订阅 #{target_id}', callback_data=f'tgai:view_cast_sub:{target_id}'))
            elif target_type == 'general_subscription':
                buttons.append(AIButton(text=f'查看综合订阅 #{target_id}', callback_data=f'tgai:view_general_sub:{target_id}'))
            if len(buttons) >= 3:
                break

        if any(str(item.get('target_type') or '').strip() == 'general_subscription' for item in items):
            buttons.append(AIButton(text='综合订阅列表', callback_data='tgai:list_general_subscriptions'))
        return buttons[:4]

    def _build_review_cleanup_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        payload = data if isinstance(data, dict) else {}
        buttons: list[AIButton] = []
        general_ids = [item for item in (payload.get('general_subscribe_ids') or []) if item not in [None, '']]
        for general_id in general_ids[:2]:
            buttons.append(AIButton(text=f'查看综合订阅 #{general_id}', callback_data=f'tgai:view_general_sub:{general_id}'))
        buttons.append(AIButton(text='查看复核包', callback_data='tgai:view_pending_review'))
        buttons.append(AIButton(text='生成计划', callback_data='tgai:generate_plan_from_review'))
        return buttons[:4]

    def _build_report_summary_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        return [
            AIButton(text='影片订阅列表', callback_data='tgai:list_movie_subscriptions'),
            AIButton(text='演员订阅列表', callback_data='tgai:list_cast_subscriptions'),
            AIButton(text='综合订阅列表', callback_data='tgai:list_general_subscriptions'),
            AIButton(text='调度概览', callback_data='tgai:inspect_scheduler_tasks'),
        ]

    def _build_scheduler_inspection_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        return [
            AIButton(text='刷新调度概览', callback_data='tgai:inspect_scheduler_tasks'),
            AIButton(text='订阅诊断', callback_data='tgai:diagnose_subscriptions'),
        ]

    def _build_general_subscription_option_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        return [
            AIButton(text='综合订阅列表', callback_data='tgai:list_general_subscriptions'),
            AIButton(text='订阅诊断', callback_data='tgai:diagnose_subscriptions'),
        ]

    def _build_analysis_snapshot_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        return []

    def _build_movie_subscription_detail_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        payload = data if isinstance(data, dict) else {}
        subscribe_id = payload.get('subscribe_id') or payload.get('id')
        movie = payload.get('movie') or {}
        movie_id = movie.get('movie_id') or payload.get('movie_id')
        buttons: list[AIButton] = []
        if movie_id:
            buttons.append(AIButton(text='查看影片详情', callback_data=f'tgai:view_movie:{movie_id}'))
        status = str(payload.get('status') or '').strip().lower()
        if subscribe_id and status == 'active':
            buttons.append(AIButton(text='暂停订阅', callback_data=f'tgai:pause_movie_sub:{subscribe_id}'))
            buttons.append(AIButton(text='执行一次', callback_data=f'tgai:execute_movie_sub:{subscribe_id}'))
        elif subscribe_id and status == 'paused':
            buttons.append(AIButton(text='恢复订阅', callback_data=f'tgai:resume_movie_sub:{subscribe_id}'))
        if subscribe_id and status in {'active', 'paused'}:
            buttons.append(AIButton(text='取消订阅', callback_data=f'tgai:cancel_movie_sub:{subscribe_id}'))
        return buttons[:4]

    def _build_cast_subscription_detail_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        payload = data if isinstance(data, dict) else {}
        subscribe_id = payload.get('cast_subscribe_id') or payload.get('id')
        cast = payload.get('cast') or {}
        cast_id = cast.get('cast_id') or payload.get('cast_id')
        buttons: list[AIButton] = []
        if cast_id:
            buttons.append(AIButton(text='查看演员详情', callback_data=f'tgai:view_cast:{cast_id}'))
        status = str(payload.get('status') or '').strip().lower()
        if subscribe_id and status == 'active':
            buttons.append(AIButton(text='暂停订阅', callback_data=f'tgai:pause_cast_sub:{subscribe_id}'))
        elif subscribe_id and status == 'paused':
            buttons.append(AIButton(text='恢复订阅', callback_data=f'tgai:resume_cast_sub:{subscribe_id}'))
        if subscribe_id and status in {'active', 'paused'}:
            buttons.append(AIButton(text='取消订阅', callback_data=f'tgai:cancel_cast_sub:{subscribe_id}'))
        return buttons[:4]

    def _build_general_subscription_detail_buttons(self, data: dict[str, Any] | None) -> list[AIButton]:
        payload = data if isinstance(data, dict) else {}
        subscribe_id = payload.get('general_subscribe_id') or payload.get('id')
        buttons: list[AIButton] = []
        if subscribe_id:
            buttons.append(AIButton(text='刷新综合订阅详情', callback_data=f'tgai:view_general_sub:{subscribe_id}'))
        status = str(payload.get('status') or '').strip().lower()
        if subscribe_id and status == 'active':
            buttons.append(AIButton(text='暂停综合订阅', callback_data=f'tgai:pause_general_sub:{subscribe_id}'))
        elif subscribe_id and status == 'paused':
            buttons.append(AIButton(text='恢复综合订阅', callback_data=f'tgai:resume_general_sub:{subscribe_id}'))
        if subscribe_id and status in {'active', 'paused'}:
            buttons.append(AIButton(text='取消综合订阅', callback_data=f'tgai:cancel_general_sub:{subscribe_id}'))
        return buttons[:4]

    def _build_movie_result_buttons(
        self,
        items: list[dict[str, Any]] | None,
        source: str = '',
        total: int | None = None,
    ) -> list[AIButton]:
        buttons: list[AIButton] = []
        item_list = list(items or [])
        is_single_network_result = bool(source) and item_list and ((total or len(item_list)) == 1 or len(item_list) == 1)
        if is_single_network_result:
            item = item_list[0]
            movie_id = item.get('movie_id') or item.get('id')
            if not movie_id:
                return []
            number = str(item.get('number') or movie_id).strip()
            if not item.get('subscribe_id'):
                buttons.append(AIButton(text='订阅该影片', callback_data=f'tgai:subscribe_movie:{movie_id}'))
            buttons.append(AIButton(text=f'查看详情 {number}', callback_data=f'tgai:view_movie:{movie_id}'))
            return buttons
        for item in item_list[:3]:
            movie_id = item.get('movie_id') or item.get('id')
            if not movie_id:
                continue
            number = str(item.get('number') or movie_id).strip()
            buttons.append(AIButton(text=f'详情 {number}', callback_data=f'tgai:view_movie:{movie_id}'))
            if not item.get('subscribe_id'):
                buttons.append(AIButton(text=f'订阅 {number}', callback_data=f'tgai:subscribe_movie:{movie_id}'))
        return buttons

    def _build_article_result_buttons(self, items: list[dict[str, Any]] | None) -> list[AIButton]:
        buttons: list[AIButton] = []
        for item in (items or [])[:3]:
            article_id = item.get('article_id') or item.get('id')
            if not article_id:
                continue
            label = str(item.get('tid') or article_id).strip()
            buttons.append(AIButton(text=f'详情 #{label}', callback_data=f'tgai:view_article:{article_id}'))
            if not bool(item.get('in_stock')):
                buttons.append(AIButton(text=f'下载 #{label}', callback_data=f'tgai:download_article:{article_id}'))
        return buttons

    def _build_cast_result_buttons(
        self,
        items: list[dict[str, Any]] | None,
        source: str = '',
        total: int | None = None,
    ) -> list[AIButton]:
        buttons: list[AIButton] = []
        item_list = list(items or [])
        is_single_network_result = bool(source) and item_list and ((total or len(item_list)) == 1 or len(item_list) == 1)
        if is_single_network_result:
            item = item_list[0]
            cast_data = item.get('cast') if isinstance(item.get('cast'), dict) else item
            subscribe_data = item.get('subscribe') if isinstance(item.get('subscribe'), dict) else item
            cast_id = cast_data.get('cast_id') or cast_data.get('id')
            if not cast_id:
                return []
            label = str(cast_data.get('cn_name') or cast_data.get('name') or cast_data.get('display_name') or cast_id).strip()
            if not (subscribe_data.get('id') or subscribe_data.get('cast_subscribe_id')):
                buttons.append(AIButton(text='订阅该演员', callback_data=f'tgai:subscribe_cast:{cast_id}'))
            buttons.append(AIButton(text=f'查看详情 {label[:8]}', callback_data=f'tgai:view_cast:{cast_id}'))
            return buttons
        for item in item_list[:3]:
            cast_data = item.get('cast') if isinstance(item.get('cast'), dict) else item
            subscribe_data = item.get('subscribe') if isinstance(item.get('subscribe'), dict) else item
            cast_id = cast_data.get('cast_id') or cast_data.get('id')
            if not cast_id:
                continue
            label = str(cast_data.get('cn_name') or cast_data.get('name') or cast_data.get('display_name') or cast_id).strip()
            buttons.append(AIButton(text=f'详情 {label[:8]}', callback_data=f'tgai:view_cast:{cast_id}'))
            if not (subscribe_data.get('id') or subscribe_data.get('cast_subscribe_id')):
                buttons.append(AIButton(text=f'订阅 {label[:8]}', callback_data=f'tgai:subscribe_cast:{cast_id}'))
        return buttons

    def get_movie_detail_response(self, movie_id: int) -> AIChatResponse:
        details = self._get_movie_details(movie_id)
        if not details:
            return AIChatResponse(text='影片不存在。')
        title = details.get('display_title') or details.get('cn_title') or details.get('title') or details.get('number') or ''
        lines = [
            f"🎬 影片详情：{details.get('number') or movie_id}",
            f"📝 标题：{title}",
            f"📅 发布日期：{details.get('release_date') or '-'}",
            f"📌 订阅状态：{details.get('status') or 'released'}",
        ]
        cast_names = [str(name).strip() for name in (details.get('cast_names') or []) if str(name).strip()]
        if cast_names:
            lines.append(f"👥 关联演员：{', '.join(cast_names[:8])}")
        series = str(details.get('series') or '').strip()
        if series:
            lines.append(f"🧩 系列：{series}")
        publisher = str(details.get('publisher') or '').strip()
        if publisher:
            lines.append(f"🏢 发行商：{publisher}")
        producer = str(details.get('producer') or '').strip()
        if producer and producer != publisher:
            lines.append(f"🎞️ 制作商：{producer}")
        attachments = build_movie_detail_attachments(details, AIAttachment)
        buttons = [AIButton(text='刷新影片详情', callback_data=f'tgai:view_movie:{movie_id}')]
        if not details.get('subscribe_id'):
            buttons.append(AIButton(text='订阅该影片', callback_data=f'tgai:subscribe_movie:{movie_id}'))
        return AIChatResponse(
            text='\n'.join(lines),
            attachments=attachments,
            buttons=buttons,
        )


    def get_movie_subscription_detail_response(self, subscribe_id: int) -> AIChatResponse:
        details = self._get_movie_subscription_details_by_id(subscribe_id)
        if not details:
            return AIChatResponse(text='影片订阅不存在。')
        movie = details.get('movie') or {}
        title = movie.get('display_title') or movie.get('cn_title') or movie.get('title') or movie.get('number') or ''
        lines = [
            f"🎬 影片订阅：#{details.get('subscribe_id') or subscribe_id}",
            f"🎞️ 影片：{movie.get('number') or details.get('number') or '-'} {title}".strip(),
            f"📌 状态：{details.get('status') or '-'}",
            f"🧰 过滤器 ID：{details.get('filter_id') if details.get('filter_id') not in [None, ''] else '-'}",
            f"🏁 优先级 ID：{details.get('priority_id') if details.get('priority_id') not in [None, ''] else '-'}",
            f"⏬ 预下载：{'开启' if details.get('pre_download_enabled') else '关闭'}",
        ]
        attachments = build_movie_detail_attachments(movie or details, AIAttachment)
        buttons = self._build_movie_subscription_detail_buttons(details)
        return AIChatResponse(text='\n'.join(lines), attachments=attachments, buttons=buttons)


    def subscribe_movie_response(self, movie_id: int) -> AIChatResponse:
        result = self._subscribe_movie({'movie_id': movie_id})
        movie = ((result.get('data') or {}).get('movie') or {})
        title = movie.get('display_title') or movie.get('cn_title') or movie.get('title') or movie.get('number') or ''
        number = movie.get('number') or movie_id
        message = result.get('message') or ('影片订阅已创建。' if result.get('ok') else '创建影片订阅失败。')
        text = f"✅ {message}\n🎬 影片：{number} {title}".strip()
        attachment = build_movie_attachment(movie, AIAttachment)
        return AIChatResponse(
            text=text,
            attachments=[attachment] if attachment is not None else [],
            buttons=[AIButton(text='查看影片详情', callback_data=f'tgai:view_movie:{movie_id}')],
        )

    def get_cast_detail_response(self, cast_id: int) -> AIChatResponse:
        details = self._get_cast_details(cast_id)
        if not details:
            return AIChatResponse(text='演员不存在。')
        name = details.get('display_name') or details.get('cn_name') or details.get('name') or str(cast_id)
        lines = [
            f"👤 演员详情：{name}",
            f"📝 原名：{details.get('name') or '-'}",
            f"📌 订阅状态：{details.get('status') or 'unsubscribed'}",
        ]
        attachments = []
        photo = str(details.get('avatar') or details.get('photo') or '').strip()
        if photo:
            attachments.append(AIAttachment(image_url=photo, caption=name[:1024]))
        buttons = [AIButton(text='刷新演员详情', callback_data=f'tgai:view_cast:{cast_id}')]
        if not details.get('cast_subscribe_id'):
            buttons.append(AIButton(text='订阅该演员', callback_data=f'tgai:subscribe_cast:{cast_id}'))
        return AIChatResponse(text='\n'.join(lines), attachments=attachments, buttons=buttons)


    def get_cast_subscription_detail_response(self, cast_subscribe_id: int) -> AIChatResponse:
        details = self._get_cast_subscription_details_by_id(cast_subscribe_id)
        if not details:
            return AIChatResponse(text='演员订阅不存在。')
        cast = details.get('cast') or {}
        name = cast.get('display_name') or cast.get('cn_name') or cast.get('name') or str(cast_subscribe_id)
        lines = [
            f"👤 演员订阅：#{details.get('cast_subscribe_id') or cast_subscribe_id}",
            f"📝 演员：{name}",
            f"📌 状态：{details.get('status') or '-'}",
            f"🧰 过滤器 ID：{details.get('filter_id') if details.get('filter_id') not in [None, ''] else '-'}",
            f"🏁 优先级 ID：{details.get('priority_id') if details.get('priority_id') not in [None, ''] else '-'}",
            f"👥 最大共演：{details.get('max_coactors') if details.get('max_coactors') not in [None, ''] else '-'}",
            f"📄 最大页数：{details.get('max_page') if details.get('max_page') not in [None, ''] else '-'}",
            f"🔁 替换页数：{details.get('replace_max_page') if details.get('replace_max_page') not in [None, ''] else '-'}",
            f"🎯 单体优先：{'是' if details.get('is_single') else '否'}",
            f"📅 最早日期：{details.get('earliest_release_date') or '-'}",
            f"🥽 排除 VR：{'是' if details.get('exclude_vr') else '否'}",
        ]
        attachments = []
        photo = str(cast.get('avatar') or cast.get('photo') or details.get('avatar') or details.get('photo') or '').strip()
        if photo:
            attachments.append(AIAttachment(image_url=photo, caption=name[:1024]))
        buttons = self._build_cast_subscription_detail_buttons(details)
        return AIChatResponse(text='\n'.join(lines), attachments=attachments, buttons=buttons)


    def subscribe_cast_response(self, cast_id: int) -> AIChatResponse:
        result = self._subscribe_cast({'cast_id': cast_id})
        details = self._get_cast_details(cast_id)
        name = details.get('display_name') or details.get('cn_name') or details.get('name') or str(cast_id)
        photo = str(details.get('avatar') or details.get('photo') or '').strip()
        attachments = [AIAttachment(image_url=photo, caption=name[:1024])] if photo else []
        message = result.get('message') or ('演员订阅已创建。' if result.get('ok') else '创建演员订阅失败。')
        return AIChatResponse(
            text=f"✅ {message}\n👤 演员：{name}",
            attachments=attachments,
            buttons=[AIButton(text='查看演员详情', callback_data=f'tgai:view_cast:{cast_id}')],
        )


    def get_general_subscription_detail_response(self, general_subscribe_id: int) -> AIChatResponse:
        details = self._get_general_subscription_details(general_subscribe_id)
        if not details:
            return AIChatResponse(text='综合订阅不存在。')
        summary = str(details.get('summary') or '').strip()
        genres = [str(item).strip() for item in (details.get('genres') or []) if str(item).strip()]
        lines = [
            f"🧩 综合订阅：#{details.get('general_subscribe_id') or general_subscribe_id}",
            f"📌 状态：{details.get('status') or '-'}",
            f"📝 条件摘要：{summary or '未设置'}",
            f"🧰 过滤器 ID：{details.get('filter_id') if details.get('filter_id') not in [None, ''] else '-'}",
            f"🏁 优先级 ID：{details.get('priority_id') if details.get('priority_id') not in [None, ''] else '-'}",
            f"👥 最大共演：{details.get('max_coactors') if details.get('max_coactors') not in [None, ''] else '-'}",
            f"📅 最早日期：{details.get('earliest_release_date') or '-'}",
            f"🥽 排除 VR：{'是' if details.get('exclude_vr') else '否'}",
            f"🏷️ 类型：{' / '.join(genres) if genres else '未设置'}",
        ]
        number_prefix = str(details.get('number_prefix') or '').strip()
        publisher = str(details.get('publisher') or '').strip()
        series = str(details.get('series') or '').strip()
        producer = str(details.get('producer') or '').strip()
        if number_prefix:
            lines.append(f"🔢 番号前缀：{number_prefix}")
        if publisher:
            lines.append(f"🏢 发行商：{publisher}")
        if series:
            lines.append(f"🧩 系列：{series}")
        if producer:
            lines.append(f"🎞️ 制作商：{producer}")
        return AIChatResponse(text='\n'.join(lines), buttons=self._build_general_subscription_detail_buttons(details))

    def _subscription_action_response(self, result: dict[str, Any]) -> AIChatResponse:
        tool_name = None
        data = result.get('data') or {}
        if 'general_subscribe_id' in data:
            tool_name = 'update_general_subscription_status'
        elif 'cast_subscribe_id' in data:
            tool_name = 'update_cast_subscription_status'
        elif 'subscribe_id' in data and ('article' in data or result.get('message')):
            tool_name = 'execute_movie_subscription_download'
        elif 'subscribe_id' in data:
            tool_name = 'update_movie_subscription_status'
        text = self._append_button_hint(tool_name, self._format_direct_tool_result(tool_name, result), self._build_tool_buttons(tool_name, result))
        attachments = self._collect_movie_attachments(result)
        buttons = self._build_tool_buttons(tool_name, result)
        return AIChatResponse(text=text, attachments=attachments, buttons=buttons)


    def get_article_detail_response(self, article_id: int) -> AIChatResponse:
        details = self._get_article_details(article_id)
        if not details:
            return AIChatResponse(text='文章不存在。')
        lines = [
            f"文章详情：#{details.get('tid') or article_id}",
            f"标题：{details.get('title') or '-'}",
            f"站点：{details.get('website') or '-'}",
            f"版块：{details.get('section') or '-'}",
            f"分类：{details.get('category') or '-'}",
            f"发布日期：{details.get('publish_date') or '-'}",
            f"已下载：{'是' if details.get('in_stock') else '否'}",
        ]
        attachment = build_article_attachment(details, AIAttachment)
        buttons: list[AIButton] = []
        if not details.get('in_stock'):
            buttons.append(AIButton(text='下载该文章', callback_data=f'tgai:download_article:{article_id}'))
        detail_url = str(details.get('detail_url') or '').strip()
        if detail_url:
            buttons.append(AIButton(text='打开原文', url=detail_url))
        return AIChatResponse(
            text='\n'.join(lines),
            attachments=[attachment] if attachment is not None else [],
            buttons=buttons,
        )

    def download_article_response(self, article_id: int) -> AIChatResponse:
        result = self._download_article({'article_id': article_id})
        article = ((result.get('data') or {}).get('article') or {})
        title = article.get('title') or str(article_id)
        tid = article.get('tid') or article_id
        message = result.get('message') or ('下载任务已创建。' if result.get('ok') else '创建下载任务失败。')
        attachment = build_article_attachment(article, AIAttachment)
        buttons = []
        detail_url = str(article.get('detail_url') or '').strip()
        if detail_url:
            buttons.append(AIButton(text='打开原文', url=detail_url))
        return AIChatResponse(
            text=f"{message}\n文章：#{tid} {title}",
            attachments=[attachment] if attachment is not None else [],
            buttons=buttons,
        )

    def _get_movie_details(self, movie_id: int) -> dict[str, Any]:
        with session_scope() as db:
            row = db.query(Movie, Subscribe).outerjoin(Subscribe, Subscribe.movie_id == Movie.id).filter(Movie.id == movie_id).first()
        if not row:
            return {}
        movie, subscribe = row
        data = self._movie_summary(movie)
        data.update({
            'status': subscribe.status if subscribe else 'released',
            'subscribe_id': subscribe.id if subscribe else None,
        })
        return data

    def _get_cast_details(self, cast_id: int) -> dict[str, Any]:
        with session_scope() as db:
            cast = db.get(Cast, cast_id)
            cast_subscribe = db.query(CastSubscribe).filter(CastSubscribe.cast_id == cast_id).order_by(CastSubscribe.id.desc()).first()
        if cast is None:
            return {}
        return {
            'cast_id': cast.id,
            'name': cast.name,
            'cn_name': cast.cn_name,
            'display_name': cast.cn_name or cast.name,
            'avatar': cast.avatar,
            'photo': cast.photo,
            'status': cast_subscribe.status if cast_subscribe else 'unsubscribed',
            'cast_subscribe_id': cast_subscribe.id if cast_subscribe else None,
        }

    def _get_article_details(self, article_id: int) -> dict[str, Any]:
        with session_scope() as db:
            article = db.get(Article, article_id)
            in_stock = db.query(DownloadLog.id).filter(DownloadLog.article_id == article_id).first() is not None
        if article is None:
            return {}
        data = self._article_summary(article)
        data['in_stock'] = in_stock
        return data

    def _merge_buttons(
        self,
        current: list[AIButton],
        incoming: list[AIButton],
    ) -> list[AIButton]:
        merged: list[AIButton] = []
        seen: set[str] = set()
        for item in [*(current or []), *(incoming or [])]:
            callback_data = str(getattr(item, 'callback_data', '') or '').strip()
            url = str(getattr(item, 'url', '') or '').strip()
            text = str(getattr(item, 'text', '') or '').strip()
            key = callback_data or url or text
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(item)
            if len(merged) >= 8:
                break
        return merged

    def _collect_movie_attachments(self, value: Any) -> list[AIAttachment]:
        return collect_media_attachments(value, AIAttachment)

    def _get_article_by_id(self, article_id: int) -> Article | None:
        with session_scope() as db:
            return db.get(Article, article_id)

    def _get_articles_by_ids(self, article_ids: list[int]) -> list[Article]:
        if not article_ids:
            return []
        with session_scope() as db:
            rows = db.query(Article).filter(Article.id.in_(article_ids)).all()
        article_map = {article.id: article for article in rows}
        return [article_map[article_id] for article_id in article_ids if article_id in article_map]

    def _token_summary(self, token: Token | None) -> dict[str, Any]:
        if token is None:
            return {}
        return {
            'token_id': token.id,
            'key': token.token_key,
            'token_value': token.token_value,
            'create_time': token.create_time.strftime('%Y-%m-%d %H:%M:%S') if token.create_time else '',
        }

    def _article_summary(self, article: Article | None) -> dict[str, Any]:
        if article is None:
            return {}
        return {
            'article_id': article.id,
            'tid': article.tid,
            'title': article.title,
            'website': article.website,
            'section': article.section,
            'category': article.category,
            'publish_date': article.publish_date.strftime('%Y-%m-%d') if article.publish_date else '',
            'size': article.size,
            'detail_url': article.detail_url,
            'preview_images': article.preview_images or [],
            'image': (article.preview_images or [None])[0],
        }

    def _article_item_summary(self, item: Any) -> dict[str, Any]:
        if isinstance(item, Article):
            data = self._article_summary(item)
            preview_images = list(getattr(item, 'img_list', None) or data.get('preview_images') or [])
            data.update({
                'id': item.id,
                'in_stock': bool(getattr(item, 'in_stock', False)),
                'in_library': bool(getattr(item, 'in_library', False)),
                'img_list': preview_images,
                'preview_images': preview_images or data.get('preview_images') or [],
                'image': (preview_images or data.get('preview_images') or [None])[0],
            })
            return data
        if isinstance(item, dict):
            data = dict(item)
            preview_images = list(data.get('img_list') or data.get('preview_images') or [])
            article_id = data.get('article_id') or data.get('id')
            data['article_id'] = article_id
            data['id'] = article_id
            data['in_stock'] = bool(data.get('in_stock'))
            data['in_library'] = bool(data.get('in_library'))
            data['img_list'] = preview_images
            data['preview_images'] = preview_images
            data['image'] = (preview_images or [data.get('image')])[0]
            return data
        return {}


    def _normalize_result(self, value: Any) -> Any:
        return normalize_result(value)

    def _parse_status(self, raw_status: str | None) -> SubscribeStatus | None:
        if not raw_status:
            return None
        return SubscribeStatus(raw_status)


shared_ai_agent = SharedAIAgent()

TelegramAIAgent = SharedAIAgent
telegram_ai_agent = shared_ai_agent
AIAttachmentAlias = AIAttachment
AIButtonAlias = AIButton
AIChatResponseAlias = AIChatResponse
TelegramAttachment = AIAttachment
TelegramButton = AIButton
TelegramChatResponse = AIChatResponse
