"""基于 pycryptodome 的 AES-256-GCM 静态加密工具。

- 密文格式：`v1:<base64(nonce[12] + tag[16] + ciphertext)>`
- 主密钥来源优先级：
  1. 环境变量 `SECRET_MASTER_KEY`（支持 64 位 hex 或 base64 编码的 32 字节密钥，或任意口令经 SHA-256 派生）
  2. 持久化文件 `data/.secret_master_key`（首次使用自动生成 32 字节随机密钥并收紧权限）
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import threading
from pathlib import Path
from typing import Optional

from Crypto.Cipher import AES

_VERSION_PREFIX = "v1:"
_NONCE_SIZE = 12
_TAG_SIZE = 16
_KEY_SIZE = 32
_KEY_LOCK = threading.Lock()
_DEFAULT_KEY_RELPATH = Path("data") / ".secret_master_key"


def _default_key_path() -> Path:
    try:
        from app.core.config import root_path

        return Path(root_path) / _DEFAULT_KEY_RELPATH
    except Exception:
        return Path(__file__).resolve().parents[2] / _DEFAULT_KEY_RELPATH


def _parse_master_key(raw: str) -> bytes:
    value = raw.strip()
    if not value:
        raise ValueError("主密钥不能为空")
    # 优先识别 64 位 hex
    if len(value) == 64:
        try:
            decoded = bytes.fromhex(value)
            if len(decoded) == _KEY_SIZE:
                return decoded
        except ValueError:
            pass
    # 其次识别标准/URL 安全 base64 的 32 字节密钥
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        if len(decoded) == _KEY_SIZE:
            return decoded
    except Exception:
        pass
    # 兜底：对自定义字符串做 SHA-256 派生 32 字节
    return hashlib.sha256(value.encode("utf-8")).digest()


def _load_or_create_key_file(key_path: Path) -> bytes:
    with _KEY_LOCK:
        if key_path.exists():
            content = key_path.read_text(encoding="utf-8").strip()
            if content:
                return _parse_master_key(content)

        key_path.parent.mkdir(parents=True, exist_ok=True)
        raw_key = secrets.token_bytes(_KEY_SIZE)
        key_hex = raw_key.hex()
        tmp_path = key_path.with_suffix(".tmp")
        tmp_path.write_text(key_hex, encoding="utf-8")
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


def get_master_key(key_path: Optional[Path] = None) -> bytes:
    """获取 32 字节 AES-256 主密钥。"""
    env_key = os.environ.get("SECRET_MASTER_KEY")
    if env_key and env_key.strip():
        return _parse_master_key(env_key)
    target = key_path or _default_key_path()
    return _load_or_create_key_file(target)


def is_encrypted_secret(value: str) -> bool:
    """判断字符串是否为当前版本前缀的密文。"""
    return isinstance(value, str) and value.startswith(_VERSION_PREFIX)


def encrypt_secret(plaintext: str, *, key: Optional[bytes] = None) -> str:
    """使用 AES-256-GCM 加密明文字符串，返回带 `v1:` 前缀的密文。"""
    if plaintext is None:
        return ""
    text = str(plaintext)
    if text == "":
        return ""
    master_key = key if key is not None else get_master_key()
    if len(master_key) != _KEY_SIZE:
        raise ValueError("AES-256-GCM 主密钥长度必须为 32 字节")
    nonce = secrets.token_bytes(_NONCE_SIZE)
    cipher = AES.new(master_key, AES.MODE_GCM, nonce=nonce, mac_len=_TAG_SIZE)
    ciphertext, tag = cipher.encrypt_and_digest(text.encode("utf-8"))
    blob = nonce + tag + ciphertext
    return _VERSION_PREFIX + base64.b64encode(blob).decode("ascii")


def decrypt_secret(token: str, *, key: Optional[bytes] = None) -> str:
    """解密带 `v1:` 前缀的 AES-256-GCM 密文。"""
    if not token:
        return ""
    if not isinstance(token, str) or not token.startswith(_VERSION_PREFIX):
        raise ValueError("密文格式不受支持或缺少版本前缀")
    raw_b64 = token[len(_VERSION_PREFIX) :]
    try:
        blob = base64.b64decode(raw_b64.encode("ascii"), validate=True)
    except Exception as exc:
        raise ValueError("密文 Base64 解码失败") from exc
    if len(blob) < _NONCE_SIZE + _TAG_SIZE:
        raise ValueError("密文长度无效")
    nonce = blob[:_NONCE_SIZE]
    tag = blob[_NONCE_SIZE : _NONCE_SIZE + _TAG_SIZE]
    ciphertext = blob[_NONCE_SIZE + _TAG_SIZE :]
    master_key = key if key is not None else get_master_key()
    if len(master_key) != _KEY_SIZE:
        raise ValueError("AES-256-GCM 主密钥长度必须为 32 字节")
    cipher = AES.new(master_key, AES.MODE_GCM, nonce=nonce, mac_len=_TAG_SIZE)
    try:
        plaintext = cipher.decrypt_and_verify(ciphertext, tag)
    except ValueError as exc:
        raise ValueError("密文认证校验失败，密钥不匹配或内容已篡改") from exc
    return plaintext.decode("utf-8")
