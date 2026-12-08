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
import threading
import time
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
# 说明：GSC「净重」= 毛重 - 皮重，对应裸字段 NETWEIGHT。
# 【勿用 SOURCEID_NETWEIGHT 当净重】它是「结算净重」：结算后 = UDEC3 结算重量
# （例 MP202611270014：NETWEIGHT=34.08，SOURCEID_NETWEIGHT=18.049），
# 只有未结算时才恰好等于 毛重-皮重。NETWEIGHT 未结算时为 0，此时用 毛重-皮重 兜底。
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
    "NETWEIGHT": "net_weight",                 # 净重 = 毛重 - 皮重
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


# 下载失败的照片 GUID -> 失败时刻。GSC 个别文件迟迟不出数据（直连也要等到超时），
# 若每轮刷新都重试，一轮就白等几分钟；失败后 2 小时内跳过，进程重启后清空。
_FAILED_DOWNLOADS = {}
FAILED_DOWNLOAD_SKIP_SECONDS = 2 * 60 * 60
# 单张照片下载的总时长上限（秒）：超过即视为失败。
# requests 的 timeout 只管「连接 / 相邻两次收数据」的间隔，对方慢慢滴数据时总时长没有上限；
# 而 Windows 下从别的线程关 socket / shutdown 都打不开阻塞中的读取，所以把下载放进工作线程，
# 调用方最多等这么久，到点不再等、直接按失败处理（工作线程是 daemon，不阻塞进程退出）。
DOWNLOAD_TOTAL_TIMEOUT = 5 * 60
DOWNLOAD_CONNECT_TIMEOUT = 30
DOWNLOAD_READ_TIMEOUT = 60


def download_photo(session, guid, folder, file_name):
    """下载单张照片到 folder/file_name，成功返回 True。

    总时长超过 DOWNLOAD_TOTAL_TIMEOUT 秒仍未完成 -> 视为失败，返回 False。
    """
    box = {}

    def work():
        r = None
        try:
            r = session.get(BASE + PHOTO_DOWNLOAD_API, params={"GUID": guid},
                            timeout=(DOWNLOAD_CONNECT_TIMEOUT, DOWNLOAD_READ_TIMEOUT),
                            stream=True)
            box["status"] = r.status_code
            box["content"] = r.content
        except Exception as e:
            box["error"] = e
        finally:
            if r is not None:
                r.close()

    th = threading.Thread(target=work, name=f"photo-{guid}", daemon=True)
    th.start()
    th.join(DOWNLOAD_TOTAL_TIMEOUT)
    if th.is_alive() or "error" in box:
        _FAILED_DOWNLOADS[guid] = time.time()
        return False
    content = box.get("content") or b""
    if box.get("status") != 200 or len(content) < 100:
        _FAILED_DOWNLOADS[guid] = time.time()
        return False
    with open(os.path.join(folder, file_name), "wb") as fp:
        fp.write(content)
    _FAILED_DOWNLOADS.pop(guid, None)
    return True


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
        failed_at = _FAILED_DOWNLOADS.get(guid)
        if failed_at and time.time() - failed_at < FAILED_DOWNLOAD_SKIP_SECONDS:
            continue   # 刚失败过，先不重试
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


def _to_num(v):
    """转 float，None/空串/非数字返回 None。"""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def save_pound(order_id, bill_code, row, photo_count=0, source="manual"):
    """磅单字段 + 照片计数写入 track_pound 表（幂等 UPSERT）。

    不再用 INSERT OR REPLACE：REPLACE 是「先删后插」，会把 photo_count
    重置为传入值、把新增列（settled_at / data_version / last_sync_source）
    清成默认值。改用 ON CONFLICT 原地更新，规则如下：
    - 普通字段 COALESCE(excluded.x, 原值)：源端本次没返回就不覆盖历史值
    - photo_count 取两者较大值，避免某轮无照片把已有计数清零
    - data_version 自增，用于判断同一行被写过几次
    - settled_at 在首次「已结算」时打点，之后保持不变（供账龄统计）
    source: 写入来源（new / transition / unsettled / backfill / manual），供反查
    """
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()
        mapped = {"bill_code": bill_code}
        extra = {}
        for field, col in POUND_FIELD_MAP.items():
            if field in row:
                mapped[col] = row[field]
        for k, v in row.items():
            if k not in POUND_FIELD_MAP and v not in (None, ""):
                extra[k] = v
        # 净重兜底：NETWEIGHT 未结算时为 0/缺省，用 毛重 - 皮重
        if not _to_num(mapped.get("net_weight")):
            gw, tw = _to_num(mapped.get("gross_weight")), _to_num(mapped.get("tare_weight"))
            if gw is not None and tw is not None:
                mapped["net_weight"] = round(gw - tw, 3)
        # 扣点「值」UDEC 字段即便已映射进 deduct 列，也原样保留一份到 extra_fields：
        # 读取层（gsc_login.deduct）优先读这里的原始值，避免历史「率」映射口径污染。
        # 完整覆盖源码 label 中的所有扣点字段（含一段/二段、竹木类备用字段）。
        for udec_key in ("UDEC1", "UDEC2", "UDEC5", "UDEC6", "UDEC11", "UDEC12",
                         "UDEC13", "UDEC14", "UDEC15", "UDEC16", "UDEC17", "UDEC18",
                         "UDEC19", "UDEC20", "UDEC21", "UDEC22"):
            if udec_key in row and row[udec_key] not in (None, ""):
                extra[udec_key] = row[udec_key]

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        have = {r[1] for r in cur.execute("PRAGMA table_info(track_pound)")}

        cols = ["order_id", "bill_code"] + list(POUND_FIELD_MAP.values()) + \
               ["extra_fields", "photo_count", "fetched_at"]
        vals = [order_id, bill_code] + [mapped.get(c) for c in POUND_FIELD_MAP.values()]
        vals += [json.dumps(extra, ensure_ascii=False), photo_count, now]
        if "last_sync_source" in have:
            cols.append("last_sync_source")
            vals.append(source)
        if "settled_at" in have:
            # 首次写入就已结算的单，必须在 INSERT 分支打点；
            # 只在 ON CONFLICT 里算的话，新记录永远拿不到 settled_at。
            settled_now = (bool(str(mapped.get("settle_weight") or "").strip())
                           and (_to_num(mapped.get("total_deduct")) or 0) > 0)
            cols.append("settled_at")
            vals.append(now if settled_now else None)

        set_parts = []
        for c in cols:
            if c == "order_id":
                continue
            if c == "photo_count":
                set_parts.append(
                    "photo_count = MAX(COALESCE(excluded.photo_count, 0), "
                    "COALESCE(track_pound.photo_count, 0))")
            elif c in ("fetched_at", "last_sync_source"):
                set_parts.append("%s = excluded.%s" % (c, c))
            elif c == "settled_at":
                # 已结算且历史上没打点 → 记首次转结算时间；否则保持原值
                set_parts.append(
                    "settled_at = COALESCE(track_pound.settled_at, excluded.settled_at)")
            else:
                set_parts.append("%s = COALESCE(excluded.%s, track_pound.%s)" % (c, c, c))
        if "data_version" in have:
            set_parts.append("data_version = COALESCE(track_pound.data_version, 0) + 1")

        sql = ("INSERT INTO track_pound (%s) VALUES (%s) "
               "ON CONFLICT(order_id) DO UPDATE SET %s"
               % (",".join(cols), ",".join(["?"] * len(cols)), ", ".join(set_parts)))
        cur.execute(sql, vals)
        conn.commit()
    finally:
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


def unsettled_pound_orders(limit=None):
    """本地已有磅单但仍未结算的订单 [(order_id, bill_code), ...]。

    过磅当刻抓到的磅单可能是「待质检」空壳（结算重量/总扣点为空或 0），
    GSC 质检在数小时后才写入结算数据；这些单已有磅单记录，增量抓取的
    not has_pound() 条件会永远跳过它们。此函数筛出这类单供定时重抓。
    已结算判据：settle_weight(UDEC3) 有值 且 total_deduct(TOTALDEDUCTIONPOINTS) > 0。

    判定固化在生成列 is_unsettled（见 gsc_login/migrate_sync.py），查询走
    部分索引 idx_track_pound_unsettled，避免每轮全表扫描；旧库未迁移时
    自动回退到原 OR 条件，不会因缺列报错。
    limit: 最多返回几条（None 不限），按抓取时间升序，先处理账龄最长的。
    """
    conn = sqlite3.connect(DB_PATH)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(track_pound)")}
        if "is_unsettled" in cols:
            where = "is_unsettled = 1"
        else:
            where = ("settle_weight IS NULL OR TRIM(settle_weight)='' "
                     "OR total_deduct IS NULL OR TRIM(total_deduct)='' "
                     "OR CAST(total_deduct AS REAL) <= 0")
        sql = ("SELECT order_id, bill_code FROM track_pound "
               "WHERE " + where + " ORDER BY fetched_at")
        if limit:
            rows = conn.execute(sql + " LIMIT ?", (int(limit),)).fetchall()
        else:
            rows = conn.execute(sql).fetchall()
        return [(r[0], r[1] or r[0]) for r in rows]
    finally:
        conn.close()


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
        t0 = time.time()   # 每笔订单的耗时写进日志，照片多时一眼能看出是在跑还是卡住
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
                    log(f"  {bill_code} 磅单已更新（照片 {n} 张，用时 {time.time() - t0:.0f} 秒）")
        except Exception as e:
            skip += 1
            if log:
                log(f"  {bill_code} 磅单抓取出错({e})")
    return ok, skip, img_total
