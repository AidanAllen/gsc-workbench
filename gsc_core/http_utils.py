"""Web 服务公共基类与辅助函数（供 web/ 下各 server 复用，消除重复代码）。"""

import json
import os
from http.server import BaseHTTPRequestHandler


class BaseHandler(BaseHTTPRequestHandler):
    """提供 JSON 响应、HTML 响应、静态文件、OPTIONS 等公共能力。

    子类只需实现 do_GET / do_POST 里的具体路由。
    """

    # 子类可覆盖：根路径要返回的 HTML 文件绝对路径
    PAGE_FILE = None

    def _send(self, obj, status=200):
        """发送 JSON 响应。"""
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, path=None, not_found_msg="html not found"):
        """发送 HTML 文件内容；path 缺省时用 self.PAGE_FILE。"""
        path = path or self.PAGE_FILE
        if path and os.path.isfile(path):
            with open(path, "rb") as fp:
                data = fp.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            self._send({"error": not_found_msg}, 404)

    def _send_file(self, fpath, ctype="application/octet-stream"):
        """发送任意本地文件（静态资源）。"""
        if os.path.isfile(fpath):
            with open(fpath, "rb") as fp:
                data = fp.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)
            return True
        return False

    def _send_bytes(self, data, filename=None,
                    ctype="application/octet-stream"):
        """发送内存中的二进制数据；filename 作为下载文件名（支持中文）。"""
        from urllib.parse import quote
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        if filename:
            ascii_name = filename.encode("ascii", "ignore").decode() or "export.bin"
            self.send_header(
                "Content-Disposition",
                'attachment; filename="%s"; filename*=UTF-8\'\'%s'
                % (ascii_name, quote(filename)),
            )
        self.end_headers()
        self.wfile.write(data)

    def _read_body(self):
        """读取并解析 JSON 请求体，失败返回 {}。"""
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8"))
        except Exception:
            return {}

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def log_message(self, fmt, *args):
        # 静默 HTTP 访问日志，避免刷屏
        pass


def serve_photo(handler, image_dir, path):
    """处理 /photos/ 静态图片请求，返回 True 表示已响应。

    用于 server.py 与 app.py 的 /photos/<订单号>/<文件名> 路由。
    """
    if not path.startswith("/photos/"):
        return False
    rel = path[len("/photos/"):]
    safe = os.path.normpath(rel).replace("\\", "/")
    if safe.startswith(".."):
        handler._send({"error": "bad path"}, 400)
        return True
    fpath = os.path.join(image_dir, safe)
    if not os.path.isfile(fpath):
        handler._send({"error": "not found"}, 404)
        return True
    ctype = "image/png" if fpath.lower().endswith(".png") else "image/jpeg"
    handler._send_file(fpath, ctype)
    return True
