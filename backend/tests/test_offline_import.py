"""Offline import contracts and Shortcuts compatibility without network I/O."""

import base64
import hashlib
import json
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import quote

try:
    import p115_sqlite_compat  # noqa: F401
except ModuleNotFoundError:
    from tests import p115_sqlite_compat  # noqa: F401

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api import ROUTER_SPECS
from app.api.services import article_service, offline_service as service
from app.api.v1 import offline, task
from app.core.database import Base, get_db
from app.core.security import create_access_token
from app.models.token import Token
from app.models.user import User
from app.schemas.response import error, success
from app.utils.link_parser import extract_links, normalize_link, torrent_to_magnet

HEX = '0123456789abcdef0123456789abcdef01234567'
MAGNET = 'magnet:?xt=urn:btih:' + HEX
BASE32 = base64.b32encode(bytes.fromhex(HEX)).decode()
ED2K = 'ed2k://|file|测试 100%完成.txt|123|' + 'ab' * 16 + '|/'
# The intentionally unsorted info dictionary verifies hashing the original bytes.
INFO = b'd4:name4:test6:lengthi1ee'
TORRENT = b'd4:info' + INFO + b'8:announce8:https://e'


class ParserTests(unittest.TestCase):
    def test_mixed_protocols_order_deduplication_and_credentials(self):
        text = '\n'.join([
            '聊天记录 ' + MAGNET.upper(), 'magnet:?xt=urn:btih:' + BASE32,
            ED2K, ED2K.replace('100%', '100%25'),
            'HTTPS://Example.COM:443/%7efile#preview', 'https://example.com/~file',
            'ftp://EXAMPLE.COM:21/file', 'https://user:pass@example.com/private',
        ])
        result = extract_links(text)
        self.assertEqual(result['duplicated'], 3)
        self.assertEqual([i['protocol'] for i in result['items']], ['magnet', 'ed2k', 'https', 'ftp', 'https'])
        self.assertEqual(result['items'][0]['key'], 'btih:' + HEX)
        self.assertIn('100%25', result['items'][1]['link'])
        self.assertIn('error', result['items'][-1])
        self.assertNotIn('user:pass', result['items'][-1]['link'])

    def test_url_normalization_preserves_reserved_path_case_and_query(self):
        self.assertEqual(normalize_link('HTTPS://Example.com:443')['key'], 'https://example.com/')
        self.assertEqual(normalize_link('https://example.com/%7eA%2fb?q=%7e')['key'],
                         'https://example.com/~A%2Fb?q=~')
        self.assertNotEqual(normalize_link('https://e/A')['key'], normalize_link('https://e/a')['key'])

    def test_credentials_are_rejected_for_all_network_protocols(self):
        for protocol in ('http', 'https', 'ftp'):
            with self.subTest(protocol=protocol), self.assertRaises(ValueError):
                normalize_link(protocol + '://user:pass@example.com/f')

    def test_malformed_magnets_are_rejected(self):
        for text in ('magnet:?dn=x', 'magnet:?xt=urn:btih:bad', MAGNET + '&xt=urn:btih:' + 'f' * 40):
            self.assertIn('error', extract_links(text)['items'][0])

    def test_ed2k_validates_size_hash_and_filename(self):
        for text in (ED2K.replace('|123|', '|0|'), ED2K.replace('|123|', '|-1|'),
                     ED2K.replace('ab' * 16, 'x' * 32), ED2K.replace('测试 100%完成.txt', '')):
            with self.subTest(text=text), self.assertRaises(ValueError):
                normalize_link(text)

    def test_1000_unique_limit_and_duplicate_count(self):
        text = '\n'.join(f'https://example.com/{i}' for i in range(1000))
        self.assertEqual(len(extract_links(text)['items']), 1000)
        with self.assertRaisesRegex(ValueError, '1000'):
            extract_links(text + '\nhttps://example.com/overflow')
        self.assertEqual(extract_links('\n'.join([MAGNET] * 1001))['duplicated'], 1000)

    def test_url_encoded_shortcuts_with_isolated_percent(self):
        for link in (MAGNET, ED2K):
            result = extract_links(quote(link, safe='') + ' %')
            self.assertEqual(result['items'][0]['key'], normalize_link(link)['key'])

    def test_base64_standard_urlsafe_unpadded_bom_and_nested_url_encoding(self):
        for text in (MAGNET, ED2K, quote(ED2K, safe='') + ' %', quote(MAGNET, safe='')):
            raw = ('\ufeff' + text).encode()
            for encoder in (base64.b64encode, base64.urlsafe_b64encode):
                for strip in (False, True):
                    encoded = encoder(raw).decode()
                    if strip:
                        encoded = encoded.rstrip('=')
                    self.assertEqual(len(extract_links(encoded)['items']), 1)

    def test_direct_links_take_precedence_over_url_decode(self):
        result = extract_links(MAGNET + '\n' + quote(ED2K, safe=''))
        self.assertEqual(len(result['items']), 1)

    def test_base64_invalid_input_is_harmless(self):
        for text in ('%', 'not base64!', '////', '\ufeff无链接'):
            self.assertEqual(extract_links(text)['items'], [])

    def test_torrent_hashes_original_info_bytes(self):
        self.assertEqual(torrent_to_magnet(TORRENT), 'magnet:?xt=urn:btih:' + hashlib.sha1(INFO).hexdigest())

    def test_torrent_rejects_truncated_duplicate_missing_info_and_deep_input(self):
        for data in (b'', b'de', TORRENT[:-1], TORRENT + b'junk', b'd4:infoi1ee',
                     b'd4:infode4:infodee', b'd4:infod1:ai1e1:ai2eee',
                     b'd4:info' + b'l' * 70 + b'e' * 71):
            with self.subTest(data=data[:30]), self.assertRaises(ValueError):
                torrent_to_magnet(data)


class OfflineApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:', connect_args={'check_same_thread': False},
                                    poolclass=StaticPool)
        Base.metadata.create_all(self.engine, tables=[User.__table__, Token.__table__])
        self.Session = sessionmaker(bind=self.engine)
        with self.Session.begin() as db:
            db.add(User(id=1, username='offline-admin', hashed_password='unused'))
            db.add(Token(id=1, token_key='shortcuts', token_value='offline-test-key'))
        self.app = FastAPI()
        self.app.include_router(offline.router, prefix='/api/v1/offline')
        self.app.include_router(task.router, prefix='/api/v1/tasks')

        def database():
            with self.Session() as db:
                yield db

        self.app.dependency_overrides[get_db] = database
        self.client = TestClient(self.app)
        self.download_patch = patch.object(article_service, 'download_link', return_value=success())
        self.download = self.download_patch.start()
        self.addCleanup(self.download_patch.stop)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.client.close)
        with service._cache_lock:
            service._cache.clear()

    def post(self, payload=None, *, headers=None, path='/api/v1/offline/import', **kwargs):
        auth = {'Authorization': 'Bearer offline-test-key'} if headers is None else headers
        if payload is not None:
            kwargs['json'] = payload
        return self.client.post(path, headers=auth, **kwargs)

    def test_bearer_api_token_and_x_api_key(self):
        for header in ({'Authorization': 'Bearer offline-test-key'}, {'X-API-Key': 'offline-test-key'}):
            self.assertEqual(self.post({'text': MAGNET}, headers=header).status_code, 200)
        self.assertEqual(self.download.call_count, 2)

    def test_existing_login_jwt_is_supported(self):
        token = create_access_token({'sub': 'offline-admin'})
        self.assertEqual(self.post({'url': MAGNET}, headers={'Authorization': f'Bearer {token}'}).status_code, 200)

    def test_invalid_and_missing_credentials_return_401(self):
        for headers in ({}, {'Authorization': 'Bearer invalid'}, {'X-API-Key': 'invalid'}):
            self.assertEqual(self.post({'text': MAGNET}, headers=headers).status_code, 401)
        self.download.assert_not_called()

    def test_json_text_url_link_magnet_and_arrays(self):
        for field in ('text', 'url', 'link', 'magnet', 'urls', 'links'):
            value = [MAGNET, 'https://example.com/file'] if field in ('urls', 'links') else MAGNET
            response = self.post({field: value})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['data']['submitted'], 2 if isinstance(value, list) else 1)

    def test_response_summary_options_and_individual_errors(self):
        self.download.side_effect = [success(), error('下载器不可用')]
        response = self.post({'text': MAGNET + '\n' + MAGNET + '\n' + ED2K + '\nftp://user:pass@e/f',
                              'save_path': '/downloads', 'downloader': 'clouddrive', 'auto_extract': False})
        body = response.json()
        data = body['data']
        self.assertEqual((data['total'], data['submitted'], data['duplicated'], data['failed']), (4, 1, 1, 2))
        self.assertEqual(data['auto_extract'], False)
        self.assertIn('共解析 4 条', body['message'])
        self.assertEqual(data['items'][1]['error'], '下载器不可用')
        self.download.assert_any_call(MAGNET, 'clouddrive', '/downloads', False)

    def test_downloader_exceptions_do_not_abort_remaining_links(self):
        self.download.side_effect = [RuntimeError('private downloader details'), success()]
        response = self.post({'urls': [MAGNET, 'https://example.com/f']})
        self.assertEqual(response.json()['data']['submitted'], 1)
        self.assertEqual(response.json()['data']['failed'], 1)
        self.assertNotIn('private downloader details', response.text)

    def test_multipart_fields_and_utf8_text_file(self):
        response = self.post(data={'url': MAGNET, 'links': json.dumps([MAGNET, 'ftp://example.com/f']),
                                   'save_path': '/dl', 'downloader': 'clouddrive', 'auto_extract': 'false'},
                             files={'file': ('clipboard.txt', ('\ufeff' + ED2K).encode(), 'text/plain')})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()['data']
        self.assertEqual((data['submitted'], data['duplicated']), (3, 1))
        self.assertFalse(data['auto_extract'])

    def test_multipart_all_link_field_names(self):
        for name in ('text', 'url', 'link', 'magnet', 'urls', 'links'):
            response = self.post(files={name: (None, MAGNET)})
            self.assertEqual(response.status_code, 200, response.text)

    def test_torrent_upload_and_cross_source_deduplication(self):
        link = torrent_to_magnet(TORRENT)
        response = self.post(data={'text': link}, files={'file': ('sample.torrent', TORRENT, 'application/x-bittorrent')})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['data']['duplicated'], 1)
        self.download.assert_called_once_with(link, 'auto', 'auto', None)

    def test_base64_file_and_separate_form_link_both_work(self):
        encoded = base64.urlsafe_b64encode(('\ufeff' + quote(ED2K, safe='')).encode()).rstrip(b'=')
        response = self.post(data={'text': MAGNET}, files={'file': ('shortcuts.txt', encoded)})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['data']['submitted'], 2)

    def test_encoded_json_text_shortcuts(self):
        for text in (quote(ED2K, safe='') + ' %', base64.b64encode(('\ufeff' + MAGNET).encode()).decode()):
            response = self.post({'text': text})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()['data']['submitted'], 1)

    def test_alias_uses_same_idempotent_handler_and_router_is_registered(self):
        headers = {'X-API-Key': 'offline-test-key', 'Idempotency-Key': 'alias-retry'}
        first = self.post({'text': MAGNET}, headers=headers)
        second = self.post({'url': MAGNET}, headers=headers, path='/api/v1/tasks/magnet')
        self.assertEqual(first.json(), second.json())
        self.download.assert_called_once()
        self.assertIn(('app.api.v1.offline', '/api/v1/offline', ['offline']), ROUTER_SPECS)

    def test_idempotency_same_normalized_content_cached(self):
        headers = {'X-API-Key': 'offline-test-key', 'Idempotency-Key': 'one'}
        first = self.post({'text': 'HTTPS://Example.COM:443/%7efile'}, headers=headers)
        second = self.post({'url': 'https://example.com/~file', 'save_path': 'auto'}, headers=headers)
        self.assertEqual(first.json(), second.json())
        self.download.assert_called_once()

    def test_idempotency_conflict_is_409(self):
        headers = {'X-API-Key': 'offline-test-key', 'Idempotency-Key': 'conflict'}
        self.post({'text': MAGNET}, headers=headers)
        self.assertEqual(self.post({'text': ED2K}, headers=headers).status_code, 409)
        self.assertEqual(self.post({'text': MAGNET, 'auto_extract': False}, headers=headers).status_code, 409)
        self.download.assert_called_once()

    def test_idempotency_ascii_and_utf8_length_boundary(self):
        for key, status in (('x' * 256, 200), ('x' * 257, 400), ('汉' * 85, 200), ('汉' * 86, 400)):
            # Raw UTF-8 headers emulate non-ASCII keys from an external client.
            response = self.post({'text': MAGNET}, headers=[(b'X-API-Key', b'offline-test-key'),
                                                           (b'Idempotency-Key', key.encode())])
            self.assertEqual(response.status_code, status, response.text)

    def test_upload_total_larger_than_4mb_is_rejected(self):
        response = self.post(files={'file': ('large.txt', b'x' * (service.MAX_UPLOAD_BYTES + 1))})
        self.assertEqual(response.status_code, 413, response.text)
        part = b'x' * (service.MAX_UPLOAD_BYTES // 2 + 1)
        response = self.post(files=[('file', ('a.txt', part)), ('file', ('b.txt', part))])
        self.assertEqual(response.status_code, 413)
        self.download.assert_not_called()

    def test_chunked_body_is_bounded_without_content_length(self):
        response = self.post(content=iter([b'x' * service.MAX_UPLOAD_BYTES, b'x' * 65537]),
                             headers={'X-API-Key': 'offline-test-key', 'Content-Type': 'application/json'})
        self.assertEqual(response.status_code, 413)
        self.download.assert_not_called()

    def test_invalid_file_types_torrents_and_utf8_are_400(self):
        for name, content in (('file.exe', b'x'), ('bad.torrent', b'de'), ('bad.txt', b'\xff')):
            response = self.post(files={'file': (name, content)})
            self.assertEqual(response.status_code, 400, response.text)

    def test_bad_body_options_and_empty_input_are_rejected(self):
        for payload in ({}, {'text': '无链接'}, {'urls': [3]}, {'save_path': 3, 'text': MAGNET},
                        {'auto_extract': 'yes', 'text': MAGNET}, {'auto_extract': 1, 'text': MAGNET}, []):
            self.assertEqual(self.post(payload).status_code, 400)
        self.assertEqual(self.post(content=b'{', headers={'X-API-Key': 'offline-test-key',
                                                        'Content-Type': 'application/json'}).status_code, 400)
        self.assertEqual(self.post(content=b'x').status_code, 415)
        self.download.assert_not_called()

    def test_limit_across_fields_rejected_before_downloading(self):
        response = self.post({'urls': [f'https://example.com/{i}' for i in range(1001)]})
        self.assertEqual(response.status_code, 400)
        self.download.assert_not_called()


class IdempotencyConcurrencyTests(unittest.TestCase):
    def setUp(self):
        with service._cache_lock:
            service._cache.clear()
        self.payload = service._normalize_payload({'text': MAGNET}, [])

    def test_concurrent_retry_waits_and_submits_once(self):
        started, release = threading.Event(), threading.Event()

        def download(*args):
            started.set()
            self.assertTrue(release.wait(5))
            return success()

        with patch.object(article_service, 'download_link', side_effect=download) as submit:
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(service._submit_idempotent, self.payload, 'concurrent', 'user')
                self.assertTrue(started.wait(5))
                second = pool.submit(service._submit_idempotent, self.payload, 'concurrent', 'user')
                release.set()
                self.assertEqual(first.result(5), second.result(5))
            submit.assert_called_once()

    def test_ttl_expiry_capacity_and_result_copy(self):
        with patch.object(article_service, 'download_link', return_value=success()) as submit:
            with patch.object(service, 'IDEMPOTENCY_CAPACITY', 2):
                first = service._submit_idempotent(self.payload, 'first', 'user')
                first['data']['items'].clear()
                self.assertEqual(len(service._submit_idempotent(self.payload, 'first', 'user')['data']['items']), 1)
                service._submit_idempotent(self.payload, 'second', 'user')
                service._submit_idempotent(self.payload, 'third', 'user')
                self.assertEqual(len(service._cache), 2)
                self.assertNotIn(('user', 'first'), service._cache)
                service._cache[('user', 'third')]['expires'] = 0
                service._submit_idempotent(self.payload, 'third', 'user')
            self.assertEqual(submit.call_count, 4)

    def test_user_scope_keeps_different_users_separate(self):
        with patch.object(article_service, 'download_link', return_value=success()) as submit:
            service._submit_idempotent(self.payload, 'key', 'alice')
            service._submit_idempotent(self.payload, 'key', 'bob')
            self.assertEqual(submit.call_count, 2)

    def test_capacity_rejects_when_every_entry_is_in_flight(self):
        from concurrent.futures import Future
        with service._cache_lock:
            service._cache[('user', 'pending')] = {
                'future': Future(), 'expires': float('inf'), 'fingerprint': 'pending',
            }
        with patch.object(service, 'IDEMPOTENCY_CAPACITY', 1):
            with self.assertRaises(HTTPException) as raised:
                service._submit_idempotent(self.payload, 'next', 'user')
            self.assertEqual(raised.exception.status_code, 503)


class DownloadReuseTests(unittest.TestCase):
    def test_explicit_override_directory_rule_and_default_watch_are_reused(self):
        rule = SimpleNamespace(website=['ALL'], section=['ALL'], regex=None,
                               save_path='/rule', downloader='clouddrive', auto_extract=True)
        db = Mock()
        db.query.return_value.all.return_value = [rule]
        db.query.return_value.filter.return_value.first.return_value = None
        for requested, directory, expected in ((None, False, True), (False, True, False), (True, False, True)):
            with self.subTest(requested=requested), patch.object(article_service, 'session_scope', return_value=nullcontext(db)), \
                    patch.object(article_service.downloadManager, 'download', return_value=(True, None)) as download, \
                    patch.object(article_service, 'is_save_path_auto_extract', return_value=directory), \
                    patch.object(article_service, 'register_watch') as watch:
                result = article_service.download_link(MAGNET, 'auto', 'auto', requested)
                self.assertEqual(result['code'], 0, result)
                download.assert_called_once_with('Downloader.clouddrive', MAGNET, '/rule')
                self.assertEqual(watch.call_args.kwargs['auto_extract'], expected)
                self.assertEqual(result['data']['save_path'], '/rule')

    def test_explicit_directory_auto_extract_and_unspecified_fallback(self):
        for directory, expected in ((True, True), (False, None)):
            with patch.object(article_service.downloadManager, 'download', return_value=(True, None)), \
                    patch.object(article_service, 'is_save_path_auto_extract', return_value=directory), \
                    patch.object(article_service, 'register_watch') as watch:
                article_service.download_link(MAGNET, 'clouddrive', '/dl')
                self.assertEqual(watch.call_args.kwargs['auto_extract'], expected)


if __name__ == '__main__':
    unittest.main()
