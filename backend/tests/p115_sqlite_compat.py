"""SQLite 兼容：让 SQLAlchemy 的 BigInteger 在 SQLite 下编译为 INTEGER。

导入本模块即完成注册（@compiles 装饰器副作用）。
"""

from sqlalchemy import BigInteger
from sqlalchemy.ext.compiler import compiles


@compiles(BigInteger, "sqlite")
def _compile_big_int_sqlite(_type, _compiler, **_kw):
    return "INTEGER"
