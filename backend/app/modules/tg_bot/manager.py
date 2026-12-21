import json
import logging
import threading
import time
from typing import Any, Callable

import telebot
from sqlalchemy.orm import Session
from telebot import apihelper, types

from app.api.services.page_agent_service import load_page_agent_config
from app.core.database import session_scope
from app.enums import PusherEnum, SystemConfigEnum
from app.modules.ai_bot.platform import BaseSyncMessageStream, BaseSyncResponseAdapter, iter_button_payloads
from app.models import Config
from app.modules.ai_bot.router import BotMessageResponse as MessageResponse
from app.modules.ai_bot.router import SHARED_BOT_HELP_TEXT, SharedBotTextRouter
from app.modules.notification.telegram import get_image
from app.utils.log import logger
from app.utils.proxy import build_telebot_proxy





def _resolve_text_format(text_format: str | None) -> str:
    return (text_format or 'plain').strip().lower() or 'plain'


def _telegram_parse_mode(text_format: str | None) -> str | None:
    normalized = _resolve_text_format(text_format)
    if normalized == 'markdown':
        return 'Markdown'
    return None


def _should_fallback_plain(exc: Exception) -> bool:
    error_text = str(exc).lower()
    return 'parse entities' in error_text or "can't parse entities" in error_text

def _build_inline_keyboard(buttons: list[Any] | None):
    if not buttons:
        return None
    markup = types.InlineKeyboardMarkup(row_width=3)
    keyboard_buttons = []
    for item in iter_button_payloads(buttons):
        if item.url:
            keyboard_buttons.append(types.InlineKeyboardButton(text=item.text, url=item.url))
        elif item.callback_data:
            keyboard_buttons.append(types.InlineKeyboardButton(text=item.text, callback_data=item.callback_data))
    if not keyboard_buttons:
        return None
    markup.add(*keyboard_buttons)
    return markup


def _register_bot_commands(bot: telebot.TeleBot):
    commands = [
        types.BotCommand('start', '查看机器人说明'),
        types.BotCommand('help', '查看帮助信息'),
        types.BotCommand('clear', '清空当前会话上下文'),
    ]
    bot.set_my_commands(commands)
    try:
        bot.set_chat_menu_button(menu_button=types.MenuButtonCommands())
    except Exception:
        logger.debug('TG 菜单按钮注册失败，继续使用默认菜单配置')


class TelegramResponseAdapter(BaseSyncResponseAdapter):
    chunk_size = 3500

    def __init__(self, config_getter: Callable[[], dict[str, Any]]):
        self._config_getter = config_getter

    def _config(self) -> dict[str, Any]:
        return self._config_getter() or {}

    def build_markup(self, buttons: list[Any] | None):
        return _build_inline_keyboard(buttons)

    def send_chunk(self, target: tuple[telebot.TeleBot, int], text: str, reply_markup: Any = None, text_format: str = 'plain'):
        bot, chat_id = target
        self._send_message(bot, chat_id, text, reply_markup=reply_markup, text_format=text_format)

    def _send_message(self, bot: telebot.TeleBot, chat_id: int, text: str, reply_markup: Any = None, text_format: str = 'plain'):
        parse_mode = _telegram_parse_mode(text_format)
        try:
            return bot.send_message(chat_id, text, reply_markup=reply_markup, parse_mode=parse_mode)
        except Exception as exc:
            if parse_mode is None or not _should_fallback_plain(exc):
                raise
            logger.warning(f'TG Markdown 解析失败，自动降级为纯文本 | chat_id={chat_id}, error={exc}')
            return bot.send_message(chat_id, text, reply_markup=reply_markup)

    def _edit_message(self, bot: telebot.TeleBot, chat_id: int, message_id: int, text: str, reply_markup: Any = None, text_format: str = 'plain'):
        parse_mode = _telegram_parse_mode(text_format)
        try:
            bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, reply_markup=reply_markup, parse_mode=parse_mode)
        except Exception as exc:
            if parse_mode is None or not _should_fallback_plain(exc):
                raise
            logger.warning(f'TG Markdown 编辑解析失败，自动降级为纯文本 | chat_id={chat_id}, message_id={message_id}, error={exc}')
            bot.edit_message_text(text, chat_id=chat_id, message_id=message_id, reply_markup=reply_markup)

    def send_attachments(self, target: tuple[telebot.TeleBot, int], attachments: list[Any] | None):
        config = self._config()
        if not config.get('push_image'):
            return

        bot, chat_id = target
        has_spoiler = bool(config.get('spoiler'))
        for attachment in attachments or []:
            image_url = (attachment.image_url or '').strip()
            caption = (attachment.caption or '').strip()
            if not image_url:
                if caption:
                    try:
                        self._send_message(bot, chat_id, caption)
                    except Exception:
                        logger.exception(f'TG 附件文本发送失败 | chat_id={chat_id}')
                continue
            try:
                image = get_image(image_url)
                if image is not None:
                    bot.send_photo(chat_id, photo=image, caption=caption or None, has_spoiler=has_spoiler)
                    continue
                logger.warning(f'TG 图片获取失败，跳过图片发送 | chat_id={chat_id}, image_url={image_url}')
            except Exception:
                logger.exception(f'TG 图片发送失败，已跳过图片 | chat_id={chat_id}, image_url={image_url}')
            if caption:
                try:
                    self._send_message(bot, chat_id, caption)
                except Exception:
                    logger.exception(f'TG 图片降级文本发送失败 | chat_id={chat_id}, image_url={image_url}')



class TelegramMessageStream(BaseSyncMessageStream):
    chunk_size = 3500
    min_update_interval = 0.8
    min_delta_chars = 80

    def __init__(self, bot: telebot.TeleBot, chat_id: int, response_adapter: TelegramResponseAdapter):
        super().__init__()
        self.bot = bot
        self.chat_id = chat_id
        self.message_id: int | None = None
        self._response_adapter = response_adapter
        self._content_started = False

    def update_content(self, text: str, force: bool = False):
        self._content_started = True
        self.update(text, force=force)

    def update_status(self, text: str):
        if self._content_started or self._message_created:
            return
        self.update(text, force=True)

    def _build_markup(self, buttons: list[Any] | None):
        return self._response_adapter.build_markup(buttons)

    def _send_or_edit(self, text: str, reply_markup=None, text_format: str = 'plain'):
        if self.message_id is None:
            message = self._response_adapter._send_message(self.bot, self.chat_id, text, reply_markup=reply_markup, text_format=text_format)
            self.message_id = message.message_id
            self._mark_sent(text)
        elif text != self._last_text or reply_markup is not None:
            try:
                self._response_adapter._edit_message(self.bot, self.chat_id, self.message_id, text, reply_markup=reply_markup, text_format=text_format)
                self._mark_sent(text)
            except Exception as exc:
                if 'message is not modified' not in str(exc).lower():
                    logger.warning(f'TG 流式消息更新失败 | chat_id={self.chat_id}, error={exc}')

    def _send_followup(self, text: str, reply_markup=None, text_format: str = 'plain'):
        self._response_adapter._send_message(self.bot, self.chat_id, text, reply_markup=reply_markup, text_format=text_format)



class TelegramAIBotManager:

    def __init__(self):
        self._lock = threading.RLock()
        self._bot: telebot.TeleBot | None = None
        self._thread: threading.Thread | None = None
        self._config: dict[str, Any] = {}
        self._running = False
        self._text_router = SharedBotTextRouter('TG')
        self._response_adapter = TelegramResponseAdapter(lambda: self._config)

    def _restart_signature(self, config: dict[str, Any] | None = None) -> tuple[bool, str]:
        runtime_config = config or {}
        return bool(runtime_config.get('enabled')), str(runtime_config.get('bot_token') or '').strip()

    def reload(self, config: dict[str, Any] | None = None):
        with self._lock:
            next_config = config or self._load_config()
            current_signature = self._restart_signature(self._config)
            next_signature = self._restart_signature(next_config)
            thread_alive = self._thread is not None and self._thread.is_alive()

            self._config = next_config

            if current_signature != next_signature:
                logger.info(
                    'TG AI Bot 检测到关键配置变更，准备重启 | '
                    f'enabled_changed={current_signature[0] != next_signature[0]}, '
                    f'token_changed={current_signature[1] != next_signature[1]}'
                )
                self.stop()
                self.start(next_config)
                return

            if next_signature[0] and next_signature[1] and not thread_alive:
                logger.info('TG AI Bot 当前未运行且配置可用，准备启动')
                self.start(next_config)
                return

            logger.info('TG AI Bot 配置已更新，无需重启')

    def start(self, config: dict[str, Any] | None = None):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                logger.info('TG AI Bot 已在运行，跳过重复启动')
                return
            config = config or self._load_config()
            self._config = config
            if not config.get('enabled'):
                logger.info('TG AI Bot 未启用，跳过启动')
                return
            bot_token = (config.get('bot_token') or '').strip()
            if not bot_token:
                logger.warning('TG AI Bot 启动失败，缺少 Telegram Bot Token，请先在 Telegram 通知中配置')
                return
            try:
                apihelper.proxy = build_telebot_proxy()
                self._bot = telebot.TeleBot(bot_token)
                self._register_handlers(self._bot)
                _register_bot_commands(self._bot)
                self._running = True
                self._thread = threading.Thread(target=self._polling_loop, name='tg-ai-bot', daemon=True)
                self._thread.start()
                logger.success('TG AI Bot 已启动')
            except Exception:
                self._running = False
                self._bot = None
                self._thread = None
                logger.exception('TG AI Bot 启动失败')

    def stop(self):
        thread = None
        with self._lock:
            self._running = False
            if self._bot is not None:
                try:
                    self._bot.stop_polling()
                except Exception:
                    logger.exception('TG AI Bot 停止失败')
            thread = self._thread
            self._bot = None
            self._thread = None
        self._join_thread(thread)

    def _join_thread(self, thread: threading.Thread | None, timeout: float = 10.0):
        if thread is None or thread is threading.current_thread():
            return
        if thread.is_alive():
            thread.join(timeout=timeout)

    def build_runtime_config(
        self,
        db: Session | None = None,
        bot_config: dict[str, Any] | None = None,
        telegram_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if db is None:
            with session_scope() as inner_db:
                return self.build_runtime_config(inner_db, bot_config, telegram_config)

        runtime_config = dict(bot_config or self._load_json_config(db, SystemConfigEnum.TG_BOT_CONFIG.value))
        shared_telegram_config = dict(telegram_config or self._load_json_config(db, PusherEnum.TELEGRAM.value))

        bot_token = (shared_telegram_config.get('bot_token') or '').strip()
        if bot_token:
            runtime_config['bot_token'] = bot_token

        if not runtime_config.get('allowed_chat_ids'):
            chat_id = shared_telegram_config.get('chat_id')
            if chat_id:
                runtime_config['allowed_chat_ids'] = str(chat_id)

        runtime_config['push_image'] = bool(shared_telegram_config.get('push_image'))
        runtime_config['spoiler'] = bool(shared_telegram_config.get('spoiler'))
        return runtime_config

    def _load_config(self) -> dict[str, Any]:
        with session_scope() as db:
            return self.build_runtime_config(db)

    def _load_json_config(self, db: Session, key: str) -> dict[str, Any]:
        config = db.query(Config).filter(Config.key == key).first()
        if not config or not config.content:
            return {}
        return json.loads(str(config.content))

    def _page_agent_enabled(self) -> bool:
        with session_scope() as db:
            config = load_page_agent_config(db)
        return bool(config.get('base_url') and config.get('api_key') and config.get('model'))

    def _polling_loop(self):
        while self._running and self._bot is not None:
            try:
                self._bot.infinity_polling(timeout=20, long_polling_timeout=20, logger_level=logging.ERROR)
            except Exception:
                logger.exception('TG AI Bot 轮询异常，5 秒后重试')
                time.sleep(5)

    def send_text(
        self,
        text: str,
        chat_ids: Any = None,
        attachments: list[Any] | None = None,
        buttons: list[Any] | None = None,
        text_format: str = 'plain',
    ):
        runtime_config = self._load_config()
        bot_token = (runtime_config.get('bot_token') or '').strip()
        if not bot_token:
            logger.warning('TG AI Bot 主动推送失败，缺少 Telegram Bot Token')
            return

        target_chat_ids = self._parse_chat_ids(chat_ids) if chat_ids is not None else set()
        if not target_chat_ids:
            target_chat_ids = self._parse_chat_ids(runtime_config.get('allowed_chat_ids'))
        if not target_chat_ids:
            logger.warning('TG AI Bot 主动推送失败，未配置可用 chat_id')
            return

        apihelper.proxy = build_telebot_proxy()
        bot = self._bot if self._bot is not None else telebot.TeleBot(bot_token)
        for chat_id in target_chat_ids:
            try:
                self._send_response(bot, chat_id, MessageResponse(text=text, attachments=attachments or [], buttons=buttons or [], text_format=text_format))
            except Exception:
                logger.exception(f'TG AI Bot 主动推送消息失败 | chat_id={chat_id}')

    def _register_handlers(self, bot: telebot.TeleBot):
        @bot.callback_query_handler(func=lambda call: bool(getattr(call, 'data', None)))
        def handle_callback(call):
            chat_id = getattr(getattr(call, 'message', None), 'chat', None).id if getattr(call, 'message', None) else None
            if chat_id is None:
                return
            if not self._is_chat_allowed(chat_id):
                bot.answer_callback_query(call.id, '当前 chat_id 未被授权使用该机器人。')
                return
            action = (call.data or '').strip()
            if not action.startswith('tgai:'):
                return

            from app.modules.ai_bot.agent import shared_ai_agent

            try:
                response = shared_ai_agent.handle_button_action(chat_id, action)
                if shared_ai_agent.should_clear_button_markup(action):
                    self._clear_reply_markup(bot, chat_id, call.message.message_id)
                bot.answer_callback_query(call.id, '已处理。')
                self._send_response(bot, chat_id, MessageResponse(
                    text=response.text,
                    attachments=response.attachments,
                    buttons=response.buttons,
                    text_format=response.text_format,
                ))
            except Exception:
                logger.exception('TG AI Bot 处理按钮点击失败')
                bot.answer_callback_query(call.id, '处理失败，请稍后重试。')

        @bot.message_handler(commands=['start', 'help'])
        def handle_help(message):
            if not self._is_chat_allowed(message.chat.id):
                bot.reply_to(message, '当前 chat_id 未被授权使用该机器人。')
                return
            bot.reply_to(message, SHARED_BOT_HELP_TEXT)

        @bot.message_handler(commands=['clear'])
        def handle_clear(message):
            if not self._is_chat_allowed(message.chat.id):
                bot.reply_to(message, '当前 chat_id 未被授权使用该机器人。')
                return
            from app.modules.ai_bot.agent import shared_ai_agent

            shared_ai_agent.clear_history(message.chat.id)
            bot.reply_to(message, '已清空当前会话上下文。')

        @bot.message_handler(func=lambda message: True, content_types=['text'])
        def handle_text(message):
            if not self._is_chat_allowed(message.chat.id):
                bot.reply_to(message, f'当前 chat_id 未被授权: {message.chat.id}')
                return
            text = (message.text or '').strip()
            if not text:
                bot.reply_to(message, '请输入要执行的内容。')
                return

            streamer: TelegramMessageStream | None = None
            response = MessageResponse(text='处理中...')
            try:
                bot.send_chat_action(message.chat.id, 'typing')
                ai_enabled = self._page_agent_enabled()
                route = self._text_router.route_text(message.chat.id, text, ai_enabled)
                if route.response is not None:
                    response = route.response
                else:
                    user_label = message.from_user.username or message.from_user.full_name or str(message.chat.id)
                    streamer = TelegramMessageStream(bot, message.chat.id, self._response_adapter)
                    from app.modules.ai_bot.agent import shared_ai_agent

                    response = shared_ai_agent.chat_with_details(
                        message.chat.id,
                        text,
                        user_label=user_label,
                        stream_callback=streamer.update_content,
                        status_callback=streamer.update_status,
                        prompt_hint=route.ai_prompt_hint,
                    )
            except Exception:
                logger.exception('TG AI Bot 处理消息失败')
                response = MessageResponse(text='处理消息时发生异常，请稍后重试。')

            if streamer is not None:
                streamer.finish(response.text, buttons=getattr(response, 'buttons', None), text_format=getattr(response, 'text_format', 'plain'))
                self._response_adapter.send_attachments((bot, message.chat.id), response.attachments)
            else:
                self._send_response(bot, message.chat.id, response)

    def _send_response(self, bot: telebot.TeleBot, chat_id: int, response: MessageResponse | Any):
        self._response_adapter.send_response((bot, chat_id), response)

    def _clear_reply_markup(self, bot: telebot.TeleBot, chat_id: int, message_id: int | None):
        if message_id is None:
            return
        try:
            bot.edit_message_reply_markup(chat_id=chat_id, message_id=message_id, reply_markup=None)
        except Exception:
            logger.debug(f'TG 清理按钮失败 | chat_id={chat_id}, message_id={message_id}')

    def _is_chat_allowed(self, chat_id: int) -> bool:
        values = self._parse_chat_ids(self._config.get('allowed_chat_ids'))
        if not values:
            return False
        return chat_id in values

    def _parse_chat_ids(self, raw_value: Any) -> set[int]:
        if raw_value is None:
            return set()
        if isinstance(raw_value, list):
            result = set()
            for item in raw_value:
                try:
                    result.add(int(item))
                except (TypeError, ValueError):
                    continue
            return result
        result = set()
        for item in str(raw_value).replace('\n', ',').split(','):
            item = item.strip()
            if not item:
                continue
            try:
                result.add(int(item))
            except ValueError:
                continue
        return result




tg_bot_manager = TelegramAIBotManager()
