from typing import Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy.orm import Session

from app.api.deps import api_key_or_jwt
from app.api.services.page_agent_service import get_page_agent_public_config, proxy_chat_completion
from app.core.database import get_db
from app.schemas.response import success

router = APIRouter(dependencies=[Depends(api_key_or_jwt)])


@router.get('/config')
def get_config(db: Session = Depends(get_db)):
    return success(get_page_agent_public_config(db))


@router.post('/chat/completions')
def chat_completions(payload: dict[str, Any] = Body(...), db: Session = Depends(get_db)):
    return proxy_chat_completion(payload, db)
