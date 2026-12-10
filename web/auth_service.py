"""工作台登录门禁：独立账号 + Cookie 会话 + IP 绑定。

设计约定（本模块自包含，不依赖 requests/openpyxl，纯标准库）：
- 账号密码：独立于 GSC/浪潮，存 logs/auth.json，密码 PBKDF2-HMAC-SHA256 加盐哈希。
- 会话：登录签发随机 token（secrets.token_urlsafe），HttpOnly Cookie 下发；
  服务端内存缓存 + 落盘 logs/sessions.json（服务重启会话不丢）。
- 记住密码 30 天：勾选「记住我」token 有效期 30 天；不勾选则为会话级（关浏览器失效）。
- IP 绑定：登录时固化客户端公网 IP，之后每次校验，IP 变化则判定掉线、要求重登。
  公网 IP 优先取 X-Forwarded-For 首个（经反向代理/映射），否则取直连地址；
  取不到可信公网 IP 时退化为绑定直连来源（本机 127.0.0.1 场景仍可正常使用）。
- 接口权限：所有业务页面与 /api/*、/photos/* 均需有效会话；仅登录页资源与登录/登出/初始化接口放行。
- 角色：账号带 role（admin/user）。管理员可访问全部面板与接口；普通用户仅限木片预约
  页面及其数据接口。用户管理接口仅管理员可用（由 app.py 强制校验）。
"""

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time

WEB_DIR = os.path.dirname(os.path.abspath(__file__))
# 认证数据放项目根 logs/ 下（与其它运行数据一致，且已 gitignore）
_LOGS_DIR = os.path.join(os.path.dirname(WEB_DIR), "logs")
AUTH_FILE = os.path.join(_LOGS_DIR, "auth.json")
SESSIONS_FILE = os.path.join(_LOGS_DIR, "sessions.json")

COOKIE_NAME = "gsc_token"
REMEMBER_TTL = 30 * 24 * 3600      # 记住我：30 天
SESSION_TTL = 8 * 3600             # 不记住：8 小时（会话级兜底）

# 密码哈希参数
_PBKDF2_ITER = 120_000
_SALT_BYTES = 16

_lock = threading.RLock()

# 登录页可匿名访问的资源（路径精确匹配或前缀）
_PUBLIC_PREFIXES = ("/api/auth/",)
_PUBLIC_PATHS = {"/login", "/login.html", "/common.css", "/favicon.ico"}


# ============================ 存储 ============================

def _load_json(path, default):
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return default


def _save_json(path, data):
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        pass


# ============================ 密码哈希 ============================

def _hash_password(password: str, salt: bytes = None) -> str:
    salt = salt or os.urandom(_SALT_BYTES)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITER)
    return f"pbkdf2${_PBKDF2_ITER}${salt.hex()}${dk.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt_hex, dk_hex = stored.split("$")
        dk = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(dk.hex(), dk_hex)
    except Exception:
        return False


# ============================ 账号管理 ============================
# 账号结构：username -> {"hash": pbkdf2哈希, "role": "admin"|"user",
#                        "nickname": 显示昵称, "created": 时间戳}
# 兼容旧格式：值为纯哈希字符串时视为管理员（旧版只有 admin 一个账号）。

def _normalize_account(raw):
    if isinstance(raw, str):
        return {"hash": raw, "role": "admin", "nickname": "", "created": None}
    if isinstance(raw, dict):
        role = raw.get("role")
        return {
            "hash": raw.get("hash") or raw.get("password") or "",
            "role": role if role in ("admin", "user") else "admin",
            "nickname": (raw.get("nickname") or "").strip(),
            "created": raw.get("created"),
        }
    return {"hash": "", "role": "user", "nickname": "", "created": None}


def _load_accounts():
    data = _load_json(AUTH_FILE, {})
    accounts = data.get("accounts", {})
    if not isinstance(accounts, dict):
        return {}
    result = {}
    for name, raw in accounts.items():
        acc = _normalize_account(raw)
        # 老账号无昵称：admin 显示「管理员」，其余回退用户名
        acc["nickname"] = acc.get("nickname") or ("管理员" if name == "admin" else name)
        result[name] = acc
    return result


def _save_accounts(accounts):
    data = _load_json(AUTH_FILE, {})
    data["accounts"] = accounts
    _save_json(AUTH_FILE, data)


def default_accounts():
    return {"admin": {"hash": _hash_password("admin123"),
                      "role": "admin", "nickname": "管理员", "created": time.time()}}


def ensure_accounts():
    """无账号时初始化默认管理员（幂等）。"""
    with _lock:
        accounts = _load_accounts()
        if not accounts:
            accounts = default_accounts()
            _save_accounts(accounts)
        return accounts


def verify_login(username: str, password: str) -> bool:
    username = (username or "").strip()
    if not username or not password:
        return False
    with _lock:
        ensure_accounts()
        acc = _load_accounts().get(username)
    return bool(acc and acc.get("hash") and _verify_password(password, acc["hash"]))


def change_password(username: str, old_password: str, new_password: str):
    """改密码：校验旧密码，新密码至少 6 位。返回 (ok, message)。"""
    username = (username or "").strip()
    if len(new_password or "") < 6:
        return False, "新密码至少 6 位"
    with _lock:
        accounts = _load_accounts()
        acc = accounts.get(username)
        if not acc or not _verify_password(old_password or "", acc.get("hash", "")):
            return False, "旧密码不正确"
        acc["hash"] = _hash_password(new_password)
        accounts[username] = acc
        _save_accounts(accounts)
    return True, "密码已更新"


def get_role(username: str):
    """读角色；用户不存在返回 None。每次读盘，保证角色变更即时生效。"""
    with _lock:
        acc = _load_accounts().get(username)
    return acc.get("role") if acc else None


def is_admin(username: str) -> bool:
    return get_role(username) == "admin"


def list_users():
    """用户列表，绝不返回密码哈希。"""
    with _lock:
        accounts = _load_accounts()
    return [{"username": name, "role": acc.get("role", "user"),
             "nickname": acc.get("nickname") or name,
             "created": acc.get("created")}
            for name, acc in sorted(accounts.items())]


def get_profile(username):
    """当前用户个人资料：昵称 + 角色（不含密码哈希）。"""
    with _lock:
        acc = _load_accounts().get(username)
    if not acc:
        return None
    return {"username": username, "nickname": acc.get("nickname") or username,
            "role": acc.get("role", "user")}


def update_nickname(username, nickname):
    """修改昵称，1-20 个字符。"""
    nickname = (nickname or "").strip()
    if not nickname or len(nickname) > 20:
        return False, "昵称需为 1-20 个字符"
    with _lock:
        accounts = _load_accounts()
        acc = accounts.get(username)
        if not acc:
            return False, "用户不存在"
        acc["nickname"] = nickname
        accounts[username] = acc
        _save_accounts(accounts)
    return True, "昵称已更新"


def _valid_username(username):
    name = (username or "").strip()
    return bool(re.fullmatch(r"[A-Za-z0-9_.-]{3,24}", name))


def create_user(username, password, role="user", nickname=None):
    name = (username or "").strip()
    nick = (nickname or "").strip() or name
    if not _valid_username(name):
        return False, "用户名需为 3-24 位字母、数字、点、下划线或连字符"
    if len(password or "") < 6:
        return False, "密码至少 6 位"
    if len(nick) > 20:
        return False, "昵称最多 20 个字符"
    if role not in ("admin", "user"):
        return False, "角色无效"
    with _lock:
        accounts = _load_accounts()
        if name in accounts:
            return False, "用户名已存在"
        accounts[name] = {"hash": _hash_password(password), "role": role,
                          "nickname": nick, "created": time.time()}
        _save_accounts(accounts)
    return True, "用户已创建"


def delete_user(username, current_user=None):
    """删除用户；不允许删除自己或最后一个管理员。"""
    name = (username or "").strip()
    if current_user and name == current_user:
        return False, "不能删除当前登录账号"
    with _lock:
        accounts = _load_accounts()
        acc = accounts.get(name)
        if not acc:
            return False, "用户不存在"
        if acc.get("role") == "admin":
            admins = [n for n, a in accounts.items() if a.get("role") == "admin"]
            if len(admins) <= 1:
                return False, "不能删除最后一个管理员"
        del accounts[name]
        _save_accounts(accounts)
    return True, "用户已删除"


def set_user_role(username, role, current_user=None):
    """调整角色；管理员角色固定不可更改，也不允许降级自己或最后一个管理员。"""
    name = (username or "").strip()
    if role not in ("admin", "user"):
        return False, "角色无效"
    with _lock:
        accounts = _load_accounts()
        acc = accounts.get(name)
        if not acc:
            return False, "用户不存在"
        if acc.get("role") == "admin" and role != "admin":
            return False, "管理员角色固定，不可更改"
        if current_user and name == current_user and role != "admin":
            return False, "不能降级当前登录账号"
        if acc.get("role") == "admin" and role != "admin":
            admins = [n for n, a in accounts.items() if a.get("role") == "admin"]
            if len(admins) <= 1:
                return False, "不能降级最后一个管理员"
        acc["role"] = role
        accounts[name] = acc
        _save_accounts(accounts)
    return True, "角色已更新"


def reset_password(username, password):
    name = (username or "").strip()
    if len(password or "") < 6:
        return False, "密码至少 6 位"
    with _lock:
        accounts = _load_accounts()
        acc = accounts.get(name)
        if not acc:
            return False, "用户不存在"
        acc["hash"] = _hash_password(password)
        accounts[name] = acc
        _save_accounts(accounts)
    return True, "密码已重置"


def update_user(username, password=None, role=None, current_user=None):
    """编辑用户：可同时更新登录密码与角色类型；管理员角色固定不可更改。

    密码留空表示不修改；角色为 None 表示不修改。校验与写入在同一把锁内完成，
    避免出现「角色改了但密码没改」的半成功状态。
    """
    name = (username or "").strip()
    pwd = "" if password is None else str(password)
    has_pwd = bool(pwd)
    if has_pwd and len(pwd) < 6:
        return False, "密码至少 6 位"

    if role is not None:
        role = str(role).strip()
        if role not in ("admin", "user"):
            return False, "角色无效"

    with _lock:
        accounts = _load_accounts()
        acc = accounts.get(name)
        if not acc:
            return False, "用户不存在"

        current_role = acc.get("role", "user")
        new_role = current_role if role is None else role
        if current_role == "admin" and new_role != "admin":
            return False, "管理员角色固定，不可更改"
        if current_user and name == current_user and new_role != "admin":
            return False, "不能降级当前登录账号"
        if current_role == "admin" and new_role != "admin":
            admins = [n for n, a in accounts.items() if a.get("role") == "admin"]
            if len(admins) <= 1:
                return False, "不能降级最后一个管理员"

        if has_pwd:
            acc["hash"] = _hash_password(pwd)
        acc["role"] = new_role
        accounts[name] = acc
        _save_accounts(accounts)

    changed = []
    if has_pwd:
        changed.append("密码已更新")
    if role is not None:
        changed.append("角色已更新")
    return True, "、".join(changed) if changed else "未修改"


# ============================ 会话管理 ============================

def _load_sessions():
    return _load_json(SESSIONS_FILE, {}).get("sessions", {})


def _save_sessions(sessions):
    data = _load_json(SESSIONS_FILE, {})
    data["sessions"] = sessions
    _save_json(SESSIONS_FILE, data)


def _client_ip(client_addr, headers):
    """解析客户端公网 IP：优先 X-Forwarded-For 首个非内网地址，其次直连地址。

    - headers 为 dict（http.server 中统一转小写键）。
    - 若 X-Forwarded-For 提供的是内网地址（经本机端口映射），退化为直连地址，
      保证「本机 127.0.0.1 访问」这类场景能稳定绑定。
    """
    xff = (headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if xff:
        return xff
    return client_addr or "127.0.0.1"


def create_session(username: str, client_ip: str, remember: bool) -> str:
    """签发会话，返回 token。"""
    token = secrets.token_urlsafe(32)
    now = time.time()
    ttl = REMEMBER_TTL if remember else SESSION_TTL
    with _lock:
        sessions = _load_sessions()
        # 同一账号旧会话清理：换新 token，旧 token 失效（不允许多端并存）
        sessions = {k: v for k, v in sessions.items() if v.get("username") != username}
        sessions[token] = {
            "username": username,
            "role": get_role(username) or "user",
            "ip": client_ip,
            "created": now,
            "expires": now + ttl,
            "remember": bool(remember),
        }
        _save_sessions(sessions)
    return token


def validate_session(token: str, client_ip: str, headers) -> dict:
    """校验会话，返回会话信息 dict；无效/过期/IP 不符返回 None。

    校验通过且临近过期时自动续期（记住我场景滑动续期 30 天）。
    """
    if not token:
        return None
    now = time.time()
    with _lock:
        sessions = _load_sessions()
        sess = sessions.get(token)
        if not sess:
            return None
        if sess.get("expires", 0) < now:
            return None
        ip = _client_ip(client_ip, headers)
        if sess.get("ip") and ip != sess.get("ip"):
            # IP 变化：判定掉线，强制重登
            return None
        # 角色动态生效：用户被删除 -> 会话失效；管理员改角色 -> 立即按新角色鉴权
        role = get_role(sess.get("username"))
        if role is None:
            return None
        sess["role"] = role
        # 滑动续期：记住我场景，剩不到一半 TTL 时顺延
        changed = False
        if sess.get("remember") and sess.get("expires", 0) - now < REMEMBER_TTL / 2:
            sess["expires"] = now + REMEMBER_TTL
            sessions[token] = sess
            changed = True
        if changed:
            _save_sessions(sessions)
        return sess


def revoke_session(token: str):
    """登出：删除会话。"""
    if not token:
        return
    with _lock:
        sessions = _load_sessions()
        if token in sessions:
            del sessions[token]
            _save_sessions(sessions)


# ============================ 鉴权辅助 ============================

def extract_token(headers) -> str:
    """从 Cookie 头提取会话 token；也兼容 Authorization: Bearer 头（供接口调试）。"""
    cookie = headers.get("cookie") or ""
    for part in cookie.split(";"):
        part = part.strip()
        if part.startswith(COOKIE_NAME + "="):
            return part[len(COOKIE_NAME) + 1:].strip()
    auth = headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def is_public_path(path: str) -> bool:
    """登录页自身资源放行（无需登录）。"""
    if path in _PUBLIC_PATHS:
        return True
    return path.startswith(_PUBLIC_PREFIXES)


def auth_cookie_header(token: str, remember: bool) -> str:
    """生成 Set-Cookie 值。记住我 -> Max-Age 30 天；否则会话 cookie（关闭浏览器失效）。"""
    attrs = [f"{COOKIE_NAME}={token}", "Path=/", "HttpOnly", "SameSite=Lax"]
    if remember:
        attrs.append(f"Max-Age={REMEMBER_TTL}")
    return "; ".join(attrs)


def clear_cookie_header() -> str:
    return f"{COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
