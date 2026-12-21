from importlib import import_module

from .movie_number import extract_movie_numbers, looks_like_movie_number_list, normalize_movie_number_text
from .router import (
    BotMessageAttachment,
    BotMessageResponse,
    BotRouteDecision,
    CANCEL_PLAN_TEXTS,
    CONFIRM_PLAN_TEXTS,
    SHARED_BOT_HELP_TEXT,
    SharedBotTextRouter,
    VIEW_PLAN_TEXTS,
)
from .platform import (
    BaseAsyncMessageStream,
    BaseAsyncResponseAdapter,
    BaseSyncMessageStream,
    BaseSyncResponseAdapter,
    ButtonPayload,
    iter_button_payloads,
    normalize_message_text,
    split_message_chunks,
)

_AGENT_EXPORTS = {
    'AIAttachment',
    'AIButton',
    'AIChatResponse',
    'SharedAIAgent',
    'TelegramAIAgent',
    'TelegramAttachment',
    'TelegramButton',
    'TelegramChatResponse',
    'shared_ai_agent',
    'telegram_ai_agent',
}


def __getattr__(name: str):
    if name in _AGENT_EXPORTS:
        module = import_module('.agent', __name__)
        return getattr(module, name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


__all__ = [
    'AIAttachment',
    'AIButton',
    'AIChatResponse',
    'SharedAIAgent',
    'TelegramAIAgent',
    'TelegramAttachment',
    'TelegramButton',
    'TelegramChatResponse',
    'shared_ai_agent',
    'telegram_ai_agent',
    'extract_movie_numbers',
    'looks_like_movie_number_list',
    'normalize_movie_number_text',
    'BotMessageAttachment',
    'BotMessageResponse',
    'BotRouteDecision',
    'CANCEL_PLAN_TEXTS',
    'CONFIRM_PLAN_TEXTS',
    'SHARED_BOT_HELP_TEXT',
    'SharedBotTextRouter',
    'VIEW_PLAN_TEXTS',
    'BaseAsyncMessageStream',
    'BaseAsyncResponseAdapter',
    'BaseSyncMessageStream',
    'BaseSyncResponseAdapter',
    'ButtonPayload',
    'iter_button_payloads',
    'normalize_message_text',
    'split_message_chunks',
]
