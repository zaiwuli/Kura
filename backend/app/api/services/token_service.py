from sqlalchemy.orm import Session

from app import utils
from app.models.token import Token
from app.schemas.response import success, error


def list_token(db: Session):
    tokens = db.query(Token).order_by(Token.create_time.desc()).all()
    return success(tokens)


def create_token(db: Session, key: str):
    key = key.strip()
    if not key:
        return error('令牌名称不能为空')
    token = db.query(Token).filter(Token.token_key == key).first()
    if token:
        return error('该令牌名称已存在')
    token_value = utils.generate_secure_random_string(32)
    token = Token(token_key=key, token_value=token_value)
    db.add(token)
    db.commit()
    db.refresh(token)
    return success(token, message='创建成功')


def delete_token(db: Session, token_id: int):
    token = db.get(Token, token_id)
    if not token:
        return error('令牌不存在', code=404)
    db.delete(token)
    db.commit()
    return success(message='删除成功')
