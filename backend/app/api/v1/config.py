from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.services import avdb_sidecar_service, config_service
from app.core.database import get_db
from app.models import User
from app.modules.crawler import metatube
from app.schemas.config import JsonPayload
from app.schemas.response import error, success

router = APIRouter()


class MetaTubeTestPayload(BaseModel):
    url: str | None = None
    token: str | None = None


class AvdbSidecarPayload(BaseModel):
    api_url: str | None = None
    db_url: str | None = None
    trigger_remote_update: bool | None = None
    auto_ota_enabled: bool | None = None
    r18_cover_enabled: bool | None = None
    sync_proxy: bool | None = None
    proxy_override: str | None = None
    websites: list[str] | None = None
    lookback_hours: int | None = None
    poll_timeout_seconds: int | None = None
    username: str | None = None
    password: str | None = None
    clear_password: bool | None = None


@router.get('/avdb-sidecar')
def get_avdb_sidecar_config(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return avdb_sidecar_service.get_sidecar_config(db)


@router.post('/avdb-sidecar')
def save_avdb_sidecar_config(
    payload: AvdbSidecarPayload,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return avdb_sidecar_service.save_sidecar_config(db, payload.model_dump(exclude_unset=True))


@router.post('/avdb-sidecar/test')
def test_avdb_sidecar_config(
    payload: AvdbSidecarPayload | None = Body(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    override = payload.model_dump(exclude_unset=True) if payload else {}
    return avdb_sidecar_service.test_and_bootstrap_sidecar(db, override=override)


@router.post('/avdb-sidecar/ota')
def trigger_avdb_sidecar_ota(
    payload: AvdbSidecarPayload | None = Body(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    override = payload.model_dump(exclude_unset=True) if payload else {}
    return avdb_sidecar_service.trigger_avdb_ota(db, override=override)


@router.post('/avdb-sidecar/r18-sync')
def trigger_avdb_sidecar_r18_sync(
    payload: AvdbSidecarPayload | None = Body(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    override = payload.model_dump(exclude_unset=True) if payload else {}
    return avdb_sidecar_service.trigger_avdb_r18_sync(db, override=override)


@router.post('/metatube/test')
def test_metatube_connection(
    payload: MetaTubeTestPayload | None = Body(default=None),
    user: User = Depends(get_current_user),
):
    body = payload or MetaTubeTestPayload()
    ok, data, message = metatube.test_connection(url=body.url, token=body.token)
    if ok:
        return success(data, message=message)
    return error(message)


@router.get("/{key}")
def list_option(key: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    if key == 'downloaders':
        return config_service.list_all_downloader(db)
    return config_service.get_option(key, db)


@router.post('/')
def save_option(payload: JsonPayload, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return config_service.save_option(payload, db)


@router.delete("/{key}")
def clear_config(key: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return config_service.delete_option(key, db)


