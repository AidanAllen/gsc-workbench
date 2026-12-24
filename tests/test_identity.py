"""用户 ID 自动注入的契约测试：不在 .env 配置，登录后自动获取。

验证 identity 是抓取侧与加密侧的唯一来源，以及登录后能从 GSC
userinfos/data 接口拿到 userInfo.id 并写入。不依赖真实网络与生产库。

用法：python tests/test_identity.py
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gsc_core import identity  # noqa: E402
from gsc_core import common, track     # noqa: E402

RESULTS = []


def check(label, actual, expect):
    ok = actual == expect
    RESULTS.append((label, ok))
    print("%-4s %-42s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


class FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self.payload = payload
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        return FakeResponse(self.status_code, self.payload)


def main():
    # 用临时库隔离：set_creator_id 会把 ID 持久化到 gsc_session，避免污染真实库
    import shutil
    import tempfile
    tmp_dir = tempfile.mkdtemp(prefix="gsc_identity_")
    orig_db = common.DB_PATH
    common.DB_PATH = os.path.join(tmp_dir, "test.db")
    original = identity._creator_id
    try:
        # ---- 1. 写入与空值忽略 ----
        identity.set_creator_id("user-a")
        check("set 后可读取", identity.get_creator_id(), "user-a")
        identity.set_creator_id("")
        check("空值不覆盖已有值", identity.get_creator_id(), "user-a")
        identity.set_creator_id(None)
        check("None 不覆盖已有值", identity.get_creator_id(), "user-a")

        # ---- 2. 从 userinfos/data 的 id 字段获取 ----
        identity.set_creator_id("stale")
        sess = FakeSession(200, {"userInfo": {"id": "uuid-from-gsc", "userId": "x"}})
        got = identity.ensure_from_session(sess)
        check("取 userInfo.id", got, "uuid-from-gsc")
        check("请求地址指向 userinfos/data",
              sess.urls[0].endswith("/api/runtime/sys/v1.0/userinfos/data"), True)

        # ---- 3. id 缺失时回退 userId ----
        identity.set_creator_id("stale")
        identity.ensure_from_session(FakeSession(
            200, {"userInfo": {"userId": "uuid-from-userId"}}))
        check("id 缺失取 userId", identity.get_creator_id(), "uuid-from-userId")

        # ---- 4. 失败与异常均保留旧值 ----
        identity.set_creator_id("keep-me")
        identity.ensure_from_session(FakeSession(500, {}))
        check("HTTP 非 200 保留旧值", identity.get_creator_id(), "keep-me")
        identity.ensure_from_session(FakeSession(200, {}))
        check("无 userInfo 保留旧值", identity.get_creator_id(), "keep-me")
        identity.ensure_from_session(None)  # 触发 AttributeError，被内部吞掉
        check("会话异常保留旧值", identity.get_creator_id(), "keep-me")

        # ---- 5. 持久化到本地库，重启后可从库回填 ----
        check("set 后写入 gsc_session.creator_id",
              common.load_creator_id(), "keep-me")
        identity._creator_id = ""          # 模拟进程重启（内存清空）
        check("内存为空时从库回填", identity.get_creator_id(), "keep-me")
        identity._creator_id = "stale"
        check("内存有值时优先内存", identity.get_creator_id(), "stale")

        # ---- 6. 单一来源：抓取侧与加密侧引用同一模块 ----
        check("common 与 track 共用 identity 模块",
              common.identity is track.identity is identity, True)
        check("common 已无静态 USER_TOKEN 常量",
              hasattr(common, "USER_TOKEN"), False)
        check("track 已无静态 USER_TOKEN 引用",
              hasattr(track, "USER_TOKEN"), False)
    finally:
        identity._creator_id = original
        common.DB_PATH = orig_db
        shutil.rmtree(tmp_dir, ignore_errors=True)

    passed = sum(1 for _, ok in RESULTS if ok)
    print("\n合计 %d 项，通过 %d 项" % (len(RESULTS), passed))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
