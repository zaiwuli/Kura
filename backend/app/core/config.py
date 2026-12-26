import os
import threading
from pathlib import Path

from pydantic.v1 import BaseSettings

root_path = '/' if os.environ.get('DOCKER_ENV') else os.path.dirname(Path(__file__).resolve().parent.parent)
data_path = os.path.join(root_path, 'data')
env_path = os.path.join(data_path, 'app.env')

# 兼容历史系统配置键，加载时自动迁移为 TRAWL_URL
LEGACY_TRAWL_URL_KEYS = ('FLARE_SOLVERR_URL',)


def normalize_system_config_payload(data) -> dict:
    payload = dict(data) if isinstance(data, dict) else {}
    trawl_url = payload.get('TRAWL_URL')
    if not str(trawl_url or '').strip():
        for legacy_key in LEGACY_TRAWL_URL_KEYS:
            legacy_value = payload.get(legacy_key)
            if legacy_value is not None and str(legacy_value).strip():
                payload['TRAWL_URL'] = str(legacy_value).strip()
                break
    for legacy_key in LEGACY_TRAWL_URL_KEYS:
        payload.pop(legacy_key, None)
    if 'TRAWL_URL' in payload and payload['TRAWL_URL'] is not None:
        payload['TRAWL_URL'] = str(payload['TRAWL_URL']).strip()
    return payload


class Settings(BaseSettings):
    DATABASE_URL: str | None = None
    PROXY: str | None = None
    TRAWL_URL: str | None = None
    JAVDB_API_HOST: str | None = None
    JAVDB_WEB_HOST: str | None = None
    LIBRARY_MOSTWANTED_FALLBACK_URL: str | None = None
    POSTGRES_HOST: str | None = None
    POSTGRES_PORT: str | None = None
    POSTGRES_USER: str | None = None
    POSTGRES_PASSWORD: str | None = None
    POSTGRES_DB: str | None = None

    class Config:
        env_file = os.path.join(env_path)
        extra = 'ignore'


class ConfigManager:
    config_key = 'SystemConfig'

    def __init__(self):
        legacy_env_url = str(os.environ.get('FLARE_SOLVERR_URL') or '').strip()
        if legacy_env_url and not str(os.environ.get('TRAWL_URL') or '').strip():
            os.environ['TRAWL_URL'] = legacy_env_url
        self._settings = Settings()
        self._lock = threading.Lock()

    def get(self) -> Settings:
        return self._settings

    def reload(self, data):
        with self._lock:
            payload = normalize_system_config_payload(data)
            self._settings = Settings(**payload)


config_manager = ConfigManager()
