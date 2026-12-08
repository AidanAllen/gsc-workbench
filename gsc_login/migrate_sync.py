"""整合改造的数据层迁移（对应实施步骤 S1）。

只做结构变更，不动任何业务数据：
- sync_lease         全局单写锁（跨进程租约表）
- sync_watermark     增量水位（双键：创建时间 + 最大 ID）
- order_status_event 状态跃迁事件（审计留痕）
- sync_skip_log      被拦截 / 被跳过的变更（可观测）
- sync_receipt       每轮回执
- track_pound        加 4 列 + sno 唯一索引 + 未结算部分索引
- orders             加 2 列（prev_status / status_changed_at）

幂等：建表建索引全部 IF NOT EXISTS，加列前先查 PRAGMA，可反复执行。
用法：
    python -m gsc_login.migrate_sync            # 执行
    python -m gsc_login.migrate_sync --dry-run  # 只演练，结束回滚
"""

import sqlite3
import sys

from .common import DB_PATH


# ---- 新建表 ----
_TABLES = {
    # 全局单写锁：同一 scope 同一时刻只能有一个持有者（跨进程、跨任务）
    "sync_lease": """
        CREATE TABLE IF NOT EXISTS sync_lease (
            scope        TEXT PRIMARY KEY,
            owner        TEXT NOT NULL,
            task_key     TEXT,
            acquired_at  TEXT NOT NULL,
            heartbeat_at TEXT,
            expire_at    TEXT NOT NULL
        )
    """,
    # 增量水位：一个业务键一行，避免版本表膨胀
    "sync_watermark": """
        CREATE TABLE IF NOT EXISTS sync_watermark (
            key        TEXT PRIMARY KEY,
            value      TEXT,
            updated_at TEXT
        )
    """,
    # 状态跃迁事件：每次检测到 PREORDERSTATUS 变化记一行，供审计与反查
    "order_status_event": """
        CREATE TABLE IF NOT EXISTS order_status_event (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id    TEXT NOT NULL,
            bill_code   TEXT,
            from_status TEXT,
            to_status   TEXT,
            detected_at TEXT NOT NULL,
            source_task TEXT,
            action      TEXT
        )
    """,
    # 拦截记录：被锁挡住、被去重跳过、无质检ID、抓取失败的都落这里
    "sync_skip_log": """
        CREATE TABLE IF NOT EXISTS sync_skip_log (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            ts           TEXT NOT NULL,
            source_task  TEXT,
            source_owner TEXT,
            order_id     TEXT,
            bill_code    TEXT,
            reason       TEXT,
            covered_by   TEXT,
            final_status TEXT DEFAULT 'pending',
            detail       TEXT
        )
    """,
    # 每轮回执：新增/更新/跳过/失败四元组，跳过单独计数不并入成功
    "sync_receipt": """
        CREATE TABLE IF NOT EXISTS sync_receipt (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id        TEXT,
            ts            TEXT,
            task_key      TEXT,
            new_cnt       INTEGER DEFAULT 0,
            upd_cnt       INTEGER DEFAULT 0,
            skip_cnt      INTEGER DEFAULT 0,
            pound_written INTEGER DEFAULT 0,
            img_updated   INTEGER DEFAULT 0,
            settled_cnt   INTEGER DEFAULT 0,
            unsettled_left INTEGER DEFAULT 0,
            failed_cnt    INTEGER DEFAULT 0,
            duration_s    INTEGER DEFAULT 0,
            summary       TEXT
        )
    """,
}


# ---- 加列：(表, 列, 类型与默认值) ----
_COLUMNS = [
    ("track_pound", "photo_hash", "TEXT"),
    ("track_pound", "last_sync_source", "TEXT"),
    ("track_pound", "data_version", "INTEGER DEFAULT 0"),
    ("track_pound", "settled_at", "TEXT"),
    ("orders", "prev_status", "TEXT"),
    ("orders", "status_changed_at", "TEXT"),
]


# ---- 生成列：让「未结算」判定可被索引命中 ----
# 实测 SQLite 无法用 OR 组合的表达式条件匹配部分索引（查询计划为 SCAN），
# 故把判定固化成虚拟生成列，再在它上面建索引；判定口径与 unsettled_pound_orders() 一致。
_GENERATED_COLUMNS = [
    ("track_pound", "is_unsettled",
     "INTEGER GENERATED ALWAYS AS ("
     "CASE WHEN settle_weight IS NULL OR TRIM(settle_weight) = '' "
     "       OR total_deduct IS NULL OR TRIM(total_deduct) = '' "
     "       OR CAST(total_deduct AS REAL) <= 0 THEN 1 ELSE 0 END) VIRTUAL"),
]


# ---- 索引 ----
_INDEXES = {
    # sno 唯一：实测 171 条零空值零重复；部分索引跳过空串，避免历史脏数据卡住
    "uk_track_pound_sno": (
        "CREATE UNIQUE INDEX IF NOT EXISTS uk_track_pound_sno "
        "ON track_pound(sno) WHERE sno IS NOT NULL AND TRIM(sno) <> ''"
    ),
    # 未结算部分索引：基于生成列 is_unsettled，查询计划可真正命中
    "idx_track_pound_unsettled": (
        "CREATE INDEX IF NOT EXISTS idx_track_pound_unsettled "
        "ON track_pound(is_unsettled) WHERE is_unsettled = 1"
    ),
    # 拦截记录按单号反查（用户核对习惯：单号 + 车牌）
    "idx_skip_bill": (
        "CREATE INDEX IF NOT EXISTS idx_skip_bill "
        "ON sync_skip_log(bill_code, id)"
    ),
    # 跃迁事件按订单反查
    "idx_status_event_order": (
        "CREATE INDEX IF NOT EXISTS idx_status_event_order "
        "ON order_status_event(order_id, id)"
    ),
}


def ensure_table(conn, name):
    """建单张表（幂等）。

    运行时组件（sync_lock / common 的拦截记录）各自按需调用，
    即使还没跑过完整迁移也不会因为没有表而报错。

    并发建表要容错：两个进程同时发现表不存在、同时 CREATE 时，
    后到的那个在 Windows 上会拿到 "attempt to write a readonly database"。
    此时只要表已经被对方建好，就算成功。
    """
    try:
        conn.execute(_TABLES[name])
    except sqlite3.OperationalError:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()
        if not row:
            raise


def _add_column(conn, table, column, decl):
    """列不存在才加，返回 True 表示本次新增。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(%s)" % table)}
    if column in cols:
        return False
    conn.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, decl))
    return True


def _ensure_index(conn, name, ddl, marker=None):
    """确保索引存在且定义正确。

    同名但定义已变（缺 marker 标记）时先 DROP 再建，避免 IF NOT EXISTS
    把旧定义留在库里、看起来建了实际没生效。
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND name=?",
        (name,)).fetchone()
    if row and marker and marker not in (row[0] or ""):
        conn.execute("DROP INDEX %s" % name)
        conn.execute(ddl)
        return "重建"
    existed = row is not None
    conn.execute(ddl)
    return "已存在" if existed else "新建"


def _duplicate_sno(conn):
    """sno 重复组数。>0 时不能建唯一索引，必须先人工核对。"""
    row = conn.execute(
        "SELECT COUNT(*) FROM ("
        "  SELECT sno FROM track_pound "
        "   WHERE sno IS NOT NULL AND TRIM(sno) <> '' "
        "   GROUP BY sno HAVING COUNT(*) > 1)"
    ).fetchone()
    return row[0] if row else 0


def run(db_path=DB_PATH, dry_run=False):
    """执行迁移，返回 [(类别, 对象, 结果), ...]。dry_run=True 时结束回滚。"""
    actions = []
    conn = sqlite3.connect(db_path)
    conn.isolation_level = None          # 关掉自动事务，手动控制 BEGIN/COMMIT
    try:
        conn.execute("BEGIN")
        for name, ddl in _TABLES.items():
            existed = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                (name,)).fetchone()
            conn.execute(ddl)
            actions.append(("建表", name, "已存在" if existed else "新建"))

        for table, column, decl in _COLUMNS:
            added = _add_column(conn, table, column, decl)
            actions.append(("加列", "%s.%s" % (table, column),
                            "新增" if added else "已存在"))

        for table, column, decl in _GENERATED_COLUMNS:
            added = _add_column(conn, table, column, decl)
            actions.append(("生成列", "%s.%s" % (table, column),
                            "新增" if added else "已存在"))

        dup = _duplicate_sno(conn)
        if dup:
            raise RuntimeError(
                "track_pound.sno 存在 %d 组重复，无法建立唯一索引；"
                "请先按单号核对重复记录后再执行迁移" % dup)

        for name, ddl in _INDEXES.items():
            status = _ensure_index(conn, name, ddl,
                                   marker="is_unsettled" if "is_unsettled" in ddl else None)
            actions.append(("建索引", name, status))

        if dry_run:
            conn.execute("ROLLBACK")
            actions.append(("模式", "dry-run", "已回滚，未落盘"))
        else:
            conn.execute("COMMIT")
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()
    return actions


def main(argv):
    dry = "--dry-run" in argv
    actions = run(dry_run=dry)
    width = max(len(a[1]) for a in actions) + 2
    for kind, target, status in actions:
        print("%-6s%-*s%s" % (kind, width, target, status))
    changed = [a for a in actions if a[2] in ("新建", "新增")]
    print("\n本次变更 %d 项（已存在 / 回滚 不计）" % len(changed))


if __name__ == "__main__":
    main(sys.argv[1:])
