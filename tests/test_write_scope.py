"""写边界契约测试（S2.4）：锁定三条写库路径各自能改哪些列。

不依赖生产库，每次在临时目录建一个库，跑迁移脚本建出真实表结构，
再验证 save_pound 的写边界：

1. new / transition     全列可写，但源端空值绝不覆盖已存在的值
2. unsettled            仅结算类列，毛皮净 / 车牌 / 照片一律不碰
3. backfill             只读比对，一行都不写
4. 幂等                 同样入参连写两次，第二次不写库、data_version 不涨
5. extra_fields         合并而非覆盖，源端本次没返回的 UDEC 原值不丢

用法：python tests/test_write_scope.py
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
    print("%-4s %-46s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


def fresh_db(tmpdir):
    """建一个空库并跑一次真实迁移，返回库路径（tk.DB_PATH 同时指向它）。"""
    path = os.path.join(tmpdir, "scope.db")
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


def f(v):
    """数值列是 TEXT 亲和性，读回来一律是字符串，比较前先转数字。"""
    return float(v)


def base_row():
    """一笔刚过磅、尚未结算的磅单：毛皮净齐全，结算字段为空壳。"""
    return {
        "SERIALNUMBER": "SN0001",
        "SOURCEID_CUSTOMERID_NAME$LANGUAGE$": "某供应商",
        "SOURCEID_VEHICLENO": "粤A11111",
        "SOURCEID_GROSSWEIGHT": 35.5,
        "SOURCEID_TAREWEIGHT": 15.5,
        "SOURCEID_FIRWEIGHTIME": "2026-12-08 09:00:00",
        "UDEC3": "",
        "TOTALDEDUCTIONPOINTS": "0",
        "UDEC12": "0.5",
        "UDEC13": "0.2",
        "MOISTURE": "38.0",
    }


def case_new_scope(tmp):
    """new：首次写入，全列落库，净重按毛-皮兜底。"""
    print("\n-- 场景 1：new 首插全列 --")
    fresh_db(tmp)
    ret = tk.save_pound("OID1", "BILL1", base_row(), photo_count=10, source="new")
    row = get_row("OID1")
    check("返回已写入", ret, 1)
    check("车牌写入", row["car_num"], "粤A11111")
    check("毛重写入", f(row["gross_weight"]), 35.5)
    check("净重按 毛-皮 兜底", f(row["net_weight"]), 20.0)
    check("照片计数写入", row["photo_count"], 10)
    check("标记写入来源", row["last_sync_source"], "new")
    check("data_version 从 1 起", row["data_version"], 1)
    check("未结算不打 settled_at", row["settled_at"], None)


def case_unsettled_scope(tmp):
    """unsettled：只改结算列，过磅数据与照片原样保留。"""
    print("\n-- 场景 2：unsettled 只写结算列 --")
    fresh_db(tmp)
    tk.save_pound("OID1", "BILL1", base_row(), photo_count=10, source="new")

    settled = dict(base_row())
    settled.update({
        "SOURCEID_VEHICLENO": "粤B22222",     # 尝试改车牌
        "SOURCEID_GROSSWEIGHT": 99.0,          # 尝试改毛重
        "SOURCEID_TAREWEIGHT": 1.0,
        "UDEC3": "19.8",                      # 真正该写进来的结算数据
        "TOTALDEDUCTIONPOINTS": "1.5",
        "UDEC12": "0.8",
    })
    ret = tk.save_pound("OID1", "BILL1", settled, photo_count=0, source="unsettled")
    row = get_row("OID1")
    check("返回已写入", ret, 1)
    check("车牌未被改写", row["car_num"], "粤A11111")
    check("毛重未被改写", f(row["gross_weight"]), 35.5)
    check("净重未被改写", f(row["net_weight"]), 20.0)
    check("结算重量写入", row["settle_weight"], "19.8")
    check("总扣点写入", row["total_deduct"], "1.5")
    check("照片计数不被清零", row["photo_count"], 10)
    check("标记写入来源为 unsettled", row["last_sync_source"], "unsettled")
    check("data_version 累加到 2", row["data_version"], 2)
    check("转为已结算后打点 settled_at", bool(row["settled_at"]), True)


def case_transition_no_blank_overwrite(tmp):
    """transition：源端返回空串/缺字段时，不得把已有值冲成空。"""
    print("\n-- 场景 3：transition 空值不覆盖 --")
    fresh_db(tmp)
    tk.save_pound("OID1", "BILL1", base_row(), photo_count=10, source="new")
    settled = dict(base_row())
    settled.update({"UDEC3": "19.8", "TOTALDEDUCTIONPOINTS": "1.5"})
    tk.save_pound("OID1", "BILL1", settled, photo_count=10, source="unsettled")

    # 跃迁到已完成这一刻，源端结算字段又是空壳（质检写入滞后）
    blank = dict(base_row())
    blank.update({
        "SOURCEID_GROSSWEIGHT": 36.0,
        "NETWEIGHT": None,
        "UDEC3": "",
        "TOTALDEDUCTIONPOINTS": "",
        "MOISTURE": "",
    })
    ret = tk.save_pound("OID1", "BILL1", blank, photo_count=10, source="transition")
    row = get_row("OID1")
    check("返回已写入（毛重确有变化）", ret, 1)
    check("毛重按源端更新", f(row["gross_weight"]), 36.0)
    check("结算重量未被空串冲掉", row["settle_weight"], "19.8")
    check("总扣点未被空串冲掉", row["total_deduct"], "1.5")
    check("水分未被空串冲掉", row["moisture"], "38.0")
    check("净重随新毛皮重重算（不是被空值覆盖）", f(row["net_weight"]), 20.5)


def case_backfill_readonly(tmp):
    """backfill：只读比对，一行都不写。"""
    print("\n-- 场景 4：backfill 不写库 --")
    fresh_db(tmp)
    ret = tk.save_pound("OID1", "BILL1", base_row(), photo_count=3, source="backfill")
    check("无行时不写入", ret, 0)
    check("表内确实没有新行", get_row("OID1"), None)

    tk.save_pound("OID1", "BILL1", base_row(), photo_count=3, source="new")
    before = get_row("OID1")
    ret = tk.save_pound("OID1", "BILL1", base_row(), photo_count=99, source="backfill")
    after = get_row("OID1")
    check("有行时也不写入", ret, 0)
    check("整行内容不变", before, after)


def case_idempotent(tmp):
    """幂等：同样入参连写两次，第二次不写库。"""
    print("\n-- 场景 5：同入参重复写不产生新版本 --")
    fresh_db(tmp)
    tk.save_pound("OID1", "BILL1", base_row(), photo_count=10, source="new")
    v1 = get_row("OID1")["data_version"]
    ret = tk.save_pound("OID1", "BILL1", base_row(), photo_count=10, source="new")
    v2 = get_row("OID1")["data_version"]
    check("第二次返回未写入", ret, 0)
    check("data_version 不增", v2, v1)


def case_extra_merge(tmp):
    """extra_fields 合并：本次没返回的 UDEC 原值不能丢。"""
    print("\n-- 场景 6：extra_fields 合并而非覆盖 --")
    fresh_db(tmp)
    tk.save_pound("OID1", "BILL1", base_row(), photo_count=1, source="new")
    partial = {"UDEC3": "19.8", "TOTALDEDUCTIONPOINTS": "1.5", "UDEC12": "0.8"}
    tk.save_pound("OID1", "BILL1", partial, photo_count=1, source="unsettled")
    extra = get_row("OID1")["extra_fields"]
    check("本次返回的 UDEC12 已更新", '"UDEC12": "0.8"' in extra, True)
    check("本次没返回的 UDEC13 仍保留", '"UDEC13": "0.2"' in extra, True)


def case_unknown_source(tmp):
    """未知来源必须报错，不能静默按某个边界写。"""
    print("\n-- 场景 7：未知来源直接拒绝 --")
    fresh_db(tmp)
    err = ""
    try:
        tk.save_pound("OID1", "BILL1", base_row(), source="whatever")
    except ValueError as e:
        err = str(e)
    check("抛出 ValueError", bool(err), True)
    check("表内没有写入任何行", get_row("OID1"), None)


def main():
    cases = [
        case_new_scope, case_unsettled_scope, case_transition_no_blank_overwrite,
        case_backfill_readonly, case_idempotent, case_extra_merge, case_unknown_source,
    ]
    for case in cases:
        with tempfile.TemporaryDirectory() as tmp:
            case(tmp)

    failed = [l for l, ok in RESULTS if not ok]
    print("\n%d 项断言，%d 通过，%d 失败" % (len(RESULTS), len(RESULTS) - len(failed), len(failed)))
    if failed:
        for l in failed:
            print("  失败：%s" % l)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
