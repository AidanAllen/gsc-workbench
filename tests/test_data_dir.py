"""数据目录布局与旧路径自动迁移测试。

布局约定：data/ 放数据库 / 日志 / 凭据；项目根 images/ 放照片（与 data/ 分开）。

覆盖：
1. 旧位置数据库（含 -wal/-shm 伴生文件）、密钥、Cookie 与 logs/ 目录整体迁入 data/；
   曾放在 data/images/ 的照片搬回项目根 images/，内容不变、旧路径清空
2. 项目根 images/ 保持原位（不再搬进 data/）
3. 目标已存在时不覆盖；目录合并只搬目标不存在的文件；空 data/images 自动清理
4. 重复调用幂等
5. config 默认路径：data/ 四类路径在 data/ 下、IMAGE_DIR 在项目根 images/；显式环境变量优先

用法：python tests/test_data_dir.py
"""

import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gsc_core import config, storage  # noqa: E402

RESULTS = []


def check(label, condition, detail=""):
    RESULTS.append(bool(condition))
    print("%-4s %-46s %s" % ("PASS" if condition else "FAIL", label, detail))


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data)


def _read(path):
    with open(path, "rb") as fh:
        return fh.read()


def test_migrate_all():
    base = tempfile.mkdtemp(prefix="gsc_datadir_")
    try:
        _write(os.path.join(base, "gsc_orders.db"), b"DB")
        _write(os.path.join(base, "gsc_orders.db-wal"), b"WAL")
        _write(os.path.join(base, "gsc_orders.db-shm"), b"SHM")
        _write(os.path.join(base, ".gsc_cookie_key"), b"KEY")
        _write(os.path.join(base, "gsc_core", "session_cookie.json"), b"COOKIE")
        _write(os.path.join(base, "logs", "auth.json"), b"AUTH")
        # 曾放在 data/images 的照片（需搬回项目根 images/）
        _write(os.path.join(base, "data", "images", "ORDER1", "a.jpg"), b"IMG")
        _write(os.path.join(base, "data", "images", "ORDER1", "license", "b.jpg"), b"LIC")
        # 项目根 images 已在位（应保持原位）
        _write(os.path.join(base, "images", "ORDER0", "keep.jpg"), b"KEEP")

        moved = storage.migrate_legacy(base)
        data = os.path.join(base, "data")

        check("数据库迁移", _read(os.path.join(data, "gsc_orders.db")) == b"DB")
        check("WAL 伴生文件一起迁移", _read(os.path.join(data, "gsc_orders.db-wal")) == b"WAL")
        check("SHM 伴生文件一起迁移", _read(os.path.join(data, "gsc_orders.db-shm")) == b"SHM")
        check("Cookie 密钥迁移", _read(os.path.join(data, ".gsc_cookie_key")) == b"KEY")
        check("会话 Cookie 迁移",
              _read(os.path.join(data, "session_cookie.json")) == b"COOKIE")
        check("logs 目录迁移", _read(os.path.join(data, "logs", "auth.json")) == b"AUTH")
        check("data/images 照片搬回 images/（含子目录）",
              _read(os.path.join(base, "images", "ORDER1", "license", "b.jpg")) == b"LIC")
        check("原项目根 images 保持原位",
              _read(os.path.join(base, "images", "ORDER0", "keep.jpg")) == b"KEEP")
        check("data/images 已搬空移除", not os.path.exists(os.path.join(data, "images")))
        check("旧位置已清空",
              not any(os.path.exists(os.path.join(base, name)) for name in (
                  "gsc_orders.db", "gsc_orders.db-wal", "gsc_orders.db-shm",
                  ".gsc_cookie_key", os.path.join("gsc_core", "session_cookie.json"),
                  "logs")))
        check("返回迁移清单", len(moved) == 7, repr(moved))
        check("重复调用幂等", storage.migrate_legacy(base) == [])
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_no_overwrite_and_merge():
    base = tempfile.mkdtemp(prefix="gsc_datadir_")
    try:
        data = os.path.join(base, "data")
        _write(os.path.join(base, "gsc_orders.db"), b"OLD_DB")
        _write(os.path.join(data, "gsc_orders.db"), b"NEW_DB")
        _write(os.path.join(base, "logs", "existing.json"), b"LEGACY")
        _write(os.path.join(data, "logs", "existing.json"), b"KEEP")
        _write(os.path.join(base, "logs", "new.json"), b"NEW")
        # data/images 合并进项目根 images：同名不覆盖，新的补齐
        _write(os.path.join(data, "images", "ORDER1", "a.jpg"), b"OLD_IMG")
        _write(os.path.join(base, "images", "ORDER1", "a.jpg"), b"NEW_IMG")
        _write(os.path.join(data, "images", "ORDER2", "b.jpg"), b"B")

        storage.migrate_legacy(base)

        check("数据库目标已存在时不覆盖",
              _read(os.path.join(data, "gsc_orders.db")) == b"NEW_DB")
        check("logs 同名文件不覆盖",
              _read(os.path.join(data, "logs", "existing.json")) == b"KEEP")
        check("logs 新文件合并迁入", _read(os.path.join(data, "logs", "new.json")) == b"NEW")
        check("images 同名文件不覆盖",
              _read(os.path.join(base, "images", "ORDER1", "a.jpg")) == b"NEW_IMG")
        check("images 新目录合并迁入",
              _read(os.path.join(base, "images", "ORDER2", "b.jpg")) == b"B")
        check("被跳过的同名旧文件留在原处（不丢数据）",
              _read(os.path.join(data, "images", "ORDER1", "a.jpg")) == b"OLD_IMG")
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_empty_data_images_cleaned():
    """空的 data/images 目录直接清理，不算迁移。"""
    base = tempfile.mkdtemp(prefix="gsc_datadir_")
    try:
        os.makedirs(os.path.join(base, "data", "images"))
        moved = storage.migrate_legacy(base)
        check("空 data/images 被清理", not os.path.exists(os.path.join(base, "data", "images")))
        check("空目录不计入迁移清单", moved == [], repr(moved))
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_db_sidecar_rollback():
    """伴生文件被占用搬不走时，主库应回滚留在旧位置（避免库与 WAL 分离）。"""
    base = tempfile.mkdtemp(prefix="gsc_datadir_")
    try:
        _write(os.path.join(base, "gsc_orders.db"), b"DB")
        _write(os.path.join(base, "gsc_orders.db-wal"), b"WAL")
        data = os.path.join(base, "data")
        os.makedirs(data, exist_ok=True)

        real_move = storage._move_file

        def fake_move(src, dst):
            # 主库正常搬，WAL 模拟被占用失败
            if src.endswith(".db-wal"):
                return False
            return real_move(src, dst)

        storage._move_file = fake_move
        try:
            storage.migrate_legacy(base)
        finally:
            storage._move_file = real_move

        check("WAL 搬不走时主库回滚旧位置",
              os.path.exists(os.path.join(base, "gsc_orders.db")))
        check("回滚后 data/ 无孤主库",
              not os.path.exists(os.path.join(data, "gsc_orders.db")))
        check("旧 WAL 保持原位",
              _read(os.path.join(base, "gsc_orders.db-wal")) == b"WAL")
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_config_defaults():
    data_dir = os.path.abspath(config.DATA_DIR)
    check("DATA_DIR 为项目根 data/", data_dir == os.path.join(ROOT, "data"), data_dir)

    cases = (
        ("DB_PATH", "GSC_DB_PATH", "gsc_orders.db"),
        ("LOGS_DIR", "GSC_LOGS_DIR", "logs"),
        ("SESSION_COOKIE_PATH", "GSC_SESSION_COOKIE_PATH", "session_cookie.json"),
        ("COOKIE_KEY_PATH", "GSC_COOKIE_KEY_PATH", ".gsc_cookie_key"),
    )
    for attr, env_key, rel in cases:
        if config.env_value(env_key, "").strip():
            continue  # 显式覆盖时不按默认路径断言
        actual = os.path.abspath(getattr(config, attr))
        expect = os.path.join(data_dir, *rel.split("/"))
        check("%s 默认指向 data/%s" % (attr, rel), actual == expect, actual)

    if not config.env_value("GSC_IMAGE_DIR", "").strip():
        actual = os.path.abspath(config.IMAGE_DIR)
        expect = os.path.join(ROOT, "images")
        check("IMAGE_DIR 默认指向项目根 images/", actual == expect, actual)


def test_env_override():
    tmp = tempfile.mkdtemp(prefix="gsc_datadir_env_")
    try:
        env = os.environ.copy()
        env.update({
            "GSC_DB_PATH": os.path.join(tmp, "db.sqlite"),
            "GSC_IMAGE_DIR": os.path.join(tmp, "pics"),
            "GSC_LOGS_DIR": os.path.join(tmp, "login_logs"),
            "GSC_SESSION_COOKIE_PATH": os.path.join(tmp, "cookie.json"),
            "GSC_COOKIE_KEY_PATH": os.path.join(tmp, "cookie.key"),
        })
        code = (
            "import sys; sys.path.insert(0, %r)\n"
            "from gsc_core import config as c\n"
            "print('|'.join([c.DB_PATH, c.IMAGE_DIR, c.LOGS_DIR,"
            " c.SESSION_COOKIE_PATH, c.COOKIE_KEY_PATH]))\n" % ROOT
        )
        out = subprocess.check_output([sys.executable, "-c", code], env=env,
                                      text=True).strip().splitlines()[-1]
        actual = [os.path.abspath(p) for p in out.split("|")]
        expect = [os.path.abspath(os.path.join(tmp, n)) for n in (
            "db.sqlite", "pics", "login_logs", "cookie.json", "cookie.key")]
        check("显式环境变量覆盖优先于默认路径", actual == expect, repr(actual))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    test_migrate_all()
    test_no_overwrite_and_merge()
    test_empty_data_images_cleaned()
    test_db_sidecar_rollback()
    test_config_defaults()
    test_env_override()
    passed = sum(1 for ok in RESULTS if ok)
    print("\n合计 %d 项，通过 %d 项" % (len(RESULTS), passed))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
