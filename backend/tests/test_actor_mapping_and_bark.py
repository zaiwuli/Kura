import hashlib
import unittest
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

from app.api import PUSHER_SPECS
from app.enums import PusherEnum
from app.modules.notification.bark import BarkNotifier, parse_bark_server_and_key
from app.scheduler.actor_mapping_scheduler import (
    _merge_former_names,
    parse_actor_mapping_xml,
    sync_actor_mapping,
)


SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<actors>
  <a zh="三上悠亚" tw="三上悠亞" jp="三上悠亜" keyword="鬼頭桃菜,三上悠亚" />
  <a zh="新有菜" tw="新有菜" jp="新ありな" keyword="橋本ありな" />
</actors>
""".encode("utf-8")


class ActorMappingSchedulerTests(unittest.TestCase):
    def test_parse_actor_mapping_xml_and_merge_aliases(self):
        records = parse_actor_mapping_xml(SAMPLE_XML)
        self.assertEqual(len(records), 2)
        first = records[0]
        self.assertEqual(first["name"], "三上悠亜")
        self.assertEqual(first["cn_name"], "三上悠亚")
        self.assertIn("三上悠亞", first["aliases"])
        self.assertIn("鬼頭桃菜", first["aliases"])
        self.assertNotIn("三上悠亜", first["aliases"])

        merged = _merge_former_names(["旧名A", "鬼頭桃菜"], first["aliases"], first["name"])
        self.assertEqual(merged[0], "旧名A")
        self.assertEqual(merged.count("鬼頭桃菜"), 1)
        self.assertNotIn("三上悠亜", merged)

    def test_sync_actor_mapping_skips_when_sha256_matches(self):
        sha256 = hashlib.sha256(SAMPLE_XML).hexdigest()
        with (
            patch(
                "app.scheduler.actor_mapping_scheduler._fetch_actor_mapping_xml",
                return_value=(SAMPLE_XML, "https://example.com/actor-mapping.xml"),
            ),
            patch(
                "app.scheduler.actor_mapping_scheduler._read_watermark",
                return_value={"sha256": sha256},
            ),
            patch("app.scheduler.actor_mapping_scheduler._write_watermark") as mock_write,
        ):
            result = sync_actor_mapping.__wrapped__(force_refresh=False)

        self.assertEqual(result["saved_count"], 0)
        self.assertEqual(result["sha256"], sha256)
        self.assertIn("未变化", result["message"])
        mock_write.assert_not_called()

    def test_sync_actor_mapping_preserves_existing_avatar_and_photo(self):
        existing = MagicMock()
        existing.name = "三上悠亜"
        existing.cn_name = "旧中文名"
        existing.former_name = ["旧别名"]
        existing.avatar = "https://img.example.com/avatar.jpg"
        existing.photo = "https://img.example.com/photo.jpg"

        session = MagicMock()
        session.query.return_value.filter.return_value.all.return_value = [existing]

        @contextmanager
        def fake_scope():
            yield session

        with (
            patch(
                "app.scheduler.actor_mapping_scheduler._fetch_actor_mapping_xml",
                return_value=(SAMPLE_XML, "https://example.com/actor-mapping.xml"),
            ),
            patch(
                "app.scheduler.actor_mapping_scheduler._read_watermark",
                return_value={},
            ),
            patch("app.scheduler.actor_mapping_scheduler._write_watermark") as mock_write,
            patch("app.scheduler.actor_mapping_scheduler.session_scope", side_effect=fake_scope),
        ):
            result = sync_actor_mapping.__wrapped__(force_refresh=False)

        self.assertEqual(result["inserted"], 1)
        self.assertEqual(result["updated"], 1)
        self.assertEqual(result["saved_count"], 2)
        self.assertEqual(existing.avatar, "https://img.example.com/avatar.jpg")
        self.assertEqual(existing.photo, "https://img.example.com/photo.jpg")
        self.assertEqual(existing.cn_name, "三上悠亚")
        self.assertIn("旧别名", existing.former_name)
        self.assertIn("鬼頭桃菜", existing.former_name)
        mock_write.assert_called_once()


class BarkNotifierTests(unittest.TestCase):
    def test_pusher_enum_and_specs_registered(self):
        self.assertEqual(PusherEnum.BARK.value, "Notification.bark")
        self.assertEqual(
            PUSHER_SPECS.get(PusherEnum.BARK.value),
            ("app.modules.notification.bark", "BarkNotifier"),
        )

    def test_parse_bark_server_and_key_compat(self):
        server, key = parse_bark_server_and_key("https://api.day.app/abc123", "")
        self.assertEqual(server, "https://api.day.app")
        self.assertEqual(key, "abc123")

        server2, key2 = parse_bark_server_and_key("", "https://bark.example.com/mykey/push")
        self.assertEqual(server2, "https://bark.example.com")
        self.assertEqual(key2, "mykey")

    def test_bark_send_payload_and_disabled_skip(self):
        disabled = BarkNotifier({"enable": False, "device_key": "abc"})
        with patch("app.modules.notification.bark.requests.post") as mock_post:
            disabled.send("测试消息")
            mock_post.assert_not_called()

        notifier = BarkNotifier(
            {
                "enable": True,
                "server_url": "https://api.day.app/testkey",
                "device_key": "",
                "group": "KuraTest",
                "sound": "bell",
                "level": "timeSensitive",
                "is_archive": True,
            }
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        with patch("app.modules.notification.bark.requests.post", return_value=mock_resp) as mock_post:
            notifier.send("正文内容", image_url="https://img.example.com/a.jpg", title="测试标题", url="https://example.com")
            mock_post.assert_called_once()
            args, kwargs = mock_post.call_args
            self.assertEqual(args[0], "https://api.day.app/push")
            payload = kwargs["json"]
            self.assertEqual(payload["device_key"], "testkey")
            self.assertEqual(payload["title"], "测试标题")
            self.assertEqual(payload["group"], "KuraTest")
            self.assertEqual(payload["sound"], "bell")
            self.assertEqual(payload["level"], "timeSensitive")
            self.assertEqual(payload["isArchive"], 1)
            self.assertEqual(payload["icon"], "https://img.example.com/a.jpg")
            self.assertEqual(payload["url"], "https://example.com")
            self.assertIn("https://img.example.com/a.jpg", payload["body"])


if __name__ == "__main__":
    unittest.main()
