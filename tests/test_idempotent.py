"""幂等与状态跃迁测试（F 批次）：走真实抓取入口 resync_pound，只把网络调用换成桩。

前面几套测试（test_write_scope）直接调 save_pound，验证的是「写库规则」；
这一套从 resync_pound 进去，验证「同一笔订单被不同路径反复抓」时库里的结果：

1. 幂等     同一份源端数据连抓两次，第二次 written=0、data_version 不涨、行数不变
2. 跃迁     过磅当刻只抓到空壳（结算列为空）→ 状态跃迁后补全结算列并给 settled_at 打点
3. 不回冲   跃迁之后兜底重抓拿到空壳，结算列不能被空中壳冲回空值
4. 照片计数 后一轮没照片不能把已有 photo_count 清零
5. backfill 只读来源一行都不写（返回 0，且 data_version 不变）

用法：python tests/test_idempotent.py
"""

import os
import sqlite3
import sys
import tempfile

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
    print("%-4s %-52s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


def fresh_db(tmpdir):
    """空库 + 真实迁移，返回库路径（tk.DB_PATH 指向它）。"""
    path = os.path.join(tmpdir, "idem.db")
    conn = sqlite3.connect(path)
    try:
        cm.init_orders_table(conn)
    finally:
        conn.close()
    tk.DB_PATH = path
    tk.init_track_table()
    ms.run(path)
    return path


def get_row(order_id):
    conn = sqlite3.connect(tk.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        r = conn.execute("SELECT * FROM track_pound WHERE order_id=?", (order_id,)).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


def count_rows():
    conn = sqlite3.connect(tk.DB_PATH)
    try:
        return conn.execute("SELECT COUNT(*) FROM track_pound").fetchone()[0]
    finally:
        conn.close()


def f(v):
    """TEXT 列里的数字按 float 比，避免 20 与 20.0 的假失败。"""
    try:
        return round(float(v), 3)
    except (TypeError, ValueError):
        return None


class _Stub:
    """假的 GSC 会话：只用来占位，真实请求都被下面换掉的函数拦截。"""


def stub_fetch(row, photos=0, iid="IID-1"):
    """把 resync_pound 依赖的四个网络函数换成固定返回。"""
    tk.query_inspection_id = lambda session, order_id: iid
    tk.query_pound = lambda session, i: row
    tk.fetch_photos = lambda session, i, bc: photos
    tk.fetch_license_photos = lambda session, oid, bc: 0


# ---- 两份源端数据：过磅当刻的空壳 / 质检完成后的完整磅单 ----
SHELL_ROW = {
    "SERIALNUMBER": "SN-1001",
    "SOURCEID_VEHICLENO": "鲁A12345",
    "SOURCEID_CUSTOMERID_NAME$LANGUAGE$": "测试供应商",
    "SOURCEID_GROSSWEIGHT": 35.5,
    "SOURCEID_TAREWEIGHT": 15.5,
    "NETWEIGHT": 20.0,
}
FULL_ROW = dict(SHELL_ROW)
FULL_ROW.update({
    "UDEC3": 19.8,                    # 结算重量
    "SETTLEMENTPRICE": 620.0,          # 结算单价
    "UDEC4": 12276.0,                  # 结算金额
    "TOTALDEDUCTIONPOINTS": 12.5,      # 总扣点
    "MOISTURE": 38.5,
    "UDEC8": 1.2,                      # 扣点值（水分）
})
SHELL_AGAIN = dict(SHELL_ROW)          # 模拟兜底重抓又拿到「还没结算」的版本
SHELL_AGAIN["TOTALDEDUCTIONPOINTS"] = 0


def main():
    tmpdir = tempfile.mkdtemp(prefix="gsc-idem-")
    fresh_db(tmpdir)
    oid, bc = "OID-1", "YKTPre2026120800001"

    # ---------- 场景 1：先以空壳新增（过磅当刻） ----------
    stub_fetch(SHELL_ROW, photos=4)
    row, n, err, written = tk.resync_pound(_Stub(), oid, bc, scope="new")
    check("空壳首抓无报错", err, None)
    check("空壳首抓写入库", written, 1)
    r1 = get_row(oid)
    check("空壳 毛重已写", f(r1["gross_weight"]), 35.5)
    check("空壳 结算重量为空", r1["settle_weight"], None)
    check("空壳 未打结算时间戳", r1["settled_at"], None)
    check("空壳 照片计数", r1["photo_count"], 4)
    check("空壳 data_version", r1["data_version"], 1)

    # ---------- 场景 2：同一份数据再抓一次（幂等） ----------
    row, n, err, written = tk.resync_pound(_Stub(), oid, bc, scope="new")
    check("重复抓取不再写库", written, 0)
    r2 = get_row(oid)
    check("重复抓取 data_version 不涨", r2["data_version"], 1)
    check("重复抓取行数没变", count_rows(), 1)
    check("重复抓取内容一致", r2["car_num"], r1["car_num"])

    # ---------- 场景 3：状态跃迁补全结算数据 ----------
    stub_fetch(FULL_ROW, photos=7)
    row, n, err, written = tk.resync_pound(_Stub(), oid, bc, scope="transition")
    check("跃迁 写入库", written, 1)
    r3 = get_row(oid)
    check("跃迁 结算重量已补", f(r3["settle_weight"]), 19.8)
    check("跃迁 总扣点已补", f(r3["total_deduct"]), 12.5)
    check("跃迁 结算单价已补", f(r3["settle_price"]), 620.0)
    check("跃迁 已打结算时间戳", bool(r3["settled_at"]), True)
    check("跃迁 data_version +1", r3["data_version"], 2)
    check("跃迁 来源标记", r3["last_sync_source"], "transition")
    check("跃迁 照片计数取大值", r3["photo_count"], 7)

    # ---------- 场景 4：兜底重抓拿到空壳，不能把结算列冲空 ----------
    stub_fetch(SHELL_AGAIN, photos=0)
    row, n, err, written = tk.resync_pound(_Stub(), oid, bc, scope="unsettled")
    r4 = get_row(oid)
    check("空壳回抓 结算重量未被冲空", f(r4["settle_weight"]), 19.8)
    check("空壳回抓 总扣点未被冲成 0", f(r4["total_deduct"]), 12.5)
    check("空壳回抓 结算时间戳保留", r4["settled_at"], r3["settled_at"])
    check("空壳回抓 照片计数未清零", r4["photo_count"], 7)
    # 全部列都被判为「源端没给」，等于没有有效变更 → 不写库，来源标记仍是上一真实写入者
    check("空壳回抓 无有效变更不写库", written, 0)
    check("空壳回抓 来源标记不变", r4["last_sync_source"], "transition")
    check("空壳回抓 data_version 不涨", r4["data_version"], r3["data_version"])

    # ---------- 场景 5：backfill 只读，一行都不写 ----------
    before = get_row(oid)
    stub_fetch(FULL_ROW, photos=9)
    row, n, err, written = tk.resync_pound(_Stub(), oid, bc, scope="backfill")
    check("backfill 不写库", written, 0)
    after = get_row(oid)
    check("backfill data_version 不变", after["data_version"], before["data_version"])
    check("backfill 照片计数不变", after["photo_count"], before["photo_count"])
    check("backfill 来源标记不变", after["last_sync_source"], before["last_sync_source"])

    # ---------- 场景 6：无质检ID 不算写库、不算失败 ----------
    stub_fetch(FULL_ROW)
    tk.query_inspection_id = lambda session, order_id: None
    row, n, err, written = tk.resync_pound(_Stub(), "OID-2", "YKTPre2026120800002", scope="new")
    check("无质检ID 返回 None 行", row, None)
    check("无质检ID 不写库", written, 0)
    check("无质检ID 报错信息可识别", (err or "").startswith("无质检ID"), True)
    check("无质检ID 不产生新行", count_rows(), 1)

    total = len(RESULTS)
    passed = sum(1 for _, ok in RESULTS if ok)
    print("\n%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
