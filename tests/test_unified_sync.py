"""统一同步分派逻辑测试（S4）。

这是整合的核心：三种触发来源（新增 / 状态变更 / 移出进行中）必须各自
走对写边界，尤其「移出进行中」不能再只看缺磅单——旧实现就是因此漏更新。

不连线上，全部用假数据 + 临时库，验证：
1. 新增 → scope=new
2. 状态变更 → scope=transition
3. 移出进行中（即使本地已有磅单）→ scope=transition
4. 未结算兜底 → scope=unsettled，且带每轮上限
5. 已完成扫描连续 N 批无新增无缺口才停
6. 每轮写一条回执

用法：python tests/test_unified_sync.py
"""

import os
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gsc_login import common as cm                       # noqa: E402
from gsc_login import migrate_sync as ms                 # noqa: E402
from gsc_login import track as tk                        # noqa: E402
from web import scheduler_service as ss                  # noqa: E402

RESULTS = []
_ORIG = {}


def check(label, actual, expect):
    ok = actual == expect
    RESULTS.append((label, ok))
    print("%-4s %-48s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


def patch(module, **fakes):
    for name, fn in fakes.items():
        key = (module.__name__, name)
        _ORIG.setdefault(key, getattr(module, name))
        setattr(module, name, fn)


def restore():
    for (modname, name), fn in _ORIG.items():
        mod = sys.modules[modname]
        setattr(mod, name, fn)
    _ORIG.clear()


def new_db(tmp):
    path = os.path.join(tmp, "u.db")
    cm.DB_PATH = path
    ss.DB_PATH = path
    tk.DB_PATH = path
    tk.init_track_table()          # 迁移脚本会给它加列
    conn = sqlite3.connect(path)
    try:
        cm.init_orders_table(conn)
    finally:
        conn.close()
    ms.run(path)
    return path


def seed_orders(path, rows):
    """rows: [(id, bill_code, group, status)]"""
    import json
    conn = sqlite3.connect(path)
    try:
        for rid, bc, group, status in rows:
            conn.execute(
                "INSERT OR REPLACE INTO orders (id, bill_code, group_name, raw_json) "
                "VALUES (?,?,?,?)",
                (rid, bc, group, json.dumps({"PREORDERSTATUS": status})))
        conn.commit()
    finally:
        conn.close()


class FakeSSO:
    gsc = None


def run_case(tmp):
    print("\n-- 场景 1：三种来源各走各的写边界 --")
    path = new_db(tmp)
    # 本地：A 状态 2；B 状态 3（且已有磅单，旧实现会跳过它）
    seed_orders(path, [("A", "BA", "进行中", 2), ("B", "BB", "进行中", 3)])

    calls = []
    batched = [[{"ID": "C", "BILLCODE": "BC", "PREORDERSTATUS": 1}]] + [[]] * 10

    def fake_pages(session, status_values, pagesize=100):
        for b in batched:
            yield b

    patch(ss, fetch_all_orders=lambda s, st: [
        {"ID": "A", "BILLCODE": "BA", "PREORDERSTATUS": 3},      # 状态变更
        {"ID": "C", "BILLCODE": "BC", "PREORDERSTATUS": 1},      # 新增
    ])
    # 移出的 B 线上仍存在（已完成）→ 应刷新归组到已完成，而不是判成已删除
    patch(ss, fetch_orders_by_billcodes=lambda s, bcs: {
        "BB": {"ID": "B", "BILLCODE": "BB", "PREORDERSTATUS": 4}})
    patch(ss, iter_order_pages=fake_pages)
    patch(ss, _orders_without_license=lambda: [])
    patch(tk, has_pound=lambda oid: oid == "B")                   # B 已有磅单
    patch(tk, unsettled_pound_orders=lambda **kw: [("U", "BU")])
    patch(tk, fetch_license_photos=lambda *a, **k: 0)

    def fake_fetch(session, orders, with_images=True, log=None, scope="new",
                   task_key=None, owner=None):
        calls.append({"scope": scope, "orders": list(orders)})
        return {"ok": len(orders), "skip": 0, "failed": 0, "photos": 2,
                "written": len(orders), "by_reason": {}}

    patch(tk, fetch_pound_for_orders=fake_fetch)

    summary = ss.run_unified_sync(FakeSSO(), lambda m: None, "owner-1")

    by_scope = {}
    for c in calls:
        by_scope.setdefault(c["scope"], []).extend([o for o, _bc in c["orders"]])
    check("新增订单走 new", "C" in by_scope.get("new", []), True)
    check("状态变更走 transition", "A" in by_scope.get("transition", []), True)
    check("移出进行中即使已有磅单也要抓", "B" in by_scope.get("transition", []), True)
    check("兜底走 unsettled", by_scope.get("unsettled"), ["U"])
    check("摘要包含进行中与已完成", "进行中" in summary and "已完成" in summary, True)

    rec = cm.latest_receipts("sync", 1)
    check("写了回执", len(rec), 1)
    check("回执记录了写入数", rec[0]["pound_written"] > 0, True)

    conn = sqlite3.connect(path)
    try:
        ev = conn.execute("SELECT COUNT(*) FROM order_status_event").fetchone()[0]
        # 移出进行中的 B 必须被挪到「已完成」，否则下一轮又判成移出、无限循环
        bg = conn.execute(
            "SELECT group_name FROM orders WHERE id='B'").fetchone()
    finally:
        conn.close()
    check("跃迁事件已留痕", ev >= 3, True)
    check("移出进行中后归组改为已完成", bg[0] if bg else None, "已完成")


def early_stop_case(tmp):
    print("\n-- 场景 2：已完成扫描连续 3 批无变化才停 --")
    path = new_db(tmp)
    seed_orders(path, [])
    # 每批拉 3 页：前 3 批共 9 页全空 → 连续 3 批无变化即停，第 10 页不该被扫到
    batches = [[]] * 9 + [[{"ID": "Z", "BILLCODE": "BZ", "PREORDERSTATUS": 4}]]

    def fake_pages(session, status_values, pagesize=100):
        for b in batches:
            yield b

    calls = []
    patch(ss, fetch_all_orders=lambda s, st: [])
    patch(ss, iter_order_pages=fake_pages)
    patch(ss, _orders_without_license=lambda: [])
    patch(tk, has_pound=lambda oid: False)
    patch(tk, unsettled_pound_orders=lambda **kw: [])
    patch(tk, fetch_pound_for_orders=lambda *a, **k: (
        calls.append(k.get("scope")), {"ok": 0, "skip": 0, "failed": 0,
                                       "photos": 0, "written": 0, "by_reason": {}})[1])

    summary = ss.run_unified_sync(FakeSSO(), lambda m: None, "owner-2")
    check("第 3 批就停（未扫到第 4 批）", "扫描 9 页" in summary, True)
    check("摘要标注提前停止", "提前停止" in summary, True)


def counter_reset_case(tmp):
    print("\n-- 场景 3：中途有新增时，早停计数必须清零继续扫 --")
    path = new_db(tmp)
    seed_orders(path, [])
    # 每批 3 页：第 1 批（页1-3）空 → idle=1；第 2 批（页4-6）页4 带新单 → 清零；
    # 之后连续 3 批空 → 扫到第 14 页才停。若计数不清零，第 9 页就会误停。
    batches = [[], [], [], [{"ID": "M", "BILLCODE": "BM", "PREORDERSTATUS": 4}],
               [], [], [], [], [], [], [], [], [], []]

    def fake_pages(session, status_values, pagesize=100):
        for b in batches:
            yield b

    patch(ss, fetch_all_orders=lambda s, st: [])
    patch(ss, iter_order_pages=fake_pages)
    patch(ss, _orders_without_license=lambda: [])
    patch(tk, has_pound=lambda oid: False)
    patch(tk, unsettled_pound_orders=lambda **kw: [])
    patch(tk, fetch_pound_for_orders=lambda *a, **k: {
        "ok": 0, "skip": 0, "failed": 0, "photos": 0, "written": 0, "by_reason": {}})

    summary = ss.run_unified_sync(FakeSSO(), lambda m: None, "owner-3")
    check("新增把计数清零后继续扫到第 14 页", "扫描 14 页" in summary, True)
    check("计数清零后仍会提前停止", "提前停止" in summary, True)
    check("有新增时不误报无变化", "新增 1" in summary, True)


def main():
    try:
        with tempfile.TemporaryDirectory() as tmp:
            run_case(tmp)
        restore()
        with tempfile.TemporaryDirectory() as tmp:
            early_stop_case(tmp)
        restore()
        with tempfile.TemporaryDirectory() as tmp:
            counter_reset_case(tmp)
    finally:
        restore()

    failed = [l for l, ok in RESULTS if not ok]
    print("\n%d 项断言，%d 通过，%d 失败" % (len(RESULTS), len(RESULTS) - len(failed), len(failed)))
    for l in failed:
        print("  失败：%s" % l)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
