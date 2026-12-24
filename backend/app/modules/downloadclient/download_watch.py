"""CD2 下载完成监测：按需定时轮询本地待监测队列 -> ListAllOfflineFiles 核对 -> 判包 -> 115 云解压。

无待监测任务时不发起任何 CD2 网络请求。
纯函数（is_offline_finished / find_archive_names / normalize_downloader_key /
should_watch / next_backoff）可独立单测；守护线程仅做编排。
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

import grpc

from app import utils
from app.core.database import session_scope
from app.enums import DownloadClientEnum
from app.models import Config
from app.models.download_watch import DownloadWatch
from app.modules.downloadclient.cloudnas import clouddrive_pb2, clouddrive_pb2_grpc
from app.modules.p115_extract.domain.volumes import is_archive_name
from app.utils.log import logger

SETTINGS_KEY = "P115Extract.settings"
DEFAULT_AUTO_EXTRACT_DOWNLOADERS = [DownloadClientEnum.CLOUDDRIVE.value]
OFFLINE_FINISHED = clouddrive_pb2.OfflineFileStatus.OFFLINE_FINISHED  # 2
OFFLINE_ERROR = clouddrive_pb2.OfflineFileStatus.OFFLINE_ERROR  # 3
MAX_FAILED_RETRIES = 5
# 按需轮询本地待监测队列的间隔（秒）
POLL_INTERVAL_SECONDS = 30.0

# 守护线程配置（模块级，便于测试注入）
_lock = threading.Lock()
_stop_event = threading.Event()
_thread: Optional[threading.Thread] = None
_fail_counts: dict[int, int] = {}


def normalize_downloader_key(downloader: str) -> str:
    key = str(downloader or "").strip()
    if not key:
        return ""
    return key if key.startswith("Downloader.") else f"Downloader.{key}"


def parse_auto_extract(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1")
    return isinstance(value, (int, float)) and value == 1


def is_save_path_auto_extract(save_path: str, downloader: str, downloader_cfg: dict | None = None) -> bool:
    """Return whether a configured save-path rule enables automatic extraction."""
    if downloader_cfg is None:
        key = normalize_downloader_key(downloader)
        try:
            with session_scope() as db:
                row = db.query(Config).filter(Config.key == key).first()
                downloader_cfg = json.loads(row.content) if row and row.content else {}
        except Exception:
            downloader_cfg = {}
    if not isinstance(downloader_cfg, dict):
        return False
    actual = str(save_path or "").split(",", 1)[0].rstrip("/")
    if not actual:
        return False
    for entry in downloader_cfg.get("save_paths") or []:
        if not isinstance(entry, dict) or not parse_auto_extract(entry.get("auto_extract")):
            continue
        pattern = str(entry.get("path") or "").split(",", 1)[0].rstrip("/")
        if not pattern:
            continue
        if not re.search(r"\{(?:section|category|publish_date|current_date)\}", pattern):
            if actual == pattern or actual.startswith(pattern + "/"):
                return True
            continue
        # Match the literal template, then a prefix regex whose placeholders consume one path component.
        if actual == pattern or actual.startswith(pattern.rstrip("/") + "/"):
            return True
        expression = re.escape(pattern)
        expression = re.sub(r"\\\{(?:section|category|publish_date|current_date)\\\}", r"[^/]+", expression)
        if re.match(r"^" + expression.rstrip("/") + r"(?:/|$)", actual):
            return True
    return False


def is_offline_finished(file) -> bool:
    """OfflineFile 完成判定：percendDone>=100 且 status==OFFLINE_FINISHED。"""
    try:
        return int(file.percendDone) >= 100 and int(file.status) == OFFLINE_FINISHED
    except Exception:
        return False


def is_offline_error(file) -> bool:
    """OfflineFile 失败判定：status==OFFLINE_ERROR。"""
    try:
        return int(file.status) == OFFLINE_ERROR
    except Exception:
        return False


def find_archive_names(names: Iterable[str]) -> list[str]:
    return [n for n in names if is_archive_name(n)]


def should_watch(downloader: str, settings: dict | None) -> bool:
    cfg = settings if isinstance(settings, dict) else {}
    allowed = cfg.get("auto_extract_downloader")
    if not isinstance(allowed, list):
        allowed = DEFAULT_AUTO_EXTRACT_DOWNLOADERS
    return normalize_downloader_key(downloader) in {normalize_downloader_key(x) for x in allowed}


def next_backoff(attempt: int) -> float:
    """指数退避 5s -> 60s 封顶。"""
    return min(5.0 * (2 ** max(0, attempt)), 60.0)


def _read_settings() -> dict:
    try:
        with session_scope() as db:
            row = db.query(Config).filter(Config.key == SETTINGS_KEY).first()
            if row and row.content:
                data = json.loads(row.content)
                return data if isinstance(data, dict) else {}
    except Exception:
        logger.exception("读取云解压设置失败")
    return {}


def _read_cd2_config() -> dict:
    try:
        with session_scope() as db:
            row = db.query(Config).filter(Config.key == DownloadClientEnum.CLOUDDRIVE.value).first()
            if row and row.content:
                data = json.loads(row.content)
                return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning("读取 CD2 配置失败 | error={}", exc)
    return {}


def is_auto_extract_enabled(downloader: str, *, settings=None, manual=False, auto_extract: bool | None = None) -> bool:
    """Resolve the same explicit override and default settings used by watch registration."""
    if auto_extract is not None:
        return parse_auto_extract(auto_extract)
    cfg = _read_settings() if settings is None else settings
    cfg = cfg if isinstance(cfg, dict) else {}
    return should_watch(downloader, cfg) and (not manual or bool(cfg.get("manual_link_auto_extract", True)))


def register_watch(link, save_path, downloader, article_id=None, *, settings=None, manual=False, auto_extract: bool | None = None) -> bool:
    """下载成功后登记一条 watch；非 CD2/未命中 auto_extract_downloader 列表则跳过。"""
    if not link or not save_path:
        return False
    if not is_auto_extract_enabled(downloader, settings=settings, manual=manual, auto_extract=auto_extract):
        return False
    try:
        with session_scope() as db:
            db.add(DownloadWatch(
                link=str(link), save_path=str(save_path),
                downloader=normalize_downloader_key(downloader),
                article_id=article_id, status="pending"))
        return True
    except Exception:
        logger.exception("登记 download_watch 失败 | link={} save_path={}", link, save_path)
        return False


def _make_client(cfg: dict):
    channel = grpc.insecure_channel(
        utils.get_host_port(cfg.get("url") or ""), options=[("grpc.enable_http_proxy", 0)])
    try:
        stub = clouddrive_pb2_grpc.CloudDriveFileSrvStub(channel)
        metadata = [("authorization", f"Bearer {cfg['token']}")] if cfg.get("token") else []
        return channel, stub, metadata
    except Exception:
        _close_channel(channel)
        raise


def _close_channel(channel) -> None:
    if channel is None:
        return
    try:
        channel.close()
    except Exception:
        pass


def refresh_cd2_path(cd2_path: str) -> bool:
    """消费完整的目录响应以刷新 CD2 缓存，限制等待时间以免卡住解压队列。"""
    channel = None
    try:
        cfg = _read_cd2_config()
        if not cfg.get("url") or not cfg.get("token"):
            logger.warning("未配置 CD2，跳过目录刷新 | path={}", cd2_path)
            return False
        channel, stub, metadata = _make_client(cfg)
        request = clouddrive_pb2.ListSubFileRequest(path=cd2_path, forceRefresh=True)
        for _ in stub.GetSubFiles(request, metadata=metadata, timeout=10):
            pass
        return True
    except Exception as exc:
        logger.warning("CD2 目录刷新失败 | path={} error={}", cd2_path, exc)
        return False
    finally:
        _close_channel(channel)


def _ed2k_hash(url: str) -> str | None:
    match = re.match(r"ed2k://\|file\|[^|]+\|[0-9]+\|([0-9a-f]{32})\|", url or "", re.I)
    return match.group(1).lower() if match else None


def _match_offline_file(files, link: str):
    """优先匹配完整链接，兼容 magnet 和文件名编码不同的 ed2k 链接。"""
    md4 = _ed2k_hash(link)
    info_hash = md4 or utils.extract_infohash(link or "")
    fallback = None
    for f in files:
        if link and f.url == link:
            return f
        if fallback is None and info_hash and (
            (f.infoHash or "").lower() == info_hash or (md4 and _ed2k_hash(f.url) == md4)
        ):
            fallback = f
    return fallback


def _resolve_source_ids(save_path: str) -> list[str]:
    """save_path 落在哪个受管来源路径下就只扫该来源；未命中时返回空列表避免误扫全部。"""
    try:
        with session_scope() as db:
            storage = db.query(Config).filter(Config.key == "Storage.p115").first()
            if not storage or not storage.content:
                return []
            mapping = json.loads(storage.content).get("mount_mapping") or {}
    except Exception:
        return []
    norm = save_path.rstrip("/")
    root = str(mapping.get("cd2_root") or "/115open").rstrip("/")
    return [root] if norm == root or norm.startswith(root + "/") else []


def _trigger_extract(save_path: str) -> bool | str:
    """判包命中：限定来源建任务后唤醒云解压轮询，输出/原包走现有策略。

    返回 True（成功）/ False（失败可重试）/ "skipped"（未命中受管来源，跳过不重试）。
    """
    from app.modules.p115_extract.services.archive_service import p115ArchiveService
    from app.modules.p115_extract.services.extract_poller import wake_extract_poller
    from app.modules.p115_extract.domain.paths import CD2PathMapper, relative_mount_parts
    from app.modules.p115_extract.adapter.gateway import P115Priority
    try:
        with session_scope() as db:
            storage = db.query(Config).filter(Config.key == "Storage.p115").first()
            mapping = json.loads(storage.content).get("mount_mapping") if storage and storage.content else None
        if not isinstance(mapping, dict) or not mapping:
            logger.info("未配置 mount_mapping，跳过云解压 | save_path={}", save_path)
            return "skipped"
        if relative_mount_parts(save_path, mapping) is None:
            logger.info("下载目录不在 mount_mapping 范围内，跳过云解压 | save_path={}", save_path)
            return "skipped"
        resolved = p115ArchiveService.gateway.execute(
            P115Priority.P1Triggered,
            lambda client: CD2PathMapper(client, mapping).resolve(save_path),
        )
        if not resolved:
            logger.warning("下载完成目录映射暂未解析成功 | save_path={}", save_path)
            return False
        target_cid, target_path = resolved
        res = p115ArchiveService.scan_directory(cid=target_cid, source_path=target_path,
                                                priority=P115Priority.P1Triggered)
    except Exception as exc:
        logger.warning(
            "下载完成触发云解压失败，稍后重试 | save_path={} error={}", save_path, exc
        )
        return False
    if res.get("error"):
        logger.warning("下载完成扫描来源失败 | save_path={} error={}", save_path, res["error"])
        return False
    if res.get("created"):
        wake_extract_poller()
    return True


def _list_all_offline_files(stub, metadata, save_path: str):
    """分页拉完 ListAllOfflineFiles（cloudName='115'），再按 save_path 前缀过滤。

    OfflineFile 本身无路径字段：parentId 为路径形式时按 save_path 前缀过滤，
    否则保留全部（最终仍由 _match_offline_file 按 url/infoHash 精确匹配）。
    """
    files = []
    page = 1
    prefix = (save_path or '').rstrip('/') + '/'
    while True:
        resp = stub.ListAllOfflineFiles(
            clouddrive_pb2.OfflineFileListAllRequest(
                cloudName='115', cloudAccountId='', page=page, path=save_path or ''),
            metadata=metadata)
        batch = list(resp.offlineFiles)
        for f in batch:
            parent = getattr(f, 'parentId', '') or ''
            if parent.startswith('/') and not (parent == prefix.rstrip('/') or parent.startswith(prefix)):
                continue
            files.append(f)
        if not batch or page >= max(1, int(getattr(resp, 'pageCount', 1) or 1)):
            break
        page += 1
        if page > 10000:
            break
    return files


def check_watch(watch: DownloadWatch, stub, metadata, *, trigger_extract=_trigger_extract) -> str:
    """核对单个 watch，返回处理后状态：pending / done / skipped / failed。"""
    try:
        files = _list_all_offline_files(stub, metadata, watch.save_path)
    except Exception:
        logger.exception("ListAllOfflineFiles 失败 | save_path={}", watch.save_path)
        return "pending"  # 瞬时错误不终结，下一事件再核对

    matched = _match_offline_file(files, watch.link)
    if matched is None:
        return "pending"  # 查不到对应任务
    if is_offline_error(matched):
        logger.warning("CD2 离线任务失败，跳过云解压 | save_path={} url={}", watch.save_path, watch.link)
        return "skipped"
    if not is_offline_finished(matched):
        return "pending"  # 未完成

    try:
        names = [f.name for f in stub.GetSubFiles(
            clouddrive_pb2.ListSubFileRequest(path=watch.save_path, forceRefresh=True), metadata=metadata)
            for f in f.subFiles if not f.isDirectory]
    except Exception:
        logger.exception("GetSubFiles 判包失败 | save_path={}", watch.save_path)
        return "failed"
    if not names:
        return "failed"  # 查不到文件，保留重试
    if not find_archive_names(names):
        return "skipped"
    result = trigger_extract(watch.save_path)
    if result == "skipped":
        return "skipped"
    return "done" if result else "failed"


def process_pending(*, client_factory=None, trigger_extract=_trigger_extract) -> int:
    """对所有 pending/failed 的 watch 核对一次；返回本次终结（done/skipped）数量。"""
    if not _lock.acquire(blocking=False):
        return 0
    try:
        cfg = _read_cd2_config()
        if not cfg.get("url") or not cfg.get("token"):
            return 0
        try:
            with session_scope() as db:
                watches = db.query(DownloadWatch).filter(
                    DownloadWatch.status.in_(("pending", "failed"))).all()
                pending = [(w.id, w.link, w.save_path, w.downloader, w.article_id, w.status)
                           for w in watches]
        except Exception:
            logger.exception("读取 download_watch 失败")
            return 0
        if not pending:
            return 0
        channel = None
        try:
            client = client_factory(cfg) if client_factory is not None else _make_client(cfg)
            if len(client) == 3:
                channel, stub, metadata = client
            else:
                stub, metadata = client
            finished = 0
            for wid, link, save_path, downloader, article_id, _status in pending:
                watch = DownloadWatch(id=wid, link=link, save_path=save_path,
                                      downloader=downloader, article_id=article_id)
                new_status = check_watch(watch, stub, metadata, trigger_extract=trigger_extract)
                if new_status == "pending":
                    continue
                if new_status == "failed":
                    attempts = _fail_counts.get(wid, 0) + 1
                    if attempts >= MAX_FAILED_RETRIES:
                        logger.warning(
                            "download_watch 连续失败达到上限，跳过重试 | id={} save_path={} attempts={}",
                            wid, save_path, attempts,
                        )
                        new_status = "skipped"
                        _fail_counts.pop(wid, None)
                    else:
                        _fail_counts[wid] = attempts
                else:
                    _fail_counts.pop(wid, None)
                try:
                    with session_scope() as db:
                        row = db.get(DownloadWatch, wid)
                        if row is None or row.status not in ("pending", "failed"):
                            _fail_counts.pop(wid, None)
                            continue
                        row.status = new_status
                        if new_status in ("done", "skipped"):
                            row.done_at = datetime.now(timezone.utc)
                            finished += 1
                except Exception:
                    logger.exception("更新 download_watch 状态失败 | id={}", wid)
            return finished
        finally:
            _close_channel(channel)
    finally:
        _lock.release()


def _poll_fallback() -> int:
    """检查本地待监测队列：process_pending 内部先查 pending/failed，空闲时不连 CD2。"""
    return process_pending()


def _watch_loop():
    while not _stop_event.is_set():
        try:
            _poll_fallback()
        except Exception:
            logger.exception("CD2 下载监测轮询异常")
        if _stop_event.wait(POLL_INTERVAL_SECONDS):
            break


def start_download_watch() -> None:
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop_event.clear()
    _thread = threading.Thread(target=_watch_loop, name="cd2-download-watch", daemon=True)
    _thread.start()
    logger.info("CD2 下载完成监测守护线程已启动")


def stop_download_watch() -> None:
    _stop_event.set()
