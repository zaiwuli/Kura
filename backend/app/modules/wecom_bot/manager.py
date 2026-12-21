from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session
from starlette.responses import PlainTextResponse, Response

from app.modules.notification.WXBizMsgCrypt3 import WXBizMsgCrypt
from app.utils.log import logger


class WeComConfigError(RuntimeError):
    pass


class WeComCryptoError(RuntimeError):
    pass


class WeComBotManager:
    def build_runtime_config(self, db: Session) -> dict[str, Any]:
        from app.api.services.wecom_bot_service import get_wechat_notification_config, get_wecom_bot_config

        bot_config = dict(get_wecom_bot_config(db))
        wechat_config = dict(get_wechat_notification_config(db))
        runtime_config = {**wechat_config, **bot_config}
        runtime_config['allowed_user_ids'] = list(bot_config.get('allowed_user_ids') or [])
        runtime_config['enabled'] = bool(bot_config.get('enabled'))
        return runtime_config

    def verify_callback_url(self, msg_signature: str, timestamp: str, nonce: str, echostr: str, db: Session) -> str:
        crypt = self._build_crypt(self.build_runtime_config(db))
        ret, reply = crypt.VerifyURL(msg_signature, timestamp, nonce, echostr)
        if ret != 0 or reply is None:
            raise HTTPException(status_code=400, detail=f'WeCom callback verification failed: {ret}')
        return self._decode_xml_bytes(reply)

    def handle_callback_message(
        self,
        msg_signature: str,
        timestamp: str,
        nonce: str,
        xml_data: bytes,
        db: Session,
    ) -> Response:
        runtime_config = self.build_runtime_config(db)
        try:
            payload = self._decrypt_message(runtime_config, msg_signature, timestamp, nonce, xml_data)
        except WeComCryptoError:
            logger.exception('企业微信消息解密失败')
            return PlainTextResponse('')
        except WeComConfigError as exc:
            logger.warning(f'企业微信消息处理失败，配置不可用: {exc}')
            return PlainTextResponse('')

        if not runtime_config.get('enabled'):
            return self._build_encrypted_text_response(runtime_config, payload, '当前企业微信 Bot 未启用。', nonce, timestamp)

        msg_type = (payload.get('MsgType') or '').strip().lower()
        from_user_name = (payload.get('FromUserName') or '').strip()
        if not from_user_name:
            return PlainTextResponse('')
        if not self._is_user_allowed(runtime_config, from_user_name):
            return self._build_encrypted_text_response(runtime_config, payload, '当前用户未被授权使用该机器人。', nonce, timestamp)
        if msg_type != 'text':
            return self._build_encrypted_text_response(runtime_config, payload, '当前仅支持文本消息交互。', nonce, timestamp)

        content = (payload.get('Content') or '').strip()
        if not content:
            return self._build_encrypted_text_response(runtime_config, payload, '请输入要执行的内容。', nonce, timestamp)

        try:
            response_text = self._handle_text(runtime_config, payload, content, db)
        except Exception:
            logger.exception('企业微信消息处理失败')
            response_text = '处理消息时发生异常，请稍后重试。'
        return self._build_encrypted_text_response(runtime_config, payload, response_text, nonce, timestamp)

    def _handle_text(self, runtime_config: dict[str, Any], payload: dict[str, str], text: str, db: Session) -> str:
        from app.modules.ai_bot.agent import shared_ai_agent
        from app.modules.ai_bot.router import SHARED_BOT_HELP_TEXT, SharedBotTextRouter

        conversation_id = self._build_conversation_id(runtime_config, payload)
        normalized = text.strip()
        if normalized in {'/start', '/help'}:
            return SHARED_BOT_HELP_TEXT
        if normalized == '/clear':
            shared_ai_agent.clear_history(conversation_id)
            return '已清空当前会话上下文。'

        ai_enabled = self._page_agent_enabled(db)
        route = SharedBotTextRouter('WeCom').route_text(conversation_id, normalized, ai_enabled)
        if route.response is not None:
            return self._flatten_response_text(route.response)

        response = shared_ai_agent.chat_with_details(
            conversation_id,
            normalized,
            user_label=(payload.get('FromUserName') or '').strip(),
            prompt_hint=route.ai_prompt_hint,
            bot_config={'system_prompt': runtime_config.get('system_prompt') or ''},
        )
        return self._flatten_ai_response_text(response)

    def _build_conversation_id(self, runtime_config: dict[str, Any], payload: dict[str, str]) -> str:
        agent_id = str(runtime_config.get('agent_id') or '').strip() or 'default'
        from_user_name = (payload.get('FromUserName') or '').strip() or 'unknown'
        return f'wecom:{agent_id}:{from_user_name}'

    def _page_agent_enabled(self, db: Session) -> bool:
        from app.api.services.page_agent_service import load_page_agent_config

        config = load_page_agent_config(db)
        return bool(config.get('base_url') and config.get('api_key') and config.get('model'))

    def _build_crypt(self, runtime_config: dict[str, Any]) -> WXBizMsgCrypt:
        token = str(runtime_config.get('token') or '').strip()
        encoding_aes_key = str(runtime_config.get('encoding_aes_key') or '').strip()
        corp_id = str(runtime_config.get('corp_id') or '').strip()
        if not (token and encoding_aes_key and corp_id):
            raise WeComConfigError('missing token, encoding_aes_key or corp_id')
        try:
            return WXBizMsgCrypt(token, encoding_aes_key, corp_id)
        except Exception as exc:
            raise WeComConfigError(str(exc) or 'invalid wecom crypto config') from exc

    def _decrypt_message(
        self,
        runtime_config: dict[str, Any],
        msg_signature: str,
        timestamp: str,
        nonce: str,
        xml_data: bytes,
    ) -> dict[str, str]:
        crypt = self._build_crypt(runtime_config)
        ret, xml_content = crypt.DecryptMsg(xml_data, msg_signature, timestamp, nonce)
        if ret != 0 or xml_content is None:
            raise WeComCryptoError(f'decrypt failed: {ret}')
        return self._parse_xml(self._decode_xml_bytes(xml_content))

    def _parse_xml(self, xml_text: str) -> dict[str, str]:
        try:
            root = ET.fromstring(xml_text)
        except Exception as exc:
            raise WeComCryptoError('invalid xml payload') from exc
        data: dict[str, str] = {}
        for child in root:
            data[child.tag] = (child.text or '').strip()
        return data

    def _build_text_reply_xml(self, payload: dict[str, str], text: str) -> str:
        to_user_name = self._xml_escape(payload.get('FromUserName') or '')
        from_user_name = self._xml_escape(payload.get('ToUserName') or '')
        content = self._xml_escape(text)
        create_time = int(time.time())
        return (
            '<xml>'
            f'<ToUserName><![CDATA[{to_user_name}]]></ToUserName>'
            f'<FromUserName><![CDATA[{from_user_name}]]></FromUserName>'
            f'<CreateTime>{create_time}</CreateTime>'
            '<MsgType><![CDATA[text]]></MsgType>'
            f'<Content><![CDATA[{content}]]></Content>'
            '</xml>'
        )

    def _build_encrypted_text_response(
        self,
        runtime_config: dict[str, Any],
        payload: dict[str, str],
        text: str,
        nonce: str,
        timestamp: str,
    ) -> Response:
        reply_xml = self._build_text_reply_xml(payload, text)
        crypt = self._build_crypt(runtime_config)
        ret, encrypted = crypt.EncryptMsg(reply_xml, nonce, timestamp)
        if ret != 0 or encrypted is None:
            raise HTTPException(status_code=500, detail=f'WeCom reply encryption failed: {ret}')
        return Response(content=encrypted, media_type='application/xml; charset=utf-8')

    def _flatten_ai_response_text(self, response: Any) -> str:
        return self._flatten_response_text(response)

    def _flatten_response_text(self, response: Any) -> str:
        lines = [str(getattr(response, 'text', '') or '').strip()]
        attachments = list(getattr(response, 'attachments', []) or [])
        for attachment in attachments[:3]:
            image_url = str(getattr(attachment, 'image_url', '') or '').strip()
            caption = str(getattr(attachment, 'caption', '') or '').strip()
            if caption and image_url:
                lines.append(f'{caption}\n{image_url}')
            elif image_url:
                lines.append(image_url)
            elif caption:
                lines.append(caption)
        return '\n\n'.join(line for line in lines if line)

    def _is_user_allowed(self, runtime_config: dict[str, Any], user_id: str) -> bool:
        allowed_user_ids = list(runtime_config.get('allowed_user_ids') or [])
        if not allowed_user_ids:
            return True
        return user_id in allowed_user_ids

    def _decode_xml_bytes(self, value: Any) -> str:
        if isinstance(value, bytes):
            return value.decode('utf-8')
        return str(value or '')

    def _xml_escape(self, value: str) -> str:
        return str(value or '').replace(']]>', ']]]]><![CDATA[>')


wecom_bot_manager = WeComBotManager()


def verify_callback_url(msg_signature: str, timestamp: str, nonce: str, echostr: str, db: Session) -> str:
    return wecom_bot_manager.verify_callback_url(msg_signature, timestamp, nonce, echostr, db)



def handle_callback_message(msg_signature: str, timestamp: str, nonce: str, xml_data: bytes, db: Session) -> Response:
    return wecom_bot_manager.handle_callback_message(msg_signature, timestamp, nonce, xml_data, db)
