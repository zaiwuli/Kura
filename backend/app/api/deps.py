from typing import Optional

from fastapi import Depends, HTTPException
from fastapi.security import APIKeyHeader, OAuth2PasswordBearer
from jose import JWTError, jwt
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.security import ALGORITHM, SECRET_KEY
from app.models import Token
from app.models.user import User

# auto_error=False 确保仅携带 X-API-Key 时不会被 OAuth2 提前 401 拦截，
# 同时 OpenAPI (/openapi.json 和 /docs) 会自动声明两种鉴权方式
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/v1/users/login", auto_error=False)
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def _resolve_api_token_user(db: Session, token_value: str) -> Optional[User]:
    """根据 API Token 值查找记录并返回对应用户；库内无用户时返回兜底 User。"""
    api_token = db.query(Token).filter(Token.token_value == token_value).first()
    if not api_token:
        return None
    user = db.query(User).first()
    if user:
        return user
    return User(username=f"api-token:{api_token.token_key}")


def get_current_user(
    token: Optional[str] = Depends(oauth2_scheme),
    x_api_key: Optional[str] = Depends(api_key_header),
    db: Session = Depends(get_db),
):
    # 1. 优先校验 X-API-Key 请求头；若携带但无效则直接返回 401（不静默忽略）
    if x_api_key:
        user = _resolve_api_token_user(db, x_api_key)
        if not user:
            raise HTTPException(status_code=401, detail="API Key 无效")
        return user

    # 2. 校验 Authorization: Bearer <token>（先按 JWT 解析，失败则回退校验 API Token）
    if token:
        try:
            payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
            username: Optional[str] = payload.get("sub")
        except JWTError:
            user = _resolve_api_token_user(db, token)
            if user:
                return user
            raise HTTPException(status_code=401, detail="Token 无效")

        if not username:
            raise HTTPException(status_code=401, detail="Token 无效")

        user = db.query(User).filter(User.username == username).first()
        if not user:
            raise HTTPException(status_code=401, detail="用户不存在")
        return user

    # 3. 两种凭证均未提供
    raise HTTPException(status_code=401, detail="API Key 或 Token 鉴权失败")


def verify_api_key(
    x_api_key: Optional[str] = Depends(api_key_header),
    token: Optional[str] = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
):
    """校验分享接口的 API Key（兼容 X-API-Key 与 Authorization: Bearer <api_token>）。"""
    candidate = x_api_key if x_api_key is not None else token
    if not candidate:
        raise HTTPException(status_code=401, detail="鉴权未通过")
    api_token = db.query(Token).filter(Token.token_value == candidate).first()
    if not api_token:
        raise HTTPException(status_code=401, detail="鉴权未通过")
    return api_token


def api_key_or_jwt(
    x_api_key: Optional[str] = Depends(api_key_header),
    token: Optional[str] = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
):
    """兼容 X-API-Key、Bearer API Token 与 JWT 登录态。"""
    # 1. 尝试 X-API-Key
    if x_api_key:
        api_token = db.query(Token).filter(Token.token_value == x_api_key).first()
        if not api_token:
            raise HTTPException(status_code=401, detail="API Key 或 Token 鉴权失败")
        return api_token

    # 2. 尝试 Authorization: Bearer <jwt 或 api_token>
    if token:
        return get_current_user(token=token, x_api_key=None, db=db)

    # 3. 均未提供
    raise HTTPException(
        status_code=401,
        detail="API Key 或 Token 鉴权失败",
    )