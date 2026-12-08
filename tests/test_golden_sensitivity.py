"""回归夹具自身的灵敏度测试（双向验证）。

夹具一旦加了「放行规则」，最危险的是放得太宽：真正的改坏也被静默放过。
本脚本在项目库副本上构造 8 个场景，逐个断言 compare() 的判定结果，
确保「破坏必抓到、正常变化不误报」。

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

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "golden_snapshot.json")
PROD_DB = os.path.join(ROOT, "gsc_orders.db")


def _fresh(tag):
    path = os.path.join(tempfile.gettempdir(), "gsc_sens_%s.db" % tag)
    if os.path.exists(path):
        os.remove(path)
    shutil.copy(PROD_DB, path)
    return path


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
        return conn.execute(sql, args).fetchone()[0]
    finally:
        conn.close()


def main():
    snap = g.load(FIXTURE)
    results = []
    made = []

    def check(label, rep, *, ok=None, missing=None, cleared=None,
              changed=None, settlement=None):
        actual = {
            "ok": rep["ok"], "missing": len(rep["missing"]),
            "cleared": len(rep["cleared"]), "changed": len(rep["changed"]),
            "settlement": len(rep.get("settlement_filled", [])),
        }
        expect = {"ok": ok, "missing": missing, "cleared": cleared,
                  "changed": changed, "settlement": settlement}
        bad = {k: (actual[k], v) for k, v in expect.items()
               if v is not None and actual[k] != v}
        results.append((label, not bad))
        print("%-4s %-34s %s" % ("PASS" if not bad else "FAIL", label,
              " ".join("%s=%s" % (k, actual[k]) for k in
                       ("ok", "missing", "cleared", "changed", "settlement"))))
        if bad:
            print("      期望不符:", bad)

    # 找一条「已结算」行做改写类破坏，找一条「未结算」行做回填类放行
    settled_oid = _one(PROD_DB,
        "SELECT order_id FROM track_pound WHERE settle_weight IS NOT NULL "
        "AND TRIM(settle_weight)<>'' AND CAST(total_deduct AS REAL)>0 LIMIT 1")
    unsettled_oid = _one(PROD_DB,
        "SELECT order_id FROM track_pound WHERE is_unsettled=1 LIMIT 1")
    assert settled_oid and unsettled_oid, "库里需同时存在已结算与未结算样本"

    # 1 基线：无任何破坏，应通过且零改写
    p = _fresh("baseline"); made.append(p)
    check("1 未破坏", g.compare(p, snap), ok=True, missing=0, cleared=0, changed=0)

    # 2 清空已结算字段 → 失败
    p = _fresh("clear"); made.append(p)
    _sql(p, "UPDATE track_pound SET settle_weight='' WHERE order_id=?", (settled_oid,))
    check("2 清空结算重量", g.compare(p, snap), ok=False, cleared=1)

    # 3 改写毛重（非结算字段）→ 必须抓到，放行规则不得覆盖它
    p = _fresh("gross"); made.append(p)
    _sql(p, "UPDATE track_pound SET gross_weight='99999' WHERE order_id=?", (settled_oid,))
    check("3 改写毛重", g.compare(p, snap), ok=True, changed=1)

    # 4 删除整条 → 失败
    p = _fresh("delete"); made.append(p)
    _sql(p, "DELETE FROM track_pound WHERE order_id=?", (settled_oid,))
    check("4 删除整条记录", g.compare(p, snap), ok=False, missing=1)

    # 5 结算跃迁回填（占位零 → 真实值）→ 放行，归入 settlement_filled
    p = _fresh("settle"); made.append(p)
    _sql(p, "UPDATE track_pound SET settle_weight='23.291', total_deduct='49.39', "
            "moisture='46.59', deduct1='1.25' WHERE order_id=?", (unsettled_oid,))
    rep5 = g.compare(p, snap)
    # settlement 数量取决于该行快照里有多少个占位零字段，至少 1 且不得进 changed
    ok5 = rep5["ok"] and len(rep5["changed"]) == 0 and len(rep5["settlement_filled"]) >= 1
    results.append(("5 结算跃迁回填", ok5))
    print("%-4s %-34s ok=%s changed=%s settlement=%s" %
          ("PASS" if ok5 else "FAIL", "5 结算跃迁回填", rep5["ok"],
           len(rep5["changed"]), len(rep5["settlement_filled"])))

    # 6 反例：已结算行（无跃迁）把占位零改成非零 → 仍必须抓到
    p = _fresh("nojump"); made.append(p)
    _sql(p, "UPDATE track_pound SET deduct1='7.77' WHERE order_id=?", (settled_oid,))
    rep6 = g.compare(p, snap)
    ok6 = any(x[2] == "deduct1" for x in rep6["changed"])
    results.append(("6 已结算行改写必抓到", ok6))
    print("%-4s %-34s changed=%s" %
          ("PASS" if ok6 else "FAIL", "6 已结算行改写必抓到", len(rep6["changed"])))

    # 7 反例：结算跃迁时改写「非结算字段」→ 仍必须抓到
    p = _fresh("jumpgross"); made.append(p)
    _sql(p, "UPDATE track_pound SET settle_weight='23.291', total_deduct='49.39', "
            "gross_weight='88888' WHERE order_id=?", (unsettled_oid,))
    rep7 = g.compare(p, snap)
    ok7 = any(x[2] == "gross_weight" for x in rep7["changed"])
    results.append(("7 跃迁时改写非结算字段必抓到", ok7))
    print("%-4s %-34s changed=%s settlement=%s" %
          ("PASS" if ok7 else "FAIL", "7 跃迁时改写非结算字段必抓到",
           len(rep7["changed"]), len(rep7.get("settlement_filled", []))))

    # 8 正常变化：新增一条磅单 → 放行
    p = _fresh("add"); made.append(p)
    _sql(p, "INSERT INTO track_pound (order_id,bill_code,sno,gross_weight) "
            "VALUES ('SENS-NEW-1','MPSENS1','SNSENS1','10')")
    check("8 新增磅单", g.compare(p, snap), ok=True, missing=0, cleared=0, changed=0)

    for path in made:
        try:
            os.remove(path)
        except OSError:
            pass

    passed = sum(1 for _, ok in results if ok)
    print("\n合计 %d 项，通过 %d 项" % (len(results), passed))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
