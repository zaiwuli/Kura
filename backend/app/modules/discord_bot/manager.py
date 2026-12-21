import asyncio
import json
import threading
import time
from typing import Any, Callable

from sqlalchemy.orm import Session

from app.api.services.page_agent_service import load_page_agent_config
from app.core.database import session_scope
from app.enums import PusherEnum, SystemConfigEnum
from app.modules.ai_bot.platform import BaseAsyncMessageStream, BaseAsyncResponseAdapter, iter_button_payloads
from app.models import Config
from app.modules.ai_bot.router import BotMessageResponse as MessageResponse
from app.modules.ai_bot.router import SHARED_BOT_HELP_TEXT, SharedBotTextRouter
from app.modules.notification.discord import download_discord_image
from app.utils.log import logger
from app.utils.proxy import build_discord_proxy_options, get_proxy_url

try:
    import discord
except ImportError:  # pragma: no cover - runtime dependency
    discord = None


class DiscordResponseAdapter(BaseAsyncResponseAdapter):
    chunk_size = 1900

    def __init__(self, config_getter: Callable[[], dict[str, Any]]):
        self._config_getter = config_getter

    def _config(self) -> dict[str, Any]:
        return self._config_getter() or {}

    def build_markup(self, buttons: list[Any] | None):
        if discord is None or not buttons:
            return None

        view = discord.ui.View(timeout=3600)
        for item in iter_button_payloads(buttons)[:25]:
            if item.url:
                view.add_item(discord.ui.Button(label=item.text[:80], url=item.url))
                continue
            if not item.callback_data:
                continue

            button = discord.ui.Button(
                label=item.text[:80],
                custom_id=item.callback_data[:100],
                style=discord.ButtonStyle.secondary,
            )

            async def _callback(interaction, action=item.callback_data):
                await self.on_button(action, interaction)

            button.callback = _callback
            view.add_item(button)
        return view if view.children else None

    async def send_chunk(self, target, text: str, reply_markup: Any = None, text_format: str = 'plain'):
        await target.send(text, view=reply_markup)

    async def send_attachments(self, target, attachments: list[Any] | None):
        if discord is None or not self._config().get('push_image'):
            return
        spoiler = bool(self._config().get('spoiler'))
        for attachment in attachments or []:
            image_url = str(getattr(attachment, 'image_url', '') or '').strip()
            if not image_url:
                continue
            caption = str(getattr(attachment, 'caption', '') or '').strip()
            try:
                if spoiler:
                    image = download_discord_image(image_url)
                    if image is None:
                        if caption:
                            await target.send(caption[:2000])
                        continue
                    file = discord.File(fp=image, filename='image.jpg', spoiler=True)
                    await target.send(content=caption[:2000] if caption else None, file=file)
                    continue

                embed = discord.Embed(description=caption[:4096] if caption else None)
                embed.set_image(url=image_url)
                await target.send(embed=embed)
            except Exception:
                logger.exception(f'Discord 发送图片失败 | channel_id={getattr(target, "id", None)}, image_url={image_url}')


    async def on_button(self, action: str, interaction):
        raise NotImplementedError


class DiscordMessageStream(BaseAsyncMessageStream):
    chunk_size = 1900
    min_update_interval = 2.0
    min_delta_chars = 200
    rate_limit_cooldown = 5.0

    def __init__(self, loop: asyncio.AbstractEventLoop, message: Any, response_adapter: DiscordResponseAdapter):
        super().__init__()
        self.loop = loop
        self.message = message
        self._response_adapter = response_adapter
        self._rate_limited_until = 0.0
        self._content_started = False
        self._status_sent = False

    def update_content(self, text: str, force: bool = False):
        self._content_started = True
        self.update(text, force=force)

    def update_status(self, text: str):
        if self._content_started or self._status_sent:
            return
        self._status_sent = True
        self.update(text, force=True)

    def _stream_loop(self):
        return self.loop

    def _in_cooldown(self, now: float) -> bool:
        return now < self._rate_limited_until

    async def _edit_message(self, text: str, buttons: list[Any] | None = None, text_format: str = 'plain') -> bool:
        try:
            await self.message.edit(content=text, view=self._response_adapter.build_markup(buttons))
            self._mark_edited(text)
            return True
        except Exception as exc:
            error_text = str(exc).lower()
            if 'rate limited' in error_text or '429' in error_text:
                self._rate_limited_until = time.time() + self.rate_limit_cooldown
                logger.warning(
                    f'Discord 流式消息编辑触发限流 | channel_id={getattr(self.message.channel, "id", None)}, cooldown={self.rate_limit_cooldown}s'
                )
            else:
                logger.warning(f'Discord 流式消息更新失败 | channel_id={getattr(self.message.channel, "id", None)}, error={exc}')
            return False

    async def _send_followup(self, text: str, buttons: list[Any] | None = None, text_format: str = 'plain'):
        await self.message.channel.send(text, view=self._response_adapter.build_markup(buttons))


class DiscordAIBotManager:

    def __init__(self):
        self._lock = threading.RLock()
        self._client: Any = None
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._config: dict[str, Any] = {}
        self._running = False
        self._text_router = SharedBotTextRouter('Discord')
        self._response_adapter = self._build_response_adapter()

    def _build_response_adapter(self) -> DiscordResponseAdapter:
        manager = self

        class _Adapter(DiscordResponseAdapter):
            async def on_button(self, action: str, interaction):
                await manager._handle_button_action(interaction, action)

        return _Adapter(lambda: manager._config)

    def reload(self, config: dict[str, Any] | None = None):
        with self._lock:
            self.stop()
            self.start(config)

    def start(self, config: dict[str, Any] | None = None):
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                logger.info('Discord AI Bot 已在运行，跳过重复启动')
                return
            config = config or self._load_config()
            self._config = config
            if not config.get('enabled'):
                logger.info('Discord AI Bot 未启用，跳过启动')
                return
            if discord is None:
                logger.warning('Discord AI Bot 启动失败，缺少 discord.py 依赖，请先安装 requirements.txt')
                return

            bot_token = (config.get('bot_token') or '').strip()
            if not bot_token:
                logger.warning('Discord AI Bot 启动失败，缺少 Discord Bot Token，请先在 Discord 通知中配置')
                return

            self._running = True
            self._thread = threading.Thread(target=self._run_client, name='discord-ai-bot', daemon=True)
            self._thread.start()

    def stop(self):
        thread = None
        with self._lock:
            self._running = False
            if self._client is not None and self._loop is not None:
                try:
                    future = asyncio.run_coroutine_threadsafe(self._client.close(), self._loop)
                    future.result(timeout=10)
                except Exception:
                    logger.exception('Discord AI Bot 停止失败')
            thread = self._thread
            self._client = None
            self._loop = None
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
        discord_config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if db is None:
            with session_scope() as inner_db:
                return self.build_runtime_config(inner_db, bot_config, discord_config)

        runtime_config = dict(bot_config or self._load_json_config(db, SystemConfigEnum.DISCORD_BOT_CONFIG.value))
        shared_discord_config = dict(discord_config or self._load_json_config(db, PusherEnum.DISCORD.value))

        bot_token = (shared_discord_config.get('bot_token') or '').strip()
        if bot_token:
            runtime_config['bot_token'] = bot_token

        if not runtime_config.get('allowed_channel_ids'):
            channel_id = shared_discord_config.get('channel_id')
            if channel_id:
                runtime_config['allowed_channel_ids'] = str(channel_id)

        runtime_config['push_image'] = bool(shared_discord_config.get('push_image'))
        runtime_config['spoiler'] = bool(shared_discord_config.get('spoiler'))
        return runtime_config

    def send_text(
        self,
        text: str,
        channel_ids: Any = None,
        attachments: list[Any] | None = None,
        buttons: list[Any] | None = None,
        text_format: str = 'plain',
    ):
        if discord is None or self._loop is None or self._client is None:
            logger.warning('Discord AI Bot 主动推送失败，机器人未运行')
            return
        targets = self._parse_channel_ids(channel_ids) if channel_ids is not None else set()
        if not targets:
            targets = self._parse_channel_ids(self._config.get('allowed_channel_ids'))
        if not targets:
            logger.warning('Discord AI Bot 主动推送失败，未配置可用 channel_id')
            return
        for channel_id in targets:
            asyncio.run_coroutine_threadsafe(
                self._send_message_to_channel(channel_id, MessageResponse(text=text, attachments=attachments or [], buttons=buttons or [], text_format=text_format)),
                self._loop,
            )

    def _run_client(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._client = self._create_client()
            token = str(self._config.get('bot_token') or '').strip()
            self._loop.run_until_complete(self._client.start(token))
        except Exception as exc:
            if discord is not None and isinstance(exc, getattr(discord.errors, 'PrivilegedIntentsRequired', tuple())):
                logger.error(
                    'Discord AI Bot 启动失败：当前应用未开启 Message Content Intent。'
                    '请前往 https://discord.com/developers/applications/ -> Bot -> Privileged Gateway Intents，'
                    '启用 Message Content Intent 后重启服务。'
                )
            else:
                logger.exception('Discord AI Bot 启动失败')
        finally:
            self._running = False
            if self._client is not None:
                try:
                    self._loop.run_until_complete(self._client.close())
                except Exception:
                    logger.debug('Discord AI Bot 关闭时忽略异常')
            self._client = None
            loop = self._loop
            self._loop = None
            if loop is not None and not loop.is_closed():
                loop.close()

    def _create_client(self):
        intents = discord.Intents.default()
        intents.message_content = True

        proxy = get_proxy_url()
        client_options: dict[str, Any] = {'intents': intents}
        if proxy:
            client_options.update(build_discord_proxy_options(proxy, loop=self._loop))
            logger.info(f'Discord AI Bot 使用代理: {proxy}')

        client = discord.Client(**client_options)
        tree = discord.app_commands.CommandTree(client)

        @tree.command(name='ping', description='检查 Discord AI Bot 是否在线')
        async def ping_command(interaction):
            if not self._is_channel_allowed(interaction.channel_id):
                await interaction.response.send_message('当前频道未被授权使用该机器人。', ephemeral=True)
                return
            await interaction.response.send_message('pong')

        @tree.command(name='status', description='查看 Discord AI Bot 当前状态')
        async def status_command(interaction):
            if not self._is_channel_allowed(interaction.channel_id):
                await interaction.response.send_message('当前频道未被授权使用该机器人。', ephemeral=True)
                return
            await interaction.response.send_message(self._build_status_text())

        @client.event
        async def on_ready():
            try:
                await tree.sync()
            except Exception:
                logger.exception('Discord AI Bot 同步 slash commands 失败')
            logger.success(f'Discord AI Bot 已启动 | user={client.user}')

        @client.event
        async def on_message(message):
            await self._handle_message(message)

        return client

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

    def _build_status_text(self) -> str:
        page_agent_enabled = self._page_agent_enabled()
        channel_ids = sorted(self._parse_channel_ids(self._config.get('allowed_channel_ids')))
        lines = [
            'Discord AI Bot 状态',
            f'机器人开关: {"开启" if self._config.get("enabled") else "关闭"}',
            f'Page Agent: {"可用" if page_agent_enabled else "不可用"}',
            f'允许频道: {", ".join(str(item) for item in channel_ids) if channel_ids else "未配置"}',
        ]
        return '\n'.join(lines)

    async def _handle_message(self, message):
        if message.author.bot:
            return
        if not self._is_channel_allowed(message.channel.id):
            return

        text = (message.content or '').strip()
        if not text:
            return

        from app.modules.ai_bot.agent import shared_ai_agent

        if text in {'/ping', '!ping'}:
            await message.channel.send('pong')
            return

        if text in {'/status', '!status'}:
            await message.channel.send(self._build_status_text())
            return

        if text in {'/start', '/help', '!help'}:
            await message.channel.send(SHARED_BOT_HELP_TEXT)
            return

        if text in {'/clear', '!clear'}:
            shared_ai_agent.clear_history(message.channel.id)
            await message.channel.send('已清空当前会话上下文。')
            return

        try:
            response = None
            ai_enabled = self._page_agent_enabled()
            route = await asyncio.to_thread(self._text_router.route_text, message.channel.id, text, ai_enabled)
            if route.response is not None:
                response = route.response
            else:
                placeholder = await message.channel.send('处理中...')
                streamer = DiscordMessageStream(self._loop, placeholder, self._response_adapter)
                result = await asyncio.to_thread(
                    shared_ai_agent.chat_with_details,
                    message.channel.id,
                    text,
                    message.author.display_name or str(message.author.id),
                    streamer.update_content,
                    streamer.update_status,
                    route.ai_prompt_hint,
                )
                response = MessageResponse(
                    text=result.text,
                    attachments=result.attachments,
                    buttons=result.buttons,
                    text_format=result.text_format,
                )
                await streamer.finish(response.text, buttons=response.buttons, text_format=response.text_format)
                await self._response_adapter.send_attachments(message.channel, response.attachments)
                return

            await self._send_response(message.channel, response)
        except Exception:
            logger.exception('Discord AI Bot 处理消息失败')
            await message.channel.send('处理消息时发生异常，请稍后重试。')

    async def _send_message_to_channel(self, channel_id: int, response: MessageResponse):
        channel = self._client.get_channel(channel_id) if self._client is not None else None
        if channel is None and self._client is not None:
            try:
                channel = await self._client.fetch_channel(channel_id)
            except Exception:
                logger.exception(f'Discord AI Bot 获取频道失败 | channel_id={channel_id}')
                return
        if channel is None:
            return
        await self._send_response(channel, response)

    async def _send_response(self, channel, response: MessageResponse | Any):
        await self._response_adapter.send_response(channel, response)

    async def _handle_button_action(self, interaction, action: str):
        if not self._is_channel_allowed(interaction.channel_id):
            await interaction.response.send_message('当前频道未被授权使用该机器人。', ephemeral=True)
            return

        from app.modules.ai_bot.agent import shared_ai_agent

        try:
            await interaction.response.defer(thinking=False)
            result = await asyncio.to_thread(shared_ai_agent.handle_button_action, interaction.channel_id, action)
            if shared_ai_agent.should_clear_button_markup(action):
                try:
                    await interaction.message.edit(view=None)
                except Exception:
                    logger.debug(f'Discord 清理按钮失败 | channel_id={interaction.channel_id}')
            await self._send_response(
                interaction.channel,
MessageResponse(text=result.text, attachments=result.attachments, buttons=result.buttons, text_format=result.text_format),
            )
        except Exception:
            logger.exception('Discord AI Bot 处理按钮点击失败')
            if not interaction.response.is_done():
                await interaction.response.send_message('处理失败，请稍后重试。', ephemeral=True)
            else:
                await interaction.followup.send('处理失败，请稍后重试。', ephemeral=True)

    def _is_channel_allowed(self, channel_id: int) -> bool:
        values = self._parse_channel_ids(self._config.get('allowed_channel_ids'))
        if not values:
            return False
        return channel_id in values

    def _parse_channel_ids(self, raw_value: Any) -> set[int]:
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


discord_bot_manager = DiscordAIBotManager()
