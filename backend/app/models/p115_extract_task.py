from datetime import datetime

from sqlalchemy import BigInteger, Boolean, Column, DateTime, Integer, String, Text, func

from app.core.database import Base

_BIG_ID = BigInteger().with_variant(Integer, "sqlite")


class P115ExtractTask(Base):
    """115 云解压任务表。"""

    __tablename__ = "p115_extract_task"

    id: int = Column(_BIG_ID, primary_key=True, autoincrement=True, index=True)
    identity: str = Column(String(128), unique=True, index=True, nullable=False)
    source_type: str = Column(String(32), nullable=False, default="cloud_scan")
    status: str = Column(String(32), nullable=False, index=True, default="discovered")
    file_name: str = Column(String(512), nullable=False, default="")
    fid: str = Column(String(64), index=True, default="")
    cid: str = Column(String(64), index=True, default="0")
    pickcode: str = Column(String(128), default="")
    size_bytes: int = Column(BigInteger, nullable=False, default=0)
    sha1: str = Column(String(64), default="")
    route_decision: str = Column(String(32), default="cloud")
    is_encrypted: bool = Column(Boolean, nullable=False, default=False)
    non_utf8: bool = Column(Boolean, nullable=False, default=False)
    password_attempts: int = Column(Integer, nullable=False, default=0)
    cloud_retries: int = Column(Integer, nullable=False, default=0)
    output_cid: str = Column(String(64), default="")
    output_path: str = Column(String(1024), default="")
    error_code: str = Column(String(64), default="")
    error_message: str = Column(Text, default="")
    next_poll_at: datetime = Column(DateTime(timezone=True), nullable=True, index=True)
    create_time: datetime = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    update_time: datetime = Column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
