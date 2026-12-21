import asyncio
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class ButtonPayload:
    text: str
    callback_data: str = ''
    url: str = ''


def normalize_message_text(text: str, fallback: str = '处理中...') -> str:
    normalized = (text or '').strip()
    return normalized or fallback


def split_message_chunks(text: str, chunk_size: int, fallback: str = '空响应') -> list[str]:
    content = normalize_message_text(text, fallback=fallback)
    return [content[index:index + chunk_size] for index in range(0, len(content), chunk_size)] or [content]


def iter_button_payloads(buttons: Iterable[Any] | None) -> list[ButtonPayload]:
    payloads: list[ButtonPayload] = []
    for item in buttons or []:
        text = str(getattr(item, 'text', '') or (item.get('text') if isinstance(item, dict) else '')).strip()
        callback_data = str(
            getattr(item, 'callback_data', '') or (item.get('callback_data') if isinstance(item, dict) else '')
        ).strip()
        url = str(getattr(item, 'url', '') or (item.get('url') if isinstance(item, dict) else '')).strip()
        if not text:
            continue
        payloads.append(ButtonPayload(text=text, callback_data=callback_data, url=url))
    return payloads


class BaseSyncResponseAdapter(ABC):
    chunk_size = 3500

    def send_response(self, target: Any, response: Any):
        self.send_long_message(
            target,
            getattr(response, 'text', ''),
            buttons=getattr(response, 'buttons', None),
            text_format=getattr(response, 'text_format', 'plain'),
        )
        self.send_attachments(target, getattr(response, 'attachments', None))

    def send_long_message(self, target: Any, text: str, buttons: list[Any] | None = None, text_format: str = 'plain'):
        chunks = split_message_chunks(text, self.chunk_size)
        effective_text_format = text_format if len(chunks) == 1 else 'plain'
        reply_markup = self.build_markup(buttons)
        for index, chunk in enumerate(chunks):
            message_reply_markup = reply_markup if index == len(chunks) - 1 else None
            self.send_chunk(target, chunk, reply_markup=message_reply_markup, text_format=effective_text_format)

    def build_markup(self, buttons: list[Any] | None):
        return None

    @abstractmethod
    def send_chunk(self, target: Any, text: str, reply_markup: Any = None, text_format: str = 'plain'):
        raise NotImplementedError

    @abstractmethod
    def send_attachments(self, target: Any, attachments: list[Any] | None):
        raise NotImplementedError


class BaseAsyncResponseAdapter(ABC):
    chunk_size = 1900

    async def send_response(self, target: Any, response: Any):
        await self.send_long_message(
            target,
            getattr(response, 'text', ''),
            buttons=getattr(response, 'buttons', None),
            text_format=getattr(response, 'text_format', 'plain'),
        )
        await self.send_attachments(target, getattr(response, 'attachments', None))

    async def send_long_message(self, target: Any, text: str, buttons: list[Any] | None = None, text_format: str = 'plain'):
        chunks = split_message_chunks(text, self.chunk_size)
        effective_text_format = text_format if len(chunks) == 1 else 'plain'
        for index, chunk in enumerate(chunks):
            markup = self.build_markup(buttons) if index == len(chunks) - 1 else None
            await self.send_chunk(target, chunk, reply_markup=markup, text_format=effective_text_format)

    def build_markup(self, buttons: list[Any] | None):
        return None

    @abstractmethod
    async def send_chunk(self, target: Any, text: str, reply_markup: Any = None, text_format: str = 'plain'):
        raise NotImplementedError

    @abstractmethod
    async def send_attachments(self, target: Any, attachments: list[Any] | None):
        raise NotImplementedError


class BaseSyncMessageStream(ABC):
    chunk_size = 3500
    min_update_interval = 0.8
    min_delta_chars = 80

    def __init__(self):
        self._last_text = ''
        self._last_update_at = 0.0
        self._message_created = False

    def update(self, text: str, force: bool = False):
        display_text = normalize_message_text(text)[:self.chunk_size]
        if not force and display_text == self._last_text:
            return

        now = time.time()
        if (
            not force
            and self._message_created
            and now - self._last_update_at < self.min_update_interval
            and abs(len(display_text) - len(self._last_text)) < self.min_delta_chars
        ):
            return

        self._send_or_edit(display_text)

    def finish(self, text: str, buttons: list[Any] | None = None, text_format: str = 'plain'):
        chunks = split_message_chunks(text, self.chunk_size)
        effective_text_format = text_format if len(chunks) == 1 else 'plain'
        reply_markup = self._build_markup(buttons)
        if len(chunks) == 1:
            self._send_or_edit(chunks[0], reply_markup=reply_markup, text_format=effective_text_format)
            return
        self._send_or_edit(chunks[0])
        for chunk in chunks[1:-1]:
            self._send_followup(chunk)
        self._send_followup(chunks[-1], reply_markup=reply_markup, text_format=effective_text_format)

    def _mark_sent(self, text: str):
        self._message_created = True
        self._last_text = text
        self._last_update_at = time.time()

    @abstractmethod
    def _send_or_edit(self, text: str, reply_markup: Any = None, text_format: str = 'plain'):
        raise NotImplementedError

    @abstractmethod
    def _send_followup(self, text: str, reply_markup: Any = None, text_format: str = 'plain'):
        raise NotImplementedError

    def _build_markup(self, buttons: list[Any] | None):
        return None


class BaseAsyncMessageStream(ABC):
    chunk_size = 1900
    min_update_interval = 2.0
    min_delta_chars = 200

    def __init__(self):
        self._last_text = ''
        self._last_update_at = 0.0
        self._edit_in_flight = False
        self._pending_text: str | None = None

    def update(self, text: str, force: bool = False):
        display_text = normalize_message_text(text)[:self.chunk_size]
        if not force and display_text == self._last_text:
            return

        now = time.time()
        if (
            not force
            and now - self._last_update_at < self.min_update_interval
            and abs(len(display_text) - len(self._last_text)) < self.min_delta_chars
        ):
            return

        self._pending_text = display_text
        if self._edit_in_flight or self._in_cooldown(now):
            return
        self._dispatch_pending_edit()

    async def finish(self, text: str, buttons: list[Any] | None = None, text_format: str = 'plain'):
        self._pending_text = None
        chunks = split_message_chunks(text, self.chunk_size)
        effective_text_format = text_format if len(chunks) == 1 else 'plain'
        if len(chunks) == 1:
            updated = await self._edit_message(chunks[0], buttons=buttons, text_format=effective_text_format)
            if not updated:
                await self._send_followup(chunks[0], buttons=buttons, text_format=effective_text_format)
            return

        updated = await self._edit_message(chunks[0])
        if not updated:
            await self._send_followup(chunks[0])
        for chunk in chunks[1:-1]:
            await self._send_followup(chunk)
        await self._send_followup(chunks[-1], buttons=buttons, text_format=effective_text_format)

    def _dispatch_pending_edit(self):
        if self._pending_text is None or self._edit_in_flight:
            return
        text = self._pending_text
        self._pending_text = None
        self._edit_in_flight = True
        future = self._schedule_edit(text)

        def _done(_future):
            self._edit_in_flight = False

        future.add_done_callback(_done)

    def _mark_edited(self, text: str):
        self._last_text = text
        self._last_update_at = time.time()

    def _schedule_edit(self, text: str):
        return asyncio.run_coroutine_threadsafe(self._edit_message(text), self._stream_loop())

    def _in_cooldown(self, now: float) -> bool:
        return False

    @abstractmethod
    def _stream_loop(self):
        raise NotImplementedError

    @abstractmethod
    async def _edit_message(self, text: str, buttons: list[Any] | None = None, text_format: str = 'plain') -> bool:
        raise NotImplementedError

    @abstractmethod
    async def _send_followup(self, text: str, buttons: list[Any] | None = None, text_format: str = 'plain'):
        raise NotImplementedError
