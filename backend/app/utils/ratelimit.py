"""轻量限频：基于缓存原子计数；无 Redis 时回退进程内计数（单 worker 有效）。"""
import os

from flask import request

from ..services.cache_service import cache_incr, cache_ttl
from ..utils.errors import ApiError


def client_ip() -> str:
    """取客户端 IP（默认不信任请求头，防伪造成本）。

    生产入口 wsgi.py 已用 ProxyFix（x_for=1）把可信代理写入的
    X-Forwarded-For 解析进 ``request.remote_addr``，因此这里直接使用
    remote_addr，避免再次读取客户端可伪造的请求头导致限频分桶逃逸。

    仅当自建代理无法使用 ProxyFix 且代理已「覆盖」写入 XFF 时，
    才显式设置 ``ZHY_TRUST_XFF=1`` 启用请求头读取。
    """
    if os.environ.get("ZHY_TRUST_XFF", "").lower() in {"1", "true", "yes", "on"}:
        xff = request.headers.get("X-Forwarded-For", "")
        if xff:
            return xff.split(",")[0].strip()
    return request.remote_addr or "unknown"


def rate_limit(scope: str, limit: int, window: int, key_extra: str = "") -> None:
    """同一 (scope, IP, key_extra) 在 window 秒内超过 limit 次则拒绝（429）。

    例：rate_limit("login", limit=5, window=60, key_extra=username)
    """
    key = f"rl:{scope}:{client_ip()}:{key_extra}"
    count = cache_incr(key, ttl=window)
    if count > limit:
        retry_after = max(cache_ttl(key), 1)
        raise ApiError(
            "操作过于频繁，请稍后再试",
            code=4290,
            http_status=429,
            headers={"Retry-After": str(retry_after)},
        )
