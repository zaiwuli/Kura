import json
from typing import Any, Callable


def normalize_result(value: Any) -> Any:
    return json.loads(json.dumps(value, ensure_ascii=False, default=str))


def merge_attachments(current: list[Any], incoming: list[Any], limit: int = 3) -> list[Any]:
    merged: list[Any] = []
    seen: set[str] = set()
    for item in [*(current or []), *(incoming or [])]:
        image_url = str(getattr(item, 'image_url', '') or '').strip()
        if not image_url or image_url in seen:
            continue
        seen.add(image_url)
        merged.append(item)
        if len(merged) >= limit:
            break
    return merged


def collect_media_attachments(value: Any, attachment_factory: Callable[..., Any], limit: int = 3) -> list[Any]:
    attachments: list[Any] = []
    seen: set[str] = set()
    _walk_media_attachments(value, attachment_factory, attachments, seen, limit)
    return attachments[:limit]


def _walk_media_attachments(value: Any, attachment_factory: Callable[..., Any], attachments: list[Any], seen: set[str], limit: int):
    if len(attachments) >= limit:
        return
    if isinstance(value, dict):
        attachment = (
            build_movie_attachment(value, attachment_factory)
            or build_cast_attachment(value, attachment_factory)
            or build_article_attachment(value, attachment_factory)
        )
        if attachment is not None:
            image_url = str(getattr(attachment, 'image_url', '') or '').strip()
            if image_url and image_url not in seen:
                seen.add(image_url)
                attachments.append(attachment)
        for item in value.values():
            _walk_media_attachments(item, attachment_factory, attachments, seen, limit)
    elif isinstance(value, list):
        for item in value:
            _walk_media_attachments(item, attachment_factory, attachments, seen, limit)


def build_movie_attachment(value: dict[str, Any], attachment_factory: Callable[..., Any]) -> Any | None:
    image_url = str(value.get('banner') or '').strip()
    if not image_url:
        return None
    if not any(key in value for key in ('movie_id', 'number', 'movie_number', 'title', 'cn_title', 'movie_title', 'movie_cn_title', 'display_title', 'movie_display_title')):
        return None

    title = (
        value.get('display_title')
        or value.get('movie_display_title')
        or value.get('cn_title')
        or value.get('movie_cn_title')
        or value.get('title')
        or value.get('movie_title')
        or ''
    )
    number = value.get('number') or value.get('movie_number') or ''
    caption = ' '.join(part for part in [str(number).strip(), str(title).strip()] if part).strip()
    return attachment_factory(image_url=image_url, caption=caption[:1024])


def build_movie_detail_attachments(value: dict[str, Any], attachment_factory: Callable[..., Any], limit: int = 4) -> list[Any]:
    attachments: list[Any] = []
    seen: set[str] = set()

    primary = build_movie_attachment(value, attachment_factory)
    if primary is not None:
        image_url = str(getattr(primary, 'image_url', '') or '').strip()
        if image_url and image_url not in seen:
            attachments.append(primary)
            seen.add(image_url)

    number = str(value.get('number') or value.get('movie_number') or '').strip()
    title = str(
        value.get('display_title')
        or value.get('movie_display_title')
        or value.get('cn_title')
        or value.get('movie_cn_title')
        or value.get('title')
        or value.get('movie_title')
        or ''
    ).strip()
    base_caption = ' '.join(part for part in [number, title] if part).strip()
    for index, image_url in enumerate(value.get('still_photos') or [], start=1):
        normalized_url = str(image_url or '').strip()
        if not normalized_url or normalized_url in seen:
            continue
        caption = f"{base_caption} 预览图 {index}".strip() if base_caption else f"预览图 {index}"
        attachments.append(attachment_factory(image_url=normalized_url, caption=caption[:1024]))
        seen.add(normalized_url)
        if len(attachments) >= max(1, limit):
            break
    return attachments


def build_cast_attachment(value: dict[str, Any], attachment_factory: Callable[..., Any]) -> Any | None:
    image_url = str(value.get('avatar') or value.get('photo') or '').strip()
    if not image_url:
        return None
    if not any(key in value for key in ('cast_id', 'id', 'name', 'cn_name', 'display_name')):
        return None

    name = value.get('display_name') or value.get('cn_name') or value.get('name') or value.get('cast_id') or ''
    return attachment_factory(image_url=image_url, caption=str(name).strip()[:1024])


def build_article_attachment(value: dict[str, Any], attachment_factory: Callable[..., Any]) -> Any | None:
    image_url = ''
    preview_images = value.get('preview_images') or value.get('img_list') or []
    if isinstance(preview_images, list) and preview_images:
        image_url = str(preview_images[0] or '').strip()
    if not image_url:
        image_url = str(value.get('image') or '').strip()
    if not image_url:
        return None
    if not any(key in value for key in ('article_id', 'id', 'title', 'detail_url', 'website', 'tid')):
        return None

    title = str(value.get('title') or '').strip()
    website = str(value.get('website') or '').strip()
    tid = str(value.get('tid') or '').strip()
    prefix = f'[{website}]' if website else ''
    suffix = f'#{tid}' if tid else ''
    caption = ' '.join(part for part in [prefix, suffix, title] if part).strip()
    return attachment_factory(image_url=image_url, caption=caption[:1024])


def append_button_hint(tool_name: str | None, text: str, has_buttons: bool) -> str:
    normalized_text = (text or '').strip()
    if not normalized_text or not has_buttons:
        return normalized_text
    hint_map = {
        'search_movies': '👇 可直接点击下方按钮查看详情或订阅。',
        'search_casts': '👇 可直接点击下方按钮查看详情或订阅。',
        'batch_search_movies_by_numbers': '👇 可直接点击下方按钮查看详情或订阅。',
        'batch_search_casts': '👇 可直接点击下方按钮查看详情或订阅。',
        'recommend_movies_from_rank_frequency': '👇 可直接点击下方按钮查看详情或订阅。',
        'analyze_movie_rank_cast_frequency': '👇 可直接点击下方按钮查看演员详情或订阅。',
        'recommend_cast_subscriptions_from_completed_movies': '👇 可直接点击下方按钮查看详情或订阅。',
        'recommend_movies_by_subscriptions': '👇 可直接点击下方按钮查看详情或订阅。',
        'compare_subscription_targets': '👇 可直接点击下方按钮查看目标详情。',
        'compare_analysis_snapshot': '👇 如需下一步处理，可直接继续让 AI 基于分析结果生成计划。',
        'list_movie_subscriptions': '👇 可直接点击下方按钮管理订阅。',
        'list_cast_subscriptions': '👇 可直接点击下方按钮管理订阅。',
        'list_general_subscriptions': '👇 可直接点击下方按钮查看详情或管理订阅。',
        'get_general_subscription_options': '👇 可直接点击下方按钮继续查看综合订阅或诊断问题。',
        'diagnose_subscriptions': '👇 可直接点击下方按钮查看相关订阅详情或继续诊断。',
        'diagnose_subscription_cleanup_candidates': '👇 可直接点击下方按钮查看涉及订阅，或生成清理复核包。',
        'suggest_subscription_optimizations': '👇 可直接点击下方按钮查看目标详情，或继续生成复核包。',
        'summarize_subscription_report': '👇 可直接点击下方按钮继续查看订阅列表或调度概览。',
        'inspect_scheduler_tasks': '👇 可直接点击下方按钮刷新调度概览或回到订阅诊断。',
        'review_subscription_cleanup_candidates': '👇 可直接点击下方按钮查看复核包或相关综合订阅详情。',
        'explain_article_match': '👇 可直接点击下方按钮查看文章或影片详情。',
    }
    hint = hint_map.get(tool_name)
    if not hint or hint in normalized_text:
        return normalized_text
    return f'{normalized_text}\n{hint}'


def format_direct_tool_result(tool_name: str | None, result: dict[str, Any]) -> str:
    if not result.get('ok'):
        return str(result.get('message') or '查询失败，请稍后重试。').strip()
    data = result.get('data') or {}
    if tool_name == 'search_movies':
        return format_movie_search_result(data)
    if tool_name == 'search_casts':
        return format_cast_search_result(data)
    if tool_name == 'batch_search_movies_by_numbers':
        return format_batch_movie_search_result(data)
    if tool_name == 'batch_search_casts':
        return format_batch_cast_search_result(data)
    if tool_name == 'batch_view_movie_subscription_status':
        return format_batch_movie_subscription_status_result(data)
    if tool_name == 'batch_view_cast_subscription_status':
        return format_batch_cast_subscription_status_result(data)
    if tool_name == 'list_movie_subscriptions':
        return format_movie_subscription_list_result(data)
    if tool_name == 'list_cast_subscriptions':
        return format_cast_subscription_list_result(data)
    if tool_name == 'list_general_subscriptions':
        return format_general_subscription_list_result(data)
    if tool_name == 'get_general_subscription_options':
        return format_general_subscription_options_result(data)
    if tool_name == 'diagnose_subscriptions':
        return format_subscription_diagnosis_result(data)
    if tool_name == 'diagnose_subscription_cleanup_candidates':
        return format_subscription_cleanup_diagnostic_result(data)
    if tool_name == 'compare_subscription_targets':
        return format_compare_subscription_targets_result(data)
    if tool_name == 'compare_analysis_snapshot':
        return format_compare_analysis_snapshot_result(data)
    if tool_name == 'suggest_subscription_optimizations':
        return format_subscription_optimization_result(data)
    if tool_name == 'recommend_movies_by_subscriptions':
        return format_subscription_based_movie_recommendation_result(data)
    if tool_name == 'explain_article_match':
        return format_article_match_explanation_result(data)
    if tool_name == 'summarize_subscription_report':
        return format_subscription_report_summary_result(data)
    if tool_name == 'inspect_scheduler_tasks':
        return format_scheduler_inspection_result(data)
    if tool_name == 'update_movie_subscription_status':
        return format_subscription_action_result('影片订阅', data, result.get('message'))
    if tool_name == 'update_cast_subscription_status':
        return format_subscription_action_result('演员订阅', data, result.get('message'))
    if tool_name == 'update_general_subscription_status':
        return format_subscription_action_result('综合订阅', data, result.get('message'))
    if tool_name == 'execute_movie_subscription_download':
        return format_execute_movie_subscription_download_result(data, result.get('message'))
    if tool_name == 'update_movie_subscription':
        return format_subscription_action_result('影片订阅', data, result.get('message'), action='更新')
    if tool_name == 'update_cast_subscription':
        return format_subscription_action_result('演员订阅', data, result.get('message'), action='更新')
    if tool_name == 'update_general_subscription':
        return format_subscription_action_result('综合订阅', data, result.get('message'), action='更新')
    if tool_name == 'recommend_movies_from_rank_frequency':
        return format_rank_movie_recommendation_result(data)
    if tool_name == 'analyze_movie_rank_cast_frequency':
        return format_movie_rank_cast_frequency_result(data)
    if tool_name == 'list_cast_ranks':
        return format_cast_rank_list_result(data)
    if tool_name == 'view_cast_rank':
        return format_cast_rank_detail_result(data)
    if tool_name == 'share_cast_rank':
        return format_cast_rank_detail_result(data, shared=True)
    if tool_name == 'recommend_cast_subscriptions_from_completed_movies':
        return format_cast_recommendation_result(data)
    if tool_name == 'get_version_info':
        return format_version_info_result(data)
    return ''


def format_movie_search_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('items') or [])
    total = int((data or {}).get('total') or len(items))
    source = str((data or {}).get('source') or '').strip()
    if not items:
        return '没有找到匹配的影片。'
    if source:
        first = items[0]
        number = str(first.get('number') or '-').strip()
        title = str(first.get('cn_title') or first.get('title') or first.get('display_title') or '-').strip()
        status = str(first.get('status') or 'released').strip()
        in_library = '已入库' if first.get('in_library') else '未入库'
        release_date = str(first.get('release_date') or '-').strip()
        cast_names = [str(name).strip() for name in (first.get('cast_names') or []) if str(name).strip()]
        if not cast_names and isinstance(first.get('casts'), list):
            cast_names = [
                str((cast or {}).get('cn_name') or (cast or {}).get('name') or '').strip()
                for cast in (first.get('casts') or [])
                if str((cast or {}).get('cn_name') or (cast or {}).get('name') or '').strip()
            ]
        lines = [
            f'🎬 已从 {source} 找到影片：{number}',
            f'📝 标题：{title}',
            f'📅 发行日期：{release_date}',
            f'📌 状态：{status} | {in_library}',
        ]
        if cast_names:
            lines.append(f'演员：{", ".join(cast_names[:4])}')
        if total > 1:
            alternatives = []
            for item in items[1:4]:
                alt_number = str(item.get('number') or '-').strip()
                alt_title = str(item.get('cn_title') or item.get('title') or item.get('display_title') or '-').strip()
                alternatives.append(f'{alt_number} {alt_title}'.strip())
            if alternatives:
                lines.append(f'另外还有 {total - 1} 个候选：' + '；'.join(alternatives))
        return '\n'.join(lines)
    lines = [f'🎬 共找到 {total} 部影片，当前展示 {min(len(items), 5)} 部：']
    for index, item in enumerate(items[:5], start=1):
        number = str(item.get('number') or '-').strip()
        title = str(item.get('cn_title') or item.get('title') or item.get('display_title') or '-').strip()
        status = str(item.get('status') or 'released').strip()
        in_library = '已入库' if item.get('in_library') else '未入库'
        lines.append(f'{index}. 🎞️ {number} {title} | 状态: {status} | {in_library}')
    return '\n'.join(lines)


def format_cast_search_result(data: dict[str, Any]) -> str:
    payload = data or {}
    items = list(payload.get('items') or [])
    total = int(payload.get('total') or len(items))
    source = str(payload.get('source') or '').strip()
    requested_keyword = str(payload.get('requestedKeyword') or payload.get('keyword') or '').strip()
    used_keyword = str(payload.get('usedKeyword') or requested_keyword).strip()
    resolved_keyword = str(payload.get('resolvedKeyword') or '').strip()
    resolved_candidates = [str(item).strip() for item in (payload.get('resolvedCandidates') or []) if str(item).strip()]
    attempted_keywords = [str(item).strip() for item in (payload.get('attemptedKeywords') or []) if str(item).strip()]

    resolution_lines: list[str] = []
    if requested_keyword and resolved_keyword and resolved_keyword != requested_keyword:
        line = f'你输入的是“{requested_keyword}”，我识别到更准确的演员名字是“{resolved_keyword}”。'
        if used_keyword and used_keyword != requested_keyword:
            line += f' 已按“{used_keyword}”尝试搜索。'
        resolution_lines.append(line)
        other_candidates = [item for item in resolved_candidates if item != resolved_keyword]
        if other_candidates:
            resolution_lines.append('其他候选：' + ' / '.join(other_candidates[:2]))
    elif requested_keyword and resolved_candidates and len(resolved_candidates) > 1:
        resolution_lines.append('可用于检索的名字候选：' + ' / '.join(resolved_candidates[:3]))

    if not items:
        lines = ['没有找到匹配的演员。']
        lines.extend(resolution_lines)
        if len(attempted_keywords) > 1:
            lines.append('已尝试搜索：' + ' / '.join(attempted_keywords[:3]))
        return '\n'.join(lines)

    if source:
        first = items[0]
        cast_data = first.get('cast') if isinstance(first.get('cast'), dict) else first
        subscribe_data = first.get('subscribe') if isinstance(first.get('subscribe'), dict) else first
        name = str(cast_data.get('cn_name') or cast_data.get('name') or cast_data.get('display_name') or '-').strip()
        raw_name = str(cast_data.get('name') or '-').strip()
        former_names = [str(item).strip() for item in (cast_data.get('former_name') or []) if str(item).strip()]
        status = '已订阅' if subscribe_data.get('id') or subscribe_data.get('cast_subscribe_id') else '未订阅'
        lines = [*resolution_lines, f'👤 已从 {source} 找到演员：{name}', f'📝 原名：{raw_name}', f'📌 状态：{status}']
        if former_names:
            lines.append(f'别名：{", ".join(former_names[:4])}')
        if total > 1:
            alternatives = []
            for item in items[1:4]:
                alt_cast = item.get('cast') if isinstance(item.get('cast'), dict) else item
                alt_name = str(alt_cast.get('cn_name') or alt_cast.get('name') or alt_cast.get('display_name') or '-').strip()
                alternatives.append(alt_name)
            if alternatives:
                lines.append(f'另外还有 {total - 1} 个候选：' + '；'.join(alternatives))
        return '\n'.join(lines)

    lines = [*resolution_lines, f'👤 共找到 {total} 位演员，当前展示 {min(len(items), 5)} 位：']
    for index, item in enumerate(items[:5], start=1):
        cast_data = item.get('cast') if isinstance(item.get('cast'), dict) else item
        subscribe_data = item.get('subscribe') if isinstance(item.get('subscribe'), dict) else item
        name = str(cast_data.get('cn_name') or cast_data.get('name') or cast_data.get('display_name') or '-').strip()
        status = '已订阅' if subscribe_data.get('id') or subscribe_data.get('cast_subscribe_id') else '未订阅'
        lines.append(f'{index}. 👤 {name} | {status}')
    return '\n'.join(lines)


def format_batch_movie_search_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('items') or [])
    if not items:
        return '没有找到可查询的番号结果。'
    lines = [f'🎬 共查询 {len(items)} 个番号：']
    for index, item in enumerate(items[:10], start=1):
        query = str(item.get('query') or '-').strip()
        movie = item.get('movie') or {}
        if not item.get('matched') or not movie:
            lines.append(f'{index}. {query} | 未找到匹配影片')
            continue
        number = str(movie.get('number') or query).strip()
        title = str(movie.get('cn_title') or movie.get('title') or movie.get('display_title') or '-').strip()
        status = '已订阅' if movie.get('subscribe_id') else '未订阅'
        source = str(item.get('source') or '').strip()
        suffix = f' | 来源: {source}' if source else ''
        lines.append(f'{index}. {number} {title} | {status}{suffix}')
    return '\n'.join(lines)


def format_batch_cast_search_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('items') or [])
    if not items:
        return '没有找到可查询的演员结果。'
    lines = [f'👤 共查询 {len(items)} 位演员：']
    for index, item in enumerate(items[:10], start=1):
        query = str(item.get('query') or '-').strip()
        cast = item.get('cast') or {}
        if not item.get('matched') or not cast:
            lines.append(f'{index}. {query} | 未找到匹配演员')
            continue
        cast_data = cast.get('cast') if isinstance(cast.get('cast'), dict) else cast
        subscribe_data = cast.get('subscribe') if isinstance(cast.get('subscribe'), dict) else cast
        name = str(cast_data.get('cn_name') or cast_data.get('name') or cast_data.get('display_name') or query).strip()
        raw_name = str(cast_data.get('name') or '').strip()
        status = '已订阅' if subscribe_data.get('id') or subscribe_data.get('cast_subscribe_id') else '未订阅'
        resolved_keyword = str(item.get('resolved_keyword') or '').strip()
        extra = f' | 识别名: {resolved_keyword}' if resolved_keyword and resolved_keyword != query else ''
        lines.append(f'{index}. {name} | 原名: {raw_name or "-"} | {status}{extra}')
    return '\n'.join(lines)


def format_batch_movie_subscription_status_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('items') or [])
    if not items:
        return '没有找到匹配的影片订阅状态。'
    lines = [f'📚 共查询 {len(items)} 条影片订阅：']
    for index, item in enumerate(items[:10], start=1):
        subscribe_id = item.get('subscribe_id')
        if not item.get('found'):
            lines.append(f'{index}. 订阅 #{subscribe_id} | 未找到')
            continue
        number = str(item.get('movie_number') or '-').strip()
        title = str(item.get('movie_title') or '-').strip()
        status = str(item.get('status') or '-').strip()
        lines.append(f'{index}. 订阅 #{subscribe_id} | {number} {title} | {status}')
    return '\n'.join(lines)


def format_batch_cast_subscription_status_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('items') or [])
    if not items:
        return '没有找到匹配的演员订阅状态。'
    lines = [f'📚 共查询 {len(items)} 条演员订阅：']
    for index, item in enumerate(items[:10], start=1):
        cast_subscribe_id = item.get('cast_subscribe_id')
        if not item.get('found'):
            lines.append(f'{index}. 订阅 #{cast_subscribe_id} | 未找到')
            continue
        name = str(item.get('cast_name') or '-').strip()
        status = str(item.get('status') or '-').strip()
        lines.append(f'{index}. 订阅 #{cast_subscribe_id} | {name} | {status}')
    return '\n'.join(lines)


def format_movie_subscription_list_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('items') or [])
    total = int((data or {}).get('total') or len(items))
    if not items:
        return '当前没有匹配的影片订阅。'
    lines = [f'📚 共找到 {total} 条影片订阅，当前展示 {min(len(items), 5)} 条：']
    for index, item in enumerate(items[:5], start=1):
        subscribe_id = item.get('subscribe_id') or item.get('id') or '-'
        number = str(item.get('number') or item.get('movie_number') or '-').strip()
        title = str(item.get('cn_title') or item.get('title') or item.get('display_title') or '-').strip()
        status = str(item.get('status') or '-').strip()
        filter_id = item.get('filter_id')
        priority_id = item.get('priority_id')
        pre_download_enabled = '预下载开' if item.get('pre_download_enabled') else '预下载关'
        suffix = []
        if filter_id not in [None, '']:
            suffix.append(f'filter={filter_id}')
        if priority_id not in [None, '']:
            suffix.append(f'priority={priority_id}')
        suffix.append(pre_download_enabled)
        lines.append(f'{index}. 订阅 #{subscribe_id} | 🎬 {number} {title} | {status} | ' + ' | '.join(suffix))
    return '\n'.join(lines)


def format_cast_subscription_list_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('items') or [])
    total = int((data or {}).get('total') or len(items))
    if not items:
        return '当前没有匹配的演员订阅。'
    lines = [f'📚 共找到 {total} 条演员订阅，当前展示 {min(len(items), 5)} 条：']
    for index, item in enumerate(items[:5], start=1):
        subscribe = item.get('subscribe') or {}
        subscribe_id = subscribe.get('id') or item.get('cast_subscribe_id') or '-'
        name = str(item.get('cn_name') or item.get('name') or item.get('display_name') or '-').strip()
        status = str(subscribe.get('status') or item.get('status') or '-').strip()
        suffix = []
        if subscribe.get('filter_id') not in [None, '']:
            suffix.append(f"filter={subscribe.get('filter_id')}")
        if subscribe.get('priority_id') not in [None, '']:
            suffix.append(f"priority={subscribe.get('priority_id')}")
        if subscribe.get('max_page') not in [None, '']:
            suffix.append(f"max_page={subscribe.get('max_page')}")
        if subscribe.get('max_coactors') not in [None, '']:
            suffix.append(f"max_coactors={subscribe.get('max_coactors')}")
        suffix.append(f"exclude_vr={'是' if subscribe.get('exclude_vr') else '否'}")
        if subscribe.get('earliest_release_date'):
            suffix.append(f"最早日期={subscribe.get('earliest_release_date')}")
        lines.append(f'{index}. 订阅 #{subscribe_id} | 👤 {name} | {status} | ' + ' | '.join(suffix))
    return '\n'.join(lines)


def format_general_subscription_list_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('items') or [])
    total = int((data or {}).get('total') or len(items))
    if not items:
        return '当前没有匹配的综合订阅。'
    lines = [f'📚 共找到 {total} 条综合订阅，当前展示 {min(len(items), 5)} 条：']
    for index, item in enumerate(items[:5], start=1):
        subscribe_id = item.get('id') or '-'
        status = str(item.get('status') or '-').strip()
        conditions = []
        if item.get('number_prefix'):
            conditions.append(f"番号前缀={item.get('number_prefix')}")
        if item.get('publisher'):
            conditions.append(f"发行商={item.get('publisher')}")
        if item.get('series'):
            conditions.append(f"系列={item.get('series')}")
        if item.get('producer'):
            conditions.append(f"制作商={item.get('producer')}")
        genres = [str(value).strip() for value in (item.get('genres') or []) if str(value).strip()]
        if genres:
            conditions.append('类型=' + '/'.join(genres[:4]))
        preferences = []
        if item.get('filter_id') not in [None, '']:
            preferences.append(f"filter={item.get('filter_id')}")
        if item.get('priority_id') not in [None, '']:
            preferences.append(f"priority={item.get('priority_id')}")
        if item.get('max_coactors') not in [None, '']:
            preferences.append(f"max_coactors={item.get('max_coactors')}")
        preferences.append(f"exclude_vr={'是' if item.get('exclude_vr') else '否'}")
        if item.get('earliest_release_date'):
            preferences.append(f"最早日期={item.get('earliest_release_date')}")
        label = '；'.join(conditions) if conditions else '未设置匹配条件'
        lines.append(f"{index}. 订阅 #{subscribe_id} | {label} | {status} | " + ' | '.join(preferences))
    return '\n'.join(lines)


def format_general_subscription_options_result(data: dict[str, Any]) -> str:
    payload = data or {}
    lines = ['🧩 综合订阅可选条件：']
    mapping = [
        ('publishers', '发行商'),
        ('series', '系列'),
        ('producers', '制作商'),
        ('genres', '类型'),
    ]
    for key, label in mapping:
        values = [str(item).strip() for item in (payload.get(key) or []) if str(item).strip()]
        if values:
            lines.append(f'{label}：' + ' / '.join(values[:8]))
        else:
            lines.append(f'{label}：暂无可选项')
    return '\n'.join(lines)


def format_subscription_action_result(subject: str, data: dict[str, Any] | None, message: Any, action: str = '操作') -> str:
    payload = data or {}
    lines = [f'✅ {subject}{action}成功。']
    detail = str(message or '').strip()
    if detail:
        lines.append(detail)
    subscribe_id = payload.get('subscribe_id') or payload.get('cast_subscribe_id') or payload.get('general_subscribe_id') or payload.get('id')
    if subscribe_id not in [None, '']:
        lines.append(f'订阅 ID：{subscribe_id}')
    status = str(payload.get('status') or '').strip()
    if status:
        lines.append(f'当前状态：{status}')
    if payload.get('movie'):
        movie = payload.get('movie') or {}
        lines.append(f"影片：{str(movie.get('number') or '').strip()} {str(movie.get('display_title') or movie.get('cn_title') or movie.get('title') or '').strip()}".strip())
    if payload.get('cast'):
        cast = payload.get('cast') or {}
        lines.append(f"演员：{str(cast.get('display_name') or cast.get('cn_name') or cast.get('name') or '').strip()}")
    if payload.get('summary'):
        lines.append(f"条件：{str(payload.get('summary') or '').strip()}")
    return '\n'.join(line for line in lines if line)


def format_execute_movie_subscription_download_result(data: dict[str, Any] | None, message: Any) -> str:
    payload = data or {}
    lines = ['✅ 已触发影片订阅执行。']
    detail = str(message or payload.get('message') or '').strip()
    if detail:
        lines.append(detail)
    subscribe_id = payload.get('subscribe_id')
    if subscribe_id not in [None, '']:
        lines.append(f'订阅 ID：{subscribe_id}')
    if payload.get('movie'):
        movie = payload.get('movie') or {}
        lines.append(f"影片：{str(movie.get('number') or '').strip()} {str(movie.get('display_title') or movie.get('cn_title') or movie.get('title') or '').strip()}".strip())
    article = payload.get('article') or {}
    if article:
        title = str(article.get('title') or '').strip()
        tid = article.get('tid')
        if title or tid not in [None, '']:
            prefix = f'#{tid} ' if tid not in [None, ''] else ''
            lines.append(f'命中资源：{prefix}{title}'.strip())
    return '\n'.join(line for line in lines if line)


def format_rank_movie_recommendation_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('items') or [])
    rank_count = int((data or {}).get('rank_count') or 0)
    min_rank_count = int((data or {}).get('min_rank_count') or 0)
    if not items:
        return '当前没有符合条件的影片订阅候选。'
    lines = [
        f'🔥 已分析 {rank_count} 个榜单，当前展示 {min(len(items), 5)} 部值得关注的影片：',
        f'📌 入选条件：至少出现在 {min_rank_count} 个榜单中。',
    ]
    for index, item in enumerate(items[:5], start=1):
        number = str(item.get('number') or item.get('movie_id') or '-').strip()
        title = str(item.get('title') or item.get('display_title') or '-').strip()
        count = int(item.get('rank_count') or 0)
        release_date = str(item.get('release_date') or '-').strip()
        rank_names = [str(name).strip() for name in (item.get('rank_names') or []) if str(name).strip()]
        suffix = f' | 榜单：{" / ".join(rank_names[:2])}' if rank_names else ''
        lines.append(f'{index}. 🎬 {number} {title} | 上榜 {count} 次 | 发行 {release_date}{suffix}')
    return '\n'.join(lines)


def format_cast_rank_list_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('cast_ranks') or [])
    if not items:
        return '当前没有可用的演员榜单。'
    lines = [f'👑 当前共有 {len(items)} 个演员榜单：']
    for index, item in enumerate(items[:10], start=1):
        rank_name = str(item.get('rank_name') or '-').strip()
        sync_time = str(item.get('sync_time') or '-').strip()
        lines.append(f'{index}. {rank_name} | 同步时间：{sync_time}')
    return '\n'.join(lines)


def format_cast_rank_detail_result(data: dict[str, Any], shared: bool = False) -> str:
    payload = data or {}
    items = list(payload.get('casts') or [])
    sync_time = str(payload.get('sync_time') or '-').strip()
    if not items:
        return '当前榜单没有演员数据。'
    lines = [
        f'👑 演员榜单详情（{ "分享格式" if shared else "标准格式" }）',
        f'🕒 同步时间：{sync_time}',
        f'📌 当前展示前 {min(len(items), 10)} 位：',
    ]
    for index, item in enumerate(items[:10], start=1):
        cast_data = item.get('cast') if isinstance(item.get('cast'), dict) else item
        subscribe_data = cast_data.get('subscribe') if isinstance(cast_data, dict) else {}
        name = str(cast_data.get('cn_name') or cast_data.get('name') or cast_data.get('display_name') or cast_data.get('id') or '-').strip()
        raw_name = str(cast_data.get('name') or '').strip()
        status = '已订阅' if subscribe_data and (subscribe_data.get('id') or subscribe_data.get('cast_subscribe_id')) else '未订阅'
        suffix = f' | 原名：{raw_name}' if raw_name and raw_name != name else ''
        lines.append(f'{index}. 👤 {name} | {status}{suffix}')
    return '\n'.join(lines)


def format_cast_recommendation_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('items') or [])
    completed_movie_count = int((data or {}).get('completed_movie_count') or 0)
    min_movie_count = int((data or {}).get('min_movie_count') or 0)
    if not items:
        return '当前没有符合条件的演员订阅候选。'
    lines = [
        f'✨ 已分析 {completed_movie_count} 部已完成订阅影片，当前展示 {min(len(items), 5)} 位值得关注的演员：',
        f'📌 入选条件：至少出现在 {min_movie_count} 部已完成订阅影片中。',
    ]
    for index, item in enumerate(items[:5], start=1):
        name = str(item.get('display_name') or item.get('cn_name') or item.get('name') or item.get('cast_id') or '-').strip()
        count = int(item.get('movie_count') or 0)
        movie_numbers = [str(number).strip() for number in (item.get('movie_numbers') or []) if str(number).strip()]
        suffix = f' | 相关影片：{" / ".join(movie_numbers[:3])}' if movie_numbers else ''
        lines.append(f'{index}. 👤 {name} | 命中 {count} 部影片{suffix}')
    return '\n'.join(lines)


def format_movie_rank_cast_frequency_result(data: dict[str, Any]) -> str:
    payload = data or {}
    items = list(payload.get('items') or [])
    if not items:
        return '当前影片榜单里没有可统计的演员数据。'
    metric = str(payload.get('metric') or 'appearance_count').strip()
    rank_name = str(payload.get('rank_name') or '').strip()
    rank_name_prefix = str(payload.get('rank_name_prefix') or '').strip()
    rank_count = int(payload.get('rank_count') or 0)
    movie_count = int(payload.get('movie_count') or 0)
    unique_movie_count = int(payload.get('unique_movie_count') or 0)
    if metric == 'unique_movie_count':
        metric_label = '关联唯一影片数'
    else:
        metric_label = '上榜出现次数'
    scope_text = rank_name or (f'{rank_name_prefix}*' if rank_name_prefix else '全部影片榜单')
    lines = [
        f'🎬 已统计 {scope_text} 中的 Top 榜单影片记录，当前展示演员 Top {min(len(items), 10)}：',
        f'📌 统计范围：{rank_count} 个影片榜单最新快照 | 榜单影片记录 {movie_count} 条 | 去重影片 {unique_movie_count} 部 | 指标：{metric_label}',
    ]
    for index, item in enumerate(items[:10], start=1):
        name = str(item.get('display_name') or item.get('cn_name') or item.get('name') or item.get('cast_id') or '-').strip()
        value = int(item.get(metric) or 0)
        movie_numbers = [str(number).strip() for number in (item.get('movie_numbers') or []) if str(number).strip()]
        suffix = f' | 相关影片：{" / ".join(movie_numbers[:3])}' if movie_numbers else ''
        lines.append(f'{index}. 👤 {name} | {metric_label} {value}{suffix}')
    return '\n'.join(lines)


def format_version_info_result(data: dict[str, Any]) -> str:
    payload = data or {}
    current_version = str(payload.get('current_version') or '-').strip()
    latest_version = str(payload.get('latest_version') or '').strip()
    checked_at = str(payload.get('checked_at') or '').strip()
    latest_pushed_at = str(payload.get('latest_pushed_at') or '').strip()
    release_notes_version = str(payload.get('release_notes_version') or '').strip()
    has_update = bool(payload.get('has_update'))
    comparable = bool(payload.get('comparable'))
    cached = bool(payload.get('cached'))
    error = str(payload.get('error') or '').strip()
    pull_command = str(payload.get('pull_command') or '').strip()
    release_notes = [str(item).strip() for item in (payload.get('release_notes') or []) if str(item).strip()]

    lines = [f'当前版本：{current_version}']
    if latest_version:
        lines.append(f'最新版本：{latest_version}')
    else:
        lines.append('最新版本：暂未获取到')

    if comparable and latest_version:
        lines.append(f'更新状态：{"有可用更新" if has_update else "当前已是最新版本"}')
    else:
        lines.append('更新状态：暂时无法比较当前版本与最新版本')

    if latest_pushed_at:
        lines.append(f'最新发布时间：{latest_pushed_at}')
    if checked_at:
        lines.append(f'检查时间：{checked_at}')
    if cached:
        lines.append('结果来源：缓存结果')

    if release_notes_version and release_notes_version != latest_version:
        lines.append(f'更新说明版本：{release_notes_version}')
    if release_notes:
        lines.append('更新说明：')
        lines.extend(f'- {item}' for item in release_notes[:5])
    if pull_command:
        lines.append(f'拉取命令：{pull_command}')
    if error:
        lines.append(f'附加信息：{error}')
    return '\n'.join(lines)


def format_subscription_diagnosis_result(data: dict[str, Any]) -> str:
    payload = data or {}
    lines = [
        '🩺 订阅诊断概览：',
        f"- 影片订阅：{int(payload.get('movie_total') or 0)}",
        f"- 演员订阅：{int(payload.get('cast_total') or 0)}",
        f"- 综合订阅：{int(payload.get('general_total') or 0)}",
        f"- 最近下载记录：{int(payload.get('download_count') or 0)}",
    ]
    movie_status = payload.get('movie_status_summary') or {}
    cast_status = payload.get('cast_status_summary') or {}
    general_status = payload.get('general_status_summary') or {}
    if movie_status:
        lines.append('影片状态：' + ' / '.join(f'{key}:{movie_status.get(key, 0)}' for key in ['active', 'paused', 'completed', 'canceled']))
    if cast_status:
        lines.append('演员状态：' + ' / '.join(f'{key}:{cast_status.get(key, 0)}' for key in ['active', 'paused', 'completed', 'canceled']))
    if general_status:
        lines.append('综合状态：' + ' / '.join(f'{key}:{general_status.get(key, 0)}' for key in ['active', 'paused', 'completed', 'canceled']))

    highlight_mapping = [
        ('duplicate_movie_targets', '重复影片订阅风险'),
        ('stale_movie_subscriptions', '长期未命中的影片订阅'),
        ('stale_cast_subscriptions', '长期未命中的演员订阅'),
        ('movie_without_filter', '未配置过滤器的影片订阅'),
        ('cast_without_filter', '未配置过滤器的演员订阅'),
        ('general_without_conditions', '未设置匹配条件的综合订阅'),
        ('general_conflicting_preferences', '与全局偏好冲突的综合订阅'),
    ]
    for key, label in highlight_mapping:
        items = list(payload.get(key) or [])
        if not items:
            continue
        lines.append(f'{label}：{len(items)} 项')
        for item in items[:3]:
            target_id = item.get('subscribe_id') or item.get('cast_subscribe_id') or item.get('general_subscribe_id') or '-'
            title = item.get('number') or item.get('display_name') or item.get('summary') or item.get('title') or '-'
            lines.append(f'- #{target_id} {str(title).strip()}')
    preferences = payload.get('global_preferences') or {}
    if preferences:
        lines.append(
            '全局偏好：'
            f"exclude_vr={'是' if preferences.get('exclude_vr') else '否'}"
            f" / earliest_release_date={preferences.get('earliest_release_date') or '-'}"
            f" / max_page={preferences.get('max_page') if preferences.get('max_page') not in [None, ''] else '-'}"
        )
    return '\n'.join(lines)


def format_subscription_cleanup_diagnostic_result(data: dict[str, Any]) -> str:
    payload = data or {}
    summary = payload.get('summary') or {}
    items = list(payload.get('items') or [])
    lines = [
        '🧹 订阅清理候选诊断：',
        f"- 影片订阅：{int(summary.get('movie_subscribe_count') or 0)}",
        f"- 演员订阅：{int(summary.get('cast_subscribe_count') or 0)}",
        f"- 综合订阅：{int(summary.get('general_subscribe_count') or 0)}",
        f"- 候选项：{int(summary.get('candidate_count') or len(items))}",
        '说明：当前仅诊断，不会修改数据。',
    ]
    counts = summary.get('candidate_counts_by_type') or {}
    if counts:
        labels = {
            'movie_covered_by_cast': '影片被演员订阅覆盖',
            'movie_covered_by_general': '影片被综合订阅覆盖',
            'movie_multi_source_overlap': '多来源重复覆盖',
            'general_duplicate_signature': '综合订阅重复签名',
            'configuration_divergence': '配置分歧',
        }
        lines.append('候选分布：' + ' / '.join(
            f"{labels.get(str(key), str(key))}={value}" for key, value in counts.items()
        ))
    if not items:
        lines.append('未发现明显的重复覆盖或清理候选。')
        return '\n'.join(lines)

    type_labels = {
        'movie_covered_by_cast': '影片被演员订阅覆盖',
        'movie_covered_by_general': '影片被综合订阅覆盖',
        'movie_multi_source_overlap': '多来源重复覆盖',
        'general_duplicate_signature': '综合订阅重复签名',
        'configuration_divergence': '配置分歧',
    }
    severity_labels = {'high': '高', 'medium': '中', 'low': '低'}
    lines.append(f'当前展示前 {min(len(items), 5)} 条：')
    for index, item in enumerate(items[:5], start=1):
        candidate_type = str(item.get('candidate_type') or '').strip()
        severity = str(item.get('severity') or '').strip().lower()
        reason = str(item.get('reason') or '').strip()
        movie = item.get('movie') or {}
        sources = item.get('sources') or {}
        movie_label = ' '.join(
            part for part in [
                str(movie.get('number') or '').strip(),
                str(movie.get('display_title') or movie.get('cn_title') or movie.get('title') or '').strip(),
            ] if part
        ).strip()
        line = f"{index}. [{severity_labels.get(severity, severity or '中')}] {type_labels.get(candidate_type, candidate_type or '候选项')}"
        if movie_label:
            line += f' | {movie_label}'
        lines.append(line)
        if reason:
            lines.append(f'   原因：{reason}')
        if candidate_type == 'general_duplicate_signature':
            general_items = list((sources.get('general_subscribes') or []))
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
            if signature_parts:
                lines.append('   签名：' + '；'.join(signature_parts))
            if general_items:
                ids = [str(entry.get('id')) for entry in general_items if entry.get('id') not in [None, '']]
                if ids:
                    lines.append('   综合订阅 ID：' + ', '.join(ids[:8]))
            continue

        source_parts = []
        movie_subscribe = sources.get('movie_subscribe') or {}
        if movie_subscribe.get('id') not in [None, '']:
            source_parts.append(f"影片订阅#{movie_subscribe.get('id')}")
        cast_items = list(sources.get('cast_subscribes') or [])
        if cast_items:
            cast_labels = []
            for cast_item in cast_items[:3]:
                cast_id = cast_item.get('id')
                cast_name = str((cast_item.get('cast') or {}).get('display_name') or cast_item.get('label') or '').strip()
                cast_labels.append(f"#{cast_id} {cast_name}".strip())
            source_parts.append('演员订阅=' + ' / '.join(cast_labels))
        general_items = list(sources.get('general_subscribes') or [])
        if general_items:
            general_labels = []
            for general_item in general_items[:3]:
                general_id = general_item.get('id')
                summary_text = str(general_item.get('summary') or general_item.get('label') or '').strip()
                general_labels.append(f"#{general_id} {summary_text}".strip())
            source_parts.append('综合订阅=' + ' / '.join(general_labels))
        if source_parts:
            lines.append('   来源：' + ' | '.join(source_parts))
        config_divergence = item.get('config_divergence') or {}
        divergence_parts = []
        filter_ids = [str(value) for value in (config_divergence.get('filter_ids') or []) if str(value).strip()]
        if filter_ids:
            divergence_parts.append('filter=' + '/'.join(filter_ids))
        priority_ids = [str(value) for value in (config_divergence.get('priority_ids') or []) if str(value).strip()]
        if priority_ids:
            divergence_parts.append('priority=' + '/'.join(priority_ids))
        pre_download_values = config_divergence.get('pre_download_values') or []
        if pre_download_values:
            divergence_parts.append('pre_download=' + '/'.join('是' if bool(value) else '否' for value in pre_download_values))
        if divergence_parts:
            lines.append('   配置差异：' + ' | '.join(divergence_parts))
    return '\n'.join(lines)


def format_compare_subscription_targets_result(data: dict[str, Any]) -> str:
    payload = data or {}
    movie_items = list(payload.get('movie_items') or [])
    cast_items = list(payload.get('cast_items') or [])
    movie_subscription_items = list(payload.get('movie_subscription_items') or [])
    cast_subscription_items = list(payload.get('cast_subscription_items') or [])
    general_subscription_items = list(payload.get('general_subscription_items') or [])
    comparison_dimensions = [str(item).strip() for item in (payload.get('comparison_dimensions') or []) if str(item).strip()]
    target_count = int(payload.get('target_count') or 0)

    if target_count <= 0:
        return '当前没有可对比的目标。'

    lines = [f'🧩 已整理 {target_count} 个目标的对比结果：']
    if comparison_dimensions:
        lines.append('对比维度：' + ' / '.join(comparison_dimensions[:5]))

    if movie_items:
        lines.append('影片目标：')
        for index, item in enumerate(movie_items[:5], start=1):
            label = ' '.join(part for part in [
                str(item.get('number') or item.get('query') or '-').strip(),
                str(item.get('title') or '').strip(),
            ] if part).strip()
            status = str(item.get('status') or 'released').strip()
            subscribe_text = f"订阅#{item.get('subscribe_id')}" if item.get('subscribe_id') not in [None, ''] else '未订阅'
            library_text = '已入库' if item.get('in_library') else '未入库'
            match_text = '' if item.get('matched', True) else ' | 未匹配到本地影片'
            lines.append(f'{index}. 🎬 {label} | {status} | {subscribe_text} | {library_text}{match_text}')

    if cast_items:
        lines.append('演员目标：')
        for index, item in enumerate(cast_items[:5], start=1):
            name = str(item.get('display_name') or item.get('query') or '-').strip()
            raw_name = str(item.get('raw_name') or '').strip()
            subscribe_text = f"演员订阅#{item.get('cast_subscribe_id')}" if item.get('cast_subscribe_id') not in [None, ''] else '未订阅'
            status = str(item.get('status') or 'unsubscribed').strip()
            suffix = f' | 原名：{raw_name}' if raw_name and raw_name != name else ''
            match_text = '' if item.get('matched', True) else ' | 未匹配到本地演员'
            lines.append(f'{index}. 👤 {name} | {status} | {subscribe_text}{suffix}{match_text}')

    if movie_subscription_items:
        lines.append('影片订阅配置：')
        for item in movie_subscription_items[:5]:
            label = ' '.join(part for part in [
                str(item.get('number') or '').strip(),
                str(item.get('title') or '').strip(),
            ] if part).strip() or '-'
            lines.append(
                f"- #{item.get('subscribe_id')} {label} | 状态={item.get('status') or '-'}"
                f" | filter={item.get('filter_id') or '-'} | priority={item.get('priority_id') or '-'}"
            )

    if cast_subscription_items:
        lines.append('演员订阅配置：')
        for item in cast_subscription_items[:5]:
            label = str(item.get('display_name') or item.get('name') or '-').strip()
            lines.append(
                f"- #{item.get('cast_subscribe_id')} {label} | 状态={item.get('status') or '-'}"
                f" | filter={item.get('filter_id') or '-'} | priority={item.get('priority_id') or '-'}"
            )

    if general_subscription_items:
        lines.append('综合订阅配置：')
        for item in general_subscription_items[:5]:
            summary = str(item.get('summary') or '-').strip()
            lines.append(
                f"- #{item.get('general_subscribe_id')} {summary} | 状态={item.get('status') or '-'}"
                f" | filter={item.get('filter_id') or '-'} | priority={item.get('priority_id') or '-'}"
            )

    return '\n'.join(lines)


def format_compare_analysis_snapshot_result(data: dict[str, Any]) -> str:
    payload = data or {}
    summary = payload.get('summary') or {}
    top_issues = [str(item).strip() for item in (payload.get('top_issues') or []) if str(item).strip()]
    report = payload.get('report') or {}
    scheduler = payload.get('scheduler') or {}

    lines = [
        '🧭 当前综合分析快照：',
        f"- 影片订阅：{int(summary.get('movie_total') or 0)}",
        f"- 演员订阅：{int(summary.get('cast_total') or 0)}",
        f"- 综合订阅：{int(summary.get('general_total') or 0)}",
        f"- 清理候选：{int(summary.get('cleanup_candidate_count') or 0)}",
        f"- 最近失败调度：{int(summary.get('failed_task_count') or 0)}",
        f"- 报表周期：{str(summary.get('report_period') or '-').strip()}",
    ]
    if top_issues:
        lines.append('重点问题：')
        lines.extend(f'- {item}' for item in top_issues[:6])
    highlights = [str(item).strip() for item in (report.get('highlights') or []) if str(item).strip()]
    if highlights:
        lines.append('报表摘要：')
        lines.extend(highlights[:5])
    failed_tasks = list(scheduler.get('recent_failed_tasks') or [])
    if failed_tasks:
        lines.append('最近失败任务：')
        for item in failed_tasks[:5]:
            task_name = str(item.get('task_name') or item.get('task_func') or '-').strip()
            error = str(item.get('error') or '执行失败').strip()
            lines.append(f'- {task_name} | {error}')
    if int(summary.get('cleanup_candidate_count') or 0) > 0:
        lines.append('建议：可继续让 AI “根据上面的分析生成清理复核计划”。')
    elif any('长期未命中' in item for item in top_issues):
        lines.append('建议：可继续让 AI “根据上面的分析生成优化计划”。')
    else:
        lines.append('建议：可继续让 AI “根据上面的分析生成后续计划”。')
    if not top_issues and not highlights and not failed_tasks:
        lines.append('当前没有明显异常，整体状态较平稳。')
    return '\n'.join(lines)


def format_subscription_optimization_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('items') or [])
    if not items:
        return '当前没有明显需要优化的订阅项。'
    lines = [f'💡 共整理出 {len(items)} 条订阅优化建议：']
    for index, item in enumerate(items[:5], start=1):
        title = str(item.get('title') or '-').strip()
        severity = str(item.get('severity') or 'low').strip()
        reason = str(item.get('reason') or '-').strip()
        suggestion = str(item.get('suggestion') or '-').strip()
        lines.append(f'{index}. {title} | 优先级: {severity}')
        lines.append(f'   原因：{reason}')
        lines.append(f'   建议：{suggestion}')
    return '\n'.join(lines)


def format_subscription_based_movie_recommendation_result(data: dict[str, Any]) -> str:
    items = list((data or {}).get('items') or [])
    based_on_count = int((data or {}).get('based_on_count') or 0)
    if not items:
        return '当前没有找到足够相似的候选影片。'
    lines = [f'🎯 已基于 {based_on_count} 条现有影片订阅生成推荐，当前展示 {min(len(items), 5)} 部：']
    for index, item in enumerate(items[:5], start=1):
        number = str(item.get('number') or item.get('id') or '-').strip()
        title = str(item.get('title') or '-').strip()
        score = int(item.get('score') or 0)
        release_date = str(item.get('release_date') or '-').strip()
        reasons = [str(reason).strip() for reason in (item.get('reasons') or []) if str(reason).strip()]
        suffix = f" | 原因：{'；'.join(reasons[:3])}" if reasons else ''
        lines.append(f'{index}. 🎬 {number} {title} | 匹配分 {score} | 发行 {release_date}{suffix}')
    return '\n'.join(lines)


def format_article_match_explanation_result(data: dict[str, Any]) -> str:
    payload = data or {}
    article = payload.get('article') or {}
    lines = [
        f"🧾 文章：#{article.get('tid') or article.get('article_id') or '-'} {str(article.get('title') or '-').strip()}",
        f"站点：{str(article.get('website') or '-').strip()} | 版块：{str(article.get('section') or '-').strip()}",
    ]
    extracted_numbers = [str(item).strip() for item in (article.get('extracted_numbers') or []) if str(item).strip()]
    if extracted_numbers:
        lines.append('识别番号：' + ' / '.join(extracted_numbers[:5]))
    explanation = [str(item).strip() for item in (payload.get('explanation') or []) if str(item).strip()]
    lines.extend(explanation[:3])
    candidates = list(payload.get('movie_candidates') or [])
    if candidates:
        lines.append('候选影片：')
        for item in candidates[:3]:
            number = str(item.get('number') or item.get('movie_id') or '-').strip()
            title = str(item.get('title') or '-').strip()
            status = str(item.get('subscription_status') or '-').strip()
            reasons = [str(reason).strip() for reason in (item.get('reasons') or []) if str(reason).strip()]
            reason_suffix = f" | {'；'.join(reasons[:2])}" if reasons else ''
            lines.append(f'- 🎬 {number} {title} | {status}{reason_suffix}')
    return '\n'.join(lines)


def format_subscription_report_summary_result(data: dict[str, Any]) -> str:
    payload = data or {}
    title = str(payload.get('title') or '订阅摘要').strip()
    period = str(payload.get('report_period') or '-').strip()
    highlights = [str(item).strip() for item in (payload.get('highlights') or []) if str(item).strip()]
    summary_text = str(payload.get('summary_text') or '').strip()
    lines = [f'{title}（{period}）']
    if highlights:
        lines.append('重点：')
        lines.extend(highlights[:6])
    if summary_text:
        lines.append('---')
        lines.append(summary_text)
    return '\n'.join(lines)


def format_scheduler_inspection_result(data: dict[str, Any]) -> str:
    payload = data or {}
    task_count = int(payload.get('task_count') or 0)
    enabled_task_count = int(payload.get('enabled_task_count') or 0)
    tasks = list(payload.get('tasks') or [])
    failed_tasks = list(payload.get('recent_failed_tasks') or [])
    scheduler_functions = list(payload.get('scheduler_functions') or [])
    lines = [
        '⏱️ 调度任务概览：',
        f'- 总任务数：{task_count}',
        f'- 已启用：{enabled_task_count}',
    ]
    if tasks:
        lines.append('任务示例：')
        for item in tasks[:5]:
            lines.append(
                f"- #{item.get('task_id')} {str(item.get('task_name') or item.get('task_func') or '-').strip()}"
                f" | cron={str(item.get('task_cron') or '-').strip()}"
                f" | {'启用' if item.get('enable') else '停用'}"
            )
    if failed_tasks:
        lines.append('最近失败任务：')
        for item in failed_tasks[:5]:
            lines.append(f"- {str(item.get('task_name') or item.get('task_func') or '-').strip()} | {str(item.get('error') or '执行失败').strip()}")
    if scheduler_functions:
        lines.append('可用调度函数：')
        for item in scheduler_functions[:5]:
            required_args = [str(arg).strip() for arg in (item.get('required_args') or []) if str(arg).strip()]
            suffix = f" | 必填: {', '.join(required_args)}" if required_args else ''
            lines.append(f"- {str(item.get('func_label') or item.get('func_name') or '-').strip()} ({str(item.get('func_name') or '-').strip()}){suffix}")
    return '\n'.join(lines)
