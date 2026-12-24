from fastapi import APIRouter, Depends, Request

from app.api.deps import get_current_user
from app.api.services import offline_service

router = APIRouter()


@router.post('/import')
async def import_links(request: Request, user=Depends(get_current_user)):
    return await offline_service.import_request(request, user)
