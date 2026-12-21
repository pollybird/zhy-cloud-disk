"""Issue #2 M-6：安装向导数据库目标约束、接口限频与默认监听回环。"""
import logging
import os

import pytest

from app.services import setup_service
from app.utils.errors import ApiError


def test_sqlite_outside_instance_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("ZHY_INSTANCE_DIR", str(tmp_path / "instance"))
    with pytest.raises(ApiError, match="实例目录内"):
        setup_service.validate_db_target("sqlite:////etc/zhy-evil.db", "sqlite")
    with pytest.raises(ApiError, match="实例目录内"):
        setup_service.validate_db_target("sqlite:///../escape.db", "sqlite")


def test_sqlite_inside_instance_allowed(tmp_path, monkeypatch):
    inst = tmp_path / "instance"
    inst.mkdir()
    monkeypatch.setenv("ZHY_INSTANCE_DIR", str(inst))
    setup_service.validate_db_target(f"sqlite:///{inst / 'zhycloud.db'}", "sqlite")
    setup_service.validate_db_target("sqlite:///zhycloud.db", "sqlite")


def test_sqlite_file_uri_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("ZHY_INSTANCE_DIR", str(tmp_path))
    with pytest.raises(ApiError, match="实例目录内"):
        setup_service.validate_db_target("sqlite:///file:zhycloud.db?mode=rwc", "sqlite")


def test_metadata_and_link_local_rejected(monkeypatch):
    monkeypatch.delenv("ZHY_SETUP_STRICT_NET", raising=False)
    with pytest.raises(ApiError, match="元数据|保留"):
        setup_service.validate_db_target(
            "mysql+pymysql://u:p@169.254.169.254:3306/zhycloud", "mysql"
        )
    with pytest.raises(ApiError):
        setup_service.validate_db_target(
            "postgresql+psycopg2://u@[fd00:ec2::254]:5432/zhycloud", "postgresql"
        )
    with pytest.raises(ApiError):
        setup_service.validate_db_target(
            "mysql+pymysql://u@224.0.0.1:3306/zhycloud", "mysql"
        )


def test_private_database_allowed_by_default(monkeypatch):
    monkeypatch.delenv("ZHY_SETUP_STRICT_NET", raising=False)
    setup_service.validate_db_target(
        "mysql+pymysql://u:p@192.168.1.10:3306/zhycloud", "mysql"
    )
    setup_service.validate_db_target("mysql+pymysql://u@127.0.0.1:3306/zhycloud", "mysql")


def test_strict_mode_rejects_private_and_loopback(monkeypatch):
    monkeypatch.setenv("ZHY_SETUP_STRICT_NET", "1")
    with pytest.raises(ApiError, match="严格模式"):
        setup_service.validate_db_target(
            "mysql+pymysql://u:p@192.168.1.10:3306/zhycloud", "mysql"
        )
    with pytest.raises(ApiError, match="严格模式"):
        setup_service.validate_db_target(
            "mysql+pymysql://u@127.0.0.1:3306/zhycloud", "mysql"
        )


def test_setup_endpoints_rate_limited(monkeypatch, tmp_path):
    instance_dir = tmp_path / "instance"
    instance_dir.mkdir()
    monkeypatch.setenv("ZHY_INSTANCE_DIR", str(instance_dir))
    monkeypatch.setenv("ZHY_STORAGE_DIR", str(tmp_path / "storage"))
    monkeypatch.setenv("ZHY_ENV", "production")

    from app import create_app

    app = create_app()
    client = app.test_client()
    statuses = []
    for _ in range(11):
        r = client.post(
            "/api/setup/test-db", json={"db_type": "sqlite", "database": "probe.db"}
        )
        statuses.append(r.status_code)
    assert statuses[:10] == [200] * 10
    assert statuses[-1] == 429


def test_run_server_defaults_to_loopback_when_not_installed(monkeypatch, tmp_path):
    monkeypatch.setenv("ZHY_INSTANCE_DIR", str(tmp_path / "instance"))
    monkeypatch.delenv("ZHY_HOST", raising=False)
    import run

    captured = {}

    class _App:
        def run(self, host=None, port=None, debug=None):
            captured["host"] = host

    monkeypatch.setattr(run, "create_app", lambda: _App())
    monkeypatch.setattr(run, "auto_install_on_startup", lambda app: None)
    monkeypatch.setattr(run, "is_installed", lambda: False)
    run.run_server()
    assert captured["host"] == "127.0.0.1"
    assert os.environ.get("ZHY_HOST") is None


# ---------------- M-5：容器最小权限数据库账号 ----------------

def test_docker_database_uri_prefers_env(monkeypatch):
    monkeypatch.setenv(
        "ZHY_DATABASE_URL", "mysql+pymysql://zhy:s3cret@db:3306/zhycloud"
    )
    assert (
        setup_service._docker_database_uri()
        == "mysql+pymysql://zhy:s3cret@db:3306/zhycloud"
    )


def test_docker_database_uri_reads_app_password(monkeypatch, tmp_path):
    inst = tmp_path / "instance"
    inst.mkdir()
    (inst / ".mysql-app").write_text("p@ss word/1", encoding="utf-8")
    monkeypatch.delenv("ZHY_DATABASE_URL", raising=False)
    monkeypatch.setenv("ZHY_INSTANCE_DIR", str(inst))

    uri = setup_service._docker_database_uri()
    assert "://zhy:p%40ss+word%2F1@" in uri
    assert uri.endswith("/zhycloud?charset=utf8mb4&connect_timeout=8")


def test_docker_database_uri_requires_credentials(monkeypatch, tmp_path):
    inst = tmp_path / "instance"
    inst.mkdir()
    monkeypatch.delenv("ZHY_DATABASE_URL", raising=False)
    monkeypatch.setenv("ZHY_INSTANCE_DIR", str(inst))

    with pytest.raises(ApiError, match="mysql-app"):
        setup_service._docker_database_uri()


# ---------------- Issue #3：Web 向导弱口令与启动失败收口 ----------------

@pytest.fixture()
def fresh_setup_app(tmp_path, monkeypatch):
    """未安装的独立实例（Web 向导可用）。"""
    inst = tmp_path / "instance"
    storage = tmp_path / "storage"
    inst.mkdir()
    storage.mkdir()
    monkeypatch.setenv("ZHY_INSTANCE_DIR", str(inst))
    monkeypatch.setenv("ZHY_STORAGE_DIR", str(storage))
    monkeypatch.setenv("ZHY_ENV", "production")
    for key in (
        "ZHY_DOCKER", "ZHY_ADMIN_USERNAME", "ZHY_ADMIN_PASSWORD", "ZHY_DATABASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)

    from app import create_app

    return create_app(), inst


_WEAK_ADMIN_PASSWORDS = ["Admin12345", "admin2026xyz", "PASSWORD123", "qwerty123"]


@pytest.mark.parametrize("weak", _WEAK_ADMIN_PASSWORDS)
def test_setup_wizard_rejects_weak_admin_password(fresh_setup_app, weak):
    app, inst = fresh_setup_app
    client = app.test_client()
    r = client.post("/api/setup/install", json={
        "db_type": "sqlite",
        "database": "zhycloud.db",
        "admin_username": "weakadmin",
        "admin_email": "wa@t.local",
        "admin_password": weak,
    })
    data = r.get_json()
    assert r.status_code == 400
    assert data["code"] == 2011
    assert "弱口令" in data["msg"]
    # 弱口令拒绝后不得产生安装痕迹
    assert not (inst / "config.installed.json").exists()


def test_setup_wizard_accepts_strong_admin_password(fresh_setup_app):
    app, inst = fresh_setup_app
    client = app.test_client()
    password = "Str0ng-Rand0m-Pw9x"
    r = client.post("/api/setup/install", json={
        "db_type": "sqlite",
        "database": "zhycloud.db",
        "admin_username": "strongadmin",
        "admin_email": "sa@t.local",
        "admin_password": password,
    })
    assert r.status_code == 200
    assert (inst / "config.installed.json").exists()
    login = client.post("/api/login", json={"username": "strongadmin", "password": password})
    assert login.status_code == 200


def test_auto_install_on_startup_exits_with_log(monkeypatch):
    """静默安装失败时不再以未捕获异常崩溃，而是记录日志后非零退出。"""
    class _App:
        logger = logging.getLogger("test.setup")

    def _raise(app):
        raise ApiError("管理员密码为示例值或弱口令，禁止静默安装", code=2011)

    monkeypatch.setattr(setup_service, "maybe_auto_install", _raise)
    with pytest.raises(SystemExit) as exc:
        setup_service.auto_install_on_startup(_App())
    assert exc.value.code == 1


# ---------------- Issue #4：test-db 错误回显脱敏 ----------------

def test_test_database_error_hides_connection_details():
    with pytest.raises(ApiError, match="请检查地址、端口、账号与权限") as exc:
        setup_service.test_database(
            "mysql", "mysql+pymysql://root@127.0.0.1:9/test"
        )
    assert exc.value.code == 2007
    assert "127.0.0.1" not in exc.value.msg
    assert "Errno" not in exc.value.msg


def test_test_db_endpoint_hides_connection_details(fresh_setup_app):
    app, _ = fresh_setup_app
    r = app.test_client().post(
        "/api/setup/test-db",
        json={"database_uri": "mysql+pymysql://root@127.0.0.1:9/test"},
    )
    data = r.get_json()
    assert r.status_code == 400
    assert data["code"] == 2007
    assert "127.0.0.1" not in data["msg"]
    assert "Errno" not in data["msg"]

