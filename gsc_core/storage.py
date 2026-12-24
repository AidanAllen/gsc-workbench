"""数据目录布局与旧路径自动迁移。

运行数据分两处存放（本机与 Docker 挂载卷同构）：
    data/gsc_orders.db          SQLite 主库
    data/logs/                  工作台账号 / 会话 / RSA 密钥 / 运行日志 / 数据库备份
    data/session_cookie.json    GSC 登录 Cookie（AES-256-GCM 密文）
    data/.gsc_cookie_key        Cookie 加密密钥
    images/                     质检 / 过磅照片（体积大，与 data/ 分开，便于独立挂载与备份）

旧版本这些数据散落在项目根（gsc_orders.db、logs/、.gsc_cookie_key、
gsc_core/session_cookie.json），首次以新版本启动时 migrate_legacy() 会把旧位置
数据搬进 data/。曾放在 data/images/ 的照片则搬回项目根 images/（与 data/ 分离）：
- 幂等：新位置已存在的文件不覆盖，重复调用无副作用；
- 安全：SQLite 主库与 -journal / -wal / -shm 伴生文件一起迁移，搬不动则整体回滚；
- 失败不阻断：文件被占用等原因搬不走时返回已迁移项，由 config 按路径是否存在
  回退旧路径，服务仍可启动。
"""

import os
import shutil

DATA_DIR_NAME = "data"
IMAGES_DIR_NAME = "images"
DB_NAME = "gsc_orders.db"
DB_SIDECARS = ("-journal", "-wal", "-shm")

# 旧位置（相对项目根） → 新位置（相对 data/）
LEGACY_FILES = (
    (".gsc_cookie_key", ".gsc_cookie_key"),
    (os.path.join("gsc_core", "session_cookie.json"), "session_cookie.json"),
)
LEGACY_DIRS = (
    ("logs", "logs"),
)


def _move_file(src, dst):
    """搬单个文件；目标已存在时不覆盖。返回是否真的搬动了文件。"""
    if not os.path.exists(src) or os.path.exists(dst):
        return False
    try:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        try:
            os.replace(src, dst)            # 同盘原子重命名
        except OSError:
            shutil.move(src, dst)           # 跨盘：复制后删除
        return True
    except OSError:
        return False


def _move_dir(src, dst):
    """搬整个目录：新位置不存在则整目录重命名；已存在则逐项合并（同名不覆盖）。"""
    if not os.path.isdir(src) or os.path.islink(src):
        return False
    if not os.path.exists(dst):
        try:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                os.replace(src, dst)
            except OSError:
                shutil.move(src, dst)
            return True
        except OSError:
            pass
    # 目标已存在（或整目录重命名失败）：逐项合并，尽量把旧目录搬空
    moved = False
    try:
        os.makedirs(dst, exist_ok=True)
        for name in os.listdir(src):
            s, d = os.path.join(src, name), os.path.join(dst, name)
            if os.path.isdir(s) and not os.path.islink(s):
                if _move_dir(s, d):
                    moved = True
            elif _move_file(s, d):
                moved = True
        if not os.listdir(src):
            os.rmdir(src)
    except OSError:
        pass
    return moved


def _migrate_db(base_dir, data_dir, moved):
    """SQLite 主库与伴生文件一起迁移；任一侧车搬不走则整体回滚，避免库与 WAL 分离。"""
    src = os.path.join(base_dir, DB_NAME)
    dst = os.path.join(data_dir, DB_NAME)
    if not os.path.exists(src) or os.path.exists(dst):
        return
    sidecars = [s for s in DB_SIDECARS if os.path.exists(src + s)]
    if not _move_file(src, dst):
        return
    for suffix in sidecars:
        if not _move_file(src + suffix, dst + suffix):
            # 回滚：已搬的伴生文件与主库放回旧位置，本次不迁移数据库
            for s in sidecars:
                back, cur = src + s, dst + s
                if os.path.exists(cur) and not os.path.exists(back):
                    try:
                        os.replace(cur, back)
                    except OSError:
                        pass
            try:
                os.replace(dst, src)
            except OSError:
                pass
            return
    moved.append(f"{DB_NAME} -> data/{DB_NAME}")
    for suffix in sidecars:
        moved.append(f"{DB_NAME}{suffix} -> data/{DB_NAME}{suffix}")


def _migrate_images(base_dir, data_dir, moved):
    """照片目录从 data/images 搬回项目根 images（与 data/ 分离）；同名不覆盖。"""
    src = os.path.join(data_dir, IMAGES_DIR_NAME)
    dst = os.path.join(base_dir, IMAGES_DIR_NAME)
    if not os.path.isdir(src) or os.path.islink(src):
        return
    try:
        if not os.listdir(src):          # 空目录直接清理，不算迁移
            os.rmdir(src)
            return
    except OSError:
        pass
    if _move_dir(src, dst):
        moved.append(f"data/{IMAGES_DIR_NAME}/ -> {IMAGES_DIR_NAME}/")


def migrate_legacy(base_dir):
    """归位旧数据：项目根旧文件 → data/，data/images → 项目根 images/，返回迁移说明列表。

    始终确保 data/ 目录存在（新库 / 首次启动依赖它）；不抛异常。
    """
    data_dir = os.path.join(base_dir, DATA_DIR_NAME)
    moved = []
    try:
        os.makedirs(data_dir, exist_ok=True)
    except OSError:
        return moved
    _migrate_db(base_dir, data_dir, moved)
    _migrate_images(base_dir, data_dir, moved)
    for legacy_rel, new_rel in LEGACY_FILES:
        if _move_file(os.path.join(base_dir, legacy_rel), os.path.join(data_dir, new_rel)):
            moved.append(f"{legacy_rel} -> data/{new_rel}")
    for legacy_rel, new_rel in LEGACY_DIRS:
        if _move_dir(os.path.join(base_dir, legacy_rel), os.path.join(data_dir, new_rel)):
            moved.append(f"{legacy_rel}/ -> data/{new_rel}/")
    return moved
