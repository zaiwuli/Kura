import re
from dataclasses import asdict

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

import app.models  # noqa: F401
from app.core.database import Base
from app.migration.schema_sync import sync_schema
from app.schemas.response import success
from app.schemas.sql import SQLExecuteParam, SQLSchemaSyncParam


TABLE_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# 列级别枚举值注解：table -> column -> [合法值]
_COLUMN_ENUM_HINTS: dict[str, dict[str, list[str]]] = {
    'subscribe': {
        'status': ['active', 'paused', 'canceled', 'completed'],
    },
}


def _normalize_single_statement(sql: str) -> str:
    statement = sql.strip()
    if not statement:
        raise ValueError('SQL is empty')

    parts = [part.strip() for part in statement.split(';') if part.strip()]
    if len(parts) != 1:
        raise ValueError('Only single SQL statement supported')
    return parts[0]


def execute_sql(param: SQLExecuteParam, db: Session):
    statement = _normalize_single_statement(param.sql)
    result = db.execute(text(statement))

    if result.returns_rows:
        max_rows = param.max_rows or 200
        rows = result.mappings().fetchmany(max_rows + 1)
        truncated = len(rows) > max_rows
        if truncated:
            rows = rows[:max_rows]

        return success({
            'columns': list(result.keys()),
            'rows': [dict(row) for row in rows],
            'row_count': len(rows),
            'truncated': truncated,
            'statement_type': 'query',
        })

    return success({
        'row_count': result.rowcount,
        'statement_type': 'non_query',
    })


def list_tables(db: Session):
    inspector = inspect(db.get_bind())
    tables = inspector.get_table_names(schema='public')
    return success(sorted(tables))


def describe_table(table_name: str, db: Session):
    if not TABLE_NAME_PATTERN.match(table_name):
        raise ValueError('Invalid table name')
    inspector = inspect(db.get_bind())
    tables = inspector.get_table_names(schema='public')
    if table_name not in tables:
        raise ValueError(f'Table not found: {table_name}')
    columns = inspector.get_columns(table_name, schema='public')
    enum_hints = _COLUMN_ENUM_HINTS.get(table_name, {})
    result = []
    for col in columns:
        entry = {'name': col['name'], 'type': str(col['type'])}
        if col['name'] in enum_hints:
            entry['enum_values'] = enum_hints[col['name']]
        result.append(entry)
    return success(result)


def drop_table(table_name: str, cascade: bool, db: Session):
    if not TABLE_NAME_PATTERN.match(table_name):
        raise ValueError('Invalid table name')

    inspector = inspect(db.get_bind())
    tables = inspector.get_table_names(schema='public')
    if table_name not in tables:
        raise ValueError('Table not found')

    cascade_sql = ' CASCADE' if cascade else ''
    db.execute(text(f'DROP TABLE "{table_name}"{cascade_sql}'))

    bind = db.connection()
    Base.metadata.create_all(bind=bind, checkfirst=True)
    return success(message='表已删除，并已按当前模型重建缺失结构')


def sync_sql_schema(param: SQLSchemaSyncParam):
    drift = [asdict(item) for item in sync_schema(apply=param.apply)]
    message = '数据库结构修复完成' if param.apply else '数据库结构检查完成'
    return success(drift, message=message)
