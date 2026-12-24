import unittest
from types import SimpleNamespace
from app.modules.notification.telegram_bot import COMMANDS, handle_message, is_authorized
from app.api.services.config_service import normalize_navigation_config
from app.modules.notification.manager import PushManager

class BotNavigationRegressionTests(unittest.TestCase):
    def test_allowlist_supports_commas_and_whitespace(self):
        self.assertTrue(is_authorized(12, "10, 12 14"))
        self.assertFalse(is_authorized(13, "10, 12 14"))

    def test_menu_and_commands_and_links(self):
        self.assertEqual([item.command for item in COMMANDS], ["status", "tasks", "scan", "retry", "help"])
        calls = []
        dispatch = lambda text: handle_message(text, 1, {"chat_id": "1"}, lambda: "状态", lambda: "任务", lambda p: "scan:" + str(p), lambda i, p: (i, p), lambda link: (calls.append(link) or {"data": {"submitted": 1}}))
        self.assertEqual(dispatch("/status"), "状态")
        self.assertEqual(dispatch("/tasks"), "任务")
        self.assertEqual(dispatch("/scan /最近接收/Kura"), "scan:/最近接收/Kura")
        self.assertIn("12", dispatch("/retry 12 密码"))
        self.assertIn("磁链", dispatch("/help"))
        self.assertEqual(dispatch("magnet:?xt=urn:btih:abc"), "离线下载处理完毕：提交 1，失败 0。")
        self.assertEqual(calls, ["magnet:?xt=urn:btih:abc"])

    def test_navigation_filters_invalid_duplicates_and_locked_settings(self):
        self.assertEqual(normalize_navigation_config({"order": ["tasks", 1, "tasks"], "hidden": ["settings", "help-center", "help-center"]}), {"order": ["tasks"], "hidden": ["help-center"]})

    def test_non_download_event_uses_message_without_download_template_fallback(self):
        manager = PushManager(); manager._shutdown_executor()
        sender = SimpleNamespace(name="telegram", conf={"template": "wrong {{ name }}"})
        self.assertEqual(manager._build_message(sender, {"message": "default", "name": "Kura"}, "p115_extract_template")[0], "default")

if __name__ == "__main__": unittest.main()
