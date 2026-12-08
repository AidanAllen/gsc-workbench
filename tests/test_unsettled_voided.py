"""作废单退出未结算重抓队列（统一同步实测发现，S4.5 的一部分）。

现象：YKTPre2026120600111 状态 5、带 CANCELTIME（作废处理），结算列永远为空，
每轮都被 unsettled_pound_orders() 捞出来重抓一次，直到 30 天账龄到期；
回执里的 unsettled_left 因此永远 ≥ 1，灰度收敛判断无法归零。

规则：订单 PREORDERSTATUS=5 或带 CANCELTIME → 不进队列。其余判据不变。

用法：python tests/test_unsettled_voided.py
"""

import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gsc_login import common as cm           # noqa: E402
from gsc_login import migrate_sync as ms     # noqa: E402
from gsc_login import track as tk            # noqa: E402

RESULTS = []


def check(label, actual, expect):
    ok = actual == expect
    RESULTS.append((label, ok))
    print("%-4s %-56s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


def make_db(tmpdir, name, migrate):
    path = os.path.join(tmpdir, name)
    conn = sqlite3.connect(path)
    try:
        cm.init_orders_table(conn)
    finally:
        conn.close()
    tk.DB_PATH = path
    tk.init_track_table()
    if migrate:
        ms.run(path)
    return path


def add_order(oid, status, cancel_time=None, raw_text=None):
    conn = sqlite3.connect(tk.DB_PATH)
    try:
        if raw_text is not None:
            conn.execute(
                "INSERT INTO orders(id, group_name, bill_code, raw_json) VALUES (?,?,?,?)",
                (oid, "已完成", "BC-" + oid, raw_text))
            conn.commit()
            return
        cm.save_orders(conn, "已完成", [{
            "ID": oid, "BILLCODE": "BC-" + oid,
            "PREORDERSTATUS": status, "CANCELTIME": cancel_time}])
    finally:
        conn.close()


def add_pound(oid, settle=None, deduct="0", days_ago=0):
    ts = (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S")
    conn = sqlite3.connect(tk.DB_PATH)
    try:
        conn.execute(
            "INSERT INTO track_pound(order_id, bill_code, settle_weight, total_deduct, fetched_at) "
            "VALUES (?,?,?,?,?)", (oid, "BC-" + oid, settle, deduct, ts))
        conn.commit()
    finally:
        conn.close()


def queue(**kw):
    return sorted(b for _oid, b in tk.unsettled_pound_orders(**kw))


def main():
    tmp = tempfile.mkdtemp(prefix="unsettled-voided-")

    # ---------- 迁移后的库（生成列 is_unsettled 分支） ----------
    make_db(tmp, "migrated.db", migrate=True)
    add_order("A", "4"); add_pound("A")                       # 普通未结算
    add_order("B", "5"); add_pound("B")                       # 状态 5 作废
    add_order("C", "4", cancel_time="2026-12-08 11:13:11"); add_pound("C")   # 带作废时间
    add_order("D", "4"); add_pound("D", settle="21.89", deduct="49.4")       # 已结算
    add_order("E", "5", cancel_time="2026-12-08 11:13:11")
    add_pound("E", settle="21.89", deduct="49.4")            # 作废但已结算：本来就不在队列
    add_pound("F")                                           # orders 表里没有对应订单
    add_order("G", "4", raw_text="{not json")                # raw_json 非法
    add_pound("G")
    add_order("H", "4"); add_pound("H", days_ago=40)         # 超龄

    q = queue()
    check("普通未结算单在队列", "BC-A" in q, True)
    check("状态 5 作废单退出队列", "BC-B" in q, False)
    check("带 CANCELTIME 的单退出队列", "BC-C" in q, False)
    check("已结算单不在队列", "BC-D" in q, False)
    check("作废且已结算的单不在队列", "BC-E" in q, False)
    check("orders 表无对应行时保持原行为（仍在队列）", "BC-F" in q, True)
    check("raw_json 非法不报错且保持原行为", "BC-G" in q, True)
    check("超过账龄的单仍被排除", "BC-H" in q, False)
    check("队列内容精确", q, ["BC-A", "BC-F", "BC-G"])
    check("limit 仍然生效", queue(limit=2), ["BC-A", "BC-F"])

    # ---------- 未迁移的旧库（回退到 OR 条件分支） ----------
    make_db(tmp, "legacy.db", migrate=False)
    add_order("A", "4"); add_pound("A")
    add_order("B", "5"); add_pound("B")
    add_order("C", "4", cancel_time="2026-12-08 11:13:11"); add_pound("C")
    add_order("H", "4"); add_pound("H", days_ago=40)
    check("旧库：作废单同样退出队列", queue(), ["BC-A"])
    check("旧库：不带账龄限制时超龄单回来", queue(max_age_days=None), ["BC-A", "BC-H"])

    total = len(RESULTS)
    passed = sum(1 for _, ok in RESULTS if ok)
    print("\n%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
