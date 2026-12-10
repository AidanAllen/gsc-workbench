"""预约单查询与供货跟踪数据组装。"""

import os

from gsc_core.common import GROUPS, IMAGE_DIR, IMAGE_EXTS, query_orders
from gsc_core.deduct import DEDUCT_LABELS, quality_deduct_values
from gsc_core.track import get_pound

# 供货跟踪（电子磅单）字段结构，来自 GSC 供货跟踪页（styleId 6db5f9d8）。
# 质检扣点的标签只以 gsc_core.deduct 为准，这里不重复维护一份。
TRACK_SECTIONS = [
    ("基础信息", [
        ("流水号", "sno"), ("供应商", "vendor_name"), ("车牌号", "car_num"),
        ("排队号", "queue_num"),
    ]),
    ("时间信息", [
        ("排队时间", "queue_time"), ("入厂过磅时间", "enter_time"),
        ("出厂过磅时间", "out_time"),
    ]),
    ("结算品类", [
        ("结算品类", "product_name"),
    ]),
    ("重量信息", [
        ("毛重", "gross_weight"), ("皮重", "tare_weight"),
        ("净重", "net_weight"), ("扣重", "deduct_weight"),
    ]),
    ("价格金额", [
        ("结算重量", "settle_weight"), ("结算价格", "settle_price"),
        ("结算金额", "settle_amount"), ("总扣点", "total_deduct"),
    ]),
    ("质检扣点", [("水分", "moisture")]
     + [(label, key) for key, label in DEDUCT_LABELS.items()]),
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


def query_orders_page(group=None, keyword=None, status=None, enter_date_start=None,
                      enter_date_end=None, product_type=None, page=1, pagesize=20,
                      date_type=None):
    """列表页一页数据，以及两个分组在该筛选下的数量角标。

    不带分组查一次即可同时得出两者；角标不受当前分组限制，所以切换 tab 时都能看到数量。
    date_type 指定日期范围按「录单」（create，默认）还是「磅单」（pound）取。
    """
    rows = query_orders(None, keyword, status, enter_date_start, enter_date_end,
                        product_type, date_type)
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


def build_track(order):
    """供货跟踪数据：有磅单则给统一口径的字段，否则只给提示信息。"""
    if pound := get_pound(order["id"]):
        # 质检扣点统一用结算「值」口径：track_pound.deduct1~9 历史上混存了
        # 「扣点率」(LARGEAREA/BARK/INEPTMATERIAL/BAMBOOCHIPS)，不能直接展示。
        base = dict(pound)
        base.update(quality_deduct_values(pound))
        return {
            "available": True,
            "sections": TRACK_SECTIONS,
            "base": base,
            "photos": list_photos(order["_raw"].get("BILLCODE", "")),
            "message": "",
        }
    # 已完成却没有磅单 → 尚未抓取；未完成 → 还没过磅，本就没有供货信息
    message = ("磅单数据尚未抓取" if order["_raw"].get("PREORDERSTATUS") == "4"
               else "结算未完成，暂无供货信息")
    return {"available": False, "message": message}
