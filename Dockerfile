# ====== Stage 1: 后端依赖 ======
FROM python:3.12-slim AS backend-build

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple \
    PIP_TRUSTED_HOST=pypi.tuna.tsinghua.edu.cn

WORKDIR /app

# 使用国内镜像源安装 apt 包
RUN sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources && \
    apt-get update && \
    apt-get install -y --no-install-recommends gcc libc-dev && \
    rm -rf /var/lib/apt/lists/*

COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# ====== Stage 2: 前端构建 ======
FROM node:20-slim AS frontend-build

WORKDIR /web
# 使用国内 npm 镜像加速依赖安装
RUN npm config set registry https://registry.npmmirror.com

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ .
RUN npm run build


# ====== Stage 3: 最终镜像（MySQL + Redis + nginx + gunicorn） ======
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ZHY_INSTANCE_DIR=/app/instance \
    ZHY_STORAGE_DIR=/app/storage \
    ZHY_DOCKER=1

WORKDIR /app

# 使用国内镜像源安装 apt 包
RUN sed -i 's|deb.debian.org|mirrors.tuna.tsinghua.edu.cn|g' /etc/apt/sources.list.d/debian.sources && \
    apt-get update && \
    apt-get install -y --no-install-recommends \
        mariadb-server \
        postgresql-client \
        redis-server \
        nginx \
        supervisor \
        && rm -rf /var/lib/apt/lists/*

# M-5：创建低权限运行账号（应用进程不以 root 运行），并准备 Redis 运行目录
RUN groupadd --gid 10001 zhy && \
    useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin zhy && \
    mkdir -p /run/redis && \
    chown -R redis:redis /run/redis /var/log/redis /var/lib/redis

# 从 Stage 1 拷贝 Python 依赖
COPY --from=backend-build /usr/local/lib/python3.12/site-packages /usr/local/lib/python3.12/site-packages
COPY --from=backend-build /usr/local/bin/gunicorn /usr/local/bin/gunicorn

# 拷贝后端代码
COPY backend/ .

# 拷贝前端构建产物（Stage 2 构建）
COPY --from=frontend-build /web/dist/ /usr/share/nginx/html/

# ---- MySQL 配置 ----
RUN mkdir -p /var/run/mysqld && chown mysql:mysql /var/run/mysqld && \
    printf '[mysqld]\n\
datadir=/var/lib/mysql\n\
socket=/var/run/mysqld/mysqld.sock\n\
pid-file=/var/run/mysqld/mysqld.pid\n\
user=mysql\n\
character-set-server=utf8mb4\n\
collation-server=utf8mb4_unicode_ci\n\
skip-networking=off\n\
bind-address=127.0.0.1\n' > /etc/mysql/mariadb.conf.d/50-docker.cnf && \
    # 初始化 MySQL 数据目录
    mysql_install_db --user=mysql --datadir=/var/lib/mysql

# ---- 容器启动脚本（入口属主修正 / MySQL 初始化 / gunicorn 启动包装） ----
COPY docker/entrypoint.sh /app/docker-entrypoint.sh
COPY docker/mysql-init.sh /app/mysql-init.sh
COPY docker/gunicorn.sh /app/docker-gunicorn.sh
RUN chmod 755 /app/docker-entrypoint.sh /app/mysql-init.sh /app/docker-gunicorn.sh

# ---- nginx 配置 ----
RUN printf 'server {\n\
    listen 80;\n\
    server_name _;\n\
    root /usr/share/nginx/html;\n\
    index index.html;\n\
\n\
    # L5 安全响应头（静态 location 内含 add_header 会中断继承，已在该处补全）\n\
    add_header X-Content-Type-Options "nosniff" always;\n\
    add_header X-Frame-Options "SAMEORIGIN" always;\n\
    add_header Referrer-Policy "strict-origin-when-cross-origin" always;\n\
    add_header Content-Security-Policy "default-src '"'"'self'"'"'; script-src '"'"'self'"'"' '"'"'unsafe-inline'"'"'; style-src '"'"'self'"'"' '"'"'unsafe-inline'"'"'; img-src '"'"'self'"'"' data: blob:; media-src '"'"'self'"'"' data: blob:; font-src '"'"'self'"'"' data:; connect-src '"'"'self'"'"'; object-src '"'"'none'"'"'; frame-ancestors '"'"'self'"'"'; base-uri '"'"'self'"'"'" always;\n\
    # 全站启用 HTTPS 后再开启 HSTS：\n\
    # add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;\n\
\n\
    location / {\n\
        try_files $uri $uri/ /index.html;\n\
    }\n\
\n\
    location /api/ {\n\
        proxy_pass         http://127.0.0.1:5000;\n\
        proxy_set_header   Host              $host;\n\
        proxy_set_header   X-Real-IP         $remote_addr;\n\
        # L3：覆盖（而非追加）X-Forwarded-For，只携带直连客户端地址；\n\
        # 后端 ProxyFix 仅信任 1 跳，杜绝外部伪造 XFF 链。\n\
        proxy_set_header   X-Forwarded-For    $remote_addr;\n\
        proxy_set_header   X-Forwarded-Proto  $scheme;\n\
        proxy_set_header   X-Forwarded-Port   $server_port;\n\
        client_max_body_size 2g;\n\
        proxy_read_timeout   300s;\n\
        proxy_send_timeout   300s;\n\
    }\n\
\n\
    location ~* \\.(js|css|png|jpg|jpeg|gif|ico|svg|woff2?)$ {\n\
        expires 30d;\n\
        add_header Cache-Control "public, immutable";\n\
        add_header X-Content-Type-Options "nosniff" always;\n\
        add_header X-Frame-Options "SAMEORIGIN" always;\n\
        add_header Referrer-Policy "strict-origin-when-cross-origin" always;\n\
        add_header Content-Security-Policy "default-src '"'"'self'"'"'; script-src '"'"'self'"'"' '"'"'unsafe-inline'"'"'; style-src '"'"'self'"'"' '"'"'unsafe-inline'"'"'; img-src '"'"'self'"'"' data: blob:; media-src '"'"'self'"'"' data: blob:; font-src '"'"'self'"'"' data:; connect-src '"'"'self'"'"'; object-src '"'"'none'"'"'; frame-ancestors '"'"'self'"'"'; base-uri '"'"'self'"'"'" always;\n\
    }\n\
}\n' > /etc/nginx/conf.d/default.conf && \
    rm -f /etc/nginx/sites-enabled/default

# ---- Redis 配置 ----
RUN sed -i 's/^bind 127.0.0.1/bind 127.0.0.1/' /etc/redis/redis.conf && \
    sed -i 's/^daemonize yes/daemonize no/' /etc/redis/redis.conf

# ---- supervisor 配置 ----
RUN printf '[supervisord]\n\
nodaemon=true\n\
logfile=/dev/stdout\n\
logfile_maxbytes=0\n\
\n\
[program:mysql]\n\
command=/usr/bin/mysqld_safe\n\
priority=10\n\
autostart=true\n\
autorestart=true\n\
stdout_logfile=/dev/stdout\n\
stdout_logfile_maxbytes=0\n\
stderr_logfile=/dev/stderr\n\
stderr_logfile_maxbytes=0\n\
\n\
[program:redis]\n\
command=/usr/bin/redis-server /etc/redis/redis.conf\n\
user=redis\n\
priority=10\n\
autostart=true\n\
autorestart=true\n\
stdout_logfile=/dev/stdout\n\
stdout_logfile_maxbytes=0\n\
stderr_logfile=/dev/stderr\n\
stderr_logfile_maxbytes=0\n\
\n\
[program:mysql-init]\n\
command=bash -c "/app/mysql-init.sh && tail -f /dev/null"\n\
priority=20\n\
autostart=true\n\
autorestart=false\n\
stdout_logfile=/dev/stdout\n\
stdout_logfile_maxbytes=0\n\
stderr_logfile=/dev/stderr\n\
stderr_logfile_maxbytes=0\n\
\n\
[program:nginx]\n\
command=nginx -g "daemon off;"\n\
priority=20\n\
autostart=true\n\
autorestart=true\n\
stdout_logfile=/dev/stdout\n\
stdout_logfile_maxbytes=0\n\
stderr_logfile=/dev/stderr\n\
stderr_logfile_maxbytes=0\n\
\n\
[program:gunicorn]\n\
command=/app/docker-gunicorn.sh\n\
directory=/app\n\
user=zhy\n\
priority=30\n\
autostart=true\n\
autorestart=true\n\
stdout_logfile=/dev/stdout\n\
stdout_logfile_maxbytes=0\n\
stderr_logfile=/dev/stderr\n\
stderr_logfile_maxbytes=0\n' > /etc/supervisor/conf.d/zhy.conf

RUN mkdir -p /app/instance /app/storage && chown -R zhy:zhy /app

VOLUME ["/app/storage", "/app/instance", "/var/lib/mysql"]

EXPOSE 80

CMD ["/app/docker-entrypoint.sh"]
