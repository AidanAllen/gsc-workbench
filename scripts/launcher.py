# -*- coding: utf-8 -*-
"""GSC 工作台控制面板（Windows 可视化启动器）

双击项目根目录的「GSC工作台.exe」即可打开（源码方式在项目根执行 pythonw scripts/launcher.py）；
关闭窗口后留在系统托盘常驻。

功能：
- 运行 / 停止 / 重启 Web 服务（web/app.py，默认 8788 端口）
- 打开 Web（浏览器直达工作台）
- 开机自启（写入 HKCU\\...\\CurrentVersion\\Run，登录后自动启动服务并最小化到托盘）
- 最小化到系统托盘后台运行，托盘右键菜单可直接控制服务

设计约定：
- 零第三方依赖，只用标准库（tkinter + ctypes 调 Win32 托盘接口）；
- 服务用独立进程跑（与 start.bat 一致的解释器），面板退出不影响服务；
- 端口已被别的进程占用时（例如 start.bat 起的），面板自动接管：状态显示运行中，停止/重启照常可用。
"""

import argparse
import ctypes
import json
import os
import queue
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import webbrowser
from ctypes import wintypes
from pathlib import Path

try:
    import tkinter as tk
    import tkinter.font as tkfont
    from tkinter import messagebox
except Exception:                                            # pragma: no cover
    sys.stderr.write("当前 Python 缺少 tkinter，无法启动图形面板\n")
    raise

FROZEN = bool(getattr(sys, "frozen", False))     # 是否由 PyInstaller 打包成 exe 运行
# 打包后 __file__ 指向临时解包目录，程序根目录要按 exe 所在位置算（exe 放项目根目录）；
# 源码方式本文件位于 scripts/ 下，项目根目录是其上一级。
ROOT = (Path(sys.executable).resolve().parent if FROZEN
        else Path(__file__).resolve().parent.parent)
LAUNCHER_PATH = Path(sys.executable).resolve() if FROZEN else Path(__file__).resolve()
LOGS_DIR = ROOT / "data" / "logs"
LOG_FILE = LOGS_DIR / "web.log"
SETTINGS_FILE = LOGS_DIR / "launcher_settings.json"
ICON_FILE = ROOT / "assets" / "gsc.ico"

APP_TITLE = "GSC 工作台控制面板"
MUTEX_NAME = "Global\\GSCWorkbenchPanel"
AUTOSTART_NAME = "GSCWorkbench"
AUTOSTART_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

DEFAULT_PORT = 8788
IS_WIN = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WIN else 0
CREATE_NEW_PROCESS_GROUP = 0x00000200 if IS_WIN else 0

# 配色（浅色卡片风格，尽量贴近 web/common.css 的观感）
BG = "#eef1f5"
CARD = "#ffffff"
TEXT = "#1f2937"
MUTED = "#6b7280"
LINE = "#e3e7ed"
C_OK = "#16a34a"
C_STOP = "#9aa3af"
C_WARN = "#f59e0b"
C_ERR = "#dc2626"
C_BLUE = "#2563eb"


# ============================ 通用小工具 ============================

def ensure_dirs():
    LOGS_DIR.mkdir(parents=True, exist_ok=True)


def now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def load_settings():
    data = {"port": DEFAULT_PORT, "close_to_tray": True, "autostart": False}
    try:
        if SETTINGS_FILE.exists():
            raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data.update({k: raw[k] for k in raw if k in data})
    except Exception:
        pass
    return data


def save_settings(**kw):
    data = load_settings()
    data.update(kw)
    try:
        ensure_dirs()
        SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def tcp_open(port, host="127.0.0.1", timeout=0.35):
    """端口是否有人在监听（= 服务活着）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        try:
            return s.connect_ex((host, int(port))) == 0
        except Exception:
            return False


def _netstat_lines():
    try:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"], capture_output=True,
            creationflags=CREATE_NO_WINDOW, timeout=8)
        raw = out.stdout or b""
        for enc in ("mbcs", "utf-8", "gbk"):
            try:
                return raw.decode(enc).splitlines()
            except Exception:
                continue
        return raw.decode("utf-8", "replace").splitlines()
    except Exception:
        return []


def listening_pid(port):
    """占用指定端口的进程 PID，找不到返回 None。"""
    suffix = f":{port}"
    for line in _netstat_lines():
        parts = line.split()
        if len(parts) < 5:
            continue
        local, remote, pid = parts[1], parts[2], parts[-1]
        if local.endswith(suffix) and (remote.startswith("0.0.0.0") or remote.startswith("[::]")):
            if pid.isdigit() and pid != "0":
                return int(pid)
    return None


def kill_tree(pid):
    """结束进程及其子进程（/T），找不到也不报错。"""
    try:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=15)
        return True
    except Exception:
        return False


def tail_text(path, lines=30):
    try:
        data = Path(path).read_bytes()
    except Exception:
        return ""
    text = data.decode("utf-8", "replace")
    return "\n".join(text.splitlines()[-lines:])


# ============================ 解释器探测 ============================

_dep_cache = {}


def _has_runtime_deps(exe):
    """requests + openpyxl 都在，才拿去跑服务。"""
    key = str(exe).lower()
    if key in _dep_cache:
        return _dep_cache[key]
    ok = False
    try:
        r = subprocess.run([str(exe), "-c", "import requests, openpyxl"],
                           capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=25)
        ok = r.returncode == 0
    except Exception:
        ok = False
    _dep_cache[key] = ok
    return ok


def find_server_python():
    """按 start.bat 的顺序找能跑服务的解释器（需要 requests/openpyxl）。"""
    cands = []
    if os.environ.get("GSC_PYTHON"):
        cands.append(Path(os.environ["GSC_PYTHON"]))
    home = Path(os.environ.get("USERPROFILE", str(Path.home())))
    cands.append(home / ".workbuddy" / "binaries" / "python" / "versions" / "3.13.12" / "python.exe")
    # 打包成 exe 后 sys.executable 是面板自身，不能拿去当 Python 探测（会再开一个面板）
    if not FROZEN:
        exe = Path(sys.executable)
        cands.append(exe.with_name("python.exe") if exe.name.lower() == "pythonw.exe" else exe)
    for name in ("python", "python3"):
        p = shutil.which(name)
        if p:
            cands.append(Path(p))
    cands.append(Path(r"C:\Python\Python314\python.exe"))

    seen = set()
    for c in cands:
        try:
            c = Path(c)
            if not c.exists() or str(c).lower() in seen:
                continue
            seen.add(str(c).lower())
            if _has_runtime_deps(c):
                return c
        except Exception:
            continue
    return None


def pythonw_of(exe):
    """python.exe -> 旁边的 pythonw.exe（启动时不弹黑窗）；没有就返回原路径。"""
    exe = Path(exe)
    if exe.name.lower() == "pythonw.exe":
        return exe
    w = exe.with_name("pythonw.exe")
    return w if w.exists() else exe


# ============================ 开机自启 ============================

def autostart_command():
    """写进注册表的命令：exe 直接带 --tray；脚本方式则用 pythonw 起 launcher.py。"""
    if FROZEN:
        return f'"{LAUNCHER_PATH}" --tray'
    exe = pythonw_of(Path(sys.executable))
    return f'"{exe}" "{LAUNCHER_PATH}" --tray'


def autostart_enabled():
    if not IS_WIN:
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY) as k:
            try:
                winreg.QueryValueEx(k, AUTOSTART_NAME)
                return True
            except FileNotFoundError:
                return False
    except Exception:
        return False


def set_autostart(enable):
    if not IS_WIN:
        return False, "仅支持 Windows"
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            if enable:
                winreg.SetValueEx(k, AUTOSTART_NAME, 0, winreg.REG_SZ, autostart_command())
            else:
                try:
                    winreg.DeleteValue(k, AUTOSTART_NAME)
                except FileNotFoundError:
                    pass
        return True, ""
    except Exception as e:
        return False, str(e)


def repair_autostart():
    """自启项已开启但记录的是旧位置路径（如脚本移入 scripts/ 之前开启）时，改写为当前命令。"""
    if not IS_WIN or not autostart_enabled():
        return
    try:
        import winreg
        want = autostart_command()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_RUN_KEY, 0,
                            winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
            cur, _ = winreg.QueryValueEx(k, AUTOSTART_NAME)
            if cur != want:
                winreg.SetValueEx(k, AUTOSTART_NAME, 0, winreg.REG_SZ, want)
    except Exception:
        pass


# ============================ 图标生成（纯标准库） ============================

def _render_icon(size, ss=4):
    """圆角方块 + 竖向渐变 + 白色播放三角；4 倍超采样做抗锯齿。"""
    n = size * ss
    r = n * 0.24
    top = (13, 148, 136)      # teal-600
    bot = (5, 150, 105)       # emerald-600
    tri = ((0.35, 0.28), (0.35, 0.72), (0.73, 0.50))

    def in_round_rect(x, y):
        if x < r and y < r:
            return (x - r) ** 2 + (y - r) ** 2 <= r * r
        if x > n - r and y < r:
            return (x - (n - r)) ** 2 + (y - r) ** 2 <= r * r
        if x < r and y > n - r:
            return (x - r) ** 2 + (y - (n - r)) ** 2 <= r * r
        if x > n - r and y > n - r:
            return (x - (n - r)) ** 2 + (y - (n - r)) ** 2 <= r * r
        return True

    def in_tri(x, y):
        (x1, y1), (x2, y2), (x3, y3) = [(px * n, py * n) for px, py in tri]
        d1 = (x - x2) * (y1 - y2) - (x1 - x2) * (y - y2)
        d2 = (x - x3) * (y2 - y3) - (x2 - x3) * (y - y3)
        d3 = (x - x1) * (y3 - y1) - (x3 - x1) * (y - y1)
        neg = (d1 < 0) or (d2 < 0) or (d3 < 0)
        pos = (d1 > 0) or (d2 > 0) or (d3 > 0)
        return not (neg and pos)

    rows = []
    for py in range(size):
        row = []
        for px in range(size):
            acc = [0.0, 0.0, 0.0, 0.0]
            for sy in range(ss):
                for sx in range(ss):
                    x = px * ss + sx + 0.5
                    y = py * ss + sy + 0.5
                    if not in_round_rect(x, y):
                        continue
                    if in_tri(x, y):
                        col = (255, 255, 255, 255)
                    else:
                        t = y / n
                        col = (int(top[0] + (bot[0] - top[0]) * t),
                               int(top[1] + (bot[1] - top[1]) * t),
                               int(top[2] + (bot[2] - top[2]) * t), 255)
                    for i in range(4):
                        acc[i] += col[i]
            a = acc[3] / (ss * ss)
            if a <= 0:
                row.append((0, 0, 0, 0))
            else:
                w = acc[3]
                row.append((int(acc[0] / w), int(acc[1] / w), int(acc[2] / w), int(round(a))))
        rows.append(row)
    return rows


def _ico_image_blob(rows):
    h = len(rows)
    w = len(rows[0])
    header = struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, w * h * 4, 0, 0, 0, 0)
    px = bytearray()
    for y in range(h - 1, -1, -1):
        for (r, g, b, a) in rows[y]:
            px += bytes((b, g, r, a))
    mask_row = ((w + 31) // 32) * 4
    return header + bytes(px) + bytes(mask_row * h)


def ensure_icon(path=ICON_FILE):
    """返回可用图标路径：优先项目里的 assets/gsc.ico；打包版退回 exe 内嵌副本；
    都没有才用内置代码画一个占位图标（保证任何情况下都不会没图标）。"""
    path = Path(path)
    try:
        if path.exists() and path.stat().st_size > 0:
            return path
        if FROZEN:
            bundled = Path(getattr(sys, "_MEIPASS", "")) / "assets" / "gsc.ico"
            if bundled.exists() and bundled.stat().st_size > 0:
                return bundled
        path.parent.mkdir(parents=True, exist_ok=True)
        sizes = [16, 24, 32, 48, 64]
        blobs = [(s, _ico_image_blob(_render_icon(s))) for s in sizes]
        header = struct.pack("<HHH", 0, 1, len(blobs))
        offset = 6 + 16 * len(blobs)
        entries, datas = b"", b""
        for s, blob in blobs:
            entries += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(blob), offset)
            datas += blob
            offset += len(blob)
        path.write_bytes(header + entries + datas)
    except Exception:
        pass
    return path


# ============================ 服务进程控制 ============================

class Service:
    """只做一件事：把 web/app.py 当子进程拉起、杀掉、看着它。"""

    def __init__(self, port, emit):
        self.port = int(port)
        self.emit = emit                 # emit(kind, payload...)
        self.proc = None
        self.pid = None
        self.state = "stopped"           # stopped / starting / running / stopping / error
        self.external = False            # 是否接管了非本面板启动的进程
        self.log_path = LOG_FILE
        self._lock = threading.RLock()
        self._alive = True
        threading.Thread(target=self._monitor, daemon=True).start()

    def _open_log_file(self):
        """打开日志准备接管子进程 stdout。

        web.log 可能正被 start.bat 起的旧服务独占（cmd 的 >> 重定向只共享读），
        这时退回到按端口命名的日志，保证「先接管再重启」这条路走得通。
        """
        ensure_dirs()
        try:
            return LOG_FILE, open(LOG_FILE, "ab", buffering=0)
        except OSError:
            alt = LOGS_DIR / f"web-{self.port}.log"
            self.emit("log", f"[{now_str()}] web.log 正被其他进程占用（多半是 start.bat 起的旧服务），"
                             f"本次日志写入 {alt.name}\n")
            return alt, open(alt, "ab", buffering=0)

    # ---------- 对外动作 ----------
    def start(self, extra_args=()):
        if tcp_open(self.port):
            self._set("running", listening_pid(self.port))
            self.emit("log", f"[{now_str()}] 端口 {self.port} 已在监听，无需重复启动\n")
            return True, "服务已在运行"

        py = find_server_python()
        if not py:
            self._set("error", None)
            self.emit("log", f"[{now_str()}] 未找到可用的 Python（需要 requests、openpyxl）\n")
            return False, "未找到可用的 Python 解释器（需 requests、openpyxl）"

        ensure_dirs()
        cmd = [str(py), "-u", "web/app.py", "--port", str(self.port), *extra_args]
        self.emit("log", f"\n[{now_str()}] 启动服务：{py} web/app.py --port {self.port}\n")
        try:
            self.log_path, log_fh = self._open_log_file()
            proc = subprocess.Popen(
                cmd, cwd=str(ROOT), stdin=subprocess.DEVNULL, stdout=log_fh,
                stderr=subprocess.STDOUT, creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP)
        except Exception as e:
            self._set("error", None)
            self.emit("log", f"[{now_str()}] 启动失败：{e}\n")
            return False, f"启动失败：{e}"

        with self._lock:
            self.proc, self.external = proc, False
        self._set("starting", proc.pid)

        deadline = time.time() + 30
        while time.time() < deadline:
            if proc.poll() is not None:
                detail = tail_text(self.log_path, 12)
                with self._lock:
                    self.proc = None
                self._set("error", None)
                self.emit("log", f"[{now_str()}] 进程已退出（代码 {proc.returncode}）：\n{detail}\n")
                return False, "启动失败，请看下方日志"
            if tcp_open(self.port):
                self._set("running", proc.pid)
                self.emit("log", f"[{now_str()}] 服务已就绪：http://127.0.0.1:{self.port}/\n")
                return True, "服务已启动"
            time.sleep(0.4)
        self._set("error", proc.pid)
        return False, "启动超时（30 秒内端口未监听）"

    def stop(self):
        with self._lock:
            proc, pid = self.proc, (self.proc.pid if self.proc else None)
        if not pid:
            pid = listening_pid(self.port)
        if not pid:
            self._set("stopped", None)
            return True, "服务本来就没在运行"

        self._set("stopping", pid)
        self.emit("log", f"[{now_str()}] 停止服务（PID {pid}）\n")
        kill_tree(pid)
        deadline = time.time() + 12
        while time.time() < deadline:
            if not tcp_open(self.port):
                with self._lock:
                    self.proc, self.external = None, False
                self._set("stopped", None)
                self.emit("log", f"[{now_str()}] 服务已停止\n")
                return True, "服务已停止"
            time.sleep(0.3)
        self._set("error", pid)
        return False, "停止超时，端口仍被占用"

    # ---------- 内部 ----------
    def _set(self, state, pid):
        self.state = state
        self.pid = pid
        self.emit("state", state, pid, self.external)

    def _monitor(self):
        while self._alive:
            try:
                with self._lock:
                    proc = self.proc
                if proc is not None and proc.poll() is not None:
                    with self._lock:
                        self.proc = None
                    self.emit("log", f"[{now_str()}] 服务进程已退出（代码 {proc.returncode}）\n")
                    if self.state in ("running", "starting"):
                        self._set("stopped", None)

                if self.state in ("starting", "stopping"):
                    # 启动/停止过程由动作函数自己收尾，监视线程别插嘴抢状态
                    time.sleep(1.0)
                    continue

                live = tcp_open(self.port)
                if live and self.state != "running":
                    self._set("running", self.pid or listening_pid(self.port))
                elif live and not self.pid:
                    self.pid = listening_pid(self.port)
                    self._set("running", self.pid)
                elif not live and self.state == "running":
                    self._set("stopped", None)
            except Exception:
                pass
            time.sleep(1.0)

    def shutdown(self):
        self._alive = False


# ============================ 托盘图标（ctypes / Shell_NotifyIcon） ============================

user32 = ctypes.WinDLL("user32", use_last_error=True) if IS_WIN else None
shell32 = ctypes.WinDLL("shell32", use_last_error=True) if IS_WIN else None
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True) if IS_WIN else None

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0x1, 0x2, 0x4, 0x10
IMAGE_ICON = 1
LR_LOADFROMFILE, LR_DEFAULTSIZE = 0x0010, 0x0040
MF_STRING, MF_SEPARATOR, MF_GRAYED = 0x0000, 0x0800, 0x0001
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY = 0x0002, 0x0100, 0x0080
IDI_APPLICATION = 32512


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_byte * 8)]


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT), ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD), ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256), ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD), ("guidItem", GUID), ("hBalloonIcon", wintypes.HICON),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT), ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
    ]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)


def _bind_win32_api():
    """显式声明参数/返回类型：64 位下句柄不声明 restype 会被截断成 int32。"""
    if not IS_WIN:
        return
    LR = ctypes.c_ssize_t
    hwnd, uint, dw = wintypes.HWND, wintypes.UINT, wintypes.DWORD
    lpcw = wintypes.LPCWSTR
    handle = wintypes.HANDLE

    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = ctypes.c_ushort
    user32.CreateWindowExW.argtypes = [dw, lpcw, lpcw, dw, ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int, hwnd, handle, handle, handle]
    user32.CreateWindowExW.restype = hwnd
    user32.RegisterWindowMessageW.argtypes = [lpcw]
    user32.RegisterWindowMessageW.restype = uint
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), hwnd, uint, uint]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LR
    user32.DefWindowProcW.argtypes = [hwnd, uint, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LR
    user32.LoadImageW.argtypes = [handle, lpcw, uint, ctypes.c_int, ctypes.c_int, uint]
    user32.LoadImageW.restype = handle
    user32.LoadIconW.argtypes = [handle, lpcw]
    user32.LoadIconW.restype = wintypes.HICON
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = handle
    user32.AppendMenuW.argtypes = [handle, uint, ctypes.c_size_t, lpcw]
    user32.AppendMenuW.restype = ctypes.c_int
    user32.TrackPopupMenu.argtypes = [handle, uint, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                      hwnd, handle]
    user32.TrackPopupMenu.restype = ctypes.c_int
    user32.DestroyMenu.argtypes = [handle]
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.SetForegroundWindow.argtypes = [hwnd]
    user32.PostMessageW.argtypes = [hwnd, uint, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.FindWindowW.argtypes = [lpcw, lpcw]
    user32.FindWindowW.restype = hwnd
    user32.ShowWindow.argtypes = [hwnd, ctypes.c_int]
    user32.MessageBoxW.argtypes = [hwnd, lpcw, lpcw, uint]
    shell32.Shell_NotifyIconW.argtypes = [dw, ctypes.POINTER(NOTIFYICONDATA)]
    shell32.Shell_NotifyIconW.restype = ctypes.c_int
    kernel32.GetModuleHandleW.argtypes = [lpcw]
    kernel32.GetModuleHandleW.restype = handle
    kernel32.CreateMutexW.argtypes = [handle, ctypes.c_int, lpcw]
    kernel32.CreateMutexW.restype = handle


_bind_win32_api()


class TrayIcon:
    """系统托盘图标 + 右键菜单。命令统一塞进队列，由 Tk 主线程消费。"""

    WM_TRAY = 0x8000 + 1

    def __init__(self, icon_path, tip, cmd_queue, state_provider):
        self.icon_path = str(icon_path)
        self.tip = tip
        self.q = cmd_queue
        self.state_provider = state_provider
        self.hwnd = None
        self.hicon = None
        self._wndproc = None
        self._taskbar_msg = 0
        self._nid = None
        self._class = f"GSCPanelTray_{os.getpid()}"
        self.added = False
        self._thread = None

    # ---- 生命周期 ----
    def start(self):
        if not IS_WIN:
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self):
        try:
            if self.hwnd:
                user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
        except Exception:
            pass

    def notify(self, title, text):
        """气泡提示（窗口隐藏时告诉用户出了什么事）。"""
        if not (IS_WIN and self._nid):
            return
        try:
            nid = NOTIFYICONDATA()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATA)
            nid.hWnd = self.hwnd
            nid.uID = 1
            nid.uFlags = NIF_INFO
            nid.szInfo = text[:250]
            nid.szInfoTitle = title[:60]
            nid.dwInfoFlags = 0x1
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid))
        except Exception:
            pass

    # ---- 内部实现 ----
    def _run(self):
        try:
            hinst = kernel32.GetModuleHandleW(None)
            self._wndproc = WNDPROC(self._on_message)
            wc = WNDCLASSW()
            wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p)
            wc.hInstance = hinst
            wc.lpszClassName = self._class
            user32.RegisterClassW(ctypes.byref(wc))
            self.hwnd = user32.CreateWindowExW(
                0, self._class, "GSCPanelTray", 0, 0, 0, 0, 0, None, None, hinst, None)
            if not self.hwnd:
                return
            self._taskbar_msg = user32.RegisterWindowMessageW("TaskbarCreated")
            self._add_icon()

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            self._del_icon()
        except Exception:
            pass

    def _load_icon(self):
        hicon = None
        try:
            if Path(self.icon_path).exists():
                hicon = user32.LoadImageW(None, self.icon_path, IMAGE_ICON, 0, 0,
                                          LR_LOADFROMFILE | LR_DEFAULTSIZE)
        except Exception:
            hicon = None
        if not hicon:
            hicon = user32.LoadIconW(None, ctypes.cast(ctypes.c_void_p(IDI_APPLICATION),
                                                       wintypes.LPCWSTR))
        self.hicon = hicon
        return hicon

    def _add_icon(self):
        nid = NOTIFYICONDATA()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATA)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = self.WM_TRAY
        nid.hIcon = self._load_icon()
        nid.szTip = self.tip[:120]
        self._nid = nid
        self.added = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))

    def _del_icon(self):
        try:
            if self.hwnd:
                nid = NOTIFYICONDATA()
                nid.cbSize = ctypes.sizeof(NOTIFYICONDATA)
                nid.hWnd = self.hwnd
                nid.uID = 1
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            if self.hicon:
                user32.DestroyIcon(self.hicon)
        except Exception:
            pass

    def _popup(self):
        state = self.state_provider()
        running = state in ("running", "starting")
        hmenu = user32.CreatePopupMenu()
        items = [
            (1001, "显示面板", True),
            (0, None, None),
            (1002, "启动服务", not running),
            (1003, "停止服务", running),
            (1004, "重启服务", True),
            (1005, "打开 Web", True),
            (0, None, None),
            (1006, "退出（服务继续运行）", True),
            (1007, "退出并停止服务", True),
        ]
        for mid, label, enabled in items:
            if label is None:
                user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                continue
            flags = MF_STRING | (0 if enabled else MF_GRAYED)
            user32.AppendMenuW(hmenu, flags, mid, label)

        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenu(hmenu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
                                    pt.x, pt.y, 0, self.hwnd, None)
        user32.DestroyMenu(hmenu)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        if cmd:
            self.q.put(("tray", int(cmd)))

    def _on_message(self, hwnd, msg, wparam, lparam):
        try:
            if msg == self.WM_TRAY:
                event = lparam & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self.q.put(("tray", 1001))
                elif event == WM_RBUTTONUP:
                    self._popup()
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            if self._taskbar_msg and msg == self._taskbar_msg:
                self._add_icon()
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


# ============================ 界面组件 ============================

def _shade(hex_color, factor):
    """factor>1 变亮，<1 变暗。"""
    hex_color = hex_color.lstrip("#")
    r, g, b = (int(hex_color[i:i + 2], 16) for i in (0, 2, 4))
    if factor >= 1:
        f = factor - 1
        r, g, b = (int(c + (255 - c) * f) for c in (r, g, b))
    else:
        r, g, b = (int(c * factor) for c in (r, g, b))
    return f"#{r:02x}{g:02x}{b:02x}"


class RoundButton(tk.Canvas):
    """圆角按钮：hover 变色、禁用置灰；图标用 Canvas 矢量画，不依赖字体是否含该符号。"""

    def __init__(self, master, text, command, fill, fg="#ffffff",
                 width=138, height=42, radius=10, bg=CARD, icon=None,
                 font=("Microsoft YaHei UI", 10, "bold")):
        super().__init__(master, width=width, height=height, bg=bg,
                         highlightthickness=0, cursor="hand2", takefocus=0)
        self._text, self._command, self._fill, self._fg = text, command, fill, fg
        self._radius, self._font, self._icon = radius, font, icon
        self._bw, self._bh = width, height
        self._enabled = True
        self._hover = False
        self._shape = None
        self._label = None
        self._draw()
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonRelease-1>", self._on_click)

    def _geometry(self):
        r, w, h = self._radius, self._bw, self._bh
        return [r, 1, w - r, 1, w - 1, 1, w - 1, r, w - 1, h - r, w - 1, h - 1,
                w - r, h - 1, r, h - 1, 1, h - 1, 1, h - r, 1, r, 1, 1]

    def _draw_icon(self, cx, cy, color):
        """12×12 的小图标，纯图元绘制。"""
        icon = self._icon
        if icon == "play":
            self.create_polygon(cx - 3, cy - 5, cx - 3, cy + 5, cx + 5, cy,
                                fill=color, outline="")
        elif icon == "stop":
            self.create_rectangle(cx - 4, cy - 4, cx + 4, cy + 4, fill=color, outline="")
        elif icon == "restart":
            self.create_arc(cx - 5, cy - 5, cx + 5, cy + 5, start=55, extent=285,
                            style="arc", outline=color, width=2)
            self.create_polygon(cx + 1, cy - 7, cx + 7, cy - 4, cx + 1, cy - 1,
                                fill=color, outline="")
        elif icon == "globe":
            self.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, outline=color, width=1)
            self.create_oval(cx - 2, cy - 5, cx + 2, cy + 5, outline=color, width=1)
            self.create_line(cx - 5, cy, cx + 5, cy, fill=color, width=1)

    def _draw(self):
        self.delete("all")
        if not self._enabled:
            fill = "#d8dce3"
        elif self._hover:
            fill = _shade(self._fill, 1.12)
        else:
            fill = self._fill
        self._shape = self.create_polygon(self._geometry(), smooth=True, splinesteps=16,
                                          fill=fill, outline="")
        fg = "#ffffff" if self._enabled else "#8b93a1"
        try:
            tw = tkfont.Font(font=self._font).measure(self._text)
        except Exception:
            tw = len(self._text) * 14
        icon_w = 12 if self._icon else 0
        gap = 8 if self._icon else 0
        x0 = (self._bw - (icon_w + gap + tw)) / 2
        cy = self._bh / 2
        if self._icon:
            self._draw_icon(x0 + icon_w / 2, cy, fg)
        self._label = self.create_text(x0 + icon_w + gap, cy, text=self._text, anchor="w",
                                       fill=fg, font=self._font)

    def _on_enter(self, _):
        if self._enabled:
            self._hover = True
            self._draw()

    def _on_leave(self, _):
        self._hover = False
        self._draw()

    def _on_click(self, _):
        if self._enabled and self._command:
            self._command()

    def set_enabled(self, enabled):
        if self._enabled != enabled:
            self._enabled = enabled
            self._hover = False
            self.configure(cursor="hand2" if enabled else "arrow")
            self._draw()

    def set_text(self, text):
        self._text = text
        try:
            self.itemconfigure(self._label, text=text)
        except Exception:
            self._draw()


# ============================ 主界面 ============================

STATE_STYLE = {
    "running": (C_OK, "运行中"),
    "starting": (C_WARN, "启动中…"),
    "stopping": (C_WARN, "停止中…"),
    "stopped": (C_STOP, "已停止"),
    "error": (C_ERR, "异常"),
}


class App:

    def __init__(self, start_hidden=False, autostart_service=False):
        self.settings = load_settings()
        self.port = int(self.settings.get("port", DEFAULT_PORT))
        self.q = queue.Queue()
        self.icon = ensure_icon()
        self._busy = False
        self._log_pos = 0
        self._log_path = LOG_FILE

        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.configure(bg=BG)
        self.root.geometry("680x640")
        self.root.minsize(660, 600)
        try:
            self.root.iconbitmap(default=str(self.icon))
        except Exception:
            pass

        self.svc = Service(self.port, self._emit)

        self._build_ui()
        self.tray = TrayIcon(self.icon, "GSC 工作台", self.q, lambda: self.svc.state)
        self.tray.start()

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(120, self._drain)
        self.root.after(300, self._init_state)
        self.root.after(2000, self._check_tray)

        if start_hidden:
            self.root.after(400, self.hide_to_tray)
        if autostart_service:
            # 面板就绪后自动拉起服务（开机自启 / --start 都走这里）
            self.root.after(1200, self.do_start)

    # ---------- 界面搭建 ----------
    def _build_ui(self):
        f_ui = ("Microsoft YaHei UI", 10)
        f_small = ("Microsoft YaHei UI", 9)
        f_mono = ("Consolas", 9)

        pad = tk.Frame(self.root, bg=BG, padx=20, pady=16)
        pad.pack(fill="both", expand=True)

        # ---- 头部 ----
        head = tk.Frame(pad, bg=BG)
        head.pack(fill="x")
        left = tk.Frame(head, bg=BG)
        left.pack(side="left", anchor="w")
        tk.Label(left, text="GSC 工作台", bg=BG, fg=TEXT,
                 font=("Microsoft YaHei UI", 17, "bold")).pack(anchor="w")
        tk.Label(left, text="木片预约 · 定时任务 · 接口测试　统一服务控制面板",
                 bg=BG, fg=MUTED, font=f_small).pack(anchor="w", pady=(4, 0))

        self.status_box = tk.Frame(head, bg=CARD, highlightthickness=1,
                                   highlightbackground=LINE, padx=12, pady=7)
        self.status_box.pack(side="right", anchor="e")
        self.dot = tk.Canvas(self.status_box, width=12, height=12, bg=CARD, highlightthickness=0)
        self.dot.pack(side="left", padx=(0, 7))
        self._dot_item = self.dot.create_oval(1, 1, 11, 11, fill=C_STOP, outline="")
        self.status_label = tk.Label(self.status_box, text="已停止", bg=CARD, fg=TEXT, font=f_ui)
        self.status_label.pack(side="left")

        tk.Frame(pad, bg=LINE, height=1).pack(fill="x", pady=(16, 14))

        # ---- 服务卡片 ----
        card = tk.Frame(pad, bg=CARD, highlightthickness=1, highlightbackground=LINE)
        card.pack(fill="x")
        inner = tk.Frame(card, bg=CARD, padx=18, pady=16)
        inner.pack(fill="x")

        row = tk.Frame(inner, bg=CARD)
        row.pack(fill="x")
        tk.Label(row, text="访问地址", bg=CARD, fg=MUTED, font=f_small).pack(side="left")
        self.url_label = tk.Label(row, text=self._url(), bg=CARD, fg=C_BLUE, font=(f_mono[0], 10),
                                  cursor="hand2")
        self.url_label.pack(side="left", padx=(10, 0))
        self.url_label.bind("<Button-1>", lambda e: self.open_web())
        self.pid_label = tk.Label(row, text="", bg=CARD, fg=MUTED, font=f_small)
        self.pid_label.pack(side="right")

        # ---- 按钮 ----
        btns = tk.Frame(inner, bg=CARD)
        btns.pack(fill="x", pady=(14, 0))
        self.btn_start = RoundButton(btns, "启动服务", self.do_start, C_OK, bg=CARD, icon="play")
        self.btn_stop = RoundButton(btns, "停止服务", self.do_stop, "#ef4444", bg=CARD, icon="stop")
        self.btn_restart = RoundButton(btns, "重启服务", self.do_restart, "#f59e0b", bg=CARD,
                                       icon="restart")
        self.btn_web = RoundButton(btns, "打开 Web", self.open_web, C_BLUE, bg=CARD, icon="globe")
        for b in (self.btn_start, self.btn_stop, self.btn_restart, self.btn_web):
            b.pack(side="left", padx=(0, 10))
        self.btn_web.pack(side="left", padx=0)

        # ---- 选项 ----
        opts = tk.Frame(inner, bg=CARD)
        opts.pack(fill="x", pady=(16, 0))
        self.v_autostart = tk.BooleanVar(value=autostart_enabled())
        self.v_tray = tk.BooleanVar(value=bool(self.settings.get("close_to_tray", True)))
        tk.Checkbutton(opts, text="开机自启（登录后自动运行服务并收进托盘）",
                       variable=self.v_autostart, command=self.toggle_autostart,
                       bg=CARD, fg=TEXT, activebackground=CARD, selectcolor=CARD,
                       font=f_small, bd=0, highlightthickness=0).pack(side="left")

        tk.Checkbutton(opts, text="关闭窗口后留在托盘",
                       variable=self.v_tray, command=self.on_toggle_tray,
                       bg=CARD, fg=TEXT, activebackground=CARD, selectcolor=CARD,
                       font=f_small, bd=0, highlightthickness=0).pack(side="right")

        portrow = tk.Frame(inner, bg=CARD)
        portrow.pack(fill="x", pady=(10, 0))
        tk.Label(portrow, text="端口", bg=CARD, fg=MUTED, font=f_small).pack(side="left")
        self.port_var = tk.StringVar(value=str(self.port))
        self.port_entry = tk.Entry(portrow, textvariable=self.port_var, width=7, font=f_mono,
                                   bg="#f8fafc", fg=TEXT, relief="flat",
                                   highlightthickness=1, highlightbackground=LINE,
                                   highlightcolor=C_BLUE, justify="center")
        self.port_entry.pack(side="left", padx=(8, 8), ipady=3)
        self.port_hint = tk.Label(portrow, text="改端口后点「重启服务」生效（默认 8788）",
                                  bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 8))
        self.port_hint.pack(side="left")

        # ---- 日志 ----
        loghead = tk.Frame(pad, bg=BG)
        loghead.pack(fill="x", pady=(16, 6))
        tk.Label(loghead, text="运行日志", bg=BG, fg=TEXT,
                 font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        self.log_path_label = tk.Label(loghead, text=str(LOG_FILE), bg=BG, fg=MUTED,
                                       font=("Microsoft YaHei UI", 8))
        self.log_path_label.pack(side="left", padx=(10, 0))
        clear = tk.Label(loghead, text="清空日志", bg=BG, fg=C_BLUE, cursor="hand2",
                         font=("Microsoft YaHei UI", 9))
        clear.pack(side="right")
        clear.bind("<Button-1>", lambda e: self.clear_log())

        wrap = tk.Frame(pad, bg="#0f172a", highlightthickness=1, highlightbackground="#0b1220")
        wrap.pack(fill="both", expand=True)
        self.log_text = tk.Text(wrap, bg="#0f172a", fg="#cbd5e1", insertbackground="#cbd5e1",
                                font=("Consolas", 9), relief="flat", height=11,
                                padx=10, pady=8, wrap="char", state="disabled")
        self.log_text.pack(fill="both", expand=True, side="left")
        sb = tk.Scrollbar(wrap, command=self.log_text.yview, width=10, relief="flat",
                          bg="#1e293b", troughcolor="#0f172a", bd=0,
                          activebackground="#334155", highlightthickness=0)
        sb.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=sb.set)

        # ---- 底部 ----
        self.footer = tk.Label(pad, text="", bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 8))
        self.footer.pack(fill="x", pady=(8, 0))
        py = find_server_python()
        self.footer.configure(text=f"服务解释器：{py}" if py
                              else "服务解释器：未找到（需要 requests、openpyxl）")

    def _url(self):
        return f"http://127.0.0.1:{self.port}/"

    # ---------- 线程 → UI 通信 ----------
    def _emit(self, kind, *payload):
        self.q.put((kind, *payload))

    def _drain(self):
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "state":
                    self._apply_state(item[1], item[2])
                elif kind == "log":
                    self._append_log(item[1])
                elif kind == "tray":
                    self._on_tray_command(item[1])
                elif kind == "notify":
                    self._notify(item[1], item[2])
        except queue.Empty:
            pass
        self._poll_log_file()
        self.root.after(150, self._drain)

    def _apply_state(self, state, pid):
        color, text = STATE_STYLE.get(state, STATE_STYLE["stopped"])
        self.dot.itemconfigure(self._dot_item, fill=color)
        self.status_label.configure(text=text, fg=TEXT)
        running = state in ("running", "starting")
        busy = state in ("starting", "stopping") or self._busy
        self.btn_start.set_enabled(not running and not busy)
        self.btn_stop.set_enabled(running and not busy)
        self.btn_restart.set_enabled(not busy)
        self.btn_web.set_enabled(True)
        self.port_entry.configure(state="disabled" if running else "normal")
        self.pid_label.configure(text=f"PID {pid}" if pid else "")
        if state == "running":
            self.port_hint.configure(text="服务运行中，修改端口需先停止服务")
        else:
            self.port_hint.configure(text="改端口后点「重启服务」生效（默认 8788）")

    def _append_log(self, text):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _notify(self, title, text):
        """窗口可见时弹窗，隐藏时走托盘气泡，避免「点了没反应」。"""
        try:
            if self.root.state() == "normal":
                messagebox.showwarning(title, text, parent=self.root)
            else:
                self.tray.notify(title, text)
        except Exception:
            pass

    def _poll_log_file(self):
        """日志文件被追加时把新增内容贴进面板（含 start.bat 起的服务写的日志）。"""
        try:
            path = Path(self.svc.log_path)
            if path != self._log_path:            # 换日志文件（端口降级 / 重启）从头读
                self._log_path = path
                self._log_pos = 0
                self.log_path_label.configure(text=str(path))
            if not path.exists():
                return
            size = path.stat().st_size
            if size < self._log_pos:              # 被清空或重建
                self._log_pos = 0
            if size == self._log_pos:
                return
            with open(path, "rb") as fh:
                fh.seek(self._log_pos)
                chunk = fh.read(65536)
                self._log_pos = fh.tell()
            text = chunk.decode("utf-8", "replace")
            if text:
                self._append_log(text)
        except Exception:
            pass

    # ---------- 动作 ----------
    def _init_state(self):
        """面板打开时先把当前状态摸清楚（可能已有 start.bat 起的服务在跑）。"""
        if tcp_open(self.port):
            pid = listening_pid(self.port)
            self.svc.state = "running"
            self.svc.pid = pid
            self.svc.external = True
            self._apply_state("running", pid)
            self._append_log(f"[{now_str()}] 检测到端口 {self.port} 已在运行（PID {pid}），已接管\n")
        else:
            self._apply_state("stopped", None)
            self._append_log(f"[{now_str()}] 面板已就绪，点击「启动服务」即可运行工作台\n")

    def _run_async(self, fn):
        self._busy = True
        threading.Thread(target=lambda: (fn(), self._clear_busy()), daemon=True).start()

    def _clear_busy(self):
        self._busy = False
        self.q.put(("state", self.svc.state, self.svc.pid))

    def do_start(self, silent=False):
        if self._busy or tcp_open(self.port):
            return

        def work():
            ok, msg = self.svc.start()
            if not ok:
                self.q.put(("notify", "启动失败", msg))

        self._run_async(work)

    def do_stop(self):
        if self._busy:
            return
        self._run_async(self.svc.stop)

    def do_restart(self):
        if self._busy:
            return

        def work():
            port = self._read_port()
            if port and port != self.port:
                self.port = port
                self.svc.port = port
                save_settings(port=port)
                self.root.after(0, lambda: self.url_label.configure(text=self._url()))
            self.svc.stop()
            time.sleep(0.4)
            self.svc.start()

        self._run_async(work)

    def _read_port(self):
        try:
            p = int(self.port_var.get().strip())
            if 1024 <= p <= 65535:
                return p
        except Exception:
            pass
        return None

    def open_web(self):
        if not tcp_open(self.port):
            self._append_log(f"[{now_str()}] 服务未运行，先启动再打开 Web\n")
            if messagebox.askyesno("服务未运行", "服务还没启动，是否现在启动？", parent=self.root):
                self.do_start()
            return
        webbrowser.open(self._url())

    def clear_log(self):
        try:
            Path(self.svc.log_path).write_bytes(b"")
        except Exception:
            pass
        self._log_pos = 0
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self._append_log(f"[{now_str()}] 日志已清空\n")

    def toggle_autostart(self):
        want = self.v_autostart.get()
        ok, err = set_autostart(want)
        if not ok:
            self.v_autostart.set(not want)
            messagebox.showerror("设置失败", f"写入开机自启失败：{err}", parent=self.root)
            return
        save_settings(autostart=want)
        self._append_log(f"[{now_str()}] 开机自启已{'开启' if want else '关闭'}"
                         f"（注册表 HKCU\\...\\Run\\{AUTOSTART_NAME}）\n")

    def on_toggle_tray(self):
        save_settings(close_to_tray=bool(self.v_tray.get()))

    # ---------- 窗口 / 托盘 ----------
    def _check_tray(self):
        """托盘图标没注册成功时不能装作「已在后台」，要让用户知道。"""
        if not self.tray.added:
            self._append_log(
                f"[{now_str()}] 提示：托盘图标未能注册（可继续用本窗口操作）。"
                f"Win11 新图标通常收在任务栏 ^ 溢出区，可拖到任务栏固定。\n")
        else:
            self._append_log(
                f"[{now_str()}] 托盘图标已就绪：图标被系统收起时，请点任务栏 ^ 找到「GSC 工作台」，"
                f"右键可启停服务。\n")

    def hide_to_tray(self):
        self.root.withdraw()

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        try:
            self.root.focus_force()
        except Exception:
            pass

    def on_close(self):
        if self.v_tray.get():
            self.hide_to_tray()
            self.tray.notify("GSC 工作台", "面板已缩到托盘，右键托盘图标可控制服务")
        else:
            self.quit(ask=True)

    def _on_tray_command(self, cmd):
        if cmd == 1001:
            self.show_window()
        elif cmd == 1002:
            self.do_start()
        elif cmd == 1003:
            self.do_stop()
        elif cmd == 1004:
            self.do_restart()
        elif cmd == 1005:
            if tcp_open(self.port):
                webbrowser.open(self._url())
            else:
                self._append_log(f"[{now_str()}] 服务未运行，无法打开 Web\n")
                self.tray.notify("GSC 工作台", "服务未运行，请先启动")
        elif cmd == 1006:
            self.quit(stop_service=False)
        elif cmd == 1007:
            self.quit(stop_service=True)

    def quit(self, stop_service=False, ask=False):
        if ask and tcp_open(self.port):
            ans = messagebox.askyesnocancel(
                "退出面板", "服务正在运行，退出时一并停止服务吗？\n\n"
                          "是：停止服务并退出\n否：保留服务继续运行，只关面板",
                parent=self.root)
            if ans is None:
                return
            stop_service = bool(ans)
        self.svc.shutdown()
        if stop_service:
            self.svc.stop()
        try:
            self.tray.stop()
            time.sleep(0.15)
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self):
        self.root.mainloop()


# ============================ 单实例 ============================

def acquire_single_instance():
    """已有面板在跑就把它叫到前台，返回 None 表示不该继续。"""
    if not IS_WIN:
        return True
    handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if ctypes.get_last_error() == 183:           # ERROR_ALREADY_EXISTS
        hwnd = user32.FindWindowW(None, APP_TITLE)
        if hwnd:
            user32.ShowWindow(hwnd, 9)           # SW_RESTORE
            user32.SetForegroundWindow(hwnd)
        else:
            ctypes.windll.user32.MessageBoxW(None, "控制面板已在运行，请查看系统托盘。",
                                             APP_TITLE, 0x40)
        return None
    return handle


def enable_dpi_awareness():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _report_crash(exc_text):
    """打包成无控制台 exe 后崩溃是「点了没反应」，必须留下痕迹并弹窗告诉用户。"""
    try:
        ensure_dirs()
        with open(LOGS_DIR / "launcher_error.log", "a", encoding="utf-8") as fh:
            fh.write(f"\n==== {now_str()} ====\n{exc_text}\n")
    except Exception:
        pass
    try:
        ctypes.windll.user32.MessageBoxW(
            None, f"面板启动失败：\n\n{exc_text[-600:]}\n\n详见 data\\logs\\launcher_error.log",
            APP_TITLE, 0x10)
    except Exception:
        pass


def main():
    parser = argparse.ArgumentParser(description="GSC 工作台控制面板")
    parser.add_argument("--tray", action="store_true", help="启动后直接收进托盘（开机自启用）")
    parser.add_argument("--start", action="store_true", help="打开面板并立即启动服务")
    parser.add_argument("--port", type=int, default=None, help="覆盖默认端口")
    args = parser.parse_args()

    if not IS_WIN:
        print("该面板仅支持 Windows")
        return 1

    if acquire_single_instance() is None:
        return 0

    ensure_dirs()
    repair_autostart()
    if args.port:
        save_settings(port=args.port)

    enable_dpi_awareness()
    try:
        app = App(start_hidden=args.tray, autostart_service=(args.tray or args.start))
        app.run()
    except Exception:
        import traceback
        _report_crash(traceback.format_exc())
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
