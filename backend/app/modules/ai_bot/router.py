import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func

from app.api.services import movie_service, subscribe_service
from app.core.database import session_scope
from app.models import Filter, Movie, Priority
from app.schemas.movie import MovieSearchParam
from app.schemas.subscribe import SubscribeParam
from app.utils.log import logger
from app.modules.ai_bot.movie_number import extract_movie_numbers, looks_like_movie_number_list


SHARED_BOT_HELP_TEXT = (
    '可以直接发送自然语言指令，例如：\n'
    '1. 推荐最近适合订阅的影片\n'
    '2. 搜索演员 河北彩花 并为她创建订阅\n'
    '3. 列出我当前已暂停的影片订阅\n'
    '4. 查看综合订阅可选的发行商和类型\n'
    '5. 发送“订阅 番号列表”进行批量订阅\n'
    '6. 帮我诊断当前订阅有什么问题\n'
    '7. 给我看本周订阅摘要\n'
    '8. 这条文章为什么没命中订阅\n'
    '9. 看看当前调度任务和最近失败项\n'
    '10. 输入 /clear 清空当前会话上下文'
)

CONFIRM_PLAN_TEXTS = {'确认执行', '确认执行计划', '确认执行订阅计划', '确认查看清单', '确认行动计划'}
CANCEL_PLAN_TEXTS = {'取消计划', '取消订阅计划', '放弃计划', '取消行动计划'}
VIEW_PLAN_TEXTS = {'查看计划', '查看订阅计划', '查看待执行计划', '查看行动计划'}


@dataclass
class BotMessageAttachment:
    image_url: str
    caption: str = ''


@dataclass
class BotMessageResponse:
    text: str
    attachments: list[Any] = field(default_factory=list)
    buttons: list[Any] = field(default_factory=list)
    text_format: str = 'plain'


@dataclass
class BotRouteDecision:
    response: BotMessageResponse | None = None
    should_call_ai: bool = False
    ai_prompt_hint: str = ''


class SharedBotTextRouter:
    def __init__(self, platform_label: str):
        self.platform_label = platform_label

    def route_text(self, chat_id: str | int, text: str, ai_enabled: bool) -> BotRouteDecision:
        from app.modules.ai_bot.agent import shared_ai_agent

        if text in CONFIRM_PLAN_TEXTS:
            return BotRouteDecision(
                response=BotMessageResponse(
                    text=shared_ai_agent.execute_pending_plan_text(chat_id),
                    buttons=shared_ai_agent.get_pending_plan_buttons(chat_id),
                )
            )
        if text in CANCEL_PLAN_TEXTS:
            return BotRouteDecision(
                response=BotMessageResponse(
                    text=shared_ai_agent.discard_pending_plan_text(chat_id),
                    buttons=shared_ai_agent.get_pending_plan_buttons(chat_id),
                )
            )
        if text in VIEW_PLAN_TEXTS:
            return BotRouteDecision(
                response=BotMessageResponse(
                    text=shared_ai_agent.view_pending_plan_text(chat_id),
                    buttons=shared_ai_agent.get_pending_plan_buttons(chat_id),
                )
            )

        looks_like_number_list = self._looks_like_movie_number_list(text)
        readonly_query_intent = self._has_readonly_query_intent(text)
        explicit_subscribe_intent = self._has_explicit_subscribe_intent(text)
        explicit_status_mutation_intent = self._has_explicit_status_mutation_intent(text)
        cleanup_diagnosis_need = self._has_subscription_cleanup_diagnosis_need(text)
        movie_numbers = self._extract_movie_numbers(text)
        cast_names = self._extract_cast_names(text)
        subscription_ids = self._extract_subscription_ids(text)

        if looks_like_number_list and not readonly_query_intent:
            return BotRouteDecision(response=self._batch_subscribe_from_text(text, ai_enabled))
        if not ai_enabled:
            if readonly_query_intent:
                return BotRouteDecision(
                    response=BotMessageResponse(text='当前未配置 AI，搜索、查看或推荐请求暂不支持。请先配置 AI。')
                )
            return BotRouteDecision(
                response=BotMessageResponse(
                    text='当前未配置 AI。若要批量订阅，请发送“订阅 番号列表”；若要搜索或推荐，请先配置 AI。'
                )
            )
        ai_prompt_hint = self._build_batch_prompt_hint(
            text,
            readonly_query_intent=readonly_query_intent,
            explicit_subscribe_intent=explicit_subscribe_intent,
            explicit_status_mutation_intent=explicit_status_mutation_intent,
            movie_numbers=[] if cleanup_diagnosis_need else movie_numbers,
            cast_names=[] if cleanup_diagnosis_need else cast_names,
            subscription_ids=[] if cleanup_diagnosis_need else subscription_ids,
        )
        if not ai_prompt_hint and self._has_rank_movie_cast_frequency_need(text):
            ai_prompt_hint = (
                '用户在询问影片榜单中的演员出现频次、出现次数、出现频率。'
                '不要理解成演员榜单，也不要改成已完成订阅影片统计。'
                '优先使用 analyze_movie_rank_cast_frequency。'
                '如果用户没有指定数量，默认返回 Top 20；如果没有指定统计口径，默认使用 appearance_count。'
                '必要时可限定单个 rank_name 或 rank_name_prefix。'
            )
        if not ai_prompt_hint and self._has_cast_rank_need(text):
            ai_prompt_hint = (
                '用户在询问演员榜单、演员排行、女优榜、演员频次统计或榜单分享。'
                '优先使用 list_cast_ranks、view_cast_rank、share_cast_rank 等专用工具；不要改用 query_database 做原始 SQL 聚合。'
            )
        if not ai_prompt_hint and self._has_explicit_cross_type_status_intent(text):
            ai_prompt_hint = (
                '用户明确要求跨类型批量暂停、恢复或取消订阅，目标可能混合影片、演员、综合订阅。'
                '先核对目标订阅 ID，再优先使用 batch_update_subscription_statuses 生成待确认计划；禁止直接执行。'
            )
        if not ai_prompt_hint and self._has_cleanup_review_preference(text):
            ai_prompt_hint = (
                '用户想先预览、先看差异、先确认再决定，不希望直接进入执行。'
                '如果语义与订阅清理、去重、合并重复综合订阅有关，优先使用 '
                'review_subscription_cleanup_candidates 生成待确认复核包；必要时可先补充 diagnose_subscription_cleanup_candidates 做只读诊断。'
                '禁止直接执行清理或修改。'
            )
        if not ai_prompt_hint and self._has_target_comparison_need(text):
            ai_prompt_hint = (
                '用户在对比多个影片、演员或订阅目标，或者询问哪个更值得关注。'
                '优先使用 compare_subscription_targets，一次性给出状态、订阅情况和配置差异；不要直接执行写操作。'
            )
        if not ai_prompt_hint and self._has_system_analysis_snapshot_need(text):
            ai_prompt_hint = (
                '用户在询问当前整体情况、综合分析、订阅+清理+报表+调度的统一快照。'
                '优先使用 compare_analysis_snapshot，只做只读分析。'
            )
        if not ai_prompt_hint and self._has_plan_generation_need(text):
            ai_prompt_hint = (
                '用户在要求根据已有分析生成处理计划、下一步计划或行动计划。'
                '优先使用 generate_action_plan_from_analysis，默认生成待确认计划，不直接执行。'
            )
        if not ai_prompt_hint and self._has_plan_confirmation_need(text):
            ai_prompt_hint = (
                '用户在确认执行待确认计划。只有当前存在 pending plan 时，才使用 execute_pending_action_plan 或 execute_pending_subscription_plan。'
            )
        if not ai_prompt_hint and self._has_plan_discard_need(text):
            ai_prompt_hint = (
                '用户在取消或丢弃待确认计划。只有当前存在 pending plan 时，才使用 discard_pending_action_plan 或 discard_pending_subscription_plan。'
            )
        if not ai_prompt_hint and self._has_subscription_cleanup_diagnosis_need(text):
            ai_prompt_hint = (
                '用户在检查订阅之间的重叠、重复覆盖、可清理项或统一修正机会。'
                '优先使用 diagnose_subscription_cleanup_candidates 做只读诊断，返回候选项和原因；不要生成计划，不要修改数据。'
            )
        if not ai_prompt_hint and self._has_explicit_subscription_cleanup_intent(text):
            ai_prompt_hint = (
                '用户明确要求清理、去重、合并重复综合订阅。'
                '先使用 list_general_subscriptions 或 diagnose_subscriptions 核对目标，再优先使用 '
                'cleanup_general_subscriptions 生成待确认计划；禁止直接执行。'
            )
        if not ai_prompt_hint and self._has_explicit_subscription_edit_intent(text):
            ai_prompt_hint = (
                '用户明确要求批量修改、统一修正综合订阅条件或偏好。'
                '先确认目标综合订阅 ID，再优先使用 batch_update_general_subscriptions 生成待确认计划；禁止直接执行。'
            )
        if not ai_prompt_hint and self._has_subscription_diagnosis_need(text):
            ai_prompt_hint = (
                '用户在询问当前订阅是否有问题、是否需要优化、哪些订阅长期无收益或存在重复。'
                '优先使用 diagnose_subscriptions；如果用户明确要建议，再使用 suggest_subscription_optimizations。'
            )
        if not ai_prompt_hint and self._has_article_analysis_need(text):
            ai_prompt_hint = (
                '用户在询问某条文章/资源为什么命中、没命中，或更接近哪部影片。'
                '优先使用 explain_article_match，只做解释和分析，不要直接触发下载或修改订阅。'
            )
        if not ai_prompt_hint and self._has_report_summary_need(text):
            ai_prompt_hint = (
                '用户在查看日报、周报、月报或订阅摘要。'
                '优先使用 summarize_subscription_report 返回对话式摘要，不要修改任务配置。'
            )
        if not ai_prompt_hint and self._has_scheduler_inspection_need(text):
            ai_prompt_hint = (
                '用户在查看任务调度、cron、失败任务或可用调度函数。'
                '优先使用 inspect_scheduler_tasks，只做检查和分析，不要执行或修改任务。'
            )
        if not ai_prompt_hint and self._has_implicit_recommendation_need(text) and not explicit_subscribe_intent:
            ai_prompt_hint = (
                '用户在询问当前有哪些值得订阅或值得关注的目标，即使没有明确说“推荐”。'
                '优先考虑直接使用 recommend_movies_from_rank_frequency、recommend_movies_by_subscriptions 或 '
                'recommend_cast_subscriptions_from_completed_movies 返回候选结果。'
            )
        if not ai_prompt_hint and self._has_subscription_management_need(text):
            ai_prompt_hint = (
                '用户在查看或管理已有订阅。优先使用 list_movie_subscriptions、list_cast_subscriptions、'
                'list_general_subscriptions、get_general_subscription_options 这些专用工具。'
                '如果用户在询问订阅问题、异常、长期未命中、重复项或优化空间，优先使用 '
                'diagnose_subscriptions 或 suggest_subscription_optimizations。'
                '如果用户明确要求暂停、恢复、取消、执行一次或修改订阅条件，再使用对应的订阅管理工具。'
            )
        return BotRouteDecision(should_call_ai=True, ai_prompt_hint=ai_prompt_hint)

    def _extract_movie_numbers(self, text: str) -> list[str]:
        return extract_movie_numbers(text)

    def _looks_like_movie_number_list(self, text: str) -> bool:
        return looks_like_movie_number_list(text)

    def _has_readonly_query_intent(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'搜索',
            r'搜一下',
            r'查一下',
            r'查询',
            r'查看',
            r'看看',
            r'详情',
            r'信息',
            r'介绍',
            r'推荐',
            r'找一下',
            r'找找',
            r'是什么',
            r'有没有',
            r'对比',
            r'比较',
            r'状态',
            r'是否已订阅',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_explicit_subscribe_intent(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'创建.*订阅',
            r'建立.*订阅',
            r'新增.*订阅',
            r'添加.*订阅',
            r'批量.*订阅',
            r'帮我订阅',
            r'直接订阅',
            r'立即订阅',
            r'开始订阅',
            r'订阅(这个|這個|该|該|这部|這部|这位|這位|它|他|她|ta)',
            r'^(请|帮我|麻烦)?\s*订阅\b',
            r'^(请|帮我|麻烦)?\s*订阅\s*[:：]?',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_explicit_status_mutation_intent(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'批量.*(暂停|恢复|取消)',
            r'(暂停|恢复|取消|删除).*(订阅|状态)',
            r'把.*订阅.*(暂停|恢复|取消)',
            r'(pause|resume|cancel)\b',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _extract_cast_names(self, text: str) -> list[str]:
        normalized = str(text or '').strip()
        if not normalized:
            return []
        if re.search(r'订阅\s*\d|查看\s*订阅\s*\d|状态\s*\d', normalized, re.IGNORECASE):
            return []
        cleaned = re.sub(r'[“”"\'\(\)（）【】\[\]<>《》]', ' ', normalized)
        segments = re.split(r'[、，,；;\n/]+', cleaned)
        names: list[str] = []
        seen: set[str] = set()
        stopwords = {
            '订阅', '批量订阅', '查看', '查询', '搜索', '搜一下', '查一下', '看看', '对比', '比较', '信息', '详情',
            '状态', '暂停', '恢复', '取消', '计划', '执行', '确认执行', '影片', '演员', '番号', '订阅id', 'id',
            'movie', 'movies', 'cast', 'casts', 'subscribe', 'subscription',
        }
        for segment in segments:
            candidate = segment.strip()
            if not candidate:
                continue
            candidate = re.sub(r'^(请|帮我|麻烦|想|我想|我想要|给我|把|将|把这几个|把这些)\s*', '', candidate, flags=re.IGNORECASE)
            candidate = re.sub(r'\b(订阅|查看|查询|搜索|搜一下|查一下|看看|对比|比较|状态|暂停|恢复|取消|计划|执行)\b', ' ', candidate, flags=re.IGNORECASE)
            candidate = re.sub(r'\s+', ' ', candidate).strip(' :：.-')
            if not candidate:
                continue
            if candidate.lower() in stopwords:
                continue
            if re.fullmatch(r'[0-9,\s]+', candidate):
                continue
            if re.search(r'[a-z]{2,}[\s-]*\d{2,}', candidate, re.IGNORECASE):
                continue
            if len(candidate) > 20:
                continue
            if not re.fullmatch(r'[\u3040-\u30ff\u3400-\u9fffA-Za-z0-9·・ー\-\s]+', candidate):
                continue
            lowered = candidate.casefold()
            if lowered in seen:
                continue
            seen.add(lowered)
            names.append(candidate)
        return names[:8]

    def _extract_subscription_ids(self, text: str) -> list[int]:
        normalized = str(text or '')
        if not re.search(r'订阅|subscription|subscribe|id', normalized, re.IGNORECASE):
            return []
        seen: set[int] = set()
        result: list[int] = []
        for value in re.findall(r'\b\d+\b', normalized):
            number = int(value)
            if number in seen:
                continue
            seen.add(number)
            result.append(number)
        return result[:20]

    def _build_batch_prompt_hint(
        self,
        text: str,
        *,
        readonly_query_intent: bool,
        explicit_subscribe_intent: bool,
        explicit_status_mutation_intent: bool,
        movie_numbers: list[str],
        cast_names: list[str],
        subscription_ids: list[int],
    ) -> str:
        target_lines: list[str] = []
        if len(movie_numbers) >= 2:
            target_lines.append(f'识别到多个番号: {", ".join(movie_numbers[:8])}')
        if len(cast_names) >= 2:
            target_lines.append(f'识别到多个演员名: {", ".join(cast_names[:8])}')
        if len(subscription_ids) >= 2:
            target_lines.append(f'识别到多个订阅 ID: {", ".join(str(item) for item in subscription_ids[:10])}')
        if not target_lines:
            return ''

        rules = [
            *target_lines,
            '这是多目标请求。优先一次使用批量工具或批量计划，不要拆成多次单项工具调用。',
        ]
        if readonly_query_intent and not explicit_subscribe_intent and not explicit_status_mutation_intent:
            rules.extend([
                '当前更像只读请求。只能搜索、查看、对比或查询状态，禁止创建或修改订阅。',
                '多个番号优先使用 batch_search_movies_by_numbers；多个演员名优先使用 batch_search_casts；多个订阅 ID 优先使用 batch_view_movie_subscription_status 或 batch_view_cast_subscription_status。',
            ])
        elif explicit_status_mutation_intent and len(subscription_ids) >= 2:
            rules.extend([
                '当前是明确的批量状态修改请求。若目标可能混合影片、演员、综合订阅，优先使用 batch_update_subscription_statuses。',
                '如果能确定为单一类型，再使用 batch_update_movie_subscription_status 或 batch_update_cast_subscription_status。',
                '如果仍无法判断目标类型，先按只读查看状态核对后再生成计划。',
            ])
        elif readonly_query_intent and len(subscription_ids) >= 2:
            rules.extend([
                '当前是批量订阅状态查询。优先使用 batch_view_movie_subscription_status 或 batch_view_cast_subscription_status。',
                '如果无法确定是影片订阅还是演员订阅，先分别按只读工具核对，不要修改状态。',
            ])
        elif explicit_subscribe_intent:
            rules.extend([
                '当前是明确的批量订阅请求。多个番号优先使用 batch_subscribe_movies。',
                '多个演员名优先先搜索和匹配，再使用 batch_subscribe_casts 生成待确认计划；有歧义时不要直接执行。',
            ])
        else:
            rules.extend([
                '当前存在只读/写入歧义，默认按只读处理。除非用户明确要求执行，否则不要创建或修改订阅。',
                '需要写操作时优先生成待确认计划，不要直接落库。',
            ])
        return ''.join(rules)

    def _has_explicit_cross_type_status_intent(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        action_patterns = [r'暂停', r'恢复', r'取消', r'pause', r'resume', r'cancel']
        type_patterns = [r'影片', r'电影', r'演员', r'综合', r'general']
        has_action = any(re.search(pattern, normalized, re.IGNORECASE) for pattern in action_patterns)
        type_hits = sum(1 for pattern in type_patterns if re.search(pattern, normalized, re.IGNORECASE))
        if has_action and type_hits >= 2 and re.search(r'订阅', normalized, re.IGNORECASE):
            return True
        patterns = [
            r'把这些订阅都(暂停|恢复|取消)',
            r'批量(暂停|恢复|取消).*(影片|电影).*(演员|综合)',
            r'批量(暂停|恢复|取消).*(演员|综合).*(影片|电影)',
            r'把(影片|电影).*(演员|综合).*(订阅)?.*(都)?(暂停|恢复|取消)',
            r'把(演员|综合).*(影片|电影).*(订阅)?.*(都)?(暂停|恢复|取消)',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_explicit_subscription_edit_intent(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'批量.*(修改|编辑|更新).*(综合订阅|订阅)',
            r'统一.*改成',
            r'把这些.*订阅.*改成',
            r'更新.*订阅条件',
            r'修改.*订阅偏好',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_cleanup_review_preference(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        cleanup_related = any(
            re.search(pattern, normalized, re.IGNORECASE)
            for pattern in [
                r'清理',
                r'去重',
                r'合并',
                r'重复.*订阅',
                r'重复规则',
                r'综合订阅',
                r'差异',
            ]
        )
        if not cleanup_related:
            return False
        preview_patterns = [
            r'先预览',
            r'先看看',
            r'先看',
            r'先确认',
            r'先别执行',
            r'不要执行',
            r'先给我看',
            r'看差异',
            r'确认差异',
            r'preview',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in preview_patterns)

    def _has_explicit_subscription_cleanup_intent(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'清理.*重复.*订阅',
            r'合并.*重复.*订阅',
            r'重复.*订阅.*去重',
            r'保留.*取消其他',
            r'帮我.*去重',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_implicit_recommendation_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'最近[^\n]{0,12}(值得|可以|适合).{0,8}订阅',
            r'最近[^\n]{0,12}(有什么|有哪些)(可以|值得|适合).{0,8}(订阅|关注)',
            r'(有什么|有哪些)(值得|可以|适合).{0,8}(订阅|关注)',
            r'应该.{0,8}(订阅|关注).{0,8}(什么|哪些|谁)?',
            r'看看.{0,8}(最近|现在).{0,8}(可以|值得|适合).{0,8}(订阅|关注)',
            r'根据.{0,8}(订阅|偏好).{0,8}(推荐|找)',
            r'按.{0,8}(订阅|喜好).{0,8}(推荐|筛)',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_rank_movie_cast_frequency_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        movie_rank_patterns = [
            r'影片榜单',
            r'电影榜单',
            r'影片排行',
            r'电影排行',
            r'影片排行榜',
            r'电影排行榜',
            r'rank movie',
            r'movie rank',
        ]
        cast_frequency_patterns = [
            r'演员频次',
            r'演员出现',
            r'女优频次',
            r'女优出现',
            r'出现次数最多的演员',
            r'出现频率最多的演员',
            r'出现次数最高的演员',
            r'出现频率最高的演员',
        ]
        return (
            any(re.search(pattern, normalized, re.IGNORECASE) for pattern in movie_rank_patterns)
            and any(re.search(pattern, normalized, re.IGNORECASE) for pattern in cast_frequency_patterns)
        )

    def _has_cast_rank_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'演员榜',
            r'演员排行',
            r'女优榜',
            r'女优排行',
            r'演员排名',
            r'女优排名',
            r'演员频次',
            r'女优频次',
            r'演员榜单',
            r'女优榜单',
            r'cast rank',
            r'cast ranking',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_target_comparison_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'对比',
            r'比较',
            r'哪个更(值得|适合|推荐)',
            r'谁更(值得|适合|推荐)',
            r'配置差异',
            r'订阅差异',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_system_analysis_snapshot_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'综合分析',
            r'分析一下当前',
            r'分析一下现状',
            r'当前情况',
            r'整体情况',
            r'整体概况',
            r'现状分析',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_plan_generation_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'根据.*分析.*(生成|给我).*(计划|方案)',
            r'生成.*(计划|方案)',
            r'下一步.*(计划|方案)',
            r'处理计划',
            r'行动计划',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_plan_confirmation_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        return normalized in {item.lower() for item in CONFIRM_PLAN_TEXTS}

    def _has_plan_discard_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        return normalized in {item.lower() for item in CANCEL_PLAN_TEXTS}

    def _has_subscription_management_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'我的订阅',
            r'当前订阅',
            r'影片订阅',
            r'演员订阅',
            r'综合订阅',
            r'暂停订阅',
            r'恢复订阅',
            r'取消订阅',
            r'管理订阅',
            r'修改订阅',
            r'编辑订阅',
            r'订阅条件',
            r'订阅偏好',
            r'执行一次',
            r'general',
            r'publisher',
            r'producer',
            r'series',
            r'genres?',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_subscription_diagnosis_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'诊断',
            r'有什么问题',
            r'哪里有问题',
            r'异常',
            r'重复订阅',
            r'长期未命中',
            r'长期没命中',
            r'优化建议',
            r'值得优化',
            r'低效',
            r'无收益',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_subscription_cleanup_diagnosis_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'哪些订阅.*(重叠|重复覆盖|覆盖)',
            r'(重叠|重复覆盖|覆盖).*(订阅|规则)',
            r'可以清理',
            r'清理候选',
            r'统一修正',
            r'重复来源',
            r'多来源',
            r'重复规则',
            r'配置分歧',
            r'分析.*(影片|演员|综合).*(重复|重叠|覆盖)',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_article_analysis_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'文章',
            r'资源',
            r'命中',
            r'没命中',
            r'未命中',
            r'为什么.*订阅',
            r'为什么.*影片',
            r'更接近',
            r'article',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_report_summary_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'日报',
            r'周报',
            r'月报',
            r'摘要',
            r'总结',
            r'汇总',
            r'本周',
            r'本月',
            r'report',
            r'summary',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _has_scheduler_inspection_need(self, text: str) -> bool:
        normalized = (text or '').strip().lower()
        if not normalized:
            return False
        patterns = [
            r'调度',
            r'任务',
            r'cron',
            r'定时',
            r'失败任务',
            r'调度函数',
            r'scheduler',
            r'task',
        ]
        return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in patterns)

    def _find_movie_by_number(self, db, number: str) -> Movie | None:
        compact = ''.join(char for char in number.lower() if char.isalnum())
        if not compact:
            return None
        normalized_number = func.regexp_replace(func.lower(func.coalesce(Movie.number, '')), r'[^a-z0-9]+', '', 'g')
        return (
            db.query(Movie)
            .filter(normalized_number == compact)
            .order_by(Movie.id.desc())
            .first()
        )

    def _movie_attachment(self, movie: Movie | None) -> BotMessageAttachment | None:
        if movie is None:
            return None
        image_url = (movie.banner or '').strip()
        if not image_url:
            return None
        title = movie.cn_title or movie.title or movie.number or ''
        caption = ' '.join(part for part in [movie.number or '', title] if part).strip()
        return BotMessageAttachment(image_url=image_url, caption=caption[:1024])

    def _batch_subscribe_from_text(self, text: str, ai_enabled: bool) -> BotMessageResponse:
        numbers = self._extract_movie_numbers(text)
        if not numbers:
            if ai_enabled:
                return BotMessageResponse(text='未识别到有效番号列表，请直接发送类似 ABC-123、MIDE-001 这样的番号。')
            return BotMessageResponse(text='当前未配置 AI，且消息中未识别到有效番号列表。请直接发送类似 ABC-123、MIDE-001 的番号列表。')

        with session_scope() as db:
            default_filter = (
                db.query(Filter)
                .order_by(Filter.is_default.desc(), Filter.id.asc())
                .first()
            )
            default_priority = (
                db.query(Priority)
                .order_by(Priority.is_default.desc(), Priority.id.asc())
                .first()
            )

            subscribed_numbers = []
            existing_numbers = []
            failed_numbers = []
            attachments: list[BotMessageAttachment] = []
            seen_images: set[str] = set()

            for number in numbers:
                movie = self._find_movie_by_number(db, number)
                if movie is None:
                    try:
                        movie_service.network_search_movies(MovieSearchParam(keyword=number, page=1, page_size=5), db)
                        db.flush()
                    except Exception:
                        logger.exception(f'{self.platform_label} 批量订阅网络搜索失败 | number={number}')
                    movie = self._find_movie_by_number(db, number)

                if movie is None:
                    failed_numbers.append(f'{number}: 未找到影片')
                    continue

                attachment = self._movie_attachment(movie)
                if attachment is not None and attachment.image_url not in seen_images and len(attachments) < 3:
                    seen_images.add(attachment.image_url)
                    attachments.append(attachment)

                try:
                    subscribe_service.sub_movie(
                        SubscribeParam(
                            movie_id=movie.id,
                            filter_id=default_filter.id if default_filter else None,
                            priority_id=default_priority.id if default_priority else None,
                            inherit_pre_download_from_filter=True,
                        ),
                        db,
                    )
                    subscribed_numbers.append(movie.number or number)
                except ValueError as exc:
                    if 'already subscribed' in str(exc):
                        existing_numbers.append(movie.number or number)
                    else:
                        failed_numbers.append(f'{movie.number or number}: {exc}')
                except Exception as exc:
                    logger.exception(f'{self.platform_label} 批量订阅失败 | number={number}, movie_id={movie.id}')
                    failed_numbers.append(f'{movie.number or number}: {exc}')

            lines = [
                f'已识别番号 {len(numbers)} 个。',
                f'默认过滤器: {default_filter.filter_name if default_filter else "未配置"}',
                f'默认排序器: {default_priority.priority_name if default_priority else "未配置"}',
            ]
            if subscribed_numbers:
                lines.append(f'成功订阅 {len(subscribed_numbers)} 个: {", ".join(subscribed_numbers)}')
            if existing_numbers:
                lines.append(f'已存在订阅 {len(existing_numbers)} 个: {", ".join(existing_numbers)}')
            if failed_numbers:
                lines.append('失败项:')
                lines.extend(failed_numbers[:20])
            if ai_enabled:
                lines.append('已检测到番号消息，已直接按订阅模式处理，未调用 AI。')
            else:
                lines.append('当前未配置 AI，已按番号列表模式直接处理。')
            return BotMessageResponse(text='\n'.join(lines), attachments=attachments)


__all__ = [
    'BotMessageAttachment',
    'BotMessageResponse',
    'BotRouteDecision',
    'CANCEL_PLAN_TEXTS',
    'CONFIRM_PLAN_TEXTS',
    'SHARED_BOT_HELP_TEXT',
    'SharedBotTextRouter',
    'VIEW_PLAN_TEXTS',
]
