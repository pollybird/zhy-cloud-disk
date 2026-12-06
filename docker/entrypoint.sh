#!/bin/bash
# 容器入口：以 root 修正挂载卷属主，再交由 supervisord 托管各进程。
# 应用进程（gunicorn）由 supervisor 以 zhy 用户启动，不以 root 运行。
set -e

ZHY_UID=10001
ZHY_GID=10001

if [ "$(id -u)" = "0" ]; then
    # 旧版本卷由 root 创建；仅在顶层属主不是 zhy 时递归修正一次，
    # 避免每次启动都遍历大容量存储目录。
    for dir in /app/instance /app/storage; do
        mkdir -p "$dir"
        if [ "$(stat -c '%u' "$dir")" != "$ZHY_UID" ]; then
            chown -R "${ZHY_UID}:${ZHY_GID}" "$dir"
        fi
    done
fi

exec /usr/bin/supervisord -c /etc/supervisor/conf.d/zhy.conf
