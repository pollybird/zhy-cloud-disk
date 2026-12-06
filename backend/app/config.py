"""配置加载链：环境变量 > instance/config.installed.json > 代码默认值。"""
import json
import os
import secrets
from datetime import timedelta
from pathlib import Path

ZHY_VERSION = "1.3.4"

# 后端根目录（backend/）
BASE_DIR = Path(__file__).resolve().parent.parent
# 运行期目录（安装配置、SQLite 数据文件）
INSTANCE_DIR = Path(os.environ.get("ZHY_INSTANCE_DIR", BASE_DIR / "instance"))
# 用户文件物理存储根目录（可被安装向导/环境变量覆盖）
DEFAULT_STORAGE_DIR = BASE_DIR / "storage"
# 安装向导落盘配置
INSTALLED_CONFIG_PATH = INSTANCE_DIR / "config.installed.json"

# 禁止上传的文件后缀（可执行文件 / 脚本 / 浏览器可渲染类型）
# 可渲染类型（html/svg/mhtml 等）若允许内联返回，会形成同源存储型 XSS，
# 因此上传阶段一律拒绝；存量文件由 file_stream 强制下载兜底。
DENIED_EXTENSIONS = {
    "exe", "bat", "cmd", "com", "scr", "msi", "vbs", "ps1",
    "sh", "bash", "py", "pyc", "pyo", "jar", "app", "dll", "so",
    "php", "jsp", "asp", "aspx", "js", "vb", "wsf",
    "html", "htm", "xhtml", "xht", "shtml", "svg", "svgz", "mhtml", "mht",
}

# 允许内联预览（inline）的后缀 → MIME；不在表内的一律强制下载（attachment）。
# 注意：不包含 svg/html 等可执行脚本的类型；PDF 保持 inline 但不加 CSP sandbox，
# 兼容浏览器内置阅读器（其自身隔离 PDF 脚本）。
INLINE_MIME_TYPES = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "gif": "image/gif", "webp": "image/webp", "bmp": "image/bmp",
    "mp4": "video/mp4", "webm": "video/webm", "mov": "video/quicktime",
    "mp3": "audio/mpeg", "wav": "audio/wav", "ogg": "audio/ogg",
    "flac": "audio/flac", "aac": "audio/aac", "m4a": "audio/mp4",
    "txt": "text/plain; charset=utf-8", "md": "text/plain; charset=utf-8",
    "csv": "text/plain; charset=utf-8", "log": "text/plain; charset=utf-8",
    "rtf": "text/plain; charset=utf-8",
    "pdf": "application/pdf",
}

# 各类文件分类（用于前端分类筛选与插件匹配）
CATEGORY_EXTENSIONS = {
    "image": {"jpg", "jpeg", "png", "gif", "webp", "bmp"},
    "video": {"mp4", "flv", "mov", "avi", "mkv", "webm", "wmv"},
    "document": {
        "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx",
        "txt", "md", "csv", "rtf",
    },
    "audio": {"mp3", "wav", "flac", "aac", "ogg", "m4a"},
    "archive": {"zip", "rar", "7z", "tar", "gz", "bz2"},
}


def _resolve_instance_dir() -> Path:
    """运行期解析实例目录（支持环境变量热切换，用于测试与多实例部署）。"""
    return Path(os.environ.get("ZHY_INSTANCE_DIR", str(INSTANCE_DIR)))


def _resolve_installed_config_path() -> Path:
    return _resolve_instance_dir() / "config.installed.json"


def _read_installed_config() -> dict:
    """读取安装向导落盘的配置；不存在或损坏时返回空字典。"""
    path = _resolve_installed_config_path()
    try:
        if path.is_file():
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}
    return {}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def build_config() -> dict:
    """构建 Flask 应用配置字典。"""
    installed = _read_installed_config()

    default_db_uri = f"sqlite:///{(_resolve_instance_dir() / 'preinstall.db').as_posix()}"
    database_uri = (
        os.environ.get("ZHY_DATABASE_URL")
        or installed.get("database_uri")
        or default_db_uri
    )
    storage_dir = (
        os.environ.get("ZHY_STORAGE_DIR")
        or installed.get("storage_dir")
        or str(DEFAULT_STORAGE_DIR)
    )
    # 密钥来源：环境变量 > 安装配置 > 进程内临时随机值。
    # 源码中不再保留公开默认密钥：未安装阶段即使用一次性随机值，
    # 即使该阶段被探测也无法用公开字符串伪造令牌。
    env_secret_key = os.environ.get("ZHY_SECRET_KEY")
    env_jwt_secret_key = os.environ.get("ZHY_JWT_SECRET_KEY")
    installed_path = _resolve_installed_config_path()
    installed_flag = installed_path.is_file()

    secret_key = env_secret_key or installed.get("secret_key")
    jwt_secret_key = env_jwt_secret_key or installed.get("jwt_secret_key")

    # M4：已安装但密钥缺失/为空 → 安装配置缺失或损坏，拒绝启动
    if installed_flag and (not secret_key or not jwt_secret_key):
        raise RuntimeError(
            "检测到系统已安装但密钥缺失：instance/config.installed.json "
            "内容异常，请恢复该文件（权限 0600）或重新安装，禁止以弱密钥运行"
        )

    secret_key = secret_key or secrets.token_urlsafe(48)
    jwt_secret_key = jwt_secret_key or secrets.token_urlsafe(48)

    is_production = os.environ.get("ZHY_ENV", "production") == "production"
    weak_values = {
        "dev-insecure-secret-please-run-setup",
        "dev-insecure-jwt-secret-please-run-setup",
        "",
    }
    # 已安装实例：密钥必须足够长且非历史公开默认值
    if installed_flag and (
        len(secret_key) < 32
        or len(jwt_secret_key) < 32
        or secret_key in weak_values
        or jwt_secret_key in weak_values
    ):
        raise RuntimeError(
            "密钥强度不足：SECRET_KEY / JWT_SECRET_KEY 至少 32 位且不得使用默认值，"
            "请重新生成后写入 instance/config.installed.json（权限 0600）"
        )
    # 未安装实例：生产环境显式配置的短密钥同样拒绝（测试/开发环境放行）
    if not installed_flag and is_production:
        if env_secret_key is not None and len(env_secret_key) < 32:
            raise RuntimeError("ZHY_SECRET_KEY 至少需要 32 位字符，请使用强随机密钥")
        if env_jwt_secret_key is not None and len(env_jwt_secret_key) < 32:
            raise RuntimeError("ZHY_JWT_SECRET_KEY 至少需要 32 位字符，请使用强随机密钥")

    default_quota = installed.get("default_quota", 5 * 1024 ** 3)
    try:
        default_quota = int(os.environ.get("ZHY_DEFAULT_QUOTA", default_quota))
    except (TypeError, ValueError):
        default_quota = 5 * 1024 ** 3

    max_upload = installed.get("max_upload_size", 2 * 1024 ** 3)
    try:
        max_upload = int(os.environ.get("ZHY_MAX_UPLOAD_SIZE", max_upload))
    except (TypeError, ValueError):
        max_upload = 2 * 1024 ** 3

    # M2：CORS 白名单——开发环境默认 *，生产默认空列表（不发跨域头即全拒）；
    # 生产跨域部署必须显式配置 ZHY_CORS_ORIGINS=https://your-host。
    # 一体化镜像前后端同源（nginx 提供静态资源 + /api 反代），无需跨域。
    env = os.environ.get("ZHY_ENV", "production")
    cors_default = "*" if env == "development" else ""
    cors_raw = os.environ.get("ZHY_CORS_ORIGINS", cors_default)
    cors_origins = [o.strip() for o in cors_raw.split(",") if o.strip()]

    redis_url = (
        os.environ.get("ZHY_REDIS_URL")
        or installed.get("redis_url")
        or ""
    )

    return {
        "APP_VERSION": ZHY_VERSION,
        "ZHY_VERSION": ZHY_VERSION,
        "ENV": env,
        "SECRET_KEY": secret_key,
        # SQLAlchemy
        "SQLALCHEMY_DATABASE_URI": database_uri,
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "SQLALCHEMY_ENGINE_OPTIONS": {"pool_pre_ping": True, "pool_recycle": 280},
        # JWT
        "JWT_SECRET_KEY": jwt_secret_key,
        "JWT_ACCESS_TOKEN_EXPIRES": timedelta(
            hours=int(os.environ.get("ZHY_JWT_ACCESS_HOURS", 2))
        ),
        "JWT_REFRESH_TOKEN_EXPIRES": timedelta(
            days=int(os.environ.get("ZHY_JWT_REFRESH_DAYS", 30))
        ),
        # CORS
        "CORS_ORIGINS": cors_origins,
        # Redis 缓存（可选；为空时降级为内存缓存）
        "REDIS_URL": redis_url,
        # 业务配置
        "STORAGE_DIR": storage_dir,
        "DEFAULT_QUOTA": default_quota,
        "MAX_UPLOAD_SIZE": max_upload,
        "MAX_CONTENT_LENGTH": max_upload,
        # 私有云盘默认不开放公开注册，管理员可在后台开启（DB 设置优先于此配置）
        "ALLOW_REGISTER": _env_bool(
            "ZHY_ALLOW_REGISTER", bool(installed.get("allow_register", False))
        ),
        "DENIED_EXTENSIONS": DENIED_EXTENSIONS,
        "INLINE_MIME_TYPES": INLINE_MIME_TYPES,
        "CATEGORY_EXTENSIONS": CATEGORY_EXTENSIONS,
        # 插件
        "PLUGIN_DIRS": [
            str(BASE_DIR / "app" / "plugins" / "builtin"),
            str(BASE_DIR.parent / "plugins"),
        ],
        "JSON_AS_ASCII": False,
    }
