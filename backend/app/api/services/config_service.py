import json

from sqlalchemy.orm import Session

from app.core.config import config_manager
from app.enums import DownloadClientEnum, PusherEnum, StorageEnum, SystemConfigEnum
from app.api.services import subscribe_preference_service
from app.models import Config
from app.modules.downloadclient.manager import downloadManager
from app.modules.notification.manager import pushManager
from app.modules.p115_extract.adapter.gateway import p115Gateway
from app.schemas.config import JsonPayload
from app.schemas.response import success


def save_option(json_payload: JsonPayload, db: Session):
    key = json_payload.key
    payload = json_payload.payload
    if key == SystemConfigEnum.SUBSCRIBE_PREFERENCE_CONFIG.value:
        payload = subscribe_preference_service.normalize_subscribe_preference_config(payload)
    config = db.query(Config).filter(Config.key == key).first()
    if config is None:
        config = Config()
        config.key = key
        config.content = json.dumps(payload)
        db.add(config)
    else:
        config.content = json.dumps(payload)

    if json_payload.key in [item.value for item in DownloadClientEnum]:
        downloadManager.reload(json_payload.key, payload)
    if json_payload.key in [item.value for item in PusherEnum]:
        pushManager.reload(json_payload.key, payload)
    if json_payload.key == SystemConfigEnum.SYSTEM_CONFIG.value:
        config_manager.reload(payload)
    if json_payload.key == StorageEnum.P115.value:
        p115Gateway.reload(payload)
    return success()


def get_option(key, db: Session):
    config = db.query(Config).filter(Config.key == key).first()
    if config:
        data = json.loads(str(config.content))
        if key == SystemConfigEnum.SUBSCRIBE_PREFERENCE_CONFIG.value:
            data = subscribe_preference_service.normalize_subscribe_preference_config(data)
        return success(data)
    return success()


def delete_option(key, db: Session):
    config = db.query(Config).filter(Config.key == key).first()
    if config:
        db.delete(config)
    if key in [item.value for item in DownloadClientEnum]:
        downloadManager.reload(key, {})
    if key in [item.value for item in PusherEnum]:
        pushManager.reload(key, {})
    if key == SystemConfigEnum.SYSTEM_CONFIG.value:
        config_manager.reload({})
    if key == StorageEnum.P115.value:
        p115Gateway.reload({})
    return success()


def list_all_downloader(db: Session):
    configs = db.query(Config).filter(Config.key.ilike('Downloader.%')).all()
    downloaders = []
    for config in configs:
        content = config.content
        downloader = json.loads(str(content))
        if downloader.get("save_paths"):
            downloader['id'] = config.key.replace('Downloader.', '')
            downloaders.append(downloader)
    return success(downloaders)
