"""质检扣点值（结算口径）唯一映射 —— 网站详情页 / Excel 导出 / 写入侧共用。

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

【单一可信来源】本模块的 DEDUCT_FIELDS 是九个扣点字段的唯一定义处。
读取侧（quality_deduct_values）、标签（DEDUCT_LABELS）、候选（UDEC_CANDIDATES）、
旧版回退（LEGACY_COL_FALLBACK）、写入侧列映射（POUND_UDEC_FIELDS）全部由它派生，
禁止在任何其他模块内联维护一份。修改口径只改这里并递增 MAPPING_VERSION。
"""

import json

# 版本号：口径发生任何变更都必须 +1，并在 tests/test_deduct_mapping.py 留回归用例
MAPPING_VERSION = 4

# (结算列名, 中文标签, UDEC 候选[按优先级], 旧版回退列或 None)
# 顺序即页面与 Excel 的展示顺序，不可随意调整。
DEDUCT_FIELDS = (
    ("deduct1", "木屑/碎末扣点",   ("UDEC12", "UDEC13"), "deduct1"),
    ("deduct2", "过大片扣点",      ("UDEC11", "UDEC22"), None),
    ("deduct3", "腐材扣点",        ("UDEC17",),          None),
    ("deduct4", "木节扣点",        ("UDEC16",),          None),
    ("deduct5", "树皮/树枝扣点",   ("UDEC14", "UDEC15"), None),
    ("deduct6", "杂物个数扣点",    ("UDEC19",),          None),
    ("deduct7", "杂物扣点",        ("UDEC18",),          "deduct7"),
    ("deduct8", "非合约木片扣点",  ("UDEC20", "UDEC2"),  "deduct6"),
    ("deduct9", "超大片扣点",      ("UDEC21",),          None),
)

# ---- 以下均为派生视图，保留名字以兼容既有调用方，勿在别处重新定义 ----

# 扣点列 -> extra_fields 里的 UDEC 候选（按优先级）；二段字段在一段缺失时补充
UDEC_CANDIDATES = {col: list(keys) for col, _label, keys, _legacy in DEDUCT_FIELDS}

# ---- 对账单扣点口径（Excel 导出用，与质检扣点「值」口径不同） ----
# 官方木片对账单的 7 个扣点列，直接取磅单 UDEC 原始字段，不经过 deduct1~9：
#   非合约木片 -> UDEC2（非针叶木木片量！不是 UDEC20 非合约木片扣点）
#   过大片 -> UDEC11 / 木屑 -> UDEC12 / 树皮 -> UDEC14 /
#   木节 -> UDEC16 / 腐材 -> UDEC17 / 杂物 -> UDEC18
# 依据：2026-12-12 用官方对账单（示例纸厂-示例客户 11.26-11.30 / 12.01-12.06）逐列比对
# 磅单接口实时值，UDEC2 等 13 列全部吻合。
# 关键：对账单「非合约木片」取 UDEC2（量），页面质检扣点「非合约木片扣点」取
# UDEC20（扣点），二者是不同字段，不可混用。
STATEMENT_DEDUCT_COLS = (
    ("非合约木片", "UDEC2"),
    ("过大片", "UDEC11"),
    ("木屑", "UDEC12"),
    ("树皮", "UDEC14"),
    ("木节", "UDEC16"),
    ("腐材", "UDEC17"),
    ("杂物", "UDEC18"),
)

# 扣点列 -> 中文标签（web/orders_service.py 用它生成页面字段结构）
DEDUCT_LABELS = {col: label for col, label, _keys, _legacy in DEDUCT_FIELDS}

# 旧版抓取（2026-12-07 18:45 之前）把 UDEC12 / UDEC18 / UDEC2 映射进了 deduct 列、
# extra_fields 里不留原值，且 deduct2/3/5/8 混存了「率」。旧行里只有下面三列
# 存的是可靠的「值」，extra 取不到时才回退到这里；新版抓取的行 extra 里始终有 UDEC 原值。
LEGACY_COL_FALLBACK = {col: legacy for col, _label, _keys, legacy in DEDUCT_FIELDS
                       if legacy is not None}

# 写入侧：GSC 接口字段 -> track_pound 列名，取每个扣点的首选 UDEC 字段。
# track.py 的 POUND_FIELD_MAP 直接展开它，避免「读写两处各维护一份映射」。
POUND_UDEC_FIELDS = {keys[0]: col for col, _label, keys, _legacy in DEDUCT_FIELDS}

# ---- 扩展扣点（页面展示口径，不进对账单结算） ----
# 官方磅单页按「产品类型」互斥展示两组扣点（靠前端 hide 条件切换）：
#   木片类（PAPERTYPE != 竹类 b5f9abcb-bdf2-d6dd-1ccc-981bae23f3a5）：
#       9 个基础扣点 + UDEC34 发霉发黑片扣点
#   竹类（PAPERTYPE == 竹类）：UDEC27/26/22/25/23/21 六个竹类扣点
# 这些扩展扣点只用于页面展示、直接从 extra_fields 取原始 UDEC 值，
# 不进 DEDUCT_FIELDS（结算/对账单口径），None 保持 None（前端显示「—」）。
BAMBOO_DEDUCT_FIELDS = (
    ("UDEC27", "杂物扣点"),
    ("UDEC26", "废竹料扣点"),
    ("UDEC22", "过大片扣点"),
    ("UDEC25", "竹节扣点"),
    ("UDEC23", "竹屑扣点"),
    ("UDEC21", "超大片扣点"),
)
WOOD_EXTRA_DEDUCT = ("UDEC34", "发霉发黑片扣点")

# 竹类产品类型 ID（官方 PAPERTYPE 下拉值）。用于判断磅单按「木片类」还是
# 「竹类」展示扣点组：两组互斥，靠前端 hide 条件切换。
BAMBOO_PAPERTYPE_ID = "b5f9abcb-bdf2-d6dd-1ccc-981bae23f3a5"

# 磅单确认状态「9」——只有 STATUS=="9" 官方才显示扣点区块（hide 含 STATUS!="9"）。
POUND_CONFIRMED_STATUS = "9"

# 需要原样保留进 extra_fields 的 UDEC 字段全集（含二段、历史量口径 UDEC2 与扩展扣点）。
# 读取侧 _pick 依赖这些原值，写入侧不能漏。
UDEC_EXTRA_KEYS = tuple(sorted(
    {key for _col, _label, keys, _legacy in DEDUCT_FIELDS for key in keys}
    | {"UDEC1", "UDEC5", "UDEC6"}
    | {key for key, _label in BAMBOO_DEDUCT_FIELDS}
    | {WOOD_EXTRA_DEDUCT[0]}
))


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
    仅对旧版抓取的行，按 DEDUCT_FIELDS 中的旧版回退列取值。
    """
    extra = _extra_of(pound)
    # 旧版抓取的行没有 UDEC12 原值（它被映射进了 deduct1 列）
    legacy = "UDEC12" not in extra
    out = {}
    for col, _label, keys, legacy_col in DEDUCT_FIELDS:
        val = _pick(extra, keys)
        if legacy and not val and legacy_col:
            val = _num(pound.get(legacy_col))
        out[col] = round(val, 2) if val else 0.0
    return out


def statement_deduct_values(pound):
    """返回对账单口径的 7 个扣点值 dict，键为 UDEC 字段名。

    与 quality_deduct_values（质检扣点口径，deduct1~9）不同：这里直接取
    磅单 UDEC 原始字段，其中「非合约木片」取 UDEC2（非针叶木木片量），
    与官方对账单逐列一致。None 保持 None（导出留空），不做 0 兜底。
    """
    extra = _extra_of(pound)
    return {key: _num(extra.get(key)) for _label, key in STATEMENT_DEDUCT_COLS}


def bamboo_deduct_values(pound):
    """返回扩展扣点的原始值 dict（页面展示口径，键为 UDEC 字段名）。

    含 6 个竹类扣点 + UDEC34 发霉发黑片，直接从 extra_fields 取原始值；
    不进结算、不做 0 兜底，None 保持 None（前端显示「—」）。
    """
    extra = _extra_of(pound)
    out = {}
    for key, _label in BAMBOO_DEDUCT_FIELDS:
        out[key] = _num(extra.get(key))
    out[WOOD_EXTRA_DEDUCT[0]] = _num(extra.get(WOOD_EXTRA_DEDUCT[0]))
    return out
