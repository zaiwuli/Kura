import os
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from jose import jwt
from passlib.context import CryptContext

from app.utils.log import logger

_KEY_SIZE = 32
_KEY_LOCK = threading.Lock()
_DEFAULT_KEY_RELPATH = Path("data") / ".jwt_secret_key"


def _default_key_path() -> Path:
    try:
        from app.core.config import root_path

        return Path(root_path) / _DEFAULT_KEY_RELPATH
    except Exception:
        return Path(__file__).resolve().parents[2] / _DEFAULT_KEY_RELPATH


def _load_or_create_key_file(key_path: Path) -> str:
    with _KEY_LOCK:
        if key_path.exists():
            content = key_path.read_text(encoding="utf-8").strip()
            if content:
                return content

        key_path.parent.mkdir(parents=True, exist_ok=True)
        raw_key = secrets.token_hex(_KEY_SIZE)
        tmp_path = key_path.with_suffix(".tmp")
        tmp_path.write_text(raw_key, encoding="utf-8")
        try:
            os.chmod(tmp_path, 0o600)
        except OSError:
            pass
        os.replace(tmp_path, key_path)
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
        return raw_key


def load_jwt_secret_key(key_path: Optional[Path] = None) -> str:
    """获取 JWT 签名密钥：优先环境变量 JWT_SECRET_KEY，其次持久化文件，最后回退内存随机密钥。"""
    env_key = os.environ.get("JWT_SECRET_KEY")
    if env_key and env_key.strip():
        return env_key.strip()
    target = key_path or _default_key_path()
    try:
        return _load_or_create_key_file(target)
    except OSError as exc:
        logger.warning(f"JWT 密钥文件持久化失败，回退至临时随机密钥 | path={target}, error={exc}")
        return secrets.token_hex(_KEY_SIZE)


SECRET_KEY = load_jwt_secret_key()
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24

pwd_context = CryptContext(schemes=["argon2"], deprecated="auto")


def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)


def get_password_hash(password):
    return pwd_context.hash(password)


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + (
        expires_delta if expires_delta is not None else timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
