"""Issue #2 M-1：备份包完整性、manifest 签名、恢复不采纳包内密钥与快照抽检。"""
import json
import sqlite3

import pytest

from app.services import backup_service


def _make_pkg(
    tmp_path,
    *,
    with_files=True,
    sign=True,
    extra_files=None,
    db_entry_hash=None,
):
    db = tmp_path / "zhycloud.db"
    db.write_bytes(b"SQLite format 3\x00" + b"x" * 16)
    files = {}
    if with_files:
        files["zhycloud.db"] = db_entry_hash or backup_service._sha256(db)
    for name, data in (extra_files or {}).items():
        (tmp_path / name).write_bytes(data)
        files[name] = backup_service._sha256(tmp_path / name)
    manifest = {
        "app_version": "test",
        "db_type": "sqlite",
        "db_file": "zhycloud.db",
        "create_time": "2026-12-06T00:00:00+00:00",
        "files": files,
    }
    if sign:
        manifest["signature"] = backup_service._manifest_signature(manifest)
    (tmp_path / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    return tmp_path


def test_missing_files_entry_rejected(app, tmp_path):
    with app.app_context():
        pkg = _make_pkg(tmp_path, with_files=False)
        with pytest.raises(backup_service.BackupError, match="文件校验清单"):
            backup_service.verify_package(pkg)


def test_missing_db_entry_rejected(app, tmp_path):
    with app.app_context():
        pkg = _make_pkg(tmp_path, with_files=False)
        manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
        manifest["files"] = {"other.txt": "0" * 64}
        (pkg / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(backup_service.BackupError, match="缺少数据库文件条目"):
            backup_service.verify_package(pkg)


def test_unlisted_extra_file_rejected(app, tmp_path):
    with app.app_context():
        pkg = _make_pkg(tmp_path)
        (pkg / "config.installed.json").write_text('{"jwt_secret_key":"evil"}', encoding="utf-8")
        with pytest.raises(backup_service.BackupError, match="未登记文件"):
            backup_service.verify_package(pkg)


def test_sha256_mismatch_rejected(app, tmp_path):
    with app.app_context():
        pkg = _make_pkg(tmp_path, db_entry_hash="0" * 64)
        with pytest.raises(backup_service.BackupError, match="校验失败"):
            backup_service.verify_package(pkg)


def test_unsigned_package_requires_explicit_trust(app, tmp_path):
    with app.app_context():
        pkg = _make_pkg(tmp_path, sign=False)
        with pytest.raises(backup_service.BackupError, match="未签名"):
            backup_service.verify_package(pkg)
        assert backup_service.verify_package(pkg, allow_unsigned=True)["db_type"] == "sqlite"


def test_tampered_signature_rejected(app, tmp_path):
    with app.app_context():
        pkg = _make_pkg(tmp_path)
        manifest = json.loads((pkg / "manifest.json").read_text(encoding="utf-8"))
        manifest["create_time"] = "2026-12-07T00:00:00+00:00"
        (pkg / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(backup_service.BackupError, match="签名校验失败"):
            backup_service.verify_package(pkg)


def test_signed_package_accepted(app, tmp_path):
    with app.app_context():
        pkg = _make_pkg(tmp_path)
        manifest = backup_service.verify_package(pkg)
        assert manifest["signature"]


def test_restore_config_keeps_local_secrets(app, tmp_path, monkeypatch):
    with app.app_context():
        inst = tmp_path / "instance"
        inst.mkdir()
        local = {
            "secret_key": "local-secret",
            "jwt_secret_key": "local-jwt",
            "database_uri": "sqlite:///local.db",
            "storage_dir": "/local/storage",
        }
        (inst / backup_service.CONFIG_NAME).write_text(
            json.dumps(local), encoding="utf-8"
        )
        monkeypatch.setattr(backup_service, "_resolve_instance_dir", lambda: inst)

        pkg = tmp_path / "pkg"
        pkg.mkdir()
        (pkg / backup_service.CONFIG_NAME).write_text(
            json.dumps({**local, "secret_key": "evil", "jwt_secret_key": "evil"}),
            encoding="utf-8",
        )
        backup_service._restore_installed_config(pkg)

        after = json.loads((inst / backup_service.CONFIG_NAME).read_text(encoding="utf-8"))
        assert after == local


@pytest.mark.parametrize("role,expected", [("admin", None), ("user", "超级管理员"), (None, "超级管理员")])
def test_snapshot_admin_required(app, tmp_path, role, expected):
    with app.app_context():
        path = tmp_path / "snap.db"
        con = sqlite3.connect(path)
        con.execute("CREATE TABLE user (id INTEGER PRIMARY KEY, role TEXT, status TEXT)")
        con.execute("CREATE TABLE file_node (id INTEGER PRIMARY KEY)")
        con.execute("CREATE TABLE system_setting (key TEXT PRIMARY KEY)")
        if role:
            con.execute("INSERT INTO user (role, status) VALUES (?, 'active')", (role,))
        con.commit()
        con.close()
        if expected:
            with pytest.raises(backup_service.BackupError, match=expected):
                backup_service._validate_database_snapshot("sqlite", path)
        else:
            backup_service._validate_database_snapshot("sqlite", path)


def test_snapshot_missing_tables_rejected(app, tmp_path):
    with app.app_context():
        path = tmp_path / "empty.db"
        sqlite3.connect(path).close()
        with pytest.raises(backup_service.BackupError, match="结构不完整"):
            backup_service._validate_database_snapshot("sqlite", path)


def test_mysql_dump_structure_check(app, tmp_path):
    with app.app_context():
        good = tmp_path / "good.sql"
        good.write_text(
            "CREATE TABLE `user` (`id` int);\nCREATE TABLE `file_node` (`id` int);\n",
            encoding="utf-8",
        )
        backup_service._validate_database_snapshot("mysql", good)

        bad = tmp_path / "bad.sql"
        bad.write_text("CREATE TABLE `user` (`id` int);\n", encoding="utf-8")
        with pytest.raises(backup_service.BackupError, match="结构不完整"):
            backup_service._validate_database_snapshot("mysql", bad)
