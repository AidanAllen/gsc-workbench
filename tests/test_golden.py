"""基准回归：改动前后逐字段比对 track_pound。

用法（在项目根目录执行）：
    python tests/test_golden.py --update   # 生成 / 刷新基准，仅在确认当前数据正确时使用
    python tests/test_golden.py            # 比对当前库与基准，返回码 0 表示通过

判定口径见 tests/golden_utils.py 顶部说明：只增不减、不被改写。
"""

import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests import golden_utils as g          # noqa: E402
from gsc_login.common import DB_PATH         # noqa: E402

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "golden_snapshot.json")


def _git_commit():
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                             cwd=ROOT, capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def update():
    snap = g.snapshot(DB_PATH)
    snap["git_commit"] = _git_commit()
    g.save(snap, FIXTURE)
    print("基准已写入：%s" % FIXTURE)
    print("  磅单 %d 条 / 订单 %d 条 / 内容哈希 %s / 提交 %s"
          % (snap["pound_count"], snap["order_count"],
             snap["content_hash"], snap["git_commit"]))
    return 0


def check():
    if not os.path.exists(FIXTURE):
        print("基准文件不存在，先执行：python tests/test_golden.py --update")
        return 2
    snap = g.load(FIXTURE)
    print("基准：%s 生成（%s 条，提交 %s）"
          % (snap.get("generated_at"), snap.get("pound_count"), snap.get("git_commit")))
    rep = g.compare(DB_PATH, snap)
    print(g.format_report(rep))
    if not rep["ok"]:
        return 1
    if rep["changed"]:
        return 1
    return 0


def test_golden():
    """pytest 入口（若将来安装 pytest，可直接收集）。"""
    assert check() == 0


if __name__ == "__main__":
    sys.exit(update() if "--update" in sys.argv[1:] else check())
