"""GSC 会话状态：探测、缓存、刷新与接口探测。"""

import threading
import time

from gsc_core import config
from gsc_core.common import load_credentials, load_gsc_session, save_gsc_session
from gsc_core.http_sso import InspurSsoSession

# 会话状态缓存：缓存的是「用户信息」这类重数据；「会话是否有效」这个轻量探测
# 每次都真实执行，防止被撞下线后误判为已登录。
CACHE_TTL = 300  # 秒

# 全局单例：一个 SSO 会话复用
_SESSION = None
_LOCK = threading.Lock()
_STATE_CACHE = {}


def get_session() -> InspurSsoSession:
    global _SESSION
    with _LOCK:
        if _SESSION is None:
            u, p = load_credentials()
            if not u or not p:
                raise RuntimeError("请在 .env 填写 INSPUR_USERNAME / INSPUR_PASSWORD")
            _SESSION = InspurSsoSession(u, p)
        return _SESSION


def _get_json(sso, path):
    """GET 一个 GSC 接口，返回 JSON dict；失败返回 None。"""
    try:
        r = sso.gsc.get(config.BASE_URL + path,
                        headers={"Accept": "application/json"}, timeout=15)
        if r.status_code != 200:
            return None
        return r.json()
    except Exception:
        return None


def get_state_with_cache(sso, force=False):
    """带缓存的会话状态，返回 {valid, session_id, user, cached, session_changed}。

    - 会话是否有效：每次真实探测（轻量）。
    - 用户信息（重）：有效期内走缓存，force=True 时跳过缓存。
    - session_changed=True 表示缓存认为有效、实测已失效（如被撞下线）。
    """
    global _STATE_CACHE
    now = time.time()
    with _LOCK:
        cache = _STATE_CACHE

    valid = False
    session_id = None
    info = _get_json(sso, "/api/runtime/sys/v1.0/websession")
    if info is not None:
        session_id = info.get("sessionId")
        valid = bool(session_id)
    session_changed = bool(cache.get("valid") and not valid)

    cached = False
    if not force and valid and cache.get("valid") and now - cache.get("ts", 0) < CACHE_TTL:
        user, cached = cache.get("user"), True
    else:
        user = None
        info = _get_json(sso, "/api/runtime/sys/v1.0/userinfos/data") if valid else None
        if isinstance(info, dict):
            user = info.get("userInfo") or info.get("user") or {}
        if isinstance(user, dict) and user:
            # 拉到有效用户信息即落库（刷新 token / 重登都会走这里）；
            # 拉取失败时保留库里旧值，避免瞬时故障导致公司名丢失。
            try:
                save_gsc_session({"user": user, "session_id": session_id})
            except Exception:
                pass
        else:
            # 接口暂时不可用 → 回退到本地库，保证页面/导出仍有公司名
            stored = load_gsc_session()
            if stored.get("org_name") or stored.get("name"):
                user = {
                    "code": stored.get("code"), "name": stored.get("name"),
                    "orgName": stored.get("org_name"),
                    "tenantName": stored.get("tenant_name"),
                    "tenantId": stored.get("tenant_id"),
                    "mobilePhone": stored.get("mobile_phone"),
                }

    result = {"valid": valid, "session_id": session_id, "user": user,
              "ts": now, "session_changed": session_changed}
    with _LOCK:
        _STATE_CACHE = result if valid else {}
    return dict(result, cached=cached)


def cached_org_name():
    """读取当前公司名称：优先会话缓存，其次本地库；都没有返回空串。

    供 Excel 导出等后端场景注入甲方名，避免硬编码客户名称，且不触发网络请求。
    公司名取 user.name（公司全称），orgName 是组织角色名（如「竹木片供应商」），
    不作为公司名使用。
    """
    with _LOCK:
        user = _STATE_CACHE.get("user") or {}
    org = (user.get("name") or user.get("orgName") or user.get("org_name")
           ) if isinstance(user, dict) else None
    if org:
        return org
    stored = load_gsc_session()
    return (stored.get("name") or stored.get("org_name") or "")


def refresh_session(sso, force=False):
    """刷新/强制重登会话，返回结果 dict；会话有效且非强制时直接复用。"""
    st = get_state_with_cache(sso, force=force)
    if not force and st["valid"]:
        return {"ok": True, "reused": True,
                "cached": st.get("cached", False),
                "session_changed": st.get("session_changed", False),
                "session": {"valid": True, "session_id": st["session_id"]}}
    ok = sso.login(force=force)
    st = get_state_with_cache(sso, force=True)   # 登录后清空旧缓存并重新探测
    return {"ok": ok, "reused": False,
            "session_changed": st.get("session_changed", False),
            "session": {"valid": st["valid"], "session_id": st["session_id"]}}
