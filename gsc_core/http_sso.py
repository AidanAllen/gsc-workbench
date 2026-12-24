"""纯 requests 实现「其他登录」（浪潮 InspurId CAS 单点登录）。

已逆向的完整链路：
1. GET  GSC /api/runtime/sys/v1.0/routerRedirect
        -> 401 + redirect_uri (浪潮 OAuth2 授权地址，含 client_id)
2. GET  浪潮 /oauth2.0/authorize?...  (无浪潮 Cookie)
        -> 302 -> /login?service=...  (CAS 登录页)
3. GET  浪潮 /login?service=...  -> 200 + execution token + SESSION cookie
4. POST 浪潮 /login  {username, password, execution, _eventId=submit, geolocation}
        -> 302 -> service (带 ticket) -> oauth code
5. code 回调 GSC routerRedirect -> 建立 GSC 会话 Cookie

用法：
    from gsc_core.http_sso import InspurSsoSession
    s = InspurSsoSession(inspur_user, inspur_pwd)
    s.login()  # 完成后 s.gsc 会话持有 GSC Cookie，可用 cookies_dict() 查看
"""

import json
import os
import re
from urllib.parse import urlparse

import requests

from . import config, dpapi, identity

GSC_BASE = config.BASE_URL
GSC_HOST = urlparse(GSC_BASE).hostname or ""
INSPUR_HOST = "https://id.inspuronline.com"
ROUTER_REDIRECT = "/api/runtime/sys/v1.0/routerRedirect"
# 单点登录各步请求的超时（秒）。不设超时的话，网络一卡线程会永远挂起
SSO_TIMEOUT = 30


def _new_session():
    """新建 requests 会话，默认**不走**系统/环境代理（trust_env=False）。

    从带 HTTP_PROXY 的终端（如 WorkBuddy）启动服务时，GSC 请求会被本机代理转发：
    单张照片能拖几分钟、网关偶发 502，一轮刷新跑十几分钟像「卡死」。
    GSC 与浪潮都是公网地址，直连即可；确需走代理时在 .env 用 GSC_USE_PROXY
    直接填代理地址，例如：
        GSC_USE_PROXY=http://127.0.0.1:7890
        GSC_USE_PROXY=socks5://127.0.0.1:7890   （需安装 PySocks）
    留空 / 0 / false / off 为强制直连；旧写法 1 / true / yes / on 仍兼容，表示跟随
    系统或环境变量代理。
    """
    s = requests.Session()
    proxy = config.env_value("GSC_USE_PROXY").strip()
    low = proxy.lower()
    if not proxy or low in ("0", "false", "no", "off"):
        s.trust_env = False
    elif low in ("1", "true", "yes", "on"):
        pass  # 兼容旧开关：跟随系统 / 环境变量代理
    else:
        if "://" not in proxy:
            proxy = "http://" + proxy
        s.proxies = {"http": proxy, "https": proxy}
        s.trust_env = False  # 只用显式配置的代理，不受环境变量 HTTP_PROXY 干扰
    return s


class InspurSsoSession:
    """浪潮 InspurId CAS SSO -> GSC 会话。"""

    def __init__(self, inspur_username: str, inspur_password: str):
        self.user = inspur_username
        self.pwd = inspur_password
        self.gsc = _new_session()
        self.gsc.headers.update({
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/120.0 Safari/537.36"),
        })
        self.cas = _new_session()
        self.cas.headers.update(self.gsc.headers)
        # 启动时回灌上次落盘的 GSC Cookie，让 login() 能直接探测到有效会话并复用。
        self._load_cookies()

    # ---- GSC 会话 Cookie 持久化（进程重启后复用，避免每次重登）----
    def _cookie_file(self):
        return config.SESSION_COOKIE_PATH

    def _load_cookies(self):
        """从磁盘回灌 GSC Cookie；无文件/损坏时静默跳过，交给 login() 走完整登录。

        落盘内容为「跨平台 AES-GCM 加密后的密文」（见 _save_cookies），此处先解密再
        解析；同时兼容升级前的旧明文文件：读到明文 JSON 也能正常回灌，并在下次保存
        时自动迁移为加密格式。
        """
        try:
            if not os.path.exists(self._cookie_file()):
                return
            with open(self._cookie_file(), "r", encoding="utf-8") as f:
                content = f.read()
            # 先尝试按加密格式解密；失败则按旧明文 JSON 兜底解析
            try:
                raw = json.loads(dpapi.unprotect(content).decode("utf-8"))
            except (dpapi.DpapiError, ValueError):
                # 旧明文文件：直接 json.load；但明文会被后续 _save_cookies 覆盖为密文
                raw = json.loads(content)
            if not isinstance(raw, dict):
                return
            # requests 的 cookie jar 需要完整的 domain/path 才能正确回灌并随请求带上；
            # 仅靠 name/value 的 update 会丢域信息导致失效，故逐个 set 回 gsc 会话。
            for name, meta in raw.items():
                value = meta.get("value")
                if value is None:
                    continue
                self.gsc.cookies.set(
                    name, value,
                    domain=meta.get("domain"),
                    path=meta.get("path") or "/",
                )
        except Exception:
            # 任何异常都只是「复用失败」，不影响后续正常登录
            pass

    def _save_cookies(self):
        """把当前 GSC 会话 Cookie 落盘，供下次启动复用。

        Cookie 属敏感凭据，落盘前先经跨平台 AES-256-GCM 加密（密钥存项目根
        .gsc_cookie_key，Windows/Linux 通用），避免明文文件被整体窃取后离线还原。
        加密失败时回退为明文（保证功能可用，但会打印告警提醒），不阻断登录流程。
        """
        try:
            raw = {}
            for c in self.gsc.cookies:
                raw[c.name] = {
                    "value": c.value,
                    "domain": getattr(c, "domain", None),
                    "path": getattr(c, "path", "/"),
                }
            plain = json.dumps(raw, ensure_ascii=False).encode("utf-8")
            # 优先加密；失败回退明文（环境异常时不至于写不了盘）
            payload = plain
            try:
                payload = dpapi.protect(plain).encode("ascii")
            except Exception:
                print("[sso] 警告：Cookie 加密失败，将以明文落盘（仅限异常兜底）")
            os.makedirs(os.path.dirname(self._cookie_file()), exist_ok=True)
            tmp = self._cookie_file() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(payload.decode("utf-8") if isinstance(payload, bytes) else payload)
            os.replace(tmp, self._cookie_file())
        except Exception:
            # 落盘失败不影响本次会话运行
            pass

    # ---- 第1步：拿浪潮授权地址 ----
    def _get_authorize_url(self):
        r = self.gsc.get(GSC_BASE + ROUTER_REDIRECT,
                         headers={"Accept": "application/json, text/plain, */*"},
                         allow_redirects=False, timeout=SSO_TIMEOUT)
        # 200 或 302 都说明已有有效会话（routerRedirect 不再返回 401 授权地址）
        if r.status_code in (200, 301, 302, 303):
            return None
        try:
            j = r.json()
            return j["error"]["redirect_uri"]
        except Exception:
            raise RuntimeError(f"无法解析授权地址: HTTP {r.status_code} {r.text[:200]}")

    # ---- 第2步：访问授权页 -> CAS 登录页 ----
    def _open_cas_login(self, authorize_url):
        """访问授权页并跟随重定向落到 CAS 登录页，返回 (登录页 URL, 页面 HTML)。"""
        r = self.cas.get(authorize_url, allow_redirects=True, timeout=SSO_TIMEOUT)
        return r.url, r.text

    def _parse_execution(self, html):
        m = re.search(r'name="execution" value="([^"]+)"', html)
        if not m:
            raise RuntimeError("未找到 execution token")
        return m.group(1)

    def _parse_form_action(self, html, base_url):
        m = re.search(r'<form[^>]*action="([^"]*)"[^>]*id="fm1"', html)
        if m:
            action = m.group(1)
            if action.startswith("http"):
                return action
            return base_url + action
        # 无 action 属性时返回空，由调用方回退到当前页 URL
        return ""

    # ---- 第3步：CAS 登录 ----
    def _cas_login(self, login_url, html):
        execution = self._parse_execution(html)
        action = self._parse_form_action(html, login_url)
        if not action or action in ("", INSPUR_HOST + "/login"):
            # form 无 action 时，POST 到当前登录页完整 URL（含 service 参数）
            action = login_url

        data = {
            "username": self.user,
            "password": self.pwd,
            "execution": execution,
            "_eventId": "submit",
            "geolocation": "",
        }
        # POST 登录，禁止自动跳转以便拿 ticket
        resp = self.cas.post(action, data=data, allow_redirects=False, timeout=SSO_TIMEOUT)
        return resp

    # ---- 主流程 ----
    def login(self, force: bool = False) -> bool:
        # CAS 会话每次都用全新的（清掉浪潮 TGC，否则会被记住登录态跳过表单页）
        self.cas = _new_session()
        self.cas.headers.update(self.gsc.headers)
        if force:
            # 强制重登：清空 GSC 会话 Cookie，让 routerRedirect 重新返回授权地址
            self.gsc.cookies.clear()
            print("[sso] 已清空 GSC 会话 Cookie，强制重新登录…")
        print("[sso] 第1步：获取浪潮授权地址…")
        auth_url = self._get_authorize_url()
        if auth_url is None:
            print("[sso] GSC 会话已存在（复用现有 Cookie）")
            identity.ensure_from_session(self.gsc)
            self._save_cookies()
            return True

        print("[sso] 第2步：访问授权页 -> CAS 登录页…")
        login_url, html = self._open_cas_login(auth_url)
        print(f"[sso]   CAS 登录页: {login_url}")

        print("[sso] 第3步：提交 CAS 登录…")
        resp = self._cas_login(login_url, html)
        print(f"[sso]   CAS 登录响应: HTTP {resp.status_code}")

        if resp.status_code in (301, 302, 303):
            location = resp.headers.get("Location", "")
            print(f"[sso]   302 跳转到: {location[:120]}…")
            # 跟随跳转（带 CAS cookie），最终回到 GSC routerRedirect 带 code
            # 用 cas session 跟随，但 code 回调是到 GSC 域名，需要把跳转交给 gsc session
            ok = self._follow_to_gsc(location)
            if ok:
                identity.ensure_from_session(self.gsc)
                self._save_cookies()
            return ok
        else:
            # 登录失败，可能返回 200 带错误信息
            print(f"[sso]   CAS 登录失败，响应体: {resp.text[:300]}")
            return False

    def _follow_to_gsc(self, location) -> bool:
        """跟随 CAS 302 链，把最终回调带到 GSC 会话，建立 GSC Cookie。

        跳转链跨两个域（浪潮 CAS <-> GSC 平台），需要根据 URL 的 hostname
        选择对应的 session 来携带正确的 Cookie。
        注意：不能用子串匹配（query 参数里可能含另一域名），必须用 hostname。
        """
        loc = location
        hops = 0
        while loc and hops < 15:
            url = loc if loc.startswith("http") else INSPUR_HOST + loc
            host = urlparse(url).hostname or ""
            is_gsc = bool(GSC_HOST) and (host == GSC_HOST or host.endswith("." + GSC_HOST))
            s = self.gsc if is_gsc else self.cas
            r = s.get(url, allow_redirects=False, timeout=SSO_TIMEOUT)
            hops += 1
            if r.status_code in (301, 302, 303):
                loc = r.headers.get("Location", "")
                print(f"[sso]   [{hops}] {r.status_code} -> {loc[:90]}…")
            else:
                print(f"[sso]   [{hops}] {r.status_code} 到达终点 {url[:90]}…")
                break

        return self.probe_gsc_session()

    def probe_gsc_session(self) -> bool:
        r = self.gsc.get(GSC_BASE + "/api/runtime/sys/v1.0/websession",
                         headers={"Accept": "application/json"}, timeout=SSO_TIMEOUT)
        if r.status_code != 200:
            return False
        try:
            return bool(r.json().get("sessionId"))
        except Exception:
            return False

    def cookies_dict(self):
        return {c.name: c.value for c in self.gsc.cookies}
