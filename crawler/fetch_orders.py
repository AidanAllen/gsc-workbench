"""抓取 GSC 预约单列表数据（浪潮 InspurId SSO 登录，纯接口，零浏览器）。

流程：
1. 用 .env 里的浪潮账号密码走 CAS SSO 登录（http_sso.InspurSsoSession）
2. 拿到 GSC 会话 Cookie（caf_web_session）
3. 调公共的翻页函数拉 getListPage 数据入库

用法：
    python crawler/fetch_orders.py                 # 全量（进行中+已完成）
    python crawler/fetch_orders.py --group 进行中   # 只抓指定分组
    python crawler/fetch_orders.py --login-only    # 只测登录
"""

import argparse
import os
import sqlite3
import sys

# 允许从子目录直接运行：把项目根加入 sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gsc_login.common import (
    DB_PATH, GROUPS, init_orders_table, iter_order_pages, load_credentials, save_orders,
)
from gsc_login.http_sso import InspurSsoSession


def main():
    parser = argparse.ArgumentParser(description="纯 requests(SSO) 抓取 GSC 预约单")
    parser.add_argument("--group", choices=list(GROUPS.keys()), default=None)
    parser.add_argument("--login-only", action="store_true")
    args = parser.parse_args()

    u, p = load_credentials()
    if not u or not p:
        print("请在 .env 填写 INSPUR_USERNAME / INSPUR_PASSWORD")
        raise SystemExit(1)

    sso = InspurSsoSession(u, p)
    print("开始浪潮 SSO 登录…")
    if not sso.login():
        print("登录失败")
        raise SystemExit(1)
    print(f"登录成功，会话 Cookie: {list(sso.cookies_dict().keys())}")

    if args.login_only:
        print("登录测试通过。")
        return

    conn = sqlite3.connect(DB_PATH)
    init_orders_table(conn)
    groups = GROUPS if args.group is None else {args.group: GROUPS[args.group]}
    total_saved = 0
    try:
        for group, status_values in groups.items():
            print(f"\n抓取「{group}」…")
            saved = 0
            for page_no, page in enumerate(iter_order_pages(sso.gsc, status_values), 1):
                saved += save_orders(conn, group, page)
                print(f"  第 {page_no} 页：{len(page)} 条，累计入库 {saved}")
            total_saved += saved
            print(f"  「{group}」入库 {saved} 条")
    finally:
        conn.close()

    print(f"\n完成！共入库 {total_saved} 条 → {DB_PATH}")


if __name__ == "__main__":
    main()
