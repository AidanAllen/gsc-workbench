"""多端登录会话上限测试：同账号最多 3 台并发，超出挤掉最早登录的那台。

覆盖：
1. 3 台以内全部有效；第 4 台登录时最早那台被挤下线，并发数恒为 3
2. 并发名额按账号独立计算，互不影响
3. IP 变化 / 过期 / 被管理员踢出 -> 会话作废并删除，不占名额，失效原因可回传前端
4. 管理员可按单个会话（sid）踢出，也可整账号踢出；sid 与账号不匹配时不动任何会话
5. 单端登出只删自己的会话，不影响同账号其他设备

用法：python tests/test_auth_sessions.py
"""

import os
import sys
import tempfile
import time
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from web import auth_service as A  # noqa: E402

PWD = "secret123"


def _isolate():
    """把认证/会话文件指向临时目录，避免污染真实 logs/。"""
    tmp = tempfile.mkdtemp(prefix="gsc_auth_")
    A.AUTH_FILE = os.path.join(tmp, "auth.json")
    A.SESSIONS_FILE = os.path.join(tmp, "sessions.json")
    A._LOCKOUT_FILE = os.path.join(tmp, "lockout.json")
    A._RSA_KEY_FILE = os.path.join(tmp, "auth_rsa.pem")
    A._sensitive_data = {}
    A.ensure_accounts()
    assert A.create_user("alice", PWD)[0], "创建测试账号 alice 失败"


def _login(username="alice", ip="1.1.1.1", remember=False):
    A.create_session(username, ip, remember)
    time.sleep(0.01)          # 保证 created 严格递增，淘汰顺序确定


def _tokens():
    return list(A._load_sessions().keys())


def case_max_three_evict_oldest():
    _isolate()
    for i in range(3):
        _login(ip="10.0.0.%d" % (i + 1))
    t1, t2, t3 = _tokens()
    assert len(_tokens()) == 3

    _login(ip="10.0.0.4")                      # 第 4 台，挤掉最早的第 1 台
    assert len(_tokens()) == 3, "并发数必须恒为 3"
    assert t1 not in _tokens()
    assert A.validate_session(t1, "10.0.0.1", {}) is None
    assert A.end_reason(t1) == "evicted", "被挤下线原因应为 evicted"
    assert A.validate_session(t2, "10.0.0.2", {}) is not None
    assert A.validate_session(t3, "10.0.0.3", {}) is not None

    _login(ip="10.0.0.5")                      # 再登一台，轮到第 2 台被挤
    assert len(_tokens()) == 3
    assert A.end_reason(t2) == "evicted"
    assert A.validate_session(t3, "10.0.0.3", {}) is not None


def case_quota_per_user():
    _isolate()
    assert A.create_user("bob", PWD)[0]
    for i in range(3):
        _login(ip="10.0.1.%d" % i)
        _login("bob", ip="10.0.2.%d" % i)
    assert len(_tokens()) == 6

    _login(ip="10.0.1.9")                      # alice 第 4 台不影响 bob
    assert len(_tokens()) == 6
    bob = [k for k, v in A._load_sessions().items() if v["username"] == "bob"]
    assert len(bob) == 3


def case_ip_change_frees_slot():
    _isolate()
    _login(ip="1.1.1.1")
    token = _tokens()[0]
    assert A.validate_session(token, "2.2.2.2", {}) is None
    assert token not in _tokens(), "IP 变化的失效会话应被删除，不占名额"
    assert A.end_reason(token) == "ip_changed"


def case_expired_not_occupy_quota():
    _isolate()
    stale = {"tok%d" % i: {"username": "alice", "role": "user", "ip": "9.9.9.9",
                           "created": 1000 + i, "expires": 1, "remember": False}
             for i in range(3)}
    A._save_sessions(stale)
    _login(ip="10.0.0.1")
    assert len(_tokens()) == 1, "过期会话应在登录时被清掉，不挤占并发名额"


def case_kick_by_sid():
    _isolate()
    for i in range(3):
        _login(ip="10.0.3.%d" % i)
    sids = [s["sid"] for s in A.list_active_sessions()]
    assert len(sids) == 3

    assert A.kick_user_sessions("alice", sids[0]) == 1
    left = [s["sid"] for s in A.list_active_sessions()]
    assert len(left) == 2 and sids[0] not in left

    assert A.kick_user_sessions("alice") == 2
    assert A.list_active_sessions() == []


def case_kick_sid_ownership():
    _isolate()
    assert A.create_user("bob", PWD)[0]
    A.create_session("bob", "10.0.4.1", False)
    bob_sid = A.list_active_sessions()[0]["sid"]
    assert A.kick_user_sessions("alice", bob_sid) == 0
    assert len(A.list_active_sessions()) == 1


def case_sid_matches_current_token():
    """列表里的 sid 必须能唯一标出「当前这台设备」的会话（前端靠它锁定不可踢的那行）。"""
    _isolate()
    for i in range(3):
        _login(ip="10.0.7.%d" % i)
    tokens = _tokens()
    listed = {s["sid"] for s in A.list_active_sessions()}
    for t in tokens:
        assert A.session_sid(t) in listed, "session_sid 应与列表 sid 同源"
    assert len(listed) == 3 and len({A.session_sid(t) for t in tokens}) == 3


def case_kick_reason():
    _isolate()
    A.create_session("alice", "10.0.5.1", False)
    token = _tokens()[0]
    A.kick_user_sessions("alice")
    assert A.validate_session(token, "10.0.5.1", {}) is None
    assert A.end_reason(token) == "kicked"


def case_logout_one_device():
    _isolate()
    for i in range(2):
        _login(ip="10.0.6.%d" % i)
    t1, t2 = _tokens()
    A.revoke_session(t1)
    assert len(_tokens()) == 1
    assert A.validate_session(t2, "10.0.6.1", {}) is not None


CASES = [case_max_three_evict_oldest, case_quota_per_user, case_ip_change_frees_slot,
         case_expired_not_occupy_quota, case_kick_by_sid, case_kick_sid_ownership,
         case_sid_matches_current_token, case_kick_reason, case_logout_one_device]


def main():
    failed = 0
    for case in CASES:
        try:
            case()
            print("PASS  %s" % case.__name__)
        except Exception:
            failed += 1
            print("FAIL  %s" % case.__name__)
            traceback.print_exc()
    print("\n%d/%d 通过" % (len(CASES) - failed, len(CASES)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
