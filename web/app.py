"""统一 Web 服务入口：预约单 / 定时任务 / 接口测试 三个面板，单端口。

路由（业务逻辑见同目录的 *_service.py，这里只做分发）：
- GET  /、/orders、/scheduler、/test      页面
- GET  /common.css                      四页共用样式
- GET  /photos/<订单号>/[license/]<文件名>  照片
- GET  /api/orders                        预约单列表（分页 + 分组角标）
- GET  /api/order/<id>                    预约单详情（含驾驶证照片）
- GET  /api/track/<id>                    供货跟踪（电子磅单）
- GET  /api/export                        按筛选导出 Excel（format=duizhang|settlement）
- GET  /api/tasks、/api/tasks/logs        定时任务状态与日志
- POST /api/tasks/start|stop|run_once|cron|logs/clear
- GET  /api/scheduler_stats               数据量统计
- GET  /api/status；POST /api/probe、/api/refresh   会话状态/接口探测/重登

用法：
    python web/app.py              # 默认 127.0.0.1:8788
    python web/app.py --port 9000
"""

import argparse
import os
import sys
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

# 允许从子目录直接运行：把项目根加入 sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 日志统一为 UTF-8：start.bat 用 >> 重定向 stdout，Windows 默认按系统代码页（GBK）
# 编码，会和任务日志（UTF-8）混在同一个文件里造成部分行乱码。此处显式指定。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from gsc_login import config, export_excel
from gsc_login.common import (
    clear_task_logs, db_stats, get_order, get_task_logs_page,
    latest_receipts, load_task_state, query_skip_records, save_task_state,
    skip_summary,
)
from gsc_login.http_utils import BaseHandler, serve_photo
from web import orders_service, scheduler_service, session_service

_WEB_DIR = os.path.dirname(os.path.abspath(__file__))
PAGES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/orders": "orders_page.html",
    "/scheduler": "scheduler_page.html",
    "/test": "test_page.html",
}
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# 查询串参数 -> 列表/导出函数的参数名
_FILTER_KEYS = {"group": "group", "keyword": "keyword", "status": "status",
                "enterDateStart": "enter_date_start", "enterDateEnd": "enter_date_end",
                "productType": "product_type"}


def _filters(qs):
    """列表与导出共用的筛选参数（空串视为未筛选）。"""
    f = {param: qs.get(key, [""])[0] or None for key, param in _FILTER_KEYS.items()}
    # 兼容旧链接里的单一 enterDate：等价于当天（起止相同）
    legacy = qs.get("enterDate", [""])[0] or None
    if legacy and not f["enter_date_start"] and not f["enter_date_end"]:
        f["enter_date_start"] = f["enter_date_end"] = legacy
    return f


class Handler(BaseHandler):

    # ==================== GET ====================
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if len(path) > 1:
            path = path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        if page := PAGES.get(path):
            self._send_html(os.path.join(_WEB_DIR, page))
            return
        # 四个页面共用的样式表（以出货跟踪页为基准）
        if path == "/common.css":
            self._send_file(os.path.join(_WEB_DIR, "common.css"), "text/css; charset=utf-8")
            return
        if serve_photo(self, config.IMAGE_DIR, path):
            return

        if path == "/api/orders":
            page = int(qs.get("page", ["1"])[0])
            pagesize = int(qs.get("pagesize", ["20"])[0])
            result = orders_service.query_orders_page(page=page, pagesize=pagesize, **_filters(qs))
            result.update(page=page, pagesize=pagesize)
            self._send(result)
            return

        if path == "/api/export":
            fmt = qs.get("format", ["duizhang"])[0]
            try:
                build = (export_excel.export_settlement if fmt == "settlement"
                         else export_excel.export)
                buf, filename, count = build(**_filters(qs))
            except Exception as e:
                self._send({"error": f"导出失败：{e}"}, 500)
                return
            print(f"[export] {filename} rows={count}", flush=True)
            self._send_bytes(buf.getvalue(), filename, XLSX_TYPE)
            return

        if path.startswith("/api/order/"):
            row = get_order(path.rsplit("/", 1)[-1])
            if not row:
                self._send({"error": "not found"}, 404)
                return
            # 驾驶证照片：抓取时按订单号存在 images/<订单号>/license/
            row["photos"] = orders_service.list_photos(row["_raw"].get("BILLCODE", ""), "license")
            self._send({"row": row})
            return

        if path.startswith("/api/track/"):
            order = get_order(path.rsplit("/", 1)[-1])
            if not order:
                self._send({"error": "not found"}, 404)
                return
            self._send(orders_service.build_track(order))
            return

        if path == "/api/tasks":
            # 已并入统一同步的旧任务（orders / completed）不进面板：
            # 后端仍保留别名对象，旧链接调用 start/stop 时还能给出「已合并」的明确提示，
            # 但控制面板上只该出现真正会跑的任务。
            self._send({k: t.snapshot() for k, t in scheduler_service.TASKS.items()
                        if not t.deprecated})
            return

        if path == "/api/tasks/logs":
            try:
                page = int(qs.get("page", ["1"])[0])
                pagesize = int(qs.get("pagesize", ["50"])[0])
            except ValueError:
                page, pagesize = 1, 50
            self._send(get_task_logs_page(qs.get("task", [""])[0], page, pagesize))
            return

        if path == "/api/tasks/receipt":
            # 每轮回执：前端任务卡顶部的「上一轮」条，证明任务真跑过、跑了多少
            try:
                limit = int(qs.get("limit", ["5"])[0])
            except ValueError:
                limit = 5
            task = qs.get("task", [""])[0] or None
            self._send({"receipts": latest_receipts(task, limit=max(1, min(limit, 50)))})
            return

        if path == "/api/tasks/skips":
            # 被拦截 / 被跳过的变更：默认只看最近 24 小时，且默认只列还挂着的
            try:
                hours = int(qs.get("hours", ["24"])[0])
                limit = int(qs.get("limit", ["20"])[0])
            except ValueError:
                hours, limit = 24, 20
            status = qs.get("status", [""])[0] or "pending"
            # 展示口径：只看还挂着的 pending、排除已隐藏单、按单号去重，
            # 与前端横幅「按单号去重」的明细保持一致；covered / 隐藏单不再混进数字。
            hours = max(1, min(hours, 24 * 30))
            self._send({
                "summary": skip_summary(since_hours=hours, final_status=status,
                                        exclude_hidden=True, distinct_by_bill=True),
                "records": query_skip_records(
                    limit=max(1, min(limit, 200)),
                    final_status=status, exclude_hidden=True),
            })
            return

        if path == "/api/scheduler_stats":
            self._send(db_stats())
            return

        if path == "/api/status":
            try:
                st = session_service.get_state_with_cache(session_service.get_session())
            except RuntimeError as e:
                self._send({"error": str(e)}, 500)
                return
            self._send({
                "session": {"valid": st["valid"], "session_id": st["session_id"]},
                "user": st.get("user"),
                "cached": st.get("cached", False),
                "session_changed": st.get("session_changed", False),
            })
            return

        self._send({"error": "not found"}, 404)

    # ==================== POST ====================
    def do_POST(self):
        path = urlparse(self.path).path.rstrip("/")
        req = self._read_body()

        if path.startswith("/api/tasks/"):
            if path == "/api/tasks/logs/clear":
                clear_task_logs(req.get("task") or None)
                self._send({"ok": True, "message": "日志已清空"})
                return
            task = scheduler_service.TASKS.get(req.get("task", ""))
            if not task:
                self._send({"error": "未知任务"}, 400)
                return
            if path == "/api/tasks/cron":
                expr = (req.get("cron") or "").strip()
                if not expr:
                    self._send({"error": "cron 表达式不能为空"}, 400)
                    return
                ok, msg = task.set_cron(expr)
            else:
                action = {"/api/tasks/start": task.start,
                         "/api/tasks/stop": task.stop,
                         "/api/tasks/run_once": task.run_once_now}.get(path)
                if action is None:
                    self._send({"error": "not found"}, 404)
                    return
                ok, msg = action()
            self._send({"ok": ok, "message": msg})
            return

        if path == "/api/probe":
            target = req.get("url", "")
            if not target.startswith("/"):
                self._send({"error": "url 需以 / 开头"}, 400)
                return
            try:
                sso = session_service.get_session()
                r = sso.gsc.get(config.BASE_URL + target,
                                headers={"Accept": "application/json"}, timeout=20)
                try:
                    body = r.json()
                except Exception:
                    body = r.text[:2000]
                self._send({"status": r.status_code, "body": body})
            except Exception as e:
                self._send({"error": str(e)}, 500)
            return

        if path == "/api/refresh":
            try:
                self._send(session_service.refresh_session(
                    session_service.get_session(), force=bool(req.get("force"))))
            except Exception as e:
                self._send({"ok": False, "error": str(e)}, 500)
            return

        self._send({"error": "not found"}, 404)


def restore_tasks():
    """启动时恢复定时任务：重启前在运行的会自动重新拉起，不必手动点。"""
    # 升级到「统一同步」的第一次启动：继承旧「进行中订单刷新」的 cron 与运行开关，
    # 否则用户升级完发现任务没在跑，还得手动点一次。
    try:
        if not load_task_state("sync"):
            legacy = load_task_state("orders")
            if legacy:
                save_task_state("sync", legacy.get("cron") or "0 8-23 * * *",
                                bool(legacy.get("active")))
                print("[启动] 已把旧「进行中订单刷新」的 cron 与开关迁移到「统一同步」")
    except Exception as e:
        print(f"[启动] 迁移旧任务状态失败：{e}")

    for t in scheduler_service.TASKS.values():
        if t.deprecated:
            continue                  # 旧别名只用于兼容调用，不参与启动恢复
        try:
            state = t.restore_state()
        except Exception as e:
            print(f"[启动] 恢复任务「{t.name}」失败：{e}")
            continue
        if state == "resumed":
            print(f"[启动] 已自动恢复定时任务「{t.name}」（cron={t.cron}）")
        elif state == "stopped":
            print(f"[启动] 定时任务「{t.name}」上次为停止状态，保持停止")
        elif state == "deprecated":
            print(f"[启动] 定时任务「{t.name}」已并入统一同步，不再自动启动")


class Server(ThreadingHTTPServer):
    # Windows 上默认的 allow_reuse_address 会让第二个进程也「绑定成功」，
    # 结果两个服务同时监听同一端口、定时任务跑两遍。关掉它，端口被占时直接失败。
    allow_reuse_address = False
    daemon_threads = True


def main():
    parser = argparse.ArgumentParser(description="统一 Web 服务（预约单 + 定时任务 + 接口测试）")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--no-restore-tasks", action="store_true",
                        help="启动时不自动恢复上次在运行的定时任务")
    args = parser.parse_args()
    # 多线程：每个请求一个线程，单个慢请求（导出、探测 GSC）不会卡住页面轮询
    try:
        server = Server(("127.0.0.1", args.port), Handler)   # 先绑端口，失败就不恢复任务
    except OSError as e:
        print(f"[启动失败] 端口 {args.port} 已被占用（服务可能已在运行），本次不启动：{e}")
        raise SystemExit(1)
    print(f"统一服务已启动：http://127.0.0.1:{args.port}")
    print("包含：木片预约 / 定时任务 / 接口测试 三个面板，左侧 tab 切换。")
    if not args.no_restore_tasks:
        restore_tasks()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
