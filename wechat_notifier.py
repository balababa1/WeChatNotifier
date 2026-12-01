"""
微信消息通知器 - CMD控制台版
v0.3.0: 弹窗黑框根治（E2 四项：画布外扩 46→26、阴影 (6,10,0.05)、双层贴图改
        内层全透明单贴图、画布最外 10px 线性渐隐）；面板几何 400×480→440×560；
        正文/热键/停留时间字号统一 12pt；热键胶囊合并原「编辑」控件并内嵌铅笔
        图标、新增电源图标与问号提示气泡；DPI 换算统一 _scale_px 且缩放比缓存；
        面板静态层缓存（状态与文案走动态层）
v0.2.9: rip_xrefs 去 numpy 化（字节级纯 Python 实现），无 numpy 环境也不再
        多出一个距目标 59.9MB 的无关 gate 候选，候选集合与有 numpy 时一致
v0.2.8: 新增 UIA gate 判定层（启动抓到 weixin.exe 先查 Qt 无障碍标志字节，
        为 1 跳过修改、不为 1 才写入 1，再执行原有抓取流程）
v0.2.7: 正式版（异常可见化 + 清理死常量 + 控制台面板精简 + 去诊断日志）
作者: 不理笨笨
"""
import os, sys, re, json, math, time, traceback, ctypes, subprocess, threading
from pathlib import Path
from datetime import datetime

# ── 路径配置 ──
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).parent
else:
    BASE_DIR = Path(__file__).parent

DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

RECORDS_FILE  = DATA_DIR / "chat-records.json"
LOG_FILE      = DATA_DIR / "debug.log"
SETTINGS_FILE = DATA_DIR / "settings.json"

# ── 常量 ──
VERSION      = "v0.3.4"
GITHUB_URL   = "https://github.com/balababa1/WeChatNotifier"
UPDATE_PAGE  = "https://pan.quark.cn/s/14de3441a9de"
# 远端版本清单：先试 raw（国内多被 QoS 阻断，失败即切 api），再试 api.github.com
UPDATE_VER_URLS = (
    "https://raw.githubusercontent.com/balababa1/WeChatNotifier/main/version.json",
    "https://api.github.com/repos/balababa1/WeChatNotifier/contents/version.json",
)
BLACK_LIST   = {"服务号", "公众号", "文件传输助手", "折叠的聊天", "服务通知", "微信团队"}
TIME_WORDS   = {"昨天", "今天", "上午", "下午", "刚刚"}

SHORTCUT_PRESETS = {
    "Alt+X":       {"mods": [0x12],           "key": 0x58},
    "Ctrl+Alt+W":  {"mods": [0x11, 0x12],     "key": 0x57},
    "Alt+W":       {"mods": [0x12],           "key": 0x57},
}
DEFAULT_SHORTCUT = "Ctrl+Alt+W"

MUTEX_NAME = "Global\\WeChatNotifier_BG_v4"
RESET_BACKOFF_MS = 30000   # 连续多次 COM 重置后的非阻塞退避间隔
PID_FILE = DATA_DIR / "bg_pid.txt"

# ══ 纯 GUI 版常量：设置默认值 / 面板 / 托盘 / 热键 ══
DUR_DEFAULT       = 5                        # 弹窗停留秒数默认值
DUR_MIN, DUR_MAX  = 1, 60                    # 停留秒数合法区间
HOTKEY_OFF        = "关闭"                    # 热键设为「关闭」时不注册全局热键
PANEL_W, PANEL_H  = 440, 572                 # 控制面板逻辑尺寸（乘以 DPI 缩放）；E0：400×480 → 440×560
# v0.3.1：高度 560 → 572，为底部新增的「GitHub / 检测更新」两枚胶囊留出 20px 底边距。
# v0.3.0 修复①（B 方案）：面板回到 440×560 逻辑像素、UI 缩放系数回到 1.0。
# 小字清晰度不再靠「整块面板放大 1.35 倍」换取，而由 PANEL_SS 倍超采样绘制 +
# LANCZOS 下采样实现：文字先按 4 倍像素栅格化（FreeType 的整像素 hinting 吸附此时
# 发生在 4x 栅格上，折算到 1x 只影响 1/4 笔画位置），再整体降采样得到亚像素灰度，
# 既不会被 hinting 吸成硬边单像素线，也不靠高斯投影补边（投影只会把 1x 小字糊灰）。
PANEL_UI_SCALE    = 1.0                      # 设计基准 1:1，不再二次放大
PANEL_SS          = 4                        # 面板渲染超采样倍数（B 方案：4x → LANCZOS）
PANEL_WIN_TITLE   = "WeChatNotifierPanel"    # 面板固定窗口标题（FindWindowW 定位）
PANEL_MUTEX_NAME  = "Global\\WeChatNotifier_Panel_v1"   # 面板单实例互斥体
# ── v0.3.0 修复⑦：面板与后台合并为一个进程 ──
#   True  → 面板以 _ControlPanel(embedded=True) 直接跑在后台进程的 Tk 主循环里，
#           不再派生 --panel 子进程；点面板「×」只隐藏面板，点「退出通知器」才真退出。
#   False → 回退到旧的双进程（--panel 子进程 + --background 后台）。
PANEL_SINGLE_PROCESS = True
TRAY_WIN_CLASS    = "WeChatNotifierTrayWnd"  # 托盘回调用的隐藏窗口类名
TRAY_WIN_TITLE    = "WeChatNotifierTray"
TRAY_ICO_NAME     = "wechat_new.ico"         # v0.3.0 修复④：托盘图标改用该成品 ico
HOTKEY_ID         = 0xB17                    # 全局热键 ID（仅本进程内有效）


# ── Toast 弹窗配置 ──
NOTIFY_W   = 380
NOTIFY_H   = 110
MARGIN     = 20


# ══════════════════════════════════════════════════════════════════
#                          日志
# ══════════════════════════════════════════════════════════════════
# 调试日志开关：测试版 True；正式版置 False 后诊断日志全部静默、不落盘
DEBUG_LOG = False

_LOG_MAX_SIZE = 1 * 1024 * 1024  # 1MB 轮转阈值
_LOG_BACKUP   = DATA_DIR / "debug.log.1"

ERROR_LOG     = DATA_DIR / "error.log"
_ERR_MAX_SIZE = 512 * 1024       # error.log 超 512KB 轮转为 error.log.1


def _note_err(where, exc=None):
    """异常可见化：把原本被静默吞掉的异常追加写入 data/error.log。

    仅在异常真正发生时调用，正常路径零开销；写日志自身再失败则彻底放弃，
    绝不让"记录异常"变成新的异常源。单文件超 _ERR_MAX_SIZE 轮转为 .1。
    """
    try:
        if exc is not None:
            detail = "".join(traceback.format_exception(
                type(exc), exc, exc.__traceback__)).strip()
        else:
            detail = traceback.format_exc().strip()
        try:
            if ERROR_LOG.exists() and ERROR_LOG.stat().st_size >= _ERR_MAX_SIZE:
                _bak = ERROR_LOG.with_suffix(".log.1")
                if _bak.exists():
                    _bak.unlink()
                ERROR_LOG.replace(_bak)
        except Exception:
            pass
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] "
                    f"{where}: {detail}\n")
    except Exception:
        pass


def _write_log(line):
    """原始写入（不带时间戳），调用方负责格式化"""
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as e:
        _note_err("_write_log", e)

def _rotate_log():
    """debug.log 超过阈值时轮转为 debug.log.1"""
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size >= _LOG_MAX_SIZE:
            try:
                if _LOG_BACKUP.exists():
                    _LOG_BACKUP.unlink()
            except Exception as e:
                _note_err("_rotate_log.old_unlink", e)
            LOG_FILE.replace(_LOG_BACKUP)
    except Exception as e:
        _note_err("_rotate_log", e)

def log(msg):
    """写入 data/debug.log：带时间戳、超 1MB 轮转。"""
    try:
        _rotate_log()
        _write_log(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}")
    except Exception as e:
        _note_err("log", e)

def logd(msg):
    """诊断日志：仅 DEBUG_LOG=True（测试版）时落盘，正式版完全静默。"""
    if not DEBUG_LOG:
        return
    try:
        _rotate_log()
        _write_log(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}][D] {msg}")
    except Exception as e:
        _note_err("logd", e)


# ══════════════════════════════════════════════════════════════════
#                        设置管理
# ══════════════════════════════════════════════════════════════════
_SETTINGS_DEFAULTS = {
    "shortcut": DEFAULT_SHORTCUT,      # 注册用的热键字符串（"Ctrl+Alt+W" / "关闭"）
    "hotkey_ctrl": True,               # E4 新结构：Ctrl 位（旧文件只有 shortcut 时自动派生）
    "hotkey_alt": True,                # E4 新结构：Alt 位
    "hotkey_key": "W",                 # E4 新结构：单字符键名
    "auto_start": False,
    "duration_sec": DUR_DEFAULT,       # 弹窗停留秒数（整数，默认 5）
    "hide_tray": False,                # 隐藏托盘图标（布尔，默认 False）
}


def load_settings():
    """读配置；缺失字段补默认值（兼容旧版只有 shortcut/auto_start 的文件）。"""
    data = {}
    if SETTINGS_FILE.exists():
        try:
            raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                data = raw
        except Exception as e:
            _note_err("load_settings", e)
    merged = dict(_SETTINGS_DEFAULTS)
    merged.update(data)
    return merged


def save_settings(s):
    """原子写：先写 .tmp 再 os.replace，避免面板/后台同时写出现半截 JSON。

    Windows 下 Python 的普通读句柄不带 FILE_SHARE_DELETE，后台每 2 秒巡读
    settings.json、面板也在读，恰好撞上 os.replace 就会抛 WinError 5（拒绝
    访问），设置写不进去。这里对 replace 做 20×50ms 重试，全部失败再回落到
    直接覆盖写，保证设置一定落盘。
    """
    body = json.dumps(s, ensure_ascii=False, indent=2)
    tmp = SETTINGS_FILE.with_suffix(".json.tmp")
    last = None
    for _ in range(20):
        try:
            tmp.write_text(body, encoding="utf-8")
            os.replace(str(tmp), str(SETTINGS_FILE))
            return True
        except Exception as e:
            last = e
            time.sleep(0.05)
    try:
        SETTINGS_FILE.write_text(body, encoding="utf-8")
        return True
    except Exception as e:
        last = e
    _note_err("save_settings", last)
    return False


def _patch_settings(**kw):
    """只改指定字段，其余保持原样（读-改-写 + 原子替换 + 写后校验）。

    基线用 load_settings_raw()（不补默认值）：否则每次写盘都会把 duration_sec 等
    默认值实体化进 settings.json，「键缺失 = 占位态」就永远成立不了。
    """
    for _ in range(3):
        s = load_settings_raw()
        s.update(kw)
        if save_settings(s):
            chk = load_settings()
            if all(chk.get(k) == v for k, v in kw.items()):
                return chk
        time.sleep(0.1)
    return load_settings()


def get_shortcut_combo():
    """唤醒微信的快捷键：字符串形如 "Ctrl+Alt+W"，或字符串 "关闭"。

    v0.3.0 E4：settings 新增 hotkey_ctrl / hotkey_alt / hotkey_key 三段，优先用三段
    拼出热键；旧版 settings.json 只有 shortcut（含 Alt+X / Alt+W 这类预设名）时，
    自动从 shortcut 拆出三段，读旧文件不丢配置。
    """
    v = load_settings().get("shortcut", DEFAULT_SHORTCUT)
    if not isinstance(v, str) or not v.strip():
        v = DEFAULT_SHORTCUT
    v = v.strip()
    if v == HOTKEY_OFF:
        return v
    ctrl, alt, key = settings_hotkey_parts(load_settings_raw())
    joined = hotkey_join(ctrl, alt, key)
    return joined if joined != HOTKEY_OFF else v



def get_duration_sec():
    """弹窗停留时长（秒）：1~60，非法值回落默认 5。"""
    try:
        v = int(str(load_settings().get("duration_sec", DUR_DEFAULT)).strip())
    except Exception:
        return DUR_DEFAULT
    return max(DUR_MIN, min(DUR_MAX, v))


def get_duration_ms():
    return int(get_duration_sec() * 1000)


def load_settings_raw():
    """只读磁盘上的原始字段，**不补默认值**（用于判断某个键是否真的写过）。"""
    if not SETTINGS_FILE.exists():
        return {}
    try:
        raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
        return raw if isinstance(raw, dict) else {}
    except Exception as e:
        _note_err("load_settings_raw", e)
        return {}


def dur_text_from_settings(_s=None):
    """面板输入框该显示的「实字」内容。

    判据是 settings.json 里 duration_sec **真的写着**——不能用 load_settings 的合并结果，
    因为它会把 _SETTINGS_DEFAULTS 里的 5 补进去，导致占位态永不出现。
    键缺失 / 值为 None / 空串 / 非法 / ≤0 → 返回 ""（面板据此显示浅色占位「默认 5」）。
    """
    try:
        s = load_settings_raw()
        if "duration_sec" not in s:
            return ""
        v = s.get("duration_sec")
        if v is None:
            return ""
        t = str(v).strip()
        if not t:
            return ""
        i = int(float(t))
        if i <= 0:
            return ""
        return str(max(DUR_MIN, min(DUR_MAX, i)))
    except Exception:
        return ""


def set_hide_tray(flag):
    _patch_settings(hide_tray=bool(flag))
    return bool(flag)


# ══════════════════════════════════════════════════════════════════
#                      开机自启管理 (VBS + 计划任务)
# ══════════════════════════════════════════════════════════════════
TASK_NAME = "WeChatNotifier"

# v0.3.0 修复⑥⑦：本程序原为 console 子系统（打包 console=True），
# 自身双击启动会由系统先分配控制台窗口，且任何一次 subprocess 调用外部控制台程序
# （schtasks / tasklist …）都会让 Windows 新建一个控制台窗口，表现为「黑窗/黑框闪一下」。
# 现双管齐下：① 打包改 console=False（GUI 子系统，根上不再有控制台）；
# ② 外部命令统一走 _hidden_run（CREATE_NO_WINDOW + SW_HIDE 双保险）。
_CREATE_NO_WINDOW = 0x08000000


def _hidden_si():
    """隐藏窗口的 STARTUPINFO（SW_HIDE），给 Popen 用。"""
    try:
        si = subprocess.STARTUPINFO()
        si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        si.wShowWindow = 0                     # SW_HIDE
        return si
    except Exception as e:
        _note_err("_hidden_si", e)
        return None


def _hidden_run(args, **kwargs):
    """调用外部命令且绝不出现黑框（替代裸 subprocess.run）。

    capture_output=True 时不能再传 stdout/stderr（subprocess 会抛 ValueError），
    这类调用本身就要回读输出，静默交给 PIPE。
    """
    si = _hidden_si()
    if not kwargs.get("capture_output"):
        kwargs.setdefault("stdout", subprocess.DEVNULL)
        kwargs.setdefault("stderr", subprocess.DEVNULL)
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    return subprocess.run(args, creationflags=_CREATE_NO_WINDOW,
                          startupinfo=si, **kwargs)


def _get_vbs_path():
    return DATA_DIR / "start_hidden.vbs"

def _write_vbs():
    exe_path = sys.executable if getattr(sys, "frozen", False) else Path(__file__).resolve()
    vbs_content = f'''Set WshShell = CreateObject("WScript.Shell")
WshShell.Run """{exe_path}"" --background", 0, False'''
    # 编码必须用 utf-16（带 BOM）：WScript 读 .vbs 时按文件头判断编码，
    # 有 BOM 的 UTF-16 能正确解析中文；ascii/utf-8 在路径含中文时会抛
    # UnicodeEncodeError（ascii）或写出乱码路径（utf-8 无 BOM）。
    _get_vbs_path().write_text(vbs_content, encoding="utf-16")
    return _get_vbs_path()

def _clean_registry_auto_start():
    import winreg
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0, winreg.KEY_SET_VALUE)
        try:
            winreg.DeleteValue(key, "WeChatNotifier")
        except FileNotFoundError:
            pass
        winreg.CloseKey(key)
    except Exception as e:
        _note_err("_clean_registry_auto_start", e)

def get_auto_start():
    try:
        # 只关心返回码，丢掉输出可省一次管道解码（并规避 GBK 解码异常）
        result = _hidden_run(["schtasks", "/query", "/tn", TASK_NAME], timeout=5)
        return result.returncode == 0
    except Exception as e:
        _note_err("get_auto_start", e)
        return False

def set_auto_start(enable):
    _clean_registry_auto_start()
    try:
        if enable:
            vbs_path = _write_vbs()
            result = _hidden_run(
                ["schtasks", "/create", "/tn", TASK_NAME,
                 "/tr", f'wscript.exe "{vbs_path}"',
                 "/sc", "ONLOGON", "/f"],
                timeout=15
            )
            if result.returncode == 0:
                _hidden_run(
                    ["schtasks", "/change", "/tn", TASK_NAME, "/settings", "HIDDEN"],
                    timeout=10
                )
                return True
            else:
                return False
        else:
            _hidden_run(
                ["schtasks", "/delete", "/tn", TASK_NAME, "/f"],
                timeout=10
            )
            return True
    except Exception as e:
        _note_err("set_auto_start", e)
        return False


# ══════════════════════════════════════════════════════════════════
#                    快捷键激活微信
# ══════════════════════════════════════════════════════════════════
def _wechat_main_hwnd():
    try:
        return int(_wechat_window_handle() or 0)
    except Exception as e:
        _note_err("_wechat_main_hwnd", e)
        return 0


def hotkey_enabled():
    """热键开关是否打开：settings 里 shortcut 不等于「关闭」即为打开。"""
    try:
        return get_shortcut_combo() != HOTKEY_OFF
    except Exception as e:
        _note_err("hotkey_enabled", e)
    return False


def _activate_wechat_focus():
    """点击弹窗时的动作：热键打开才把微信窗口提到前台；关闭态直接什么都不做。"""
    if not hotkey_enabled():
        return False
    hwnd = _wechat_main_hwnd()
    if not hwnd:
        return False
    try:
        u = ctypes.windll.user32
        u.ShowWindow(ctypes.c_void_p(hwnd), 9)          # SW_RESTORE（最小化先还原）
        return bool(u.SetForegroundWindow(ctypes.c_void_p(hwnd)))
    except Exception as e:
        _note_err("_activate_wechat_focus.foreground", e)
    return False


# ══════════════════════════════════════════════════════════════════
#                       Toast 弹窗系统
# ══════════════════════════════════════════════════════════════════
#   PIL 超采样渲染 + 分层窗口（每像素 alpha，消除圆角锯齿）
#   4 倍尺寸绘制 → LANCZOS 缩放 → UpdateLayeredWindow 贴 32bpp BGRA
# ══════════════════════════════════════════════════════════════════
_SS = 4                        # 超采样倍率
_bg_cache = {}                 # (kind, w, h) -> RGBA Image（静态底图缓存）
_text_cache = {}               # (kind, w, h, title, body) -> RGBA Image（文字层缓存）
_TEXT_CACHE_MAX = 128
_font_cache = {}
_FONT_CANDIDATES = {
    "normal": ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyh.ttf"),
    "bold":   ("C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyhbd.ttf"),
}

# ── 毛玻璃材质参数 ──
# 普通弹窗 = P3「压暗高可读」：抓屏模糊 + 深色染色 + 再压暗一层，
#            把桌面明暗差异收进窄区间，白字对比度不随背景漂移。
# 红包弹窗 = v2「固定毛玻璃」：不抓屏，红金垂直渐变 + 顶部柔光 + 磨砂颗粒。
GLASS_PAD = 26                            # 画布外扩（给阴影/模糊留溢出空间，1x 像素；E2：46→26）
GS_BLUR, GS_SAT = 22, 1.85                # 抓屏模糊半径 / 饱和度增益
GS_TINT, GS_TINT_A = (22, 26, 35), 0.72   # 深色染色与混合比例
GS_DIM, GS_DIM_C = 0.35, (20, 26, 34)     # 玻璃内压暗层与强度
GS_RADIUS = 28                            # 普通弹窗圆角
GS_BW, GS_BA = 1.0, 255                   # 外描边：线宽 / alpha（1px 物理像素，最薄）
GS_BC = (232, 234, 238)                   # 外描边颜色：银灰
GS_HW, GS_HA = 1.5, 56                    # 内高光：线宽 / 白色 alpha
GS_GW, GS_GBLUR, GS_GA = 0, 9, 0          # 边缘柔光带已关闭（半宽 0 / 峰值 alpha 0）
GS_SHADOW = (6, 10, 0.05)                 # 阴影：(下移, 模糊半径, 不透明度)；E2：原 (24,60,0.40)
GLASS_FADE = 10                           # 画布最外 N 物理像素线性渐隐（消除外扩画布硬边）
GS_TS_BLUR = 10                           # 文字投影模糊半径
NT_TEXT_TAG = (242, 237, 228, 172)        # 来源标签「微信」
NT_TEXT_MAIN = (255, 255, 255, 255)       # 标题
NT_TEXT_SUB = (242, 237, 228, 205)        # 正文

# ── 红包配色（金色元素沿用原值，红色改由渐变生成）──
RP_GOLD, RP_GOLD_D = "#F5D07A", "#E3B65A"
RP_GOLD_L, RP_SEAL_FG = "#FBE7B4", "#B0341F"
RPG_RADIUS = 22                           # 红包弹窗圆角
RPG_TOP, RPG_BOT = (150, 32, 37), (116, 20, 26)   # 红金底垂直渐变（上 → 下）
RPG_SHADOW = (24, 30, 102)                # 阴影：(下移, 模糊半径, alpha 0-255)
RPG_BW, RPG_BA = 1.5, 46                  # 外描边
RPG_HW, RPG_HA = 1.5, 56                  # 内高光
RP_TEXT_MAIN = (255, 255, 255, 255)       # 红包标题
RP_TEXT_SUB = (255, 255, 255, 220)        # 红包正文


def _enable_dpi_awareness():
    """在 Tk 初始化前声明 DPI 感知，使 Tk 坐标 / GetSystemMetrics /
    GetDeviceCaps 三者单位一致（均为物理像素）。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_AWARE
        return True
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return True
    except Exception:
        return False


def _hexa(hexstr, alpha):
    """'#RRGGBB' + alpha → (r, g, b, alpha)，供玻璃叠层半透明填色使用"""
    h = hexstr.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), int(alpha))


def _pt2px(pt, s):
    """Tk 字号（点）→ 像素（96 DPI 下 1pt = 4/3 px）。

    v0.3.0 修复①：由 round 改为 ceil。round 会让 11.5pt 与 11pt 都落到 15px、
    10pt 与 10.5pt 挤在 13/14px，整块面板 8 个字号实际只剩 5 档视觉层级；
    ceil 保证「字号更大者像素不会更小」，层级严格单调。
    """
    return max(1, int(math.ceil(pt * s * 96.0 / 72.0 - 1e-6)))


def _font_ss(bold, pt, s, ss=None):
    """按「pt → 1x 像素 → 超采样像素」取字体对象。

    B 方案：文字不再在 1x 画布上直绘，而是先在 ss 倍画布上用 ss 倍的像素尺寸
    栅格化。FreeType 的整像素 hinting 吸附发生在 ss 倍栅格上，折算回 1x 只
    影响 1/ss 个像素的笔画位置，字形轮廓的亚像素灰度得以保留；随后整层
    LANCZOS 下采样，笔画边缘得到连续灰阶而不是「1px 硬线 + 2px 跳粗」。
    """
    if ss is None:
        ss = PANEL_SS
    return _load_font(bold, _pt2px(pt, s) * int(ss))


def _load_font(bold, px):
    key = (bool(bold), int(px))
    f = _font_cache.get(key)
    if f is not None:
        return f
    from PIL import ImageFont
    f = None
    for path in _FONT_CANDIDATES["bold" if bold else "normal"]:
        try:
            f = ImageFont.truetype(path, int(px))
            break
        except Exception:
            f = None
    if f is None:
        try:
            f = ImageFont.load_default()
        except Exception:
            f = None
    _font_cache[key] = f
    return f


# ── emoji 支持：Segoe UI Emoji 分段渲染 ──
# 雅黑不含 emoji 字形，直接绘制会显示为空心方框；
# 此处按 Unicode 码段把文本拆成「文字段 + emoji 段」，
# emoji 段改用 seguiemj.ttf，并与文字段共用同一条基线（anchor="ls"），
# 解决两种字体 ascent/descent 不一致导致的垂直错位。
# 字体走系统绝对路径、不参与 PyInstaller 打包；缺失时自动回退为原单字体渲染。
_emoji_font_cache = {}
_EMOJI_FONT_CANDIDATES = (
    os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "seguiemj.ttf"),
    "C:/Windows/Fonts/seguiemj.ttf",
)


def _load_emoji_font(px):
    """加载 Segoe UI Emoji；不可用时返回 None（调用方回退纯雅黑渲染）"""
    px = int(px)
    if px <= 0:
        return None
    f = _emoji_font_cache.get(px)
    if f is not None:
        return f
    from PIL import ImageFont
    f = None
    for path in _EMOJI_FONT_CANDIDATES:
        try:
            f = ImageFont.truetype(path, px)
            break
        except Exception:
            f = None
    _emoji_font_cache[px] = f
    return f


def _is_emoji_char(ch):
    """emoji / 符号区判定（箭头、几何图形、dingbats、emoji 主体、区域指示符等）"""
    o = ord(ch)
    return (
        0x2190 <= o <= 0x21FF or      # 箭头
        0x2300 <= o <= 0x23FF or      # 杂项技术符号
        0x2460 <= o <= 0x24FF or      # 带圈数字字母
        0x25A0 <= o <= 0x27BF or      # 几何图形 / 杂项符号 / dingbats
        0x2B00 <= o <= 0x2BFF or      # 杂项符号与箭头
        0x1F000 <= o <= 0x1FAFF or    # 麻将 / 扑克 / 补充符号 / emoji 主体
        0x1F1E6 <= o <= 0x1F1FF       # 区域指示符（国旗）
    )


def _split_runs(text):
    """把文本拆成 [(片段, 是否 emoji), ...] 连续段；
    U+FE0F / U+FE0E 变体选择符与 ZWJ 并入前一段，避免被孤立渲染。"""
    runs = []
    cur = []
    cur_emoji = False
    for ch in text:
        if ch in ("\ufe0f", "\ufe0e", "\u200d"):
            cur.append(ch)
            continue
        e = _is_emoji_char(ch)
        if cur and e != cur_emoji:
            runs.append(("".join(cur), cur_emoji))
            cur = []
        cur_emoji = e
        cur.append(ch)
    if cur:
        runs.append(("".join(cur), cur_emoji))
    return runs


def _has_emoji(text):
    return any(_is_emoji_char(ch) for ch in text)


def _text_width(draw, text, font):
    """按分段字体度量单行宽度（emoji 段用 emoji 字体）"""
    if not text or font is None:
        return 0
    try:
        f_emoji = _load_emoji_font(getattr(font, "size", 0)) if _has_emoji(text) else None
        if f_emoji is None:
            return draw.textlength(text, font=font)
        total = 0
        for run, e in _split_runs(text):
            total += draw.textlength(run, font=(f_emoji if e else font))
        return total
    except Exception:
        try:
            return draw.textlength(text, font=font)
        except Exception:
            return 0


def _draw_text_mixed(d, x, y, text, f_text, fill, anchor="la"):
    """分段绘制单行文本：文字段用 f_text，emoji 段换 Segoe UI Emoji，
    两段共用同一基线以保证垂直对齐（anchor 支持 la / lm / ls）。"""
    if not text or f_text is None:
        return
    f_emoji = _load_emoji_font(getattr(f_text, "size", 0)) if _has_emoji(text) else None
    if f_emoji is None:
        d.text((x, y), text, font=f_text, fill=fill, anchor=anchor)
        return
    try:
        asc, desc = f_text.getmetrics()
    except Exception:
        asc, desc = 0, 0
    if anchor == "lm":
        y_base = y + (asc - desc) // 2
    elif anchor == "la":
        y_base = y + asc
    else:
        y_base = y
    for run, e in _split_runs(text):
        f = f_emoji if e else f_text
        d.text((x, y_base), run, font=f, fill=fill, anchor="ls")
        x += d.textlength(run, font=f)


def _fit_text(draw, text, font, max_w):
    """单行宽度截断（超出补 ...），避免文字溢出弹窗（emoji 段按 emoji 字体度量）"""
    if font is None:
        return text
    try:
        if _text_width(draw, text, font) <= max_w:
            return text
        while text and _text_width(draw, text + "...", font) > max_w:
            text = text[:-1]
        return text + "..."
    except Exception:
        return text


_gdi_grab_cache = {}          # (w,h) -> (hdc_mem, hbmp, bits_ptr, nbytes)
_gdi_ready = [False]
_gdi_warned = [False]


class _BIH(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32)]


class _BMPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BIH), ("bmiColors", ctypes.c_uint32 * 3)]


def _gdi_setup():
    """显式声明 GDI/USER32 原型，覆盖其他库（如 PIL）设置过的 argtypes。"""
    if _gdi_ready[0]:
        return (_U32, _G32)
    k32_g = ctypes.WinDLL("gdi32")
    k32_u = ctypes.WinDLL("user32")
    k32_g.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    k32_g.CreateCompatibleDC.restype = ctypes.c_void_p
    k32_g.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
                                       ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
    k32_g.CreateDIBSection.restype = ctypes.c_void_p
    k32_g.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32_g.SelectObject.restype = ctypes.c_void_p
    k32_g.BitBlt.argtypes = [ctypes.c_void_p] + [ctypes.c_int] * 4 + \
                            [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    k32_g.BitBlt.restype = ctypes.c_int
    k32_g.DeleteObject.argtypes = [ctypes.c_void_p]
    k32_g.DeleteObject.restype = ctypes.c_int
    k32_g.DeleteDC.argtypes = [ctypes.c_void_p]
    k32_g.DeleteDC.restype = ctypes.c_int
    k32_u.GetDC.argtypes = [ctypes.c_void_p]
    k32_u.GetDC.restype = ctypes.c_void_p
    k32_u.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32_u.ReleaseDC.restype = ctypes.c_int
    k32_u.GetSystemMetrics.argtypes = [ctypes.c_int]
    k32_u.GetSystemMetrics.restype = ctypes.c_int
    _gdi_ready[0] = True
    return (k32_u, k32_g)


_U32 = None
_G32 = None


def _gdi_grab(x, y, w, h):
    """ctypes BitBlt 直取主屏像素：约 6ms（PIL ImageGrab 约 49ms）。

    已实测与 ImageGrab 在受控静态画面上像素差为 0。只覆盖主屏范围；
    跨屏、负坐标或任何异常时返回 None，由调用方回退 ImageGrab。
    """
    global _U32, _G32
    if _U32 is None:
        _U32, _G32 = _gdi_setup()
    user32, gdi32 = _U32, _G32
    from PIL import Image
    x, y, w, h = int(x), int(y), int(w), int(h)
    if w <= 0 or h <= 0:
        return None
    if x < 0 or y < 0 or x + w > user32.GetSystemMetrics(0) or y + h > user32.GetSystemMetrics(1):
        return None                     # 跨屏 / 负坐标：交给 ImageGrab
    key = (w, h)
    ent = _gdi_grab_cache.get(key)
    if ent is None:
        hdc_m = gdi32.CreateCompatibleDC(user32.GetDC(None))
        bmi = _BMPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BIH)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h      # 负数 = top-down，省一次翻转
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(hdc_m, ctypes.byref(bmi), 0,
                                      ctypes.byref(bits), None, 0)
        if not hbmp:
            gdi32.DeleteDC(hdc_m)
            return None
        gdi32.SelectObject(hdc_m, hbmp)
        ent = (hdc_m, hbmp, bits, w * h * 4)
        if len(_gdi_grab_cache) >= 4:     # 尺寸种类极少，超限时释放最旧的 GDI 句柄
            old_k, old_e = next(iter(_gdi_grab_cache.items()))
            gdi32.DeleteObject(old_e[1])
            gdi32.DeleteDC(old_e[0])
            _gdi_grab_cache.pop(old_k, None)
        _gdi_grab_cache[key] = ent
    hdc_m, hbmp, bits, nbytes = ent
    hdc_s = user32.GetDC(None)
    try:
        ok = gdi32.BitBlt(hdc_m, 0, 0, w, h, hdc_s, x, y, 0x00CC0020 | 0x40000000)
    finally:
        user32.ReleaseDC(None, hdc_s)
    if not ok:
        return None
    return Image.frombuffer("RGBA", (w, h), ctypes.string_at(bits, nbytes),
                            "raw", "BGRA", 0, 1).convert("RGB")


def _screen_size():
    """主屏物理分辨率（DPI 感知后调用才准）。"""
    global _U32, _G32
    if _U32 is None:
        _U32, _G32 = _gdi_setup()       # 两个句柄必须一起落全局，否则 _gdi_grab 会拿到 None
    return _U32.GetSystemMetrics(0), _U32.GetSystemMetrics(1)


def _extend_edges(img, pad, w, h):
    """把抓到的屏幕内区域放进 w×h 画布，越界条带用边缘像素拉伸补齐。

    越界条带位于画面最外缘，成像上只落在阴影尾巴与极淡的柔光外缘，
    用边缘延展与真实像素的差别肉眼不可见。
    """
    from PIL import Image
    l, t, r, b = pad
    if not (l or t or r or b):
        return img
    canvas = Image.new("RGB", (w, h), (40, 42, 50))
    canvas.paste(img, (l, t))
    iw, ih = img.size
    if t:
        canvas.paste(img.crop((0, 0, iw, 1)).resize((iw, t)), (l, 0))
    if b:
        canvas.paste(img.crop((0, ih - 1, iw, ih)).resize((iw, b)), (l, t + ih))
    if l:
        canvas.paste(canvas.crop((l, 0, l + 1, h)).resize((l, h)), (0, 0))
    if r:
        canvas.paste(canvas.crop((l + iw - 1, 0, l + iw, h)).resize((r, h)), (l + iw, 0))
    return canvas


def _grab_backdrop(x, y, w, h):
    """抓取屏幕 (x,y) 起 w×h 区域，作为玻璃背后的透视源；失败返回中性深灰。

    弹窗贴右下角时画布会越出屏幕（GLASS_PAD 26 > 边距 20），越界时 BitBlt 不可用，
    回退 PIL ImageGrab 要多花约 30ms。改为只抓屏幕内部分，越界条带用边缘像素延展，
    贴边场景的抓屏耗时从 37ms 回到约 6ms。
    """
    from PIL import Image
    x, y, w, h = int(x), int(y), int(w), int(h)
    try:
        sw, sh = _screen_size()
        sx0, sy0 = max(0, x), max(0, y)
        sx1, sy1 = min(sw, x + w), min(sh, y + h)
        if sx1 > sx0 and sy1 > sy0:
            inner = _gdi_grab(sx0, sy0, sx1 - sx0, sy1 - sy0)
            if inner is not None:
                pad = (sx0 - x, sy0 - y, x + w - sx1, y + h - sy1)
                return _extend_edges(inner, pad, w, h)
    except Exception as e:
        if not _gdi_warned[0]:
            _gdi_warned[0] = True
            _note_err("_gdi_grab", e)
    try:
        from PIL import ImageGrab
        shot = ImageGrab.grab(bbox=(int(x), int(y), int(x + w), int(y + h)),
                              all_screens=True).convert("RGB")
        if shot.size != (int(w), int(h)):
            shot = shot.resize((int(w), int(h)), Image.LANCZOS)
        return shot
    except Exception as e:
        _note_err("_grab_backdrop", e)
        return Image.new("RGB", (int(w), int(h)), (40, 42, 50))


def _diag_mask(w, h):
    """左上强 → 右下弱的对角渐变蒙版（2x2 种子插值，比逐像素快得多）"""
    from PIL import Image
    seed = Image.new("L", (2, 2))
    seed.putpixel((0, 0), 255)
    seed.putpixel((1, 0), 200)
    seed.putpixel((0, 1), 200)
    seed.putpixel((1, 1), 66)
    return seed.resize((w, h), Image.BILINEAR)


def _vert_grad(w, h, top, bot):
    """垂直双色渐变（先画 1px 宽再横向放大，避免逐像素写全图）"""
    from PIL import Image, ImageDraw
    g = Image.new("RGB", (1, h))
    gd = ImageDraw.Draw(g)
    for y in range(h):
        t = y / max(1, h - 1)
        gd.point((0, y), tuple(int(top[i] + (bot[i] - top[i]) * t) for i in range(3)))
    return g.resize((w, h), Image.BILINEAR)


_toast_static_cache = {}          # (w,h,s) -> (shadow_1x, overlay_1x, mask_1x)


def _toast_static(w, h, s):
    """普通弹窗的纯几何层：阴影 / 柔光带 / 外描边 / 内高光 / 裁形 mask。

    这些层只与尺寸和缩放有关，与屏幕内容无关，整体缓存复用：
    - 阴影在 1x 出图，不放大到超采样尺度
    - 柔光带、外描边、内高光在 4x 上生成保证圆角平滑，随后一次性降到 1x 缓存
    - 裁形 mask 由 4x 硬 mask 降到 1x，得到抗锯齿边缘
    首次约 140ms，之后 0ms。
    """
    key = (int(w), int(h), round(float(s), 3))
    hit = _toast_static_cache.get(key)
    if hit is not None:
        return hit
    from PIL import Image, ImageDraw, ImageFilter, ImageChops
    S = _SS
    P = int(GLASS_PAD * s)
    CW, CH = w + 2 * P, h + 2 * P
    KW, KH = CW * S, CH * S
    R = int(GS_RADIUS * s)

    # 1) 阴影（1x）
    oy, sblur, salpha = GS_SHADOW
    shadow = Image.new("RGBA", (CW, CH), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [P, P + int(oy * s), P + w - 1, P + int(oy * s) + h - 1],
        radius=R, fill=(0, 0, 0, int(salpha * 255)))
    shadow = shadow.filter(ImageFilter.GaussianBlur(sblur * s))

    # 2) 柔光带 + 外描边 + 内高光（4x 生成，按原顺序累加后降到 1x）
    lay = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    sp = int(GS_GW * s)
    if GS_GA > 0 and sp > 0:
        ring_o = Image.new("L", (CW, CH), 0)
        ImageDraw.Draw(ring_o).rounded_rectangle(
            [P - sp, P - sp, P + w - 1 + sp, P + h - 1 + sp],
            radius=R + sp, fill=255)
        ring_i = Image.new("L", (CW, CH), 0)
        ImageDraw.Draw(ring_i).rounded_rectangle(
            [P + sp, P + sp, P + w - 1 - sp, P + h - 1 - sp],
            radius=max(1, R - sp), fill=255)
        ring = ImageChops.subtract(ring_o, ring_i).filter(
            ImageFilter.GaussianBlur(GS_GBLUR * s))
        pk = ring.getextrema()[1] or 1
        ring = ring.point(lambda v: int(v * GS_GA / pk)).resize((KW, KH), Image.LANCZOS)
        glow = Image.new("RGBA", (KW, KH), (255, 255, 255, 0))
        glow.putalpha(ring)
        lay.alpha_composite(glow)
    bd = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    ImageDraw.Draw(bd).rounded_rectangle(
        [P * S, P * S, (P + w) * S - 1, (P + h) * S - 1], radius=R * S,
        outline=(GS_BC[0], GS_BC[1], GS_BC[2], GS_BA),
        width=max(1, int(GS_BW * s * S)))
    lay.alpha_composite(bd)
    hi = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    ImageDraw.Draw(hi).rounded_rectangle(
        [P * S + S, P * S + S, (P + w) * S - S - 1, (P + h) * S - S - 1],
        radius=max(1, (R - 1) * S), outline=(255, 255, 255, 255),
        width=max(1, int(GS_HW * s * S)))
    a_ch = Image.composite(hi.getchannel("A"),
                           Image.new("L", (KW, KH), 0), _diag_mask(KW, KH))
    hi.putalpha(a_ch.point(lambda v: int(v * GS_HA / 255)))
    lay.alpha_composite(hi)
    overlay = lay.resize((CW, CH), Image.LANCZOS)

    # 3) 抗锯齿裁形 mask
    m4 = Image.new("L", (KW, KH), 0)
    ImageDraw.Draw(m4).rounded_rectangle(
        [P * S, P * S, (P + w) * S - 1, (P + h) * S - 1], radius=R * S, fill=255)
    mask = m4.resize((CW, CH), Image.LANCZOS)

    out = (shadow, overlay, mask)
    if len(_toast_static_cache) > 8:
        _toast_static_cache.clear()
    _toast_static_cache[key] = out
    return out


def _render_toast_bg(w, h, s, gx, gy):
    """普通弹窗玻璃底（P3 压暗高可读），全 1x 管线 + 静态层缓存。

    每帧只处理与屏幕内容有关的部分：抓屏 → 半尺度模糊提饱和染色 → 贴裁形玻璃 → 叠缓存静态层。
    实测（150% DPI、画布 708×303）中位 40ms；原 4x 全程超采样管线为 294ms，
    与原管线像素差均值 0.11/255、最大 2.7/255。
    """
    from PIL import Image, ImageFilter, ImageEnhance
    shadow, overlay, mask = _toast_static(w, h, s)
    P = int(GLASS_PAD * s)
    CW, CH = w + 2 * P, h + 2 * P

    shot = _grab_backdrop(gx - P, gy - P, CW, CH)
    # 玻璃段的模糊 / 提饱和 / 两次染色全在半尺度做再放大回来：
    # 33px 的模糊半径远大于半尺度带来的细节损失，实测与全尺度管线像素差
    # 均值 0.01、p99 1、最大 1（肉眼无感），该段耗时 8.8ms → 3.7ms
    hw, hh = max(1, CW // 2), max(1, CH // 2)
    box = getattr(Image, "BOX", Image.BILINEAR)   # 整数倍降采样最快
    glass = shot.resize((hw, hh), box).filter(ImageFilter.GaussianBlur(GS_BLUR * s / 2))
    glass = ImageEnhance.Color(glass).enhance(GS_SAT)
    glass = Image.blend(glass, Image.new("RGB", glass.size, GS_TINT), GS_TINT_A)
    glass = Image.blend(glass, Image.new("RGB", glass.size, GS_DIM_C), GS_DIM)
    glass = glass.resize((CW, CH), Image.BILINEAR)

    canvas = shadow.copy()
    g_rgba = glass.convert("RGBA")
    g_rgba.putalpha(mask)
    canvas.alpha_composite(g_rgba)
    canvas.alpha_composite(overlay)
    return canvas, P


def _render_toast_text(w, h, s, title, body):
    """普通弹窗文字层（画布尺寸，内容区偏移 P），带柔和投影"""
    key = ("nt_txt", w, h, title, body)
    cached = _text_cache.get(key)
    if cached is not None:
        return cached
    from PIL import Image, ImageDraw, ImageFilter
    S = _SS
    P = int(GLASS_PAD * s)
    CW, CH = w + 2 * P, h + 2 * P
    KW, KH = CW * S, CH * S

    px = P * S + int(16 * s) * S
    max_w = (P + w) * S - px - int(12 * s) * S
    f_h = _load_font(False, _pt2px(9, s) * S)
    f_t = _load_font(True, _pt2px(12, s) * S)
    f_b = _load_font(False, _pt2px(10, s) * S)

    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    items = []
    if f_h is not None:
        items.append((px, P * S + int(11 * s) * S, "微信", f_h, NT_TEXT_TAG, "la"))
    if f_t is not None:
        items.append((px, P * S + int(34 * s) * S,
                      _fit_text(probe, title[:30], f_t, max_w),
                      f_t, NT_TEXT_MAIN, "la"))
    if f_b is not None:
        bt = body[:60] + ("..." if len(body) > 60 else "")
        items.append((px, P * S + int(56 * s) * S,
                      _fit_text(probe, bt, f_b, max_w),
                      f_b, NT_TEXT_SUB, "la"))

    img = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    # 先铺投影层再叠清晰层
    proj = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    pd = ImageDraw.Draw(proj)
    for (x, y, txt, fnt, _fill, anchor) in items:
        _draw_text_mixed(pd, x, y + 2 * S, txt, fnt, (10, 12, 30, 90), anchor)
    img.alpha_composite(proj.filter(ImageFilter.GaussianBlur(GS_TS_BLUR * S / 2)))
    d = ImageDraw.Draw(img)
    for (x, y, txt, fnt, fill, anchor) in items:
        _draw_text_mixed(d, x, y, txt, fnt, fill, anchor)

    img = img.resize((CW, CH), Image.LANCZOS)
    if len(_text_cache) > _TEXT_CACHE_MAX:
        _text_cache.clear()
    _text_cache[key] = img
    return img


def _render_redpacket_bg(w, h, s):
    """红包玻璃底（v2 固定毛玻璃）：红金垂直渐变 + 顶部柔光 + 磨砂颗粒，
    叠圆角蒙版 + 阴影 + 外描边 + 顶部渐隐高光；再画封口条与「開」钮。返回 (画布, P)。"""
    key = ("rp_bg", w, h)
    cached = _bg_cache.get(key)
    if cached is not None:
        return cached[0], cached[1]
    from PIL import Image, ImageDraw, ImageFilter
    S = _SS
    P = int(GLASS_PAD * s)
    CW, CH = w + 2 * P, h + 2 * P
    KW, KH = CW * S, CH * S
    R = int(RPG_RADIUS * s)

    # 1) 渐变 + 柔光 + 颗粒（磨砂质感）
    glass = _vert_grad(KW, KH, RPG_TOP, RPG_BOT)
    glow = Image.new("L", (KW, KH), 0)
    ImageDraw.Draw(glow).ellipse([KW * 0.12, -KH * 0.55, KW * 0.88, KH * 0.75], fill=52)
    glass = Image.composite(Image.new("RGB", (KW, KH), (255, 248, 236)), glass,
                            glow.filter(ImageFilter.GaussianBlur(KW * 0.06)))
    noise = Image.effect_noise((KW, KH), 18).convert("L").point(lambda v: v // 18)
    glass = Image.composite(Image.new("RGB", (KW, KH), (255, 255, 255)), glass, noise)

    # 2) 阴影
    oy, sblur, alpha = RPG_SHADOW
    canvas = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (CW, CH), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [P, P + int(oy * s), P + w - 1, P + int(oy * s) + h - 1],
        radius=R, fill=(0, 0, 0, int(alpha)))
    canvas.alpha_composite(
        shadow.filter(ImageFilter.GaussianBlur(sblur * s)).resize((KW, KH), Image.LANCZOS))

    # 3) 圆角裁形
    mask = Image.new("L", (KW, KH), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [P * S, P * S, (P + w) * S - 1, (P + h) * S - 1], radius=R * S, fill=255)
    canvas.paste(glass.convert("RGBA"), (0, 0), mask)

    # 4) 外描边
    lay = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    ImageDraw.Draw(lay).rounded_rectangle(
        [P * S, P * S, (P + w) * S - 1, (P + h) * S - 1], radius=R * S,
        outline=(255, 255, 255, RPG_BA), width=max(1, int(RPG_BW * s * S)))
    canvas.alpha_composite(lay)

    # 5) 内高光（仅顶部 18*s 范围内渐隐）
    hi = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    ImageDraw.Draw(hi).rounded_rectangle(
        [P * S + S, P * S + S, (P + w) * S - S - 1, (P + h) * S - S - 1],
        radius=max(1, (R - 1) * S), outline=(255, 255, 255, 255),
        width=max(1, int(RPG_HW * s * S)))
    fade = Image.new("L", (KW, KH), 0)
    ImageDraw.Draw(fade).rectangle([0, P * S, KW, (P + int(18 * s)) * S], fill=255)
    a_ch = Image.composite(hi.getchannel("A"), Image.new("L", (KW, KH), 0), fade)
    hi.putalpha(a_ch.point(lambda v: int(v * RPG_HA / 255)))
    canvas.alpha_composite(hi)

    # 6) 封口条 + 「開」钮（坐标全部加 P*S 偏移）
    d = ImageDraw.Draw(canvas)
    bar_h = max(3, int(6 * s)) * S
    x0 = P * S + R * S
    x1 = (P + w) * S - 1 - R * S
    d.rectangle([x0, P * S, x1, P * S + bar_h], fill=_hexa(RP_GOLD, 222))
    d.rectangle([x0, P * S + bar_h, x1, P * S + bar_h + S], fill=_hexa(RP_GOLD_D, 210))
    cx = P * S + int(52 * s) * S
    cy = P * S + (h // 2) * S
    rad = int(26 * s) * S
    d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=_hexa(RP_GOLD_L, 238),
              outline=_hexa(RP_GOLD_D, 255), width=max(2, int(2 * s)) * S)
    ir = rad - int(4 * s) * S
    d.ellipse([cx - ir, cy - ir, cx + ir, cy + ir], outline=_hexa(RP_GOLD, 255),
              width=max(1, int(1 * s)) * S)
    f_seal = _load_font(True, _pt2px(15, s) * S)
    if f_seal is not None:
        d.text((cx, cy), "開", font=f_seal, fill=_hexa(RP_SEAL_FG, 255), anchor="mm")

    out = canvas.resize((CW, CH), Image.LANCZOS)
    if len(_bg_cache) > _TEXT_CACHE_MAX:
        _bg_cache.clear()
    _bg_cache[key] = (out, P)
    return out, P


def _render_redpacket_text(w, h, s, title, body):
    """红包文字层（画布尺寸，内容区偏移 P），标题/正文分列「開」钮右侧"""
    key = ("rp_txt", w, h, title, body)
    cached = _text_cache.get(key)
    if cached is not None:
        return cached
    from PIL import Image, ImageDraw, ImageFilter
    S = _SS
    P = int(GLASS_PAD * s)
    CW, CH = w + 2 * P, h + 2 * P
    KW, KH = CW * S, CH * S

    tx = (P + int(94 * s)) * S
    cy = P * S + (h // 2) * S
    max_w = (P + w) * S - tx - int(16 * s) * S
    f_t = _load_font(True, _pt2px(12, s) * S)
    f_b = _load_font(False, _pt2px(10, s) * S)

    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    items = []
    if f_t is not None:
        items.append((tx, cy - int(15 * s) * S,
                      _fit_text(probe, title[:26], f_t, max_w),
                      f_t, RP_TEXT_MAIN, "lm"))
    if f_b is not None:
        bt = body[:42] + ("..." if len(body) > 42 else "")
        items.append((tx, cy + int(15 * s) * S,
                      _fit_text(probe, bt, f_b, max_w),
                      f_b, RP_TEXT_SUB, "lm"))

    img = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    proj = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    pd = ImageDraw.Draw(proj)
    for (x, y, txt, fnt, _fill, anchor) in items:
        _draw_text_mixed(pd, x, y + 2 * S, txt, fnt, (10, 12, 30, 90), anchor)
    img.alpha_composite(proj.filter(ImageFilter.GaussianBlur(4 * S)))
    d = ImageDraw.Draw(img)
    for (x, y, txt, fnt, fill, anchor) in items:
        _draw_text_mixed(d, x, y, txt, fnt, fill, anchor)

    img = img.resize((CW, CH), Image.LANCZOS)
    if len(_text_cache) > _TEXT_CACHE_MAX:
        _text_cache.clear()
    _text_cache[key] = img
    return img


# 检测更新弹窗的固定面板色：不抓屏、不随桌面壁纸变化，取原玻璃底实测均值作基调
PANEL_SOLID = (62, 66, 73)


def _render_toast_bg_solid(w, h, s):
    """固定色面板底（不抓屏）：竖直微渐变 + 同一套阴影/描边/高光。返回 (canvas, P)。"""
    from PIL import Image
    shadow, overlay, mask = _toast_static(w, h, s)
    P = int(GLASS_PAD * s)
    CW, CH = w + 2 * P, h + 2 * P
    top = tuple(max(0, min(255, int(round(v * 1.045)))) for v in PANEL_SOLID)
    bot = tuple(max(0, min(255, int(round(v * 0.945)))) for v in PANEL_SOLID)
    grad = Image.new("RGB", (1, CH))
    for y in range(CH):
        t = y / float(max(1, CH - 1))
        grad.putpixel((0, y), tuple(int(round(top[i] + (bot[i] - top[i]) * t))
                                    for i in range(3)))
    glass = grad.resize((CW, CH), Image.BILINEAR)
    canvas = shadow.copy()
    g_rgba = glass.convert("RGBA")
    g_rgba.putalpha(mask)
    canvas.alpha_composite(g_rgba)
    canvas.alpha_composite(overlay)
    return canvas, P


def _compose(bg, layer):
    """静态底图 + 内容层合成（copy 避免污染缓存）。

    底图是含 GLASS_PAD 外扩的画布（CW×CH），而面板控件层只覆盖内容区（W×H），
    两者尺寸不同：此时按居中（偏移 = GLASS_PAD 物理像素）对齐合成，
    否则控件层会贴到画布左上角、整体比玻璃底板偏上偏左 P 像素，
    停留时间行等控件行位置全部错位。尺寸相同时（弹窗文字层）原位合成。
    """
    img = bg.copy()
    if layer.size == img.size:
        img.alpha_composite(layer)
    else:
        ox = max(0, (img.width - layer.width) // 2)
        oy = max(0, (img.height - layer.height) // 2)
        img.alpha_composite(layer, (ox, oy))
    return img


# ── 分层窗口所需的 Win32 声明 ──
WS_EX_LAYERED = 0x00080000
GWL_EXSTYLE = -20
HWND_TOPMOST = -1                      # SetWindowPos：插到所有非置顶窗口之上
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
BI_RGB = 0
DIB_RGB_COLORS = 0

from ctypes import wintypes as _wt

_user32 = ctypes.windll.user32
_gdi32 = ctypes.windll.gdi32


class _POINT(ctypes.Structure):
    _fields_ = [("x", _wt.LONG), ("y", _wt.LONG)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", _wt.LONG), ("cy", _wt.LONG)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", _wt.DWORD), ("biWidth", _wt.LONG), ("biHeight", _wt.LONG),
                ("biPlanes", _wt.WORD), ("biBitCount", _wt.WORD),
                ("biCompression", _wt.DWORD), ("biSizeImage", _wt.DWORD),
                ("biXPelsPerMeter", _wt.LONG), ("biYPelsPerMeter", _wt.LONG),
                ("biClrUsed", _wt.DWORD), ("biClrImportant", _wt.DWORD)]


class _RGBQUAD(ctypes.Structure):
    _fields_ = [("rgbBlue", ctypes.c_ubyte), ("rgbGreen", ctypes.c_ubyte),
                ("rgbRed", ctypes.c_ubyte), ("rgbReserved", ctypes.c_ubyte)]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", _RGBQUAD * 1)]


def _setup_win32_api():
    u, g = _user32, _gdi32
    u.GetDC.argtypes = [_wt.HWND]
    u.GetDC.restype = _wt.HDC
    u.ReleaseDC.argtypes = [_wt.HWND, _wt.HDC]
    u.ReleaseDC.restype = ctypes.c_int
    u.GetParent.argtypes = [_wt.HWND]
    u.GetParent.restype = _wt.HWND
    u.GetWindowLongW.argtypes = [_wt.HWND, ctypes.c_int]
    u.GetWindowLongW.restype = _wt.LONG
    u.SetWindowLongW.argtypes = [_wt.HWND, ctypes.c_int, _wt.LONG]
    u.SetWindowLongW.restype = _wt.LONG
    u.UpdateLayeredWindow.argtypes = [_wt.HWND, _wt.HDC, ctypes.POINTER(_POINT),
                                      ctypes.POINTER(_SIZE), _wt.HDC, ctypes.POINTER(_POINT),
                                      _wt.DWORD, ctypes.POINTER(_BLENDFUNCTION), _wt.DWORD]
    u.UpdateLayeredWindow.restype = _wt.BOOL
    g.CreateCompatibleDC.argtypes = [_wt.HDC]
    g.CreateCompatibleDC.restype = _wt.HDC
    g.CreateDIBSection.argtypes = [_wt.HDC, ctypes.POINTER(_BITMAPINFO), _wt.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), _wt.HANDLE, _wt.DWORD]
    g.CreateDIBSection.restype = _wt.HANDLE
    g.SelectObject.argtypes = [_wt.HDC, _wt.HANDLE]
    g.SelectObject.restype = _wt.HANDLE
    g.DeleteObject.argtypes = [_wt.HANDLE]
    g.DeleteObject.restype = _wt.BOOL
    g.DeleteDC.argtypes = [_wt.HDC]
    g.DeleteDC.restype = _wt.BOOL


_setup_win32_api()

_FADE_MASK_CACHE = {}


def _apply_fade(img, d=None):
    """最外 d 像素 alpha 线性渐隐：0 → 原值；d<=0 原样返回。

    E2 方案的第 4 项：画布外扩区（PAD 内）只剩余极淡阴影，最外圈仍会形成
    一圈硬边，用 d 像素的线性 alpha 斜坡把边界抹平。
    mask 按 (w, h, d) 缓存，避免动画逐帧重建。
    """
    from PIL import Image, ImageChops, ImageDraw
    if d is None:
        d = GLASS_FADE
    d = int(d)
    if d <= 0:
        return img
    if img.mode != "RGBA":
        img = img.convert("RGBA")
    w, h = img.size
    if w <= 1 or h <= 1:
        return img
    d = max(1, min(d, max(1, min(w, h) // 2)))
    key = (w, h, d)
    mask = _FADE_MASK_CACHE.get(key)
    if mask is None:
        mask = Image.new("L", (w, h), 255)
        dr = ImageDraw.Draw(mask)
        for i in range(d):
            v = int(round(255 * (i + 0.5) / d))
            dr.rectangle([i, i, w - 1 - i, h - 1 - i], outline=v, width=1)
        _FADE_MASK_CACHE[key] = mask
    out = img.copy()
    out.putalpha(ImageChops.multiply(img.getchannel("A"), mask))
    return out


class _LayeredToast(object):
    """分层弹窗：Tk Toplevel(overrideredirect [+ topmost]) 加 WS_EX_LAYERED，
    用 UpdateLayeredWindow 贴 32bpp BGRA 位图，实现真正的每像素 alpha 圆角。

    topmost=False 时不强制置顶；topmost=True 时除 Tk 的 -topmost 外，
    还对两个 hwnd 各做一次 SetWindowPos(HWND_TOPMOST)（分层窗口只靠 Tk 属性
    常因 overrideredirect 而无 z-order 效果）。"""

    def __init__(self, root, image, x, y, const_alpha=255, fade=None, topmost=True):
        import tkinter as tk
        from PIL import Image
        if image.mode != "RGBA":
            image = image.convert("RGBA")
        # E2-A4：交付给分层窗口前先做最外圈渐隐（fade 为物理像素，默认 GLASS_FADE）
        self.image = _apply_fade(image, GLASS_FADE if fade is None else fade)
        # E2-A3：内层贴全透明位图，避免两层叠加使 alpha 累积为 1-(1-a)^2
        self._blank = Image.new("RGBA", self.image.size, (0, 0, 0, 0))
        self.w, self.h = image.size
        self.const_alpha = int(const_alpha)
        self.pos = (int(x), int(y))
        self._surfaces = []
        self.win = tk.Toplevel(root)
        self.win.overrideredirect(True)
        if topmost:
            self.win.attributes("-topmost", True)
        self.win.geometry(f"{self.w}x{self.h}+{self.pos[0]}+{self.pos[1]}")
        self.win.update_idletasks()
        inner = self.win.winfo_id()
        parent = _user32.GetParent(inner)
        # 顶层 wrapper + 内层 TkChild 一并分层，确保任意一层都不残留不透明底色
        for hwnd, is_top in ((parent, True), (inner, False)):
            if hwnd:
                self._attach(hwnd, is_top)
        self.blit(*self.pos)
        if topmost:
            self.set_topmost()

    def set_topmost(self):
        """把两个 hwnd 都插到 topmost 带（Tk 的 -topmost 对 overrideredirect 分层窗口不生效）。"""
        ok = False
        for hwnd, _hdc, _hbmp, _is_top, _bits in self._surfaces:
            try:
                if _user32.SetWindowPos(ctypes.c_void_p(hwnd),
                                        ctypes.c_void_p(HWND_TOPMOST),
                                        0, 0, 0, 0,
                                        SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE):
                    ok = True
            except Exception:
                pass
        return ok

    def _attach(self, hwnd, is_top):
        try:
            ex = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            _user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex | WS_EX_LAYERED)
            hdc_dst = _user32.GetDC(0)
            hdc_src = _gdi32.CreateCompatibleDC(hdc_dst)
            bmi = _BITMAPINFO()
            hdr = bmi.bmiHeader
            hdr.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            hdr.biWidth = self.w
            hdr.biHeight = -self.h          # 负值 = top-down
            hdr.biPlanes = 1
            hdr.biBitCount = 32
            hdr.biCompression = BI_RGB
            bits = ctypes.c_void_p()
            hbmp = _gdi32.CreateDIBSection(hdc_dst, ctypes.byref(bmi), DIB_RGB_COLORS,
                                           ctypes.byref(bits), None, 0)
            _user32.ReleaseDC(0, hdc_dst)
            if not hbmp or not bits:
                return False
            src = self.image if is_top else self._blank
            data = src.tobytes("raw", "BGRA")
            ctypes.memmove(bits, data, len(data))
            _gdi32.SelectObject(hdc_src, hbmp)
            self._surfaces.append((hwnd, hdc_src, hbmp, bool(is_top), bits))
            return True
        except Exception as e:
            return False

    def blit(self, x=None, y=None):
        if x is None or y is None:
            x, y = self.pos
        self.pos = (int(x), int(y))
        hdc_dst = _user32.GetDC(0)
        ok = False
        try:
            for hwnd, hdc_src, hbmp, is_top, _bits in self._surfaces:
                px, py = self.pos if is_top else (0, 0)
                pt_src = _POINT(0, 0)
                pt_dst = _POINT(int(px), int(py))
                size = _SIZE(self.w, self.h)
                bf = _BLENDFUNCTION(AC_SRC_OVER, 0, self.const_alpha, AC_SRC_ALPHA)
                if _user32.UpdateLayeredWindow(hwnd, hdc_dst, ctypes.byref(pt_dst),
                                               ctypes.byref(size), hdc_src, ctypes.byref(pt_src),
                                               0, ctypes.byref(bf), ULW_ALPHA):
                    ok = True
        finally:
            _user32.ReleaseDC(0, hdc_dst)
        return ok

    def move(self, x, y):
        try:
            self.win.geometry(f"{self.w}x{self.h}+{int(x)}+{int(y)}")
            self.win.update_idletasks()
        except Exception:
            pass
        self.blit(x, y)

    def winfo_exists(self):
        try:
            return bool(self.win.winfo_exists())
        except Exception:
            return False

    def destroy(self):
        for _hwnd, hdc_src, hbmp, _is_top, _bits in self._surfaces:
            try:
                _gdi32.DeleteObject(hbmp)
                _gdi32.DeleteDC(hdc_src)
            except Exception:
                pass
        self._surfaces = []
        try:
            self.win.destroy()
        except Exception:
            pass


def _toast_alive(t):
    try:
        return bool(t.winfo_exists())
    except Exception:
        return False


def _place_toast(t, x, y, w, h):
    try:
        if isinstance(t, _LayeredToast):
            t.move(x, y)
        else:
            t.geometry(f"{w}x{h}+{int(x)}+{int(y)}")
    except Exception:
        pass


# ══════════════════════════════════════════════════════════════════
def _get_scale(root):
    """直接取 Windows 系统 DPI 缩放比，不再从屏幕尺寸推算"""
    try:
        import ctypes
        _u32 = ctypes.windll.user32
        _g32 = ctypes.windll.gdi32
        # 64 位下 HWND/HDC 必须显式声明为指针类型，
        # 否则默认 c_int 会截断高位句柄 → OverflowError，且 ReleaseDC 永不执行造成 GDI 泄漏
        _u32.GetDC.restype = ctypes.c_void_p
        _u32.GetDC.argtypes = [ctypes.c_void_p]
        _u32.ReleaseDC.restype = ctypes.c_int
        _u32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        _g32.GetDeviceCaps.restype = ctypes.c_int
        _g32.GetDeviceCaps.argtypes = [ctypes.c_void_p, ctypes.c_int]
        hdc = _u32.GetDC(None)
        if not hdc:
            raise OSError("GetDC 返回空句柄")
        try:
            dpi = _g32.GetDeviceCaps(hdc, 88)  # LOGPIXELSX
        finally:
            _u32.ReleaseDC(None, hdc)          # 异常路径也必须释放，杜绝 GDI 泄漏
        return max(0.5, min(2.0, dpi / 96.0))
    except Exception as e:
        _note_err("_get_scale", e)
        # 兜底：仍用屏幕尺寸推算
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        w_ratio = sw / 2560.0
        h_ratio = sh / 1440.0
        return max(0.5, min(2.0, min(w_ratio, h_ratio)))


# ── DPI 统一像素换算（D 组）──
_SCALE_CACHE = {}


def _scale_px(v, s=1.0):
    """面板 / 弹窗统一像素换算：禁止半像素，最小 1。"""
    return max(1, int(round(v * s)))


def _get_scale_cached(root=None):
    """同一进程复用缩放比，避免面板与弹窗取到不同值（多显示器场景）。"""
    if "s" not in _SCALE_CACHE:
        _SCALE_CACHE["s"] = _get_scale(root)
    return _SCALE_CACHE["s"]


def _panel_scale(root=None):
    """控制面板专用缩放比 = DPI 缩放 × 设计基准放大系数（v0.3.0 修复①）。

    ① 字体发虚的根因不是字体文件，而是「1 个逻辑像素 = 1 个物理像素」时汉字
       笔画只有 1–2px：12pt 在 s=1.0 下仅 16px、10pt 仅 13px，投影模糊 1.8px
       直接把笔画盖灰。这里把整组几何与字号同时乘 PANEL_UI_SCALE，比例不变、
       像素变大，字形才立得住。
    ② 面板物理尺寸 = PANEL_W*s × PANEL_H*s，若乘完超出可用屏幕（小屏 +
       高 DPI），按屏宽/屏高反向夹紧，避免面板跑到屏幕外。
    """
    try:
        s = float(_get_scale_cached(root)) * PANEL_UI_SCALE
    except Exception:
        s = float(PANEL_UI_SCALE)
    try:
        sw = int(ctypes.windll.user32.GetSystemMetrics(0))
        sh = int(ctypes.windll.user32.GetSystemMetrics(1))
        if sw > 0 and sh > 0:
            s = min(s, (sh - 64.0) / float(PANEL_H), (sw - 64.0) / float(PANEL_W))
    except Exception as e:
        _note_err("_panel_scale.clamp", e)
    return max(0.8, min(4.0, s))


def _show_toast(root, title, body):
    """普通消息弹窗（分层窗口 + PIL 超采样，右下角，位置与红包弹窗一致）"""
    s = _get_scale_cached(root)
    nw = int(NOTIFY_W * s)
    nh = int(NOTIFY_H * s)
    margin = int(MARGIN * s)
    bottom_off = int(60 * s)
    gap = int(8 * s)
    P = int(GLASS_PAD * s)                    # 画布外扩（阴影/模糊溢出空间）
    CW, CH = nw + 2 * P, nh + 2 * P           # 窗口尺寸 = 画布尺寸

    # 用 GetSystemMetrics 取物理分辨率，避免 Tkinter DPI 感知不一致
    SM_CXSCREEN = 0
    SM_CYSCREEN = 1
    screen_w = ctypes.windll.user32.GetSystemMetrics(SM_CXSCREEN)
    screen_h = ctypes.windll.user32.GetSystemMetrics(SM_CYSCREEN)

    if not hasattr(root, "active_toasts"):
        root.active_toasts = []

    root.active_toasts = [w for w in root.active_toasts if _toast_alive(w)]

    x = screen_w - nw - margin
    base_y = screen_h - nh - bottom_off

    offset = nh + gap
    for i, existing in enumerate(root.active_toasts):
        new_y = base_y - (len(root.active_toasts) - i) * offset
        _place_toast(existing, x - P, new_y - P, CW, CH)

    y = base_y

    # 抓屏锚点取内容区左上角（不含 P），玻璃才与背后画面严格对齐
    bg, _ = _render_toast_bg(nw, nh, s, x, y)
    img = _compose(bg, _render_toast_text(nw, nh, s, title, body))
    tw = _LayeredToast(root, img, x - P, y - P, const_alpha=255,
                       fade=_scale_px(GLASS_FADE, s))

    def close():
        try:
            tw.destroy()
        except Exception:
            pass
        if hasattr(root, "active_toasts"):
            root.active_toasts = [w for w in root.active_toasts if _toast_alive(w)]
            for i, existing in enumerate(root.active_toasts):
                new_y = base_y - (len(root.active_toasts) - 1 - i) * offset
                _place_toast(existing, x - P, new_y - P, CW, CH)

    def on_click(e=None):
        _activate_wechat_focus()
        close()

    try:
        tw.win.bind("<Button-1>", on_click)
    except Exception:
        pass

    root.active_toasts.append(tw)
    tw.win.after(get_duration_ms(), close)


# ══════════════════════════════════════════════════════════════════
#                  微信红包样式弹窗
# ══════════════════════════════════════════════════════════════════

# ── 红包提示音（仅红包消息，异步播放，失败静默）─────────────────
_RP_SOUND = {"path": None, "resolved": False}


def _sound_path():
    """定位红包提示音文件。打包后位于 _internal/data/notify.wav；
    源码运行时位于脚本同级 data/notify.wav。找不到返回空串。"""
    name = "notify.wav"
    cands = []
    base = getattr(sys, "_MEIPASS", None)
    if base:
        cands.append(os.path.join(base, "data", name))
        cands.append(os.path.join(base, name))
    try:
        cands.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", name))
    except Exception:
        pass
    try:
        cands.append(os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "data", name))
    except Exception:
        pass
    for p in cands:
        try:
            if os.path.exists(p):
                return p
        except Exception:
            continue
    return ""


def _play_redpacket_sound():
    """播放红包提示音（winsound 异步，单次 <0.1ms，异常静默）。
    仅由 _show_redpacket_toast 调用；普通消息弹窗 _show_toast 不调用。"""
    try:
        import winsound
        if not _RP_SOUND["resolved"]:
            _RP_SOUND["path"] = _sound_path()
            _RP_SOUND["resolved"] = True
        p = _RP_SOUND["path"]
        if p:
            winsound.PlaySound(
                p, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            )
    except Exception:
        pass


def _is_redpacket(msg):
    """判断会话列表消息是否为微信红包。
    微信红包在会话列表中的消息类型标签为「[微信红包]」（私聊：'[微信红包] 恭喜发财，大吉大利'；
    群聊：'发送者昵称: [微信红包] ...'）。领取提示类消息（如'XX领取了你的红包'）不含该标签。"""
    if not msg:
        return False
    return "[微信红包]" in msg


def _show_redpacket_toast(root, title, body):
    """微信红包样式弹窗（分层窗口 + PIL 超采样，右下角，位置与普通弹窗一致）"""
    s = _get_scale_cached(root)
    nw = int(380 * s)
    nh = int(110 * s)
    margin = int(20 * s)
    bottom_off = int(60 * s)
    gap = int(8 * s)

    SM_CXSCREEN = 0
    SM_CYSCREEN = 1
    screen_w = ctypes.windll.user32.GetSystemMetrics(SM_CXSCREEN)
    screen_h = ctypes.windll.user32.GetSystemMetrics(SM_CYSCREEN)

    if not hasattr(root, "active_toasts"):
        root.active_toasts = []
    root.active_toasts = [w for w in root.active_toasts if _toast_alive(w)]

    P = int(GLASS_PAD * s)                    # 画布外扩（阴影溢出空间）
    CW, CH = nw + 2 * P, nh + 2 * P

    x = screen_w - nw - margin
    base_y = screen_h - nh - bottom_off
    offset = nh + gap
    for i, existing in enumerate(root.active_toasts):
        new_y = base_y - (len(root.active_toasts) - i) * offset
        _place_toast(existing, x - P, new_y - P, CW, CH)

    y = base_y

    bg, _ = _render_redpacket_bg(nw, nh, s)
    img = _compose(bg, _render_redpacket_text(nw, nh, s, title, body))
    tw = _LayeredToast(root, img, x - P, y - P, const_alpha=255,
                       fade=_scale_px(GLASS_FADE, s))

    # 仅红包消息：弹窗出现即异步播放提示音（异常静默，绝不影响弹窗）
    _play_redpacket_sound()

    def close():
        try:
            tw.destroy()
        except Exception:
            pass
        if hasattr(root, "active_toasts"):
            root.active_toasts = [w for w in root.active_toasts if _toast_alive(w)]

    def on_click(e=None):
        _activate_wechat_focus()
        close()

    try:
        tw.win.bind("<Button-1>", on_click)
    except Exception:
        pass

    root.active_toasts.append(tw)
    tw.win.after(get_duration_ms(), close)


# ══════════════════════════════════════════════════════════════════
#                     UIA 消息解析
# ══════════════════════════════════════════════════════════════════



_wechat_hwnd_cache = [0]


def _wechat_window_handle():
    """快速嗅探微信主窗口 HWND（命中缓存 ~0ms，无需 COM），返回 0 表示未找到。

    注意: 微信 4.x 的 Win32 层类名是 Qt5xxxxQWindowIcon、标题是当前聊天对象名（动态变化），
    与 UIA 层的 mmui::MainWindow / Weixin 并不一致，因此**不能**用标题匹配定位:
    4.2.x 进程里同时存在多个标题都为 "Weixin" 的隐藏辅助窗口（如 Qt51514QWindowToolSaveBits
    394x70），按标题命中的正是它们，ControlFromHandle 之后拿到的是子级为 0 的 QLabel，
    表现为"静默读不到会话"。现改为按进程名枚举全部顶层窗口后**按特征打分取最高分**，
    辅助窗口 / 托盘消息窗口 / 输入法窗口直接剔除（见 issue #1）。
    """
    u = ctypes.windll.user32

    # 0) 缓存命中（微信未重启时 HWND 不变）
    h = _wechat_hwnd_cache[0]
    try:
        if h and u.IsWindow(h):
            return h
    except Exception as e:
        _note_err("_wechat_window_handle.cache", e)
    _wechat_hwnd_cache[0] = 0

    try:
        import ctypes.wintypes as wt
        k = ctypes.windll.kernel32
        found = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

        # 这些窗口的标题同样是 "Weixin"，必须靠类名剔除
        _BAD_CLS = ("ToolSaveBits", "TrayIcon", "SystemMessage",
                    "PowerMessage", "IME", "MSCTF")

        def _cls_of(hwnd):
            b = ctypes.create_unicode_buffer(256)
            u.GetClassNameW(hwnd, b, 256)
            return b.value or ""

        def _cb(hwnd, _lparam):
            pid = wt.DWORD(0)
            u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if not pid.value:
                return True
            hp = k.OpenProcess(0x1000, False, pid.value)  # QUERY_LIMITED_INFORMATION
            if not hp:
                return True
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wt.DWORD(1024)
                if not k.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(size)):
                    return True
                n = buf.value.lower()
                if not (n.endswith("\\weixin.exe") or n.endswith("\\wechat.exe")):
                    return True
            except Exception as e:
                _note_err("_wechat_window_handle.enum", e)
                return True
            finally:
                k.CloseHandle(hp)

            cls = _cls_of(hwnd)
            if cls and any(x in cls for x in _BAD_CLS):
                return True          # 辅助 / 消息 / 输入法窗口，直接排除

            score = 0
            if cls:
                if cls.endswith("QWindowIcon"):
                    score += 100     # 微信 4.x 主窗口
                if cls.startswith("Qt"):
                    score += 20
            if u.IsWindowVisible(hwnd):
                score += 50
            if not u.IsIconic(hwnd):
                score += 30
            # 尺寸只加分、绝不作过滤条件: 主窗口最小化到任务栏时 rect 会缩成 160x28 且 IsIconic=True
            r = wt.RECT()
            if u.GetWindowRect(hwnd, ctypes.byref(r)):
                if (r.right - r.left) >= 300 and (r.bottom - r.top) >= 300:
                    score += 20
            tl = ctypes.create_unicode_buffer(256)
            u.GetWindowTextW(hwnd, tl, 256)
            if tl.value in ("Weixin", "微信"):
                score += 10
            found.append((score, hwnd))
            return True

        u.EnumWindows(WNDENUMPROC(_cb), 0)
        if found:
            found.sort(key=lambda x: x[0], reverse=True)
            best = found[0][1]
            _wechat_hwnd_cache[0] = best
            return best

        # 兜底: 旧版微信(3.x)只有一个标题为 Weixin / 微信 的主窗口，此时标题匹配才安全
        for title in ("Weixin", "微信"):
            hh = u.FindWindowW(None, title)
            if hh:
                _wechat_hwnd_cache[0] = hh
                return hh
    except Exception as e:
        _note_err("_wechat_window_handle", e)
    return 0


def _is_time_line(p):
    """判断是否为微信会话列表的时间行（纯时间格式）
    避免消息内容中的时间词（今天/下午/上午等）被误判为时间行
    """
    p = p.strip()
    if not p:
        return False
    # 纯时间: 20:30 / 9:05
    if re.match(r"^\d{1,2}:\d{2}$", p):
        return True
    # 时间词: 昨天/今天/上午/下午/刚刚
    if p in TIME_WORDS:
        return True
    # 昨天/今天/星期X (+ 时间)
    if re.match(r"^(昨天|今天|星期[一二三四五六日天])(\s+\d{1,2}:\d{2})?$", p):
        return True
    # 上午/下午 + 时间
    if re.match(r"^(上午|下午)\s+\d{1,2}:\d{2}$", p):
        return True
    # X月X日
    if re.match(r"^\d{1,2}月\d{1,2}日$", p):
        return True
    # MM/DD、M/D（微信会话列表跨天日期，如 "09/22"）
    m = re.match(r"^(\d{1,2})[/-](\d{1,2})$", p)
    if m and 1 <= int(m.group(1)) <= 12 and 1 <= int(m.group(2)) <= 31:
        return True
    # YYYY/MM/DD、YYYY-MM-DD
    if re.match(r"^\d{4}[/-]\d{1,2}[/-]\d{1,2}$", p):
        return True
    # 日期 + 免打扰标签混排（如 "09/22 消息免打扰"）
    if re.match(r"^\d{1,2}[/-]\d{1,2}\s+(消息免打扰|免打扰)$", p):
        return True
    if re.match(r"^\d{1,2}月\d{1,2}日\s+(消息免打扰|免打扰)$", p):
        return True
    return False


def parse_session(cell_name):
    """解析 mmui::ChatSessionCell 的 Name 属性
    格式: "会话名\\n已置顶\\n[N条] 消息内容\\n时间\\n[标签...]"
    返回: {"user":..., "msg":..., "unread":..., "time":..., "raw":...} 或 None
    """
    if not cell_name or not cell_name.strip():
        return None
    raw = cell_name.replace("已置顶", "").strip()
    parts = raw.split("\n")
    if len(parts) < 2:
        return None

    user = parts[0]
    start = 1
    unread = ""

    for i in range(start, min(start + 2, len(parts))):
        p = parts[i]
        if "条未读" in p:
            unread = p
            start = i + 1
            break
        elif p.startswith("[") and "条]" in p:
            unread = p

    end = len(parts)
    time_label = ""
    for i in range(len(parts) - 1, start - 1, -1):
        if _is_time_line(parts[i]):
            end = i
            time_label = parts[i].strip()
            break

    # 逐段拼接消息，并剔除混入的会话标签（如 "MM/DD 消息免打扰" 中的 "消息免打扰"）
    msg_parts = []
    for p in parts[start:end]:
        p = p.strip()
        for label in ("消息免打扰", "免打扰"):
            p = p.replace(label, "")
        p = p.strip()
        if p:
            msg_parts.append(p)
    msg = " ".join(msg_parts)
    msg = re.sub(r"\[\d+条\]", "", msg).strip()

    return {"user": user, "unread": unread, "msg": msg, "time": time_label, "raw": raw}


def _unread_num(unread_text):
    """从未读标签解析未读条数。'3条未读'→3；'[10条] 某人: xxx'→10；无未读→-1。
    未读数递增视为"来了新消息"，用于识别同文案的重复消息
    （微信 UIA 不提供秒级时间戳与消息 ID，未读数是唯一可用的"新消息"信号）。"""
    if not unread_text:
        return -1
    m = re.search(r"(\d+)\s*条", unread_text)
    return int(m.group(1)) if m else -1


def _legacy_msg_text(stored):
    """兼容旧版记录格式（'时间标签|消息文本' 或 纯文本），提取其中的消息文本部分。"""
    if not isinstance(stored, str):
        return None
    if "|" in stored:
        head, tail = stored.split("|", 1)
        if _is_time_line(head):
            return tail
    return stored


def _is_new_msg(prev, msg, cur_u):
    """判断该会话本轮是否来了新消息（决定要不要弹窗）。
    prev : 上一轮记录 {"m": 消息文本, "u": 未读数}，兼容旧格式字符串 / None
    msg  : 本轮消息文本
    cur_u: 本轮未读数（无未读为 -1）
    判据 : 首次见到该会话时若有未读则弹一次建基准；以后仅认未读数增加。
    理由 : 微信会话列表里己方发出的预览固定带「我:」前缀，文本变化无法区分
           "对方发来"与"自己发出"；而未读标签只会在收到新消息时上涨，
           是区分收发方向的唯一可靠信号。
           注意 : 不能一上来就拒收 prev_u is None 的情况——否则首次启动时
           的第一条消息永远不会弹（prev_u=None 时恒返 False）。
    """
    prev_u = prev.get("u") if isinstance(prev, dict) else None
    if prev_u is None:
        return cur_u >= 1
    return cur_u > prev_u


# ── 会话列表控件缓存 ──
# 实测微信控件树极少重建（4 小时内主窗口 0 次丢失、会话列表控件仅 1-2 次失效），
# 命中缓存可省掉每轮 searchDepth=20 的深搜，单轮耗时由 ~1.4s 降至 ~0.4-0.6s。
# 只缓存控件对象本身；GetChildren 返回的会话项每轮都重新读取（内容会变）。
# 缓存失效（Exists 返回 False / 抛异常）自动回退到完整深搜，且失败轮不更新去重记录，
# 因此不会漏消息，只会延迟 1-2 秒。
# ── 空结果诊断（issue #1 补充建议）──
# 原实现读不到会话时完全静默（error.log 为空），用户无法自查。
# 现按"连续 N 轮"限频落盘: 正常轮次零日志，只有持续失败才写一次，不会刷屏。
_EMPTY_STREAK = [0]
_EMPTY_WARN_AT = 5


def _note_empty(reason):
    """连续 _EMPTY_WARN_AT 轮读不到会话时，把原因写进 error.log（限频）。"""
    _EMPTY_STREAK[0] += 1
    n = _EMPTY_STREAK[0]
    if n == _EMPTY_WARN_AT or (n > _EMPTY_WARN_AT and n % (20 * _EMPTY_WARN_AT) == 0):
        _note_err("read_sessions 连续 %d 轮读不到会话: %s" % (n, reason))


def _clear_empty():
    _EMPTY_STREAK[0] = 0


def _enum_session_cells(table):
    """枚举会话表下的 mmui::ChatSessionCell 并逐项解析，返回解析成功的会话列表。"""
    out = []
    for c in table.GetChildren():
        if c.ControlTypeName == "ListItemControl" and c.ClassName == "mmui::ChatSessionCell":
            p = parse_session(c.Name)
            if p:
                out.append(p)
    return out


_cached_table = None
_last_cache_hit = False    # 上一轮 read_sessions 是否走了缓存快路径（仅用于日志观测）


def read_sessions(hwnd=0):
    import uiautomation as auto
    global _cached_table, _last_cache_hit
    _last_cache_hit = False
    auto.SetGlobalSearchTimeout(1)
    import pythoncom

    # ── 快路径: 命中缓存的会话列表控件，直接枚举会话项（省掉每轮深搜）──
    #    异常(控件失效 / COM 抖动)时先原地重试 1 次，仍失败才丢缓存：
    #    掉缓存要重新完整深搜约 2s，成本是命中路径的 600 倍，不轻易丢弃。
    if _cached_table is not None:
        for _attempt in (1, 2):
            try:
                if _cached_table.Exists(0):
                    _sessions = _enum_session_cells(_cached_table)
                    if _sessions:
                        _last_cache_hit = True
                        _clear_empty()
                        return _sessions
                break              # Exists 为 False: UI 已重建，重试无意义，直接落完整流程
            except Exception as e:
                if _attempt == 2:
                    logd(f"[缓存] 快路径连续失败，丢弃缓存: {e!r}")
                    _cached_table = None
                    break
                logd(f"[缓存] 快路径异常，重试 1 次: {e!r}")
                time.sleep(0.02)

    # ── HWND 直连快路径（issue #1 核心修复）──
    # 调用方已用 _wechat_window_handle() 精确定位主窗口，直接 ControlFromHandle 即可，
    # 不必从桌面根控件枚举。原流程优先 root.GetChildren(): 它会逐个唤醒所有顶层窗口的
    # UIA provider，只要其中一个无响应就整轮阻塞（实测 60s 不返回且**不抛异常**），
    # 于是下面 except 里"改走 HWND 直连"的兜底永远不可达。故把 HWND 直连提到最前，
    # root.GetChildren() 降级为最后兜底。
    if hwnd:
        try:
            _mw = auto.ControlFromHandle(hwnd)
            _mcls = (_mw.ClassName or "") if _mw is not None else ""
            if _mcls == "mmui::MainWindow":
                _t = _mw.Control(searchDepth=20, Name="会话", ClassName="mmui::XTableView")
                if _t is not None and _t.Exists(0):
                    _ss = _enum_session_cells(_t)
                    if _ss:
                        _cached_table = _t
                        _clear_empty()
                        return _ss
                    _note_empty("直连会话表存在但无会话项")
                else:
                    _note_empty("直连未找到会话表 mmui::XTableView")
            else:
                _note_empty("HWND 直连类名不是 mmui::MainWindow: %r" % (_mcls,))
        except Exception as e:
            logd(f"[HWND] 快路径失败，回落原流程: {e!r}")

    try:
        # ── COM 健康检查: Exists(0) ~0ms 试探连通性，断连直接 None ──
        try:
            root = auto.GetRootControl()
            if not root.Exists(0):
                logd("[COM] 根控件不可用")
                return None
        except Exception as e:
            logd(f"[COM] 根控件异常: {e!r}")
            return None

        mainwin = None
        try:
            for c in root.GetChildren():
                cn = c.ClassName or ""
                # 只认 mmui::MainWindow。微信 4.x 的顶层窗口有两套类名且必须分开看:
                #   Win32 层 = Qt51514QWindowIcon（顶层窗口由 Qt 承载）、标题 = 当前聊天对象名（动态变化）
                #   UIA  层 = mmui::MainWindow（控件树由 mmui 框架提供，完整可枚举）
                # 两者共存，不构成"Qt 渲染所以读不到控件"的关系，故不能用 Win32 类名做匹配，
                # 也不再保留 "QWindowIcon" in cn 的兼容分支。
                if cn == "mmui::MainWindow":
                    mainwin = c
                    break
        except Exception as e:
            # 枚举根窗口失败: 典型为 COM 断开(-2147220991)，退回 HWND 直连
            logd(f"[窗口] 枚举根窗口异常，改走 HWND 直连: {e!r}")
            if hwnd:
                try:
                    mainwin = auto.ControlFromHandle(hwnd)
                except Exception as e2:
                    logd(f"[窗口] HWND 直连失败: {e2!r}")
                    return None
            if not mainwin:
                return None

        if not mainwin:
            logd("[窗口] 未找到微信主窗口")
            _note_empty("根控件下未找到 mmui::MainWindow")
            return None

        if not mainwin.Exists(0):
            logd("[窗口] 主窗口句柄已失效")
            _note_empty("主窗口句柄已失效")
            return None

        # ── 注意: 不要钻入 MMUIRenderSubWindowHW ──
        # 4.2.0.13 实测控件树归属:
        #   主窗口 mmui::MainWindow 下 2 个子元素
        #     ├─ MMUIRenderSubWindowHW (PaneControl)  直接子级数 = 0，空壳
        #     └─ QWidget               (GroupControl) 3 个子级，会话表在这条分支下
        #   会话表父链: XTableView ← ChatSessionList ← ... ← QWidget ← ... ← MainWindow（共 14 层）
        # 从 MMUIRenderSubWindowHW 起搜 depth=20 必然搜不到（1.0s 超时返回空）。
        # 旧代码在"只有 1 个子元素且类名含 MMUIRenderSubWindowHW"时钻入该空壳，
        # 结果只会直接搜不到会话列表，属确定性错误分支，已删除。

        # ── 定位会话列表: 实测真实深度 14 层，searchDepth=20 一次到位 ──
        #    (原 searchDepth=30 的重搜段为冗余：20 能命中的场景 30 不会多命中，
        #     20 命不中的场景 30 同样命不中，已删除。)
        table = None
        try:
            table = mainwin.Control(searchDepth=20, Name="会话", ClassName="mmui::XTableView")
        except Exception as e:
            logd(f"[定位] 会话表搜索异常: {e!r}")
        if table is None or not table.Exists(0):
            try:
                table = mainwin.Control(searchDepth=20, Name="会话")
            except Exception as e:
                logd(f"[定位] 会话表(仅按名称)搜索异常: {e!r}")
                table = None
        if table is None or not table.Exists(0):
            logd("[定位] 未找到会话列表控件")
            _note_empty("主窗口下未找到会话列表控件")
            return []

        _cached_table = table          # 缓存控件对象，供后续轮次走快路径
        try:
            children = list(table.GetChildren())
        except Exception as e:
            logd(f"[定位] 枚举会话项异常，丢弃缓存: {e!r}")
            _cached_table = None
            return None

        sessions = []
        for c in children:
            if c.ControlTypeName == "ListItemControl" and c.ClassName == "mmui::ChatSessionCell":
                p = parse_session(c.Name)
                if p:
                    sessions.append(p)
        if sessions:
            _clear_empty()
        else:
            _note_empty("会话表枚举结果为空")
        return sessions

    except Exception as e:
        logd(f"[read_sessions] 未捕获异常: {e!r}")
        return None


# ══════════════════════════════════════════════════════════════════
#      UIA gate 判定层（v0.2.8 新增，方案来自 wechatauto-replica）
# ══════════════════════════════════════════════════════════════════
# 每次抓到 weixin.exe 时，先问一次 Weixin.dll 里 QAccessible 的 active byte：
#   值 == 1  → 已激活，跳过修改，直接走原有抓取流程
#   值 != 1  → 该字节写 1 并回读确认，再走原有抓取流程
# 判定跑在后台线程（首次无缓存要扫 Weixin.dll 的 200MB），绝不占住 Tk 主循环；
# 只改运行中进程的 1 个字节，微信重启后 PID 变化会重新判定一次。
_uia_gate = {}            # pid -> {state, value, rva, dll, msg, ts, tree_ready, confirmed}
_uia_gate_lock = threading.Lock()
_UIA_GATE_RETRY = 3600.0  # 判定失败后同一 PID 的重试冷却（秒）
_UIA_GATE_RETRYABLE = ("failed", "no_gate", "no_proc")


def _wechat_pid_of(hwnd):
    """窗口句柄 → 进程 PID（微信重启后 PID 变化，gate 判定按 PID 归档）。"""
    try:
        import ctypes.wintypes as wt
        pid = wt.DWORD(0)
        ctypes.windll.user32.GetWindowThreadProcessId(wt.HWND(hwnd), ctypes.byref(pid))
        return int(pid.value) or 0
    except Exception as e:
        _note_err("_wechat_pid_of", e)
        return 0


def _kick_uia_gate(hwnd, tree_ready=False):
    """非阻塞入口：同一微信 PID 只判定一次，失败项按冷却重试。"""
    pid = _wechat_pid_of(hwnd)
    if not pid:
        return
    spawn = False
    with _uia_gate_lock:
        rec = _uia_gate.get(pid)
        if rec is None:
            _uia_gate[pid] = {"state": "pending", "value": None, "rva": None,
                              "dll": "", "msg": "", "ts": time.time(),
                              "tree_ready": bool(tree_ready), "confirmed": False}
            spawn = True
        else:
            if tree_ready:
                rec["tree_ready"] = True
            if rec.get("state") == "pending":
                return
            if (rec.get("state") in _UIA_GATE_RETRYABLE
                    and time.time() - rec.get("ts", 0) > _UIA_GATE_RETRY):
                rec.update({"state": "pending", "ts": time.time()})
                spawn = True
    if spawn:
        threading.Thread(target=_uia_gate_worker, args=(pid,), daemon=True).start()


def _uia_gate_tree_ready(pid):
    with _uia_gate_lock:
        rec = _uia_gate.get(pid) or {}
        return bool(rec.get("tree_ready"))


def _uia_gate_worker(pid):
    """后台线程：读值 →（不为 1 时）写 1 → 回读确认。不碰 uiautomation。"""
    try:
        import wechat_uia
    except Exception as e:
        _note_err("_uia_gate_worker.import", e)
        with _uia_gate_lock:
            _uia_gate[pid] = {"state": "failed", "value": None, "rva": None, "dll": "",
                              "msg": f"wechat_uia 模块不可用: {e!r}", "ts": time.time(),
                              "tree_ready": False, "confirmed": False}
        log(f"[UIA] gate 判定跳过：wechat_uia 模块不可用（{e!r}）")
        return
    try:
        res = wechat_uia.check_and_activate(
            pid,
            logger=log,
            tree_ready=_uia_gate_tree_ready(pid),
            tree_ready_probe=lambda: _uia_gate_tree_ready(pid),
        )
    except Exception as e:
        _note_err("_uia_gate_worker.run", e)
        res = {"state": "failed", "value": None, "rva": None, "dll": "", "msg": repr(e)}

    with _uia_gate_lock:
        prev = _uia_gate.get(pid) or {}
        res.update({"ts": time.time(),
                    "tree_ready": bool(prev.get("tree_ready")),
                    "confirmed": bool(prev.get("confirmed"))})
        _uia_gate[pid] = res

    state = res.get("state")
    if state == "already":
        log(f"[UIA] gate 值=1，跳过修改（{res.get('msg')}）")
    elif state == "patched":
        log(f"[UIA] gate 值={res.get('value')}，已写入 1（RVA 0x{res.get('rva') or 0:X}）")
    elif state == "skipped":
        log(f"[UIA] {res.get('msg')}")
    else:
        log(f"[UIA] gate 判定未生效：{res.get('msg')}")


def _uia_gate_confirm(hwnd):
    """主线程确实抓到会话后调用：把生效地址固化成首选候选（下次免扫描）。"""
    pid = _wechat_pid_of(hwnd)
    if not pid:
        return
    with _uia_gate_lock:
        rec = _uia_gate.get(pid)
        if not rec or rec.get("state") != "patched" or rec.get("confirmed"):
            return
        rec["confirmed"] = True
        rva, dll = rec.get("rva"), rec.get("dll")
    if not rva or not dll:
        return
    try:
        import wechat_uia
        wechat_uia.mark_verified(dll, rva)
        log(f"[UIA] 控件树已可用，生效地址 0x{rva:X} 已固化到缓存")
    except Exception as e:
        _note_err("_uia_gate_confirm", e)


def reset_uia(reason=""):
    """重建 UIA/COM 连接。不再 sleep：阻塞点在 Tk 主线程，会让弹窗与退出检测全停，
    退避改由调用方用 root.after 非阻塞安排。"""
    import pythoncom
    global _cached_table
    _cached_table = None       # COM 重连后旧控件引用必然失效，一并清掉
    logd(f"[COM] 重建 UIA 连接 | {reason}")
    try:
        pythoncom.CoUninitialize()
    except Exception as e:
        logd(f"[COM] CoUninitialize 异常: {e!r}")
    try:
        pythoncom.CoInitialize()
    except Exception as e:
        logd(f"[COM] CoInitialize 异常: {e!r}")


# ══════════════════════════════════════════════════════════════════
#              文件事件唤醒（方案A：监听微信数据库目录）
# ══════════════════════════════════════════════════════════════════
# 原理: db_storage\{session,message} 下的 .db-wal 变化即"有新数据落盘"。
# 用 ReadDirectoryChangesW 阻塞等事件（内核回调，零轮询开销），
# 300ms 去抖把一次写入产生的多文件事件合并成一次唤醒，再驱动 _poll。
# 判定逻辑与弹窗逻辑完全不变，只替换驱动源。
DEBOUNCE_SEC      = 0.3     # 事件合并窗口
BURST_SCANS       = 3       # 唤醒后跟进扫描轮数（等微信把 db 变化渲染进 UI 树）
BURST_GAP_MS      = 300
IDLE_TICK_MS      = 100     # 空闲时检查唤醒标志的间隔（纯内存判断，不碰 UIA）
FALLBACK_SCAN_SEC = 120     # 兜底：超过该秒数无任何事件也强制扫一次（实测微信静默期写入很稀疏）
NO_WECHAT_GAP_MS  = 2000    # 微信窗口不存在时的探测间隔

FILE_LIST_DIRECTORY        = 0x0001
FILE_SHARE_ALL             = 0x0007
OPEN_EXISTING              = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
NOTIFY_FILTER = 0x0001 | 0x0002 | 0x0008 | 0x0010   # 文件名/目录名/大小/最后写入


def _db_storage_candidates(base):
    """在给定 xwechat_files 根下，找同时含 db_storage\\session 与 db_storage\\message 的 wxid 目录"""
    out = []
    try:
        if not base or not Path(base).is_dir():
            return out
        for d in Path(base).iterdir():
            try:
                if (d / "db_storage" / "session").is_dir() and (d / "db_storage" / "message").is_dir():
                    out.append(d)
            except Exception:
                continue
    except Exception as e:
        logd(f"[唤醒] 枚举候选失败 {base}: {e!r}")
    return out


# 兜底扫盘时跳过的重量级/无关目录（按小写名比较）
_SCAN_SKIP = {
    "windows", "program files", "program files (x86)", "programdata",
    "appdata", "$recycle.bin", "system volume information", "recovery",
    "node_modules", ".git", ".svn", "$windows.~bt", "$windows.~ws",
    "perflogs", "msocache",
}


def _scan_xwechat_roots(max_depth=3, max_dirs=50000, budget_sec=5.0):
    """受限 BFS：微信允许把数据放到任意盘任意路径（实测存在 D:\\新建文件夹\\新建文件夹\\xwechat_files），
    标准路径探测不到时按目录名兜底。深度 / 目录数 / 耗时三重上限，命中即停，避免拖慢启动。
    实测本机 D 盘全深度 3 扫 19944 个目录仅 0.3s，故 50000 上限足以覆盖且仍在亚秒级。"""
    found = []
    t0 = time.time()
    seen = 0
    try:
        queue = []
        for ch in "CDEFGHIJKLMNOPQRSTUVWXYZ":
            r = f"{ch}:\\"
            if os.path.isdir(r):
                queue.append((r, 0))
        if not queue:
            return found
        idx = 0
        while idx < len(queue):
            cur, depth = queue[idx]
            idx += 1
            if depth > max_depth:
                continue
            try:
                with os.scandir(cur) as it:
                    for e in it:
                        seen += 1
                        if seen > max_dirs or time.time() - t0 > budget_sec:
                            logd(f"[唤醒] 扫描预算用尽（已扫 {seen} 个目录 / {time.time() - t0:.1f}s）")
                            return found
                        try:
                            if not e.is_dir(follow_symlinks=False):
                                continue
                        except Exception:
                            continue
                        low = e.name.lower()
                        if low == "xwechat_files":
                            found.append(Path(e.path))
                            return found          # 命中即停：一份微信数据只会有一个活动库
                        if low in _SCAN_SKIP:
                            continue
                        if depth + 1 <= max_depth:
                            queue.append((e.path, depth + 1))
            except Exception:
                continue
    except Exception as e:
        logd(f"[唤醒] 扫描 xwechat_files 异常: {e!r}")
    return found


def _find_db_storage():
    r"""定位微信 db_storage（多来源探测，任一命中即返回）:
      0. settings.json 的 wechat_db_root —— 手动指定，优先级最高
      1. %USERPROFILE%\Documents\xwechat_files —— 微信默认
      2. %USERPROFILE%\OneDrive\Documents\xwechat_files —— 文档被 OneDrive 接管
      3. 注册表 HKCU\Software\Tencent\WeChat\FileSavePath
      4. 各固定盘受限 BFS 兜底按名找 xwechat_files —— 微信 4.x 允许自定义存储路径，
         实测朋友机为 D:\新建文件夹\新建文件夹\xwechat_files，1~3 全部落空，
         导致监听线程从未启动、全程退化为 120 秒兜底扫描。
    命中后按 db_storage 的 mtime 降序取最新一个。
    注意：正式版（DEBUG_LOG=False）也必须能看到结果，故此函数用 log 而非 logd。
    """
    home = Path.home()
    roots = []

    # 0. 手动指定：可以是 xwechat_files 根，也可以直接是 db_storage
    try:
        manual = str(load_settings_raw().get("wechat_db_root") or "").strip()
    except Exception:
        manual = ""
    if manual:
        mp = Path(manual)
        try:
            if (mp / "session").is_dir() and (mp / "message").is_dir():
                log(f"[唤醒] 使用手动指定路径 {mp}")
                return mp
        except Exception:
            pass
        roots.append(mp)

    # 1 / 2. 标准形态与 OneDrive 接管形态
    roots.append(home / "Documents" / "xwechat_files")
    roots.append(home / "OneDrive" / "Documents" / "xwechat_files")

    # 3. 注册表 FileSavePath（微信 4.x 多数为空或为二进制，取不到就跳过）
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeChat") as _k:
            _p, _ = winreg.QueryValueEx(_k, "FileSavePath")
        _p = str(_p or "").strip()
        if _p and os.path.isdir(_p):
            _pp = Path(_p)
            roots.append(_pp if _pp.name.lower() == "xwechat_files" else _pp / "xwechat_files")
    except Exception:
        pass

    cands = []
    tried = []
    for base in roots:
        try:
            if base.is_dir():
                tried.append(str(base))
                cands.extend(_db_storage_candidates(base))
        except Exception:
            continue

    # 4. 前面全部落空才扫盘
    if not cands:
        for _xr in _scan_xwechat_roots():
            try:
                _c = _db_storage_candidates(_xr)
                if _c:
                    log(f"[唤醒] 兜底扫描命中 {_xr}")
                    cands.extend(_c)
            except Exception:
                continue

    if not cands:
        log(f"[唤醒] 未找到 xwechat_files（已试: {tried if tried else '无'}）；"
            f"可在 data\\settings.json 写 wechat_db_root 手动指定")
        return None

    try:
        cands.sort(key=lambda d: (d / "db_storage").stat().st_mtime, reverse=True)
    except Exception:
        pass
    best = cands[0] / "db_storage"
    log(f"[唤醒] 定位 db_storage: {best}")
    return best


def _is_candidate_event(names):
    """事件过滤（依据 WAL 探针实测指纹）:
    - message_*.db-wal  → 候选写入，唤醒
    - *.db 主库 / .material / 仅 session.db-wal 孤立事件 → checkpoint 或心跳尾巴，忽略
    注: 10 秒心跳的 3 文件形态与真消息同形，事件层分辨不掉，只能靠去抖降频。"""
    for n in names:
        low = n.lower()
        if low.endswith(".db-wal") and "message" in low:
            return True
    return False


def _parse_notify_names(buf, size):
    """解析 FILE_NOTIFY_INFORMATION 链"""
    names = []
    offset = 0
    try:
        while offset < size:
            nxt = ctypes.c_uint32.from_buffer(buf, offset).value
            nlen = ctypes.c_uint32.from_buffer(buf, offset + 8).value
            if nlen:
                raw = ctypes.string_at(ctypes.addressof(buf) + offset + 12, nlen)
                names.append(raw.decode("utf-16-le", "ignore"))
            if not nxt:
                break
            offset += nxt
    except Exception as e:
        logd(f"[唤醒] 事件解析异常: {e!r}")
    return names


_wake_lock = threading.Lock()
_wake_state = {"ts": 0.0, "count": 0, "sample": ""}


def _mark_wake(names):
    with _wake_lock:
        _wake_state["ts"] = time.time()
        _wake_state["count"] += 1
        if names:
            _wake_state["sample"] = names[0]


class _FileWatcher:
    """单目录阻塞监听线程：只负责攒事件，不做任何 UIA 操作。"""

    def __init__(self, path):
        self.path = str(path)
        self.h = None
        self.alive = True

    def start(self):
        threading.Thread(target=self._run, daemon=True,
                         name=f"watch:{Path(self.path).name}").start()

    def stop(self):
        self.alive = False
        try:
            if self.h:
                ctypes.windll.kernel32.CloseHandle(self.h)
        except Exception:
            pass

    def _run(self):
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.restype = ctypes.c_void_p
        k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
                                    ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        k32.ReadDirectoryChangesW.restype = ctypes.c_int
        k32.ReadDirectoryChangesW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
                                              ctypes.c_int, ctypes.c_uint32,
                                              ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p, ctypes.c_void_p]

        while self.alive:
            h = k32.CreateFileW(self.path, FILE_LIST_DIRECTORY, FILE_SHARE_ALL, None,
                                OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, None)
            if not h or h == 0xFFFFFFFFFFFFFFFF or h == -1:
                logd(f"[唤醒] 打开目录失败 {self.path}: err={ctypes.get_last_error()}")
                time.sleep(5)
                continue
            self.h = h
            logd(f"[唤醒] 开始监听 {self.path}")
            buf = ctypes.create_string_buffer(64 * 1024)
            returned = ctypes.c_uint32(0)
            while self.alive:
                ok = k32.ReadDirectoryChangesW(h, buf, len(buf), 1, NOTIFY_FILTER,
                                               ctypes.byref(returned), None, None)
                if not ok:
                    if self.alive:
                        logd(f"[唤醒] 读取事件失败 {Path(self.path).name}: "
                             f"err={ctypes.get_last_error()}，1s 后重连")
                        time.sleep(1)
                    break
                names = _parse_notify_names(buf, returned.value)
                if names and _is_candidate_event(names):
                    _mark_wake(names)
            try:
                k32.CloseHandle(h)
            except Exception:
                pass
            self.h = None


# ══════════════════════════════════════════════════════════════════
#                     后台进程
# ══════════════════════════════════════════════════════════════════
# ══════════════════════════════════════════════════════════════════
#        纯 GUI 版：控制面板 / 托盘图标 / 全局热键（v0.3.0）
# ══════════════════════════════════════════════════════════════════
#  设计要点
#  1) 面板是独立进程，复用 _LayeredToast 承载（分层窗口 + 每像素 alpha）。
#     玻璃底板静态层只在创建时渲染一次并缓存；交互只重建控件/文字层再 blit。
#  2) 托盘图标与全局热键归后台进程所有：独立线程 + 自带 Win32 消息循环，
#     事件用 queue 回投 Tk 主线程，杜绝跨线程操作 Tk 对象。
#  3) 面板与后台的配置同步走 settings.json（原子写），双方各自轮询感知变化。
# ══════════════════════════════════════════════════════════════════

def _attach_parent_console():
    """v0.3.0 修复⑥：打包改为 GUI 子系统（无控制台）后，诊断入口要往调用它的
    终端里打印，必须先 AttachConsole(ATTACH_PARENT_PROCESS) 再重开 CONOUT$ 流。
    非诊断场景不调用，因此不会产生任何控制台窗口。"""
    try:
        k32 = ctypes.windll.kernel32
        try:
            if k32.GetConsoleWindow():
                return True
        except Exception:
            pass
        if not k32.AttachConsole(0xFFFFFFFF):      # ATTACH_PARENT_PROCESS = -1
            return False
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
        sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
        return True
    except Exception as e:
        _note_err("_attach_parent_console", e)
        return False


def _guard_stdio():
    """windowed 打包（PyInstaller --windowed）下 sys.stdout/stderr 为 None，
    任何 print / 写 stdout 都会抛 AttributeError，这里统一换成黑洞流。"""
    class _Null(object):
        def write(self, *_a, **_k):
            return 0

        def flush(self):
            return None

        def isatty(self):
            return False

    if getattr(sys, "stdout", None) is None:
        try:
            sys.stdout = _Null()
        except Exception:
            pass
    if getattr(sys, "stderr", None) is None:
        try:
            sys.stderr = _Null()
        except Exception:
            pass


def _panel_assert(s):
    """面板布局自检：停留时间输入框 / 「秒」标签 / 快捷键行 / 标签悬停气泡。

    全部用逻辑坐标判定（乘缩放前），返回 [(tag, ok, detail), ...]。
    """
    L = _panel_layout(s)
    ss = _panel_ss(s)
    right = PANEL_W - P_M
    chk = []

    def ck(tag, ok, detail):
        chk.append((tag, bool(ok), detail))

    fx_, fy_, fw_, fh_ = L["field"]
    unit_left = L["unit_left"]
    w_num = _panel_ink_w(s, True, P_FONT["dur"], "88", ss)
    w_ph = _panel_ink_w(s, False, P_FONT["ph"], _panel_placeholder(), ss)
    w_row = _panel_ink_w(s, False, P_FONT["row"], ROW_TEXT2, ss)
    w_unit = _panel_ink_w(s, False, P_FONT["unit"], "秒", ss)
    w_ctrl_t = _panel_ink_w(s, False, P_FONT["hk"], "Ctrl", ss)
    w_alt_t = _panel_ink_w(s, False, P_FONT["hk"], "Alt", ss)
    w_key_t = _panel_ink_w(s, True, P_FONT["key"], "W", ss)
    w_btn = _panel_ink_w(s, True, P_FONT["btn"], "退出通知器", ss)

    # 1) 数字区 / 占位文案都装得下（左右各留 P_FIELD_PAD）
    ck("field.num", fw_ >= w_num + 2 * P_FIELD_PAD - 0.51,
       "w=%.1f 数字=%.1f 需≥%.1f" % (fw_, w_num, w_num + 2 * P_FIELD_PAD))
    ck("field.placeholder", fw_ >= w_ph + 2 * P_FIELD_PAD - 0.51,
       "w=%.1f 占位=%.1f 需≥%.1f" % (fw_, w_ph, w_ph + 2 * P_FIELD_PAD))
    # 2) 输入框按内容收窄，不再占满整行
    ck("field.narrow", fw_ < 104,
       "w=%.1f < 104" % fw_)

    # 3) 「秒」标签在输入框右侧、留 P_UNIT_GAP 间距、不越界
    ck("unit.gap", unit_left - (fx_ + fw_) >= P_UNIT_GAP - 0.51,
       "gap=%.1f 需≥%d" % (unit_left - (fx_ + fw_), P_UNIT_GAP))
    ck("unit.inside", unit_left + w_unit <= right + 0.51,
       "右缘=%.1f ≤ %d" % (unit_left + w_unit, right))
    ck("unit.no_overlap", unit_left >= fx_ + fw_ - 0.01,
       "unit_left=%.1f 框右=%.1f" % (unit_left, fx_ + fw_))

    # 4) 行2 左侧余量：行2 文案 + 8 不压输入框
    ck("row2.gap_field", P_M + w_row + 8 <= fx_,
       "行2右缘=%.1f 框左=%.1f" % (P_M + w_row, fx_))

    # 5) 行内所有元素都在内容区内
    for key_ in ("field", "close", "ghost", "primary", "cap", "key", "ctrl", "alt"):
        x_, y_, w_, h_ = L[key_]
        ck("inside." + key_, x_ >= P_M - 0.51 and x_ + w_ <= right + 0.51
           and y_ >= 0 and y_ + h_ <= PANEL_H + 0.51,
           "x=[%.1f,%.1f] y=[%.1f,%.1f]" % (x_, x_ + w_, y_, y_ + h_))

    # 6) 纵向不重叠：快捷键行 / 开关 与停留时间输入框
    for key_ in ("cap", "key", "ctrl", "alt", "sw_hotkey"):
        x_, y_, w_, h_ = L[key_]
        dy = min(y_ + h_, fy_ + fh_) - max(y_, fy_)
        ck("row.overlap." + key_, dy <= 0.01 or x_ + w_ <= fx_ - 0.01
           or x_ >= fx_ + fw_ + 0.01,
           "overlap_h=%.1f x=[%.1f,%.1f] 框=[%.1f,%.1f]" % (dy, x_, x_ + w_, fx_, fx_ + fw_))

    # 7) 物理像素（1x 下每个控件都至少占 1 个清晰像素）
    for key_ in ("field", "cap", "key", "ctrl", "alt", "sw_hotkey"):
        x_, y_, w_, h_ = L[key_]
        ck("px." + key_, w_ * s >= 1.0 and h_ * s >= 1.0,
           "%.1f x %.1f px" % (w_ * s, h_ * s))

    # 8) 行1 / 行2 墨迹左缘对齐到 P_M（±1px）
    bb1 = _text_ink(_font_ss(False, P_FONT["row"], s, ss), ROW_TEXT1)
    bb2 = _text_ink(_font_ss(False, P_FONT["row"], s, ss), ROW_TEXT2)
    _u = float(ss) * float(s)
    l1 = L["row_x1"] + bb1[0] / _u
    l2 = L["row_x2"] + bb2[0] / _u
    ck("row.ink_left1", abs(l1 - P_M) <= 1.0, "x=%.2f 目标 %d" % (l1, P_M))
    ck("row.ink_left2", abs(l2 - P_M) <= 1.0, "x=%.2f 目标 %d" % (l2, P_M))

    # 9) 快捷键行横向排布：外层胶囊装住两枚小胶囊，互不重叠；单字符胶囊与开关留 12px
    cxp, cyp, cwp, chp = L["cap"]
    crx, cry, crw, crh = L["ctrl"]
    arx, ary, arw, arh = L["alt"]
    ck("hk.ctrl_inside", crx >= cxp + P_HK_PAD_IN - 0.51
       and crx + crw <= cxp + cwp + 0.51
       and cry >= cyp and cry + crh <= cyp + chp + 0.51,
       "ctrl=[%.1f,%.1f] cap=[%.1f,%.1f]" % (crx, crx + crw, cxp, cxp + cwp))
    ck("hk.alt_inside", arx >= cxp + P_HK_PAD_IN - 0.51
       and arx + arw <= cxp + cwp - P_HK_PAD_IN + 0.51
       and ary >= cyp and ary + arh <= cyp + chp + 0.51,
       "alt=[%.1f,%.1f] cap=[%.1f,%.1f]" % (arx, arx + arw, cxp, cxp + cwp))
    ck("hk.gap_item", abs(arx - (crx + crw) - P_HK_GAP_IN) <= 0.51,
       "gap=%.2f 需 %d" % (arx - (crx + crw), P_HK_GAP_IN))
    ck("hk.text_fit", crw >= w_ctrl_t + 2 * P_HK_PAD_X - 0.51
       and arw >= w_alt_t + 2 * P_HK_PAD_X - 0.51,
       "ctrl_w=%.1f 需≥%.1f alt_w=%.1f 需≥%.1f"
       % (crw, w_ctrl_t + 2 * P_HK_PAD_X, arw, w_alt_t + 2 * P_HK_PAD_X))
    kxp, kyp, kwp, khp = L["key"]
    ck("hk.key_after_cap", abs(kxp - (cxp + cwp) - P_KEY_GAP) <= 0.51,
       "gap=%.2f 需 %d" % (kxp - (cxp + cwp), P_KEY_GAP))
    ck("hk.gap_sw", abs(L["sw_hotkey"][0] - (kxp + kwp) - P_CAP_GAP_SW) <= 0.51,
       "gap=%.2f 需 %d" % (L["sw_hotkey"][0] - (kxp + kwp), P_CAP_GAP_SW))
    ck("hk.key_text_fit", kwp >= w_key_t + 6, "kw=%.1f 字宽=%.1f" % (kwp, w_key_t))

    # 10) 行1 标签区不压快捷键行/开关（气泡触发区与控件区互不侵占）
    lhx, lhy, lhw, lhh = L["label_hover"]
    ck("label.no_overlap_cap", lhx + lhw + 6 <= cxp,
       "标签右缘=%.1f 胶囊左=%.1f" % (lhx + lhw, cxp))

    # 11) 行1 标签命中区包住六字墨迹（墨迹四边都在命中区内）
    ink_l = L["row_x1"] + bb1[0] / _u
    ink_r = L["row_x1"] + bb1[2] / _u
    ink_t = P_Y_ROW1 + bb1[1] / _u
    ink_b = P_Y_ROW1 + bb1[3] / _u
    ck("label.hit_cover", lhx <= ink_l + 0.01 and lhx + lhw >= ink_r - 0.01
       and lhy <= ink_t + 0.01 and lhy + lhh >= ink_b - 0.01,
       "hit=[%.1f,%.1f]x[%.1f,%.1f] ink=[%.1f,%.1f]x[%.1f,%.1f]"
       % (lhx, lhx + lhw, lhy, lhy + lhh, ink_l, ink_r, ink_t, ink_b))

    # 12) * 标记在行1 墨迹右缘右侧、上缘之上（小号上标）
    mkx, mky = L["mark"]
    ck("mark.pos", mkx >= ink_r + P_MARK_GAP - 0.51 and mky < ink_t + 6,
       "mark=(%.1f,%.1f) 行1右缘=%.1f 上缘=%.1f" % (mkx, mky, ink_r, ink_t))
    ck("mark.no_overlap_cap", mkx + _panel_ink_w(s, False, P_FONT["mark"], P_MARK_CHAR, ss) <= cxp,
       "mark右缘=%.1f 胶囊左=%.1f"
       % (mkx + _panel_ink_w(s, False, P_FONT["mark"], P_MARK_CHAR, ss), cxp))

    # 13) 气泡：在内容区内、底边距行1 墨迹上缘 ≥ P_BUBBLE_GAP
    bx, by, bwid, bhei = L["bubble"]
    ck("bubble.inside", bx >= P_M - 0.51 and bx + bwid <= right + 0.51
       and by >= 0 and by + bhei <= PANEL_H,
       "box=[%.1f,%.1f]x[%.1f,%.1f]" % (bx, bx + bwid, by, by + bhei))
    ck("bubble.gap", ink_t - (by + bhei) >= P_BUBBLE_GAP - 0.51,
       "gap=%.1f 需≥%d" % (ink_t - (by + bhei), P_BUBBLE_GAP))

    # 14) primary 按钮：图标+文字整体居中、底部留白
    ptotal = P_POWER_S + P_POWER_GAP + w_btn
    pleft = PANEL_W / 2.0 - ptotal / 2.0
    ck("primary.center", abs((pleft + ptotal / 2.0) - PANEL_W / 2.0) <= 0.51
       and pleft >= P_M + 8,
       "left=%.1f right=%.1f" % (pleft, pleft + ptotal))
    ck("primary.bottom", P_Y_PRIMARY + P_PRIMARY_H <= PANEL_H,
       "bottom=%d ≤ %d" % (P_Y_PRIMARY + P_PRIMARY_H, PANEL_H))

    return chk


def run_prerender(out_dir=None):
    """--prerender [输出目录]：三档缩放离屏渲染面板并做坐标断言（无窗口）。"""
    _guard_stdio()
    out = Path(out_dir) if out_dir else (DATA_DIR / "preview")
    out.mkdir(parents=True, exist_ok=True)
    base = {
        "hotkey": DEFAULT_SHORTCUT, "hotkey_on": True, "recording": False,
        "editing": False, "tray_on": True, "auto_on": False,
        "connected": True, "wechat_ver": "4.2.0.13",
        # v0.3.0 修复④：快捷键行的三段状态与两种悬停态
        "hotkey_ctrl": True, "hotkey_alt": True, "key_char": "W",
        "key_edit": False, "cap_hover": "", "label_hover": False,
    }
    made = []
    bad = []
    for pct in (100, 150, 200):
        s = pct / 100.0
        for tag, ok, detail in _panel_assert(s):
            log(("PASS  " if ok else "FAIL  ") + "%dpct %-24s %s" % (pct, tag, detail))
            if not ok:
                bad.append("%dpct %s %s" % (pct, tag, detail))
        W, H = _scale_px(PANEL_W, s), _scale_px(PANEL_H, s)
        P = int(GLASS_PAD * s)
        CW, CH = W + 2 * P, H + 2 * P
        bg, _p = _render_toast_bg(W, H, s, 640, 400)

        def _chk(tag, ok, detail):
            log(("PASS  " if ok else "FAIL  ") + "%dpct %-24s %s" % (pct, tag, detail))
            if not ok:
                bad.append("%dpct %s %s" % (pct, tag, detail))

        _chk("bg.size", bg.size == (CW, CH),
             "底图 %dx%d == 期望 %dx%d" % (bg.size[0], bg.size[1], CW, CH))
        imgs = {}
        for tag, dur in (("placeholder", ""), ("filled", "12")):
            st = dict(base)
            st["duration"] = dur
            layer = _panel_render_controls(s, st)
            _chk("layer.size." + tag, layer.size == (W, H),
                 "控件层 %dx%d == 内容区 %dx%d" % (layer.size[0], layer.size[1], W, H))
            img = _compose(bg, layer)
            _chk("img.size." + tag, img.size == (CW, CH),
                 "成图 %dx%d == (PANEL_W+2*GLASS_PAD)*s × (PANEL_H+2*GLASS_PAD)*s"
                 "（GLASS_PAD=%d）" % (img.size[0], img.size[1], GLASS_PAD))
            p = out / ("panel_%dpct_%s.png" % (pct, tag))
            img.save(str(p))
            imgs[tag] = img
            made.append(str(p))
            log("preview: %s (%d 字节)" % (str(p), p.stat().st_size))

        # 行位置校验：占位态与有值态的像素差异必须整块落在停留时间行带内
        try:
            from PIL import ImageChops
            diff = ImageChops.difference(imgs["placeholder"].convert("RGB"),
                                         imgs["filled"].convert("RGB"))
            bbox = diff.getbbox()
            top_lim = (P_Y_ROW2 - 12) * s + P
            bot_lim = (P_Y_ROW2 + 12) * s + P
            ok_row = bool(bbox) and bbox[1] >= top_lim and bbox[3] <= bot_lim
            _chk("row.duration", ok_row,
                 "差异带 y=[%s, %s] 应落在停留时间行 y=[%d, %d]（逻辑 y=%d + P=%d）"
                 % ("-" if not bbox else bbox[1], "-" if not bbox else bbox[3],
                    top_lim, bot_lim, P_Y_ROW2, P))
        except Exception as e:
            _note_err("run_prerender.row_check", e)
            bad.append("%dpct row.duration 异常 %s" % (pct, e))
    for m in made:
        log("preview: " + m)
    log("ASSERT RESULT: %s (%d 项失败)" % ("ALL PASS" if not bad else "FAIL", len(bad)))
    return made, bad


# ── 全局热键：修饰键位与虚拟键码 ──
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x0001, 0x0002, 0x0004, 0x0008, 0x4000
WM_HOTKEY = 0x0312

_MOD_ORDER = (("Ctrl", MOD_CONTROL), ("Alt", MOD_ALT), ("Shift", MOD_SHIFT), ("Win", MOD_WIN))
_MOD_ALIAS = {
    "ctrl": MOD_CONTROL, "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN, "super": MOD_WIN, "meta": MOD_WIN,
}

_VK_NAMED = {
    "BACKSPACE": 0x08, "TAB": 0x09, "ENTER": 0x0D, "RETURN": 0x0D, "ESC": 0x1B,
    "ESCAPE": 0x1B, "SPACE": 0x20, "PGUP": 0x21, "PAGEUP": 0x21, "PGDN": 0x22,
    "PAGEDOWN": 0x22, "END": 0x23, "HOME": 0x24, "LEFT": 0x25, "UP": 0x26,
    "RIGHT": 0x27, "DOWN": 0x28, "INSERT": 0x2D, "DELETE": 0x2E, "DEL": 0x2E,
}
_VK_NAME_OF = {
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x1B: "Esc", 0x20: "Space",
    0x21: "PgUp", 0x22: "PgDn", 0x23: "End", 0x24: "Home", 0x25: "Left",
    0x26: "Up", 0x27: "Right", 0x28: "Down", 0x2D: "Insert", 0x2E: "Delete",
}


def _vk_of_keyname(name):
    """把按键名（tk keysym / 单字符）转成 Win32 虚拟键码；无法识别返回 0。"""
    if not name:
        return 0
    up = str(name).strip().upper()
    if not up:
        return 0
    if len(up) == 1:
        ch = up[0]
        if ("A" <= ch <= "Z") or ("0" <= ch <= "9"):
            return ord(ch)
        try:
            v = ctypes.windll.user32.VkKeyScanW(ch)
            if v != -1:
                return v & 0xFF
        except Exception:
            pass
        return 0
    if up in _VK_NAMED:
        return _VK_NAMED[up]
    if up.startswith("F") and up[1:].isdigit():
        k = int(up[1:])
        if 1 <= k <= 24:
            return 0x70 + k - 1
    if up.startswith("KP_") and up[3:].isdigit():
        k = int(up[3:])
        if 0 <= k <= 9:
            return 0x60 + k
    return 0


def _key_name(vk):
    if 0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39:
        return chr(vk)
    if 0x70 <= vk <= 0x87:
        return "F%d" % (vk - 0x70 + 1)
    if 0x60 <= vk <= 0x69:
        return "KP_%d" % (vk - 0x60)
    return _VK_NAME_OF.get(vk, "")


def format_hotkey(mods, vk):
    """(修饰键位, 虚拟键码) → "Ctrl+Alt+W"；无法成立时返回空串。"""
    if not mods or not vk:
        return ""
    key = _key_name(vk)
    if not key:
        return ""
    parts = [n for n, bit in _MOD_ORDER if mods & bit]
    parts.append(key)
    return "+".join(parts)


def parse_hotkey(text):
    """把 "Ctrl+Alt+W" 解析成 (mods, vk)；"关闭"/空/无法解析 返回 None。

    同时兼容旧配置里的预设名（Alt+X / Alt+W），它们与热键字符串同构。
    """
    if not isinstance(text, str):
        return None
    t = text.strip()
    if not t or t == HOTKEY_OFF:
        return None
    mods, vk = 0, 0
    for seg in re.split(r"[+\-\s]+", t):
        if not seg:
            continue
        low = seg.lower()
        if low in _MOD_ALIAS:
            mods |= _MOD_ALIAS[low]
            continue
        k = _vk_of_keyname(seg)
        if k:
            vk = k
    if not mods or not vk:
        return None
    return (mods & ~MOD_NOREPEAT), vk


def _vk_of_char(ch):
    """单字符（A-Z / 0-9）→ 虚拟键码；无法识别返回 0。"""
    if not ch:
        return 0
    c = str(ch).strip().upper()
    if not c:
        return 0
    if len(c) == 1 and (("A" <= c <= "Z") or ("0" <= c <= "9")):
        return ord(c)
    return _vk_of_keyname(c)


def normalize_key_char(ch):
    """把用户输入的键名规范成单个大写字母/数字；非法返回空串。"""
    c = str(ch or "").strip()
    if not c:
        return ""
    c = c[0].upper()
    return c if _vk_of_char(c) else ""


def hotkey_split(text):
    """热键字符串 → (Ctrl 位, Alt 位, 键名)；无法解析返回 (False, False, "")。"""
    py = parse_hotkey(text)
    if py is None:
        return (False, False, "")
    mods, vk = py
    return (bool(mods & MOD_CONTROL), bool(mods & MOD_ALT), _key_name(vk))


def hotkey_join(ctrl_on, alt_on, key_char):
    """(Ctrl 位, Alt 位, 单字符) → 热键字符串；缺修饰键或缺键名返回 HOTKEY_OFF。"""
    mods = 0
    if ctrl_on:
        mods |= MOD_CONTROL
    if alt_on:
        mods |= MOD_ALT
    key = normalize_key_char(key_char)
    vk = _vk_of_char(key)
    if not mods or not vk:
        return HOTKEY_OFF
    return format_hotkey(mods, vk) or HOTKEY_OFF


def settings_hotkey_parts(raw):
    """settings → (Ctrl 位, Alt 位, 单字符)；新三段字段缺失时从 shortcut 派生。

    传入的必须是 **未补默认值** 的原始字典（load_settings_raw），否则旧文件会被
    默认值里的 Ctrl+Alt+W 顶掉。
    """
    raw = raw if isinstance(raw, dict) else {}
    ctrl = raw.get("hotkey_ctrl")
    alt = raw.get("hotkey_alt")
    key = normalize_key_char(raw.get("hotkey_key") or "")
    if isinstance(ctrl, bool) and isinstance(alt, bool) and key:
        return (ctrl, alt, key)
    return hotkey_split(raw.get("shortcut") or DEFAULT_SHORTCUT)


def set_hotkey_settings(shortcut, ctrl, alt, key):
    """落盘 shortcut（注册用）+ 三段字段；键名为空时只写 shortcut，不冲掉已有三段。"""
    key = normalize_key_char(key)
    kw = {"shortcut": shortcut}
    if key:
        kw.update(hotkey_ctrl=bool(ctrl), hotkey_alt=bool(alt), hotkey_key=key)
    return _patch_settings(**kw)


# ══════════════════════════════════════════════════════════════════
#      按键录制：低级键盘钩子 WH_KEYBOARD_LL（v0.3.0 修复②）
# ══════════════════════════════════════════════════════════════════
WH_KEYBOARD_LL   = 13
HC_ACTION        = 0
WM_KEYDOWN       = 0x0100
WM_SYSKEYDOWN    = 0x0104
LLKHF_INJECTED   = 0x10
CAPTURE_MAX_MS   = 10000        # 录制兜底：10s 内没取到组合键就自动释放键盘

# 修饰键虚拟键码 → MOD_* 位（左右键与通用键都要认）
_VK_MOD_BITS = {
    0x10: MOD_SHIFT, 0xA0: MOD_SHIFT, 0xA1: MOD_SHIFT,
    0x11: MOD_CONTROL, 0xA2: MOD_CONTROL, 0xA3: MOD_CONTROL,
    0x12: MOD_ALT, 0xA4: MOD_ALT, 0xA5: MOD_ALT,
    0x5B: MOD_WIN, 0x5C: MOD_WIN,
}


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", ctypes.c_ulong), ("scanCode", ctypes.c_ulong),
                ("flags", ctypes.c_ulong), ("time", ctypes.c_ulong),
                ("dwExtraInfo", ctypes.c_size_t)]


_HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int,
                               ctypes.c_size_t, ctypes.c_void_p)


class _KeyRecorder(object):
    """录制期间用低级键盘钩子抢在系统分发前拿到按键，并把它吞掉。

    为什么要换方案：微信把「显示/隐藏窗口」注册成 RegisterHotKey 级别的全局
    热键，按键在到达焦点窗口之前就已被系统投递给微信，tkinter 的 <KeyPress>
    根本收不到 —— 所以旧实现一进入录制态，按 Ctrl+Alt+W 只会把微信叫出来，
    面板记不到键。WH_KEYBOARD_LL 挂在系统输入链最前端，回调返回非 0 即吞键，
    微信收不到该按键，录制才能生效。

    安全边界：
      · 只有面板处于前台时才吞键（切到别的窗口立即放行，不会把人锁死）；
      · 合成按键（LLKHF_INJECTED）一律放行，不影响程序自己的模拟输入；
      · Esc 立刻取消；10s 无有效组合键自动释放；面板隐藏/退出时强制释放。
    """

    def __init__(self, root):
        self.root = root
        self._hook = None
        self._proc_ref = None          # 回调必须保活，否则被 GC 后钩子崩
        self._mods = 0
        self._on_done = None
        self._hwnds = set()
        self._timer = None
        self.active = False

    # ── 生命周期 ──
    def start(self, hwnds, on_done):
        """安装钩子；成功返回 True，失败返回 False（调用方回退到 Tk 按键绑定）。"""
        self.stop()
        self._on_done = on_done
        self._hwnds = set(int(h) for h in (hwnds or []) if h)
        self._mods = 0
        try:
            u = ctypes.WinDLL("user32", use_last_error=True)
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            self._proc_ref = _HOOKPROC(self._proc)
            u.SetWindowsHookExW.restype = ctypes.c_void_p
            u.SetWindowsHookExW.argtypes = (ctypes.c_int, _HOOKPROC,
                                            ctypes.c_void_p, ctypes.c_ulong)
            k32.GetModuleHandleW.restype = ctypes.c_void_p
            k32.GetModuleHandleW.argtypes = (ctypes.c_wchar_p,)
            hmod = k32.GetModuleHandleW(None)
            self._hook = u.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc_ref,
                                             ctypes.c_void_p(hmod), 0)
        except Exception as e:
            self._hook = None
            _note_err("_KeyRecorder.start", e)
        self.active = bool(self._hook)
        if self.active:
            try:
                self._timer = self.root.after(CAPTURE_MAX_MS, self._auto_stop)
            except Exception as e:
                self._timer = None
                _note_err("_KeyRecorder.start.timer", e)
            logd("[面板] 按键录制启动：WH_KEYBOARD_LL 已安装（吞键模式）")
        else:
            log("[面板] 低级键盘钩子安装失败，回退 Tk 按键绑定")
        return self.active

    def stop(self):
        if self._timer is not None:
            try:
                self.root.after_cancel(self._timer)
            except Exception:
                pass
            self._timer = None
        hook, self._hook = self._hook, None
        if hook:
            try:
                u = ctypes.WinDLL("user32", use_last_error=True)
                u.UnhookWindowsHookEx.restype = ctypes.c_int
                u.UnhookWindowsHookEx.argtypes = (ctypes.c_void_p,)
                u.UnhookWindowsHookEx(ctypes.c_void_p(hook))
            except Exception as e:
                _note_err("_KeyRecorder.stop", e)
            logd("[面板] 按键录制结束，键盘已释放")
        self._proc_ref = None
        self._mods = 0
        self.active = False

    # ── 钩子回调（运行在 Tk 主线程的消息泵里）──
    def _proc(self, nCode, wParam, lParam):
        u = ctypes.windll.user32
        try:
            u.CallNextHookEx.restype = ctypes.c_ssize_t
            u.CallNextHookEx.argtypes = (ctypes.c_void_p, ctypes.c_int,
                                         ctypes.c_size_t, ctypes.c_void_p)
            if nCode != HC_ACTION or not self.active:
                return u.CallNextHookEx(None, nCode, wParam, lParam)
            kb = ctypes.cast(lParam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
            vk = int(kb.vkCode)
            if int(kb.flags) & LLKHF_INJECTED:
                return u.CallNextHookEx(None, nCode, wParam, lParam)
            fg = int(u.GetForegroundWindow() or 0)
            if not self._is_own_foreground(fg):
                return u.CallNextHookEx(None, nCode, wParam, lParam)
            if wParam in (WM_KEYDOWN, WM_SYSKEYDOWN):
                if vk in _VK_MOD_BITS:
                    self._mods |= _VK_MOD_BITS[vk]
                    return 1
                if vk == 0x1B:                       # Esc = 取消录制
                    self._finish(0, 0)
                    return 1
                self._finish(self._mods | self._mods_live(), vk)
                return 1
            if vk in _VK_MOD_BITS:                   # 抬起：同步位并吞掉
                self._mods &= ~_VK_MOD_BITS[vk]
            return 1
        except Exception:
            try:
                return u.CallNextHookEx(None, nCode, wParam, lParam)
            except Exception:
                return 0

    def _is_own_foreground(self, fg):
        """前台窗口是否属于本进程（面板或其子窗口）。

        不能只比对 hwnd 集合：Tk 的 winfo_id() 返回的可能只是 wrapper 下的子窗口，
        而 GetForegroundWindow() 给的是顶层窗口，直接比会永远不相等导致录制失效。
        这里优先按「前台窗口所属进程 == 本进程」判定，再退回 hwnd 集合比对。
        """
        if not fg:
            return False
        try:
            if fg in self._hwnds:
                return True
        except Exception:
            pass
        try:
            u = ctypes.windll.user32
            u.GetWindowThreadProcessId.argtypes = (ctypes.c_void_p,
                                                   ctypes.POINTER(ctypes.c_ulong))
            pid = ctypes.c_ulong(0)
            u.GetWindowThreadProcessId(ctypes.c_void_p(fg), ctypes.byref(pid))
            if pid.value and int(pid.value) == os.getpid():
                return True
        except Exception as e:
            _note_err("_KeyRecorder._is_own_foreground", e)
        return False

    def _mods_live(self):
        """补采钩子安装前就已按住的修饰键（GetAsyncKeyState 高位=按下）。"""
        mods = 0
        try:
            u = ctypes.windll.user32
            for vk, bit in ((0x11, MOD_CONTROL), (0x12, MOD_ALT),
                            (0x10, MOD_SHIFT), (0x5B, MOD_WIN)):
                if u.GetAsyncKeyState(vk) & 0x8000:
                    mods |= bit
        except Exception as e:
            _note_err("_KeyRecorder._mods_live", e)
        return mods

    def _finish(self, mods, vk):
        """把结果丢回 Tk 事件队列再处理，避免在钩子回调里做重绘/写盘。"""
        try:
            self.root.after(0, self._deliver, mods, vk)
        except Exception:
            self._deliver(mods, vk)

    def _deliver(self, mods, vk):
        self.stop()
        cb = self._on_done
        if not cb:
            return
        try:
            cb(mods, vk)
        except Exception as e:
            _note_err("_KeyRecorder._deliver", e)

    def _auto_stop(self):
        self._timer = None
        if not self.active:
            return
        log("[面板] 录制超时自动取消（%dms 未取到组合键）" % CAPTURE_MAX_MS)
        self.stop()
        cb = self._on_done
        if cb:
            try:
                cb(0, 0)                 # 0,0 = 取消，保留原值
            except Exception as e:
                _note_err("_KeyRecorder._auto_stop", e)


# ── 微信版本 / 连接状态探测 ──
_WECHAT_VER_CACHE = {"hwnd": 0, "ver": ""}


def _process_image_path(pid):
    """QueryFullProcessImageNameW 取进程映像路径（比 WMI 快且不依赖 COM）。"""
    if not pid:
        return ""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_uint(1024)
            ok = k32.QueryFullProcessImageNameW(ctypes.c_void_p(h), 0,
                                                ctypes.byref(buf), ctypes.byref(size))
            return buf.value if ok else ""
        finally:
            k32.CloseHandle(ctypes.c_void_p(h))
    except Exception as e:
        _note_err("_process_image_path", e)
        return ""


class _VS_FIXEDFILEINFO(ctypes.Structure):
    _fields_ = [("dwSignature", ctypes.c_uint32), ("dwStrucVersion", ctypes.c_uint32),
                ("dwFileVersionMS", ctypes.c_uint32), ("dwFileVersionLS", ctypes.c_uint32),
                ("dwProductVersionMS", ctypes.c_uint32), ("dwProductVersionLS", ctypes.c_uint32),
                ("dwFileFlagsMask", ctypes.c_uint32), ("dwFileFlags", ctypes.c_uint32),
                ("dwFileOS", ctypes.c_uint32), ("dwFileType", ctypes.c_uint32),
                ("dwFileSubtype", ctypes.c_uint32), ("dwFileDateMS", ctypes.c_uint32),
                ("dwFileDateLS", ctypes.c_uint32)]


def _file_version(path):
    """读 exe 的版本资源 → "a.b.c.d"；失败返回空串（只读，零副作用）。"""
    if not path:
        return ""
    try:
        ver = ctypes.WinDLL("version", use_last_error=True)
        ver.GetFileVersionInfoSizeW.restype = ctypes.c_uint32
        ver.GetFileVersionInfoSizeW.argtypes = [ctypes.c_wchar_p,
                                                ctypes.POINTER(ctypes.c_uint32)]
        ver.GetFileVersionInfoW.restype = ctypes.c_int
        ver.GetFileVersionInfoW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32,
                                            ctypes.c_uint32, ctypes.c_void_p]
        ver.VerQueryValueW.restype = ctypes.c_int
        ver.VerQueryValueW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p,
                                       ctypes.POINTER(ctypes.c_void_p),
                                       ctypes.POINTER(ctypes.c_uint32)]
        dummy = ctypes.c_uint32(0)
        size = ver.GetFileVersionInfoSizeW(path, ctypes.byref(dummy))
        if not size:
            return ""
        buf = ctypes.create_string_buffer(int(size))
        if not ver.GetFileVersionInfoW(path, 0, int(size), buf):
            return ""
        ptr = ctypes.c_void_p()
        ln = ctypes.c_uint32(0)
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(ln)) or not ptr:
            return ""
        info = ctypes.cast(ptr, ctypes.POINTER(_VS_FIXEDFILEINFO)).contents
        ms, ls = info.dwFileVersionMS, info.dwFileVersionLS
        return "%d.%d.%d.%d" % (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
    except Exception as e:
        _note_err("_file_version", e)
        return ""


def _wechat_status():
    """返回 (版本文本, 是否已连接)；连接判定 = 能否定位到微信主窗口。"""
    hwnd = 0
    try:
        hwnd = _wechat_window_handle()
    except Exception as e:
        _note_err("_wechat_status.hwnd", e)
    if not hwnd:
        return "未检测到", False
    cached = _WECHAT_VER_CACHE.get("ver") or ""
    if cached:
        return cached, True
    ver = ""
    try:
        ver = _file_version(_process_image_path(_wechat_pid_of(hwnd)))
    except Exception as e:
        _note_err("_wechat_status.ver", e)
    if ver:
        _WECHAT_VER_CACHE.update(hwnd=hwnd, ver=ver)
        return ver, True
    return "未知版本", True


# ══════════════════════════════════════════════════════════════════
#                        控制面板：布局与渲染
# ══════════════════════════════════════════════════════════════════
# 配色沿用 P1 玻璃底板一套（奶白文字 + 琥珀强调）
P_CREAM = (242, 237, 228, 255)
P_C2 = (242, 237, 228, 170)
P_C3 = (242, 237, 228, 96)
P_C4 = (242, 237, 228, 110)            # 占位文字：次要色的低 alpha 版本
P_ACC = (232, 168, 92, 255)
P_ACC_DIM = (232, 168, 92, 90)
# v0.3.0 修复⑤：普通按钮（发送一条测试弹窗）改绿色语义色，纯色填充、不加渐变不加发光
P_GREEN = (63, 122, 92, 255)
P_GREEN_INK = (247, 243, 234, 255)
P_GREEN_LINE = (255, 255, 255, 34)
# v0.3.0 修复④：Ctrl / Alt 点亮态 —— 橙底 #E0582B + 米白字 + 内上高光；未点亮透明底 + 灰墨字
P_KEY_ON_INK = (247, 243, 234, 255)
P_KEY_ON_HL = (255, 255, 255, 78)
P_KEY_OFF_INK = (242, 237, 228, 150)
P_TRACK_HI = (255, 255, 255, 40)
P_LINE = (255, 255, 255, 44)
P_INK = (22, 24, 27, 255)
P_AUTHOR = "By 不理笨笨"

P_M = 26                               # 左右安全边（E0：24→26）
P_Y_TITLE, P_Y_STATUS = 36, 74
P_Y_ROW1, P_Y_ROW2 = 156, 204
P_Y_G2, P_Y_ROW3, P_Y_ROW4 = 258, 296, 342
P_Y_GHOST, P_Y_PRIMARY = 402, 470
P_GHOST_H, P_PRIMARY_H = 40, 48
# v0.3.0 修复④：快捷键行改为「外层胶囊圈住 Ctrl / Alt 两枚可点亮小胶囊
#                 + 单字符可编辑胶囊 + 原有开关」，自右向左排布。
P_CAP_H = 32             # 外层胶囊（Ctrl+Alt 容器）
P_CAP_R = 8                            # 外层胶囊圆角
P_HK_ITEM_H, P_HK_ITEM_R = 22, 11      # 内层小胶囊高度 / 圆角（= 高度一半，正胶囊）
P_HK_PAD_IN, P_HK_GAP_IN = 6, 4        # 外层内边距 / 两枚小胶囊之间
P_KEY_W, P_KEY_H = 34, 32              # 单字符可编辑胶囊
P_KEY_GAP, P_CAP_GAP_SW = 8, 12        # 外层胶囊→单字符胶囊 / 单字符胶囊→开关
P_HK_PAD_X = 7                         # 小胶囊内文字左右内边距（Ctrl/Alt 按墨迹排版）
P_HK_MIN_W = 32                        # 小胶囊最小宽度（短键名不至于被压扁）
P_FIELD_H = 34
P_UNIT_W = 18                          # 「秒」标签预留宽度
P_UNIT_GAP = 10                        # 输入框右边界 → 「秒」标签的间距（逻辑像素）
P_SW_W, P_SW_H = 52, 30
P_FIELD_PAD = 9                        # 输入框内文字左右内边距

# ── B 组：面板字号表（pt；渲染时按 s×PANEL_SS 换算为超采样像素）──
# v0.3.1：13 个语义键归并到 8 档互不相同的真实像素（_pt2px = ceil(pt*4/3)），
#   档差严格 1px、层级单调，不再出现「9.0 与 10.5 都落 14px」这类撞档：
#   title 19 > mark 18 > row/dur 17 > btn/key 16 > status 15 >
#   ph/hk 14 > group 13 > unit/ver/author 12
P_FONT = dict(title=13.75, ver=9.0, author=9.0, status=11.25, group=9.75,
              row=12.75, hk=10.5, dur=12.75, ph=10.5, unit=9.0, btn=12.0,
              key=12.0, mark=13.5)

# ── E3 / E4 / E6：图标与气泡常量 ──
P_POWER_S, P_POWER_STROKE = 14, 1.25   # 电源图标外框 / 描边
P_POWER_GAP = 8                        # 电源图标与「退出通知器」文字间距
# ── v0.3.0 修复②：问号图标整体删除，气泡改由「显示微信窗口」六字文本区悬停触发 ──
P_LABEL_HOVER_MS = 100                 # v0.3.1：悬停满 100ms 即显示气泡（原 500ms）
P_LABEL_LEAVE_MS = 100                 # v0.3.1：移开 100ms 后气泡消失（原 500ms，兼作 <Leave> 去抖窗口）
P_LABEL_HIT_PAD_X, P_LABEL_HIT_PAD_Y = 4, 6   # 文本命中区外扩（比墨迹略宽，便于命中）
# 悬停真值源：定时读 GetCursorPos，命中名变化才重绘（Tk 事件在分层窗口上不可靠）
P_HOVER_POLL_MS = 60
# 参与悬停高亮的命中名（渲染层按名字取 *_HOT 配色）
P_HOVERABLE = ("cap", "ctrl", "alt", "key", "close", "gh_btn", "upd_btn")
P_BUBBLE_TXT = "请输入微信设置里的显示/隐藏窗口快捷键"
P_BUBBLE_PT = 8.5                      # 8.5pt → 1x 11px（_pt2px 换算，与定稿气泡 11px 对齐）
P_BUBBLE_PADX, P_BUBBLE_PADY, P_BUBBLE_GAP = 10, 6, 20
P_BUBBLE_FILL, P_BUBBLE_LINE = (20, 24, 32, 232), (255, 255, 255, 60)
P_BUBBLE_COLOR, P_BUBBLE_R = (242, 237, 228, 205), 8
# 行标签右上角小号 * 标记（提示该行有悬停说明），墨色跟随行标签次要色
# v0.3.0 修复②：字号由 8.5pt 提升到 12.75pt（+50%，1x 等效 11px → 17px），
#               原 8.5pt 在 4x 超采样下 * 仅 3 个墨点，肉眼几乎不可见。
P_MARK_CHAR = "*"
P_MARK_GAP = 4                         # 行1 墨迹右缘 → *(左缘) 的水平间距
P_MARK_DY = -1                         # * 相对行1 墨迹上缘的纵向偏移（负值 = 偏上）
P_MARK_COLOR = (242, 237, 228, 150)    # * 标记墨色（次要色，不抢行标签视觉）
ICON_SS = 8                            # 图标超采样倍数（与既有图标一致）

# ── v0.3.1：右上角只有一枚独立关闭胶囊（最小化已删除，无竖线分隔）──
P_CTRL_H = 26                          # 关闭胶囊高度
P_CTRL_CELL_W = 28                     # 关闭胶囊宽度（单枚，不再是两枚合并的长胶囊）
P_CTRL_GLYPH = 5.0                     # 关闭 × 半对角线长
P_CTRL_GLYPH_W = 1.4                   # 字形线宽

# ── v0.3.1 方案 D：关闭胶囊两态 ──
# 常态用中性白（不与琥珀强调色抢焦点），悬停才升级为 #E0582B 饱和红。
P_CLOSE_FILL     = (255, 255, 255, 26)
P_CLOSE_LINE     = (255, 255, 255, 66)
P_CLOSE_INK      = (242, 237, 228, 235)
P_CLOSE_FILL_HOT = _hexa("E0582B", 46)    # #E0582B 18%
P_CLOSE_LINE_HOT = _hexa("E0582B", 199)   # #E0582B 78%
P_CLOSE_INK_HOT  = _hexa("E0582B", 255)

# ── v0.3.1：底部两枚网页胶囊（GitHub / 检测更新），右对齐，宽度按墨迹 + 等距 padding ──
P_FOOT_H, P_FOOT_R = 24, 10
P_FOOT_GAP, P_FOOT_BOTTOM = 8, 20
P_FOOT_PADX, P_FOOT_PT = 12, 8.25
P_FOOT_MIN_W = 56
P_FOOT_FILL     = (255, 255, 255, 26)
P_FOOT_LINE     = (255, 255, 255, 66)
P_FOOT_INK      = (242, 237, 228, 200)
P_FOOT_FILL_HOT = (255, 255, 255, 46)
P_FOOT_LINE_HOT = (255, 255, 255, 110)
P_FOOT_INK_HOT  = (242, 237, 228, 255)
P_FOOT_GH_TXT, P_FOOT_UPD_TXT = "GitHub", "检测更新"
P_FOOT_GH_NAME, P_FOOT_UPD_NAME = "gh_btn", "upd_btn"

# ── v0.3.1：悬停由系统光标轮询驱动（分层窗口的 Tk 鼠标事件不可靠），仅保留插入符闪烁 ──
# 根因：面板由 parent + inner 两个 hwnd 组成且都用 UpdateLayeredWindow 贴图，
#       鼠标在两者交界处切换时 <Motion> 的客户区坐标体系不一致，命中来回翻转；
#       且 UpdateLayeredWindow 重绘会引发 <Leave>，旧去抖随后把悬停态清掉 →
#       表现为「只闪一下」「气泡出现后消失」，晃动鼠标才能靠连续事件续命。
# 现方案：GetCursorPos 每 P_HOVER_POLL_MS 读一次真值，命中名变化才重绘。
P_CARET_BLINK_MS = 530                 # 插入符闪烁半周期（Windows 默认约 530ms）
_PANEL_STATIC_CACHE = {}               # C2：面板静态层缓存 (round(s,4), theme, 文案指纹) → 层


def _panel_ss(s):
    """面板超采样倍数（B 方案）。

    1x 缩放取 PANEL_SS（4x）；高 DPI（s>1）时按 PANEL_SS/s 递减，保证超采样画布
    边长不超过 1x 的 4 倍——s=2 时用 2x，既够 LANCZOS 收边，也不至于吃爆内存。
    """
    s = float(s or 1.0)
    if s <= 1.0001:
        return int(PANEL_SS)
    return max(2, int(round(float(PANEL_SS) / s)))


def _panel_ink_w(s, bold, pt, text, ss=None):
    """文字墨迹宽度（逻辑像素）。

    字体按 _pt2px(pt, s)*ss 取（= 物理像素 × ss），所以要折回内容区逻辑坐标
    必须除以 ss*s；只除 ss 会把 s>1 的宽算大 s 倍，与逻辑布局坐标混用即错位。
    """
    if ss is None:
        ss = _panel_ss(s)
    s = float(s) or 1.0
    bb = _text_ink(_font_ss(bold, pt, s, ss), text)
    return (bb[2] - bb[0]) / float(ss) / s


def _panel_field_width():
    """输入框宽度（逻辑像素）。

    B 方案：用超采样字体量「88」与占位文案的真实墨迹宽再折回 1x，加左右内边距
    与 2px 余量取整，保证框内文字在任何缩放下都装得下。
    """
    try:
        ss = _panel_ss(1.0)
        probe = _PIL_DRAW_PROBE()
        w_num = probe.textlength("88", font=_font_ss(True, P_FONT["dur"], 1.0, ss)) / ss
        w_ph = probe.textlength(_panel_placeholder(),
                                font=_font_ss(False, P_FONT["ph"], 1.0, ss)) / ss
        return int(round(max(w_num, w_ph) + 2 * P_FIELD_PAD + 2))
    except Exception as e:
        _note_err("_panel_field_width", e)
        return 40


def _panel_placeholder():
    """空值占位文案：不带 s，仅示意默认值。"""
    return "默认 %d" % DUR_DEFAULT


def _panel_field_text_left(fx_):
    """输入框内文字左起点（左对齐，视觉上贴住框内左侧内边距）。"""
    return fx_ + P_FIELD_PAD


def _panel_ink_width(font_, text):
    """文字墨迹宽度（不含左右空白 bearing）。"""
    bb = _text_ink(font_, text)
    return bb[2] - bb[0]


def _PIL_DRAW_PROBE():
    from PIL import Image, ImageDraw
    probe = Image.new("RGBA", (8, 8), (0, 0, 0, 0))
    return ImageDraw.Draw(probe)


import math as _math


def _icap(d, x, y, r):
    d.ellipse([x - r, y - r, x + r, y + r], fill=255)


def _irl(d, p0, p1, w):
    d.line([p0, p1], fill=255, width=max(1, int(round(w))))
    _icap(d, p0[0], p0[1], w / 2.0)
    _icap(d, p1[0], p1[1], w / 2.0)


def _iarc(d, cx, cy, r, a0, a1, w):
    rb = r + w / 2.0
    d.arc([cx - rb, cy - rb, cx + rb, cy + rb], a0, a1, fill=255,
          width=max(1, int(round(w))))
    for a in (a0, a1):
        _icap(d, cx + r * _math.cos(_math.radians(a)),
              cy + r * _math.sin(_math.radians(a)), w / 2.0)


def _mask_power(S, stroke):
    """电源图标（T1）：外框 S px，描边 stroke px。"""
    from PIL import Image, ImageDraw
    K = max(8, int(round(S * ICON_SS)))
    m = Image.new("L", (K, K), 0)
    d = ImageDraw.Draw(m)
    k = K / 48.0
    w = max(1, int(round(stroke * ICON_SS)))
    cx = cy = 24 * k
    r = 18.8 * k
    _iarc(d, cx, cy, r, 300.7, 599.3, w)
    _irl(d, (24 * k, 4 * k), (24 * k, 24 * k), w)
    return m.resize((int(round(S)), int(round(S))), Image.LANCZOS)


_PANEL_ICON_CACHE = {}


def _icon_rgba(kind, S, stroke, color):
    """按 kind 生成图标 RGBA（带缓存）；颜色 alpha 乘进掩膜。"""
    from PIL import Image
    S = max(6, int(round(S)))
    key = (kind, S, round(stroke, 3), tuple(color))
    hit = _PANEL_ICON_CACHE.get(key)
    if hit is not None:
        return hit
    if kind != "power":
        raise ValueError("未知图标: %r" % (kind,))
    m = _mask_power(S, stroke)
    a = color[3]
    if a < 255:
        m = m.point(lambda v: int(v * a / 255.0 + 0.5))
    im = Image.new("RGBA", (S, S), (color[0], color[1], color[2], 255))
    im.putalpha(m)
    _PANEL_ICON_CACHE[key] = im
    return im


ROW_TEXT1 = "显示微信窗口"                 # E2：原「唤醒微信」
ROW_TEXT2 = "弹窗停留时间"                 # E2：原「停留时间」
_LAYOUT_CACHE = {}


def _text_ink(font_, text):
    """文字墨迹 bbox（以 lm 锚点为原点，返回相对基准点的整数像素矩形）。

    画布按文字实测长度动态放宽：超采样字体下长文案（如气泡 19 字）在固定
    900px 画布上会被右边缘裁掉，量出来的宽度偏小。
    """
    from PIL import Image as _I, ImageDraw as _ID
    text = str(text or "")
    try:
        need = int(math.ceil(font_.getlength(text))) + 32
    except Exception:
        need = len(text) * int(getattr(font_, "size", 16)) * 2 + 32
    W = max(400, min(6000, need + 260))
    try:
        fpx = int(getattr(font_, "size", 16))
    except Exception:
        fpx = 16
    H = max(160, fpx * 3 + 40)
    ax, ay = 130, H // 2
    tmp = _I.new("L", (W, H), 0)
    _ID.Draw(tmp).text((ax, ay), text, font=font_, fill=255, anchor="lm")
    bb = tmp.getbbox()
    if not bb:
        return (0, 0, 0, 0)
    return (bb[0] - ax, bb[1] - ay, bb[2] - ax, bb[3] - ay)


def _panel_bubble_geom(s=1.0):
    """气泡尺寸（逻辑像素）：超采样下量文字墨迹 + 内边距。

    字体像素 = _pt2px(pt, s)*ss，故折回内容区逻辑坐标要除以 ss*s。
    """
    ss = _panel_ss(s)
    s = float(s) or 1.0
    bb = _text_ink(_font_ss(False, P_BUBBLE_PT, s, ss), P_BUBBLE_TXT)
    bw = int(round((bb[2] - bb[0]) / float(ss) / s + 2 * P_BUBBLE_PADX))
    bh = int(round((bb[3] - bb[1]) / float(ss) / s + 2 * P_BUBBLE_PADY))
    return bw, bh


def _panel_layout(s=1.0):
    """面板控件逻辑坐标（内容区坐标系，左上原点）。按 s 缓存。

    v0.3.0 修复④：快捷键行自右向左排布
        开关(sw_hotkey) ← 12 ← 单字符胶囊 ← 8 ← 外层胶囊[Ctrl][Alt]
    外层胶囊只圈住 Ctrl / Alt 两枚可点亮的小胶囊，尺寸按墨迹宽算，不再写死。
    """
    key_s = round(float(s), 4)
    hit = _LAYOUT_CACHE.get(key_s)
    if hit is not None:
        return hit
    ss = _panel_ss(s)
    right = PANEL_W - P_M
    fw = _panel_field_width()
    sw1 = (right - P_SW_W, P_Y_ROW1 - P_SW_H / 2.0, P_SW_W, P_SW_H)
    sw3 = (right - P_SW_W, P_Y_ROW3 - P_SW_H / 2.0, P_SW_W, P_SW_H)
    sw4 = (right - P_SW_W, P_Y_ROW4 - P_SW_H / 2.0, P_SW_W, P_SW_H)
    unit_left = right - P_UNIT_W
    fld_x = unit_left - P_UNIT_GAP - fw
    fld = (fld_x, P_Y_ROW2 - P_FIELD_H / 2.0, fw, P_FIELD_H)

    # E2：两行标题按墨迹左缘严格对齐到 P_M（中文左右 bearing 不一致）
    f_row = _font_ss(False, P_FONT["row"], s, ss)
    bb1 = _text_ink(f_row, ROW_TEXT1)
    bb2 = _text_ink(f_row, ROW_TEXT2)
    # 超采样画布上 1 逻辑像素 = ss*s 画布像素，故 bb 必须除以 ss*s 才是逻辑坐标
    _u = float(ss) * float(s)
    x1 = P_M - bb1[0] / _u
    x2 = P_M - bb2[0] / _u
    row1_right = x1 + bb1[2] / _u
    row1_top = P_Y_ROW1 + bb1[1] / _u
    row1_bot = P_Y_ROW1 + bb1[3] / _u

    # 行1 标签命中区：只包住「显示微信窗口」六字墨迹 + 少量外扩（气泡触发区）
    label_hover = (x1 + bb1[0] / _u - P_LABEL_HIT_PAD_X,
                   row1_top - P_LABEL_HIT_PAD_Y,
                   (bb1[2] - bb1[0]) / _u + 2 * P_LABEL_HIT_PAD_X,
                   (bb1[3] - bb1[1]) / _u + 2 * P_LABEL_HIT_PAD_Y)
    # 提示：label_hover 是行1 文本区，快捷键行控件整体右对齐，二者不重叠（见自检 13 项）

    # 行1 右上角小号 * 标记（锚点 lt，故只存位置）
    mark_pos = (row1_right + P_MARK_GAP, row1_top + P_MARK_DY)

    # 气泡：行1 墨迹上缘之上 P_BUBBLE_GAP，水平从 P_M 起
    bw, bh = _panel_bubble_geom(s)
    bubble = (P_M, int(round(row1_top - P_BUBBLE_GAP - bh)), bw, bh)

    # 快捷键行：外层胶囊（Ctrl/Alt）→ 单字符胶囊 → 开关，自右向左
    w_ctrl = max(P_HK_MIN_W, int(math.ceil(
        _panel_ink_w(s, False, P_FONT["hk"], "Ctrl", ss) + 2 * P_HK_PAD_X - 1e-6)))
    w_alt = max(P_HK_MIN_W, int(math.ceil(
        _panel_ink_w(s, False, P_FONT["hk"], "Alt", ss) + 2 * P_HK_PAD_X - 1e-6)))
    cap_w = P_HK_PAD_IN * 2 + w_ctrl + P_HK_GAP_IN + w_alt
    key_x = sw1[0] - P_CAP_GAP_SW - P_KEY_W
    cap_x = key_x - P_KEY_GAP - cap_w
    cap = (cap_x, P_Y_ROW1 - P_CAP_H / 2.0, float(cap_w), float(P_CAP_H))
    item_y = P_Y_ROW1 - P_HK_ITEM_H / 2.0
    ctrl_box = (float(cap_x + P_HK_PAD_IN), item_y, float(w_ctrl), float(P_HK_ITEM_H))
    alt_box = (float(ctrl_box[0] + w_ctrl + P_HK_GAP_IN), item_y,
               float(w_alt), float(P_HK_ITEM_H))
    key_box = (float(key_x), P_Y_ROW1 - P_KEY_H / 2.0, float(P_KEY_W), float(P_KEY_H))

    # v0.3.1：删除最小化，右上角只留一枚独立的关闭胶囊（不再合并长胶囊、无竖线分隔）。
    #   胶囊右边界与右侧控件列对齐（right = PANEL_W - P_M），垂直居中于标题行。
    ctrl_w = P_CTRL_CELL_W
    ctrl_x = right - ctrl_w
    ctrl_y = P_Y_TITLE - P_CTRL_H / 2.0
    ctrlbar = (ctrl_x, ctrl_y, float(ctrl_w), float(P_CTRL_H))
    close_box = (ctrl_x, ctrl_y, float(ctrl_w), float(P_CTRL_H))

    # v0.3.1：底部两枚网页胶囊，右对齐到 right（= PANEL_W - P_M），间隔 P_FOOT_GAP，
    #   宽度 = 墨迹宽 + 左右等距 P_FOOT_PADX；底边距 P_FOOT_BOTTOM
    foot_y = PANEL_H - P_FOOT_BOTTOM - P_FOOT_H
    w_gh = max(P_FOOT_MIN_W, int(math.ceil(
        _panel_ink_w(s, False, P_FOOT_PT, P_FOOT_GH_TXT, ss) + 2 * P_FOOT_PADX - 1e-6)))
    w_upd = max(P_FOOT_MIN_W, int(math.ceil(
        _panel_ink_w(s, False, P_FOOT_PT, P_FOOT_UPD_TXT, ss) + 2 * P_FOOT_PADX - 1e-6)))
    upd_x = right - w_upd
    gh_x = upd_x - P_FOOT_GAP - w_gh
    gh_btn = (float(gh_x), float(foot_y), float(w_gh), float(P_FOOT_H))
    upd_btn = (float(upd_x), float(foot_y), float(w_upd), float(P_FOOT_H))

    out = {
        "sw_hotkey": sw1,
        "sw_tray": sw3,
        "sw_auto": sw4,
        "cap": cap,
        "ctrl": ctrl_box,
        "alt": alt_box,
        "key": key_box,
        "field": fld,
        "ctrlbar": ctrlbar,
        "close": close_box,
        "gh_btn": gh_btn,
        "upd_btn": upd_btn,
        "ghost": (P_M, P_Y_GHOST, PANEL_W - 2 * P_M, P_GHOST_H),
        "primary": (P_M, P_Y_PRIMARY, PANEL_W - 2 * P_M, P_PRIMARY_H),
        "titlebar": (0, 0, PANEL_W, P_Y_TITLE + 24),
        "unit_left": unit_left,
        "label_hover": label_hover,
        "mark": mark_pos,
        "bubble": bubble,
        "row_x1": x1,
        "row_x2": x2,
        "row1_right": row1_right,
        "row1_top": row1_top,
        "row1_bot": row1_bot,
    }
    _LAYOUT_CACHE[key_s] = out
    return out


def _panel_static_text_key():
    """静态层依赖的固定文案指纹（C2：文案一变缓存自动失效）。

    仅收静态层真正绘制的常量文案；hk_text / dur_text / 状态行 / 版本号 /
    录制·悬停·开关态均在动态层，进键会导致每次状态变化都重建，故不纳入。
    """
    return (ROW_TEXT1, ROW_TEXT2, P_MARK_CHAR, "系统", "托盘图标", "开机自启",
            "发送一条测试弹窗", "退出通知器", "秒",
            "WeChatNotifier", ver_text(), P_AUTHOR)


def _panel_static_layer(s, theme="dark"):
    """C2：面板静态层（不随录制/悬停/开关/输入变化的形状与文字），按 s 缓存。

    B 方案（字体）：形状与文字画在**同一张** PANEL_SS 倍超采样画布上（坐标一律
    x*s*K），最后一次性 LANCZOS 下采样到物理像素。小字不再被 FreeType 按整像素
    栅格化吸附，笔画粗细均匀；文字不加任何投影（投影会把笔画糊灰）。

    ⚠ 以下内容一律不得进入静态层，只能由 _panel_render_controls 画在动态层：
      · 三个开关的底与旋钮（hotkey_on / tray_on / auto_on）
      · 外层胶囊与 Ctrl / Alt 两枚小胶囊（点亮态 / 悬停态）
      · 单字符胶囊内的键名（改键 / 编辑态）
      · 停留时间 dur_text / 占位 / 插入符（editing）
      · 状态行文字与连接圆点（connected / wechat_ver）
      · 行1 标签悬停气泡（label_hover）
    因此缓存键 = (round(s,4), theme, _panel_static_text_key())；静态层自身引用的
    常量文案（行文案 / 标记 / 按钮 / 版本 / 署名）纳入指纹，改文案即自动失效。
    """
    key = (round(float(s), 4), theme or "dark", _panel_static_text_key())
    hit = _PANEL_STATIC_CACHE.get(key)
    if hit is not None:
        return hit
    from PIL import Image, ImageDraw
    ss = _panel_ss(s)
    K = ss
    W, H = _scale_px(PANEL_W, s), _scale_px(PANEL_H, s)
    lay = Image.new("RGBA", (W * K, H * K), (0, 0, 0, 0))
    d = ImageDraw.Draw(lay)

    def px(v):
        return int(round(v * K * s))

    def rr(x, y, w, h, r, fill=None, outline=None, width=1.0):
        d.rounded_rectangle([px(x), px(y), px(x + w) - 1, px(y + h) - 1],
                            radius=max(1, px(r)), fill=fill, outline=outline,
                            width=max(1, px(width)))

    def F(bold_, pt):
        return _load_font(bold_, _pt2px(pt, s) * K)

    def T(x, y, text, ft, color, anchor="lm"):
        d.text((x * s * K, y * s * K), text, font=ft, fill=color, anchor=anchor)

    L = _panel_layout(s)
    right = PANEL_W - P_M

    # ── 静态形状：ghost（绿色语义）/ primary 底、关闭 ×、拖拽提示 ──
    gx_, gy_, gw_, gh_ = L["ghost"]
    rr(gx_, gy_, gw_, gh_, 10, fill=P_GREEN, outline=P_GREEN_LINE)
    qx_, qy_, qw_, qh_ = L["primary"]
    rr(qx_, qy_, qw_, qh_, 12, fill=P_ACC)

    # ── v0.3.1 方案 D：关闭胶囊改为「常态 / 悬停」两态，底板与 × 一律在动态层落笔；
    #   静态层不再画它，避免悬停半透明底叠在静态实色底上导致颜色算不准、也更省缓存重建。

    # ── 静态文字（同一张超采样画布，随形状一起下采样）──
    ft_title = F(True, P_FONT["title"])
    ft_ver = F(False, P_FONT["ver"])
    ft_author = F(False, P_FONT["author"])
    ft_group = F(False, P_FONT["group"])
    ft_row = F(False, P_FONT["row"])
    ft_unit = F(False, P_FONT["unit"])
    ft_ghost = F(False, P_FONT["btn"])
    ft_btn = F(True, P_FONT["btn"])
    ft_mark = F(False, P_FONT["mark"])
    tw_title = _panel_ink_width(ft_title, "WeChatNotifier") / float(K * s)

    # E3：电源图标 + 文字作为整体在 primary 按钮内水平居中（按墨迹宽计算）
    btn_txt = "退出通知器"
    btn_cy = P_Y_PRIMARY + P_PRIMARY_H / 2.0
    btn_total = P_POWER_S + P_POWER_GAP + _panel_ink_width(ft_btn, btn_txt) / float(K * s)
    btn_left = PANEL_W / 2.0 - btn_total / 2.0
    power_pos = (btn_left, btn_cy - P_POWER_S / 2.0)
    btn_txt_x = btn_left + P_POWER_S + P_POWER_GAP

    mx_, my_ = L["mark"]
    items = [
        (P_M, P_Y_TITLE, "WeChatNotifier", ft_title, P_CREAM, "lm"),
        (P_M + tw_title + 10, P_Y_TITLE + 1, ver_text(), ft_ver, P_C3, "lm"),
        (right, P_Y_STATUS, P_AUTHOR, ft_author, P_C3, "rm"),
        (L["row_x1"], P_Y_ROW1, ROW_TEXT1, ft_row, P_CREAM, "lm"),
        (L["row_x2"], P_Y_ROW2, ROW_TEXT2, ft_row, P_CREAM, "lm"),
        (P_M, P_Y_G2, "系统", ft_group, P_C3, "lm"),
        (P_M, P_Y_ROW3, "托盘图标", ft_row, P_CREAM, "lm"),
        (P_M, P_Y_ROW4, "开机自启", ft_row, P_CREAM, "lm"),
        (PANEL_W / 2.0, P_Y_GHOST + P_GHOST_H / 2.0, "发送一条测试弹窗",
         ft_ghost, P_GREEN_INK, "mm"),
        (btn_txt_x, btn_cy, btn_txt, ft_btn, P_INK, "lm"),
        (L["unit_left"] + P_UNIT_W / 2.0, P_Y_ROW2, "秒", ft_unit, P_C3, "mm"),
        (mx_, my_, P_MARK_CHAR, ft_mark, P_MARK_COLOR, "lt"),
    ]
    for x, y, t, ft, c, a in items:
        T(x, y, t, ft, c, a)

    out = lay.resize((W, H), Image.LANCZOS)

    # ── 静态图标：E3 电源（颜色/位置恒定，1x 合成即可）──
    ico = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ico.alpha_composite(
        _icon_rgba("power", P_POWER_S * s, P_POWER_STROKE * s, P_INK),
        (int(round(power_pos[0] * s)), int(round(power_pos[1] * s))))
    out.alpha_composite(ico)

    _PANEL_STATIC_CACHE[key] = out
    logd("[面板] 静态层重建 s=%s ss=%s theme=%s" % (s, ss, key[1]))
    return out


def _panel_render_controls(s, st):
    """渲染面板控件层（RGBA，尺寸 = 内容区物理像素）。

    st 键：hotkey / hotkey_on / hotkey_ctrl / hotkey_alt / key_char / key_edit /
            recording / duration / editing / tray_on / auto_on / connected /
            wechat_ver / cap_hover / label_hover
    B 方案：形状与文字画在同一张 PANEL_SS 倍画布上，最后 LANCZOS 下采样。
    静态玻璃底板不在此处生成，由调用方缓存后叠加。
    """
    from PIL import Image, ImageDraw
    ss = _panel_ss(s)
    K = ss
    W, H = _scale_px(PANEL_W, s), _scale_px(PANEL_H, s)
    lay = Image.new("RGBA", (W * K, H * K), (0, 0, 0, 0))
    d = ImageDraw.Draw(lay)

    def px(v):
        return int(round(v * K * s))

    def rr(x, y, w, h, r, fill=None, outline=None, width=1.0):
        d.rounded_rectangle([px(x), px(y), px(x + w) - 1, px(y + h) - 1],
                            radius=max(1, px(r)), fill=fill, outline=outline,
                            width=max(1, px(width)))

    def F(bold_, pt):
        return _load_font(bold_, _pt2px(pt, s) * K)

    def T(x, y, text, ft, color, anchor="lm"):
        d.text((x * s * K, y * s * K), text, font=ft, fill=color, anchor=anchor)

    L = _panel_layout(s)
    rec = bool(st.get("recording"))
    editing = bool(st.get("editing"))
    key_edit = bool(st.get("key_edit"))
    hotkey_on = bool(st.get("hotkey_on", True))
    hov = st.get("cap_hover") or ""

    # ── 形状层：三枚开关 ──
    for key_, on in (("sw_hotkey", hotkey_on), ("sw_tray", bool(st.get("tray_on"))),
                     ("sw_auto", bool(st.get("auto_on")))):
        x, y, tw, th = L[key_]
        rr(x, y, tw, th, th / 2.0, fill=P_ACC if on else (255, 255, 255, 34))
        knob = th - 8
        kx = x + tw - knob - 4 if on else x + 4
        rr(kx, y + 4, knob, knob, knob / 2.0, fill=(250, 247, 241, 255))

    # ── 快捷键行：外层胶囊 + Ctrl / Alt 两枚可点亮小胶囊 ──
    cx_, cy_, cw_, ch_ = L["cap"]
    cap_hot = rec or hov in ("cap", "ctrl", "alt", "key")
    rr(cx_, cy_, cw_, ch_, P_CAP_R,
       fill=(46, 36, 24, 170) if rec else (28, 33, 43, 150),
       outline=P_ACC if rec else ((255, 255, 255, 70) if cap_hot else P_LINE),
       width=1.0)
    ft_hk = F(False, P_FONT["hk"])
    mods_state = (("ctrl", L["ctrl"], bool(st.get("hotkey_ctrl")), "Ctrl"),
                  ("alt", L["alt"], bool(st.get("hotkey_alt")), "Alt"))
    for nm, box, on, label in mods_state:
        x_, y_, w_, h_ = box
        if on:
            # v0.3.0 修复④：点亮态填充直接复用「退出通知器」按钮的 P_ACC，
            #   并去掉原先的内上高光带（那是 P_KEY_ON_HL 自造色，会造成上下两色）。
            rr(x_, y_, w_, h_, P_HK_ITEM_R, fill=P_ACC)
        elif hov == nm and not rec:
            rr(x_, y_, w_, h_, P_HK_ITEM_R, fill=(255, 255, 255, 26))
        T(x_ + w_ / 2.0, y_ + h_ / 2.0 + 0.4, label, ft_hk,
          P_KEY_ON_INK if on else P_KEY_OFF_INK, "mm")

    # ── 单字符可编辑胶囊 ──
    kx_, ky_, kw_, kh_ = L["key"]
    rr(kx_, ky_, kw_, kh_, 8, fill=P_TRACK_HI,
       outline=P_ACC if key_edit else P_LINE, width=1.2 if key_edit else 1.0)
    ft_key = F(True, P_FONT["key"])
    kch = str(st.get("key_char") or "").strip().upper()
    key_ink = P_CREAM if hotkey_on else P_C4
    if kch:
        T(kx_ + kw_ / 2.0, ky_ + kh_ / 2.0 + 0.4, kch, ft_key, key_ink, "mm")
    elif not key_edit:
        # 非编辑态空值才显示占位「—」；编辑态只留插入符
        T(kx_ + kw_ / 2.0, ky_ + kh_ / 2.0 + 0.4, "—", ft_key, P_C4, "mm")
    if key_edit and st.get("caret_on", True):
        # 修复⑤：点击后字符已清空，插入符落在框正中并闪烁
        cxk = (kx_ + kw_ / 2.0
               + _panel_ink_w(s, True, P_FONT["key"], kch, ss) / 2.0
               + (2.0 if kch else 0.0))
        d.line([px(cxk), px(ky_ + 9), px(cxk), px(ky_ + kh_ - 9)],
               fill=P_ACC, width=max(1, px(1.4)))

    # ── 停留时间输入框 ──
    fx_, fy_, fw_, fh_ = L["field"]
    rr(fx_, fy_, fw_, fh_, 8, fill=P_TRACK_HI,
       outline=P_ACC if editing else P_LINE, width=1.2 if editing else 1.0)

    # ── 连接状态圆点 ──
    dot_r = 3.5
    d.ellipse([px(28 - dot_r), px(P_Y_STATUS - dot_r),
               px(28 + dot_r), px(P_Y_STATUS + dot_r)],
              fill=P_ACC if st.get("connected") else P_ACC_DIM)

    # ── 动态文字 ──
    ft_status = F(False, P_FONT["status"])
    ft_dur = F(True, P_FONT["dur"])
    ft_ph = F(False, P_FONT["ph"])
    ver_txt = st.get("wechat_ver") or "未检测到"
    status = ("微信 %s · 已连接" % ver_txt) if st.get("connected") \
        else ("微信 %s · 未连接" % ver_txt)
    T(40, P_Y_STATUS, status, ft_status, P_C2, "lm")

    dur = st.get("duration")
    txt_left = _panel_field_text_left(fx_)
    if dur:
        T(txt_left, P_Y_ROW2, str(dur), ft_dur, P_CREAM, "lm")
    else:
        T(txt_left, P_Y_ROW2, _panel_placeholder(), ft_ph, P_C4, "lm")
    if editing and st.get("caret_on", True):
        # 修复⑥：插入符按 P_CARET_BLINK_MS 闪烁（caret_on 由面板定时翻转）
        w_cur = _panel_ink_w(s, True, P_FONT["dur"], str(dur or ""), ss)
        cxp = txt_left + 2.0 + w_cur
        d.line([px(cxp), px(P_Y_ROW2 - 7), px(cxp), px(P_Y_ROW2 + 7)],
               fill=P_ACC, width=max(1, px(1.4)))

    # ── v0.3.1 方案 D：关闭胶囊（常态中性白 / 悬停 #E0582B 强化）──
    kx0, ky0, kw0, kh0 = L["close"]
    close_hot = (hov == "close")
    rr(kx0, ky0, kw0, kh0, P_CTRL_H / 2.0,
       fill=P_CLOSE_FILL_HOT if close_hot else P_CLOSE_FILL,
       outline=P_CLOSE_LINE_HOT if close_hot else P_CLOSE_LINE, width=1.0)
    ccx, ccy = kx0 + kw0 / 2.0, ky0 + kh0 / 2.0
    r_ = P_CTRL_GLYPH
    ink_close = P_CLOSE_INK_HOT if close_hot else P_CLOSE_INK
    d.line([px(ccx - r_), px(ccy - r_), px(ccx + r_), px(ccy + r_)],
           fill=ink_close, width=max(1, px(P_CTRL_GLYPH_W)))
    d.line([px(ccx + r_), px(ccy - r_), px(ccx - r_), px(ccy + r_)],
           fill=ink_close, width=max(1, px(P_CTRL_GLYPH_W)))

    # ── v0.3.1：底部两枚网页胶囊（GitHub / 检测更新）──
    ft_foot = F(False, P_FOOT_PT)
    for _nm, _txt in ((P_FOOT_GH_NAME, P_FOOT_GH_TXT),
                      (P_FOOT_UPD_NAME, st.get("upd_txt") or P_FOOT_UPD_TXT)):
        _bx, _by, _bw, _bh = L[_nm]
        _hot = (hov == _nm)
        rr(_bx, _by, _bw, _bh, P_FOOT_R,
           fill=P_FOOT_FILL_HOT if _hot else P_FOOT_FILL,
           outline=P_FOOT_LINE_HOT if _hot else P_FOOT_LINE, width=1.0)
        T(_bx + _bw / 2.0, _by + _bh / 2.0 + 0.4, _txt, ft_foot,
          P_FOOT_INK_HOT if _hot else P_FOOT_INK, "mm")

    # ── 气泡层（悬停行1 六字标签满 500ms 后显示，录制中不显示）──
    if st.get("label_hover") and not rec:
        bx_, by_, bw_, bh_ = L["bubble"]
        d.rounded_rectangle(
            [px(bx_), px(by_), px(bx_ + bw_) - 1, px(by_ + bh_) - 1],
            radius=max(1, px(P_BUBBLE_R)), fill=P_BUBBLE_FILL,
            outline=P_BUBBLE_LINE, width=max(1, px(1.0)))
        T(bx_ + P_BUBBLE_PADX, by_ + bh_ / 2.0, P_BUBBLE_TXT,
          F(False, P_BUBBLE_PT), P_BUBBLE_COLOR, "lm")

    # C2：静态层（命中缓存则零重建）+ 动态层叠加
    out = _panel_static_layer(s, st.get("theme") or "dark").copy()
    out.alpha_composite(lay.resize((W, H), Image.LANCZOS))
    return out


# ══════════════════════════════════════════════════════════════════
#              v0.3.1：版本检测与更新提示
# ══════════════════════════════════════════════════════════════════

def _ver_tuple(v):
    """版本串 → 三段整数元组（不足补 0、多余忽略），用于版本比较。"""
    nums = [int(n) for n in re.findall(r"\d+", str(v or ""))]
    return tuple((nums + [0, 0, 0])[:3])


def _disp_ver(v):
    """UI 显示用版本号：数字段裁到三段并统一加 v 前缀，不改任何版本判定逻辑。"""
    t = str(v or "").strip()
    if not t:
        return ""
    if t[:1] in ("v", "V"):
        t = t[1:]
    parts = [x for x in t.replace("-", ".").replace("_", ".").split(".") if x != ""]
    return ("v" + ".".join(parts[:3])) if parts else str(v)


def local_version():
    """本地版本：打包后优先读 exe 版本资源，源码运行退回 VERSION 常量。"""
    if getattr(sys, "frozen", False):
        try:
            v = _file_version(sys.executable)
            if v and _ver_tuple(v) != (0, 0, 0):
                return v
        except Exception as e:
            _note_err("local_version", e)
    return VERSION


# ── 版本号单一真源 ──────────────────────────────────────────────
# 全程序只有这一处决定「显示什么版本号」：一律由 exe 版本资源（打包态）
# 或 VERSION 常量（源码态）推导，三处 UI / 托盘 / 控制台 / UA 全部调它，
# 避免再出现「界面写 0.3.4、实际判定 0.3.3」的两套版本号。
_VER_TEXT_CACHE = []


def ver_text():
    """界面/日志/UA 统一使用的版本号文本（带 v 前缀、三段）。"""
    if not _VER_TEXT_CACHE:
        try:
            t = _disp_ver(local_version())
        except Exception as e:
            _note_err("ver_text", e)
            t = ""
        _VER_TEXT_CACHE.append(t or _disp_ver(VERSION) or "v0.0.0")
    return _VER_TEXT_CACHE[0]


def ver_plain():
    """纯数字版本号（User-Agent 用，不带 v 前缀）。"""
    return ver_text().lstrip("vV")


def _fetch_remote_version(timeout=6.0):
    """读仓库根 version.json → (完整 info dict, 失败原因)；多源依次回退，全败返回 ({}, 原因)。"""
    import base64
    import urllib.request
    last = "未知错误"
    for url in UPDATE_VER_URLS:
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "WeChatNotifier/" + ver_plain(),
                "Accept": "application/json",
            })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
            if "api.github.com" in url:
                b64 = (json.loads(raw) or {}).get("content") or ""
                raw = base64.b64decode(b64).decode("utf-8", "replace")
            info = json.loads(raw) or {}
            if not isinstance(info, dict):
                info = {}
            ver = str(info.get("version") or "").strip()
            if _ver_tuple(ver) != (0, 0, 0):
                info["version"] = ver
                return info, ""
            last = "version.json 缺少 version 字段"
        except Exception as e:
            last = "%s 连接失败" % url.split("/")[2]
            _note_err("_fetch_remote_version", e)
    return {}, last


def _installer_urls(info):
    """从 version.json 抽安装包直链：installers 数组（不限个数、按序尝试）优先，
    installer 单值兜底；去重保序。非 http(s) 或空值一律丢弃。"""
    cands = []
    if isinstance(info, dict):
        arr = info.get("installers")
        if isinstance(arr, str):
            arr = [arr]
        if isinstance(arr, (list, tuple)):
            cands.extend(arr)
        cands.append(info.get("installer"))
    out = []
    for u in cands:
        u = str(u or "").strip()
        if not u.lower().startswith(("http://", "https://")) or u in out:
            continue
        out.append(u)
    return out


def _installer_filename(urls, ver=""):
    """从首个形似直链的 URL 里取安装包文件名；取不到就用版本号拼一个。"""
    for u in urls or ():
        name = str(u).split("?")[0].rstrip("/").split("/")[-1]
        if name.lower().endswith(".exe") and len(name) < 120:
            return name
    return "WeChatNotifier_Setup_v%s.exe" % (str(ver or "new").lstrip("vV"))


def _update_temp_dir():
    """安装包落地目录：系统临时区（卸载/重启自动清理，不碰 data、不留残留）。"""
    base = (os.environ.get("TEMP") or os.environ.get("TMP")
            or os.path.join(os.path.expanduser("~"), "AppData", "Local", "Temp"))
    d = os.path.join(base, "WeChatNotifier_Update")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception as e:
        _note_err("_update_temp_dir", e)
    return d


def _cleanup_installed_setups():
    """启动时清掉「已经装上」的更新包，装完不留在 %TEMP% 里。

    为什么只能在启动时删：
      1) 安装器 exe 运行时自己删不掉自己（文件被占用）；
      2) 旧版本进程也删不掉——它 Popen 拉起安装器后立即退出，那时安装器正在读这个文件。
    唯一安全窗口是**新版本启动之后**：安装器已结束、文件句柄已释放。

    安全守卫：文件名内嵌版本号，只有「包版本 ≤ 当前运行版本」才删；
    比当前版本新的包（用户已下载、还没装）一律保留，避免把待装的包误删。
    只处理本程序自己的更新目录，只动 .exe / .part，删除失败静默等下次启动再试。
    """
    base = (os.environ.get("TEMP") or os.environ.get("TMP")
            or os.path.join(os.path.expanduser("~"), "AppData", "Local", "Temp"))
    d = os.path.join(base, "WeChatNotifier_Update")
    try:
        if not os.path.isdir(d):
            return 0
        cur = _ver_tuple(ver_text())
        done, freed = 0, 0
        for name in os.listdir(d):
            low = name.lower()
            if not (low.endswith(".exe") or low.endswith(".part")):
                continue
            if not low.endswith(".part"):
                m = re.search(r"[_vV](\d+(?:\.\d+){0,3})", name)
                if not m or _ver_tuple(m.group(1)) > cur:
                    continue            # 版本未知，或比当前新（待装）：不碰
            p = os.path.join(d, name)
            try:
                sz = os.path.getsize(p)
                os.remove(p)
                done += 1
                freed += sz
            except Exception as e:
                _note_err("_cleanup_installed_setups.remove", e)
        if done:
            log("[更新] 已清理 %d 个旧安装包，释放 %.1f MB（%s）"
                % (done, freed / 1048576.0, d))
        return done
    except Exception as e:
        _note_err("_cleanup_installed_setups", e)
        return 0


def _cleanup_installed_setups_later(delay=20.0):
    """延迟补删一次：安装器收尾慢时文件仍被占用，等它彻底退出再删。"""
    def _worker():
        time.sleep(delay)
        try:
            _cleanup_installed_setups()
        except Exception as e:
            _note_err("_cleanup_installed_setups_later", e)
    try:
        threading.Thread(target=_worker, daemon=True).start()
    except Exception as e:
        _note_err("_cleanup_installed_setups_later", e)


def _download_installer(urls, filename, sha256_hex="", size=0, on_tick=None, timeout=20.0):
    """多源依次下载安装包，边写边算 sha256，首个校验通过的成功即停。

    on_tick(got, total, idx, cnt) 用于绘制进度；返回 (路径, 来源URL, 失败原因)。
    """
    import hashlib
    import urllib.request
    sha256_hex = str(sha256_hex or "").strip().lower()
    try:
        size = int(size or 0)
    except Exception:
        size = 0
    target = os.path.join(_update_temp_dir(), filename)
    last = "没有可用的下载地址"
    for idx, url in enumerate(urls or (), 1):
        part = target + ".part"
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "WeChatNotifier/" + ver_plain(),
            })
            h = hashlib.sha256()
            got = 0
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                total = int(resp.headers.get("Content-Length") or size or 0)
                with open(part, "wb") as fp:
                    while True:
                        buf = resp.read(262144)
                        if not buf:
                            break
                        fp.write(buf)
                        h.update(buf)
                        got += len(buf)
                        if on_tick is not None:
                            try:
                                on_tick(got, total, idx, len(urls))
                            except Exception as e:
                                _note_err("_download_installer.on_tick", e)
            if got < 65536:
                raise IOError("文件过小（%d 字节）" % got)
            if size and got != size:
                raise IOError("大小不符（%d/%d）" % (got, size))
            if sha256_hex and h.hexdigest().lower() != sha256_hex:
                raise IOError("sha256 校验失败")
            if os.path.exists(target):
                os.remove(target)
            os.replace(part, target)
            return target, url, ""
        except Exception as e:
            _note_err("_download_installer", e)
            host = url.split("/")[2] if "://" in url else url
            last = "%s 失败（%s）" % (host, e)
            try:
                if os.path.exists(part):
                    os.remove(part)
            except Exception:
                pass
    return "", "", last


def _app_dir_log_path():
    """自动更新时安装日志的落盘路径：软件目录内 update.log（放不下则返回 None 不写日志）。
    放软件目录是为了跟程序本体同生共死，卸载时一并被清掉，不在用户磁盘上留孤儿文件。"""
    try:
        if getattr(sys, "frozen", False):
            base = os.path.dirname(os.path.abspath(sys.executable))
        else:
            base = None
        if not base:
            # 源码运行时没有安装目录，退回用户数据目录（同样由卸载段清理）
            base = str(DATA_DIR)
        if not os.path.isdir(base):
            os.makedirs(base, exist_ok=True)
        probe = os.path.join(base, ".wcn_write_probe")
        with open(probe, "wb") as fh:
            fh.write(b"1")
        try:
            os.remove(probe)
        except Exception:
            pass
        return os.path.join(base, "update.log")
    except Exception as e:
        _note_err("_app_dir_log_path", e)
        return None


def _spawn_updater_installer(setup_path):
    """直接拉起安装包：不阻塞、不预先等旧进程退出，停旧进程交给安装器的 PrepareToInstall。

    不能自己 Popen 后等（会和安装包的 PrepareToInstall 互锁），
    也不能复制自身 exe 充当 updater（onedir 依赖 _internal，副本无法独立运行），
    所以只做一件事：把安装器拉起来就返回，剩下由安装器接管。
    """
    try:
        exe = os.path.abspath(setup_path)
        if not exe.lower().endswith(".exe") or not os.path.isfile(exe):
            return False
        # 安装日志落到软件目录内（卸载时一并清除），不再散落到运行安装包的位置。
        # Inno 的 /LOG 不认引号包裹的含空格路径，所以用「相对文件名 + 工作目录」
        # 把日志锚定到软件目录，路径带空格也不会断参。
        args = [exe, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/AUTOSTART=1"]
        log_path = _app_dir_log_path()
        work_dir = None
        if log_path:
            args.append("/LOG=%s" % os.path.basename(log_path))
            work_dir = os.path.dirname(log_path)
        subprocess.Popen(
            args,
            cwd=work_dir,
            creationflags=0x00000008 | 0x00000200,   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        log("[更新] 已直接拉起安装器（全静默）：%s" % exe)
        return True
    except Exception as e:
        _note_err("_spawn_updater_installer", e)
        return False


def _open_url(url):
    """用默认浏览器打开链接（os.startfile 优先，失败退回 cmd start）。"""
    try:
        os.startfile(url)
        return True
    except Exception as e:
        _note_err("_open_url.startfile", e)
    try:
        subprocess.Popen(["cmd", "/c", "start", "", url], creationflags=0x08000000)
        return True
    except Exception as e:
        _note_err("_open_url.cmd", e)
        return False


def _fit_text(draw, txt, bold, pt, base, max_w):
    """把单行文字压进 max_w：先按 0.5pt 阶梯缩字号，仍超宽再截断加省略号。

    更新弹窗统一排版用：正文可用宽度固定为卡宽减左右边距，长文案不许撑出卡面
    或压到按钮上，也不能靠临时改字号把版面撑大。
    """
    if not txt:
        return txt, _load_font(bold, pt(base))
    size = float(base)
    while size >= base - 2.0:
        f = _load_font(bold, pt(size))
        try:
            if draw.textlength(txt, font=f) <= max_w:
                return txt, f
        except Exception:
            return txt, f
        size -= 0.5
    f = _load_font(bold, pt(base - 2.0))
    out = txt
    try:
        while out and draw.textlength(out + "…", font=f) > max_w:
            out = out[:-1]
        if out != txt:
            out = out + "…"
    except Exception:
        pass
    return out, f


class _UpdateDialog(object):
    """检测更新结果小弹窗：自绘玻璃底 + 0~2 枚按钮；点按钮执行、点空白或 Esc 关闭。"""

    def __init__(self, root, title, line1, line2, buttons=(), life_ms=25000,
                 note=None, sign=""):
        self.root = root
        self._rects = []          # [(x0, y0, x1, y1, action)] 物理坐标；action 为 URL 串或可调用对象
        self._toast = None
        try:
            from PIL import Image, ImageDraw
            s = _panel_scale(root) or 1.0
            ss = 2
            k = s * ss
            W = int(round(428 * k))
            # 带摘要/署名的布局要高 20 个逻辑像素，按钮才不会被底部裁掉
            H = int(round((206 if note is not None else 186) * k))
            Wp, Hp = int(W / ss), int(H / ss)

            def pt(p):
                return max(8, int(round(p * k * 96.0 / 72.0)))

            f_title = _load_font(True, pt(12.5))
            f_body = _load_font(False, pt(11.0))
            f_small = _load_font(False, pt(10.0))
            f_btn = _load_font(False, pt(11.0))

            layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
            d = ImageDraw.Draw(layer)
            m = int(round(26 * k))
            mx = W - 2 * m
            s_title, f_title = _fit_text(d, title, True, pt, 12.5, mx)
            s_line1, f_body = _fit_text(d, line1, False, pt, 11.0, mx)
            s_line2, f_small = _fit_text(d, line2, False, pt, 10.0, mx)
            d.text((m, int(round(42 * k))), s_title, font=f_title,
                   fill=(242, 237, 228, 255), anchor="lm")
            d.text((m, int(round(79 * k))), s_line1, font=f_body,
                   fill=(242, 237, 228, 228), anchor="lm")
            if line2:
                d.text((m, int(round(105 * k))), s_line2, font=f_small,
                       fill=(242, 237, 228, 155), anchor="lm")
            if note is not None:
                # 摘要行：标签「更新摘要：」+ 固定梗文案，同一行排；右侧留署名
                y_note = int(round(105 * k))
                lab = "更新摘要："
                d.text((m, y_note), lab, font=f_small,
                       fill=(242, 237, 228, 125), anchor="lm")
                lw = int(d.textlength(lab, font=f_small))
                s_note, f_note = _fit_text(d, note, False, pt, 10.0,
                                           mx - lw - int(round(4 * k)))
                d.text((m + lw + int(round(4 * k)), y_note), s_note, font=f_note,
                       fill=(242, 237, 228, 155), anchor="lm")
                if sign:
                    d.text((W - m, int(round(132 * k))), sign, font=f_small,
                           fill=(242, 237, 228, 115), anchor="rm")

            bh = int(round(36 * k))
            by = H - int(round(20 * k)) - bh
            xr = W - m
            for txt, act, primary in reversed(list(buttons)):
                bw = max(int(round(64 * k)),
                         int(d.textlength(txt, font=f_btn) + 2 * int(round(18 * k))))
                x0 = xr - bw
                if primary:
                    # 主操作按钮：强调色实心填充
                    d.rounded_rectangle([x0, by, x0 + bw - 1, by + bh - 1],
                                        radius=int(round(10 * k)), fill=P_ACC)
                    tcol = (24, 20, 16, 255)
                else:
                    # 次操作按钮：正常白色实心底，不用浅灰半透明
                    d.rounded_rectangle([x0, by, x0 + bw - 1, by + bh - 1],
                                        radius=int(round(10 * k)),
                                        fill=(255, 255, 255, 243),
                                        outline=(255, 255, 255, 255), width=max(1, ss))
                    tcol = (30, 26, 22, 255)
                d.text((x0 + bw / 2.0, by + bh / 2.0), txt, font=f_btn,
                       fill=tcol, anchor="mm")
                self._rects.append((x0 / float(ss) + GLASS_PAD * s,
                                    by / float(ss) + GLASS_PAD * s,
                                    (x0 + bw) / float(ss) + GLASS_PAD * s,
                                    (by + bh) / float(ss) + GLASS_PAD * s, act))
                xr = x0 - int(round(10 * k))

            layer = layer.resize((Wp, Hp), Image.LANCZOS)
            sw = ctypes.windll.user32.GetSystemMetrics(0)
            sh = ctypes.windll.user32.GetSystemMetrics(1)
            gx = max(0, (sw - Wp) // 2)
            gy = max(0, int((sh - Hp) * 0.34))
            bg, Pc = _render_toast_bg_solid(Wp, Hp, s)
            img = _compose(bg, layer)
            self._toast = _LayeredToast(root, img, gx - Pc, gy - Pc,
                                        const_alpha=255,
                                        fade=_scale_px(GLASS_FADE, s),
                                        topmost=True)
            win = self._toast.win
            win.bind("<ButtonPress-1>", self._on_press)
            win.bind("<Escape>", lambda e: self.close())
            win.after(int(life_ms), self.close)
            log("[更新] 弹窗：%s" % title)
        except Exception as e:
            _note_err("_UpdateDialog", e)
            self.close()

    def _on_press(self, e):
        for x0, y0, x1, y1, act in self._rects:
            if x0 <= e.x <= x1 and y0 <= e.y <= y1:
                self.close()
                try:
                    if callable(act):
                        act()
                    elif act:
                        _open_url(act)
                except Exception as ex:
                    _note_err("_UpdateDialog.action", ex)
                return
        self.close()

    def close(self):
        try:
            if self._toast is not None:
                self._toast.destroy()
                self._toast = None
        except Exception as e:
            _note_err("_UpdateDialog.close", e)


class _UpdateProgressDialog(object):
    """下载进度小窗：分层玻璃底 + 进度条；窗口尺寸固定，逐帧热更新画面。"""

    def __init__(self, root, title, line1="", line2="", frac=0.0, show_bar=True):
        self.root = root
        # show_bar=False：不画进度条底槽，用于「无法预估进度、只用三点轮换」的场景
        self._show_bar = bool(show_bar)
        self._toast = None
        self._bg = None
        self._pil = None
        self._fonts = None
        self._geo = None
        self._xy = (0, 0)
        self._lock = threading.Lock()
        self._txt = {"title": str(title), "line1": str(line1),
                     "line2": str(line2), "frac": float(frac or 0.0)}
        try:
            from PIL import Image, ImageDraw
            self._pil = (Image, ImageDraw)
            s = _panel_scale(root) or 1.0
            ss = 2
            k = s * ss
            W = int(round(428 * k))
            H = int(round(184 * k))
            Wp, Hp = int(W / ss), int(H / ss)
            self._geo = (W, H, Wp, Hp, s, k, ss)

            def pt(p):
                return max(8, int(round(p * k * 96.0 / 72.0)))

            self._fonts = (_load_font(True, pt(12.5)),
                           _load_font(False, pt(11.0)),
                           _load_font(False, pt(10.0)))
            self._pt = pt
            sw = ctypes.windll.user32.GetSystemMetrics(0)
            sh = ctypes.windll.user32.GetSystemMetrics(1)
            gx = max(0, (sw - Wp) // 2)
            gy = max(0, int((sh - Hp) * 0.34))
            self._xy = (gx, gy)
            bg, Pc = _render_toast_bg_solid(Wp, Hp, s)
            self._bg = bg
            self._toast = _LayeredToast(root, self._paint(), gx - Pc, gy - Pc,
                                        const_alpha=255,
                                        fade=_scale_px(GLASS_FADE, s),
                                        topmost=True)
        except Exception as e:
            _note_err("_UpdateProgressDialog", e)
            self.close()

    def _paint(self):
        Image, ImageDraw = self._pil
        W, H, Wp, Hp, s, k, ss = self._geo
        f_title, f_body, f_small = self._fonts
        t = self._txt
        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        m = int(round(26 * k))
        mx = W - 2 * m
        pt = self._pt
        s_title, f_title = _fit_text(d, t["title"], True, pt, 12.5, mx)
        s_line1, f_body = _fit_text(d, t["line1"], False, pt, 11.0, mx)
        s_line2, f_small = _fit_text(d, t["line2"], False, pt, 10.0, mx)
        d.text((m, int(round(42 * k))), s_title, font=f_title,
               fill=(242, 237, 228, 255), anchor="lm")
        d.text((m, int(round(79 * k))), s_line1, font=f_body,
               fill=(242, 237, 228, 228), anchor="lm")
        by = int(round(99 * k))
        bh = int(round(11 * k))
        if self._show_bar:
            bx0, bx1 = m, W - m
            rad = int(bh / 2.0)
            d.rounded_rectangle([bx0, by, bx1, by + bh], radius=rad,
                                fill=(255, 255, 255, 30))
            try:
                frac = float(t.get("frac") or 0.0)
            except Exception:
                frac = 0.0
            frac = max(0.0, min(1.0, frac))
            if frac > 0:
                wpx = max(bh, int((bx1 - bx0) * frac))
                d.rounded_rectangle([bx0, by, bx0 + wpx, by + bh], radius=rad,
                                    fill=P_ACC)
            l2_y = int(round(136 * k))
        else:
            # 无进度条（三点轮换）：说明文字落回与 _UpdateDialog 同一基线，窗口切换不跳动
            l2_y = int(round(105 * k))
        d.text((m, l2_y), s_line2, font=f_small,
               fill=(242, 237, 228, 155), anchor="lm")
        layer = layer.resize((Wp, Hp), Image.LANCZOS)
        return _compose(self._bg.copy(), layer)

    def set(self, title=None, line1=None, line2=None, frac=None):
        with self._lock:
            if title is not None:
                self._txt["title"] = str(title)
            if line1 is not None:
                self._txt["line1"] = str(line1)
            if line2 is not None:
                self._txt["line2"] = str(line2)
            if frac is not None:
                try:
                    self._txt["frac"] = float(frac)
                except Exception:
                    pass
        if self._toast is None:
            return
        try:
            _layer_set_image(self._toast, self._paint())
        except Exception as e:
            _note_err("_UpdateProgressDialog.set", e)

    def close(self):
        try:
            if self._toast is not None:
                self._toast.destroy()
                self._toast = None
        except Exception as e:
            _note_err("_UpdateProgressDialog.close", e)


# ── 分层窗口辅助：定位/改名/热更新画面 ──
def _layer_hwnds(layer):
    """取分层窗口的两层句柄：内层 TkChild 与顶层 wrapper。"""
    hwnds = []
    try:
        inner = layer.win.winfo_id()
        if inner:
            hwnds.append(int(inner))
        parent = _user32.GetParent(ctypes.c_void_p(int(inner)))
        if parent:
            hwnds.append(int(parent))
    except Exception as e:
        _note_err("_layer_hwnds", e)
    return hwnds


def _tag_window(layer, title):
    """给窗口打上固定标题，便于其它进程用 FindWindowW 精确定位。"""
    for h in _layer_hwnds(layer):
        try:
            ctypes.windll.user32.SetWindowTextW(ctypes.c_void_p(h), title)
        except Exception as e:
            _note_err("_tag_window", e)


def _layer_set_image(layer, image):
    """热更新分层窗口画面：复用已建 DIB 段覆写像素后重新合成（不重建位图）。

    E2-A3：只有外层（is_top）写成品图；内层固定保持全透明，否则两层叠加会把
    alpha 叠成 1-(1-a)^2，画布外扩区重新变成可见方块。
    """
    try:
        if image.mode != "RGBA":
            image = image.convert("RGBA")
        if image.size != layer.image.size:
            return False               # 尺寸变化无法热更新，需重建窗口
        data = image.tobytes("raw", "BGRA")
        layer.image = image
        for entry in list(layer._surfaces):
            bits = entry[4] if len(entry) > 4 else None
            is_top = bool(entry[3]) if len(entry) > 3 else True
            if not bits or not is_top:
                continue               # 内层保持 _attach 时写入的全透明位图
            try:
                ctypes.memmove(bits, data, len(data))
            except Exception as e:
                _note_err("_layer_set_image.memmove", e)
        layer.blit()
        return True
    except Exception as e:
        _note_err("_layer_set_image", e)
        return False


class _ControlPanel(object):
    """P1 玻璃风格控制面板：静态底板 + 动态控件层。"""

    def __init__(self, root, embedded=False, exit_cb=None):
        # embedded=True  → 面板跑在后台进程的同一个 Tk 主循环里（单进程模式，修复⑦）
        # embedded=False → 旧行为：独立 --panel 进程承载面板
        self.embedded = bool(embedded)
        self.exit_cb = exit_cb
        self.root = root
        # v0.3.0 修复①：面板专用缩放比 = DPI 缩放 × PANEL_UI_SCALE（整体等比放大）
        self.s = _panel_scale(root)
        self.L = _panel_layout(self.s)
        self.recording = False
        self.editing = False
        self.label_hover = False    # 行1 六字标签悬停态（显示说明气泡）
        self.cap_hover = ""         # 悬停中的快捷键行控件名：cap / ctrl / alt / key / ""
        self.key_edit = False       # 单字符胶囊是否处于编辑态
        # v0.3.1：悬停改由系统光标轮询驱动（_hover_poll），Tk 事件只用于拖拽
        self._closed = False        # 面板已销毁：所有 after 计时自行停摆
        self._leave_timer = None    # 兼容旧清理点（新逻辑不再使用）
        self._hover_timer = None    # 光标轮询计时（悬停真值源）
        self._caret_on = True
        self._caret_timer = None
        self._over_border = False
        # v0.3.0 修复③：气泡改由「显示微信窗口」六字文本区悬停触发
        self._label_timer = None    # 悬停满 500ms 显示
        self._bubble_timer = None   # 移开 500ms 后消失
        self._label_armed = False
        # v0.3.0 修复④：快捷键三段状态（Ctrl 位 / Alt 位 / 单字符），由 shortcut 派生
        self.hotkey_ctrl = False
        self.hotkey_alt = False
        self.key_char = ""
        # v0.3.0 修复②：录制用低级键盘钩子（Tk <KeyPress> 会被微信全局热键先截走）
        self._rec = _KeyRecorder(root)
        self._hook_mode = False
        self._mods_seen = 0
        self._drag = None
        self._drag_moved = False
        self._hidden_by_user = False
        self.last_redraw_ms = 0.0
        self._last_sig = None

        s = load_settings()
        self.hotkey = get_shortcut_combo()
        _raw = load_settings_raw()
        _pctrl, _palt, _pkey = settings_hotkey_parts(_raw)
        if not _pkey:
            # 旧版只存了「关闭」且没有三段字段 → 三段回落到默认组合，胶囊不空
            _pctrl, _palt, _pkey = hotkey_split(DEFAULT_SHORTCUT)
        _pjoin = hotkey_join(_pctrl, _palt, _pkey)
        self._last_hotkey = (self.hotkey if parse_hotkey(self.hotkey)
                             else (_pjoin if _pjoin != HOTKEY_OFF else DEFAULT_SHORTCUT))
        # 三段状态：热键可用则由热键派生；热键为「关闭」时回落到 settings 里的三段，
        # 保证关闭态仍能看到上次的组合（只是整体变灰）
        if parse_hotkey(self.hotkey):
            self.hotkey_ctrl, self.hotkey_alt, self.key_char = hotkey_split(self.hotkey)
        else:
            self.hotkey_ctrl, self.hotkey_alt, self.key_char = _pctrl, _palt, _pkey
        # 只有 settings 里真实存在且非空的 duration_sec 才显示实字，
        # 否则留空 → 控件层按空值渲染浅色占位「默认 5」
        self.dur_text = dur_text_from_settings(s)
        self._dur_synced = self.dur_text      # 已同步到的 settings 值（判断外部改动）
        self._dur_select = False              # 聚焦后首次输入是否替换原值
        self.tray_on = not bool(s.get("hide_tray", False))
        try:
            self.auto_on = get_auto_start()
        except Exception:
            self.auto_on = False
        self.wechat_ver, self.connected = _wechat_status()

        self._build()
        self._bind()
        self._tick_status()
        self._poll_flags()
        self._start_caret_blink()

    # ── 构建 ──
    def _build(self):
        W = _scale_px(PANEL_W, self.s)
        H = _scale_px(PANEL_H, self.s)
        self.P = _scale_px(GLASS_PAD, self.s)
        self.CW, self.CH = W + 2 * self.P, H + 2 * self.P
        sw = ctypes.windll.user32.GetSystemMetrics(0)
        sh = ctypes.windll.user32.GetSystemMetrics(1)
        self.gx = max(self.P, (sw - W) // 2)
        self.gy = max(self.P, int((sh - H) * 0.42))
        t0 = time.time()
        self.bg, _p = _render_toast_bg(W, H, self.s, self.gx, self.gy)
        log("[面板] 底板渲染 %.0fms（只做一次）" % ((time.time() - t0) * 1000.0))
        img = _compose(self.bg, self._render())
        self.win = _LayeredToast(self.root, img, self.gx - self.P,
                                 self.gy - self.P, const_alpha=255,
                                 fade=_scale_px(GLASS_FADE, self.s),
                                 topmost=True)   # 修复④：恢复置顶（Tk 属性 + SetWindowPos 双保险）
        try:
            self.win.win.title(PANEL_WIN_TITLE)
        except Exception:
            pass
        _tag_window(self.win, PANEL_WIN_TITLE)
        self._ensure_focus()
        self._start_hover_poll()    # 修复②③：悬停统一由系统光标轮询驱动

    def _bind(self):
        w = self.win.win
        w.bind("<ButtonPress-1>", self._on_press)
        w.bind("<B1-Motion>", self._on_motion)
        w.bind("<ButtonRelease-1>", self._on_release)
        # v0.3.0 修复③：无按键移动也要追踪悬停（原实现只绑了 B1-Motion，悬停根本收不到事件）
        w.bind("<Motion>", self._on_motion)
        w.bind("<Leave>", self._on_leave)
        w.bind("<KeyPress>", self._on_key)
        w.bind("<MouseWheel>", lambda e: "break")

    # ── 渲染 ──
    def _state(self):
        return {
            "hotkey": self.hotkey,
            "hotkey_on": parse_hotkey(self.hotkey) is not None,
            "recording": self.recording,
            "duration": self.dur_text,
            "editing": self.editing,
            "label_hover": self.label_hover,
            "cap_hover": self.cap_hover,
            "hotkey_ctrl": self.hotkey_ctrl,
            "hotkey_alt": self.hotkey_alt,
            "key_char": self.key_char,
            "key_edit": self.key_edit,
            "tray_on": self.tray_on,
            "auto_on": self.auto_on,
            "connected": self.connected,
            "wechat_ver": self.wechat_ver,
            "caret_on": self._caret_on,
            "upd_txt": "检测中" if getattr(self, "_upd_busy", False) else P_FOOT_UPD_TXT,
        }

    def _render(self):
        return _panel_render_controls(self.s, self._state())

    def _redraw(self):
        t0 = time.time()
        try:
            _layer_set_image(self.win, _compose(self.bg, self._render()))
        except Exception as e:
            _note_err("_ControlPanel._redraw", e)
        self.last_redraw_ms = (time.time() - t0) * 1000.0
        logd("[面板] 重绘 %.0fms" % self.last_redraw_ms)

    # ── 命中测试 ──
    def _hit(self, x, y):
        lx = x / self.s - GLASS_PAD
        ly = y / self.s - GLASS_PAD
        # 顺序即优先级：内层小胶囊先于外层的 cap，否则点 Ctrl/Alt 会被 cap 抢走
        for name in ("close", "sw_hotkey", "sw_tray", "sw_auto", "ctrl", "alt",
                     "key", "field", "ghost", "primary", "gh_btn", "upd_btn",
                     "cap", "label_hover", "titlebar"):
            rx, ry, rw, rh = self.L[name]
            if rx <= lx <= rx + rw and ry <= ly <= ry + rh:
                return name
        return None

    def _ensure_focus(self):
        try:
            self.win.win.focus_force()
        except Exception:
            pass
        for h in _layer_hwnds(self.win):
            try:
                ctypes.windll.user32.SetForegroundWindow(ctypes.c_void_p(h))
            except Exception:
                pass

    # ── 鼠标 ──
    def _on_press(self, ev):
        name = self._hit(ev.x, ev.y)
        if self.recording and name != "cap":
            self._stop_recording()      # 点其它区域 → 中断录制并保留原值
            return
        if self.editing and name != "field":
            self._commit_duration()
        if self.key_edit and name != "key":
            self._end_key_edit()
            self._redraw()
        if name == "close":
            self.hide()
            return
        if name == "ctrl" or name == "alt":
            self._toggle_hk_mod(name)
            return
        if name == "key":
            # 修复⑤：点进编辑态即清空框内字符，只留闪烁插入符（原值已进 _last_hotkey 兜底）
            self.key_edit = True
            self.key_char = ""
            self._caret_reset()
            self._ensure_focus()
            self._redraw()
            return
        if name == "cap":
            self._start_recording()
            return
        if name == "sw_hotkey":
            self._toggle_hotkey()
            return
        if name == "field":
            self.editing = True
            self._dur_select = bool(self.dur_text)   # 原值存在 → 首次按键整体替换
            self._caret_reset()                      # 修复⑥：进入编辑即刻亮起插入符
            self._ensure_focus()
            self._redraw()
            return
        if name == "sw_tray":
            self._toggle_tray()
            return
        if name == "sw_auto":
            self._toggle_auto()
            return
        if name == "gh_btn":
            self._open_github()
            return
        if name == "upd_btn":
            self._check_update()
            return
        if name == "ghost":
            self._send_test_toast()
            return
        if name == "primary":
            self._quit_all()
            return
        if name == "titlebar" or name == "label_hover" or name is None:
            # label_hover 与标题栏同属可拖拽区（否则按住六字标签拖不动窗）
            self._drag = (ev.x_root, ev.y_root, self.win.pos[0], self.win.pos[1])
            self._drag_moved = False

    def _on_motion(self, ev):
        # 悬停判定不再由 <Motion> 驱动（父/内两个 hwnd 的客户区坐标体系不一致，
        # 鼠标在两者间切换时命中来回翻转 → 高亮只闪一下）。只保留拖拽。
        if not self._drag:
            return
        x0, y0, wx, wy = self._drag
        dx, dy = ev.x_root - x0, ev.y_root - y0
        if abs(dx) + abs(dy) > 2:
            self._drag_moved = True
        self.win.move(wx + dx, wy + dy)

    # ── 悬停真值源：系统光标轮询（修复②③）──
    def _cursor_rel(self):
        """取系统光标相对面板内容区左上角的物理像素坐标；不在窗口内返回 (None, None)。"""
        try:
            pt = _POINT(0, 0)
            if not _user32.GetCursorPos(ctypes.byref(pt)):
                return None, None
            px, py = self.win.pos
            x, y = int(pt.x) - int(px), int(pt.y) - int(py)
            if 0 <= x < self.CW and 0 <= y < self.CH:
                return x, y
            return None, None
        except Exception as e:
            _note_err("_ControlPanel._cursor_rel", e)
            return None, None

    def _start_hover_poll(self):
        if self._hover_timer is not None:
            return
        try:
            self._hover_timer = self.root.after(P_HOVER_POLL_MS, self._hover_poll)
        except Exception as e:
            self._hover_timer = None
            _note_err("_ControlPanel._start_hover_poll", e)

    def _hover_poll(self):
        self._hover_timer = None
        if self._closed:
            return
        try:
            visible = bool(self.win.win.winfo_ismapped())
        except Exception:
            visible = False
        if visible and not self._hidden_by_user:
            if self._drag is None:          # 拖拽中位置在变，命中不可靠，暂停悬停更新
                x, y = self._cursor_rel()
                self._apply_hover(x, y)
        elif self.cap_hover or self.label_hover:
            self._apply_hover(None, None)     # 面板不可见：立即清掉悬停态
        try:
            self._hover_timer = self.root.after(P_HOVER_POLL_MS, self._hover_poll)
        except Exception:
            self._hover_timer = None

    def _apply_hover(self, x, y):
        """悬停态唯一入口：x/y 为内容区物理像素，None 表示指针不在面板上。

        命中名一律落进 cap_hover（渲染层按名字判断高亮），状态未变则不重绘，
        因此指针静止时不会产生任何重绘，也就不会闪。
        """
        hov = self._hit(x, y) if (x is not None and y is not None) else None
        new_cap = hov if hov in P_HOVERABLE else ""
        if new_cap != self.cap_hover:
            self.cap_hover = new_cap
            self._redraw()
        if hov == "label_hover":
            self._arm_label_bubble()
        else:
            self._cancel_label_bubble()

    def _on_leave(self, ev=None):
        """指针离开：不再凭事件清态，立即用系统光标真值复核一次。"""
        self._apply_hover(*self._cursor_rel())

    def _commit_leave(self):
        """兼容旧调用点：同样只用真值复核，绝不清空悬停态。"""
        self._leave_timer = None
        if self._closed:
            return
        self._apply_hover(*self._cursor_rel())

    # ── 插入符闪烁（修复⑥）：停留时间输入框与单字符胶囊共用 ──
    def _start_caret_blink(self):
        self._caret_timer = self.root.after(P_CARET_BLINK_MS, self._caret_tick)

    def _caret_tick(self):
        self._caret_timer = None
        if self._closed:
            return
        try:
            if self.editing or self.key_edit:
                self._caret_on = not self._caret_on
                self._redraw()
            else:
                self._caret_on = True       # 空闲期保持实心，重新进入编辑立即可见
        except Exception as e:
            _note_err("_ControlPanel._caret_tick", e)
        try:
            self._caret_timer = self.root.after(P_CARET_BLINK_MS, self._caret_tick)
        except Exception:
            self._caret_timer = None

    def _caret_reset(self):
        """进入编辑态时插入符立即点亮并重新计时。"""
        self._caret_on = True
        if self._caret_timer is not None:
            try:
                self.root.after_cancel(self._caret_timer)
            except Exception:
                pass
            self._caret_timer = None
        try:
            self._caret_timer = self.root.after(P_CARET_BLINK_MS, self._caret_tick)
        except Exception:
            self._caret_timer = None

    def _end_key_edit(self):
        """退出单字符胶囊编辑态；本轮没输入新字符则回填原键名，不丢显示。"""
        if not self.key_edit:
            return
        self.key_edit = False
        if not self.key_char:
            try:
                _, _, k = hotkey_split(self._last_hotkey or DEFAULT_SHORTCUT)
                self.key_char = k or ""
            except Exception as e:
                _note_err("_ControlPanel._end_key_edit", e)

    def _arm_label_bubble(self):
        """指针停在「显示微信窗口」上：起 100ms 计时，到点才显示；重复移动不重置。"""
        self._label_armed = True
        # 正在等待消失 → 撤销消失，气泡原地保留（重进即恢复）
        if self._bubble_timer is not None:
            try:
                self.root.after_cancel(self._bubble_timer)
            except Exception as e:
                _note_err("_ControlPanel._arm_label_bubble.cancel", e)
            self._bubble_timer = None
        if self.label_hover or self._label_timer is not None:
            return
        try:
            self._label_timer = self.root.after(P_LABEL_HOVER_MS,
                                                self._show_label_bubble)
        except Exception as e:
            self._label_timer = None
            _note_err("_ControlPanel._arm_label_bubble", e)

    def _cancel_label_bubble(self):
        """指针离开六字标签：撤掉显示计时；已显示的气泡延迟 100ms 再消失。"""
        self._label_armed = False
        if self._label_timer is not None:
            try:
                self.root.after_cancel(self._label_timer)
            except Exception as e:
                _note_err("_ControlPanel._cancel_label_bubble.cancel", e)
            self._label_timer = None
        if not self.label_hover or self._bubble_timer is not None:
            return
        try:
            self._bubble_timer = self.root.after(P_LABEL_LEAVE_MS,
                                                self._hide_label_bubble)
        except Exception as e:
            self._bubble_timer = None
            _note_err("_ControlPanel._cancel_label_bubble", e)

    def _show_label_bubble(self):
        """计时到点：确认指针仍在标签上、未在录制，才把气泡显示出来。"""
        self._label_timer = None
        if not self._label_armed or self.recording:
            return
        if self.label_hover:
            return
        self.label_hover = True
        self._redraw()

    def _hide_label_bubble(self):
        """移开满 100ms：收起气泡。"""
        self._bubble_timer = None
        if not self.label_hover:
            return
        self.label_hover = False
        self._redraw()

    def _reset_label_bubble(self):
        """立即清空气泡与两个计时器（面板隐藏/退出时用，不留悬挂 after 回调）。"""
        self._label_armed = False
        for attr in ("_label_timer", "_bubble_timer"):
            t = getattr(self, attr, None)
            if t is not None:
                try:
                    self.root.after_cancel(t)
                except Exception as e:
                    _note_err("_ControlPanel._reset_label_bubble", e)
                setattr(self, attr, None)
        self.label_hover = False

    def _on_release(self, ev):
        self._drag = None

    # ── 键盘 ──
    def _on_key(self, ev):
        if self.recording:
            # 修复②：钩子模式下按键已在系统层被吞，这里不能再重复处理
            if self._hook_mode:
                return "break"
            return self._key_record(ev)
        if self.editing:
            return self._key_edit(ev)
        if self.key_edit:
            return self._key_edit_key(ev)
        return "break"

    def _key_edit(self, ev):
        ks = ev.keysym
        if ks in ("Return", "KP_Enter"):
            self._commit_duration()
            return "break"
        if ks == "Escape":
            # Esc 撤销输入：回到 settings 的真实状态（键缺失则回占位）
            self.dur_text = dur_text_from_settings(load_settings())
            self._dur_synced = self.dur_text
            self._dur_select = False
            self.editing = False
            self._redraw()
            return "break"
        if ks == "BackSpace":
            self._dur_select = False
            if self.dur_text:
                self.dur_text = self.dur_text[:-1]
                self._redraw()
            return "break"
        ch = ev.char or ""
        if ch.isdigit():
            if self._dur_select:
                self.dur_text = ""      # 原值整体替换，不拼接
                self._dur_select = False
            if len(self.dur_text) < 2:
                self.dur_text += ch
                self._redraw()
        return "break"

    def _key_edit_key(self, ev):
        """单字符胶囊编辑：只收 A-Z / 0-9，回车或 Esc 提交并收起。"""
        ks = ev.keysym
        if ks in ("Return", "KP_Enter", "Escape", "BackSpace"):
            self.key_edit = False
            self._redraw()
            return "break"
        ch = normalize_key_char(ev.char or "")
        if ch:
            self.key_char = ch
            self.key_edit = False
            self._compose_hotkey()
        return "break"

    def _key_record(self, ev):
        ks = ev.keysym
        low = ks.lower()
        mod_map = {"control_l": MOD_CONTROL, "control_r": MOD_CONTROL,
                   "alt_l": MOD_ALT, "alt_r": MOD_ALT,
                   "shift_l": MOD_SHIFT, "shift_r": MOD_SHIFT,
                   "super_l": MOD_WIN, "super_r": MOD_WIN,
                   "win_l": MOD_WIN, "win_r": MOD_WIN,
                   "meta_l": MOD_WIN, "meta_r": MOD_WIN}
        if low in mod_map:
            self._mods_seen |= mod_map[low]
            return "break"
        if ks == "Escape":
            self._stop_recording()      # Esc = 取消，保留原值
            return "break"
        mods = self._mods_seen
        try:
            st = int(ev.state)
        except Exception:
            st = 0
        if st & 0x0001:
            mods |= MOD_SHIFT
        if st & 0x0004:
            mods |= MOD_CONTROL
        if st & 0x0008:
            mods |= MOD_ALT
        if st & 0x0040:
            mods |= MOD_WIN
        vk = _vk_of_keyname(ks)
        if not vk or not mods:
            self._stop_recording()      # 纯单键 = 取消
            return "break"
        txt = format_hotkey(mods, vk)
        if not txt:
            self._stop_recording()
            return "break"
        self.hotkey = txt
        self._last_hotkey = txt
        self._sync_hotkey_parts()
        _patch_settings(shortcut=txt)
        log("[面板] 唤醒快捷键已改为 %s" % txt)
        self._stop_recording()
        return "break"

    # ── 交互动作 ──
    def _start_recording(self):
        self.recording = True
        self._mods_seen = 0
        self.editing = False
        self._ensure_focus()
        # v0.3.0 修复②：装上低级键盘钩子录制，按键在到达微信之前就被吞下来。
        # 钩子安装失败时退回 Tk 绑定（至少不崩），并在日志里标明走的是回退路径。
        self._hook_mode = self._rec.start(_layer_hwnds(self.win), self._on_hooked)
        self._redraw()

    def _on_hooked(self, mods, vk):
        """钩子回传录制结果；mods/vk 为 0 表示取消（Esc 或 10s 超时）。"""
        if not self.recording:
            return
        if not mods or not vk:
            logd("[面板] 录制取消，保留原快捷键 %s" % self.hotkey)
            self._stop_recording()
            return
        txt = format_hotkey(mods, vk)
        if not txt:
            self._stop_recording()
            return
        self.hotkey = txt
        self._last_hotkey = txt
        self._sync_hotkey_parts()
        set_hotkey_settings(txt, self.hotkey_ctrl, self.hotkey_alt, self.key_char)
        log("[面板] 唤醒快捷键已改为 %s（低级键盘钩子录制）" % txt)
        self._stop_recording()

    def _stop_recording(self):
        if self.recording:
            self.recording = False
            self._mods_seen = 0
            self._rec.stop()            # 修复②：任何退出路径都必须释放键盘钩子
            self._hook_mode = False
            self._redraw()

    def _commit_duration(self):
        if not self.editing:
            return
        self.editing = False
        raw = (self.dur_text or "").strip()
        empty = False
        if not raw:
            val = DUR_DEFAULT                 # 空值落默认 5
            empty = True
        else:
            try:
                val = max(DUR_MIN, min(DUR_MAX, int(raw)))
            except Exception:
                val = DUR_DEFAULT
                empty = True
        # 用户清空过 → 落盘默认 5，但输入框保持占位态（不显示实字 5）
        self.dur_text = "" if empty else str(val)
        self._dur_synced = str(val)           # 记录本次写入值，避免轮询把它当外部改动回填成实字
        self._dur_select = False
        _patch_settings(duration_sec=val)
        log("[面板] 弹窗停留时间 = %ds（输入框%s）" % (val, "占位" if empty else "实字"))
        self._redraw()

    def _toggle_hotkey(self):
        """快捷键总开关：关闭 = shortcut 落 HOTKEY_OFF；开启 = 恢复上次组合。"""
        if self.recording:
            return
        if parse_hotkey(self.hotkey):
            self._last_hotkey = self.hotkey
            self.hotkey = HOTKEY_OFF
            # 关闭时不清空三段显示：Ctrl/Alt/键名保持原样，只是整体变灰
        else:
            self.hotkey = self._last_hotkey or DEFAULT_SHORTCUT
            self._sync_hotkey_parts()
        set_hotkey_settings(self.hotkey, self.hotkey_ctrl, self.hotkey_alt,
                            self.key_char)
        log("[面板] 全局热键 = %s" % self.hotkey)
        self._redraw()

    def _sync_hotkey_parts(self):
        """把 self.hotkey 拆回三段（外部改配置 / 录制完成后调用）。"""
        self.hotkey_ctrl, self.hotkey_alt, self.key_char = hotkey_split(self.hotkey)

    def _compose_hotkey(self):
        """把三段拼成热键字符串并落盘（任一修饰键 + 单字符缺一不可）。"""
        txt = hotkey_join(self.hotkey_ctrl, self.hotkey_alt, self.key_char)
        if txt != HOTKEY_OFF:
            self._last_hotkey = txt
        self.hotkey = txt
        set_hotkey_settings(txt, self.hotkey_ctrl, self.hotkey_alt, self.key_char)
        log("[面板] 唤醒快捷键 = %s（Ctrl=%s Alt=%s Key=%s）"
            % (txt, self.hotkey_ctrl, self.hotkey_alt, self.key_char or "-"))
        self._redraw()

    def _toggle_hk_mod(self, which):
        """点亮/熄灭 Ctrl 或 Alt 小胶囊；两者至少保留一个。"""
        if not self.key_char:
            # 键名还空着时先用上次/默认组合的键名兜底，避免点亮后热键变「关闭」
            _, _, k = hotkey_split(self._last_hotkey or DEFAULT_SHORTCUT)
            self.key_char = k or "W"
        if which == "ctrl":
            self.hotkey_ctrl = not self.hotkey_ctrl
            if not self.hotkey_ctrl and not self.hotkey_alt:
                self.hotkey_ctrl = True     # 不允许两个都灭
        else:
            self.hotkey_alt = not self.hotkey_alt
            if not self.hotkey_ctrl and not self.hotkey_alt:
                self.hotkey_alt = True
        self._compose_hotkey()

    def _toggle_tray(self):
        self.tray_on = not self.tray_on
        _patch_settings(hide_tray=(not self.tray_on))
        log("[面板] 托盘图标 = %s" % ("显示" if self.tray_on else "隐藏"))
        self._redraw()

    def _toggle_auto(self):
        want = not self.auto_on
        ok = False
        try:
            ok = bool(set_auto_start(want))
        except Exception as e:
            _note_err("_ControlPanel._toggle_auto", e)
        try:
            self.auto_on = bool(get_auto_start())
        except Exception:
            self.auto_on = False
        log("[面板] 开机自启 → %s（写入%s）" % (self.auto_on, "成功" if ok else "失败"))
        self._redraw()

    def _send_test_toast(self):
        try:
            _show_toast(self.root, "WeChatNotifier", "这是一条测试弹窗")
            log("[面板] 已发送测试弹窗")
        except Exception as e:
            _note_err("_ControlPanel._send_test_toast", e)


    def _open_github(self):
        """底部 GitHub 胶囊：用默认浏览器打开仓库主页。"""
        if not _open_url(GITHUB_URL):
            _show_toast(self.root, "打开失败", "未能唤起浏览器，请手动访问 GitHub")

    def _check_update(self):
        """底部「检测更新」：点击才比对版本（本地 exe/常量 vs 仓库 version.json）。"""
        if getattr(self, "_upd_busy", False):
            return
        self._upd_busy = True
        loc = local_version()
        log("[更新] 开始检测：本地 %s" % loc)
        self._redraw()

        def work():
            info, why = _fetch_remote_version()
            try:
                self.root.after(0, lambda: self._on_update_result(loc, info, why))
            except Exception as e:
                _note_err("_check_update.after", e)

        threading.Thread(target=work, daemon=True).start()

    def _on_update_result(self, loc, info, why):
        self._upd_busy = False
        self._redraw()
        if not isinstance(info, dict) or not info:
            _UpdateDialog(self.root, "检测更新", "无法获取远端版本信息",
                          str(why)[:40] or "请检查网络后重试", (), life_ms=8000)
            return
        remote = str(info.get("version") or "")
        log("[更新] 远端 %s / 本地 %s" % (_disp_ver(remote), ver_text()))
        if _ver_tuple(remote) <= _ver_tuple(loc):
            _UpdateDialog(self.root, "已是最新版本",
                          "当前 %s，远端 %s" % (ver_text(), _disp_ver(remote)),
                          "无需更新", (), life_ms=6000)
            return
        urls = _installer_urls(info)
        try:
            size = int(info.get("size") or 0)
        except Exception:
            size = 0
        sha = str(info.get("sha256") or "").strip()
        if urls:
            _UpdateDialog(
                self.root, "发现新版本 " + _disp_ver(remote),
                "当前 %s，远端 %s" % (ver_text(), _disp_ver(remote)),
                "",
                (("网盘下载", UPDATE_PAGE, False),
                 ("直接下载", lambda: self._start_update(urls, sha, size, remote), True)),
                life_ms=180000,
                note="“我不道啊  想到哪更到哪”",
                sign="—— 懒惰的不理笨笨")
        else:
            _UpdateDialog(
                self.root, "发现新版本 " + _disp_ver(remote),
                "当前 %s，远端 %s" % (ver_text(), _disp_ver(remote)),
                "远端未配直链，请走网盘或 GitHub 手动更新",
                (("网盘下载", UPDATE_PAGE, True),
                 ("GitHub", GITHUB_URL, False)),
                life_ms=180000)

    # ── 自动更新：多源下载 → sha256 校验 → 脱离进程安装 → 装完自动启动新版 ──
    def _start_update(self, urls, sha, size, ver):
        """点「立即更新」：后台按序试源，失败自动换下一个源。"""
        if getattr(self, "_dl_busy", False):
            return
        self._dl_busy = True
        name = _installer_filename(urls, ver)
        log("[更新] 开始下载 v%s：%d 个源 → %s" % (ver, len(urls), name))
        dlg = _UpdateProgressDialog(self.root, "正在下载 " + _disp_ver(ver),
                                    "连接下载源…", "第 1/%d 个下载源" % len(urls))
        self._dl_dlg = dlg

        def tick(got, total, idx, cnt):
            if total:
                line1 = "已下载 %.1f / %.1f MB" % (got / 1048576.0, total / 1048576.0)
                frac = got / float(total)
            else:
                line1 = "已下载 %.1f MB" % (got / 1048576.0)
                frac = 0.0
            line2 = "第 %d/%d 个下载源" % (idx, cnt)
            try:
                self.root.after(0, lambda: dlg.set(line1=line1, line2=line2, frac=frac))
            except Exception as e:
                _note_err("_start_update.tick", e)

        def work():
            path, src, reason = _download_installer(urls, name, sha, size, on_tick=tick)

            def done():
                self._dl_busy = False
                self._dl_dlg = None
                try:
                    dlg.close()
                except Exception:
                    pass
                if not path:
                    log("[更新] 下载失败：%s" % reason)
                    _UpdateDialog(self.root, "下载失败", "所有下载源都没能拿到安装包",
                                  str(reason)[:56], (), life_ms=15000)
                    return
                log("[更新] 下载完成：%s ← %s" % (path, src))
                _UpdateDialog(self.root, "下载完成，可以安装了",
                              "已通过校验：%s" % os.path.basename(path),
                              "点「立即安装」会关闭程序、静默安装并自动启动新版",
                              (("立即安装", lambda: self._install_now(path), True),
                               ("稍后", "", False)),
                              life_ms=180000)

            try:
                self.root.after(0, done)
            except Exception as e:
                _note_err("_start_update.done", e)

        threading.Thread(target=work, daemon=True).start()

    def _install_now(self, path):
        """点「立即安装」：直接拉起安装器，界面用三点轮换取代表在运行，随后退出让安装器接手。"""
        log("[更新] 开始安装：%s" % path)
        if not _spawn_updater_installer(path):
            _UpdateDialog(self.root, "无法开始安装", "安装包路径异常或已被删除",
                          "请手动运行：%s" % os.path.basename(str(path)), (), life_ms=15000)
            return
        # 安装器已在跑，耗时不可预知：不做进度条，只用「.」「..」「...」轮换表示仍在运行
        try:
            dlg = _UpdateProgressDialog(self.root, "正在安装.", "安装器已启动",
                                        "程序即将自动退出", frac=0.0, show_bar=False)
            state = {"i": 0}

            def _tick():
                state["i"] = (state["i"] + 1) % 3
                try:
                    dlg.set(title="正在安装" + "." * (state["i"] + 1))
                except Exception as e:
                    _note_err("_ControlPanel._install_now.tick", e)

            def _step(left):
                if left <= 0:
                    try:
                        dlg.close()
                    except Exception:
                        pass
                    try:
                        self._quit_all()
                    except Exception as e:
                        _note_err("_ControlPanel._install_now.quit", e)
                    return
                _tick()
                try:
                    self.root.after(420, lambda: _step(left - 1))
                except Exception as e:
                    _note_err("_ControlPanel._install_now.after", e)
                    try:
                        self._quit_all()
                    except Exception as e2:
                        _note_err("_ControlPanel._install_now.quit", e2)

            _step(6)   # 6 帧 × 420ms ≈ 2.5 秒，三点至少转过两圈
        except Exception as e:
            _note_err("_ControlPanel._install_now.hint", e)
            try:
                self._quit_all()
            except Exception as e2:
                _note_err("_ControlPanel._install_now.quit", e2)

    def _quit_all(self):
        """退出通知器：结束后台监听 + 注销托盘 + 关闭面板。"""
        log("[面板] 退出通知器")
        try:
            self._rec.stop()            # 修复②：退出前务必卸载键盘钩子
        except Exception as e:
            _note_err("_ControlPanel._quit_all.rec", e)
        # ── 修复⑦：单进程模式下，本面板就住在后台进程里 ──
        # 此时不能 destroy 面板后干等 root.quit（面板自己就是后台），
        # 必须先把托盘注销、把退出标记写盘，再让 exit_cb 收尾主循环。
        if self.embedded and self.exit_cb is not None:
            try:
                _patch_settings(exit_requested=True, panel_quit=True)
            except Exception as e:
                _note_err("_ControlPanel._quit_all.patch", e)
            try:
                self.exit_cb()
            except Exception as e:
                _note_err("_ControlPanel._quit_all.exit_cb", e)
            return
        try:
            _patch_settings(exit_requested=True)
        except Exception as e:
            _note_err("_ControlPanel._quit_all", e)
        try:
            self.win.destroy()
        except Exception:
            pass
        try:
            self.root.quit()
        except Exception:
            pass

    # ── 显隐 ──
    def hide(self):
        self._hidden_by_user = True
        # 修复②：隐藏前必须释放键盘钩子，否则键盘被面板一直吞着
        self._stop_recording()
        self.recording = False
        # 隐藏时清掉悬停态，避免再次显示时带着气泡/高亮
        self._reset_label_bubble()
        self.cap_hover = ""
        self._end_key_edit()
        self._caret_on = True
        if self.editing:
            self._commit_duration()
        try:
            self.win.win.withdraw()
        except Exception as e:
            _note_err("_ControlPanel.hide", e)

    def show(self):
        self._hidden_by_user = False
        try:
            self.win.win.deiconify()
            # 修复④：重新显示后补一次置顶（z-order 会因其它窗口激活而失效）
            self.win.blit()
            try:
                self.win.win.lift()
            except Exception:
                pass
            self.win.set_topmost()
            self._ensure_focus()
        except Exception as e:
            _note_err("_ControlPanel.show", e)

    # ── 定时同步 ──
    def _tick_status(self):
        try:
            ver, conn = _wechat_status()
            if (ver, conn) != (self.wechat_ver, self.connected):
                self.wechat_ver, self.connected = ver, conn
                if not self.recording:
                    self._redraw()
        except Exception as e:
            _note_err("_ControlPanel._tick_status", e)
        try:
            self.root.after(3000, self._tick_status)
        except Exception:
            pass

    def _poll_flags(self):
        """轮询 settings.json：后台退出、被唤醒、面板开关被托盘改动等。"""
        try:
            s = load_settings()
            if s.get("panel_quit"):
                log("[面板] 后台已退出，面板随之关闭")
                self._close_silent()
                return
            if s.get("wake_panel"):
                _patch_settings(wake_panel=False)
                if self._hidden_by_user:
                    self.show()
                else:
                    try:
                        self.win.win.deiconify()
                        self.win.blit()
                        self._ensure_focus()
                    except Exception:
                        pass
            tray_on = not bool(s.get("hide_tray", False))
            hk = s.get("shortcut", DEFAULT_SHORTCUT)
            dur = dur_text_from_settings(s)     # 键缺失/空值 → ""（占位态）
            changed = False
            if tray_on != self.tray_on:
                self.tray_on = tray_on
                changed = True
            if hk != self.hotkey and not self.recording:
                self.hotkey = hk
                if parse_hotkey(hk):
                    self._last_hotkey = hk
                self._sync_hotkey_parts()
                changed = True
            # 只在 settings 值发生「外部改动」时回填；本面板自己写盘（如空值落盘 5）
            # 不算外部改动，否则占位态会被自己写进去的 5 覆盖成实字
            if dur != self._dur_synced:
                self._dur_synced = dur
                if not self.editing:
                    self.dur_text = dur
                    changed = True
            if changed:
                self._redraw()
        except Exception as e:
            _note_err("_ControlPanel._poll_flags", e)
        try:
            self.root.after(700, self._poll_flags)
        except Exception:
            pass

    def _close_silent(self):
        self._closed = True
        for attr in ("_caret_timer", "_leave_timer", "_hover_timer",
                     "_label_timer", "_bubble_timer"):
            tid = getattr(self, attr, None)
            if tid is not None:
                try:
                    self.root.after_cancel(tid)
                except Exception:
                    pass
                setattr(self, attr, None)
        try:
            self.win.destroy()
        except Exception:
            pass
        try:
            self.root.quit()
        except Exception:
            pass


def run_panel():
    """--panel：独立进程承载控制面板（单实例，已存在则唤醒后退出）。"""
    _guard_stdio()
    _enable_dpi_awareness()
    if not _panel_mutex_acquire():
        log("[面板] 已存在面板实例，唤醒后退出")
        return
    # 清掉上一轮遗留的控制标记，避免刚打开就被关掉
    try:
        _patch_settings(panel_quit=False, wake_panel=False)
    except Exception:
        pass
    if not _bg_alive():
        log("[面板] 后台未运行，先拉起后台")
        launch_background()

    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    root.title("WeChatNotifierPanelHost")
    try:
        _ControlPanel(root)
    except Exception as e:
        _note_err("run_panel.build", e)
        try:
            root.destroy()
        except Exception:
            pass
        return
    root.mainloop()


_PANEL_MUTEX = [None]


def _panel_mutex_acquire():
    """面板单实例：True = 本进程持有；False = 已有面板（已尝试唤醒）。"""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)
        h = k32.CreateMutexW(None, False, PANEL_MUTEX_NAME)
        if not h:
            return True                   # 拿不到互斥体就照常启动，别把面板彻底堵死
        if ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS
            try:
                k32.CloseHandle(ctypes.c_void_p(h))
            except Exception:
                pass
            _wake_existing_panel()
            return False
        _PANEL_MUTEX[0] = h
        return True
    except Exception as e:
        _note_err("_panel_mutex_acquire", e)
        return True


def _wake_existing_panel():
    """把已存在的面板窗口置前；同时置 wake_panel 标记兜底（面板隐身时也能被拉起）。"""
    try:
        u = ctypes.windll.user32
        u.FindWindowW.restype = ctypes.c_void_p
        u.FindWindowW.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p)
        hwnd = u.FindWindowW(None, PANEL_WIN_TITLE)
        if hwnd:
            u.ShowWindow(ctypes.c_void_p(hwnd), 9)      # SW_RESTORE
            u.ShowWindow(ctypes.c_void_p(hwnd), 5)      # SW_SHOW
            u.SetForegroundWindow(ctypes.c_void_p(hwnd))
    except Exception as e:
        _note_err("_wake_existing_panel", e)
    try:
        _patch_settings(wake_panel=True)
    except Exception as e:
        _note_err("_wake_existing_panel.flag", e)


def launch_panel():
    """从后台进程拉起面板（独立进程，不占用后台的 Tk 主循环）。"""
    # ── 修复⑦：单进程模式下面板已住在后台进程里，只需把它唤出 ──
    if PANEL_SINGLE_PROCESS:
        _wake_existing_panel()          # 内置置前 + wake_panel 标记（面板未创建时由后台建）
        log("[面板] 单进程模式：唤醒内嵌面板")
        return True
    args = []
    if getattr(sys, "frozen", False):
        args = [sys.executable, "--panel"]
    else:
        py = sys.executable or ""
        pyw = re.sub(r"python(\.exe)?$", "pythonw.exe", py, flags=re.I) \
            if py.lower().endswith(".exe") else py
        args = [pyw or py, str(Path(__file__).resolve()), "--panel"]
    flags = 0x00000008 | 0x00000200          # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(args, creationflags=flags,
                         startupinfo=_hidden_si(),      # 修复⑥：绝不出现黑窗
                         stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        log("[面板] 已拉起面板进程")
        return True
    except Exception as e:
        _note_err("launch_panel", e)
        return False


def _bg_alive():
    """后台是否存活：PID 文件 + 进程存活双重判定。"""
    try:
        if not PID_FILE.exists():
            return False
        return _pid_alive(int(PID_FILE.read_text(encoding="utf-8").strip()))
    except Exception:
        return False


# ══════════════════════════════════════════════════════════════════
#                    托盘图标（Shell_NotifyIconW）
# ══════════════════════════════════════════════════════════════════
WM_TRAYICON = 0x0400 + 21          # WM_APP + 21
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_DESTROY = 0x0002
PM_REMOVE = 0x0001
QS_ALLINPUT = 0x04FF

NIM_ADD, NIM_DELETE = 0, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x01, 0x02, 0x04
MF_STRING, MF_SEPARATOR = 0x0000, 0x0800
TPM_RETURNCMD, TPM_RIGHTBUTTON = 0x0100, 0x0002
ID_TRAY_OPEN, ID_TRAY_HIDE, ID_TRAY_EXIT = 1, 2, 3
IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE = 1, 0x0010, 0x0040


class _POINT32(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _MSG(ctypes.Structure):
    _fields_ = [("hwnd", ctypes.c_void_p), ("message", ctypes.c_uint32),
                ("wParam", ctypes.c_size_t), ("lParam", ctypes.c_ssize_t),
                ("time", ctypes.c_uint32), ("pt", _POINT32)]


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint32), ("hWnd", ctypes.c_void_p),
                ("uID", ctypes.c_uint32), ("uFlags", ctypes.c_uint32),
                ("uCallbackMessage", ctypes.c_uint32), ("hIcon", ctypes.c_void_p),
                ("szTip", ctypes.c_wchar * 128), ("dwState", ctypes.c_uint32),
                ("dwStateMask", ctypes.c_uint32), ("szInfo", ctypes.c_wchar * 256),
                ("uVersion", ctypes.c_uint32), ("szInfoTitle", ctypes.c_wchar * 64),
                ("dwInfoFlags", ctypes.c_uint32), ("guidItem", _GUID),
                ("hBalloonIcon", ctypes.c_void_p)]


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("style", ctypes.c_uint),
                ("lpfnWndProc", ctypes.c_void_p), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", ctypes.c_void_p),
                ("hIcon", ctypes.c_void_p), ("hCursor", ctypes.c_void_p),
                ("hbrBackground", ctypes.c_void_p), ("lpszMenuName", ctypes.c_wchar_p),
                ("lpszClassName", ctypes.c_wchar_p), ("hIconSm", ctypes.c_void_p)]


_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint32,
                              ctypes.c_size_t, ctypes.c_ssize_t)


def _def_window_proc(hwnd, msg, wparam, lparam):
    """调用 DefWindowProcW 的唯一入口：显式声明原型并按指针宽度传参。

    直接用 ctypes.WinDLL("user32").DefWindowProcW(...) 会把 LPARAM / WPARAM
    按默认 c_int 转换，遇到大整数（指针）抛 OverflowError，导致窗口默认消息
    处理失败。
    """
    u = ctypes.WinDLL("user32", use_last_error=True)
    u.DefWindowProcW.restype = ctypes.c_ssize_t
    u.DefWindowProcW.argtypes = (ctypes.c_void_p, ctypes.c_uint32,
                                 ctypes.c_size_t, ctypes.c_ssize_t)
    return u.DefWindowProcW(ctypes.c_void_p(int(hwnd or 0)), int(msg),
                            ctypes.c_size_t(int(wparam or 0)),
                            ctypes.c_ssize_t(int(lparam or 0)))


def _tray_icon_image(size):
    """画一枚与面板风格一致的托盘图标：琥珀圆角底 + 深色对话气泡。"""
    from PIL import Image, ImageDraw
    K = 8
    S = size * K
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = int(S * 0.03)
    d.rounded_rectangle([pad, pad, S - 1 - pad, S - 1 - pad],
                        radius=int(S * 0.26), fill=P_ACC)
    # 高光（左上角一点白，立体感）
    d.rounded_rectangle([int(S * 0.16), int(S * 0.10), int(S * 0.84), int(S * 0.22)],
                        radius=int(S * 0.06), fill=(255, 255, 255, 46))
    # 气泡主体
    bx0, by0 = int(S * 0.20), int(S * 0.28)
    bx1, by1 = int(S * 0.80), int(S * 0.63)
    dark = (26, 29, 36, 255)
    d.rounded_rectangle([bx0, by0, bx1, by1], radius=int(S * 0.13), fill=dark)
    # 气泡尾巴
    d.polygon([(int(S * 0.31), by1 - 1), (int(S * 0.46), by1 - 1),
               (int(S * 0.30), int(S * 0.78))], fill=dark)
    # 三个点
    dot = max(1, int(S * 0.045))
    cy = (by0 + by1) // 2
    for cx in (int(S * 0.35), int(S * 0.50), int(S * 0.65)):
        d.ellipse([cx - dot, cy - dot, cx + dot, cy + dot], fill=P_ACC)
    return img.resize((size, size), Image.LANCZOS)


def _data_asset(name):
    """定位 data 目录下的资源：打包后 _internal/data/<name>，源码运行时脚本同级 data/<name>。"""
    cands = []
    base = getattr(sys, "_MEIPASS", None)
    if base:
        cands.append(os.path.join(base, "data", name))
        cands.append(os.path.join(base, name))
    try:
        cands.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", name))
    except Exception:
        pass
    try:
        cands.append(os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "data", name))
    except Exception:
        pass
    for p in cands:
        try:
            if os.path.exists(p) and os.path.getsize(p) > 0:
                return p
        except Exception:
            continue
    return ""


def _tray_ico_path():
    """返回托盘图标 ico 路径（v0.3.0 修复④）。

    优先使用随程序分发的 data/wechat_new.ico（设计好的成品图标）；
    只有它缺失时才回退到旧逻辑：用 PIL 现场画一枚并缓存为 data/tray_icon.ico。
    """
    p = _data_asset(TRAY_ICO_NAME)
    if p:
        return p
    p = DATA_DIR / "tray_icon.ico"
    try:
        if p.exists() and p.stat().st_size > 512:
            return str(p)
    except Exception:
        pass
    try:
        base = _tray_icon_image(256)
        sizes = [(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64)]
        base.save(str(p), format="ICO", sizes=sizes)
        return str(p)
    except Exception as e:
        _note_err("_tray_ico_path", e)
        return ""


class _TrayIcon(object):
    """后台持有的托盘图标 + 全局热键（独立线程，自带消息循环）。"""

    def __init__(self):
        import queue
        self.events = queue.Queue()
        self._stop = threading.Event()
        self._thread = None
        self.hwnd = None
        self._hicon = None
        self._nid = None
        self._icon_visible = False
        self._last_hide = None
        self._last_hk = None
        self._pending = []
        self._wndproc_ref = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="tray", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    # ── 线程主体 ──
    def _run(self):
        try:
            self._loop()
        except Exception as e:
            _note_err("_TrayIcon._run", e)

    def _loop(self):
        u = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        u.CreateWindowExW.restype = ctypes.c_void_p
        u.CreateWindowExW.argtypes = (ctypes.c_uint32, ctypes.c_wchar_p, ctypes.c_wchar_p,
                                      ctypes.c_uint32, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                      ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        u.DefWindowProcW.restype = ctypes.c_ssize_t
        u.DefWindowProcW.argtypes = (ctypes.c_void_p, ctypes.c_uint32,
                                     ctypes.c_size_t, ctypes.c_ssize_t)
        k32.GetModuleHandleW.restype = ctypes.c_void_p

        self._wndproc_ref = _WNDPROC(self._wndproc)
        hinst = k32.GetModuleHandleW(None)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = ctypes.cast(self._wndproc_ref, ctypes.c_void_p)
        wc.hInstance = hinst
        wc.lpszClassName = TRAY_WIN_CLASS
        if not u.RegisterClassExW(ctypes.byref(wc)):
            pass                      # 1410 类已存在同样可继续，CreateWindow 仍能成功

        self.hwnd = u.CreateWindowExW(0, TRAY_WIN_CLASS, TRAY_WIN_TITLE, 0,
                                      0, 0, 0, 0, None, None, ctypes.c_void_p(hinst), None)
        if not self.hwnd:
            log("[托盘] 隐藏窗口创建失败，托盘功能不可用 err=%s" % ctypes.get_last_error())
            return
        log("[托盘] 隐藏窗口已创建 hwnd=0x%X" % int(self.hwnd))

        self._hicon = self._load_icon()
        while not self._stop.is_set():
            msg = _MSG()
            while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
                if msg.message == 0x0012:      # WM_QUIT
                    self._stop.set()
                    break
                u.TranslateMessage(ctypes.byref(msg))
                u.DispatchMessageW(ctypes.byref(msg))
            self._drain()
            self._sync()
            # 等 500ms 或任意输入消息，避免空转占 CPU
            u.MsgWaitForMultipleObjects(0, None, False, 500, QS_ALLINPUT)
        self._remove_icon()
        try:
            u.DestroyWindow(ctypes.c_void_p(int(self.hwnd)))
        except Exception:
            pass

    def _load_icon(self):
        try:
            u = ctypes.WinDLL("user32", use_last_error=True)
            u.LoadImageW.restype = ctypes.c_void_p
            u.LoadImageW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
                                     ctypes.c_int, ctypes.c_int, ctypes.c_uint)
            path = _tray_ico_path()
            if path:
                # 修复④：按系统「小图标」实际尺寸取帧（SM_CXSMICON=49），
                # 避免 LR_DEFAULTSIZE 一律拉成 32×32 被外壳缩放糊掉
                try:
                    cx = int(ctypes.windll.user32.GetSystemMetrics(49)) or 16
                    cy = int(ctypes.windll.user32.GetSystemMetrics(50)) or cx
                except Exception:
                    cx = cy = 16
                h = u.LoadImageW(None, path, IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
                if not h:
                    h = u.LoadImageW(None, path, IMAGE_ICON, 0, 0,
                                     LR_LOADFROMFILE | LR_DEFAULTSIZE)
                if h:
                    log("[托盘] 图标已加载 %s（%dx%d）" % (os.path.basename(path), cx, cy))
                    return h
            u.LoadIconW.restype = ctypes.c_void_p
            u.LoadIconW.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
            return u.LoadIconW(None, ctypes.c_void_p(32512))     # IDI_APPLICATION
        except Exception as e:
            _note_err("_TrayIcon._load_icon", e)
            return None

    # ── 托盘图标增删 ──
    def _nid_struct(self):
        nid = _NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
        nid.hWnd = ctypes.c_void_p(int(self.hwnd)) if self.hwnd else None
        nid.uID = 1
        return nid

    def _add_icon(self):
        if self._icon_visible or not self.hwnd:
            return
        try:
            nid = self._nid_struct()
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAYICON
            nid.hIcon = ctypes.c_void_p(int(self._hicon)) if self._hicon else None
            nid.szTip = ("WeChatNotifier " + ver_text())[:127]
            ok = ctypes.windll.shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
            self._icon_visible = bool(ok)
            if ok:
                log("[托盘] 图标已注册")
            else:
                log("[托盘] 图标注册失败")
        except Exception as e:
            _note_err("_TrayIcon._add_icon", e)

    def _remove_icon(self):
        if not self._icon_visible or not self.hwnd:
            return
        try:
            nid = self._nid_struct()
            ctypes.windll.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
            self._icon_visible = False
            log("[托盘] 图标已移除")
        except Exception as e:
            _note_err("_TrayIcon._remove_icon", e)

    def _sync(self):
        """按 settings.json 同步图标显示与全局热键（面板改动后这里生效）。"""
        try:
            s = load_settings()
        except Exception as e:
            _note_err("_TrayIcon._sync", e)
            return
        hide = bool(s.get("hide_tray", False))
        if hide != self._last_hide:
            self._last_hide = hide
            if hide:
                self._remove_icon()
            else:
                self._add_icon()
        # 热键开关只决定「点击弹窗是否激活微信」，不注册任何全局热键
        self._last_hk = s.get("shortcut", DEFAULT_SHORTCUT)

    # ── 事件 ──
    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAYICON:
                lp = int(lparam) & 0xFFFF
                if lp in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._pending.append("menu")
                elif lp == WM_LBUTTONDBLCLK:
                    self._pending.append("open_panel")
                return 0
            if msg == WM_DESTROY:
                return 0
        except Exception as e:
            _note_err("_TrayIcon._wndproc", e)
        return _def_window_proc(hwnd, msg, wparam, lparam)

    def _drain(self):
        while self._pending:
            act = self._pending.pop(0)
            if act == "menu":
                self._show_menu()
            elif act == "open_panel":
                self.events.put("open_panel")

    def _show_menu(self):
        try:
            u = ctypes.WinDLL("user32", use_last_error=True)
            u.CreatePopupMenu.restype = ctypes.c_void_p
            u.AppendMenuW.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t,
                                      ctypes.c_wchar_p)
            u.TrackPopupMenu.restype = ctypes.c_int
            u.TrackPopupMenu.argtypes = (ctypes.c_void_p, ctypes.c_uint, ctypes.c_int,
                                         ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
                                         ctypes.c_void_p)
            hmenu = u.CreatePopupMenu()
            u.AppendMenuW(ctypes.c_void_p(hmenu), MF_STRING, ID_TRAY_OPEN, "打开 WeChatNotifier")
            u.AppendMenuW(ctypes.c_void_p(hmenu), MF_STRING, ID_TRAY_HIDE, "隐藏托盘图标")
            u.AppendMenuW(ctypes.c_void_p(hmenu), MF_SEPARATOR, 0, None)
            u.AppendMenuW(ctypes.c_void_p(hmenu), MF_STRING, ID_TRAY_EXIT, "退出 WeChatNotifier")
            pt = _POINT32()
            u.GetCursorPos(ctypes.byref(pt))
            # 托盘菜单必须先把窗口设为前台，否则点菜单外部不会消失
            u.SetForegroundWindow(ctypes.c_void_p(int(self.hwnd)))
            cmd = u.TrackPopupMenu(ctypes.c_void_p(hmenu),
                                   TPM_RETURNCMD | TPM_RIGHTBUTTON,
                                   pt.x, pt.y, 0, ctypes.c_void_p(int(self.hwnd)), None)
            u.PostMessageW(ctypes.c_void_p(int(self.hwnd)), 0, 0, 0)
            u.DestroyMenu(ctypes.c_void_p(hmenu))
            if cmd == ID_TRAY_OPEN:
                self.events.put("open_panel")
            elif cmd == ID_TRAY_HIDE:
                log("[托盘] 菜单：隐藏托盘图标")
                set_hide_tray(True)
                self._last_hide = True
                self._remove_icon()
            elif cmd == ID_TRAY_EXIT:
                log("[托盘] 菜单：退出 WeChatNotifier")
                self.events.put("exit")
        except Exception as e:
            _note_err("_TrayIcon._show_menu", e)


def run_background(show_panel=False):
    """--background 模式"""
    kernel32 = ctypes.windll.kernel32
    hwnd_console = kernel32.GetConsoleWindow()

    # ── 关键修复（问题②）──
    # 原实现用 SW_MINIMIZE(6)：控制台只是缩到任务栏，仍挂在当前控制台会话上，
    # 用户手动关掉那个 cmd 窗口时，Windows 广播 CTRL_CLOSE_EVENT，后台就此被杀。
    # 现改为 SW_HIDE(0) 隐藏 + FreeConsole() 彻底脱离控制台：
    # 进程不再拥有控制台窗口，关窗口不再可能连累后台（stdout/stderr 已重定向到 error.log）。
    if hwnd_console:
        ctypes.windll.user32.ShowWindow(hwnd_console, 0)
        kernel32.FreeConsole()

    # ── 单实例保护（issue #1 问题③）──
    # CreateMutexW 的语义是: 不论互斥体是新建还是已存在，只要调用成功就返回**有效句柄**，
    # 所以原实现只判返回值是否为空，这个分支永远不会命中 —— 单实例保护实际等于没有，
    # 重复启动会出现多个 --background 进程同时弹同一批消息、并互相覆盖 bg_pid.txt。
    # 正确做法是查 GetLastError() == ERROR_ALREADY_EXISTS(183)。
    # 另: ctypes.windll.kernel32 的 CreateMutexW 默认 restype=c_int，64 位下句柄会被截断，
    #     且只有 WinDLL(..., use_last_error=True) 才能可靠读到 last error。
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateMutexW.restype = ctypes.c_void_p
    _k32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)
    h_mutex = _k32.CreateMutexW(None, False, MUTEX_NAME)
    if not h_mutex:
        return
    if ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS: 已有实例在跑，静默退出
        return

    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")

    # 装完不留包：新版本启动这一刻安装器已退出，是唯一能安全删掉安装包的窗口
    _cleanup_installed_setups()
    _cleanup_installed_setups_later(20.0)

    import pythoncom
    pythoncom.CoInitialize()

    # 后台模式会隐藏控制台，traceback 与 faulthandler 的 C 层崩溃栈原本全丢，
    # 统一重定向到 data/error.log 留证（不参与正常日志轮转）。
    _err_fp = None
    try:
        _err_fp = open(ERROR_LOG, "a", encoding="utf-8", buffering=1)
        sys.stderr = _err_fp
        sys.stdout = _err_fp
    except Exception:
        _err_fp = None

    import faulthandler
    faulthandler.enable(file=sys.stderr)  # access violation 时打印 C 层堆栈到 error.log

    # 声明 DPI 感知（必须在 Tk 初始化前）
    _enable_dpi_awareness()

    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    root.title("WeChatNotifierBG")

    # 预热渲染缓存：静态底图只画一次，避免首条消息额外承担字体加载/底图绘制开销
    try:
        _s = _get_scale(root)
        # 红包底图为固定毛玻璃（不抓屏），预热有效；
        # 普通弹窗底图的抓屏部分依赖实时画面不可缓存，但纯几何静态层
        # （阴影/柔光带/描边/裁形 mask）与屏幕无关，预热后首帧少花约 140ms
        _render_redpacket_bg(int(380 * _s), int(110 * _s), _s)
        _toast_static(int(380 * _s), int(110 * _s), _s)
        _load_font(True, _pt2px(12, _s) * _SS)
        _load_font(False, _pt2px(10, _s) * _SS)
        _load_font(False, _pt2px(9, _s) * _SS)
    except Exception:
        pass

    # ── 持久化去重记录：{会话: {"m": 消息文本, "u": 上轮未读数}} ──
    # 兼容旧格式（"时间标签|文本" 或 纯文本字符串）：只提取文本部分沿用，
    # 未读数标记为未知(None)，首轮不据此判定，因此不会吞掉升级瞬间的新消息。
    records = {}
    # 写盘节流：保存"上次已落盘"的原始文本，内容未变则不再写盘
    _last_saved = [""]

    # ── 落盘优化：紧凑序列化 + 延迟合并 + 原子替换 ──
    # 判重与弹窗全程只读内存 records，落盘仅是给下次启动留基线快照，
    # 因此可以把短时间内的多次变化合并成一次写，不影响任何弹窗时序。
    REC_SAVE_MIN_GAP = 5.0      # 变化后延迟多少秒落盘（合并窗口）
    _rec_pending = [None]       # 待落盘的序列化文本（None = 无待写）
    _rec_timer = [None]         # 延迟写盘的 after id

    def _flush_records(_=None):
        """把待写快照原子落盘。写失败只记诊断，绝不影响判重与弹窗。"""
        _rec_timer[0] = None
        buf = _rec_pending[0]
        if buf is None or buf == _last_saved[0]:
            _rec_pending[0] = None
            return
        try:
            tmp = RECORDS_FILE.with_name(RECORDS_FILE.name + ".tmp")
            tmp.write_text(buf, encoding="utf-8")
            os.replace(tmp, RECORDS_FILE)   # 原子替换：杜绝半截 JSON 导致的记录清空
            _last_saved[0] = buf
            _rec_pending[0] = None
        except Exception as e:
            _note_err("_flush_records", e)

    def _mark_records_dirty(buf):
        """记录新快照，并确保延迟窗口到期后必定落盘（不依赖下一轮轮询）。"""
        _rec_pending[0] = buf
        if _rec_timer[0] is None:
            try:
                _rec_timer[0] = root.after(int(REC_SAVE_MIN_GAP * 1000), _flush_records)
            except Exception as e:
                _note_err("_mark_records_dirty", e)

    if RECORDS_FILE.exists():
        try:
            _last_saved[0] = RECORDS_FILE.read_text(encoding="utf-8")
            _raw_records = json.loads(_last_saved[0])
            if isinstance(_raw_records, dict):
                for _k, _v in _raw_records.items():
                    if isinstance(_v, dict):
                        records[_k] = {"m": _v.get("m", ""), "u": _v.get("u", None)}
                    elif isinstance(_v, str):
                        records[_k] = {"m": _legacy_msg_text(_v), "u": None}
        except Exception as e:
            logd(f"[记录] chat-records.json 读取失败(按空记录继续): {e!r}")

    # 冷却机制已移除：旧版无冷却、按纯文本判重时从不漏消息，
    # 而 2 秒冷却会把落在窗口内的消息永久丢弃；新消息改由"文本变化 或 未读数增加"精确识别。

    empty_count = 0
    com_error_count = 0
    reset_cycle = 0
    MAX_EMPTY_BEFORE_RESET = 50
    MAX_COM_ERRORS = 5

    # ── 方案A 驱动源: 目录事件 → 去抖 → 扫描 ──
    _last_scan_ts  = [0.0]
    _burst_left    = [0]
    _backoff_until = [0.0]
    _watchers = []
    _db_storage = _find_db_storage()
    if _db_storage:
        for _sub in ("session", "message"):
            _d = _db_storage / _sub
            if _d.is_dir():
                _w = _FileWatcher(_d)
                _w.start()
                _watchers.append(_w)
        logd(f"[唤醒] 监听根目录 {_db_storage} ｜ 子目录 {[Path(w.path).name for w in _watchers]}")
    else:
        logd("[唤醒] 未找到 db_storage，退化为兜底定时扫描")

    def _consume_wake():
        """去抖: 最后一个事件距今 >= DEBOUNCE_SEC 才算一次有效唤醒"""
        with _wake_lock:
            ts = _wake_state["ts"]
            if ts <= 0 or time.time() - ts < DEBOUNCE_SEC:
                return False
            cnt = _wake_state["count"]
            sample = _wake_state["sample"]
            _wake_state["ts"] = 0.0
            _wake_state["count"] = 0
            _wake_state["sample"] = ""
        logd(f"[唤醒] 触发扫描（合并 {cnt} 次事件，样本 {sample}）")
        return True

    def _wait_next():
        """空闲等待: 有事件→扫; 事件后跟进 burst; 长时间无事件→兜底扫"""
        now = time.time()
        if now < _backoff_until[0]:
            root.after(int((_backoff_until[0] - now) * 1000) + 10, _wait_next)
            return
        if _consume_wake():
            _burst_left[0] = BURST_SCANS
            root.after(0, _poll)
            return
        if _burst_left[0] > 0:
            _burst_left[0] -= 1
            root.after(BURST_GAP_MS, _poll)
            return
        if now - _last_scan_ts[0] >= FALLBACK_SCAN_SEC:
            logd("[唤醒] 长时间无事件，执行兜底扫描")
            root.after(0, _poll)
            return
        root.after(IDLE_TICK_MS, _wait_next)

    def _check_exit():
        try:
            s = json.loads(SETTINGS_FILE.read_text(encoding="utf-8-sig"))
            if s.get("exit_requested"):
                s.pop("exit_requested", None)
                SETTINGS_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
                logd("[退出] 收到 exit_requested，注销后台进程")
                try:
                    _flush_records()    # 退出前兜底落盘，避免丢最后几秒的判重基准
                except Exception as e:
                    _note_err("_check_exit.flush", e)
                root.quit()
                return
        except Exception as e:
            logd(f"[退出] 检测失败(忽略): {e!r}")
        root.after(2000, _check_exit)   # 2000ms 足够，500ms 属无谓唤醒

    def _poll():
        nonlocal empty_count, records, com_error_count, reset_cycle

        # ── 窗口预检: FindWindowW ~0ms ──
        wechat_hwnd = _wechat_window_handle()
        if not wechat_hwnd:
            _last_scan_ts[0] = time.time()
            _burst_left[0] = 0
            root.after(NO_WECHAT_GAP_MS, _wait_next)   # 微信未运行: 低频探测，不空转
            return

        # ── v0.2.8: 抓到 weixin.exe 就判定 gate（后台线程，非阻塞）──
        # 值已是 1 则什么都不做；不为 1 才走修改流程。判定不影响本轮抓取节奏。
        _kick_uia_gate(wechat_hwnd)

        # 本轮结束后的调度方式: normal(等下一次文件事件) / immediate(立即重扫) / backoff(COM 退避)
        next_action = "normal"

        try:
            _scan_t0 = time.time()
            sessions = read_sessions(wechat_hwnd)
            _scan_cost = time.time() - _scan_t0
            # 慢轮观测：走缓存快路径时单轮约 0.4-0.6s，不产生日志；
            # 出现该日志即说明本轮走了完整深搜（首次建缓存 / UI 重建 / 缓存失效）。
            if _scan_cost >= 1.0:
                logd("[慢轮] read_sessions %.2fs | 缓存: %s"
                     % (_scan_cost, "命中" if _last_cache_hit else "未命中(完整深搜)"))
            if sessions is None:
                com_error_count += 1
                logd(f"[COM] 本轮无结果 ({com_error_count}/{MAX_COM_ERRORS})")
                if com_error_count >= MAX_COM_ERRORS:
                    reset_cycle += 1
                    reset_uia(f"连续 {com_error_count} 轮无结果，第 {reset_cycle} 次重置")
                    com_error_count = 0
                    if reset_cycle >= 3:
                        # 原为 time.sleep(5) 阻塞主线程（弹窗/退出检测全停），改非阻塞退避
                        next_action = "backoff"
                        logd(f"[COM] 连续 {reset_cycle} 次重置，退避 {RESET_BACKOFF_MS}ms 后重试")
                    else:
                        next_action = "immediate"
            elif not sessions:
                empty_count += 1
                if empty_count >= MAX_EMPTY_BEFORE_RESET:
                    reset_uia(f"连续 {empty_count} 轮会话列表为空")
                    empty_count = 0
            else:
                reset_cycle = 0
                empty_count = 0
                com_error_count = 0
                # ── v0.2.8: 控件树可用 = 判定层已生效；告知 gate 线程免去无谓扫描，
                # 并把「确实生效的地址」固化进缓存，下次启动零扫描 ──
                _kick_uia_gate(wechat_hwnd, tree_ready=True)
                _uia_gate_confirm(wechat_hwnd)
                for s in sessions:
                    user = s["user"]
                    msg = s["msg"]
                    cur_u = _unread_num(s["unread"])

                    # ── 新消息判定：文本变化 或 未读数增加（详见 _is_new_msg）──
                    is_new = _is_new_msg(records.get(user), msg, cur_u)

                    # 无论是否弹窗都刷新为最新状态，保证下一轮比较基准正确
                    records[user] = {"m": msg, "u": cur_u}

                    if not is_new:
                        continue
                    if user in BLACK_LIST:
                        continue

                    # ── 红包通道：消息含 "[微信红包]" 即弹红包样式 ──
                    # 完全解耦于抑制逻辑：不受未读数量限制、不受免打扰静默限制、无任何时间窗；
                    # 同文案红包靠"未读数增加"识别，重复内容同样不漏。
                    if _is_redpacket(msg):
                        un = s["unread"].replace("条未读", "")
                        title = f"{user}({un})" if un.isdigit() else user
                        try:
                            _show_redpacket_toast(root, title, msg)
                            log(f"红包弹窗: {title} -> {msg[:50]}")
                        except Exception as e:
                            logd(f"[弹窗] 红包弹窗失败: {e!r}")
                        continue

                    # ── 普通通道：免打扰会话静默；需有未读 ──
                    if "免打扰" in s.get("raw", ""):
                        continue
                    if not s["unread"]:
                        continue
                    un = s["unread"].replace("条未读", "")
                    title = f"{user}({un})" if un.isdigit() else user
                    body = msg[:50] + ("..." if len(msg) > 50 else "")
                    try:
                        _show_toast(root, title, body)
                        log(f"弹窗: {title} -> {body}")
                    except Exception as e:
                        logd(f"[弹窗] 普通弹窗失败: {e!r}")
                # 写盘节流：内容与上次落盘相同则跳过；有变化只打脏标记，
                # 由 _flush_records 合并写盘（紧凑格式，体积约为 indent=2 的一半）
                _buf = json.dumps(records, ensure_ascii=False, separators=(",", ":"))
                if _buf != _last_saved[0]:
                    _mark_records_dirty(_buf)
        except Exception as e:
            logd(f"[_poll] 未捕获异常: {e!r}")

        _last_scan_ts[0] = time.time()
        if next_action == "backoff":
            # COM 连续重置后的非阻塞退避（不再 time.sleep 卡死主线程）
            _backoff_until[0] = time.time() + RESET_BACKOFF_MS / 1000.0
        root.after(0, _poll if next_action == "immediate" else _wait_next)

    # ── 托盘图标 + 全局热键：由后台进程持有（独立线程，自带 Win32 消息循环）──
    try:
        _patch_settings(exit_requested=False, panel_quit=False)
    except Exception as e:
        _note_err("run_background.reset_flags", e)

    # ── 修复⑦：单进程模式下，控制面板跑在本进程的 Tk 主循环里 ──
    #   面板按需创建（首次唤出时才建），懒加载可避免开机自启时白白渲染一整块面板。
    #   点面板「×」→ hide()，本进程继续监听；点「退出通知器」→ _quit_all 走 exit_cb，
    #   注销托盘 + 置退出标记 + root.quit()，与旧双进程的操作语义完全一致。
    _panel_host = [None]

    def _exit_from_panel():
        """面板「退出通知器」在单进程下的收尾：真正结束整个通知器。"""
        log("[面板] 退出通知器（单进程，彻底退出）")
        try:
            tray.stop()
        except Exception as e:
            _note_err("run_background.exit_from_panel.tray", e)
        try:
            _patch_settings(exit_requested=True, panel_quit=True)
        except Exception as e:
            _note_err("run_background.exit_from_panel.flag", e)
        try:
            root.quit()
        except Exception as e:
            _note_err("run_background.exit_from_panel.quit", e)

    def _ensure_panel(show=True):
        """确保内嵌面板已创建；show=True 时一并唤出。返回面板对象或 None。"""
        p = _panel_host[0]
        if p is None:
            try:
                p = _ControlPanel(root, embedded=True, exit_cb=_exit_from_panel)
                _panel_host[0] = p
                log("[面板] 已创建内嵌面板（单进程）")
            except Exception as e:
                _note_err("run_background.ensure_panel", e)
                return None
        if show:
            try:
                p.show()
            except Exception as e:
                _note_err("run_background.ensure_panel.show", e)
        return p

    def _watch_panel_flag():
        """面板还没创建时由后台代收 wake_panel（面板已存在时由 _poll_flags 自己处理）。"""
        try:
            if _panel_host[0] is None and load_settings().get("wake_panel"):
                _patch_settings(wake_panel=False)
                _ensure_panel()
        except Exception as e:
            _note_err("run_background.watch_panel_flag", e)
        try:
            root.after(300, _watch_panel_flag)
        except Exception:
            pass

    tray = _TrayIcon()
    tray.start()

    def _on_tray_event():
        try:
            while True:
                act = tray.events.get_nowait()
                if act == "open_panel":
                    log("[托盘] 打开控制面板")
                    if PANEL_SINGLE_PROCESS:
                        _ensure_panel()          # 修复⑦：内嵌面板就地创建/唤出
                    else:
                        launch_panel()
                elif act == "exit":
                    log("[托盘] 退出通知器")
                    try:
                        _patch_settings(exit_requested=True, panel_quit=True)
                    except Exception as e:
                        _note_err("_on_tray_event.exit", e)
                    try:
                        tray.stop()
                    except Exception:
                        pass
                    root.quit()
                    return
        except Exception:
            pass
        try:
            root.after(200, _on_tray_event)
        except Exception:
            pass

    root.after(200, _on_tray_event)
    if PANEL_SINGLE_PROCESS:
        root.after(300, _watch_panel_flag)      # 修复⑦：面板未建时由后台代收唤醒标记

    root.after(0, _poll)        # 首轮立即扫描，建立基线
    root.after(500, _check_exit)

    if PANEL_SINGLE_PROCESS and show_panel:
        _ensure_panel()                          # 双击启动 → 直接把面板亮出来

    if hwnd_console:
        ctypes.windll.user32.ShowWindow(hwnd_console, 0)

    root.mainloop()

    # ── 退出收尾 ──
    # 顺序讲究：先做「必须生效」且不会阻塞的动作（注销托盘、通知面板关闭、
    # 清理 PID 文件），再给记录落盘一个有限时间窗；UIA/COM 反初始化与 Tk 销毁
    # 在后台进程里可能长时间阻塞（实测会留下不响应任何设置的残留进程），
    # 因此最后用 os._exit 直接确定性终止，配合看门狗兜住任何意外卡顿。
    threading.Timer(5.0, lambda: os._exit(0)).start()

    try:
        tray.stop()                  # 置停止标志，托盘线程自行注销图标并退出
        log("[退出] 托盘已停止")
    except Exception as e:
        _note_err("run_background.tray_stop", e)

    try:
        _patch_settings(panel_quit=True, exit_requested=False)
        log("[退出] 已通知面板关闭")
    except Exception as e:
        _note_err("run_background.panel_quit", e)

    # 目录监听线程阻塞在 ReadDirectoryChangesW 里，跨线程 CloseHandle 会一直
    # 等到该调用返回才返回（实测把退出卡死），所以这里只置停止标志：线程是
    # daemon，随后 os._exit 直接带走进程。
    for _w in _watchers:
        try:
            _w.alive = False
        except Exception:
            pass

    try:
        if PID_FILE.exists():
            PID_FILE.unlink()
        log("[退出] PID 文件已清理")
    except Exception as e:
        _note_err("run_background.unlink_pid", e)

    def _flush_bounded():
        try:
            _flush_records()
        except Exception as e:
            _note_err("run_background.final_flush", e)

    try:
        _ft = threading.Thread(target=_flush_bounded, name="final-flush", daemon=True)
        _ft.start()
        _ft.join(1.5)                # 最多等 1.5s，落不完也不拖住退出
    except Exception as e:
        _note_err("run_background.flush_start", e)

    log("[退出] 后台进程结束")
    os._exit(0)


# ══════════════════════════════════════════════════════════════════
#                    启动后台子进程
# ══════════════════════════════════════════════════════════════════
def _pid_alive(pid):
    """判断 PID 对应的通知器进程是否仍在运行。

    仅用 OpenProcess(SYNCHRONIZE) 判断，在进程已退出但内核对象尚未回收
    （僵尸进程）时仍会返回有效句柄，从而把陈旧 PID 误判为"存活"，阻塞新的
    后台进程启动。因此这里用 WaitForSingleObject 判断句柄是否已 signaled，
    并校验可执行文件名，避免 PID 被其他进程复用造成误判。
    """
    if not pid or pid <= 0:
        return False
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.WaitForSingleObject.restype = ctypes.c_uint32
        k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.QueryFullProcessImageNameW.restype = ctypes.c_int
        k32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p,
            ctypes.POINTER(ctypes.c_ulong),
        ]

        SYNCHRONIZE = 0x00100000
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        WAIT_TIMEOUT = 0x00000102

        h = k32.OpenProcess(SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return False
        try:
            if k32.WaitForSingleObject(h, 0) != WAIT_TIMEOUT:
                return False  # 已退出（含僵尸）
            buf = ctypes.create_unicode_buffer(1024)
            size = ctypes.c_ulong(1024)
            if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return False  # 无法确认镜像名，按"非本程序"处理（宁可重启也不静默失效）
            name = os.path.basename(buf.value).lower()
            if name.startswith("wechatnotifier"):
                return True
            # 源码模式：进程镜像名是 python.exe / pythonw.exe，靠 PID 文件 + 存活判定
            return name.startswith("python")
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


def launch_background(show_panel=False):
    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text(encoding="utf-8").strip())
            if _pid_alive(old_pid):
                return False
        except Exception as e:
            _note_err("launch_background.read_pid", e)

    if getattr(sys, "frozen", False):
        exe = sys.executable
    else:
        exe = sys.executable.replace("python.exe", "pythonw.exe")

    args = [exe, "--background"]
    if show_panel:
        args.append("--show-panel")          # 修复⑦：单进程下由后台自己把面板亮出来
    if not getattr(sys, "frozen", False):
        args = [exe, str(Path(__file__).resolve()), "--background"]
        if show_panel:
            args.append("--show-panel")

    # ── 关键修复（问题①）──
    # 原实现用 CREATE_NO_WINDOW：它只是"不显示窗口"，子进程仍挂在父进程的
    # 控制台会话上，关闭控制台窗口时 Windows 会向同一控制台的进程广播
    # CTRL_CLOSE_EVENT，导致后台监听被连带杀死。
    # 现改为 DETACHED_PROCESS（不继承父控制台）+ CREATE_NEW_PROCESS_GROUP，
    # 并附加 CREATE_BREAKAWAY_FROM_JOB 以脱离父进程所属的 Job Object，
    # 从而关闭控制台窗口后后台仍可继续运行。
    DETACHED_PROCESS          = 0x00000008
    CREATE_NEW_PROCESS_GROUP  = 0x00000200
    CREATE_BREAKAWAY_FROM_JOB = 0x01000000

    def _spawn(flags):
        return subprocess.Popen(
            args,
            creationflags=flags,
            startupinfo=_hidden_si(),          # 修复⑦：开机自启/后台拉起不闪黑框
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    try:
        try:
            _spawn(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB)
        except OSError:
            # 父 Job Object 未开启 breakaway 权限时降级重试（仍脱离控制台）
            _spawn(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP)
    except Exception as e:
        return False

    # Wait for background worker to write its PID, then clean up any stray bootloader process
    for _ in range(30):  # max 3 seconds
        time.sleep(0.1)
        if PID_FILE.exists():
            try:
                bg_pid = int(PID_FILE.read_text(encoding="utf-8").strip())
                if bg_pid != os.getpid():
                    _cleanup_stray_processes(bg_pid)
                break
            except Exception as e:
                _note_err("launch_background.wait_pid", e)

    return True


def _cleanup_stray_processes(keep_pid):
    """Terminate PyInstaller bootloader processes that aren't the console or background worker."""
    # 源码模式（python.exe 运行）下镜像名相同，按名清理会误杀用户其它 Python 进程，
    # 直接跳过；该清理只为打包后的 PyInstaller 引导进程服务。
    if not getattr(sys, "frozen", False):
        return
    current_pid = os.getpid()
    exe_name = Path(sys.executable).name
    try:
        result = _hidden_run(
            ["tasklist", "/FI", f"IMAGENAME eq {exe_name}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, timeout=5,
            encoding="mbcs", errors="replace",
        )
        for line in result.stdout.strip().split("\n"):
            parts = line.replace('"', "").split(",")
            if len(parts) >= 2:
                try:
                    pid = int(parts[1].strip())
                    if pid not in (current_pid, keep_pid):
                        ctypes.windll.kernel32.TerminateProcess(
                            ctypes.windll.kernel32.OpenProcess(1, False, pid), 0
                        )
                except (ValueError, OSError):
                    pass
    except Exception as e:
        _note_err("_cleanup_stray_processes", e)




# ══════════════════════════════════════════════════════════════════
#                          主入口
# ══════════════════════════════════════════════════════════════════
def run_demo_toast():
    """调试入口（--demo-toast）：直接弹出演示弹窗，用于核对渲染效果。"""
    _enable_dpi_awareness()
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    root.title("WeChatNotifierDemo")
    root.after(300, lambda: _show_redpacket_toast(
        root, "无畏契约", "精灵:[微信红包]恭喜发财大吉大利"))
    root.after(1200, lambda: _show_toast(
        root, "文件传输助手", "这是一条普通消息弹窗测试"))
    # 演示窗口存活 = 停留时长 + 余量（不再硬编码 15s，便于核对时长设置是否生效）
    root.after(max(6000, get_duration_ms() + 3000), root.destroy)
    root.mainloop()


def run_gate_status():
    """诊断入口（--gate-status）：只读打印 gate 判定结果，一个字节都不写。"""
    _enable_dpi_awareness()
    hwnd = _wechat_window_handle()
    if not hwnd:
        print("  微信未运行：找不到 weixin.exe 主窗口")
        return 2
    pid = _wechat_pid_of(hwnd)
    print("  通知器版本    : %s" % ver_text())
    print("  微信 PID      : %d" % pid)
    try:
        import wechat_uia as U
    except Exception as e:
        print("  wechat_uia 模块不可用: %r" % e)
        return 3
    mod = U.weixin_dll(pid)
    if not mod:
        print("  读不到 Weixin.dll 模块基址（权限不足？不要用管理员身份运行）")
        return 4
    print("  Weixin.dll    : %s" % mod[1])
    print("  模块基址      : 0x%X" % mod[0])
    print("  ---- 以下为只读判定，不修改任何字节 ----")
    res = U.check_and_activate(pid, logger=lambda m: print("  " + m), dry_run=True)
    print("  判定状态      : %s" % res.get("state"))
    print("  gate 当前值   : %s" % res.get("value"))
    print("  命中 RVA      : %s" % (("0x%X" % res["rva"]) if res.get("rva") else "—"))
    print("  结论          : %s" % res.get("msg"))
    if res.get("state") == U.ST_ALREADY:
        print("  -> 值为 1：通知器启动时会跳过修改，直接走原有抓取流程")
    elif res.get("state") == U.ST_READONLY:
        print("  -> 值不为 1：通知器启动时会先把该字节写成 1，再走原有抓取流程")
    else:
        print("  -> 判定未生效，通知器会照常抓取，只是拿不到这层保险")
    return 0


def main():
    """入口：默认纯 GUI（不再进控制台菜单）；诊断入口保留，需显式传参。"""
    argv = sys.argv[1:]
    if "--gate-status" in argv:
        _attach_parent_console()      # 修复⑥：GUI 子系统需手动挂回终端才能打印
    _guard_stdio()

    # ── 诊断入口（保留可用，不参与默认启动流程）──
    if "--background" in argv:
        run_background("--show-panel" in argv)   # 修复⑦：单进程下可选同时亮出面板
        return
    if "--prerender" in argv:
        i = argv.index("--prerender")
        out_dir = None
        if len(argv) > i + 1 and not argv[i + 1].startswith("-"):
            out_dir = argv[i + 1]
        _made, _bad = run_prerender(out_dir)
        sys.exit(1 if _bad else 0)
    if "--demo-toast" in argv:
        run_demo_toast()
        return
    if "--gate-status" in argv:
        sys.exit(run_gate_status())
    if "--panel" in argv:
        if PANEL_SINGLE_PROCESS:
            # 修复⑦：单进程模式没有独立面板进程，等价于「确保后台在跑 + 唤出面板」
            if _bg_alive():
                launch_panel()
            else:
                launch_background(show_panel=True)
            return
        run_panel()
        return

    # ── 无参数启动 = 双击 exe：确保后台在跑，然后打开面板 ──
    if getattr(sys, "frozen", False):
        try:
            ctypes.windll.kernel32.SetConsoleTitleW("WeChatNotifier " + ver_text())
        except Exception:
            pass
    if _bg_alive():
        log("[启动] 后台已在运行，直接打开面板")
        launch_panel()
        return
    if launch_background(show_panel=PANEL_SINGLE_PROCESS):
        for _ in range(60):                 # 最多等 6 秒，等后台把 PID 落盘
            if _bg_alive():
                break
            time.sleep(0.1)
    if _bg_alive():
        if PANEL_SINGLE_PROCESS:
            # 单进程：面板由后台进程自己创建并亮出，本启动进程到此为止
            log("[启动] 单进程模式：后台已接管面板，启动器退出")
            return
        launch_panel()
    else:
        log("[启动] 后台未能拉起，本进程直接接管监听")
        run_background(show_panel=PANEL_SINGLE_PROCESS)


if __name__ == "__main__":
    main()
