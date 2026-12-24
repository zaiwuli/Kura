"""`p115client` 延迟导入适配层。

设计要点：
- 延迟导入 `p115client`，无安装或离线测试环境下仍可正常 `import app.api`
- `list_folders(cid)` 强制返回子目录真实 `fid`（严禁误返父目录 `f.CID`）
- 写前 `verify_locator` 校验 `size` / `sha1`
- 封装 `cid` 防静默退根目录校验、`20130827` 兼容与 50/批操作辅助
"""

from __future__ import annotations

import os
import re
from typing import Any, Iterable, Sequence

from app.modules.p115_extract.domain.volumes import RemoteFileEntry
from app.utils.log import logger

BATCH_LIMIT = 50


class P115RemoteError(RuntimeError):
    """115 接口调用异常。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "",
        http_status: int | None = None,
        uncertain: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = str(code or "")
        self.http_status = http_status
        self.uncertain = uncertain


def _extract_error_code(resp: Any) -> str:
    if isinstance(resp, dict):
        for key in ("errno", "errNo", "code", "state_code", "error_code", "err_code"):
            val = resp.get(key)
            if val not in (None, "", 0, "0", False):
                return str(val)
    return ""


def _extract_error_message(resp: Any, default: str = "115 接口返回失败") -> str:
    if isinstance(resp, dict):
        for key in ("error", "message", "msg", "error_msg", "error_message", "err_msg"):
            val = resp.get(key)
            if val:
                return str(val)
    return default


def _needs_password(code: str, message: str) -> bool:
    return code in ("990009", "need_password") or "密码" in message


def _push_status(resp: dict[str, Any]) -> tuple[int, str, str]:
    data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
    nested = data.get("extract_status")
    info = nested if isinstance(nested, dict) else {}
    code = _extract_error_code(info) or _extract_error_code(data) or _extract_error_code(resp)
    message = (
        _extract_error_message(info, "") or _extract_error_message(data, "") or _extract_error_message(resp, "")
    )
    raw = info.get("unzip_status", data.get("unzip_status"))
    try:
        status = int(raw or 0)
    except (TypeError, ValueError):
        status = -1
    if status == 6 or _needs_password(code, message):
        return 6, code or "990009", message or "需要解压密码"
    if status not in (0, 1, 4):
        message = message or f"115 云端解析压缩包失败(unzip_status={status})"
    return status, code, message


def _is_ok(resp: Any) -> bool:
    if not isinstance(resp, dict):
        return bool(resp)
    state = resp.get("state")
    if state is True:
        return True
    if state is False:
        return False
    errno = resp.get("errno") or resp.get("errNo")
    return errno in (None, 0, "0")


def _extract_fid(item: dict[str, Any]) -> str:
    """提取真实目录/文件 ID（防 Ark 误返父目录 CID 的 Bug）。

    115 返回的 `fs_files` 条目中：
    - 目录的真实 ID 在 `fid`（或部分接口的 `cid`，但绝不是父目录 `pid`）
    - 当 `fid` 存在时必须优先取 `fid`
    """
    raw_fid = item.get("fid")
    if raw_fid not in (None, "", 0, "0"):
        return str(raw_fid)
    raw_cid = item.get("cid")
    raw_pid = item.get("pid")
    if raw_cid not in (None, "", 0, "0") and str(raw_cid) != str(raw_pid or ""):
        return str(raw_cid)
    return str(raw_cid or "0")


def _is_dir_item(item: dict[str, Any]) -> bool:
    # 115 接口中目录常见判定：fc == "0" / ico == "folder" / 不存在 sha1 且不存在 fid==0 特殊情况
    if "is_dir" in item:
        return bool(item["is_dir"])
    if "fc" in item:
        return str(item["fc"]) == "0"
    if str(item.get("ico") or "").lower() == "folder":
        return True
    return not bool(item.get("sha")) and not bool(item.get("sha1")) and not bool(item.get("s"))


def chunked(items: Sequence[Any], size: int = BATCH_LIMIT) -> Iterable[Sequence[Any]]:
    step = max(1, min(BATCH_LIMIT, int(size or BATCH_LIMIT)))
    for i in range(0, len(items), step):
        yield items[i : i + step]


class P115ClientAdapter:
    """同步 `p115client` 封装。"""

    def __init__(self, cookie: str, *, raw_client: Any = None) -> None:
        self.cookie = str(cookie or "").strip()
        if not self.cookie and raw_client is None:
            raise P115RemoteError("115 Cookie 不能为空", code="AUTH_REQUIRED")
        self._raw = raw_client

    def _ensure_client(self) -> Any:
        if self._raw is not None:
            return self._raw
        if not hasattr(os, "process_cpu_count"):
            os.process_cpu_count = os.cpu_count  # type: ignore[attr-defined]
        try:
            from p115client import P115Client
        except ImportError as exc:
            if isinstance(exc, ModuleNotFoundError) and exc.name == "p115client":
                raise P115RemoteError(
                    "当前环境未安装 p115client，请先在服务端安装依赖",
                    code="DEPENDENCY_MISSING",
                ) from exc
            logger.warning(f"导入 p115client 失败 | error={exc}")
            raise P115RemoteError(
                f"导入 p115client 失败：{exc}",
                code="DEPENDENCY_MISSING",
            ) from exc
        try:
            self._raw = P115Client(self.cookie, console_qrcode=False)
        except Exception as exc:
            raise P115RemoteError(f"初始化 115 客户端失败：{exc}", code="AUTH_FAILED") from exc
        return self._raw

    def _call(self, method_name: str, *args, **kwargs) -> dict[str, Any]:
        client = self._ensure_client()
        fn = getattr(client, method_name, None)
        if fn is None:
            raise P115RemoteError(f"p115client 不支持方法 {method_name}", code="METHOD_MISSING")
        try:
            resp = fn(*args, **kwargs)
        except P115RemoteError:
            raise
        except Exception as exc:
            msg = str(exc)
            response = getattr(exc, "response", None)
            structured_status = getattr(response, "status_code", None)
            if structured_status is None:
                structured_status = getattr(exc, "status_code", None)
            http_status = None
            if structured_status is not None:
                if str(structured_status) in ("401", "403", "405", "429"):
                    http_status = int(structured_status)
            else:
                match = re.search(
                    r"\b(?:HTTP(?:/\d(?:\.\d)?)?(?:\s+(?:status|error))?|status(?:\s+code)?)"
                    r"\s*[:=]?\s*(401|403|405|429)\b",
                    msg,
                    re.IGNORECASE,
                )
                if match:
                    http_status = int(match.group(1))
            raise P115RemoteError(f"115 调用异常({method_name})：{msg}", http_status=http_status, uncertain=True) from exc

        if not _is_ok(resp):
            err_code = _extract_error_code(resp)
            err_msg = _extract_error_message(resp)
            if method_name in ("extract_push", "extract_push_progress") and isinstance(resp, dict):
                status, code, message = _push_status(resp)
                if status == 6 or (status not in (0, 1, 4) and not code):
                    return resp  # 业务状态由启动和轮询入口分别处理。
                err_code, err_msg = code, message or err_msg
            # 20130827：115 分页偏移或空结果兼容提示
            if err_code == "20130827":
                return {"state": True, "data": [], "count": 0, "path": []}
            raise P115RemoteError(err_msg, code=err_code)
        return resp if isinstance(resp, dict) else {"state": True, "data": resp}

    def check_auth(self) -> dict[str, Any]:
        """校验当前 Cookie 登录态是否有效。"""
        resp = self._call("user_my_info")
        data = resp.get("data") or resp
        user_name = ""
        user_id = ""
        if isinstance(data, dict):
            user_name = str(data.get("uname") or data.get("user_name") or data.get("name") or "")
            user_id = str(data.get("uid") or data.get("user_id") or "")
        return {"ok": True, "user_name": user_name, "user_id": user_id}

    def list_folders(self, cid: str = "0", *, limit: int = 200) -> dict[str, Any]:
        """列出指定目录下的真实子目录（返回 `fid` + `name` + 面包屑）。

        严格修复 Ark 中误返父目录 `f.CID` 的问题：每个子目录的 `cid`/`fid` 均为该子目录自身的 `fid`。
        """
        target_cid = str(cid or "0").strip() or "0"
        resp = self._call(
            "fs_files",
            {"cid": target_cid, "limit": limit, "offset": 0, "show_dir": 1, "fc_mix": 0},
        )
        raw_items = resp.get("data") or []
        raw_path = resp.get("path") or []

        # 防静默退根目录校验：请求非根目录时检查 path 最后一项是否匹配 target_cid
        if target_cid != "0" and isinstance(raw_path, list) and raw_path:
            last_cid = str(raw_path[-1].get("cid") or "")
            if last_cid and last_cid != target_cid:
                raise P115RemoteError(
                    f"115 目录响应异常（疑似静默退回根目录）：请求 cid={target_cid}, 实际={last_cid}",
                    code="CID_MISMATCH",
                )

        breadcrumbs: list[dict[str, str]] = [{"cid": "0", "name": "根目录"}]
        if isinstance(raw_path, list):
            for seg in raw_path:
                if not isinstance(seg, dict):
                    continue
                seg_cid = str(seg.get("cid") or "0")
                if seg_cid == "0":
                    continue
                breadcrumbs.append({"cid": seg_cid, "name": str(seg.get("name") or seg_cid)})

        folders: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            if not _is_dir_item(item):
                continue
            real_fid = _extract_fid(item)
            name = str(item.get("n") or item.get("name") or real_fid)
            folders.append(
                {
                    "fid": real_fid,
                    "cid": real_fid,
                    "parent_cid": target_cid,
                    "name": name,
                }
            )
        return {"cid": target_cid, "breadcrumbs": breadcrumbs, "folders": folders}

    def list_files(self, cid: str, *, offset: int = 0, limit: int = 115) -> list[RemoteFileEntry]:
        """列出指定目录下的文件（仅非目录条目，用于扫描压缩包）。"""
        target_cid = str(cid or "0").strip() or "0"
        resp = self._call(
            "fs_files",
            {"cid": target_cid, "limit": limit, "offset": offset, "show_dir": 0},
        )
        raw_items = resp.get("data") or []
        raw_path = resp.get("path") or []
        if target_cid != "0" and isinstance(raw_path, list) and raw_path:
            last_cid = str(raw_path[-1].get("cid") or "")
            if last_cid and last_cid != target_cid:
                raise P115RemoteError(
                    f"115 文件列表响应异常（疑似静默退回根目录）：请求 cid={target_cid}, 实际={last_cid}",
                    code="CID_MISMATCH",
                )
        dir_prefix = "/".join(
            str(seg.get("name") or "") for seg in raw_path if isinstance(seg, dict) and str(seg.get("cid") or "0") != "0"
        )
        entries: list[RemoteFileEntry] = []
        for item in raw_items:
            if not isinstance(item, dict) or _is_dir_item(item):
                continue
            name = str(item.get("n") or item.get("name") or "")
            if not name:
                continue
            fid = str(item.get("fid") or item.get("id") or "")
            path = f"/{dir_prefix}/{name}" if dir_prefix else f"/{name}"
            entries.append(
                RemoteFileEntry(
                    fid=fid,
                    cid=target_cid,
                    name=name,
                    path=path,
                    size=int(item.get("s") or item.get("size") or 0),
                    pickcode=str(item.get("pc") or item.get("pickcode") or ""),
                    sha1=str(item.get("sha") or item.get("sha1") or ""),
                    is_dir=False,
                )
            )
        return entries

    def verify_locator(self, cid: str, fid: str, expected_size: int = 0, expected_sha1: str = "") -> RemoteFileEntry:
        """写操作前校验远端文件 ID、大小与 SHA1 是否仍一致。"""
        files = self.list_files(cid, offset=0, limit=1000)
        for f in files:
            if f.fid == str(fid):
                if expected_size and int(f.size or 0) != int(expected_size):
                    raise P115RemoteError("远端文件大小已变化，已中止操作", code="SOURCE_VERSION_MISMATCH")
                if expected_sha1 and f.sha1 and f.sha1.lower() != expected_sha1.lower():
                    raise P115RemoteError("远端文件 SHA1 已变化，已中止操作", code="SOURCE_VERSION_MISMATCH")
                return f
        raise P115RemoteError("远端文件不存在或已被移动", code="SOURCE_NOT_FOUND")

    def ensure_folder(self, parent_cid: str, name: str) -> str:
        """确保 `parent_cid` 下存在名为 `name` 的子目录，返回其真实 `fid`。"""
        parent = str(parent_cid or "0").strip() or "0"
        listing = self.list_folders(parent)
        for folder in listing.get("folders", []):
            if str(folder.get("name") or "") == name:
                return str(folder["fid"])
        resp = self._call("fs_mkdir", name, pid=parent)
        data = resp.get("data") if isinstance(resp.get("data"), dict) else resp
        new_cid = str(data.get("cid") or data.get("file_id") or data.get("fid") or "")
        if not new_cid:
            raise P115RemoteError(f"创建目录 {name} 未返回 cid", code="MKDIR_FAILED")
        return new_cid

    def ensure_folder_path(self, base_cid: str, segments: Sequence[str]) -> str:
        """逐层确保子目录存在，返回最内层目录 `fid`。"""
        cur = str(base_cid or "0").strip() or "0"
        for seg in segments:
            seg_clean = str(seg or "").strip()
            if not seg_clean:
                continue
            cur = self.ensure_folder(cur, seg_clean)
        return cur

    def list_dir(self, cid: str, *, offset: int = 0, limit: int = 100) -> list[RemoteFileEntry]:
        """列出指定目录下的全部条目（同时包含文件与子目录，返回真实 `fid`）。"""
        target_cid = str(cid or "0").strip() or "0"
        resp = self._call(
            "fs_files",
            {"cid": target_cid, "limit": limit, "offset": offset, "show_dir": 1, "fc_mix": 0},
        )
        raw_items = resp.get("data") or []
        raw_path = resp.get("path") or []
        if target_cid != "0" and isinstance(raw_path, list) and raw_path:
            last_cid = str(raw_path[-1].get("cid") or "")
            if last_cid and last_cid != target_cid:
                raise P115RemoteError(
                    f"115 目录列表响应异常（疑似静默退回根目录）：请求 cid={target_cid}, 实际={last_cid}",
                    code="CID_MISMATCH",
                )
        dir_prefix = "/".join(
            str(seg.get("name") or "") for seg in raw_path if isinstance(seg, dict) and str(seg.get("cid") or "0") != "0"
        )
        entries: list[RemoteFileEntry] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("n") or item.get("name") or "")
            if not name:
                continue
            is_dir = _is_dir_item(item)
            fid = _extract_fid(item) if is_dir else str(item.get("fid") or item.get("id") or "")
            path = f"/{dir_prefix}/{name}" if dir_prefix else f"/{name}"
            entries.append(
                RemoteFileEntry(
                    fid=fid,
                    cid=target_cid,
                    name=name,
                    path=path,
                    size=0 if is_dir else int(item.get("s") or item.get("size") or 0),
                    pickcode=str(item.get("pc") or item.get("pickcode") or ""),
                    sha1="" if is_dir else str(item.get("sha") or item.get("sha1") or ""),
                    is_dir=is_dir,
                )
            )
        return entries

    def rename_file(self, fid: str, new_name: str) -> dict[str, Any]:
        """重命名远端文件或目录。"""
        clean_fid = str(fid or "").strip()
        clean_name = str(new_name or "").strip()
        if not clean_fid or not clean_name:
            raise P115RemoteError("重命名参数不完整", code="INVALID_PARAMS")
        return self._call("fs_rename", {clean_fid: clean_name})

    def delete_files(self, fids: Sequence[str]) -> int:
        """按 50/批 删除远端文件或空目录。"""
        deleted = 0
        clean_fids = [str(f).strip() for f in fids if str(f).strip()]
        for batch in chunked(clean_fids, BATCH_LIMIT):
            self._call("fs_delete", list(batch))
            deleted += len(batch)
        return deleted

    def move_files(self, fids: Sequence[str], target_cid: str) -> int:
        """按 50/批 移动文件至目标目录。"""
        moved = 0
        target = str(target_cid or "0").strip() or "0"
        clean_fids = [str(f) for f in fids if f]
        for batch in chunked(clean_fids, BATCH_LIMIT):
            self._call("fs_move", list(batch), pid=target)
            moved += len(batch)
        return moved

    def start_cloud_extract(self, pickcode: str, output_cid: str, password: str = "") -> dict[str, Any]:
        """先解析压缩包。尚未就绪时只保存续跑所需的提取码和目标目录。"""
        payload = {"pick_code": pickcode}
        if password:
            payload["secret"] = password
        resp = self._call("extract_push", payload)
        status, code, message = _push_status(resp)
        if status == 6:
            raise P115RemoteError("解压密码错误或需要密码", code="990009")
        if status == 4:
            return self._submit_extract_to_dir(pickcode, output_cid)
        if status in (0, 1):
            return {"extract_id": f"push:{pickcode}:{output_cid}", "phase": "push", "raw": resp}
        raise P115RemoteError(message, code=code)

    def _submit_extract_to_dir(self, pickcode: str, output_cid: str) -> dict[str, Any]:
        # 由 SDK 枚举压缩包目录，补齐 paths 和 extract_file[] / extract_dir[]。
        try:
            resp = self._call("extract_file", pickcode, to_pid=output_cid)
        except P115RemoteError as exc:
            if exc.code == "990002":
                raise P115RemoteError(f"{exc}，请检查压缩包内是否有可解压的文件", code=exc.code) from exc
            raise
        data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
        code = _extract_error_code(data) or _extract_error_code(resp)
        message = _extract_error_message(data, "") or _extract_error_message(resp, "")
        if _needs_password(code, message):
            raise P115RemoteError("解压密码错误或需要密码", code="990009")
        extract_id = str(data.get("extract_id") or "").strip()
        if not extract_id:
            raise P115RemoteError(message or "115 未返回解压任务 ID，请检查压缩包内是否有可解压的文件", code=code)
        return {"extract_id": extract_id, "phase": "extract", "raw": resp}

    def poll_cloud_extract(self, extract_id: str) -> dict[str, Any]:
        """轮询云解压状态，标准化返回 `status` (`running` | `completed` | `need_password` | `failed`)。"""
        if str(extract_id).startswith("push:"):
            pickcode, _, output_cid = str(extract_id)[5:].partition(":")
            if not pickcode or not output_cid or ":" in output_cid:
                raise P115RemoteError("云解压解析任务标识无效", code="INVALID_PARAMS")
            resp = self._call("extract_push_progress", {"pick_code": pickcode})
            status, code, message = _push_status(resp)
            if status not in (0, 1, 4):
                return {
                    "status": "need_password" if status == 6 else "failed",
                    "percent": 0,
                    "error_code": code,
                    "error_message": message,
                }
            result = {"status": "running", "percent": 0, "error_code": "", "error_message": ""}
            if status == 4:
                result["next_extract_id"] = self._submit_extract_to_dir(pickcode, output_cid)["extract_id"]
            return result

        resp = self._call("extract_progress", {"extract_id": extract_id})
        data = resp.get("data") if isinstance(resp.get("data"), dict) else resp
        percent = int(data.get("percent") or data.get("progress") or 0)
        state = str(data.get("extract_status") or data.get("status") or "").lower()
        err_code = _extract_error_code(data) or _extract_error_code(resp)
        err_msg = _extract_error_message(data, default="") or _extract_error_message(resp, "")
        if percent >= 100 or state in ("success", "completed", "done", "4"):
            return {"status": "completed", "percent": 100, "error_code": "", "error_message": ""}
        if _needs_password(err_code, err_msg):
            return {"status": "need_password", "percent": percent, "error_code": err_code or "990009", "error_message": err_msg or "需要解压密码"}
        if state in ("failed", "error", "2", "3"):
            return {"status": "failed", "percent": percent, "error_code": err_code, "error_message": err_msg or "云解压失败"}
        return {"status": "running", "percent": percent, "error_code": "", "error_message": ""}

    def get_download_url(self, pickcode: str) -> str:
        """获取 115 文件下载直链（用于 Range 预探测与本地 7zzs 兜底下载）。"""
        pc = str(pickcode or "").strip()
        if not pc:
            raise P115RemoteError("缺少 pickcode，无法获取下载直链", code="INVALID_PICKCODE")
        client = self._ensure_client()
        for method_name in ("download_url_web", "download_url"):
            if hasattr(client, method_name):
                try:
                    resp = getattr(client, method_name)(pc)
                except Exception as exc:
                    raise P115RemoteError(f"获取下载直链失败：{exc}", uncertain=True) from exc
                if isinstance(resp, str) and resp.startswith("http"):
                    return resp
                if isinstance(resp, dict):
                    url = str(resp.get("url") or (resp.get("data") or {}).get("url") or "")
                    if url.startswith("http"):
                        return url
                return str(resp or "")
        raise P115RemoteError("p115client 不支持 download_url_web / download_url", code="METHOD_MISSING")

    def upload_file(self, local_path: str, target_cid: str, file_name: str = "") -> dict[str, Any]:
        """上传本地文件至 115 指定目录（用于本地 7zzs 解压回传）。"""
        kwargs: dict[str, Any] = {"pid": str(target_cid or "0")}
        if file_name:
            kwargs["filename"] = file_name
        return self._call("upload_file", local_path, **kwargs)
