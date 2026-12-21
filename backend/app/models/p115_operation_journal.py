from datetime import datetime

from sqlalchemy import BigInteger, Column, DateTime, Integer, String, Text, func

from app.core.database import Base

_BIG_ID = BigInteger().with_variant(Integer, "sqlite")


class P115OperationJournal(Base):
    """115 云解压外部操作幂等日志表。"""

    __tablename__ = "p115_operation_journal"

    id: int = Column(_BIG_ID, primary_key=True, autoincrement=True, index=True)
    task_id: int = Column(_BIG_ID, index=True, nullable=False)
    op_key: str = Column(String(191), unique=True, index=True, nullable=False)
    op_type: str = Column(String(64), nullable=False, index=True)
    state: str = Column(String(32), nullable=False, default="pending")
    remote_ref: str = Column(String(256), default="")
    payload_json: str = Column(Text, default="{}")
    create_time: datetime = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    update_time: datetime = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
