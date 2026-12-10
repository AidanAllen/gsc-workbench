"""建晖 GSC 平台配置。

所有可调参数集中在这里，改动无需触碰核心逻辑。
"""

import os

# 项目根目录（gsc-workbench/，即本文件的上一级目录）
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 平台基础地址
BASE_URL = "http://gsc.jianhuipaper.com:3905"

# 请求超时（秒）
REQUEST_TIMEOUT = 30

# 数据库与照片目录（相对项目根）
DB_PATH = os.path.join(BASE_DIR, "gsc_orders.db")
IMAGE_DIR = os.path.join(BASE_DIR, "images")

# .env 路径（账号密码、用户 ID 等凭据只放这里，不写进代码）
ENV_PATH = os.path.join(BASE_DIR, ".env")

# GSC 登录会话 Cookie 的落盘路径：进程重启后回灌复用，避免每次都重走 CAS 登录。
# Cookie 属敏感凭据，此文件已加入 .gitignore，不入库。
SESSION_COOKIE_PATH = os.path.join(BASE_DIR, "gsc_core", "session_cookie.json")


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


# 当前用户 ID 的兼容回退值：正常登录后由 identity 模块从 GSC 自动获取并注入。
# 这里仅保留给「尚未登录却需发请求」的特殊场景，.env 无需配置。
CREATOR_ID = env_value("GSC_CREATOR_ID")
