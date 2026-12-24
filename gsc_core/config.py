"""GSC 平台配置。

所有可调参数集中在这里，改动无需触碰核心逻辑。
"""

import os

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

# 数据库与照片目录（相对项目根）
DB_PATH = os.path.join(BASE_DIR, "gsc_orders.db")

# 照片目录：可在 .env 配置 GSC_IMAGE_DIR，支持绝对路径（如 D:\gsc-images）
# 或相对项目根的路径（如 data/images）；留空默认 images/。
# 注意：相对路径始终相对项目根解析，不随启动时工作目录变化。
_IMAGE_DIR = env_value("GSC_IMAGE_DIR", "").strip().strip('"').strip("'")
if not _IMAGE_DIR:
    _IMAGE_DIR = "images"
if not os.path.isabs(_IMAGE_DIR):
    _IMAGE_DIR = os.path.join(BASE_DIR, _IMAGE_DIR)
IMAGE_DIR = os.path.abspath(_IMAGE_DIR)

# GSC 登录会话 Cookie 的落盘路径：进程重启后回灌复用，避免每次都重走 CAS 登录。
# Cookie 属敏感凭据，此文件已加入 .gitignore，不入库。
SESSION_COOKIE_PATH = os.path.join(BASE_DIR, "gsc_core", "session_cookie.json")
