import atexit
from concurrent.futures import ThreadPoolExecutor
from typing import List

from jinja2.sandbox import SandboxedEnvironment

from .base import BaseSender
from .telegram import TelegramNotifier
from .wechat import WeChatNotifier
from ...enums import PusherEnum
from ...utils.log import logger


class PushManager:
    def __init__(self):
        self.senders: List[BaseSender] = []
        self.executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix='push-notify')
        atexit.register(self._shutdown_executor)

    def register(self, sender: BaseSender):
        self.senders.append(sender)

    def _build_message(self, sender: BaseSender, data: dict | str, template_key: str = 'template',
                       event_name: str | None = None):
        if isinstance(data, dict):
            template_text = sender.conf.get(template_key) or (sender.conf.get('template') if template_key == 'template' or event_name == 'download' else '') or ''
            if template_text:
                try:
                    message = SandboxedEnvironment().from_string(template_text).render(**data)
                except Exception:
                    preview_lines = [str(line) for line in str(template_text).splitlines()[:12]]
                    logger.exception(
                        '通知模板渲染失败 | '
                        f'sender={sender.name}, event={event_name or "unknown"}, template_key={template_key}, '
                        f'template_preview={preview_lines}'
                    )
                    raise
                return message, data.get('image')
            return str(data.get('message') or ''), data.get('image')
        return str(data), None

    def _dispatch(self, sender: BaseSender, message: str, image_url: str | None, **kwargs):
        try:
            sender.send(message, image_url, **kwargs)
        except Exception:
            logger.exception(
                f"推送失败: sender={sender.name}, has_image={bool(image_url)}"
            )

    def _submit_dispatch(self, sender: BaseSender, message: str, image_url: str | None, **kwargs):
        try:
            self.executor.submit(self._dispatch, sender, message, image_url, **kwargs)
        except RuntimeError:
            self._dispatch(sender, message, image_url, **kwargs)

    def send(self, message: str, image_url: str = None, title: str | None = None, **kwargs):
        for sender in self.senders:
            if not sender.conf.get('enable'):
                continue
            self._submit_dispatch(sender, str(message), image_url, title=title, **kwargs)

    def send_event(self, event_name: str, data: dict):
        enable_key = f'{event_name}_enable'
        template_key = f'{event_name}_template'
        for sender in self.senders:
            if not sender.conf.get('enable'):
                continue
            # Missing event switches remain enabled for existing configurations.
            if enable_key in sender.conf and not sender.conf.get(enable_key):
                continue
            try:
                message, sender_image_url = self._build_message(sender, data, template_key, event_name=event_name)
            except Exception:
                logger.warning(f"跳过模板渲染失败的通知渠道 | sender={sender.name}, event={event_name}")
                continue
            if sender.name == PusherEnum.WECHAT.value:
                if event_name in ['download', 'manual_download', 'movie_subscribe', 'subscribe_completed', 'cast_subscribe', 'p115_extract']:
                    title_map = {
                        'download': '📥 新下载任务',
                        'manual_download': '📥 手动链接下载',
                        'movie_subscribe': '🔔 影片订阅成功',
                        'subscribe_completed': '✅ 订阅任务完成',
                        'cast_subscribe': '🎭 演员订阅成功',
                        'p115_extract': data.get('extract_title') or '📦 115 云解压通知'
                    }

                    title = title_map.get(event_name, '📢 新消息')
                    self._submit_dispatch(sender, message, sender_image_url, title=title)
                else:
                    logger.warning(f"微信推送渠道缺少事件推送：{event_name}")
            else:
                self._submit_dispatch(sender, message, sender_image_url)

    def reload(self, name, config: dict):
        for sender in list(self.senders):
            if sender.name == name:
                self.senders.remove(sender)
        if name == PusherEnum.WECHAT.value:
            self.register(WeChatNotifier(config))
        if name == PusherEnum.TELEGRAM.value:
            self.register(TelegramNotifier(config))

    def _shutdown_executor(self):
        self.executor.shutdown(wait=True)


pushManager = PushManager()
