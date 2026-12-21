from datetime import datetime

from sqlalchemy import Column, DateTime, String, Text, func

from app.core.database import Base


class P115Idempotency(Base):
    """115 云解压写接口幂等键记录表。"""

    __tablename__ = "p115_idempotency"

    key_hash: str = Column(String(128), primary_key=True, index=True)
    request_hash: str = Column(String(128), nullable=False, default="")
    state: str = Column(String(32), nullable=False, default="completed")
    response_json: str = Column(Text, default="{}")
    expires_at: datetime = Column(DateTime(timezone=True), nullable=True, index=True)
    create_time: datetime = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
