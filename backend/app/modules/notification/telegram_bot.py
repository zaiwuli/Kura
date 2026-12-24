"""Opt-in Telegram command polling with an explicit chat allowlist."""
import threading
import telebot
from telebot import apihelper
from app.utils.proxy import build_telebot_proxy

COMMANDS = [telebot.types.BotCommand(n, d) for n, d in zip(("status", "tasks", "scan", "retry", "help"), ("查看 Kura 运行状态", "最近 10 条解压任务", "扫描 115 目录", "重试云解压任务", "查看命令说明"))]

def parse_chat_ids(value):
    return {part for part in str(value or "").replace(",", " ").split() if part}

def is_authorized(chat_id, value):
    return str(chat_id) in parse_chat_ids(value)

def handle_message(text, chat_id, config, status_fn, tasks_fn, scan_fn, retry_fn, offline_fn):
    if not is_authorized(chat_id, config.get("chat_id")): return None
    args = str(text or "").strip().split()
    if not args: return "发送 /help 查看命令。"
    command = args[0].split("@", 1)[0]
    if command == "/status": return status_fn()
    if command == "/tasks": return tasks_fn()
    if command == "/help": return "/status 查看状态，/tasks 查看最近任务，/scan [路径] 扫描目录，/retry <任务ID> [密码] 重试，/help 查看帮助。直接发送磁链、ed2k、http(s)、ftp 链接可创建离线下载。"
    if command == "/scan": return scan_fn(" ".join(args[1:]) or None)
    if command == "/retry" and len(args) > 1 and args[1].isdigit(): return str(retry_fn(int(args[1]), " ".join(args[2:]) or None))
    if command.startswith("/"): return "未知命令，请发送 /help。"
    if any(scheme in text.lower() for scheme in ("magnet:", "ed2k://", "http://", "https://", "ftp://")):
        result = offline_fn(text)
        data = result.get("data", {}) if isinstance(result, dict) else {}
        return "离线下载处理完毕：提交 {}，失败 {}。".format(data.get("submitted", 0), data.get("failed", 0))
    return "发送 /help 查看命令，或直接发送下载链接。"

def recent_tasks():
    from app.core.database import session_scope
    from app.models.p115_extract_task import P115ExtractTask
    with session_scope() as session:
        rows = session.query(P115ExtractTask).order_by(P115ExtractTask.id.desc()).limit(10).all()
        result = []
        for task in rows:
            line = "#{} {} [{}]".format(task.id, task.file_name, task.status)
            if task.error_message: line += "\n  " + task.error_message
            if task.status == "need_password": line += "\n  /retry {} <password>".format(task.id)
            result.append(line)
        return "\n".join(result) or "暂无云解压任务。"

def runtime_status():
    from app.models.download_log import DownloadLog
    from app.core.database import session_scope
    from app.models.p115_extract_task import P115ExtractTask
    from app.modules.p115_extract.adapter.gateway import p115Gateway
    status = p115Gateway.status()
    with session_scope() as session:
        queued = session.query(P115ExtractTask).filter(P115ExtractTask.status.in_(("discovered", "cloud_queued", "cloud_running", "cloud_retry_wait"))).count()
        recent = session.query(DownloadLog).count()
    return "115 登录：{}；风控：{}；小时配额：{}/{}；今日配额：{}/{}；云解压队列：{}；下载记录：{}。".format("已配置" if status.get("has_cookie") else "未配置", "暂停中" if status.get("circuit_open") else "正常", status.get("hour_count", 0), status.get("hourly_budget") or "不限", status.get("day_count", 0), status.get("daily_budget") or "不限", queued, recent)

class TelegramCommandBot:
    def __init__(self): self.thread = None; self.stop_event = threading.Event(); self.config = {}
    def reload(self, config):
        self.stop(); self.config = dict(config or {}); self.stop_event = threading.Event()
        if not (self.config.get("enable") and self.config.get("bot_commands_enable") and self.config.get("bot_token")): return
        apihelper.proxy = build_telebot_proxy(); bot = telebot.TeleBot(self.config["bot_token"])
        self.thread = threading.Thread(target=self.poll, args=(bot,), daemon=True); self.thread.start()
    def stop(self):
        self.stop_event.set(); thread, self.thread = self.thread, None
        if thread and thread is not threading.current_thread(): thread.join(timeout=2)
    def poll(self, bot):
        offset = None; delay = 1; registered = False
        while not self.stop_event.is_set():
            try:
                if not registered: bot.set_my_commands(COMMANDS); registered = True
                for update in bot.get_updates(offset=offset, timeout=20, long_polling_timeout=20):
                    offset = update.update_id + 1; msg = update.message
                    if not msg or not msg.chat or not is_authorized(msg.chat.id, self.config.get("chat_id")): continue
                    from app.api.services.offline_service import import_offline_links
                    from app.api.services.p115_extract_service import retry_task, scan_sources
                    from app.modules.p115_extract.services.archive_service import p115ArchiveService
                    def scan(path):
                        if not path: return str(scan_sources({}))
                        cid, normalized = p115ArchiveService.resolve_scan_path(path)
                        result = p115ArchiveService.scan_directory(cid=cid, source_path=normalized)
                        from app.modules.p115_extract.services.extract_poller import wake_extract_poller
                        wake_extract_poller()
                        return str(result)
                    reply = handle_message(msg.text or "", msg.chat.id, self.config, runtime_status, recent_tasks, scan, retry_task, import_offline_links)
                    if reply: bot.send_message(msg.chat.id, reply)
                delay = 1
            except Exception:
                self.stop_event.wait(delay); delay = min(delay * 2, 60); registered = False

telegram_bot = TelegramCommandBot()
def reload_from_config():
    import json
    from app.core.database import session_scope
    from app.models.config import Config
    with session_scope() as session:
        row = session.query(Config).filter(Config.key == "Notification.telegram").first()
        telegram_bot.reload(json.loads(row.content) if row and row.content else {})
