"""AVdb Sidecar HTTP 控制器。

负责 Kura 与内网 AVdb 容器（leolitaly/avdb:latest）的自动交互：
- 探测初始化状态（GET /api/v1/users/initialized）
- 首次启动自动创建托管管理员（POST /api/v1/users/）
- 登录获取 Bearer JWT（POST /api/v1/users/login）
- 下发代理等运行配置（PATCH /api/v1/config/SystemConfig）
- 触发上游资源库在线更新（POST /api/v1/database/articles/online/update）
- 轮询更新任务状态直到完成（GET /api/v1/database/articles/online/update-status）
"""

from __future__ import annotations

import ipaddress
import secrets
import time
from typing import Any
from urllib.parse import urlparse

import requests

from app.utils.log import logger

DEFAULT_MANAGED_USERNAME = "kura_sync"
DEFAULT_HTTP_TIMEOUT = 20
DEFAULT_POLL_INTERVAL = 3.0
DEFAULT_POLL_TIMEOUT = 300


class AvdbClientError(RuntimeError):
    """AVdb Sidecar API 交互异常。"""


def _is_internal_host(url: str) -> bool:
    """判断目标地址是否为容器内网或本机地址，若是则绕过系统 HTTP_PROXY。"""
    parsed = urlparse(str(url or "").strip())
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return True
    if host in {"localhost", "avdb", "kura-avdb"} or "." not in host:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return False


def _extract_error_message(resp: requests.Response, payload: Any) -> str:
    if isinstance(payload, dict):
        msg = payload.get("message") or payload.get("detail") or payload.get("error")
        if msg:
            return str(msg)
    text = (resp.text or "").strip()
    if text:
        return text[:200]
    return f"HTTP {resp.status_code}"


class AvdbClient:
    """轻量级 AVdb HTTP 客户端。"""

    def __init__(self, base_url: str, timeout: int = DEFAULT_HTTP_TIMEOUT):
        cleaned = str(base_url or "").strip().rstrip("/")
        if not cleaned:
            raise AvdbClientError("AVdb API 地址未配置")
        if not cleaned.startswith(("http://", "https://")):
            cleaned = f"http://{cleaned}"
        self.base_url = cleaned
        self.timeout = max(5, int(timeout or DEFAULT_HTTP_TIMEOUT))
        self.session = requests.Session()
        if _is_internal_host(self.base_url):
            self.session.trust_env = False

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> AvdbClient:
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def _auth_headers(self, token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    def _parse_json(self, resp: requests.Response) -> dict[str, Any]:
        try:
            data = resp.json()
            return data if isinstance(data, dict) else {"data": data}
        except ValueError:
            return {}

    def check_initialized(self) -> bool:
        """检查 AVdb 是否已完成管理员初始化。"""
        try:
            resp = self.session.get(
                self._url("/api/v1/users/initialized"),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise AvdbClientError(f"无法连接 AVdb ({self.base_url}): {exc}") from exc

        payload = self._parse_json(resp)
        if not resp.ok or (payload.get("code") not in (None, 0)):
            raise AvdbClientError(
                f"查询 AVdb 初始化状态失败: {_extract_error_message(resp, payload)}"
            )
        data = payload.get("data")
        if isinstance(data, dict) and "initialized" in data:
            return bool(data["initialized"])
        return bool(data)

    def bootstrap_admin(self, username: str, password: str) -> None:
        """在全新 AVdb 实例上创建首个管理员账号（兼容 query 与 JSON 传参）。"""
        url = self._url("/api/v1/users/")
        try:
            resp = self.session.post(
                url,
                params={"username": username, "password": password},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise AvdbClientError(f"初始化 AVdb 管理员请求失败: {exc}") from exc

        payload = self._parse_json(resp)
        if resp.status_code in (400, 422):
            # 兜底兼容 JSON body 传参（如 Go 版接口改用 JSON 绑定）
            try:
                resp = self.session.post(
                    url,
                    json={"username": username, "password": password},
                    timeout=self.timeout,
                )
                payload = self._parse_json(resp)
            except requests.RequestException as exc:
                raise AvdbClientError(f"初始化 AVdb 管理员请求失败: {exc}") from exc

        if not resp.ok or (payload.get("code") not in (None, 0)):
            raise AvdbClientError(
                f"初始化 AVdb 管理员失败: {_extract_error_message(resp, payload)}"
            )

    def login(self, username: str, password: str) -> str:
        """登录 AVdb 并返回 Bearer access_token。"""
        url = self._url("/api/v1/users/login")
        try:
            resp = self.session.post(
                url,
                data={"username": username, "password": password},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise AvdbClientError(f"登录 AVdb 请求失败: {exc}") from exc

        payload = self._parse_json(resp)
        if resp.status_code in (400, 415, 422):
            try:
                resp = self.session.post(
                    url,
                    json={"username": username, "password": password},
                    timeout=self.timeout,
                )
                payload = self._parse_json(resp)
            except requests.RequestException as exc:
                raise AvdbClientError(f"登录 AVdb 请求失败: {exc}") from exc

        if not resp.ok or (payload.get("code") not in (None, 0)):
            raise AvdbClientError(
                f"登录 AVdb 失败: {_extract_error_message(resp, payload)}"
            )
        data = payload.get("data") or {}
        if isinstance(data, dict) and data.get("requires_2fa"):
            raise AvdbClientError("目标 AVdb 账号开启了 2FA，不支持 Kura 自动登录")
        token = str(data.get("access_token") or "").strip() if isinstance(data, dict) else ""
        if not token:
            raise AvdbClientError("AVdb 登录响应未返回 access_token")
        return token

    def ensure_authenticated(
        self,
        username: str = "",
        password: str = "",
    ) -> tuple[str, dict[str, Any] | None]:
        """确保已认证：未初始化时自动创建托管账号并登录。

        返回 (access_token, newly_created_credentials_or_None)。
        """
        initialized = self.check_initialized()
        if not initialized:
            new_user = (username or "").strip() or DEFAULT_MANAGED_USERNAME
            new_pass = (password or "").strip() or f"Kura_{secrets.token_urlsafe(16)}"
            logger.info(f"检测到全新 AVdb 实例，正在自动初始化托管账号 | username={new_user}")
            self.bootstrap_admin(new_user, new_pass)
            token = self.login(new_user, new_pass)
            return token, {
                "username": new_user,
                "password": new_pass,
                "auto_managed": True,
            }

        clean_user = (username or "").strip()
        clean_pass = (password or "").strip()
        if not clean_pass:
            raise AvdbClientError(
                "AVdb 已初始化但 Kura 未保存登录凭证，请在「设置 → 系统 → AVdb 同步引擎」中填写已有 AVdb 账号密码"
            )
        token = self.login(clean_user, clean_pass)
        return token, None

    def sync_runtime_settings(
        self,
        token: str,
        *,
        proxy_url: str | None = None,
        github_token: str | None = None,
        trawl_url: str | None = None,
        silence_sidecar_extras: bool = False,
        auto_ota_enabled: bool | None = None,
    ) -> list[str]:
        """向 AVdb 同步必要运行配置（如代理、GitHub Token、TRAWL、自动 OTA）；失败仅记录告警不中断主流程。"""
        warnings: list[str] = []
        headers = self._auth_headers(token)

        system_config_patch: dict[str, Any] = {}
        if proxy_url is not None:
            system_config_patch["PROXY"] = str(proxy_url).strip()
        if github_token is not None:
            system_config_patch["GITHUB_API_TOKEN"] = str(github_token).strip()
        if trawl_url is not None:
            system_config_patch["TRAWL_URL"] = str(trawl_url).strip()
            system_config_patch["CF_BYPASS_PROVIDER"] = "trawl"

        if system_config_patch:
            try:
                resp = self.session.patch(
                    self._url("/api/v1/config/SystemConfig"),
                    json=system_config_patch,
                    headers=headers,
                    timeout=self.timeout,
                )
                payload = self._parse_json(resp)
                if not resp.ok or (payload.get("code") not in (None, 0)):
                    warnings.append(
                        f"同步系统配置到 AVdb 失败: {_extract_error_message(resp, payload)}"
                    )
            except requests.RequestException as exc:
                warnings.append(f"同步系统配置到 AVdb 异常: {exc}")

        if auto_ota_enabled is not None:
            try:
                self.session.patch(
                    self._url("/api/v1/config/System.FrontendAutoUpdate"),
                    json={"enabled": bool(auto_ota_enabled)},
                    headers=headers,
                    timeout=self.timeout,
                )
            except requests.RequestException:
                pass

        if silence_sidecar_extras:
            # 仅对 Kura 自动托管的全新 Sidecar 关闭多余通知与重复任务
            extra_patches = (
                ("Notification.telegram", {"enable": False}),
                ("Notification.bark", {"enable": False}),
                ("Database.AutoUpdateActorMapping", {"enabled": False}),
            )
            for key, body in extra_patches:
                try:
                    self.session.patch(
                        self._url(f"/api/v1/config/{key}"),
                        json=body,
                        headers=headers,
                        timeout=self.timeout,
                    )
                except requests.RequestException:
                    pass

        for item in warnings:
            logger.warning(item)
        return warnings

    def check_ota_update(self, token: str) -> dict[str, Any]:
        """检查 AVdb 是否有可用的应用内 OTA 更新。"""
        try:
            resp = self.session.post(
                self._url("/api/v1/config/frontend-upgrade/check"),
                headers=self._auth_headers(token),
                timeout=max(self.timeout, 30),
            )
        except requests.RequestException as exc:
            raise AvdbClientError(f"检查 AVdb OTA 更新失败: {exc}") from exc

        payload = self._parse_json(resp)
        if not resp.ok or (payload.get("code") not in (None, 0)):
            raise AvdbClientError(
                f"检查 AVdb OTA 更新被拒绝: {_extract_error_message(resp, payload)}"
            )
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        current_ver = str(
            data.get("current_version") or data.get("version") or ""
        ).strip()
        latest_ver = str(
            data.get("latest_version") or data.get("target_version") or ""
        ).strip()
        action = str(data.get("action") or "").strip().lower()
        requires_image = (
            action == "image_update_required"
            or bool(data.get("requires_image_update"))
        )
        has_update = bool(
            data.get("has_update")
            or data.get("update_available")
            or data.get("available")
            or (latest_ver and current_ver and latest_ver != current_ver)
        )
        can_apply = bool(has_update and not requires_image and not data.get("update_error"))
        msg = str(
            data.get("update_error")
            or payload.get("message")
            or ("发现新版本可升级" if has_update else "当前已是最新版本")
        ).strip()
        return {
            "checked": True,
            "has_update": has_update,
            "can_apply": can_apply,
            "requires_image_update": requires_image,
            "current_version": current_ver,
            "latest_version": latest_ver,
            "message": msg,
            "raw": data,
        }

    def apply_ota_update(self, token: str) -> dict[str, Any]:
        """触发 AVdb 立即应用内 OTA 更新。"""
        try:
            resp = self.session.post(
                self._url("/api/v1/config/frontend-upgrade/apply"),
                headers=self._auth_headers(token),
                timeout=max(self.timeout, 30),
            )
        except requests.RequestException as exc:
            raise AvdbClientError(f"触发 AVdb OTA 更新失败: {exc}") from exc

        payload = self._parse_json(resp)
        if not resp.ok or (payload.get("code") not in (None, 0)):
            raise AvdbClientError(
                f"应用 AVdb OTA 更新被拒绝: {_extract_error_message(resp, payload)}"
            )
        return {
            "applied": True,
            "message": str(payload.get("message") or "已触发 AVdb 应用内 OTA 更新"),
        }

    def wait_until_ready(
        self,
        *,
        timeout_seconds: int = 90,
        poll_interval: float = 3.0,
    ) -> bool:
        """等待 AVdb OTA 重启完成后重新就绪。"""
        deadline = time.monotonic() + max(10, int(timeout_seconds or 90))
        interval = max(1.0, float(poll_interval or 3.0))
        time.sleep(min(interval, 3.0))
        while time.monotonic() < deadline:
            try:
                self.check_initialized()
                return True
            except AvdbClientError:
                time.sleep(interval)
        return False

    def check_and_apply_ota(
        self,
        token: str,
        *,
        wait_restart: bool = True,
        restart_timeout: int = 90,
    ) -> dict[str, Any]:
        """检查 AVdb OTA，如有可用更新则自动应用并等待服务恢复。"""
        check_info = self.check_ota_update(token)
        result = {
            **check_info,
            "applied": False,
            "restarted": False,
        }
        if not check_info.get("can_apply"):
            return result

        logger.info(
            f"发现 AVdb 新版本，正在自动触发应用内 OTA | current={check_info.get('current_version')}, latest={check_info.get('latest_version')}"
        )
        apply_info = self.apply_ota_update(token)
        result["applied"] = True
        result["message"] = apply_info.get("message") or result["message"]
        if wait_restart:
            restarted = self.wait_until_ready(timeout_seconds=restart_timeout)
            result["restarted"] = restarted
            if restarted:
                result["message"] = (
                    f"AVdb OTA 更新已应用并重启恢复（{check_info.get('current_version') or '?'} → {check_info.get('latest_version') or 'latest'}）"
                )
            else:
                result["message"] = "AVdb OTA 更新已触发，等待重启恢复超时（后台仍可能正在更新）"
        return result

    def trigger_online_update(
        self,
        token: str,
        *,
        websites: list[str],
        force: bool = False,
    ) -> dict[str, Any]:
        """触发 AVdb 拉取上游在线资源库。"""
        params: dict[str, str] = {
            "force": "true" if force else "false",
            "scope": "all",
        }
        if websites:
            params["websites"] = ",".join(websites)

        try:
            resp = self.session.post(
                self._url("/api/v1/database/articles/online/update"),
                params=params,
                headers=self._auth_headers(token),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise AvdbClientError(f"触发 AVdb 在线更新失败: {exc}") from exc

        payload = self._parse_json(resp)
        code = payload.get("code")
        msg = _extract_error_message(resp, payload)
        if resp.ok and code in (None, 0):
            return {"started": True, "already_running": False, "message": msg}
        if resp.ok and code == 1 and "运行中" in msg:
            return {"started": False, "already_running": True, "message": msg}
        raise AvdbClientError(f"触发 AVdb 在线更新被拒绝: {msg}")

    def get_update_status(self, token: str) -> dict[str, Any]:
        """查询 AVdb 在线更新任务状态。"""
        try:
            resp = self.session.get(
                self._url("/api/v1/database/articles/online/update-status"),
                headers=self._auth_headers(token),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise AvdbClientError(f"查询 AVdb 更新状态失败: {exc}") from exc

        payload = self._parse_json(resp)
        if not resp.ok or (payload.get("code") not in (None, 0)):
            raise AvdbClientError(
                f"查询 AVdb 更新状态失败: {_extract_error_message(resp, payload)}"
            )
        data = payload.get("data")
        return data if isinstance(data, dict) else {}

    def wait_for_update_completion(
        self,
        token: str,
        *,
        timeout_seconds: int = DEFAULT_POLL_TIMEOUT,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
    ) -> dict[str, Any]:
        """轮询 AVdb 更新任务直至结束或超时。"""
        deadline = time.monotonic() + max(15, int(timeout_seconds or DEFAULT_POLL_TIMEOUT))
        interval = max(1.0, float(poll_interval or DEFAULT_POLL_INTERVAL))
        last_phase = ""
        last_status: dict[str, Any] = {}

        while True:
            status = self.get_update_status(token)
            last_status = status
            running = bool(status.get("running"))
            done = bool(status.get("done"))
            phase = str(status.get("phase") or "")
            msg = str(status.get("msg") or status.get("message") or "")
            err = str(status.get("error") or "")

            if phase and phase != last_phase:
                logger.info(
                    f"AVdb 远端同步进度 | phase={phase}, progress={status.get('progress')}/{status.get('total')}, msg={msg}"
                )
                last_phase = phase

            if not running or done:
                return {
                    "completed": True,
                    "timed_out": False,
                    "error": err,
                    "phase": phase,
                    "message": msg,
                    "status": status,
                }

            if time.monotonic() >= deadline:
                return {
                    "completed": False,
                    "timed_out": True,
                    "error": f"等待 AVdb 远端更新超时（>{timeout_seconds}s）",
                    "phase": phase,
                    "message": msg,
                    "status": last_status,
                }
            time.sleep(interval)

    def get_r18_status(self, token: str) -> dict[str, Any]:
        """查询 AVdb 本地 R18.dev 封面库导入状态。"""
        try:
            resp = self.session.get(
                self._url("/api/v1/r18/dump/status"),
                headers=self._auth_headers(token),
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise AvdbClientError(f"查询 AVdb R18 状态失败: {exc}") from exc

        payload = self._parse_json(resp)
        if not resp.ok or (payload.get("code") not in (None, 0)):
            raise AvdbClientError(
                f"查询 AVdb R18 状态被拒绝: {_extract_error_message(resp, payload)}"
            )
        data = payload.get("data")
        return data if isinstance(data, dict) else {}

    def trigger_r18_sync(self, token: str) -> dict[str, Any]:
        """按 AVdb 当前 R18 库状态自动选择增量更新或首次全量导入。"""
        status = {}
        try:
            status = self.get_r18_status(token)
        except AvdbClientError:
            status = {}

        total_rows = int(
            status.get("total_videos")
            or status.get("total_rows")
            or status.get("count")
            or 0
        )
        has_dump = bool(total_rows > 0 or status.get("imported") or status.get("dump_version"))
        endpoint = "/api/v1/r18/update-source/apply" if has_dump else "/api/v1/r18/dump/import"
        mode = "incremental" if has_dump else "dump_import"

        try:
            resp = self.session.post(
                self._url(endpoint),
                headers=self._auth_headers(token),
                timeout=max(self.timeout, 30),
            )
        except requests.RequestException as exc:
            raise AvdbClientError(f"触发 AVdb R18 库同步失败: {exc}") from exc

        payload = self._parse_json(resp)
        msg = _extract_error_message(resp, payload)
        if resp.ok and payload.get("code") in (None, 0):
            return {
                "triggered": True,
                "mode": mode,
                "message": msg or ("已触发 R18 增量更新" if has_dump else "已启动 R18 全量封面库导入"),
                "data": payload.get("data"),
            }
        if resp.ok and payload.get("code") == 1 and "运行" in msg:
            return {
                "triggered": False,
                "already_running": True,
                "mode": mode,
                "message": msg,
                "data": payload.get("data"),
            }
        raise AvdbClientError(f"触发 AVdb R18 库同步被拒绝: {msg}")

    def clear_all_articles(self, token: str) -> dict[str, Any]:
        """清空 AVdb 临时 article 表（保留版本水位与 r18_video 封面库）。"""
        try:
            resp = self.session.delete(
                self._url("/api/v1/database/articles"),
                headers=self._auth_headers(token),
                timeout=max(self.timeout, 30),
            )
        except requests.RequestException as exc:
            raise AvdbClientError(f"清空 AVdb 临时文章表请求失败: {exc}") from exc

        payload = self._parse_json(resp)
        if not resp.ok or (payload.get("code") not in (None, 0)):
            raise AvdbClientError(
                f"清空 AVdb 临时文章表被拒绝: {_extract_error_message(resp, payload)}"
            )
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        return {
            "cleared": True,
            "deleted": int(data.get("deleted") or 0),
            "message": str(payload.get("message") or "AVdb 临时文章表已清空"),
        }
