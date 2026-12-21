from datetime import datetime

from sqlalchemy import Column, DateTime, String, func

from app.core.database import Base


class P115ArchiveIgnore(Base):
    """115 云解压忽略表（用于删除任务后的防复活标记）。"""

    __tablename__ = "p115_archive_ignore"

    identity: str = Column(String(128), primary_key=True, index=True)
    reason: str = Column(String(64), nullable=False, default="user_deleted")
    file_name: str = Column(String(512), default="")
    create_time: datetime = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
