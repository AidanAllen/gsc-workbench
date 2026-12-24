# -*- coding: utf-8 -*-
"""把 scripts/launcher.py 打包成单文件 GSC工作台.exe（需先 pip install pyinstaller）。

用法：
    python scripts/build_exe.py    # 默认用当前解释器
产物：
    GSC工作台.exe（项目根目录，图标取自 assets/gsc.ico）

说明：
- exe 只是「壳」：界面与托盘由它自己跑，Web 服务仍用项目目录下的 Python 解释器
  （requests/openpyxl 已装好的那个），所以 exe 必须放在项目根目录使用。
- --windowed 无控制台；崩溃会写 data/logs/launcher_error.log 并弹窗。
"""

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent   # 本脚本在 scripts/ 下，项目根目录是其上一级
NAME = "GSC工作台"
ICON = ROOT / "assets" / "gsc.ico"

VERSION_TEMPLATE = """# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers=(1, 0, 0, 0), prodvers=(1, 0, 0, 0),
    mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)
  ),
  kids=[
    StringFileInfo([StringTable('080404B0', [
      StringStruct('CompanyName', ''),
      StringStruct('FileDescription', 'GSC 工作台控制面板'),
      StringStruct('FileVersion', '1.0.0.0'),
      StringStruct('InternalName', 'launcher'),
      StringStruct('OriginalFilename', 'GSC工作台.exe'),
      StringStruct('ProductName', 'GSC 工作台'),
      StringStruct('ProductVersion', '1.0.0.0')])]),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""


def main():
    if not ICON.exists():
        print(f"[x] 缺少图标：{ICON}")
        return 1
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("[x] 未安装 PyInstaller，请先执行：python -m pip install pyinstaller")
        return 1

    work = ROOT / "build"
    work.mkdir(exist_ok=True)
    version_file = work / "version_info.txt"
    version_file.write_text(VERSION_TEMPLATE, encoding="utf-8")

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean", "--onefile", "--windowed",
        "--name", NAME,
        "--icon", str(ICON),
        "--add-data", f"{ICON};assets",
        "--version-file", str(version_file),
        "--distpath", str(ROOT / "dist"),
        "--workpath", str(work),
        "--specpath", str(work),
        str(ROOT / "scripts" / "launcher.py"),
    ]
    print("打包中……", " ".join(cmd[:6]), "…")
    r = subprocess.run(cmd, cwd=str(ROOT))
    if r.returncode != 0:
        print("[x] 打包失败")
        return r.returncode

    src = ROOT / "dist" / f"{NAME}.exe"
    dst = ROOT / f"{NAME}.exe"
    if src.exists():
        shutil.copy2(src, dst)
        print(f"[✓] 已生成 {dst}（{dst.stat().st_size / 1048576:.1f} MB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
