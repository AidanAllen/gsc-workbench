"""GSC 当前用户身份（creatorId / userToken）。

正常无需在 .env 配置 GSC_CREATOR_ID：登录后从 GSC 的
/api/runtime/sys/v1.0/userinfos/data 自动获取 userInfo.id。
.env 里的值仅作为尚未登录时的兼容回退。

【单一可信来源】抓取侧与加密侧统一从这里读取，禁止在别处内联缓存一份。
"""

import threading

from . import config

_lock = threading.Lock()
_creator_id = (config.env_value("GSC_CREATOR_ID") or "").strip()


def get_creator_id():
    """返回当前用户 ID；尚未登录且 .env 未配置时返回空串。"""
    with _lock:
        return _creator_id


def set_creator_id(value):
    """登录成功后写入真实用户 ID。空值忽略。"""
    global _creator_id
    if not value:
        return
    with _lock:
        _creator_id = str(value).strip()


def ensure_from_session(session):
    """从已登录的 GSC 会话读取用户 ID 并写入；失败时保留现有值。

    返回当前生效的用户 ID，便于调用方判断是否为期望值。
    """
    try:
        resp = session.get(
            config.BASE_URL + "/api/runtime/sys/v1.0/userinfos/data",
            headers={"Accept": "application/json"},
            timeout=15,
        )
        if resp.status_code == 200:
            info = (resp.json() or {}).get("userInfo") or {}
            cid = info.get("id") or info.get("userId")
            if cid:
                set_creator_id(cid)
    except Exception:
        pass
    return get_creator_id()
