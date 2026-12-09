"""批量抓取的跳过分类测试（S3.2）。

「跳过」以前是一个混装的口袋：没入场、被锁、重复、失败全算 skip，
日志上分不清是正常还是出了问题。这里锁住拆分后的口径：

1. no_inspection（正常未入场）与 failed（真失败）必须分开计数
2. 同一轮里同一个订单只抓一次，第二次记 dedup
3. 每条跳过都要落 sync_skip_log，能按单号反查
4. 后续成功抓到同一订单时，挂着的 pending 记录要被标成 covered
5. 跳过绝不并入成功数

用法：python tests/test_skip_classify.py
"""

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gsc_login import common as cm          # noqa: E402
from gsc_login import migrate_sync as ms    # noqa: E402
from gsc_login import track as tk           # noqa: E402

RESULTS = []
_ORIG = {}


def check(label, actual, expect):
    ok = actual == expect
    RESULTS.append((label, ok))
    print("%-4s %-46s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


def fresh_db(tmpdir):
    path = os.path.join(tmpdir, "skip.db")
    tk.DB_PATH = path
    cm.DB_PATH = path
    tk.init_track_table()
    import sqlite3
    conn = sqlite3.connect(path)
    try:
        cm.init_orders_table(conn)      # 迁移脚本会给 orders 加列，先建出来
    finally:
        conn.close()
    ms.run(path)
    return path


def patch(**fakes):
    """临时替换 track 里的取数函数，避免测试发真实请求。"""
    for name, fn in fakes.items():
        _ORIG.setdefault(name, getattr(tk, name))
        setattr(tk, name, fn)


def restore():
    for name, fn in _ORIG.items():
        setattr(tk, name, fn)
    _ORIG.clear()


POUND_ROW = {
    "SERIALNUMBER": "SN1",
    "SOURCEID_VEHICLENO": "粤A11111",
    "SOURCEID_GROSSWEIGHT": 35.5,
    "SOURCEID_TAREWEIGHT": 15.5,
    "UDEC3": "",
    "TOTALDEDUCTIONPOINTS": "0",
}


def case_classify(tmp):
    print("\n-- 场景 1：四类跳过分开计数 --")
    fresh_db(tmp)
    # 订单 NOI 无质检ID；订单 FAIL 磅单查询失败；订单 OK 正常
    patch(query_inspection_id=lambda s, oid: None if oid == "NOI" else "IID-" + oid,
          query_pound=lambda s, iid: None if iid == "IID-FAIL" else dict(POUND_ROW),
          fetch_photos=lambda *a, **k: 0,
          fetch_license_photos=lambda *a, **k: 0)

    res = tk.fetch_pound_for_orders(
        None, [("NOI", "B-NOI"), ("FAIL", "B-FAIL"), ("OK", "B-OK")],
        with_images=False, scope="new", task_key="orders", owner="pid-1")

    check("成功 1 笔", res["ok"], 1)
    check("写入 1 行", res["written"], 1)
    check("未入场计入 skip", res["by_reason"].get("no_inspection"), 1)
    check("真失败计入 failed", res["by_reason"].get("failed"), 1)
    check("failed 计数", res["failed"], 1)
    check("skip 只含非失败项", res["skip"], 1)
    check("跳过不并入成功", res["ok"] + res["skip"] + res["failed"], 3)

    rows = cm.query_skip_records(limit=10)
    reasons = sorted(r["reason"] for r in rows)
    check("两条跳过都留痕", len(rows), 2)
    check("留痕原因正确", reasons, ["failed", "no_inspection"])
    check("留痕带来源任务", {r["source_task"] for r in rows}, {"orders"})
    check("能按单号反查", len(cm.query_skip_records(bill_code="B-NOI")), 1)


def case_dedup(tmp):
    print("\n-- 场景 2：同轮重复只抓一次 --")
    fresh_db(tmp)
    calls = []

    def fake_iid(s, oid):
        calls.append(oid)
        return "IID"

    patch(query_inspection_id=fake_iid,
          query_pound=lambda s, iid: dict(POUND_ROW),
          fetch_photos=lambda *a, **k: 0,
          fetch_license_photos=lambda *a, **k: 0)

    res = tk.fetch_pound_for_orders(
        None, [("DUP", "B-DUP"), ("DUP", "B-DUP")],
        with_images=False, scope="new", task_key="orders", owner="pid-1")

    check("只请求了一次", calls, ["DUP"])
    check("成功 1 笔", res["ok"], 1)
    check("重复的记 dedup", res["by_reason"].get("dedup"), 1)
    check("dedup 属于跳过而非失败", (res["skip"], res["failed"]), (1, 0))


def case_resolve(tmp):
    print("\n-- 场景 3：后续抓成功要把 pending 标成 covered --")
    fresh_db(tmp)
    patch(query_inspection_id=lambda s, oid: None,
          query_pound=lambda s, iid: None,
          fetch_photos=lambda *a, **k: 0,
          fetch_license_photos=lambda *a, **k: 0)
    tk.fetch_pound_for_orders(None, [("LATE", "B-LATE")], with_images=False,
                              scope="new", task_key="orders", owner="pid-1")
    check("先挂一条 pending", cm.query_skip_records(bill_code="B-LATE")[0]["final_status"],
          "pending")

    restore()
    patch(query_inspection_id=lambda s, oid: "IID",
          query_pound=lambda s, iid: dict(POUND_ROW),
          fetch_photos=lambda *a, **k: 0,
          fetch_license_photos=lambda *a, **k: 0)
    tk.fetch_pound_for_orders(None, [("LATE", "B-LATE")], with_images=False,
                              scope="new", task_key="orders", owner="pid-2")
    rec = cm.query_skip_records(bill_code="B-LATE")[0]
    check("pending 已转 covered", rec["final_status"], "covered")
    check("记下谁补上的", rec["covered_by"], "pid-2")


def case_resolve_scope(tmp):
    print("\n-- 场景 5：只覆盖真抓成功的，no_inspection 不能误标 covered --")
    fresh_db(tmp)
    cm.append_skip_record("no_inspection", source_task="orders", order_id="NOI2",
                          bill_code="B-NOI2")
    cm.append_skip_record("no_inspection", source_task="orders", order_id="OK2",
                          bill_code="B-OK2")
    patch(query_inspection_id=lambda s, oid: None if oid == "NOI2" else "IID-OK2",
          query_pound=lambda s, iid: dict(POUND_ROW),
          fetch_photos=lambda *a, **k: 0,
          fetch_license_photos=lambda *a, **k: 0)
    res = tk.fetch_pound_for_orders(
        None, [("NOI2", "B-NOI2"), ("OK2", "B-OK2")],
        with_images=False, scope="new", task_key="orders", owner="pid-3")
    check("本轮成功 1 笔", res["ok"], 1)
    check("无质检ID 仍挂 pending",
          cm.query_skip_records(bill_code="B-NOI2")[0]["final_status"], "pending")
    check("只有真抓到的才标 covered",
          cm.query_skip_records(bill_code="B-OK2")[0]["final_status"], "covered")


def case_no_record(tmp):
    print("\n-- 场景 4：手动抓取可以不落拦截记录 --")
    fresh_db(tmp)
    patch(query_inspection_id=lambda s, oid: None,
          query_pound=lambda s, iid: None,
          fetch_photos=lambda *a, **k: 0,
          fetch_license_photos=lambda *a, **k: 0)
    res = tk.fetch_pound_for_orders(None, [("X", "B-X")], with_images=False,
                                    scope="new", record_skips=False)
    check("仍然分类计数", res["by_reason"].get("no_inspection"), 1)
    check("但没有落库", len(cm.query_skip_records(limit=10)), 0)


def main():
    try:
        with tempfile.TemporaryDirectory() as tmp:
            case_classify(tmp)
        restore()
        with tempfile.TemporaryDirectory() as tmp:
            case_dedup(tmp)
        restore()
        with tempfile.TemporaryDirectory() as tmp:
            case_resolve(tmp)
        restore()
        with tempfile.TemporaryDirectory() as tmp:
            case_no_record(tmp)
        restore()
        with tempfile.TemporaryDirectory() as tmp:
            case_resolve_scope(tmp)
    finally:
        restore()

    failed = [l for l, ok in RESULTS if not ok]
    print("\n%d 项断言，%d 通过，%d 失败" % (len(RESULTS), len(RESULTS) - len(failed), len(failed)))
    for l in failed:
        print("  失败：%s" % l)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
