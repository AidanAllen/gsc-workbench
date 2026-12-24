"""预约单查询与供货跟踪数据组装。"""

import os

from gsc_core import reconcile
from gsc_core.common import GROUPS, IMAGE_DIR, IMAGE_EXTS, query_orders
from gsc_core.deduct import (
    DEDUCT_LABELS, BAMBOO_DEDUCT_FIELDS, WOOD_EXTRA_DEDUCT,
    BAMBOO_PAPERTYPE_ID, POUND_CONFIRMED_STATUS,
    quality_deduct_values, bamboo_deduct_values, _extra_of,
)
from gsc_core.track import get_pound

# 供货跟踪（电子磅单）字段结构，来自 GSC 供货跟踪页（styleId 6db5f9d8）
# 的 ControlConfig.label（权威字段中文名）与 LayoutConfig.childs（展示顺序），
# 以及 ControlConfig.express.hide（每个字段的显隐条件）。
#
# 字段项有两种写法：
#   (label, key)                 —— 无条件，恒显示
#   (label, key, hide_expr)      —— 带官方 hide 条件，见 _field_visible()
# hide_expr 用 (状态字段, 目标值, 隐藏比较) 表达，与官方 hide 表达式一一对应：
#   官方 hide 条件                  → hide_expr
#   QUALITYINSPECTIONSTATUS != '9' → ("QUALITYINSPECTIONSTATUS", "9", "!=")
#   CALCULATESTATUS == '9'         → ("CALCULATESTATUS", "9", "==")
#   STATUS != "9"                  → ("STATUS", "9", "!=")
#
# 「质检扣点」区块按「产品类型」互斥且仅 STATUS=="9" 显示，不进这个静态结构，
# 由 build_track 动态拼装（见 _deduct_section）。
TRACK_SECTIONS = [
    ("基础信息", [
        ("流水号", "sno"), ("供应商", "vendor_name"), ("车牌号", "car_num"),
        ("排队号", "queue_num"),
    ]),
    ("时间信息", [
        ("排队时间", "queue_time"), ("入厂过磅时间", "enter_time"),
        ("出厂过磅时间", "out_time"),
    ]),
    ("品类", [
        ("结算品类", "product_name"),
    ]),
    ("重量信息", [
        ("毛重", "gross_weight"), ("皮重", "tare_weight"),
        # 官方两个「净重」互斥：质检完成前显示司磅净重(NETWEIGHT)，质检完成后
        # 显示结算净重(SOURCEID_NETWEIGHT)。
        ("净重", "net_weight", ("CALCULATESTATUS", "9", "==")),
        ("净重", "settle_net_weight", ("QUALITYINSPECTIONSTATUS", "9", "!=")),
        ("扣重", "deduct_weight"),
    ]),
    ("价格金额", [
        ("结算重量", "settle_weight", ("STATUS", "9", "!=")),
        ("结算价格", "settle_price"),
        ("结算金额", "settle_amount", ("STATUS", "9", "!=")),
        ("总扣点", "total_deduct", ("STATUS", "9", "!=")),
        ("合格比例%", "qualified_proportion"),
        ("水分", "moisture", ("STATUS", "9", "!=")),
    ]),
]

# 列表页每行展示的磅单字段
LIST_POUND_COLS = (
    "order_id", "enter_time", "out_time", "gross_weight", "tare_weight",
    "net_weight", "moisture", "settle_weight", "settle_price", "settle_amount",
    "total_deduct",
)


def list_photos(bill_code, *sub_dirs):
    """列出 images/<订单号>/<子目录>/ 下的图片，返回可直接访问的 URL 列表。"""
    folder = os.path.join(IMAGE_DIR, bill_code, *sub_dirs)
    if not os.path.isdir(folder):
        return []
    prefix = "/".join(("/photos", bill_code) + sub_dirs)
    return [f"{prefix}/{f}" for f in sorted(os.listdir(folder))
            if f.lower().endswith(IMAGE_EXTS)]


def _pound_day(row):
    """订单的磅单日期（track_pound.enter_time 前 10 位），无磅单/无时间为空串。"""
    pound = row.get("_pound") or {}
    return (pound.get("enter_time") or "")[:10]


def query_orders_page(group=None, keyword=None, status=None, enter_date_start=None,
                      enter_date_end=None, product_type=None, page=1, pagesize=20,
                      date_type=None, reconciled=None):
    """列表页一页数据，以及两个分组在该筛选下的数量角标。

    不带分组查一次即可同时得出两者；角标不受当前分组限制，所以切换 tab 时都能看到数量。
    date_type 指定日期范围按「录单」（create，默认）还是「磅单」（pound）取。
    reconciled 仅作用于「已完成」分组：yes = 磅单日期已被标记为已对账，
    no = 磅单日期未标记（含无磅单）；其他分组不受该筛选影响。
    """
    rows = query_orders(None, keyword, status, enter_date_start, enter_date_end,
                        product_type, date_type)
    if reconciled in ("yes", "no"):
        marked = reconcile.marked_days()

        def _hit(row):
            return _pound_day(row) in marked

        want = reconciled == "yes"
        rows = [r for r in rows
                if r["group_name"] != "已完成" or _hit(r) == want]
    stats = dict.fromkeys(GROUPS, 0)
    for r in rows:
        if r["group_name"] in stats:
            stats[r["group_name"]] += 1
    if group:
        rows = [r for r in rows if r["group_name"] == group]
    offset = max(0, (page - 1) * max(1, pagesize))
    page_rows = rows[offset:offset + pagesize]
    # 列表只展示这些磅单列；整行（含 extra_fields 原始 JSON）留给详情和导出
    for r in page_rows:
        if r.get("_pound") is not None:
            r["_pound"] = {k: r["_pound"].get(k) for k in LIST_POUND_COLS}
    return {
        "total": len(rows),
        "has_more": offset + pagesize < len(rows),
        "rows": page_rows,
        "stats": stats,
    }


def _field_visible(hide_expr, extra):
    """按官方 hide 表达式判断字段是否显示（hide 为真则隐藏，取反得显示）。"""
    field, target, op = hide_expr
    val = str(extra.get(field)) if extra.get(field) is not None else None
    if op == "!=":
        hidden = val != target
    else:  # "=="
        hidden = val == target
    return not hidden


def _deduct_section(pound, extra):
    """按官方 hide 条件动态生成「质检扣点」区块（互斥展示，STATUS=="9" 才显示）。

    官方两组扣点的显隐规则（ControlConfig.express.hide 取反）：
      - 木片类扣点（9 基础 + UDEC34）：显示 ⇔ PAPERTYPE != 竹类 且 STATUS == "9"
      - 竹类扣点（UDEC27/26/22/25/23/21）：显示 ⇔ PAPERTYPE == 竹类 且 STATUS == "9"
    即：同一单只显示其中一组；STATUS != "9"（未确认）时两组都不显示。
    """
    if str(extra.get("STATUS")) != POUND_CONFIRMED_STATUS:
        return None
    if extra.get("PAPERTYPE") == BAMBOO_PAPERTYPE_ID:
        fields = [(label, udec) for udec, label in BAMBOO_DEDUCT_FIELDS]
    else:
        fields = [(label, key) for key, label in DEDUCT_LABELS.items()]
        fields.append((WOOD_EXTRA_DEDUCT[1], WOOD_EXTRA_DEDUCT[0]))
    return ("质检扣点", fields)


def _apply_hide(sections, extra):
    """对每个带 hide_expr 的字段按官方条件过滤，返回过滤后的 sections。"""
    result = []
    for title, fields in sections:
        kept = []
        for item in fields:
            if len(item) == 3:  # (label, key, hide_expr)
                label, key, hide_expr = item
                if _field_visible(hide_expr, extra):
                    kept.append((label, key))
            else:
                kept.append(item)
        if kept:
            result.append((title, kept))
    return result


def build_track(order):
    """供货跟踪数据：有磅单则给统一口径的字段，否则只给提示信息。"""
    if pound := get_pound(order["id"]):
        # 质检扣点统一用结算「值」口径：track_pound.deduct1~9 历史上混存了
        # 「扣点率」(LARGEAREA/BARK/INEPTMATERIAL/BAMBOOCHIPS)，不能直接展示。
        base = dict(pound)
        base.update(quality_deduct_values(pound))
        # 扩展扣点（竹类 6 个 + UDEC34 发霉发黑片）从 extra_fields 取原始值
        base.update(bamboo_deduct_values(pound))
        # 合格比例 / 净重（结算）：不在 POUND_FIELD_MAP，走 extra_fields 原样保留
        extra = _extra_of(pound)
        base["qualified_proportion"] = extra.get("QUALIFIEDPROPORTION")
        base["settle_net_weight"] = extra.get("SOURCEID_NETWEIGHT")
        # 按官方 hide 条件逐字段过滤；再按产品类型/确认状态拼装「质检扣点」区块
        sections = _apply_hide(TRACK_SECTIONS, extra)
        if deduct_section := _deduct_section(pound, extra):
            sections.append(deduct_section)
        return {
            "available": True,
            "sections": sections,
            "base": base,
            "photos": list_photos(order["_raw"].get("BILLCODE", "")),
            "message": "",
        }
    # 已完成却没有磅单 → 尚未抓取；未完成 → 还没过磅，本就没有供货信息
    message = ("磅单数据尚未抓取" if order["_raw"].get("PREORDERSTATUS") == "4"
               else "结算未完成，暂无供货信息")
    return {"available": False, "message": message}
