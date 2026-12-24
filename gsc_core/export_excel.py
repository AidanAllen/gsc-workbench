"""按筛选条件导出「木片对账单」/「木片结算单」Excel。

两种版式分别复刻用户提供的模板（工作簿1.xlsx、木片结算单（2026.11.30）.xlsx）：
标题、表头、明细、合计、签名/盖章区，宋体 + 细实线边框，A4 横向打印。

数据来源：orders 表（筛选）+ track_pound 表（磅单）。
没有磅单的订单也会导出一行，重量类留空，便于现场核对。
"""

import datetime
import io
import re
import zipfile
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.formula import ArrayFormula
from openpyxl.worksheet.properties import PageSetupProperties

from gsc_core import config
from gsc_core.common import DEFAULT_CONTRACT_NO, query_orders
from gsc_core.deduct import statement_deduct_values

# ---------------------------------------------------------------- 版式常量

THIN = Side(style="thin", color="000000")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
TITLE_FONT = Font(name="宋体", size=18, bold=True)
HEAD_FONT = Font(name="宋体", size=12, bold=True)
BODY_FONT = Font(name="宋体", size=12)
TOTAL_FONT = Font(name="宋体", size=12, bold=True)
PARTY_FONT = Font(name="宋体", size=11, bold=True)
NOTE_FONT = Font(name="宋体", size=11)
SMALL_BOLD_FONT = Font(name="宋体", size=10, bold=True)
CENTER = Alignment(horizontal="center", vertical="center")
LEFT = Alignment(horizontal="left", vertical="center")

# 单元格格式：文本 / 2 位、3 位小数；结算单的金额列负值显示为红色（会计式）
FMT = {"text": "@", "seq": "0", "dec2": "#,##0.00", "dec3": "#,##0.000"}
MONEY_FMT = '0.00_);[Red]\\(0.00\\)'
DATE_FMT = "yyyy/MM/dd"   # 结算单交易时间 / 结算日期的日期格式


# ---------------------------------------------------------------- 对账单

# 甲方公司名由服务端从 GSC 会话接口动态注入（见 set_company_name），
# 仓库内不硬编码真实客户名称；未注入时用占位符，保证独立运行不出错。
COMPANY_NAME = "客户公司"
SHEET_NAME = "对账单"


def set_company_name(name):
    """注入当前会话的公司名（GSC userinfos/data 的 orgName）。"""
    global COMPANY_NAME
    if name and str(name).strip():
        COMPANY_NAME = str(name).strip()

# (表头文字, 数据键, 类型)  类型: text / dec2 / dec3 / seq / money
COLUMNS = [
    ("序号", "__seq__", "seq"),
    ("交易时间", "trade_date", "text"),
    ("供货人", "vendor_name", "text"),
    ("车牌号", "car_num", "text"),
    ("品名", "product_name", "text"),
    ("司磅重量", "gross_weight", "dec3"),
    ("总扣点", "total_deduct", "dec2"),
    ("水分", "moisture", "dec2"),
    ("结算重量", "settle_weight", "dec3"),
    ("销售含税单价", "settle_price", "dec2"),
    ("销售含税总价", "settle_amount", "dec2"),
    ("非合约木片", "stmt_非合约木片", "dec2"),
    ("过大片", "stmt_过大片", "dec2"),
    ("木屑", "stmt_木屑", "dec2"),
    ("树皮", "stmt_树皮", "dec2"),
    ("木节", "stmt_木节", "dec2"),
    ("腐材", "stmt_腐材", "dec2"),
    ("杂物", "stmt_杂物", "dec2"),
    ("单号", "sno", "text"),
    ("库位", "location", "text"),
    ("备注", "remark", "text"),
]

# 品类表列宽（模板 px → 字符宽度）；主表最左侧多一列「序号」，其余列与品类表同宽
# （None = 保持默认列宽：水分，木屑~杂物）
KIND_WIDTHS = [12.62, 35.50, 10.88, 12.00, 10.38, 9.00, None, 12.88, 13.75, 14.88,
               11.88, 9.00, None, None, None, None, 9.88, 17.38, 8.38, 8.00]
WIDTHS = [7.12] + KIND_WIDTHS

# 合计行求和列：司磅重量 / 结算重量 / 销售含税总价
SUM_COLS = [(6, "dec3"), (9, "dec3"), (11, "dec2")]

# ---------------------------------------------------------------- 下游对账单附加表
# 导出下游对账单时，除主表「木片对账单」外，按品名品类追加：
#   1) 品类表：松木 / 杂木 / 桉木（主表去掉「序号」列，含备用空行、合计、签名区）；
#   2) 每日送货单：「松 mm.dd」「杂 mm.dd」「桉 mm.dd」（车牌号码 + 结算重量，E7/E9 引用发货日期）。
# 品类按品名里的关键字判断；导出数据里没有的品类不生成任何工作表
# （只存在一种就只加一种）。
WOOD_KINDS = [("松木", "松"), ("杂木", "杂"), ("桉木", "桉")]

# 品类表列（= 主表 COLUMNS 去掉首列「序号」），合计列随之左移一列（E/H/J）。
# 品类表求和列 = 主表求和列左移一列，从 SUM_COLS 推导，避免两处硬编码失同步。
KIND_COLUMNS = COLUMNS[1:]
KIND_SUM_COLS = [(col - 1, fmt) for col, fmt in SUM_COLS]
KIND_TITLE_MERGE = "A1:S1"   # 模板标题合并到 S 列

# 送货单（每日一页）固定版式；收货单位 / 地址在 .env 配置（不把真实业务名称写进代码）
DELIVERY_WIDTHS = [21.50, 14.00, 15.62, 16.12, 13.75, 18.88]
DELIVERY_BUYER = config.env_value("GSC_DELIVERY_BUYER", "收货单位（未配置）")
DELIVERY_ADDR = config.env_value("GSC_DELIVERY_ADDR", "收货地址（未配置）")
DELIVERY_NOTICE = ("尊敬的客户：\n  您好！请您在收货时确认货物外包装、重量、箱数及货物"
                   "没有损坏、短缺的情况下签字和盖章。")
DELIVERY_TIP = "物流公司将客户签收后的送货单及到货磅单寄回或者拍照回传给发货单位"
DELIVERY_WEIGHT_FMT = "#,##0.000_ "        # C 列结算重量
DELIVERY_E7_FMT = "yyyymmdd"               # E7 送货单号（引用 E9）
DELIVERY_E9_FMT = "[$-409]yyyy\\-mm\\-dd;@"  # E9 到货日期（引用发货日期单元格）
DELIVERY_DATE_FMT = "yyyy/m/d"             # 发货日期


# ---------------------------------------------------------------- 结算单

SETTLE_TITLE = "木片结算单（{period}）"
SETTLE_SHEET = "结算单"
# 甲方（需方）用动态注入的 COMPANY_NAME；乙方（供方）由导出时选中的上游供应商决定。
SETTLE_PARTY_B = "供方公司"   # 未选供应商时的占位
SETTLE_CONTRACT = DEFAULT_CONTRACT_NO  # 未选供应商时的兜底编号（供应商配置优先）
# 结算单「含税单价」= GSC 结算价格 - price_adjust（元）。
# 减价金额按供应商的供货类型配置（先货后款/先款后货，默认 5），导出时传入。
DEFAULT_PRICE_ADJUST = 5

SETTLE_COLUMNS = [
    ("序号", "__seq__", "seq"),
    ("交易时间", "trade_date", "text"),
    ("车牌号", "car_num", "text"),
    ("品名", "product_name", "text"),
    ("司磅重量", "gross_weight", "dec3"),
    ("总扣点", "total_deduct", "dec2"),
    ("水分", "moisture", "dec2"),
    ("结算重量", "settle_weight", "dec3"),
    ("含税单价", "settle_price", "dec2"),
    ("含税总价", "settle_amount", "dec2"),
    ("非合约木片", "stmt_非合约木片", "dec2"),
    ("过大片", "stmt_过大片", "dec2"),
    ("木屑", "stmt_木屑", "dec2"),
    ("树皮", "stmt_树皮", "dec2"),
    ("木节", "stmt_木节", "dec2"),
    ("腐材", "stmt_腐材", "dec2"),
    ("杂物", "stmt_杂物", "dec2"),
    ("单号", "sno", "text"),
    ("已支付进度款", "paid", "money"),
    ("还应支付", "unpaid", "money"),
    ("备注", "remark", "text"),
]

# 结算单列宽（px → (px-5)/7）；R 列单号固定 16 字符宽
SETTLE_WIDTHS = [5.00, 12.00, 12.00, 10.10, 11.30, 9.40, 8.30, 13.30, 12.10,
                 15.90, 13.00, 11.10, 9.90, 8.30, 8.30, 11.00, 8.30, 16.00,
                 15.40, 13.40, 7.60]

# 本期合计求和列：司磅重量 / 结算重量 / 含税总价 / 已支付进度款 / 还应支付
SETTLE_SUM_COLS = [(5, "dec3"), (8, "dec3"), (10, "dec2"), (19, "money"), (20, "money")]

# 常规（General）格式列：A 序号、E–Q 明细数值、S–T 手填金额；
# B 日期、C/D/R/U 文本列保持各自格式。明细序号写公式 =ROW()-4（第 5 行起 → 1）。
SETTLE_GENERAL_COLS = frozenset({1, *range(5, 18), 19, 20})
SETTLE_SEQ_FORMULA = "=ROW()-4"


# ---------------------------------------------------------------- 取数

def _date_part(v):
    """从各种时间字符串里取 YYYY-MM-DD。"""
    if not v:
        return ""
    s = str(v).strip().replace("T", " ")
    return s[:10] if len(s) >= 10 else s


def _first_time(*values):
    """按顺序取第一个能解析出日期的时间值，返回其原始字符串；都没有返回 ""。"""
    for v in values:
        if v and _date_part(v):
            return str(v).strip()
    return ""


def _num(v):
    """字符串转数字；空值 / 非数字返回 None（单元格留空）。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    s = str(v).strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def collect_rows(group=None, keyword=None, status=None, enter_date_start=None,
                 enter_date_end=None, product_type=None, date_type=None):
    """按筛选条件取出订单 + 磅单，返回可直接写入表格的行 dict 列表。

    筛选口径与列表页一致（共用 query_orders），date_type 决定日期范围按录单还是磅单取。
    按交易时间先后升序，没有时间的排最后。
    """
    rows = []
    for o in query_orders(group=group, keyword=keyword, status=status,
                          enter_date_start=enter_date_start,
                          enter_date_end=enter_date_end,
                          product_type=product_type, date_type=date_type):
        p = o["_pound"] or {}
        raw = o["_raw"]
        trade = _first_time(p.get("enter_time"), p.get("out_time"),
                           o.get("enter_time"), o.get("bill_date"),
                           raw.get("ENTERTIME"))

        # 司磅重量 = 净重 = 毛重 - 皮重（GSC 页面「司磅重量」即净重，非毛重）
        gw = _num(p.get("gross_weight"))
        tw = _num(p.get("tare_weight"))
        net = round(gw - tw, 3) if gw is not None and tw is not None else None

        # 对账单扣点列走独立口径：直接取磅单 UDEC 原始字段（非合约木片=UDEC2）
        sdv = statement_deduct_values(p)

        # 按完整交易时间先后排序（同一天内也有先后），表格里只展示日期
        rows.append({
            "_sort": (trade == "", trade.replace("T", " "),
                      str(p.get("sno") or o.get("bill_code") or "")),
            "trade_date": _date_part(trade),
            "vendor_name": p.get("vendor_name") or o.get("vendor_name") or "",
            "car_num": p.get("car_num") or o.get("car_num") or raw.get("CARNUM", ""),
            "product_name": (p.get("product_name") or o.get("product_type_name")
                             or raw.get("PRODUCTTYPE_NAME", "")),
            "gross_weight": net,  # 司磅重量 = 净重
            "total_deduct": p.get("total_deduct"),
            "moisture": p.get("moisture"),
            "settle_weight": p.get("settle_weight"),
            "settle_price": p.get("settle_price"),
            "settle_amount": p.get("settle_amount"),
            "stmt_非合约木片": sdv["UDEC2"],   # 非合约木片（对账单口径）
            "stmt_过大片": sdv["UDEC11"],      # 过大片
            "stmt_木屑": sdv["UDEC12"],        # 木屑
            "stmt_树皮": sdv["UDEC14"],        # 树皮
            "stmt_木节": sdv["UDEC16"],        # 木节
            "stmt_腐材": sdv["UDEC17"],        # 腐材
            "stmt_杂物": sdv["UDEC18"],        # 杂物
            "sno": p.get("sno") or o.get("bill_code") or raw.get("BILLCODE", ""),
            "location": "",
            "remark": "",
        })

    rows.sort(key=lambda r: r.pop("_sort"))
    return rows


# ---------------------------------------------------------------- 写表（两种版式共用）

def _new_sheet(title, widths):
    wb = Workbook()
    ws = wb.active
    ws.title = title
    for i, w in enumerate(widths, 1):
        if w:
            ws.column_dimensions[get_column_letter(i)].width = w
    return wb, ws


def _write_header(ws, columns, row, general_cols=()):
    for i, (head, _, _) in enumerate(columns, 1):
        c = ws.cell(row, i, head)
        c.font = HEAD_FONT
        c.alignment = CENTER
        c.border = BORDER
        c.number_format = "General" if i in general_cols else "@"
    ws.row_dimensions[row].height = 20


def _cell_value(row, key, typ, idx):
    if typ == "seq":
        return idx
    if typ == "money":
        return None   # 已支付进度款 / 还应支付：留空待填
    val = row.get(key, "")
    if typ != "text":
        return _num(val)
    return "" if val is None else val


def _to_date(v):
    """把 "YYYY-MM-DD[ HH:MM:SS]" 字符串转成 date；已是日期或无法解析时原样返回。

    文本格式（@）下数字格式不生效，B 列交易时间要显示成 yyyy/MM/dd 必须写真日期值。
    """
    if isinstance(v, (datetime.date, datetime.datetime)):
        return v
    s = str(v or "").strip()
    if len(s) >= 10:
        try:
            return datetime.datetime.strptime(s[:10], "%Y-%m-%d").date()
        except ValueError:
            pass
    return v


def _write_detail(ws, columns, start_row, rows, wrap_keys=(), date_formats=None,
                  seq_formula=None, general_cols=()):
    """写入明细行，返回下一行的行号。

    date_formats：{数据键: 数字格式}，命中的列把字符串日期转成日期值再套格式。
    seq_formula：序号列改写为该公式（如 "=ROW()-4"），缺省写递增数字。
    general_cols：命中列写入「常规」数字格式（General）。
    """
    date_formats = date_formats or {}
    general_cols = general_cols or ()
    r = start_row
    for idx, row in enumerate(rows, 1):
        for i, (_, key, typ) in enumerate(columns, 1):
            val = (seq_formula if typ == "seq" and seq_formula
                   else _cell_value(row, key, typ, idx))
            c = ws.cell(r, i, val)
            c.font = BODY_FONT
            c.alignment = Alignment(horizontal="center", vertical="center",
                                    wrap_text=key in wrap_keys)
            c.border = BORDER
            if key in date_formats:
                c.value = _to_date(c.value)
                c.number_format = date_formats[key]
            elif i in general_cols:
                c.number_format = "General"
            else:
                c.number_format = MONEY_FMT if typ == "money" else FMT.get(typ, "@")
        ws.row_dimensions[r].height = 20
        r += 1
    return r


def _write_sum(ws, row, ncol, label, label_col, sum_cols, first_row, last_row, font,
               general_cols=()):
    """写入合计行：整行加边框，label_col 写文字，sum_cols 写 SUM 公式。"""
    general_cols = general_cols or ()
    for i in range(1, ncol + 1):
        c = ws.cell(row, i)
        c.font = font
        c.alignment = CENTER
        c.border = BORDER
    ws.cell(row, label_col, label)
    # 无明细行时（first_row > last_row）不能写倒序的 SUM 范围，WPS 会提示
    # 「公式引用范围无效 / 可能无法正确计算」；此时直接写 0。
    empty = first_row > last_row
    for col, fmt in sum_cols:
        letter = get_column_letter(col)
        if empty:
            c = ws.cell(row, col, 0)
        else:
            c = ws.cell(row, col, f"=SUM({letter}{first_row}:{letter}{last_row})")
        c.number_format = ("General" if col in general_cols
                           else MONEY_FMT if fmt == "money" else FMT[fmt])
    ws.row_dimensions[row].height = 20


def _setup_print(ws, last_col, last_row, title_rows):
    """打印设置：A4 横向、缩到一页宽、每页重复标题行。"""
    ws.print_area = f"A1:{last_col}{last_row}"
    ws.print_title_rows = title_rows
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0


def _save(wb):
    # 对账单主表 A2 是动态数组公式（VSTACK/HSTACK/SEQUENCE），打开时全量重算，
    # 避免 WPS/Excel 沿用缓存值或提示「公式未计算」。
    wb.calculation.fullCalcOnLoad = True
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


# Excel/WPS 动态数组（溢出）单元格元数据：有 cm="1" + xl/metadata.xml 才把
# A2 认作「一格公式溢出」，否则会当成旧式多单元格数组公式、整片格子都显示公式。
DA_METADATA_XML = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<metadata xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
    'xmlns:xlrd="http://schemas.microsoft.com/office/spreadsheetml/2017/richdata" '
    'xmlns:xda="http://schemas.microsoft.com/office/spreadsheetml/2017/dynamicarray">'
    '<metadataTypes count="1"><metadataType name="XLDAPR" minSupportedVersion="120000" '
    'copy="1" pasteAll="1" pasteValues="1" merge="1" splitFirst="1" rowColShift="1" '
    'clearFormats="1" clearComments="1" assign="1" coerce="1" cellMeta="1"/>'
    '</metadataTypes><futureMetadata name="XLDAPR" count="1"><bk><extLst>'
    '<ext uri="{bdbb8cdc-fa1e-496e-a857-3c3f30c029c3}">'
    '<xda:dynamicArrayProperties fDynamic="1" fCollapsed="0"/>'
    '</ext></extLst></bk></futureMetadata><cellMetadata count="1">'
    '<bk><rc t="1" v="0"/></bk></cellMetadata></metadata>')


def _next_rid(rels_xml):
    """从 workbook.xml.rels 里取下一个可用 rId（现有最大 rId + 1），避免硬编码冲突。"""
    ids = [int(m) for m in re.findall(r'Id="rId(\d+)"', rels_xml)]
    return max(ids, default=0) + 1


def _mark_dynamic_array(buf):
    """给含 A2 数组公式的工作簿补上动态数组元数据（cm="1" + metadata.xml）。

    否则 WPS/Excel 会把 A2:U{n} 当成旧式数组公式，看起来每个格子都是公式。
    只改第一张工作表（对账单）的 A2，并缓存其溢出首格值「序号」。
    """
    zin = zipfile.ZipFile(buf)
    names = zin.namelist()
    out = io.BytesIO()
    marked = False
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for name in names:
            data = zin.read(name)
            if (not marked and name.startswith("xl/worksheets/sheet")
                    and name.endswith(".xml")):
                text = data.decode("utf-8")
                if '<c r="A2"' in text and '<f t="array"' in text:
                    text = re.sub(r'<c r="A2"([^>]*)>',
                                  r'<c r="A2"\1 cm="1" t="str">', text, count=1)
                    text = text.replace("</f><v></v></c>",
                                        "</f><v>序号</v></c>", 1)
                    data = text.encode("utf-8")
                    marked = True
            elif name == "xl/_rels/workbook.xml.rels":
                text = data.decode("utf-8")
                if "metadata.xml" not in text:
                    rid = _next_rid(text)
                    text = text.replace(
                        "</Relationships>",
                        f'<Relationship Id="rId{rid}" '
                        'Type="http://schemas.openxmlformats.org/officeDocument/'
                        '2006/relationships/sheetMetadata" Target="metadata.xml"/>'
                        "</Relationships>")
                data = text.encode("utf-8")
            elif name == "[Content_Types].xml":
                text = data.decode("utf-8")
                if "/xl/metadata.xml" not in text:
                    text = text.replace(
                        "</Types>",
                        '<Override PartName="/xl/metadata.xml" ContentType="'
                        'application/vnd.openxmlformats-officedocument.'
                        'spreadsheetml.sheetMetadata+xml"/></Types>')
                data = text.encode("utf-8")
            zout.writestr(name, data)
        if "xl/metadata.xml" not in names:
            zout.writestr("xl/metadata.xml", DA_METADATA_XML)
    out.seek(0)
    return out


# ---------------------------------------------------------------- 木片对账单

# ---------------------------------------------------------------- 下游对账单附加表

def _kind_of(product_name):
    """按品名关键字判断木材品类，返回 (品类名, 送货单简称) 或 (None, None)。

    如「松木精片」→ ("松木", "松")、「杂木精片」→ ("杂木", "杂")；
    都不匹配（其它品名 / 空）返回 (None, None)，不生成附加表。
    """
    s = str(product_name or "")
    for kind, short in WOOD_KINDS:
        if kind in s:
            return kind, short
    return None, None


def _box(ws, r1, c1, r2, c2, value=None, font=None, align=None,
         number_format=None, bordered=True):
    """给矩形区域设字体/对齐/边框，写入左上角值并合并（1 行 1 列即普通单元格）。

    边框按整块外框画：只在区域四边的单元格上描边，内部单元格无边框，
    与模板里合并单元格的效果一致。
    """
    for r in range(r1, r2 + 1):
        for c in range(c1, c2 + 1):
            cell = ws.cell(r, c)
            if font is not None:
                cell.font = font
            if align is not None:
                cell.alignment = align
            if number_format:
                cell.number_format = number_format
            if bordered:
                cell.border = Border(
                    left=THIN if c == c1 else None,
                    right=THIN if c == c2 else None,
                    top=THIN if r == r1 else None,
                    bottom=THIN if r == r2 else None)
    if value is not None:
        ws.cell(r1, c1).value = value
    if (r1, c1) != (r2, c2):
        ws.merge_cells(start_row=r1, start_column=c1, end_row=r2, end_column=c2)


def _write_kind_sheet(wb, kind, rows):
    """写品类表（松木 / 杂木 / 桉木）：主表去掉「序号」列，数据 + 备用空行 + 合计 + 签名区。"""
    ws = wb.create_sheet(kind)
    for i, w in enumerate(KIND_WIDTHS, 1):
        if w:
            ws.column_dimensions[get_column_letter(i)].width = w
    ncol = len(KIND_COLUMNS)

    # 标题（模板合并到 S 列）
    ws.merge_cells(KIND_TITLE_MERGE)
    c = ws.cell(1, 1, f"{COMPANY_NAME}木片对账单")
    c.font = TITLE_FONT
    c.alignment = CENTER
    ws.row_dimensions[1].height = 60

    # 表头（第 2 行）：品类表所有列均为常规格式
    _write_header(ws, KIND_COLUMNS, 2, general_cols=range(1, ncol + 1))

    # 明细（第 3 行起）
    r = _write_detail(ws, KIND_COLUMNS, 3, rows)

    # J 列「销售含税总价」写公式 =结算重量 H × 销售含税单价 I，改重量/单价后自动重算；
    # 缺重量或单价的行保持留空，不写公式，避免显示 0.00。
    for offset, row in enumerate(rows):
        if (_num(row.get("settle_weight")) is not None
                and _num(row.get("settle_price")) is not None):
            rr = 3 + offset
            ws.cell(rr, 10).value = f"=H{rr}*I{rr}"

    # 备用空行（有边框），与主表一致
    blank = r
    for i in range(1, ncol + 1):
        c = ws.cell(blank, i)
        c.font = BODY_FONT
        c.alignment = CENTER
        c.border = BORDER
        c.number_format = "@"
    ws.row_dimensions[blank].height = 20

    # 合计行（SUM 覆盖到备用空行，空行填数也能算进去）
    _write_sum(ws, blank + 1, ncol, "合计", 1, KIND_SUM_COLS,
               3, blank if rows else 2, BODY_FONT)

    # 空分隔行 + 送货 / 收货签名区
    ws.row_dimensions[blank + 2].height = 17
    sign_start = blank + 3
    for idx, (left, right) in enumerate([("送货经手人签名：", "收货经手人签名："),
                                         ("送货单位盖章：", "收货单位盖章："),
                                         ("日期：", "日期：")]):
        for col, text in ((2, left), (13, right)):
            c = ws.cell(sign_start + idx, col, text)
            c.font = BODY_FONT
            c.alignment = LEFT
        ws.row_dimensions[sign_start + idx].height = 22

    ws.freeze_panes = "E3"   # 同模板：冻结顶部两行与左侧交易时间~车牌号四列
    _setup_print(ws, "S", sign_start + 2, "1:2")
    return ws


def _write_delivery_sheet(wb, title, day, product_name, items):
    """写一张每日送货单工作表（标题如「松 12.13」）。

    day：YYYY-MM-DD；items：当天该品类的明细行（按导出顺序）；
    E9 用公式引用下方「发货日期」单元格、E7 引用 E9，改日期两处跟着变。
    """
    ws = wb.create_sheet(title)
    for i, w in enumerate(DELIVERY_WIDTHS, 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    left_center = Alignment(horizontal="left", vertical="center")
    plain_center = Alignment(vertical="center")

    # 第 1 行：标题「送货单」
    _box(ws, 1, 1, 1, 6, "送货单", font=TITLE_FONT, align=CENTER)
    ws.row_dimensions[1].height = 33

    # 第 2~3 行：提示语（合并 A2:F3）
    _box(ws, 2, 1, 3, 6, DELIVERY_NOTICE,
         font=Font(name="宋体", size=12, bold=True),
         align=Alignment(vertical="center", wrap_text=True))
    ws.row_dimensions[3].height = 35.1

    # 第 4~6 行：收货单位 / 收货地址 / 收货联系人
    _box(ws, 4, 1, 4, 1, "收货单位", font=BODY_FONT, align=plain_center)
    _box(ws, 4, 2, 4, 6, DELIVERY_BUYER, font=BODY_FONT, align=left_center)
    _box(ws, 5, 1, 5, 1, "收货地址", font=BODY_FONT, align=plain_center)
    _box(ws, 5, 2, 5, 6, DELIVERY_ADDR, font=BODY_FONT, align=left_center)
    _box(ws, 6, 1, 6, 1, "收货联系人/手机", font=BODY_FONT, align=plain_center)
    _box(ws, 6, 2, 6, 6, None, font=BODY_FONT, align=CENTER)
    for rr in (4, 5, 6):
        ws.row_dimensions[rr].height = 21

    # 第 7 行：合同/订单号、送货单号（E7 = E9）
    _box(ws, 7, 1, 7, 1, "合同/订单号", font=BODY_FONT, align=CENTER)
    _box(ws, 7, 2, 7, 3, None, font=BODY_FONT, align=CENTER)
    ws.cell(7, 4).value = "送货单号"
    ws.cell(7, 4).font = BODY_FONT
    ws.cell(7, 4).alignment = CENTER
    ws.cell(7, 4).border = BORDER
    _box(ws, 7, 5, 7, 6, "=E9", font=BODY_FONT, align=CENTER,
         number_format=DELIVERY_E7_FMT)
    ws.row_dimensions[7].height = 21

    # 第 8 行：产品信息表头
    for col, text in ((1, "产品名称"), (2, "产品型号"), (3, "包装规格"), (4, "数量（吨）")):
        _box(ws, 8, col, 8, col, text, font=BODY_FONT, align=CENTER)
    _box(ws, 8, 5, 8, 6, "到货日期", font=BODY_FONT, align=CENTER)
    ws.row_dimensions[8].height = 21

    # 第 9 行：产品数据 + 到货日期（E9 引用发货日期单元格）
    # 明细至少占 5 行（第 11~15 行，不足补带边框空行），合计行不早于第 16 行；
    # 合计 total → 注意事项 total+1 → 签名 total+2、total+3 → 发货日期 total+4
    total = max(11 + len(items), 16)
    date_row = total + 4
    _box(ws, 9, 1, 9, 1, "木片", font=BODY_FONT, align=CENTER)
    _box(ws, 9, 2, 9, 2, product_name, font=BODY_FONT, align=CENTER)
    _box(ws, 9, 3, 9, 3, None, font=BODY_FONT, align=plain_center)
    _box(ws, 9, 4, 9, 4, None, font=BODY_FONT, align=plain_center)
    _box(ws, 9, 5, 9, 6, f"=B{date_row}", font=BODY_FONT, align=CENTER,
         number_format=DELIVERY_E9_FMT)
    ws.row_dimensions[9].height = 27.95

    # 第 10 行：明细表头
    _box(ws, 10, 1, 10, 1, "车牌号码", font=BODY_FONT, align=CENTER)
    _box(ws, 10, 2, 10, 2, None, font=BODY_FONT, align=CENTER)
    _box(ws, 10, 3, 10, 3, "结算重量（吨）", font=BODY_FONT, align=CENTER)
    _box(ws, 10, 4, 10, 4, None, font=BODY_FONT, align=CENTER)
    _box(ws, 10, 5, 10, 5, "司机签字", font=BODY_FONT, align=CENTER)
    _box(ws, 10, 6, 10, 6, None, font=BODY_FONT, align=plain_center)
    ws.row_dimensions[10].height = 21.95

    # 明细行（第 11 行起）：车牌号码 / 结算重量
    r = 11
    for it in items:
        _box(ws, r, 1, r, 1, it.get("car_num") or "", font=BODY_FONT,
             align=CENTER, number_format="@")
        _box(ws, r, 2, r, 2, None, font=BODY_FONT, align=CENTER)
        _box(ws, r, 3, r, 3, _num(it.get("settle_weight")), font=BODY_FONT,
             align=CENTER, number_format=DELIVERY_WEIGHT_FMT)
        _box(ws, r, 4, r, 4, None, font=BODY_FONT, align=plain_center)
        _box(ws, r, 5, r, 5, None, font=BODY_FONT, align=plain_center)
        _box(ws, r, 6, r, 6, None, font=BODY_FONT, align=plain_center)
        ws.row_dimensions[r].height = 21.95
        r += 1

    # 不足 5 行明细：补带边框的空行，让合计行固定不早于第 16 行
    while r < total:
        _box(ws, r, 1, r, 1, None, font=BODY_FONT, align=CENTER, number_format="@")
        _box(ws, r, 2, r, 2, None, font=BODY_FONT, align=CENTER)
        _box(ws, r, 3, r, 3, None, font=BODY_FONT, align=CENTER,
             number_format=DELIVERY_WEIGHT_FMT)
        for col in (4, 5, 6):
            _box(ws, r, col, r, col, None, font=BODY_FONT, align=plain_center)
        ws.row_dimensions[r].height = 21.95
        r += 1

    # 合计行（SUM 覆盖到合计行上一行，含补的空行）
    total = r
    _box(ws, total, 1, total, 1, "合计", font=BODY_FONT, align=CENTER)
    _box(ws, total, 2, total, 2, None, font=BODY_FONT, align=plain_center)
    _box(ws, total, 3, total, 3, f"=SUM(C11:C{total - 1})", font=BODY_FONT, align=CENTER)
    for col in (4, 5, 6):
        _box(ws, total, col, total, col, None, font=BODY_FONT, align=plain_center)
    ws.row_dimensions[total].height = 21.95

    # 注意事项
    tip = total + 1
    _box(ws, tip, 1, tip, 1, "注意事项", font=BODY_FONT, align=plain_center)
    _box(ws, tip, 2, tip, 2, DELIVERY_TIP, font=BODY_FONT, align=plain_center)
    for col in (3, 4, 5, 6):
        _box(ws, tip, col, tip, col, None, font=BODY_FONT, align=plain_center)
    ws.row_dimensions[tip].height = 24

    # 签名区（无边框）
    sign = tip + 1
    for idx, (left, right) in enumerate([("送货经手人（签名）：", "收货经手人（签名）："),
                                         ("送货单位（盖章）：", "收货单位（盖章）：")]):
        _box(ws, sign + idx, 1, sign + idx, 1, left, font=BODY_FONT,
             align=plain_center, bordered=False)
        _box(ws, sign + idx, 4, sign + idx, 4, right, font=BODY_FONT,
             align=plain_center, bordered=False)
        ws.row_dimensions[sign + idx].height = 41.1

    # 发货日期（E9 引用的就是 B{date_row}）
    try:
        day_value = datetime.datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        day_value = day
    _box(ws, date_row, 1, date_row, 1, "发货日期：", font=BODY_FONT,
         align=plain_center, bordered=False)
    _box(ws, date_row, 2, date_row, 2, day_value, font=BODY_FONT,
         align=left_center, number_format=DELIVERY_DATE_FMT, bordered=False)
    _box(ws, date_row, 4, date_row, 4, "签收日期：", font=BODY_FONT,
         align=plain_center, bordered=False)
    ws.row_dimensions[date_row].height = 41.1

    # 打印：A4 纵向、缩到一页宽（页边距同模板）
    ws.print_area = f"A1:F{date_row}"
    ws.page_margins.left = ws.page_margins.right = 0.751388888888889
    ws.page_margins.top = ws.page_margins.bottom = 1.0
    ws.page_margins.header = ws.page_margins.footer = 0.5
    ws.page_setup.orientation = "portrait"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    return ws


def _split_kinds(rows):
    """把行按品类拆开：{品类: [行]}，其它品名单独放 others；均保持原顺序。"""
    groups = {}
    others = []
    for r in rows:
        kind, _ = _kind_of(r.get("product_name"))
        if kind:
            groups.setdefault(kind, []).append(r)
        else:
            others.append(r)
    return groups, others


def _array_const_str(r, seq):
    """一行数据转 Excel 数组常量（用于其它品名嵌进对账单公式）。"""
    vals = []
    for _, key, typ in COLUMNS:
        if typ == "seq":
            vals.append(str(seq))
            continue
        v = _cell_value(r, key, typ, seq)
        if v is None:
            vals.append('""')
        elif isinstance(v, (int, float)):
            vals.append(repr(v))
        else:
            vals.append('"' + str(v).replace('"', '""') + '"')
    return ",".join(vals)


def _statement_formula(rows):
    """构造对账单 A2 的动态数组公式（返回 (公式文本, 数组区域末行)）。

    与模板一致：VSTACK(表头, 松木明细块, 杂木明细块, 桉木明细块, 合计行)；数据从品类表
    引用，品类表改数后对账单自动跟着变。只存在某种品类时只引用对应表；
    其它品名没有品类表，按数组常量直接嵌进 VSTACK，仍保留在主表中。
    """
    groups, others = _split_kinds(rows)
    blocks = []
    cur = 3                      # 第 2 行表头，明细从第 3 行开始
    kind_ranges = []             # (品类, 首行, 末行)
    for kind, _ in WOOD_KINDS:
        krows = groups.get(kind) or []
        if not krows:
            continue
        first = cur
        last = cur + len(krows) - 1
        src_last = 2 + len(krows)    # 品类表自身行号：表头第 2 行、数据从第 3 行起
        kind_ranges.append((kind, 3, src_last))
        blocks.append(
            f"_xlfn.HSTACK(ROW(A{first}:A{last})-2,"
            f"_xlfn.HSTACK({kind}!A3:R{src_last},"
            f"{kind}!S3:S{src_last}&\"\",{kind}!T3:T{src_last}&\"\"))")
        cur = last + 1

    if others:
        first = cur
        last = cur + len(others) - 1
        const = ";" .join(_array_const_str(r, first + i - 2)
                          for i, r in enumerate(others))
        blocks.append(
            f"_xlfn.HSTACK(ROW(A{first}:A{last})-2,{{{const}}})")
        cur = last + 1

    total = cur                  # 合计行
    present = [k for k, _ in WOOD_KINDS if groups.get(k)]
    if present:
        header = f'_xlfn.HSTACK("序号",{present[0]}!A2:T2)'
    else:
        heads = [head for head, _, _ in COLUMNS]
        header = "{" + ",".join('"' + h.replace('"', '""') + '"'
                                for h in heads) + "}"

    # 合计行的三处求和。列位置取自主表求和列（SEQUENCE 里的 6/9/11），
    # 引用的列字母取自品类表求和列（E/H/J），数据键一一对应；都由常量推导。
    sum_specs = [(col, get_column_letter(kind_col), key)
                 for (col, _), (kind_col, _), key in zip(
                     SUM_COLS, KIND_SUM_COLS,
                     ("gross_weight", "settle_weight", "settle_amount"))]

    def _sum(kind_letter, key):
        parts = [f"{k}!{kind_letter}{a}:{kind_letter}{b}" for k, a, b in kind_ranges]
        for r in others:
            v = _num(r.get(key))
            if v is not None:
                parts.append(repr(v))
        return f"SUM({','.join(parts)})" if parts else "0"

    total_row = ('IF(_xlfn.SEQUENCE(,21)=1,"",IF(_xlfn.SEQUENCE(,21)=2,"合计",'
                 + "".join(f'IF(_xlfn.SEQUENCE(,21)={col},{_sum(letter, key)},'
                           for col, letter, key in sum_specs)
                 + '""' + ")" * (len(sum_specs) + 2))

    formula = "=_xlfn.VSTACK(" + ",".join([header, *blocks, total_row]) + ")"
    return formula, total


def _style_statement_formula(ws, total):
    """给数组公式覆盖的区域预先铺好字体/边框/数字格式（值由公式溢出）。"""
    ncol = len(COLUMNS)
    for i, (_, key, typ) in enumerate(COLUMNS, 1):
        c = ws.cell(2, i)
        c.font = HEAD_FONT
        c.alignment = CENTER
        c.border = BORDER
        c.number_format = "General"
    ws.row_dimensions[2].height = 20
    for r in range(3, total):
        for i, (_, key, typ) in enumerate(COLUMNS, 1):
            c = ws.cell(r, i)
            c.font = BODY_FONT
            c.alignment = CENTER
            c.border = BORDER
            c.number_format = FMT.get(typ, "@")
        ws.row_dimensions[r].height = 20
    sum_fmt = {col: fmt for col, fmt in SUM_COLS}
    for i in range(1, ncol + 1):
        c = ws.cell(total, i)
        c.font = TOTAL_FONT
        c.alignment = CENTER
        c.border = BORDER
        if i in sum_fmt:
            c.number_format = FMT[sum_fmt[i]]
    ws.row_dimensions[total].height = 20


def _add_downstream_sheets(wb, rows):
    """给下游对账单追加品类表与每日送货单。

    先按数据里实际出现的品类决定生成哪些（只出现松木就只加松木那一套），
    再按「品类表（松木、杂木、桉木）→ 该品类各日送货单（松 12.13…、杂 12.13…、桉 12.13…）」顺序追加。
    """
    groups, _ = _split_kinds(rows)

    for kind, _ in WOOD_KINDS:
        if groups.get(kind):
            _write_kind_sheet(wb, kind, groups[kind])

    for kind, short in WOOD_KINDS:
        krows = groups.get(kind)
        if not krows:
            continue
        days = {}
        for r in krows:
            day = str(r.get("trade_date") or "").strip()[:10]
            if day:
                days.setdefault(day, []).append(r)
        for day in sorted(days):
            items = days[day]
            mmdd = day[5:10].replace("-", ".")      # 2026-12-13 → 12.13
            product = next((it.get("product_name") for it in items
                            if it.get("product_name")), kind)
            _write_delivery_sheet(wb, f"{short} {mmdd}", day, product, items)


def _ordered_rows(rows):
    """对账单主表的行序：松木 → 杂木 → 其它品名，同品类内保持导出顺序（按交易时间）。

    与模板一致：主表 = 松木明细 + 杂木明细 + 合计行；其它品名虽不进品类表，
    但仍保留在主表里，不丢数据。
    """
    prio = {kind: i for i, (kind, _) in enumerate(WOOD_KINDS)}
    def key(item):
        idx, row = item
        kind, _ = _kind_of(row.get("product_name"))
        return (prio.get(kind, len(WOOD_KINDS)), idx)
    return [row for _, row in sorted(enumerate(rows), key=key)]


def build_workbook(rows):
    """把行数据渲染成对账单版式的工作簿，返回 BytesIO。

    工作表顺序：对账单（汇总，带序号与合计行）→ 品类表（松木 / 杂木 / 桉木，
    数据里没有的品类不生成）→ 每日送货单（松 mm.dd / 杂 mm.dd / 桉 mm.dd）。
    """
    rows = _ordered_rows(rows)
    wb, ws = _new_sheet(SHEET_NAME, WIDTHS)
    ncol = len(COLUMNS)
    last_col = get_column_letter(ncol)

    # 标题（合并到最后一列）
    ws.merge_cells(f"A1:{last_col}1")
    c = ws.cell(1, 1, f"{COMPANY_NAME}木片对账单")
    c.font = TITLE_FONT
    c.alignment = CENTER
    ws.row_dimensions[1].height = 60

    # 对账单整页（表头 + 明细 + 合计）由 A2 一个动态数组公式溢出：
    # =VSTACK(HSTACK("序号",松木!A2:T2), 松木明细, 杂木明细, 合计行)，
    # 数据源是后面的品类表，改品类表后对账单自动更新（与参考文件一致）。
    formula, total = _statement_formula(rows)
    ws["A2"] = ArrayFormula(f"A2:{last_col}{total}", formula)
    _style_statement_formula(ws, total)

    _setup_print(ws, last_col, total, "1:2")
    _add_downstream_sheets(wb, rows)
    return _mark_dynamic_array(_save(wb))


_BAD_FN_CHARS = re.compile(r'[\\/:*?"<>|]')


def _dot_date(v):
    """把日期或日期范围的一端统一成 yyyy.mm.dd（取前 10 位）。"""
    s = str(v or "").strip()[:10]
    return s.replace("-", ".").replace("/", ".")


def _dot_period(start, end, sep="-"):
    """规范化日期范围：起止颠倒自动交换；单日 / 只有一端只写一个日期；无则空串。"""
    ds, de = _dot_date(start), _dot_date(end)
    if ds and de and ds != de:
        if ds > de:
            ds, de = de, ds
        return f"{ds}{sep}{de}"
    return ds or de


def make_filename(group=None, status=None, enter_date_start=None,
                  enter_date_end=None, product_type=None, date_type=None):
    """{需方公司全称}2026.12.13-2026.12.20对账单.xlsx

    对账单导出文件名 = 需方公司全称（登录后动态注入 COMPANY_NAME）+ 磅单日期范围
    （yyyy.mm.dd-yyyy.mm.dd，单日只写一个日期）+「对账单」；其余筛选条件不进文件名。
    未传日期时退回今天，避免出现空日期段。
    """
    date_part = _dot_period(enter_date_start, enter_date_end)
    if not date_part:
        date_part = datetime.date.today().strftime("%Y.%m.%d")
    company = _BAD_FN_CHARS.sub("_", str(COMPANY_NAME or "").strip())
    company = company or "客户公司"
    return f"{company}{date_part}对账单.xlsx"


def export(group=None, keyword=None, status=None, enter_date_start=None,
           enter_date_end=None, product_type=None, date_type=None):
    """导出对账单，返回 (文件字节流, 文件名, 行数)。"""
    rows = collect_rows(group, keyword, status, enter_date_start, enter_date_end,
                        product_type, date_type)
    return (build_workbook(rows),
            make_filename(group, status, enter_date_start, enter_date_end,
                          product_type, date_type),
            len(rows))


# ---------------------------------------------------------------- 木片结算单

# 结算单导出文件名：（供方简称-需方-纸厂）2026.12.01 - 2026.12.07 木片结算单.xlsx
# 供方简称取供应商配置的「简称」字段（见 common.save_supplier / 供应商配置页）；
# 需方与纸厂简称在 .env 配置（GSC_SETTLE_BUYER_SHORT / GSC_SETTLE_MILL_SHORT）。
SETTLE_BUYER_SHORT = config.env_value("GSC_SETTLE_BUYER_SHORT", "需方")
SETTLE_MILL_SHORT = config.env_value("GSC_SETTLE_MILL_SHORT", "纸厂")
SETTLE_FILE_SUFFIX = "木片结算单"


def _settle_filename(period=None, party_short=None, enter_date_start=None,
                     enter_date_end=None):
    """（供方简称-需方-纸厂）2026.12.01 - 2026.12.07 木片结算单.xlsx

    日期取导出弹窗选中的磅单日期范围：单日只写一个日期，跨日写「起 - 止」；
    未传范围时退回 period（如 "2026.11.30"）。供方段用传入的简称（供应商配置），
    缺省用占位名；需方 / 纸厂简称取 .env 配置。
    """
    date_part = _dot_period(enter_date_start, enter_date_end, " - ")
    if not date_part:
        p = str(period or "").strip()
        date_part = p if " - " in p else p.replace("-", ".").replace("/", ".")
    if not date_part:
        date_part = datetime.date.today().strftime("%Y.%m.%d")
    supplier = _BAD_FN_CHARS.sub("_", str(party_short or "").strip())
    supplier = supplier or SETTLE_PARTY_B
    return (f"（{supplier}-{SETTLE_BUYER_SHORT}-{SETTLE_MILL_SHORT}）"
            f"{date_part} {SETTLE_FILE_SUFFIX}.xlsx")


CENT = Decimal("0.01")


def _dec(v):
    """转 Decimal（保留原始精度）；空值 / 非数字返回 None。"""
    if v is None:
        return None
    try:
        d = Decimal(repr(v)) if isinstance(v, float) else Decimal(str(v).strip().replace(",", ""))
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def _settlement_pricing(rows, price_adjust=DEFAULT_PRICE_ADJUST):
    """结算单的价格口径（对账单版式不经过这里）：

    含税单价 = GSC 结算价格 - price_adjust（元，按供应商供货类型配置，默认 5）
    含税总价 = 结算重量 × 含税单价，四舍五入保留 2 位小数
    结算重量原样使用，不做任何舍入。
    未结算（没有结算重量）的行只给单价，总价留空。

    必须用 Decimal：单价尾数为 5 时，乘积第三位小数经常正好是 5（如 25.549 × 1165 = 29764.585），
    浮点 round() 会因二进制误差把它舍成 .58，而不是四舍五入的 .59。
    """
    adjust = _dec(price_adjust) or Decimal(str(DEFAULT_PRICE_ADJUST))
    out = []
    for r in rows:
        price, weight = _dec(r.get("settle_price")), _dec(r.get("settle_weight"))
        price = ((price - adjust).quantize(CENT, rounding=ROUND_HALF_UP)
                 if price is not None else None)
        amount = (float((weight * price).quantize(CENT, rounding=ROUND_HALF_UP))
                  if price is not None and weight is not None else None)
        out.append({**r, "settle_price": float(price) if price is not None else None,
                    "settle_amount": amount})
    return out


def _period_from_range(start, end):
    """把磅单/录单日期筛选范围转成结算单标题括号里的日期标签。

    单日（或只给一端）→ "2026.12.09"；跨日 → "2026.11.26 - 2026.11.30"。
    输入形如 "2026-11-26" / "2026/11/26" / "2026.11.26"，统一点分隔。
    """
    return _dot_period(start, end, " - ")


def build_settlement(rows, period=None, party_b=None, price_adjust=None,
                     contract_no=None, period_no=None,
                     enter_date_start=None, enter_date_end=None):
    """生成「结算单」版式的工作簿，返回 BytesIO。

    period：结算期标签，写入标题括号里，如 "2026.11.30"；缺省时优先用日期
            筛选范围（enter_date_start/end），再退到数据最大交易日。
    party_b：乙方（供方）名称，即导出时选中的上游供应商；缺省用占位。
    price_adjust：单价减价金额（元），缺省 5。
    contract_no：购销合同编号，来自选中供应商；缺省用默认编号。
    period_no：第几期结算，导出弹窗填写；缺省 1。
    enter_date_start / enter_date_end：导出时的日期筛选范围，用于推导标题日期。
    """
    rows = _settlement_pricing(rows, price_adjust or DEFAULT_PRICE_ADJUST)
    supplier_b = (party_b or "").strip() or SETTLE_PARTY_B
    contract = (str(contract_no).strip() if contract_no is not None else "") or SETTLE_CONTRACT
    try:
        issue = max(1, int(period_no))
    except (TypeError, ValueError):
        issue = 1
    if period is None:
        # 优先用日期筛选范围；无筛选时退到数据最大交易日。
        period = _period_from_range(enter_date_start, enter_date_end)
        if not period:
            dates = [r["trade_date"] for r in rows if r.get("trade_date")]
            period = max(dates) if dates else datetime.date.today().strftime("%Y.%m.%d")
    # 统一日期分隔符为点号（模板风格）；范围串「2026.11.26 - 2026.11.30」里的
    # 短横是范围分隔符，必须保留，故仅当不含范围分隔时才替换连字符。
    period = str(period).replace("/", ".")
    if " - " not in period:
        period = period.replace("-", ".")
    today = datetime.date.today()

    wb, ws = _new_sheet(SETTLE_SHEET, SETTLE_WIDTHS)
    ncol = len(SETTLE_COLUMNS)
    last_col = get_column_letter(ncol)
    wrap_left = Alignment(horizontal="left", vertical="center", wrap_text=True)

    # 第 1 行：标题
    ws.merge_cells(f"A1:{last_col}1")
    c = ws.cell(1, 1, SETTLE_TITLE.format(period=period))
    c.font = TITLE_FONT
    c.alignment = CENTER
    ws.row_dimensions[1].height = 60

    # 第 2 行：甲乙双方名称（甲方名称与第 3 行合同说明从 A 列起，与表头左对齐）
    for col, text in ((1, f"甲方（需方）名称：{COMPANY_NAME}"),
                      (11, f"乙方（供方）名称：{supplier_b}")):
        c = ws.cell(2, col, text)
        c.font = PARTY_FONT
        c.alignment = LEFT
    ws.row_dimensions[2].height = 31

    # 第 3 行：合同说明 + 结算日期
    c = ws.cell(3, 1, f"本结算对账单是编号为 {contract} 的《购销合同》项下的第 {issue} 期结算单")
    c.font = NOTE_FONT
    c.alignment = LEFT
    c = ws.cell(3, 11, "结算日期：")
    c.font = SMALL_BOLD_FONT
    c.alignment = wrap_left
    c = ws.cell(3, 12, today)
    c.font = SMALL_BOLD_FONT
    c.alignment = wrap_left
    c.number_format = DATE_FMT
    ws.row_dimensions[3].height = 31

    # 第 4 行表头，第 5 行起明细，明细下一行本期合计（无备用空行）
    _write_header(ws, SETTLE_COLUMNS, 4, general_cols=SETTLE_GENERAL_COLS)
    r = _write_detail(ws, SETTLE_COLUMNS, 5, rows, wrap_keys=("product_name",),
                      date_formats={"trade_date": DATE_FMT},
                      seq_formula=SETTLE_SEQ_FORMULA,
                      general_cols=SETTLE_GENERAL_COLS)
    # J 列「含税总价」写公式 =ROUND(结算重量 H × 含税单价 I, 2)，改重量/单价后自动重算；
    # 缺重量或单价（未结算）的行保持留空，不写公式，避免显示 0.00。
    for offset, row in enumerate(rows):
        if (_num(row.get("settle_weight")) is not None
                and _num(row.get("settle_price")) is not None):
            rr = 5 + offset
            ws.cell(rr, 10).value = f"=ROUND(H{rr}*I{rr},2)"
    total = r
    _write_sum(ws, total, ncol, "本期合计", 2, SETTLE_SUM_COLS, 5, max(r - 1, 4),
               PARTY_FONT, general_cols=SETTLE_GENERAL_COLS)

    # 空 2 行后是盖章 / 经办人 / 部门审核 / 日期区
    sign_start = total + 3
    ws.row_dimensions[total + 1].height = 20
    ws.row_dimensions[total + 2].height = 20
    for idx, (left, right, height) in enumerate([
            (f"需方（甲方）盖章：{COMPANY_NAME}", f"供方（乙方）盖章： {supplier_b}", 20),
            ("经办人：", "经办人：", 31),
            ("部门审核：", None, 31)]):
        for col, text in ((2, left), (12, right)):
            if text is None:
                continue
            c = ws.cell(sign_start + idx, col, text)
            c.font = BODY_FONT
            c.alignment = LEFT
        ws.row_dimensions[sign_start + idx].height = height

    # 日期：两侧各一个合并单元格
    date_row = sign_start + 3
    date_fmt = 'yyyy"年"m"月"d"日";@'
    for label_col, value_col, end_col in ((2, 3, 4), (12, 13, 14)):
        c = ws.cell(date_row, label_col, "日期：")
        c.font = BODY_FONT
        c.alignment = LEFT
        ws.merge_cells(start_row=date_row, start_column=value_col,
                       end_row=date_row, end_column=end_col)
        c = ws.cell(date_row, value_col, today)
        c.font = BODY_FONT
        c.alignment = CENTER
        c.number_format = date_fmt
    ws.row_dimensions[date_row].height = 22

    _setup_print(ws, last_col, date_row, "1:4")
    return _save(wb)


def export_settlement(group=None, keyword=None, status=None, enter_date_start=None,
                      enter_date_end=None, product_type=None, period=None,
                      party_b=None, party_short=None, price_adjust=None,
                      contract_no=None, period_no=None, date_type=None):
    """导出结算单，返回 (文件字节流, 文件名, 行数)。

    party_short：所选供应商的简称，用于文件名（如 （某供方-需方-纸厂）…）。
    """
    rows = collect_rows(group, keyword, status, enter_date_start, enter_date_end,
                        product_type, date_type)
    return (build_settlement(rows, period, party_b=party_b, price_adjust=price_adjust,
                             contract_no=contract_no, period_no=period_no,
                             enter_date_start=enter_date_start,
                             enter_date_end=enter_date_end),
            _settle_filename(period, party_short=party_short,
                             enter_date_start=enter_date_start,
                             enter_date_end=enter_date_end),
            len(rows))
