import sys
from datetime import timedelta
from uuid import uuid4

from jose import jwt, JWTError
from sqlalchemy.orm import Session

from app.core.security import create_access_token, get_password_hash, verify_password, SECRET_KEY, ALGORITHM
from app.models.config import Config
from app.models.user import User
from app.schemas.response import error, success

RESET_JTI_KEY = "User.reset_jti"


def issue_reset_token(db: Session) -> str:
    jti = uuid4().hex
    row = db.query(Config).filter(Config.key == RESET_JTI_KEY).first()
    if row is None:
        db.add(Config(key=RESET_JTI_KEY, content=jti))
    else:
        row.content = jti
    db.flush()
    token = create_access_token({"sub": "del_action", "jti": jti}, expires_delta=timedelta(hours=1))
    print(f"已生成重置密码口令: {token}", file=sys.stderr, flush=True)
    return token


def create_user(db: Session, username: str, password: str):
    user = db.query(User).first()
    if user:
        return error(f"已存在用户,无法再次创建账号")
    user = User(
        username=username,
        hashed_password=get_password_hash(password)
    )
    db.add(user)
    return success()


def clear_user(db: Session, token: str):
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except JWTError:
        return error("口令错误")
    if payload.get("sub") != "del_action":
        return error("口令无效")
    jti = payload.get("jti")
    if not isinstance(jti, str) or not jti:
        return error("口令无效")
    # Conditional deletion consumes the current token atomically across workers.
    consumed = db.query(Config).filter(Config.key == RESET_JTI_KEY, Config.content == jti).delete(
        synchronize_session=False
    )
    if consumed != 1:
        return error("口令无效或已使用")
    user = db.query(User).first()
    if user:
        db.delete(user)
    return success()


def authenticate_user(db: Session, username: str, password: str):
    user = db.query(User).filter(User.username == username).first()
    if not user:
        return None
    if not verify_password(password, user.hashed_password):
        return None
    return user


def update_user(db: Session, username: str, password: str):
    user = db.query(User).first()
    if not user:
        return error("用户不存在")
    user.username = username
    user.hashed_password = get_password_hash(password)
    db.flush()
    return success()




