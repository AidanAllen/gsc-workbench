"""租约与拦截记录测试（S3.1 + S3.4）。

验证的是「多开窗口时不会两个进程各写一遍」这件事的两个地基：
1. sync_lease 跨进程互斥：同 scope 只有一个持有者，过期可抢，不能误删别人的锁
2. sync_skip_log 留痕：被挡住的变更必须有记录、能被后续成功覆盖、能按单号反查

用法：python tests/test_sync_lock.py
"""

import multiprocessing as mp
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gsc_login import common as cm          # noqa: E402
from gsc_login import sync_lock as sl       # noqa: E402

RESULTS = []


def check(label, actual, expect):
    ok = actual == expect
    RESULTS.append((label, ok))
    print("%-4s %-46s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


def _race_worker(path, owner, q):
    """子进程：抢一次锁，把结果塞回队列。"""
    import traceback
    try:
        ok, _holder = sl.acquire(sl.SCOPE_POUND, owner, db_path=path)
        q.put((owner, ok))
    except Exception as e:                      # 抢锁本身不该抛错
        q.put((owner, "error:%s\n%s" % (e, traceback.format_exc())))


def case_basic(db):
    print("\n-- 场景 1：互斥与身份校验 --")
    ok, who = sl.acquire(sl.SCOPE_POUND, "owner-A", task_key="orders", db_path=db)
    check("首次拿锁成功", ok, True)
    check("返回的持有者是自己", who, "owner-A")

    ok, who = sl.acquire(sl.SCOPE_POUND, "owner-B", task_key="completed", db_path=db)
    check("同 scope 第二次拿不到", ok, False)
    check("告知当前持有者", who, "owner-A")

    check("不同 scope 不受影响",
          sl.acquire(sl.SCOPE_ORDER, "owner-B", db_path=db)[0], True)

    h = sl.holder(sl.SCOPE_POUND, db_path=db)
    check("holder 能查到持有者", h["owner"], "owner-A")
    check("holder 标记未过期", h["expired"], False)

    check("别人续租失败", sl.renew(sl.SCOPE_POUND, "owner-B", db_path=db), False)
    check("自己续租成功", sl.renew(sl.SCOPE_POUND, "owner-A", db_path=db), True)

    check("别人释放不掉", sl.release(sl.SCOPE_POUND, "owner-B", db_path=db), False)
    check("自己释放成功", sl.release(sl.SCOPE_POUND, "owner-A", db_path=db), True)
    check("释放后 holder 为空", sl.holder(sl.SCOPE_POUND, db_path=db) is None, True)
    check("释放后别人能拿到",
          sl.acquire(sl.SCOPE_POUND, "owner-B", db_path=db)[0], True)


def case_expired(db):
    print("\n-- 场景 2：过期租约可被抢占 --")
    ok, _ = sl.acquire(sl.SCOPE_POUND, "owner-dead", ttl=-1, db_path=db)
    check("先放一把已过期的锁", ok, True)
    check("确认它已过期", sl.holder(sl.SCOPE_POUND, db_path=db)["expired"], True)
    ok, who = sl.acquire(sl.SCOPE_POUND, "owner-alive", db_path=db)
    check("过期锁不挡住后来者", ok, True)
    check("抢占后持有者换人", who, "owner-alive")


def case_cross_process(db):
    print("\n-- 场景 3：两个进程同时抢同一把锁 --")
    q = mp.Queue()
    procs = [mp.Process(target=_race_worker, args=(db, "proc-%d" % i, q)) for i in range(2)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=30)
    got = []
    while not q.empty():
        got.append(q.get())
    winners = [owner for owner, ok in got if ok is True]
    check("两个进程都给出了结果", len(got), 2)
    check("只有一个进程拿到锁", len(winners), 1)
    check("没有进程报错", [r for r in got if isinstance(r[1], str)], [])
    h = sl.holder(sl.SCOPE_POUND, db_path=db)
    check("库里的持有者就是那个赢家", h["owner"], winners[0] if winners else None)


def case_make_owner():
    print("\n-- 场景 4：owner 标识可辨认 --")
    o = sl.make_owner("orders", "s1")
    check("包含进程号", str(os.getpid()) in o, True)
    check("包含任务与会话", o.endswith("-s1-orders"), True)


def case_skip_log(db):
    print("\n-- 场景 5：拦截记录留痕 --")
    cm.DB_PATH = db
    rid = cm.append_skip_record("locked", source_task="completed", source_owner="pid-1",
                                order_id="OID1", bill_code="BILL1", covered_by="pid-2")
    check("写入返回行 id", bool(rid), True)

    cm.append_skip_record("dedup", source_task="orders", source_owner="pid-1",
                          order_id="OID2", bill_code="BILL2")
    cm.append_skip_record("no_inspection", source_task="orders", source_owner="pid-1",
                          order_id="OID3", bill_code="BILL3")

    rows = cm.query_skip_records(limit=10)
    check("三条记录都在", len(rows), 3)
    by_code = {r["bill_code"]: r for r in rows}
    check("有覆盖方即为 covered", by_code["BILL1"]["final_status"], "covered")
    check("无覆盖方为 pending", by_code["BILL2"]["final_status"], "pending")
    check("按单号能反查", len(cm.query_skip_records(bill_code="BILL2")), 1)
    check("按原因能筛", len(cm.query_skip_records(reason="no_inspection")), 1)

    n = cm.resolve_skip_records(bill_codes=["BILL2"], covered_by="pid-9")
    check("补抓成功后 pending 转 covered", n, 1)
    check("状态确实变了",
          cm.query_skip_records(bill_code="BILL2")[0]["final_status"], "covered")
    check("覆盖方被记下",
          cm.query_skip_records(bill_code="BILL2")[0]["covered_by"], "pid-9")
    check("已 covered 的不会被重复计入",
          cm.resolve_skip_records(bill_codes=["BILL1", "BILL2"]), 0)

    s = cm.skip_summary(since_hours=24)
    check("汇总按原因分组", s.get("dedup"), 1)
    check("汇总包含 locked", s.get("locked"), 1)
    check("更早的时间窗查不到", cm.skip_summary(since_hours=-1), {})


def main():
    with tempfile.TemporaryDirectory() as tmp:
        db = os.path.join(tmp, "lock.db")
        case_basic(db)
        case_make_owner()
    with tempfile.TemporaryDirectory() as tmp:
        case_expired(os.path.join(tmp, "lock2.db"))
    with tempfile.TemporaryDirectory() as tmp:
        case_cross_process(os.path.join(tmp, "lock3.db"))
    with tempfile.TemporaryDirectory() as tmp:
        case_skip_log(os.path.join(tmp, "skip.db"))

    failed = [l for l, ok in RESULTS if not ok]
    print("\n%d 项断言，%d 通过，%d 失败" % (len(RESULTS), len(RESULTS) - len(failed), len(failed)))
    for l in failed:
        print("  失败：%s" % l)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
