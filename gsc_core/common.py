"""公共工具：平台常量、凭据加载、数据库访问、线上预约单列表查询。

供 crawler/ 与 web/ 下的模块复用，避免重复代码。
"""

import json
import os
import sqlite3
import time
from datetime import datetime, timedelta

from . import config, identity
from .crypto_protocol import (
    build_fcontext,
    build_functionid,
    build_plain_body,
    build_plain_body_fields,
    encrypt_request,
)

# ---- 平台常量 ----
BASE = config.BASE_URL
LIST_API = "/api/fastdweb/runtime/v1.0/MgrList/getListPage"

# 预约单列表 styleId
ORDER_SQL_ID = "af530589-3180-be81-5d3d-d0b9a0f93252"
# 磅单（供货跟踪）styleId / 表名 YKT_BAMBOO_INSPECTION
POUND_SQL_ID = "6db5f9d8-7693-4efa-a79b-b2cf2da08e8b"

# 当前用户（创建者）ID，同时作为 userToken。
# 登录后由 http_sso 从 GSC userinfos/data 自动注入；不在 .env 配置。
# 统一走 identity 动态读取，避免导入时固化旧值。

# 质检 ID 查询配置
INSPECTION_QUERY_CONFIG = "zmpykt_getInspectionIdByOrder"

# 状态分组（OSSIYKTPREORDER.PREORDERSTATUS）
GROUPS = {
    "进行中": ["1", "2", "3", "7"],
    "已完成": ["4", "5", "6"],
}
IN_PROGRESS_STATUS = GROUPS["进行中"]

# 数据库与照片目录
DB_PATH = config.DB_PATH
IMAGE_DIR = config.IMAGE_DIR
IMAGE_EXTS = (".jpg", ".jpeg", ".png")


# ---- 凭据 ----
def load_credentials():
    """读取 .env 里的浪潮账号密码（INSPUR_USERNAME / INSPUR_PASSWORD）。"""
    u = os.getenv("INSPUR_USERNAME", "")
    p = os.getenv("INSPUR_PASSWORD", "")
    env_path = os.path.join(config.BASE_DIR, ".env")
    if os.path.exists(env_path):
        for line in open(env_path, encoding="utf-8"):
            line = line.strip()
            if line.startswith("INSPUR_USERNAME=") and not u:
                u = line.split("=", 1)[1].strip()
            elif line.startswith("INSPUR_PASSWORD=") and not p:
                p = line.split("=", 1)[1].strip()
    return u, p


# ---- 线上预约单列表（加密 getListPage） ----
def fetch_orders_page(session, status_values, page, pagesize=100):
    """拉取一页线上预约单列表，返回接口的 Data dict（含 Total / Rows）。"""
    token = identity.get_creator_id()
    body = build_plain_body(ORDER_SQL_ID, status_values, token, page, pagesize)
    data, headers = encrypt_request(body)
    functionid = build_functionid(token, ORDER_SQL_ID)
    headers["FContext"] = build_fcontext(token, data, functionid)
    r = session.post(BASE + LIST_API, data=data, headers=headers,
                     timeout=config.REQUEST_TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    try:
        j = r.json()
    except ValueError as e:
        # 会话失效/网关抖动时，接口可能返回空响应或 HTML（非 JSON）
        raise RuntimeError(
            f"getListPage 返回非 JSON（HTTP {r.status_code}，"
            f"响应前 200 字节：{r.text[:200]!r}）") from e
    if j.get("Code") != "ok":
        raise RuntimeError(f"API {j.get('Code')}")
    return j["Data"]


def iter_order_pages(session, status_values, pagesize=100):
    """逐页拉取线上预约单，每次产出一页的 rows。

    懒加载：只有取下一页时才发请求，调用方可随时停止翻页。
    遇到空页或累计条数达到 Total 时结束。
    """
    page, got, total = 1, 0, None
    while True:
        data = fetch_orders_page(session, status_values, page, pagesize)
        total = data.get("Total", 0) if total is None else total
        rows = data.get("Rows") or []
        if not rows:
            return
        yield rows
        got += len(rows)
        if total and got >= total:
            return
        page += 1
        time.sleep(0.3)


def fetch_all_orders(session, status_values, pagesize=100):
    """拉取某状态分组的全部线上预约单，返回 rows 列表。"""
    return [row for page in iter_order_pages(session, status_values, pagesize)
            for row in page]


def fetch_orders_by_billcodes(session, bill_codes):
    """按单号批量查这些单线上是否仍存在（任意状态），返回 {bill_code: row}。

    用于「移出进行中」订单的终态判定：线上还能查到 → 已完成/作废；查不到 →
    已被删除。只按 BILLCODE 命中，不做状态筛选，page/pagesize 与入参一致。
    """
    bill_codes = [b for b in (bill_codes or []) if b]
    if not bill_codes:
        return {}
    fields = [
        {"Left": "", "Field": "OSSIYKTPREORDER.BILLCODE",
         "Operate": "6", "IsExpress": False, "Value": bill_codes,
         "Right": "", "Logic": "1"},
        {"Left": "", "Field": " OSSIYKTPREORDER.CREATORID",
         "Operate": "5", "IsExpress": False, "Value": identity.get_creator_id(),
         "Right": " ", "Logic": ""},
    ]
    body = build_plain_body_fields(ORDER_SQL_ID, fields, 1, len(bill_codes))
    data, headers = encrypt_request(body)
    token = identity.get_creator_id()
    functionid = build_functionid(token, ORDER_SQL_ID)
    headers["FContext"] = build_fcontext(token, data, functionid)
    r = session.post(BASE + LIST_API, data=data, headers=headers,
                     timeout=config.REQUEST_TIMEOUT)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    try:
        j = r.json()
    except ValueError as e:
        raise RuntimeError(f"getListPage 返回非 JSON：{r.text[:200]!r}") from e
    if j.get("Code") != "ok":
        raise RuntimeError(f"API {j.get('Code')}")
    rows = j.get("Data", {}).get("Rows") or []
    return {row.get("BILLCODE"): row for row in rows if row.get("BILLCODE")}


# ---- 数据库：gsc_session 表（登录信息本地持久化）----
def init_gsc_session_table(conn):
    """创建会话信息表（单行，id=1）。

    登录/刷新成功时把用户信息写入本地库，作为公司名等信息的唯一本地数据源；
    刷新失败时保留旧值，避免导出/页面因瞬时故障丢失公司名。此库不入库 git。
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS gsc_session (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            code TEXT, name TEXT, org_name TEXT,
            tenant_name TEXT, tenant_id TEXT, mobile_phone TEXT,
            session_id TEXT, creator_id TEXT, updated_at TEXT
        )
    """)
    # 旧库自动补 creator_id 列（GSC 用户 ID，请求体 userId / userToken）
    cols = {r[1] for r in conn.execute("PRAGMA table_info(gsc_session)")}
    if "creator_id" not in cols:
        conn.execute("ALTER TABLE gsc_session ADD COLUMN creator_id TEXT")
    conn.commit()


def save_gsc_session(sso_state):
    """把会话状态里的 user 信息写入 gsc_session（幂等 UPSERT）。"""
    import sqlite3
    from datetime import datetime
    user = sso_state.get("user") or {}
    if not isinstance(user, dict) or not (
            user.get("code") or user.get("name") or user.get("orgName")):
        return False
    conn = sqlite3.connect(DB_PATH)
    try:
        init_gsc_session_table(conn)
        conn.execute("""
            INSERT INTO gsc_session
                (id, code, name, org_name, tenant_name, tenant_id, mobile_phone,
                 session_id, creator_id, updated_at)
            VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                code=excluded.code, name=excluded.name, org_name=excluded.org_name,
                tenant_name=excluded.tenant_name, tenant_id=excluded.tenant_id,
                mobile_phone=excluded.mobile_phone, session_id=excluded.session_id,
                creator_id=COALESCE(excluded.creator_id, gsc_session.creator_id),
                updated_at=excluded.updated_at
        """, (
            user.get("code"), user.get("name"), user.get("orgName"),
            user.get("tenantName"), user.get("tenantId"), user.get("mobilePhone"),
            sso_state.get("session_id"),
            (user.get("id") or user.get("userId") or "").strip() or None,
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        ))
        conn.commit()
        return True
    finally:
        conn.close()


def load_gsc_session():
    """读取本地会话信息，返回 dict；无记录返回空 dict。"""
    import sqlite3
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        init_gsc_session_table(conn)
        row = conn.execute("SELECT * FROM gsc_session WHERE id=1").fetchone()
        return dict(row) if row else {}
    finally:
        conn.close()


def save_creator_id(cid):
    """把当前用户 ID 写入 gsc_session.creator_id（无记录则新建单行）。"""
    cid = (str(cid) if cid is not None else "").strip()
    if not cid:
        return False
    conn = sqlite3.connect(DB_PATH)
    try:
        init_gsc_session_table(conn)
        cur = conn.execute("SELECT id FROM gsc_session WHERE id=1").fetchone()
        if cur:
            conn.execute("UPDATE gsc_session SET creator_id=? WHERE id=1", (cid,))
        else:
            conn.execute("INSERT INTO gsc_session (id, creator_id) VALUES (1, ?)", (cid,))
        conn.commit()
        return True
    finally:
        conn.close()


def load_creator_id():
    """读取本地库保存的用户 ID；无记录返回空串。"""
    return (load_gsc_session().get("creator_id") or "").strip()


# ---- 数据库：上游供应商与供货类型配置 ----
# 合同编号兜底占位：未选供应商 / 供应商未配置合同号时使用，
# 实际编号按供应商配置的 contract_no。
DEFAULT_CONTRACT_NO = "HT-0000-00000000"


def init_supplier_tables(conn):
    """供应商表 + 供货类型减价配置表。

    suppliers.supply_type 取值为 supply_type_config.supply_type（先货后款/先款后货）。
    导出时选供应商 → 按其供货类型查减价金额 → 结算单单价减去该金额。
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS supply_type_config (
            supply_type TEXT PRIMARY KEY,
            price_adjust REAL NOT NULL DEFAULT 5,
            updated_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS suppliers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            company_name TEXT NOT NULL UNIQUE,
            supply_type TEXT NOT NULL,
            contract_no TEXT,
            icon_char TEXT,
            short_name TEXT,
            created_at TEXT, updated_at TEXT
        )
    """)
    # 旧库迁移：已有 suppliers 表缺列时补齐（不删数据）。
    cols = {r[1] for r in conn.execute("PRAGMA table_info(suppliers)")}
    if "contract_no" not in cols:
        conn.execute("ALTER TABLE suppliers ADD COLUMN contract_no TEXT")
        conn.commit()
    if "icon_char" not in cols:
        conn.execute("ALTER TABLE suppliers ADD COLUMN icon_char TEXT")
        conn.commit()
    if "short_name" not in cols:
        conn.execute("ALTER TABLE suppliers ADD COLUMN short_name TEXT")
        conn.commit()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for t in ("先货后款", "先款后货"):
        conn.execute("""
            INSERT OR IGNORE INTO supply_type_config (supply_type, price_adjust, updated_at)
            VALUES (?, 5, ?)
        """, (t, now))
    conn.commit()


def list_suppliers():
    """返回供应商列表（含供货类型与当前减价）。

    排序口径：先按供货类型（先款后货 → 先货后款 → 其他），同类型内按添加时间
    升序（早添加的在前），时间相同再按 id 兜底，保证顺序稳定。
    """
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        init_supplier_tables(conn)
        return [dict(r) for r in conn.execute("""
            SELECT s.id, s.company_name, s.supply_type,
                   TRIM(COALESCE(s.contract_no, '')) AS contract_no,
                   TRIM(COALESCE(s.icon_char, '')) AS icon_char,
                   TRIM(COALESCE(s.short_name, '')) AS short_name,
                   COALESCE(c.price_adjust, 5) AS price_adjust,
                   s.created_at, s.updated_at
            FROM suppliers s
            LEFT JOIN supply_type_config c ON c.supply_type = s.supply_type
            ORDER BY CASE s.supply_type
                         WHEN '先款后货' THEN 0
                         WHEN '先货后款' THEN 1
                         ELSE 2
                     END,
                     COALESCE(s.created_at, '') ASC,
                     s.id ASC
        """)]
    finally:
        conn.close()


def save_supplier(company_name, supply_type, supplier_id=None, contract_no=None,
                  icon_char=None, short_name=None):
    """新增或更新供应商，返回 (ok, message)。

    contract_no 为购销合同编号；icon_char 为卡片图标用的单个字，留空则由前端回退到公司名首字；
    short_name 为简称（如「XX」），导出对账单文件名引用，留空则文件名退回公司全称。
    """
    name = (company_name or "").strip()
    stype = (supply_type or "").strip()
    cno = (contract_no or "").strip()
    icon = (icon_char or "").strip()[:1]
    short = (short_name or "").strip()[:10]
    if not name or not stype:
        return False, "公司名称与供货类型不能为空"
    conn = sqlite3.connect(DB_PATH)
    try:
        init_supplier_tables(conn)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if supplier_id:
            conn.execute("""
                UPDATE suppliers SET company_name=?, supply_type=?, contract_no=?,
                                     icon_char=?, short_name=?, updated_at=?
                WHERE id=?
            """, (name, stype, cno, icon, short, now, supplier_id))
        else:
            conn.execute("""
                INSERT INTO suppliers (company_name, supply_type, contract_no,
                                       icon_char, short_name, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (name, stype, cno, icon, short, now, now))
        conn.commit()
        return True, "已保存"
    except sqlite3.IntegrityError:
        return False, "公司名称已存在"
    finally:
        conn.close()


def delete_supplier(supplier_id):
    """删除供应商，返回是否删除成功。"""
    conn = sqlite3.connect(DB_PATH)
    try:
        init_supplier_tables(conn)
        cur = conn.execute("DELETE FROM suppliers WHERE id=?", (supplier_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def list_supply_types():
    """返回供货类型减价配置列表。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        init_supplier_tables(conn)
        return [dict(r) for r in conn.execute(
            "SELECT supply_type, price_adjust, updated_at FROM supply_type_config "
            "ORDER BY supply_type")]
    finally:
        conn.close()


def save_supply_type(supply_type, price_adjust):
    """设置某供货类型的单价减价金额，返回 (ok, message)。"""
    stype = (supply_type or "").strip()
    try:
        adj = float(price_adjust)
    except (TypeError, ValueError):
        return False, "减价金额必须是数字"
    if not stype or adj < 0:
        return False, "参数无效"
    conn = sqlite3.connect(DB_PATH)
    try:
        init_supplier_tables(conn)
        conn.execute("""
            INSERT INTO supply_type_config (supply_type, price_adjust, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(supply_type) DO UPDATE SET
                price_adjust=excluded.price_adjust, updated_at=excluded.updated_at
        """, (stype, adj, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        conn.commit()
        return True, "已保存"
    finally:
        conn.close()


# ---- 数据库：orders 表 ----
def init_orders_table(conn):
    """创建 orders 表（预约单列表），给旧库补 deleted / voided 列。

    deleted = 线上已物理删除；voided = 预约作废(5)或过号作废(6)。
    两者都由列表与导出统一隐藏，但保留本地记录便于追溯。
    """
    conn.execute("""
        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY, group_name TEXT NOT NULL,
            bill_code TEXT, car_num TEXT, bill_type_name TEXT,
            driver TEXT, driver_phone TEXT, product_type_name TEXT,
            status TEXT, vendor_name TEXT, organization_name TEXT,
            bill_date TEXT, enter_time TEXT, queue_time TEXT,
            created_time TEXT, raw_json TEXT, fetched_at TEXT,
            deleted INTEGER NOT NULL DEFAULT 0,
            voided INTEGER NOT NULL DEFAULT 0
        )
    """)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(orders)")}
    if "deleted" not in cols:
        conn.execute("ALTER TABLE orders ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0")
    if "voided" not in cols:
        conn.execute("ALTER TABLE orders ADD COLUMN voided INTEGER NOT NULL DEFAULT 0")
    # 幂等回填：旧库中已落库的作废单补打标记（状态回转时 save_orders 会归零）
    conn.execute("""
        UPDATE orders SET voided = 1
        WHERE COALESCE(voided, 0) = 0
          AND json_valid(raw_json)
          AND CAST(json_extract(raw_json, '$.PREORDERSTATUS') AS TEXT) IN ('5', '6')
    """)
    conn.commit()


def save_orders(conn, group, rows):
    """批量写入订单，返回入库条数（幂等 UPSERT）。

    不用 INSERT OR REPLACE：REPLACE 先删后插，会清掉未提供的新增列。
    改为 ON CONFLICT(id) 原地更新：
    - group_name 直接覆盖（进行中 ↔ 已完成 的跃迁就靠它体现）
    - 其余字段 COALESCE(excluded.x, 原值)：源端本次没返回就不覆盖历史值
    - deleted 恒归零（线上重现即复活）；voided 按本次状态重判（5/6 作废）
    prev_status / status_changed_at 由状态判定处显式维护，这里不动。
    """
    cur = conn.cursor()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    n = 0
    for r in rows:
        rid = r.get("ID") or r.get("BILLCODE")
        if not rid:
            continue
        raw = json.dumps(r, ensure_ascii=False)
        voided = 1 if str(r.get("PREORDERSTATUS") or "") in ("5", "6") else 0
        cur.execute("""
            INSERT INTO orders
            (id, group_name, bill_code, car_num, bill_type_name, driver,
             driver_phone, product_type_name, status, vendor_name,
             organization_name, bill_date, enter_time, queue_time,
             created_time, raw_json, fetched_at, deleted, voided)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?)
            ON CONFLICT(id) DO UPDATE SET
                group_name        = excluded.group_name,
                bill_code         = COALESCE(excluded.bill_code,         orders.bill_code),
                car_num           = COALESCE(excluded.car_num,           orders.car_num),
                bill_type_name    = COALESCE(excluded.bill_type_name,    orders.bill_type_name),
                driver            = COALESCE(excluded.driver,            orders.driver),
                driver_phone      = COALESCE(excluded.driver_phone,      orders.driver_phone),
                product_type_name = COALESCE(excluded.product_type_name, orders.product_type_name),
                status            = COALESCE(excluded.status,            orders.status),
                vendor_name       = COALESCE(excluded.vendor_name,       orders.vendor_name),
                organization_name = COALESCE(excluded.organization_name, orders.organization_name),
                bill_date         = COALESCE(excluded.bill_date,         orders.bill_date),
                enter_time        = COALESCE(excluded.enter_time,        orders.enter_time),
                queue_time        = COALESCE(excluded.queue_time,        orders.queue_time),
                created_time      = COALESCE(excluded.created_time,      orders.created_time),
                raw_json          = excluded.raw_json,
                fetched_at        = excluded.fetched_at,
                deleted           = 0,
                voided            = excluded.voided
        """, (
            rid, group,
            r.get("BILLCODE"), r.get("CARNUM"), r.get("BILLTYPE_NAME"),
            r.get("DRIVER"), r.get("DRIVERPHONE"), r.get("PRODUCTTYPE_NAME"),
            r.get("STATUS"), r.get("VENDOR_NAME"), r.get("ORGANIZATION_NAME"),
            r.get("BILLDATE"), r.get("ENTERTIME"), r.get("QUEUETIME"),
            r.get("CREATEDTIME"), raw, now, voided,
        ))
        n += 1
    conn.commit()
    return n


def upsert_order(row):
    """单条覆盖订单（定时刷新用），根据 PREORDERSTATUS 归组。"""
    rid = row.get("ID") or row.get("BILLCODE")
    if not rid:
        return None
    status = row.get("PREORDERSTATUS")
    group = "进行中" if status in IN_PROGRESS_STATUS else "已完成"
    conn = sqlite3.connect(DB_PATH)
    try:
        init_orders_table(conn)
        save_orders(conn, group, [row])
    finally:
        conn.close()
    return rid


def mark_order_deleted(order_id):
    """把一笔订单标记为「已删除」（线上已查不到），列表/导出统一隐藏。

    只改 deleted 标记，不动 group_name 与历史数据，便于追溯；若之后线上又
    出现该单，save_orders 的 UPSERT 会把 deleted 归零自动「复活」。
    返回受影响行数（0 表示该单本地不存在）。
    """
    conn = sqlite3.connect(DB_PATH)
    try:
        init_orders_table(conn)
        cur = conn.execute("UPDATE orders SET deleted=1 WHERE id=?", (order_id,))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def _parse_raw(raw_json):
    try:
        return json.loads(raw_json) or {}
    except (TypeError, ValueError):
        return {}


def _load_pounds(conn, order_ids):
    """批量查磅单，返回 {order_id: 磅单 dict}。分批查询以避开 SQLite 变量数上限。"""
    result = {}
    for i in range(0, len(order_ids), 500):
        chunk = order_ids[i:i + 500]
        placeholders = ",".join(["?"] * len(chunk))
        for r in conn.execute(
                f"SELECT * FROM track_pound WHERE order_id IN ({placeholders})",
                chunk):
            result[r["order_id"]] = dict(r)
    return result


# ---- 日期筛选口径（列表页「录单 / 磅单」两类日期）----
# 界面上的两个类别：录单 = 预约单录入时间，磅单 = 电子磅单的入厂过磅时间。
# 两者是不同的业务时间（录单在前、过磅在后，跨天很常见），所以筛选要能分开选。
DATE_TYPES = {"create": "录单日期", "pound": "磅单日期"}

# 按日期串前 10 位（YYYY-MM-DD）比较；COALESCE 兜住 NULL，空串落在任何区间之外。
DATE_FILTER_SQL = {
    "create": (" AND substr(COALESCE(created_time, ''), 1, 10) BETWEEN ? AND ?"),
    "pound": (" AND EXISTS (SELECT 1 FROM track_pound p"
              " WHERE p.order_id = orders.id"
              " AND substr(COALESCE(p.enter_time, ''), 1, 10) BETWEEN ? AND ?)"),
}


def _escape_like(term):
    """转义 LIKE 通配符，防止用户输入 % / _ / \\ 被当作通配符匹配。

    SQLite 默认 ESCAPE 为反斜杠；把输入里的 \\ % _ 都转义后，
    用户搜「100%」只匹配字面「100%」，不会误匹配「1001」「100x」等。
    """
    return (term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_"))


def query_orders(group=None, keyword=None, status=None, enter_date_start=None,
                 enter_date_end=None, product_type=None, date_type=None):
    """按筛选条件查询本地预约单并关联磅单，返回行 dict 列表（新→旧）。

    分组 / 关键词 / 日期范围 / 状态 / 品类 全部下推到 SQL 过滤（不再全表捞出
    后在 Python 层过滤），其中状态与品类存在 raw_json 里，用 json_extract 命中，
    避免数据量增长后全表扫描。

    日期范围为闭区间 [enter_date_start, enter_date_end]，只给一端表示单边开区间。
    date_type 决定这个范围按哪种日期取（见 DATE_TYPES）：
      - "create"（默认）录单日期 = orders.created_time（单据录入时间）
      - "pound"        磅单日期 = track_pound.enter_time（磅单入厂过磅时间），
                       没有磅单的订单天然不命中
    每行附带 _raw（接口原始字段）与 _pound（磅单记录，未抓到为 None）。
    """
    date_type = date_type if date_type in DATE_FILTER_SQL else "create"
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        # 展示层只隐藏「线上已物理删除」的单（deleted），不隐藏作废单（voided）：
        # 作废单（预约作废5/过号作废6）仍属于「已完成」分组，需计入总数与导出，
        # 与线上 getListPage 的 Total 口径保持一致。作废单仅在未结算重抓队列等抓取层排除。
        sql, params = ("SELECT * FROM orders "
                       "WHERE COALESCE(deleted,0)=0"), []
        if group:
            sql += " AND group_name = ?"
            params.append(group)
        if keyword:
            # 单号=订单 bill_code；流水号=磅单 sno（MP…），在磅单表里查。
            # ESCAPE '\\' 配合 _escape_like 转义，让通配符只作字面匹配。
            sql += (" AND (bill_code LIKE ? ESCAPE '\\'"
                    " OR car_num LIKE ? ESCAPE '\\'"
                    " OR driver LIKE ? ESCAPE '\\'"
                    " OR vendor_name LIKE ? ESCAPE '\\'"
                    " OR EXISTS"
                    " (SELECT 1 FROM track_pound p WHERE p.order_id = orders.id"
                    " AND p.sno LIKE ? ESCAPE '\\'))")
            kw = f"%{_escape_like(keyword)}%"
            params += [kw] * 5
        if enter_date_start or enter_date_end:
            lo = enter_date_start or "0000-01-01"
            hi = enter_date_end or "9999-12-31"
            if lo > hi:
                lo, hi = hi, lo
            sql += DATE_FILTER_SQL[date_type]
            params += [lo, hi]
        # 状态 / 品类下推到 SQL：口径与原先 Python 层过滤完全一致。
        # 状态做字符串化比较（接口返回的 PREORDERSTATUS 可能是数字或字符串）；
        # json_extract 对不存在/非 JSON 的 raw_json 返回 NULL，自动不命中，安全。
        if status:
            sql += (" AND CAST(json_extract(raw_json, '$.PREORDERSTATUS') AS TEXT)"
                    " = ?")
            params.append(str(status))
        if product_type:
            sql += " AND json_extract(raw_json, '$.PRODUCTTYPE_NAME') = ?"
            params.append(product_type)
        sql += " ORDER BY created_time DESC, bill_date DESC"
        rows = [dict(r) for r in conn.execute(sql, params)]
        for r in rows:
            r["_raw"] = _parse_raw(r.pop("raw_json", None))
        pounds = _load_pounds(conn, [r["id"] for r in rows])
        for r in rows:
            r["_pound"] = pounds.get(r["id"])
        return rows
    finally:
        conn.close()


def get_order(order_id):
    """按订单 ID 取单条预约单（含 _raw），不存在返回 None。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    d = dict(row)
    d["_raw"] = _parse_raw(d.pop("raw_json", None))
    return d


def db_stats():
    """各分组订单数与磅单总数。"""
    conn = sqlite3.connect(DB_PATH)
    try:
        # 统计同样只排除线上已物理删除的单，作废单计入「已完成」总数，
        # 与 query_orders / 线上 Total 口径一致。
        groups = {g: c for g, c in conn.execute(
            "SELECT group_name, COUNT(*) FROM orders "
            "WHERE COALESCE(deleted,0)=0 "
            "GROUP BY group_name")}
        pound_count = conn.execute("SELECT COUNT(*) FROM track_pound").fetchone()[0]
    finally:
        conn.close()
    return {"groups": groups, "pound_count": pound_count}


# ---- 数据库：定时任务日志（持久化，进程重启后仍保留） ----
def init_task_logs_table(conn):
    """创建 task_logs 表（定时任务日志）。"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            task_key TEXT NOT NULL,
            time TEXT NOT NULL,
            msg TEXT NOT NULL
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_logs_key ON task_logs(task_key, id)"
    )
    conn.commit()


def append_task_log(task_key, time_str, msg):
    """追加一条任务日志到数据库。"""
    conn = sqlite3.connect(DB_PATH)
    try:
        init_task_logs_table(conn)
        conn.execute(
            "INSERT INTO task_logs (task_key, time, msg) VALUES (?,?,?)",
            (task_key, time_str, msg),
        )
        conn.commit()
    finally:
        conn.close()


def _task_log_rows(task_key, limit, offset=0):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.cursor()
        total = cur.execute(
            "SELECT COUNT(*) AS c FROM task_logs WHERE task_key=?", (task_key,)
        ).fetchone()["c"]
        rows = cur.execute(
            "SELECT time, msg FROM task_logs WHERE task_key=? "
            "ORDER BY id DESC LIMIT ? OFFSET ?",
            (task_key, limit, offset),
        ).fetchall()
    finally:
        conn.close()
    return total, [(r["time"], r["msg"]) for r in rows]


def get_task_logs(task_key, limit=200):
    """读取某任务的最近日志，倒序（最新在前），返回 [(time, msg), ...]。"""
    return _task_log_rows(task_key, limit)[1]


def get_task_logs_page(task_key, page=1, pagesize=50):
    """分页读取某任务的历史日志，倒序（最新在前）。

    返回 {"rows": [(time, msg), ...], "total": int, "page": int, "pagesize": int}。
    """
    total, rows = _task_log_rows(task_key, pagesize, max(0, (page - 1) * pagesize))
    return {"rows": rows, "total": total, "page": page, "pagesize": pagesize}


def clear_task_logs(task_key=None):
    """清空任务日志。task_key 为 None 时清空全部。"""
    conn = sqlite3.connect(DB_PATH)
    try:
        if task_key:
            conn.execute("DELETE FROM task_logs WHERE task_key=?", (task_key,))
        else:
            conn.execute("DELETE FROM task_logs")
        conn.commit()
    finally:
        conn.close()


# ---- 数据库：定时任务运行状态（持久化，重启后自动恢复） ----
def init_task_state_table(conn):
    """创建 task_state 表：记录每个任务的 cron 与运行开关。"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS task_state (
            task_key TEXT PRIMARY KEY,
            cron TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT
        )
    """)
    conn.commit()


def save_task_state(task_key, cron, active):
    """保存任务状态（cron + 是否在运行），供进程重启后恢复。"""
    conn = sqlite3.connect(DB_PATH)
    try:
        init_task_state_table(conn)
        conn.execute(
            "INSERT INTO task_state (task_key, cron, active, updated_at) "
            "VALUES (?,?,?,?) "
            "ON CONFLICT(task_key) DO UPDATE SET "
            "cron=excluded.cron, active=excluded.active, updated_at=excluded.updated_at",
            (task_key, cron, 1 if active else 0,
             datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
    finally:
        conn.close()


def load_task_state(task_key):
    """读取任务状态，返回 dict(cron, active, updated_at) 或 None。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        init_task_state_table(conn)
        r = conn.execute(
            "SELECT cron, active, updated_at FROM task_state WHERE task_key=?",
            (task_key,)).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


# ---- 数据库：拦截记录（可观测，S3.4） ----
#
# 「跳过」以前是个混装的口袋：无质检ID（正常未入场）、被锁挡住、本轮已抓过、
# 抓取失败全算 skip，看日志分不清是正常还是出问题。这里把它们分开落库，
# 且每条都要求能回答两个问题：谁挡的（covered_by）、后来有没有被补上（final_status）。

SKIP_REASONS = {
    "locked": "被其他任务/会话持锁",
    "dedup": "本轮已抓取过",
    "no_inspection": "无质检ID（尚未入场过磅）",
    "failed": "抓取失败",
}


def init_skip_log_table(conn):
    """建 sync_skip_log 表（权威定义在 migrate_sync._TABLES，此处为运行时自愈）。"""
    from .migrate_sync import ensure_table     # 延迟导入：migrate_sync 反过来依赖本模块
    ensure_table(conn, "sync_skip_log")


def append_skip_record(reason, source_task=None, source_owner=None, order_id=None,
                       bill_code=None, covered_by=None, detail=None):
    """记录一条被拦截 / 被跳过的变更，返回新行 id。

    reason: locked / dedup / no_inspection / failed（见 SKIP_REASONS）
    covered_by: 谁覆盖了它（持锁方 owner、或后续补抓的任务与轮次）
    """
    conn = sqlite3.connect(DB_PATH)
    try:
        init_skip_log_table(conn)
        cur = conn.execute(
            "INSERT INTO sync_skip_log (ts, source_task, source_owner, order_id, "
            "bill_code, reason, covered_by, final_status, detail) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), source_task, source_owner,
             order_id, bill_code, reason, covered_by,
             "covered" if covered_by else "pending", detail))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def _exclude_hidden_sql(alias="sync_skip_log"):
    """返回「排除本地已隐藏单（deleted/voided）」的 SQL 片段。

    隐藏单仍保留本地记录供追溯，但展示层不该把它们算作待补抓：
    它们线上已删除/作废，永远不会再产生质检ID。
    """
    return (" AND NOT EXISTS (SELECT 1 FROM orders o "
            "WHERE o.bill_code=%s.bill_code "
            "AND (COALESCE(o.deleted,0)=1 OR COALESCE(o.voided,0)=1))" % alias)


def query_skip_records(bill_code=None, limit=50, final_status=None, reason=None,
                       exclude_hidden=False):
    """按单号 / 状态 / 原因查拦截记录，最新在前，返回 dict 列表。

    exclude_hidden: 为真时排除本地已标记 deleted/voided 的隐藏单（展示层用）。
    默认 False 保持历史调用/测试口径不变。
    """
    sql = ("SELECT id, ts, source_task, source_owner, order_id, bill_code, reason, "
           "covered_by, final_status, detail FROM sync_skip_log WHERE 1=1")
    args = []
    if bill_code:
        sql += " AND bill_code=?"
        args.append(bill_code)
    if final_status:
        sql += " AND final_status=?"
        args.append(final_status)
    if reason:
        sql += " AND reason=?"
        args.append(reason)
    if exclude_hidden:
        sql += _exclude_hidden_sql()
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        init_skip_log_table(conn)
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


def resolve_skip_records(bill_codes=(), order_ids=(), covered_by=None):
    """把仍是 pending 的拦截记录标为 covered（本轮成功抓到时调用），返回更新行数。"""
    codes = [c for c in (bill_codes or ()) if c]
    ids = [o for o in (order_ids or ()) if o]
    if not codes and not ids:
        return 0
    sets, args = ["final_status='covered'"], []
    if covered_by:
        sets.append("covered_by=?")
        args.append(covered_by)
    where = []
    if codes:
        where.append("bill_code IN (%s)" % ",".join(["?"] * len(codes)))
        args += codes
    if ids:
        where.append("order_id IN (%s)" % ",".join(["?"] * len(ids)))
        args += ids
    conn = sqlite3.connect(DB_PATH)
    try:
        init_skip_log_table(conn)
        cur = conn.execute(
            "UPDATE sync_skip_log SET %s WHERE final_status='pending' AND (%s)"
            % (", ".join(sets), " OR ".join(where)), args)
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def skip_summary(since_hours=24, final_status=None, exclude_hidden=False,
                 distinct_by_bill=False):
    """近 N 小时的拦截按原因汇总，返回 {"locked": 2, "dedup": 5, ...}。

    final_status / exclude_hidden / distinct_by_bill 均为展示层可选口径：
      - final_status: 只算某状态（如 pending），排除已 covered 的
      - exclude_hidden: 排除已 deleted/voided 的隐藏单
      - distinct_by_bill: 按 bill_code 去重计数（同一单跨多轮只算一笔）
    默认全 False，保持历史调用/测试口径不变。
    """
    cutoff = (datetime.now() - timedelta(hours=since_hours)).strftime("%Y-%m-%d %H:%M:%S")
    expr = "COUNT(DISTINCT bill_code)" if distinct_by_bill else "COUNT(*)"
    sql = "SELECT reason, %s FROM sync_skip_log WHERE ts >= ?" % expr
    args = [cutoff]
    if final_status:
        sql += " AND final_status=?"
        args.append(final_status)
    if exclude_hidden:
        sql += _exclude_hidden_sql()
    sql += " GROUP BY reason"
    conn = sqlite3.connect(DB_PATH)
    try:
        init_skip_log_table(conn)
        return {r[0]: r[1] for r in conn.execute(sql, args)}
    finally:
        conn.close()


# ---- 数据库：状态跃迁事件 / 水位 / 每轮回执（S4 统一任务用） ----
def append_status_event(order_id, bill_code, from_status, to_status,
                        source_task=None, action=None):
    """记一条状态跃迁，返回新行 id。

    action: resync_pound（已刷新磅单）/ skip / noop
    """
    conn = sqlite3.connect(DB_PATH)
    try:
        from .migrate_sync import ensure_table
        ensure_table(conn, "order_status_event")
        cur = conn.execute(
            "INSERT INTO order_status_event (order_id, bill_code, from_status, to_status, "
            "detected_at, source_task, action) VALUES (?,?,?,?,?,?,?)",
            (order_id, bill_code, str(from_status), str(to_status),
             datetime.now().strftime("%Y-%m-%d %H:%M:%S"), source_task, action))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def save_receipt(run_id, task_key, summary="", **counts):
    """写一条每轮回执。counts 的键须与表字段同名（new_cnt / upd_cnt / ...）。"""
    fields = ["run_id", "ts", "task_key", "summary"]
    values = [run_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), task_key, summary]
    for k, v in counts.items():
        fields.append(k)
        values.append(int(v or 0))
    conn = sqlite3.connect(DB_PATH)
    try:
        from .migrate_sync import ensure_table
        ensure_table(conn, "sync_receipt")
        conn.execute("INSERT INTO sync_receipt (%s) VALUES (%s)"
                     % (",".join(fields), ",".join(["?"] * len(fields))), values)
        conn.commit()
    finally:
        conn.close()


def latest_receipts(task_key=None, limit=10):
    """读最近几轮回执，最新在前。"""
    sql = "SELECT * FROM sync_receipt"
    args = []
    if task_key:
        sql += " WHERE task_key=?"
        args.append(task_key)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        from .migrate_sync import ensure_table
        ensure_table(conn, "sync_receipt")
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()
