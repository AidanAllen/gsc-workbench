"""日期筛选口径（录单日期 / 磅单日期）。

列表页与导出的日期范围有两种口径：
  - 录单（date_type="create"）：orders.created_time，预约单录入时间
  - 磅单（date_type="pound"） ：track_pound.enter_time，电子磅单入厂过磅时间
两者是不同的业务时间（录单在前、过磅在后，跨天很常见），必须能分别筛选，
且互不串味：不传 date_type 时按录单；非法值回退录单。

覆盖：两种口径各自命中/不命中、区间闭区间、起止颠倒自动交换、只给一端（单边）、
过期日期空结果、录单/磅单同一单分属不同天、无磅单订单不命中磅单口径、
无日期订单不被任何区间命中、作废/删除单仍被隐藏、非法 date_type 回退。

用法：python tests/test_date_filter.py
"""

import os
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gsc_core import common as cm           # noqa: E402

RESULTS = []


def check(label, actual, expect):
    ok = actual == expect
    RESULTS.append((label, ok))
    print("%-4s %-58s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


def use_db(path):
    cm.DB_PATH = path
    conn = sqlite3.connect(path)
    try:
        cm.init_orders_table(conn)
        conn.execute("""CREATE TABLE IF NOT EXISTS track_pound (
            order_id TEXT PRIMARY KEY, bill_code TEXT, sno TEXT,
            enter_time TEXT, out_time TEXT)""")
        conn.commit()
    finally:
        conn.close()


def put_order(oid, created, status="3"):
    conn = sqlite3.connect(cm.DB_PATH)
    try:
        cm.save_orders(conn, "进行中", [{
            "ID": oid, "BILLCODE": "BC-" + oid, "PREORDERSTATUS": status,
            "CREATEDTIME": created, "CARNUM": "桂D0000" + oid[-1],
        }])
    finally:
        conn.close()


def put_pound(oid, enter, sno=None):
    sno = sno or ("MP" + oid)
    conn = sqlite3.connect(cm.DB_PATH)
    try:
        conn.execute("INSERT OR REPLACE INTO track_pound "
                     "(order_id, bill_code, sno, enter_time) VALUES (?,?,?,?)",
                     (oid, "BC-" + oid, sno, enter))
        conn.commit()
    finally:
        conn.close()


def ids(**kw):
    return sorted(r["id"] for r in cm.query_orders(**kw))


def main():
    tmp = tempfile.mkdtemp(prefix="date-filter-")
    use_db(os.path.join(tmp, "orders.db"))

    # 录单与磅单刻意错开：O1 跨天、O2 同日、O3 无磅单、O4 同日、O5 磅单早于录单
    put_order("O1", "2026-12-01 09:00:00")
    put_order("O2", "2026-12-02 23:59:59")
    put_order("O3", "2026-12-02 00:01:00")          # 没磅单
    put_order("O4", "2026-12-03 10:00:00")
    put_order("O5", "2026-12-04 08:00:00")
    put_pound("O1", "2026-12-02 09:00:00")
    put_pound("O2", "2026-12-02 23:00:00")
    put_pound("O4", "2026-12-03 12:00:00")
    put_pound("O5", "2026-12-01 20:00:00")

    # ---- 录单口径 ----
    check("录单 12-02 命中当天录入的 O2/O3",
          ids(enter_date_start="2026-12-02", enter_date_end="2026-12-02",
              date_type="create"), ["O2", "O3"])
    check("录单 12-02~12-03 闭区间两端都含",
          ids(enter_date_start="2026-12-02", enter_date_end="2026-12-03",
              date_type="create"), ["O2", "O3", "O4"])
    check("不传 date_type 默认按录单",
          ids(enter_date_start="2026-12-02", enter_date_end="2026-12-02"),
          ["O2", "O3"])
    check("非法 date_type 回退录单",
          ids(enter_date_start="2026-12-02", enter_date_end="2026-12-02",
              date_type="whatever"), ["O2", "O3"])

    # ---- 磅单口径 ----
    check("磅单 12-02 命中磅单当天的 O1/O2",
          ids(enter_date_start="2026-12-02", enter_date_end="2026-12-02",
              date_type="pound"), ["O1", "O2"])
    check("磅单口径不会命中无磅单的 O3",
          "O3" in ids(enter_date_start="2026-12-01", enter_date_end="2026-12-04",
                      date_type="pound"), False)
    check("磅单 12-01 命中过磅早于录单的 O5",
          ids(enter_date_start="2026-12-01", enter_date_end="2026-12-01",
              date_type="pound"), ["O5"])
    check("同一单可分别落在不同口径的不同天",
          (ids(enter_date_start="2026-12-04", enter_date_end="2026-12-04",
               date_type="create"),
           ids(enter_date_start="2026-12-01", enter_date_end="2026-12-01",
               date_type="pound")), (["O5"], ["O5"]))
    check("磅单口径每行都带磅单",
          all(r["_pound"] for r in cm.query_orders(
              enter_date_start="2026-12-01", enter_date_end="2026-12-04",
              date_type="pound")), True)

    # ---- 起止颠倒 / 单边 / 空区间 ----
    check("起止颠倒自动交换（磅单）",
          ids(enter_date_start="2026-12-03", enter_date_end="2026-12-02",
              date_type="pound"), ["O1", "O2", "O4"])
    check("只给开始（录单）",
          ids(enter_date_start="2026-12-03", date_type="create"), ["O4", "O5"])
    check("只给结束（磅单）",
          ids(enter_date_end="2026-12-02", date_type="pound"), ["O1", "O2", "O5"])
    check("无数据日期返回空",
          ids(enter_date_start="2030-01-01", enter_date_end="2030-01-02",
              date_type="pound"), [])
    check("不传日期不筛选", len(cm.query_orders()), 5)

    # ---- 作废单仍命中；线上物理删除单不再命中 ----
    conn = sqlite3.connect(cm.DB_PATH)
    try:
        conn.execute("UPDATE orders SET voided=1 WHERE id='O2'")
        conn.execute("UPDATE orders SET deleted=1 WHERE id='O3'")
        conn.commit()
    finally:
        conn.close()
    # 作废单（voided）仍属于「已完成」，继续命中筛选（与线上 Total 口径一致）
    check("作废单仍命中录单口径",
          ids(enter_date_start="2026-12-02", enter_date_end="2026-12-02",
              date_type="create"), ["O2"])
    # 删除单（deleted）隐藏，O3 不再命中；O2 作废但仍在，磅单口径命中 O1/O2
    check("删除单不再命中磅单口径",
          ids(enter_date_start="2026-12-02", enter_date_end="2026-12-02",
              date_type="pound"), ["O1", "O2"])

    # ---- 无日期订单不被任何区间命中 ----
    put_order("O9", "")
    check("无录单时间的单不被录单区间命中",
          "O9" in ids(enter_date_start="0001-01-01", enter_date_end="9999-12-31",
                      date_type="create"), False)
    check("无录单时间的单仍出现在不筛日期时",
          "O9" in ids(), True)

    total = len(RESULTS)
    passed = sum(1 for _, ok in RESULTS if ok)
    print("\n%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
