"""Manual-link notification regressions without external network or database I/O."""

import re
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import quote

try:
    import p115_sqlite_compat  # noqa: F401
except ModuleNotFoundError:
    from tests import p115_sqlite_compat  # noqa: F401

from app.api.services import article_service as service
from app.enums import PusherEnum
from app.modules.downloadclient import download_watch as watch
from app.modules.notification.manager import PushManager
from app.modules.notification.telegram import TelegramNotifier
from app.modules.notification.wechat import WeChatNotifier

MAGNET = 'magnet:?xt=urn:btih:' + 'a' * 40
NAME = '测试文件 + 100%.zip'


class ManualDownloadEventTests(unittest.TestCase):
    def setUp(self):
        self.download = self.start_patch(service.downloadManager, 'download', return_value=(True, None))
        self.register = self.start_patch(service, 'register_watch', return_value=True)
        self.directory = self.start_patch(service, 'is_save_path_auto_extract', return_value=False)
        self.settings = self.start_patch(watch, '_read_settings', return_value={})
        self.push = self.start_patch(service.pushManager, 'send_event')

    def start_patch(self, target, name, **kwargs):
        patcher = patch.object(target, name, **kwargs)
        result = patcher.start()
        self.addCleanup(patcher.stop)
        return result

    def test_ed2k_and_magnet_names_are_decoded_after_watch_registration(self):
        links = [
            'ed2k://|file|' + quote(NAME) + '|123|' + 'b' * 32 + '|/',
            MAGNET + '&dn=' + quote(NAME),
            MAGNET + '&dn=测试文件+%2B+100%25.zip',
        ]
        order = Mock()
        order.attach_mock(self.register, 'watch')
        order.attach_mock(self.push, 'push')
        for link in links:
            with self.subTest(link=link):
                order.reset_mock()
                result = service.download_link(link, 'clouddrive', '/downloads', False)
                self.assertEqual(result['code'], 0)
                self.assertEqual([call[0] for call in order.mock_calls], ['watch', 'push'])
                event, data = self.push.call_args.args
                self.assertEqual(event, 'manual_download')
                self.assertEqual(data['manual_link_name'], NAME)
                self.assertEqual(data['manual_link'], link)
                self.assertEqual(data['download_client'], 'clouddrive')
                self.assertEqual(data['download_save_path'], '/downloads')
                self.assertEqual(data['auto_extract_enabled'], '否')
                for value in (NAME, 'clouddrive', '/downloads', '自动云解压：否'):
                    self.assertIn(value, data['message'])

    def test_missing_name_uses_first_80_characters_and_preserves_full_link(self):
        for link in (MAGNET, 'https://example.com/' + 'x' * 200, 'ed2k://|file||broken'):
            with self.subTest(link=link):
                service.download_link(link, 'clouddrive', '/dl', False)
                data = self.push.call_args.args[1]
                self.assertEqual(data['manual_link_name'], link[:80])
                self.assertEqual(data['manual_link'], link)
                self.assertEqual(data['manual_link_preview'], link[:160] + ('…' if len(link) > 160 else ''))

    def test_explicit_and_directory_auto_extract_are_reported(self):
        for explicit, directory, expected in ((True, False, '是'), (False, True, '否'), (None, True, '是')):
            with self.subTest(explicit=explicit, directory=directory):
                self.directory.return_value = directory
                result = service.download_link(MAGNET, 'clouddrive', '/dl', explicit)
                self.assertEqual(result['code'], 0)
                self.assertEqual(self.push.call_args.args[1]['auto_extract_enabled'], expected)

    def test_default_extract_settings_match_watch_policy(self):
        cases = [
            ({}, 'clouddrive', '是'),
            ({}, 'qbittorrent', '否'),
            ({'manual_link_auto_extract': False}, 'clouddrive', '否'),
            ({'auto_extract_downloader': []}, 'clouddrive', '否'),
            ({'auto_extract_downloader': ['qbittorrent']}, 'qbittorrent', '是'),
        ]
        for settings, downloader, expected in cases:
            with self.subTest(settings=settings, downloader=downloader):
                self.settings.return_value = settings
                result = service.download_link(MAGNET, downloader, '/dl')
                self.assertIsNone(result['data']['auto_extract'])
                self.assertEqual(self.push.call_args.args[1]['auto_extract_enabled'], expected)

    def test_inferred_rule_reports_actual_client_path_and_extract_status(self):
        rule = SimpleNamespace(website=['ALL'], section=['ALL'], regex=None,
                               save_path='/rule', downloader='clouddrive', auto_extract=True)
        db = Mock()
        db.query.return_value.all.return_value = [rule]
        db.query.return_value.filter.return_value.first.return_value = None
        with patch.object(service, 'session_scope', return_value=nullcontext(db)):
            result = service.download_link(MAGNET, 'auto', 'auto')
        self.assertEqual(result['code'], 0)
        data = self.push.call_args.args[1]
        self.assertEqual((data['download_client'], data['download_save_path'], data['auto_extract_enabled']),
                         ('clouddrive', '/rule', '是'))

    def test_notification_failure_preserves_successful_response(self):
        self.push.side_effect = RuntimeError('notification unavailable')
        with patch.object(service.logger, 'exception') as log:
            result = service.download_link(MAGNET, 'clouddrive', '/dl', False)
        self.assertEqual(result['code'], 0)
        self.assertEqual(result['data'], {'save_path': '/dl', 'downloader': 'clouddrive', 'auto_extract': False})
        self.register.assert_called_once()
        log.assert_called_once()

    def test_payload_failure_preserves_successful_response(self):
        with patch.object(service, '_build_manual_download_event', side_effect=ValueError('bad payload')), \
                patch.object(service.logger, 'exception'):
            self.assertEqual(service.download_link(MAGNET, 'clouddrive', '/dl', False)['code'], 0)
        self.push.assert_not_called()

    def test_failed_or_empty_download_does_not_notify(self):
        self.download.return_value = (False, 'downloader unavailable')
        self.assertNotEqual(service.download_link(MAGNET, 'clouddrive', '/dl')['code'], 0)
        self.assertNotEqual(service.download_link('', 'clouddrive', '/dl')['code'], 0)
        self.push.assert_not_called()
        self.register.assert_not_called()


class AutoExtractPolicyTests(unittest.TestCase):
    def test_registration_uses_the_shared_policy(self):
        db = Mock()
        for explicit, settings, expected in (
            (None, {}, True), (None, {'manual_link_auto_extract': False}, False),
            (None, {'auto_extract_downloader': []}, False),
            (True, {'manual_link_auto_extract': False, 'auto_extract_downloader': []}, True),
            (False, {}, False),
        ):
            with self.subTest(explicit=explicit, settings=settings), \
                    patch.object(watch, 'session_scope', return_value=nullcontext(db)):
                db.reset_mock()
                self.assertEqual(watch.is_auto_extract_enabled('clouddrive', settings=settings, manual=True,
                                                              auto_extract=explicit), expected)
                self.assertEqual(watch.register_watch(MAGNET, '/dl', 'clouddrive', settings=settings, manual=True,
                                                      auto_extract=explicit), expected)
                self.assertEqual(db.add.call_count, int(expected))


class ManualDownloadPushManagerTests(unittest.TestCase):
    def setUp(self):
        self.manager = PushManager()
        self.addCleanup(self.manager._shutdown_executor)
        patcher = patch.object(self.manager, '_submit_dispatch', side_effect=self.manager._dispatch)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.data = service._build_manual_download_event(MAGNET, 'clouddrive', '/dl', False)

    def add_sender(self, name, **config):
        sender = SimpleNamespace(name=name, conf={'enable': True, **config}, send=Mock())
        self.manager.register(sender)
        return sender

    def test_enabled_templates_render_for_both_channels(self):
        template = '{{ manual_link_name }} / {{ download_client }} / {{ download_save_path }} / {{ auto_extract_enabled }}'
        for name in (PusherEnum.TELEGRAM.value, PusherEnum.WECHAT.value):
            sender = self.add_sender(name, manual_download_enable=True, manual_download_template=template,
                                     download_enable=False, template='unrelated article template')
            self.manager.send_event('manual_download', self.data)
            args, kwargs = sender.send.call_args
            self.assertEqual(args, (f'{MAGNET} / clouddrive / /dl / 否', None))
            self.assertEqual(kwargs, {'title': '📥 手动链接下载'} if name == PusherEnum.WECHAT.value else {})

    def test_explicit_disable_blocks_both_channels(self):
        for name in (PusherEnum.TELEGRAM.value, PusherEnum.WECHAT.value):
            sender = self.add_sender(name, manual_download_enable=False, manual_download_template='{{ message }}')
            self.manager.send_event('manual_download', self.data)
            sender.send.assert_not_called()

    def test_legacy_configs_default_enabled_even_when_download_or_extract_is_disabled(self):
        for name in (PusherEnum.TELEGRAM.value, PusherEnum.WECHAT.value):
            sender = self.add_sender(name, download_enable=False, p115_extract_enable=False, template='ARTICLE')
            self.manager.send_event('manual_download', self.data)
            self.assertEqual(sender.send.call_args.args, (self.data['message'], None))

    def test_global_disable_blocks_both_channels(self):
        for name in (PusherEnum.TELEGRAM.value, PusherEnum.WECHAT.value):
            sender = self.add_sender(name, enable=False, manual_download_enable=True)
            self.manager.send_event('manual_download', self.data)
            sender.send.assert_not_called()

    def test_empty_event_template_uses_message_without_article_template(self):
        sender = self.add_sender(PusherEnum.TELEGRAM.value, manual_download_template='', template='ARTICLE')
        self.manager.send_event('manual_download', self.data)
        sender.send.assert_called_once_with(self.data['message'], None)

    def test_other_non_download_events_keep_message_fallback(self):
        sender = self.add_sender(PusherEnum.TELEGRAM.value, template='ARTICLE')
        for event in ('movie_subscribe', 'subscribe_completed', 'cast_subscribe', 'p115_extract'):
            sender.send.reset_mock()
            self.manager.send_event(event, {'message': 'fallback'})
            sender.send.assert_called_once_with('fallback', None)

    def test_bad_template_does_not_block_other_channel(self):
        bad = self.add_sender(PusherEnum.TELEGRAM.value, manual_download_template='{% broken %}')
        good = self.add_sender(PusherEnum.WECHAT.value, manual_download_template='{{ message }}')
        self.manager.send_event('manual_download', self.data)
        bad.send.assert_not_called()
        good.send.assert_called_once_with(self.data['message'], None, title='📥 手动链接下载')

    def test_frontend_default_template_reaches_telegram_and_wechat_transports(self):
        docs = Path(__file__).resolve().parents[2] / 'frontend/src/features/settings/notifications/components/template-docs.tsx'
        template = re.search(r'export const manualDownloadTemplate = `([^`]+)`', docs.read_text(encoding='utf-8')).group(1)
        config = {'enable': True, 'manual_download_enable': True, 'manual_download_template': template}
        telegram = object.__new__(TelegramNotifier)
        telegram.conf = {**config, 'chat_id': 'test-chat'}
        telegram.bot = Mock()
        wechat = WeChatNotifier({**config, 'corp_id': 'test', 'corp_secret': 'test', 'agent_id': 'test'})
        self.manager.register(telegram)
        self.manager.register(wechat)
        with patch.object(wechat, 'get_access_token', return_value='local-test'), \
                patch('app.modules.notification.wechat.requests.post') as post:
            post.return_value.json.return_value = {'errcode': 0}
            self.manager.send_event('manual_download', self.data)
        message = telegram.bot.send_message.call_args.args[1]
        self.assertIn('📥 手动链接下载已提交', message)
        self.assertIn('保存路径 /dl', message)
        self.assertIn('自动云解压 否', message)
        self.assertIn(MAGNET, message)
        self.assertNotIn('{{', message)
        article = post.call_args.kwargs['json']['news']['articles'][0]
        self.assertEqual(article['title'], '📥 手动链接下载')
        self.assertEqual(article['description'], message)


if __name__ == '__main__':
    unittest.main()
