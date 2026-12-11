"""作废单标记（预约作废 5 / 过号作废 6）。

按前端列表设计元数据（MobileForm/getAll）的权威口径：
PREORDERSTATUS = 5（预约作废）或 6（过号作废）即作废，用 voided 标记。
作废单仍属于「已完成」分组，计入列表 / 统计 / 导出（与线上 getListPage 的
Total 口径一致），仅在未结算重抓队列等抓取层排除；线上物理删除（deleted）
仍统一隐藏。状态回转时标记自动归零。

覆盖：新库建列、旧库迁移回填与幂等、字符串/数字状态、状态回转、
列表/统计/导出口径、与 deleted 标记并存、json 非法不报错。

用法：python tests/test_voided_hidden.py
"""

import json
import os
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gsc_core import common as cm           # noqa: E402
from gsc_core import export_excel as ex      # noqa: E402
from gsc_core import track as tk            # noqa: E402

RESULTS = []


def check(label, actual, expect):
    ok = actual == expect
    RESULTS.append((label, ok))
    print("%-4s %-56s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


def use_db(path):
    cm.DB_PATH = path
    tk.DB_PATH = path
    conn = sqlite3.connect(path)
    try:
        conn.execute("""CREATE TABLE IF NOT EXISTS track_pound (
            order_id TEXT PRIMARY KEY, bill_code TEXT, settle_weight TEXT,
            total_deduct TEXT, fetched_at TEXT)""")
        conn.commit()
    finally:
        conn.close()


def put(oid, status, **extra):
    conn = sqlite3.connect(cm.DB_PATH)
    try:
        row = {"ID": oid, "BILLCODE": "BC-" + oid,
               "PREORDERSTATUS": status,
               "ENTERTIME": "2026-12-08 10:00:00"}
        row.update(extra)
        cm.save_orders(conn, "已完成", [row])
    finally:
        conn.close()


def flag(oid, col="voided"):
    conn = sqlite3.connect(cm.DB_PATH)
    try:
        row = conn.execute("SELECT %s FROM orders WHERE id=?" % col, (oid,)).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def main():
    tmp = tempfile.mkdtemp(prefix="voided-hidden-")
    path = os.path.join(tmp, "orders.db")
    conn = sqlite3.connect(path)
    try:
        cm.init_orders_table(conn)
    finally:
        conn.close()
    use_db(path)

    cols = {r[1] for r in sqlite3.connect(path).execute("PRAGMA table_info(orders)")}
    check("新库含 voided 列", "voided" in cols, True)
    check("新库含 deleted 列", "deleted" in cols, True)

    put("A", "4")
    put("B", "5")                       # 预约作废
    put("C", "6")                       # 过号作废
    put("D", 5)                         # 数字型状态也要识别
    put("E", "7")                       # 已叫号，不作废
    check("状态 4 不标作废", flag("A"), 0)
    check("状态 5（字符串）标作废", flag("B"), 1)
    check("状态 6（过号作废）标作废", flag("C"), 1)
    check("状态 5（数字）标作废", flag("D"), 1)
    check("状态 7 不标作废", flag("E"), 0)

    put("B", "4")
    check("状态回转 5→4 标记归零", flag("B"), 0)
    put("B", "5")
    check("再次作废可重新标记", flag("B"), 1)

    codes = [r["bill_code"] for r in cm.query_orders()]
    # 作废单（预约作废5/过号作废6）不再从展示层隐藏，仍计入「已完成」，
    # 与线上 getListPage 的 Total 口径一致；只有线上物理删除（deleted）才隐藏。
    check("列表含预约作废单", "BC-B" in codes, True)
    check("列表含过号作废单", "BC-C" in codes, True)
    check("列表保留正常完成单", "BC-A" in codes, True)
    # 此刻库中 A/B/C/D/E 均在已完成分组且均非 deleted：A(4) B(5) C(6) D(5) E(7)
    check("统计含作废单", cm.db_stats()["groups"].get("已完成"), 5)

    exp_codes = [r["sno"] for r in ex.collect_rows(group="已完成")]
    check("导出含预约作废单", "BC-B" in exp_codes, True)
    check("导出含过号作废单", "BC-C" in exp_codes, True)
    check("导出保留正常完成单", "BC-A" in exp_codes, True)

    # 与 deleted 并存：线上物理删除的单即使状态不是 5/6 也要隐藏
    put("F", "4")
    cm.mark_order_deleted("F")
    check("deleted 与 voided 标记相互独立", (flag("F", "deleted"), flag("F")), (1, 0))
    check("deleted 单也被列表过滤", "BC-F" in [r["bill_code"] for r in cm.query_orders()], False)
    put("F", "4")
    check("线上重现后 deleted 自动复活", flag("F", "deleted"), 0)

    # 旧库迁移：只有旧列，已有作废单要回填
    old = os.path.join(tmp, "old.db")
    c = sqlite3.connect(old)
    c.execute("""CREATE TABLE orders (
        id TEXT PRIMARY KEY, group_name TEXT, bill_code TEXT, raw_json TEXT)""")
    c.executemany("INSERT INTO orders VALUES (?,?,?,?)", [
        ("O5", "已完成", "BC-O5", json.dumps({"PREORDERSTATUS": "5"})),
        ("O6", "已完成", "BC-O6", json.dumps({"PREORDERSTATUS": 6})),
        ("O4", "已完成", "BC-O4", json.dumps({"PREORDERSTATUS": "4"})),
        ("OB", "已完成", "BC-OB", "{not json"),
    ])
    c.commit()
    c.close()
    use_db(old)
    c = sqlite3.connect(old)
    cm.init_orders_table(c)
    c.close()
    check("旧库迁移补 voided 列",
          "voided" in {r[1] for r in sqlite3.connect(old).execute("PRAGMA table_info(orders)")}, True)
    check("旧库状态 5 回填", flag("O5"), 1)
    check("旧库状态 6（数字）回填", flag("O6"), 1)
    check("旧库正常单不回填", flag("O4"), 0)
    check("旧库 json 非法不报错", flag("OB"), 0)
    c = sqlite3.connect(old)
    cm.init_orders_table(c)
    c.close()
    check("迁移重复执行幂等", (flag("O5"), flag("O4")), (1, 0))

    # 未结算队列：状态 6 也要排除（与 voided 口径一致）
    use_db(path)
    tk.init_track_table()
    for oid, status in (("P4", "4"), ("P6", "6")):
        put(oid, status)
        c = sqlite3.connect(path)
        c.execute("INSERT OR REPLACE INTO track_pound"
                  "(order_id,bill_code,settle_weight,total_deduct,fetched_at) VALUES (?,?,?,?,?)",
                  (oid, "BC-" + oid, None, "0", "2026-12-08 12:00:00"))
        c.commit()
        c.close()
    q = [b for _o, b in tk.unsettled_pound_orders()]
    check("未结算队列保留正常单", "BC-P4" in q, True)
    check("未结算队列排除过号作废单", "BC-P6" in q, False)

    ok = sum(1 for _l, v in RESULTS if v)
    print("\n合计 %d 项，通过 %d 项" % (len(RESULTS), ok))
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
