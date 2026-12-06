#!/bin/bash
# 容器首次启动/升级初始化：
#   1) 为 MySQL root 设置随机密码（写入 instance/.mysql-root，0600）；
#   2) 创建最小权限应用账号 zhy（随机密码写入 instance/.mysql-app，0600）；
#   3) 旧实例若仍使用 root 连接串，自动改写为 zhy 账号（保留一次回滚备份）。
set -e

INSTANCE_DIR="${ZHY_INSTANCE_DIR:-/app/instance}"
ROOT_PWD_FILE="$INSTANCE_DIR/.mysql-root"
APP_PWD_FILE="$INSTANCE_DIR/.mysql-app"
MARKER_FILE="$INSTANCE_DIR/.mysql-init-done"

mkdir -p "$INSTANCE_DIR"

# 等待内置 MySQL 就绪（mysqladmin ping 在 Access denied 时仍返回“服务存活”）
for _ in $(seq 1 120); do
    if mysqladmin ping --silent 2>/dev/null; then
        break
    fi
    sleep 1
done

gen_pwd() {
    python3 -c 'import secrets; print(secrets.token_urlsafe(24))'
}

# root：仅首次（无密码文件）时设置随机密码，避免每次启动重置
if [ ! -s "$ROOT_PWD_FILE" ]; then
    ROOT_PWD="$(gen_pwd)"
    if mysql -u root -e "ALTER USER 'root'@'localhost' IDENTIFIED BY '${ROOT_PWD}'; FLUSH PRIVILEGES;" 2>/dev/null; then
        umask 077
        printf '%s' "$ROOT_PWD" > "$ROOT_PWD_FILE"
        chmod 600 "$ROOT_PWD_FILE"
    else
        # 兼容：root 已设置密码但密码文件丢失时，提示后退出，交由人工处理
        echo "mysql-init: 无法设置 root 密码（可能已存在密码而 .mysql-root 已丢失）" >&2
        exit 1
    fi
else
    ROOT_PWD="$(cat "$ROOT_PWD_FILE")"
fi

# 应用账号：密码固定存于 .mysql-app；文件存在即视为就绪（gunicorn 等待该文件）
if [ ! -s "$APP_PWD_FILE" ]; then
    APP_PWD="$(gen_pwd)"
else
    APP_PWD="$(cat "$APP_PWD_FILE")"
fi

# 最小权限：仅 zhycloud 库的常规读写/建表/索引/临时表，外加备份工具所需元数据读取
MYSQL_PWD="$ROOT_PWD" mysql -u root <<SQL
CREATE DATABASE IF NOT EXISTS zhycloud CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS 'zhy'@'localhost' IDENTIFIED BY '${APP_PWD}';
CREATE USER IF NOT EXISTS 'zhy'@'127.0.0.1' IDENTIFIED BY '${APP_PWD}';
ALTER USER 'zhy'@'localhost' IDENTIFIED BY '${APP_PWD}';
ALTER USER 'zhy'@'127.0.0.1' IDENTIFIED BY '${APP_PWD}';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP, REFERENCES,
      CREATE TEMPORARY TABLES, LOCK TABLES, EVENT
      ON zhycloud.* TO 'zhy'@'localhost';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, DROP, REFERENCES,
      CREATE TEMPORARY TABLES, LOCK TABLES, EVENT
      ON zhycloud.* TO 'zhy'@'127.0.0.1';
GRANT SELECT ON mysql.proc TO 'zhy'@'localhost';
GRANT SELECT ON mysql.proc TO 'zhy'@'127.0.0.1';
FLUSH PRIVILEGES;
SQL

# 权限落库成功后再发布密码文件，作为 gunicorn 的“数据库就绪”信号
umask 077
printf '%s' "$APP_PWD" > "$APP_PWD_FILE"
chmod 600 "$APP_PWD_FILE"

# 旧实例升级：把 config.installed.json 中的 root 连接串改写为 zhy 账号
python3 - "$INSTANCE_DIR" <<'PY'
import json
import os
import sys
from pathlib import Path

inst = Path(sys.argv[1])
cfg_path = inst / "config.installed.json"
pwd_path = inst / ".mysql-app"
if not cfg_path.is_file() or not pwd_path.is_file():
    sys.exit(0)

try:
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError):
    sys.exit(0)

uri = cfg.get("database_uri") or ""
if not uri.startswith("mysql") or "@" not in uri:
    sys.exit(0)
userinfo = uri.split("://", 1)[1].split("@", 1)[0]
if not userinfo.startswith("root"):
    sys.exit(0)

from urllib.parse import quote_plus

pwd = quote_plus(pwd_path.read_text(encoding="utf-8").strip())
tail = uri.split("@", 1)[1]
new_uri = f"mysql+pymysql://zhy:{pwd}@{tail}"

bak_path = cfg_path.with_name(cfg_path.name + ".bak")
if not bak_path.exists():
    bak_path.write_text(cfg_path.read_text(encoding="utf-8"), encoding="utf-8")

cfg["database_uri"] = new_uri
tmp_path = cfg_path.with_name(cfg_path.name + ".tmp")
tmp_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
os.chmod(tmp_path, 0o600)
os.replace(tmp_path, cfg_path)
PY

touch "$MARKER_FILE"
