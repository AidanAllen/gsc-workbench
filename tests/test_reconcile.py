"""完成对账：导出日志与已对账日期标记逻辑测试（临时 SQLite 库，不碰真实数据）。

覆盖：
1. 导出日志落库：日期规范化、方向校验、期数/条数容错、新→旧排序
2. 日志查询：分页、方向筛选、关键词筛选（仅操作人 / 供应商）、统计
3. 已对账标记：逐日标记（不分上下游）、用户自选对账日期、重复标记刷新、区间查询、整段取消
4. 旧库迁移：分方向旧表合并为按日单表并删除旧表；旧按日表补对账日期列并回填
5. 非法输入：日期格式 / 起止颠倒 / 超长范围
6. service 封装：record_export 参数映射、set_mark 标记与取消、日志错误回传

用法：python tests/test_reconcile.py
"""

import os
import sys
import tempfile
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gsc_core import reconcile as R          # noqa: E402
from web import reconcile_service as S       # noqa: E402


def _isolate():
    tmp = tempfile.mkdtemp(prefix="gsc_reconcile_")
    R.DB_PATH = os.path.join(tmp, "reconcile_test.db")


def _expect_error(fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except ValueError:
        return
    raise AssertionError(f"应当抛出 ValueError：{fn.__name__}")


def test_export_log_crud():
    _isolate()
    i1 = R.append_export_log(
        "alice", "小艾", "downstream", date_start="2026-12-07",
        date_end="2026-12-01",   # 起止颠倒应自动交换
        supplier_name="", keyword="松木", product_type="松木精片",
        bill_status="4", filename="某客户2026.12.01-2026.12.07对账单.xlsx",
        row_count=12)
    i2 = R.append_export_log(
        "bob", "老鲍", "upstream", date_start="2026-12-01",
        date_end="2026-12-07", supplier_name="示例供应商有限公司",
        period_no="3", filename="（示例供方-需方-纸厂）2026.12.01 - 2026.12.07 木片结算单.xlsx",
        row_count=8)
    i3 = R.append_export_log(
        "alice", "小艾", "upstream", date_start="2026-11-30",
        date_end="2026-11-30", row_count="5")

    # 无日期范围允许（展示为未指定），不会报错
    i4 = R.append_export_log("alice", "", "downstream", row_count=-3)
    assert i1 and i2 and i3 and i4

    data = R.query_export_logs(page=1, pagesize=10)
    assert data["total"] == 4, data["total"]
    assert [x["id"] for x in data["items"]] == [i4, i3, i2, i1], "应按时间倒序"

    first = R.query_export_logs(page=1, pagesize=1)
    assert len(first["items"]) == 1 and first["pages"] == 4
    second = R.query_export_logs(page=2, pagesize=1)
    assert second["items"][0]["id"] == i3

    log1 = next(x for x in data["items"] if x["id"] == i1)
    assert log1["date_start"] == "2026-12-01" and log1["date_end"] == "2026-12-07"
    assert log1["direction_label"] == "下游对账单"
    assert log1["row_count"] == 12 and log1["nickname"] == "小艾"

    log2 = next(x for x in data["items"] if x["id"] == i2)
    assert log2["period_no"] == 3 and log2["supplier_name"] == "示例供应商有限公司"
    assert log2["direction_label"] == "上游对账单"

    log4 = next(x for x in data["items"] if x["id"] == i4)
    assert log4["date_start"] == "" and log4["date_end"] == ""
    assert log4["row_count"] == 0, "负数条数应归零"

    # 方向筛选
    up = R.query_export_logs(direction="upstream")
    assert up["total"] == 2 and all(x["direction"] == "upstream" for x in up["items"])
    down = R.query_export_logs(direction="downstream")
    assert down["total"] == 2

    # 关键词筛选：操作人（账号 / 昵称）/ 供应商；文件名与日期不再参与匹配
    assert R.query_export_logs(keyword="alice")["total"] == 3
    assert R.query_export_logs(keyword="老鲍")["total"] == 1
    assert R.query_export_logs(keyword="示例供应")["total"] == 1
    assert R.query_export_logs(keyword="木片结算单")["total"] == 0, "文件名不参与搜索"
    assert R.query_export_logs(keyword="2026-12-01")["total"] == 0, "日期不参与搜索"
    assert R.query_export_logs(keyword="100%")["total"] == 0, "LIKE 通配符应转义"

    stats = data["stats"]
    assert stats["downstream"] == 2 and stats["upstream"] == 2 and stats["total"] == 4
    assert stats["last_export_at"]

    _expect_error(R.append_export_log, "a", direction="sideways")
    _expect_error(R.query_export_logs, direction="sideways")


def test_marks_and_ranges():
    _isolate()
    n = R.mark_range("2026-12-01", "2026-12-03", "alice", "小艾",
                     reconciled_on="2026-12-20")
    assert n == 3
    assert R.mark_range("2026-12-04", "2026-12-05", "bob", "老鲍",
                        reconciled_on="2026-12-20") == 2
    R.mark_range("2026-12-07", "2026-12-07", "alice", "小艾")   # 不传默认今天

    overview = R.mark_overview()
    days = overview["days"]
    assert set(days.keys()) == {"2026-12-01", "2026-12-02", "2026-12-03",
                                "2026-12-04", "2026-12-05", "2026-12-07"}
    assert days["2026-12-04"]["marked_by"] == "bob"
    assert days["2026-12-04"]["marked_nickname"] == "老鲍"
    assert days["2026-12-01"]["reconciled_on"] == "2026-12-20"
    assert days["2026-12-07"]["reconciled_on"] == R.datetime.now().strftime("%Y-%m-%d")
    assert "2026-12-06" not in days

    summary = overview["summary"]
    assert summary["days"] == 6
    assert summary["first_day"] == "2026-12-01"
    assert summary["last_day"] == "2026-12-07"

    # 重复标记刷新标记人与对账日期，天数不变
    R.mark_range("2026-12-02", "2026-12-02", "carol", "卡罗",
                 reconciled_on="2026-12-21")
    days = R.list_marked_days("2026-12-02", "2026-12-02")
    assert set(days.keys()) == {"2026-12-02"}
    assert days["2026-12-02"]["marked_by"] == "carol"
    assert days["2026-12-02"]["reconciled_on"] == "2026-12-21"
    assert R.mark_overview()["summary"]["days"] == 6

    # 指定范围查询逐日标记
    part = R.list_marked_days("2026-12-04", "2026-12-07")
    assert set(part.keys()) == {"2026-12-04", "2026-12-05", "2026-12-07"}

    # 取消中间日期只删该天
    assert R.unmark_range("2026-12-03", "2026-12-03") == 1
    assert set(R.list_marked_days().keys()) == {"2026-12-01", "2026-12-02",
                                              "2026-12-04", "2026-12-05",
                                              "2026-12-07"}
    # 整段取消
    assert R.unmark_range("2026-12-01", "2026-12-31") == 5
    assert R.mark_overview()["summary"]["days"] == 0
    # 没有标记时取消返回 0
    assert R.unmark_range("2026-12-01", "2026-12-01") == 0


def test_legacy_direction_migration():
    """旧版 (day, direction) 表：首次连接自动合并迁入按日单表并删除旧表。"""
    _isolate()
    import sqlite3
    conn = sqlite3.connect(R.DB_PATH)
    conn.execute("""
        CREATE TABLE reconcile_mark_day (
            day TEXT NOT NULL, direction TEXT NOT NULL,
            range_start TEXT NOT NULL, range_end TEXT NOT NULL,
            marked_by TEXT NOT NULL, marked_nickname TEXT,
            marked_at TEXT NOT NULL, PRIMARY KEY (day, direction))
    """)
    conn.executemany(
        "INSERT INTO reconcile_mark_day VALUES (?,?,?,?,?,?,?)",
        [("2026-12-01", "downstream", "2026-12-01", "2026-12-01",
          "alice", "小艾", "2026-12-24 10:00:00"),
         ("2026-12-01", "upstream", "2026-12-01", "2026-12-01",
          "bob", "老鲍", "2026-12-24 11:00:00"),
         ("2026-12-02", "downstream", "2026-12-02", "2026-12-02",
          "alice", "小艾", "2026-12-24 10:00:00")])
    conn.commit()
    conn.close()

    days = R.list_marked_days()
    assert set(days.keys()) == {"2026-12-01", "2026-12-02"}
    assert days["2026-12-01"]["marked_by"] == "bob", "同日双向取较新标记"
    assert R.mark_overview()["summary"]["days"] == 2

    # 迁移幂等：再次连接不报错，新标记正常
    assert R.mark_range("2026-12-03", "2026-12-03", "carol", "卡罗") == 1
    assert R.mark_overview()["summary"]["days"] == 3

    assert days["2026-12-01"]["reconciled_on"] == "2026-12-24", "旧记录应以标记日期回填"

    conn = sqlite3.connect(R.DB_PATH)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(reconcile_mark_day)")]
    conn.close()
    assert cols == ["day", "range_start", "range_end", "marked_by",
                    "marked_nickname", "marked_at", "reconciled_on"], cols


def test_add_reconciled_on_column():
    """上一版按日单表（无对账日期列）：自动补列并用操作日期回填。"""
    _isolate()
    import sqlite3
    conn = sqlite3.connect(R.DB_PATH)
    conn.execute("""
        CREATE TABLE reconcile_mark_day (
            day TEXT PRIMARY KEY,
            range_start TEXT NOT NULL, range_end TEXT NOT NULL,
            marked_by TEXT NOT NULL, marked_nickname TEXT,
            marked_at TEXT NOT NULL)
    """)
    conn.execute(
        "INSERT INTO reconcile_mark_day VALUES "
        "('2026-12-05','2026-12-05','2026-12-05','alice','小艾','2026-12-24 09:30:00')")
    conn.commit()
    conn.close()

    days = R.list_marked_days()
    assert days["2026-12-05"]["reconciled_on"] == "2026-12-24"
    # 新增 / 更新可写入自选对账日期
    assert R.mark_range("2026-12-05", "2026-12-06", "bob", "老鲍",
                        reconciled_on="2026-12-19") == 2
    days = R.list_marked_days()
    assert days["2026-12-05"]["reconciled_on"] == "2026-12-19"
    assert days["2026-12-06"]["reconciled_on"] == "2026-12-19"


def test_invalid_inputs():
    _isolate()
    _expect_error(R.mark_range, "2026-13-01", "2026-12-01", "a")
    _expect_error(R.mark_range, "2026/12/01", "2026-12-01", "a")
    _expect_error(R.mark_range, "", "2026-12-01", "a")
    _expect_error(R.mark_range, "2000-01-01", "2026-12-31", "a")
    _expect_error(R.unmark_range, "bad", "2026-12-01")
    _expect_error(R.mark_range, "2026-12-01", "2026-12-02", "a", "",
                  reconciled_on="2026-13-01")
    _expect_error(R.mark_range, "2026-12-01", "2026-12-02", "a", "",
                  reconciled_on="2026/12/01")

    # 起止颠倒自动交换后正常标记
    n = R.mark_range("2026-12-10", "2026-12-08", "a")
    assert n == 3
    assert set(R.list_marked_days().keys()) == {"2026-12-08", "2026-12-09", "2026-12-10"}


def test_service_wrapper():
    _isolate()
    sid = S.record_export(
        "alice", "小艾", "upstream",
        {"enter_date_start": "2026-12-07", "enter_date_end": "2026-12-01",
         "date_type": "pound", "keyword": "松木", "product_type": "松木精片",
         "status": "4"},
        supplier_name="示例供应商有限公司", period_no=2,
        filename="结算单.xlsx", row_count=9)
    assert sid
    data = S.get_logs(page=1, pagesize=5)
    item = data["items"][0]
    assert item["direction"] == "upstream"
    assert item["date_start"] == "2026-12-01" and item["date_end"] == "2026-12-07"
    assert item["supplier_name"] == "示例供应商有限公司" and item["period_no"] == 2
    assert item["keyword"] == "松木" and item["product_type"] == "松木精片"
    assert item["row_count"] == 9

    assert S.get_logs(direction="bad").get("error")

    ok, msg, n = S.set_mark("2026-12-01", "2026-12-02", "mark", "alice", "小艾",
                            reconciled_on="2026-12-22")
    assert ok and n == 2 and "2" in msg
    marks = S.get_marks()
    assert marks["summary"]["days"] == 2
    assert marks["summary"]["first_day"] == "2026-12-01"
    assert marks["days"]["2026-12-01"]["marked_nickname"] == "小艾"
    assert marks["days"]["2026-12-01"]["reconciled_on"] == "2026-12-22"

    ok, msg, n = S.set_mark("2026-12-01", "2026-12-02", "unmark", "alice", "小艾")
    assert ok and n == 2
    ok, msg, n = S.set_mark("2026-12-01", "2026-12-02", "unmark", "alice", "小艾")
    assert not ok and n == 0 and "没有" in msg

    ok, msg, n = S.set_mark("bad", "2026-12-02", "mark", "alice")
    assert not ok and n == 0 and "日期" in msg
    ok, msg, n = S.set_mark("2026-12-01", "2026-12-02", "mark", "alice", "",
                            reconciled_on="bad")
    assert not ok and n == 0 and "对账日期" in msg
    ok, msg, n = S.set_mark("2026-12-01", "2026-12-02", "weird", "alice")
    assert not ok and "无效" in msg


def main():
    tests = [test_export_log_crud, test_marks_and_ranges,
             test_legacy_direction_migration, test_add_reconciled_on_column,
             test_invalid_inputs, test_service_wrapper]
    failed = 0
    for fn in tests:
        try:
            fn()
            print(f"[PASS] {fn.__name__}")
        except Exception:
            failed += 1
            print(f"[FAIL] {fn.__name__}")
            traceback.print_exc()
    if failed:
        print(f"\n{failed} 组失败")
        return 1
    print(f"\n全部 {len(tests)} 组通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
