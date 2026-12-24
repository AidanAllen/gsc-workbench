"""下游对账单附加工作表：品类表（松木 / 杂木）+ 每日送货单（松 mm.dd / 杂 mm.dd）。

对照模板 2示例客户有限公司2026.12.13-2026.12.20对账单.xlsx：
  - 工作表顺序：对账单 → 松木 → 杂木 → 松 mm.dd… → 杂 mm.dd…
  - 对账单：A2 用 VSTACK/HSTACK 动态数组公式从 松木 / 杂木 表生成整页
    （表头 + 松木在前杂木在后 + 合计行）；除 A2 公式外其余单元格留空，
    只保留边框/字体/数字格式等样式
  - 品类表：去掉序号列（A 交易时间…T 备注），数据 + 备用空行 + 合计（E/H/J）+ 签名区
  - 送货单：E7=E9、E9 引用发货日期单元格；明细不足 5 行补空行、合计行不早于第 16 行；
    车牌 + 结算重量填充；「发货日期」为真日期值
  - 数据里没有的品类不生成任何表（只存在一种就只加一种）

用法：python tests/test_statement_sheets.py
"""

import datetime
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from openpyxl import load_workbook              # noqa: E402

from gsc_core import export_excel as ex          # noqa: E402

RESULTS = []


def check(label, actual, expect):
    ok = actual == expect
    RESULTS.append((label, ok))
    print("%-4s %-58s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


def row(day, car, product, weight, price=1170.0, amount=1000.0, sno="MP001"):
    return {
        "trade_date": day, "vendor_name": "示例客户有限公司",
        "car_num": car, "product_name": product, "gross_weight": 40.0,
        "total_deduct": 38.0, "moisture": 35.0, "settle_weight": weight,
        "settle_price": price, "settle_amount": amount,
        "stmt_非合约木片": 1.0, "stmt_过大片": 0, "stmt_木屑": 0.4,
        "stmt_树皮": 0, "stmt_木节": 0, "stmt_腐材": 0, "stmt_杂物": 0,
        "sno": sno, "location": "", "remark": "",
    }


SONG = [
    row("2026-12-13", "桂A10001", "松木精片", 25.952, sno="S1"),
    row("2026-12-13", "桂A10002", "松木精片", 22.893, sno="S2"),
    row("2026-12-14", "桂A10003", "松木精片", 24.448, sno="S3"),
]
ZA = [
    row("2026-12-13", "桂B20001", "杂木精片", 19.017, price=910.0, sno="Z1"),
    row("2026-12-15", "桂B20002", "杂木精片", 19.908, price=910.0, sno="Z2"),
]


def build(rows):
    ex.set_company_name("示例客户有限公司")
    return load_workbook(ex.build_workbook(rows))


def test_dynamic_array_metadata():
    ex.set_company_name("示例客户有限公司")
    raw = ex.build_workbook(SONG + ZA)
    z = zipfile.ZipFile(raw)
    names = z.namelist()
    check("含动态数组 metadata.xml", "xl/metadata.xml" in names, True)
    check("metadata 已挂到 workbook 关系",
          "metadata.xml" in z.read("xl/_rels/workbook.xml.rels").decode(), True)
    xml = z.read("xl/worksheets/sheet1.xml").decode()
    check("对账单全表只有 A2 一条公式", xml.count("<f "), 1)
    i = xml.find('<c r="A2"')
    check("A2 标记为动态数组(cm=1)", 'cm="1"' in xml[i:i + 80], True)


def test_both_kinds():
    wb = build(SONG + ZA)
    check("两种品类表顺序", wb.sheetnames,
          ["对账单", "松木", "杂木", "松 12.13", "松 12.14", "杂 12.13", "杂 12.15"])

    ws = wb["对账单"]
    check("主表标题", ws["A1"].value, "示例客户有限公司木片对账单")
    f = ws["A2"].value
    check("主表 A2 是数组公式", type(f).__name__, "ArrayFormula")
    check("主表数组公式区域", f.ref, "A2:U8")
    expect_f = (
        '=_xlfn.VSTACK(_xlfn.HSTACK("序号",松木!A2:T2),'
        '_xlfn.HSTACK(ROW(A3:A5)-2,_xlfn.HSTACK(松木!A3:R5,'
        '松木!S3:S5&"",松木!T3:T5&"")),'
        '_xlfn.HSTACK(ROW(A6:A7)-2,_xlfn.HSTACK(杂木!A3:R4,'
        '杂木!S3:S4&"",杂木!T3:T4&"")),'
        'IF(_xlfn.SEQUENCE(,21)=1,"",IF(_xlfn.SEQUENCE(,21)=2,"合计",'
        'IF(_xlfn.SEQUENCE(,21)=6,SUM(松木!E3:E5,杂木!E3:E4),'
        'IF(_xlfn.SEQUENCE(,21)=9,SUM(松木!H3:H5,杂木!H3:H4),'
        'IF(_xlfn.SEQUENCE(,21)=11,SUM(松木!J3:J5,杂木!J3:J4),""))))))')
    check("主表 A2 公式内容", f.text, expect_f)
    # 除 A2 外，表头 / 明细 / 合计区的单元格全部清空（值由公式溢出）
    others = [(ws.cell(r, c).coordinate, ws.cell(r, c).value)
              for r in range(2, 9) for c in range(1, 22)
              if not (r == 2 and c == 1) and ws.cell(r, c).value is not None]
    check("主表除 A2 外全部清空", others, [])
    check("主表样式仍铺满区域",
          (ws["B2"].border.left.style, ws["B3"].number_format,
           ws["A3"].number_format, ws["F8"].number_format),
          ("thin", "@", "0", "#,##0.000"))
    check("主表第 2 行行高 20 磅", ws.row_dimensions[2].height, 20)
    check("主表无多余行", ws.max_row, 8)

    ws = wb["松木"]
    check("品类表表头（无序号列）", (ws["A2"].value, ws["D2"].value, ws["T2"].value),
          ("交易时间", "品名", "备注"))
    check("品类表标题合并", [str(m) for m in ws.merged_cells.ranges], ["A1:S1"])
    check("品类表数据行数", [ws.cell(r, 3).value for r in (3, 4, 5)],
          ["桂A10001", "桂A10002", "桂A10003"])
    # 3 条数据（3~5）→ 备用空行 6 → 合计 7（SUM 覆盖到 6）
    check("品类表备用空行", ws.cell(6, 1).value, None)
    check("品类表合计", (ws.cell(7, 1).value, ws.cell(7, 5).value,
                      ws.cell(7, 8).value, ws.cell(7, 10).value),
          ("合计", "=SUM(E3:E6)", "=SUM(H3:H6)", "=SUM(J3:J6)"))
    check("品类表签名区", (ws["B9"].value, ws["M9"].value),
          ("送货经手人签名：", "收货经手人签名："))
    check("品类表合计列与主表对齐", [ws.cell(3, c).value for c in (5, 8, 10)],
          [40.0, 25.952, "=H3*I3"])
    # 销售含税总价 J 列写公式，引用同行的结算重量 H 与销售含税单价 I
    check("品类表销售总价是公式",
          [ws.cell(r, 10).value for r in (3, 4, 5)],
          ["=H3*I3", "=H4*I4", "=H5*I5"])
    check("品类表销售总价数字格式", ws["J3"].number_format, "#,##0.00")

    ws = wb["杂木"]
    check("杂木品类表数据", [ws.cell(r, 3).value for r in (3, 4)],
          ["桂B20001", "桂B20002"])
    check("杂木品类表合计行", (ws.cell(6, 1).value, ws.cell(6, 5).value),
          ("合计", "=SUM(E3:E5)"))


def test_delivery_sheets():
    wb = build(SONG + ZA)
    ws = wb["松 12.13"]
    check("送货单标题", ws["A1"].value, "送货单")
    check("送货单收货单位", (ws["A4"].value, ws["B4"].value),
          ("收货单位", ex.DELIVERY_BUYER))
    check("送货单产品型号", (ws["A9"].value, ws["B9"].value), ("木片", "松木精片"))
    check("送货单车牌与结算重量",
          [(ws.cell(r, 1).value, ws.cell(r, 3).value) for r in (11, 12)],
          [("桂A10001", 25.952), ("桂A10002", 22.893)])
    # 2 条明细不足 5 行：补空行到第 15 行，合计固定在第 16 行
    check("不足 5 行补空行", (ws.cell(13, 1).value, ws.cell(15, 3).value), (None, None))
    check("合计行第 16 行", (ws.cell(16, 1).value, ws.cell(16, 3).value),
          ("合计", "=SUM(C11:C15)"))
    check("E7 引用 E9", ws["E7"].value, "=E9")
    check("E9 引用发货日期", ws["E9"].value, "=B20")
    check("发货日期真日期值", ws["B20"].value, datetime.datetime(2026, 12, 13))
    check("到货日期格式", ws["E9"].number_format, "[$-409]yyyy\\-mm\\-dd;@")
    check("车牌文本格式", (ws["A11"].number_format, ws["C11"].number_format),
          ("@", "#,##0.000_ "))
    check("送货单打印区域", str(ws.print_area), "'松 12.13'!$A$1:$F$20")

    ws = wb["杂 12.15"]
    check("单条明细同样补齐到 16 行", (ws.cell(11, 1).value, ws.cell(16, 1).value,
                                ws.cell(16, 3).value),
          ("桂B20002", "合计", "=SUM(C11:C15)"))
    check("单条明细送货单 E9", ws["E9"].value, "=B20")


def test_single_kind_only_adds_that_kind():
    wb = build(SONG)
    check("只有松木：不生成杂木表", wb.sheetnames,
          ["对账单", "松木", "松 12.13", "松 12.14"])
    check("只有松木：无杂木工作表", "杂木" in wb.sheetnames, False)

    wb = build(ZA)
    check("只有杂木：不生成松木表", wb.sheetnames,
          ["对账单", "杂木", "杂 12.13", "杂 12.15"])
    ws = wb["对账单"]
    check("只有杂木：合计行由公式生成", (ws.cell(5, 2).value,
          'SEQUENCE(,21)=2,"合计"' in ws["A2"].value.text), (None, True))
    check("只有杂木：公式只引用杂木表",
          ('杂木!A2:T2' in ws["A2"].value.text, '松木!' in ws["A2"].value.text,
           ws["A2"].value.ref),
          (True, False, "A2:U5"))
    check("只有松木：公式只引用松木表",
          ('松木!A2:T2' in build(SONG)["对账单"]["A2"].value.text,
           '杂木!' in build(SONG)["对账单"]["A2"].value.text),
          (True, False))


def test_other_products_kept_in_main_only():
    other = row("2026-12-13", "桂A00001", "杨木片", 20.0)
    wb = build(SONG + [other])
    check("其它品名不单独建表", wb.sheetnames, ["对账单", "松木", "松 12.13", "松 12.14"])
    ws = wb["对账单"]
    f = ws["A2"].value
    # 松木 3 条在前，其它品名以数组常量嵌在 VSTACK 里保留在主表末尾，
    # 合计 SUM 也带上它的数值（结算重量 25.952），且除 A2 外无单元格值
    check("主表公式含其它品名常量",
          ('杨木片' in f.text, f.ref, "桂A00001" in f.text), (True, "A2:U7", True))
    check("主表合计含其它品名",
          'SUM(松木!H3:H5,20.0)' in f.text, True)
    check("主表其它品名区也清空",
          [ws.cell(r, 4).value for r in range(3, 7)], [None] * 4)


def test_third_kind():
    an = [
        row("2026-12-13", "桂C30001", "桉木精片", 20.0, price=980.0, sno="A1"),
        row("2026-12-15", "桂C30002", "桉木精片", 21.5, price=980.0, sno="A2"),
    ]
    wb = build(SONG + ZA + an)
    check("三品类工作表顺序", wb.sheetnames,
          ["对账单", "松木", "杂木", "桉木",
           "松 12.13", "松 12.14", "杂 12.13", "杂 12.15",
           "桉 12.13", "桉 12.15"])
    ws = wb["对账单"]
    f = ws["A2"].value
    check("三品类：公式依次引用松木/杂木/桉木表",
          (f.text.index("松木!A2:T2") < f.text.index("杂木!A3"),
           f.text.index("杂木!A3") < f.text.index("桉木!A3")),
          (True, True))
    check("三品类：合计 SUM 覆盖三张品类表",
          'SUM(松木!E3:E5,杂木!E3:E4,桉木!E3:E4)' in f.text, True)
    check("三品类：只松木时不含桉木表",
          '桉木!' in build(SONG)["对账单"]["A2"].value.text, False)



def test_empty_rows():
    wb = build([])
    check("无数据只出对账单一页", wb.sheetnames, ["对账单"])
    ws = wb["对账单"]
    f = ws["A2"].value
    check("无数据仍只有 A2 公式", (f.ref, ws.cell(3, 2).value,
                                  ws.cell(3, 6).value), ("A2:U3", None, None))
    check("无数据合计公式写 0",
          ('SEQUENCE(,21)=6,0,' in f.text, 'SEQUENCE(,21)=2,"合计"' in f.text),
          (True, True))


def main():
    test_dynamic_array_metadata()
    test_both_kinds()
    test_delivery_sheets()
    test_single_kind_only_adds_that_kind()
    test_other_products_kept_in_main_only()
    test_third_kind()
    test_empty_rows()
    failed = [l for l, ok in RESULTS if not ok]
    print("\n%d/%d 通过" % (len(RESULTS) - len(failed), len(RESULTS)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
