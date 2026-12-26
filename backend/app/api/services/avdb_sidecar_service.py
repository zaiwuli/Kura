"""AVdb Sidecar 引擎配置与一键初始化/测试服务。"""

from __future__ import annotations

import json
import os
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import config_manager
from app.core.secret_box import decrypt_secret, encrypt_secret, is_encrypted_secret
from app.enums import SystemConfigEnum
from app.models.config import Config
from app.modules.avdb_client import AvdbClient, AvdbClientError
from app.scheduler.avdb_sync_scheduler import (
    DEFAULT_AVDB_DATA_DIR,
    DEFAULT_LOOKBACK_HOURS,
    DEFAULT_POLL_TIMEOUT_SECONDS,
    DEFAULT_WEBSITES,
    OTA_WATERMARK_KEY,
    AvdbSyncError,
    probe_avdb_db_stats,
)
from app.schemas.response import error, success
from app.utils.log import logger

_CONFIG_KEY = SystemConfigEnum.AVDB_SIDECAR_CONFIG.value


def _load_raw(db: Session) -> dict[str, Any]:
    cfg = db.query(Config).filter(Config.key == _CONFIG_KEY).first()
    if not cfg or not cfg.content:
        return {}
    try:
        data = json.loads(str(cfg.content))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _save_raw(db: Session, data: dict[str, Any]) -> None:
    serialized = json.dumps(data, ensure_ascii=False)
    cfg = db.query(Config).filter(Config.key == _CONFIG_KEY).first()
    if cfg is None:
        db.add(Config(key=_CONFIG_KEY, content=serialized))
    else:
        cfg.content = serialized
    db.flush()


def _decrypt_password(raw_password: str) -> str:
    text_val = str(raw_password or "").strip()
    if not text_val:
        return ""
    if is_encrypted_secret(text_val):
        try:
            return decrypt_secret(text_val)
        except Exception as exc:
            logger.warning(f"解密 AVdb 密码失败: {exc}")
            return ""
    return text_val


def _normalize_websites(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return list(DEFAULT_WEBSITES)
    cleaned = [str(item).strip().lower() for item in raw if str(item).strip()]
    return list(dict.fromkeys(cleaned)) or list(DEFAULT_WEBSITES)


def _resolve_trawl_url() -> str | None:
    raw = getattr(config_manager.get(), "TRAWL_URL", None)
    if raw is None:
        return None
    cleaned = str(raw).strip()
    return cleaned or None


def _load_ota_state(db: Session) -> dict[str, Any]:
    cfg = db.query(Config).filter(Config.key == OTA_WATERMARK_KEY).first()
    if not cfg or not cfg.content:
        return {}
    try:
        data = json.loads(str(cfg.content))
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def _save_ota_state(db: Session, ota_result: dict[str, Any]) -> None:
    from datetime import datetime, timezone

    serialized = json.dumps(
        {
            "last_checked_at": datetime.now(timezone.utc).isoformat(),
            "current_version": str(ota_result.get("current_version") or ""),
            "latest_version": str(ota_result.get("latest_version") or ""),
            "applied": bool(ota_result.get("applied")),
            "message": str(ota_result.get("message") or ""),
        },
        ensure_ascii=False,
    )
    cfg = db.query(Config).filter(Config.key == OTA_WATERMARK_KEY).first()
    if cfg is None:
        db.add(Config(key=OTA_WATERMARK_KEY, content=serialized))
    else:
        cfg.content = serialized
    db.flush()


def _format_for_client(raw: dict[str, Any], ota_state: dict[str, Any] | None = None) -> dict[str, Any]:
    env_api_url = str(os.environ.get("AVDB_API_URL") or "").strip()
    env_db_url = str(os.environ.get("AVDB_DATABASE_URL") or "").strip()
    env_data_dir = str(os.environ.get("AVDB_DATA_DIR") or DEFAULT_AVDB_DATA_DIR).strip()

    api_url = str(raw.get("api_url") or "").strip()
    db_url = str(raw.get("db_url") or "").strip()
    has_password = bool(str(raw.get("password") or "").strip())
    ota = ota_state or {}

    return {
        "api_url": api_url,
        "db_url": db_url,
        "trigger_remote_update": bool(raw.get("trigger_remote_update", True)),
        "auto_ota_enabled": bool(raw.get("auto_ota_enabled", True)),
        "r18_cover_enabled": bool(raw.get("r18_cover_enabled", True)),
        "clear_avdb_articles_after_sync": bool(raw.get("clear_avdb_articles_after_sync", True)),
        "sync_proxy": bool(raw.get("sync_proxy", True)),
        "proxy_override": str(raw.get("proxy_override") or "").strip(),
        "github_token": str(raw.get("github_token") or "").strip(),
        "websites": _normalize_websites(raw.get("websites")),
        "lookback_hours": max(1, int(raw.get("lookback_hours") or DEFAULT_LOOKBACK_HOURS)),
        "poll_timeout_seconds": max(
            15,
            int(raw.get("poll_timeout_seconds") or DEFAULT_POLL_TIMEOUT_SECONDS),
        ),
        "username": str(raw.get("username") or "").strip(),
        "password": "",
        "has_password": has_password,
        "auto_managed": bool(raw.get("auto_managed", False)),
        "effective_api_url": api_url or env_api_url,
        "effective_db_hint": db_url or env_db_url or f"自动探测 ({env_data_dir})",
        "last_ota_checked_at": str(ota.get("last_checked_at") or ""),
        "last_ota_version": str(ota.get("latest_version") or ota.get("current_version") or ""),
    }


def get_sidecar_config(db: Session) -> dict[str, Any]:
    raw = _load_raw(db)
    return success(_format_for_client(raw, _load_ota_state(db)))


def get_sidecar_credentials(db: Session) -> dict[str, Any]:
    """返回 AVdb 托管账号明文凭证（仅供登录用户在设置页查看）。

    密码以 AES-256-GCM 加密存储，此处解密后返回；解密失败时返回错误，
    不泄露密文。无已保存密码时返回明确提示。
    """
    raw = _load_raw(db)
    username = str(raw.get("username") or "").strip()
    stored_password = str(raw.get("password") or "").strip()
    auto_managed = bool(raw.get("auto_managed", False))
    if not stored_password:
        return error("尚未保存 AVdb 托管密码，请先执行「测试连接 / 初始化」完成托管")
    if is_encrypted_secret(stored_password):
        try:
            password = decrypt_secret(stored_password)
        except Exception as exc:
            logger.warning(f"解密 AVdb 托管密码失败: {exc}")
            return error("托管密码解密失败，主密钥可能已变更，请重新初始化托管")
    else:
        password = stored_password
    return success(
        {
            "username": username,
            "password": password,
            "auto_managed": auto_managed,
        },
        message="已获取 AVdb 托管凭证",
    )


def save_sidecar_config(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    existing = _load_raw(db)
    updated = dict(existing)

    if "api_url" in payload:
        updated["api_url"] = str(payload.get("api_url") or "").strip()
    if "db_url" in payload:
        updated["db_url"] = str(payload.get("db_url") or "").strip()
    if "trigger_remote_update" in payload:
        updated["trigger_remote_update"] = bool(payload.get("trigger_remote_update"))
    if "auto_ota_enabled" in payload:
        updated["auto_ota_enabled"] = bool(payload.get("auto_ota_enabled"))
    if "r18_cover_enabled" in payload:
        updated["r18_cover_enabled"] = bool(payload.get("r18_cover_enabled"))
    if "clear_avdb_articles_after_sync" in payload:
        updated["clear_avdb_articles_after_sync"] = bool(payload.get("clear_avdb_articles_after_sync"))
    if "sync_proxy" in payload:
        updated["sync_proxy"] = bool(payload.get("sync_proxy"))
    if "proxy_override" in payload:
        updated["proxy_override"] = str(payload.get("proxy_override") or "").strip()
    if "github_token" in payload:
        updated["github_token"] = str(payload.get("github_token") or "").strip()
    if "websites" in payload:
        updated["websites"] = _normalize_websites(payload.get("websites"))
    if "lookback_hours" in payload and payload.get("lookback_hours") is not None:
        updated["lookback_hours"] = max(1, int(payload["lookback_hours"]))
    if "poll_timeout_seconds" in payload and payload.get("poll_timeout_seconds") is not None:
        updated["poll_timeout_seconds"] = max(15, int(payload["poll_timeout_seconds"]))
    if "username" in payload:
        new_username = str(payload.get("username") or "").strip()
        if new_username != str(existing.get("username") or "").strip():
            updated["auto_managed"] = False
        updated["username"] = new_username

    if payload.get("clear_password"):
        updated["password"] = ""
        updated["auto_managed"] = False
    elif "password" in payload and str(payload.get("password") or "").strip():
        updated["password"] = encrypt_secret(str(payload["password"]).strip())
        updated["auto_managed"] = False

    _save_raw(db, updated)
    return success(_format_for_client(updated, _load_ota_state(db)), message="AVdb 同步引擎配置已保存")


def test_and_bootstrap_sidecar(
    db: Session,
    override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """测试 AVdb Sidecar 连接；如为全新未初始化实例则自动创建托管账号并同步代理。"""
    existing = _load_raw(db)
    ov = override or {}

    api_url = (
        str(ov.get("api_url") if ov.get("api_url") is not None else existing.get("api_url") or "").strip()
        or str(os.environ.get("AVDB_API_URL") or "").strip()
    )
    db_url = str(ov.get("db_url") if ov.get("db_url") is not None else existing.get("db_url") or "").strip()
    sync_proxy = bool(
        ov.get("sync_proxy") if ov.get("sync_proxy") is not None else existing.get("sync_proxy", True)
    )
    proxy_override = str(
        ov.get("proxy_override")
        if ov.get("proxy_override") is not None
        else existing.get("proxy_override") or ""
    ).strip()
    username = str(
        ov.get("username") if ov.get("username") is not None else existing.get("username") or ""
    ).strip()
    raw_input_password = str(ov.get("password") or "").strip()
    password = raw_input_password or _decrypt_password(str(existing.get("password") or ""))

    api_status: dict[str, Any] = {
        "connected": False,
        "bootstrapped": False,
        "auto_managed": bool(existing.get("auto_managed", False)),
        "warnings": [],
        "error": "",
    }

    if api_url:
        try:
            with AvdbClient(api_url) as client:
                token, new_creds = client.ensure_authenticated(username=username, password=password)
                if new_creds:
                    existing["username"] = new_creds["username"]
                    existing["password"] = encrypt_secret(new_creds["password"])
                    existing["auto_managed"] = True
                    _save_raw(db, existing)
                    api_status["bootstrapped"] = True
                    api_status["auto_managed"] = True

                proxy_to_sync = None
                if sync_proxy:
                    proxy_to_sync = proxy_override or str(getattr(config_manager.get(), "PROXY", "") or "").strip()
                github_token_to_sync: str | None = None
                if "github_token" in ov and ov.get("github_token") is not None:
                    github_token_to_sync = str(ov.get("github_token") or "").strip()
                elif "github_token" in existing:
                    github_token_to_sync = str(existing.get("github_token") or "").strip()
                auto_ota_enabled = bool(
                    ov.get("auto_ota_enabled")
                    if ov.get("auto_ota_enabled") is not None
                    else existing.get("auto_ota_enabled", True)
                )
                warnings = client.sync_runtime_settings(
                    token,
                    proxy_url=proxy_to_sync,
                    github_token=github_token_to_sync,
                    trawl_url=_resolve_trawl_url(),
                    silence_sidecar_extras=bool(new_creds),
                    auto_ota_enabled=auto_ota_enabled,
                )
                api_status["connected"] = True
                api_status["warnings"] = warnings
        except AvdbClientError as exc:
            api_status["error"] = str(exc)
        except Exception as exc:
            api_status["error"] = f"连接 AVdb 异常: {exc}"
    else:
        api_status["error"] = "未配置 AVdb API 地址（且环境变量 AVDB_API_URL 为空）"

    db_status: dict[str, Any] = {
        "connected": False,
        "db_kind": "",
        "db_target": "",
        "site_counts": {},
        "total_articles": 0,
        "error": "",
    }
    try:
        stats = probe_avdb_db_stats(db_url)
        db_status.update({"connected": True, **stats})
    except (AvdbSyncError, Exception) as exc:
        db_status["error"] = str(exc)

    result_data = {
        "api": api_status,
        "db": db_status,
        "config": _format_for_client(existing, _load_ota_state(db)),
    }

    if api_status["connected"] and db_status["connected"]:
        msg = (
            "已自动初始化 AVdb 托管账号并连接成功"
            if api_status["bootstrapped"]
            else f"AVdb Sidecar 与本地库均连接正常（源库共 {db_status['total_articles']} 条）"
        )
        return success(result_data, message=msg)
    if api_status["connected"]:
        msg = (
            "AVdb API 已连接（自动初始化成功），但尚未检测到本地库文件（请先执行一次同步）"
            if api_status["bootstrapped"]
            else f"AVdb API 连接正常，但本地库暂不可用：{db_status['error']}"
        )
        return success(result_data, message=msg)
    if db_status["connected"]:
        return success(
            result_data,
            message=f"AVdb 本地库可读（共 {db_status['total_articles']} 条），但 API 暂不可用：{api_status['error']}",
        )
    return error(f"AVdb 连接测试失败：API({api_status['error']})；本地库({db_status['error']})")


def trigger_avdb_ota(
    db: Session,
    override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """手动检查并应用 AVdb 应用内 OTA 更新。"""
    existing = _load_raw(db)
    ov = override or {}

    api_url = (
        str(ov.get("api_url") if ov.get("api_url") is not None else existing.get("api_url") or "").strip()
        or str(os.environ.get("AVDB_API_URL") or "").strip()
    )
    if not api_url:
        return error("未配置 AVdb API 地址（且环境变量 AVDB_API_URL 为空）")

    username = str(
        ov.get("username") if ov.get("username") is not None else existing.get("username") or ""
    ).strip()
    raw_input_password = str(ov.get("password") or "").strip()
    password = raw_input_password or _decrypt_password(str(existing.get("password") or ""))

    try:
        with AvdbClient(api_url) as client:
            token, new_creds = client.ensure_authenticated(username=username, password=password)
            if new_creds:
                existing["username"] = new_creds["username"]
                existing["password"] = encrypt_secret(new_creds["password"])
                existing["auto_managed"] = True
                _save_raw(db, existing)

            github_token_to_sync: str | None = None
            if "github_token" in ov and ov.get("github_token") is not None:
                github_token_to_sync = str(ov.get("github_token") or "").strip()
            elif "github_token" in existing:
                github_token_to_sync = str(existing.get("github_token") or "").strip()
            trawl_url_to_sync = _resolve_trawl_url()
            if github_token_to_sync is not None or trawl_url_to_sync is not None:
                client.sync_runtime_settings(
                    token,
                    github_token=github_token_to_sync,
                    trawl_url=trawl_url_to_sync,
                )

            ota_result = client.check_and_apply_ota(token, wait_restart=True)
            _save_ota_state(db, ota_result)
            return success(
                {
                    "ota": ota_result,
                    "config": _format_for_client(existing, _load_ota_state(db)),
                },
                message=str(ota_result.get("message") or "AVdb OTA 检查完成"),
            )
    except AvdbClientError as exc:
        return error(str(exc))
    except Exception as exc:
        return error(f"触发 AVdb OTA 异常: {exc}")


def trigger_avdb_r18_sync(
    db: Session,
    override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """手动触发 AVdb 导入或增量更新 R18.dev 本地封面库。"""
    existing = _load_raw(db)
    ov = override or {}

    api_url = (
        str(ov.get("api_url") if ov.get("api_url") is not None else existing.get("api_url") or "").strip()
        or str(os.environ.get("AVDB_API_URL") or "").strip()
    )
    if not api_url:
        return error("未配置 AVdb API 地址（且环境变量 AVDB_API_URL 为空）")

    username = str(
        ov.get("username") if ov.get("username") is not None else existing.get("username") or ""
    ).strip()
    raw_input_password = str(ov.get("password") or "").strip()
    password = raw_input_password or _decrypt_password(str(existing.get("password") or ""))

    try:
        with AvdbClient(api_url) as client:
            token, new_creds = client.ensure_authenticated(username=username, password=password)
            if new_creds:
                existing["username"] = new_creds["username"]
                existing["password"] = encrypt_secret(new_creds["password"])
                existing["auto_managed"] = True
                _save_raw(db, existing)

            github_token_to_sync: str | None = None
            if "github_token" in ov and ov.get("github_token") is not None:
                github_token_to_sync = str(ov.get("github_token") or "").strip()
            elif "github_token" in existing:
                github_token_to_sync = str(existing.get("github_token") or "").strip()
            trawl_url_to_sync = _resolve_trawl_url()
            if github_token_to_sync is not None or trawl_url_to_sync is not None:
                client.sync_runtime_settings(
                    token,
                    github_token=github_token_to_sync,
                    trawl_url=trawl_url_to_sync,
                )

            r18_result = client.trigger_r18_sync(token)
            return success(
                {
                    "r18": r18_result,
                    "config": _format_for_client(existing, _load_ota_state(db)),
                },
                message=str(r18_result.get("message") or "已触发 AVdb R18 封面库同步"),
            )
    except AvdbClientError as exc:
        return error(str(exc))
    except Exception as exc:
        return error(f"触发 AVdb R18 库同步异常: {exc}")
