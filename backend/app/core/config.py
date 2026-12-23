import os
import threading
from pathlib import Path

from pydantic.v1 import BaseSettings

root_path = '/' if os.environ.get('DOCKER_ENV') else os.path.dirname(Path(__file__).resolve().parent.parent)
data_path = os.path.join(root_path, 'data')
env_path = os.path.join(data_path, 'app.env')


class Settings(BaseSettings):
    DATABASE_URL: str | None = None
    PROXY: str | None = None
    FLARE_SOLVERR_URL: str | None = None
    JAVDB_API_HOST: str | None = None
    JAVDB_WEB_HOST: str | None = None
    LIBRARY_MOSTWANTED_FALLBACK_URL: str | None = None
    METATUBE_URL: str | None = None
    METATUBE_TOKEN: str | None = None
    POSTGRES_HOST: str | None = None
    POSTGRES_PORT: str | None = None
    POSTGRES_USER: str | None = None
    POSTGRES_PASSWORD: str | None = None
    POSTGRES_DB: str | None = None

    class Config:
        env_file = os.path.join(env_path)


class ConfigManager:
    config_key = 'SystemConfig'

    def __init__(self):
        self._settings = Settings()
        self._lock = threading.Lock()

    def get(self) -> Settings:
        return self._settings

    def reload(self, data):
        with self._lock:
            payload = dict(data or {})
            self._settings = Settings(**payload)


config_manager = ConfigManager()
