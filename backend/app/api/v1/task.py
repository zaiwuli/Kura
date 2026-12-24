from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.services import offline_service, task_service
from app.core.database import get_db
from app.schemas.task import TaskForm, TaskLogFilter

router = APIRouter()


@router.post('/magnet')
async def import_magnet(request: Request, user=Depends(get_current_user)):
    return await offline_service.import_request(request, user)


@router.get('/')
def list_task(db: Session = Depends(get_db), user: Any = Depends(get_current_user)):
    return task_service.list_task(db)


@router.post('/')
def add_task(task_form: TaskForm, db: Session = Depends(get_db), user: Any = Depends(get_current_user)):
    return task_service.add_task(db, task_form)


@router.put('/')
def update_task(task_form: TaskForm, db: Session = Depends(get_db), user: Any = Depends(get_current_user)):
    return task_service.update_task(db, task_form)


@router.delete('/{task_id}')
def delete_task(task_id, db: Session = Depends(get_db), user: Any = Depends(get_current_user)):
    return task_service.delete_task(db, task_id)


@router.get('/run/{task_id}')
def run_task(task_id, db: Session = Depends(get_db), user: Any = Depends(get_current_user)):
    return task_service.run_task(db, task_id)


@router.get('/running')
def get_running_tasks(user: Any = Depends(get_current_user)):
    return task_service.get_running_tasks()


@router.post('/log/search')
def page_task_log(params: TaskLogFilter, db: Session = Depends(get_db), user: Any = Depends(get_current_user)):
    return task_service.page_task(db, params)


@router.get('/funcs')
def list_func(db: Session = Depends(get_db),user: Any = Depends(get_current_user)):

    return task_service.list_func(db)


@router.get('/browse-dirs')
def browse_dirs(path: str | None = Query(default=None), user: Any = Depends(get_current_user)):
    return task_service.browse_directories(path)
