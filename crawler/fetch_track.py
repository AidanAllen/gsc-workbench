"""抓取磅单（供货跟踪）数据 + 质检/过磅照片，纯接口，零浏览器。

磅单抓取核心逻辑在 gsc_login/track.py，本脚本负责「同步订单列表 + 遍历订单抓磅单」。

重点：抓「新增的已完成磅单」——先同步线上「已完成」列表到 orders 表，
再对比 track_pound 找出缺磅单的新订单，只抓这些（排除之前已抓过的）。

用法：
    python crawler/fetch_track.py               # 同步已完成列表 + 增量抓新增已完成磅单
    python crawler/fetch_track.py --group 进行中 # 同步进行中列表 + 增量抓磅单
    python crawler/fetch_track.py --no-sync     # 不同步列表，直接用本地 orders 增量抓
    python crawler/fetch_track.py --limit 5     # 只抓前5笔
    python crawler/fetch_track.py --no-images   # 只抓字段不抓照片
    python crawler/fetch_track.py --only-images # 只补照片（字段已入库的）
"""

import argparse
import os
import sqlite3
import sys
import time

# 允许从子目录直接运行：把项目根加入 sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gsc_login.common import (
    DB_PATH, GROUPS, init_orders_table, iter_order_pages, load_credentials, save_orders,
)
from gsc_login.http_sso import InspurSsoSession
from gsc_login import track as tk


def sync_group_orders(session, group):
    """同步线上某分组列表到 orders 表，返回 (入库条数, 新增条数)。"""
    conn = sqlite3.connect(DB_PATH)
    try:
        init_orders_table(conn)
        # 同步前该分组已有的 id，用于统计「新增」
        before = {r[0] for r in conn.execute(
            "SELECT id FROM orders WHERE group_name=?", (group,))}
        saved = new_count = 0
        for page in iter_order_pages(session, GROUPS[group]):
            saved += save_orders(conn, group, page)
            new_count += sum(1 for r in page
                             if (r.get("ID") or r.get("BILLCODE")) not in before)
    finally:
        conn.close()
    return saved, new_count


def get_orders(group_name="已完成", limit=None, skip_existing=True):
    """取指定分组的订单 (id, bill_code)，可选跳过已有磅单的。"""
    conn = sqlite3.connect(DB_PATH)
    sql = "SELECT id, bill_code FROM orders WHERE group_name=?"
    params = [group_name]
    if skip_existing:
        sql += " AND id NOT IN (SELECT order_id FROM track_pound)"
    sql += " ORDER BY created_time DESC"
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def get_orders_for_images(limit=None):
    """取所有已入库磅单（track_pound）的订单，用于补照片。"""
    conn = sqlite3.connect(DB_PATH)
    try:
        if limit:
            return conn.execute(
                "SELECT order_id, bill_code FROM track_pound "
                "ORDER BY fetched_at DESC LIMIT ?", (limit,)).fetchall()
        return conn.execute(
            "SELECT order_id, bill_code FROM track_pound ORDER BY fetched_at DESC").fetchall()
    finally:
        conn.close()


def fetch_images_only(session, orders):
    """对已入库磅单的订单补质检/过磅照片。"""
    ok = skip = img_total = 0
    for i, (oid, bill_code) in enumerate(orders, 1):
        try:
            iid = tk.query_inspection_id(session, oid)
            if not iid:
                skip += 1
                print(f"  [{i}/{len(orders)}] {bill_code} 无质检ID，跳过")
                continue
            n = tk.fetch_photos(session, iid, bill_code)
            tk.update_photo_count(oid, n)
            img_total += n
            ok += 1
            print(f"  [{i}/{len(orders)}] {bill_code} 照片 {n} 张")
        except Exception as e:
            skip += 1
            print(f"  [{i}/{len(orders)}] {bill_code} 出错({e})，跳过")
        time.sleep(0.3)
    print(f"\n完成！成功 {ok} 笔，跳过 {skip} 笔，共保存 {img_total} 张照片")
    return ok, skip, img_total


def fetch_pounds(session, orders, with_images=True):
    """抓取一批订单的磅单字段 + 照片。"""
    ok = skip = img_total = 0
    for i, (oid, bill_code) in enumerate(orders, 1):
        try:
            row, n, err = tk.fetch_order_track(session, oid, bill_code, with_images=with_images)
            if err:
                skip += 1
                print(f"  [{i}/{len(orders)}] {bill_code} {err}，跳过")
                continue
            img_total += n
            ok += 1
            print(f"  [{i}/{len(orders)}] {bill_code} 入库（流水号={row.get('SERIALNUMBER')}，"
                  f"毛重={row.get('SOURCEID_GROSSWEIGHT')}，净重={row.get('SOURCEID_NETWEIGHT')}，照片={n}张）")
        except Exception as e:
            skip += 1
            print(f"  [{i}/{len(orders)}] {bill_code} 出错({e})，跳过")
        time.sleep(0.3)
    print(f"\n完成！成功 {ok} 笔，跳过 {skip} 笔，共保存 {img_total} 张照片 → {DB_PATH}")
    return ok, skip, img_total


def main():
    parser = argparse.ArgumentParser(description="纯接口抓取磅单数据 + 质检/过磅照片（增量）")
    parser.add_argument("--group", choices=["已完成", "进行中"], default="已完成")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--full", action="store_true",
                        help="全量抓取：不排除已抓过的磅单，覆盖更新所有订单")
    parser.add_argument("--no-sync", action="store_true", help="不同步线上列表，直接用本地 orders")
    parser.add_argument("--no-images", action="store_true", help="只抓字段不抓照片")
    parser.add_argument("--only-images", action="store_true", help="只抓照片（字段已入库的）")
    args = parser.parse_args()

    u, p = load_credentials()
    if not u or not p:
        print("请在 .env 填写 INSPUR_USERNAME / INSPUR_PASSWORD")
        raise SystemExit(1)

    sso = InspurSsoSession(u, p)
    print("SSO 登录…")
    if not sso.login():
        print("登录失败")
        raise SystemExit(1)

    tk.init_track_table()

    # 只补照片模式：不涉及订单同步
    if args.only_images:
        orders = get_orders_for_images(args.limit)
        print(f"共 {len(orders)} 笔待补照片，开始…")
        fetch_images_only(sso.gsc, orders)
        return

    # 1. 同步线上列表（识别新增的已完成订单）
    if not args.no_sync:
        print(f"\n同步线上「{args.group}」订单列表…")
        total, new_count = sync_group_orders(sso.gsc, args.group)
        print(f"  线上 {total} 笔，本次新增 {new_count} 笔")

    # 2. 抓磅单：默认增量（排除 track_pound 已存在的），--full 时全量覆盖
    orders = get_orders(args.group, args.limit, skip_existing=not args.full)
    label = "全量抓取（覆盖更新）" if args.full else "缺磅单的（新增，待抓）"
    print(f"\n「{args.group}」订单{label}：{len(orders)} 笔")
    if not orders:
        print("  无磅单需要抓取。")
        return
    fetch_pounds(sso.gsc, orders, with_images=not args.no_images)


if __name__ == "__main__":
    main()
