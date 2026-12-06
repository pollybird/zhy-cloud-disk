"""对称加密工具：用于加密存库的敏感配置（如远端备份密码）。

密钥由 Flask SECRET_KEY 经 HKDF 按用途派生，避免主密钥直接复用：
- 配置加密用途：info = "config-encryption"（Fernet 需要 32 字节 urlsafe base64）
- 其他用途（分享令牌、备份签名）通过 derive_key() 取不同 info。

兼容性：1.3.4 及更早版本使用 SHA256(SECRET_KEY) 直接派生，旧密文解密时自动回退，
新写入的密文带 "v2:" 前缀。更换 SECRET_KEY 后旧密文仍无法解密，需重新配置密码。
"""
from __future__ import annotations

import base64
import hashlib

import cryptography.fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

_NEW_PREFIX = "v2:"


class SecretDecryptError(Exception):
    """密文损坏或密钥不匹配。"""


def derive_key(secret_key: str, info: str) -> bytes:
    """从主密钥按用途派生独立的 32 字节子密钥（HKDF-SHA256）。"""
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"zhy-cloud-disk",
        info=info.encode("utf-8"),
    ).derive((secret_key or "").encode("utf-8"))


def _fernet(secret_key: str) -> cryptography.fernet.Fernet:
    key = base64.urlsafe_b64encode(derive_key(secret_key, "config-encryption"))
    return cryptography.fernet.Fernet(key)


def _legacy_fernet(secret_key: str) -> cryptography.fernet.Fernet:
    """1.3.4 及更早版本的派生方式，仅用于解密存量密文。"""
    digest = hashlib.sha256((secret_key or "").encode("utf-8")).digest()
    return cryptography.fernet.Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(plaintext: str, secret_key: str) -> str:
    """加密；空字符串原样返回（表示未配置）。"""
    if plaintext is None or plaintext == "":
        return ""
    token = _fernet(secret_key).encrypt(plaintext.encode("utf-8"))
    return _NEW_PREFIX + token.decode("ascii")


def decrypt_secret(token: str, secret_key: str) -> str:
    """解密；空字符串原样返回；失败抛 SecretDecryptError。"""
    if not token:
        return ""
    raw = token[len(_NEW_PREFIX):] if token.startswith(_NEW_PREFIX) else token
    try:
        return _fernet(secret_key).decrypt(raw.encode("ascii")).decode("utf-8")
    except cryptography.fernet.InvalidToken:
        if token.startswith(_NEW_PREFIX):
            raise SecretDecryptError("密文无法解密（SECRET_KEY 可能已变更）")
    # 旧版密文（无前缀）：回退到历史派生方式
    try:
        return _legacy_fernet(secret_key).decrypt(raw.encode("ascii")).decode("utf-8")
    except cryptography.fernet.InvalidToken as exc:
        raise SecretDecryptError("密文无法解密（SECRET_KEY 可能已变更）") from exc
