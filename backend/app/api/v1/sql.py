from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.api.services import sql_service
from app.core.database import get_db
from app.models import User
from app.schemas.sql import SQLExecuteParam, SQLSchemaSyncParam

router = APIRouter()


@router.post('/execute')
def execute_sql(
    param: SQLExecuteParam,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return sql_service.execute_sql(param, db)


@router.post('/schema-sync')
def sync_schema(
    param: SQLSchemaSyncParam,
    user: User = Depends(get_current_user),
):
    return sql_service.sync_sql_schema(param)


@router.get('/tables')
def list_tables(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return sql_service.list_tables(db)


@router.delete('/tables/{table_name}')
def drop_table(
    table_name: str,
    cascade: bool = Query(True),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    return sql_service.drop_table(table_name, cascade, db)
