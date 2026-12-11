"""按筛选条件导出「木片对账单」/「木片结算单」Excel。

两种版式分别复刻用户提供的模板（工作簿1.xlsx、木片结算单（2026.11.30）.xlsx）：
标题、表头、明细、合计、签名/盖章区，宋体 + 细实线边框，A4 横向打印。

数据来源：orders 表（筛选）+ track_pound 表（磅单）。
没有磅单的订单也会导出一行，重量类留空，便于现场核对。
"""

import datetime
import io
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

from gsc_core.common import DEFAULT_CONTRACT_NO, query_orders
from gsc_core.deduct import statement_deduct_values

# ---------------------------------------------------------------- 版式常量

THIN = Side(style="thin", color="000000")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
TITLE_FONT = Font(name="宋体", size=18, bold=True)
HEAD_FONT = Font(name="宋体", size=12, bold=True)
BODY_FONT = Font(name="宋体", size=12)
TOTAL_FONT = Font(name="宋体", size=10)
PARTY_FONT = Font(name="宋体", size=11, bold=True)
NOTE_FONT = Font(name="宋体", size=11)
SMALL_BOLD_FONT = Font(name="宋体", size=10, bold=True)
CENTER = Alignment(horizontal="center", vertical="center")
LEFT = Alignment(horizontal="left", vertical="center")

# 单元格格式：文本 / 2 位、3 位小数；结算单的金额列负值显示为红色（会计式）
FMT = {"text": "@", "dec2": "#,##0.00", "dec3": "#,##0.000"}
MONEY_FMT = '0.00_);[Red]\\(0.00\\)'

STATUS_MAP = {"1": "未取号", "2": "已取号", "3": "已入场", "4": "已完成"}


# ---------------------------------------------------------------- 对账单

# 甲方公司名由服务端从 GSC 会话接口动态注入（见 set_company_name），
# 仓库内不硬编码真实客户名称；未注入时用占位符，保证独立运行不出错。
COMPANY_NAME = "客户公司"
SHEET_NAME = "木片对账单"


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

# 模板列宽（px → 字符宽度：(px-5)/7）
WIDTHS = [7.30, 11.86, 34.10, 10.10, 10.60, 9.70, 8.40, 8.40, 12.10, 13.00, 13.00,
          11.10, 8.30, 8.30, 8.30, 8.30, 8.30, 9.10, 16.70, 7.70, 7.30]

# 合计行求和列：司磅重量 / 结算重量 / 销售含税总价
SUM_COLS = [(6, "dec3"), (9, "dec3"), (11, "dec2")]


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

# 结算单列宽（px → (px-5)/7）
SETTLE_WIDTHS = [5.00, 12.00, 12.00, 10.10, 11.30, 9.40, 8.30, 13.30, 12.10,
                 15.90, 13.00, 11.10, 9.90, 8.30, 8.30, 11.00, 8.30, 15.40,
                 15.40, 13.40, 7.60]

# 本期合计求和列：司磅重量 / 结算重量 / 含税总价 / 已支付进度款 / 还应支付
SETTLE_SUM_COLS = [(5, "dec3"), (8, "dec3"), (10, "dec2"), (19, "money"), (20, "money")]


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
        ws.column_dimensions[get_column_letter(i)].width = w
    return wb, ws


def _write_header(ws, columns, row):
    for i, (head, _, _) in enumerate(columns, 1):
        c = ws.cell(row, i, head)
        c.font = HEAD_FONT
        c.alignment = CENTER
        c.border = BORDER
        c.number_format = "@"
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


def _write_detail(ws, columns, start_row, rows, wrap_keys=()):
    """写入明细行，返回下一行的行号。"""
    r = start_row
    for idx, row in enumerate(rows, 1):
        for i, (_, key, typ) in enumerate(columns, 1):
            c = ws.cell(r, i, _cell_value(row, key, typ, idx))
            c.font = BODY_FONT
            c.alignment = Alignment(horizontal="center", vertical="center",
                                    wrap_text=key in wrap_keys)
            c.border = BORDER
            c.number_format = MONEY_FMT if typ == "money" else FMT.get(typ, "@")
        ws.row_dimensions[r].height = 20
        r += 1
    return r


def _write_sum(ws, row, ncol, label, label_col, sum_cols, first_row, last_row, font):
    """写入合计行：整行加边框，label_col 写文字，sum_cols 写 SUM 公式。"""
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
        c.number_format = MONEY_FMT if fmt == "money" else FMT[fmt]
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
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


# ---------------------------------------------------------------- 木片对账单

def build_workbook(rows):
    """把行数据渲染成对账单版式的工作簿，返回 BytesIO。"""
    wb, ws = _new_sheet(SHEET_NAME, WIDTHS)
    ncol = len(COLUMNS)
    last_col = get_column_letter(ncol)

    # 标题（合并到最后一列）
    ws.merge_cells(f"A1:{last_col}1")
    c = ws.cell(1, 1, f"{COMPANY_NAME}木片对账单")
    c.font = TITLE_FONT
    c.alignment = CENTER
    ws.row_dimensions[1].height = 61

    _write_header(ws, COLUMNS, 2)
    r = _write_detail(ws, COLUMNS, 3, rows)

    # 备用空行（有边框，模板里也有这一行）
    blank = r
    for i in range(1, ncol + 1):
        c = ws.cell(blank, i)
        c.font = BODY_FONT
        c.alignment = CENTER
        c.border = BORDER
    ws.row_dimensions[blank].height = 20

    # 无数据时（blank == 3）last_row 传 2，使 first_row(3) > last_row(2)，
    # _write_sum 据此识别为无明细，合计写 0 而非空范围的 SUM 公式。
    _write_sum(ws, blank + 1, ncol, "合计", 1, SUM_COLS,
               3, blank if rows else 2, TOTAL_FONT)

    # 空分隔行（无边框）后是送货 / 收货签名区（B 列、N 列）
    ws.row_dimensions[blank + 2].height = 17
    sign_start = blank + 3
    for idx, (left, right) in enumerate([("送货经手人签名：", "收货经手人签名："),
                                         ("送货单位盖章：", "收货单位盖章："),
                                         ("日期：", "日期：")]):
        for col, text in ((2, left), (14, right)):
            c = ws.cell(sign_start + idx, col, text)
            c.font = BODY_FONT
            c.alignment = LEFT
        ws.row_dimensions[sign_start + idx].height = 22

    _setup_print(ws, last_col, sign_start + 2, "1:2")
    return _save(wb)


def make_filename(group=None, status=None, enter_date_start=None,
                  enter_date_end=None, product_type=None, date_type=None):
    """木片对账单_已完成_松木精片_20261207_1305.xlsx

    日期范围带上前缀说明口径：录单日期沿用纯日期；磅单日期加「磅单」前缀，
    避免同名文件混在一起时分不清是哪个日期筛出来的。
    """
    parts = ["木片对账单"]
    if group:
        parts.append(group)
    if product_type:
        parts.append(product_type)
    if status:
        parts.append(STATUS_MAP.get(str(status), str(status)))
    if enter_date_start or enter_date_end:
        # 日期范围：单日只写一个日期，跨日写 起_止
        if enter_date_start and enter_date_end and enter_date_start != enter_date_end:
            rng = f"{enter_date_start}_{enter_date_end}"
        else:
            rng = enter_date_start or enter_date_end
        parts.append(f"磅单{rng}" if date_type == "pound" else rng)
    parts.append(datetime.datetime.now().strftime("%Y%m%d_%H%M"))
    # 文件名里的空格/斜杠换成下划线，避免下载失败
    safe = "_".join(p.replace(" ", "").replace("/", "_") for p in parts if p)
    return safe + ".xlsx"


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

def _settle_filename(period=None):
    """木片结算单_20261130_20261207_1505.xlsx"""
    base = "木片结算单"
    if period:
        base += "_" + period.replace("-", "").replace(".", "").replace("/", "")
    base += "_" + datetime.datetime.now().strftime("%Y%m%d_%H%M")
    return base + ".xlsx"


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
    s = str(start).strip() if start else ""
    e = str(end).strip() if end else ""
    s = s[:10].replace("-", ".").replace("/", ".")
    e = e[:10].replace("-", ".").replace("/", ".")
    if s and e and s != e:
        return f"{s} - {e}"
    return s or e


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

    # 第 2 行：甲乙双方名称
    for col, text in ((2, f"甲方（需方）名称：{COMPANY_NAME}"),
                      (11, f"乙方（供方）名称：{supplier_b}")):
        c = ws.cell(2, col, text)
        c.font = PARTY_FONT
        c.alignment = LEFT
    ws.row_dimensions[2].height = 31

    # 第 3 行：合同说明 + 结算日期
    c = ws.cell(3, 2, f"本结算对账单是编号为 {contract} 的《购销合同》项下的第 {issue} 期结算单")
    c.font = NOTE_FONT
    c.alignment = LEFT
    c = ws.cell(3, 11, "结算日期：")
    c.font = SMALL_BOLD_FONT
    c.alignment = wrap_left
    c = ws.cell(3, 12, today.strftime("%Y/%m/%d"))
    c.font = SMALL_BOLD_FONT
    c.alignment = wrap_left
    c.number_format = "yyyy/m/d"
    ws.row_dimensions[3].height = 31

    # 第 4 行表头，第 5 行起明细，明细下一行本期合计（无备用空行）
    _write_header(ws, SETTLE_COLUMNS, 4)
    r = _write_detail(ws, SETTLE_COLUMNS, 5, rows, wrap_keys=("product_name",))
    total = r
    _write_sum(ws, total, ncol, "本期合计", 2, SETTLE_SUM_COLS, 5, max(r - 1, 4),
               PARTY_FONT)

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
                      party_b=None, price_adjust=None, contract_no=None, period_no=None,
                      date_type=None):
    """导出结算单，返回 (文件字节流, 文件名, 行数)。"""
    rows = collect_rows(group, keyword, status, enter_date_start, enter_date_end,
                        product_type, date_type)
    return (build_settlement(rows, period, party_b=party_b, price_adjust=price_adjust,
                             contract_no=contract_no, period_no=period_no,
                             enter_date_start=enter_date_start,
                             enter_date_end=enter_date_end),
            _settle_filename(period), len(rows))
