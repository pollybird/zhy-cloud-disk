"""认证业务：注册、登录、令牌签发。"""
from flask import current_app
from flask_jwt_extended import create_access_token, create_refresh_token
from sqlalchemy import or_

from ..extensions import db
from ..models.user import User
from ..services import setting_service
from ..services.cache_service import (
    cache_delete,
    cache_get,
    cache_incr,
    cache_set,
    cache_ttl,
)
from ..utils.errors import ApiError
from ..utils.security import hash_password, verify_password
from ..utils.validators import validate_email, validate_password, validate_username

# M1：同一 IP+账号连续失败 N 次后临时锁定
LOGIN_FAIL_LIMIT = 10
# issue#1 H-2：账号全局维度（不区分 IP），防轮换 IP 的分布式爆破
LOGIN_ACCOUNT_FAIL_LIMIT = 20
LOGIN_LOCK_SECONDS = 15 * 60


def register(username: str, email: str, password: str) -> User:
    if not setting_service.is_register_allowed():
        raise ApiError("系统当前未开放注册，如需账号请联系管理员", code=1100, http_status=403)

    username = validate_username(username)
    email = validate_email(email)
    password = validate_password(password)

    exists = (
        db.session.query(User)
        .filter(or_(User.username == username, User.email == email))
        .first()
    )
    if exists:
        raise ApiError("用户名或邮箱已被注册", code=1101, http_status=409)

    user = User(
        username=username,
        email=email,
        password=hash_password(password),
        role="user",
        status="active",
        total_storage=int(current_app.config["DEFAULT_QUOTA"]),
        used_storage=0,
    )
    db.session.add(user)
    db.session.commit()
    return user


def _locked_error(lock_key: str) -> ApiError:
    """锁定态 429，Retry-After 与剩余锁定时长对齐。"""
    retry_after = max(cache_ttl(lock_key), 1)
    return ApiError(
        "失败次数过多，账号已临时锁定 15 分钟",
        code=4291,
        http_status=429,
        headers={"Retry-After": str(retry_after)},
    )


def _log_login_locked(
    user: User | None, ip: str, login_name: str, scope: str, failures: int
) -> None:
    """登录锁定写操作日志（仅已存在账号；不存在的登录名无可归属用户）。"""
    if user is None:
        return
    from . import log_service

    log_service.record(
        user.id,
        "login_locked",
        "user",
        target_id=user.id,
        detail={"ip": ip, "login_name": login_name, "scope": scope, "failures": failures},
    )


def authenticate(login_name: str, password: str) -> tuple[User, str, str]:
    """用户名或邮箱 + 密码登录，返回 (user, access_token, refresh_token)。"""
    login_name = (login_name or "").strip()
    if not login_name or not password:
        raise ApiError("请输入用户名和密码", code=1102)

    # M1：失败计数与临时锁定（IP+账号维度，锁定期 15 分钟）
    # issue#1 H-2：再叠加账号全局维度，避免攻击者轮换 IP 绕过锁定
    from ..utils.ratelimit import client_ip

    ip = client_ip()
    name_key = login_name.lower()
    fail_key = f"fail:login:{ip}:{name_key}"
    lock_key = f"lock:login:{ip}:{name_key}"
    if cache_get(lock_key):
        raise _locked_error(lock_key)

    user = (
        db.session.query(User)
        .filter(or_(User.username == login_name, User.email == login_name.lower()))
        .first()
    )

    # 账号全局计数：已存在账号按 user_id 合并（消除用户名/邮箱双份额度），
    # 不存在的登录名按归一化名称计数（防批量探测）
    account_key = str(user.id) if user is not None else name_key
    acct_fail_key = f"fail:login:acct:{account_key}"
    acct_lock_key = f"lock:login:acct:{account_key}"
    if cache_get(acct_lock_key):
        raise _locked_error(acct_lock_key)

    if user is None or not verify_password(password, user.password):
        fail_count = cache_incr(fail_key, ttl=LOGIN_LOCK_SECONDS)
        acct_count = cache_incr(acct_fail_key, ttl=LOGIN_LOCK_SECONDS)
        if fail_count >= LOGIN_FAIL_LIMIT:
            cache_set(lock_key, 1, ttl=LOGIN_LOCK_SECONDS)
            _log_login_locked(user, ip, login_name, "ip", fail_count)
            raise _locked_error(lock_key)
        if acct_count >= LOGIN_ACCOUNT_FAIL_LIMIT:
            cache_set(acct_lock_key, 1, ttl=LOGIN_LOCK_SECONDS)
            _log_login_locked(user, ip, login_name, "account", acct_count)
            raise _locked_error(acct_lock_key)
        raise ApiError("用户名或密码错误", code=1103, http_status=401)
    if user.status != "active":
        raise ApiError("账号已被禁用，请联系管理员", code=4031, http_status=403)

    # 登录成功：清空 IP 维度与账号全局维度的失败计数/锁标记
    cache_delete(fail_key)
    cache_delete(lock_key)
    cache_delete(acct_fail_key)
    cache_delete(acct_lock_key)

    access_token = create_access_token(
        identity=str(user.id), additional_claims={"tv": user.token_version or 1}
    )
    refresh_token = create_refresh_token(
        identity=str(user.id), additional_claims={"tv": user.token_version or 1}
    )
    return user, access_token, refresh_token


def issue_tokens(user: User) -> dict:
    tv = user.token_version or 1
    return {
        "access_token": create_access_token(
            identity=str(user.id), additional_claims={"tv": tv}
        ),
        "refresh_token": create_refresh_token(
            identity=str(user.id), additional_claims={"tv": tv}
        ),
        "user": user.to_dict(),
    }
