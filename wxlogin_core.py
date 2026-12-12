# -*- coding: utf-8 -*-
"""
微信开机自动登录 v3.0

在 v1（wx_login_auto.py）基础上只做三件事，点击与判定节奏完全沿用原版：
1) 微信路径不再硬编码，改为 进程 -> 注册表 -> 卸载表 -> 常见目录 -> 开始菜单 逐级探测，
   结果写入 config.ini，对方装 D 盘或只装 WeChat.exe 也能用。
2) 增加 --install / --uninstall / --diagnose / --delay-run，便于在无 Python 环境机器上一键部署。
3) 增加单实例互斥；不写任何运行日志，仅在失败退出时覆盖写入一行「时间 + 退出码」。

原版节奏（保留）：0.3s 轮询，最长 150s；找到 Name="进入微信" 的 Button 后
PostMessage 点一次，点后最多等 8s 看主窗口是否出现，不重试、不移动光标、不抢焦点。
窗口识别沿用 UIA 类名 mmui::MainWindow / mmui::LoginWindow，与分辨率、缩放无关。
"""
from __future__ import annotations

import configparser
import ctypes
import os
# v0.3.6: import shutil 删除（pyflakes 判定零引用）
import subprocess
import sys
import threading
import time
# v0.3.6: import traceback 删除（pyflakes 判定零引用）
from ctypes import wintypes

import win32api
import win32con
import win32gui
import win32process

try:
    import comtypes

    comtypes.CoInitialize()
except Exception:
    pass

import uiautomation as auto

# 运行时 gate 模块：纯 ctypes，不碰 COM，可在后台线程跑。
# 缺失时（例如只拷了主程序）整条兜底链路自动失效，主流程照常工作。
try:
    import wx_uia_gate
except Exception:
    wx_uia_gate = None

APP_NAME = "WeChatAutoLogin"
VERSION = "3.0.0"
TASK_NAME = "WeChatAutoLogin"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

POLL_INTERVAL = 0.3
TOTAL_TIMEOUT = 150.0
POST_CLICK_WAIT = 8.0
DEFAULT_DELAY = 10
# 内置化（beta10 起）时的旧默认等待秒数。旧版本写进 config.ini 的 20 会被读回来，
# 单纯改 DEFAULT_DELAY 对已装机用户无效，因此读取时把「正好等于旧默认」的值视作
# 未自定义，跟随新默认 —— 只有用户手动写成其它数字才视为自定义并保留。
LEGACY_DELAY = 20

# UIA 连续这么久都「看得见窗口、认不出类名、点不到按钮」，才去动进程内存。
# 3 秒 ≈ 10 轮轮询，足以排除窗口刚创建、动画未完成这类瞬态。
GATE_FALLBACK_AFTER = 3.0
# 同一 PID 最多尝试激活几次，失败后不再纠缠，免得每轮都白跑
GATE_MAX_ATTEMPTS = 3

BTN_NAME = "进入微信"
MAIN_CLASSES = ("mmui::MainWindow", "WeChatMainWndForPC", "mmui::MainWindowView")
LOGIN_CLASSES = ("mmui::LoginWindow", "WeChatLoginWndForPC", "mmui::LoginWindowView")
# 登录窗口客户区约 280x380（200% 缩放也仅 560x760），主窗口远大于此。
# 类名不可识别时，用"客户区面积"兜底判定：超过该像素数视为已登录。
LOGIN_MAX_AREA = 800 * 600
WEIXIN_NAMES = ("weixin.exe", "wechat.exe")
EXE_CANDIDATES = ("Weixin.exe", "WeChat.exe")

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MAX_PATH_LONG = 32768
_MUTEX_HANDLE = None


# --------------------------------------------------------------------------- 基础

def base_dir() -> str:
    """配置与临时文件的落点。

    合并进主程序后，config.ini 仍沿用旧位置 <安装目录>\\_internal\\wxlogin\\config.ini：
    升级安装时老配置原样还在，不用重新探测微信路径；源码调试则落在 wxlogin_build\\。
    """
    if getattr(sys, "frozen", False):
        root = os.path.dirname(os.path.abspath(sys.executable))
        old = os.path.join(root, "_internal", "wxlogin")
        if os.path.isdir(old):
            return old
        return root
    here = os.path.dirname(os.path.abspath(__file__))
    dev = os.path.join(here, "wxlogin_build")
    return dev if os.path.isdir(dev) else here


BASE_DIR = base_dir()
CONFIG_PATH = os.path.join(BASE_DIR, "config.ini")

# 合并后计划任务要带上的参数：--wxlogin 让主程序进入自动登录分支，--delay-run 先等 delay 秒
TASK_ARGS = "--wxlogin --delay-run"


def _dpi_mode_name() -> str:
    """查询进程真实的 DPI 感知模式（不依赖设置 API 的返回值）。"""
    try:
        u = ctypes.windll.user32
        u.GetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        ctx = u.GetThreadDpiAwarenessContext()
        try:
            u.AreDpiAwarenessContextsEqual.restype = ctypes.c_int
            u.AreDpiAwarenessContextsEqual.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            if u.AreDpiAwarenessContextsEqual(ctypes.c_void_p(ctx), ctypes.c_void_p(-4)):
                return "per-monitor-v2"
        except Exception:
            pass
        u.GetAwarenessFromDpiAwarenessContext.restype = ctypes.c_int
        u.GetAwarenessFromDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        v = u.GetAwarenessFromDpiAwarenessContext(ctypes.c_void_p(ctx))
        return {0: "unaware", 1: "system-dpi", 2: "per-monitor", 3: "per-monitor"}.get(v, "unknown")
    except Exception:
        return "unknown"


def enable_dpi_awareness() -> str:
    """声明 DPI 感知，保证跨缩放比例时坐标不被系统虚拟化。"""
    try:
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return _dpi_mode_name()
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
    return _dpi_mode_name()


DPI_MODE = enable_dpi_awareness()


def msgbox(text: str, title: str = "微信自动登录", flags: int = 0x40) -> None:
    try:
        ctypes.windll.user32.MessageBoxW(None, text, title, flags)
    except Exception:
        pass


def report(text: str, title: str = "微信自动登录", flags: int = 0x40) -> None:
    """有控制台时打印，无控制台（打包为 noconsole）时弹窗。"""
    try:
        if sys.stdout is not None:
            sys.stdout.write(text + "\n")
            sys.stdout.flush()
            return
    except Exception:
        pass
    msgbox(text, title, flags)


# --------------------------------------------------------------------------- 配置

def note_fail(code: int) -> None:
    """仅在失败退出时落盘：一行「时间 + 退出码」。

    覆盖写（"w"），文件恒定只有 1 行，永远不会增长；
    成功运行完全不写盘，不记录任何过程信息。
    """
    try:
        with open(os.path.join(BASE_DIR, "runtime.log"), "w", encoding="utf-8") as fh:
            fh.write("%s  %d\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), int(code)))
    except Exception:
        pass


def _fail(code: int) -> int:
    """记录失败并返回该退出码。"""
    note_fail(code)
    return int(code)


def read_config() -> dict:
    cfg = {"path": "", "delay": DEFAULT_DELAY, "timeout": int(TOTAL_TIMEOUT)}
    try:
        if os.path.isfile(CONFIG_PATH):
            cp = configparser.ConfigParser()
            cp.read(CONFIG_PATH, encoding="utf-8")
            if cp.has_section("weixin"):
                cfg["path"] = (cp.get("weixin", "path", fallback="") or "").strip()
            if cp.has_section("login"):
                try:
                    cfg["delay"] = int(cp.get("login", "delay", fallback=str(DEFAULT_DELAY)))
                except Exception:
                    pass
                # beta12：旧默认 20 秒视作未自定义，跟随新默认 10 秒（已装机用户也能生效）
                if cfg["delay"] == LEGACY_DELAY:
                    cfg["delay"] = DEFAULT_DELAY
                try:
                    cfg["timeout"] = int(cp.get("login", "timeout", fallback=str(int(TOTAL_TIMEOUT))))
                except Exception:
                    pass
    except Exception:
        pass
    return cfg


def write_config(weixin_path: str, delay: int = DEFAULT_DELAY, timeout=None) -> None:
    try:
        os.makedirs(BASE_DIR, exist_ok=True)
        content = (
            "; 微信自动登录配置（由部署程序自动生成，可手动修改）\n"
            "[weixin]\n"
            "; 微信主程序路径，留空则每次启动时自动探测\n"
            "path = %s\n\n"
            "[login]\n"
            "; 开机后拉起微信前的等待秒数\n"
            "delay = %d\n"
            "; 单次运行最长等待秒数\n"
            "timeout = %d\n"
            % (weixin_path or "", delay, int(timeout if timeout else TOTAL_TIMEOUT))
        )
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            f.write(content)
    except Exception:
        pass


# --------------------------------------------------------------------------- 进程

try:
    _psapi = ctypes.WinDLL("psapi", use_last_error=True)
except Exception:
    _psapi = None
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
_kernel32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
if _psapi is not None:
    _psapi.EnumProcesses.restype = wintypes.BOOL
    _psapi.EnumProcesses.argtypes = (
        ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))


def list_pids():
    if _psapi is None:
        return []
    cap = 4096
    arr = (wintypes.DWORD * cap)()
    needed = wintypes.DWORD(0)
    if not _psapi.EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(needed)):
        return []
    count = int(needed.value) // ctypes.sizeof(wintypes.DWORD)
    if count <= 0:
        return []
    return [int(arr[i]) for i in range(min(count, cap)) if arr[i]]


def image_path(pid: int):
    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(MAX_PATH_LONG)
        size = wintypes.DWORD(MAX_PATH_LONG)
        if _kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
    except Exception:
        return None
    finally:
        _kernel32.CloseHandle(handle)
    return None


def weixin_pids():
    pids = set()
    for pid in list_pids():
        if pid in (0, 4):
            continue
        path = image_path(pid)
        if not path:
            continue
        if os.path.basename(path).lower() in WEIXIN_NAMES:
            pids.add(pid)
    return pids


def running_weixin_path():
    for pid in weixin_pids():
        p = image_path(pid)
        if p and os.path.isfile(p):
            return p
    return None


# --------------------------------------------------------------------------- 微信路径探测

def _accept(candidate):
    if not candidate:
        return None
    candidate = candidate.strip().strip('"').strip()
    if not candidate:
        return None
    low = candidate.lower()
    if low.endswith(".exe"):
        p = os.path.normpath(candidate)
        return p if os.path.isfile(p) else None
    if os.path.isdir(candidate):
        for name in EXE_CANDIDATES:
            p = os.path.join(os.path.normpath(candidate), name)
            if os.path.isfile(p):
                return p
    return None


def _reg_values(root, subkey):
    try:
        import winreg
    except Exception:
        return []
    out = []
    try:
        with winreg.OpenKey(root, subkey) as key:
            idx = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(key, idx)
                except OSError:
                    break
                idx += 1
                if isinstance(val, str):
                    out.append((name, val))
    except OSError:
        pass
    return out


def from_registry():
    try:
        import winreg
    except Exception:
        return None
    roots = [winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE]
    subkeys = [
        r"SOFTWARE\Tencent\Weixin",
        r"SOFTWARE\Tencent\WeChat",
        r"SOFTWARE\WOW6432Node\Tencent\Weixin",
        r"SOFTWARE\WOW6432Node\Tencent\WeChat",
    ]
    prefer = ("installpath", "installdir", "installlocation", "path", "exe", "exepath", "install")
    for root in roots:
        for sk in subkeys:
            values = _reg_values(root, sk)
            if not values:
                continue
            ordered = sorted(values, key=lambda kv: 0 if kv[0].lower() in prefer else 1)
            for _, val in ordered:
                hit = _accept(val)
                if hit:
                    return hit
    return None


def from_uninstall():
    try:
        import winreg
    except Exception:
        return None
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    try:
        for root, base in roots:
            try:
                with winreg.OpenKey(root, base) as key:
                    count = winreg.QueryInfoKey(key)[0]
            except OSError:
                continue
            for i in range(count):
                try:
                    with winreg.OpenKey(root, base) as key:
                        sub = winreg.EnumKey(key, i)
                except OSError:
                    continue
                values = dict(_reg_values(root, base + "\\" + sub))
                name = str(values.get("DisplayName", ""))
                if not ("微信" in name or "weixin" in name.lower() or "wechat" in name.lower()):
                    continue
                for field in ("DisplayIcon", "InstallLocation", "InstallPath", "UninstallString"):
                    hit = _accept(str(values.get(field, "")))
                    if hit:
                        return hit
    except Exception:
        pass
    return None


def from_common_dirs():
    roots = []
    for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "LOCALAPPDATA", "APPDATA"):
        p = os.environ.get(env)
        if p:
            roots.append(p)
    for drive in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        d = drive + ":\\"
        if os.path.isdir(d):
            roots.append(os.path.join(d, "Program Files"))
            roots.append(os.path.join(d, "Program Files (x86)"))
            roots.append(d)
    seen = set()
    for r in roots:
        if not r or r.lower() in seen or not os.path.isdir(r):
            continue
        seen.add(r.lower())
        for rel in (
            r"Tencent\Weixin",
            r"Tencent\WeChat",
            r"Program Files\Tencent\Weixin",
            r"Program Files (x86)\Tencent\Weixin",
            r"box\Weixin",
        ):
            hit = _accept(os.path.join(r, rel))
            if hit:
                return hit
    return None


def from_start_menu():
    dirs = []
    for env in ("ProgramData", "APPDATA"):
        p = os.environ.get(env)
        if p:
            dirs.append(os.path.join(p, r"Microsoft\Windows\Start Menu\Programs"))
    try:
        import win32com.client
    except Exception:
        return None
    shell = None
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for root, _, files in os.walk(d):
            for fn in files:
                low = fn.lower()
                if not low.endswith(".lnk"):
                    continue
                if not ("微信" in fn or "weixin" in low or "wechat" in low):
                    continue
                try:
                    if shell is None:
                        shell = win32com.client.Dispatch("WScript.Shell")
                    target = shell.CreateShortCut(os.path.join(root, fn)).TargetPath
                except Exception:
                    continue
                hit = _accept(target)
                if hit:
                    return hit
    return None


def remember_path(exe: str) -> None:
    """把本次探测到的微信路径写进 config.ini；已有有效记录则原样保留，不重复写盘。"""
    try:
        cfg = read_config()
        if _accept(cfg.get("path", "")):
            return
        write_config(exe, cfg.get("delay", DEFAULT_DELAY), cfg.get("timeout", int(TOTAL_TIMEOUT)))
    except Exception:
        pass


def resolve_weixin_exe(use_config: bool = True):
    """取微信路径：优先读 config.ini 里已记录的目录，没有再现场探测。"""
    if use_config:
        hit = _accept(read_config().get("path", ""))
        if hit:
            return hit
    for fn in (running_weixin_path, from_registry, from_uninstall, from_common_dirs, from_start_menu):
        try:
            hit = fn()
        except Exception:
            hit = None
        if hit:
            remember_path(hit)   # 抓取到一次就记下来，之后开机直接读记录
            return hit
    return None


# --------------------------------------------------------------------------- 窗口

def enum_windows(pids, visible_only: bool):
    found = []

    def _cb(hwnd, _):
        try:
            if visible_only and not win32gui.IsWindowVisible(hwnd):
                return True
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid in pids:
                found.append(hwnd)
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(_cb, None)
    except Exception:
        pass
    return found


def win_class(hwnd: int) -> str:
    try:
        return win32gui.GetClassName(hwnd) or ""
    except Exception:
        return ""


def uia_class(hwnd: int):
    try:
        ctrl = auto.ControlFromHandle(hwnd)
        if ctrl is None:
            return None
        return ctrl.ClassName
    except Exception:
        return None


def find_login_button(login_hwnd):
    """返回按钮信息；坐标取自 UIA，已随缩放/分辨率成为物理像素。"""
    try:
        root = auto.ControlFromHandle(login_hwnd)
        if root is None:
            return None
        btn = auto.ButtonControl(Name=BTN_NAME, searchFromControl=root, searchDepth=20)
        if not btn.Exists(0, 0):
            return None
        try:
            if not bool(btn.IsEnabled):
                return None
            if bool(btn.IsOffscreen):
                return None
        except Exception:
            pass
        r = btn.BoundingRectangle
        rect = (int(r.left), int(r.top), int(r.right), int(r.bottom))
        if rect[2] <= rect[0] or rect[3] <= rect[1]:
            return None
        return {
            "control": btn,
            "rect": rect,
            "center": ((rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2),
        }
    except Exception:
        return None


def client_size(hwnd: int):
    try:
        l, t, r, b = win32gui.GetClientRect(hwnd)
        return max(0, r - l), max(0, b - t)
    except Exception:
        return 0, 0


def post_click(hwnd, screen_center):
    """原版做法：UIA 屏幕坐标减去客户区原点，PostMessage 投递，不动光标、不抢焦点。"""
    ox, oy = win32gui.ClientToScreen(hwnd, (0, 0))
    cx = int(screen_center[0] - ox)
    cy = int(screen_center[1] - oy)
    lp = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
    win32api.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, lp)
    time.sleep(0.06)
    win32api.PostMessage(hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lp)
    time.sleep(0.06)
    win32api.PostMessage(hwnd, win32con.WM_LBUTTONUP, 0, lp)
    return cx, cy, lp


def uia_invoke(btn) -> bool:
    """控件级触发，完全与分辨率/缩放无关。"""
    for getter, action in (("GetInvokePattern", "Invoke"),
                           ("GetLegacyIAccessiblePattern", "DoDefaultAction")):
        try:
            method = getattr(btn, getter, None)
            if method is None:
                continue
            pattern = method()
            if pattern is None:
                continue
            getattr(pattern, action)()
            return True
        except Exception:
            continue
    return False


def _is_uia_candidate(wcls: str, title: str) -> bool:
    """微信 4.x 的 Win32 顶层类名是 Qt5xxxxQWindowIcon，mmui:: 类名只在 UIA 侧，
    因此只有候选窗口才需要走 UIA 查询，避免每轮轮询都全量扫描。"""
    low = (wcls or "").lower()
    if low.startswith("qt") or low.startswith("mmui::") or low.startswith("chrome_widgetwin"):
        return True
    t = title or ""
    return ("微信" in t) or ("weixin" in t.lower()) or ("wechat" in t.lower())


def window_area(hwnd: int) -> int:
    try:
        l, t, r, b = win32gui.GetClientRect(hwnd)
        return max(0, r - l) * max(0, b - t)
    except Exception:
        return 0


def classify_ex(pids):
    """原版判定 + 一个额外信号：UIA 是否完全指认不出登录窗口。

    返回 (state, hwnd, blind)。blind 为 True 表示「窗口确实存在，
    但 UIA 类名不认识、也没有『进入微信』按钮」——这是 gate 需要被激活的唯一信号。
    已登录、正常登录窗口、无进程、无窗口这几种情况 blind 一律为 False，
    绝不因为正常流程就动进程内存。
    """
    if not pids:
        return ("noproc", None, False)
    wins = enum_windows(pids, visible_only=True)
    if not wins:
        return ("unknown", None, False)
    classes = {}
    for hwnd in wins:
        classes[hwnd] = uia_class(hwnd)
    for hwnd, cls in classes.items():
        if cls in MAIN_CLASSES:
            return ("loggedin", hwnd, False)
    for hwnd, cls in classes.items():
        if cls in LOGIN_CLASSES:
            return ("login", hwnd, False)
    for hwnd in wins:
        if find_login_button(hwnd):
            return ("login", hwnd, False)
    # 兜底：UIA 类名不可识别（如换版后变成 Qt5xxxQWindowIcon）时，
    # 取客户区面积最大的顶层窗口；到这里已确认所有窗口都不含"进入微信"按钮，
    # 面积超过 800x600 即视为已登录。
    best, best_area = None, 0
    for hwnd in wins:
        area = window_area(hwnd)
        if area > best_area:
            best, best_area = hwnd, area
    if best is not None and best_area > LOGIN_MAX_AREA:
        return ("loggedin", best, False)
    # 走到这里：窗口在，但 UIA 既认不出版本类名、也找不到按钮 —— 控件树没物化
    return ("unknown", wins[0], True)


def classify(pids):
    """原版判定：可见顶层窗口 -> UIA 类名精确匹配主窗口/登录窗口。"""
    state, hwnd, _blind = classify_ex(pids)
    return (state, hwnd)


def _force_normal_priority(pid: int, prio_cls: int = 0x00000020) -> bool:
    """把刚拉起的进程提回 NORMAL_PRIORITY_CLASS。

    计划任务已显式写 <Priority>5，正常不会降级；这里只兜「拉起那一刻被外部工具
    或电量策略调低」的情况。Windows 子进程继承父进程优先级类，所以微信主进程
    一旦是 BelowNormal，它的界面线程也跟着慢，表现为卡顿。

    只操 p.pid 这一个主进程句柄，不遍历 Weixin.exe —— 微信给渲染子进程设的
    BelowNormal 是它自己的调度策略，不能动。
    """
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
        k32.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        h = k32.OpenProcess(0x0200, False, int(pid))   # PROCESS_SET_INFORMATION
        if not h:
            return False
        try:
            return bool(k32.SetPriorityClass(h, prio_cls))
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


MEMORY_PRIORITY_NORMAL = 5          # MEMORY_PRIORITY_NORMAL，5 即"正常"
# PROCESS_INFORMATION_CLASS 枚举里 ProcessMemoryPriority 是 0，不是 5（5 是保留项）。
PROCESS_MEMORY_PRIORITY_INFORMATION = 0
MEMORY_PRIORITY_DELAY = 3.0         # 等微信自己初始化完再设，避免被它启动期自设覆盖


def _set_memory_priority(pid: int, priority: int = MEMORY_PRIORITY_NORMAL) -> bool:
    """把单个进程的内存优先级设回"正常"。

    SetProcessInformation(ProcessMemoryPriorityInformation=5) + MEMORY_PRIORITY_INFORMATION。
    只操调用方传入的这一个 pid，由调用方保证它是 Weixin.exe 主进程；不遍历、不动子进程。
    内存优先级是运行时属性，进程重启即失效，所以只在拉起微信这一条路上设一次。
    """
    class _MEMORY_PRIORITY_INFORMATION(ctypes.Structure):
        _fields_ = [("MemoryPriority", ctypes.c_ulong)]

    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_bool, ctypes.c_ulong]
        k32.SetProcessInformation.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        # PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION
        h = k32.OpenProcess(0x0200 | PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            info = _MEMORY_PRIORITY_INFORMATION(int(priority))
            return bool(k32.SetProcessInformation(
                h, PROCESS_MEMORY_PRIORITY_INFORMATION,
                ctypes.byref(info), ctypes.sizeof(info)))
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


def _is_weixin_pid(pid: int) -> bool:
    path = image_path(pid)
    return bool(path) and os.path.basename(path).lower() in WEIXIN_NAMES


def _deferred_memory_priority(pid: int, delay: float = MEMORY_PRIORITY_DELAY) -> None:
    """拉起微信后延迟一次把内存优先级设回正常，只设一次，不复查、不轮询。

    Popen 返回的 pid 一般不用于判断归属：先校验它仍是微信进程，若不是（微信启动器
    自我重启换了 pid），回落到当前唯一的 weixin.exe 实例；此时微信尚未运行，唯一实例
    就是刚拉起的那个。微信给渲染子进程设的优先级是它自己的策略，这里不碰。
    """
    def _work():
        try:
            time.sleep(max(0.0, delay))
            target = int(pid)
            if not _is_weixin_pid(target):
                cands = sorted(weixin_pids())
                target = cands[0] if cands else 0
            if target:
                _set_memory_priority(target)
        except Exception:
            pass

    try:
        threading.Thread(target=_work, name="wx-mem-priority", daemon=True).start()
    except Exception:
        pass


def launch_weixin(exe: str) -> bool:
    if not exe or not os.path.isfile(exe):
        return False
    try:
        p = subprocess.Popen(
            [exe],
            cwd=os.path.dirname(exe),
            close_fds=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
        )
        _force_normal_priority(p.pid)   # 失败无所谓，任务级 Priority 才是主线
        _deferred_memory_priority(p.pid)  # 内存优先级只设一次，失败同样无所谓
        return True
    except Exception:
        return False




def acquire_single_instance() -> bool:
    """同一时刻只允许一个实例执行点击，避免重复触发。"""
    global _MUTEX_HANDLE
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        handle = k32.CreateMutexW(None, False, "Local\\WeChatAutoLogin.SingleInstance")
        if not handle:
            return True
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return False
        _MUTEX_HANDLE = handle
        return True
    except Exception:
        return True


_GATE_ENABLED = True


def _warm_gate_worker(stop_event, slot):
    """后台线程：只做 gate 候选定位（只读 DLL 文件），拿到就写进 slot 并退出。

    不碰 uiautomation、不写进程内存，因此与主线程的 UIA 轮询完全并行、无 COM 冲突。
    微信同时开着多个 weixin.exe，只有加载了 Weixin.dll 的那个是主进程，因此逐个试。
    首次约 1~2 秒（205MB 扫描），命中缓存则是毫秒级。
    """
    while not stop_event.is_set():
        for pid in weixin_pids():
            try:
                got = wx_uia_gate.prepare(pid)
            except Exception:
                continue
            if got.get("rvas"):
                slot["pid"] = pid
                slot["base"] = got["base"]
                slot["dll"] = got["dll"]
                slot["rvas"] = got["rvas"]
                return
        stop_event.wait(0.5)


def _start_warm(ctx):
    """（重新）启动后台预热线程。"""
    if ctx.get("stop") is not None:
        try:
            ctx["stop"].set()
        except Exception:
            pass
    try:
        ctx["stop"] = threading.Event()
        th = threading.Thread(target=_warm_gate_worker,
                              args=(ctx["stop"], ctx["slot"]),
                              daemon=True)
        th.start()
        ctx["thread"] = th
    except Exception:
        ctx["enabled"] = False


def _gate_fallback(ctx, blind_since, now, pids):
    """UIA 盲区计时；到达 GATE_FALLBACK_AFTER 才把运行时 gate 写 1。

    返回新的 blind_since；返回 None 表示重新计时
    （激活成功 → 给 UIA 重新判定的机会；彻底无解 → 不再乱试）。
    """
    if not ctx.get("enabled"):
        return None
    if blind_since is None:
        return now
    if (now - blind_since) < GATE_FALLBACK_AFTER:
        return blind_since

    slot = ctx["slot"]
    pid = slot.get("pid")

    # 微信重启后旧 PID 失效：清空候选、重开预热线程，按新进程重来
    if pid is not None and pid not in pids:
        slot.update({"pid": None, "base": 0, "dll": "", "rvas": []})
        ctx["tried"].clear()
        _start_warm(ctx)
        return None

    if not slot.get("rvas"):
        th = ctx.get("thread")
        if th is not None and th.is_alive():
            return blind_since          # 候选还在后台扫，绝不在主循环里卡 1~2 秒
        _start_warm(ctx)                # 扫完仍无候选：多半那时微信还没起，再试一次
        return None

    if not pid or ctx["tried"].get(pid, 0) >= GATE_MAX_ATTEMPTS:
        return None
    ctx["tried"][pid] = ctx["tried"].get(pid, 0) + 1
    try:
        got = wx_uia_gate.ensure(pid, rvas=slot["rvas"])
    except Exception:
        return None
    if got.get("state") == wx_uia_gate.ST_NO_PROC:
        # 主进程刚退出 / DLL 还没加载完：清掉候选，等下一轮重新定位
        slot.update({"pid": None, "base": 0, "dll": "", "rvas": []})
        _start_warm(ctx)
        return None
    if got.get("state") == wx_uia_gate.ST_PATCHED and got.get("dll") and got.get("rva"):
        try:
            wx_uia_gate.mark_verified(got["dll"], got["rva"])
        except Exception:
            pass
    return None


def run(timeout: float = TOTAL_TIMEOUT):
    """原版节奏（点一次，最多等 8 秒看是否进主窗口，超时 150 秒自退）+
    控件树兜底：先完全按原版走 UIA；只有连续 GATE_FALLBACK_AFTER 秒
    「窗口在却认不出」时，才把运行时 gate 写 1 物化控件树，
    随后仍由原版 UIA 识别并 PostMessage 点击，不重启微信。
    """
    if not acquire_single_instance():
        return 0
    cfg = read_config()
    if cfg.get("timeout"):
        try:
            timeout = float(cfg["timeout"])
        except Exception:
            pass
    exe = resolve_weixin_exe()
    if not exe:
        return _fail(2)
    pids = weixin_pids()
    if not pids:
        if not launch_weixin(exe):
            return _fail(2)

    start = time.time()
    clicked = False
    clicked_at = 0.0
    blind_since = None

    gate_ctx = {"enabled": bool(_GATE_ENABLED and wx_uia_gate is not None),
                "slot": {"pid": None, "base": 0, "dll": "", "rvas": []},
                "tried": {}, "thread": None, "stop": None}
    if gate_ctx["enabled"]:
        _start_warm(gate_ctx)

    try:
        while True:
            now = time.time()
            if not clicked and (now - start) >= timeout:
                return _fail(4)
            if clicked and (now - clicked_at) >= POST_CLICK_WAIT:
                return _fail(3)

            pids = weixin_pids()
            state, hwnd, blind = classify_ex(pids)

            if state == "loggedin":
                return 0

            if state == "login" and not clicked and hwnd:
                info = find_login_button(hwnd)
                if info is not None:
                    try:
                        post_click(hwnd, info["center"])
                        clicked = True
                        clicked_at = time.time()
                    except Exception:
                        pass

            # 只有「窗口在、UIA 认不出也点不到」才动进程内存；其余分支一律清零计时
            if blind and not clicked:
                blind_since = _gate_fallback(gate_ctx, blind_since, time.time(), pids)
            else:
                blind_since = None

            time.sleep(POLL_INTERVAL)
    finally:
        if gate_ctx.get("stop") is not None:
            try:
                gate_ctx["stop"].set()
            except Exception:
                pass


# --------------------------------------------------------------------------- 部署 / 卸载 / 诊断

def self_exe_path() -> str:
    """计划任务要拉起的可执行文件。

    合并后就是主程序本体 WeChatNotifier.exe（参数另加 TASK_ARGS），
    不再有独立的 WeChatAutoLogin.exe。
    """
    if getattr(sys, "frozen", False):
        return os.path.abspath(sys.executable)
    return os.path.join(BASE_DIR, APP_NAME + ".exe")


def legacy_dir() -> str:
    """旧版复制式部署目录（%LOCALAPPDATA%\\WeChatAutoLogin），仅用于迁移清理。"""
    root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(root, APP_NAME)


TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Author>{user}</Author>
    <Description>开机登录后自动拉起微信并点击进入微信</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{user}</UserId>
      <Delay>PT{delay}S</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>
    <Priority>5</Priority>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{exe}</Command>{args}
    </Exec>
  </Actions>
</Task>
"""


def _task_user() -> str:
    dom = os.environ.get("USERDOMAIN") or ""
    usr = os.environ.get("USERNAME") or ""
    return ("%s\\%s" % (dom, usr)) if dom else usr


def _task_xml(exe: str, delay: int, args: str = "") -> str:
    def esc(s: str) -> str:
        return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    args_xml = ("\n      <Arguments>%s</Arguments>" % esc(args)) if args else ""
    return (TASK_XML.replace("{user}", esc(_task_user()))
                    .replace("{delay}", str(int(delay)))
                    .replace("{exe}", esc(exe))
                    .replace("{args}", args_xml))


def _schtasks() -> str:
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "schtasks.exe")


def register_task(exe: str, delay: int = DEFAULT_DELAY, args: str = "") -> bool:
    """优先用 XML 导入，可精确控制延迟、电池策略与运行时限；失败再退回命令行方式。"""
    sch = _schtasks()
    if not os.path.isfile(sch):
        return False
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

    xml_path = os.path.join(os.environ.get("TEMP") or BASE_DIR, "wxal_task_%d.xml" % os.getpid())
    try:
        with open(xml_path, "w", encoding="utf-16") as fh:
            fh.write(_task_xml(exe, delay, args))
        p = subprocess.run([sch, "/Create", "/F", "/TN", TASK_NAME, "/XML", xml_path],
                           capture_output=True, creationflags=flags, timeout=60)
        if p.returncode == 0:
            return True
    except Exception:
        pass
    finally:
        try:
            if os.path.isfile(xml_path):
                os.remove(xml_path)
        except Exception:
            pass

    delay_arg = "%04d:%02d" % (int(delay) // 60, int(delay) % 60)
    tr = ('"%s"' % exe) + ((" " + args) if args else "")
    try:
        p = subprocess.run([sch, "/Create", "/F", "/TN", TASK_NAME,
                            "/TR", tr, "/SC", "ONLOGON", "/DELAY", delay_arg,
                            "/RL", "LIMITED"],
                           capture_output=True, creationflags=flags, timeout=60)
        if p.returncode != 0:
            return False
    except Exception:
        return False

    # 命令行方式会把电池策略设成“仅交流电启动”，这里用系统自带 PowerShell 修正。
    ps = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32",
                      "WindowsPowerShell", "v1.0", "powershell.exe")
    if os.path.isfile(ps):
        cmd = ("$s=Get-ScheduledTask -TaskName '%s';"
               "$s.Settings.DisallowStartIfOnBatteries=$false;"
               "$s.Settings.StopIfGoingOnBatteries=$false;"
               "$s.Settings.ExecutionTimeLimit='PT10M';"
               "$s.Settings.StartWhenAvailable=$true;"
               "Set-ScheduledTask -TaskName '%s' -Settings $s.Settings | Out-Null" % (TASK_NAME, TASK_NAME))
        try:
            subprocess.run([ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                           capture_output=True, creationflags=flags, timeout=90)
        except Exception:
            pass
    return True


def register_run_key(exe: str) -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, '"%s" %s' % (exe, TASK_ARGS))
        return True
    except Exception:
        return False


def unregister_all() -> list:
    done = []
    sch = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "schtasks.exe")
    if os.path.isfile(sch):
        try:
            p = subprocess.run([sch, "/Delete", "/F", "/TN", TASK_NAME],
                               capture_output=True,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
                               timeout=60)
            if p.returncode == 0:
                done.append("计划任务")
        except Exception:
            pass
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, APP_NAME)
            done.append("注册表启动项")
    except Exception:
        pass
    return done


def cleanup_legacy_copy(current_exe: str) -> list:
    """原地部署迁移：清掉旧版复制到 %LOCALAPPDATA% 的副本，返回已清理项。"""
    removed = []
    d = legacy_dir()
    if not os.path.isdir(d):
        return removed
    if os.path.normcase(os.path.dirname(current_exe)) == os.path.normcase(d):
        return removed
    for name in (APP_NAME + ".exe", "config.ini", "runtime.log"):
        p = os.path.join(d, name)
        try:
            if os.path.isfile(p) and os.path.normcase(p) != os.path.normcase(sys.executable):
                os.remove(p)
                removed.append(p)
        except Exception:
            pass
    try:
        if os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)
            removed.append(d)
    except Exception:
        pass
    return removed


def cmd_install() -> int:
    cfg = read_config()
    delay = int(cfg.get("delay") or DEFAULT_DELAY)
    # 原地部署：程序就在当前所在文件夹里运行，不复制到任何其他位置
    # 合并后没有独立程序本体：run_exe 就是主程序，靠 TASK_ARGS 进入自动登录分支
    run_exe = self_exe_path()
    try:
        os.makedirs(BASE_DIR, exist_ok=True)
    except Exception:
        pass

    weixin = resolve_weixin_exe()
    global CONFIG_PATH
    CONFIG_PATH = os.path.join(BASE_DIR, "config.ini")
    write_config(weixin or "", delay)

    ok_task = register_task(run_exe, delay, TASK_ARGS) if run_exe.lower().endswith(".exe") else False
    ok_run = False
    if not ok_task:
        ok_run = register_run_key(run_exe)

    moved = cleanup_legacy_copy(run_exe)

    lines = ["微信自动登录 已安装完成。", ""]
    lines.append("程序位置：%s" % run_exe)
    if weixin:
        lines.append("微信路径：%s" % weixin)
    else:
        lines.append("微信路径：未找到（程序会在每次启动时重新探测）")
    if ok_task:
        lines.append("开机自启：已注册计划任务（登录后 %d 秒执行）" % delay)
    elif ok_run:
        lines.append("开机自启：已写入注册表启动项")
    else:
        lines.append("开机自启：注册失败（请尝试右键以管理员身份运行）")
    if moved:
        lines.append("已清理旧版副本：%s" % "、".join(moved))
    lines.append("")
    lines.append("程序就地运行，不再复制到其他目录。")
    lines.append("请勿移动或删除该文件夹；若移动了，重新运行「一键部署.bat」即可更新开机启动路径。")
    report("\n".join(lines), "微信自动登录")
    return 0 if (ok_task or ok_run) else 1


def cmd_uninstall() -> int:
    done = unregister_all()
    removed = []
    # 合并后主程序本体必须保留：这里只清自动登录的配置与旧版独立 exe 残留
    for d in (BASE_DIR, legacy_dir()):
        if not os.path.isdir(d):
            continue
        for name in (APP_NAME + ".exe", "config.ini", "runtime.log"):
            p = os.path.join(d, name)
            try:
                if os.path.isfile(p) and os.path.normcase(p) != os.path.normcase(sys.executable):
                    os.remove(p)
                    removed.append(p)
            except Exception:
                pass
        try:
            if os.path.isdir(d) and not os.listdir(d):
                os.rmdir(d)
        except Exception:
            pass

    lines = ["已卸载微信自动登录。", ""]
    lines.append("清除项：%s" % ("、".join(done + removed) or "无"))
    lines.append("")
    lines.append("主程序本体不受影响，微信自动登录已完全解除。")
    report("\n".join(lines), "微信自动登录")
    return 0


def cmd_diagnose() -> int:
    exe = resolve_weixin_exe()
    pids = weixin_pids()
    state, hwnd = classify(pids) if pids else ("noproc", None)
    state_cn = {"noproc": "未运行", "loggedin": "已登录",
                "login": "登录窗口", "unknown": "未识别"}.get(state, state)
    lines = ["诊断信息", ""]
    lines.append("DPI 模式：%s" % DPI_MODE)
    lines.append("微信路径：%s" % (exe or "未找到"))
    lines.append("微信进程数：%d" % len(pids))
    lines.append("当前状态：%s" % state_cn)
    if hwnd:
        cw, ch = client_size(hwnd)
        lines.append("窗口类名：%s" % win_class(hwnd))
        lines.append("界面类名：%s" % (uia_class(hwnd) or "-"))
        lines.append("客户区：%d x %d" % (cw, ch))
        info = find_login_button(hwnd) if state == "login" else None
        if info:
            r = info["rect"]
            lines.append("按钮矩形：(%d,%d)-(%d,%d)" % r)
            lines.append("按钮尺寸：%d x %d" % (r[2] - r[0], r[3] - r[1]))
    lines.append("")
    if wx_uia_gate is None:
        lines.append("控件树 gate：模块缺失（wx_uia_gate.py 未随包）")
    elif pids:
        got = None
        hit_pid = None
        for pid in sorted(pids):
            try:
                cur = wx_uia_gate.ensure(pid, dry_run=True)
            except Exception:
                continue
            if cur.get("state") != wx_uia_gate.ST_NO_PROC:
                got, hit_pid = cur, pid
                break
        if got is None:
            lines.append("控件树 gate：%d 个微信进程都还没加载 Weixin.dll" % len(pids))
        else:
            lines.append("控件树 gate：%s / 值=%s / RVA=%s" % (
                got.get("state"),
                got.get("value"),
                ("0x%X" % got["rva"]) if got.get("rva") else "-"))
            lines.append("控件树 gate 说明（pid %d）：%s" % (hit_pid, got.get("msg") or "-"))
    else:
        lines.append("控件树 gate：未运行，无从判定")
    lines.append("屏幕缩放：%s" % _scale_text())
    text = "\n".join(lines)
    out = os.environ.get("WXAL_DIAG_OUT")
    if out:
        try:
            with open(out, "w", encoding="utf-8") as fh:
                fh.write(text)
            return 0
        except Exception:
            pass
    report(text, "微信自动登录 - 诊断")
    return 0


def _scale_text() -> str:
    try:
        user32 = ctypes.windll.user32
        dpi = 0
        try:
            dpi = int(user32.GetDpiForSystem())
        except Exception:
            dpi = 0
        if not dpi:
            hdc = user32.GetDC(0)
            try:
                dpi = int(ctypes.windll.gdi32.GetDeviceCaps(hdc, 88))
            finally:
                user32.ReleaseDC(0, hdc)
        if dpi:
            return "%d%% (DPI %d)" % (int(round(dpi / 96.0 * 100)), dpi)
    except Exception:
        pass
    return "未知"


# --------------------------------------------------------------------------- 入口

def main(argv):
    global _GATE_ENABLED
    args = [a.lower() for a in argv[1:]]
    try:
        if "--install" in args:
            return cmd_install()
        if "--uninstall" in args:
            return cmd_uninstall()
        if "--diagnose" in args:
            return cmd_diagnose()
        if "--no-gate" in args:
            _GATE_ENABLED = False
        if "--delay-run" in args:
            delay = int(read_config().get("delay") or DEFAULT_DELAY)
            time.sleep(max(0, delay))
        return run()
    except Exception:
        try:
            note_fail(1)
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    _code = 1
    try:
        _code = main(sys.argv)
    except Exception:
        _code = 1
    finally:
        # uiautomation/comtypes 会留下非守护线程，sys.exit 可能挂住，强制退出
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except Exception:
            pass
        os._exit(_code if isinstance(_code, int) else 1)
