"""完成对账：导出日志与已对账日期标记（本地 SQLite 持久化）。

两张表（首次访问自动建表，旧库无需迁移脚本）：
- reconcile_export_log：每次成功导出上游 / 下游对账单留痕
  （操作人、时间、方向、对账日期范围、乙方 / 期数 / 筛选范围、文件名、行数）。
- reconcile_mark_day：按日记录已对账（上下游同时对账，不区分方向），同一范围
  标记落成逐日行，便于日历逐日高亮与任意子区间取消。
  旧库若存在分方向的同名旧表，首次建表时会把已有日期合并迁入并删除旧表。

对 GSC 平台只读；本模块只读写本地库。
"""

import sqlite3
from datetime import datetime, timedelta

from . import config

DB_PATH = config.DB_PATH

# 方向：下游对账单（木片对账单）/ 上游对账单（木片结算单）
DIRECTIONS = {"downstream": "下游对账单", "upstream": "上游对账单"}
DATE_TYPES = {"pound": "磅单日期", "create": "录单日期"}

MAX_MARK_DAYS = 3660       # 单次标记范围上限（约 10 年），防止误输入超大区间
MAX_PAGE_SIZE = 100


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    init_tables(conn)
    return conn


def init_tables(conn):
    """创建对账日志与标记表（幂等）。"""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS reconcile_export_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            username TEXT NOT NULL,
            nickname TEXT,
            direction TEXT NOT NULL,
            date_type TEXT,
            date_start TEXT,
            date_end TEXT,
            supplier_name TEXT,
            period_no INTEGER,
            keyword TEXT,
            product_type TEXT,
            bill_status TEXT,
            filename TEXT,
            row_count INTEGER NOT NULL DEFAULT 0
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_reconcile_log_time "
        "ON reconcile_export_log(created_at, id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_reconcile_log_dir "
        "ON reconcile_export_log(direction, id)"
    )
    mark_cols = [r[1] for r in conn.execute("PRAGMA table_info(reconcile_mark_day)")]
    if "direction" in mark_cols:
        # 旧库分方向标记表：合并为按日单表（同一天同时有上下游时取较新的那行）
        conn.execute("DROP TABLE IF EXISTS reconcile_mark_day_v2")
        conn.execute("""
            CREATE TABLE reconcile_mark_day_v2 (
                day TEXT PRIMARY KEY,
                range_start TEXT NOT NULL,
                range_end TEXT NOT NULL,
                marked_by TEXT NOT NULL,
                marked_nickname TEXT,
                marked_at TEXT NOT NULL,
                reconciled_on TEXT
            )
        """)
        conn.execute("""
            INSERT OR REPLACE INTO reconcile_mark_day_v2
                (day, range_start, range_end, marked_by, marked_nickname,
                 marked_at, reconciled_on)
            SELECT day, range_start, range_end, marked_by, marked_nickname,
                   marked_at, substr(marked_at, 1, 10)
            FROM reconcile_mark_day AS o
            WHERE o.marked_at = (
                SELECT MAX(marked_at) FROM reconcile_mark_day AS n WHERE n.day = o.day
            )
        """)
        conn.execute("DROP TABLE reconcile_mark_day")
        conn.execute("ALTER TABLE reconcile_mark_day_v2 RENAME TO reconcile_mark_day")
    else:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS reconcile_mark_day (
                day TEXT PRIMARY KEY,
                range_start TEXT NOT NULL,
                range_end TEXT NOT NULL,
                marked_by TEXT NOT NULL,
                marked_nickname TEXT,
                marked_at TEXT NOT NULL,
                reconciled_on TEXT
            )
        """)
        mark_cols = [r[1] for r in conn.execute("PRAGMA table_info(reconcile_mark_day)")]
        if "reconciled_on" not in mark_cols:
            # 旧版按日单表：补「对账日期」列，历史记录回填为当时标记的操作日期
            conn.execute("ALTER TABLE reconcile_mark_day ADD COLUMN reconciled_on TEXT")
            conn.execute(
                "UPDATE reconcile_mark_day SET reconciled_on = substr(marked_at, 1, 10) "
                "WHERE reconciled_on IS NULL OR reconciled_on = ''")
    conn.commit()


# ============================ 校验 / 工具 ============================

def parse_date(s):
    """严格解析 YYYY-MM-DD，非法返回 None。"""
    s = (s or "").strip()
    if len(s) != 10:
        return None
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        return None


def normalize_dates(date_start, date_end):
    """规范化日期范围：起止颠倒则交换；非法值视为未提供（不镜像给另一端）。

    仅当另一端原本为空时才补齐成单日范围，避免「一端写错、另一端被复制」。
    返回 (start, end) 字符串，非法或缺失的一端为空串。
    """
    raw_s = (date_start or "").strip()
    raw_e = (date_end or "").strip()
    ds = parse_date(raw_s) if raw_s else None
    de = parse_date(raw_e) if raw_e else None
    if ds and de and ds > de:
        ds, de = de, ds
    if ds and not raw_e:
        de = ds
    if de and not raw_s:
        ds = de
    return (ds.isoformat() if ds else "", de.isoformat() if de else "")


def _clean_direction(direction):
    direction = (direction or "").strip().lower()
    if direction not in DIRECTIONS:
        raise ValueError("对账方向无效（仅支持 upstream / downstream）")
    return direction


def _clean_dates(date_start, date_end):
    d1 = parse_date(date_start)
    d2 = parse_date(date_end)
    if not d1 or not d2:
        raise ValueError("日期格式无效，应为 YYYY-MM-DD")
    if d1 > d2:
        d1, d2 = d2, d1
    if (d2 - d1).days + 1 > MAX_MARK_DAYS:
        raise ValueError(f"日期范围过大（最多 {MAX_MARK_DAYS} 天）")
    return d1, d2


def _escape_like(term):
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# ============================ 导出日志 ============================

def append_export_log(username, nickname="", direction="downstream",
                      date_start="", date_end="", date_type="pound",
                      supplier_name="", period_no=None, keyword="",
                      product_type="", bill_status="", filename="",
                      row_count=0):
    """记录一次成功的对账单导出，返回日志 id。"""
    direction = _clean_direction(direction)
    ds, de = normalize_dates(date_start, date_end)
    date_type = date_type if date_type in DATE_TYPES else "pound"
    try:
        period_no = int(period_no) if period_no not in (None, "") else None
    except (TypeError, ValueError):
        period_no = None
    try:
        row_count = max(0, int(row_count or 0))
    except (TypeError, ValueError):
        row_count = 0
    conn = _connect()
    try:
        cur = conn.execute("""
            INSERT INTO reconcile_export_log
                (created_at, username, nickname, direction, date_type,
                 date_start, date_end, supplier_name, period_no, keyword,
                 product_type, bill_status, filename, row_count)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            _now(), (username or "").strip(), (nickname or "").strip(),
            direction, date_type, ds, de,
            (supplier_name or "").strip(), period_no,
            (keyword or "").strip(), (product_type or "").strip(),
            (bill_status or "").strip(), (filename or "").strip(), row_count,
        ))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def query_export_logs(page=1, pagesize=20, direction=None, keyword=None):
    """分页查询导出日志（新→旧），带方向 / 关键词筛选与总览统计。"""
    try:
        page = max(1, int(page))
    except (TypeError, ValueError):
        page = 1
    try:
        pagesize = max(1, min(int(pagesize), MAX_PAGE_SIZE))
    except (TypeError, ValueError):
        pagesize = 20

    where, args = [], []
    if direction:
        direction = _clean_direction(direction)
        where.append("direction = ?")
        args.append(direction)
    kw = (keyword or "").strip()
    if kw:
        like = f"%{_escape_like(kw)}%"
        # 日志搜索只匹配操作人（账号 / 昵称）与供应商
        where.append(
            "(username LIKE ? ESCAPE '\\' OR nickname LIKE ? ESCAPE '\\' "
            "OR supplier_name LIKE ? ESCAPE '\\')"
        )
        args.extend([like] * 3)
    where_sql = (" WHERE " + " AND ".join(where)) if where else ""

    conn = _connect()
    try:
        total = conn.execute(
            f"SELECT COUNT(*) FROM reconcile_export_log{where_sql}", args
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM reconcile_export_log{where_sql} "
            f"ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (*args, pagesize, (page - 1) * pagesize),
        ).fetchall()
        stats = export_stats(conn)
    finally:
        conn.close()

    items = []
    for r in rows:
        d = dict(r)
        d["direction_label"] = DIRECTIONS.get(d.get("direction"), d.get("direction") or "")
        d["date_type_label"] = DATE_TYPES.get(d.get("date_type"), "磅单日期")
        items.append(d)
    return {
        "items": items, "total": total, "page": page, "pagesize": pagesize,
        "pages": max(1, (total + pagesize - 1) // pagesize),
        "stats": stats,
    }


def export_stats(conn=None):
    """导出日志总览：各方向次数、总次数、最近一次导出时间与文件名。"""
    own = conn is None
    if own:
        conn = _connect()
    try:
        counts = {r["direction"]: r["c"] for r in conn.execute(
            "SELECT direction, COUNT(*) AS c FROM reconcile_export_log "
            "GROUP BY direction")}
        last = conn.execute(
            "SELECT created_at, filename FROM reconcile_export_log "
            "ORDER BY created_at DESC, id DESC LIMIT 1").fetchone()
    finally:
        if own:
            conn.close()
    return {
        "downstream": counts.get("downstream", 0),
        "upstream": counts.get("upstream", 0),
        "total": sum(counts.values()),
        "last_export_at": last["created_at"] if last else "",
        "last_export_file": (last["filename"] or "") if last else "",
    }


# ============================ 已对账标记 ============================

def mark_range(date_start, date_end, username, nickname="", reconciled_on=""):
    """把 [date_start, date_end] 标记为已对账（上下游同时对账，逐日落行）。

    reconciled_on 为用户自选的对账日期（YYYY-MM-DD），不传默认今天；
    标记人与操作时间仍自动记录。重复标记会刷新这些信息。返回覆盖天数。
    """
    d1, d2 = _clean_dates(date_start, date_end)
    raw_when = (reconciled_on or "").strip()
    if raw_when:
        when = parse_date(raw_when)
        if not when:
            raise ValueError("对账日期格式无效，应为 YYYY-MM-DD")
    else:
        when = datetime.now().date()
    reconciled_on = when.isoformat()
    now = _now()
    days = []
    cur = d1
    while cur <= d2:
        days.append(cur.isoformat())
        cur += timedelta(days=1)

    conn = _connect()
    try:
        conn.executemany("""
            INSERT INTO reconcile_mark_day
                (day, range_start, range_end, marked_by, marked_nickname,
                 marked_at, reconciled_on)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(day) DO UPDATE SET
                range_start=excluded.range_start,
                range_end=excluded.range_end,
                marked_by=excluded.marked_by,
                marked_nickname=excluded.marked_nickname,
                marked_at=excluded.marked_at,
                reconciled_on=excluded.reconciled_on
        """, [
            (day, d1.isoformat(), d2.isoformat(),
             (username or "").strip(), (nickname or "").strip(), now,
             reconciled_on)
            for day in days
        ])
        conn.commit()
        return len(days)
    finally:
        conn.close()


def unmark_range(date_start, date_end):
    """取消 [date_start, date_end] 内的已对账标记，返回取消的天数。"""
    d1, d2 = _clean_dates(date_start, date_end)
    conn = _connect()
    try:
        cur = conn.execute(
            "DELETE FROM reconcile_mark_day WHERE day BETWEEN ? AND ?",
            (d1.isoformat(), d2.isoformat()),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def list_marked_days(start=None, end=None):
    """返回 {day: 标记信息}，可按日期闭区间过滤。"""
    where, args = [], []
    ds = parse_date(start)
    de = parse_date(end)
    if ds:
        where.append("day >= ?")
        args.append(ds.isoformat())
    if de:
        where.append("day <= ?")
        args.append(de.isoformat())
    sql = ("SELECT day, range_start, range_end, marked_by, marked_nickname, "
           "marked_at, reconciled_on FROM reconcile_mark_day")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY day"
    conn = _connect()
    try:
        rows = conn.execute(sql, args).fetchall()
    finally:
        conn.close()

    days = {}
    for r in rows:
        days[r["day"]] = {
            "day": r["day"],
            "range_start": r["range_start"],
            "range_end": r["range_end"],
            "marked_by": r["marked_by"],
            "marked_nickname": r["marked_nickname"] or r["marked_by"],
            "marked_at": r["marked_at"],
            "reconciled_on": r["reconciled_on"] or (r["marked_at"] or "")[:10],
        }
    return days


def marked_days():
    """返回已对账日期集合（set of 'YYYY-MM-DD'），供其他模块筛选使用。"""
    conn = _connect()
    try:
        rows = conn.execute("SELECT day FROM reconcile_mark_day").fetchall()
    finally:
        conn.close()
    return {r["day"] for r in rows}


def mark_overview():
    """日历与统计总览：逐日已对账标记 + 天数与首末日期汇总。"""
    days = list_marked_days()
    keys = sorted(days)
    return {
        "days": days,
        "summary": {
            "days": len(keys),
            "first_day": keys[0] if keys else "",
            "last_day": keys[-1] if keys else "",
        },
    }
