"""CD2 下载完成监测：PushTaskChange 唤醒 -> ListAllOfflineFiles 核对 -> 判包 -> 115 云解压。

纯函数（is_offline_finished / find_archive_names / normalize_downloader_key /
should_watch / next_backoff）可独立单测；守护线程仅做编排。
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone
from typing import Callable, Iterable, Optional

import grpc
from google.protobuf import empty_pb2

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
# PushTaskChange 未实现/断开时的轮询兜底间隔（秒）
POLL_INTERVAL_SECONDS = 30.0

# 守护线程配置（模块级，便于测试注入）
_lock = threading.Lock()
_stop_event = threading.Event()
_thread: Optional[threading.Thread] = None


def normalize_downloader_key(downloader: str) -> str:
    key = str(downloader or "").strip()
    if not key:
        return ""
    return key if key.startswith("Downloader.") else f"Downloader.{key}"


def is_offline_finished(file) -> bool:
    """OfflineFile 完成判定：percendDone>=100 且 status==OFFLINE_FINISHED。"""
    try:
        return int(file.percendDone) >= 100 and int(file.status) == OFFLINE_FINISHED
    except Exception:
        return False


def find_archive_names(names: Iterable[str]) -> list[str]:
    return [n for n in names if is_archive_name(n)]


def should_watch(downloader: str, settings: dict | None) -> bool:
    cfg = settings if isinstance(settings, dict) else {}
    allowed = cfg.get("auto_extract_downloader")
    if not isinstance(allowed, list) or not allowed:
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
    except Exception:
        logger.exception("读取 CD2 配置失败")
    return {}


def register_watch(link, save_path, downloader, article_id=None, *, settings=None, manual=False) -> bool:
    """下载成功后登记一条 watch；非 CD2/未命中 auto_extract_downloader 列表则跳过。"""
    if not link or not save_path:
        return False
    cfg = _read_settings() if settings is None else settings
    if not should_watch(downloader, cfg):
        return False
    if manual and not bool(cfg.get("manual_link_auto_extract", True)):
        return False
    try:
        with session_scope() as db:
            db.add(DownloadWatch(
                link=str(link), save_path=str(save_path),
                downloader=normalize_downloader_key(downloader),
                article_id=article_id, status="pending"))
        return True
    except Exception:
        logger.exception("登记 download_watch 失败 | link=%s save_path=%s", link, save_path)
        return False


def _make_client(cfg: dict):
    channel = grpc.insecure_channel(
        utils.get_host_port(cfg.get("url") or ""), options=[("grpc.enable_http_proxy", 0)])
    stub = clouddrive_pb2_grpc.CloudDriveFileSrvStub(channel)
    metadata = [("authorization", f"Bearer {cfg['token']}")] if cfg.get("token") else []
    return stub, metadata


def _match_offline_file(files, link: str):
    """按 url 精确匹配或 infoHash 匹配；返回命中的 OfflineFile 或 None。"""
    info_hash = utils.extract_infohash(link or "")
    for f in files:
        if link and f.url and f.url == link:
            return f
        if info_hash and f.infoHash and f.infoHash.lower() == info_hash:
            return f
    return None


def _resolve_source_ids(save_path: str) -> list[str] | None:
    """save_path 落在哪个受管来源路径下就只扫该来源；找不到则扫全部已启用来源。"""
    try:
        with session_scope() as db:
            storage = db.query(Config).filter(Config.key == "Storage.p115").first()
            if not storage or not storage.content:
                return None
            sources = json.loads(storage.content).get("managed_sources") or []
    except Exception:
        return None
    norm = save_path.rstrip("/")
    best = None
    for src in sources:
        if not isinstance(src, dict):
            continue
        path = str(src.get("path") or "").rstrip("/")
        if path and (norm == path or norm.startswith(path + "/")):
            if best is None or len(path) > len(best[0]):
                best = (path, str(src.get("id") or src.get("cid") or ""))
    return [best[1]] if best and best[1] else None


def _trigger_extract(save_path: str) -> bool:
    """判包命中：限定来源建任务后立即 poll 启动第一个，输出/原包走现有策略。"""
    from app.modules.p115_extract.services.archive_service import p115ArchiveService

    res = p115ArchiveService.scan_enabled_sources(
        source_ids=_resolve_source_ids(save_path))
    if res.get("error"):
        logger.warning("下载完成扫描来源失败 | save_path=%s error=%s", save_path, res["error"])
        return False
    try:
        p115ArchiveService.poll_active_tasks()
    except Exception:
        logger.exception("下载完成 poll_active_tasks 失败 | save_path=%s", save_path)
        return False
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
        logger.exception("ListAllOfflineFiles 失败 | save_path=%s", watch.save_path)
        return "pending"  # 瞬时错误不终结，下一事件再核对

    matched = _match_offline_file(files, watch.link)
    if matched is None or not is_offline_finished(matched):
        return "pending"  # 查不到对应任务或未完成

    try:
        names = [f.name for f in stub.GetSubFiles(
            clouddrive_pb2.ListSubFileRequest(path=watch.save_path), metadata=metadata)
            for f in f.subFiles if not f.isDirectory]
    except Exception:
        logger.exception("GetSubFiles 判包失败 | save_path=%s", watch.save_path)
        return "failed"
    if not names:
        return "failed"  # 查不到文件，保留重试
    if not find_archive_names(names):
        return "skipped"
    return "done" if trigger_extract(watch.save_path) else "failed"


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
        if client_factory is not None:
            stub, metadata = client_factory(cfg)
        else:
            stub, metadata = _make_client(cfg)
        finished = 0
        for wid, link, save_path, downloader, article_id, _status in pending:
            watch = DownloadWatch(id=wid, link=link, save_path=save_path,
                                  downloader=downloader, article_id=article_id)
            new_status = check_watch(watch, stub, metadata, trigger_extract=trigger_extract)
            if new_status == "pending":
                continue
            try:
                with session_scope() as db:
                    row = db.get(DownloadWatch, wid)
                    if row is None or row.status not in ("pending", "failed"):
                        continue
                    row.status = new_status
                    if new_status in ("done", "skipped"):
                        row.done_at = datetime.now(timezone.utc)
                        finished += 1
            except Exception:
                logger.exception("更新 download_watch 状态失败 | id=%s", wid)
        return finished
    finally:
        _lock.release()


def _is_unimplemented(exc: BaseException) -> bool:
    """PushTaskChange 服务端未实现（UNIMPLEMENTED / 'not implemented'）。"""
    try:
        if getattr(exc, "code", lambda: None)() == grpc.StatusCode.UNIMPLEMENTED:
            return True
    except Exception:
        pass
    return "not implemented" in str(getattr(exc, "details", lambda: "")() or "").lower() \
        or "not implemented" in str(exc).lower()


def _poll_fallback() -> int:
    """轮询兜底一次：process_pending 内部先查 pending/failed，空闲时不连 CD2。"""
    return process_pending()


def _watch_loop():
    attempt = 0
    while not _stop_event.is_set():
        cfg = _read_cd2_config()
        if not cfg.get("url") or not cfg.get("token"):
            _stop_event.wait(10)
            continue
        try:
            stub, metadata = _make_client(cfg)
            logger.info("CD2 PushTaskChange 订阅已连接 | url=%s", cfg.get("url"))
            for _msg in stub.PushTaskChange(empty_pb2.Empty(), metadata=metadata):
                attempt = 0
                process_pending()  # 计数变化仅作唤醒信号
        except Exception as exc:
            if _is_unimplemented(exc):
                logger.warning("CD2 PushTaskChange 未实现，降级为 %ss 轮询兜底 | url=%s",
                               POLL_INTERVAL_SECONDS, cfg.get("url"))
            else:
                logger.exception("PushTaskChange 断开，退避重连")
        else:
            # 流正常结束（服务端主动关闭）也走轮询兜底一次再重连
            pass
        # 推送不可用/断开：等一个轮询间隔后核对一次，再重试推送流（流恢复后优先推送）
        if _stop_event.wait(POLL_INTERVAL_SECONDS):
            break
        _poll_fallback()
        _stop_event.wait(next_backoff(attempt))
        attempt += 1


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
