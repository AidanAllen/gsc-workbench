"""磅单（供货跟踪）数据 + 照片抓取的核心逻辑。

供 crawler/fetch_track.py（手动抓取）与 web/scheduler_service.py（定时增量）共用。

流程（单笔订单）：
1. query_inspection_id：用订单 ID 查质检 ID（明文接口）
2. query_pound：用质检 ID 查磅单字段（加密 getListPage）
3. query_photos + fetch_photos：查照片列表 + 下载到 images/{订单号}/
4. save_pound：写入 track_pound 表
"""

import json
import os
import sqlite3
from datetime import datetime

from .common import (
    BASE, DB_PATH, IMAGE_DIR, IMAGE_EXTS, INSPECTION_QUERY_CONFIG, POUND_SQL_ID, USER_TOKEN,
)
from .crypto_protocol import (
    build_fcontext,
    build_functionid,
    encrypt_request,
)

LIST_API = "/api/fastdweb/runtime/v1.0/MgrList/getListPage"

# 照片列表接口（EIS）
PHOTO_LIST_API = "/api/BP/EIS/v1.0/task/getFiles"
PHOTO_DOWNLOAD_API = "/api/BP/EIS/v1.0/imagedownload/getimagefile"

# 接口字段 -> track_pound 列名（磅单核心字段）
#
# 说明：GSC「司磅重量」= 净重 = 毛重 - 皮重（SOURCEID_GROSSWEIGHT - SOURCEID_TAREWEIGHT），
# 对应裸字段 NETWEIGHT，不是 SOURCEID_GROSSWEIGHT（毛重）。
#
# 【扣点字段口径 · 务必区分「率」和「值」】
# 依据登录 GSC 抓取的表单设计元数据（MobileForm/getAll, styleId=6db5f9d8）官方 label：
#   - 「扣点率」（仅质检参考，不进结算）：LARGEAREA(过大片) / BARK(树皮) /
#     INEPTMATERIAL(腐材) / BAMBOOCHIPS(杂木片) / BAMBOOJOINT(竹节) / SHAVINGS(竹屑)
#   - 「扣点值」（结算口径，真正扣重）：UDEC11(过大片) / UDEC12(木屑碎末) /
#     UDEC14(树皮树枝) / UDEC16(木节) / UDEC17(腐材) / UDEC18(杂物) /
#     UDEC19(杂物个数) / UDEC20(非合约木片) / UDEC21(超大片)
#   - 「量」字段（非扣点）：UDEC1(杂物个数) / UDEC2(非针叶木木片量)
# 注意 UDEC1/UDEC2 是「量」不是扣点；早期版本误把它们当过大片/非合约扣点，
# 因历史基准中这几列恒为 0 才未暴露。读取统一走 gsc_login.deduct（多候选兼容新旧口径）。
POUND_FIELD_MAP = {
    "SERIALNUMBER": "sno",                    # 流水号
    "SOURCEID_CUSTOMERID_NAME$LANGUAGE$": "vendor_name",  # 供应商
    "SOURCEID_VEHICLENO": "car_num",          # 车牌号
    "PREORDERID_QUEUENUM": "queue_num",       # 排队号
    "PREORDERID_QUEUETIME": "queue_time",     # 排队时间
    "SOURCEID_FIRWEIGHTIME": "enter_time",    # 入厂过磅时间
    "SOURCEID_SECWEIGHTIME": "out_time",      # 出厂过磅时间
    "PAPERTYPE_NAME": "product_name",         # 结算品类
    "SOURCEID_GROSSWEIGHT": "gross_weight",   # 毛重
    "SOURCEID_TAREWEIGHT": "tare_weight",     # 皮重
    "SOURCEID_NETWEIGHT": "net_weight",       # 结算净重(=UDEC3 结算重量)
    "SOURCEID_SUNDRIESDEDUCTS": "deduct_weight",  # 扣重
    "UDEC3": "settle_weight",                 # 结算重量
    "SETTLEMENTPRICE": "settle_price",        # 结算价格
    "UDEC4": "settle_amount",                 # 结算金额
    "TOTALDEDUCTIONPOINTS": "total_deduct",   # 总扣点
    "MOISTURE": "moisture",                   # 水分
    # 扣点值（结算口径，UDEC 系列）—— 依据 GSC 表单设计元数据的官方 label
    # （MobileForm/getAll, styleId=6db5f9d8；详见 gsc_login/deduct.py 顶部说明）
    "UDEC12": "deduct1",                      # 木屑/碎末扣点
    "UDEC11": "deduct2",                      # 过大片扣点（UDEC22 为杂木/竹类备用）
    "UDEC17": "deduct3",                      # 腐材扣点
    "UDEC16": "deduct4",                      # 木节扣点
    "UDEC14": "deduct5",                      # 树皮/树枝扣点
    "UDEC19": "deduct6",                      # 杂物个数扣点
    "UDEC18": "deduct7",                      # 杂物扣点
    "UDEC20": "deduct8",                      # 非合约木片扣点（UDEC2 为历史量口径）
    "UDEC21": "deduct9",                      # 超大片扣点
}


def init_track_table():
    """建 track_pound 表（幂等）。"""
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS track_pound (
            order_id TEXT PRIMARY KEY, bill_code TEXT,
            sno TEXT, vendor_name TEXT, car_num TEXT, queue_num TEXT,
            queue_time TEXT, enter_time TEXT, out_time TEXT,
            product_name TEXT, gross_weight TEXT, tare_weight TEXT,
            net_weight TEXT, deduct_weight TEXT, settle_weight TEXT,
            settle_price TEXT, settle_amount TEXT, total_deduct TEXT,
            moisture TEXT, deduct1 TEXT, deduct2 TEXT, deduct3 TEXT,
            deduct4 TEXT, deduct5 TEXT, deduct6 TEXT, deduct7 TEXT,
            deduct8 TEXT, deduct9 TEXT, extra_fields TEXT,
            photo_count INTEGER DEFAULT 0, fetched_at TEXT
        )
    """)
    conn.commit()
    conn.close()


def query_inspection_id(session, order_id):
    """用订单 ID 查质检 ID。"""
    params = {"configid": INSPECTION_QUERY_CONFIG, "params": [order_id]}
    r = session.post(BASE + "/api/zzy/ossi/v1.0/registerdata/runtime/query",
                     json=params, timeout=30)
    if r.status_code != 200:
        return None
    try:
        rows = (r.json().get("data") or {}).get("data0") or []
        if rows:
            return rows[0].get("INSPECTIONID")
    except Exception:
        pass
    return None


def query_pound(session, inspection_id):
    """用质检 ID 查磅单字段，返回字段 dict 或 None。"""
    plain = {
        "sqlId": POUND_SQL_ID,
        "fields": [
            {"Left": "", "Field": "YKT_BAMBOO_INSPECTION.ID", "Operate": "5",
             "IsExpress": False, "Value": inspection_id, "Right": "", "Logic": ""},
        ],
        "orders": [], "count": True, "bizOpId": "", "bizId": "",
        "page": 1, "pagesize": 100,
    }
    data, headers = encrypt_request(plain)
    functionid = build_functionid(USER_TOKEN, POUND_SQL_ID)
    headers["FContext"] = build_fcontext(USER_TOKEN, data, functionid)

    r = session.post(BASE + LIST_API, data=data, headers=headers, timeout=30)
    if r.status_code != 200:
        return None
    j = r.json()
    if j.get("Code") != "ok":
        return None
    rows = (j.get("Data") or {}).get("Rows") or []
    return rows[0] if rows else None


def query_photos(session, bill_id):
    """查某个单据 ID 下的照片列表（质检/过磅照片传质检 ID，驾驶证照片传订单 ID）。

    接口：POST /api/BP/EIS/v1.0/task/getFiles  body={"billID": 单据ID, "tag": ""}
    返回 [{"ID": 下载GUID, "FileName": 文件名, "CreateTime": 上传时间, ...}]
    """
    r = session.post(BASE + PHOTO_LIST_API,
                     json={"billID": bill_id, "tag": ""}, timeout=30)
    if r.status_code != 200:
        return []
    try:
        j = r.json()
        if j.get("code") != "ok":
            return []
        return j.get("data") or []
    except Exception:
        return []


def download_photo(session, guid, folder, file_name):
    """下载单张照片到 folder/file_name，成功返回 True。"""
    try:
        r = session.get(BASE + PHOTO_DOWNLOAD_API, params={"GUID": guid}, timeout=30)
        if r.status_code != 200 or len(r.content) < 100:
            return False
        with open(os.path.join(folder, file_name), "wb") as fp:
            fp.write(r.content)
        return True
    except Exception:
        return False


def _save_photo_list(session, photos, folder):
    """把照片列表下载到 folder，已存在且非空的文件跳过，返回成功数量。"""
    if not photos:
        return 0
    os.makedirs(folder, exist_ok=True)
    saved = 0
    for p in photos:
        guid = p.get("ID")
        if not guid:
            continue
        fname = os.path.basename(p.get("FileName") or str(guid))  # 防路径穿越
        if not fname.lower().endswith(IMAGE_EXTS):
            fname += ".jpg"
        dest = os.path.join(folder, fname)
        if os.path.isfile(dest) and os.path.getsize(dest) > 0:
            saved += 1
            continue
        if download_photo(session, guid, folder, fname):
            saved += 1
    return saved


def fetch_photos(session, inspection_id, bill_code):
    """下载该质检 ID 的全部照片（质检 + 过磅）到 images/{订单号}/，返回成功数量。"""
    return _save_photo_list(session, query_photos(session, inspection_id),
                            os.path.join(IMAGE_DIR, bill_code))


def fetch_license_photos(session, order_id, bill_code):
    """下载该订单的驾驶证照片（用订单 ID 查询）到 images/{订单号}/license/，返回成功数量。"""
    return _save_photo_list(session, query_photos(session, order_id),
                            os.path.join(IMAGE_DIR, bill_code, "license"))


def save_pound(order_id, bill_code, row, photo_count=0):
    """磅单字段 + 照片计数写入 track_pound 表。"""
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    mapped = {"bill_code": bill_code}
    extra = {}
    for field, col in POUND_FIELD_MAP.items():
        if field in row:
            mapped[col] = row[field]
    for k, v in row.items():
        if k not in POUND_FIELD_MAP and v not in (None, ""):
            extra[k] = v
    # 扣点「值」UDEC 字段即便已映射进 deduct 列，也原样保留一份到 extra_fields：
    # 读取层（gsc_login.deduct）优先读这里的原始值，避免历史「率」映射口径污染。
    # 完整覆盖源码 label 中的所有扣点字段（含一段/二段、竹木类备用字段）。
    for udec_key in ("UDEC1", "UDEC2", "UDEC5", "UDEC6", "UDEC11", "UDEC12",
                     "UDEC13", "UDEC14", "UDEC15", "UDEC16", "UDEC17", "UDEC18",
                     "UDEC19", "UDEC20", "UDEC21", "UDEC22"):
        if udec_key in row and row[udec_key] not in (None, ""):
            extra[udec_key] = row[udec_key]

    cols = ["order_id", "bill_code"] + list(POUND_FIELD_MAP.values()) + \
           ["extra_fields", "photo_count", "fetched_at"]
    vals = [order_id, bill_code] + [mapped.get(c) for c in POUND_FIELD_MAP.values()]
    vals += [json.dumps(extra, ensure_ascii=False), photo_count,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S")]
    sql = f"INSERT OR REPLACE INTO track_pound ({','.join(cols)}) VALUES ({','.join(['?']*len(cols))})"
    cur.execute(sql, vals)
    conn.commit()
    conn.close()


def get_pound(order_id):
    """按订单 ID 取磅单记录 dict，不存在（或尚未建表）返回 None。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT * FROM track_pound WHERE order_id=?", (order_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def has_pound(order_id):
    """判断某订单是否已有磅单记录。"""
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM track_pound WHERE order_id=?", (order_id,))
    r = cur.fetchone()
    conn.close()
    return r is not None


def update_photo_count(order_id, count):
    """仅更新某订单的照片计数。"""
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE track_pound SET photo_count=? WHERE order_id=?", (count, order_id))
    conn.commit()
    conn.close()


def fetch_order_track(session, order_id, bill_code, with_images=True):
    """单笔订单的完整磅单抓取（字段 + 照片），返回 (row, photo_count)。

    row 为 None 表示磅单查询失败（可能尚未过磅）。
    照片包含：过磅照片/质检照片（用质检ID）+ 驾驶证照片（用订单ID）。
    驾驶证照片不依赖质检ID（未取号/已取号订单也有），故先抓。
    """
    # 驾驶证照片（用订单ID查，与是否入场过磅无关；未取号/已取号订单也有）
    license_count = 0
    if with_images:
        try:
            license_count = fetch_license_photos(session, order_id, bill_code)
        except Exception:
            license_count = 0

    iid = query_inspection_id(session, order_id)
    if not iid:
        # 无质检ID（未取号/已取号，尚未入场过磅），但驾驶证照片已抓
        return None, license_count, "无质检ID(驾驶证照片已抓)"
    row = query_pound(session, iid)
    if not row:
        return None, license_count, "磅单查询失败(可能尚未过磅)"
    n = 0
    if with_images:
        n = fetch_photos(session, iid, bill_code)
    save_pound(order_id, bill_code, row, photo_count=n)
    return row, n, None


def fetch_pound_for_orders(session, orders, with_images=True, log=None):
    """批量抓磅单（供定时任务调用）。

    orders: [(order_id, bill_code), ...]
    log: 可选回调 log(msg)
    返回 (成功数, 跳过数, 照片总数)。
    """
    init_track_table()
    ok = skip = img_total = 0
    for oid, bill_code in orders:
        try:
            row, n, err = fetch_order_track(session, oid, bill_code,
                                            with_images=with_images)
            if err:
                skip += 1
                if log:
                    log(f"  {bill_code} {err}")
            else:
                ok += 1
                img_total += n
                if log:
                    log(f"  {bill_code} 磅单已更新（照片 {n} 张）")
        except Exception as e:
            skip += 1
            if log:
                log(f"  {bill_code} 磅单抓取出错({e})")
    return ok, skip, img_total
