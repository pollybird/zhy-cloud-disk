"""M1：登录/注册路由限频与连续失败临时锁定。"""
import pytest

from app.services import auth_service
from app.utils.errors import ApiError


# ---------------- 路由层限频 ----------------

def test_login_rate_limited_per_ip_account(client):
    # 前 5 次错误密码：正常返回 401（1103）
    for _ in range(5):
        r = client.post("/api/login", json={"username": "admin", "password": "bad"})
        assert r.status_code == 401
        assert r.get_json()["code"] == 1103
    # 第 6 次：同 IP+账号被限频，请求不进入密码校验
    r = client.post("/api/login", json={"username": "admin", "password": "bad"})
    assert r.status_code == 429
    assert r.get_json()["code"] == 4290
    assert int(r.headers["Retry-After"]) >= 1


def test_login_rate_limit_isolated_by_account(client):
    """同 IP 不同账号各自计数：admin 被挡不影响其他账号尝试。"""
    for _ in range(5):
        client.post("/api/login", json={"username": "admin", "password": "bad"})
    r = client.post("/api/login", json={"username": "admin", "password": "bad"})
    assert r.get_json()["code"] == 4290
    # 另一账号仍可尝试（返回的是密码错误而非限频）
    r = client.post("/api/login", json={"username": "nobody", "password": "bad"})
    assert r.status_code == 401
    assert r.get_json()["code"] == 1103


def test_register_rate_limited_per_ip(client):
    for i in range(3):
        r = client.post("/api/register", json={
            "username": f"rluser{i}",
            "email": f"rluser{i}@test.com",
            "password": "Rg1234567",
        })
        assert r.status_code == 200
    # 第 4 次注册请求：同 IP 超限
    r = client.post("/api/register", json={
        "username": "rluserx",
        "email": "rluserx@test.com",
        "password": "Rg1234567",
    })
    assert r.status_code == 429
    assert r.get_json()["code"] == 4290


# ---------------- Service 层失败锁定 ----------------

def test_account_locked_after_10_failures(app):
    with app.test_request_context("/api/login", environ_base={"REMOTE_ADDR": "10.9.9.9"}):
        for _ in range(9):
            with pytest.raises(ApiError) as exc:
                auth_service.authenticate("admin", "bad")
            assert exc.value.code == 1103
        # 第 10 次失败：触发锁定
        with pytest.raises(ApiError) as exc:
            auth_service.authenticate("admin", "bad")
        assert exc.value.code == 4291
        # 锁定期内即使密码正确也拒绝
        with pytest.raises(ApiError) as exc:
            auth_service.authenticate("admin", "Str0ng-Test-Pw9x")
        assert exc.value.code == 4291


def test_successful_login_clears_fail_counter(app):
    with app.test_request_context("/api/login", environ_base={"REMOTE_ADDR": "10.8.8.8"}):
        for _ in range(3):
            with pytest.raises(ApiError) as exc:
                auth_service.authenticate("admin", "bad")
            assert exc.value.code == 1103
        # 成功登录清空计数
        auth_service.authenticate("admin", "Str0ng-Test-Pw9x")
        # 重新累计：再失败 9 次仍不触发锁定（计数从 0 开始）
        for _ in range(9):
            with pytest.raises(ApiError) as exc:
                auth_service.authenticate("admin", "bad")
            assert exc.value.code == 1103


def test_account_locked_across_rotating_ips(app):
    """issue#1 H-2：轮换 IP 无法绕过账号全局锁定（20 次/15 分钟）。"""
    for i in range(19):
        with app.test_request_context(
            "/api/login", environ_base={"REMOTE_ADDR": f"10.7.0.{i + 1}"}
        ):
            with pytest.raises(ApiError) as exc:
                auth_service.authenticate("admin", "bad")
            assert exc.value.code == 1103

    with app.test_request_context("/api/login", environ_base={"REMOTE_ADDR": "10.7.1.1"}):
        with pytest.raises(ApiError) as exc:
            auth_service.authenticate("admin", "bad")
        assert exc.value.code == 4291

    # 全局锁定后，换任意 IP、即使密码正确也拒绝
    with app.test_request_context("/api/login", environ_base={"REMOTE_ADDR": "10.7.2.2"}):
        with pytest.raises(ApiError) as exc:
            auth_service.authenticate("admin", "Str0ng-Test-Pw9x")
        assert exc.value.code == 4291


def test_username_and_email_merge_into_one_account_counter(app):
    """同一账号用用户名/邮箱登录共用全局失败计数。"""
    with app.test_request_context("/api/login", environ_base={"REMOTE_ADDR": "10.6.0.1"}):
        for _ in range(9):
            with pytest.raises(ApiError) as exc:
                auth_service.authenticate("admin", "bad")
            assert exc.value.code == 1103

    with app.test_request_context("/api/login", environ_base={"REMOTE_ADDR": "10.6.0.2"}):
        for _ in range(9):
            with pytest.raises(ApiError) as exc:
                auth_service.authenticate("admin@test.com", "bad")
            assert exc.value.code == 1103

    # 第 19 次（全局计数）仍返回密码错误，第 20 次触发账号全局锁定
    with app.test_request_context("/api/login", environ_base={"REMOTE_ADDR": "10.6.0.3"}):
        with pytest.raises(ApiError) as exc:
            auth_service.authenticate("admin@test.com", "bad")
        assert exc.value.code == 1103
        with pytest.raises(ApiError) as exc:
            auth_service.authenticate("admin@test.com", "bad")
        assert exc.value.code == 4291


# ---------------- issue#2 M-4：真实 IP 收口 ----------------

def test_client_ip_ignores_spoofed_xff_by_default(app, monkeypatch):
    monkeypatch.delenv("ZHY_TRUST_XFF", raising=False)
    from app.utils.ratelimit import client_ip

    with app.test_request_context(
        "/api/login",
        headers={"X-Forwarded-For": "1.2.3.4"},
        environ_base={"REMOTE_ADDR": "10.5.5.5"},
    ):
        assert client_ip() == "10.5.5.5"


def test_client_ip_trusts_xff_only_when_enabled(app, monkeypatch):
    monkeypatch.setenv("ZHY_TRUST_XFF", "1")
    from app.utils.ratelimit import client_ip

    with app.test_request_context(
        "/api/login",
        headers={"X-Forwarded-For": "1.2.3.4, 10.0.0.2"},
        environ_base={"REMOTE_ADDR": "10.5.5.5"},
    ):
        assert client_ip() == "1.2.3.4"


def test_spoofed_xff_does_not_evade_login_rate_limit(client):
    """每请求伪造不同 XFF，仍按真实 remote_addr 归入同一限频分桶。"""
    for i in range(5):
        r = client.post(
            "/api/login",
            json={"username": "admin", "password": "bad"},
            headers={"X-Forwarded-For": f"1.2.3.{i + 1}"},
        )
        assert r.status_code == 401
    r = client.post(
        "/api/login",
        json={"username": "admin", "password": "bad"},
        headers={"X-Forwarded-For": "1.2.3.99"},
    )
    assert r.status_code == 429
    assert r.get_json()["code"] == 4290


def test_login_lock_log_records_real_ip(app, monkeypatch):
    """锁定日志记录 remote_addr，而非可伪造的 XFF。"""
    monkeypatch.delenv("ZHY_TRUST_XFF", raising=False)
    from app.extensions import db
    from app.models.operation_log import OperationLog

    with app.test_request_context(
        "/api/login",
        headers={"X-Forwarded-For": "1.2.3.4"},
        environ_base={"REMOTE_ADDR": "10.4.4.4"},
    ):
        for _ in range(10):
            with pytest.raises(ApiError):
                auth_service.authenticate("admin", "bad")

    with app.app_context():
        row = (
            db.session.query(OperationLog)
            .filter(OperationLog.action == "login_locked")
            .order_by(OperationLog.id.desc())
            .first()
        )
        assert row is not None
        assert row.ip_address == "10.4.4.4"
