"""跨进程单写租约（S3.1）。

为什么需要它：`TaskRunner._executing` 只是「单进程内的一个布尔标志」。
用户习惯多开窗口 / 多个会话各跑一份服务，两个进程各持一把本地锁，
等于没有锁——同一笔磅单会被两条路径同时写。

本模块用 SQLite 表 `sync_lease` 做租约：
- 一行一个 scope（'pound_write' / 'order_write'），scope 是主键 → 天然互斥
- 抢锁用 `BEGIN IMMEDIATE` 开写事务后再查、再插，避免「查完再插」的竞态
- 租约带 TTL（默认 30 分钟）：进程崩溃不会永久占锁，过期自动可抢
- 抢占、续租、释放都以 `owner` 校验，不会误删别人的锁

用法：
    ok, holder = acquire("pound_write", owner, task_key="orders")
    if not ok:
        append_skip_record(reason="locked", covered_by=holder, ...)
        continue_without_writing()
    try:
        ...
    finally:
        release("pound_write", owner)
"""

import sqlite3
import time
from datetime import datetime, timedelta

from .common import DB_PATH
from .migrate_sync import ensure_table

SCOPE_POUND = "pound_write"
SCOPE_ORDER = "order_write"

LEASE_TTL = 30 * 60          # 秒；一轮抓取远小于 30 分钟，崩溃后最多占用半小时
_FMT = "%Y-%m-%d %H:%M:%S"


def _now():
    return datetime.now().strftime(_FMT)


def _deadline(ttl):
    return (datetime.now() + timedelta(seconds=ttl)).strftime(_FMT)


def _has_table(conn):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sync_lease'"
    ).fetchone() is not None


def _ensure_lease_table(conn):
    """首次使用时建表。

    两个进程同时首次运行会争建同一张表，Windows 上后到者拿到的错误是
    "attempt to write a readonly database" 而不是 locked，所以这里重试几次：
    只要对方把表建出来了就算成功。
    """
    for i in range(6):
        if _has_table(conn):
            return
        try:
            ensure_table(conn, "sync_lease")
            return
        except sqlite3.OperationalError:
            time.sleep(0.05 * (i + 1))
    ensure_table(conn, "sync_lease")        # 真建不出来就让错误冒出去


def _connect(db_path):
    """连库。

    稳态下不执行任何 DDL：抢锁本身就是要拿写锁，多余的 CREATE TABLE
    会额外争锁，把一个「抢不到」的场景变成报错。
    """
    conn = sqlite3.connect(db_path, timeout=15, isolation_level=None)
    if not _has_table(conn):
        _ensure_lease_table(conn)
    return conn


def acquire(scope, owner, task_key=None, ttl=LEASE_TTL, db_path=None):
    """尝试拿锁，返回 (是否拿到, 持有者)。

    拿到时持有者为自己的 owner；没拿到时是当前的持有者 owner。
    持有者可能形如 "busy:<原因>"，表示锁子系统本身出了状况（库被别的写事务
    长时间占用、首次并发送建表冲突等）——那种情况下本轮同样不该写库，
    所以统一按「没拿到锁」返回，由调用方记一条 locked 记录后跳过，
    不让一次锁故障把整个定时任务打挂。
    """
    try:
        return _acquire(scope, owner, task_key, ttl, db_path)
    except sqlite3.Error as e:
        return False, "busy:%s" % e


def _acquire(scope, owner, task_key, ttl, db_path):
    path = db_path or DB_PATH
    conn = _connect(path)
    try:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            return False, "busy"
        try:
            # 先清掉过期租约：崩溃的进程不该永久占锁
            conn.execute("DELETE FROM sync_lease WHERE scope=? AND expire_at <= ?",
                         (scope, _now()))
            row = conn.execute(
                "SELECT owner FROM sync_lease WHERE scope=?", (scope,)).fetchone()
            if row:
                conn.execute("ROLLBACK")
                return False, row[0]
            now = _now()
            conn.execute(
                "INSERT INTO sync_lease(scope, owner, task_key, acquired_at, "
                "heartbeat_at, expire_at) VALUES (?,?,?,?,?,?)",
                (scope, owner, task_key, now, now, _deadline(ttl)))
            conn.execute("COMMIT")
            return True, owner
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    finally:
        conn.close()


def renew(scope, owner, ttl=LEASE_TTL, db_path=None):
    """续租（长任务中途调用）。只有持有者本人能续，返回是否续成功。"""
    conn = _connect(db_path or DB_PATH)
    try:
        cur = conn.execute(
            "UPDATE sync_lease SET heartbeat_at=?, expire_at=? WHERE scope=? AND owner=?",
            (_now(), _deadline(ttl), scope, owner))
        return cur.rowcount == 1
    finally:
        conn.close()


def release(scope, owner, db_path=None):
    """释放锁。只有持有者本人能释放，返回是否真的删掉了。"""
    conn = _connect(db_path or DB_PATH)
    try:
        cur = conn.execute("DELETE FROM sync_lease WHERE scope=? AND owner=?",
                           (scope, owner))
        return cur.rowcount == 1
    finally:
        conn.close()


def holder(scope, db_path=None):
    """当前持有者信息 dict（含 expired 标记），无人持有返回 None。"""
    conn = _connect(db_path or DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        r = conn.execute("SELECT * FROM sync_lease WHERE scope=?", (scope,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["expired"] = (d.get("expire_at") or "") <= _now()
        return d
    finally:
        conn.close()


def make_owner(task_key="", session=""):
    """生成全局唯一的持有者标识：进程号 + 会话 + 任务，便于在日志里认人。"""
    import os
    return "%s-%s-%s" % (os.getpid(), session or "-", task_key or "-")
