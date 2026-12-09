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
from datetime import datetime, timedelta

from . import identity
from .common import (
    BASE, DB_PATH, IMAGE_DIR, IMAGE_EXTS, INSPECTION_QUERY_CONFIG, POUND_SQL_ID,
    append_skip_record, resolve_skip_records,
)
from .crypto_protocol import (
    build_fcontext,
    build_functionid,
    encrypt_request,
)
from .deduct import POUND_UDEC_FIELDS, UDEC_EXTRA_KEYS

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
    # 扣点值（结算口径，UDEC 系列）不再在此内联维护：
    # 唯一定义处为 gsc_login/deduct.py 的 DEDUCT_FIELDS（MAPPING_VERSION），
    # 读写两侧共用，避免口径漂移。POUND_UDEC_FIELDS 由其派生，顺序即 deduct1~9。
    **POUND_UDEC_FIELDS,
}


# ---------------------------------------------------------------------------
# 写边界（S2.4）：同一列只能有一个归属路径
#
# 三条写库路径（新增 / 状态跃迁 / 未结算兜底）共用 save_pound，
# 但允许改写的列不同。不设边界时，兜底重抓会用「过磅当刻的值」
# 覆盖掉后续跃迁写进去的结算值，反过来也一样。
#
# 口径：
#   new / manual / transition  全部列可写，但「源端没返回或返回空」一律保留旧值
#                              （实现见 _effective_row：空值不覆盖，等同 COALESCE 语义）
#   unsettled                  仅结算类列，毛皮净 / 车牌 / 照片一律不碰
#   backfill                   只读比对，一行都不写
#
# transition 之所以敢开全列：跃迁那一刻源端若已有结算数据，写进去是对的；
# 若还没有，空值会被挡掉，不会把已结算的值冲成空。
# ---------------------------------------------------------------------------

# 结算类列：未结算兜底重抓（unsettled）唯一允许改写的范围
POUND_SETTLE_COLUMNS = frozenset(
    {"settle_weight", "settle_price", "settle_amount", "total_deduct", "moisture"}
    | set(POUND_UDEC_FIELDS.values())
)

POUND_WRITE_SCOPE = {
    "new": None,                       # None = 不限列
    "manual": None,
    "transition": None,
    "unsettled": POUND_SETTLE_COLUMNS,
    "backfill": frozenset(),           # 空集 = 不写
}

# 这些来源拿到「0」时按「源端还没结算」处理，不覆盖已有的正值。
# 兜底重抓的整条链路就是为了「补还没写进库的结算数据」，而 GSC 在质检完成前
# 对 UDEC3 / TOTALDEDUCTIONPOINTS 等列给的是 0 而不是空。0 一旦照写，
# 会把跃迁时已经落库的真实扣点冲成 0，同时还让该单重新满足 is_unsettled，
# 于是每轮都被重抓、每轮都被冲一次，永远补不回来。
POUND_ZERO_AS_ABSENT_SCOPES = frozenset({"unsettled"})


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
    token = identity.get_creator_id()
    functionid = build_functionid(token, POUND_SQL_ID)
    headers["FContext"] = build_fcontext(token, data, functionid)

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


def _has_value(v):
    """有值判定：None、空串、纯空白都算「源端没给」，不允许覆盖旧值。"""
    return v is not None and str(v).strip() != ""


def save_pound(order_id, bill_code, row, photo_count=0, source="manual"):
    """磅单字段 + 照片计数写入 track_pound 表（幂等 UPSERT，按写边界收窄）。

    不再用 INSERT OR REPLACE：REPLACE 是「先删后插」，会把 photo_count
    重置为传入值、把新增列（settled_at / data_version / last_sync_source）
    清成默认值。改用 ON CONFLICT 原地更新，规则如下：

    - 逐列先在 Python 侧算出「有效值」：源端有值用新值，无值（None/空串）保留旧值，
      再把有效值整列写回。合并只有一处实现，避免 SQL 与 Python 两套口径不一致。
    - photo_count 取「旧值与新值的较大者」，某轮没照片不会把已有计数清零。
    - settled_at 在首次「已结算」时打点，之后保持不变（供账龄统计）。
    - extra_fields 做合并而非整体覆盖，源端本次没返回的 UDEC 原值不会丢。
    - data_version 只在真正发生写入时 +1，用于判断同一行被写过几次。

    source: 写入来源，同时决定写边界（见 POUND_WRITE_SCOPE）
            new / transition / unsettled / backfill / manual

    返回 1 表示已写入（含首插与真实变更），0 表示未写入（该来源不允许写，或内容无变化）。
    """
    if source not in POUND_WRITE_SCOPE:
        raise ValueError("未知写入来源：%r（可选 %s）"
                         % (source, "/".join(sorted(POUND_WRITE_SCOPE))))
    allow = POUND_WRITE_SCOPE[source]
    zero_as_absent = source in POUND_ZERO_AS_ABSENT_SCOPES

    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()
        have = {r[1] for r in cur.execute("PRAGMA table_info(track_pound)")}
        if not have:
            raise RuntimeError("track_pound 表不存在，请先执行 init_track_table()")
        if allow is not None and not allow:
            return 0                       # backfill：只读比对，不写库

        mapped = {"bill_code": bill_code}
        for field, col in POUND_FIELD_MAP.items():
            if field in row:
                mapped[col] = row[field]
        extra = {}
        for k, v in row.items():
            if k not in POUND_FIELD_MAP and v not in (None, ""):
                extra[k] = v
        # 扣点「值」UDEC 字段即便已映射进 deduct 列，也原样保留一份到 extra_fields：
        # 读取层（gsc_login.deduct）优先读这里的原始值，避免历史「率」映射口径污染。
        # 全集由 DEDUCT_FIELDS 的候选（含一段/二段、历史量口径）派生，新增扣点不会漏。
        for udec_key in UDEC_EXTRA_KEYS:
            if udec_key in row and row[udec_key] not in (None, ""):
                extra[udec_key] = row[udec_key]

        # 净重兜底：NETWEIGHT 未结算时为 0/缺省，用 毛重 - 皮重
        if not _to_num(mapped.get("net_weight")):
            gw, tw = _to_num(mapped.get("gross_weight")), _to_num(mapped.get("tare_weight"))
            if gw is not None and tw is not None:
                mapped["net_weight"] = round(gw - tw, 3)

        # 写边界过滤：只留下本来源允许改写的列（bill_code 恒保留）
        if allow is not None:
            mapped = {k: v for k, v in mapped.items() if k == "bill_code" or k in allow}

        old_row = cur.execute(
            "SELECT * FROM track_pound WHERE order_id=?", (order_id,)).fetchone()
        old = (dict(zip([d[0] for d in cur.description], old_row))
               if old_row else None)

        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cols = [c for c in (["order_id", "bill_code"] + list(POUND_FIELD_MAP.values())
                            + ["extra_fields", "photo_count", "fetched_at"])
                if c in have]
        if "last_sync_source" in have:
            cols.append("last_sync_source")
        if "settled_at" in have:
            cols.append("settled_at")
        if "data_version" in have:
            cols.append("data_version")     # 首插即 1，冲突分支 +1

        vals, dirty = [], False
        for c in cols:
            if c == "order_id":
                vals.append(order_id)
                continue
            if c == "data_version":
                vals.append(1)              # 新行：这是第 1 次写入
                continue
            if c == "fetched_at":
                vals.append(now)
                continue
            if c == "last_sync_source":
                vals.append(source)
                continue
            if c == "photo_count":
                v = max(int(photo_count or 0), int((old or {}).get("photo_count") or 0))
            elif c == "extra_fields":
                prev = {}
                if old and old.get("extra_fields"):
                    try:
                        prev = json.loads(old["extra_fields"]) or {}
                    except (TypeError, ValueError):
                        prev = {}
                v = json.dumps({**prev, **extra}, ensure_ascii=False)
            elif c == "settled_at":
                # 首次写入就已结算的单，必须在 INSERT 分支打点；
                # 只在 ON CONFLICT 里算的话，新记录永远拿不到 settled_at。
                settled_now = (_has_value(mapped.get("settle_weight"))
                               and (_to_num(mapped.get("total_deduct")) or 0) > 0)
                v = (old or {}).get("settled_at") or (now if settled_now else None)
            elif c in mapped:
                new_v = mapped.get(c)
                if (zero_as_absent and c in POUND_SETTLE_COLUMNS
                        and _to_num(new_v) == 0
                        and (_to_num((old or {}).get(c)) or 0) > 0):
                    # 兜底重抓拿到 0：源端还没结算，保留已落库的正值（见常量注释）
                    v = (old or {}).get(c)
                else:
                    v = new_v if _has_value(new_v) else (old or {}).get(c)
            else:
                # 本来源不允许写这一列：原样保留旧值，绝不会被清空
                v = (old or {}).get(c)
            vals.append(v)
            # 按字符串比较：源端有时给数字、有时给字符串，同样的值不应算作变更
            if old is not None and str(v) != str(old.get(c)):
                dirty = True

        if old is not None and not dirty:
            return 0                       # 内容无变化：不写库、不涨 data_version

        set_parts = ["%s = excluded.%s" % (c, c) for c in cols
                     if c not in ("order_id", "data_version")]
        if "data_version" in cols:
            set_parts.append("data_version = COALESCE(track_pound.data_version, 0) + 1")

        sql = ("INSERT INTO track_pound (%s) VALUES (%s) "
               "ON CONFLICT(order_id) DO UPDATE SET %s"
               % (",".join(cols), ",".join(["?"] * len(cols)), ", ".join(set_parts)))
        cur.execute(sql, vals)
        conn.commit()
        return 1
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


def unsettled_pound_orders(limit=None, max_age_days=30):
    """本地已有磅单但仍未结算的订单 [(order_id, bill_code), ...]。

    过磅当刻抓到的磅单可能是「待质检」空壳（结算重量/总扣点为空或 0），
    GSC 质检在数小时后才写入结算数据；这些单已有磅单记录，增量抓取的
    not has_pound() 条件会永远跳过它们。此函数筛出这类单供定时重抓。
    已结算判据：settle_weight(UDEC3) 有值 且 total_deduct(TOTALDEDUCTIONPOINTS) > 0。

    判定固化在生成列 is_unsettled（见 gsc_login/migrate_sync.py），查询走
    部分索引 idx_track_pound_unsettled，避免每轮全表扫描；旧库未迁移时
    自动回退到原 OR 条件，不会因缺列报错。
    limit: 最多返回几条（None 不限），按抓取时间升序，先处理账龄最长的。
    max_age_days: 超过这么多天仍未结算的单退出每轮重抓（转人工核对），
                  避免极少数卡住的单每轮都发一次请求。

    作废单不进队列：订单 PREORDERSTATUS=5（预约作废）或 6（过号作废），
    或带 CANCELTIME（作废时间）的，线上不会再写结算数据，重抓不到结果，
    直接排除（过滤下推到 SQL）。判据与 orders.voided 标记一致。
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
        # 作废单（状态 5 预约作废 / 6 过号作废，或带作废时间 CANCELTIME）
        # 线上不会再写结算数据，留在队列里只会每轮空抓一次直到账龄到期，直接排除。
        # json_valid 先判：历史行 raw_json 不是合法 JSON 时不让整条查询报错。
        raw_ok = "json_valid(o.raw_json)"
        status_expr = ("CASE WHEN " + raw_ok +
                       " THEN CAST(json_extract(o.raw_json,'$.PREORDERSTATUS') AS TEXT) END")
        where = ("(" + where + ") AND NOT EXISTS ("
                 "SELECT 1 FROM orders o WHERE o.id = track_pound.order_id AND ("
                 f"{status_expr} IN ('5','6')"
                 f" OR COALESCE(CASE WHEN {raw_ok} THEN json_extract(o.raw_json,'$.CANCELTIME') END, '') <> ''"
                 "))")
        args = []
        if max_age_days:
            cutoff = (datetime.now() - timedelta(days=max_age_days)).strftime(
                "%Y-%m-%d %H:%M:%S")
            where = "(" + where + ") AND COALESCE(fetched_at,'') >= ?"
            args.append(cutoff)
        sql = ("SELECT order_id, bill_code FROM track_pound "
               "WHERE " + where + " ORDER BY fetched_at")
        if limit:
            rows = conn.execute(sql + " LIMIT ?", args + [int(limit)]).fetchall()
        else:
            rows = conn.execute(sql, args).fetchall()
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


def resync_pound(session, order_id, bill_code, scope="new", with_images=True):
    """单笔订单的完整磅单重抓（字段 + 照片）并按 scope 落库。

    三条写库路径（新增 / 状态跃迁 / 未结算兜底）都调这里，区别只在 scope：
    抓取与照片下载完全一致，写库范围由 POUND_WRITE_SCOPE 决定。

    scope: new / transition / unsettled / backfill / manual（见 POUND_WRITE_SCOPE）

    返回 (row, photo_count, err, written)：
    - row 为 None 表示没拿到磅单，err 说明原因（无质检ID / 磅单查询失败）
    - written 为 1 表示本次真的写了库，0 表示该来源不允许写或内容无变化
    - 照片包含过磅照片、质检照片（用质检ID）+ 驾驶证照片（用订单ID）；
      驾驶证照片不依赖质检ID（未取号/已取号订单也有），故先抓。
    """
    license_count = 0
    if with_images:
        try:
            license_count = fetch_license_photos(session, order_id, bill_code)
        except Exception:
            license_count = 0

    iid = query_inspection_id(session, order_id)
    if not iid:
        # 无质检ID（未取号/已取号，尚未入场过磅），但驾驶证照片已抓
        return None, license_count, "无质检ID(驾驶证照片已抓)", 0
    row = query_pound(session, iid)
    if not row:
        return None, license_count, "磅单查询失败(可能尚未过磅)", 0
    n = 0
    if with_images:
        n = fetch_photos(session, iid, bill_code)
    written = save_pound(order_id, bill_code, row, photo_count=n, source=scope)
    return row, n, None, written


def fetch_order_track(session, order_id, bill_code, with_images=True, scope="new"):
    """单笔订单的完整磅单抓取（字段 + 照片），返回 (row, photo_count, err)。

    兼容旧调用方，等价于 resync_pound(..., scope=scope) 的前三项。
    """
    row, n, err, _written = resync_pound(session, order_id, bill_code,
                                         scope=scope, with_images=with_images)
    return row, n, err


def fetch_pound_for_orders(session, orders, with_images=True, log=None, scope="new",
                           task_key=None, owner=None, record_skips=True):
    """批量抓磅单（供定时任务调用），并把「跳过」拆成可区分的四类。

    orders: [(order_id, bill_code), ...]
    log: 可选回调 log(msg)
    scope: 写边界（new / transition / unsettled / manual），透传给 resync_pound
    task_key / owner: 写拦截记录时标注来源，便于事后追责到具体进程
    record_skips: 是否把跳过落库（手动抓取可关掉，避免噪音）

    返回 dict：
      ok          成功拿到磅单的笔数
      skip        非失败的跳过（no_inspection 正常未入场 + dedup 本轮重复）
      failed      抓取失败 / 抛异常的笔数
      photos      本轮下载成功的照片数
      written     真正写进库的行数（内容无变化时为 0，用于判断空闲轮）
      by_reason   {reason: 笔数}：locked / dedup / no_inspection / failed
    """
    init_track_table()
    out = {"ok": 0, "skip": 0, "failed": 0, "photos": 0, "written": 0, "by_reason": {}}
    seen = set()
    ok_ids = []   # 本轮真抓到磅单的订单，只有这些才配标为「已覆盖」

    def bump(reason):
        out["by_reason"][reason] = out["by_reason"].get(reason, 0) + 1
        if reason in ("no_inspection", "dedup"):
            out["skip"] += 1
        else:
            out["failed"] += 1

    def note(reason, order_id, bill_code, detail):
        if not record_skips:
            return
        try:
            append_skip_record(reason, source_task=task_key, source_owner=owner,
                               order_id=order_id, bill_code=bill_code, detail=detail)
        except Exception:
            pass          # 留痕失败不影响抓取

    for oid, bill_code in orders:
        if oid in seen:
            # 同一轮里同一个订单被两条路径同时选中，只抓一次，另一条记为去重
            bump("dedup")
            continue
        seen.add(oid)
        t0 = time.time()   # 每笔订单的耗时写进日志，照片多时一眼能看出是在跑还是卡住
        try:
            row, n, err, written = resync_pound(session, oid, bill_code,
                                                scope=scope, with_images=with_images)
            if err:
                # 无质检ID 是正常状态（还没入场过磅），不计失败；其余算真失败
                reason = "no_inspection" if err.startswith("无质检ID") else "failed"
                bump(reason)
                note(reason, oid, bill_code, err)
                if log:
                    log(f"  {bill_code} {err}")
            else:
                out["ok"] += 1
                ok_ids.append(oid)   # 只记真成功的；no_inspection 的不能混进来
                out["photos"] += n
                out["written"] += written
                if log:
                    # 没写库不等于没干活：抓到了、比对完确认与库内一致，如实说「已校验」
                    # 只有真改动了列才说「已更新」，否则每轮日志会骗人
                    took = time.time() - t0
                    if written:
                        log(f"  {bill_code} 磅单已更新（照片 {n} 张，用时 {took:.0f} 秒）")
                    else:
                        log(f"  {bill_code} 已校验无变化（照片 {n} 张，用时 {took:.0f} 秒）")
        except Exception as e:
            bump("failed")
            note("failed", oid, bill_code, str(e))
            if log:
                log(f"  {bill_code} 磅单抓取出错({e})")

    if ok_ids:
        # 只把本轮真抓到磅单的订单标为已覆盖。若用 seen（含 no_inspection/failed），
        # 会把仍未入场的订单也误标 covered，掩盖真实待补抓，横幅数字随之失真。
        try:
            resolve_skip_records(order_ids=ok_ids, covered_by=owner)
        except Exception:
            pass
    return out
