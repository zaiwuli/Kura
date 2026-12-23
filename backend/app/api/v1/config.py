from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.services import config_service
from app.core.database import get_db
from app.models import User
from app.modules.crawler import metatube
from app.schemas.config import JsonPayload
from app.schemas.response import error, success

router = APIRouter()


class MetaTubeTestPayload(BaseModel):
    url: str | None = None
    token: str | None = None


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


