from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session
from starlette.responses import PlainTextResponse

from app.core.database import get_db
from app.modules.wecom_bot.manager import handle_callback_message, verify_callback_url

router = APIRouter()


@router.get('/message')
def verify_message(msg_signature: str, timestamp: str, nonce: str, echostr: str, db: Session = Depends(get_db)):
    return PlainTextResponse(verify_callback_url(msg_signature, timestamp, nonce, echostr, db))


@router.post('/message')
async def receive_message(request: Request, msg_signature: str, timestamp: str, nonce: str, db: Session = Depends(get_db)):
    xml_data = await request.body()
    return handle_callback_message(msg_signature, timestamp, nonce, xml_data, db)
