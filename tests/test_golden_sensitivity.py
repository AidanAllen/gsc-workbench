"""回归夹具自身的灵敏度测试（双向验证）。

夹具一旦加了「放行规则」，最危险的是放得太宽：真正的改坏也被静默放过。
本脚本构造 9 个场景，逐个断言 compare() 的判定结果，
确保「破坏必抓到、正常变化不误报」。

关键设计：测试开始时把生产库复制为一份「母本」，并由母本生成基准快照。
每个场景都从母本复制一份、只施加本场景的破坏，再与同一份基准比对。
这样基线永远干净，不受生产库在测试期间被定时任务继续写入的影响。

用法（项目根目录）：python tests/test_golden_sensitivity.py
返回码 0 = 全部符合预期。
"""

import os
import shutil
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests import golden_utils as g          # noqa: E402

PROD_DB = os.path.join(ROOT, "gsc_orders.db")
TMP = tempfile.gettempdir()
MASTER = os.path.join(TMP, "gsc_sens_master.db")


def _sql(path, statement, args=()):
    conn = sqlite3.connect(path)
    try:
        conn.execute(statement, args)
        conn.commit()
    finally:
        conn.close()


def _one(path, sql, args=()):
    conn = sqlite3.connect(path)
    try:
        row = conn.execute(sql, args).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def _fresh(tag, master):
    """从母本复制一份干净副本，母本在测试期间不再变化。"""
    path = os.path.join(TMP, "gsc_sens_%s.db" % tag)
    if os.path.exists(path):
        os.remove(path)
    shutil.copy(master, path)
    return path


def main():
    # 固定母本 + 由母本生成基准快照（所有场景共用，保证基线干净）
    if os.path.exists(MASTER):
        os.remove(MASTER)
    shutil.copy(PROD_DB, MASTER)
    snap = g.snapshot(MASTER)
    print("母本：%d 条磅单 / %d 条订单 / 哈希 %s\n"
          % (snap["pound_count"], snap["order_count"], snap["content_hash"]))

    results, made = [], []

    def check(label, rep, *, ok=None, missing=None, cleared=None,
              changed=None, backfill=None):
        actual = {
            "ok": rep["ok"], "missing": len(rep["missing"]),
            "cleared": len(rep["cleared"]), "changed": len(rep["changed"]),
            "backfill": len(rep.get("zero_backfill", [])),
        }
        expect = {"ok": ok, "missing": missing, "cleared": cleared,
                  "changed": changed, "backfill": backfill}
        bad = {k: (actual[k], v) for k, v in expect.items()
               if v is not None and actual[k] != v}
        results.append((label, not bad))
        print("%-4s %-36s %s" % ("PASS" if not bad else "FAIL", label,
              " ".join("%s=%s" % (k, actual[k]) for k in
                       ("ok", "missing", "cleared", "changed", "backfill"))))
        if bad:
            print("      期望不符:", bad)

    # 各类样本行
    settled_oid = _one(MASTER,
        "SELECT order_id FROM track_pound WHERE settle_weight IS NOT NULL "
        "AND TRIM(settle_weight)<>'' AND CAST(total_deduct AS REAL)>0 LIMIT 1")
    zero_moisture_oid = _one(MASTER,
        "SELECT order_id FROM track_pound WHERE CAST(moisture AS REAL)=0 "
        "OR TRIM(COALESCE(moisture,''))='' LIMIT 1")
    assert settled_oid, "母本需含已结算样本"
    assert zero_moisture_oid, "母本需含水分占位零样本"

    # 1 基线：无任何破坏，应零差异
    p = _fresh("baseline", MASTER); made.append(p)
    check("1 未破坏（基线干净）", g.compare(p, snap),
          ok=True, missing=0, cleared=0, changed=0, backfill=0)

    # 2 清空已结算字段 → 失败
    p = _fresh("clear", MASTER); made.append(p)
    _sql(p, "UPDATE track_pound SET settle_weight='' WHERE order_id=?", (settled_oid,))
    check("2 清空结算重量", g.compare(p, snap), ok=False, cleared=1)

    # 3 改写非结算字段 → 必抓到
    p = _fresh("gross", MASTER); made.append(p)
    _sql(p, "UPDATE track_pound SET gross_weight='99999' WHERE order_id=?", (settled_oid,))
    check("3 改写毛重（非结算字段）", g.compare(p, snap), changed=1)

    # 4 删除整条 → 失败
    p = _fresh("delete", MASTER); made.append(p)
    _sql(p, "DELETE FROM track_pound WHERE order_id=?", (settled_oid,))
    check("4 删除整条记录", g.compare(p, snap), ok=False, missing=1)

    # 5 结算类字段占位零 → 非零（质检分批回填）→ 放行且留痕
    p = _fresh("backfill", MASTER); made.append(p)
    _sql(p, "UPDATE track_pound SET settle_weight='23.291', total_deduct='49.39', "
            "moisture='46.59', deduct1='1.25' WHERE order_id=?", (zero_moisture_oid,))
    rep5 = g.compare(p, snap)
    ok5 = (rep5["ok"] and len(rep5["changed"]) == 0
           and len(rep5["zero_backfill"]) >= 1)
    results.append(("5 结算占位零回填", ok5))
    print("%-4s %-36s ok=%s changed=%s backfill=%s" %
          ("PASS" if ok5 else "FAIL", "5 结算占位零回填", rep5["ok"],
           len(rep5["changed"]), len(rep5["zero_backfill"])))

    # 6 关键反例：非零有效值 → 另一个非零值，必须抓到（防改坏）
    p = _fresh("rewrite", MASTER); made.append(p)
    _sql(p, "UPDATE track_pound SET settle_weight='99999' WHERE order_id=?", (settled_oid,))
    rep6 = g.compare(p, snap)
    ok6 = any(x[2] == "settle_weight" for x in rep6["changed"])
    results.append(("6 非零值被改写必抓到", ok6))
    print("%-4s %-36s changed=%s" %
          ("PASS" if ok6 else "FAIL", "6 非零值被改写必抓到", len(rep6["changed"])))

    # 7 反例：回填同时改坏非结算字段 → 仍必须抓到
    p = _fresh("mixed", MASTER); made.append(p)
    _sql(p, "UPDATE track_pound SET settle_weight='23.291', total_deduct='49.39', "
            "gross_weight='88888' WHERE order_id=?", (zero_moisture_oid,))
    rep7 = g.compare(p, snap)
    ok7 = any(x[2] == "gross_weight" for x in rep7["changed"])
    results.append(("7 回填时改坏非结算字段必抓到", ok7))
    print("%-4s %-36s changed=%s backfill=%s" %
          ("PASS" if ok7 else "FAIL", "7 回填时改坏非结算字段必抓到",
           len(rep7["changed"]), len(rep7.get("zero_backfill", []))))

    # 8 正常变化：新增一条磅单 → 放行
    p = _fresh("add", MASTER); made.append(p)
    _sql(p, "INSERT INTO track_pound (order_id,bill_code,sno,gross_weight) "
            "VALUES ('SENS-NEW-1','MPSENS1','SNSENS1','10')")
    check("8 新增磅单", g.compare(p, snap), ok=True, missing=0, cleared=0, changed=0)

    # 9 结算类字段被清空（非零 → 空）→ 失败，不得因「结算字段」被放行
    p = _fresh("clearsett", MASTER); made.append(p)
    _sql(p, "UPDATE track_pound SET total_deduct='' WHERE order_id=?", (settled_oid,))
    check("9 结算字段被清空", g.compare(p, snap), ok=False, cleared=1)

    for path in made + [MASTER]:
        try:
            os.remove(path)
        except OSError:
            pass

    passed = sum(1 for _, ok in results if ok)
    print("\n合计 %d 项，通过 %d 项" % (len(results), passed))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
