from datetime import datetime

from sqlalchemy import BigInteger, Column, DateTime, Integer, String, func

from app.core.database import Base

_BIG_ID = BigInteger().with_variant(Integer, "sqlite")


class DownloadWatch(Base):
    """下载完成监测：下载完成后判包，命中压缩包再触发 115 云解压。"""

    __tablename__ = "download_watch"

    id: int = Column(_BIG_ID, primary_key=True, autoincrement=True, index=True)
    link: str = Column(String(2048), nullable=False, default="")
    save_path: str = Column(String(1024), nullable=False, default="")
    downloader: str = Column(String(64), nullable=False, default="")
    article_id = Column(_BIG_ID, index=True, nullable=True)
    status: str = Column(String(16), nullable=False, index=True, default="pending")
    created_at: datetime = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    done_at: datetime = Column(DateTime(timezone=True), nullable=True)
