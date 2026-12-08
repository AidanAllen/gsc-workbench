"""回归基准：把当前库导出为快照，用于改动前后逐字段比对。

比对语义不是「完全一致」，而是「只增不减、不被改写」：
- 快照中存在的订单，现在必须仍存在 → 否则失败（记录丢失）
- 快照有值、现在为空           → 失败（被清空）
- 快照有值、现在值不同         → 警告（被改写，需人工判断是否源端修正）
- 快照为空、现在有值           → 正常（结算回填、照片补抓）

这样既能在正常运行带来的新数据面前保持稳定，又能抓住字段被改坏的每一种情况。
"""

import hashlib
import json
import os
import sqlite3
from datetime import datetime

# 参与比对的列（排除 extra_fields / raw_json 这类大字段，其余业务列全比）
COMPARE_FIELDS = [
    "bill_code", "sno", "vendor_name", "car_num", "queue_num",
    "queue_time", "enter_time", "out_time", "product_name",
    "gross_weight", "tare_weight", "net_weight", "deduct_weight",
    "settle_weight", "settle_price", "settle_amount", "total_deduct",
    "moisture",
    "deduct1", "deduct2", "deduct3", "deduct4", "deduct5",
    "deduct6", "deduct7", "deduct8", "deduct9",
]


def _blank(v):
    """空值判定：None 或去空格后为空串。数值 0 不算空。"""
    if v is None:
        return True
    if isinstance(v, str) and v.strip() == "":
        return True
    return False


def snapshot(db_path):
    """导出全表快照：{order_id: {列: 值}}，附生成时间与内容哈希。"""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT order_id, %s FROM track_pound ORDER BY order_id"
            % ", ".join(COMPARE_FIELDS))]
        n_order = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
    finally:
        conn.close()

    payload = {"rows": {r["order_id"]: {k: r.get(k) for k in COMPARE_FIELDS}
                        for r in rows}}
    digest = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    return {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "pound_count": len(rows),
        "order_count": n_order,
        "content_hash": digest,
        "rows": payload["rows"],
    }


def save(snap, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    return path


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def compare(db_path, snap):
    """当前库 vs 快照，返回差异报告。"""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        current = {r["order_id"]: dict(r) for r in conn.execute(
            "SELECT order_id, %s FROM track_pound" % ", ".join(COMPARE_FIELDS))}
    finally:
        conn.close()

    baseline = snap["rows"]
    missing, cleared, changed, filled = [], [], [], 0

    for oid, old in baseline.items():
        if oid not in current:
            missing.append((oid, old.get("bill_code")))
            continue
        now = current[oid]
        for col in COMPARE_FIELDS:
            before, after = old.get(col), now.get(col)
            if _blank(before):
                if not _blank(after):
                    filled += 1
                continue
            if _blank(after):
                cleared.append((oid, old.get("bill_code"), col, before, after))
            elif str(before) != str(after):
                changed.append((oid, old.get("bill_code"), col, before, after))

    added = [oid for oid in current if oid not in baseline]
    return {
        "baseline_count": len(baseline),
        "current_count": len(current),
        "missing": missing,
        "cleared": cleared,
        "changed": changed,
        "added_count": len(added),
        "filled_count": filled,
        "ok": not missing and not cleared,
    }


def format_report(rep, changed_limit=15):
    """把差异报告格式化为可读文本。"""
    lines = [
        "基准 %d 条 / 当前 %d 条 / 新增 %d 条 / 空值回填 %d 处"
        % (rep["baseline_count"], rep["current_count"],
           rep["added_count"], rep["filled_count"]),
    ]
    if rep["missing"]:
        lines.append("记录丢失 %d 条（失败）：" % len(rep["missing"]))
        for oid, bc in rep["missing"][:changed_limit]:
            lines.append("  - %s %s" % (bc, oid))
    if rep["cleared"]:
        lines.append("字段被清空 %d 处（失败）：" % len(rep["cleared"]))
        for oid, bc, col, before, after in rep["cleared"][:changed_limit]:
            lines.append("  - %s %s: %r -> %r" % (bc, col, before, after))
    if rep["changed"]:
        lines.append("字段被改写 %d 处（需人工判断）：" % len(rep["changed"]))
        for oid, bc, col, before, after in rep["changed"][:changed_limit]:
            lines.append("  - %s %s: %r -> %r" % (bc, col, before, after))
        if len(rep["changed"]) > changed_limit:
            lines.append("  … 另有 %d 处未列出" % (len(rep["changed"]) - changed_limit))
    if rep["ok"] and not rep["changed"]:
        lines.append("结论：无差异，基准全部通过")
    elif rep["ok"]:
        lines.append("结论：无丢失、无清空，但存在改写，需逐条确认")
    else:
        lines.append("结论：未通过（存在丢失或清空）")
    return "\n".join(lines)
