"""GSC 当前用户身份（creatorId / userToken）。

身份不在 .env 配置：登录后从 GSC 的
/api/runtime/sys/v1.0/userinfos/data 自动获取 userInfo.id，并持久化到本地库
gsc_session.creator_id；进程重启后首次读取会自动从库中回填。

【单一可信来源】抓取侧与加密侧统一从这里读取，禁止在别处内联缓存一份。
"""

import threading

from . import config

_lock = threading.Lock()
_creator_id = ""


def get_creator_id():
    """返回当前用户 ID：优先内存，其次本地库 gsc_session.creator_id，都没有返回空串。"""
    global _creator_id
    with _lock:
        if _creator_id:
            return _creator_id
    try:
        from . import common  # 延迟导入，避免 common <-> identity 循环引用
        stored = common.load_creator_id()
    except Exception:
        stored = ""
    if stored:
        with _lock:
            if not _creator_id:
                _creator_id = stored
            return _creator_id
    with _lock:
        return _creator_id


def set_creator_id(value):
    """登录成功后写入真实用户 ID，并同步持久化到本地库。空值忽略。"""
    global _creator_id
    if not value:
        return
    value = str(value).strip()
    if not value:
        return
    with _lock:
        changed = _creator_id != value
        _creator_id = value
    if changed:
        try:
            from . import common  # 延迟导入，避免循环引用
            common.save_creator_id(value)
        except Exception:
            pass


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
