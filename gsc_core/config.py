"""GSC 平台配置。

所有可调参数集中在这里，改动无需触碰核心逻辑。

运行数据分两处（本机与 Docker 挂载卷同构）：
    data/    SQLite 主库 / 日志 / 会话凭据 / 密钥（体积小，适合频繁备份）
    images/  质检 / 过磅照片（体积大，独立目录、独立挂载）
首次导入时会把旧版本散落在项目根的同类数据自动归位（见 gsc_core/storage.py）。路径优先级：
    显式环境变量（进程环境 / .env） > 新默认位置 > 旧位置（仅新位置缺失时兼容回退）。
"""

import os

from . import storage

# 项目根目录（gsc-workbench/，即本文件的上一级目录）
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# .env 路径（账号密码、平台地址等配置只放这里，不写进代码）
ENV_PATH = os.path.join(BASE_DIR, ".env")


def env_value(key, default=""):
    """读取配置：优先进程环境变量，其次项目根目录 .env。"""
    v = os.getenv(key, "")
    if v:
        return v
    if os.path.exists(ENV_PATH):
        for line in open(ENV_PATH, encoding="utf-8"):
            line = line.strip()
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip()
    return default


# 平台基础地址：在 .env 配置 GSC_BASE_URL（仓库内只保留示例占位）
BASE_URL = env_value("GSC_BASE_URL", "http://gsc.example.com:3905").rstrip("/")

# 请求超时（秒）
REQUEST_TIMEOUT = 30

# 数据根目录：数据库 / 日志 / 凭据统一收拢在此（Docker 挂载卷同构）
DATA_DIR = os.path.join(BASE_DIR, "data")

# 把旧版本散落在项目根的数据搬进 data/（照片则搬到项目根 images/），幂等；
# 搬不动时下面按路径是否存在回退旧路径
_MIGRATED = storage.migrate_legacy(BASE_DIR)
if _MIGRATED:
    print("[数据目录] 已归位旧位置数据：" + "、".join(_MIGRATED))


def _pick_path(env_key, new_path, legacy_path):
    """路径优先级：显式环境变量 > data/ 新位置 > 旧位置（仅新位置缺失时回退）。"""
    explicit = env_value(env_key, "").strip() if env_key else ""
    if explicit:
        return explicit
    if not os.path.exists(new_path) and os.path.exists(legacy_path):
        return legacy_path
    return new_path


# 数据库路径：默认 data/gsc_orders.db（GSC_DB_PATH 可覆盖）
DB_PATH = _pick_path("GSC_DB_PATH", os.path.join(DATA_DIR, "gsc_orders.db"),
                     os.path.join(BASE_DIR, "gsc_orders.db"))

# 照片目录：GSC_IMAGE_DIR 可覆盖（绝对路径或相对项目根）；默认项目根 images/，
# 与 data/ 分开存放（Docker 下单独挂载 ./images → /app/images）；旧位置 data/images 自动搬回
_IMAGE_ENV = env_value("GSC_IMAGE_DIR", "").strip().strip('"').strip("'")
if _IMAGE_ENV:
    _IMAGE_DIR = _IMAGE_ENV
else:
    _IMAGE_DIR = _pick_path(None, os.path.join(BASE_DIR, "images"),
                            os.path.join(DATA_DIR, "images"))
# 相对路径始终相对项目根解析，不随启动时工作目录变化
if not os.path.isabs(_IMAGE_DIR):
    _IMAGE_DIR = os.path.join(BASE_DIR, _IMAGE_DIR)
IMAGE_DIR = os.path.abspath(_IMAGE_DIR)

# 日志 / 工作台认证数据目录：默认 data/logs（GSC_LOGS_DIR 可覆盖）
LOGS_DIR = _pick_path("GSC_LOGS_DIR", os.path.join(DATA_DIR, "logs"),
                      os.path.join(BASE_DIR, "logs"))

# GSC 登录会话 Cookie 的落盘路径：进程重启后回灌复用，避免每次都重走 CAS 登录。
# Cookie 属敏感凭据（密文落盘），默认 data/session_cookie.json（GSC_SESSION_COOKIE_PATH 可覆盖）。
SESSION_COOKIE_PATH = _pick_path(
    "GSC_SESSION_COOKIE_PATH", os.path.join(DATA_DIR, "session_cookie.json"),
    os.path.join(BASE_DIR, "gsc_core", "session_cookie.json"))

# Cookie 加密密钥：默认 data/.gsc_cookie_key（GSC_COOKIE_KEY_PATH 可覆盖）
COOKIE_KEY_PATH = _pick_path(
    "GSC_COOKIE_KEY_PATH", os.path.join(DATA_DIR, ".gsc_cookie_key"),
    os.path.join(BASE_DIR, ".gsc_cookie_key"))
