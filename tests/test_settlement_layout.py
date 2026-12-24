"""结算单（按钮「导出上游对账单」）版式细节。

覆盖 build_settlement 的版式约定：
  - 甲方名称 / 合同说明从 A2、A3 起（B2、B3 留空），与表头左对齐
  - J 列「含税总价」= 公式 =ROUND(H行*I行,2)，未结算（缺重量/单价）行留空
  - 明细 B 列「交易时间」为真日期值，格式 yyyy/MM/dd；L3 结算日期同
  - A 列序号为公式 =ROW()-4；R 列列宽 16 字符
  - A、E–Q、S–T 列为「常规」格式；B 日期、C/D/R/U 文本保持原格式
  - 本期合计 J 列仍为 SUM 公式，覆盖明细的公式列

用法：python tests/test_settlement_layout.py
"""

import datetime
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from openpyxl import load_workbook            # noqa: E402
from openpyxl.utils import get_column_letter  # noqa: E402

from gsc_core import export_excel as ex      # noqa: E402

RESULTS = []


def check(label, actual, expect):
    ok = actual == expect
    RESULTS.append((label, ok))
    print("%-4s %-56s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


def sample_rows():
    base = {"gross_weight": 100.5, "total_deduct": 1.2, "moisture": 8.5,
            "stmt_非合约木片": 1, "stmt_过大片": 2, "stmt_木屑": 0, "stmt_树皮": 0,
            "stmt_木节": 0, "stmt_腐材": 0, "stmt_杂物": 0, "remark": ""}
    return [
        {**base, "trade_date": "2026-12-07", "car_num": "桂A12345",
         "product_name": "松木精片", "settle_weight": 98.3, "settle_price": 620.0,
         "settle_amount": 0, "sno": "SN001"},
        # 未结算行：缺结算重量与单价，J 列应留空而不是 0.00
        {**base, "trade_date": "2026-12-08", "car_num": "桂A99999",
         "product_name": "桉木片", "settle_weight": "", "settle_price": None,
         "settle_amount": None, "sno": "SN002"},
    ]


def _settle_file(party, date_part):
    """按当前配置拼出结算单文件名：（供方简称-需方-纸厂）日期 木片结算单.xlsx"""
    return (f"（{party}-{ex.SETTLE_BUYER_SHORT}-{ex.SETTLE_MILL_SHORT}）"
            f"{date_part} 木片结算单.xlsx")


def test_filename():
    """导出文件名：（供方简称-需方-纸厂）yyyy.mm.dd[ - yyyy.mm.dd] 木片结算单.xlsx"""
    check("跨日文件名", ex._settle_filename(party_short="甲供方",
                                          enter_date_start="2026-12-01",
                                          enter_date_end="2026-12-07"),
          _settle_file("甲供方", "2026.12.01 - 2026.12.07"))
    check("单日文件名（起=止）", ex._settle_filename(party_short="乙供方",
                                                 enter_date_start="2026-12-07",
                                                 enter_date_end="2026-12-07"),
          _settle_file("乙供方", "2026.12.07"))
    check("只给一端仍按单日", ex._settle_filename(party_short="乙供方",
                                              enter_date_end="2026-12-07"),
          _settle_file("乙供方", "2026.12.07"))
    check("起止颠倒自动交换", ex._settle_filename(party_short="乙供方",
                                             enter_date_start="2026-12-07",
                                             enter_date_end="2026-12-01"),
          _settle_file("乙供方", "2026.12.01 - 2026.12.07"))
    check("简称留空回退占位", ex._settle_filename(party_short="",
                                            enter_date_start="2026-12-07",
                                            enter_date_end="2026-12-07"),
          _settle_file("供方公司", "2026.12.07"))
    check("未传日期退到 period", ex._settle_filename(period="2026.11.30",
                                                 party_short="甲供方"),
          _settle_file("甲供方", "2026.11.30"))


def test_export_filename():
    """普通导出（木片对账单）文件名：公司全称 + yyyy.mm.dd-yyyy.mm.dd + 对账单.xlsx"""
    old = ex.COMPANY_NAME
    try:
        ex.set_company_name("示例客户有限公司")
        check("对账单跨日文件名", ex.make_filename(
            status="completed", product_type="松木精片",
            enter_date_start="2026-12-13", enter_date_end="2026-12-20",
            date_type="pound"),
            "示例客户有限公司2026.12.13-2026.12.20对账单.xlsx")
        check("对账单单日文件名", ex.make_filename(
            enter_date_start="2026-12-13", enter_date_end="2026-12-13"),
            "示例客户有限公司2026.12.13对账单.xlsx")
        check("对账单起止颠倒自动交换", ex.make_filename(
            enter_date_start="2026-12-20", enter_date_end="2026-12-13"),
            "示例客户有限公司2026.12.13-2026.12.20对账单.xlsx")
    finally:
        ex.COMPANY_NAME = old


def test_supplier_short_name():
    """供应商「简称」字段：旧库迁移、保存、更新、列表读取。"""
    import sqlite3
    import tempfile
    from gsc_core import common as cm

    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    old_db, cm.DB_PATH = cm.DB_PATH, path
    try:
        # 旧库：suppliers 表尚无 short_name 列，init 时应自动补列
        conn = sqlite3.connect(path)
        conn.execute("""CREATE TABLE suppliers (
            id INTEGER PRIMARY KEY AUTOINCREMENT, company_name TEXT NOT NULL UNIQUE,
            supply_type TEXT NOT NULL, contract_no TEXT, icon_char TEXT,
            created_at TEXT, updated_at TEXT)""")
        conn.execute("INSERT INTO suppliers (company_name, supply_type) VALUES ('旧供应商', '先货后款')")
        conn.commit()
        conn.close()
        cm.init_supplier_tables(sqlite3.connect(path))

        ok, _ = cm.save_supplier("测试木业有限公司", "先款后货", short_name=" 甲乙 ")
        check("新增供应商成功", ok, True)
        rows = {s["company_name"]: s for s in cm.list_suppliers()}
        check("新增简称已保存并去空白", rows["测试木业有限公司"]["short_name"], "甲乙")
        check("旧供应商简称为空串", rows["旧供应商"]["short_name"], "")

        sid = rows["测试木业有限公司"]["id"]
        ok, _ = cm.save_supplier("测试木业有限公司", "先款后货", supplier_id=sid,
                                 short_name="丙丁")
        check("更新简称成功", ok, True)
        rows = {s["company_name"]: s for s in cm.list_suppliers()}
        check("更新后简称为新值", rows["测试木业有限公司"]["short_name"], "丙丁")
        check("未传简称视为清空", cm.save_supplier("测试木业有限公司", "先款后货",
                                                supplier_id=sid)[0], True)
        rows = {s["company_name"]: s for s in cm.list_suppliers()}
        check("简称被清空", rows["测试木业有限公司"]["short_name"], "")
    finally:
        cm.DB_PATH = old_db
        try:
            os.remove(path)
        except OSError:
            pass


def main():
    buf = ex.build_settlement(sample_rows(), period="2026.12.07",
                              party_b="测试供方", contract_no="HT-001",
                              period_no=1)
    ws = load_workbook(io.BytesIO(buf.getvalue())).active

    # 1) B2 / B3 移到 A2 / A3
    check("A2 为甲方名称", str(ws["A2"].value).startswith("甲方（需方）名称："), True)
    check("B2 已留空", ws["B2"].value, None)
    check("A3 为合同说明", "本结算对账单是编号为 HT-001" in str(ws["A3"].value), True)
    check("B3 已留空", ws["B3"].value, None)
    check("K2 乙方名称仍在原位",
          str(ws["K2"].value).startswith("乙方（供方）名称："), True)
    check("K3 结算日期标签仍在原位", ws["K3"].value, "结算日期：")

    # 2) J 列含税总价改为公式（列属 E–Q 常规格式，不再套两位小数格式）
    check("J4 表头为含税总价", ws["J4"].value, "含税总价")
    check("J5 写 ROUND 公式", ws["J5"].value, "=ROUND(H5*I5,2)")
    check("J5 为常规格式", ws["J5"].number_format, "General")
    check("未结算行 J6 留空", ws["J6"].value, None)
    check("合计行 J7 仍对明细求和", ws["J7"].value, "=SUM(J5:J6)")
    check("合计行 J7 为常规格式", ws["J7"].number_format, "General")

    # 3) B 列交易时间：真日期 + yyyy/MM/dd
    check("B5 为日期值", isinstance(ws["B5"].value, (datetime.date, datetime.datetime)), True)
    check("B5 日期为 2026-12-07",
          (ws["B5"].value.year, ws["B5"].value.month, ws["B5"].value.day),
          (2026, 12, 7))
    check("B5 格式 yyyy/MM/dd", ws["B5"].number_format, "yyyy/MM/dd")
    check("B6 格式 yyyy/MM/dd", ws["B6"].number_format, "yyyy/MM/dd")

    # 4) L3 结算日期：真日期 + yyyy/MM/dd
    check("L3 为日期值", isinstance(ws["L3"].value, (datetime.date, datetime.datetime)), True)
    check("L3 日期为今天", ws["L3"].value.date(), datetime.date.today())
    check("L3 格式 yyyy/MM/dd", ws["L3"].number_format, "yyyy/MM/dd")

    # 5) A 列序号改为公式 =ROW()-4（第 5 行起依次 1、2…）
    check("A5 序号公式", ws["A5"].value, "=ROW()-4")
    check("A6 序号公式", ws["A6"].value, "=ROW()-4")

    # 6) R 列宽 16 字符
    check("R 列宽 16 字符", ws.column_dimensions["R"].width, 16.0)

    # 7) A、E–Q、S–T 列为「常规」格式；B 日期、C/D/R/U 文本保持原格式
    general_cols = ["A", *[get_column_letter(i) for i in range(5, 18)], "S", "T"]
    for col in general_cols:
        check("%s5 常规格式" % col, ws["%s5" % col].number_format, "General")
        check("%s4 表头常规格式" % col, ws["%s4" % col].number_format, "General")
    for col in ("C", "D", "R", "U"):
        check("%s5 仍为文本格式" % col, ws["%s5" % col].number_format, "@")
        check("%s4 表头仍为文本格式" % col, ws["%s4" % col].number_format, "@")

    test_filename()
    test_export_filename()
    test_supplier_short_name()

    total = len(RESULTS)
    passed = sum(1 for _, ok in RESULTS if ok)
    print("\n%d/%d 通过" % (passed, total))
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
