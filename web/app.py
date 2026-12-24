"""统一 Web 服务入口：预约单 / 定时任务 / 接口测试 三个面板，单端口。

路由（业务逻辑见同目录的 *_service.py，这里只做分发）：
- GET  /、/orders、/reconcile、/scheduler、/test、/config、/users  页面
- GET  /common.css                      四页共用样式
- GET  /photos/<订单号>/[license/]<文件名>  照片
- GET  /api/orders                        预约单列表（分页 + 分组角标）
- GET  /api/order/<id>                    预约单详情（含驾驶证照片）
- GET  /api/track/<id>                    供货跟踪（电子磅单）
- GET  /api/export                        按筛选导出 Excel（format=duizhang|settlement）
- GET  /api/reconcile/logs|marks          完成对账：导出日志 / 已对账日期
- POST /api/reconcile/mark                标记 / 取消已对账日期范围（上下游同时）
- GET  /api/tasks、/api/tasks/logs        定时任务状态与日志
- POST /api/tasks/start|stop|run_once|cron|logs/clear
- GET  /api/scheduler_stats               数据量统计
- GET  /api/status；POST /api/probe、/api/refresh   会话状态/接口探测/重登

用法：
    python web/app.py              # 默认 127.0.0.1:8788
    python web/app.py --port 9000
    python web/app.py --host 0.0.0.0   # 容器 / 反代同网段时开放监听（默认仍只监听本机）
"""

import argparse
import json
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

from gsc_core import config, export_excel
from gsc_core.common import (
    clear_task_logs, db_stats, delete_supplier, get_order, get_task_logs_page,
    latest_receipts, list_suppliers, list_supply_types, load_task_state,
    query_skip_records, save_supplier, save_supply_type, save_task_state,
    skip_summary,
)
from gsc_core.http_utils import BaseHandler, serve_photo
from web import (
    auth_service, orders_service, reconcile_service, scheduler_service, session_service,
)

_WEB_DIR = os.path.dirname(os.path.abspath(__file__))
PAGES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/orders": "orders_page.html",
    "/reconcile": "reconcile_page.html",
    "/scheduler": "scheduler_page.html",
    "/test": "test_page.html",
    "/config": "config_page.html",
    "/users": "users_page.html",
    "/login": "login.html",
}

# 普通用户（非管理员）可访问：木片预约、完成对账页面及其数据接口
_USER_PAGES = {"/", "/orders", "/reconcile"}
_USER_API_PREFIXES = (
    "/api/orders", "/api/order/", "/api/track/", "/api/export", "/api/status",
    "/api/reconcile",
)
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# 查询串参数 -> 列表/导出函数的参数名
_FILTER_KEYS = {"group": "group", "keyword": "keyword", "status": "status",
                "enterDateStart": "enter_date_start", "enterDateEnd": "enter_date_end",
                "productType": "product_type", "dateType": "date_type"}


def _html_escape(s):
    """HTML 转义，防止公司名等动态值注入 HTML 时引入 XSS。"""
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;"))


def _filters(qs):
    """列表与导出共用的筛选参数（空串视为未筛选）。"""
    f = {param: qs.get(key, [""])[0] or None for key, param in _FILTER_KEYS.items()}
    # 兼容旧链接里的单一 enterDate：等价于当天（起止相同）
    legacy = qs.get("enterDate", [""])[0] or None
    if legacy and not f["enter_date_start"] and not f["enter_date_end"]:
        f["enter_date_start"] = f["enter_date_end"] = legacy
    return f


class Handler(BaseHandler):

    # ==================== 鉴权 ====================
    def _headers(self):
        """http.server 的 headers 为大小写不敏感映射，统一转小写键方便查找。"""
        return {k.lower(): v for k, v in self.headers.items()}

    def _client_addr(self):
        return (self.client_address[0] if self.client_address else "127.0.0.1")

    def _require_auth(self, path):
        """业务页面 / 接口 / 照片均需登录。返回 (放行 True, 会话 dict or None)。

        - 放行登录页自身资源与 /api/auth/* 认证接口。
        - 未登录访问页面 -> 302 跳登录页；未登录访问接口 -> 401 JSON。
        - IP 变化 / 会话过期 -> 视为掉线，同样要求重登。
        """
        if auth_service.is_public_path(path):
            return True, None

        headers = self._headers()
        token = auth_service.extract_token(headers)
        sess = auth_service.validate_session(token, self._client_addr(), headers)

        if sess is None:
            # 带上失效原因：被挤下线 / 被踢 / IP 变化 / 过期，前端据此给出准确提示
            reason = auth_service.end_reason(token)
            if self._is_api(path):
                self._send({"error": "unauthorized", "reason": reason,
                            "redirect": "/login"}, 401)
            else:
                self.send_response(302)
                self.send_header("Location", "/login" + (f"?reason={reason}" if reason else ""))
                self.send_header("Content-Length", "0")
                self.end_headers()
            return False, None
        return True, sess

    def _is_api(self, path):
        return path.startswith("/api/") or path.startswith("/photos/")

    def _check_permission(self, path, sess):
        """角色鉴权：管理员放行全部；普通用户仅木片预约页面与数据接口。

        管理页面越权 -> 302 回木片预约；管理接口越权 -> 403 JSON。
        """
        # 公开路径（登录页、/api/auth/*）不参与角色校验，否则未登录访问 /login
        # 会被当作普通用户重定向 /orders，而 /orders 又要求登录跳回 /login，形成死循环。
        if auth_service.is_public_path(path):
            return True
        if auth_service.is_admin((sess or {}).get("username")):
            return True
        if path == "/common.css" or path.startswith("/photos/"):
            return True
        if path in _USER_PAGES or any(path.startswith(p) for p in _USER_API_PREFIXES):
            return True
        if self._is_api(path):
            self._send({"error": "forbidden", "message": "仅管理员可访问"}, 403)
        else:
            self.send_response(302)
            self.send_header("Location", "/orders")
            self.send_header("Content-Length", "0")
            self.end_headers()
        return False

    def _send_index(self, html_path, role="admin", nickname=""):
        """发送工作台外壳 index.html，并注入公司名。

        公司名由后端直接写进 HTML（org-name 占位与 top 相关占位），
        不依赖浏览器 localStorage；隐私模式 / iframe 沙箱下也能稳定显示、零闪烁。
        """
        try:
            org = session_service.cached_org_name() or "GSC 工作台"
        except Exception:
            org = "GSC 工作台"
        with open(html_path, "rb") as fp:
            data = fp.read().decode("utf-8")
        # 占位替换：把左侧 org-name 的初始文案换成公司名
        data = data.replace(
            '<div class="foot" id="org-name">GSC 工作台</div>',
            '<div class="foot" id="org-name">%s</div>' % _html_escape(org),
        )
        # 注入角色与昵称，前端首帧即显示、无需等异步接口（避免头像/昵称闪烁）
        data = data.replace(
            "<body>",
            '<body data-role="%s" data-nickname="%s">' % (
                _html_escape(role), _html_escape(nickname)), 1)
        body = data.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ==================== 认证接口 ====================
    def _handle_auth_get(self, path):
        if path == "/api/auth/whoami":
            headers = self._headers()
            token = auth_service.extract_token(headers)
            sess = auth_service.validate_session(token, self._client_addr(), headers)
            if sess is None:
                self._send({"ok": False, "reason": auth_service.end_reason(token)})
            else:
                profile = auth_service.get_profile(sess.get("username")) or {}
                self._send({"ok": True, "username": sess.get("username"),
                            "nickname": profile.get("nickname") or sess.get("username"),
                            "role": sess.get("role") or "user"})
            return True
        if path == "/api/auth/pubkey":
            # 前端登录前取 RSA 公钥，用于加密密码（免鉴权）
            self._send({"ok": True, "pubkey": auth_service.get_rsa_public_key_pem()})
            return True
        return False

    def _handle_diag(self, path):
        """反向代理头透传诊断接口（仅管理员可见，只读）。

        返回后端实际收到的客户端地址与反代透传头，用于排查 1Panel/Nginx 是否
        正确透传 X-Forwarded-For / X-Real-IP / X-Forwarded-Proto。
        若 X-Forwarded-For 缺失或一直是 127.0.0.1，说明反代头没配好，IP 绑定会失效。
        """
        if path != "/api/diag/headers":
            return False
        headers = self._headers()
        token = auth_service.extract_token(headers)
        sess = auth_service.validate_session(token, self._client_addr(), headers)
        if sess is None or not auth_service.is_admin((sess or {}).get("username")):
            self._send({"error": "forbidden", "message": "仅管理员可访问"}, 403)
            return True
        self._send({
            "client_addr": self._client_addr(),
            "resolved_client_ip": auth_service._client_ip(self._client_addr(), headers),
            "x_forwarded_for": headers.get("x-forwarded-for"),
            "x_real_ip": headers.get("x-real-ip"),
            "x_forwarded_proto": headers.get("x-forwarded-proto"),
            "host": headers.get("host"),
            "is_https": auth_service.is_https_request(headers),
        })
        return True

    def _handle_auth_post(self, path, req):
        if path == "/api/auth/login":
            username = req.get("username", "")
            remember = bool(req.get("remember"))
            # 密码传输加密：优先取加密密文，兼容旧前端明文
            password = auth_service.decrypt_password(req.get("password_enc", ""))
            if not password:
                password = req.get("password", "")
            client_ip = auth_service._client_ip(self._client_addr(), self._headers())
            # 暴力破解防护：锁定期间直接拒绝，不校验密码（避免时序探测）
            allowed, left = auth_service.check_login_allowed(client_ip, username)
            if not allowed:
                self._send({"ok": False, "error": f"尝试过于频繁，请 {left // 60 + 1} 分钟后再试"},
                           429)
                return True
            if auth_service.verify_login(username, password):
                auth_service.record_login_result(client_ip, username, True)
                token = auth_service.create_session(username, client_ip, remember)
                secure = auth_service.is_https_request(self._headers())
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Set-Cookie",
                                 auth_service.auth_cookie_header(token, remember, secure))
                body = json.dumps({"ok": True, "username": username}).encode("utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                auth_service.record_login_result(client_ip, username, False)
                self._send({"ok": False, "error": "账号或密码错误"}, 401)
            return True

        if path == "/api/auth/logout":
            headers = self._headers()
            token = auth_service.extract_token(headers)
            auth_service.revoke_session(token)
            secure = auth_service.is_https_request(headers)
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Set-Cookie", auth_service.clear_cookie_header(secure))
            body = json.dumps({"ok": True}).encode("utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return True

        if path == "/api/auth/password":
            headers = self._headers()
            token = auth_service.extract_token(headers)
            sess = auth_service.validate_session(token, self._client_addr(), headers)
            if sess is None:
                self._send({"ok": False, "message": "请先登录后再修改密码"}, 401)
                return True
            # 敏感写接口限流：防止已登录会话被用于爆破旧密码
            rkey = f"{self._client_addr()}:{sess.get('username')}"
            ok, left = auth_service.sensitive_rate_limit(rkey)
            if not ok:
                self._send({"ok": False, "message": f"操作过于频繁，请 {left} 秒后再试"}, 429)
                return True
            # 只按会话身份改自己的密码，忽略请求里的 username，防越权
            ok, msg = auth_service.change_password(
                sess.get("username"), req.get("oldPassword", ""), req.get("newPassword", ""))
            self._send({"ok": ok, "message": msg}, 200 if ok else 400)
            return True

        if path == "/api/auth/profile":
            headers = self._headers()
            token = auth_service.extract_token(headers)
            sess = auth_service.validate_session(token, self._client_addr(), headers)
            if sess is None:
                self._send({"ok": False, "message": "未登录或会话已失效"}, 401)
                return True
            ok, msg = auth_service.update_nickname(sess.get("username"), req.get("nickname"))
            self._send({"ok": ok, "message": msg}, 200 if ok else 400)
            return True
        return False

    # ==================== GET ====================
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if len(path) > 1:
            path = path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        # 认证接口优先（免鉴权）
        if self._handle_auth_get(path):
            return

        # 反代头诊断接口（接口内部自行校验管理员）
        if self._handle_diag(path):
            return

        # 统一鉴权拦截 + 角色权限校验
        allow, sess = self._require_auth(path)
        if not allow:
            return
        if not self._check_permission(path, sess):
            return

        if page := PAGES.get(path):
            # index.html（工作台外壳）：公司名由后端直接渲染进 HTML 占位，
            # 不依赖浏览器 localStorage（隐私模式/iframe 沙箱下不可用会导致闪烁）。
            # 用 cached_org_name 纯读缓存/库、不触发网络，公司名空白时回退占位。
            html_path = os.path.join(_WEB_DIR, page)
            if path == "/":
                profile = auth_service.get_profile((sess or {}).get("username")) or {}
                self._send_index(html_path, (sess or {}).get("role") or "user",
                                 profile.get("nickname") or "")
            else:
                self._send_html(html_path)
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
            result = orders_service.query_orders_page(
                page=page, pagesize=pagesize,
                reconciled=qs.get("reconciled", [""])[0] or None,
                **_filters(qs))
            result.update(page=page, pagesize=pagesize)
            self._send(result)
            return

        if path == "/api/export":
            fmt = qs.get("format", ["duizhang"])[0]
            try:
                # 甲方公司名从 GSC 会话动态获取（user.name 才是公司名，orgName 是组织类型）。
                try:
                    st = session_service.get_state_with_cache(
                        session_service.get_session())
                    org = (st.get("user") or {}).get("name")
                except Exception:
                    org = None
                org = org or session_service.cached_org_name()
                export_excel.set_company_name(org)

                # 结算单：按选中的上游供应商决定乙方名、简称、单价减价与合同编号。
                party_b, party_short, price_adjust, contract_no = None, None, None, None
                period_no = None
                if fmt == "settlement" and qs.get("supplierId"):
                    try:
                        sid = int(qs.get("supplierId", [""])[0])
                        supplier = next((s for s in list_suppliers()
                                         if s["id"] == sid), None)
                        if supplier:
                            party_b = supplier["company_name"]
                            # 文件名供方段优先用配置的「简称」，未填回退公司全称
                            party_short = supplier.get("short_name") or party_b
                            price_adjust = supplier["price_adjust"]
                            contract_no = supplier.get("contract_no")
                    except (TypeError, ValueError):
                        pass
                build = (export_excel.export_settlement if fmt == "settlement"
                         else export_excel.export)
                if fmt == "settlement":
                    # 第几期由导出弹窗填写（periodNo），非法值回退 1
                    try:
                        period_no = int(qs.get("periodNo", ["1"])[0])
                    except (TypeError, ValueError):
                        period_no = 1
                    buf, filename, count = build(**_filters(qs), party_b=party_b,
                                                 party_short=party_short,
                                                 price_adjust=price_adjust,
                                                 contract_no=contract_no,
                                                 period_no=period_no)
                else:
                    buf, filename, count = build(**_filters(qs))
            except Exception as e:
                self._send({"error": f"导出失败：{e}"}, 500)
                return
            print(f"[export] {filename} rows={count}", flush=True)
            # 无数据时不下发空 Excel，直接提示，避免导出空表给用户造成困惑
            if count <= 0:
                self._send({"error": "没有获取到数据，请检查筛选条件后重试。"}, 200)
                return
            # 对账留痕：记录谁在什么时候导出了什么范围的上游 / 下游对账单。
            # 日志失败不能影响导出本身，异常仅打印。
            try:
                username = (sess or {}).get("username") or ""
                profile = auth_service.get_profile(username) or {}
                reconcile_service.record_export(
                    username, profile.get("nickname") or "",
                    "upstream" if fmt == "settlement" else "downstream",
                    _filters(qs),
                    supplier_name=party_b or "",
                    period_no=period_no if fmt == "settlement" else None,
                    filename=filename, row_count=count)
            except Exception as e:
                print(f"[reconcile] 记录导出日志失败：{e}", flush=True)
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

        if path == "/api/reconcile/logs":
            # 完成对账：导出日志（谁 / 何时 / 哪类 / 什么范围）
            try:
                page = int(qs.get("page", ["1"])[0])
                pagesize = int(qs.get("pagesize", ["10"])[0])
            except ValueError:
                page, pagesize = 1, 10
            result = reconcile_service.get_logs(
                page=page, pagesize=pagesize,
                direction=qs.get("direction", [""])[0] or None,
                keyword=qs.get("keyword", [""])[0] or None)
            if result.get("error"):
                self._send({"error": result["error"]}, 400)
                return
            self._send(result)
            return

        if path == "/api/reconcile/marks":
            # 完成对账：已对账日期（逐日标记 + 天数汇总，上下游不区分）
            self._send(reconcile_service.get_marks())
            return

        if path == "/api/scheduler_stats":
            self._send(db_stats())
            return

        if path == "/api/export/suppliers":
            # 导出弹窗专用：普通用户也需要选供应商导出对账单，但 /api/suppliers
            # 是管理员接口。此路径落在 /api/export 白名单内，只暴露导出所需字段。
            self._send({"suppliers": [
                {k: s[k] for k in ("id", "company_name", "short_name", "supply_type",
                                   "price_adjust", "contract_no")}
                for s in list_suppliers()
            ]})
            return

        if path == "/api/suppliers":
            self._send({"suppliers": list_suppliers(),
                        "types": list_supply_types()})
            return

        if path == "/api/users":
            self._send({"users": auth_service.list_users(),
                        "sessions": auth_service.list_active_sessions(),
                        "current": (sess or {}).get("username"),
                        # 当前会话的 sid：前端据此只锁定「本机」那一条，同账号其他设备仍可踢
                        "current_sid": auth_service.session_sid(
                            auth_service.extract_token(self._headers()))})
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

        # 认证接口优先（免鉴权）
        if self._handle_auth_post(path, req):
            return

        # 统一鉴权拦截 + 角色权限校验（写操作均为管理员操作）
        allow, sess = self._require_auth(path)
        if not allow:
            return
        if not self._check_permission(path, sess):
            return

        current_user = (sess or {}).get("username")

        # ---- 用户管理（普通用户已被 _check_permission 拦截）----
        # 敏感写接口统一限流，防止已登录管理员会话被滥用高频写入
        def _throttle():
            rkey = f"{self._client_addr()}:{current_user}"
            ok, left = auth_service.sensitive_rate_limit(rkey)
            if not ok:
                self._send({"ok": False, "message": f"操作过于频繁，请 {left} 秒后再试"}, 429)
            return ok

        if path == "/api/users/create":
            if not _throttle():
                return
            ok, msg = auth_service.create_user(req.get("username"), req.get("password"),
                                               req.get("role", "user"), req.get("nickname"))
            self._send({"ok": ok, "message": msg}, 200 if ok else 400)
            return

        if path == "/api/users/delete":
            ok, msg = auth_service.delete_user(req.get("username"), current_user)
            self._send({"ok": ok, "message": msg}, 200 if ok else 400)
            return

        if path == "/api/users/role":
            ok, msg = auth_service.set_user_role(req.get("username"), req.get("role"),
                                                 current_user)
            self._send({"ok": ok, "message": msg}, 200 if ok else 400)
            return

        if path == "/api/users/update":
            if not _throttle():
                return
            ok, msg = auth_service.update_user(
                req.get("username"), req.get("password"), req.get("role"), current_user)
            self._send({"ok": ok, "message": msg}, 200 if ok else 400)
            return

        if path == "/api/users/password":
            if not _throttle():
                return
            ok, msg = auth_service.reset_password(req.get("username"), req.get("password"))
            self._send({"ok": ok, "message": msg}, 200 if ok else 400)
            return

        if path == "/api/users/kick":
            # 强制下线：sid 为空 -> 踢该用户全部会话；sid 指定 -> 只踢那一台设备。
            # 允许踢「自己账号在别处的登录」（多端场景常见），但当前这台会话不可踢。
            target = (req.get("username") or "").strip()
            sid = (req.get("sid") or "").strip()
            if not target:
                self._send({"ok": False, "message": "缺少目标用户"}, 400)
                return
            current_sid = auth_service.session_sid(
                auth_service.extract_token(self._headers()))
            if not sid:
                # 整账号踢出会连当前设备一起下线，故仅允许踢别人
                if target == current_user:
                    self._send({"ok": False,
                                "message": "不能踢出当前登录账号；如需下线自己的其他设备，请点该会话的「踢出」"}, 400)
                    return
                if auth_service.is_admin(target) and auth_service.count_admins() <= 1:
                    self._send({"ok": False, "message": "不能踢出最后一个管理员"}, 400)
                    return
            else:
                # 指定单条会话：踢到自己当前这条会把自己搞下线，其它都放行
                if target == current_user and sid == current_sid:
                    self._send({"ok": False, "message": "不能踢出当前会话"}, 400)
                    return
            n = auth_service.kick_user_sessions(target, sid or None)
            if sid and not n:
                self._send({"ok": False, "message": "该会话已失效，请刷新列表"})
                return
            where = "该会话" if sid else f"{n} 个会话"
            self._send({"ok": True, "message": f"已强制下线「{target}」的{where}"})
            return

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
                         "/api/tasks/run_once": task.run_once_now,
                         "/api/tasks/run_full": task.run_full_once_now}.get(path)
                if action is None:
                    self._send({"error": "not found"}, 404)
                    return
                ok, msg = action()
            self._send({"ok": ok, "message": msg})
            return

        # ---- 上游供应商与供货类型配置 ----
        if path == "/api/suppliers":
            sid = req.get("id")
            try:
                sid = int(sid) if sid else None
            except (TypeError, ValueError):
                sid = None
            ok, msg = save_supplier(req.get("company_name"),
                                    req.get("supply_type"), supplier_id=sid,
                                    contract_no=req.get("contract_no"),
                                    icon_char=req.get("icon_char"),
                                    short_name=req.get("short_name"))
            self._send({"ok": ok, "message": msg}, 200 if ok else 400)
            return

        if path == "/api/suppliers/delete":
            try:
                sid = int(req.get("id"))
            except (TypeError, ValueError):
                self._send({"ok": False, "message": "id 无效"}, 400)
                return
            ok = delete_supplier(sid)
            self._send({"ok": ok, "message": "已删除" if ok else "未找到"})
            return

        if path == "/api/supply-types":
            ok, msg = save_supply_type(req.get("supply_type"),
                                       req.get("price_adjust"))
            self._send({"ok": ok, "message": msg}, 200 if ok else 400)
            return

        if path == "/api/reconcile/mark":
            # 标记 / 取消标记已对账日期范围（记录操作人）
            profile = auth_service.get_profile(current_user) or {}
            ok, msg, n = reconcile_service.set_mark(
                req.get("date_start"), req.get("date_end"),
                req.get("action", "mark"),
                current_user or "", profile.get("nickname") or "",
                reconciled_on=req.get("reconciled_on") or "")
            self._send({"ok": ok, "message": msg, "affected_days": n},
                       200 if ok else 400)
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
    parser.add_argument("--host", default=os.environ.get("GSC_HOST", "127.0.0.1"),
                        help="监听地址（默认 127.0.0.1；容器内用 0.0.0.0）")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--no-restore-tasks", action="store_true",
                        help="启动时不自动恢复上次在运行的定时任务")
    args = parser.parse_args()
    # 多线程：每个请求一个线程，单个慢请求（导出、探测 GSC）不会卡住页面轮询
    try:
        server = Server((args.host, args.port), Handler)   # 先绑端口，失败就不恢复任务
    except OSError as e:
        print(f"[启动失败] 无法监听 {args.host}:{args.port}（服务可能已在运行），本次不启动：{e}")
        raise SystemExit(1)
    print(f"统一服务已启动：http://{args.host}:{args.port}")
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
