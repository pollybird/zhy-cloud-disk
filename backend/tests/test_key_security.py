"""Issue #2 M-2/M-3：密钥默认值收口、HKDF 用途隔离与旧密文兼容。"""
import base64
import hashlib
import json

import cryptography.fernet
import pytest
from itsdangerous import URLSafeTimedSerializer

from app.config import build_config
from app.services.share_service import issue_access_token, verify_access_token
from app.utils.crypto import decrypt_secret, encrypt_secret
from app.utils.errors import ApiError

OLD_SECRET = "dev-insecure-secret-please-run-setup"
OLD_JWT = "dev-insecure-jwt-secret-please-run-setup"


def _clear_key_env(monkeypatch):
    monkeypatch.delenv("ZHY_SECRET_KEY", raising=False)
    monkeypatch.delenv("ZHY_JWT_SECRET_KEY", raising=False)


def test_uninstalled_generates_ephemeral_random_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("ZHY_INSTANCE_DIR", str(tmp_path))
    monkeypatch.setenv("ZHY_ENV", "production")
    _clear_key_env(monkeypatch)

    first = build_config()
    second = build_config()

    assert len(first["SECRET_KEY"]) >= 32
    assert len(first["JWT_SECRET_KEY"]) >= 32
    assert first["SECRET_KEY"] != OLD_SECRET
    assert first["SECRET_KEY"] != second["SECRET_KEY"]


def test_installed_config_missing_keys_rejected(monkeypatch, tmp_path):
    monkeypatch.setenv("ZHY_INSTANCE_DIR", str(tmp_path))
    _clear_key_env(monkeypatch)
    (tmp_path / "config.installed.json").write_text(
        json.dumps({"database_uri": "sqlite:///" + str(tmp_path / "x.db")}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="密钥缺失"):
        build_config()


def test_installed_weak_or_short_keys_rejected(monkeypatch, tmp_path):
    monkeypatch.setenv("ZHY_INSTANCE_DIR", str(tmp_path))
    _clear_key_env(monkeypatch)
    path = tmp_path / "config.installed.json"

    path.write_text(
        json.dumps({"secret_key": OLD_SECRET, "jwt_secret_key": OLD_JWT}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="强度不足"):
        build_config()

    path.write_text(
        json.dumps({"secret_key": "a" * 20, "jwt_secret_key": "b" * 20}),
        encoding="utf-8",
    )
    with pytest.raises(RuntimeError, match="强度不足"):
        build_config()


def test_production_rejects_short_env_key(monkeypatch, tmp_path):
    monkeypatch.setenv("ZHY_INSTANCE_DIR", str(tmp_path))
    monkeypatch.setenv("ZHY_ENV", "production")
    _clear_key_env(monkeypatch)
    monkeypatch.setenv("ZHY_SECRET_KEY", "short-secret")

    with pytest.raises(RuntimeError, match="至少需要 32 位"):
        build_config()

    monkeypatch.setenv("ZHY_ENV", "testing")
    cfg = build_config()
    assert cfg["SECRET_KEY"] == "short-secret"


def test_share_token_rejects_legacy_master_key_signature(app):
    """用历史公开主密钥 + 旧签名方式伪造的分享令牌必须被拒绝。"""
    with app.app_context():
        forged = URLSafeTimedSerializer(OLD_SECRET, salt="share-access").dumps(
            {"code": "abc123"}
        )
        with pytest.raises(ApiError):
            verify_access_token("abc123", forged)

        valid = issue_access_token("abc123")
        verify_access_token("abc123", valid)


def test_config_secret_new_format_and_legacy_compat(app):
    with app.app_context():
        from flask import current_app

        secret = current_app.config["SECRET_KEY"]
        token = encrypt_secret("db-password", secret)
        assert token.startswith("v2:")
        assert decrypt_secret(token, secret) == "db-password"

        # 1.3.4 及更早：SHA256(secret) 直接派生
        legacy = cryptography.fernet.Fernet(
            base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
        ).encrypt(b"legacy-password").decode()
        assert decrypt_secret(legacy, secret) == "legacy-password"

        with pytest.raises(Exception):
            decrypt_secret(token, "another-secret-key")
