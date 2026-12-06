#!/bin/bash
# gunicorn 启动包装（由 supervisor 以 zhy 用户执行）：
# 等待 mysql-init 写入应用账号后注入 ZHY_DATABASE_URL，再启动 gunicorn。
set -e

INSTANCE_DIR="${ZHY_INSTANCE_DIR:-/app/instance}"
APP_PWD_FILE="$INSTANCE_DIR/.mysql-app"

# 等待数据库账号就绪（最多 180 秒；超时仍启动，由 wsgi 报错并触发 supervisor 重启）
for _ in $(seq 1 180); do
    if [ -s "$APP_PWD_FILE" ]; then
        break
    fi
    sleep 1
done

if [ -s "$APP_PWD_FILE" ]; then
    export ZHY_DATABASE_URL="mysql+pymysql://zhy:$(cat "$APP_PWD_FILE")@127.0.0.1:3306/zhycloud?charset=utf8mb4&connect_timeout=8"
fi

exec gunicorn -w 1 -b 127.0.0.1:5000 --access-logfile - --error-logfile - wsgi:application
