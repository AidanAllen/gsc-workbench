"""质检扣点值（结算口径）统一映射 —— 网站详情页 / Excel 导出共用。

【权威依据】登录 GSC 抓取表单设计元数据（MobileForm/getAll，
styleId=6db5f9d8-7693-4efa-a79b-b2cf2da08e8b）得到的官方字段 label：

  扣点「值」字段（进结算）：
    UDEC11 过大片扣点 / UDEC12 木屑碎末扣点(一段) / UDEC13 木屑碎末二段
    UDEC14 树皮树枝扣点(一段) / UDEC15 树皮树枝二段 / UDEC16 木节扣点
    UDEC17 腐材扣点 / UDEC18 杂物扣点 / UDEC19 杂物个数扣点
    UDEC20 非合约木片扣点 / UDEC21 超大片扣点 / UDEC22 过大片扣点(杂木竹类)
  扣点「率」字段（仅质检参考，不进结算）：
    LARGEAREA 过大片 / BARK 树皮 / INEPTMATERIAL 腐材 /
    BAMBOOCHIPS 杂木片 / BAMBOOJOINT 竹节 / SHAVINGS 竹屑
  「量」字段（非扣点）：
    UDEC1 杂物个数 / UDEC2 非针叶木木片量
"""

import json

# 扣点键 -> extra_fields 里的 UDEC 候选字段（按优先级）；二段字段在一段缺失时补充
UDEC_CANDIDATES = {
    "deduct1": ["UDEC12", "UDEC13"],            # 木屑/碎末
    "deduct2": ["UDEC11", "UDEC22"],            # 过大片
    "deduct3": ["UDEC17"],                       # 腐材
    "deduct4": ["UDEC16"],                       # 木节
    "deduct5": ["UDEC14", "UDEC15"],            # 树皮/树枝
    "deduct6": ["UDEC19"],                       # 杂物个数
    "deduct7": ["UDEC18"],                       # 杂物
    "deduct8": ["UDEC20", "UDEC2"],             # 非合约木片：12 月起用 UDEC20 扣点，11 月为 UDEC2
    "deduct9": ["UDEC21"],                       # 超大片
}

DEDUCT_LABELS = {
    "deduct1": "木屑/碎末扣点",
    "deduct2": "过大片扣点",
    "deduct3": "腐材扣点",
    "deduct4": "木节扣点",
    "deduct5": "树皮/树枝扣点",
    "deduct6": "杂物个数扣点",
    "deduct7": "杂物扣点",
    "deduct8": "非合约木片扣点",
    "deduct9": "超大片扣点",
}

# 旧版抓取（2026-12-07 18:45 之前）把 UDEC12 / UDEC18 / UDEC2 映射进了 deduct 列、
# extra_fields 里不留原值，且 deduct2/3/5/8 混存了「率」。旧行里只有下面三列
# 存的是可靠的「值」，extra 取不到时才回退到这里；新版抓取的行 extra 里始终有 UDEC 原值。
LEGACY_COL_FALLBACK = {
    "deduct1": "deduct1",   # 木屑
    "deduct7": "deduct7",   # 杂物
    "deduct8": "deduct6",   # 非合约木片（旧行的 UDEC2 值）
}


def _num(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None


def _extra_of(pound):
    """取出磅单行的原始 GSC 字段 dict。"""
    e = pound.get("extra_fields")
    if isinstance(e, dict):
        return e
    if isinstance(e, str) and e:
        try:
            return json.loads(e) or {}
        except (ValueError, TypeError):
            return {}
    return {}


def _pick(extra, keys):
    """按优先级取第一个非零候选；全为 0 时取第一个存在的候选；都不存在返回 None。"""
    first = None
    for key in keys:
        n = _num(extra.get(key))
        if n is None:
            continue
        if n:
            return n
        if first is None:
            first = n
    return first


def quality_deduct_values(pound):
    """返回 9 个结算扣点值 dict，键为 deduct1~deduct9。

    扣点值来自 extra_fields 里的 UDEC 字段（扣点「率」字段一律不采用）；
    仅对旧版抓取的行，按 LEGACY_COL_FALLBACK 回退到 deduct 列。
    """
    extra = _extra_of(pound)
    # 旧版抓取的行没有 UDEC12 原值（它被映射进了 deduct1 列）
    legacy = "UDEC12" not in extra
    out = {}
    for col, keys in UDEC_CANDIDATES.items():
        val = _pick(extra, keys)
        if legacy and not val and col in LEGACY_COL_FALLBACK:
            val = _num(pound.get(LEGACY_COL_FALLBACK[col]))
        out[col] = round(val, 2) if val else 0.0
    return out
