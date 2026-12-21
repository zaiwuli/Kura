from typing import Any, Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.services import p115_extract_service
from app.core.database import get_db
from app.models import User

router = APIRouter()


class PasswordCreatePayload(BaseModel):
    password: str


class PeekArchivePayload(BaseModel):
    task_id: Optional[int] = None
    pickcode: Optional[str] = None
    fid: Optional[str] = None
    file_name: Optional[str] = None
    size_bytes: Optional[int] = None


@router.get("/storage")
def get_storage(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return p115_extract_service.get_storage(db)


@router.put("/storage")
def save_storage(
    payload: dict[str, Any],
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return p115_extract_service.save_storage(payload, db)


@router.post("/storage/test")
def test_storage(user: User = Depends(get_current_user)):
    return p115_extract_service.test_storage()


@router.post("/storage/circuit/reset")
def reset_circuit(user: User = Depends(get_current_user)):
    return p115_extract_service.reset_circuit()


@router.get("/folders")
def list_folders(
    cid: str = Query(default="0"),
    user: User = Depends(get_current_user),
):
    return p115_extract_service.list_folders(cid)


@router.get("/storage/cd2-paths")
def list_cd2_paths(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return p115_extract_service.list_cd2_paths(db)


@router.get("/settings")
def get_settings(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return p115_extract_service.get_settings(db)


@router.put("/settings")
def save_settings(
    payload: dict[str, Any],
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return p115_extract_service.save_settings(payload, db)


@router.get("/passwords")
def list_passwords(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return p115_extract_service.list_passwords(db)


@router.post("/passwords")
def add_password(
    payload: PasswordCreatePayload,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return p115_extract_service.add_password(payload.password, db)


@router.delete("/passwords/{idx}")
def delete_password(
    idx: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return p115_extract_service.delete_password(idx, db)


@router.get("/tasks")
def list_tasks(
    status: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return p115_extract_service.list_tasks(db, status=status, page=page, page_size=page_size)


@router.get("/tasks/{task_id}")
def get_task(
    task_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return p115_extract_service.get_task(task_id, db)


@router.post("/tasks/{task_id}/retry")
def retry_task(task_id: int, user: User = Depends(get_current_user)):
    return p115_extract_service.retry_task(task_id)


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: int, user: User = Depends(get_current_user)):
    return p115_extract_service.cancel_task(task_id)


@router.delete("/tasks/{task_id}")
def delete_task(
    task_id: int,
    ignore: bool = Query(default=True),
    user: User = Depends(get_current_user),
):
    return p115_extract_service.delete_task(task_id, ignore=ignore)


@router.post("/tasks/{task_id}/confirm-local")
def confirm_local_task(task_id: int, user: User = Depends(get_current_user)):
    return p115_extract_service.confirm_local_task(task_id)


@router.post("/peek")
def peek_archive(
    payload: PeekArchivePayload,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return p115_extract_service.peek_archive(payload.model_dump(exclude_none=True), db)


@router.post("/scan")
def scan_sources(user: User = Depends(get_current_user)):
    return p115_extract_service.scan_sources()


@router.post("/bark/rotate-key")
def rotate_bark_key(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    return p115_extract_service.rotate_bark_key(db)


@router.post("/bark/{device_key}")
async def bark_webhook_post(
    device_key: str,
    request: Request,
    db: Session = Depends(get_db),
):
    """接收 Bark Webhook POST 请求（空 body 视为 `{}`；非法 JSON 返回 400 中文提示）。"""
    raw_body = await request.body()
    if not raw_body or not raw_body.strip():
        payload: dict[str, Any] = {}
    else:
        try:
            parsed = await request.json()
        except Exception:
            return JSONResponse(
                status_code=400,
                content={"code": 400, "message": "请求体必须为合法 JSON 对象"},
            )
        if not isinstance(parsed, dict):
            return JSONResponse(
                status_code=400,
                content={"code": 400, "message": "请求体必须为 JSON 对象"},
            )
        payload = parsed
    status_code, body = p115_extract_service.handle_bark_webhook(device_key, payload, db)
    if status_code != 200:
        return JSONResponse(status_code=status_code, content=body)
    return body


@router.get("/bark/{device_key}")
def bark_webhook_get(
    device_key: str,
    title: str = Query(default=""),
    body: str = Query(default=""),
    path: str = Query(default=""),
    db: Session = Depends(get_db),
):
    payload: dict[str, Any] = {"title": title, "body": body}
    if path:
        payload["path"] = path
    status_code, resp = p115_extract_service.handle_bark_webhook(device_key, payload, db)
    if status_code != 200:
        return JSONResponse(status_code=status_code, content=resp)
    return resp


@router.get("/handoff/manifests")
def list_handoff_manifests(
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(get_current_user),
):
    return p115_extract_service.list_handoff_manifests(limit=limit)


@router.get("/handoff/manifests/{manifest_id}")
def get_handoff_manifest(
    manifest_id: str,
    user: User = Depends(get_current_user),
):
    return p115_extract_service.get_handoff_manifest(manifest_id)
