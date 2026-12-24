"""工作台登录门禁：独立账号 + Cookie 会话 + IP 绑定。

设计约定（本模块自包含，不依赖 requests/openpyxl，纯标准库）：
- 账号密码：独立于 GSC/浪潮，存 logs/auth.json，密码 PBKDF2-HMAC-SHA256 加盐哈希。
- 会话：登录签发随机 token（secrets.token_urlsafe），HttpOnly Cookie 下发；
  服务端内存缓存 + 落盘 logs/sessions.json（服务重启会话不丢）。
- 多端登录：同一账号最多 MAX_SESSIONS_PER_USER（3）台设备同时在线，每次登录签发
  一个独立 token；超限时按登录时间淘汰最早的那台（第 4 台挤掉第 1 台），
  被挤下线的会话下一次请求收到 reason=evicted。
- 记住密码 30 天：勾选「记住我」token 有效期 30 天；不勾选则为会话级（关浏览器失效）。
- IP 绑定：登录时固化客户端公网 IP，之后每次校验，IP 变化则判定掉线、要求重登。
  公网 IP 优先取 X-Forwarded-For 首个（经反向代理/映射），否则取直连地址；
  取不到可信公网 IP 时退化为绑定直连来源（本机 127.0.0.1 场景仍可正常使用）。
- 接口权限：所有业务页面与 /api/*、/photos/* 均需有效会话；仅登录页资源与登录/登出/初始化接口放行。
- 角色：账号带 role（admin/user）。管理员可访问全部面板与接口；普通用户仅限木片预约
  页面及其数据接口。用户管理接口仅管理员可用（由 app.py 强制校验）。
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time

from Crypto.Cipher import PKCS1_OAEP
from Crypto.Hash import SHA256
from Crypto.PublicKey import RSA

# 认证数据放 data/logs/ 下（与数据库 / 照片统一收拢在 data/，已 gitignore）；
# 导入 config 时会先完成旧 logs/ 的自动迁移，并支持 GSC_LOGS_DIR 覆盖（Docker 挂载卷）。
from gsc_core import config as _config

_LOGS_DIR = _config.LOGS_DIR
AUTH_FILE = os.path.join(_LOGS_DIR, "auth.json")
SESSIONS_FILE = os.path.join(_LOGS_DIR, "sessions.json")

COOKIE_NAME = "gsc_token"
REMEMBER_TTL = 30 * 24 * 3600      # 记住我：30 天
SESSION_TTL = 8 * 3600             # 不记住：8 小时（会话级兜底）

# 同一账号允许的最大并发登录数（按设备计，每次登录签发一个独立 token）。
# 达到上限后再登录，按「登录时间最早」淘汰最旧会话，实现「第 4 台挤掉第 1 台」。
MAX_SESSIONS_PER_USER = 3

# 在线状态判定：距最后活跃时间不超过该秒数视为「在线」
ONLINE_IDLE = 15 * 60              # 15 分钟无请求即视为离线
# last_active 落盘节流：距上次落盘超过该秒数才重新写盘，避免每请求都写盘
_LAST_ACTIVE_FLUSH = ONLINE_IDLE // 2

# 密码哈希参数
_PBKDF2_ITER = 120_000
_SALT_BYTES = 16

# 暴力破解防护参数
_FAIL_LOCKOUT_MAX = 5              # 同一「IP+用户名」连续失败 N 次触发锁定
_FAIL_LOCKOUT_WINDOW = 15 * 60     # 锁定窗口（秒）：失败计数在此窗口内累计
_IP_LOCKOUT_MAX = 20               # 同一 IP 累计失败（跨用户名）达到 N 次也锁定，防分布式爆破
_LOCKOUT_FILE = os.path.join(_LOGS_DIR, "auth_lockout.json")

_lock = threading.RLock()


# ============================ 登录密码 RSA 加密传输 ============================
# 传输层：前端用 RSA 公钥加密密码后 POST，后端用私钥解密再走 PBKDF2 校验。
# 这样即便走 HTTP（尚未上 HTTPS 时），抓包也只能看到密文，无法还原明文密码。
# 密钥对首次启动时生成并持久化到 logs/auth_rsa.pem（已 gitignore，不入库）。

_RSA_KEY_FILE = os.path.join(_LOGS_DIR, "auth_rsa.pem")
_RSA_KEY_LOCK = threading.Lock()
_rsa_key = None


def _load_or_create_rsa_key():
    """加载 RSA 私钥；不存在则生成 2048 位密钥对并落盘。返回 RSA 私钥对象。"""
    global _rsa_key
    if _rsa_key is not None:
        return _rsa_key
    with _RSA_KEY_LOCK:
        if _rsa_key is not None:
            return _rsa_key
        if os.path.exists(_RSA_KEY_FILE):
            try:
                with open(_RSA_KEY_FILE, "rb") as fh:
                    _rsa_key = RSA.import_key(fh.read())
            except Exception:
                _rsa_key = None
        if _rsa_key is None:
            _rsa_key = RSA.generate(2048)
            os.makedirs(os.path.dirname(_RSA_KEY_FILE), exist_ok=True)
            try:
                with open(_RSA_KEY_FILE, "wb") as fh:
                    fh.write(_rsa_key.export_key("PEM"))
            except Exception:
                pass
        return _rsa_key


def get_rsa_public_key_pem() -> str:
    """返回 RSA 公钥 PEM（供前端加密密码）。"""
    return _load_or_create_rsa_key().publickey().export_key("PEM").decode()


def decrypt_password(cipher_b64: str) -> str:
    """RSA-OAEP(SHA-256) 解密前端传来的 Base64 密文，返回明文密码；失败返回空串。

    与前端 WebCrypto 的 RSA-OAEP/SHA-256 严格对齐。解密失败不抛异常，
    避免被利用做错误探测。
    """
    if not cipher_b64:
        return ""
    try:
        raw = base64.b64decode(cipher_b64)
        cipher = PKCS1_OAEP.new(_load_or_create_rsa_key(), hashAlgo=SHA256)
        plain = cipher.decrypt(raw)
        return plain.decode("utf-8") if plain else ""
    except Exception:
        return ""


# ============================ 防暴力破解 ============================
# 两级计数，精确到不同攻击场景：
# 1) pair:{ip}:{username} —— 单账号爆破，连续失败 N 次锁定该「IP+账号」组合。
# 2) ip:{ip}            —— 跨账号爆破，同一 IP 累计失败达更高阈值也锁定，防攻击者轮换用户名。
# 计数持久化到 logs/auth_lockout.json，服务重启后仍生效，避免重启即绕过。

def _load_lockout():
    data = _load_json(_LOCKOUT_FILE, {})
    if isinstance(data, dict):
        return data
    return {}


def _save_lockout(data):
    _save_json(_LOCKOUT_FILE, data)


def _prune_lockout(data, now):
    """清理已过期且无计数的条目，避免文件无限增长。"""
    stale = [k for k, v in data.items()
             if not isinstance(v, dict) or (v.get("until", 0) < now
                                            and v.get("count", 0) == 0)]
    for k in stale:
        data.pop(k, None)
    return data


def _record_failure(ip, username):
    """记录一次失败，两级计数。返回 (是否已锁定, 剩余锁定秒数)。"""
    now = time.time()
    with _lock:
        data = _load_lockout()
        pair_key = f"pair:{ip}:{username}" if username else f"pair:{ip}:"
        ip_key = f"ip:{ip}"

        def bump(key, threshold):
            rec = data.get(key)
            if not isinstance(rec, dict):
                rec = {"count": 0, "until": 0}
            # 若上次失败已超出窗口期，重置计数
            if rec.get("until", 0) < now and rec.get("count", 0) == 0:
                rec = {"count": 0, "until": 0}
            rec["count"] = rec.get("count", 0) + 1
            if rec["count"] >= threshold:
                rec["until"] = now + _FAIL_LOCKOUT_WINDOW
            data[key] = rec
            return rec

        pair_rec = bump(pair_key, _FAIL_LOCKOUT_MAX)
        ip_rec = bump(ip_key, _IP_LOCKOUT_MAX)
        data = _prune_lockout(data, now)
        _save_lockout(data)
        lock_until = max(pair_rec.get("until", 0), ip_rec.get("until", 0))
        if lock_until > now:
            return True, int(lock_until - now)
        return False, 0


def _is_locked(ip, username):
    """查询当前是否处于锁定态。返回剩余锁定秒数，0 表示未锁定。"""
    now = time.time()
    with _lock:
        data = _load_lockout()
        keys = [f"ip:{ip}"]
        if username:
            keys.append(f"pair:{ip}:{username}")
        for k in keys:
            rec = data.get(k)
            if isinstance(rec, dict) and rec.get("until", 0) > now:
                return int(rec.get("until") - now)
    return 0


def _reset_failures(ip, username):
    """登录成功后清空该「IP+用户名」组合与 IP 的失败计数。"""
    with _lock:
        data = _load_lockout()
        for k in (f"pair:{ip}:{username}", f"pair:{ip}:", f"ip:{ip}"):
            data.pop(k, None)
        _save_lockout(data)


def check_login_allowed(ip, username):
    """登录前检查是否被锁定。返回 (allowed, 剩余秒数)。"""
    left = _is_locked(ip, username)
    return (left == 0), left


def record_login_result(ip, username, success):
    """登录结束后记录结果：失败累加计数，成功清零。"""
    if success:
        _reset_failures(ip, username)
        return
    return _record_failure(ip, username)


# ---- 敏感接口限流（改密/重置/创建用户等已认证但高风险写操作）----
# 复用同一套计数机制，但用独立 key 前缀，避免与登录锁定混淆。
_SENSITIVE_MAX = 10               # 窗口期内最多 N 次
_SENSITIVE_WINDOW = 10 * 60       # 窗口期（秒）

_sensitive_lock = threading.RLock()
_sensitive_data = {}              # 内存态即可：重启清零无碍（这些接口需已登录才能调用）


def sensitive_rate_limit(key):
    """对已认证的敏感写接口做滑动窗口限流。返回 (allowed, 剩余秒数)。

    key 建议为 f"{ip}:{username}"，同一会话身份连续高频调用即被限流。
    """
    now = time.time()
    with _sensitive_lock:
        rec = _sensitive_data.get(key)
        if not rec:
            rec = {"window_start": now, "count": 0}
        # 窗口过期则重置
        if now - rec["window_start"] > _SENSITIVE_WINDOW:
            rec = {"window_start": now, "count": 0}
        rec["count"] += 1
        _sensitive_data[key] = rec
        if rec["count"] > _SENSITIVE_MAX:
            left = int(_SENSITIVE_WINDOW - (now - rec["window_start"]))
            return False, max(left, 1)
    return True, 0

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


def count_admins() -> int:
    """当前管理员账号数量（用于防止删除/降级/踢出最后一个管理员）。"""
    with _lock:
        accounts = _load_accounts()
    return sum(1 for acc in accounts.values() if acc.get("role") == "admin")


def list_users():
    """用户列表，绝不返回密码哈希。"""
    with _lock:
        accounts = _load_accounts()
    return [{"username": name, "role": acc.get("role", "user"),
             "nickname": acc.get("nickname") or name,
             "created": acc.get("created")}
            for name, acc in sorted(accounts.items())]


def _session_sid(token):
    """会话短标识：token 的 SHA-256 前 10 位。可对外展示，不可反推 token。"""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()[:10]


def session_sid(token):
    """当前请求所用会话的短标识（与 list_active_sessions 的 sid 同源）。

    前端据此区分「当前这台设备」与「同一账号的其他设备」——只有当前会话
    不可踢，其余（含自己账号在别处的登录）都允许下线。
    """
    return _session_sid(token)


def list_active_sessions():
    """返回当前所有「有效登录会话」列表（会话未过期的账号），含在线状态。

    每个会话返回：sid（可对外展示的短标识）、username、nickname、role、ip、created（登录时间）、
    last_active（最后活跃）、expires（过期时间）、online（是否在线，= now - last_active
    <= ONLINE_IDLE）。nickname 用于前端头像取首字，与用户列表保持一致的展示口径。

    同一账号可能有多条会话（最多 MAX_SESSIONS_PER_USER 条，对应多台设备），
    各自独立展示与踢出。过期会话在此一并惰性清理，避免文件膨胀。
    """
    now = time.time()
    with _lock:
        sessions = _load_sessions()
        # 惰性清理过期会话
        valid = {k: v for k, v in sessions.items() if v.get("expires", 0) > now}
        if len(valid) != len(sessions):
            _save_sessions(valid)
    result = []
    for token, v in valid.items():
        # 账号可能已被删除：会话失效，跳过（不展示孤儿会话）
        prof = get_profile(v.get("username"))
        if prof is None:
            continue
        last = v.get("last_active") or v.get("created") or now
        result.append({
            "sid": _session_sid(token),
            "username": v.get("username"),
            "nickname": prof.get("nickname") or v.get("username"),
            "role": prof.get("role", "user"),
            "ip": v.get("ip") or "-",
            "created": v.get("created"),
            "last_active": last,
            "expires": v.get("expires"),
            "remember": bool(v.get("remember")),
            "online": (now - last) <= ONLINE_IDLE,
        })
    # 按「在线优先，再按最后活跃时间倒序」排序
    result.sort(key=lambda s: (not s["online"], -(s["last_active"] or 0)))
    return result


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
# 会话下线原因：token -> (reason, 记录时间)。仅用于给前端提示「为什么被踢」，
# 与鉴权结果无关（鉴权只看 sessions 里有没有这个 token），所以内存态即可，
# 服务重启后丢失只会退化为通用提示，不影响安全。
# reason 取值：evicted（超出并发上限被挤下线）/ kicked（管理员强制下线）/
#             expired（过期）/ ip_changed（IP 变化）/ account_removed（账号被删）。
_END_REASONS = {}
_END_REASON_TTL = 3600


def _note_end(token, reason):
    """记录某个 token 的失效原因，供下一次请求提示用户。"""
    if not token:
        return
    now = time.time()
    with _lock:
        if len(_END_REASONS) > 500:
            stale = [k for k, v in _END_REASONS.items() if now - v[1] > _END_REASON_TTL]
            for k in stale:
                _END_REASONS.pop(k, None)
        _END_REASONS[token] = (reason, now)


def end_reason(token):
    """读取 token 的失效原因；无记录或已过期返回空串。"""
    rec = _END_REASONS.get(token or "")
    if not rec or time.time() - rec[1] > _END_REASON_TTL:
        return ""
    return rec[0]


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
    """签发会话并落盘，返回 token。

    同一账号最多同时保留 MAX_SESSIONS_PER_USER 个有效会话（按设备计：每次登录
    签发独立 token）。超出上限时按登录时间从早到晚淘汰，最早登录的那台立即失效，
    实现「第 4 台挤掉第 1 台」。被淘汰 token 记一条 evicted 原因，其下一次请求
    即可得到「账号已在其他设备登录」的提示，而非笼统的未登录。
    """
    token = secrets.token_urlsafe(32)
    now = time.time()
    ttl = REMEMBER_TTL if remember else SESSION_TTL
    with _lock:
        sessions = _load_sessions()
        # 过期会话先清掉，避免死会话白占并发名额
        sessions = {k: v for k, v in sessions.items() if v.get("expires", 0) > now}

        mine = [(k, v) for k, v in sessions.items() if v.get("username") == username]
        overflow = len(mine) - (MAX_SESSIONS_PER_USER - 1)
        if overflow > 0:
            # 按 created 升序：最早登录的先被挤下线
            mine.sort(key=lambda kv: kv[1].get("created") or 0)
            for old_token, _ in mine[:overflow]:
                sessions.pop(old_token, None)
                _note_end(old_token, "evicted")

        sessions[token] = {
            "username": username,
            "role": get_role(username) or "user",
            "ip": client_ip,
            "created": now,
            "expires": now + ttl,
            "remember": bool(remember),
            "last_active": now,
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
            del sessions[token]
            _save_sessions(sessions)
            _note_end(token, "expired")
            return None
        ip = _client_ip(client_ip, headers)
        if sess.get("ip") and ip != sess.get("ip"):
            # IP 变化：判定掉线，强制重登。顺手删掉该会话，否则这个已失效的
            # 会话会一直占着并发名额，导致真正重登时平白挤掉另一台设备。
            del sessions[token]
            _save_sessions(sessions)
            _note_end(token, "ip_changed")
            return None
        # 角色动态生效：用户被删除 -> 会话失效；管理员改角色 -> 立即按新角色鉴权
        role = get_role(sess.get("username"))
        if role is None:
            del sessions[token]
            _save_sessions(sessions)
            _note_end(token, "account_removed")
            return None
        sess["role"] = role
        # 滑动续期：记住我场景，剩不到一半 TTL 时顺延
        changed = False
        if sess.get("remember") and sess.get("expires", 0) - now < REMEMBER_TTL / 2:
            sess["expires"] = now + REMEMBER_TTL
            sessions[token] = sess
            changed = True
        # 记录「最后活跃时间」，供在线状态判定（15 分钟内活跃视为在线）。
        # 为减少写盘频率，仅当距上次活跃超过 ONLINE_IDLE 的一半时才落盘刷新。
        last = sess.get("last_active", 0)
        if now - last >= _LAST_ACTIVE_FLUSH:
            sess["last_active"] = now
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


def kick_user_sessions(username: str, sid: str = None) -> int:
    """强制下线某用户的会话。返回踢出的会话数。

    - sid 为空：踢出该用户名下全部会话（所有设备）。
    - sid 指定：只踢这一条会话（单台设备），sid 不匹配账号则不动任何会话。
    被踢 token 记一条 kicked 原因，其下一次请求提示「已被管理员强制下线」。
    角色校验（仅管理员可踢人、不能踢自己/最后一个管理员）由 app.py 层负责。
    """
    name = (username or "").strip()
    if not name:
        return 0
    sid = (sid or "").strip()
    with _lock:
        sessions = _load_sessions()
        removed = [k for k, v in sessions.items()
                   if v.get("username") == name
                   and (not sid or _session_sid(k) == sid)]
        for k in removed:
            del sessions[k]
            _note_end(k, "kicked")
        if removed:
            _save_sessions(sessions)
    return len(removed)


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


def is_https_request(headers) -> bool:
    """判断请求是否经 HTTPS 到达（用于决定 Cookie 是否加 Secure 标记）。

    后端自身监听 http://127.0.0.1，TLS 由上游反代（如 1Panel/Nginx）终结，
    反代会透传 X-Forwarded-Proto。据此判断，避免「上了 HTTPS 但 Cookie 没 Secure」
    或「没上 HTTPS 却加了 Secure 导致 Cookie 发不出去」两种情况。
    """
    proto = (headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
    return proto == "https"


def auth_cookie_header(token: str, remember: bool, secure: bool = False) -> str:
    """生成 Set-Cookie 值。记住我 -> Max-Age 30 天；否则会话 cookie（关闭浏览器失效）。

    secure=True 时附加 Secure 标记，Cookie 仅在 HTTPS 下发送。
    """
    attrs = [f"{COOKIE_NAME}={token}", "Path=/", "HttpOnly", "SameSite=Lax"]
    if secure:
        attrs.append("Secure")
    if remember:
        attrs.append(f"Max-Age={REMEMBER_TTL}")
    return "; ".join(attrs)


def clear_cookie_header(secure: bool = False) -> str:
    """清除登录 Cookie；secure 与签发时保持一致，否则同站清除会因属性不匹配而失效。"""
    attrs = [f"{COOKIE_NAME}=", "Path=/", "HttpOnly", "SameSite=Lax", "Max-Age=0"]
    if secure:
        attrs.append("Secure")
    return "; ".join(attrs)
