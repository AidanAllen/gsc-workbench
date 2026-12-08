"""字段映射契约测试：锁定九个结算扣点的唯一口径。

不依赖生产库，用固定样本验证：
1. DEDUCT_FIELDS 是唯一来源，所有对外视图都由它派生（禁止别处内联）
2. quality_deduct_values 的候选优先级、二段补位、旧版回退、占位零、率字段
3. 写入侧 POUND_FIELD_MAP 的扣点段与读取侧共用同一来源

口径变更须递增 MAPPING_VERSION 并同步修改本文件，否则视为回归失败。
用法：python tests/test_deduct_mapping.py
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from gsc_login import deduct as d            # noqa: E402
from gsc_login import track as t             # noqa: E402

RESULTS = []


def check(label, actual, expect):
    ok = actual == expect
    RESULTS.append((label, ok))
    print("%-4s %-42s %s" % ("PASS" if ok else "FAIL", label,
          "" if ok else "得到 %r，期望 %r" % (actual, expect)))


def pound(extra=None, cols=None):
    """构造一行磅单：extra_fields 为原始 UDEC dict，cols 为旧版 deduct 列。"""
    row = {"extra_fields": json.dumps(extra or {}, ensure_ascii=False)}
    row.update(cols or {})
    return row


def main():
    # ---- 1. 单一来源：结构、顺序、派生视图 ----
    check("MAPPING_VERSION 锁定为 2", d.MAPPING_VERSION, 2)
    check("扣点字段共 9 个", len(d.DEDUCT_FIELDS), 9)
    check("列顺序为 deduct1~9",
          [col for col, _l, _k, _g in d.DEDUCT_FIELDS],
          ["deduct%d" % i for i in range(1, 10)])
    check("UDEC_CANDIDATES 由 DEDUCT_FIELDS 派生",
          d.UDEC_CANDIDATES,
          {col: list(keys) for col, _l, keys, _g in d.DEDUCT_FIELDS})
    check("DEDUCT_LABELS 由 DEDUCT_FIELDS 派生",
          d.DEDUCT_LABELS,
          {col: label for col, label, _k, _g in d.DEDUCT_FIELDS})
    check("LEGACY_COL_FALLBACK 由 DEDUCT_FIELDS 派生",
          d.LEGACY_COL_FALLBACK,
          {col: legacy for col, _l, _k, legacy in d.DEDUCT_FIELDS if legacy})
    check("POUND_UDEC_FIELDS 取每个扣点首选 UDEC",
          d.POUND_UDEC_FIELDS,
          {keys[0]: col for col, _l, keys, _g in d.DEDUCT_FIELDS})
    all_keys = {k for _c, _l, keys, _g in d.DEDUCT_FIELDS for k in keys}
    check("UDEC_EXTRA_KEYS 覆盖全部候选（不漏存原值）",
          all_keys.issubset(set(d.UDEC_EXTRA_KEYS)), True)
    check("写入侧扣点段与读取侧同源",
          {k: v for k, v in t.POUND_FIELD_MAP.items() if k.startswith("UDEC") and v.startswith("deduct")},
          d.POUND_UDEC_FIELDS)
    check("上游标签引用同一对象", __import__("web.orders_service", fromlist=["x"]).DEDUCT_LABELS
          is d.DEDUCT_LABELS, True)

    # ---- 2. 新版行：完整 UDEC 候选按优先级取值 ----
    full = {
        "UDEC12": "1.5", "UDEC13": "0",     # 木屑一段/二段
        "UDEC11": "2.25", "UDEC22": "0",   # 过大片/杂木竹备用
        "UDEC17": "3.1", "UDEC16": "0",    # 腐材/木节
        "UDEC14": "0.5", "UDEC15": "0",    # 树皮一段/二段
        "UDEC19": "0", "UDEC18": "0.7",    # 杂物个数/杂物
        "UDEC20": "1.2", "UDEC21": "0",    # 非合约木片/超大片
    }
    check("新版行九字段取值", d.quality_deduct_values(pound(full)), {
        "deduct1": 1.5, "deduct2": 2.25, "deduct3": 3.1, "deduct4": 0.0,
        "deduct5": 0.5, "deduct6": 0.0, "deduct7": 0.7, "deduct8": 1.2,
        "deduct9": 0.0,
    })

    # ---- 3. 二段补位：一段为 0 时取二段 ----
    check("木屑二段补位", d.quality_deduct_values(pound(
        {"UDEC12": "0", "UDEC13": "0.8"}))["deduct1"], 0.8)
    check("树皮二段补位", d.quality_deduct_values(pound(
        {"UDEC14": "0", "UDEC15": "0.6"}))["deduct5"], 0.6)
    check("过大片杂木竹备用补位", d.quality_deduct_values(pound(
        {"UDEC11": "0", "UDEC22": "0.45"}))["deduct2"], 0.45)

    # ---- 4. 旧版行：无 UDEC 原值时回退到旧列 ----
    legacy = d.quality_deduct_values(pound(
        extra=None,
        cols={"deduct1": "4.4", "deduct7": "0.6", "deduct6": "2.1", "deduct2": "9.9"}))
    check("旧版行 木屑回退 deduct1", legacy["deduct1"], 4.4)
    check("旧版行 杂物回退 deduct7", legacy["deduct7"], 0.6)
    check("旧版行 非合约木片回退 deduct6", legacy["deduct8"], 2.1)
    check("旧版行 不在白名单的列不回退", legacy["deduct2"], 0.0)

    # ---- 5. 率字段一律不进结算 ----
    rates = d.quality_deduct_values(pound(
        {"LARGEAREA": "99", "BARK": "88", "INEPTMATERIAL": "77",
         "BAMBOOCHIPS": "66", "BAMBOOJOINT": "55", "SHAVINGS": "44"}))
    check("扣点率字段全部不采用", all(v == 0.0 for v in rates.values()), True)

    # ---- 6. 历史量口径 UDEC2 作非合约木片候选 ----
    check("UDEC2 历史量口径仍可取",
          d.quality_deduct_values(pound({"UDEC2": "3.3"}))["deduct8"], 3.3)
    check("UDEC20 优先于 UDEC2",
          d.quality_deduct_values(pound({"UDEC20": "1.1", "UDEC2": "3.3"}))["deduct8"], 1.1)

    # ---- 7. 数值解析与占位零 ----
    check("带千分位逗号可解析", d.quality_deduct_values(pound({"UDEC12": "1,234.56"}))["deduct1"], 1234.56)
    check("非法值按 0 处理", d.quality_deduct_values(pound({"UDEC12": "abc"}))["deduct1"], 0.0)
    check("全候选为零取 0 不报错", d.quality_deduct_values(pound(
        {"UDEC12": "0.00", "UDEC13": "0"}))["deduct1"], 0.0)
    check("extra_fields 为 dict 也可读",
          d.quality_deduct_values({"extra_fields": {"UDEC12": "2.5"}})["deduct1"], 2.5)
    check("extra_fields 损坏时降级为空",
          d.quality_deduct_values({"extra_fields": "{bad json"})["deduct1"], 0.0)

    passed = sum(1 for _, ok in RESULTS if ok)
    print("\n合计 %d 项，通过 %d 项" % (len(RESULTS), passed))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
