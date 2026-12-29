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
import os, sys, re, json, math, time, traceback, ctypes, subprocess, threading, shutil, colorsys
from pathlib import Path
from datetime import datetime

# 网络：一律走系统自带 winhttp.dll（见 winhttp_get.py），
# 不再 import urllib.request —— 这样包里可以不收 _ssl/_hashlib/libssl-3.dll/
# libcrypto-3.dll（合计约 5.93MB），代价只是更新检查这一处改调用方式。
import winhttp_get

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

# ── v0.3.5：微信自身自启项的备份（开关关闭 / 卸载时原样回写）──
#   WX_AS_BAK  ：清单文本，一行一条 Run|HIVE|名称|命令|类型 / Startup|原完整路径 / Task|任务名
#   WX_AS_BAK_D：启动文件夹 .lnk/.url 原件存放目录
WX_AS_BAK     = DATA_DIR / "wechat_autostart_backup.txt"
WX_AS_BAK_D   = DATA_DIR / "wechat_autostart_backup_files"

# ── 常量 ──
# 版本号单一真源：本地测试统一用 betaN 命名（beta1、beta2…），
# 正式发版才改回 0.3.x 数字段。beta 标签不进 exe 版本资源（见 _is_beta_tag）。
VERSION = "0.4.1"
GITHUB_URL   = "https://github.com/balababa1/WeChatNotifier"
UPDATE_PAGE  = "https://pan.quark.cn/s/14de3441a9de"
# 远端版本清单（按序尝试，前一个连不上/超时/内容不合法才试下一个）：
#   1) Gitee 仓库根 version.json 原始文件（国内可达性最好，直出 JSON 原文）
#   2) GitHub contents API（海外链路兜底，走 base64 content 解码）
# 两处 version.json 同源同结构（Gitee raw/main 与 GitHub contents 解码后 sha256 一致），
# 故解析逻辑完全复用，不需要为 Gitee 单写一套。
# 地址选型实测（src 运行、6s 超时）：
#   https://gitee.com/bulibenben/WeChatNotifier/raw/master/version.json → 404（默认分支是 main）
#   https://gitee.com/bulibenben/WeChatNotifier/raw/main/version.json   → 200，≈316ms，589B
#   https://gitee.com/api/v5/repos/bulibenben/WeChatNotifier/contents/version.json → 200，≈165ms，
#       但返回 base64 包一层（还要 1365B），且 ref=master 会返回空数组 []，不如 raw 直出稳。
GITEE_VER_URL = "https://gitee.com/bulibenben/WeChatNotifier/raw/main/version.json"
GITHUB_VER_URL = ("https://api.github.com/repos/balababa1/WeChatNotifier"
                  "/contents/version.json")
UPDATE_VER_URLS = (GITEE_VER_URL, GITHUB_VER_URL)
BLACK_LIST   = {"服务号", "公众号", "文件传输助手", "折叠的聊天", "服务通知", "微信团队"}
TIME_WORDS   = {"昨天", "今天", "上午", "下午", "刚刚"}

DEFAULT_SHORTCUT = "Ctrl+Alt+W"

MUTEX_NAME = "Global\\WeChatNotifier_BG_v4"
RESET_BACKOFF_MS = 30000   # 连续多次 COM 重置后的非阻塞退避间隔
PID_FILE = DATA_DIR / "bg_pid.txt"

# ══ 纯 GUI 版常量：设置默认值 / 面板 / 托盘 / 热键 ══
DUR_DEFAULT       = 6                        # 弹窗停留秒数默认值（beta8：5 → 6）
DUR_MIN, DUR_MAX  = 1, 60                    # 停留秒数合法区间
PANEL_W, PANEL_H  = 440, 532                 # 控制面板逻辑尺寸（×DPI）；v0.3.5-beta2：删「显示微信窗口」行后 572 → 532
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

# ── 方案 F：关闭面板后延迟释放工作集 ──
_trim_pending = False  # 同一时刻最多一个待执行的裁剪定时器


def _trim_set_workingset():
    """异步裁剪当前进程工作集（方案 F）。

    SetProcessWorkingSetSizeEx(GetCurrentProcess(), -1, -1, 0) 会把工作集整页
    换出，隐藏面板后常驻内存立即回落。必须显式声明 argtypes / restype：默认
    c_int 会把 64 位句柄截断、并把没传的 dwFlags 变成未定义的垃圾值，调用直
    接失败（GetLastError = 87 ERROR_INVALID_PARAMETER），裁剪等于没做。
    """
    global _trim_pending
    try:
        _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _k32.GetCurrentProcess.restype = ctypes.c_void_p
        _k32.GetCurrentProcess.argtypes = ()
        _k32.SetProcessWorkingSetSizeEx.restype = ctypes.c_int
        _k32.SetProcessWorkingSetSizeEx.argtypes = (ctypes.c_void_p, ctypes.c_size_t,
                                                    ctypes.c_size_t, ctypes.c_uint32)
        _k32.SetProcessWorkingSetSize.restype = ctypes.c_int
        _k32.SetProcessWorkingSetSize.argtypes = (ctypes.c_void_p, ctypes.c_size_t,
                                                  ctypes.c_size_t)
        _empty = ctypes.c_size_t(-1).value      # (SIZE_T)-1 = 整页换出
        _h = ctypes.c_void_p(_k32.GetCurrentProcess())
        if not _k32.SetProcessWorkingSetSizeEx(_h, _empty, _empty, 0):
            _k32.SetProcessWorkingSetSize(_h, _empty, _empty)   # 老系统兜底
    except Exception:
        pass
    finally:
        _trim_pending = False


TRAY_WIN_CLASS    = "WeChatNotifierTrayWnd"  # 托盘回调用的隐藏窗口类名
TRAY_WIN_TITLE    = "WeChatNotifierTray"
TRAY_ICO_NAME     = "wechat_new.ico"         # v0.3.0 修复④：托盘图标改用该成品 ico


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


# ── error.log 噪音分级 ──
# 原则：error.log 只回答一个问题 ——「提醒功能是不是坏了」。
#   会记：微信窗口/句柄/UIA 通道异常、弹窗自身构造失败、面板与定位核心步骤失败。
#   不记：托盘、面板美化动画、开机自启与自动登录的注册表写入、更新与联网、
#         退出清理与缓存落盘、日志系统自身 —— 这些失败只造成局部降级，
#         且会在无权限/断网/关机的正常场景下稳定复现，属于「永远会响的假警报」。
# 用前缀黑名单而非白名单：将来新增的 _note_err 默认仍会记录，
# 宁可多记一条未知错误，也不能因为名单不全把真故障一起吞掉。
_ERR_SILENT_PREFIX = (
    # 更新与联网：离线、被墙、本地防火墙拦截都会稳定产生
    "_fetch_remote_version", "_check_update", "_download_installer",
    "_UpdateDialog", "_UpdateProgressDialog", "_start_update",
    "_spawn_updater_installer", "_cleanup_installed_setups", "_update_temp_dir",
    "_open_url", "local_version", "ver_text", "_file_version",
    # 日志与配置自身：写日志失败再记日志只会自我放大，无信息增量
    "_write_log", "_rotate_log", "logd", "log", "_app_dir_log_path",
    "_backup_settings", "load_settings", "_save_db_cache", "_load_db_cache",
    "_find_db_storage.",          # 仅缓存读写子项，定位本体仍记录
    # 开机自启 / 微信自动登录：权限不足或微信自更新后必然失败，不影响弹窗
    "disable_wechat_selfstart", "restore_wechat_selfstart",
    "set_auto_start", "get_auto_start", "heal_auto_start",
    "set_wechat_autologin", "get_wechat_autologin", "heal_wechat_autologin",
    "_backup_wechat_selfstart", "_clean_registry_auto_start",
    "_drop_legacy_vbs", "_drop_wx_login_run_key",
    "main.restore_autostart", "main.wxlogin",
    # 托盘图标：Explorer 重启、图标资源缺失时常见
    "_TrayIcon", "_tray_ico_path",
    # 控制面板与提示气泡：纯 UI 辅助，面板坏了不影响来消息弹窗
    "_ControlPanel.", "hint.on_click.",
    # 分层窗口 / GDI / 进程枚举等底层辅助调用
    "_layer_hwnds", "_layer_set_image", "_tag_window",
    "_panel_scale", "_get_scale", "_hidden_si", "_attach_parent_console",
    "_boost_timer_resolution", "_panel_mutex_acquire", "_pid_alive",
    "_process_image_path", "_cleanup_stray_processes", "_task_exists",
    "_task_xml_text", "_vbs_points_to", "_activate_wechat_focus", "_wake_existing_panel",
    # 读不到会话 / 后台流程的收尾动作
    "read_sessions", "run_background", "run_prerender", "_check_exit", "_flush_records",
    "_mark_records_dirty", "_on_tray_event", "main.hint_flag",
)


def _note_err(where, exc=None):
    """异常可见化：把原本被静默吞掉的异常追加写入 data/error.log。

    仅在异常真正发生时调用，正常路径零开销；写日志自身再失败则彻底放弃，
    绝不让"记录异常"变成新的异常源。单文件超 _ERR_MAX_SIZE 轮转为 .1。
    where 命中 _ERR_SILENT_PREFIX 的已知降级项直接丢弃，不落盘。
    """
    try:
        if str(where).startswith(_ERR_SILENT_PREFIX):
            return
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

# ── 落盘白名单 ──
# v0.3.5c：debug.log 整条通路停用 —— 用户只要「出问题时能查」，不需要行为流水。
#   ① 弹窗成功不再记录（原先记消息正文，既有隐私成本又纯属流水）；
#   ② 弹窗失败改走 _note_err 落 error.log（那是真正的功能不可用事件）；
#   ③ [定位] 的完整探测过程只留内存 _db_probe_report，不再落盘（v0.3.10 起 diag.log 停用）；
#   ④ 保留常量而不删函数：169 处调用点无需改动，以后要临时恢复某类记录，
#      往里加前缀即可；空前缀下 startswith(()) 恒为 False，等价于全部丢弃。
_LOG_KEEP_PREFIX = ()


def log(msg):
    """写入 data/debug.log：v0.3.5c 起白名单为空，所有调用静默丢弃。"""
    try:
        s = str(msg)
        if not s.lstrip().startswith(_LOG_KEEP_PREFIX):
            return
        _rotate_log()
        _write_log(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {s}")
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
    "shortcut": DEFAULT_SHORTCUT,      # 旧版遗留字段：仅兼容旧 settings.json，程序不再使用
    "auto_start": False,
    "duration_sec": DUR_DEFAULT,       # 弹窗停留秒数（整数，默认 5）
    "hide_tray": False,                # 隐藏托盘图标（布尔，默认 False）
    # v0.3.5b：「请勿关闭微信窗口」常驻提醒是否已被用户点击关掉（True = 以后不再弹）
    "hint_shown": False,
    # v0.3.5c：上一次定位到的 db_storage（程序自动维护，手写无效，别动它）
    #   {"path": "...\\db_storage", "ts": 定位时刻, "wal": 定位时库内 WAL 最新 mtime}
    "db_storage_cache": {},
    # v0.3.5beta1：界面主题（dark / light），面板底栏的分段控件直接写这里
    "theme": "dark",
    # beta14：自定义弹窗底色（用户点取色窗选的）：{"toast": [r,g,b], "toast_a": int}
    #   只允许这两个键；panel / panel_a 属于老版本脏数据，读入即清洗丢弃。
    #   留空 {} = 弹窗也整套跟随 dark / light
    "theme_custom": {},
}


# ── v0.3.5a：settings.json 被外部编辑器写坏时的保护 ────────────────────
# 事故复盘：用户用记事本手写 "wechat_db_root": "D:\微信\xwechat_files"，
# JSON 里 \微 / \x 都不是合法转义 → 整份解析失败。旧代码把失败当「空配置」，
# 随后启动时的 _patch_settings(exit_requested=False, panel_quit=False) 以空 dict
# 为基线写回，把整份配置（含用户刚写的那一行）抹成两行布尔值。
# 现在的原则：解析失败绝不返回空基线参与写盘；尽量把非法反斜杠修好并原样保留。
_SETTINGS_BROKEN = [False]     # 磁盘上的 settings.json 当前处于「解析失败」状态
_SETTINGS_MEM = {}             # 解析失败期间的内存兜底（不落盘，避免二次破坏）
_JSON_ESC = set('"\\/bfnrtu"')


def _repair_json_backslashes(text):
    """把字符串里非法的 JSON 反斜杠转义补成字面反斜杠（Windows 路径的常见手误）。

    只在双引号内部动手，字符串外的内容原样保留；返回 (修复后文本, 是否改动过)。
    """
    out = []
    changed = False
    i = 0
    n = len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if not in_str:
            if ch == '"':
                in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "\\":
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt and nxt in _JSON_ESC:
                out.append(ch)
                out.append(nxt)
                i += 2
                continue
            out.append("\\\\")       # 非法转义 → 当字面反斜杠
            changed = True
            i += 1
            continue
        if ch == '"':
            in_str = False
        out.append(ch)
        i += 1
    return "".join(out), changed


def _strip_trailing_commas(text):
    """去掉对象/数组末尾多余逗号（记事本手写第二个高频错误）。"""
    fixed, n = re.subn(r",(\s*[}\]])", r"\1", text)
    return fixed, n > 0


# 记事本手写路径的第三种坑：\t \n \b \f \r 在 JSON 里是**合法**转义，
# 解析器不会报错，直接把「反斜杠+字母」吃成一个控制字符。
# 于是 "D:\temp\xwechat_files" 读出来变成 "D:<TAB>emp\xwechat_files"，
# 路径静默变样——比报错更难查。这里把控制字符还原回字面反斜杠。
_CTRL_TO_ESC = {"\x08": "\\b", "\x09": "\\t", "\x0a": "\\n", "\x0c": "\\f", "\x0d": "\\r"}


def _restore_ctrl_path(s):
    """若字符串里出现由合法转义吃掉产生的控制字符，且还原后是合法 Windows 路径，则还原。"""
    if not isinstance(s, str) or not any(c in s for c in _CTRL_TO_ESC):
        return s
    t = "".join(_CTRL_TO_ESC.get(c, c) for c in s)
    if re.match(r"^[A-Za-z]:[\\/]", t) or t.startswith("\\\\"):
        return t
    return s


def _fix_ctrl_paths(obj):
    """递归把 dict/list 里的路径字符串做控制字符还原（只动明确像路径的值）。"""
    if isinstance(obj, dict):
        return {k: _fix_ctrl_paths(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_fix_ctrl_paths(v) for v in obj]
    return _restore_ctrl_path(obj)


def _parse_settings_text(text):
    """三段解析：原样 → 修非法反斜杠 → 再修尾随逗号。返回 (dict 或 None, 是否修过)。"""
    for step in range(3):
        cur = text
        repaired = False
        if step >= 1:
            cur, c1 = _repair_json_backslashes(text)
            repaired = repaired or c1
        if step >= 2:
            cur, c2 = _strip_trailing_commas(cur)
            repaired = repaired or c2
        try:
            obj = json.loads(cur)
        except Exception:
            continue
        if isinstance(obj, dict):
            return _fix_ctrl_paths(obj), repaired
        return None, repaired
    return None, False


def _backup_settings(tag):
    """把当前 settings.json 原文另存一份（repair/broken）。同秒已备份则跳过。"""
    try:
        if not SETTINGS_FILE.exists():
            return ""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dst = SETTINGS_FILE.with_name(f"settings.json.{tag}-{stamp}.bak")
        if not dst.exists():
            shutil.copy2(str(SETTINGS_FILE), str(dst))
        return str(dst)
    except Exception as e:
        _note_err("_backup_settings", e)
        return ""


# ── 配置读写并发保护：全共享读句柄（含 FILE_SHARE_DELETE）+ 写端短锁 ──
_SETTINGS_SAVE_LOCK = threading.RLock()
_SETTINGS_PATCH_LOCK = threading.RLock()
_SETTINGS_POLL_LOCK = threading.Lock()
_SETTINGS_POLL_CACHE = {"full": None, "raw": None}

_SETTINGS_K32 = ctypes.WinDLL("kernel32", use_last_error=True)
_SETTINGS_K32.CreateFileW.restype = ctypes.c_void_p
_SETTINGS_K32.CreateFileW.argtypes = [
    ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
]
_SETTINGS_K32.ReadFile.restype = ctypes.c_int
_SETTINGS_K32.ReadFile.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p,
]
_SETTINGS_K32.CloseHandle.restype = ctypes.c_int
_SETTINGS_K32.CloseHandle.argtypes = [ctypes.c_void_p]


def _read_text_shared(path):
    """带 FILE_SHARE_READ|WRITE|DELETE(=7) 读取 settings.json。
    读句柄存在期间绝不阻挡本进程或外部进程的 os.replace；返回 utf-8-sig 文本。"""
    h = _SETTINGS_K32.CreateFileW(str(path), 0x80000000, 7, None, 3, 0x80, None)
    invalid = ctypes.c_void_p(-1).value
    if not h or h == invalid:
        raise OSError(ctypes.get_last_error(), "CreateFileW failed")
    buf = ctypes.create_string_buffer(65536)
    chunks = []
    try:
        while True:
            nread = ctypes.c_uint32(0)
            if not _SETTINGS_K32.ReadFile(h, buf, 65536, ctypes.byref(nread), None):
                raise OSError(ctypes.get_last_error(), "ReadFile failed")
            if nread.value == 0:
                break
            chunks.append(buf.raw[:nread.value])
    finally:
        _SETTINGS_K32.CloseHandle(h)
    return b"".join(chunks).decode("utf-8-sig")


def _load_settings_polled(raw=False):
    """仅供 _poll_flags / _check_exit / _TrayIcon._sync 三处周期轮询使用：
    先用 os.stat 比对 (mtime_ns, size)，未变直接返回缓存浅拷贝（不打开文件、不解析 JSON）；
    有变化则调原 load_settings / load_settings_raw 真读（含原修复/备份分支）。
    轮询间隔保持原值，外部进程写入后下一次轮询即可发现；返回独立浅拷贝供调用方 pop。"""
    key = "raw" if raw else "full"
    with _SETTINGS_POLL_LOCK:
        try:
            st = os.stat(str(SETTINGS_FILE))
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = None
        ent = _SETTINGS_POLL_CACHE.get(key)
        if sig is not None and ent is not None and ent[0] == sig:
            return dict(ent[1])
    fresh = load_settings_raw() if raw else load_settings()
    # 缓存键必须取「读之前」拍下的 sig。若在这里改用读完之后再 stat 得到的快照，
    # 一旦读取期间文件被 os.replace 换掉，手里的旧内容就会被贴上新的 (mtime, size)，
    # 之后每轮轮询都会命中这条陈旧缓存，外部写入的 panel_wake / exit_requested
    # 会被静默吞掉且不能自愈。用读前 sig 则读取期间被改写必然导致下轮 miss 重读。
    # sig 为 None（stat 失败、文件尚不存在）时不写缓存，避免文件重建后沿用空结果。
    if sig is not None:
        with _SETTINGS_POLL_LOCK:
            _SETTINGS_POLL_CACHE[key] = (sig, dict(fresh))
    return dict(fresh)


def load_settings():
    """读配置；缺失字段补默认值（兼容旧版只有 shortcut/auto_start 的文件）。"""
    data = {}
    if SETTINGS_FILE.exists():
        try:
            text = _read_text_shared(SETTINGS_FILE)
        except Exception as e:
            _note_err("load_settings.read", e)
            text = None
        if text is not None:
            obj, repaired = _parse_settings_text(text)
            if obj is not None:
                data = obj
                _SETTINGS_BROKEN[0] = False
                if repaired:
                    # 用户手写的单反斜杠路径 → 修成合法 JSON 后立刻原样写回，
                    # 只补转义、不增删任何字段。
                    try:
                        _backup_settings("repair")
                        save_settings(data)
                        log("[配置] settings.json 含非法转义，已自动修复并备份原文")
                    except Exception as e:
                        _note_err("load_settings.repair_write", e)
            else:
                _SETTINGS_BROKEN[0] = True
    merged = dict(_SETTINGS_DEFAULTS)
    if _SETTINGS_BROKEN[0]:
        merged.update(_SETTINGS_MEM)
    merged.update(data)
    return merged


def save_settings(s):
    """原子写：先写 .tmp 再 os.replace，避免面板/后台同时写出现半截 JSON。
    进程内读端已改用带 FILE_SHARE_DELETE 的共享句柄，不再阻挡 os.replace；
    _SETTINGS_SAVE_LOCK 只串行化同一 .tmp 的「写入 + 替换」成对操作，
    重试 sleep 放在锁外；缩短为 5×30ms（原版 20×50ms 最坏约 1s sleep 的 1/8），兜底直写也在锁内。
    """
    body = json.dumps(s, ensure_ascii=False, indent=2)
    tmp = SETTINGS_FILE.with_suffix(".json.tmp")
    last = None
    for attempt in range(5):
        try:
            with _SETTINGS_SAVE_LOCK:
                tmp.write_text(body, encoding="utf-8")
                os.replace(str(tmp), str(SETTINGS_FILE))
                return True
        except Exception as e:
            last = e
            if attempt < 4:
                time.sleep(0.03)
    try:
        with _SETTINGS_SAVE_LOCK:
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

    v0.3.5a 护栏：若磁盘上的 json 已解析失败（用户手改写坏），本轮**不写盘**，
    只在内存里生效并记一条日志。否则会以空基线覆盖掉用户手写的全部字段。
    """
    with _SETTINGS_PATCH_LOCK:
        for _ in range(2):
            s = load_settings_raw()
            if _SETTINGS_BROKEN[0]:
                _SETTINGS_MEM.update(kw)
                log(f"[配置] settings.json 解析失败，本次不写盘（已备份原文）；内存生效: {sorted(kw)}")
                return load_settings()
            s.update(kw)
            if save_settings(s):
                chk = load_settings()
                if all(chk.get(k) == v for k, v in kw.items()):
                    return chk
            time.sleep(0.1)
        return load_settings()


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
    """只读磁盘上的原始字段，**不补默认值**（用于判断某个键是否真的写过）。

    v0.3.5a：解析失败时不再静默返回 {}（那会让调用方拿空基线覆盖磁盘），
    而是先把原文备份成 settings.json.broken-*.bak，并置 _SETTINGS_BROKEN 标记，
    由 _patch_settings 决定「不写盘」。
    """
    if not SETTINGS_FILE.exists():
        _SETTINGS_BROKEN[0] = False
        return {}
    try:
        text = _read_text_shared(SETTINGS_FILE)
    except Exception as e:
        _note_err("load_settings_raw.read", e)
        _SETTINGS_BROKEN[0] = True
        return {}
    obj, repaired = _parse_settings_text(text)
    if obj is None:
        _SETTINGS_BROKEN[0] = True
        _backup_settings("broken")
        log("[配置] settings.json 解析失败（已备份原文），本次不会覆盖该文件")
        return {}
    _SETTINGS_BROKEN[0] = False
    if repaired:
        try:
            _backup_settings("repair")
            save_settings(obj)
            log("[配置] settings.json 含非法转义，已自动修复并备份原文")
        except Exception as e:
            _note_err("load_settings_raw.repair_write", e)
    return obj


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


# ── 自启与版本号彻底解耦（固定名 exe + 计划任务）──
# 旧实现把 sys.executable（带版本号的 WeChatNotifier_<版本号>.exe）写进 start_hidden.vbs，
# 再由计划任务调 wscript.exe 跑那个 vbs。覆盖升级时旧 exe 被删，vbs 里的路径就成了
# 死链，开机报 0x80070002；而且 get_auto_start() 只看"任务在不在"，于是面板开关
# 依然显示"开启"，实际一次都没起来。
# 现在安装包把 exe 固定装成 WeChatNotifier.exe，计划任务直接执行它（GUI 子系统无控制台，
# 不需要 vbs 兜黑框），升级只覆盖同名文件，任务里的路径永远有效。
FIXED_EXE_NAME = "WeChatNotifier.exe"
LEGACY_VBS = DATA_DIR / "start_hidden.vbs"


def _install_dir():
    """安装目录：打包态取 exe 所在目录，源码态取脚本所在目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _launch_exe():
    """开机自启要执行的 exe（固定名优先，回退当前可执行文件）。"""
    p = _install_dir() / FIXED_EXE_NAME
    if p.is_file():
        return p
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    return None


def _unquote_cmd(s):
    """去掉 schtasks 动作里包住路径的引号。

    任务 XML 的 <Command> 原样带引号（"D:\\...\\x.exe"），
    直接拿去 abspath 会拼成一个不存在的路径，导致开关永远判"关"。
    """
    t = str(s or "").strip()
    if len(t) >= 2 and t.startswith('"') and t.endswith('"'):
        t = t[1:-1].strip()
    return t


def _same_path(a, b):
    try:
        return (os.path.normcase(os.path.abspath(_unquote_cmd(a)))
                == os.path.normcase(os.path.abspath(_unquote_cmd(b))))
    except Exception:
        return False


def _xml_unescape(s):
    return (str(s).replace("&lt;", "<").replace("&gt;", ">")
            .replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&"))


def _task_xml_text(name):
    """读计划任务的 XML 原文；任务不存在返回空串。

    schtasks 的 XML 输出编码随系统区域变化（UTF-16 / UTF-8 都见过），
    因此按字节收回来逐个编码试解，认到 <Task 就算成功。
    """
    try:
        r = _hidden_run(["schtasks", "/query", "/tn", name, "/xml", "ONE"],
                        capture_output=True, timeout=10)
        raw = r.stdout or b""
        if r.returncode != 0 or not raw:
            return ""
        for enc in ("utf-16", "utf-8-sig", "utf-8", "gbk"):
            try:
                t = raw.decode(enc)
            except Exception:
                continue
            if "<Task" in t:
                return t
    except Exception as e:
        _note_err("_task_xml_text", e)
    return ""


def _task_exec(name):
    """取计划任务的动作 (command, arguments)；不存在或无动作为 (None, "")。

    command 一律去掉外层引号，调用方可以直接当路径用。
    """
    t = _task_xml_text(name)
    if not t:
        return None, ""
    mc = re.search(r"<Command>(.*?)</Command>", t, re.S)
    ma = re.search(r"<Arguments>(.*?)</Arguments>", t, re.S)
    cmd = _unquote_cmd(_xml_unescape(mc.group(1))) if mc else None
    return (cmd, _xml_unescape(ma.group(1)).strip() if ma else "")


def _task_exists(name):
    try:
        return _hidden_run(["schtasks", "/query", "/tn", name],
                           timeout=6).returncode == 0
    except Exception as e:
        _note_err("_task_exists", e)
        return False


def _vbs_points_to(vbs_path, exe_path):
    """旧版 vbs 里引用的 exe 是否就是当前这个（用于识别"任务只是个旧壳"）。"""
    try:
        p = Path(vbs_path)
        if not p.is_file():
            return False
        for enc in ("utf-16", "utf-8", "gbk"):
            try:
                txt = p.read_text(encoding=enc)
            except Exception:
                continue
            if exe_path.lower() in txt.lower():
                return True
            return False
    except Exception as e:
        _note_err("_vbs_points_to", e)
    return False


def _drop_legacy_vbs():
    """清掉旧版遗留的 start_hidden.vbs（新方案已不需要它）。"""
    try:
        if LEGACY_VBS.is_file():
            LEGACY_VBS.unlink()
    except Exception as e:
        _note_err("_drop_legacy_vbs", e)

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

def _auto_start_ok():
    """自启是否「真的有效」：任务动作必须指向当前安装目录的固定名 exe，且该文件确实存在。

    这一层校验正是为了解决"开关显示开启、实际没起来"：
    旧版任务指向 start_hidden.vbs，vbs 里写死的是带版本号的旧 exe，
    覆盖升级后那个文件被删，任务还在但永远跑不起来 —— 这里判否。
    """
    exe = _launch_exe()
    if exe is None or not exe.is_file():
        return False
    cmd, arg = _task_exec(TASK_NAME)
    if not cmd:
        return False
    if _same_path(cmd, exe):
        ok_cmd = True
    elif cmd.lower().endswith("wscript.exe") and arg:
        # 兼容老任务：wscript + vbs，且 vbs 里引用的就是当前 exe 才算数
        ok_cmd = _vbs_points_to(arg.strip().strip('"'), str(exe))
    else:
        ok_cmd = False
    if not ok_cmd:
        return False
    return "--background" in arg


# ── 计划任务优先级 ────────────────────────────────────────────────
# <Priority> 对应 Win32 优先级类：5 = NORMAL_PRIORITY_CLASS，7 = BELOW_NORMAL_PRIORITY_CLASS。
# Task Scheduler 建任务时不写这一项就落 7，任务拉起的进程全部继承 BelowNormal。
# 实测：schtasks /create 命令行没有优先级参数，/change 也不支持改 Priority，
# 只有 CIM（Get/Set-ScheduledTask）能设，所以建完任务后补一次。
TASK_PRIO_NORMAL = 5


def _powershell_exe():
    """优先 pwsh 7，找不到回退系统自带 powershell.exe。"""
    for _p in (r"C:\Program Files\PowerShell\7\pwsh.exe",
               r"C:\Program Files\PowerShell\7-preview\pwsh.exe"):
        if os.path.isfile(_p):
            return _p
    return "powershell.exe"


def _ps_run(script, timeout=25):
    """跑一段 PowerShell，返回 CompletedProcess；失败返回 None。"""
    try:
        return _hidden_run([_powershell_exe(), "-NoProfile", "-NonInteractive",
                            "-ExecutionPolicy", "Bypass", "-Command", script],
                           timeout=timeout, capture_output=True, text=True,
                           errors="replace")
    except Exception as e:
        _note_err("_ps_run", e)
        return None


def _task_priority(name):
    """读任务当前 Priority；任务不存在或读取失败返回 None。"""
    r = _ps_run("$t = Get-ScheduledTask -TaskName '%s' -ErrorAction SilentlyContinue; "
                "if ($t) { $t.Settings.Priority } else { -1 }" % name, timeout=15)
    if r is None or r.returncode != 0:
        return None
    txt = (getattr(r, "stdout", "") or "").strip()
    try:
        v = int(txt)
    except Exception:
        return None
    return None if v < 0 else v


def _apply_task_priority(name, priority=TASK_PRIO_NORMAL, hidden=True):
    """把已存在的任务设成指定优先级（顺带设 Hidden）。

    Hidden 也走这里：实测 schtasks /change /settings HIDDEN 对 ONLOGON 任务返回 1，没生效。
    失败只记 error.log，不影响开关本身。
    """
    try:
        if not _task_exists(name):
            return False
        script = ("$n = '%s'; "
                  "try { $t = Get-ScheduledTask -TaskName $n -ErrorAction Stop } catch { exit 2 }; "
                  "$s = $t.Settings; $s.Priority = %d; $s.Hidden = $%s; "
                  "try { Set-ScheduledTask -TaskName $n -Settings $s -ErrorAction Stop | Out-Null } "
                  "catch { exit 3 }; exit 0") % (
            name, int(priority), "true" if hidden else "false")
        r = _ps_run(script, timeout=25)
        if r is not None and r.returncode == 0:
            return True
        _note_err("_apply_task_priority(%s) rc=%s"
                  % (name, getattr(r, "returncode", "None")))
        return False
    except Exception as e:
        _note_err("_apply_task_priority", e)
        return False


def _ensure_task_priority(name):
    """任务已存在时校正优先级：本来就不是目标值才动手，避免每次启动都跑一遍设置。"""
    if not _task_exists(name):
        return False
    if _task_priority(name) == TASK_PRIO_NORMAL:
        return True
    return _apply_task_priority(name)


def get_auto_start():
    try:
        return bool(_auto_start_ok())
    except Exception as e:
        _note_err("get_auto_start", e)
        return False


def set_auto_start(enable):
    """开启/关闭开机自启：计划任务直接执行固定名 exe，不再经过 vbs。"""
    _clean_registry_auto_start()
    try:
        if enable:
            exe = _launch_exe()
            if exe is None or not exe.is_file():
                return False
            _drop_legacy_vbs()
            result = _hidden_run(
                ["schtasks", "/create", "/tn", TASK_NAME,
                 "/tr", f'"{exe}" --background',
                 "/sc", "ONLOGON", "/f"],
                timeout=15
            )
            if result.returncode == 0:
                # 优先级 + Hidden 一起交给 CIM（schtasks /change 改不了 Priority）
                _apply_task_priority(TASK_NAME)
                return True
            return False
        _hidden_run(
            ["schtasks", "/delete", "/tn", TASK_NAME, "/f"],
            timeout=10
        )
        _drop_legacy_vbs()
        return True
    except Exception as e:
        _note_err("set_auto_start", e)
        return False


def heal_auto_start():
    """升级自愈：任务还在但目标已过期（旧 vbs / 旧版本号 exe / 文件已删）时重建。

    效果：从旧版升级上来之后，不用手动关再开一次自启，开机照样能后台起，
    面板开关也继续如实显示"开启"。整个过程静默，失败只进 error.log。
    """
    try:
        if not _task_exists(TASK_NAME):
            _drop_legacy_vbs()   # 自启本来就是关的，残留 vbs 一并清掉
            return
        if _auto_start_ok():
            _drop_legacy_vbs()
            _ensure_task_priority(TASK_NAME)   # 老版本建的任务 Priority=7，静默纠正
            return
        if set_auto_start(True):
            log("[开关] 开机自启 已按当前安装路径自动修复")
    except Exception as e:
        _note_err("heal_auto_start", e)


# ══════════════════════════════════════════════════════════════════
#        微信自动登录（内置程序 + 计划任务） + 微信自身自启清理
# ══════════════════════════════════════════════════════════════════
#   beta10 起自动登录并入主程序，不再有独立 exe：
#     · 计划任务执行 "WeChatNotifier.exe --wxlogin --delay-run"（入口分支 _run_wxlogin）
#     · 配置仍在 <安装目录>\_internal\wxlogin\config.ini
#       （config.ini 同目录，首次运行自动探测微信路径并回写）；
#     · 面板开关 = 建/删计划任务 \WeChatAutoLogin，登录时由任务拉起它跑一遍即退，
#       主程序自己不常驻、不多占一分内存；
#     · 开关点击完全无感：不弹 toast、不弹提示，成功与否只体现在开关状态上。
WX_LOGIN_TASK = "WeChatAutoLogin"
# 自动登录已并入主程序本体：计划任务执行 "WeChatNotifier.exe --wxlogin --delay-run"
WX_LOGIN_ARGS = "--wxlogin --delay-run"
# 永远不许被清理误伤的本程序自己的入口名
_WX_KEEP_NAMES = ("wechatnotifier", "wechatautologin")


def _wx_login_exe():
    """自动登录的载体就是主程序本体（原独立 WeChatAutoLogin.exe 已并入，省 9.24MB）。"""
    p = Path(sys.executable)
    return p if p.is_file() else None


def _drop_wx_login_run_key():
    """清掉旧外部部署留下的 Run 键，避免任务 + 注册表两处重复拉起。"""
    import winreg
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                             r"Software\Microsoft\Windows\CurrentVersion\Run",
                             0, winreg.KEY_SET_VALUE)
        try:
            winreg.DeleteValue(key, "WeChatAutoLogin")
        except FileNotFoundError:
            pass
        winreg.CloseKey(key)
    except Exception as e:
        _note_err("_drop_wx_login_run_key", e)


def _wx_hit(s):
    """字符串是否指向微信本体（WeChat / Weixin / 微信），且不是本程序自己的入口。"""
    t = str(s or "").lower()
    if not t:
        return False
    for keep in _WX_KEEP_NAMES:
        if keep in t:
            return False
    return ("wechat" in t) or ("weixin" in t) or ("微信" in t)


def _task_cmd_head(cmd):
    """从 <Command> 里剥出可执行文件路径：兼容 "/tr" 方式把参数一起写进 Command 的情形。"""
    c = (cmd or "").strip()
    if c.startswith('"'):
        end = c.find('"', 1)
        return c[1:end] if end > 0 else c.strip('"')
    return c.split(" ")[0] if " " in c else c


def _wx_login_ok():
    """开关状态：任务指向主程序本体，且带 --wxlogin 参数。"""
    exe = _wx_login_exe()
    if exe is None:
        return False
    cmd, arg = _task_exec(WX_LOGIN_TASK)
    if not cmd:
        return False
    blob = "%s %s" % (cmd, arg or "")
    if "--wxlogin" not in blob:
        return False
    return _same_path(_task_cmd_head(cmd), exe)


def get_wechat_autologin():
    try:
        return bool(_wx_login_ok())
    except Exception as e:
        _note_err("get_wechat_autologin", e)
        return False


def set_wechat_autologin(enable):
    """开启=建计划任务指向内置程序；关闭=删任务。全程静默。"""
    try:
        if enable:
            exe = _wx_login_exe()
            if exe is None or not exe.is_file():
                return False
            _drop_wx_login_run_key()
            r = _hidden_run(
                ["schtasks", "/create", "/tn", WX_LOGIN_TASK,
                 "/tr", f'"{exe}" {WX_LOGIN_ARGS}',
                 "/sc", "ONLOGON", "/f"],
                timeout=30
            )
            if r.returncode != 0:
                return False
            # 两个任务都要显式设优先级，只修一个不能根治（微信是这条任务拉起的）
            _apply_task_priority(WX_LOGIN_TASK)
            return True
        r = _hidden_run(["schtasks", "/delete", "/tn", WX_LOGIN_TASK, "/f"], timeout=15)
        _drop_wx_login_run_key()
        return r.returncode == 0
    except Exception as e:
        _note_err("set_wechat_autologin", e)
        return False


def heal_wechat_autologin():
    """把旧部署（指向外部 exe 的任务）就地迁到内置程序上，开关保持"开启"不再报错。"""
    try:
        if not _task_exists(WX_LOGIN_TASK):
            return
        if _wx_login_ok():
            _drop_wx_login_run_key()
            _ensure_task_priority(WX_LOGIN_TASK)   # 同上，老任务补优先级
            return
        exe = _wx_login_exe()
        if exe is not None and exe.is_file() and set_wechat_autologin(True):
            log("[开关] 微信自动登录 已迁移到内置程序")
    except Exception as e:
        _note_err("heal_wechat_autologin", e)


def _wx_startup_dirs():
    dirs = []
    try:
        dirs.append(Path(os.environ.get("APPDATA", "")) /
                    r"Microsoft\Windows\Start Menu\Programs\Startup")
    except Exception:
        pass
    dirs.append(Path(r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs\StartUp"))
    return [d for d in dirs if d.is_dir()]


_RUN_SUB = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_SUB_WOW = r"Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Run"


def _backup_wechat_selfstart(run_items, startup_files, task_names):
    """把即将被移除的「微信自身自启项」原样备份到 data\\ 下。

    三个细节（v0.3.5 定稿）：
      · 备份已存在时**不覆盖**——始终以最早一次扫描到的状态为原始状态；
      · 扫描结果为零项时**完全不写**文件、也不建备份目录；
      · 启动文件夹的 .lnk/.url 复制原件到 backup_files，清单里记原完整路径。
    返回是否已就绪（True = 备份已存在或刚写好，可以安全删除）。
    """
    try:
        if WX_AS_BAK.exists():
            return True                     # 已有原始状态，绝不覆盖
        if not (run_items or startup_files or task_names):
            return True                     # 零项：完全不动磁盘
        lines = []
        for hive_s, nm, val, typ in run_items:
            lines.append("Run|%s|%s|%s|%d" % (hive_s, nm, val, int(typ)))
        for f in startup_files:
            lines.append("Startup|%s" % str(f))
        for tn in task_names:
            lines.append("Task|%s" % tn)
        WX_AS_BAK.parent.mkdir(parents=True, exist_ok=True)
        WX_AS_BAK.write_text("\n".join(lines) + "\n", encoding="utf-8")
        if startup_files:
            WX_AS_BAK_D.mkdir(parents=True, exist_ok=True)
            for f in startup_files:
                try:
                    shutil.copy2(str(f), str(WX_AS_BAK_D / f.name))
                except Exception as e:
                    _note_err("_backup_wechat_selfstart.copy", e)
        log("[备份] 微信自身自启已备份 %d 项（Run %d / 启动文件夹 %d / 任务 %d）"
            % (len(lines), len(run_items), len(startup_files), len(task_names)))
        return True
    except Exception as e:
        _note_err("_backup_wechat_selfstart", e)
        return False


def restore_wechat_selfstart():
    """按备份原样回写微信自身的自启项（关闭自动登录开关 / 卸载时调用）。

    只还原原本存在的项：备份里没有的一律不补、更不新建任何自启项；
    全部条目处理完（成功或跳过）后删除备份文件与 backup_files 目录。
    返回 (已还原项, 失败项)。
    """
    restored, failed = [], []
    if not WX_AS_BAK.exists():
        return restored, failed
    import winreg
    try:
        raw = WX_AS_BAK.read_text(encoding="utf-8")
    except Exception as e:
        _note_err("restore_wechat_selfstart.read", e)
        return restored, failed
    for ln in raw.splitlines():
        ln = ln.strip()
        if not ln or "|" not in ln:
            continue
        kind, _, rest = ln.partition("|")
        if kind == "Run":
            try:
                hive_s, nm, tail = rest.split("|", 2)
                val, typ = tail.rsplit("|", 1)
                typ_i = int(typ)
            except Exception as e:
                _note_err("restore_wechat_selfstart.parse", e)
                continue
            if hive_s == "HKCU":
                hive, sub = winreg.HKEY_CURRENT_USER, _RUN_SUB
            elif hive_s == "HKLM_WOW":
                hive, sub = winreg.HKEY_LOCAL_MACHINE, _RUN_SUB_WOW
            else:
                hive, sub = winreg.HKEY_LOCAL_MACHINE, _RUN_SUB
            try:
                k = winreg.CreateKeyEx(hive, sub, 0, winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE)
                try:
                    exists = False
                    try:
                        winreg.QueryValueEx(k, nm)
                        exists = True
                    except OSError:
                        exists = False
                    if exists:
                        logd("[备份] Run 值 %s 已存在，跳过回写" % nm)
                        continue
                    winreg.SetValueEx(k, nm, 0, typ_i, val)
                    restored.append("Run:%s" % nm)
                finally:
                    winreg.CloseKey(k)
            except Exception as e:
                failed.append("Run:%s" % nm)
                _note_err("restore_wechat_selfstart.setvalue", e)
        elif kind == "Startup":
            src = WX_AS_BAK_D / Path(rest).name
            try:
                if not src.is_file():
                    failed.append("Startup:%s" % Path(rest).name)
                    continue
                dst = Path(rest)
                if not dst.parent.is_dir():
                    failed.append("Startup:%s" % dst.name)
                    continue
                if not dst.exists():
                    shutil.copy2(str(src), str(dst))
                    restored.append("Startup:%s" % dst.name)
            except Exception as e:
                failed.append("Startup:%s" % Path(rest).name)
                _note_err("restore_wechat_selfstart.startup", e)
        elif kind == "Task":
            try:
                rr = _hidden_run(["schtasks", "/change", "/tn", rest, "/enable"], timeout=10)
                if rr.returncode == 0:
                    restored.append("Task:%s" % rest)
                else:
                    failed.append("Task:%s" % rest)
            except Exception as e:
                failed.append("Task:%s" % rest)
                _note_err("restore_wechat_selfstart.task", e)
    # 回写成功（处理完）即删除备份：任务已了结，不占用户磁盘
    try:
        WX_AS_BAK.unlink()
        if WX_AS_BAK_D.is_dir():
            for f in list(WX_AS_BAK_D.iterdir()):
                try:
                    f.unlink()
                except Exception as e:
                    _note_err("restore_wechat_selfstart.cleanup_file", e)
            try:
                WX_AS_BAK_D.rmdir()
            except Exception as e:
                _note_err("restore_wechat_selfstart.cleanup_dir", e)
    except Exception as e:
        _note_err("restore_wechat_selfstart.cleanup", e)
    if restored or failed:
        log("[备份] 微信自身自启回写：还原 %d 项 / 失败 %d 项" % (len(restored), len(failed)))
    return restored, failed


def disable_wechat_selfstart():
    """清掉「微信本体」的开机自启：Run 值 / 启动文件夹快捷方式 / 相关计划任务。

    v0.3.5 改为三段式：① 只读扫描 → ② 备份（已备份则不覆盖；零项则完全不写）
    → ③ 再动手删除。备份失败即中止清理（宁可不删，也不丢原始状态）。
    返回 (已删项, 已禁用任务)；任何一项失败都不影响其余项。
    注意：本函数只处理微信，绝不触碰 WeChatNotifier / WeChatAutoLogin 自身。
    """
    removed, disabled = [], []
    import winreg
    run_keys = (
        ("HKCU", winreg.HKEY_CURRENT_USER, _RUN_SUB),
        ("HKLM", winreg.HKEY_LOCAL_MACHINE, _RUN_SUB),
        ("HKLM_WOW", winreg.HKEY_LOCAL_MACHINE, _RUN_SUB_WOW),
    )

    # ── ① 只读扫描 ──
    hits_run = []            # (hive_tag, name, value, type)
    for tag, hive, path in run_keys:
        try:
            k = winreg.OpenKey(hive, path, 0, winreg.KEY_READ)
        except Exception:
            continue                     # HKLM 需管理员，权限不足就跳过
        try:
            i = 0
            while True:
                try:
                    n, v, t = winreg.EnumValue(k, i)
                except OSError:
                    break
                i += 1
                if _wx_hit(n) or _wx_hit(v):
                    hits_run.append((tag, n, v, t))
        except Exception as e:
            _note_err("disable_wechat_selfstart.scan_run", e)
        finally:
            try:
                winreg.CloseKey(k)
            except Exception:
                pass

    hits_startup = []
    for d in _wx_startup_dirs():
        try:
            for f in d.iterdir():
                if f.is_file() and f.suffix.lower() in (".lnk", ".url") and _wx_hit(f.name):
                    hits_startup.append(f)
        except Exception as e:
            _note_err("disable_wechat_selfstart.scandir", e)

    hits_task = []
    try:
        r = _hidden_run(["schtasks", "/query", "/fo", "csv", "/nh"], timeout=15, capture_output=True)
        txt = (r.stdout or b"").decode("gbk", "replace")
        for line in txt.splitlines():
            head = line.split(",")[0].strip().strip('"')
            name = head.lstrip("\\")
            if name and _wx_hit(name) and name not in hits_task:
                hits_task.append(name)
    except Exception as e:
        _note_err("disable_wechat_selfstart.scan_tasks", e)

    # ── ② 备份（零项 → 完全不落盘；已有 → 不覆盖）──
    if hits_run or hits_startup or hits_task:
        if not _backup_wechat_selfstart(hits_run, hits_startup, hits_task):
            log("[备份] 微信自身自启备份失败，本次中止清理（不做删除）")
            return removed, disabled

    # ── ③ 删除 Run 值 ──
    for tag, n, _v, _t in hits_run:
        hive = winreg.HKEY_CURRENT_USER if tag == "HKCU" else winreg.HKEY_LOCAL_MACHINE
        path = _RUN_SUB_WOW if tag == "HKLM_WOW" else _RUN_SUB
        try:
            k = winreg.OpenKey(hive, path, 0, winreg.KEY_SET_VALUE)
            try:
                winreg.DeleteValue(k, n)
                removed.append("Run:%s" % n)
            finally:
                winreg.CloseKey(k)
        except Exception as e:
            _note_err("disable_wechat_selfstart.delvalue", e)

    # ── ③ 删除启动文件夹快捷方式 ──
    for f in hits_startup:
        try:
            f.unlink()
            removed.append("Startup:%s" % f.name)
        except Exception as e:
            _note_err("disable_wechat_selfstart.unlink", e)

    # ── ③ 禁用计划任务 ──
    for name in hits_task:
        try:
            rr = _hidden_run(["schtasks", "/change", "/tn", name, "/disable"], timeout=10)
            if rr.returncode == 0:
                disabled.append(name)
        except Exception as e:
            _note_err("disable_wechat_selfstart.tasks", e)
    return removed, disabled


# ══════════════════════════════════════════════════════════════════
#                    快捷键激活微信
# ══════════════════════════════════════════════════════════════════
def _wechat_main_hwnd():
    try:
        return int(_wechat_window_handle() or 0)
    except Exception as e:
        _note_err("_wechat_main_hwnd", e)
        return 0


def _activate_wechat_focus():
    """点击弹窗时的动作：直接把微信窗口提到前台（v0.3.5-beta2 起没有快捷键开关了）。"""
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


# ── 点击弹窗调起微信：主线程只派发，原顺序激活在 worker 线程执行 ──
_ACT_U32 = ctypes.WinDLL("user32", use_last_error=True)
_ACT_K32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ACT_U32.GetForegroundWindow.restype = ctypes.c_void_p
_ACT_U32.GetForegroundWindow.argtypes = []
_ACT_U32.GetWindowThreadProcessId.restype = ctypes.c_uint32
_ACT_U32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
_ACT_U32.ShowWindow.restype = ctypes.c_int
_ACT_U32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
_ACT_U32.SetForegroundWindow.restype = ctypes.c_int
_ACT_U32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
_ACT_U32.BringWindowToTop.restype = ctypes.c_int
_ACT_U32.BringWindowToTop.argtypes = [ctypes.c_void_p]
from ctypes import wintypes as _ACT_WT
_ACT_U32.PeekMessageW.restype = ctypes.c_int
_ACT_U32.PeekMessageW.argtypes = [
    ctypes.POINTER(_ACT_WT.MSG), ctypes.c_void_p,
    _ACT_WT.UINT, _ACT_WT.UINT, _ACT_WT.UINT,
]
_ACT_U32.AttachThreadInput.restype = ctypes.c_int
_ACT_U32.AttachThreadInput.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int]
_ACT_K32.GetCurrentThreadId.restype = ctypes.c_uint32
_ACT_K32.GetCurrentThreadId.argtypes = []

_ACT_LOCK = threading.Lock()
_ACT_STATE = {"last_ts": 0.0, "busy_until": 0.0, "gen": 0}


def _activate_wechat_worker(my_gen):
    try:
        hwnd = _wechat_main_hwnd()
        if not hwnd:
            return False
        u = _ACT_U32
        # 先给 worker 线程创建消息队列（PM_NOREMOVE=0），否则 AttachThreadInput 会失败
        try:
            msg = _ACT_WT.MSG()
            u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        except Exception:
            pass
        my_tid = int(_ACT_K32.GetCurrentThreadId() or 0)
        attached = []
        try:
            fg_hwnd = u.GetForegroundWindow()
            tids = []
            if fg_hwnd:
                tids.append(int(u.GetWindowThreadProcessId(ctypes.c_void_p(fg_hwnd), None) or 0))
            tids.append(int(u.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), None) or 0))
            for tid in tids:
                if tid and tid != my_tid and tid not in attached:
                    try:
                        if u.AttachThreadInput(my_tid, tid, 1):
                            attached.append(tid)
                    except Exception:
                        pass
            u.ShowWindow(ctypes.c_void_p(hwnd), 9)      # SW_RESTORE：与原版同参数同顺序
            ok = bool(u.SetForegroundWindow(ctypes.c_void_p(hwnd)))
            if not ok:
                try:
                    u.BringWindowToTop(ctypes.c_void_p(hwnd))
                    ok = bool(u.SetForegroundWindow(ctypes.c_void_p(hwnd)))
                except Exception:
                    pass
            return ok
        finally:
            for tid in reversed(attached):
                try:
                    u.AttachThreadInput(my_tid, tid, 0)
                except Exception:
                    pass
    except Exception as e:
        _note_err("_activate_wechat_worker", e)
        return False
    finally:
        with _ACT_LOCK:
            if _ACT_STATE["gen"] == my_gen:
                _ACT_STATE["busy_until"] = 0.0


def _request_wechat_activate():
    """主线程调用：只做本地前台预检 + 自愈单飞/防抖，然后开后台线程发原版激活指令。"""
    try:
        hwnd = _wechat_main_hwnd()
        if hwnd:
            fg = _ACT_U32.GetForegroundWindow()
            if int(fg or 0) == int(hwnd):
                return False       # 微信主窗已在前台，无需重复发指令
    except Exception:
        pass
    now = time.monotonic()
    with _ACT_LOCK:
        if now - _ACT_STATE["last_ts"] < 1.5:
            return False
        if now < _ACT_STATE["busy_until"]:
            return False           # 单飞占用中（15s 自动过期，绝不永久锁死）
        _ACT_STATE["last_ts"] = now
        _ACT_STATE["busy_until"] = now + 15.0
        _ACT_STATE["gen"] += 1
        my_gen = _ACT_STATE["gen"]
    try:
        th = threading.Thread(target=_activate_wechat_worker, args=(my_gen,), daemon=True)
        th.start()
    except Exception:
        with _ACT_LOCK:
            if _ACT_STATE["gen"] == my_gen:
                _ACT_STATE["busy_until"] = 0.0
        return False
    return True



# ══════════════════════════════════════════════════════════════════
#                       Toast 弹窗系统
# ══════════════════════════════════════════════════════════════════
#   PIL 超采样渲染 + 分层窗口（每像素 alpha，消除圆角锯齿）
#   4 倍尺寸绘制 → LANCZOS 缩放 → UpdateLayeredWindow 贴 32bpp BGRA
# ══════════════════════════════════════════════════════════════════
_SS = 6                        # 超采样倍率（v0.3.5beta2 由 4 提到 6：
                               # 4x 只有 16 个样本/像素，1px 黑描边在 28px 圆角上
                               # 只剩十几级灰度台阶，放大看就是明显阶梯锯齿）
_bg_cache = {}                 # (kind, w, h) -> RGBA Image（静态底图缓存）
from collections import OrderedDict as _OrderedDict
_text_cache = _OrderedDict()     # (kind, w, h, title, body, ...) -> RGBA Image（LRU 缓存）
_TEXT_CACHE_MAX = 128
_TC_LOCK = threading.RLock()


def _tc_get(key):
    with _TC_LOCK:
        v = _text_cache.get(key)
        if v is not None:
            try:
                _text_cache.move_to_end(key)
            except KeyError:
                pass
        return v


def _tc_put(key, val):
    with _TC_LOCK:
        if key in _text_cache:
            _text_cache.move_to_end(key)
        _text_cache[key] = val
        while len(_text_cache) > _TEXT_CACHE_MAX:
            _text_cache.popitem(last=False)
_font_cache = {}
_FONT_CANDIDATES = {
    "normal": ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyh.ttf"),
    "bold":   ("C:/Windows/Fonts/msyhbd.ttc", "C:/Windows/Fonts/msyhbd.ttf"),
}

# ── 弹窗材质参数 ──
# 普通弹窗 = E3「固定纯黑面板」：不抓屏，底色恒为 PANEL_SOLID，整窗 232/255 不透明度，
#            白字对比度与桌面壁纸完全解耦（旧 P3 抓屏玻璃方案已下线）。
# 红包弹窗 = v2「固定毛玻璃」：不抓屏，红金垂直渐变 + 顶部柔光 + 磨砂颗粒。
GLASS_PAD = 26                            # 画布外扩（给阴影/模糊留溢出空间，1x 像素；E2：46→26）
GS_RADIUS = 28                            # 普通弹窗圆角
GS_BW, GS_BA = 1.0, 255                   # 外描边：线宽 / alpha（1px 物理像素，最薄）
GS_BC = (232, 234, 238)                   # 外描边颜色：银灰
GS_HW, GS_HA = 1.5, 56                    # 内高光：线宽 / 白色 alpha（回到 "太透" 那版的 56）
GS_GW, GS_GBLUR, GS_GA = 0, 9, 0          # 边缘柔光带已关闭（半宽 0 / 峰值 alpha 0）
GS_SHADOW = (6, 10, 0.05)                  # 阴影：(下移, 模糊半径, 不透明度)；恢复 0.05，
                                          # 外圈那圈阴影雾重新出现（用户说的 "太透" 观感主要来自这层雾 +
                                          # 底板色偏灰，本次只把底板换成纯黑，雾保留）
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
NT_ALPHA = 232                    # 普通弹窗整窗不透明度（0-255）
RP_ALPHA = 255                    # 红包弹窗整窗不透明度（0-255）；红包保持旧版满不透明
RPG_SHADOW = (6, 10, 13)                  # 阴影：(下移, 模糊半径, alpha 0-255)
                                          # 原来 (24,30,102) 又深又大，且阴影是从 1x 放大到 4x 画布的，
                                          # 模糊边被双三次放大成一片外扩黑晕 —— 就是那颗"外围黑色虚影"。
                                          # 现在对齐普通弹窗量级：位移 6/10、alpha≈13（0.05）。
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


# ── v0.3.5-beta3：停留时间胶囊的圆润数字字体（独立缓存，不动全局 _FONT_CANDIDATES）──
_dur_font_cache = {}


def _dur_cap_font(pt, s, ss=None):
    """胶囊内数字专用字体：按 P_DUR_CAP_FONTS 顺序尝试，全失败回落雅黑粗体。"""
    if ss is None:
        ss = PANEL_SS
    px = int(_pt2px(pt, s) * int(ss))
    f = _dur_font_cache.get(px)
    if f is not None:
        return f
    from PIL import ImageFont
    f = None
    for path in P_DUR_CAP_FONTS:
        try:
            f = ImageFont.truetype(path, px)
            break
        except Exception:
            f = None
    if f is None:
        f = _load_font(True, px)
    _dur_font_cache[px] = f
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


def _ellipsize(draw, text, font, max_w):
    """单行宽度截断（超出补 ...），避免文字溢出弹窗（emoji 段按 emoji 字体度量）

    注意：本函数与下方 L4540+ 的 _fit_text(draw, txt, bold, pt, base, max_w) 是两个东西。
    后者返回 (文本, 字体) 且带字号自适应，会覆盖同名符号；老调用点必须走本函数名。
    """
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
# beta18：面板玻璃底（_render_toast_bg_solid，面板尺寸）实际用到的 _toast_static
#   键。面板关闭时 toast_static 只保留这些键，其余弹窗尺寸项照清——面板重开的
#   _rebuild 要走 _render_toast_bg_solid，缺了面板尺寸项首帧要多花约 200ms。
_PANEL_TOAST_KEYS = set()         # {(w, h, s), ...} 面板尺寸的静态底板键
_TOAST_AC_ROWS = 224              # 4x 合成按行分带的单带高度（见 _ac_bands）


def _ac_bands(dst, src, rows=_TOAST_AC_ROWS):
    """按行分带做 alpha_composite，逐像素结果与整图合成完全一致。

    存在的理由：4x 超采样画布（如 1920x1792）上一次 alpha_composite 是 Pillow 内部
    不释放 GIL 的整图 C 循环，实测单次约 7ms；预热线程与主线程争 GIL 时会把主线程
    的 after 回调推迟到 11ms 以上。按 224 行分带后单次合成降到 1ms 量级，主线程帧
    间隔稳定在 8ms 预算内。合成是逐像素运算、各带互不重叠，故像素级等价。
    """
    W, H = dst.size
    y = 0
    while y < H:
        h = rows if (H - y) > rows else (H - y)
        dst.alpha_composite(src.crop((0, y, W, y + h)), (0, y))
        y += h
    return dst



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
        _ac_bands(lay, glow)
    bd = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    ImageDraw.Draw(bd).rounded_rectangle(
        [P * S, P * S, (P + w) * S - 1, (P + h) * S - 1], radius=R * S,
        outline=(GS_BC[0], GS_BC[1], GS_BC[2], GS_BA),
        width=max(1, int(GS_BW * s * S)))
    _ac_bands(lay, bd)
    hi = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    ImageDraw.Draw(hi).rounded_rectangle(
        [P * S + S, P * S + S, (P + w) * S - S - 1, (P + h) * S - S - 1],
        radius=max(1, (R - 1) * S), outline=(255, 255, 255, 255),
        width=max(1, int(GS_HW * s * S)))
    a_ch = Image.composite(hi.getchannel("A"),
                           Image.new("L", (KW, KH), 0), _diag_mask(KW, KH))
    hi.putalpha(a_ch.point(lambda v: int(v * GS_HA / 255)))
    _ac_bands(lay, hi)
    # v0.3.5beta2：降采样滤波 LANCZOS → BOX。
    # LANCZOS 在「深色细线 + 浅色底」这种最高对比边缘上会产生振铃过冲，
    # 1px 描边降到 1x 后表现为一圈明暗交替的毛刺，就是用户看到的锯齿；
    # BOX 是纯面积平均、无负权重，细线降采样不会出现负瓣振铃。
    overlay = lay.resize((CW, CH), Image.BOX)

    # 3) 抗锯齿裁形 mask
    # v0.3.5beta2：mask 边界必须比描边外沿「胖半像素」。
    # 描边用 outline 画在边界内侧，外沿正好压在 mask 的软边上 —— mask 在圆角处
    # 的覆盖率是 0~1 连续值，会把描边外侧按比例削掉，于是圆弧上描边忽浓忽淡，
    # 周期正好等于圆角像素网格（实测暗值在 196~237 之间摆动），肉眼就是锯齿。
    # 把 mask 的框和半径一起外扩半个物理像素，描边就完整落在 mask 内部了。
    _mg = max(1, S // 2)
    m4 = Image.new("L", (KW, KH), 0)
    ImageDraw.Draw(m4).rounded_rectangle(
        [P * S - _mg, P * S - _mg, (P + w) * S - 1 + _mg, (P + h) * S - 1 + _mg],
        radius=R * S + _mg, fill=255)
    mask = m4.resize((CW, CH), Image.BOX)

    out = (shadow, overlay, mask)
    if len(_toast_static_cache) > 8:
        _toast_static_cache.clear()
    _toast_static_cache[key] = out
    return out


def _render_toast_bg(w, h, s, gx=None, gy=None, color=None, alpha=None):
    """普通弹窗底（固定色纯黑面板 + 同一套阴影/描边/高光，不抓屏）。

    E3：取消屏幕抓取后不再有玻璃透视，底色统一走 PANEL_SOLID，与面板/红包同源，
    首帧也无抓屏开销。gx/gy 保留形参仅兼容旧调用点，已不使用。
    color 非空时改用指定底色（测试弹窗走强调色），否则仍用 PANEL_SOLID。
    alpha 为空时沿用全局 NT_ALPHA（未定制透明度的旧调用点行为不变）；非空时按该值
    逐像素合成，供取色窗测试弹窗按滑杆当前透明度预览。
    """
    return _render_toast_bg_solid(w, h, s,
                                  color=(tuple(color) if color else PANEL_SOLID),
                                  alpha=(NT_ALPHA if alpha is None
                                         else max(0, min(255, int(alpha)))))

def _render_toast_text(w, h, s, title, body, ink=None, ink_set=None):
    """普通弹窗文字层（画布尺寸，内容区偏移 P），带柔和投影

    ink 非空时整体换字色：强调色底偏亮，白字只有 2.8:1，必须换深墨才够读。
    ink_set 非空时直接指定 (标签, 标题, 正文) 三档完整 RGBA 字色，优先于 ink：
    弹窗底被改成任意颜色后三档字色必须一起翻，只翻一档会出现标签与正文不同色。
    """
    key = ("nt_txt", w, h, title, body,
           (tuple(ink) if ink else None),
           (tuple(tuple(c) for c in ink_set) if ink_set else None))
    cached = _tc_get(key)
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

    c_tag, c_main, c_sub = NT_TEXT_TAG, NT_TEXT_MAIN, NT_TEXT_SUB
    if ink_set:
        c_tag, c_main, c_sub = (tuple(ink_set[0]), tuple(ink_set[1]), tuple(ink_set[2]))
    elif ink:
        _r, _g, _b = [max(0, min(255, int(v))) for v in tuple(ink)[:3]]
        c_tag, c_main, c_sub = ((_r, _g, _b, 170), (_r, _g, _b, 255), (_r, _g, _b, 205))

    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    items = []
    # v0.3.8.4：投影层的 1 倍副本。投影本身就是糊的，没必要在 6 倍画布上画它，
    # 这里单独记一套 1x 坐标 + 1x 字体，渲染时只在 1 倍画布上铺一遍再整体放大。
    pj_items = []
    if f_h is not None:
        items.append((px, P * S + int(11 * s) * S, "微信", f_h, c_tag, "la"))
        pj_items.append((P + int(16 * s), P + int(11 * s), "微信",
                         _load_font(False, _pt2px(9, s))))
    if f_t is not None:
        _t_txt = _ellipsize(probe, title[:30], f_t, max_w)
        items.append((px, P * S + int(34 * s) * S, _t_txt, f_t, c_main, "la"))
        pj_items.append((P + int(16 * s), P + int(34 * s), _t_txt,
                         _load_font(True, _pt2px(12, s))))
    if f_b is not None:
        bt = body[:60] + ("..." if len(body) > 60 else "")
        _b_txt = _ellipsize(probe, bt, f_b, max_w)
        items.append((px, P * S + int(56 * s) * S, _b_txt, f_b, c_sub, "la"))
        pj_items.append((P + int(16 * s), P + int(56 * s), _b_txt,
                         _load_font(False, _pt2px(10, s))))

    img = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    # 先铺投影层再叠清晰层。
    # v0.3.8.4：投影层改 1 倍画布渲染后放大——原来在 6 倍画布（2592×696，1.80M 像素）
    # 上做半径 30 的高斯模糊，等于扫 180 万像素只为得到一片模糊色，单次约 139ms 全跑在
    # Tk 主线程上；这段时间消息泵停摆，已有弹窗冻结，阻塞结束后才在 2.4ms 内逐格跳完
    # 上移，肉眼观感就是「连点几下时上面的旧窗闪一下」。降到 1 倍（432×116，50K 像素）
    # 后同参数模糊只扫 2.8% 的像素，耗时落回 20ms 量级，另省掉一层 6.9MB 的 RGBA。
    # 文字清晰层仍是 6 倍 LANCZOS 下采样，视觉锐度不变。
    proj = Image.new("RGBA", (CW, CH), (0, 0, 0, 0))
    pd = ImageDraw.Draw(proj)
    for (qx, qy, qt, qf) in pj_items:
        _draw_text_mixed(pd, qx, qy + 2, qt, qf, (10, 12, 30, 90), "la")
    img.alpha_composite(proj.filter(
        ImageFilter.GaussianBlur(max(1, GS_TS_BLUR // 2))).resize((KW, KH), Image.BILINEAR))
    d = ImageDraw.Draw(img)
    for (x, y, txt, fnt, fill, anchor) in items:
        _draw_text_mixed(d, x, y, txt, fnt, fill, anchor)

    img = img.resize((CW, CH), Image.LANCZOS)
    _tc_put(key, img)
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

    # 2) 阴影（4x 画布原生绘制）：过去在 1x 画布画完再 LANCZOS 放大到 4x，
    #    模糊边被放大成带状黑晕，贴着圆角外圈冒出"黑色虚影"；这里直接在 4x 坐标画、4x 半径模糊。
    oy, sblur, alpha = RPG_SHADOW
    canvas = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    shadow = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    ImageDraw.Draw(shadow).rounded_rectangle(
        [P * S, (P + int(oy * s)) * S, (P + w) * S - 1, (P + int(oy * s) + h) * S - 1],
        radius=R * S, fill=(0, 0, 0, int(alpha)))
    canvas.alpha_composite(
        shadow.filter(ImageFilter.GaussianBlur(max(1.0, sblur * s * S))))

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
    cached = _tc_get(key)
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
                      _ellipsize(probe, title[:26], f_t, max_w),
                      f_t, RP_TEXT_MAIN, "lm"))
    if f_b is not None:
        bt = body[:42] + ("..." if len(body) > 42 else "")
        items.append((tx, cy + int(15 * s) * S,
                      _ellipsize(probe, bt, f_b, max_w),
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
    _tc_put(key, img)
    return img


# 检测更新弹窗的固定面板色：不抓屏、不随桌面壁纸变化，取原玻璃底实测均值作基调
PANEL_SOLID = (20, 20, 22)
# v0.3.5：控制面板底色改为灰黑（不抓屏、不带壁纸色），带一点透明度让桌面微微透出
# 曾把 alpha 拉满 255 = 面板完全不透明（240/250 时桌面会透出来，观感发虚）；
#        圆角与阴影靠 mask 边缘抗锯齿保留，不会变成硬边方块。
PANEL_DARK_A = 240
# 用户反馈「面板太透明」，底板由 (20,20,22) 压到 (13,13,15)，
#         alpha 保持 255（底板本来就全不透明），透感实际来自外圈阴影与内高光，
#         故同时把 GS_SHADOW 不透明度 0.05 → 0.02、GS_HA 56 → 40。


def _render_toast_bg_solid(w, h, s, color=None, alpha=255, keep=False):
    """固定色面板底（不抓屏）：竖直微渐变 + 同一套阴影/描边/高光。返回 (canvas, P)。"""
    from PIL import Image
    base = PANEL_SOLID if color is None else tuple(color)
    shadow, overlay, mask = _toast_static(w, h, s)
    if keep:
        # beta18：面板玻璃底登记这组尺寸，供 _clear_warm_caches 在关闭时区分
        #   「面板要留」与「弹窗可清」的 toast_static 项。
        try:
            _PANEL_TOAST_KEYS.add((int(w), int(h), round(float(s), 3)))
        except Exception as e:
            _note_err("_render_toast_bg_solid.keep", e)
    P = int(GLASS_PAD * s)
    CW, CH = w + 2 * P, h + 2 * P
    # 面板底色按用户要求做成纯黑，去掉 ±6 级差微渐变（同色上下铺，
    # 立体感全部交给外圈阴影雾 GS_SHADOW + 内高光 GS_HW/GS_HA，不再靠底色分层）。
    top = tuple(max(0, min(255, v)) for v in base)
    bot = top
    grad = Image.new("RGB", (1, CH))
    for y in range(CH):
        t = y / float(max(1, CH - 1))
        grad.putpixel((0, y), tuple(int(round(top[i] + (bot[i] - top[i]) * t))
                                    for i in range(3)))
    glass = grad.resize((CW, CH), Image.BILINEAR)
    canvas = shadow.copy()
    g_rgba = glass.convert("RGBA")
    g_rgba.putalpha(mask if alpha >= 255 else mask.point(lambda v: int(v * alpha / 255)))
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
# beta8：不激活窗口。点击不再需要先把面板抢到前台，避免「唤出后第一下点击
# 只用于激活、开关不翻转」；面板本身无键盘输入态，去掉可激活能力无副作用。
WS_EX_NOACTIVATE = 0x08000000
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


# v0.3.8 闪框修复：分层弹窗首帧映射用的屏幕外坐标。
# -32000 是 Windows 上「把窗口移到屏幕外」的通行取值（Tk 自身也用这个数）；
# 虚拟桌面坐标有效范围是 ±32767，所以它必定落在所有显示器之外。
_TOAST_OFFSCREEN = -32000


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
        # ── 方案一：窗口被映射之前，先给原生句柄加 WS_EX_LAYERED ──
        # 分层窗口的客户区完全由 UpdateLayeredWindow 的位图决定，只要 layered
        # 先于映射生效，Tk 的默认底色刷就再没有机会被画到屏幕上。
        # winfo_id() 会强制 Tk 建出底层窗口（但不显示），此时取 hwnd 是安全的。
        try:
            _h_pre = self.win.winfo_id()
            if _h_pre:
                for _hw_pre in (_user32.GetParent(_h_pre), _h_pre):
                    if _hw_pre:
                        _ex_pre = _user32.GetWindowLongW(_hw_pre, GWL_EXSTYLE)
                        _user32.SetWindowLongW(_hw_pre, GWL_EXSTYLE,
                                               _ex_pre | WS_EX_LAYERED | WS_EX_NOACTIVATE)
        except Exception:
            pass          # 预置失败不致命：方案二仍然兜底，行为退回改动前的时序
        # ── 方案二：首帧映射到屏幕外，随后由 ULW 原子「移入 + 贴图」 ──
        # UpdateLayeredWindow 的 pptDst 会同时提交位置与内容，因此屏幕上不会
        # 出现「窗口已存在、位图尚未就绪」的那一帧（就是闪白/闪黑框的来源）。
        self.win.geometry(f"{self.w}x{self.h}+{_TOAST_OFFSCREEN}+{_TOAST_OFFSCREEN}")
        self.win.update_idletasks()
        inner = self.win.winfo_id()
        parent = _user32.GetParent(inner)
        # 顶层 wrapper + 内层 TkChild 一并分层，确保任意一层都不残留不透明底色
        for hwnd, is_top in ((parent, True), (inner, False)):
            if hwnd:
                self._attach(hwnd, is_top)
        self.blit(*self.pos)
        # 同步 Tk 侧的位置记录。此处刻意不调 update_idletasks：只要让 Tk 记下
        # 正确坐标即可，否则 Tk 仍认为窗口在屏幕外，后续任何一次 idle 都可能
        # 把它弹回去；而不触发 idle 就不会产生第二次实际移动。
        try:
            self.win.geometry(f"{self.w}x{self.h}+{self.pos[0]}+{self.pos[1]}")
        except Exception:
            pass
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
            _user32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                                   ex | WS_EX_LAYERED | WS_EX_NOACTIVATE)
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
            # v0.3.5beta2：ULW_ALPHA 要求源位图为「预乘 alpha」的 32bpp BGRA。
            # PIL 的 RGBA 是非预乘（颜色是纯色、alpha 独立一通道），直接 tobytes 交给
            # GDI 会被当成「已乘过 alpha」的强度值再缩放一次 —— alpha 越低误差越大，
            # 玻璃外沿、阴影和 1px 描边这类半透明像素就会冒出明暗颗粒与毛刺。
            if src.mode == "RGBA":
                from PIL import Image as _PIm, ImageChops as _PIC
                _r, _g, _b, _a = src.split()
                src = _PIm.merge("RGBA", (_PIC.multiply(_r, _a), _PIC.multiply(_g, _a),
                                          _PIC.multiply(_b, _a), _a))
            data = src.tobytes("raw", "BGRA")
            ctypes.memmove(bits, data, len(data))
            _gdi32.SelectObject(hdc_src, hbmp)
            self._surfaces.append((hwnd, hdc_src, hbmp, bool(is_top), bits))
            return True
        except Exception:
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
        # v0.3.8.2：位移只走一次 ULW 原子提交（UpdateLayeredWindow 的 pptDst 同时带位置与位图）。
        # 原实现先 Tk geometry() 触发 SetWindowPos 把窗口搬到新位置，再由 blit() 贴新位图，
        # 两者之间是一段空档窗口期——任何时刻被重绘/截屏都只能看到「旧位图安在新位置上」，
        # 也就是用户看到的那个突然闪一下的框（位移帧）。删掉 geometry/update_idletasks 后
        # 位置与位图在同一次调用里提交，中间态不存在。Tk 侧无人读取窗口坐标，删除零影响。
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


def _sweep_expired_toasts(root):
    """清掉到期时间已过、但因主线程繁忙尚未执行 after(close) 的旧弹窗。
    正常机 after 准点触发，基本扫不到；不设置数量上限、不关未到期弹窗。
    批量 destroy（幂等，旧 after 稍后触发 close 也安全）后只重建一次列表，
    不做逐窗重排，紧随其后的新窗 _reflow_toasts 会统一摆放剩余弹窗。"""
    try:
        cur = getattr(root, "active_toasts", None)
        if not cur:
            return
        now = time.monotonic()
        dead = [w for w in cur
                if getattr(w, "_expire_ts", 0.0) and now > w._expire_ts]
        if not dead:
            return
        for w in dead:
            try:
                w.destroy()
            except Exception:
                pass
        root.active_toasts = [w for w in root.active_toasts if _toast_alive(w)]
    except Exception:
        pass


def _reflow_toasts(keep, x, base_y, offset, P, CW, CH):
    """把已有弹窗按「新窗将占最底部」整体上移一格。

    v0.3.8.3：本函数必须在**新窗建好并贴到位之后**调用。
    旧顺序是先上移旧窗再渲染新窗，底部会空出一格等新窗画完，
    实测这段空档可达 107ms，正是肉眼看到的「闪一下」。
    """
    # v0.3.8.4：倒序推进（最贴近新窗的那一格先让位，再逐层往上推）。
    # 正序时最上面的窗先跳到最高处，其余窗还在原位等，整列在几十毫秒里呈
    # 「上面先空出来 → 下面再补上」的错位感；倒序让每次让位都紧挨着已经让过的下一格，
    # 目标坐标完全不变，只是提交顺序反过来。
    n = len(keep)
    for i in range(n - 1, -1, -1):
        existing = keep[i]
        new_y = base_y - (n - i) * offset
        _place_toast(existing, x - P, new_y - P, CW, CH)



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


# ── v0.3.5b：「请勿关闭微信窗口」常驻提醒弹窗（沿用普通消息弹窗的玻璃底）──
HINT_TAG_TEXT = "WeChatNotifier"                      # 顶部小标签
HINT_BODY1 = "微信窗口可以最小化至任务栏，但请勿关闭微信窗口，"
HINT_BODY2 = "关闭会导致本工具失效"
HINT_TIP = "(点击关闭)"                                # 右下角浅字小字
HINT_TIP_COL = (242, 237, 228, 118)
HINT_BOTTOM_OFF = 60                                  # 距屏幕底部（与消息弹窗一致）


def _render_hint_text(w, h, s):
    """提醒弹窗文字层：顶部小标签 + 两行正文 + 右下角浅字「(点击关闭)」，带柔和投影"""
    key = ("nt_hint", w, h)
    cached = _tc_get(key)
    if cached is not None:
        return cached
    from PIL import Image, ImageDraw, ImageFilter
    S = _SS
    P = int(GLASS_PAD * s)
    CW, CH = w + 2 * P, h + 2 * P
    KW, KH = CW * S, CH * S
    px = P * S + int(16 * s) * S                      # 左边距（同消息弹窗）
    right = (P + w) * S - int(14 * s) * S             # 右下角对齐线
    f_tag = _load_font(False, _pt2px(9, s) * S)
    f_b = _load_font(False, _pt2px(10, s) * S)
    f_tip = _load_font(False, _pt2px(8.5, s) * S)
    items = []
    if f_tag is not None:
        items.append((px, P * S + int(11 * s) * S, HINT_TAG_TEXT, f_tag, NT_TEXT_TAG, "la"))
    if f_b is not None:
        items.append((px, P * S + int(34 * s) * S, HINT_BODY1, f_b, NT_TEXT_SUB, "la"))
        items.append((px, P * S + int(54 * s) * S, HINT_BODY2, f_b, NT_TEXT_SUB, "la"))
    if f_tip is not None:
        items.append((right, P * S + int(86 * s) * S, HINT_TIP, f_tip, HINT_TIP_COL, "ra"))
    img = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    proj = Image.new("RGBA", (KW, KH), (0, 0, 0, 0))
    pd = ImageDraw.Draw(proj)
    for (x, y, txt, fnt, _fill, anchor) in items:
        _draw_text_mixed(pd, x, y + 2 * S, txt, fnt, (10, 12, 30, 90), anchor)
    img.alpha_composite(proj.filter(ImageFilter.GaussianBlur(GS_TS_BLUR * S / 2)))
    d = ImageDraw.Draw(img)
    for (x, y, txt, fnt, fill, anchor) in items:
        _draw_text_mixed(d, x, y, txt, fnt, fill, anchor)
    img = img.resize((CW, CH), Image.LANCZOS)
    _tc_put(key, img)
    return img


def _show_hint_toast(root):
    """右下角常驻提醒：只在首次双击 exe 启动时弹一次，点击才关闭（不会自动消失）。

    触发面很窄：自启（--background 无 --hint）、已运行再双击、托盘唤醒都不会走到这里。
    点击后写 hint_shown=True，此后永不再弹。
    """
    try:
        cur = getattr(root, "_hint_win", None)
        if cur is not None and _toast_alive(cur):
            return
        s = _get_scale_cached(root)
        nw, nh = int(NOTIFY_W * s), int(NOTIFY_H * s)
        P = int(GLASS_PAD * s)
        CW, CH = nw + 2 * P, nh + 2 * P
        screen_w = ctypes.windll.user32.GetSystemMetrics(0)
        screen_h = ctypes.windll.user32.GetSystemMetrics(1)
        margin = int(MARGIN * s)
        gap = int(10 * s)
        if not hasattr(root, "active_toasts"):
            root.active_toasts = []
        root.active_toasts = [w for w in root.active_toasts if _toast_alive(w)]
        x = screen_w - nw - margin
        base_y = screen_h - nh - int(HINT_BOTTOM_OFF * s)
        # 常驻提醒垫在最底部；已有/后续消息弹窗依次往上叠，互不遮挡
        offset = nh + gap
        for i, existing in enumerate(root.active_toasts):
            new_y = base_y - (len(root.active_toasts) - i) * offset
            _place_toast(existing, x - P, new_y - P, CW, CH)
        bg, _ = _render_toast_bg(nw, nh, s, x, base_y)
        img = _compose(bg, _render_hint_text(nw, nh, s))
        tw = _LayeredToast(root, img, x - P, base_y - P, const_alpha=NT_ALPHA,
                           fade=_scale_px(GLASS_FADE, s))

        def on_click(e=None):
            try:
                tw.destroy()
            except Exception:
                pass
            try:
                if getattr(root, "_hint_win", None) is tw:
                    root._hint_win = None
                root.active_toasts = [w for w in root.active_toasts
                                      if w is not tw and _toast_alive(w)]
                for i, existing in enumerate(root.active_toasts):
                    new_y = base_y - (len(root.active_toasts) - 1 - i) * offset
                    _place_toast(existing, x - P, new_y - P, CW, CH)
            except Exception as e:
                _note_err("hint.on_click.relayout", e)
            try:
                _patch_settings(hint_shown=True)      # 点过就不再弹
            except Exception:
                _note_err("hint.on_click.save", e)

        try:
            tw.win.bind("<Button-1>", on_click)
        except Exception:
            pass
        root.active_toasts.append(tw)
        root._hint_win = tw
        log("[启动] 已弹出「请勿关闭微信窗口」常驻提醒")
    except Exception as e:
        _note_err("_show_hint_toast", e)


def _show_toast(root, title, body, color=None, alpha=None):
    """普通消息弹窗（分层窗口 + PIL 超采样，右下角，位置与红包弹窗一致）

    底色只跟随「弹窗底」：默认取当前主题 token 的 toast（深 #141416 / 浅 #FCFCFD），
    用户在调色盘里自定过弹窗底色时优先用自定义值，并按底色亮度自动配字色。
    强调色不参与弹窗底填充——它只服务按钮与选中态。

    color 非空时忽略主题，直接用该色当弹窗底（只给取色窗「测试弹窗」预览用：
    走的就是本条链路，尺寸/圆角/阴影/字号/字色自适应/右下角定位与主面板完全一致）。
    """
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
    _sweep_expired_toasts(root)
    root.active_toasts = [w for w in root.active_toasts if _toast_alive(w)]

    x = screen_w - nw - margin
    base_y = screen_h - nh - bottom_off

    offset = nh + gap
    _reflow = list(root.active_toasts)

    y = base_y

    # 底色只走「弹窗底」：默认 = 当前主题 token 的 toast，其次退回 panel。
    # 字色统一由 _toast_ink_set 按「最终底色亮度」推导（深 / 浅主题同一套逻辑）：
    # 旧实现在这里只看自定义色的 RGB、且亮底才换深墨、其余退回当前主题字色——
    # 浅色主题的 nt_* 本身就是深墨，于是「浅色主题 + 深色弹窗底」仍画深墨字（看不清）。
    # alpha 为空 → 全部沿用原行为（其余调用点逐像素不变）；非空 → 底板光栅与整窗
    # BLENDFUNCTION 两个出口统一用这一个值，消除「取色窗走全局旧 NT_ALPHA、主面板
    # 走 toast_a」的口径分裂。
    _alpha = None if alpha is None else max(0, min(255, int(alpha)))
    _rgb, _ta = None, _alpha
    if color is not None:
        # 取色窗「测试弹窗」：底色用当前选取色，字色沿用同一套亮度阈值自动适配，
        # 其余（尺寸 / 圆角 / 阴影 / 字号 / 位置）全部走本条链路，不另造一套窗口。
        try:
            _rgb = tuple(int(v) for v in tuple(color)[:3])
        except Exception as e:
            _note_err("_show_toast.color", e)
            _rgb = None
    if _rgb is None:
        try:
            _tk = _theme_tokens(get_theme(), get_theme_custom())
            _cust = (get_theme_custom() or {}).get("toast")
            if _cust:
                _rgb = tuple(int(v) for v in list(_cust)[:3])
            else:
                _rgb = tuple(int(v) for v in (_tk.get("toast") or _tk["panel"]))[:3]
            _ta = _tk.get("toast_a") if _alpha is None else _alpha
        except Exception as e:
            _note_err("_show_toast.theme", e)
            if color is None:
                _rgb, _ta = None, None
    _ink_set = _toast_ink_set(_rgb, _ta) if _rgb is not None else None
    bg, _ = _render_toast_bg(nw, nh, s, x, y, color=_rgb, alpha=_ta)
    img = _compose(bg, _render_toast_text(nw, nh, s, title, body, ink_set=_ink_set))
    tw = _LayeredToast(root, img, x - P, y - P,
                       const_alpha=(NT_ALPHA if _ta is None
                                    else max(0, min(255, int(_ta)))),
                       fade=_scale_px(GLASS_FADE, s))

    # 新窗已占住最底部，再整体上移旧窗：底部全程不留空位
    _reflow_toasts(_reflow, x, base_y, offset, P, CW, CH)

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
        close()
        _request_wechat_activate()

    try:
        tw.win.bind("<Button-1>", on_click)
    except Exception:
        pass

    dur_ms = get_duration_ms()
    tw._expire_ts = time.monotonic() + dur_ms / 1000.0
    root.active_toasts.append(tw)
    tw.win.after(dur_ms, close)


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
    """判断会话列表消息是否为红包本体：只认「[微信红包]」这个文本。

    曾扩到「领取 / 领完 / 已领 / 抢完 / 退回」四种领取类提示，用户实测
    属于误修（免打扰群该弹的不弹、领取提示连连轰屏），已整体回退到 0.2.10 的
    判定：预览里出现 [微信红包] 才算红包。
    """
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
    _sweep_expired_toasts(root)
    root.active_toasts = [w for w in root.active_toasts if _toast_alive(w)]

    P = int(GLASS_PAD * s)                    # 画布外扩（阴影溢出空间）
    CW, CH = nw + 2 * P, nh + 2 * P

    x = screen_w - nw - margin
    base_y = screen_h - nh - bottom_off
    offset = nh + gap
    _reflow = list(root.active_toasts)

    y = base_y

    bg, _ = _render_redpacket_bg(nw, nh, s)
    img = _compose(bg, _render_redpacket_text(nw, nh, s, title, body))
    tw = _LayeredToast(root, img, x - P, y - P, const_alpha=RP_ALPHA,
                       fade=_scale_px(GLASS_FADE, s))

    # 新窗已占住最底部，再整体上移旧窗：底部全程不留空位
    _reflow_toasts(_reflow, x, base_y, offset, P, CW, CH)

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
        close()
        _request_wechat_activate()

    try:
        tw.win.bind("<Button-1>", on_click)
    except Exception:
        pass

    dur_ms = get_duration_ms()
    tw._expire_ts = time.monotonic() + dur_ms / 1000.0
    root.active_toasts.append(tw)
    tw.win.after(dur_ms, close)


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
# ── 空结果诊断（issue #1 补充建议 / v0.3.7 降噪改造）──
# 历史：原实现读不到会话时完全静默，用户无法自查，故按"连续 N 轮"限频写 error.log。
# v0.3.7：真机日志里刷屏的正是这类提示 ——
#     「read_sessions 连续 5 轮读不到会话: 直连未找到会话表 mmui::XTableView」
#     「连续 100 轮读不到会话: 主窗口下未找到会话列表控件」
# 而它们全部属于「微信未启动 / 主窗口或会话表控件尚未就绪 / 当前账号无会话」这类
# **预期状态**，并非故障：每次开机、每次微信重登都会稳定产生一遍，把 error.log 灌满，
# 反而让真正该看的异常被淹没。故改为：
#   ① 内存态计数 _EMPTY_STREAK[0] 语义不变（_clear_empty 照旧归零，供上层调度使用）；
#   ② 最近 _EMPTY_TRACE_MAX 条原因留在内存 _EMPTY_TRACE，供诊断按需读取，不落盘；
#   ③ 默认不写任何日志文件；只有显式设环境变量 WECHATNOTIFIER_LOG_EMPTY=1 时，
#      才按原限频规则（第 5 轮、之后每 100 轮）写一次 error.log，便于按需排障。
# 边界：控件存在但枚举/读取抛异常、非预期异常类型不经过本函数，
#       仍由 read_sessions 的 except 分支与 _note_err 照常记录，降噪不影响真异常可见性。
_EMPTY_STREAK = [0]
_EMPTY_WARN_AT = 5
_EMPTY_LOG_ENV = "WECHATNOTIFIER_LOG_EMPTY"
_EMPTY_TRACE_MAX = 50
_EMPTY_LAST = [""]
_EMPTY_TRACE = []


def _empty_log_on():
    """是否允许把「读不到会话」这类预期状态写进 error.log（默认关闭）。"""
    try:
        return str(os.environ.get(_EMPTY_LOG_ENV, "")).strip().lower() in (
            "1", "true", "yes", "on")
    except Exception:
        return False


def _note_empty(reason):
    """记一轮「读不到会话」。只记内存态，不写任何日志文件。

    历史：v0.3.7 曾在限频命中且 _EMPTY_LOG_ENV 打开时写 error.log，但「微信未登录 /
    控件未就绪」属预期状态，写盘只会制造噪音日志，故整段移除；_EMPTY_STREAK 与
    _EMPTY_TRACE 照旧累积，排障仍可读内存 trace。_empty_log_on() 保留但不再被调用，
    _ERR_SILENT_PREFIX 也已含 read_sessions，兜住可能存在的其它入口。
    """
    _EMPTY_STREAK[0] += 1
    try:
        _EMPTY_LAST[0] = reason
        _EMPTY_TRACE.append((datetime.now().strftime("%H:%M:%S"), reason))
        if len(_EMPTY_TRACE) > _EMPTY_TRACE_MAX:
            del _EMPTY_TRACE[:-_EMPTY_TRACE_MAX]
    except Exception:
        pass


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
    # 有意保留（勿删）：本行不是「未使用导入」——pythoncom 导入时会对当前线程执行
    # CoInitializeEx，是 UIA 在本线程工作的前提；pyflakes 的 F401 属误报。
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
_uia_gate = {}            # pid -> {state, value, rva, dll, msg, ts, checked_ts,
                          #         tree_ready, confirmed, rechecking, rechecking_ts}
_uia_gate_lock = threading.Lock()
_UIA_GATE_RETRY = 3600.0  # 判定失败后同一 PID 的重试冷却（秒）
_UIA_GATE_RETRYABLE = ("failed", "no_gate", "no_proc")
# ── v0.3.6 自愈复核 ──
# 背景：微信被风控强制下线后重新扫码，Weixin.exe 进程不死、PID 与主窗口句柄都不变，
# 但它会把 QAccessible 的 active byte 复位成 0。旧逻辑里 already/patched 属于
# “一次性终态”，判过就永不回头看，于是控件树读不到、通知全停，只能手动重启通知器。
# v0.3.9 改动：成功态不再有任何主动复核。
#   旧 A（每 60s 周期复核）与 B1（文件事件唤醒时复核）已删除——它们的触发条件是"扫得到"，
#   也就是功能正常的时刻，纯属多余开销（实测每 60s 命中一次，只产出日志噪声与无谓 UIA 读）。
#   现在复核只由失败态驱动：连续扫不到会话的第 5/10/15 轮各 force 一次，
#   用来兜住"微信被风控重登、gate 字节被复位"这类只在读不到控件树时才暴露的情况。
#   下面两个常量已无调用方，保留仅作回滚记录。
_UIA_GATE_RECHECK = 60.0        # 【已停用】旧 A 周期复核间隔（秒）
_UIA_GATE_RECHECK_MIN_GAP = 10.0  # 【已停用】旧 B1 事件复核最小间隔（防抖，秒）


def _wd_log(msg, force=False):
    """v0.3.9c：error.log 只收「兜底都没兜住」的结论。

    唯一调用方：_reloc_apply 的失败分支——连续 5 轮轻扫扫不到、后台完整深扫
    （skip_cache=True，多目录名 / 每盘独立预算 / 分盘并行）依然找不到 db_storage。
    除此之外一律不写 error.log：启动建好监听、轻扫扫到、进入深扫、深扫命中并重建
    监听，全部属于正常运行路径，只进 logd（正式版静默），不留任何记录。

    为什么不走 logd：深扫失败是真故障，正式版 DEBUG_LOG=False 会被吞掉。
    为什么不走 _note_err：那是异常签名，这里是结论，不是故障栈。
    force=True 绕开限频：结论一次故障周期只出现一次，不能被限频吞掉。
    """
    global _WD_LAST_LOG
    now = time.time()
    if not force and now - _WD_LAST_LOG < 60.0:
        return
    _WD_LAST_LOG = now
    try:
        with open(ERROR_LOG, "a", encoding="utf-8", errors="ignore") as f:
            f.write("%s  [库定位] %s\r\n"
                    % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


_WD_LAST_LOG = 0.0
_UIA_GATE_RECHECK_TIMEOUT = 30.0  # 单次复核最长容忍时间，超时视为线程已死可重来
_UIA_GATE_STABLE = ("already", "patched", "skipped")   # 需要复核的终态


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


def _kick_uia_gate(hwnd, tree_ready=False, force=False):
    """非阻塞入口：同一微信 PID 只做一次完整判定，失败项按冷却重试，
    已生效项只有 force=True（连续扫不到会话）时才做轻量复核。

    force=True    无条件复核（控件树读不到、连续扫不到时验一次）
    注意：v0.3.9 起删掉了 recheck 形参——成功态一律不主动复核。
    """
    pid = _wechat_pid_of(hwnd)
    if not pid:
        return
    spawn = spawn_recheck = False
    now = time.time()
    with _uia_gate_lock:
        # 记录表按 PID 归档，微信重启会留旧条目；超过 4 条就把别的 PID 清掉
        if len(_uia_gate) > 4:
            for _p in [p for p in _uia_gate if p != pid]:
                _uia_gate.pop(_p, None)
        rec = _uia_gate.get(pid)
        if rec is None:
            _uia_gate[pid] = {"state": "pending", "value": None, "rva": None,
                              "dll": "", "msg": "", "ts": now, "checked_ts": 0.0,
                              "tree_ready": bool(tree_ready), "confirmed": False,
                              "rechecking": False, "rechecking_ts": 0.0}
            spawn = True
        else:
            if tree_ready:
                rec["tree_ready"] = True
            state = rec.get("state")
            if state == "pending":
                return
            if rec.get("rechecking"):
                if now - rec.get("rechecking_ts", 0) < _UIA_GATE_RECHECK_TIMEOUT:
                    return          # 复核线程还在跑
                rec["rechecking"] = False
            if (state in _UIA_GATE_RETRYABLE
                    and now - rec.get("ts", 0) > _UIA_GATE_RETRY):
                rec.update({"state": "pending", "ts": now})
                spawn = True
            elif state in _UIA_GATE_STABLE:
                # v0.3.9：成功态只有 force 才复核。每轮例行的 _kick_uia_gate(hwnd)
                # 走到这里直接空过，不做任何 UIA 读取——"扫得到也复核"的路径到此彻底断开。
                if force:
                    rec["rechecking"] = True
                    rec["rechecking_ts"] = now
                    spawn_recheck = True
    if spawn:
        threading.Thread(target=_uia_gate_worker, args=(pid,), daemon=True).start()
    elif spawn_recheck:
        threading.Thread(target=_uia_gate_recheck_worker, args=(pid,), daemon=True).start()


def _uia_gate_recheck_worker(pid):
    """后台线程：快路径读一次 gate 字节。值不为 1 说明微信把它复位了，打回 pending 重写。"""
    res = {"state": "unknown", "value": None, "rva": None, "dll": "", "msg": ""}
    try:
        import wechat_uia
        res = wechat_uia.peek_gate(pid)
    except Exception as e:
        _note_err("_uia_gate_recheck_worker", e)
        res["msg"] = repr(e)

    st = res.get("state")
    rework = st in ("off", "unknown")
    if rework:
        with _uia_gate_lock:
            rec = _uia_gate.get(pid)
            if rec is not None:
                prev = rec.get("state")
                # tree_ready 必须清掉：否则 check_and_activate 会照着“控件树已可用”
                # 直接返回 skipped，一个字节都不碰，复核就成了空转。
                rec.update({"state": "pending", "ts": time.time(),
                            "rechecking": False, "tree_ready": False,
                            "prev_state": prev})
        if st == "off":
            log("[UIA] 复核发现 gate 已被复位（值=%s，疑似风控重登），重新写入"
                % res.get("value"))
        threading.Thread(target=_uia_gate_worker, args=(pid,), daemon=True).start()
        return

    with _uia_gate_lock:
        rec = _uia_gate.get(pid)
        if rec is None:
            return
        rec["rechecking"] = False
        rec["checked_ts"] = time.time()
        if st == "on":
            rec["value"] = 1
            if res.get("rva"):
                rec["rva"] = res["rva"]
                rec["dll"] = res["dll"]
        else:
            # stale（没加载 Weixin.dll）/ no_proc（进程没了）：记录作废，下次重新判定
            _uia_gate.pop(pid, None)
    if st == "on":
        logd("[UIA] 复核通过：gate 值=1（RVA 0x%X）" % (res.get("rva") or 0))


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
                    "checked_ts": time.time(),
                    "rechecking": False,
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

# ── UIA 专用单线程执行器：所有 uiautomation / _cached_table / COM 调用收敛到单线程 ──
import queue as _uia_queue_mod

_UIA_EXEC = {
    "q": _uia_queue_mod.Queue(),
    "lock": threading.Lock(),
    "thread": None,
    "poll_queued": False,
}


def _uia_exec_loop(q):
    # 只初始化一次 COM（InitializeUIAutomationInCurrentThread 内部即 comtypes.CoInitializeEx()），
    # 与 reset 分支里 reset_uia 自带的成对 CoUninitialize/CoInitialize 配合，线程 COM 引用计数恒为 1。
    try:
        import uiautomation as auto
        if hasattr(auto, "InitializeUIAutomationInCurrentThread"):
            auto.InitializeUIAutomationInCurrentThread()
        else:
            import pythoncom
            pythoncom.CoInitialize()
    except Exception as e:
        _note_err("uia_exec.init_uia", e)

    while True:
        item = q.get()
        kind = item[0]
        try:
            if kind == "poll":
                with _UIA_EXEC["lock"]:
                    _UIA_EXEC["poll_queued"] = False
                _, root, hwnd, cb = item
                t0 = time.time()
                sessions, err = None, None
                try:
                    sessions = read_sessions(hwnd)
                except Exception as e:
                    err = e
                cost = time.time() - t0
                hit = bool(globals().get("_last_cache_hit", False))
                try:
                    root.after(0, cb, hwnd, sessions, err, cost, hit)
                except Exception:
                    pass
            elif kind == "probe":
                _, hwnd, ev, box = item
                try:
                    box["sessions"] = read_sessions(hwnd)
                except Exception as e:
                    box["err"] = e
                finally:
                    ev.set()
            elif kind == "reset":
                try:
                    # reset_uia 内部已自带 CoUninitialize/CoInitialize 成对调用并清空 _cached_table，
                    # 净 COM 计数不变；此处不再重复调用 InitializeUIAutomationInCurrentThread 以免计数 +1 泄漏。
                    reset_uia(item[1])
                except Exception as e:
                    _note_err("uia_exec.reset", e)
        except Exception as e:
            _note_err("uia_exec.loop", e)


def _uia_exec_ensure():
    with _UIA_EXEC["lock"]:
        th = _UIA_EXEC["thread"]
        if th is not None and th.is_alive():
            return
        th = threading.Thread(target=_uia_exec_loop, args=(_UIA_EXEC["q"],),
                              name="uia-exec", daemon=True)
        _UIA_EXEC["thread"] = th
        th.start()


def _uia_submit_poll(root, hwnd, cb):
    """提交一轮普通扫描：最多 1 个在跑 + 1 个已排队；已有排队 poll 时合并本次请求。
    排队/在跑的 poll 完成后都会回投 cb（_finish_poll）负责排下一轮，_poll 链不会断。"""
    _uia_exec_ensure()
    with _UIA_EXEC["lock"]:
        if _UIA_EXEC["poll_queued"]:
            return False
        _UIA_EXEC["poll_queued"] = True
    try:
        _UIA_EXEC["q"].put(("poll", root, hwnd, cb))
    except Exception:
        with _UIA_EXEC["lock"]:
            _UIA_EXEC["poll_queued"] = False
        return False
    return True


def _uia_submit_reset(reason):
    _uia_exec_ensure()
    _UIA_EXEC["q"].put(("reset", reason))


def _uia_probe_once(hwnd, timeout=5.0):
    """供 _probe_uia_ready 的后台线程调用：投递到 UIA 线程实探，Event 等待结果。"""
    _uia_exec_ensure()
    ev = threading.Event()
    box = {}
    _UIA_EXEC["q"].put(("probe", hwnd, ev, box))
    if not ev.wait(timeout):
        return None
    if box.get("err") is not None:
        raise box["err"]
    return box.get("sessions")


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
FALLBACK_SCAN_SEC = 120     # 原兜底间隔（秒）。v0.3.9 起默认不执行，仅作回滚参考值
FALLBACK_SCAN_ENABLED = False   # v0.3.9：兜底定时扫描停用（代码整段保留，置 True 即恢复）。
                            #   理由：库里每条新消息都会产生 .db-wal 写入 → 事件必到，
                            #   定时全量扫只是拿 UIA 空转，还会和失败重试抢主线程。
FAIL_RETRY_MS     = 2000    # v0.3.9：扫不到会话后的重扫间隔（比 burst 的 300ms 慢，避开 UI 重建期）
# 【已删除·兜底逻辑】WATCHDOG_SEC（看门狗健康自检周期）已随看门狗整段删除，不再有周期自检。
#   原文备份：backup\removed_watchdog_20261209.py（段1）
NO_WECHAT_GAP_MS  = 2000    # 微信窗口不存在时的探测间隔

FILE_LIST_DIRECTORY        = 0x0001
FILE_SHARE_ALL             = 0x0007
OPEN_EXISTING              = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
NOTIFY_FILTER = 0x0001 | 0x0002 | 0x0008 | 0x0010   # 文件名/目录名/大小/最后写入


def _db_storage_candidates(base):
    """在给定 xwechat_files 根下，找可用库目录（返回 wxid 目录列表）。

    v0.3.5a 放宽：旧判据要求 db_storage\\session 与 db_storage\\message **同时**存在，
    换一个微信小版本、或目录结构稍不一样就全部落空（朋友机正是全程退化为兜底扫描）。
    现在：两个子目录齐全 → 直接收；否则只要 db_storage 下两层内存在 .db 文件也收。
    """
    out = []
    try:
        if not base or not Path(base).is_dir():
            return out
        for d in Path(base).iterdir():
            try:
                if not d.is_dir():
                    continue
                ds = d / "db_storage"
                if not ds.is_dir():
                    continue
                if (ds / "session").is_dir() and (ds / "message").is_dir():
                    out.append(d)
                    continue
                if _has_db_file(ds):
                    out.append(d)
            except Exception:
                continue
    except Exception as e:
        logd(f"[唤醒] 枚举候选失败 {base}: {e!r}")
    return out


def _has_db_file(d, depth=1):
    """目录下（默认两层内）是否存在 .db 文件，用于结构变形时的宽松校验。"""
    try:
        subs = []
        with os.scandir(d) as it:
            for e in it:
                if e.is_file() and e.name.lower().endswith(".db"):
                    return True
                if depth > 0 and e.is_dir(follow_symlinks=True):
                    subs.append(e.path)
        for p in subs[:40]:
            if _has_db_file(p, depth - 1):
                return True
    except Exception:
        pass
    return False


# ── v0.3.5c：库"是否还在被写"的廉价探针 ──────────────────────────────
# 排序/新鲜度判定不看目录 mtime：db_storage 目录的 mtime 只在子目录增删时变，
# 库内容天天更新它也可能纹丝不动。真正反映"这库当前在用"的是 message\*.db-wal
# （实测有约 10 秒级 checkpoint 心跳）。拿不到 WAL 才回落到目录 mtime。
WAL_STALE_SEC = 3 * 86400      # 库超过 3 天没有任何 WAL 写入 → 视为疑似换位置


def _ds_wal_newest(ds):
    """给定 db_storage 目录，返回 message/session 下 *.db-wal 的最新 mtime（0 = 无 WAL）。"""
    newest = 0.0
    for _sub in ("message", "session"):
        try:
            with os.scandir(Path(ds) / _sub) as it:
                for e in it:
                    if not e.name.lower().endswith(".db-wal"):
                        continue
                    try:
                        m = e.stat().st_mtime
                    except Exception:
                        continue
                    if m > newest:
                        newest = m
        except Exception:
            continue
    return newest


def _ds_fresh(wxid_dir):
    """候选排序键：(是否有 WAL, WAL 最新 mtime 或目录 mtime)。
    有 WAL 的候选严格排在只有目录 mtime 的候选前面——目录 mtime 只能说明"这目录刚被动过"，
    刚复制/刚解压出来的空壳目录同样是很新的时间，拿它跟真库的 WAL 比会误判。
    """
    try:
        ds = Path(wxid_dir) / "db_storage"
        m = _ds_wal_newest(ds)
        if m > 0:
            return (1, m)
        return (0, ds.stat().st_mtime)
    except Exception:
        return (0, 0.0)


def _load_db_cache():
    """读上次定位结果的缓存，返回 (db_storage 路径 或 None, 定位时刻, 当时 WAL mtime)。"""
    try:
        c = load_settings_raw().get("db_storage_cache")
        if not isinstance(c, dict):
            return None, 0.0, 0.0
        p = _clean_db_root(c.get("path"))
        if not p:
            return None, 0.0, 0.0
        try:
            ts = float(c.get("ts") or 0.0)
        except Exception:
            ts = 0.0
        try:
            wal = float(c.get("wal") or 0.0)
        except Exception:
            wal = 0.0
        return Path(p), ts, wal
    except Exception as e:
        _note_err("_load_db_cache", e)
        return None, 0.0, 0.0


def _save_db_cache(ds_path, wal_ts):
    """把本次定位结果写回 settings.json；路径没变且 1 小时内刷过就跳过，减少写盘。"""
    try:
        old, old_ts, old_wal = _load_db_cache()
        if old is not None and str(old) == str(ds_path) and (time.time() - old_ts) < 3600:
            return
        _patch_settings(db_storage_cache={
            "path": str(ds_path),
            "ts": round(time.time(), 3),
            "wal": round(float(wal_ts or 0.0), 3),
        })
        log(f"[定位] 已记录本次定位结果，下次启动走快路径: {ds_path}")
    except Exception as e:
        _note_err("_save_db_cache", e)


# ── beta13：测试弹窗的两级门禁探针 ─────────────────────────────────────────
def _probe_db_ready():
    """一级门禁：db_storage 是否真的可用。返回 (db_storage 路径 或 None, 命中来源)。

    两条腿：先吃 settings.json 里的定位缓存（毫秒级，不走盘），缓存路径不成立
    才实扫一次（_find_db_storage 内含深扫，实测 0.3s 量级、最坏 3~5s，只调一次
    不重试）。两腿都落空即判「没找到库」。
    """
    try:
        ds, _ts, _wal = _load_db_cache()
        if ds:
            got = _resolve_db_storage(ds)
            if got:
                return str(got), "cache"
    except Exception as e:
        _note_err("_probe_db_ready.cache", e)
    try:
        ds = _find_db_storage(verbose=False, skip_cache=False)
    except Exception as e:
        _note_err("_probe_db_ready.find", e)
        return None, "error"
    if not ds:
        return None, "miss"
    try:
        got = _resolve_db_storage(ds)
    except Exception as e:
        _note_err("_probe_db_ready.resolve", e)
        got = None
    if not got:
        return None, "miss"
    return str(got), "scan"


def _probe_uia_ready():
    """二级门禁：微信窗口在不在、UIA 控件树读不读得出会话。

    返回 ("ok" | "no_wechat" | "no_uia", 说明)。
    判据不是状态位而是「真的读一次」：状态位（tree_ready / 连续空串计数）只是
    read_sessions 的副产品，存在「状态位说行、实际读不出来」的窗口期，拿它当
    门禁等于假通过。gate 未就绪时不直接判死，继续实探最多 3 次，任意一次拿到
    非空会话即放行——三次机会是为了对冲面板线程与后台轮询线程并发读 UIA 时
    的偶发空返回。
    """
    try:
        hwnd = _wechat_window_handle()
    except Exception as e:
        _note_err("_probe_uia_ready.handle", e)
        hwnd = 0
    if not hwnd:
        return "no_wechat", "窗口句柄为空"
    pid = 0
    try:
        pid = _wechat_pid_of(hwnd) or 0
    except Exception as e:
        _note_err("_probe_uia_ready.pid", e)
    if pid:
        try:
            if _uia_gate_tree_ready(pid):
                return "ok", "gate 就绪"
        except Exception as e:
            _note_err("_probe_uia_ready.gate", e)
    _last = ""
    for _d in (0.0, 0.4, 0.5):
        if _d > 0:
            time.sleep(_d)
        try:
            _s = _uia_probe_once(hwnd, timeout=5.0)
        except Exception as e:
            _last = str(e)
            _note_err("_probe_uia_ready.read", e)
            continue
        if _s:
            return "ok", "实探非空"
        _last = "实探返回空"
    return "no_uia", _last or "未读取到会话"


# 兜底扫盘时跳过的重量级/无关目录（按小写名比较）
_SCAN_SKIP = {
    "windows", "program files", "program files (x86)", "programdata",
    "appdata", "$recycle.bin", "system volume information", "recovery",
    "node_modules", ".git", ".svn", "$windows.~bt", "$windows.~ws",
    "perflogs", "msocache",
}


# ── 深扫（故障触发的重定位）专用配置 ─────────────────────────────────────
# 背景：db 监听是唯一事件源，找不到库 = 通知功能整体失效。轻量路径（候选全过期时的
#       补扫）够不够用无所谓，但深扫必须做到「库在固定盘上就一定找得到」，所以参数
#       比轻量路径激进得多。
# 边界：本表只被 skip_cache=True 的重定位路径使用；轻量路径仍走 _scan_xwechat_roots()
#       默认参数，行为与改动前完全一致。
_SCAN_DIR_NAMES_LIGHT = ("xwechat_files",)
_SCAN_DIR_NAMES_DEEP = ("xwechat_files", "wechat_files", "wechat files", "weixin_files")
_DRIVE_FIXED = 3                # GetDriveTypeW 返回值：本地固定盘
_DEEP_SCAN = dict(
    max_depth=6,                # 原 4：自定义路径常再套 1~2 层
    max_dirs=400000,            # 原 200000：每盘配额翻倍
    limit=8,
    per_drv_budget=5.0,         # 每盘独立墙钟上限（deadline，扫完即退，不空等）
    parallel=True,              # 分盘并行，总耗时 ≈ 最慢那个盘
    deep=True,
)


def _list_scan_drives(deep=False):
    """列出待扫盘符。

    deep=True（深扫）：GetDriveTypeW 只保留 DRIVE_FIXED，排除 U 盘 / 网络盘 / 光驱；
                      非系统盘排前面（C 盘目录树最深最杂，垫底避免吃光配额）。
    deep=False（轻量）：与原实现一致，C→Z 升序、不做盘类型过滤。
    """
    out = []
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        r = f"{ch}:\\"
        try:
            if not os.path.isdir(r):
                continue
            if deep:
                try:
                    dt = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(r))
                except Exception:
                    dt = _DRIVE_FIXED
                if dt != _DRIVE_FIXED:
                    continue
            out.append(r)
        except Exception:
            continue
    if deep:
        try:
            sysd = (os.environ.get("SystemDrive") or "C:").rstrip("\\").upper() + "\\"
        except Exception:
            sysd = "C:\\"
        out.sort(key=lambda d: (d.upper() == sysd, d))
    return out


def _bfs_one_drive(drv, max_depth, per_drv, deadline_at, dir_names, limit, sink, lock):
    """单盘受限 BFS。

    deadline_at 是绝对墙钟 deadline：队列扫空 / 配额用尽 / 超时任一条件先到即返回，
    绝不为凑满预算原地空等。
    """
    queue = [(drv, 0)]
    idx = 0
    seen = 0
    stop = False
    tag = drv.rstrip("\\")
    while idx < len(queue) and not stop:
        if limit:
            with lock:
                if len(sink) >= limit:
                    break
        cur, depth = queue[idx]
        idx += 1
        if depth > max_depth:
            continue
        try:
            with os.scandir(cur) as it:
                for e in it:
                    seen += 1
                    if seen > per_drv:
                        logd(f"[唤醒] {tag} 本盘目录配额用尽（已扫 {seen} 个）")
                        stop = True
                        break
                    if time.time() > deadline_at:
                        logd(f"[唤醒] {tag} 本盘预算用尽（已扫 {seen} 个）")
                        stop = True
                        break
                    try:
                        if not e.is_dir(follow_symlinks=True):
                            continue
                    except Exception:
                        continue
                    low = e.name.lower()
                    if low in dir_names:
                        pth = Path(e.path)
                        with lock:
                            if limit and len(sink) >= limit:
                                stop = True
                                break
                            if str(pth) not in {str(x) for x in sink}:
                                sink.append(pth)
                                logd(f"[唤醒] {tag} 命中目录名 {e.name} -> {pth}")
                        continue               # 命中目录本身不再往下钻
                    if low in _SCAN_SKIP:
                        continue
                    if depth + 1 <= max_depth:
                        queue.append((e.path, depth + 1))
        except Exception:
            continue


def _scan_xwechat_roots(max_depth=4, max_dirs=200000, budget_sec=5.0, limit=8,
                        per_drv_budget=None, parallel=False, deep=False):
    """受限 BFS：微信允许把数据放到任意盘任意路径（实测存在 D:\\新建文件夹\\新建文件夹\\xwechat_files），
    标准路径探测不到时按目录名兜底。深度 / 目录数 / 耗时三重上限，避免拖慢启动。

    v0.3.5a 改点：命中不再立即 return（只取第一份，扫到别的同名空目录就永远拿不到真库），
    改为收集全部命中、去重、上限 limit 个；junction / 软链接也跟进（follow_symlinks=True），
    因为不少人把微信库放在另一块盘再建个链接指过来。

    v0.3.5c 改点（修实现，不只是改注释）：
      ① max_depth 3 → 4。标准路径 %USERPROFILE%\\Documents\\xwechat_files 本身就在第 4 层，
         max_depth=3 时连默认盘里的库都扫不到，兜底等于没有；
      ② 总配额 50000 → 200000，并把配额按盘均分（per_drv = max_dirs // 盘数），
         否则 C 盘把总配额吃光、D 盘的库一个目录都轮不到；
      ③ 逐盘 BFS：一盘用尽换下一盘，不再让单个盘的异常带走整轮扫描；
      ④ 修掉子目录入队时引用未定义变量 drv 导致的 NameError —— 旧代码每遇到第一个
         可下钻子目录就抛异常并被 except 吞掉，BFS 实际只扫到盘根第一层，
         所以 D:\\新建文件夹\\新建文件夹\\xwechat_files 这类深层库从来扫不到。

    v0.3.9c 深扫增强（仅 deep=True 生效，轻量路径完全不受影响）：
      ① 目录名多形态：xwechat_files / wechat_files / wechat files / weixin_files，
         兼容微信 3.x、4.x 及改名变体（原实现只认 xwechat_files，混装必漏）；
      ② 每盘独立预算 per_drv_budget：原实现所有盘共享一个 budget_sec 池子，C 盘吃光后
         D 盘一个目录都轮不到；现在每盘一个独立 deadline，扫完立即推进下一盘，
         不会为凑满 5s 原地空等（实测单盘 0.1~0.5s 即完成）；
      ③ 分盘并行（parallel）：每盘一个 daemon 线程，总耗时 ≈ 最慢那个盘而非各盘之和，
         总上限等价于 盘数 × per_drv_budget；
      ④ 盘类型过滤 DRIVE_FIXED：排除 U 盘 / 网络盘 / 光驱，避免网络盘 I/O 卡死拖垮整轮；
      ⑤ 非系统盘优先：C 盘目录树最深最杂，垫底扫描；
      ⑥ max_depth 4 → 6、max_dirs 200000 → 400000，覆盖更深的自定义存放层级。
    """
    names = _SCAN_DIR_NAMES_DEEP if deep else _SCAN_DIR_NAMES_LIGHT
    found = []
    lock = threading.Lock()
    t0 = time.time()
    try:
        drives = _list_scan_drives(deep=deep)
        if not drives:
            return found
        per_drv = max(8000, int(max_dirs) // max(1, len(drives)))
        per_budget = float(per_drv_budget if per_drv_budget else budget_sec)
        logd(f"[唤醒] 扫描启动 deep={deep} 盘={drives} 每盘配额={per_drv} 每盘预算={per_budget}s")

        def _run(drv):
            try:
                _bfs_one_drive(drv, max_depth, per_drv, time.time() + per_budget,
                               names, limit, found, lock)
            except Exception as e:
                logd(f"[唤醒] 扫描 {drv} 异常: {e!r}")

        if parallel and len(drives) > 1:
            ths = []
            for drv in drives:
                th = threading.Thread(target=_run, args=(drv,), daemon=True,
                                      name=f"dbscan-{drv[0].upper()}")
                th.start()
                ths.append(th)
            for th in ths:
                th.join(timeout=per_budget + 1.0)
            alive = [th.name for th in ths if th.is_alive()]
            if alive:
                logd(f"[唤醒] 并行扫盘未在预算内收敛: {alive}（结果仍返回）")
        else:
            for drv in drives:
                if time.time() - t0 > budget_sec:
                    logd(f"[唤醒] 扫描总预算用尽（已耗时 {time.time() - t0:.2f}s）")
                    break
                _run(drv)
                if limit and len(found) >= limit:
                    break
        logd(f"[唤醒] 扫描结束 deep={deep} 命中 {len(found)} 个 耗时 {time.time() - t0:.2f}s")
    except Exception as e:
        logd(f"[唤醒] 扫描 xwechat_files 异常: {e!r}")
    # 并行模式下可能有 daemon 线程超出 join 预算仍在扫，这里必须返回快照，
    # 否则调用方会在迭代过程中被后台线程 append，拿到半成品候选列表。
    return list(found)


_db_probe_report = []      # 最近一次定位过程（--db-status 用）


def _clean_db_root(v):
    """清洗手写的 wechat_db_root：去引号/空白/末尾多余反斜杠，展开 %VAR% 与 ~。"""
    s = str(v or "").strip()
    while len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        s = s[1:-1].strip()
    if not s:
        return ""
    try:
        s = os.path.expandvars(os.path.expanduser(s))
    except Exception:
        pass
    return os.path.normpath(s)


def _resolve_db_storage(p):
    """把手动/探测到的路径归一成 db_storage 目录，认不出返回 None。

    接受四种写法：db_storage 本身 / wxid 目录 / xwechat_files 根 / 再上一层。
    """
    try:
        p = Path(p)
        if not p.is_dir():
            return None
        if (p / "session").is_dir() and (p / "message").is_dir():
            return p                                   # 直接就是 db_storage
        if (p / "db_storage").is_dir():                # 给的是 wxid 目录
            return p / "db_storage"
        cs = _db_storage_candidates(p)                 # 给的是 xwechat_files 根
        if cs:
            try:
                cs.sort(key=_ds_fresh, reverse=True)   # v0.3.5c：按"还在被写"排序，不按目录 mtime
            except Exception:
                pass
            return cs[0] / "db_storage"
    except Exception:
        pass
    return None


def _find_db_storage(verbose=False, skip_cache=False):
    r"""定位微信 db_storage（多来源探测）:
      0. settings.json 的 wechat_db_root —— 手动指定，优先级最高
      0.5 settings.json 的 db_storage_cache —— 上次定位结果，目录还在且库仍在写就复用
      1. %USERPROFILE%\Documents\xwechat_files —— 微信默认
      2. %USERPROFILE%\OneDrive\Documents\xwechat_files —— 文档被 OneDrive 接管
      3. 注册表 HKCU\Software\Tencent\WeChat\FileSavePath
      4. 各固定盘受限 BFS 兜底按名找 xwechat_files —— 微信 4.x 允许自定义存储路径，
         实测朋友机为 D:\新建文件夹\新建文件夹\xwechat_files，1~3 全部落空，
         导致监听线程从未启动、全程退化为 120 秒兜底扫描。

    v0.3.5c 改动（只这两条）:
      · 定位结果写回 settings.json 的 db_storage_cache，下次启动先验「目录还在 +
        message\*.db-wal 近 3 天有更新」，通过就直接返回，不再枚举候选、不扫盘。
      · 1~3 档命中的候选不再"命中即截断"：若这些候选全部 3 天以上没写入（疑似微信
        换了存储位置），补扫一遍，把扫到的候选并进同一个池子，统一按 WAL 新鲜度排序。
    命中后的裁决依据是 _ds_fresh()（WAL 最新 mtime），不是 db_storage 目录 mtime。
    注意：正式版（DEBUG_LOG=False）也必须能看到结果，故此函数用 log 而非 logd。
    """
    global _db_probe_report
    _db_probe_report = []
    home = Path.home()
    roots = []

    def _rec(msg):
        _db_probe_report.append(msg)
        log(f"[定位] {msg}")
        # v0.3.10：停写 data\diag.log —— 探测过程只保留在内存 _db_probe_report，
        # 供界面与调用方按需展示，不再单独落盘诊断文件。

    # 0. 手动指定：db_storage / wxid 目录 / xwechat_files 根都认
    try:
        raw_manual = load_settings_raw().get("wechat_db_root")
    except Exception:
        raw_manual = None
    manual = _clean_db_root(raw_manual)
    if raw_manual not in (None, ""):
        _rec(f"settings.wechat_db_root 原值={raw_manual!r} → 清洗后={manual!r}")
    if manual:
        got = _resolve_db_storage(manual)
        if got:
            _rec(f"使用手动指定路径: {got}")
            return got
        _rec(f"手动指定路径无效（目录不存在或不像微信库）: {manual}")
        roots.append(Path(manual))

    # 0.5 上次定位结果的缓存（快路径）：目录还在、库里 WAL 仍活跃 → 直接复用，
    #     不再枚举候选、更不扫盘。这是"每次启动都重新抓一遍"的主要解法。
    #     库超过 WAL_STALE_SEC 没写入 → 不信缓存（用户可能把库搬到别的盘了），
    #     落到下面的完整探测 + 候选合并。
    _cache_path, _cache_ts, _cache_wal = _load_db_cache()
    if skip_cache:
        # v0.3.9b：故障触发的深扫重定位专用。此时缓存的"上次结论"恰恰是可疑对象，
        # 再复用它等于原地打转，所以整档跳过，并强制走到扫盘。
        _cache_path = None
        _rec("【重定位】跳过缓存快路径，强制完整探测 + 扫盘")
    if _cache_path is not None:
        _cdir_ok = _cache_path.is_dir() and (
            ((_cache_path / "session").is_dir() and (_cache_path / "message").is_dir())
            or _has_db_file(_cache_path)
        )
        if _cdir_ok:
            _wal_now = _ds_wal_newest(_cache_path)
            _newest = max(_wal_now, _cache_wal)
            _age = time.time() - _newest if _newest > 0 else -1
            if _newest > 0 and _age <= WAL_STALE_SEC:
                _rec(f"复用上次定位结果: {_cache_path}（库最近写入 {int(_age // 60)} 分钟前）")
                return _cache_path
            _rec(f"上次定位的库已 {_age / 86400:.1f} 天无写入，重新探测: {_cache_path}")
        else:
            _rec(f"上次定位的目录已不存在或不再是微信库，重新探测: {_cache_path}")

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
            _rec(f"注册表 FileSavePath={_p}")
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

    # 4. 兜底扫盘 + 候选合并（v0.3.5c）
    #    旧逻辑是「前面有候选就绝不扫盘」，于是旧的空壳库残留在 Documents 时，
    #    新库即便在 D 盘深处也永远扫不到。现在改成：前面候选全部长期无写入
    #    （疑似微信换过存储位置）→ 补扫一遍，把扫到的候选**并入** cands 一起排序，
    #    由 WAL 新鲜度决定谁是真库，而不是由"哪一档先命中"决定。
    _need_scan = (not cands) or skip_cache
    if skip_cache and cands:
        _rec("【重定位】已有 %d 个候选，仍按深扫要求全盘再找一遍" % len(cands))
    if not _need_scan:
        try:
            _wal_keys = [k[1] for k in (_ds_fresh(d) for d in cands) if k[0] == 1]
            _newest_wal = max(_wal_keys) if _wal_keys else 0.0
        except Exception:
            _newest_wal = 0.0
        if _newest_wal <= 0 or (time.time() - _newest_wal) > WAL_STALE_SEC:
            _need_scan = True
            if _newest_wal > 0:
                _rec("已有候选库最晚写入 %.1f 天前，补做扫盘" % ((time.time() - _newest_wal) / 86400))
            else:
                _rec("已有候选库无 WAL 可判，补做扫盘")
    if _need_scan:
        _seen = set()
        for _d in cands:
            try:
                _seen.add(str(Path(_d).resolve()).lower())
            except Exception:
                _seen.add(str(_d).lower())
        # v0.3.9c：深扫与轻量补扫走不同参数集。
        #   深扫（skip_cache=True，故障触发）→ 多目录名 / 每盘独立预算 / 分盘并行 / 仅固定盘；
        #   轻量补扫 → 沿用默认参数，行为与本次改动前完全一致。
        if skip_cache:
            _scan_seeds = _scan_xwechat_roots(**_DEEP_SCAN)
            # AppData 整树在 _SCAN_SKIP 里被跳过，但库确实可能被塞在
            # %LOCALAPPDATA%\<vendor>\xwechat_files 这类位置，这里补一轮深度 2 的定点探测。
            for _env in ("LOCALAPPDATA", "APPDATA"):
                _base = os.environ.get(_env)
                if not _base or not os.path.isdir(_base):
                    continue
                try:
                    with os.scandir(_base) as _it:
                        for _e in _it:
                            try:
                                if not _e.is_dir(follow_symlinks=False):
                                    continue
                                for _nm in _SCAN_DIR_NAMES_DEEP:
                                    _cand_dir = os.path.join(_e.path, _nm)
                                    if os.path.isdir(_cand_dir):
                                        _scan_seeds.append(Path(_cand_dir))
                                        _rec(f"AppData 定点命中 {_cand_dir}")
                            except Exception:
                                continue
                except Exception:
                    continue
        else:
            _scan_seeds = _scan_xwechat_roots()
        for _xr in _scan_seeds:
            try:
                _c = _db_storage_candidates(_xr)
                _rec(f"兜底扫描命中 {_xr}（候选 {len(_c)} 个）")
                for _d in _c:
                    try:
                        _k = str(Path(_d).resolve()).lower()
                    except Exception:
                        _k = str(_d).lower()
                    if _k not in _seen:
                        _seen.add(_k)
                        cands.append(_d)
            except Exception:
                continue

    if not cands:
        _rec(f"未找到 xwechat_files（已试: {tried if tried else '无'}）")
        log("[定位] 可在 data\\settings.json 写 wechat_db_root 手动指定库路径")
        return None

    try:
        # v0.3.5c：候选统一按"库里 WAL 的最新写入时刻"排序，谁在用谁排前面。
        # 旧写法用 db_storage 目录 mtime，目录项不变时它可以是几年前的，
        # 结果在"旧壳 + 新库"并存时选错库。
        cands.sort(key=_ds_fresh, reverse=True)
    except Exception as e:
        _note_err("_find_db_storage.sort", e)
    best = cands[0] / "db_storage"
    _rec(f"定位 db_storage: {best}（候选 {len(cands)} 个）")
    try:
        _save_db_cache(best, _ds_wal_newest(best))
    except Exception as e:
        _note_err("_find_db_storage.save_cache", e)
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
    """面板布局自检：停留时间输入框 / 「秒」标签 / 行标签悬停气泡。

    全部用逻辑坐标判定（乘缩放前），返回 [(tag, ok, detail), ...]。
    """
    L = _panel_layout(s)
    ss = _panel_ss(s)
    right = PANEL_W - P_M
    chk = []

    def ck(tag, ok, detail):
        chk.append((tag, bool(ok), detail))

    fx_, fy_, fw_, fh_ = L["field"]
    w_row = _panel_ink_w(s, False, P_FONT["row"], ROW_TEXT2, ss)

    # 1) 停留时间胶囊：正圆（宽=高=开关高）、右侧跟「秒」字、整体右缘对齐内容区
    swx, swy, sww, swh = L["sw_login"]
    ck("cap.circle", abs(fw_ - fh_) <= 0.51 and abs(fh_ - swh) <= 0.51,
       "胶囊=%.0fx%.0f 开关高=%.0f" % (fw_, fh_, swh))
    ux_, uy_, uw_, uh_ = L["dur_unit"]
    ck("cap.align_right", abs((ux_ + uw_) - right) <= 0.51,
       "秒字槽右缘=%.1f 内容区右=%d" % (ux_ + uw_, right))
    ck("cap.unit_gap", abs(ux_ - (fx_ + fw_) - P_UNIT_GAP) <= 0.51,
       "间距=%.1f 期望=%.1f" % (ux_ - (fx_ + fw_), P_UNIT_GAP))
    ck("cap.unit_inside", ux_ >= P_M - 0.51 and ux_ + uw_ <= right + 0.51,
       "秒字槽 x=[%.1f,%.1f]" % (ux_, ux_ + uw_))
    ck("cap.unit_valign", abs((uy_ + uh_ / 2.0) - (fy_ + fh_ / 2.0)) <= 0.51,
       "槽中心=%.1f 圆中心=%.1f" % (uy_ + uh_ / 2.0, fy_ + fh_ / 2.0))
    ck("cap.radius_pill", abs(fh_ - 2.0 * (fh_ / 2.0)) <= 0.01,
       "半径=高度一半（正圆）h=%.1f" % fh_)
    # 2) 「秒」字装进槽宽、最长选项「15」装进圆内（左右各留 5px）
    #    用真实圆润字体测宽，避免用雅黑宽度误判
    _bb_cap = _text_ink(_dur_cap_font(P_DUR_CAP_PT, s, ss),
                        "%d" % max(P_DUR_OPTS))
    w_cap = (_bb_cap[2] - _bb_cap[0]) / float(ss) / (float(s) or 1.0)
    ck("cap.text_fit", fw_ >= w_cap + 10 - 0.51,
       "w=%.1f 文本=%.1f" % (fw_, w_cap))
    _bb_unit = _text_ink(_font_ss(False, P_DUR_UNIT_PT, s, ss), "秒")
    w_unit = (_bb_unit[2] - _bb_unit[0]) / float(ss) / (float(s) or 1.0)
    ck("cap.unit_fit", uw_ >= w_unit - 0.51,
       "槽宽=%.1f 秒=%.1f" % (uw_, w_unit))

    # 3) 展开菜单：六项竖排、右对齐胶囊、以胶囊中心为锚、整体在内容区内
    mx_, my_, mw_, mh_ = L["dur_menu"]
    ck("menu.count", len(L["dur_items"]) == len(P_DUR_OPTS),
       "项数=%d 需=%d" % (len(L["dur_items"]), len(P_DUR_OPTS)))
    ck("menu.align_cap", abs((mx_ + mw_) - (fx_ + fw_)) <= 0.51,
       "菜单右缘=%.1f 圆右缘=%.1f" % (mx_ + mw_, fx_ + fw_))
    ck("menu.center_on_cap", abs((my_ + mh_ / 2.0) - P_Y_ROW2) <= 0.51,
       "菜单中心=%.1f 胶囊中心=%d" % (my_ + mh_ / 2.0, P_Y_ROW2))
    ck("menu.inside", mx_ >= P_M - 0.51 and mx_ + mw_ <= right + 0.51
       and my_ >= 0 and my_ + mh_ <= PANEL_H + 0.51,
       "x=[%.1f,%.1f] y=[%.1f,%.1f]" % (mx_, mx_ + mw_, my_, my_ + mh_))
    _prev_bot = None
    for _n, (ix_, iy_, iw_, ih_) in enumerate(L["dur_items"]):
        ck("menu.item%d.inside" % _n,
           ix_ >= mx_ - 0.51 and ix_ + iw_ <= mx_ + mw_ + 0.51
           and iy_ >= my_ - 0.51 and iy_ + ih_ <= my_ + mh_ + 0.51,
           "item y=[%.1f,%.1f]" % (iy_, iy_ + ih_))
        if _prev_bot is not None:
            ck("menu.item%d.stack" % _n, iy_ >= _prev_bot - 0.01,
               "上项底=%.1f 本项顶=%.1f" % (_prev_bot, iy_))
        _prev_bot = iy_ + ih_

    # 4) 行2 左侧余量：行2 文案 + 8 不压输入框
    ck("row2.gap_field", P_M + w_row + 8 <= fx_,
       "行2右缘=%.1f 框左=%.1f" % (P_M + w_row, fx_))

    # 5) 行内所有元素都在内容区内
    for key_ in ("field", "close", "ghost", "primary", "sw_login", "sw_tray", "sw_auto"):
        x_, y_, w_, h_ = L[key_]
        ck("inside." + key_, x_ >= P_M - 0.51 and x_ + w_ <= right + 0.51
           and y_ >= 0 and y_ + h_ <= PANEL_H + 0.51,
           "x=[%.1f,%.1f] y=[%.1f,%.1f]" % (x_, x_ + w_, y_, y_ + h_))

    # 6) 纵向不重叠：三枚开关与停留时间胶囊
    for key_ in ("sw_login", "sw_tray", "sw_auto"):
        x_, y_, w_, h_ = L[key_]
        dy = min(y_ + h_, fy_ + fh_) - max(y_, fy_)
        ck("row.overlap." + key_, dy <= 0.01 or x_ + w_ <= fx_ - 0.01
           or x_ >= fx_ + fw_ + 0.01,
           "overlap_h=%.1f x=[%.1f,%.1f] 框=[%.1f,%.1f]" % (dy, x_, x_ + w_, fx_, fx_ + fw_))

    # 7) 物理像素（1x 下每个控件都至少占 1 个清晰像素）
    for key_ in ("field", "sw_login", "sw_tray", "sw_auto"):
        x_, y_, w_, h_ = L[key_]
        ck("px." + key_, w_ * s >= 1.0 and h_ * s >= 1.0,
           "%.1f x %.1f px" % (w_ * s, h_ * s))

    # 8) 行2 / 行3 墨迹左缘对齐到 P_M（±1px）
    bb2 = _text_ink(_font_ss(False, P_FONT["row"], s, ss), ROW_TEXT2)
    bb3 = _text_ink(_font_ss(False, P_FONT["row"], s, ss), ROW_TEXT3)
    _u = float(ss) * float(s)
    l2 = L["row_x2"] + bb2[0] / _u
    l3 = L["row_x3"] + bb3[0] / _u
    ck("row.ink_left2", abs(l2 - P_M) <= 1.0, "x=%.2f 目标 %d" % (l2, P_M))
    ck("row.ink_left3", abs(l3 - P_M) <= 1.0, "x=%.2f 目标 %d" % (l3, P_M))

    # 12) * 标记墨迹左偏移（位置断言统一在 13b) 内完成）
    _mkdx = _text_ink(_font_ss(False, P_FONT["mark"], s, ss), P_MARK_CHAR)[0] / _u
    ck("mark.dx", _mkdx >= 0, "dx=%.2f" % _mkdx)
    return chk


def run_prerender(out_dir=None):
    """--prerender [输出目录]：三档缩放离屏渲染面板并做坐标断言（无窗口）。"""
    _guard_stdio()
    # 打包态（PyInstaller）下 PIL 的格式插件是按 import 副作用注册到
    # Image.SAVE 的，插件模块被裁掉时 Image.preinit() 的 try/except 会静默吞掉
    # ImportError，直到 img.save("*.png") 才炸成
    # ValueError: unknown file extension: .png。这里显式 import 一次，
    # 既保证插件被打包进 PYZ，也保证运行时注册一定发生（源码态零成本）。
    try:
        from PIL import PngImagePlugin  # noqa: F401
    except Exception as e:  # 插件缺失也要继续跑断言，只提示一次
        try:
            log("[prerender] PngImagePlugin 导入失败：%r" % (e,))
        except Exception:
            pass
    out = Path(out_dir) if out_dir else (DATA_DIR / "preview")
    out.mkdir(parents=True, exist_ok=True)
    base = {
        "editing": False, "tray_on": True, "auto_on": False,
        "login_on": False,
        "connected": True, "wechat_ver": "4.2.0.13",
        "cap_hover": "", "label_hover": False,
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
        bg, _p = _render_toast_bg_solid(W, H, s, color=PANEL_SOLID, alpha=PANEL_DARK_A)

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
P_ACC_INK = (24, 18, 10, 255)  # 强调色实心按钮上的文字色：随主题 acc 明度切换（浅底强调色用深墨字保证 4.5:1 以上）
# v0.3.0 修复④：Ctrl / Alt 点亮态 —— 橙底 #E0582B + 米白字 + 内上高光；未点亮透明底 + 灰墨字
P_LINE = (255, 255, 255, 44)
P_AUTHOR = "By 不理笨笨"

P_M = 26                               # 左右安全边（E0：24→26）
P_Y_TITLE, P_Y_STATUS = 36, 74
# ── 方案C 版本一：链接行上移标题下方，行距统一 48 ──
P_Y_LINK = 74                      # 深浅色长胶囊中心 y（原状态行位置；GitHub/检测更新 已移到底栏第二行）
P_Y_ROW2 = 148
# v0.3.5：行2 上移 8，在其下方新增「微信自动登录」行（与行1/行2 同属无分组区）
P_Y_ROW_LOGIN = 196
P_Y_COLOR = 244                    # 「修改弹窗颜色」行
P_Y_G2, P_Y_ROW3, P_Y_ROW4 = 292, 320, 368
P_Y_GHOST = 430
P_GHOST_H = 48
P_LINK_H = 24                      # 链接胶囊高度（与底栏胶囊同基线视觉）
P_GHOST_PADX = 24                  # 测试弹窗胶囊左右内边距
# v0.3.0 修复④：快捷键行改为「外层胶囊圈住 Ctrl / Alt 两枚可点亮小胶囊
#                 + 单字符可编辑胶囊 + 原有开关」，自右向左排布。
P_UNIT_W = 18                          # 「秒」字槽宽
P_UNIT_GAP = 6                         # 胶囊右缘 → 「秒」字槽的间距（逻辑像素）
P_SW_W, P_SW_H = 52, 30
# ── 方案C：第3行「修改弹窗颜色」右侧 = 与开关完全同尺寸的 RGB 渐变胶囊 ──
#   轨道填 RGB 色相渐变，旋钮显示当前弹窗底色，点整枚胶囊展开选色卡。
P_RGB_W, P_RGB_H = float(P_SW_W), float(P_SW_H)
# ── v0.3.5-beta4：停留时间胶囊改正圆 + 右侧「秒」字 ──
# 直径 = 开关高（30），宽高相等即正圆；圆右侧跟一枚「秒」字，整体右对齐内容区。
# 圆内只放数字（白色 + 圆润数字字体），「秒」字不进圆内。
P_DUR_CAP_W = float(P_SW_H)               # 胶囊宽（30，与高相等 → 正圆）
P_DUR_CAP_INK = (255, 255, 255, 255)     # 圆内数字颜色（白）
P_DUR_CAP_PT = 13.0                      # 数字字号（正圆 30 宽，两位数字也装得下）
P_DUR_CAP_DY = 0.3                       # 数字光学居中微调（mm 锚点基线补偿）
P_DUR_UNIT_PT = 12.75                    # 「秒」字字号（与行标签同级）
P_DUR_UNIT_INK = (242, 237, 228, 255)    # 「秒」字颜色（米白 P_CREAM）
P_DUR_CAP_FONTS = (                      # 圆润优先的字体文件候选
    "C:\\Windows\\Fonts\\ARLRDBD.TTF",       # Arial Rounded MT Bold（末端全圆头）
    "C:\\Windows\\Fonts\\MiSans-Regular.otf",
)
# ── v0.3.5-beta2 停留时间展开菜单（上下展开，参考 WinUI Flyout 范式）──
P_DUR_MENU_W = 52.0            # 菜单宽（去「秒」后只需两位数字，右缘对齐胶囊）
P_DUR_ITEM_H = 30.0            # 单项高（命中区在 _hit 里按行补足）
P_DUR_MENU_PAD = 6.0           # 菜单上下内边距
P_DUR_MENU_R = 10.0            # 菜单圆角
# 展开菜单的三枚配色随主题：深色沿用原值（逐像素不变），浅色换成浅底深字。
# 旧实现把菜单底 (23,25,29) 写死在绘制段里，而选项文字用随主题刷新的 P_CREAM，
# 浅色主题下就变成「深底 + 深墨字」，等于看不清。
P_DUR_MENU_BG = (23, 25, 29)       # 菜单底（不透明）
P_DUR_MENU_HI = (255, 255, 255)    # 悬停条 / 描边的叠加色（浅色主题反相为黑）
P_DUR_MENU_CUR = (232, 168, 92)    # 当前值文字色（深色琥珀 / 浅色深绿）
P_DUR_OPTS = (5, 6, 8, 10, 12, 15)   # beta8：六个可选停留秒数（去 3，补 6）
P_FIELD_PAD = 9                        # 输入框内文字左右内边距

# ── B 组：面板字号表（pt；渲染时按 s×PANEL_SS 换算为超采样像素）──
# v0.3.1：13 个语义键归并到 8 档互不相同的真实像素（_pt2px = ceil(pt*4/3)），
#   档差严格 1px、层级单调，不再出现「9.0 与 10.5 都落 14px」这类撞档：
#   title 19 > mark 18 > row/dur 17 > btn/key 16 > status 15 >
#   ph/hk 14 > group 13 > unit/ver/author 12
P_FONT = dict(title=13.75, ver=9.0, author=9.0, status=11.25, group=9.75,
              row=12.75, hk=10.5, dur=12.75, ph=10.5, unit=9.0, btn=12.0,
              key=12.0, mark=13.5,
              # v0.3.5-beta2：停留时间强调色胶囊 + 展开菜单（六项）
              cap=11.75, menu=11.5)

# ── E3 / E4 / E6：图标与气泡常量 ──
# ── v0.3.0 修复②：问号图标整体删除，气泡改由行标签文本区悬停触发 ──
P_LABEL_HOVER_MS = 100                 # v0.3.1：悬停满 100ms 即显示气泡（原 500ms）
P_LABEL_LEAVE_MS = 100                 # v0.3.1：移开 100ms 后气泡消失（原 500ms，兼作 <Leave> 去抖窗口）
P_LABEL_HIT_PAD_X, P_LABEL_HIT_PAD_Y = 4, 6   # 文本命中区外扩（比墨迹略宽，便于命中）
# 悬停真值源：定时读 GetCursorPos，命中名变化才重绘（Tk 事件在分层窗口上不可靠）
P_HOVER_POLL_MS = 60
# 参与悬停高亮的命中名（渲染层按名字取 *_HOT 配色）
P_HOVERABLE = ("close", "gh_btn", "upd_btn", "field",
               "theme_dark", "theme_light", "rgb_btn", "ghost", "primary")
# v0.3.5：新增「微信自动登录」行的悬停说明气泡（同一套气泡样式，仅文案/位置不同）
P_BUBBLE_TXT_LOGIN = "微信停在「进入微信」页时自动点击登录"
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
P_CTRL_H = 32                          # 关闭按钮直径（正圆，与深浅胶囊等高、同宽）
P_CTRL_CELL_W = 32                     # 关闭按钮宽度（正圆，与深浅胶囊等宽）
P_CTRL_GLYPH = 6.2                     # 关闭 × 半对角线长
P_CTRL_GLYPH_W = 1.5                   # 字形线宽

# ── v0.3.1 方案 D：关闭胶囊两态 ──
# 常态用中性白（不与琥珀强调色抢焦点），悬停才升级为 #E0582B 饱和红。
P_CLOSE_FILL     = (255, 255, 255, 26)
P_CLOSE_LINE     = (255, 255, 255, 66)
P_CLOSE_INK      = (242, 237, 228, 235)
P_CLOSE_FILL_HOT = _hexa("E0582B", 46)    # #E0582B 18%
P_CLOSE_LINE_HOT = _hexa("E0582B", 199)   # #E0582B 78%
P_CLOSE_INK_HOT  = _hexa("E0582B", 255)

# ── v0.3.1：底部两枚网页胶囊（GitHub / 检测更新），右对齐，宽度按墨迹 + 等距 padding ──
P_FOOT_R = 10
P_FOOT_GAP = 8
P_FOOT_PT = 8.25
P_FOOT_FILL     = (255, 255, 255, 26)
P_FOOT_LINE     = (255, 255, 255, 66)
P_FOOT_INK      = (242, 237, 228, 200)
P_FOOT_FILL_HOT = (255, 255, 255, 46)
P_FOOT_LINE_HOT = (255, 255, 255, 110)
P_FOOT_INK_HOT  = (242, 237, 228, 255)
# beta12：底栏悬停字色不再写死「亮字」，改为按胶囊真实底色亮度自适应 ——
# 「发送一条测试弹窗」是恒定纯白胶囊，悬停只叠一层白高光，底色仍是白的，
# 再往上画 (242,237,228) 的亮字就成了白底白字，肉眼近乎看不见。
_FOOT_INK_DARK = (26, 26, 28, 255)


def _blend_rgba(fill, bg_rgb):
    """把带 alpha 的 fill 叠到不透明底色 bg_rgb 上，返回合成后的不透明色。"""
    a = (float(fill[3]) if len(fill) > 3 else 255.0) / 255.0
    a = max(0.0, min(1.0, a))
    return tuple(int(round(float(fill[i]) * a + float(bg_rgb[i]) * (1.0 - a)))
                 for i in range(3))


def _ink_on_bg(bg_rgb):
    """底色偏亮 → 深墨字；偏暗 → 亮字。亮度用 0.299/0.587/0.114，阈值 140。"""
    lum = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
    return _FOOT_INK_DARK if lum > 140.0 else P_FOOT_INK_HOT


def _ink_on_bg_soft(bg_rgb):
    """同 _ink_on_bg，但暗底返回常态字色 P_FOOT_INK（保留原本 200 的柔和 alpha）。"""
    lum = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
    return _FOOT_INK_DARK if lum > 140.0 else P_FOOT_INK


# ── 弹窗（toast）三档字色：只由「最终底色的亮度极性」决定，与当前深浅主题无关 ──
# 亮底 → 深墨字；暗底 → 亮字。两组取值分别等于浅 / 深色主题的
# nt_tag / nt_main / nt_sub，因此主题默认底色（深 #141416 / 浅 #FCFCFD）下
# 渲染结果与改造前逐字节一致；只有「浅色主题 + 深色自定义弹窗底」这类跨极性组合
# 才会翻转字色（旧实现固定沿用当前主题字色，故浅色下改深底后文字仍是深墨、看不清）。
_TOAST_INK_LIGHT_BG = ((28, 30, 34, 172), (28, 30, 34, 255), (28, 30, 34, 205))
_TOAST_INK_DARK_BG = ((242, 237, 228, 172), (255, 255, 255, 255), (242, 237, 228, 205))
_TOAST_INK_LUM = 140.0
# 弹窗浮在桌面之上，背后内容不可预知，故取中性灰作合成参考底；
# 这样「同一个底色 + 同一个 toast_a」在深 / 浅主题下必然得到同一组字色。
_TOAST_INK_REF_BG = (128, 128, 128)


def _toast_ink_set(toast_rgb, toast_a=None, base_rgb=None):
    """按「弹窗最终底色」的亮度取 (标签, 标题, 正文) 三档字色。

    最终底色 = 弹窗底色按 toast_a 叠到参考底（默认中性灰 _TOAST_INK_REF_BG）；
    纯色（toast_a=None → 255）与带透明度两种情形走同一行公式，深 / 浅主题走同一套
    逻辑，判定结果只取决于底色本身，与当前主题无关。
    """
    try:
        base = tuple(base_rgb) if base_rgb is not None else _TOAST_INK_REF_BG
        fill = [max(0, min(255, int(round(float(v))))) for v in tuple(toast_rgb)[:3]]
        if len(fill) < 3:
            fill = list(base)[:3]
        a = 255 if toast_a is None else max(0, min(255, int(toast_a)))
        bg = _blend_rgba((fill[0], fill[1], fill[2], a), base)
        lum = 0.299 * bg[0] + 0.587 * bg[1] + 0.114 * bg[2]
        return _TOAST_INK_LIGHT_BG if lum > _TOAST_INK_LUM else _TOAST_INK_DARK_BG
    except Exception as e:
        _note_err("_toast_ink_set", e)
        return _TOAST_INK_DARK_BG


def _foot_ink_for(base_fill, hot_fill, bg_rgb, hot):
    """底栏半透明胶囊在常态 / 悬停态下的字色：先合成真实底色，再按亮度取字色。"""
    bg = _blend_rgba(base_fill, bg_rgb)
    if hot:
        bg = _blend_rgba(hot_fill, bg)
        return _ink_on_bg(bg)
    return _ink_on_bg_soft(bg)


P_FOOT_GH_TXT, P_FOOT_UPD_TXT = "GitHub", "检测更新"
P_FOOT_GH_NAME, P_FOOT_UPD_NAME = "gh_btn", "upd_btn"

# ── v0.3.1：悬停由系统光标轮询驱动（分层窗口的 Tk 鼠标事件不可靠），仅保留插入符闪烁 ──
# 根因：面板由 parent + inner 两个 hwnd 组成且都用 UpdateLayeredWindow 贴图，
#       鼠标在两者交界处切换时 <Motion> 的客户区坐标体系不一致，命中来回翻转；
#       且 UpdateLayeredWindow 重绘会引发 <Leave>，旧去抖随后把悬停态清掉 →
#       表现为「只闪一下」「气泡出现后消失」，晃动鼠标才能靠连续事件续命。
# 现方案：GetCursorPos 每 P_HOVER_POLL_MS 读一次真值，命中名变化才重绘。
P_CARET_BLINK_MS = 530                 # 插入符闪烁半周期（Windows 默认约 530ms）
# ══════════════════════════════════════════════════════════════════
#        v0.3.5beta1：明暗双主题（运行期覆盖颜色常量）
# ══════════════════════════════════════════════════════════════════
# 为什么用「覆盖模块级常量」而不是重构：全文数百处绘制直接引用 P_CREAM /
# P_C2 / GS_BC 这类常量名，逐处改成取值函数风险高且难核对；Python 函数体
# 里的全局名是运行期解析的，所以只要在切换时把常量整体重新赋值，之后所有
# 绘制自动拿到新色，用法一处都不用动。代价是必须同时清掉「颜色已烧进去」
# 的图形缓存（_toast_static / _bg / _text / 面板静态层），见 _clear_theme_caches。
THEME_DARK, THEME_LIGHT = "dark", "light"

# 深色 = 既有定稿值，一个字节都不改；浅色 = 实测对比度后定的阶梯
_THEME_DARK = dict(
    panel=(20, 20, 22), panel_a=240, toast_a=232,
    ink=(242, 237, 228, 255), ink2=(242, 237, 228, 170), ink3=(242, 237, 228, 96),
    ink4=(242, 237, 228, 110), mark=(242, 237, 228, 150),
    bc=(232, 234, 238, 255), bc_w=1.0, hi=56, shadow=(6, 10, 0.05),
    line=(255, 255, 255, 44), track_off=(255, 255, 255, 34),
    # 深色强调色保持琥珀，选中块吃满这枚色，文字走与它达标的深墨字
    acc=(232, 168, 92, 255), acc_dim=(232, 168, 92, 90),
    acc_ink=(24, 18, 10, 255),
    close_fill=(255, 255, 255, 26), close_line=(255, 255, 255, 66),
    close_ink=(242, 237, 228, 235),
    foot_fill=(255, 255, 255, 26), foot_line=(255, 255, 255, 66),
    foot_ink=(242, 237, 228, 200), foot_fill_hot=(255, 255, 255, 46),
    foot_line_hot=(255, 255, 255, 110), foot_ink_hot=(242, 237, 228, 255),
    nt_main=(255, 255, 255, 255), nt_tag=(242, 237, 228, 172),
    nt_sub=(242, 237, 228, 205),
    seg_track=(255, 255, 255, 18), seg_on=(232, 168, 92, 255),
    seg_on_line=(0, 0, 0, 0), seg_ink=(242, 237, 228, 170),
    seg_ink_on=(24, 18, 10, 255), seg_hover=(255, 255, 255, 72),
    btn2_fill=(255, 255, 255, 243), btn2_line=(255, 255, 255, 255),
    btn2_ink=(30, 26, 22, 255), bar_track=(255, 255, 255, 30),
    # 停留时间展开菜单：深色沿用 beta6/beta7 的深底 + 白色叠加（与原值一致）
    menu_bg=(23, 25, 29), menu_hi=(255, 255, 255), menu_cur=(232, 168, 92),
)
# 浅色：面板底 #F6F6F8、弹窗底 #FCFCFD，文字三档按 255/158/132 的 alpha 阶梯
# （三级灰在浅底上 45% 只有 2.88:1，抬到 132 才过 4.5:1）。
_THEME_LIGHT = dict(
    panel=(246, 246, 248), panel_a=246, toast_a=244,
    ink=(28, 30, 34, 255), ink2=(28, 30, 34, 158), ink3=(28, 30, 34, 132),
    ink4=(28, 30, 34, 140), mark=(28, 30, 34, 132),
    bc=(0, 0, 0, 110), bc_w=1.0, hi=160, shadow=(6, 14, 0.10),
    line=(0, 0, 0, 28), track_off=(0, 0, 0, 30),
    # 浅色强调色＝绿色 #2E7D4A（承白字 5.06:1），替代深色的琥珀
    acc=(76, 175, 80, 255), acc_dim=(76, 175, 80, 90),
    acc_ink=(14, 30, 12, 255),
    close_fill=(0, 0, 0, 14), close_line=(0, 0, 0, 44),
    close_ink=(28, 30, 34, 235),
    foot_fill=(0, 0, 0, 14), foot_line=(0, 0, 0, 44),
    foot_ink=(28, 30, 34, 200), foot_fill_hot=(0, 0, 0, 26),
    foot_line_hot=(0, 0, 0, 74), foot_ink_hot=(28, 30, 34, 255),
    nt_main=(28, 30, 34, 255), nt_tag=(28, 30, 34, 172),
    nt_sub=(28, 30, 34, 205),
    seg_track=(0, 0, 0, 16), seg_on=(76, 175, 80, 255),
    seg_on_line=(0, 0, 0, 0), seg_ink=(28, 30, 34, 150),
    seg_ink_on=(14, 30, 12, 255), seg_hover=(0, 0, 0, 46),
    # 浅底上纯白按钮会「消失」，所以浅色分支的次按钮加一圈淡描边
    btn2_fill=(255, 255, 255, 255), btn2_line=(0, 0, 0, 34),
    btn2_ink=(28, 30, 34, 255), bar_track=(0, 0, 0, 26),
    # 停留时间展开菜单：浅底 #FFFFFF + 黑色叠加（白底上「混白」等于没混，必须反相），
    # 当前值文字用深绿 #2E7D4A（白底 4.9:1），替代深色的琥珀
    menu_bg=(255, 255, 255), menu_hi=(0, 0, 0), menu_cur=(46, 125, 74),
)

_THEME_STATE = [THEME_DARK, {}]        # [mode, custom]


def _lum(rgb):
    """相对亮度（0~1，sRGB 近似），用来判断用户自定义底色该走浅色还是深色分支。"""
    r, g, b = [max(0, min(255, int(v))) for v in tuple(rgb)[:3]]
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0


def _norm_rgb(v, dflt):
    """把设置里的颜色值规整成 (r, g, b)。"""
    try:
        t = [max(0, min(255, int(round(float(x))))) for x in list(v)[:3]]
        return tuple(t) if len(t) == 3 else dflt
    except Exception:
        return dflt


def _theme_custom_clean(d):
    """归一化自定义配色：只保留「弹窗底色」，且必须是真正的自定义值。

    beta 早期取色窗把 panel / panel_a 一起写进了 theme_custom，settings.json 里
    因此留下 panel=深色 的脏数据；旧 _theme_tokens 用 panel 亮度反推深浅色阶，
    脏数据会让面板永久钉死深色：胶囊选中态已切浅色、面板底却还是深色，点「确认」
    还会把脏 panel 再写回一次（这正是「恢复主题默认能切浅、点确认又变深」的成因）。
    这里彻底丢弃 panel / panel_a —— 面板底永远跟随 theme 的深/浅两套定稿。
    """
    out = {}
    if not isinstance(d, dict):
        return out
    toast = d.get("toast")
    if toast is not None and len(list(toast)) >= 3:
        rgb = _norm_rgb(toast, None)
        if rgb is not None:
            ta = d.get("toast_a")
            try:
                ta = max(0, min(255, int(ta)))
            except Exception:
                ta = None
            out["toast"] = [int(v) for v in rgb]
            if ta is not None:
                out["toast_a"] = int(ta)
    return out


def _theme_tokens(mode=None, custom=None):
    """取一套主题 token：色阶只由 mode（深/浅）决定，custom 只覆盖「弹窗底色」。

    旧实现以 custom["panel"] 的亮度选色阶（_lum(base) > 0.5 才用浅色），只要
    theme_custom 里残留深色 panel，切浅色就永远不生效。现在面板底 = 主题定稿值，
    custom 只允许改 toast / toast_a 这一条弹窗支线。
    """
    d = custom or {}
    tk = dict(_THEME_LIGHT if (mode or THEME_DARK) == THEME_LIGHT else _THEME_DARK)
    base = tk["panel"]
    toast = d.get("toast")
    if toast is not None and len(list(toast)) >= 3:
        tk["toast"] = _norm_rgb(toast, base)
    ta = d.get("toast_a")
    if ta is not None:
        try:
            tk["toast_a"] = max(0, min(255, int(ta)))
        except Exception:
            pass
    return tk


def _theme_globals_map(tk):
    """token → 模块级常量名（_apply_theme 用 globals().update 整体赋值）。"""
    return {
        "PANEL_SOLID": tuple(tk["panel"]),
        "PANEL_DARK_A": int(tk["panel_a"]),
        "NT_ALPHA": int(tk["toast_a"]),
        "NT_TEXT_MAIN": tk["nt_main"], "NT_TEXT_SUB": tk["nt_sub"],
        "NT_TEXT_TAG": tk["nt_tag"],
        # 描边颜色支持第 4 位 alpha：浅色主题要用「黑色细边」压住玻璃边界，
        # 纯黑实心描边在浅底上过硬，所以颜色走 bc[:3]、透明度走 bc[3]。
        "GS_BC": tuple(tk["bc"])[:3],
        "GS_BA": (int(tuple(tk["bc"])[3]) if len(tuple(tk["bc"])) >= 4 else 255),
        "GS_BW": float(tk.get("bc_w", 1.0)),
        "GS_HA": int(tk["hi"]),
        "P_ACC": tuple(tk["acc"]), "P_ACC_DIM": tuple(tk["acc_dim"]),
        "P_ACC_INK": tuple(tk["acc_ink"]),
        "GS_SHADOW": tuple(tk["shadow"]),
        "P_CREAM": tk["ink"], "P_C2": tk["ink2"], "P_C3": tk["ink3"],
        "P_C4": tk["ink4"], "P_MARK_COLOR": tk["mark"],
        "P_LINE": tk["line"], "_SW_TRACK_OFF": tk["track_off"],
        "P_CLOSE_FILL": tk["close_fill"], "P_CLOSE_LINE": tk["close_line"],
        "P_CLOSE_INK": tk["close_ink"],
        "P_FOOT_FILL": tk["foot_fill"], "P_FOOT_LINE": tk["foot_line"],
        "P_FOOT_INK": tk["foot_ink"], "P_FOOT_FILL_HOT": tk["foot_fill_hot"],
        "P_FOOT_LINE_HOT": tk["foot_line_hot"], "P_FOOT_INK_HOT": tk["foot_ink_hot"],
        "P_DUR_UNIT_INK": tk["ink"],
        "P_SEG_TRACK": tk["seg_track"], "P_SEG_ON": tk["seg_on"],
        "P_SEG_ON_LINE": tk["seg_on_line"], "P_SEG_INK": tk["seg_ink"],
        "P_SEG_INK_ON": tk["seg_ink_on"], "P_SEG_HOVER": tk["seg_hover"],
        "P_BTN2_FILL": tk["btn2_fill"], "P_BTN2_LINE": tk["btn2_line"],
        "P_BTN2_INK": tk["btn2_ink"], "P_BAR_TRACK": tk["bar_track"],
        # v0.3.7 修复：停留时间展开菜单的底 / 叠加色 / 当前值文字色随主题刷新
        "P_DUR_MENU_BG": tuple(tk["menu_bg"]),
        "P_DUR_MENU_HI": tuple(tk["menu_hi"]),
        "P_DUR_MENU_CUR": tuple(tk["menu_cur"]),
    }


def _clear_theme_caches():
    """清掉所有「颜色已烧进像素」的缓存（漏一个就会出现重影/旧色）。"""
    for _c in (_toast_static_cache, _bg_cache, _text_cache, _PANEL_STATIC_CACHE):
        try:
            _c.clear()
        except Exception as e:
            _note_err("_clear_theme_caches", e)
    try:
        # 面板玻璃底尺寸登记随缓存一起作废；重建时 _render_toast_bg_solid 会重新登记
        _PANEL_TOAST_KEYS.clear()
    except Exception as e:
        _note_err("_clear_theme_caches.panel_keys", e)


def apply_theme(mode=None, custom=None, rebuild=None):
    """应用主题：覆盖颜色常量 → 清图形缓存 → 让面板按新色重建并重绘。"""
    if mode in (THEME_DARK, THEME_LIGHT):
        _THEME_STATE[0] = mode
    if custom is not None:
        # 入口统一清洗：拒绝 panel / panel_a 这类会把面板底钉死在某个色阶的脏键，
        # 保证「theme 决定色阶、custom 只决定弹窗底」这条不变式对所有调用方成立。
        _THEME_STATE[1] = _theme_custom_clean(custom)
    tk = _theme_tokens(_THEME_STATE[0], _THEME_STATE[1])
    globals().update(_theme_globals_map(tk))
    _clear_theme_caches()
    if rebuild is not None:
        try:
            rebuild._apply_theme_rebuild()
        except Exception as e:
            _note_err("apply_theme.rebuild", e)
    return _THEME_STATE[0]


def get_theme():
    """当前主题名（dark / light）。"""
    return _THEME_STATE[0]


def get_theme_custom():
    """当前自定义底色（空 dict 表示整套跟随深浅主题）。"""
    return dict(_THEME_STATE[1] or {})


def _init_theme_from_settings():
    """启动时按设置里的主题恢复（任何异常都退回深色，绝不因主题把程序拖崩）。"""
    try:
        s = load_settings()
        _raw = s.get("theme_custom") or {}
        _clean = _theme_custom_clean(_raw)
        apply_theme(s.get("theme") or THEME_DARK, _clean)
        if _clean != (_raw if isinstance(_raw, dict) else {}):
            # 老版本写进 theme_custom 的 panel / panel_a 属于脏数据，趁启动顺手清掉落盘，
            # 否则下次启动又得在内存里洗一遍（显示虽然已修好，文件里仍留着误导性配置）。
            try:
                _patch_settings(theme_custom=_clean)
            except Exception as e:
                _note_err("_init_theme_from_settings.migrate", e)
    except Exception as e:
        _note_err("_init_theme_from_settings", e)
        apply_theme(THEME_DARK, {})


# ── 底栏左侧：深色｜浅色 分段控件 + 圆形 RGB 色盘选色按钮（方案 B）──
P_SEG_W, P_SEG_H = 88, 20        # 长胶囊：内含「深色」「浅色」两格，高度贴合署名行（By 不理笨笨）
                                 # 宽度按「两字不拥挤」定：格宽 (88-4)/2 = 42，两字墨宽约 24，左右各留 9
                                 # 再压到 80（格 38、留白 7）实测「深/色」贴边，故 88 为下限
P_SEG_PAD = 2                    # 轨道内边距（选中胶囊与轨道边框之间的缝）
P_SEG_PT = 8.25                  # 分段文字字号（与署名同号，两字墨宽约 24，格内留白对称）
P_SEG_OPTS = ((THEME_DARK, "深色"), (THEME_LIGHT, "浅色"))
P_SEG_TRACK = (255, 255, 255, 18)
P_SEG_ON = (255, 255, 255, 40)
P_SEG_ON_LINE = (0, 0, 0, 0)
P_SEG_INK = (242, 237, 228, 170)
P_SEG_INK_ON = (242, 237, 228, 255)
P_SEG_HOVER = (255, 255, 255, 72)
# 弹窗次按钮 / 进度条底槽（深浅两套值由 _apply_theme 覆盖）
P_BTN2_FILL, P_BTN2_LINE, P_BTN2_INK = (255, 255, 255, 243), (255, 255, 255, 255), (30, 26, 22, 255)
P_BAR_TRACK = (255, 255, 255, 30)
P_RGB_NAME = "rgb_btn"


# R2：参与取色窗绘制的颜色常量（主题切换后这些值会变，整窗帧缓存须作废）
_PICK_SIG_CONSTS = (
    "P_CREAM", "P_C2", "P_C3", "P_C4", "P_LINE", "P_ACC", "P_ACC_DIM",
    "P_ACC_INK", "P_SEG_TRACK", "P_SEG_ON", "P_FOOT_FILL", "P_FOOT_LINE",
    "P_BTN2_FILL", "P_BTN2_LINE", "P_BTN2_INK", "P_BAR_TRACK",
    "PANEL_SOLID", "PANEL_DARK_A",
)
# R2：拖动重绘节拍。单帧已降到 8~9ms（区块增量重绘），节拍再压到 0：
# after(0) 只把「一帧」挂到最近的定时器周期，拖动中每秒几十个 Motion 事件
# 由 self._pend 合并成一帧，不再额外叠加 8~16ms 排队等待。
_DRAG_FRAME_MS = 0

_PANEL_STATIC_CACHE = {}               # C2：面板静态层缓存 (round(s,4), theme, 文案指纹) → 层


# ── 动画期快速渲染档 ──
# 超采样倍率是单帧耗时主因：ss=3 时一帧 83ms（≈12fps），ss=1 时 7.8ms（≈100fps）。
# 动画期间降到 1x，收尾再按正常倍率重绘一次，静止画质不受影响。
_FAST_SS = [False]
_TIMER_BOOSTED = [False]


def _boost_timer_resolution():
    """系统定时器粒度提到 1ms。

    默认粒度下 Tk 的 after(8) 实测平均 11.6ms、最大 105ms（帧间隔忽长忽短＝看着卡）；
    提到 1ms 后平均 8.15ms、最大 8.84ms。只调一次，进程退出即恢复。
    """
    if _TIMER_BOOSTED[0]:
        return
    _TIMER_BOOSTED[0] = True
    try:
        import ctypes
        ctypes.WinDLL("winmm").timeBeginPeriod(1)
    except Exception as e:
        try:
            _note_err("_boost_timer_resolution", e)
        except Exception:
            pass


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


def _panel_placeholder():
    """空值占位文案：不带 s，仅示意默认值。"""
    return "默认 %d" % DUR_DEFAULT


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


ROW_TEXT2 = "弹窗停留时间"                 # E2：原「停留时间」
# v0.3.5：新增行 —— 微信自动登录（与行2 同属顶部无分组区，控件同样右对齐）
ROW_TEXT3 = "微信自动登录"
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


def _panel_bubble_geom(s=1.0, text=None):
    """气泡尺寸（逻辑像素）：超采样下量文字墨迹 + 内边距。

    字体像素 = _pt2px(pt, s)*ss，故折回内容区逻辑坐标要除以 ss*s。
    v0.3.5：text 可指定文案（默认「微信自动登录」行），两处气泡共用同一套尺寸规则。
    """
    ss = _panel_ss(s)
    s = float(s) or 1.0
    txt = P_BUBBLE_TXT_LOGIN if text is None else str(text)
    bb = _text_ink(_font_ss(False, P_BUBBLE_PT, s, ss), txt)
    bw = int(round((bb[2] - bb[0]) / float(ss) / s + 2 * P_BUBBLE_PADX))
    bh = int(round((bb[3] - bb[1]) / float(ss) / s + 2 * P_BUBBLE_PADY))
    return bw, bh


def _panel_layout(s=1.0):
    """面板控件逻辑坐标（内容区坐标系，左上原点）。按 s 缓存。

    v0.3.5-beta2：「显示微信窗口」快捷键行整体下线，行2 上移填空；
    顶部只剩「弹窗停留时间」（输入框 + 秒）与「微信自动登录」（开关）两行。
    """
    key_s = round(float(s), 4)
    hit = _LAYOUT_CACHE.get(key_s)
    if hit is not None:
        return hit
    ss = _panel_ss(s)
    right = PANEL_W - P_M
    sw3 = (right - P_SW_W, P_Y_ROW3 - P_SW_H / 2.0, P_SW_W, P_SW_H)
    sw4 = (right - P_SW_W, P_Y_ROW4 - P_SW_H / 2.0, P_SW_W, P_SW_H)
    # v0.3.5：微信自动登录开关（与行2 的控件列右对齐）
    sw_login = (right - P_SW_W, P_Y_ROW_LOGIN - P_SW_H / 2.0, P_SW_W, P_SW_H)
    # v0.3.5-beta2：停留时间从输入框改成「与开关同尺寸的强调色胶囊」（52×30）
    # 原来的 输入框 + 秒 + 插入符 三级结构整体下线，值只通过展开菜单选择。
    # v0.3.5-beta4：停留时间 = 正圆（30×30，直径同开关高）+ 右侧「秒」字，整体右对齐内容区。
    # 值只通过展开菜单选择，圆内只放数字。
    unit_left = right - P_UNIT_W
    cap_x = unit_left - P_UNIT_GAP - P_DUR_CAP_W
    fld = (cap_x, P_Y_ROW2 - P_SW_H / 2.0,
           float(P_DUR_CAP_W), float(P_SW_H))
    dur_unit = (unit_left, P_Y_ROW2 - P_SW_H / 2.0, float(P_UNIT_W), float(P_SW_H))
    # 展开菜单：六项竖排，右缘与正圆右缘对齐，以行中心为锚上下展开（WinUI Flyout 范式）
    menu_w = float(P_DUR_MENU_W)
    menu_h = len(P_DUR_OPTS) * P_DUR_ITEM_H + 2.0 * P_DUR_MENU_PAD
    menu_x = (cap_x + P_DUR_CAP_W) - menu_w
    menu_y = P_Y_ROW2 - menu_h / 2.0
    dur_menu = (menu_x, menu_y, menu_w, menu_h)
    dur_items = [(menu_x, menu_y + P_DUR_MENU_PAD + i * P_DUR_ITEM_H,
                  menu_w, float(P_DUR_ITEM_H)) for i in range(len(P_DUR_OPTS))]

    # E2：两行标题按墨迹左缘严格对齐到 P_M（中文左右 bearing 不一致）
    f_row = _font_ss(False, P_FONT["row"], s, ss)
    bb2 = _text_ink(f_row, ROW_TEXT2)
    # 超采样画布上 1 逻辑像素 = ss*s 画布像素，故 bb 必须除以 ss*s 才是逻辑坐标
    _u = float(ss) * float(s)
    # * 标记按「墨迹左缘」对齐。标记锚点是 lt（排版框左缘），而 * 字形自带
    #        一段左侧留白，直接「墨迹右缘 + P_MARK_GAP」画出来，两行到最后一个字的
    #        视觉间距会一个近一个远；把 * 自身的墨迹左偏移扣掉后，两行统一成真正的
    #        「字墨迹右缘 ↔ * 墨迹左缘 = P_MARK_GAP」。
    bb_mark = _text_ink(_font_ss(False, P_FONT["mark"], s, ss), P_MARK_CHAR)
    _mk_dx = bb_mark[0] / _u
    x2 = P_M - bb2[0] / _u

    # ── v0.3.5：微信自动登录行（行2 下方，与行1 同一套「标签 + * + 悬停气泡 + 开关」范式）──
    bb3 = _text_ink(f_row, ROW_TEXT3)
    x3 = P_M - bb3[0] / _u
    row3_right = x3 + bb3[2] / _u
    row3_top = P_Y_ROW_LOGIN + bb3[1] / _u
    row3_bot = P_Y_ROW_LOGIN + bb3[3] / _u
    label_hover_login = (x3 + bb3[0] / _u - P_LABEL_HIT_PAD_X,
                         row3_top - P_LABEL_HIT_PAD_Y,
                         (bb3[2] - bb3[0]) / _u + 2 * P_LABEL_HIT_PAD_X,
                         (bb3[3] - bb3[1]) / _u + 2 * P_LABEL_HIT_PAD_Y)
    # 两行文字墨迹右缘本身差 1~2px（"口" / "录" 这类字形右侧 bearing 不同），
    # 各自「贴边 + P_MARK_GAP」画星号，两颗星就横向错开 2px，看着不齐。
    # 统一到同一列：取两行右缘的较大者作基准，两行星号共用同一个 x。
    _mark_x = row3_right + P_MARK_GAP - _mk_dx
    mark_login = (_mark_x, row3_top + P_MARK_DY)
    # 该行气泡向上展开，会盖住行2 输入框 —— 用户已确认「气泡弹出时遮住面板其它内容可以接受」
    lbw, lbh = _panel_bubble_geom(s, P_BUBBLE_TXT_LOGIN)
    bubble_login = (P_M, int(round(row3_top - P_BUBBLE_GAP - lbh)), lbw, lbh)


    # v0.3.1：删除最小化，右上角只留一枚独立的关闭胶囊（不再合并长胶囊、无竖线分隔）。
    #   胶囊右边界与右侧控件列对齐（right = PANEL_W - P_M），垂直居中于标题行。
    ctrl_w = P_CTRL_CELL_W
    ctrl_x = right - ctrl_w
    ctrl_y = P_Y_TITLE - P_CTRL_H / 2.0
    ctrlbar = (ctrl_x, ctrl_y, float(ctrl_w), float(P_CTRL_H))
    close_box = (ctrl_x, ctrl_y, float(ctrl_w), float(P_CTRL_H))

    # ── 底栏第一行：「发送一条测试弹窗」白胶囊（宽按墨迹自适应，圆角=半高）──
    _gw_w = int(math.ceil(
        _panel_ink_w(s, False, P_FONT["btn"], "发送一条测试弹窗", ss)
        + 2 * P_GHOST_PADX - 1e-6))

    # ── 底栏第二行：GitHub / 检测更新 拆成两枚独立胶囊，与上一行同宽、左右平分 ──
    _ln_y = float(P_Y_GHOST + P_GHOST_H + P_FOOT_GAP)
    _ln_gap = 8.0
    _ln_w = (float(_gw_w) - _ln_gap) / 2.0
    gh_btn = (float(P_M), _ln_y, _ln_w, float(P_LINK_H))
    upd_btn = (float(P_M + _ln_w + _ln_gap), _ln_y, _ln_w, float(P_LINK_H))
    _link_box = (float(P_M), _ln_y, float(_gw_w), float(P_LINK_H))

    # ── 关机圆钮：直径 = 测试按钮高 48 + 链接胶囊高 24 = 72，在底栏块内垂直居中，仍为正圆 ──
    _prim_d = float(P_GHOST_H + P_LINK_H)
    _blk_top = float(P_Y_GHOST)
    _blk_bot = _ln_y + P_LINK_H
    _prim_y = _blk_top + ((_blk_bot - _blk_top) - _prim_d) / 2.0

    # ── 深浅色长胶囊：挪到原 GitHub/检测更新 所在的标题下方行，高度贴合署名行 ──
    theme_seg = (float(P_M), float(P_Y_LINK) - P_SEG_H / 2.0,
                 float(P_SEG_W), float(P_SEG_H))
    _half = (P_SEG_W - 2.0 * P_SEG_PAD) / 2.0
    theme_dark = (theme_seg[0] + P_SEG_PAD, theme_seg[1] + P_SEG_PAD,
                  _half, P_SEG_H - 2.0 * P_SEG_PAD)
    theme_light = (theme_dark[0] + _half, theme_dark[1], _half, theme_dark[3])
    # 「修改弹窗颜色」右侧：RGB 渐变胶囊，与开关列右缘、等高完全对齐
    rgb_btn = (float(right - P_RGB_W), float(P_Y_COLOR - P_RGB_H / 2.0),
               float(P_RGB_W), float(P_RGB_H))

    out = {
        "sw_tray": sw3,
        "sw_auto": sw4,
        "sw_login": sw_login,
        "field": fld,
        "ctrlbar": ctrlbar,
        "close": close_box,
        "gh_btn": gh_btn,
        "upd_btn": upd_btn,
        # v0.3.5beta1：底栏左侧主题分段控件 + 色盘按钮
        "theme_seg": theme_seg,
        "theme_dark": theme_dark,
        "theme_light": theme_light,
        "rgb_btn": rgb_btn,
        "ghost": (float(P_M), float(P_Y_GHOST), float(_gw_w), float(P_GHOST_H)),
        "primary": (float(right - _prim_d), float(_prim_y),
                    float(_prim_d), float(_prim_d)),
        "link_box": _link_box,
        "titlebar": (0, 0, PANEL_W, P_Y_TITLE + 24),
        "unit_left": unit_left,
        "dur_unit": dur_unit,
        "dur_menu": dur_menu,
        "dur_items": dur_items,
        # v0.3.5：微信自动登录行的命中区 / * 标记 / 气泡
        "label_hover_login": label_hover_login,
        "mark_login": mark_login,
        "bubble_login": bubble_login,
        "row_x3": x3,
        "row3_right": row3_right,
        "row3_top": row3_top,
        "row3_bot": row3_bot,
        "row_x2": x2,
    }
    _LAYOUT_CACHE[key_s] = out
    return out


def _panel_static_text_key():
    """静态层依赖的固定文案指纹（C2：文案一变缓存自动失效）。

    仅收静态层真正绘制的常量文案；hk_text / dur_text / 状态行 / 版本号 /
    录制·悬停·开关态均在动态层，进键会导致每次状态变化都重建，故不纳入。
    """
    return (ROW_TEXT2, ROW_TEXT3, P_MARK_CHAR, "修改弹窗颜色", "系统", "托盘图标",
            "开机自启", "发送一条测试弹窗",
            "WeChatNotifier", ver_text(), P_AUTHOR)


def _panel_static_layer(s, theme="dark"):
    """C2：面板静态层（不随录制/悬停/开关/输入变化的形状与文字），按 s 缓存。

    B 方案（字体）：形状与文字画在**同一张** PANEL_SS 倍超采样画布上（坐标一律
    x*s*K），最后一次性 LANCZOS 下采样到物理像素。小字不再被 FreeType 按整像素
    栅格化吸附，笔画粗细均匀；文字不加任何投影（投影会把笔画糊灰）。

    ⚠ 以下内容一律不得进入静态层，只能由 _panel_render_controls 画在动态层：
      · 三枚开关的底与旋钮（login_on / tray_on / auto_on）
      · 停留时间 dur_text / 占位 / 插入符（editing）
      · 状态行文字与连接圆点（connected / wechat_ver）
      · 行标签悬停气泡（label_hover，仅「微信自动登录」行）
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

    # ── 静态形状：测试弹窗白胶囊 / 退出圆形按钮 / GitHub｜检测更新 合并胶囊 ──
    gx_, gy_, gw_, gh_ = L["ghost"]
    # 方案 B：测试弹窗胶囊固定纯白 #FFFFFF，浅色主题下同样为纯白（不随主题反色）
    rr(gx_, gy_, gw_, gh_, gh_ / 2.0, fill=(255, 255, 255, 255),
       outline=(0, 0, 0, 26), width=1.0)
    qx_, qy_, qw_, qh_ = L["primary"]
    rr(qx_, qy_, qw_, qh_, qw_ / 2.0, fill=P_ACC)
    # 退出按钮 = 关机（电源）符号：顶部留缺口的圆环 + 一根竖线，与 tray 里的 power 图标同源比例
    _qx, _qy = qx_ + qw_ / 2.0, qy_ + qh_ / 2.0
    _ps = 19.0 * (qw_ / 48.0)       # 电源图标外框（以 48 直径为基准，随圆钮等比放大）
    _pk = _ps / 48.0
    _pr = 18.8 * _pk                # 圆环半径（与 _mask_power 同比例）
    _pw = max(1, px(2.2))           # 描边宽度
    d.arc([px(_qx - _pr), px(_qy - _pr), px(_qx + _pr), px(_qy + _pr)],
          start=-59.3, end=239.3, fill=P_ACC_INK, width=_pw)
    d.line([px(_qx), px(_qy - 20.0 * _pk), px(_qx), px(_qy)],
           fill=P_ACC_INK, width=_pw)
    # 链接胶囊底板：GitHub / 检测更新 两枚独立胶囊，各画各的（文字在动态层画）
    for _ln in ("gh_btn", "upd_btn"):
        _ax, _ay, _aw, _ah = L[_ln]
        rr(_ax, _ay, _aw, _ah, _ah / 2.0,
           fill=P_FOOT_FILL, outline=P_FOOT_LINE, width=1.0)

    # ── v0.3.1 方案 D：关闭胶囊改为「常态 / 悬停」两态，底板与 × 一律在动态层落笔；
    #   静态层不再画它，避免悬停半透明底叠在静态实色底上导致颜色算不准、也更省缓存重建。

    # ── 静态文字（同一张超采样画布，随形状一起下采样）──
    ft_title = F(True, P_FONT["title"])
    ft_ver = F(False, P_FONT["ver"])
    ft_author = F(False, P_FONT["author"])
    ft_group = F(False, P_FONT["group"])
    ft_row = F(False, P_FONT["row"])
    ft_ghost = F(False, P_FONT["btn"])
    ft_mark = F(False, P_FONT["mark"])
    tw_title = _panel_ink_width(ft_title, "WeChatNotifier") / float(K * s)

    # E3：电源图标 + 文字作为整体在 primary 按钮内水平居中（按墨迹宽计算）

    mx3_, my3_ = L["mark_login"]
    items = [
        (P_M, P_Y_TITLE, "WeChatNotifier", ft_title, P_CREAM, "lm"),
        (P_M + tw_title + 10, P_Y_TITLE + 1, ver_text(), ft_ver, P_C3, "lm"),
        (right, P_Y_STATUS, P_AUTHOR, ft_author, P_C3, "rm"),
        (L["row_x2"], P_Y_ROW2, ROW_TEXT2, ft_row, P_CREAM, "lm"),
        (L["row_x3"], P_Y_ROW_LOGIN, ROW_TEXT3, ft_row, P_CREAM, "lm"),
        (P_M, P_Y_COLOR, "修改弹窗颜色", ft_row, P_CREAM, "lm"),
        (P_M, P_Y_G2, "系统", ft_group, P_C3, "lm"),
        (P_M, P_Y_ROW3, "托盘图标", ft_row, P_CREAM, "lm"),
        (P_M, P_Y_ROW4, "开机自启", ft_row, P_CREAM, "lm"),
        (gx_ + gw_ / 2.0, gy_ + gh_ / 2.0, "发送一条测试弹窗",
         ft_ghost, (26, 26, 28, 255), "mm"),
        (mx3_, my3_, P_MARK_CHAR, ft_mark, P_MARK_COLOR, "lt"),
    ]
    for x, y, t, ft, c, a in items:
        T(x, y, t, ft, c, a)

    out = lay.resize((W, H), Image.LANCZOS)

    # 方案C：退出按钮改为圆形 × 图标（静态层已描线），不再叠加电源图标

    _PANEL_STATIC_CACHE[key] = out
    logd("[面板] 静态层重建 s=%s ss=%s theme=%s" % (s, ss, key[1]))
    return out


# ── v0.3.5 开关动效（方案 A：旋钮半开 + 轨道流光）──
_SW_TRACK_OFF = (255, 255, 255, 34)        # 关态轨道（沿用原配色）
_SW_KNOB = (250, 247, 241, 255)            # 旋钮
# beta5：动画跑完但操作尚未生效时，旋钮压暗到这个色（明度约 0.68，肉眼一眼看出「还锁着」）
_SW_KNOB_DIM = (176, 171, 163, 255)

# ── v0.3.5-beta2 果冻开关（Jelly Toggle）──
# 参数取自 windows-ui-kit / numbers.md：横向开关 k=250、ζ=0.6，积分按 8 子步。
# 只动形变（位移 / 拉伸 / 尾巴长度 / 透明度），轨道外框尺寸恒定不变。
SW_K = 250.0                    # 弹簧刚度 k（ω0 = √k ≈ 15.8 rad/s）
SW_ZETA = 0.6                   # 阻尼比（带回弹）
SW_K_STRETCH = 320.0            # 拉伸弹簧刚度（比位移更硬，形变不拖尾）
SW_ZETA_STRETCH = 0.62          # 拉伸阻尼比
SW_K_TRACK = 200.0             # 轨道填充弹簧刚度
SW_ZETA_TRACK = 0.90            # 轨道填充阻尼比（几乎无回弹）
SW_SUB = 8                      # 每帧积分子步
SW_FPS_MS = 8                   # 动效帧间隔（beta6：帧数翻倍，16ms → 8ms）
SW_PRESS = 0.96                 # 方案 B：按下缩到 96%，松开回 1.0
# 按压回弹专用弹簧：开关旋钮继续用 SW_K/SW_ZETA（较软的果冻节奏），按压要干脆，
# 单独给一组更硬的参数，不动开关那套观感。
#   ω0 = √PRESS_K ≈ 49 rad/s，ζ = 0.65 → 过冲已达阻尼上限（峰值 1.002，约 5% 按压深度），
#   实测按下最低点 0.9675、松手最高点 1.0020、按下到完全回稳 130ms（8ms 帧，5 次复测一致）。
PRESS_K = 2400.0                # 按压弹簧刚度
PRESS_ZETA = 0.65               # 按压阻尼比（过冲可见、不振荡）
PRESS_SETTLE_TOL = 0.0025       # 回稳判据：与目标值差 ≤0.25%（亚像素）
PRESS_SETTLE_VEL = 0.05         # 回稳判据：速度 ≤0.05 /s
SW_PRESS_MS = 40                # 按下到落动作之间留给回弹的时间（原 130ms 太黏）
SW_STRETCH_MAX = 13.0           # 旋钮横向最大拉伸量（逻辑像素）
SW_TAIL_MAX = 11.0              # 果冻尾巴最大长度（逻辑像素）
SW_HOLD_STRETCH = 0.10          # 生效等待期保持的长胶囊拉伸比例
SW_WOBBLE_HZ = 4.2              # 等待期尾部抖动频率（Hz）
SW_WOBBLE_A = 1.6               # 等待期尾部抖动幅度（逻辑像素）
# beta11：最短动效时长压到只够看清「按下去了」（120ms）。锁定时间 = 真实生效耗时，
# 不再为观感人为拉长（旧版关方向硬等 950ms，连点会觉得点了没反应、随后又自己弹一下）。
SW_SETTLE_MIN_MS = 120
SW_SETTLE_MIN_MS_OFF = 120


def _sw_step(x, v, target, k, zeta, dt, sub=SW_SUB):
    """半隐式欧拉积分一个弹簧：a = -k(x-target) - 2ζ√k·v（与 windows-ui-kit 一致）。"""
    c = 2.0 * zeta * math.sqrt(k)
    h = max(1e-4, dt) / max(1, int(sub))
    for _ in range(max(1, int(sub))):
        v += (-k * (x - target) - c * v) * h
        x += v * h
    return x, v


def _clamp01(v):
    """把值夹到 [0,1]。"""
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else float(v))


def _sw_mix(c1, c2, t):
    """两色按 t（0~1）线性插值（含 alpha），用于开关中途色。"""
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    return tuple(int(round(c1[i] + (c2[i] - c1[i]) * t)) for i in range(4))


def _sw_draw(d, px, rr, x, y, tw, th, on, a=None):
    """画一枚果冻开关（Jelly Toggle）。

    轨道外框 tw×th 恒定不变，只做形变：
      pos      旋钮中心相对轨道的位置 0~1（由弹簧积分驱动）
      track    轨道底色开度 0~1（灰 → 强调色）
      stretch  旋钮横向拉长比例 0~1（0 = 正圆，1 = 长胶囊）
      dim      旋钮压暗比例 0~1（1 = 「已到位但尚未生效」，压到 _SW_KNOB_DIM）
    v0.3.5-beta3：拖影尾巴（old tail_len / tail_alpha / tail_ct）已整段下线，
    a 里这些键即使存在也被忽略，果冻观感只靠位移 + 拉伸 + 体积守恒。
    v0.3.5-beta6：轨道下方的结果短横（绿/琥珀）已整段下线，结果只靠 dim 表达。
    a=None 即静态绘制（与旧版观感一致）。
    """
    pos = 1.0 if on else 0.0
    trk = 1.0 if on else 0.0
    stretch = 0.0
    dim = 0.0
    if a:
        pos = float(a.get("pos", pos))
        trk = float(a.get("track", trk))
        stretch = float(a.get("stretch", 0.0) or 0.0)
        dim = float(a.get("dim", 0.0) or 0.0)
    pos = max(0.0, min(1.0, pos))
    trk = max(0.0, min(1.0, trk))
    dim = max(0.0, min(1.0, dim))
    rr(x, y, tw, th, th / 2.0, fill=_sw_mix(_SW_TRACK_OFF, P_ACC, trk))

    knob0 = th - 8.0
    travel = tw - knob0 - 8.0
    cx = x + 4.0 + knob0 / 2.0 + travel * pos
    # 拉长量受「到轨道内框的距离」约束：贴边时自动收敛，旋钮永不越出轨道
    room = min(cx - (x + 3.0), (x + tw - 3.0) - cx)
    extra = stretch * SW_STRETCH_MAX
    extra = max(0.0, min(extra, max(0.0, 2.0 * (room - knob0 / 2.0) + 2.0)))
    kw = knob0 + extra
    # 果冻体积守恒：横向拉长 → 纵向轻微收缩
    kh = knob0 * (1.0 - 0.15 * min(1.0, extra / max(1e-6, SW_STRETCH_MAX)))
    kx = cx - kw / 2.0
    ky = y + (th - kh) / 2.0

    # ── v0.3.5-beta3：拖影尾巴整段下线，只保留旋钮位移 + 拉伸的果冻形变 ──
    # （旧版在这里画从旋钮后缘伸出的三段渐隐拖影；用户确认不需要，已删除）
    # 状态机里的 tail_* 字段仍保留但不再参与绘制，避免影响既有动画时序。

    rr(kx, ky, kw, kh, min(kw, kh) / 2.0,
       fill=_sw_mix(_SW_KNOB, _SW_KNOB_DIM, dim) if dim > 0.001 else _SW_KNOB)


def _panel_render_sw_patch(s, key_, on, a):
    """只渲染一枚开关周边的绘制层（RGBA，透明底），返回 (图层, (内容区物理 x, y))。

    动效逐帧重绘用：调用方拿 self.bg 同区域做底，再叠这层，避免整面板约 62ms 的重绘。
    """
    from PIL import Image, ImageDraw
    ss = _panel_ss(s)
    K = ss
    W, H = _scale_px(PANEL_W, s), _scale_px(PANEL_H, s)
    x, y, tw, th = _panel_layout(s)[key_]
    pad = 8.0
    lx, ly = x - pad, y - pad
    sx, sy = _scale_px(lx, s), _scale_px(ly, s)
    pw = max(1, min(_scale_px(tw + pad * 2, s), W - sx))
    ph = max(1, min(_scale_px(th + pad * 2 + 4, s), H - sy))
    lay = Image.new("RGBA", (pw * K, ph * K), (0, 0, 0, 0))
    d = ImageDraw.Draw(lay)

    def px(v):
        return int(round((v - lx) * K * s))

    def py(v):
        return int(round((v - ly) * K * s))

    def ln(v):
        return max(1, int(round(v * K * s)))

    def rr(x_, y_, w_, h_, r_, fill=None, outline=None, width=1.0):
        d.rounded_rectangle([px(x_), py(y_), px(x_ + w_) - 1, py(y_ + h_) - 1],
                            radius=max(1, ln(r_)), fill=fill, outline=outline,
                            width=ln(width))

    _sw_draw(d, px, rr, x, y, tw, th, on, a)
    return lay.resize((pw, ph), Image.LANCZOS), (sx, sy)


# ── v0.3.5beta1：圆形 RGB 色盘图标（经典色相环）──


# ── v0.3.8：面板渲染间隙保活消息泵 ──
# 整帧渲染期间主线程被占满，Windows 会把窗口标记为「未响应」。这里只在绘制循环
# 之间的空隙把队列里可安全丢弃/重算的几类消息取出派发一次；遇到其它任何消息立即
# 退出（不消费、不回投），所以输入消息零丢失；派发期间以 busy 标志防重入。
_PUMP_STATE = {"busy": False, "api": None, "ctypes": None, "msg": None}


def _pump_keepalive():
    """渲染循环间隙抽空 Windows 消息队列，避免窗口被标记「未响应」。

    仅处理 WM_NULL(0x0000) / WM_PAINT(0x000F) / WM_TIMER(0x0113) /
    WM_ERASEBKGND(0x0014)，其它消息原样留在队列（输入零丢失、零重入）。
    单次最多派发 64 条；异常全部吞掉；非 Windows 平台直接返回。
    """
    if sys.platform != "win32":
        return
    if _PUMP_STATE["busy"]:
        return
    try:
        if _PUMP_STATE["api"] is None:
            import ctypes
            from ctypes import wintypes
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            u32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                         wintypes.UINT, wintypes.UINT, wintypes.UINT]
            u32.PeekMessageW.restype = wintypes.BOOL
            u32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
            u32.TranslateMessage.restype = wintypes.BOOL
            u32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
            u32.DispatchMessageW.restype = ctypes.c_ssize_t
            _PUMP_STATE["ctypes"] = ctypes
            _PUMP_STATE["msg"] = wintypes.MSG()
            _PUMP_STATE["api"] = u32
        ctypes = _PUMP_STATE["ctypes"]
        msg = _PUMP_STATE["msg"]
        u32 = _PUMP_STATE["api"]
        p_msg = ctypes.byref(msg)
        _SAFE_TYPES = (0x0000, 0x000F, 0x0113, 0x0014)
        _PUMP_STATE["busy"] = True
        try:
            for _ in range(64):
                if not u32.PeekMessageW(p_msg, None, 0, 0, 0):
                    break
                if int(msg.message) not in _SAFE_TYPES:
                    break
                if not u32.PeekMessageW(p_msg, None, 0, 0, 1):
                    break
                u32.TranslateMessage(p_msg)
                u32.DispatchMessageW(p_msg)
        finally:
            _PUMP_STATE["busy"] = False
    except Exception:
        _PUMP_STATE["busy"] = False


def _panel_render_controls(s, st):
    """渲染面板控件层（RGBA，尺寸 = 内容区物理像素）。

    st 键：duration / editing / tray_on / auto_on / login_on / connected /
            wechat_ver / cap_hover / label_hover / caret_on / upd_txt / sw_anim
    B 方案：形状与文字画在同一张 PANEL_SS 倍画布上，最后 LANCZOS 下采样。
    静态玻璃底板不在此处生成，由调用方缓存后叠加。
    """


    from PIL import Image, ImageDraw
    ss = _panel_ss(s)
    if _FAST_SS[0]:
        ss = 1          # 动画期不超采样：单帧 83ms → 8ms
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
    hov = st.get("cap_hover") or ""

    # ── 形状层：三枚开关（动效态由 st["sw_anim"] 注入，静态时 a=None 原样绘制）──
    _anim = st.get("sw_anim") or {}
    for key_, on in (("sw_login", bool(st.get("login_on"))),
                     ("sw_tray", bool(st.get("tray_on"))),
                     ("sw_auto", bool(st.get("auto_on")))):
        x, y, tw, th = L[key_]
        _sw_draw(d, px, rr, x, y, tw, th, on, _anim.get(key_))
    _pump_keepalive()

    # ── v0.3.5-beta4：停留时间 = 正圆（30×30，直径同开关高）+ 右侧「秒」字 ──
    fx_, fy_, fw_, fh_ = L["field"]
    _dmenu = st.get("dur_menu") or {}
    _mp = max(0.0, min(1.0, float(_dmenu.get("p", 0.0) or 0.0)))
    cap_hot = (hov == "field") or _mp > 0.5
    cap_fill = _sw_mix(P_ACC, (255, 255, 255, 255), 0.08 if cap_hot else 0.0)
    rr(fx_, fy_, fw_, fh_, fh_ / 2.0, fill=cap_fill,
       outline=(255, 255, 255, 86 if cap_hot else 46), width=1.0)

    # ── 方案C：状态行（圆点 + 「微信 x.x.x · 已连接」）整行删除，位置改放链接胶囊 ──
    dur = st.get("duration") or str(DUR_DEFAULT)
    # v0.3.5-beta4：圆内只放数字（白字 + 圆润字体），圆右侧跟一枚「秒」字
    T(fx_ + fw_ / 2.0, fy_ + fh_ / 2.0 + P_DUR_CAP_DY, str(dur),
      _dur_cap_font(P_DUR_CAP_PT, s, ss), P_DUR_CAP_INK, "mm")
    ux_, uy_, uw_, uh_ = L["dur_unit"]
    T(ux_ + uw_ / 2.0, uy_ + uh_ / 2.0 + P_DUR_CAP_DY, "秒",
      F(False, P_DUR_UNIT_PT),
      (255, 255, 255, 255) if cap_hot else P_DUR_UNIT_INK, "mm")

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

    # ── v0.3.5beta1：底栏左侧「深色｜浅色」分段控件 + RGB 色盘胶囊 ──
    #  分段控件的选中态随主题变，故不进静态层，一律在动态层落笔。
    #  v0.3.5beta8：高亮只落在「深色 / 浅色」各自那枚小胶囊上 —— 大胶囊轨道永远只画
    #  静态底色，不再随悬停提亮、也不加描边，避免整条大胶囊看起来被一起点亮。
    _cur_theme = st.get("theme") or THEME_DARK
    _sx, _sy, _sw, _sh = L["theme_seg"]
    rr(_sx, _sy, _sw, _sh, _sh / 2.0, fill=P_SEG_TRACK, outline=None, width=1.0)
    _ft_seg = F(False, P_SEG_PT)
    for _mode, _lab in P_SEG_OPTS:
        _cx, _cy, _cw, _ch = L["theme_" + _mode]
        _on = (_cur_theme == _mode)
        if _on:
            # 选中格吃强调色面（与底栏主按钮同源），深墨字，状态一眼可判
            rr(_cx, _cy, _cw, _ch, _ch / 2.0, fill=P_ACC,
               outline=None, width=1.0)
        elif hov == ("theme_" + _mode):
            # 未选中格只在自己头上有鼠标时亮一下，范围严格等于小胶囊
            rr(_cx, _cy, _cw, _ch, _ch / 2.0, fill=P_SEG_HOVER, outline=None, width=1.0)
        T(_cx + _cw / 2.0, _cy + _ch / 2.0 + 0.3, _lab, _ft_seg,
          P_ACC_INK if _on else P_SEG_INK, "mm")
    _pump_keepalive()

    # 「修改弹窗颜色」右侧：与果冻开关完全同尺寸的胶囊（52×30）
    #   beta8 起由「整条彩虹渐变条」改为开关语义：关闭态灰轨道 + 左侧色块旋钮（= 当前弹窗
    #   底色）+ 右侧向下展开箭头。旋钮尺寸/位置沿用开关公式（直径 = 高 - 8，停在关闭位），
    #   与其余开关视觉同一套；点击整枚胶囊直接唤起选色窗口。
    _rx, _ry, _rw, _rh = L["rgb_btn"]
    _rhot = (hov == P_RGB_NAME)
    rr(_rx, _ry, _rw, _rh, _rh / 2.0,
       fill=P_FOOT_FILL_HOT if _rhot else _SW_TRACK_OFF,
       outline=P_FOOT_LINE_HOT if _rhot else P_FOOT_LINE, width=1.0)
    try:
        _tkc = _theme_tokens(st.get("theme") or THEME_DARK, get_theme_custom())
        _tcol = tuple(int(v) for v in (_tkc.get("toast") or _tkc["panel"])[:3])
        # beta12：面板底色 —— 底栏半透明胶囊的悬停字色要靠它合成真实底色
        _pbg = tuple(int(v) for v in (_tkc.get("panel") or (20, 20, 22))[:3])
    except Exception:
        _tcol = (20, 20, 22)
        _pbg = (20, 20, 22)
    _kd = _rh - 8.0
    _kx, _ky = _rx + 4.0, _ry + (_rh - _kd) / 2.0
    rr(_kx, _ky, _kd, _kd, _kd / 2.0, fill=_tcol + (255,),
       outline=(0, 0, 0, 92), width=1.0)
    rr(_kx, _ky, _kd, _kd, _kd / 2.0, fill=None,
       outline=(255, 255, 255, 205), width=1.0)
    # 右侧向下展开箭头（chevron）：悬停时下移 0.4 逻辑像素，给一点「可展开」的微反馈
    _acx = _rx + _rw - 9.0
    _acy = _ry + _rh / 2.0 - 0.4 + (0.4 if _rhot else 0.0)
    _aw, _ah = 3.6, 2.2
    _aink = P_CREAM if _rhot else P_C2
    d.line([px(_acx - _aw), px(_acy - _ah), px(_acx), px(_acy + _ah)],
           fill=_aink, width=max(1, px(1.5)))
    d.line([px(_acx), px(_acy + _ah), px(_acx + _aw), px(_acy - _ah)],
           fill=_aink, width=max(1, px(1.5)))

    # ── v0.3.5beta5：底栏「发送一条测试弹窗」胶囊与关机圆钮的悬停高亮 ──
    #   这两枚的形状与文字都画在静态层，动态层只叠一层半透明高光；
    #   胶囊文字会被高光压灰，所以悬停时在动态层再补画一遍字。
    #   beta12：这枚胶囊是恒定纯白（不随主题反色），悬停高光也是白的，
    #   原来照抄 P_FOOT_INK_HOT 画亮字 → 白底白字看不见。改为按悬停后
    #   的真实底色亮度取字色：白底必然落到深墨 (26,26,28)，与静态层一致。
    _gx, _gy, _gw, _gh = L["ghost"]
    # beta13：门禁探测期间这枚胶囊锁死（点击在 _on_press 里就被吃掉，连按压回弹
    # 都不播）。静态层画的白胶囊与「发送一条测试弹窗」是烘焙进底图的，盖不住就
    # 只能重画：这里用一块不透明的暗灰胶囊把静态层那层白底压掉，再按同一字体、
    # 同一坐标把文案重画一遍（只把字色降成暗灰）。
    # 关键在于「盖住白底」与「重画文字」必须同一帧完成 —— 只盖不画会让文案消失
    # 一瞬再回来，用户看到的就是闪烁。
    # 注意：本函数是模块级函数，没有 self —— 忙碌标记必须从 state 字典里取
    _g_busy = bool(st.get("test_busy"))
    if _g_busy:
        _bpad = max(2, px(2.0))                      # 外扩，压干净静态层的白边与淡描边
        _btw = max(1, px(_gw)) + 2 * _bpad
        _bth = max(1, px(_gh)) + 2 * _bpad
        _hgb = Image.new("RGBA", (_btw, _bth), (0, 0, 0, 0))
        ImageDraw.Draw(_hgb).rounded_rectangle(
            [0, 0, _btw - 1, _bth - 1], radius=max(1, px(_gh / 2.0) + _bpad),
            fill=(200, 200, 207, 255), outline=(0, 0, 0, 34),
            width=max(1, px(1.0)))
        lay.alpha_composite(_hgb, (px(_gx) - _bpad, px(_gy) - _bpad))
        # 文案同位置同字重重画，只降字色 → 不闪、只是变暗
        T(_gx + _gw / 2.0, _gy + _gh / 2.0, "发送一条测试弹窗",
          F(False, P_FONT["btn"]), (126, 126, 134), "mm")
    elif hov == "ghost":
        _htw, _hth = max(1, px(_gw)), max(1, px(_gh))
        _hlg = Image.new("RGBA", (_htw, _hth), (0, 0, 0, 0))
        # 白胶囊叠白高光等于没变化，悬停反馈改由一圈淡墨描边承担（只加边框，不压字）
        ImageDraw.Draw(_hlg).rounded_rectangle(
            [0, 0, _htw - 1, _hth - 1], radius=max(1, px(_gh / 2.0)),
            fill=(255, 255, 255, 46), outline=(26, 26, 28, 64),
            width=max(1, px(1.2)))
        lay.alpha_composite(_hlg, (px(_gx), px(_gy)))
        # 白胶囊（纯白填充）叠高光后仍是白底 → 字色自适应必取深墨
        _g_ink = _ink_on_bg(_blend_rgba(P_FOOT_FILL_HOT, (255, 255, 255)))
        T(_gx + _gw / 2.0, _gy + _gh / 2.0, "发送一条测试弹窗",
          F(False, P_FONT["btn"]), _g_ink, "mm")
    _qx5, _qy5, _qw5, _qh5 = L["primary"]
    if hov == "primary":
        _htw, _hth = max(1, px(_qw5)), max(1, px(_qh5))
        _hlp = Image.new("RGBA", (_htw, _hth), (0, 0, 0, 0))
        # v0.3.5beta6：白 42 → 76 并补一圈亮描边。42 叠在强调色实心圆上只提亮约 5%，
        # 实测肉眼分不出悬停态；76 加描边后边缘出现明确轮廓，电源符号仍能看清
        ImageDraw.Draw(_hlp).ellipse([0, 0, _htw - 1, _hth - 1],
                                     fill=(255, 255, 255, 76),
                                     outline=P_FOOT_LINE_HOT,
                                     width=max(1, px(1.4)))
        lay.alpha_composite(_hlp, (px(_qx5), px(_qy5)))

    # ── 底栏第二行：GitHub / 检测更新 两枚独立胶囊文字，悬停整枚提亮 ──
    ft_foot = F(False, P_FOOT_PT)
    for _nm, _txt in ((P_FOOT_GH_NAME, P_FOOT_GH_TXT),
                      (P_FOOT_UPD_NAME, st.get("upd_txt") or P_FOOT_UPD_TXT)):
        _bx, _by, _bw, _bh = L[_nm]
        _hot = (hov == _nm)
        if _hot:
            _tw, _th = max(1, px(_bw)), max(1, px(_bh))
            _hl = Image.new("RGBA", (_tw, _th), (0, 0, 0, 0))
            _hd = ImageDraw.Draw(_hl)
            _hd.rounded_rectangle([0, 0, _tw - 1, _th - 1],
                                  radius=max(1, px(P_FOOT_R)), fill=P_FOOT_FILL_HOT)
            lay.alpha_composite(_hl, (px(_bx), px(_by)))
        # beta12：半透明胶囊的悬停字色同样走亮度自适应 —— 深色主题是暗底配亮字，
        # 浅色主题（胶囊是极淡的白填充）会落到深墨字，不再出现「白底浅字」。
        # 常态也一起自适应，否则切到浅色主题时常态就已经看不清了。
        _b_ink = _foot_ink_for(P_FOOT_FILL, P_FOOT_FILL_HOT, _pbg, _hot)
        T(_bx + _bw / 2.0, _by + _bh / 2.0 + 0.4, _txt, ft_foot, _b_ink, "mm")
    _pump_keepalive()

    # ── 气泡层（悬停行标签满 100ms 后显示；v0.3.5-beta2 只剩「微信自动登录」行）──
    if st.get("label_hover"):
        bx_, by_, bw_, bh_ = L["bubble_login"]
        _btxt = P_BUBBLE_TXT_LOGIN
        d.rounded_rectangle(
            [px(bx_), px(by_), px(bx_ + bw_) - 1, px(by_ + bh_) - 1],
            radius=max(1, px(P_BUBBLE_R)), fill=P_BUBBLE_FILL,
            outline=P_BUBBLE_LINE, width=max(1, px(1.0)))
        T(bx_ + P_BUBBLE_PADX, by_ + bh_ / 2.0, _btxt,
          F(False, P_BUBBLE_PT), P_BUBBLE_COLOR, "lm")

    # ── v0.3.5-beta2：停留时间展开菜单（WinUI Flyout 范式）──
    # 步骤：胶囊左缘不动 → 菜单以胶囊中心为锚上下张开（高度揭示 + 淡入）
    #       → 六个选项从胶囊方向滑入各自槽位（逐项 stagger）→ 当前值带强调色标记。
    _dmenu = st.get("dur_menu") or {}
    _mp = max(0.0, min(1.0, float(_dmenu.get("p", 0.0) or 0.0)))
    if _mp > 0.004:
        _mhot = int(_dmenu.get("hover", -1))
        _mcur = int(_dmenu.get("cur", DUR_DEFAULT) or DUR_DEFAULT)
        mx_, my_, mw_, mh_ = L["dur_menu"]
        LW = max(1, int(round(mw_ * s * K)))
        LH = max(1, int(round(mh_ * s * K)))
        ml = Image.new("RGBA", (LW, LH), (0, 0, 0, 0))
        md = ImageDraw.Draw(ml)

        def mpx(v):
            return int(round(v * s * K))

        def mrr(x0, y0, w0, h0, r0, fill=None, outline=None, width=1.0):
            md.rounded_rectangle([mpx(x0), mpx(y0), mpx(x0 + w0) - 1,
                                  mpx(y0 + h0) - 1],
                                 radius=max(1, mpx(r0)), fill=fill,
                                 outline=outline, width=max(1, mpx(width)))

        # beta6：菜单底改成完全不透明，杜绝「鼠标移上去能透视到下一层」
        # beta7：PIL 的 ImageDraw 画 RGBA 图是「直接写像素」，不做 alpha 混合 ——
        #   写 (255,255,255,30) 等于把该处 alpha 覆盖成 30，高光条就成了透明洞，
        #   鼠标一悬停直接透视到下层窗口。菜单内所有半透明色一律预混成不透明实色。
        # v0.3.7：底色 / 叠加色 / 当前值字色改为主题常量（浅色主题下原写死深底 +
        #   深墨字会不可读）。深色主题取值与改前逐像素相同。
        _MBG = tuple(P_DUR_MENU_BG)

        def _mblend(alpha, c=None):
            """把 c 按 alpha(0~255) 预混到菜单底色上，返回 alpha=255 的不透明实色。

            c 缺省取主题叠加色：深色为白（提亮），浅色为黑（压暗）。
            """
            cc = tuple(P_DUR_MENU_HI) if c is None else c
            return (int(round(_MBG[0] + (cc[0] - _MBG[0]) * alpha / 255.0)),
                    int(round(_MBG[1] + (cc[1] - _MBG[1]) * alpha / 255.0)),
                    int(round(_MBG[2] + (cc[2] - _MBG[2]) * alpha / 255.0)), 255)

        mrr(0, 0, mw_, mh_, P_DUR_MENU_R, fill=_MBG + (255,),
            outline=_mblend(62), width=1.0)
        ft_menu = F(False, P_FONT["menu"])
        for _i, _sec in enumerate(P_DUR_OPTS):
            _iy = P_DUR_MENU_PAD + _i * P_DUR_ITEM_H
            _is_cur = (int(_sec) == _mcur)
            if _i == _mhot:
                # beta7：悬停高光改成预混实色 + alpha 255，亮度与原来 (255,255,255,30)
                # 视觉一致，但不会再把菜单底打出透明洞（旧写法会透视到下层）。
                mrr(2, _iy + 1, mw_ - 4, P_DUR_ITEM_H - 2, 7,
                    fill=_mblend(30))
            if _is_cur:
                mrr(4, _iy + 2.5, 2.5, P_DUR_ITEM_H - 5, 1.25, fill=P_ACC)
            md.text((mpx(mw_ / 2.0 + 1.5), mpx(_iy + P_DUR_ITEM_H / 2.0)),
                    "%d" % _sec, font=ft_menu,
                    fill=P_DUR_MENU_CUR if _is_cur else P_CREAM, anchor="mm")
        _pump_keepalive()
        # beta5：只保留纯位移滑入（10 逻辑像素，y 向），透明度恒为 1、不做高度裁剪——
        # 位移不会产生任何「透出下层」的观感，这才是去掉透视、又保留一点动态感的做法。
        _sy = (1.0 - _mp) * 10.0
        lay.alpha_composite(ml, (px(mx_), px(my_ - _sy)))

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


def _is_beta_tag(v):
    """beta 形式的版本号（betaNNN / vbetaNNN）：Windows 版本资源只能写数字四段，
    这类版本号只能活在 VERSION 常量与界面显示里，不能指望读 exe 资源拿回来。"""
    _s = str(v or "").strip()
    if re.match(r"^(?:v|V)?beta\d+$", _s):
        return True
    # v0.3.5betaN 命名（用户定的规则：正式版之前一律 beta 序号递增）：
    # 同样只活在 VERSION 常量与界面显示里，不进 exe 版本资源，故一并算测试版。
    return re.match(r"^(?:v|V)?\d+(?:\.\d+)*beta\d*$", _s) is not None


def _is_tagged_ver(v):
    """带字母标签的版本号（betaNNN、0.3.5a 这类）。
    同一个理由：Windows 版本资源只有四段数字（0,3,5,1），读回来只能是 "0.3.5.1"，
    标签位必然丢失。所以这类版本一律以 VERSION 常量为唯一真源。"""
    return _is_beta_tag(v) or re.search(r"[A-Za-z]", str(v or "")) is not None


def _disp_ver(v):
    """UI 显示用版本号：数字段裁到三段并统一加 v 前缀，不改任何版本判定逻辑。
    beta 标签例外：原样显示，不加 v、不裁段。"""
    t = str(v or "").strip()
    if not t:
        return ""
    if _is_beta_tag(t):
        return t.lstrip("vV")
    if t[:1] in ("v", "V"):
        t = t[1:]
    parts = [x for x in t.replace("-", ".").replace("_", ".").split(".") if x != ""]
    return ("v" + ".".join(parts[:3])) if parts else str(v)


def local_version():
    """本地版本：打包后优先读 exe 版本资源，源码运行退回 VERSION 常量。
    beta 标签版本以 VERSION 常量作为唯一真源（exe 资源里写不进 beta 标签）。"""
    if _is_tagged_ver(VERSION):
        return str(VERSION).strip().lstrip("vV")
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
    """读仓库根 version.json → (完整 info dict, 失败原因)；多源依次回退，全败返回 ({}, 原因)。

    源顺序见 UPDATE_VER_URLS：Gitee raw 优先，连不上/超时/内容不合法才回退 GitHub
    contents API。两处 version.json 同源同结构，除 GitHub 那层 base64 外解析完全复用。
    """
    import base64
    last = "未知错误"
    tried = []
    agent = "WeChatNotifier/" + ver_plain()
    for url in UPDATE_VER_URLS:
        _host = url.split("/")[2]
        try:
            raw = winhttp_get.http_get(
                url,
                headers={"User-Agent": agent, "Accept": "application/json"},
                timeout=timeout,
                agent=agent,
            ).decode("utf-8", "replace")
            # GitHub contents API 把文件内容 base64 包在 {"content": ...} 里；Gitee raw
            # 直接就是 JSON 原文，无需解码，两源在这里分叉一次，之后完全同一条解析链。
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
            last = "%s 的 version.json 缺少 version 字段" % _host
        except Exception as e:
            tried.append(_host)
            last = "%s 连接失败" % _host
            _note_err("_fetch_remote_version", e)
    if tried:
        last = "Gitee / GitHub 均连接失败（%s）" % "、".join(tried)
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
    agent = "WeChatNotifier/" + ver_plain()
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
            h = hashlib.sha256()
            got = 0
            with winhttp_get.open_stream(url, headers={"User-Agent": agent},
                                         timeout=timeout, agent=agent) as resp:
                total = int(resp.total or size or 0)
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
    """【已停用】原自动更新安装日志 update.log 的落盘路径。

    2026-12-09 起 update.log 停写（用户不需要这份日志）：安装器不再收到 /LOG，
    本函数与 _read_log_tail 均无主流程调用点，保留备查，勿再新增调用。
    """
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


UPDATE_PENDING_NAME = "update_pending.json"
_UPDATE_PENDING_SHOWN = [False]


def _update_pending_path():
    """待验证标记的落盘位置：软件目录下的 update_pending.json。

    跟 update.log 同目录，卸载时一并被清掉；源码运行时退回 data 目录。
    """
    try:
        if getattr(sys, "frozen", False):
            base = os.path.dirname(os.path.abspath(sys.executable))
        else:
            base = str(DATA_DIR)
        if not os.path.isdir(base):
            os.makedirs(base, exist_ok=True)
        return os.path.join(base, UPDATE_PENDING_NAME)
    except Exception as e:
        _note_err("_update_pending_path", e)
        return None


def _ver_tuple(v):
    """版本串归一化成可比的三段元组：0.3.8 / 0.3.8.0 / v0.3.8 都算 0.3.8。"""
    s = str(v or "").strip().lstrip("vV")
    out = []
    for part in s.split("."):
        try:
            out.append(int(part))
        except Exception:
            out.append(0)
    while len(out) < 3:
        out.append(0)
    return tuple(out[:3])


def _parse_setup_version(path):
    """从安装包文件名里抠版本号：WeChatNotifier_Setup_v0.3.8.exe → 0.3.8。"""
    try:
        m = re.search(r"(\d+\.\d+(?:\.\d+)?)", os.path.basename(str(path)))
        return m.group(1) if m else ""
    except Exception as e:
        _note_err("_parse_setup_version", e)
        return ""


def _read_log_tail(path, max_lines=10):
    """取安装日志末尾若干行，作为「到底卡在哪一步」的现场证据。"""
    try:
        if not path or not os.path.isfile(path):
            return []
        with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
            lines = fh.read().splitlines()
        tail = []
        for ln in lines[-max_lines:]:
            ln = ln.strip()
            if ln:
                tail.append(ln)
        return tail
    except Exception as e:
        _note_err("_read_log_tail", e)
        return []


def _mark_update_pending(target_ver, setup_path):
    """拉起安装器之前先写标记：告诉下一次启动「我曾尝试升级到 target_ver」。

    有了它，才有「装没装上」这件事可判定 —— 旧版本是拉起安装器就退出，
    进程一死就再没人关心结果，用户只能自己发现还是旧版。
    """
    path = _update_pending_path()
    if not path:
        return False
    data = {
        "target": str(target_ver or ""),
        "from": str(VERSION),
        "setup": str(setup_path or ""),
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        log("[更新] 已写下待验证标记：v%s → v%s（%s）" % (VERSION, data["target"], path))
        return True
    except Exception as e:
        _note_err("_mark_update_pending", e)
        return False


def _read_update_pending():
    path = _update_pending_path()
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or data.get("settled"):
            return None
        return data
    except Exception as e:
        _note_err("_read_update_pending", e)
        return None


def _settle_update_pending(state, info=None):
    """把标记收尾：改写为 settled，同一份标记不会被重复提示。

    不改用删除文件，是为了不给「删用户目录里的文件」留任何口子 ——
    改写自己的标记文件既够用，也不会在权限或杀软上惹麻烦。
    """
    path = _update_pending_path()
    data = {
        "target": str((info or {}).get("target") or ""),
        "from": str((info or {}).get("from") or ""),
        "current": str((info or {}).get("current") or VERSION),
        "result": str(state or ""),
        "settled": True,
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        if not path:
            return False
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2)
        log("[更新] 待验证标记已收尾：%s" % data["result"])
        return True
    except Exception as e:
        _note_err("_settle_update_pending", e)
        return False


def _resolve_update_pending():
    """启动时核对上一次自动更新的结果。

    返回 (state, info)：
      ("ok", info)     —— 当前 VERSION 已达到标记里的目标版本，升级成功，标记收尾；
      ("failed", info) —— 仍是旧版本，说明安装没生效；保留现场信息交给提示使用；
      (None, None)     —— 没有未处理的标记（没走过自动更新，或已经处理过）。
    """
    data = _read_update_pending()
    if not data:
        return None, None
    target = str(data.get("target") or "")
    info = {
        "from": str(data.get("from") or ""),
        "target": target,
        "current": str(VERSION),
        "setup": str(data.get("setup") or ""),
        "ts": str(data.get("ts") or ""),
        # update.log 已停写，不再读安装日志（同时省掉 _app_dir_log_path 的写权限探针）
        "log_tail": [],
    }
    if target and _ver_tuple(VERSION) >= _ver_tuple(target):
        _settle_update_pending("ok", info)
        return "ok", info
    return "failed", info


def _report_update_result(root=None):
    """启动后核对上次自动更新结果；失败时给一张可见提示，且每次标记只提示一次。"""
    if _UPDATE_PENDING_SHOWN[0]:
        return
    state, info = _resolve_update_pending()
    if not state:
        return
    _UPDATE_PENDING_SHOWN[0] = True
    if state == "ok":
        log("[更新] 上次自动更新已生效：当前 v%s（目标 v%s）" % (info["current"], info["target"]))
        return
    log("[更新] 上次自动更新未生效：当前 v%s，目标 v%s，安装包 %s，发起时间 %s"
        % (info["current"], info["target"], info.get("setup") or "-", info.get("ts") or "-"))
    tail = info.get("log_tail") or []
    for ln in tail:
        log("[更新][安装日志] %s" % ln)
    _settle_update_pending("failed", info)
    if root is None:
        return
    # update.log 已停写：tail 通常为空，此时给通用说明，不再提"未找到安装日志"。
    if tail:
        last = tail[-1]
        if len(last) > 46:
            last = last[:45] + "…"
        detail = "安装日志末尾：" + last
    else:
        detail = "安装过程未记录日志，可直接重装安装包"
    try:
        _UpdateDialog(root, "更新失败",
                      "仍是 v%s，目标是 v%s" % (info["current"], info["target"]),
                      detail,
                      (("打开安装包路径",
                        lambda: (_open_dir(info.get("setup") or _update_temp_dir()), True)[1], False),),
                      life_ms=30000, close_btn=True)
    except Exception as e:
        _note_err("_report_update_result", e)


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
        # 【已停写 update.log】不再给安装器传 /LOG：用户明确不需要这份安装日志。
        # 更新结果判定走 update_pending.json，与该日志无关；失败提示在取不到
        # 日志末尾时走通用文案，因此停写不影响任何功能。
        # /UPDATING=1 是给安装器区分「自动更新」与「手工双击」的唯一标记：
        # 自动更新时旧实例已被本进程 os._exit 掉，安装器只需 1 秒兜底；
        # 手工双击时旧实例常驻托盘不会自己退，等它等于白等，安装器直接转强杀。
        args = [exe, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/AUTOSTART=1",
                "/DESKTOPICON=0", "/UPDATING=1"]
        subprocess.Popen(
            args,
            cwd=None,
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


def _open_dir(path):
    """用资源管理器打开目录（只定位路径，不校验目录里还有没有安装包）。

    v0.3.6beta2 起：「无法开始安装」弹窗的「打开安装包路径」按钮用。目录已被清理
    时退回上一级，至少让用户落在同一父目录里，而不是点了一点反应都没有。
    """
    try:
        p = os.path.abspath(str(path))
    except Exception:
        p = str(path)
    if not os.path.isdir(p):
        p = os.path.dirname(p) or p
    try:
        os.startfile(p)
        log("[更新] 已打开安装包目录：%s" % p)
        return True
    except Exception as e:
        _note_err("_open_dir.startfile", e)
    try:
        subprocess.Popen(["explorer.exe", p], creationflags=0x08000000)
        log("[更新] 已打开安装包目录（explorer）：%s" % p)
        return True
    except Exception as e:
        _note_err("_open_dir.explorer", e)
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


def _dlg_close_size(wl, hl):
    """弹窗右上角关闭按钮的直径（逻辑像素）。

    主面板那枚是 32（P_CTRL_H），弹窗比面板窄，按比例落到 30；更窄或更矮的
    弹窗自动等比缩小，下限 22，上限不超主面板 —— 保证「同款，只改大小」。
    """
    try:
        d = min(float(wl) * 0.070, float(hl) * 0.170)
    except Exception:
        d = 30.0
    return max(22.0, min(32.0, round(d)))


def _dlg_close_paint(img, cx, cy, dpx, hot):
    """在一张成品图上叠加与主面板同款的关闭胶囊（正圆 + X）。

    cx/cy 为按钮中心的画布坐标（含 GLASS_PAD 外扩），dpx 为物理像素直径。
    填充/描边/墨色与主面板完全一致（P_CLOSE_* 与 *_HOT），只有尺寸按弹窗缩放。
    """
    from PIL import Image, ImageDraw
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    dd = ImageDraw.Draw(ov)
    r = max(6, int(round(dpx / 2.0)))
    x0 = int(round(cx)) - r
    y0 = int(round(cy)) - r
    x1 = x0 + max(1, int(dpx)) - 1
    y1 = y0 + max(1, int(dpx)) - 1
    dd.rounded_rectangle([x0, y0, x1, y1], radius=r,
                         fill=P_CLOSE_FILL_HOT if hot else P_CLOSE_FILL,
                         outline=P_CLOSE_LINE_HOT if hot else P_CLOSE_LINE,
                         width=1)
    g = max(2.0, float(dpx) / 32.0 * P_CTRL_GLYPH)
    lw = max(1, int(round(float(dpx) / 32.0 * P_CTRL_GLYPH_W)))
    ink = P_CLOSE_INK_HOT if hot else P_CLOSE_INK
    ccx, ccy = x0 + int(dpx) / 2.0, y0 + int(dpx) / 2.0
    dd.line([ccx - g, ccy - g, ccx + g, ccy + g], fill=ink, width=lw)
    dd.line([ccx + g, ccy - g, ccx - g, ccy + g], fill=ink, width=lw)
    return Image.alpha_composite(img, ov)


class _UpdateDialog(object):
    """检测更新结果小弹窗：自绘玻璃底 + 0~2 枚按钮；点按钮执行、点右上角关闭 / Esc 关闭。

    beta10 起取消「点窗外失焦关闭」：分层窗口抢不到激活态，只能靠全局光标 + 左键
    巡检猜意图，拖动时还会误判成点窗外（拖一下就消失）。关闭动作改由右上角一枚
    与主面板同款的关闭胶囊承担。
    """

    def __init__(self, root, title, line1, line2, buttons=(), life_ms=25000,
                 note=None, sign="", preview=None, swatches=None, close_btn=True,
                 click_close=False):
        self.root = root
        self._rects = []          # [(x0, y0, x1, y1, action)] 物理坐标；action 为 URL 串或可调用对象
        self._toast = None
        self._preview_img = None
        # beta9：按住窗体任意空白处可拖动整窗（beta10 起不再靠失焦关闭）
        self._drag_from = None
        self._drag_origin = None
        self._drag_moved = False
        # beta10：右上角关闭按钮 —— 命中盒、几何与两张预渲染成品图（常态 / 悬停热态）
        # beta11：按调用点开关。只有「当前无法访问 GitHub」「发现新版本 X」这类会长期
        # 驻留、等用户决策的卡片才给关闭胶囊；自动到期的提示卡、下载/安装链路的中间窗
        # 一律不给（life_ms 到时自然消失，多一个按钮只会让人误以为能中断流程）。
        self._has_close = bool(close_btn)
        # beta13：可选「点空白处关闭」。只给自动到期的提示卡开（6s 后本来也会关，
        # 提前点掉没有任何副作用）；带按钮的决策卡不开，否则手一滑就把选择卡误关。
        self._click_close = bool(click_close)
        self._close_hot = False
        self._close_hit = (0.0, 0.0, -1.0, -1.0)
        self._close_geom = None
        self._img_norm = None
        self._img_hot = None
        try:
            from PIL import Image, ImageDraw
            s = _panel_scale(root) or 1.0
            ss = 2
            k = s * ss
            W = int(round(428 * k))
            # 带摘要/署名的布局要高 20 个逻辑像素，按钮才不会被底部裁掉
            if swatches:
                # 色块网格模式：4 列 × N 行，行距 62、首行起点 112，底部留按钮位
                _rows = (len(swatches) + 3) // 4
                H = int(round((160 + _rows * 62) * k))
            else:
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
            # beta10：右上角要让出关闭胶囊的位置，标题可用宽度相应内缩
            _wl = W / float(k)
            _hl = H / float(k)
            _d_log = _dlg_close_size(_wl, _hl)
            _d_px = int(round(_d_log * s))
            _ccx = int(round((_wl - 26.0 - _d_log / 2.0) * s))
            _ccy = int(round(42.0 * s))
            mx_title = mx - int(round((_d_log + 10.0) * k)) if self._has_close else mx
            s_title, f_title = _fit_text(d, title, True, pt, 12.5, mx_title)
            s_line1, f_body = _fit_text(d, line1, False, pt, 11.0, mx)
            s_line2, f_small = _fit_text(d, line2, False, pt, 10.0, mx)
            d.text((m, int(round(42 * k))), s_title, font=f_title,
                   fill=P_CREAM, anchor="lm")
            d.text((m, int(round(79 * k))), s_line1, font=f_body,
                   fill=P_C2, anchor="lm")
            if line2:
                d.text((m, int(round(105 * k))), s_line2, font=f_small,
                       fill=P_C3, anchor="lm")
            if note is not None:
                # 摘要行：标签「更新摘要：」+ 固定梗文案，同一行排；右侧留署名
                y_note = int(round(105 * k))
                lab = "更新摘要："
                d.text((m, y_note), lab, font=f_small,
                       fill=P_C3, anchor="lm")
                lw = int(d.textlength(lab, font=f_small))
                s_note, f_note = _fit_text(d, note, False, pt, 10.0,
                                           mx - lw - int(round(4 * k)))
                d.text((m + lw + int(round(4 * k)), y_note), s_note, font=f_note,
                       fill=P_C3, anchor="lm")
                if sign:
                    d.text((W - m, int(round(132 * k))), sign, font=f_small,
                           fill=P_C3, anchor="rm")

            if swatches:
                # 预设底色网格：4 列，块 44×44、行距 62，整块水平居中
                _cols = 4
                _sz = int(round(44 * k))
                _gx = int(round(14 * k))
                _tot = _cols * _sz + (_cols - 1) * _gx
                _sx = (W - _tot) // 2
                _sy = int(round(112 * k))
                _rsz = int(round(62 * k))
                for _i, (_hx, _act) in enumerate(swatches):
                    _rr, _cc = divmod(_i, _cols)
                    _bx0 = _sx + _cc * (_sz + _gx)
                    _by0 = _sy + _rr * _rsz
                    _hs = str(_hx).lstrip("#")
                    _fillc = (int(_hs[0:2], 16), int(_hs[2:4], 16),
                              int(_hs[4:6], 16), 255)
                    d.rounded_rectangle([_bx0, _by0, _bx0 + _sz - 1, _by0 + _sz - 1],
                                        radius=int(round(10 * k)), fill=_fillc,
                                        outline=(255, 255, 255, 46),
                                        width=max(1, ss))
                    self._rects.append((_bx0 / float(ss) + GLASS_PAD * s,
                                        _by0 / float(ss) + GLASS_PAD * s,
                                        (_bx0 + _sz) / float(ss) + GLASS_PAD * s,
                                        (_by0 + _sz) / float(ss) + GLASS_PAD * s,
                                        _act))

            bh = int(round(36 * k))
            by = H - int(round(20 * k)) - bh
            xr = W - m
            # beta12：按钮位次统一 —— 主操作（强调色实心填充）恒定排最右，次操作（白色）排其左。
            # 这里统一排序而不是依赖调用方传参顺序，保证所有检测更新弹窗共用同一套视觉语法。
            # 注意 reversed() 决定「后迭代的落在更右侧」，所以 primary 的 key 必须更大。
            for txt, act, primary in reversed(sorted(list(buttons),
                                                    key=lambda b: 1 if b[2] else 0)):
                bw = max(int(round(64 * k)),
                         int(d.textlength(txt, font=f_btn) + 2 * int(round(18 * k))))
                x0 = xr - bw
                if primary:
                    # 主操作按钮：强调色实心填充
                    # v0.3.5beta8：按定稿参考图统一为白字（原为深墨字）
                    d.rounded_rectangle([x0, by, x0 + bw - 1, by + bh - 1],
                                        radius=int(round(10 * k)), fill=P_ACC)
                    tcol = (250, 247, 241, 255)
                else:
                    # 次操作按钮：正常白色实心底，不用浅灰半透明
                    d.rounded_rectangle([x0, by, x0 + bw - 1, by + bh - 1],
                                        radius=int(round(10 * k)),
                                        fill=P_BTN2_FILL,
                                        outline=P_BTN2_LINE, width=max(1, ss))
                    tcol = P_BTN2_INK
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
            bg, Pc = _render_toast_bg_solid(Wp, Hp, s, color=PANEL_SOLID, alpha=255)
            img = _compose(bg, layer)
            # ── beta10：右上角关闭胶囊（同主面板款，尺寸按本弹窗适配）──
            #  两态各预渲染一张成品图，鼠标进出只换图，不重算整幅版面。
            #  beta11：只有 _has_close 的卡片才叠；其余保持无按钮的干净版式。
            if self._has_close:
                self._img_norm = _dlg_close_paint(img, _ccx + Pc, _ccy + Pc,
                                                  _d_px, False)
                self._img_hot = _dlg_close_paint(img, _ccx + Pc, _ccy + Pc,
                                                 _d_px, True)
                _pad = GLASS_PAD * s
                _hh = _d_px / 2.0
                self._close_hit = (_ccx - _hh + _pad, _ccy - _hh + _pad,
                                   _ccx + _hh + _pad, _ccy + _hh + _pad)
                self._close_geom = (_ccx + Pc, _ccy + Pc, _d_px)
                img = self._img_norm
            if preview:
                # 预览模式：走完全相同的绘制路径，但不建窗口，只把成图存成 PNG
                self._preview_img = img
                try:
                    img.save(str(preview), "PNG")
                    log("[更新] 预览已保存：%s" % preview)
                except Exception as e:
                    _note_err("_UpdateDialog.preview", e)
                return
            self._press_base = img
            self._toast = _LayeredToast(root, img, gx - Pc, gy - Pc,
                                        const_alpha=255,
                                        fade=_scale_px(GLASS_FADE, s),
                                        topmost=True)
            win = self._toast.win
            win.bind("<ButtonPress-1>", self._on_press)
            win.bind("<B1-Motion>", self._on_motion)
            win.bind("<ButtonRelease-1>", self._on_release)
            # beta10：关闭按钮悬停热态走 60ms 光标巡检，与主面板 hover 完全同一条路子
            #（分层窗口收不到可靠的 <Motion>，只能自己查 GetCursorPos）
            if self._has_close:
                win.after(80, self._hover_poll)
            # v0.3.5beta7：卡片弹出即抢键盘焦点。<Escape> 绑在卡片窗口上，
            # 焦点停在面板时按键进不到卡片，表现就是「弹窗关不掉、只能等它自动消失」。
            # 同时加单例：新卡开之前先关掉上一张，避免色盘卡与退出确认卡重叠。
            try:
                _prev = getattr(_UpdateDialog, "_live", None)
                if _prev is not None and _prev is not self:
                    try:
                        _prev.close()
                    except Exception:
                        pass
                _UpdateDialog._live = self
            except Exception as _e_live:
                _note_err("_UpdateDialog._live", _e_live)
            try:
                win.focus_force()
            except Exception:
                pass
            win.bind("<Escape>", lambda e: self.close())
            win.after(int(life_ms), self.close)
            log("[更新] 弹窗：%s" % title)
        except Exception as e:
            _note_err("_UpdateDialog", e)
            self.close()

    def _hit_close(self, x, y):
        """鼠标是否落在右上角关闭胶囊上（x/y 为 Tk 画布坐标）。"""
        x0, y0, x1, y1 = self._close_hit
        return x0 <= x <= x1 and y0 <= y <= y1

    def _swap_close(self, hot):
        """掀/收悬停热态：只换两张预渲染成品图，不重排版面。"""
        if self._toast is None:
            return
        img = self._img_hot if hot else self._img_norm
        if img is None:
            return
        try:
            _layer_set_image(self._toast, img)
        except Exception as ex:
            _note_err("_UpdateDialog._swap_close", ex)

    def _hover_poll(self):
        """60ms 巡检光标是否压在关闭胶囊上，与主面板 P_HOVER_POLL_MS 同一机制。"""
        if self._toast is None:
            return
        try:
            pt = _POINT32()
            _user32.GetCursorPos(ctypes.byref(pt))
            px, py = self._toast.pos
            gx, gy, dpx = self._close_geom
            _r = dpx / 2.0
            cx = float(px) + gx
            cy = float(py) + gy
            hot = (cx - _r <= pt.x <= cx + _r) and (cy - _r <= pt.y <= cy + _r)
            if hot != self._close_hot:
                self._close_hot = hot
                self._swap_close(hot)
        except Exception as ex:
            _note_err("_UpdateDialog._hover_poll", ex)
        try:
            self._toast.win.after(P_HOVER_POLL_MS, self._hover_poll)
        except Exception:
            pass

    def _on_press(self, e):
        # beta13：每次按下都清一遍拖动状态，避免上一次拖动留下的 _drag_moved 影响
        # 「点空白处关闭」的判定
        self._drag_from = None
        self._drag_origin = None
        self._drag_moved = False
        # beta10：右上角关闭按钮优先于其它命中
        if self._hit_close(e.x, e.y):
            self.close()
            return
        for _idx, (x0, y0, x1, y1, act) in enumerate(self._rects):
            if x0 <= e.x <= x1 and y0 <= e.y <= y1:
                # 方案 B：先播按压回弹，再落动作；窗口一关动效就看不见，所以动作延后
                self._press_obj().down("btn" + str(_idx))

                def _go(_a=act):
                    try:
                        if callable(_a):
                            _a()
                        elif _a:
                            _open_url(_a)
                    except Exception as ex:
                        _note_err("_UpdateDialog.action", ex)
                try:
                    self.root.after(SW_PRESS_MS, lambda: (self.close(), _go()))
                except Exception:
                    self.close()
                    _go()
                return
        # 方案 B：非按钮区按下 = 抓整窗拖动，整窗也给一次按压反馈
        self._press_obj().down("win")
        # beta9：非按钮区按下不再直接关闭，改为可拖动整窗
        # beta10：失焦关闭已取消，关闭动作只由右上角按钮 / Esc / 点击按钮 / 自动到期承担
        try:
            # 用 GetCursorPos 取物理像素，Tk 的 x_root 是逻辑像素，混用会拖动速度对不上
            pt0 = _POINT32()
            _user32.GetCursorPos(ctypes.byref(pt0))
            self._drag_from = (int(pt0.x), int(pt0.y))
            self._drag_origin = tuple(self._toast.pos) if self._toast is not None else None
            self._drag_moved = False
        except Exception:
            self._drag_from = None

    def _on_motion(self, e):
        if self._drag_from is None or self._drag_origin is None or self._toast is None:
            return
        try:
            pt = _POINT32()
            _user32.GetCursorPos(ctypes.byref(pt))
            dx = int(pt.x) - self._drag_from[0]
            dy = int(pt.y) - self._drag_from[1]
            if not self._drag_moved and abs(dx) + abs(dy) < 3:
                return                      # 手抖阈值：3px 内仍算点击，不算拖动
            self._drag_moved = True
            self._toast.move(self._drag_origin[0] + dx, self._drag_origin[1] + dy)
        except Exception as ex:
            _note_err("_UpdateDialog._on_motion", ex)

    def _on_release(self, e):
        # beta13：先记住「这次按下落在空白区」和「有没有移动」，再把拖动状态清掉，
        # 否则清完就分不清「点了一下空白」和「拖了一下窗口」。
        _on_blank = self._drag_from is not None
        _dragged = bool(getattr(self, "_drag_moved", False))
        self._drag_from = None
        self._drag_origin = None
        _p = getattr(self, "_press", None)
        if _p is not None:
            for _k in list(_p.items.keys()):
                _p.up(_k)
        # 点空白处关闭（拖动过 3px 以上不算点击，避免手抖误关）
        if getattr(self, "_click_close", False) and _on_blank and not _dragged:
            try:
                self.close()
            except Exception as _e:
                _note_err("_UpdateDialog._on_release.close", _e)

    # ── 方案 B：按压回弹（整窗 + 每个文字按钮）──
    def _press_obj(self):
        p = getattr(self, "_press", None)
        if p is None:
            p = _PressSpring(self.root, self._press_frame)
            self._press = p
        return p

    def _press_frame(self):
        base = getattr(self, "_press_base", None)
        toast = getattr(self, "_toast", None)
        if base is None or toast is None:
            return
        p = self._press_obj()
        items = []
        sc_win = p.scale("win")
        if abs(sc_win - 1.0) >= 0.002:
            items.append((0, 0, base.size[0], base.size[1], sc_win))
        for i in range(len(self._rects)):
            sc = p.scale("btn" + str(i))
            if abs(sc - 1.0) < 0.002:
                continue
            x0, y0, x1, y1, _a = self._rects[i]
            items.append((x0, y0, x1, y1, sc))
        _layer_set_image(toast, _press_img(base, items) if items else base)

    def close(self):
        try:
            if getattr(_UpdateDialog, "_live", None) is self:
                _UpdateDialog._live = None
        except Exception:
            pass
        try:
            if self._toast is not None:
                self._toast.destroy()
                self._toast = None
        except Exception as e:
            _note_err("_UpdateDialog.close", e)


# ── v0.3.5beta8：自绘取色窗口（按定稿参考图的规格适配到本面板语汇）──
#  为什么不用 tkinter.colorchooser：打包版 PYZ 里没有 colorchooser，且原生模态框挂在
#  隐藏 root 上会阻塞主循环、对话框不可见。这里沿用 _LayeredToast 分层窗口自绘，
#  与其它卡片共用同一套玻璃底、圆角与命中链路。
_PICK_W = 428.0          # 逻辑宽：与检测更新卡同宽，视觉同一列
# beta12：HEX 输入框只收这 16 个字符，其余（含空格、标点、中文）一律丢弃不显示
_HEX_DIGITS = "0123456789ABCDEF"
# beta13：HEX 行与透明度行合并成一行，高度比 beta12 少掉被废弃的一行（32）与其中 8 的留白
_PICK_H = 396.0          # 逻辑高：标题 + 色域块 150 + Alpha 条 14 + HEX/透明度同行 32 + 按钮行 36
_PICK_M = 26.0           # 左右内边距（与面板 P_M 一致）
_PICK_SV_Y = 94.0        # 色域块顶
_PICK_SV_H = 150.0       # 色域块高
_PICK_STRIP_W = 14.0     # 彩虹条宽
_PICK_GAP = 10.0         # 色域块与彩虹条间距
_PICK_HEX_Y = 284.0      # 颜色码输入框顶（与透明度同行，共用同一条顶边/基线）
_PICK_HEX_H = 32.0
# beta13：透明度不再是独立一行 —— 与 HEX 胶囊同顶、同高（垂直基线对齐），
#         横向改为「HEX 胶囊在左，透明度标签+胶囊+% 靠右贴齐内容右缘」。
_PICK_OPROW_Y = 284.0    # 透明度行顶（= HEX 胶囊顶，同一行）
_PICK_OPROW_H = 32.0
_PICK_R = 10.0           # 圆角（与卡片按钮同档）
_PICK_ALPHA_Y = 254.0          # 方案 B：S/V 色域块下方同宽 Alpha 横条
_PICK_ALPHA_H = 14.0
_PICK_TEST_KEY = u"测试弹窗"    # 左下角测试弹窗按钮的弹簧 key


def _sv_round_px(k):
    """色域块圆角半径（绘制层物理像素）。色域位图绘制与取样圈视觉约束共用这一处取值。"""
    return _PICK_R * k


def _clamp_rrect(cx, cy, x0, y0, x1, y1, rb):
    """把「圆心」钳制在圆角矩形的真实边界内（不做任何内缩），返回 (cx, cy)。

    只用于取样圈的视觉约束：不改变 s/v 与透明度取值，只决定圆点画在哪里。
    beta15 口径更正：约束对象是圆心而不是整个圆点 —— 圆心允许贴到边界（含圆角弧线），
    圆点一半可以压出可视边界。因此四边一律不内缩，四角只在圆角半径 rb 内沿弧收圆心；
    rb <= 0 时退化为纯矩形夹取。
    """
    _w, _h = float(x1) - float(x0), float(y1) - float(y0)
    if _w < 0.0 or _h < 0.0:
        return (float(x0) + float(x1)) / 2.0, (float(y0) + float(y1)) / 2.0
    cx = max(float(x0), min(float(x1), float(cx)))
    cy = max(float(y0), min(float(y1), float(cy)))
    rb = float(rb)
    if rb <= 0.0:
        return cx, cy
    # 半径不可能大于半边短边，否则四角圆心会互相穿插
    rb = min(rb, _w / 2.0, _h / 2.0)
    if rb <= 0.0:
        return cx, cy
    for _ox, _oy, _sx, _sy in ((x0 + rb, y0 + rb, -1.0, -1.0),
                               (x1 - rb, y0 + rb, 1.0, -1.0),
                               (x0 + rb, y1 - rb, -1.0, 1.0),
                               (x1 - rb, y1 - rb, 1.0, 1.0)):
        # 只有落在「角区」（与圆心同一象限）且出弧的点才需要收弧
        if ((cx < _ox) if _sx < 0 else (cx > _ox)):
            if ((cy < _oy) if _sy < 0 else (cy > _oy)):
                _dx, _dy = cx - _ox, cy - _oy
                _d = math.hypot(_dx, _dy)
                if _d > rb:
                    if _d <= 1e-9:
                        _dx, _dy, _d = _sx * rb, _sy * rb, rb
                    cx = _ox + _dx / _d * rb
                    cy = _oy + _dy / _d * rb
    return cx, cy


def _pick_sv_img(w_px, h_px, r_px, hue):
    """S/V 色域块：横轴饱和度（左白→右纯色），纵轴明度（上亮→下黑），圆角裁切。"""
    from PIL import Image, ImageDraw
    w_px = max(2, int(w_px))
    h_px = max(2, int(h_px))
    _r, _g, _b = colorsys.hsv_to_rgb(max(0.0, min(1.0, float(hue))), 1.0, 1.0)
    pure = (int(round(_r * 255)), int(round(_g * 255)), int(round(_b * 255)))
    base = Image.new("RGB", (w_px, h_px), pure)
    white = Image.new("RGB", (w_px, h_px), (255, 255, 255))
    col = Image.new("L", (w_px, 1))
    col.putdata([int(round(255 * (1.0 - i / float(max(1, w_px - 1)))))
                 for i in range(w_px)])
    img = Image.composite(white, base, col.resize((w_px, h_px)))
    black = Image.new("RGB", (w_px, h_px), (0, 0, 0))
    # beta13：Y 轴方向修正。mask 值 = 「黑色盖上去的强度」，必须与 _set_sv 的
    #   v = 1 - y/h 严格同向：顶端 0（最亮，V=100）→ 底端 255（全黑，V=0）。
    #   原实现写的是 255→0，等于把色板上下翻了个个儿：画面顶端是黑的，而点击换算
    #   却认为顶端是 V=100，于是取到的颜色和眼睛看到的正好上下颠倒。
    row = Image.new("L", (1, h_px))
    row.putdata([int(round(255 * j / float(max(1, h_px - 1))))
                 for j in range(h_px)])
    img = Image.composite(black, img, row.resize((w_px, h_px)))
    img = img.convert("RGBA")
    mask = Image.new("L", (w_px, h_px), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w_px - 1, h_px - 1],
                                          radius=max(1, int(r_px)), fill=255)
    img.putalpha(mask)
    return img


def _pick_hue_img(w_px, h_px, r_px):
    """彩虹条：纵轴色相 0→1（红→黄→绿→青→蓝→品红→红），圆角裁切。"""
    from PIL import Image, ImageDraw
    w_px = max(2, int(w_px))
    h_px = max(2, int(h_px))
    img = Image.new("RGB", (w_px, h_px))
    d = ImageDraw.Draw(img)
    for j in range(h_px):
        _r, _g, _b = colorsys.hsv_to_rgb(min(0.999, j / float(max(1, h_px - 1))), 1.0, 1.0)
        d.line([(0, j), (w_px - 1, j)],
               fill=(int(round(_r * 255)), int(round(_g * 255)), int(round(_b * 255))))
    img = img.convert("RGBA")
    mask = Image.new("L", (w_px, h_px), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w_px - 1, h_px - 1],
                                          radius=max(1, int(r_px)), fill=255)
    img.putalpha(mask)
    return img


# ── 方案 B：按压回弹 —— 位图 transform 与二阶弹簧 ───────────────────────
_PRESS_KEYS = ("primary", "gh_btn", "upd_btn")   # 测试弹窗按钮(ghost)不播按压回弹：回弹+变灰叠加看着像闪一下
# 「发送一条测试弹窗」灰暗锁定态的最短展示时长（毫秒）：探测经常几十毫秒就回来，
# 不设下限的话灰态只存在一两帧，肉眼就是「闪一下」。0.6s 足够看清「变灰 → 解锁」，
# 又不会让手感发粘；探测本身更慢时按实际耗时走，不叠加。
TEST_LOCK_MIN_MS = 600


def _press_img(img, items):
    """把若干矩形按给定缩放做「中心 transform」后贴回原位。

    items: [(x0, y0, x1, y1, scale)]，物理像素，坐标相对 img 左上角。
    只改图形，不动布局：窗口尺寸、命中区、内边距、文字排布一律不变，
    缩放后四周用区域外沿的底色补平，避免透出底层。
    """
    if not items:
        return img
    from PIL import Image, ImageDraw
    out = img.copy()
    for x0, y0, x1, y1, sc in items:
        if sc is None or abs(float(sc) - 1.0) < 0.002:
            continue
        pad = 2
        bx0 = max(0, int(x0) - pad)
        by0 = max(0, int(y0) - pad)
        bx1 = min(out.size[0], int(x1) + pad)
        by1 = min(out.size[1], int(y1) + pad)
        if bx1 - bx0 < 4 or by1 - by0 < 4:
            continue
        reg = out.crop((bx0, by0, bx1, by1))
        dw, dh = reg.size
        nw = max(1, int(round(dw * float(sc))))
        nh = max(1, int(round(dh * float(sc))))
        col = out.getpixel((max(0, bx0 - 3), max(0, by0 - 3)))
        ImageDraw.Draw(out).rectangle([bx0, by0, bx1 - 1, by1 - 1], fill=col)
        out.paste(reg.resize((nw, nh), Image.LANCZOS),
                  (int(round((bx0 + bx1 - nw) / 2.0)),
                   int(round((by0 + by1 - nh) / 2.0))))
    return out


class _PressSpring(object):
    """一组按压缩放弹簧：按下目标 0.96，松开回 1.0。

    k = PRESS_K(2400)、zeta = PRESS_ZETA(0.65)，与项目里开关旋钮共用 _sw_step 积分器，
    但用更硬的一套参数：omega0 约 49，按下到完全回稳 ~131ms，峰值 1.002（短促可见）。
    8ms 一帧只驱动重绘，不碰任何宽高与布局，命中区始终按静止几何判定。
    """

    def __init__(self, root, on_frame):
        self.root = root
        self.on_frame = on_frame
        self.items = {}
        self._h = None
        self._t = None
        # beta17：回稳订阅表。每项 = [回调]，由 on_settle() 登记；弹簧把整组
        #   就走完（abs(x-target)<=PRESS_SETTLE_TOL 且 abs(v)<=PRESS_SETTLE_VEL）
        #   的那一帧统一回调，用作「动效播完」的真值信号（取色窗关窗就靠它）。
        self._settle = []

    def _get(self, key):
        it = self.items.get(key)
        if it is None:
            it = [1.0, 0.0, 1.0]
            self.items[key] = it
        return it

    def down(self, key):
        self._get(key)[2] = SW_PRESS
        self._wake()

    def up(self, key):
        self._get(key)[2] = 1.0
        self._wake()

    def scale(self, key):
        it = self.items.get(key)
        return 1.0 if it is None else float(it[0])

    def active(self):
        for it in self.items.values():
            if abs(it[0] - it[2]) > PRESS_SETTLE_TOL or abs(it[1]) > PRESS_SETTLE_VEL:
                return True
        return False

    def on_settle(self, cb):
        """登记「整组弹簧回稳」回调，返回句柄（供 cancel_settle 撤销）。"""
        h = [cb]
        self._settle.append(h)
        return h

    def cancel_settle(self, h):
        try:
            self._settle.remove(h)
        except Exception:
            pass

    def _fire_settle(self):
        """在回稳的那一帧回调订阅者（帧回调内触发，不用任何 sleep）。"""
        if not self._settle:
            return
        _cbs = list(self._settle)
        self._settle = []
        for h in _cbs:
            try:
                h[0]()
            except Exception as ex:
                _note_err("_PressSpring.settle", ex)

    def stop(self):
        """停掉帧循环并清空状态（窗口已关时调用，避免 after 空转）。"""
        if self._h is not None:
            try:
                self.root.after_cancel(self._h)
            except Exception:
                pass
            self._h = None
        self.items = {}
        self._settle = []

    def _wake(self):
        if self._h is None:
            self._frame()

    def _frame(self):
        self._h = None
        busy = False
        # 用真实帧间隔积分：重绘耗时超过 8ms 时，动画时长与回弹幅度仍然对得上
        _now = time.perf_counter()
        _dt = (_now - self._t) if self._t is not None else SW_FPS_MS / 1000.0
        self._t = _now
        _dt = max(0.002, min(0.050, _dt))
        for it in self.items.values():
            if abs(it[0] - it[2]) <= PRESS_SETTLE_TOL and abs(it[1]) <= PRESS_SETTLE_VEL:
                it[0] = it[2]
                it[1] = 0.0
                continue
            it[0], it[1] = _sw_step(it[0], it[1], it[2], PRESS_K, PRESS_ZETA, _dt)
            busy = True
        try:
            self.on_frame()
        except Exception as ex:
            _note_err("_PressSpring.frame", ex)
            busy = False
        if busy:
            try:
                self._h = self.root.after(SW_FPS_MS, self._frame)
            except Exception:
                self._h = None
                # beta17：排不进下一帧（窗口销毁等）就不再等，立刻交给订阅者兜底，
                #   否则「等回稳再关窗」会永远等不到。
                self._fire_settle()
        else:
            # beta17：整组弹簧回稳的这一帧，才是「动效播完」的真值时刻。
            self._fire_settle()


def _pick_alpha_img(w, h, r, rgb):
    """透明度横条底图（beta13）：棋盘格底 + 当前色按水平方向 alpha 线性递增。

    左端 alpha=0（只剩棋盘格，全透）、右端 alpha=255（纯当前色，不透明），
    中间按 x 线性过渡；整条圆角裁切 + 1px 描边。这样「当前色有多透」直接看得见，
    不再用「底色→当前色」的假渐变。
    """
    from PIL import Image, ImageDraw
    w, h = max(1, int(w)), max(1, int(h))
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    _cell = max(3, int(round(h / 3.0)))
    for _yy in range(0, h, _cell):
        for _xx in range(0, w, _cell):
            _on = (((_xx // _cell) + (_yy // _cell)) % 2) == 0
            d.rectangle([_xx, _yy, _xx + _cell - 1, _yy + _cell - 1],
                        fill=(238, 238, 240, 255) if _on else (198, 198, 204, 255))
    _r, _g, _b = [max(0, min(255, int(v))) for v in rgb[:3]]
    # R2：渐变改成「先拼一行像素、再纵向 NEAREST 拉伸」，与逐列画线逐像素等价
    # （每列 alpha 都按 round(x/(w-1)*255) 取值），但把 w 次 line 调用（约 700 次，
    # 实测占单帧 2~3ms）压成一次 frombytes + 一次 resize。
    _den = float(max(1, w - 1))
    _row = bytearray()
    for x in range(w):
        _row += bytes((_r, _g, _b, int(round((x / _den) * 255.0))))
    ov = Image.frombytes("RGBA", (w, 1), bytes(_row)).resize((w, h), Image.NEAREST)
    img.alpha_composite(ov)
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1],
                                           radius=max(1, int(r)), fill=255)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    ImageDraw.Draw(out).rounded_rectangle([0, 0, w - 1, h - 1],
                                          radius=max(1, int(r)),
                                          outline=(255, 255, 255, 46), width=1)
    return out


class _ColorPickerDialog(object):
    """弹窗底色取色窗：S/V 色域块 + 彩虹色相条 + 颜色码直输 + 恢复主题默认。

    自动作即生效的实时预览被取消，改为「确认」才落盘，避免拖过一路上反复写 settings；
    点「恢复主题默认」直接清 theme_custom，回到深/浅两套定稿配色。
    """

    _live = None

    def __init__(self, root, on_apply=None, on_reset=None, init_rgb=(20, 20, 22),
                 init_alpha=None):
        self.root = root
        self.on_apply = on_apply
        self.on_reset = on_reset
        self._toast = None
        self._rects = []
        self._drag = ""
        # beta17：关窗去重闸门。True = 已进入关闭流程（或已关），此后重入的点击
        #   一律直接返回，防止「回弹关窗」+ Esc/X 撞车时多关一次。
        self._closing = False
        # beta17：真正执行过销毁。与 _closing 分离——_closing 只表示「关窗已受理」
        #   （回弹等待期就已经是 True），_closed 才是「已经拆完窗口」。
        self._closed = False
        # beta9：空白区按住拖动整窗所需的起点与初始位置
        self._drag_from = None
        self._drag_origin = None
        self._pend = False
        self.editing = False
        self._hex_sel = False
        # 方案 B：透明度 1~100 独立管理，与 HEX 校验互不干扰
        self.op = 100
        self._op_edit = False
        self._op_buf = ""
        self._press = None
        self._frame1x = None        # R2：上一帧 1x 合成图（增量重绘的底）
        self._frame_sig = None      # R2：上一帧对应的静态签名
        self._mark_prev = {}        # R2：上一帧脏区（擦除旧指示器用）
        self._alpha_cache = None
        self._sv_cache = None
        self._hue_img = None
        self.hex_txt = ""
        # beta11：右上角关闭胶囊（与主面板、检测更新卡同一套画法与热态机制），
        # 尺寸按本窗 428×376 适配，落在 _dlg_close_size 的下限之上、主面板之下。
        self._close_hot = False
        self._close_hit = (0.0, 0.0, -1.0, -1.0)
        self._close_geom = None
        self._close_gap = 0
        try:
            from PIL import Image, ImageDraw
            self._pil = (Image, ImageDraw)
            s = _panel_scale(root) or 1.0
            ss = 2
            k = s * ss
            W = int(round(_PICK_W * k))
            H = int(round(_PICK_H * k))
            Wp, Hp = int(W / ss), int(H / ss)
            self._geo = (W, H, Wp, Hp, s, k, ss)

            def pt(p):
                return max(8, int(round(p * k * 96.0 / 72.0)))

            self._pt = pt
            self._fonts = (_load_font(True, pt(12.5)),
                           _load_font(False, pt(11.0)),
                           _load_font(False, pt(10.0)))

            # 初始色取「当前弹窗底色」，打开即可看到现状
            _rgb0 = [max(0, min(255, int(v))) for v in tuple(init_rgb)[:3]]
            self.h, self.s, self.v = colorsys.rgb_to_hsv(_rgb0[0] / 255.0,
                                                         _rgb0[1] / 255.0,
                                                         _rgb0[2] / 255.0)
            self.hex_txt = "%02X%02X%02X" % (_rgb0[0], _rgb0[1], _rgb0[2])

            # beta12：默认配色快照 ——「恢复主题默认」只把预览拨回这里
            self._def_rgb = tuple(_rgb0)
            # beta14：透明度要区分两份快照，语义不能混
            #   _init_*：打开取色窗时的现值（滑块起点 + 「确认」时的取整漂移保护）
            #   _def_* ：主题默认值（「恢复主题默认」把预览拨回这里，外层随后清
            #            theme_custom，弹窗就回到浅色/深色定稿 alpha）
            try:
                if init_alpha is None:
                    _tk0 = _theme_tokens(get_theme(), {})
                    _ai255 = int(_tk0.get("toast_a", 255))
                else:
                    _ai255 = int(init_alpha)
            except Exception:
                _ai255 = 255
            try:
                _ad255 = int(_theme_tokens(get_theme(), {}).get("toast_a", 255))
            except Exception:
                _ad255 = 255
            self._init_a255 = max(0, min(255, _ai255))
            self._def_a255 = max(0, min(255, _ad255))
            self._init_op = max(0, min(100, int(round(self._init_a255 * 100.0 / 255.0))))
            self._def_op = max(0, min(100, int(round(self._def_a255 * 100.0 / 255.0))))
            self.op = int(self._init_op)

            # C（beta12）排版：透明度胶囊收窄到「刚好装下 3 个字符」，再让
            # 「HEX 胶囊」与「透明度 + 胶囊 + %」两段整体严格同宽、左起齐平、右端齐平。
            # 全部先用物理像素量字，再换算回逻辑像素，避免 px() 反复取整后宽度对不上。
            _md = ImageDraw.Draw(Image.new("RGB", (8, 8)))
            _f_sm, _f_bd = self._fonts[2], self._fonts[1]
            _pad_op = max(4, int(round(6 * k)))       # 胶囊左右内边距各 6 逻辑像素
            _gap_op = max(4, int(round(8 * k)))       # 标签 / 胶囊 / % 之间的间隙
            self._op_cap_w = int(math.ceil(_md.textlength("100", font=_f_bd))) + 2 * _pad_op
            self._op_lab_w = int(math.ceil(_md.textlength(u"\u900f\u660e\u5ea6", font=_f_sm)))
            self._op_pct_w = int(math.ceil(_md.textlength("%", font=_f_sm)))
            self._op_gap = _gap_op
            # beta13：一行之内两段的宽度 —— 透明度段（标签+间隙+胶囊+间隙+%）整体靠右，
            # HEX 胶囊仍在左、宽取与透明度段相同，保证同一行左右两端都贴合内容边距。
            self._op_row_w = (self._op_lab_w + _gap_op + self._op_cap_w
                              + _gap_op + self._op_pct_w)
            # 注意：上面四个宽度都是「物理像素」（字体按 k 缩放后量出来的），
            # 换算回逻辑像素必须除以 k（= s * ss），除以 s 会多算 ss 倍。
            self._op_row_w_log = self._op_row_w / float(k)              # 透明度段宽（逻辑）
            self._hex_w_log = self._op_row_w / float(k)                 # HEX 胶囊宽（逻辑）
            # 内容右缘 = 窗口右缘 - 内边距（与色相条右边缘同一条线）
            self._row_right = _PICK_W - _PICK_M
            self._op_row_x0 = self._row_right - self._op_row_w_log
            self._op_cap_x0 = self._op_row_x0 + (self._op_lab_w + _gap_op) / float(k)
            self._op_cap_w_log = self._op_cap_w / float(k)
            self._row_w = self._op_row_w

            sw = _PICK_W - 2 * _PICK_M - _PICK_STRIP_W - _PICK_GAP
            self._sv_rect = self._wrect(_PICK_M, _PICK_SV_Y,
                                        _PICK_M + sw, _PICK_SV_Y + _PICK_SV_H)
            self._strip_rect = self._wrect(_PICK_W - _PICK_M - _PICK_STRIP_W,
                                           _PICK_SV_Y,
                                           _PICK_W - _PICK_M,
                                           _PICK_SV_Y + _PICK_SV_H)
            # beta12：HEX 胶囊用两行共用宽度，命中区与绘制严格同一条几何
            self._hex_rect = self._wrect(_PICK_M, _PICK_HEX_Y,
                                         _PICK_M + self._hex_w_log,
                                         _PICK_HEX_Y + _PICK_HEX_H)
            # 方案 B：Alpha 横条与透明度输入胶囊的命中区（窗口物理坐标）
            self._alpha_rect = self._wrect(_PICK_M, _PICK_ALPHA_Y,
                                           _PICK_M + sw,
                                           _PICK_ALPHA_Y + _PICK_ALPHA_H)
            # beta12：透明度胶囊宽按「刚好装 3 个字符」重算，命中区跟着缩窄；
            # beta13：行位与 HEX 胶囊同一行（横向靠右），两者不再占两行。
            self._op_rect = self._wrect(self._op_cap_x0, _PICK_OPROW_Y,
                                        self._op_cap_x0 + self._op_cap_w_log,
                                        _PICK_OPROW_Y + _PICK_OPROW_H)
            self._press = _PressSpring(self.root, self._repaint)

            gx = max(0, (ctypes.windll.user32.GetSystemMetrics(0) - Wp) // 2)
            gy = max(0, int((ctypes.windll.user32.GetSystemMetrics(1) - Hp) * 0.34))
            bg, Pc = _render_toast_bg_solid(Wp, Hp, s, color=PANEL_SOLID, alpha=255)
            self._bg = bg
            # beta11：关闭胶囊几何（内容区物理像素 + 画布外扩 Pc）。
            # 直径走 _dlg_close_size(428, 376) → 30，比主面板 32 小一档；
            # 右侧内边距 26 与标题左内边距对称，圆心垂直对齐标题基线（y=42）。
            _d_log = _dlg_close_size(_PICK_W, _PICK_H)
            _d_px = int(round(_d_log * s))
            _ccx = int(round((_PICK_W - _PICK_M - _d_log / 2.0) * s))
            _ccy = int(round(42.0 * s))
            self._close_geom = (_ccx + Pc, _ccy + Pc, _d_px)
            self._close_gap = int(round((_d_log + 10.0) * k))
            _pad = GLASS_PAD * s
            _hh = _d_px / 2.0
            self._close_hit = (_ccx - _hh + _pad, _ccy - _hh + _pad,
                               _ccx + _hh + _pad, _ccy + _hh + _pad)
            self._toast = _LayeredToast(root, self._paint(), gx - Pc, gy - Pc,
                                        const_alpha=255,
                                        fade=_scale_px(GLASS_FADE, s),
                                        topmost=True)
            win = self._toast.win
            win.bind("<ButtonPress-1>", self._on_press)
            win.bind("<B1-Motion>", self._on_motion)
            win.bind("<ButtonRelease-1>", self._on_release)
            win.bind("<Key>", self._on_key)
            # beta12：粘贴单独接管 —— _LayeredToast 是 overrideredirect + WS_EX_NOACTIVATE
            # 的分层窗，Tk 的 <<Paste>> 虚事件到不了这里，直接读剪贴板走统一校验。
            for _seq in ("<Control-v>", "<Control-V>", "<<Paste>>"):
                try:
                    win.bind(_seq, self._on_paste)
                except Exception:
                    pass
            # 单例：与检测更新卡 / 退出确认卡互斥，开新卡先关掉上一张
            try:
                _prev = getattr(_UpdateDialog, "_live", None)
                if _prev is not None:
                    try:
                        _prev.close()
                    except Exception:
                        pass
                _prev = getattr(_ColorPickerDialog, "_live", None)
                if _prev is not None and _prev is not self:
                    try:
                        _prev.close()
                    except Exception:
                        pass
                _ColorPickerDialog._live = self
            except Exception as _e_live:
                _note_err("_ColorPickerDialog._live", _e_live)
            # beta12：取色窗要接键盘，先剥掉分层窗默认的 WS_EX_NOACTIVATE 再抢焦点
            self._enable_keyboard()
            win.after(60, self._grab_focus)
            win.bind("<Escape>", lambda e: self.close())
            # beta11：关闭胶囊悬停热态走 60ms 光标巡检（与主面板 / 检测更新卡同机制）
            win.after(80, self._hover_poll)
            log("[面板] 取色窗已打开")
        except Exception as e:
            _note_err("_ColorPickerDialog", e)
            self.close()

    # ── 坐标换算：逻辑 → 窗口坐标（色域块本身是物理像素直接算，这里只服务命中判定）──
    def _wrect(self, x0, y0, x1, y1):
        _s = self._geo[4]
        _off = GLASS_PAD * _s
        return (x0 * _s + _off, y0 * _s + _off,
                x1 * _s + _off, y1 * _s + _off)

    @staticmethod
    def _in(r, e):
        """矩形命中：控件矩形本身就是命中范围（色域块按直角矩形整块可拾取）。

        旧实现给色域块额外传圆角半径做四角二次排除，等于把圆角外侧那块空白
        排除在取色范围之外；用户口径相反 —— 取色范围就是直角矩形，圆角只约束
        取样圈的视觉位置（见 _clamp_rrect），不参与命中判定。
        """
        return r[0] <= e.x <= r[2] and r[1] <= e.y <= r[3]

    def _hit_close(self, x, y):
        x0, y0, x1, y1 = self._close_hit
        return x0 <= x <= x1 and y0 <= y <= y1

    def _is_fg(self):
        """本窗（任一 surface）是否仍是前台窗。用于「点到窗外也算失焦提交」。"""
        try:
            _fg = int(_user32.GetForegroundWindow())
        except Exception:
            return True
        return _fg in self._surface_hwnds()

    def _hover_poll(self):
        """60ms 巡检光标是否压在关闭胶囊上（与主面板 / 检测更新卡同一条路子）。"""
        if self._toast is None:
            return
        try:
            pt = _POINT32()
            _user32.GetCursorPos(ctypes.byref(pt))
            px, py = self._toast.pos
            gx, gy, dpx = self._close_geom
            _r = dpx / 2.0
            cx = float(px) + gx
            cy = float(py) + gy
            hot = (cx - _r <= pt.x <= cx + _r) and (cy - _r <= pt.y <= cy + _r)
            if hot != self._close_hot:
                self._close_hot = hot
                self._repaint()
        except Exception as ex:
            _note_err("_ColorPickerDialog._hover_poll", ex)
        # beta13：整窗失焦也算提交 —— 用户点去别的程序，透明度输入不能还挂着未落值
        try:
            if self._op_edit and not self._is_fg():
                self._op_edit = False
                self._commit_alpha()
                self._repaint()
        except Exception as ex:
            _note_err("_ColorPickerDialog._hover_poll.blur", ex)
        try:
            self._toast.win.after(P_HOVER_POLL_MS, self._hover_poll)
        except Exception:
            pass

    def _rgb(self):
        _r, _g, _b = colorsys.hsv_to_rgb(max(0.0, min(1.0, self.h)),
                                         max(0.0, min(1.0, self.s)),
                                         max(0.0, min(1.0, self.v)))
        return (int(round(_r * 255)), int(round(_g * 255)), int(round(_b * 255)))

    # ── beta12：键盘可用性（A2 根因修复）──
    def _surface_hwnds(self):
        """取分层窗各 surface 的 hwnd 列表（外层 + 内层）。"""
        out = []
        t = self._toast
        if t is None:
            return out
        for _tuple in (getattr(t, "_surfaces", None) or []):
            try:
                _h = getattr(_tuple[0], "value", _tuple[0])
                if _h:
                    out.append(int(_h))
            except Exception:
                continue
        return out

    def _enable_keyboard(self):
        """让取色窗真正能接键盘。

        根因：_LayeredToast 是按「纯展示窗」设计的，_attach 给外层与内层 hwnd 都打了
        WS_EX_NOACTIVATE，系统在点击时根本不把键盘焦点交给它，Tk 的 <Key> 绑定永远
        收不到事件 —— 这就是 HEX / 透明度两个输入框「点进去打不了字」的原因。
        这里把该标志剥掉（按位取反保留 WS_EX_LAYERED 等其它位），再抢一次前台焦点。
        """
        self._strip_noactivate()
        self._grab_focus()

    def _strip_noactivate(self):
        """剥掉 WS_EX_NOACTIVATE：Tk 在某些时机（deiconify / 重新贴图）会把它写回，
        所以每次抢焦点前都重新剥一遍，成本极低。"""
        for _hw in self._surface_hwnds():
            try:
                ex = int(_user32.GetWindowLongW(_hw, GWL_EXSTYLE))
                if ex & WS_EX_NOACTIVATE:
                    _user32.SetWindowLongW(_hw, GWL_EXSTYLE,
                                           ctypes.c_long(ex & ~WS_EX_NOACTIVATE))
            except Exception as e:
                _note_err("_ColorPickerDialog._strip_noactivate", e)

    def _grab_focus(self):
        """把键盘焦点按到取色窗上；每次点击都补一次，防止焦点被其它窗抢回去。"""
        win = self._toast.win if self._toast is not None else None
        if win is None:
            return
        self._strip_noactivate()
        try:
            win.focus_force()
        except Exception:
            pass
        _tgt = self._surface_hwnds()
        if not _tgt:
            return

        def _isfg(hw):
            try:
                return int(_user32.GetForegroundWindow()) == int(hw)
            except Exception:
                return False

        for _hw in _tgt:
            try:
                _user32.BringWindowToTop(_hw)
                _user32.SetForegroundWindow(_hw)
                _user32.SetFocus(_hw)
                if _isfg(_hw):
                    return
            except Exception:
                continue
        # 后台进程直接 SetForegroundWindow 常被系统静默拦下（返回 0 也不报错）。
        # 这时把前台窗口的输入队列挂到自己线程上再抢一次，是官方文档给出的可行路径。
        try:
            _fg = int(_user32.GetForegroundWindow())
            if _fg and not any(_isfg(h) for h in _tgt):
                _hw = _tgt[-1]
                _tid_fg = _user32.GetWindowThreadProcessId(_fg, None)
                _tid_me = _user32.GetWindowThreadProcessId(_hw, None)
                if _tid_fg and _tid_me and _tid_fg != _tid_me:
                    _user32.AttachThreadInput(_tid_fg, _tid_me, True)
                    try:
                        _user32.BringWindowToTop(_hw)
                        _user32.SetForegroundWindow(_hw)
                        _user32.SetFocus(_hw)
                    finally:
                        _user32.AttachThreadInput(_tid_fg, _tid_me, False)
        except Exception as e:
            _note_err("_ColorPickerDialog._grab_focus.attach", e)

    # ── beta12：HEX 粘贴（规则 4：四个分支）──
    def _paste_text(self):
        """读剪贴板文本：先试取色窗，再试 root，尽量别因剪贴板持有者切换而失败。"""
        for _owner in (self._toast.win if self._toast is not None else None, self.root):
            if _owner is None:
                continue
            try:
                t = _owner.clipboard_get()
                if isinstance(t, str):
                    return t
            except Exception:
                continue
        return ""

    def _on_paste(self, e=None):
        """粘贴四分支：先过滤非法字符，再按「有没有 #」「有没有超 7 位」分别处理。"""
        try:
            if not self.editing:
                self.editing = True
                self._grab_focus()
            raw = self._paste_text()
            if not raw:
                return "break"
            keep = ""
            for ch in raw:
                if ch == "#" or ch.upper() in _HEX_DIGITS:
                    keep += ch.upper()
            has_hash = keep.startswith("#")
            digits = keep.replace("#", "")
            if has_hash and len(keep) > 7:
                # 分支 2：以 # 开头且超过 7 个合法字符 → 截断到前 7 位（# + 6 位色值）
                digits = digits[:6]
            elif has_hash:
                # 分支 1：以 # 开头且刚好 7 个（或不足）→ 完整放行，不截断多余位
                digits = digits[:6]
            else:
                # 分支 3：不带 # → 取合法十六进制字符，最多 6 位，显示时由前缀补 #
                digits = digits[:6]
            self.hex_txt = digits
            self._hex_sel = False
            self._apply_hex()
            self._repaint()
        except Exception as ex:
            _note_err("_ColorPickerDialog._on_paste", ex)
        return "break"

    def _hex(self):
        return "%02X%02X%02X" % self._rgb()

    def _sync_hex(self):
        if not self.editing:
            self.hex_txt = self._hex()

    # ── 绘制 ──
    def _paint(self, full=False):
        Image, ImageDraw = self._pil
        W, H, Wp, Hp, s, k, ss = self._geo
        f_title, f_body, f_small = self._fonts
        pt = self._pt

        def px(v):
            return int(round(v * k))

        layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        m = px(_PICK_M)
        mx = W - 2 * m
        sv_w = _PICK_W - 2 * _PICK_M - _PICK_STRIP_W - _PICK_GAP
        # ── 拖动帧增量重绘（R2）──
        # 整窗超采样层每帧 LANCZOS 缩采样约 10ms，是单帧耗时的大头。拖动时真正在变的
        # 只有取样圈 / 色相标记 / 透明度指示器 / 胶囊这几块，色域底图与色相条全程走位图
        # 缓存不动，所以按区块 reduce+paste 回上一帧即可，无需整窗重采样。
        # 首帧、配色或缩放变化、以及 full=True（按下 / 松开 / 悬停态切换）仍走整窗路径。
        _dirty = {}

        def mark(_k, _x0, _y0, _x1, _y1):
            _dirty[_k] = (int(_x0), int(_y0), int(_x1), int(_y1))
        self._rects = []

        # beta11：标题右侧让出关闭胶囊的宽度，避免「修改弹窗颜色」与 X 贴到一起
        s_t, _f = _fit_text(d, "修改弹窗颜色", True, pt, 12.5, mx - self._close_gap)
        d.text((m, px(42)), s_t, font=_f, fill=P_CREAM, anchor="lm")
        d.text((m, px(70)), "拖色域取色，或在下方直接输入颜色码", font=f_small,
               fill=P_C3, anchor="lm")

        # 色域块（仅在色相变化时重建位图，拖 S/V 全程走缓存）
        _sv_new = False
        _key = (px(sv_w), px(_PICK_SV_H), round(self.h, 5))
        if self._sv_cache is None or self._sv_cache[0] != _key:
            self._sv_cache = (_key, _pick_sv_img(px(sv_w), px(_PICK_SV_H),
                                                 _sv_round_px(k), self.h))
            _sv_new = True
        if _sv_new:
            mark("sv", m, px(_PICK_SV_Y),
                 m + px(sv_w), px(_PICK_SV_Y) + px(_PICK_SV_H))
        layer.alpha_composite(self._sv_cache[1], (m, px(_PICK_SV_Y)))

        if self._hue_img is None:
            self._hue_img = _pick_hue_img(px(_PICK_STRIP_W), px(_PICK_SV_H),
                                          (_PICK_STRIP_W / 2.0) * k)
        _sx0 = px(_PICK_W - _PICK_M - _PICK_STRIP_W)
        layer.alpha_composite(self._hue_img, (_sx0, px(_PICK_SV_Y)))

        # 色域块的取样圈（先黑后白双环，深浅底色上都看得见）
        # 用户口径（beta15 更正）：取色命中就是直角矩形（整块可拾取）；圆角只约束这颗
        #   圆点的「圆心」—— 圆心可贴到圆角矩形的真实边界（含圆角弧线），圆点一半允许
        #   压出可视边界。这里只挪绘制位置，不动 self.s / self.v，取色值不受影响。
        _cw, _chh = px(sv_w) - 1, px(_PICK_SV_H) - 1
        _mxp = m + int(round(self.s * _cw))
        _myp = px(_PICK_SV_Y) + int(round((1.0 - self.v) * _chh))
        _rr = max(3, px(5.5))
        _fcx, _fcy = _clamp_rrect(_mxp, _myp,
                                  m, px(_PICK_SV_Y),
                                  m + _cw, px(_PICK_SV_Y) + _chh,
                                  _sv_round_px(k))
        _mxp, _myp = int(round(_fcx)), int(round(_fcy))
        d.ellipse([_mxp - _rr, _myp - _rr, _mxp + _rr, _myp + _rr],
                  outline=(0, 0, 0, 150), width=max(1, px(2.6)))
        d.ellipse([_mxp - _rr, _myp - _rr, _mxp + _rr, _myp + _rr],
                  outline=(255, 255, 255, 245), width=max(1, px(1.6)))
        _pad = max(2, px(4))
        mark("ring", _mxp - _rr - _pad, _myp - _rr - _pad,
             _mxp + _rr + _pad, _myp + _rr + _pad)

        # 彩虹条上的色相标记：上下两条短横线
        _sy0 = px(_PICK_SV_Y)
        _sy1 = _sy0 + px(_PICK_SV_H) - 1
        _sym = _sy0 + int(round(self.h * (_sy1 - _sy0)))
        _sx1 = _sx0 + px(_PICK_STRIP_W) - 1
        for _dy in (-max(1, px(1.6)), max(1, px(1.6))):
            _yy = max(_sy0, min(_sy1, _sym + _dy))
            d.line([_sx0, _yy, _sx1, _yy], fill=(255, 255, 255, 235),
                   width=max(1, px(1.5)))
        mark("hmark", _sx0 - max(2, px(2)), _sym - max(2, px(4)),
             _sx1 + max(2, px(2)), _sym + max(2, px(4)))

        # 方案 B：色域块底下同宽 Alpha 横条（左端底色 → 右端当前色），指示器随透明度走
        _ay0 = px(_PICK_ALPHA_Y)
        _ah = max(3, px(_PICK_ALPHA_H))
        _a_new = False
        _akey = (px(sv_w), _ah, self._rgb())
        if self._alpha_cache is None or self._alpha_cache[0] != _akey:
            self._alpha_cache = (_akey, _pick_alpha_img(_akey[0], _akey[1],
                                                       _PICK_R * k, self._rgb()))
            _a_new = True
        if _a_new:
            mark("abar", m, _ay0, m + px(sv_w), _ay0 + _ah)
        layer.alpha_composite(self._alpha_cache[1], (m, _ay0))
        # beta13：指示器由「竖条」改为「圆圈」——圆内直接显示当前色按当前 alpha
        #   合成后的样子（底衬棋盘格，透明时可看穿），外圈双环描边保证深浅底都可见；
        #   圆心 x 随 0~100% 水平移动、垂直严格居中，拖动即时联动。
        _ap = max(0.0, min(1.0, self.op / 100.0))
        _ai = m + int(round((px(sv_w) - 1) * _ap))
        _cy = _ay0 + _ah / 2.0
        _rr = max(4, int(round(_ah * 0.66)))
        # 圆点直径刻意大于条高（胶囊式外挑，属于定稿造型）。
        # beta15：与色域圈统一口径 —— 只约束「圆心」：圆心可贴到横条的真实边界
        #   （两端是半径 _ah/2 的半圆），0% / 100% 时圆点一半允许压出条端。
        _ai, _cy = _clamp_rrect(_ai, _cy,
                                m, _ay0,
                                m + px(sv_w) - 1, _ay0 + _ah,
                                _ah / 2.0)
        _sa = int(round(max(0, min(100, self.op)) * 255.0 / 100.0))
        _d2 = max(1, _rr * 2 + 2)
        _chip = Image.new("RGBA", (_d2, _d2), (0, 0, 0, 0))
        _chd = ImageDraw.Draw(_chip)
        _ck2 = max(2, px(3))
        for _yy in range(0, _d2, _ck2):
            for _xx in range(0, _d2, _ck2):
                if ((_xx // _ck2) + (_yy // _ck2)) % 2 == 0:
                    _chd.rectangle([_xx, _yy, _xx + _ck2 - 1, _yy + _ck2 - 1],
                                   fill=(238, 238, 240, 255))
                else:
                    _chd.rectangle([_xx, _yy, _xx + _ck2 - 1, _yy + _ck2 - 1],
                                   fill=(198, 198, 204, 255))
        _chip.alpha_composite(Image.new("RGBA", (_d2, _d2), self._rgb() + (_sa,)))
        _cmk = Image.new("L", (_d2, _d2), 0)
        ImageDraw.Draw(_cmk).ellipse([0, 0, _d2 - 1, _d2 - 1], fill=255)
        _chip.putalpha(_cmk)
        _cxp = int(round(_ai)) - _d2 // 2
        _cyp = int(round(_cy)) - _d2 // 2
        layer.alpha_composite(_chip, (_cxp, _cyp))
        _b1 = [float(_ai) - _rr, float(_cy) - _rr,
               float(_ai) + _rr, float(_cy) + _rr]
        d.ellipse(_b1, outline=(0, 0, 0, 165), width=max(1, px(2.6)))
        _pad2 = max(2, px(4))
        mark("achip", _cxp - _pad2, _cyp - _pad2,
             _cxp + _d2 + _pad2, _cyp + _d2 + _pad2)
        d.ellipse(_b1, outline=(255, 255, 255, 245), width=max(1, px(1.5)))

        # 颜色码输入框（beta12：宽度与「透明度 + 胶囊 + %」整段严格同宽）
        _hx0, _hy0 = m, px(_PICK_HEX_Y)
        _hw = int(self._row_w)
        _hh = px(_PICK_HEX_H)
        mark("hexrow", _hx0 - max(2, px(2)), _hy0 - max(2, px(2)),
             _hx0 + int(self._row_w) + max(2, px(2)), _hy0 + _hh + max(2, px(2)))
        d.rounded_rectangle([_hx0, _hy0, _hx0 + _hw - 1, _hy0 + _hh - 1],
                            radius=px(_PICK_R), fill=P_SEG_TRACK,
                            outline=P_ACC if self.editing else P_FOOT_LINE,
                            width=max(1, ss))
        _pc = max(4, px(9))
        _py = _hy0 + (_hh - _pc) // 2
        # beta12：预览色块改成「棋盘格底衬 + 当前色按透明度合成」，真透明一眼可见
        _swx, _swy = _hx0 + px(10), _py
        # beta13：透明度下探到 0 —— 0 时预览块应当只剩棋盘格（全透），不再兜底成 1
        _sa = int(round(max(0, min(100, self.op)) * 255.0 / 100.0))
        _ck = max(2, px(4))
        _cb = Image.new("RGBA", (_pc, _pc), (0, 0, 0, 0))
        _cd = ImageDraw.Draw(_cb)
        _cd.rectangle([0, 0, _pc - 1, _pc - 1], fill=(238, 238, 240, 255))
        for _yy in range(0, _pc, _ck):
            for _xx in range(0, _pc, _ck):
                if ((_xx // _ck) + (_yy // _ck)) % 2 == 1:
                    _cd.rectangle([_xx, _yy, _xx + _ck - 1, _yy + _ck - 1],
                                  fill=(198, 198, 204, 255))
        _cb.alpha_composite(Image.new("RGBA", (_pc, _pc), self._rgb() + (_sa,)))
        _mk = Image.new("L", (_pc, _pc), 0)
        ImageDraw.Draw(_mk).rounded_rectangle([0, 0, _pc - 1, _pc - 1],
                                              radius=max(2, px(2.5)), fill=255)
        _cb.putalpha(_mk)
        layer.alpha_composite(_cb, (_swx, _swy))
        d.rounded_rectangle([_swx, _swy, _swx + _pc - 1, _swy + _pc - 1],
                            radius=max(2, px(2.5)), outline=(255, 255, 255, 90),
                            width=max(1, ss))
        _tx = _hx0 + px(10) + _pc + px(8)
        _txt = "#" + (self.hex_txt or "")
        # 未满 6 位时用暗色占位，提示还得接着敲
        _ink = P_CREAM if len(self.hex_txt or "") == 6 else P_C2
        d.text((_tx, _hy0 + _hh / 2.0), _txt, font=f_body, fill=_ink, anchor="lm")
        if self.editing:
            _caret = _tx + int(round(d.textlength(_txt, font=f_body))) + px(1.5)
            d.line([_caret, _hy0 + px(8), _caret, _hy0 + _hh - px(8)],
                   fill=P_ACC, width=max(1, px(1.4)))
        # 方案 B：原「6 位 HEX，不带 #」提示已删，改为「透明度」+ 0~100 输入胶囊 + %
        # beta13：与 HEX 胶囊合并成同一行 —— HEX 胶囊贴左缘，透明度段（标签+胶囊+%）
        #         整体贴右缘，两段共用同一条行顶/行高，垂直基线天然对齐。
        _olab = px(self._op_row_x0)
        _oy0 = px(_PICK_OPROW_Y)
        _oh = px(_PICK_OPROW_H)
        _opx0 = px(self._op_cap_x0)
        mark("opcap", _olab - max(2, px(2)), _oy0 - max(2, px(2)),
             px(self._row_right) + max(3, px(4)), _oy0 + _oh + max(2, px(2)))
        _opx1 = _opx0 + self._op_cap_w - 1
        d.text((_olab, _oy0 + _oh / 2.0), u"\u900f\u660e\u5ea6", font=f_small,
               fill=P_C3, anchor="lm")
        d.rounded_rectangle([_opx0, _oy0, _opx1, _oy0 + _oh - 1],
                            radius=px(_PICK_R), fill=P_SEG_TRACK,
                            outline=P_ACC if self._op_edit else P_FOOT_LINE,
                            width=max(1, ss))
        _opcx = (_opx0 + _opx1) / 2.0
        _opv = (self._op_buf or "") if self._op_edit else str(self.op)
        if _opv:
            d.text((_opcx, _oy0 + _oh / 2.0), _opv, font=f_body,
                   fill=P_CREAM, anchor="mm")
        # 编辑态光标：空串时停在正中，有字时紧跟末位（胶囊只有 3 字宽，不再放占位提示）
        if self._op_edit:
            _oc = (_opcx + int(round(d.textlength(_opv, font=f_body))) / 2.0
                   + px(1.5))
            d.line([_oc, _oy0 + px(8), _oc, _oy0 + _oh - px(8)],
                   fill=P_ACC, width=max(1, px(1.4)))
        # % 右对齐到整行右缘（= 色相条右边缘 402，与 HEX 胶囊左缘对称）
        d.text((px(self._row_right) - 1, _oy0 + _oh / 2.0), "%", font=f_small,
               fill=P_C3, anchor="rm")

        # 按钮行：主操作（确认）恒定最右，次操作白色，顺序与全局一致
        bh = px(36)
        by = H - px(20) - bh
        xr = W - m
        _by0 = by
        _fbtn = _load_font(False, pt(11.0))

        # 方案 B：左下角「测试弹窗」——底色实时填充当前取色，点一下弹预览
        _tbw = max(px(78), int(d.textlength(u"\u6d4b\u8bd5\u5f39\u7a97", font=_fbtn)
                               + 2 * px(18)))
        _tc = self._rgb()
        _tlum = 0.299 * _tc[0] + 0.587 * _tc[1] + 0.114 * _tc[2]
        _tink = (24, 24, 26, 255) if _tlum > 148 else (250, 247, 241, 255)
        _tsc = self._press.scale(_PICK_TEST_KEY) if self._press is not None else 1.0
        _tw2, _th2 = int(round(_tbw * _tsc)), int(round(bh * _tsc))
        _tx2 = m + int(round((_tbw - _tw2) / 2.0))
        _pad3 = max(2, px(3))
        mark("tbtn", m - _pad3, _by0 - _pad3,
             m + _tbw + _pad3, _by0 + bh + _pad3)
        _ty2 = _by0 + int(round((bh - _th2) / 2.0))
        d.rounded_rectangle([_tx2, _ty2, _tx2 + _tw2 - 1, _ty2 + _th2 - 1],
                            radius=px(10), fill=_tc + (255,),
                            outline=(255, 255, 255, 70), width=max(1, ss))
        d.text((_tx2 + _tw2 / 2.0, _ty2 + _th2 / 2.0), u"\u6d4b\u8bd5\u5f39\u7a97",
               font=_fbtn, fill=_tink, anchor="mm")
        self._rects.append((m / float(ss) + GLASS_PAD * s,
                            _by0 / float(ss) + GLASS_PAD * s,
                            (m + _tbw) / float(ss) + GLASS_PAD * s,
                            (_by0 + bh) / float(ss) + GLASS_PAD * s,
                            lambda: self._fire_button(_PICK_TEST_KEY, self._test_popup)))

        def _ok():
            self._apply_hex()
            if len(self.hex_txt or "") != 6:
                self.hex_txt = self._hex()
            if callable(self.on_apply):
                # beta14：透明度随「确认」一起落库（0~100% → 0~255 alpha）；百分比没被
                #   动过时直接沿用打开时的原始 alpha，避免 255→百分比→255 的取整漂移。
                #   兼容只收一个参数的老回调。
                _opv = max(0, min(100, int(self.op)))
                _a255 = (int(getattr(self, "_init_a255", 255))
                         if _opv == int(getattr(self, "_init_op", -1))
                         else int(round(_opv * 255.0 / 100.0)))
                try:
                    self.on_apply("#" + self.hex_txt, max(0, min(255, _a255)))
                except TypeError:
                    self.on_apply("#" + self.hex_txt)

        # beta11：去掉「取消」——右上角关闭胶囊承担取消语义（关窗即不落库），
        # 底部只留「恢复主题默认」与「确认」，两个按钮按 px(10) 正常间距从右往左排，
        # 中间不再空出取消所占的那一格。
        _bbx = []
        # 「恢复主题默认」与「确认」点击生效后都关窗（default_close=True），
        #   关窗时序仍由 _fire_button 统一负责（先执行动作，再 close）。
        buttons = [("恢复主题默认", self._do_reset, False, True),
                   ("确认", _ok, True, True)]
        for txt, act, primary, close_after in reversed(sorted(list(buttons),
                                                             key=lambda b: 1 if b[2] else 0)):
            bw = max(px(64), int(d.textlength(txt, font=_fbtn) + 2 * px(18)))
            bw0, bh0 = bw, bh
            _sc = self._press.scale(txt) if self._press is not None else 1.0
            bw, bh = int(round(bw0 * _sc)), int(round(bh0 * _sc))
            by = _by0 + int(round((bh0 - bh) / 2.0))
            x0 = xr - bw0 + int(round((bw0 - bw) / 2.0))
            if primary:
                d.rounded_rectangle([x0, by, x0 + bw - 1, by + bh - 1],
                                    radius=px(10), fill=P_ACC)
                tcol = (250, 247, 241, 255)
            else:
                d.rounded_rectangle([x0, by, x0 + bw - 1, by + bh - 1],
                                    radius=px(10), fill=P_BTN2_FILL,
                                    outline=P_BTN2_LINE, width=max(1, ss))
                tcol = P_BTN2_INK
            d.text((x0 + bw / 2.0, by + bh / 2.0), txt, font=_fbtn,
                   fill=tcol, anchor="mm")
            _rx0 = xr - bw0
            _bbx.append((_rx0, xr))
            self._rects.append((_rx0 / float(ss) + GLASS_PAD * s,
                                _by0 / float(ss) + GLASS_PAD * s,
                                (_rx0 + bw0) / float(ss) + GLASS_PAD * s,
                                (_by0 + bh0) / float(ss) + GLASS_PAD * s,
                                (lambda _t=txt, _a=act, _c=bool(close_after):
                                 self._fire_button(_t, _a, _c))))
            xr = _rx0 - px(10)
        if _bbx:
            _p4 = max(2, px(3))
            mark("btns", min(a for a, b in _bbx) - _p4, _by0 - _p4,
                 max(b for a, b in _bbx) + _p4, _by0 + bh + _p4)

        img = self._blit_layer(layer, _dirty, full)
        # beta11：右上角关闭胶囊叠在成品图上（与主面板 / 检测更新卡同一画法）
        if self._close_geom:
            img = _dlg_close_paint(img, self._close_geom[0], self._close_geom[1],
                                   self._close_geom[2], self._close_hot)
        return img

    # ── R2：拖动帧增量重绘 ──
    def _static_sig(self):
        """整窗帧能否复用的静态签名：缩放 / 底板 / 配色 / 字体 / 行宽布局。"""
        def _v(n):
            try:
                x = globals().get(n)
                return tuple(x) if isinstance(x, (list, tuple)) else x
            except Exception:
                return None

        out = [self._geo, id(self._bg), id(self._fonts), get_theme(),
               get_theme_custom(), self._row_w, self._op_cap_w,
               self._op_cap_x0, self._row_right, self._close_gap]
        for _n in _PICK_SIG_CONSTS:
            out.append(_v(_n))
        return repr(out)

    def _blit_layer(self, layer, dirty, full=False):
        """超采样内容层 → 屏幕 1x 帧：拖动帧只重采样脏区块，其余沿用上一帧。

        整窗路径用整数倍 reduce(BOX) 代替 LANCZOS（快约 2.4 倍，肉眼无差）；
        增量路径把脏区块按 ss 对齐后 reduce，再 paste 回上一帧的对应位置，
        单帧缩采样开销从约 10ms 降到 1ms 以内，且结果与整窗路径逐像素一致。
        """
        Image = self._pil[0]
        W, H, Wp, Hp, s, k, ss = self._geo
        Wp, Hp = int(round(Wp)), int(round(Hp))
        sig = self._static_sig()
        prev = self._frame1x
        if full or prev is None or prev.size != (Wp, Hp) or sig != self._frame_sig:
            if ss > 1 and W % ss == 0 and H % ss == 0:
                small = layer.reduce(ss)
            else:
                small = layer.resize((Wp, Hp), Image.BOX)
            self._frame1x = _compose(self._bg.copy(), small)
            self._frame_sig = sig
            self._mark_prev = dict(dirty)
            return self._frame1x.copy()
        if not dirty:
            self._mark_prev = {}
            return prev.copy()
        rect = []
        _old = self._mark_prev or {}
        for _box in list(dirty.values()) + list(_old.values()):
            x0, y0, x1, y1 = _box
            if ss > 1:
                x0 -= x0 % ss
                y0 -= y0 % ss
            x0, y0 = max(0, x0), max(0, y0)
            x1, y1 = min(W, x1), min(H, y1)
            if x1 > x0 and y1 > y0:
                rect.append((x0, y0, x1, y1))
        rect.sort()
        merged = []
        for _r in rect:
            if merged and _r[0] <= merged[-1][2] and _r[1] <= merged[-1][3]:
                _m = merged[-1]
                merged[-1] = (min(_m[0], _r[0]), min(_m[1], _r[1]),
                              max(_m[2], _r[2]), max(_m[3], _r[3]))
            else:
                merged.append(_r)
        img = prev.copy()
        for x0, y0, x1, y1 in merged:
            tw = max(1, int(round((x1 - x0) / float(ss)))) if ss > 1 else (x1 - x0)
            th = max(1, int(round((y1 - y0) / float(ss)))) if ss > 1 else (y1 - y0)
            bx, by = x0 // ss, y0 // ss
            tw, th = min(tw, Wp - bx), min(th, Hp - by)
            if tw <= 0 or th <= 0:
                continue
            sub = layer.crop((x0, y0, x0 + tw * ss, y0 + th * ss))
            if ss > 1 and sub.size == (tw * ss, th * ss):
                sub1 = sub.reduce(ss)
            else:
                sub1 = sub.resize((tw, th), Image.BOX)
            if sub1.size != (tw, th):
                sub1 = sub1.resize((tw, th), Image.BOX)
            bgb = self._bg.crop((bx, by, bx + tw, by + th))
            img.paste(_compose(bgb, sub1), (bx, by))
        self._frame1x = img.copy()
        self._mark_prev = dict(dirty)
        return img

    def _repaint(self, full=False):
        if self._toast is None:
            return
        try:
            _layer_set_image(self._toast, self._paint(full))
        except Exception as e:
            _note_err("_ColorPickerDialog.repaint", e)

    def _repaint_async(self):
        """拖动时合帧重绘：同一轮 Tk 事件循环内只画一帧（after(0)，不额外压 16ms 节拍），
        避免高频 Motion 排队堆积把 UI 顶住。实测 16 事件洪峰由 132.5ms 降到 8.1ms。"""
        if self._pend:
            return
        self._pend = True

        def _go():
            self._pend = False
            self._repaint()
        try:
            self.root.after(_DRAG_FRAME_MS, _go)
        except Exception:
            self._pend = False
            self._repaint()

    # ── 交互 ──
    def _set_sv(self, e):
        x0, y0, x1, y1 = self._sv_rect
        self.s = max(0.0, min(1.0, (e.x - x0) / max(1.0, (x1 - x0))))
        self.v = 1.0 - max(0.0, min(1.0, (e.y - y0) / max(1.0, (y1 - y0))))
        self._sync_hex()

    def _set_hue(self, e):
        x0, y0, x1, y1 = self._strip_rect
        self.h = 0.999 * max(0.0, min(1.0, (e.y - y0) / max(1.0, (y1 - y0))))
        self._sync_hex()

    def _on_press(self, e):
        try:
            # beta12：点任意位置都把键盘焦点按回本窗（否则分层窗拿不到 <Key>）
            self._grab_focus()
            # beta13：透明度输入「失焦即提交」——先把当前是否点在本胶囊内判出来，
            #   凡点到窗内其它任何位置（含色域块、alpha 条、按钮、空白）都先落值再继续，
            #   不用非得敲回车。
            _hit_op = self._in(self._op_rect, e)
            if self._op_edit and not _hit_op:
                self._op_edit = False
                self._commit_alpha()
                self._repaint()
            # beta11：关闭胶囊优先命中——关窗即等同旧「取消」，不落库不改色。
            if self._hit_close(e.x, e.y):
                self.close()
                return
            if self.editing:
                self.editing = False
                self._repaint()
            if _hit_op:
                self.editing = False
                self._op_edit = True
                self._op_buf = ""
                self._repaint()
                return
            if self._in(self._alpha_rect, e):
                self.editing = False
                self._op_edit = False
                self._drag = "alpha"
                self._set_alpha(e)
                self._repaint()
                return
            if self._in(self._hex_rect, e):
                # 点入即进入编辑：选中态（_hex_sel）表示「下一次输入直接覆盖旧值」
                self.editing = True
                self._hex_sel = True
                self._op_edit = False
                self._grab_focus()
                self._repaint()
                return
            if self._in(self._sv_rect, e):
                self._drag = "sv"
                self._set_sv(e)
                self._repaint()
                return
            if self._in(self._strip_rect, e):
                self._drag = "hue"
                self._set_hue(e)
                self._repaint()
                return
            for x0, y0, x1, y1, act in self._rects:
                if x0 <= e.x <= x1 and y0 <= e.y <= y1:
                    # 方案 B：动作里自带按压回弹与关窗时序，这里不再抢先 close
                    if callable(act):
                        try:
                            act()
                        except Exception as ex:
                            _note_err("_ColorPickerDialog.action", ex)
                    return
            # 点空白不关闭：选到一半误触不该把窗口弄丢；beta9 起空白区可按住拖动整窗
            if self._toast is not None:
                self._drag = "win"
                # 统一用物理像素坐标，避免 Tk 逻辑像素与分层窗物理坐标不匹配
                pt0 = _POINT32()
                _user32.GetCursorPos(ctypes.byref(pt0))
                self._drag_from = (int(pt0.x), int(pt0.y))
                self._drag_origin = tuple(self._toast.pos)
        except Exception as e2:
            _note_err("_ColorPickerDialog._on_press", e2)

    def _on_motion(self, e):
        try:
            if self._drag == "alpha":
                self._set_alpha(e)
                self._repaint_async()
                return
            if self._drag == "sv":
                self._set_sv(e)
                self._repaint_async()
            elif self._drag == "hue":
                self._set_hue(e)
                self._repaint_async()
            elif self._drag == "win" and self._toast is not None \
                    and self._drag_origin is not None:
                pt = _POINT32()
                _user32.GetCursorPos(ctypes.byref(pt))
                dx = int(pt.x) - self._drag_from[0]
                dy = int(pt.y) - self._drag_from[1]
                self._toast.move(self._drag_origin[0] + dx, self._drag_origin[1] + dy)
        except Exception as e2:
            _note_err("_ColorPickerDialog._on_motion", e2)

    def _on_release(self, e):
        if self._drag:
            self._drag = ""
            self._drag_from = None
            self._drag_origin = None
            self._repaint()

    def _apply_hex(self):
        t = (self.hex_txt or "").strip().lstrip("#").upper()
        if len(t) != 6:
            return
        try:
            _r, _g, _b = int(t[0:2], 16), int(t[2:4], 16), int(t[4:6], 16)
        except Exception:
            return
        self.h, self.s, self.v = colorsys.rgb_to_hsv(_r / 255.0, _g / 255.0, _b / 255.0)
        self.hex_txt = t

    def _on_key(self, e):
        try:
            ks = getattr(e, "keysym", "") or ""
            ch = getattr(e, "char", "") or ""
            if self._op_edit:
                if ks in ("Return", "KP_Enter"):
                    self._op_edit = False
                    self._commit_alpha()
                    self._repaint()
                    return "break"
                if ks == "Escape":
                    self._op_edit = False
                    self._op_buf = ""
                    self._repaint()
                    return "break"
                if ks == "BackSpace":
                    self._op_buf = (self._op_buf or "")[:-1]
                    self._repaint()
                    return "break"
                if ch and ch.isdigit():
                    self._op_buf = ((self._op_buf or "") + ch)[:3]
                    self._repaint()
                    return "break"
                # beta13：允许输入负号（仅首位），提交时统一钳到 0
                if ch == "-" and not (self._op_buf or ""):
                    self._op_buf = "-"
                    self._repaint()
                    return "break"
                return "break"
            if self.editing:
                if ks in ("Return", "KP_Enter"):
                    self.editing = False
                    self._apply_hex()
                    if len(self.hex_txt or "") != 6:
                        self.hex_txt = self._hex()
                    self._repaint()
                    return "break"
                if ks == "Escape":
                    self.editing = False
                    self.hex_txt = self._hex()
                    self._repaint()
                    return "break"
                if ks == "BackSpace":
                    if self._hex_sel:
                        self.hex_txt = ""
                        self._hex_sel = False
                    else:
                        self.hex_txt = (self.hex_txt or "")[:-1]
                    self._apply_hex()
                    self._repaint()
                    return "break"
                if ks in ("Tab", "Shift_L", "Shift_R", "Control_L", "Control_R",
                          "Alt_L", "Alt_R", "Caps_Lock"):
                    return "break"
                if ks in ("Left", "Right", "Up", "Down", "Home", "End",
                          "Prior", "Next", "Insert"):
                    return "break"
                if ch and ch == "#":
                    # 首位 # 只做显示前缀（画布固定画 "#" + 6 位），按下去不再入栈
                    self._hex_sel = False
                    self._repaint()
                    return "break"
                if ch and ch.upper() in _HEX_DIGITS:
                    # 规则 2：只收 0-9/a-f/A-F，满 6 位锁定；非法字符直接丢弃（不显示、不重绘）
                    if self._hex_sel:
                        self.hex_txt = ""
                        self._hex_sel = False
                    if len(self.hex_txt or "") < 6:
                        self.hex_txt = ((self.hex_txt or "") + ch.upper())[:6]
                        self._apply_hex()
                        self._repaint()
                    return "break"
                return "break"
            if ks == "Escape":
                self.close()
                return "break"
        except Exception as e2:
            _note_err("_ColorPickerDialog._on_key", e2)

    # ── 方案 B：透明度与测试弹窗 ──
    def _set_alpha(self, e):
        x0, y0, x1, y1 = self._alpha_rect
        p = max(0.0, min(1.0, (e.x - x0) / max(1.0, float(x1 - x0))))
        # beta13：0~100%，左端 0（全透）、右端 100（不透明），与棋盘格渐变条同一条映射
        self.op = max(0, min(100, int(round(p * 100.0))))

    def _commit_alpha(self):
        t = (self._op_buf or "").strip()
        if t:
            try:
                # 越界直接钳制：120 → 100，负数 → 0（不再只在 1~100 之间夹）
                self.op = max(0, min(100, int(float(t))))
            except Exception:
                pass
        self._op_buf = ""

    def _fire_button(self, key, act, close_after=False):
        """按钮点击：动作当场执行；close_after=True 的两个按钮点击即执行即关窗。

        beta17 曾让关窗按钮「等弹簧回稳再关窗」（回弹完整，但要等 ~180ms 窗口才
        消失）。beta18：用户口径改为「不要按压回弹，点了就生效、立刻就关」：
          1) 「恢复主题默认」「确认」：不 down / 不 up / 不订阅 _PressSpring.on_settle
             / 不排任何 after —— act() 与 close() 在同一个点击回调里跑完，同帧完成；
          2) 动作结果与之前完全一致（act() 本身及其调用参数一字未改，只是不再等动效）；
          3) close() 内部 p.stop() 会取消帧定时器并清空 items/_settle，关窗后不留
             任何弹簧实例与定时器；self._closing / _closed 保证只关一次；
          4) 其余按钮（「测试弹窗」等）时序与动效保持原样：down → after(SW_PRESS_MS)
             → up → act。
        """
        p = self._press
        if self._closing:
            return
        if not close_after:
            if p is not None:
                p.down(key)

            def _go_plain():
                if p is not None:
                    p.up(key)
                try:
                    if callable(act):
                        act()
                except Exception as ex:
                    _note_err("_ColorPickerDialog.action", ex)

            try:
                self.root.after(SW_PRESS_MS, _go_plain)
            except Exception:
                _go_plain()
            return

        # ── 关窗按钮（「恢复主题默认」「确认」）：动作当场生效 + 立即关窗，不播动效 ──
        # beta18：不再 p.down/up、不订阅 on_settle、不排任何 after —— 整条路径只剩
        #   act() → close() 两个同步调用，点击那一帧动作已落库、窗口已消失。
        #   close() 内部的 p.stop() 负责取消帧定时器并清空 items/_settle，
        #   所以关窗后不会残留弹簧实例或定时器。
        self._closing = True
        try:
            if callable(act):
                act()
        except Exception as ex:
            _note_err("_ColorPickerDialog.action", ex)
        try:
            self.close()
        except Exception as ex:
            _note_err("_ColorPickerDialog.close_after_action", ex)

    def _test_popup(self):
        """弹出「当前取色效果」的测试弹窗。

        直接复用主面板「发送一条测试弹窗」的同一条链路（_show_toast），只把当前
        选取色作为弹窗底传进去：尺寸、圆角、阴影、字号、字色亮度自适应、右下角
        定位与叠放规则都与主面板完全一致，不再自造第二套预览窗。
        """
        try:
            _show_toast(self.root, "WeChatNotifier", u"\u8fd9\u662f\u4e00\u6761\u6d4b\u8bd5\u5f39\u7a97",
                        color=self._rgb(),
                        alpha=int(round(self.op * 255.0 / 100.0)))
            log("[面板] 测试弹窗已弹出（#" + str(self.hex_txt)
                + " / 透明度 " + str(self.op) + "）")
        except Exception as ex:
            _note_err("_ColorPickerDialog._test_popup", ex)

    def _do_reset(self):
        """「恢复主题默认」：把预览拨回默认配色并让外层清掉 theme_custom，随后关窗。

        beta12 修复「点了没反应」：原实现只调 on_reset 清掉 theme_custom，预览取色
        仍是旧值，视觉上毫无变化。beta14：用户口径改为「点击生效后关闭弹窗」——
        仍先本地还原预览（RGB 回到打开时的默认色、透明度回到主题默认 alpha），
        再通知外层清 theme_custom（落盘仍走 on_reset 这一个入口），最后由
        _fire_button(close_after=True) 统一关窗，不再把取色窗重新顶回最前。
        """
        try:
            self.editing = False
            self._hex_sel = False
            self._op_edit = False
            self._op_buf = ""
            _r, _g, _b = self._def_rgb
            self.h, self.s, self.v = colorsys.rgb_to_hsv(_r / 255.0, _g / 255.0, _b / 255.0)
            self.hex_txt = "%02X%02X%02X" % (_r, _g, _b)
            self.op = int(self._def_op)
            self._repaint()
            log("[面板] 取色窗已恢复主题默认预览（#"
                + self.hex_txt + " / 透明度 " + str(self.op) + "，未落盘）")
        except Exception as e:
            _note_err("_ColorPickerDialog._do_reset_preview", e)
        try:
            if callable(self.on_reset):
                self.on_reset()
        except Exception as e:
            _note_err("_ColorPickerDialog._do_reset", e)
        # beta14：点击即生效后关窗（由 _fire_button(close_after=True) 负责），
        #   所以这里不再把取色窗重新顶回最前，也不再重复重绘。

    def close(self):
        """关窗（beta17 幂等）：重复调用只生效一次，窗口已销毁也不抛 TclError。

        注意 _closing 与 _closed 的分工：_closing 由 _fire_button 在点击瞬间就置位
        （用来拦关闭途中的重入点击），所以这里只认 _closed，否则「等回稳再关窗」
        的回调会被自己的闸门挡回去，窗口永远不关。
        """
        if getattr(self, "_closed", False):
            return
        self._closed = True
        self._closing = True
        p = getattr(self, "_press", None)
        if p is not None:
            try:
                p.stop()      # 先停按压/回弹帧循环，再销毁窗口，避免帧回调打到死窗
            except Exception as ex:
                _note_err("_ColorPickerDialog.close.press", ex)
        try:
            if getattr(_ColorPickerDialog, "_live", None) is self:
                _ColorPickerDialog._live = None
        except Exception:
            pass
        t = getattr(self, "_toast", None)
        self._toast = None
        if t is not None:
            try:
                w = getattr(t, "win", None)
                if w is not None and not w.winfo_exists():
                    return
                t.destroy()
            except Exception as e:
                _note_err("_ColorPickerDialog.close", e)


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
        # beta11：进度窗属更新流程的第二、三层（下载中 / 安装中），取消关闭胶囊。
        # 这类窗只该由流程本身关闭：下载线程 done() 收窗、安装启动后随程序一起退出，
        # 给它一枚 X 只会让人以为「点掉就中断了下载」，实际线程还在跑。
        self._pc = 0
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
            bg, Pc = _render_toast_bg_solid(Wp, Hp, s, color=PANEL_SOLID, alpha=255)
            self._bg = bg
            # beta11：不再计算关闭胶囊几何，标题也不必为它让位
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
        mx_title = mx
        s_title, f_title = _fit_text(d, t["title"], True, pt, 12.5, mx_title)
        s_line1, f_body = _fit_text(d, t["line1"], False, pt, 11.0, mx)
        s_line2, f_small = _fit_text(d, t["line2"], False, pt, 10.0, mx)
        d.text((m, int(round(42 * k))), s_title, font=f_title,
               fill=P_CREAM, anchor="lm")
        d.text((m, int(round(79 * k))), s_line1, font=f_body,
               fill=P_C2, anchor="lm")
        by = int(round(99 * k))
        bh = int(round(11 * k))
        if self._show_bar:
            bx0, bx1 = m, W - m
            rad = int(bh / 2.0)
            d.rounded_rectangle([bx0, by, bx1, by + bh], radius=rad,
                                fill=P_BAR_TRACK)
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
               fill=P_C3, anchor="lm")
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


# ── beta16：面板打开后预初始化（预热）──
#   定位证据（离屏实测，s=1.0）：面板首帧只构建「底板 + 当前状态的控件层」，其余弹窗类
#   资源全是首次用到才算——测试弹窗文字层 _render_toast_text 97~113ms、测试弹窗底板
#   _toast_static(380x110) 35~63ms、检测更新卡 _toast_static(428x186/206) 80/68ms、
#   取色弹窗底板 _toast_static(428x396) 116~129ms、色域/色相/透明度位图 3.3/0.5/0.6ms、
#   弹窗字体 4 枚 0.3ms。开关另有缺口：_build 出的首帧没回填 _last_img/_sw_base，
#   首点 _sw_paint 取不到底板直接 return（动效等于没跑），落位还要 59~105ms 整面板重绘。
#   预热只往缓存里填「与真实调用同参数」的产物，不改任何绘制分支，所以视觉逐像素一致。
P_WARM_DELAY_MS = 150     # 首帧贴出后再等这么久才起预热，绝不与显示抢路
P_WARM_GAP_MS = 12        # 每项之间让出一帧，主线程单帧占用始终≈0
_PANEL_WARM = {"started": False, "done": False, "skip": set(),
               "items": [], "total_ms": 0.0, "thread": None,
               # beta17：预热代次。面板隐藏/退出时 +1，正在跑的预热线程发现代次变了
               #   立刻收工，避免「刚清完缓存又被后台线程重新填满」。
               #   timer 保存 after 排队句柄，仅供诊断（回调自身也校验代次）。
               "gen": 0, "timer": None}
# 预热项 → 用户一旦点过这些控件，该项立刻跳过（不与用户的即时请求抢同一份构建）
_P_WARM_MAP = (
    ("switch", ("sw_login", "sw_tray", "sw_auto", "sw_locked")),
    ("toast", ("ghost",)),
    ("update", ("upd_btn", "gh_btn")),
    ("picker", (P_RGB_NAME,)),
)


def _warm_skip_now(item):
    """预热项是否已被用户的点击抢占（抢占后本项立即放弃，不再重复构建）。"""
    return item in _PANEL_WARM["skip"]


# beta18：关闭面板时**保留不释放**的缓存名（分层释放）。面板自身的静态层
#   缓存 _PANEL_STATIC_CACHE 是重开首帧的关键路径：s=1 时是一张 440*4 × 532*4
#   ≈ 0.9 MB 的超采样画布，清掉后二次打开要重建 + LANCZOS 下采样（实测首帧
#   96.7ms → 333.6ms）。它只随 s / theme / 静态文案指纹失效，主题切换另有
#   _clear_theme_caches() 连它一起清，保留不会留旧色残留。
_WARM_RELEASE_KEEP = ("panel_static",)
_WARM_KEPT_LAST = []          # 上一次释放时「保留未清」的缓存清单（仅用于日志）


def _clear_warm_caches(keep=None):
    """只清预热产出的位图缓存，不动 _PANEL_WARM 状态（供线程中止时自救用）。

    keep：本次要**跳过**的缓存名，默认 _WARM_RELEASE_KEEP（保留面板静态层）。
      面板隐藏/退出走默认值 → 部分释放；需要彻底清空时显式传空元组。
      toast_static 例外：keep 非空时按其键是否属于 _PANEL_TOAST_KEYS 逐项判断，
      面板尺寸项留（面板重开 _rebuild 要用），弹窗尺寸项照清。
    """
    keep = tuple(_WARM_RELEASE_KEEP if keep is None else keep)
    freed = []
    kept = []
    for name, cache in (("panel_static", _PANEL_STATIC_CACHE),
                        ("toast_static", _toast_static_cache),
                        ("bg", _bg_cache),
                        ("text", _text_cache),
                        ("fade_mask", _FADE_MASK_CACHE),
                        ("scale", _SCALE_CACHE)):
        try:
            n = len(cache)
            if not n:
                continue
            if name == "toast_static" and keep:
                if name in keep:
                    kept.append("%s x%d" % (name, n))
                    continue
                drop = [k for k in list(cache.keys()) if k not in _PANEL_TOAST_KEYS]
                hold = n - len(drop)
                for k in drop:
                    cache.pop(k, None)
                if hold:
                    kept.append("%s x%d(面板尺寸)" % (name, hold))
                if drop:
                    freed.append("%s x%d" % (name, len(drop)))
                continue
            if name in keep:
                kept.append("%s x%d" % (name, n))
                continue
            cache.clear()
            freed.append("%s x%d" % (name, n))
        except Exception as e:
            _note_err("_clear_warm_caches." + name, e)
    try:
        _WARM_KEPT_LAST[:] = kept
    except Exception as e:
        _note_err("_clear_warm_caches.kept", e)
    return freed


def _release_warm_blobs(reason="", defer_gc=False):
    """beta18：分层释放——只清弹窗类大块预热产物，**保留面板自身的静态层缓存**。

    预热只往模块级缓存里填东西（见 _warm_plan），面板隐藏时若不清，这些图会一直
    常驻到进程结束；但上一档「全清」把面板静态层也清了，二次打开首帧为了重建
    超采样画布从 96.7ms 涨到 333.6ms（用户口径：重开变慢，不可接受）。本档按
    「面板自己的留、弹窗类的大块清」分层处理：

      留（面板重开的关键路径）：
        _PANEL_STATIC_CACHE  面板静态层 + 控件静态底（超采样画布 CW*CH*ss² *4B，
                             含三枚开关的旋钮位图所在的那层静态形状），关闭后常驻
        _font_cache / _dur_font_cache / _emoji_font_cache（FreeType 字体对象，几十 KB，
          重建要重新读盘；且 PIL 内部句柄释放顺序敏感，刻意常驻）
        theme token（_theme_tokens 的返回值是个小 dict，不占量，随主题缓存走）

      清（弹窗类整幅 RGBA 位图，单张 0.2~3 MB，与面板重开无关）：
        _toast_static_cache  弹窗尺寸底板（阴影 / 柔光 / 描边 / mask）——按尺寸逐项
                             判断：面板尺寸那一组（_PANEL_TOAST_KEYS 登记的
                             388x480@s）**保留**，因为面板重开的 _rebuild 要经
                             _render_toast_bg_solid 重新取它；实测只这一项差
                             首帧 296ms ↔ 96ms。其余弹窗尺寸项照清。
        _bg_cache            弹窗静态底图
        _text_cache          弹窗文字层
        _FADE_MASK_CACHE     淡出蒙版（按尺寸）
        _SCALE_CACHE         按尺寸缓存的缩放值（很小，但同属尺寸派生）

    清掉的项在下次用到时走「缓存 miss → 就地重建」的惰性路径（_toast_static /
    _render_toast_text 都是 hit 判断在前、miss 当场构建），不会报错也不会空白；
    保留的 panel_static 只随 s / theme / 静态文案指纹失效，主题切换由
    _clear_theme_caches() 负责清，不会残留旧色。
    """
    import gc
    freed = _clear_warm_caches()
    # 预热状态归零：下次打开面板重新排一轮预热（弹窗类缓存已被清掉，必须能重建；
    #   保留的 panel_static 会被预热项命中缓存，不会重复构建）
    try:
        _PANEL_WARM["gen"] = _PANEL_WARM.get("gen", 0) + 1
        _PANEL_WARM["started"] = False
        _PANEL_WARM["done"] = False
        _PANEL_WARM["skip"] = set()
        _PANEL_WARM["items"] = []
        _PANEL_WARM["total_ms"] = 0.0
        _PANEL_WARM["thread"] = None
        _PANEL_WARM["timer"] = None
    except Exception as e:
        _note_err("_release_warm_blobs.state", e)
    if not defer_gc:
        try:
            gc.collect()
        except Exception:
            pass
    kept = list(_WARM_KEPT_LAST)
    if freed or kept:
        log("[面板] 释放预热缓存（%s）：清 %s；留 %s"
            % (reason or "hide",
               "、".join(freed) if freed else "无",
               "、".join(kept) if kept else "无"))
    return freed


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
        self.editing = False
        self.label_hover = False    # False / "login"（微信自动登录行说明气泡）
        # v0.3.5-beta2：气泡只剩「微信自动登录」行，"login" → L["bubble_login"]
        self.cap_hover = ""         # 悬停中的控件名：close / gh_btn / upd_btn（见 P_HOVERABLE）
        # v0.3.1：悬停改由系统光标轮询驱动（_hover_poll），Tk 事件只用于拖拽
        self._closed = False        # 面板已销毁：所有 after 计时自行停摆
        self._hover_timer = None    # 光标轮询计时（悬停真值源）
        self._caret_on = True
        self._caret_timer = None
        self._over_border = False
        # 气泡由行标签文本区悬停触发（v0.3.5-beta2：仅「微信自动登录」行）
        self._label_timer = None    # 悬停满 100ms 显示
        self._bubble_timer = None   # 移开 100ms 后消失
        self._label_armed = False
        self._label_target = "login"   # 当前待显示气泡归属的行（v0.3.5-beta2 只有 login）
        self._drag = None
        self._drag_moved = False
        self._hidden_by_user = False
        self.last_redraw_ms = 0.0
        self._last_sig = None
        # v0.3.5 开关动效：key_ → 动效态；_last_img 为最近一帧完整渲染结果（局部重绘基准）
        self._sw_anim = {}
        self._sw_timer = None
        self._last_img = None
        # beta5：干净成图基准（不含任何动画中间帧），_sw_paint 只以它为底，
        # 避免 _redraw 在动画中被调用后把中间帧当底、再叠一帧 ⇒ 旧旋钮残留成双影。
        self._sw_base = None
        # v0.3.5-beta2：停留时间展开菜单（胶囊点击 → 上下展开六项）
        self._dmenu_open = False
        self._dmenu_p = 0.0
        self._dmenu_from = 0.0
        self._dmenu_t0 = 0.0
        self._dmenu_span = 0.2
        self._dmenu_hq_id = None
        self._dmenu_hover = -1
        self._dmenu_timer = None
        self._dmenu_target = 0.0
        # v0.3.5-beta1：隐藏时整个分层窗口被释放，show() 时按需重建
        self.win = None
        self.bg = None
        self._released = False      # True = 图像层已释放，show() 必须重建
        self._rebuild_ms = 0.0      # 最近一次重建耗时（唤出开销实测用）

        s = load_settings()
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
        # v0.3.5：微信自动登录开关真值源 = 计划任务 \WeChatAutoLogin 是否存在
        try:
            self.login_on = get_wechat_autologin()
        except Exception:
            self.login_on = False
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
        # 还原 v0.3.5 版面：灰黑固定色底板 (20,20,22) + alpha 240，
        # 不走抓屏、不带壁纸色，但保留 15/255 的透明度让桌面文字能透出来。
        # （曾把 alpha 拉满 255 变成完全不透明，用户要的正是 240 这一版）
        self.bg, _p = _render_toast_bg_solid(W, H, self.s, color=PANEL_SOLID, alpha=PANEL_DARK_A, keep=True)
        log("[面板] 底板渲染 %.0fms（灰黑固定色 %s / alpha %d，只做一次）"
            % ((time.time() - t0) * 1000.0, PANEL_SOLID, PANEL_DARK_A))
        img = _compose(self.bg, self._render())
        self._create_window(img)

    def _create_window(self, img):
        """建分层窗口并贴首帧：首次构建与「隐藏释放后重建」共用同一条路径。"""
        self.win = _LayeredToast(self.root, img, self.gx - self.P,
                                 self.gy - self.P, const_alpha=255,
                                 fade=_scale_px(GLASS_FADE, self.s),
                                 topmost=True)   # 修复④：恢复置顶（Tk 属性 + SetWindowPos 双保险）
        self._released = False
        try:
            self.win.win.title(PANEL_WIN_TITLE)
        except Exception:
            pass
        _tag_window(self.win, PANEL_WIN_TITLE)
        self._ensure_focus()
        self._start_hover_poll()    # 修复②③：悬停统一由系统光标轮询驱动
        # beta16：首帧已贴出，先补齐首帧缓存（首点动效与后续一致），再把预热排进 after。
        #   顺序不可颠倒：预热一定在显示之后，绝不延后首帧。
        self._last_img = img
        self._sw_base = img
        self._warm_schedule()

    # ── beta16：面板打开后预初始化（预热）──
    def _warm_schedule(self):
        """把预热排进 after 队列；全进程只跑一次（重复打开面板不重复执行）。"""
        if _PANEL_WARM["started"]:
            return
        _PANEL_WARM["started"] = True
        _PANEL_WARM["skip"] = set()
        # beta17：把「排程时的代次」绑进回调。面板在这 150ms 里被关掉时，
        #   代次会被 _release_warm_blobs 抬高，回调一进来就作废，不会起线程。
        _gen = _PANEL_WARM.get("gen", 0)
        try:
            _PANEL_WARM["timer"] = self.root.after(
                P_WARM_DELAY_MS, lambda: self._warm_launch(_gen))
        except Exception as e:
            _PANEL_WARM["started"] = False
            _PANEL_WARM["timer"] = None
            _note_err("_ControlPanel._warm_schedule", e)

    def _warm_launch(self, gen=None):
        """起后台线程跑预热：主线程只留一次线程启动（<1ms），帧预算不被占用。

        实测（离屏 + Tk after(1) 打点，三次运行）：PIL 的重活（LANCZOS / GaussianBlur /
        超采样降采样）执行期间主线程帧间隔 p50≈1.0ms、p99≈2.6~3.1ms、max≈5.7~6.8ms，
        超 8ms 帧数 0，故后台线程既不会卡住面板，也不会与 after 队列抢时间片。
        """
        if gen is None:
            gen = _PANEL_WARM.get("gen", 0)
        _PANEL_WARM["timer"] = None
        if _PANEL_WARM["done"]:
            return
        if gen != _PANEL_WARM.get("gen", 0):
            # 面板在预热延迟窗口内已经隐藏/退出：本代次作废，绝不重建大块位图
            logd("[面板] 预热放弃启动（面板已关闭，代次 %s→%s）"
                 % (gen, _PANEL_WARM.get("gen", 0)))
            _clear_warm_caches()
            return
        try:
            th = threading.Thread(target=self._warm_worker, kwargs={"gen": gen},
                                  name="panel-warm", daemon=True)
            _PANEL_WARM["thread"] = th
            th.start()
        except Exception as e:
            _PANEL_WARM["done"] = True
            _note_err("_ControlPanel._warm_launch", e)

    def _warm_note(self, name):
        """用户点到了某个控件：把对应预热项标成跳过，绝不重复构建同一份资源。"""
        if _PANEL_WARM["done"] or not name:
            return
        for _item, _keys in _P_WARM_MAP:
            if name in _keys:
                _PANEL_WARM["skip"].add(_item)

    def _warm_worker(self, gen=None):
        """按清单逐项预热；每项之间让出 P_WARM_GAP_MS，主线程始终有帧可用。"""
        t_all = time.perf_counter()
        if gen is None:
            # beta17：本代次，面板关掉后代次会变 → 线程一旦发现不一致立刻收工
            gen = _PANEL_WARM.get("gen", 0)
        try:
            plan = self._warm_plan()
        except Exception as e:
            _note_err("_ControlPanel._warm_worker.plan", e)
            _PANEL_WARM["done"] = True
            return
        for item, group, fn in plan:
            if _PANEL_WARM.get("gen", 0) != gen:
                # 面板已隐藏/退出且缓存已被 _release_warm_blobs 清掉：
                #   立刻收工，绝不把大块位图重新填回来。
                logd("[面板] 预热中止（面板已关闭，代次 %s→%s）"
                     % (gen, _PANEL_WARM.get("gen", 0)))
                _clear_warm_caches()   # 收尾：把上一项刚建好的图也一并清掉
                return
            if _warm_skip_now(group):
                logd("[面板] 预热跳过 %s（用户已点击，就地让位）" % item)
                continue
            t0 = time.perf_counter()
            try:
                fn()
            except Exception as e:
                _note_err("_ControlPanel._warm_worker." + item, e)
            _PANEL_WARM["items"].append((item, (time.perf_counter() - t0) * 1000.0))
            time.sleep(P_WARM_GAP_MS / 1000.0)
        if _PANEL_WARM.get("gen", 0) != gen:
            return
        _PANEL_WARM["total_ms"] = (time.perf_counter() - t_all) * 1000.0
        _PANEL_WARM["done"] = True
        try:
            log("[面板] 预热完成 %.0fms：%s" % (_PANEL_WARM["total_ms"],
                  "、".join("%s %.1fms" % (k, v) for k, v in _PANEL_WARM["items"])))
        except Exception as e:
            _note_err("_ControlPanel._warm_worker.log", e)

    def _warm_plan(self):
        """预热清单：每项一次缓存构建，参数与真实调用完全同参。

        刻意拆细（一项只建一份缓存）——线程单次连续占用越短，主线程帧间隔越平，
        实测拆到一个缓存项一项后主线程 after(1) 打点的 max 帧间隔稳定在 8ms 以内。
        """
        s = self.s
        nw, nh = int(NOTIFY_W * s), int(NOTIFY_H * s)               # 测试弹窗（_show_toast）
        pw, ph = int(round(_PICK_W * s)), int(round(_PICK_H * s))   # 取色弹窗底板
        cw = int(round(428 * s))                                    # 检测更新卡
        c1, c2 = int(round(186 * s)), int(round(206 * s))
        k = s * 2
        ptd = lambda p: max(8, int(round(p * k * 96.0 / 72.0)))
        svw = int(round((_PICK_W - 2 * _PICK_M - _PICK_STRIP_W - _PICK_GAP) * k))
        svh = int(round(_PICK_SV_H * k))
        ah = max(3, int(round(_PICK_ALPHA_H * k)))
        rpx = int(_PICK_R * k)
        T_STR = "WeChatNotifier"
        B_STR = u"\u8fd9\u662f\u4e00\u6761\u6d4b\u8bd5\u5f39\u7a97"

        return [
            # 弹窗字体（取色弹窗 / 检测更新卡共用四枚字号）
            ("font_bold_12.5", "fonts", lambda: _load_font(True, ptd(12.5))),
            ("font_reg_11.0", "fonts", lambda: _load_font(False, ptd(11.0))),
            ("font_reg_10.0", "fonts", lambda: _load_font(False, ptd(10.0))),
            # 主题 token 首解析
            ("theme_tokens", "theme", lambda: _theme_tokens(get_theme(), get_theme_custom())),
            # 三枚开关的旋钮动效位图：_sw_paint 每帧按 patch 局部重绘
            ("sw_login", "switch", lambda: _panel_render_sw_patch(
                s, "sw_login", True, {"pos": 1.0, "track": 0.5, "stretch": 0.0, "dim": 0.0})),
            ("sw_tray", "switch", lambda: _panel_render_sw_patch(
                s, "sw_tray", True, {"pos": 1.0, "track": 0.5, "stretch": 0.0, "dim": 0.0})),
            ("sw_auto", "switch", lambda: _panel_render_sw_patch(
                s, "sw_auto", True, {"pos": 1.0, "track": 0.5, "stretch": 0.0, "dim": 0.0})),
            # 检测更新卡几何层（186 / 206 两种高度都备好）
            ("upd_186", "update", lambda: _toast_static(cw, c1, s)),
            ("upd_206", "update", lambda: _toast_static(cw, c2, s)),
            # 主面板「发送一条测试弹窗」整条链路
            ("toast_bg", "toast", lambda: _render_toast_bg(nw, nh, s)),
            ("toast_text", "toast", lambda: _render_toast_text(nw, nh, s, T_STR, B_STR)),
            ("toast_text_ink", "toast", lambda: _render_toast_text(
                nw, nh, s, T_STR, B_STR, ink=(24, 20, 16))),
            # 取色弹窗：整窗底板 + 色域块 / 彩虹条 / 透明度条
            ("pick_bg", "picker", lambda: _render_toast_bg_solid(
                pw, ph, s, color=PANEL_SOLID, alpha=255)),
            ("pick_sv", "picker", lambda: _pick_sv_img(svw, svh, rpx, 0.0)),
            ("pick_hue", "picker", lambda: _pick_hue_img(
                int(round(_PICK_STRIP_W * k)), svh, int(round((_PICK_STRIP_W / 2.0) * k)))),
            ("pick_alpha", "picker", lambda: _pick_alpha_img(svw, ah, _PICK_R * k, tuple(
                (_theme_tokens(get_theme(), get_theme_custom()).get("toast")
                 or PANEL_SOLID))[:3])),
        ]

    # ── 释放 / 重建（v0.3.5-beta1）──
    def _alive(self):
        """分层窗口是否还活着（隐藏释放后为 False）。"""
        w = getattr(self, "win", None)
        if w is None:
            return False
        try:
            return bool(w.winfo_exists())
        except Exception:
            return False

    def _release_visual(self):
        """隐藏时显式释放图像层：销毁分层窗口（两层 DIB 段 + DC + Toplevel）并丢弃
        整幅图像缓存，让关闭面板后的常驻内存回落。代价是下次 show() 要全量重绘一次。"""
        import gc
        w = getattr(self, "win", None)
        self.win = None
        self.bg = None
        self._last_img = None
        self._sw_base = None
        self._last_sig = None
        self._sw_flat = None
        self._sw_anim = {}
        if self._sw_timer is not None:
            try:
                self.root.after_cancel(self._sw_timer)
            except Exception:
                pass
            self._sw_timer = None
        # 隐藏期没有画面可看：悬停轮询（60ms）与插入符闪烁（530ms）一并停掉，
        # 否则 after 循环会一直空转。唤醒时 _create_window 会重新起轮询。
        for attr in ("_hover_timer", "_caret_timer", "_label_timer", "_bubble_timer"):
            t = getattr(self, attr, None)
            if t is not None:
                try:
                    self.root.after_cancel(t)
                except Exception:
                    pass
                setattr(self, attr, None)
        self._caret_on = True
        self._released = True
        if w is not None:
            try:
                w.destroy()       # DeleteObject(hbmp)×2 + DeleteDC×2 + Toplevel.destroy
            except Exception as e:
                _note_err("_ControlPanel._release_visual", e)
        # beta17：预热产物（面板静态层 / 各尺寸弹窗底板 / 静态底图 / 文字层）也随面板
        #   一起释放，不再常驻到进程结束；字体与 theme token 这类小对象保留，
        #   二次 show() 时缓存 miss 走惰性重建（不报错、不空白）。
        try:
            _release_warm_blobs("hide", defer_gc=True)
        except Exception as e:
            _note_err("_ControlPanel._release_visual.warm", e)
        # 缓存全部释放完后，把两次全堆 GC 合并为一次延后到 500ms 后执行；
        # 若 500ms 内重新打开面板（_released=False 或窗口已活）则跳过。
        try:
            old_tid = getattr(self, "_gc_timer", None)
            if old_tid is not None:
                self.root.after_cancel(old_tid)
            def _gc_later():
                self._gc_timer = None
                try:
                    if self._released and not self._alive():
                        import gc
                        gc.collect()
                except Exception:
                    pass
            self._gc_timer = self.root.after(500, _gc_later)
        except Exception:
            pass

    def _rebuild(self):
        """隐藏期窗口已释放：按需重建底板 + 控件层 + 分层窗口，并做一次全量重绘。"""
        t0 = time.time()
        W = max(1, self.CW - 2 * self.P)
        H = max(1, self.CH - 2 * self.P)
        try:
            self.bg, _p = _render_toast_bg_solid(W, H, self.s, color=PANEL_SOLID,
                                                 alpha=PANEL_DARK_A, keep=True)
            img = _compose(self.bg, self._render())
            self._create_window(img)
            self._bind()
            self._last_img = img
            self._last_sig = None
            self._rebuild_ms = (time.time() - t0) * 1000.0
            log("[面板] 隐藏期已释放，重建窗口 %.0fms" % self._rebuild_ms)
        except Exception as e:
            _note_err("_ControlPanel._rebuild", e)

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
            "duration": self.dur_text,
            "editing": self.editing,
            "label_hover": self.label_hover,
            "cap_hover": self.cap_hover,
            "tray_on": self.tray_on,
            "auto_on": self.auto_on,
            "login_on": self.login_on,
            "connected": self.connected,
            "wechat_ver": self.wechat_ver,
            "caret_on": self._caret_on,
            "upd_txt": "检测中" if getattr(self, "_upd_busy", False) else P_FOOT_UPD_TXT,
            # v0.3.10：测试弹窗门禁探测期间为 True，渲染层据此把按钮画成灰暗锁定态（不写文案）
            "test_busy": bool(getattr(self, "_test_busy", False)),
            "sw_anim": self._sw_anim,
            "dur_menu": {"p": self._dmenu_p, "hover": self._dmenu_hover,
                         "cur": int(self.dur_text or DUR_DEFAULT)},
            # v0.3.5beta1：主题进 state，静态层缓存键 (s, theme, 文案指纹) 才会分叉
            "theme": get_theme(),
        }

    def _render(self):
        return _panel_render_controls(self.s, self._state())

    # ── 方案 B：按压回弹（只动图形，不动布局与命中区）──
    def _press_obj(self):
        p = getattr(self, "_press", None)
        if p is None:
            p = _PressSpring(self.root, self._redraw)
            self._press = p
        return p

    def _press_patch(self, img):
        """把四枚按压缩放中的控件重新贴到成品图上；无按压时原图直出。"""
        p = getattr(self, "_press", None)
        if p is None or not p.active():
            return img
        L = _panel_layout(self.s)
        P = GLASS_PAD * self.s
        items = []
        for key in _PRESS_KEYS:
            # beta13：灰暗锁定期间不给测试胶囊做位图缩放 —— 缩放会把灰胶囊和重画的
            # 文案一起缩小，松手再弹回，视觉上像「按钮还能动」，与锁定态矛盾。
            if key == "ghost" and getattr(self, "_test_busy", False):
                continue
            sc = p.scale(key)
            if abs(sc - 1.0) < 0.002:
                continue
            box = L.get(key)
            if not box:
                continue
            x, y, w, h = box
            items.append((x * self.s + P, y * self.s + P,
                          (x + w) * self.s + P, (y + h) * self.s + P, sc))
        return _press_img(img, items)

    def _redraw(self):
        t0 = time.time()
        if not self._alive() or self.bg is None:
            # 隐藏期窗口已被释放：不绘制，show() 重建时一次性补上
            self.last_redraw_ms = 0.0
            return
        try:
            img = _compose(self.bg, self._render())
            self._last_img = img
            # 无动画进行中时这张图才是「干净底」；动画期间 _redraw 出来的图带中间帧，
            # 不能当基准，否则下一帧叠上去就是双旋钮。
            # 按压回弹帧同样不能当基准，否则会叠出残留缩小的胶囊。
            if not self._sw_anim:
                self._sw_base = img
            _layer_set_image(self.win, self._press_patch(img))
        except Exception as e:
            _note_err("_ControlPanel._redraw", e)
        self.last_redraw_ms = (time.time() - t0) * 1000.0
        logd("[面板] 重绘 %.0fms" % self.last_redraw_ms)

    # ── 命中测试 ──
    def _dmenu_hit(self, lx, ly):
        """展开菜单的项命中：单项 30 高，纵向按 40px 命中区上下放宽。"""
        if not self._dmenu_open or self._dmenu_p < 0.35:
            return -1
        mx, my, mw, mh = self.L["dur_menu"]
        if not (mx - 2.0 <= lx <= mx + mw + 2.0):
            return -1
        for i, (ix, iy, iw, ih) in enumerate(self.L["dur_items"]):
            half = min(ih, 40.0) / 2.0
            if abs(ly - (iy + ih / 2.0)) <= half:
                return i
        return -1

    def _hit(self, x, y):
        lx = x / self.s - GLASS_PAD
        ly = y / self.s - GLASS_PAD
        if self._dmenu_hit(lx, ly) >= 0:
            return "dur_item"
        # v0.3.5beta1：底栏主题分段控件（左右两半）与色盘按钮，先于通用循环判定
        # v0.3.5beta8：深浅切换改成「两枚小胶囊各自命中」，大胶囊轨道只剩兜底，
        #   这样悬停高亮能精确落到鼠标所在的某一枚小胶囊上。
        for _nm in ("theme_dark", "theme_light", P_RGB_NAME):
            _bx, _by, _bw, _bh = self.L[_nm]
            # 命中区纵向补足到 40 逻辑像素（深浅小胶囊仅 16 高、RGB 胶囊 30 高）
            _padx = max(0.0, (40.0 - _bw) / 2.0)
            _pady = max(0.0, (40.0 - _bh) / 2.0)
            _bx, _by = _bx - _padx, _by - _pady
            _bw, _bh = _bw + 2.0 * _padx, _bh + 2.0 * _pady
            if _bx <= lx <= _bx + _bw and _by <= ly <= _by + _bh:
                return _nm
        # beta8：大胶囊轨道剩余区（两格之间的缝与两端留白）仍可点，但不做高亮
        _bx, _by, _bw, _bh = self.L["theme_seg"]
        _padx = max(0.0, (40.0 - _bw) / 2.0)
        _pady = max(0.0, (40.0 - _bh) / 2.0)
        if ((_bx - _padx) <= lx <= (_bx + _bw + _padx)
                and (_by - _pady) <= ly <= (_by + _bh + _pady)):
            return "theme_seg"
        # 顺序即优先级：小控件在前，titlebar 兜底
        for name in ("close", "sw_login", "sw_tray", "sw_auto", "field",
                     "ghost", "primary", "gh_btn", "upd_btn",
                     "label_hover_login", "titlebar"):
            if self._sw_lock(name):
                # beta5：未生效（动效未落定）→ 整枚开关吃掉命中，既不响应点击也不误触发窗口拖动
                sx, sy, sw, sh = self.L[name]
                if sx <= lx <= sx + sw and sy <= ly <= sy + sh:
                    return "sw_locked"
                continue
            rx, ry, rw, rh = self.L[name]
            if name == "field":
                # v0.3.5-beta4：正圆 30×30 + 右侧「秒」字槽，命中区横向覆盖到内容区右缘、
                # 纵向补足到 ≥40 逻辑像素
                _ux, _uy, _uw, _uh = self.L["dur_unit"]
                rw = (_ux + _uw) - rx
                _dy = max(0.0, (40.0 - rh) / 2.0)
                ry, rh = ry - _dy, rh + 2.0 * _dy
            if rx <= lx <= rx + rw and ry <= ly <= ry + rh:
                return name
        return None

    def _ensure_focus(self):
        """beta8：不再抢前台。

        面板带 WS_EX_NOACTIVATE，点击无需先激活即可把消息投递进来；
        原来这里 focus_force + SetForegroundWindow 会把面板顶到前台，导致
        「唤出后第一下点击只用来激活窗口」而不触发开关。现在只补一次
        z-order 置顶，保证看得见即可，键盘焦点一律不要。
        """
        try:
            self.win.set_topmost()
        except Exception as e:
            _note_err("_ControlPanel._ensure_focus", e)

    # ── 鼠标 ──
    def _on_press(self, ev):
        # v0.3.5beta2 修复：命中坐标必须换算成「分层窗口坐标」。
        # 实测根因不是 DPI，而是 GLASS_PAD 偏移：Tk 的 ev.x / ev.y 是**内容区**坐标
        # （不含 26px 玻璃边距），而 _ControlPanel._hit() 吃的是**窗口**坐标（含边距），
        # 两者恒定差 26px。色盘按钮在内容区 (134,500) 附近、窗口坐标 (160,526)，
        # 旧代码直接把 ev.x 丢给 _hit，于是「点色盘」实际命中到 primary（退出通知器），
        # 表现正是「鼠标移上去有高亮、点下去毫无反应」——悬停走 _cursor_rel 是窗口
        # 坐标所以一直是对的，只有点击错位。
        # v0.3.5beta5 修复②：首选事件自带的屏幕坐标 x_root/y_root 减窗口原点。
        # 它们是系统光标物理坐标，与 GetCursorPos 同一个值，但省掉一次轮询时机差，
        # 也不受父/子两个 hwnd 客户区坐标系不一致影响——色盘那 24px 圆钮就是被这层
        # 差异吃掉命中的。_cursor_rel 降为兜底。
        _cx, _cy = None, None
        try:
            _wx, _wy = self.win.pos
            _cx, _cy = int(ev.x_root) - int(_wx), int(ev.y_root) - int(_wy)
        except Exception as e:
            _note_err("_ControlPanel._on_press.rootxy", e)
        if _cx is None:
            _cx, _cy = self._cursor_rel()
        if _cx is None:
            _cx, _cy = ev.x + GLASS_PAD * self.s, ev.y + GLASS_PAD * self.s
        name = self._hit(_cx, _cy)
        # beta13：测试弹窗按钮在门禁探测期间处于灰暗锁定态 —— 点击直接吃掉，
        # 既不分发也不播按压回弹（否则按下会缩一下，看着像还能点）。
        if name == "ghost" and getattr(self, "_test_busy", False):
            return
        self._warm_note(name)    # beta16：用户已就位点击，对应预热项就地让位
        if name in _PRESS_KEYS:
            # 方案 B：按下先缩到 0.96，松开走弹簧回 1.0（含约 6% 过冲，短促干脆）
            self._press_obj().down(name)
        logd("[面板] 点击命中 %s（窗口坐标 %s,%s）" % (name, _cx, _cy))
        _lx = _cx / self.s - GLASS_PAD
        _ly = _cy / self.s - GLASS_PAD
        if name == "dur_item":
            idx = self._dmenu_hit(_lx, _ly)
            if idx >= 0:
                self._pick_duration(P_DUR_OPTS[idx])
            return
        if name == "theme_dark":
            if (self._state().get("theme") or THEME_DARK) != THEME_DARK:
                self._set_theme(THEME_DARK)
            return
        if name == "theme_light":
            if (self._state().get("theme") or THEME_DARK) != THEME_LIGHT:
                self._set_theme(THEME_LIGHT)
            return
        if name == "theme_seg":
            self._set_theme(THEME_LIGHT if (self._state().get("theme") or THEME_DARK) == THEME_DARK
                            else THEME_DARK)
            return
        if name == P_RGB_NAME:
            self._open_color_popup()
            return
        if self._dmenu_open and name != "field":
            # WinUI 习惯：点菜单外只收起，不误触底下的控件
            self._dmenu_close()
            self._redraw()
            return
        if self.editing and name != "field":
            self._commit_duration()
        if name == "close":
            self.hide()
            return
        if name == "field":
            if self._dmenu_open:
                self._dmenu_close()
                self._redraw()
            else:
                self._dmenu_open_menu()
            return
        if name == "sw_locked":
            # beta5：开关未生效 → 锁死，点击直接吞掉，连窗口拖动都不给
            return
        if name == "sw_tray":
            if self._sw_lock("sw_tray"):
                return
            self._toggle_tray()
            return
        if name == "sw_auto":
            if self._sw_lock("sw_auto"):
                return
            self._toggle_auto()
            return
        if name == "sw_login":
            if self._sw_lock("sw_login"):
                return
            self._toggle_login()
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
            # v0.3.5beta5：关机圆钮改为先确认再退（beta4 之前一点就直接退出，没有回退余地）
            self._ask_quit()
            return
        if name in ("titlebar", "label_hover_login") or name is None:
            # label_hover_login 与标题栏同属可拖拽区（否则按住标签拖不动窗）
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
        if self._released:      # 隐藏期已释放：不再续命轮询，等 show() 重建时重启
            return
        try:
            visible = bool(self.win.win.winfo_ismapped()) if self._alive() else False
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
        # 展开菜单的项悬停（只影响菜单项高亮，不影响 cap_hover）
        if self._dmenu_open:
            _idx = (self._dmenu_hit(x / self.s - GLASS_PAD, y / self.s - GLASS_PAD)
                    if (x is not None and y is not None) else -1)
            if _idx != self._dmenu_hover:
                self._dmenu_hover = _idx
                self._redraw()
        new_cap = hov if hov in P_HOVERABLE else ""
        if new_cap != self.cap_hover:
            self.cap_hover = new_cap
            self._redraw()
        if hov == "label_hover_login":
            # v0.3.5-beta2：行1 已下线，只剩「微信自动登录」一行气泡
            self._label_target = "login"
            self._arm_label_bubble()
        else:
            self._cancel_label_bubble()

    def _on_leave(self, ev=None):
        """指针离开：不再凭事件清态，立即用系统光标真值复核一次。"""
        self._apply_hover(*self._cursor_rel())

    # ── 插入符闪烁（修复⑥）：停留时间输入框与单字符胶囊共用 ──
    def _start_caret_blink(self):
        self._caret_timer = self.root.after(P_CARET_BLINK_MS, self._caret_tick)

    def _caret_tick(self):
        self._caret_timer = None
        if self._closed:
            return
        if self._released:      # 隐藏期已释放：停止闪烁循环
            return
        try:
            if self.editing:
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

    def _arm_label_bubble(self):
        """指针停在某行标签上：起 100ms 计时，到点才显示；重复移动不重置。"""
        self._label_armed = True
        # 正在等待消失 → 撤销消失，气泡原地保留（重进即恢复）
        if self._bubble_timer is not None:
            try:
                self.root.after_cancel(self._bubble_timer)
            except Exception as e:
                _note_err("_ControlPanel._arm_label_bubble.cancel", e)
            self._bubble_timer = None
        # v0.3.5：已显示的是另一行气泡 → 直接换成当前行的，不重走 100ms 延迟
        if self.label_hover and self.label_hover != self._label_target:
            self.label_hover = self._label_target
            self._redraw()
            return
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
        if not self._label_armed:
            return
        if self.label_hover:
            return
        self.label_hover = self._label_target or "login"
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
        p = getattr(self, "_press", None)
        if p is not None:
            for _k in list(p.items.keys()):
                p.up(_k)

    # ── 键盘 ──
    def _on_key(self, ev):
        if self.editing:
            return self._key_edit(ev)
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

    # ── v0.3.5-beta2 停留时间展开菜单（上下展开，参考 WinUI Flyout）──
    def _dmenu_open_menu(self):
        self._dmenu_open = True
        self._dmenu_hover = -1
        self._ensure_focus()
        self._dmenu_anim(1.0)

    def _dmenu_close(self):
        if not self._dmenu_open:
            return
        self._dmenu_open = False
        self._dmenu_hover = -1
        self._dmenu_anim(0.0)

    DMENU_MS = 200.0        # 展开 200ms，收起 133ms
    DMENU_FPS_MS = 8        # 8ms 一帧（125fps 上限），时间驱动，掉帧不拖慢时长

    def _dmenu_anim(self, target):
        self._dmenu_target = float(target)
        _boost_timer_resolution()
        _FAST_SS[0] = True
        self._dmenu_from = self._dmenu_p
        self._dmenu_t0 = time.time()
        _span = self.DMENU_MS * (0.667 if self._dmenu_target < self._dmenu_from else 1.0)
        self._dmenu_span = max(0.05, _span / 1000.0)
        if self._dmenu_hq_id is not None:      # 新的开合开始，撤掉上一轮挂起的收尾重绘
            try:
                self.root.after_cancel(self._dmenu_hq_id)
            except Exception:
                pass
            self._dmenu_hq_id = None
        if self._dmenu_timer is None:
            try:
                self._dmenu_timer = self.root.after(self.DMENU_FPS_MS, self._dmenu_tick)
            except Exception:
                self._dmenu_timer = None

    def _dmenu_hq_redraw(self):
        """动画收尾后的高质量重绘（恢复超采样），此时才轮到 83ms 那一帧。"""
        self._dmenu_hq_id = None
        if self._closed or self._released:
            _FAST_SS[0] = False
            return
        if self._dmenu_timer is not None:       # 动画又开始了：让位，不动超采样档
            return
        _FAST_SS[0] = False
        self._redraw()

    def _dmenu_tick(self):
        self._dmenu_timer = None
        if self._closed or self._released:
            _FAST_SS[0] = False
            return
        tgt = float(getattr(self, "_dmenu_target", 0.0) or 0.0)
        frm = float(getattr(self, "_dmenu_from", 0.0) or 0.0)
        span = float(getattr(self, "_dmenu_span", 0.2) or 0.2)
        t0 = float(getattr(self, "_dmenu_t0", 0.0) or 0.0)
        u = (time.time() - t0) / span           # 时间进度，与帧率解耦
        u = 0.0 if u < 0.0 else (1.0 if u > 1.0 else u)
        new = frm + (tgt - frm) * u
        if u >= 1.0 or abs(tgt - new) < 0.003:
            new = tgt
        self._dmenu_p = new
        if new == tgt:
            # 最后一帧先按快速档画出来，高质量重绘推迟 35ms 再做：
            # 83ms 的超采样重绘放到动画之后，视觉上是「结束后轻顿一下」，而不是全程 12fps。
            self._redraw()
            _FAST_SS[0] = False
            try:
                self._dmenu_hq_id = self.root.after(35, self._dmenu_hq_redraw)
            except Exception:
                self._dmenu_hq_id = None
                self._redraw()
            return
        self._redraw()
        try:
            self._dmenu_timer = self.root.after(self.DMENU_FPS_MS, self._dmenu_tick)
        except Exception:
            self._dmenu_timer = None

    def _pick_duration(self, sec):
        """选中一项：直接落盘并收起菜单（无输入态，不需要提交动作）。"""
        sec = max(DUR_MIN, min(DUR_MAX, int(sec)))
        self.dur_text = str(sec)
        self._dur_synced = str(sec)
        self._dur_select = False
        _patch_settings(duration_sec=sec)
        log("[面板] 弹窗停留时间 = %ds（胶囊选择）" % sec)
        self._dmenu_open = False
        self._dmenu_hover = -1
        self._dmenu_anim(0.0)
        self._redraw()

    # ── v0.3.5-beta2 果冻开关（Jelly Toggle）状态机 ──
    # 时间轴：点击 → 旋钮第一时间换边（横向拉长成长胶囊，尾巴拖在后面）
    #        → 到位回弹恢复圆形 → 生效等待期保持长胶囊 + 尾部抖动
    #        → 真实结果回来：成功 = 尾巴跟上并补强调色；失败 = 尾巴把旋钮拉回原端。
    # 全程只改形变，轨道外框 52×30 恒定不变。
    SW_FPS_MS = 8

    def _sw_on(self, key_):
        if key_ == "sw_auto":
            return bool(self.auto_on)
        if key_ == "sw_login":
            return bool(self.login_on)
        if key_ == "sw_tray":
            return bool(self.tray_on)
        return False

    def _sw_busy(self, key_):
        a = self._sw_anim.get(key_)
        return bool(a and a.get("phase") in ("busy", "settle"))

    def _sw_lock(self, key_):
        """beta5：开关处于「动效进行中 / 已到位但真实结果未回来」时整枚锁死。

        beta11：锁的判据改为只认 busy / settle 两个相位 —— 结果一回来（settle）就不再
        把 hold 收尾期算进锁定，避免「已经生效了还点不动、要等一下才弹回来」。
        """
        return self._sw_busy(key_)

    def _sw_begin(self, key_):
        """点击瞬间：立刻把目标翻到另一端，旋钮起飞（拉长 + 尾巴拖影）。"""
        on_now = self._sw_on(key_)
        now = time.time()
        # beta11：hold 收尾期不再算锁定，允许直接再点 —— 先把旧帧状态丢掉，避免两套动效打架
        self._sw_anim.pop(key_, None)
        self._sw_anim[key_] = {
            "phase": "busy",
            "pos": 1.0 if on_now else 0.0, "vel": 0.0,
            "target": 0.0 if on_now else 1.0,
            "track": 1.0 if on_now else 0.0, "tvel": 0.0,
            "track_t": 1.0 if on_now else 0.0,   # beta11：强调色目标值，生效后才切
            "stretch": 0.22, "svel": 0.0, "st_target": 1.0,
            "dim": 0.0, "dim_t": 0.0,   # beta6：未生效压暗（0=正常亮度，1=压到 _SW_KNOB_DIM）
            "tail_len": SW_TAIL_MAX * 0.30, "tail_len_v": 0.0,
            "tail_len_t": SW_TAIL_MAX,
            "tail_dir": 1.0 if on_now else -1.0,   # 拖影留在运动的反方向：开启向右→尾巴朝左
            "tail_alpha": 1.0, "tail_alpha_t": 1.0,
            "tail_ct": 0.0, "tail_ct_t": 0.0,
            "fail": False, "arrived": False,
            "t0": now, "last": now, "hold_until": 0.0,
        }
        self._sw_kick()

    def _sw_settle(self, key_, on, fail=False, dur=0.35):
        """真实结果回来：成功 = 尾巴跟上 + 补强调色；失败 = 尾巴把旋钮拉回原端。"""
        a = self._sw_anim.get(key_)
        if not isinstance(a, dict):
            a = {"pos": 1.0 if on else 0.0, "vel": 0.0, "stretch": 0.0, "svel": 0.0,
                 "tail_len": 0.0, "tail_len_v": 0.0, "tail_ct": 0.0, "tail_alpha": 1.0,
                 "dim": 0.0, "dim_t": 0.0, "hold_until": 0.0}
            self._sw_anim[key_] = a
        a["phase"] = "settle"
        a["t0"] = time.time()
        a["tsettle"] = max(0.12, float(dur))
        a["fail"] = bool(fail)
        a["target"] = 1.0 if on else 0.0        # 失败时 on 仍是旧值 → 自然回退
        # beta11：强调色跟着真实结果走 —— 成功才切到新态，失败保持原色。
        a["track_t"] = 1.0 if on else 0.0
        a["st_target"] = 0.90 if fail else 0.0  # 失败再拉长一记，然后缩回圆
        a["tail_len_t"] = 0.0                   # 尾巴收回到旋钮本体
        a["tail_alpha_t"] = 1.0 if fail else 0.62
        a["tail_ct_t"] = 0.0 if fail else 1.0   # 成功才补强调色
        if fail:
            a["tail_dir"] = -float(a.get("tail_dir", 1.0) or 1.0)
        self._sw_kick()

    def _sw_kick(self):
        if self._closed or self._sw_timer is not None:
            return
        try:
            self._sw_timer = self.root.after(self.SW_FPS_MS, self._sw_frame)
        except Exception:
            self._sw_timer = None

    def _sw_frame(self):
        self._sw_timer = None
        if self._closed:
            return
        now = time.time()
        drop = []
        for key_, a in list(self._sw_anim.items()):
            ph = a.get("phase")
            dt = max(0.001, min(0.05, now - a.get("last", now)))
            a["last"] = now
            el = now - a.get("t0", now)
            if ph == "busy":
                # 到位判定：位置贴住目标就释放拉伸（回弹成圆），进入生效等待期
                if (not a.get("arrived")) and abs(a["pos"] - a["target"]) < 0.06:
                    a["arrived"] = True
                    a["arrived_t"] = now
                if a.get("arrived"):
                    _at = now - a.get("arrived_t", now)
                    if _at < 0.10:
                        a["st_target"] = 0.06          # 先缩回圆
                    else:
                        # 先回弹成圆形，只留一丝呼吸拉伸；「拖拽感」交给尾巴的正弦抖动
                        a["st_target"] = SW_HOLD_STRETCH * (
                            1.0 + 0.45 * math.sin(2 * math.pi * SW_WOBBLE_HZ * _at))
                        a["tail_len_t"] = SW_TAIL_MAX * 0.55 + SW_WOBBLE_A * math.sin(
                            2 * math.pi * SW_WOBBLE_HZ * _at + 1.1)
                else:
                    a["st_target"] = 1.0
                    a["tail_len_t"] = SW_TAIL_MAX
                a["tail_alpha_t"] = 1.0
                a["tail_ct_t"] = 0.0
                # beta7：点下去立刻压暗，不再等弹簧到位——「已锁定、正在等结果」必须马上可见。
                # 旧版要等 pos 贴到 target（约 0.15s）才开始压暗，关方向的真实动作几十毫秒就
                # 返回，压暗还没看清就亮回去了，观感就是「关的时候没有变暗等待」。
                a["dim_t"] = 1.0
            elif ph == "settle":
                # beta6：结果已回来（成功或失败）→ 立刻亮回正常亮度
                a["dim_t"] = 0.0
                p = min(1.0, el / max(0.01, a.get("tsettle", 0.35)))
                if a.get("fail"):
                    # 失败：尾巴像被拽住一样保持长度与不透明度，把旋钮拖回起点
                    a["tail_alpha_t"] = 1.0
                    a["tail_len_t"] = SW_TAIL_MAX * 0.62
                    a["st_target"] = 0.90 * max(0.0, 1.0 - p)   # 回拉一记后缩回圆
                else:
                    # 生效：尾巴追上旋钮并染上强调色，然后收进旋钮里
                    a["tail_alpha_t"] = 1.0
                    a["tail_len_t"] = SW_TAIL_MAX * 0.36   # 留一小截，等它染完强调色再缩
                    a["st_target"] = 0.0
                if p >= 1.0 and abs(a["pos"] - a["target"]) < 0.02:
                    a["pos"], a["target"] = a["target"], a["target"]
                    a["phase"] = "hold"
                    a["hold_t0"] = now
                    a["hold_until"] = now + (0.30 if a.get("fail") else 0.0)
                    self._redraw()                    # 落位后刷一次整面板
            elif ph == "hold":
                a["tail_len_t"] = 0.0
                a["dim_t"] = 0.0
                _ht = now - a.get("hold_t0", now)
                if a.get("fail"):
                    # beta11：尾巴 0.14s 淡出，整体 0.30s 收尾（原来 0.55s，拖得太久）
                    a["tail_alpha_t"] = 0.0 if _ht > 0.14 else 1.0
                    if _ht > 0.30:
                        drop.append(key_)
                else:
                    # 让强调色的尾巴先缩完再淡出，避免被吃掉看不见
                    a["tail_alpha_t"] = 0.0 if _ht > 0.14 else 1.0
                    if _ht > 0.22:
                        drop.append(key_)

            a["tail_ct"], _ = _sw_step(a["tail_ct"], 0.0, a["tail_ct_t"], 900.0, 0.92, dt)
            _ta = a.get("tail_alpha", 0.0)
            _ta += (a.get("tail_alpha_t", 0.0) - _ta) * min(1.0, dt / 0.08)
            a["tail_alpha"] = _ta
            # ── beta5 修复：补回弹簧积分 ──
            # 上一版删尾巴代码时把这三行积分一起删了，a["pos"] / a["stretch"] 永远停在
            # 初始值，旋钮不动、不拉长 → 观感就是「所有开关没有动效」，且 busy 相位因为
            # pos 永远到不了 target，卡在拉长态被看成「错位」。
            a["pos"], a["vel"] = _sw_step(a["pos"], a.get("vel", 0.0), a["target"],
                                          SW_K, SW_ZETA, dt)
            a["stretch"], a["svel"] = _sw_step(a["stretch"], a.get("svel", 0.0),
                                               a.get("st_target", 0.0),
                                               SW_K_STRETCH, SW_ZETA_STRETCH, dt)
            # beta11：轨道强调色的目标值改由 track_t 控制 —— 点击时不动，真实生效后才切，
            # 修掉「一按下去动效刚起、强调色就先上了」的观感。
            a["track"], a["tvel"] = _sw_step(a.get("track", 1.0 if a["target"] > 0.5 else 0.0),
                                             a.get("tvel", 0.0),
                                             float(a.get("track_t",
                                                         1.0 if a["target"] > 0.5 else 0.0)),
                                             SW_K_TRACK, SW_ZETA_TRACK, dt)
            # beta7：压暗量用指数趋近（时间常数 0.05s），要压得比点亮更快，才看得出「等待」
            _dv = float(a.get("dim", 0.0) or 0.0)
            a["dim"] = _clamp01(_dv + (float(a.get("dim_t", 0.0) or 0.0) - _dv)
                                * min(1.0, dt / 0.05))
            a["pos"] = max(-0.06, min(1.06, a["pos"]))
            a["stretch"] = max(-0.25, min(1.0, a["stretch"]))
            a["track"] = _clamp01(a["track"])
            a["tail_len"] = max(0.0, min(SW_TAIL_MAX * 1.35, a["tail_len"]))
            a["tail_ct"] = max(0.0, min(1.0, a["tail_ct"]))
        self._sw_paint(drop)
        for key_ in drop:
            self._sw_anim.pop(key_, None)
        if self._sw_anim:
            self._sw_kick()
        else:
            # 全部落位：把屏幕上的末帧换成一次全量绘制，保证画面与「干净底」一致，
            # 下一次动效才不会从旧帧上起跳。
            self._redraw()

    def _sw_paint(self, drop=None):
        """逐帧局部重绘：以最近一帧完整成图为底，只重贴进行中的开关。"""
        if self._closed or self._released:
            return
        base = self._sw_base or self._last_img
        if base is None or not self._sw_anim:
            return
        try:
            img = base.copy()
            # 成图比控件层大一圈 GLASS_PAD（_compose 里按居中偏移对齐）。
            # patch 返回的坐标是控件层坐标系，叠到成图上必须补同一个偏移，
            # 否则每帧开关整体偏上偏左 P 像素 —— 这就是「开关错位」的直接原因。
            W = max(1, self.CW - 2 * self.P)
            H = max(1, self.CH - 2 * self.P)
            ox = max(0, (img.width - W) // 2)
            oy = max(0, (img.height - H) // 2)
            # beta12：恢复必须两层配合，任何单层都会出问题：
            #   ① 从 base（动效开始前那一帧完整成图）拷回整个 patch —— 保住按钮/文字/邻居控件。
            #      只用纯玻璃底 bg 恢复会把 patch 内的按钮文字一并抹空（旧 bug）。
            #   ② 再只在「轨道矩形」内用纯玻璃底 bg 覆盖一次 —— 抹掉 base 里画着的旧旋钮。
            #      只做①的话，旧旋钮被原样拷回来，观感就是「原地还留着一个白色开关」（beta11 bug）。
            # ②的擦除范围严格限制在轨道本体外扩 2px，不碰上下排控件，也不碰任何文字。
            if base is not None and base.size == img.size:
                for key_ in list(self._sw_anim.keys()):
                    lay, (lx, ly) = _panel_render_sw_patch(self.s, key_, self._sw_on(key_),
                                                           self._sw_anim[key_])
                    bx, by = max(0, int(lx)) + ox, max(0, int(ly)) + oy
                    cw = min(lay.width, base.width - bx)
                    ch = min(lay.height, base.height - by)
                    if cw > 0 and ch > 0:
                        img.paste(base.crop((bx, by, bx + cw, by + ch)), (bx, by))
            if self.bg is not None and self.bg.size == img.size:
                L = _panel_layout(self.s)
                for key_ in list(self._sw_anim.keys()):
                    tx, ty, tw_, th_ = L[key_]
                    gx = _scale_px(tx, self.s) - 2 + ox
                    gy = _scale_px(ty, self.s) - 2 + oy
                    gw = _scale_px(tw_, self.s) + 4
                    gh = _scale_px(th_, self.s) + 4
                    gx = max(0, gx)
                    gy = max(0, gy)
                    gw = max(1, min(gw, img.width - gx))
                    gh = max(1, min(gh, img.height - gy))
                    img.paste(self.bg.crop((gx, gy, gx + gw, gy + gh)), (gx, gy))
            for key_, a in list(self._sw_anim.items()):
                lay, (lx, ly) = _panel_render_sw_patch(self.s, key_, self._sw_on(key_), a)
                img.alpha_composite(lay, (max(0, int(lx)) + ox, max(0, int(ly)) + oy))
            _layer_set_image(self.win, img)
        except Exception as e:
            _note_err("_ControlPanel._sw_paint", e)

    def _sw_run(self, key_, worker):
        """统一入口：先起果冻动效，再让 worker 在后台跑真实动作，回主线程收尾。"""
        if self._sw_busy(key_):
            return False
        self._sw_begin(key_)

        def _body():
            ok = True
            try:
                worker()
            except Exception as e:
                ok = False
                _note_err("_ControlPanel._sw_run.worker", e)
            try:
                self.root.after(0, lambda: self._sw_finish(key_, ok))
            except Exception as e:
                _note_err("_ControlPanel._sw_run.after", e)

        threading.Thread(target=_body, daemon=True).start()
        return True

    def _sw_finish(self, key_, ok, min_ms=None):
        """真实结果回来：不足最短动效时长就等，够时长立刻收尾。"""
        a = self._sw_anim.get(key_)
        if min_ms is None:
            # beta7：关方向的真实动作几乎瞬时完成，照 350ms 收尾会「压暗还没看清就亮回」，
            # 所以关方向单独拉长最短时长，让「锁定 + 变暗等待」这段看得见。
            _tgt = float((a or {}).get("target", 1.0) or 0.0)
            min_ms = SW_SETTLE_MIN_MS_OFF if _tgt < 0.5 else SW_SETTLE_MIN_MS
        el = (time.time() - a.get("t0", time.time())) * 1000.0 if a else min_ms
        wait = max(0.0, float(min_ms) - el) / 1000.0
        if wait > 0.02:
            try:
                self.root.after(int(wait * 1000),
                                lambda: self._sw_finish(key_, ok, 0))
            except Exception as e:
                _note_err("_ControlPanel._sw_finish.after", e)
            return
        on = self._sw_on(key_)
        self._sw_settle(key_, on, fail=(not ok), dur=0.24)
        self._redraw()          # 真相态可能变了（托盘/自启），整面板刷一次

    def _toggle_tray(self):
        """托盘图标开关：只写配置，写完读回校验（写盘失败就回弹）；关方向 950ms、开方向 350ms。"""
        if self._sw_busy("sw_tray"):
            return
        want = not self.tray_on
        def _work():
            for _ in range(2):
                _patch_settings(hide_tray=(not want))
                if bool(not load_settings().get("hide_tray", False)) == want:
                    self.tray_on = want
                    return
                time.sleep(0.08)
            self.tray_on = bool(not load_settings().get("hide_tray", False))
            raise RuntimeError("托盘开关未按预期写入")
        self._sw_run("sw_tray", _work)

    def _toggle_auto(self):
        """开机自启开关：schtasks 建/删计划任务，后台线程执行，动效跟着真实耗时走。"""
        if self._sw_busy("sw_auto"):
            return
        want = not self.auto_on
        def _work():
            try:
                set_auto_start(want)
            except Exception as e:
                _note_err("_ControlPanel._toggle_auto", e)
                raise
            got = bool(get_auto_start())
            if want and not got:
                time.sleep(0.25)
                got = bool(get_auto_start())
            self.auto_on = got
            if got != want:
                raise RuntimeError("开机自启未按预期切换")
        self._sw_run("sw_auto", _work)

    def _toggle_login(self):
        """「微信自动登录」开关：建/删内置计划任务；开时清掉微信自身自启并备份，关时回写备份。
        完全无感：不弹 toast、不写提示，成没成就看开关最后停在哪一边。
        """
        if self._sw_busy("sw_login"):
            return
        want = not self.login_on
        def _work():
            try:
                set_wechat_autologin(want)
            except Exception as e:
                _note_err("_ControlPanel._toggle_login", e)
                raise
            got = bool(get_wechat_autologin())
            if want and not got:
                time.sleep(0.25)
                got = bool(get_wechat_autologin())
            self.login_on = got
            if got != want:
                raise RuntimeError("自动登录任务未按预期切换")
            if want:
                try:
                    rm, dis = disable_wechat_selfstart()
                    if rm or dis:
                        log("[开关] 微信自动登录：清理微信自身自启 %d 项 / 禁用任务 %d 个"
                            % (len(rm), len(dis)))
                except Exception as e:
                    _note_err("_ControlPanel._toggle_login.selfstart", e)
            else:
                # 关闭自动登录：把当初移走的微信自身自启项原样回写（缺的不补、不新建）
                try:
                    res, bad = restore_wechat_selfstart()
                    if res or bad:
                        log("[开关] 微信自动登录关闭：回写自启 %d 项 / 失败 %d 项"
                            % (len(res), len(bad)))
                except Exception as e:
                    _note_err("_ControlPanel._toggle_login.restore", e)
        self._sw_run("sw_login", _work)

    # ── v0.3.5beta1：明暗主题切换 + 自定义底色 ──
    def _set_theme(self, mode):
        """点分段控件：落盘 → 覆盖颜色常量 → 清缓存 → 重建底板重绘。"""
        if mode not in (THEME_DARK, THEME_LIGHT):
            return
        if get_theme() == mode:
            return
        try:
            _patch_settings(theme=mode)
        except Exception as e:
            _note_err("_ControlPanel._set_theme.save", e)
        apply_theme(mode, None, rebuild=self)

    def _apply_theme_rebuild(self):
        """主题变更后的重建：底板必须重画（底色烧在像素里），静态层缓存已清空。"""
        try:
            if not self._alive() or self.bg is None:
                return
            W = max(1, self.CW - 2 * self.P)
            H = max(1, self.CH - 2 * self.P)
            self.bg, _p = _render_toast_bg_solid(W, H, self.s,
                                                 color=PANEL_SOLID,
                                                 alpha=PANEL_DARK_A, keep=True)
            self._last_sig = None      # 逼下一帧走完整绘制，不吃旧签名
            self._sw_base = None       # 开关动效底板也来自旧配色的 bg，一并作废
        except Exception as e:
            _note_err("_ControlPanel._apply_theme_rebuild", e)
        try:
            self._redraw()
        except Exception as e:
            _note_err("_ControlPanel._apply_theme_rebuild.redraw", e)

    def _open_color_popup(self):
        """点底栏「修改弹窗颜色」胶囊：直接开自绘取色窗（beta8 起不再多一层选择卡）。

        旧链路是「弹窗底色」选择卡 → 再点「选择颜色」→ 色块网格，两级点击才开始选色；
        现在一步到位：色域块 + 彩虹色相条 + 颜色码直输 + 恢复主题默认，确认才落盘。
        注意只改「弹窗底色 / 弹窗透明度」，面板底与面板透明度保持主题原值——面板颜色
        不动是刻意收窄的边界（面板色阶只跟浅色/深色走）。
        """
        try:
            cur = get_theme_custom()
            tk = _theme_tokens(get_theme(), cur)
            base = tuple(int(v) for v in (tk.get("toast") or tk["panel"])[:3])

            def _apply(hexv, alpha=None):
                _hs = str(hexv).lstrip("#")
                try:
                    rgb = (int(_hs[0:2], 16), int(_hs[2:4], 16), int(_hs[4:6], 16))
                except Exception:
                    return
                d = _theme_custom_clean(get_theme_custom())
                # 关键：只写「弹窗底色 / 弹窗透明度」。这里必须用当下最新状态重新取一次 custom，
                # 不能复用打开弹窗时的 cur 快照——旧快照里可能带着历史脏 panel，
                # 一旦 dict(cur) 回写就会把面板重新钉回深色（点「确认」又变深即此）。
                d["toast"] = [int(v) for v in rgb]
                if alpha is None:
                    if "toast_a" not in d:
                        d["toast_a"] = int(tk["toast_a"])
                else:
                    # 透明度条给的是 0~255 alpha，原样写 toast_a，绝不碰 panel/panel_a
                    d["toast_a"] = max(0, min(255, int(alpha)))
                try:
                    _patch_settings(theme_custom=d)
                except Exception as e:
                    _note_err("panel.color_popup.save", e)
                apply_theme(None, d, rebuild=self)

            def _reset():
                self._reset_color()

            # 打开即显示现状：颜色取当前弹窗底，透明度取当前弹窗 alpha（自定义优先），
            #   否则滑块停在主题默认值上，一按确认就会把用户原先的透明度改掉。
            _ta0 = _theme_custom_clean(cur).get("toast_a")
            if _ta0 is None:
                _ta0 = tk["toast_a"]
            _ColorPickerDialog(self.root, on_apply=_apply, on_reset=_reset,
                               init_rgb=base, init_alpha=int(_ta0))
        except Exception as e:
            _note_err("panel.color_popup", e)

    def _reset_color(self):
        """清掉自定义底色，回到 深色/浅色 两套定稿配色。"""
        try:
            _patch_settings(theme_custom={})
            apply_theme(None, {}, rebuild=self)
        except Exception as e:
            _note_err("_ControlPanel._reset_color", e)

    def _open_choice_card(self, title, line1, line2, buttons, swatches=None):
        """复用检测更新那套自绘小弹窗（同一套视觉语法，不另造一套窗口）。"""
        try:
            _UpdateDialog(self.root, title, line1, line2, buttons=buttons,
                          life_ms=120000, swatches=swatches)
        except Exception as e:
            _note_err("_ControlPanel._open_choice_card", e)

    def _send_test_toast(self):
        """底栏「发送一条测试弹窗」：先过两级门禁，全通才弹原测试窗。

        这枚按钮实际被当成「链路通不通」的自检用。db_storage 没定位到、或 UIA
        读不出会话时，硬弹一条测试窗只会让人以为一切正常。所以先探一次：
        一级看 db、二级看 UIA，任何一级不过就弹一张 6 秒提示卡说明卡在哪，
        全通才走原来的 _show_toast。
        探测跑后台线程（深扫最坏 3~5s），Tk 主循环零阻塞；期间按钮整体变灰变暗、
        点击被吃掉（防连点），文案保持原位置只降字色不消失；检测完 + 弹窗流程走完
        才恢复亮态并可再次点击。
        """
        if getattr(self, "_test_busy", False):
            return                                  # 防连点：探测还在跑，直接吃掉这次点击
        self._test_busy = True
        self._test_lock_t0 = time.time()            # 记下入锁时刻，给最短展示时长兜底
        try:
            self._redraw()                          # 立刻把按钮画成灰暗锁定态
        except Exception as e:
            _note_err("_ControlPanel._send_test_toast.busy", e)

        def work():
            line1 = ""
            line2 = ""
            try:
                ds, why_db = _probe_db_ready()
                if not ds:
                    log("[面板] 测试弹窗门禁：db_storage 未就绪（%s）" % why_db)
                    line1 = "暂未找到 db_storage 所在地"
                    line2 = "请检查微信数据目录是否存在"
                else:
                    log("[面板] 测试弹窗门禁：db_storage 就绪（%s）%s" % (why_db, ds))
                    r, why_uia = _probe_uia_ready()
                    if r == "no_wechat":
                        log("[面板] 测试弹窗门禁：未检测到微信窗口")
                        line1 = "未检测到微信运行 请先启动并登录微信"
                    elif r == "no_uia":
                        log("[面板] 测试弹窗门禁：UIA 不可读（%s）" % why_uia)
                        line1 = "暂未找到可读 UIA 请检查任务栏是否存在微信窗口"
                    else:
                        log("[面板] 测试弹窗门禁：UIA 可读（%s）" % why_uia)
            except Exception as e:
                _note_err("_ControlPanel._send_test_toast.work", e)
                line1 = line1 or "检测过程出现异常 请稍后再试"
            try:
                self.root.after(0, lambda: self._on_test_gate(line1, line2))
            except Exception as e:
                _note_err("_ControlPanel._send_test_toast.after", e)

        try:
            threading.Thread(target=work, daemon=True).start()
        except Exception as e:
            _note_err("_ControlPanel._send_test_toast.thread", e)
            self._test_busy = False
            try:
                self._redraw()
            except Exception:
                pass

    def _unlock_test_button(self):
        """灰暗锁定态的唯一出口：清标记 + 重绘一次（幂等，重复调用无副作用）。

        带最短展示时长兜底：探测正常时几十毫秒就回来，灰态只存在一两帧，肉眼
        就是「闪一下」。所以解锁前先补齐 TEST_LOCK_MIN_MS；若实际耗时已经超过
        这个下限，直接放行，不做二次等待。补时走 after 递归调用自身，第二次进入
        时耗时已够，落到真正解锁分支。
        """
        if not getattr(self, "_test_busy", False):
            return
        try:
            _held_ms = (time.time() - float(getattr(self, "_test_lock_t0", 0.0))) * 1000.0
        except Exception:
            _held_ms = float(TEST_LOCK_MIN_MS)
        _left_ms = TEST_LOCK_MIN_MS - _held_ms
        if _left_ms > 20:                           # 剩下的时间肉眼可辨，才值得补
            try:
                self.root.after(int(_left_ms), self._unlock_test_button)
                return
            except Exception as e:
                _note_err("_ControlPanel._unlock_test_button.delay", e)
        self._test_busy = False
        self._test_lock_t0 = 0.0
        try:
            self._redraw()
        except Exception as e:
            _note_err("_ControlPanel._unlock_test_button", e)

    def _on_test_gate(self, line1, line2):
        """门禁结果回主线程：line1 为空 = 两级全通，放行原测试弹窗；否则弹提示卡。

        beta13：锁定范围只到「检测完」这一帧 —— 结果一回来先解锁恢复亮态，
        随后才弹窗。弹窗流程不再占着锁，否则等 5~6 秒才能再点，手感发粘。
        """
        try:
            self._unlock_test_button()              # 检测完立即恢复亮态与可点击
        except Exception as e:
            _note_err("_ControlPanel._on_test_gate.unlock", e)
        try:
            if not line1:
                _show_toast(self.root, "WeChatNotifier", "这是一条测试弹窗")
                log("[面板] 已发送测试弹窗")
                return
            # 提示卡：点击任意空白处关，或 6s 自动关（两条路都留着，不互相妨碍）
            _UpdateDialog(self.root, "测试弹窗暂不可用", line1, line2,
                          (), life_ms=6000, close_btn=False, click_close=True)
            log("[面板] 测试弹窗被门禁拦下：%s" % line1)
        except Exception as e:
            _note_err("_ControlPanel._on_test_gate", e)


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
        if _is_beta_tag(local_version()):
            # 本地测试版（betaN）未上传云端，不参与线上版本比对，避免误报「有新版本」
            _UpdateDialog(self.root, "检测更新",
                          "本地测试版 %s" % ver_text(),
                          "未上传云端，按测试版运行", (), life_ms=6000,
                          close_btn=False, click_close=True)
            return
        if not isinstance(info, dict) or not info:
            # 双源（Gitee 优先 → GitHub 回退）都没拿到 version.json：
            # 文案明确写清「两源均失败」，避免用户以为只是 GitHub 的问题。
            log("[更新] 远端不可达：%s" % str(why)[:80])
            _UpdateDialog(self.root, "更新源连接失败",
                          "Gitee 与 GitHub 均无法访问",
                          "请自行核对网盘内版本号或稍后再试",
                          # beta12：左=稍后再试（白色次操作）／右=夸克网盘（强调色主操作）
                          (("稍后再试", None, False),
                           ("夸克网盘", UPDATE_PAGE, True)),
                          life_ms=180000)
            return
        remote = str(info.get("version") or "")
        log("[更新] 远端 %s / 本地 %s" % (_disp_ver(remote), ver_text()))
        if _ver_tuple(remote) <= _ver_tuple(loc):
            _UpdateDialog(self.root, "已是最新版本",
                          "当前 %s，远端 %s" % (ver_text(), _disp_ver(remote)),
                          "无需更新", (), life_ms=6000, close_btn=False,
                          click_close=True)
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
                                  str(reason)[:56], (), life_ms=15000,
                                  close_btn=False, click_close=True)
                    return
                log("[更新] 下载完成：%s ← %s" % (path, src))
                _UpdateDialog(self.root, "下载完成，可以安装了",
                              "已通过校验：%s" % os.path.basename(path),
                              "点「立即安装」会关闭程序、静默安装并自动启动新版",
                              (("立即安装", lambda: self._install_now(path), True),
                               ("稍后", "", False)),
                              life_ms=180000, close_btn=False)

            try:
                self.root.after(0, done)
            except Exception as e:
                _note_err("_start_update.done", e)

        threading.Thread(target=work, daemon=True).start()

    def _install_now(self, path):
        """点「立即安装」：写待验证标记 → 拉起安装器 → 立刻退出本进程。

        0.3.7 的老做法是拉起安装器后播 2.5 秒三点动画再退，等于把「安装器开始复制
        文件」和「旧实例还活着」摆在同一时刻：安装器只能 taskkill /T 硬来，而 /T 会把它
        自己的子进程一起带走（RC=259），安装流程当场断掉，文件一个字节都没写进去。
        0.3.8 反过来：先把「我要升级到 x.y.z」写进 update_pending.json，再拉安装器，
        然后 os._exit 立刻放掉互斥体、exe 句柄和 _internal 目录，安装器侧
        PrepareToInstall 会等我们退出，复制阶段不会被占用，也不会再走到强杀。
        装没装上由下次启动读标记判定，失败会弹卡并给出安装日志末尾。
        """
        log("[更新] 开始安装：%s" % path)
        target = _parse_setup_version(path) or ""
        if not target:
            log("[更新] 警告：安装包文件名里没解析出版本号，待验证标记的目标版本为空")
        _mark_update_pending(target, path)
        if not _spawn_updater_installer(path):
            _upd_dir = _update_temp_dir()
            try:
                _UpdateDialog(self.root, "无法开始安装",
                              "安装包路径异常或已被删除",
                              "可以打开目录后手动运行安装包",
                              (("打开安装包路径", lambda: (_open_dir(_upd_dir), True)[1], True),
                               ("知道了", "", False)),
                              life_ms=15000, close_btn=False)
            except Exception as e:
                _note_err("_ControlPanel._install_now.hint", e)
            return

        log("[更新] 安装器已拉起，主程序立即退出（不再等待动画），先收托盘与钩子")
        for attr in ("tray", "_tray", "tray_icon"):
            obj = getattr(self, attr, None)
            if obj is not None and hasattr(obj, "stop"):
                try:
                    obj.stop()
                except Exception as e:
                    _note_err("_ControlPanel._install_now.tray", e)
                break
        rec = getattr(self, "_rec", None)
        if rec is not None:
            try:
                rec.stop()
            except Exception as e:
                _note_err("_ControlPanel._install_now.rec", e)
        log("[更新] 主程序退出，交由安装器覆盖安装")
        try:
            sys.stdout.flush()
        except Exception:
            pass
        os._exit(0)

    def _ask_quit(self):
        """v0.3.5beta5：点关机圆钮先弹确认卡。

        beta4 及之前一点即退，误触就把后台监听和托盘一起带走，只能重新启动。
        确认卡复用 _UpdateDialog，样式与「检测更新」结果卡同一套。
        """
        try:
            # v0.3.5beta8：按用户定稿的参考图重排 —— 标题「关闭 WeChatNotifier」，
            # 两行说明，按钮为「仅关闭窗口」(次) / 「退出通知器」(主，实心强调色)。
            self._open_choice_card(
                "关闭 WeChatNotifier",
                "退出后微信新消息不再提醒，托盘图标一并消失",
                "只关窗口则后台监听照常运行",
                [("仅关闭窗口", (lambda: self.hide()), False),
                 ("退出通知器", (lambda: self.root.after(60, self._quit_all)), True)])
        except Exception as e:
            _note_err("_ControlPanel._ask_quit", e)

    def _quit_all(self):
        """退出通知器：结束后台监听 + 注销托盘 + 关闭面板。"""
        log("[面板] 退出通知器")
        # v0.3.5a 修复：_ControlPanel 上从来没有 _rec 属性，旧代码 getattr 落空后
        # 直接 AttributeError 打进 error.log（朋友机那条 _quit_all.rec 报错就是它）。
        _hook = getattr(self, "_rec", None)
        if _hook is not None:
            try:
                _hook.stop()            # 修复②：退出前务必卸载键盘钩子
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
        if self.win is not None:
            try:
                self.win.destroy()
            except Exception:
                pass
        self.win = None
        try:
            self.root.quit()
        except Exception:
            pass

    # ── 显隐 ──
    def hide(self):
        self._hidden_by_user = True
        # 隐藏时清掉悬停态，避免再次显示时带着气泡/高亮
        self._reset_label_bubble()
        self.cap_hover = ""
        self._caret_on = True
        if self.editing:
            self._commit_duration()
        # v0.3.5-beta1：不再只是 withdraw —— 直接销毁分层窗口并放掉整幅图像，
        # 让关闭面板后的常驻内存真正回落；下次 show() 走 _rebuild() 重建。
        try:
            self._release_visual()
        except Exception as e:
            _note_err("_ControlPanel.hide", e)
        # 方案 F：关闭面板后延迟裁剪工作集，使内存尽快回落。
        # 避免反复开关托盘导致 Timer 堆积：模块级标志控制最多一个待执行定时器。
        global _trim_pending
        if not _trim_pending:
            _trim_pending = True
            t = threading.Timer(4.0, _trim_set_workingset)
            t.daemon = True
            t.start()

    def show(self):
        self._hidden_by_user = False
        if not self._alive():
            # 隐藏期已释放：重建窗口 + 全量重绘（首次显示开销，之后照常热更新）
            self._rebuild()
            return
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
            # 窗口句柄已失效：退回重建，避免面板唤不出来
            self.win = None
            self._rebuild()

    # ── 定时同步 ──
    def _tick_status(self):
        try:
            ver, conn = _wechat_status()
            if (ver, conn) != (self.wechat_ver, self.connected):
                self.wechat_ver, self.connected = ver, conn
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
            s = _load_settings_polled()
            if s.get("panel_quit"):
                log("[面板] 后台已退出，面板随之关闭")
                self._close_silent()
                return
            if s.get("wake_panel"):
                _patch_settings(wake_panel=False)
                if self._hidden_by_user or not self._alive():
                    self.show()
                else:
                    try:
                        self.win.win.deiconify()
                        self.win.blit()
                        self._ensure_focus()
                    except Exception:
                        pass
            # beta9：开关显示以「托盘里真实有没有图标」为准，而不是 settings 的意图值。
            # 意图=开但 NIM_ADD 失败（explorer 未就绪/被系统清理）时，图标实际不存在，
            # 若仍按意图显示「开」，就会出现「开关是开的、托盘里却没有图标」的错位。
            _intent = not bool(s.get("hide_tray", False))
            if _TRAY_LIVE.get("hwnd"):
                tray_on = bool(_intent and _TRAY_LIVE.get("visible", False))
            else:
                tray_on = _intent       # 托盘线程未起来（未创建隐藏窗口）时回退到意图值
            dur = dur_text_from_settings(s)     # 键缺失/空值 → ""（占位态）
            changed = False
            if tray_on != self.tray_on:
                self.tray_on = tray_on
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
        try:
            # beta17：退出路径原先把窗口一 destroy 就走人，bg/_last_img/_sw_base 与
            #   整套预热缓存都留着（embedded 模式下进程还活着，等于白占）。改为复用
            #   hide() 的释放路径：销毁分层窗口 + 丢整幅图像 + 清预热大块缓存。
            self._release_visual()
        except Exception as e:
            _note_err("_ControlPanel._close_silent.release", e)
        for attr in ("_caret_timer", "_hover_timer",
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
        self.win = None
        try:
            _release_warm_blobs("quit")
        except Exception as e:
            _note_err("_ControlPanel._close_silent.warm", e)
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
        # 0.3.8 失败可见：装完首次启动核对上次自动更新结果，没装上就弹卡说明
        try:
            root.after(1500, lambda: _report_update_result(root))
        except Exception as e:
            _note_err("run_panel.report_update_result", e)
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


# beta9：托盘真实状态共享区 —— 托盘线程写、面板线程读。
#   hwnd    : 托盘隐藏窗口句柄，0 表示托盘线程尚未就绪
#   visible : 托盘图标当前是否真的挂上了（Shell_NotifyIcon NIM_ADD 成功）
# 面板开关以 visible 为准显示，避免「意图已开启但图标没挂上」时开关状态说谎。
_TRAY_LIVE = {"hwnd": 0, "visible": False}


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
        self._pending = []
        self._wndproc_ref = None
        # beta9：explorer 就绪晚或重启时会广播 TaskbarCreated，需据此重建图标
        self._msg_taskbar_created = 0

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
            _TRAY_LIVE["hwnd"] = 0
            log("[托盘] 隐藏窗口创建失败，托盘功能不可用 err=%s" % ctypes.get_last_error())
            return
        _TRAY_LIVE["hwnd"] = int(self.hwnd)
        log("[托盘] 隐藏窗口已创建 hwnd=0x%X" % int(self.hwnd))

        self._hicon = self._load_icon()
        # beta9：注册 TaskbarCreated 广播消息。开机自启时本进程往往早于 explorer
        # 的托盘窗口就绪，Shell_NotifyIcon(NIM_ADD) 会失败且再无补救时机；
        # explorer 就绪/重启后会向所有顶层窗口广播 TaskbarCreated，据它重建图标。
        try:
            u.RegisterWindowMessageW.restype = ctypes.c_uint
            u.RegisterWindowMessageW.argtypes = (ctypes.c_wchar_p,)
            self._msg_taskbar_created = int(
                u.RegisterWindowMessageW("TaskbarCreated") or 0)
        except Exception as _e_tbc:
            self._msg_taskbar_created = 0
            _note_err("_TrayIcon.TaskbarCreated", _e_tbc)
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
            _TRAY_LIVE["visible"] = bool(ok)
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
            _TRAY_LIVE["visible"] = False
            log("[托盘] 图标已移除")
        except Exception as e:
            _note_err("_TrayIcon._remove_icon", e)

    def _sync(self):
        """按 settings.json 同步图标显示与全局热键（面板改动后这里生效）。"""
        try:
            s = _load_settings_polled()
        except Exception as e:
            _note_err("_TrayIcon._sync", e)
            return
        hide = bool(s.get("hide_tray", False))
        if hide != self._last_hide:
            self._last_hide = hide
        # beta9：原先只在 hide 值变化时动一次，首次 NIM_ADD 失败（explorer 未就绪）
        # 就再也不会重试，表现为「面板显示已开启但托盘没有图标」。
        # 现改为按目标状态收敛：该显示就补加、该隐藏就移除，失败下一轮自动重试。
        if hide:
            self._remove_icon()
        elif not self._icon_visible:
            self._add_icon()

    # ── 事件 ──
    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if self._msg_taskbar_created and msg == self._msg_taskbar_created:
                # explorer 重启或开机时就绪较晚：托盘里的图标已全部丢失，必须重建
                self._icon_visible = False
                _TRAY_LIVE["visible"] = False
                self._last_hide = None
                log("[托盘] 收到 TaskbarCreated 广播，重置图标状态待重建")
                return 0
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


def run_background(show_panel=False, want_hint=False):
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

    # 自启自愈：旧版本留下的任务指向带版本号的旧 exe / 旧 vbs，覆盖升级后必然失效。
    # 这里在后台线程里静默重建一次，让"升级完不用手动关再开自启"。
    try:
        threading.Thread(target=lambda: (heal_auto_start(), heal_wechat_autologin()),
                         daemon=True, name="selfheal").start()
    except Exception as e:
        _note_err("run_background.selfheal", e)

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
        # E3 起普通弹窗与红包底图都是固定色（不抓屏），整张底图可预热，
        # 首帧不再承担底图绘制与字体加载开销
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

    def _dump_records(recs):
        """序列化判重记录：每个会话占一行，便于人工核对「谁为什么弹/不弹」。

        只改排版不改结构：整体仍是合法 JSON，读取侧照旧 json.loads，
        每个会话内部继续用紧凑分隔符，避免单行过长。
        """
        if not recs:
            return "{}"
        lines = []
        for _k, _v in recs.items():
            lines.append("  " + json.dumps(_k, ensure_ascii=False) + ": "
                         + json.dumps(_v, ensure_ascii=False, separators=(",", ":")))
        return "{\n" + ",\n".join(lines) + "\n}"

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
                        records[_k] = {"m": _v.get("m", ""), "u": _v.get("u", None),
                                       "t": str(_v.get("t", "") or ""),
                                       "ts": _v.get("ts", None)}
                    elif isinstance(_v, str):
                        records[_k] = {"m": _legacy_msg_text(_v), "u": None}
        except Exception as e:
            logd(f"[记录] chat-records.json 读取失败(按空记录继续): {e!r}")

    # 冷却机制已移除：旧版无冷却、按纯文本判重时从不漏消息，
    # 而 2 秒冷却会把落在窗口内的消息永久丢弃；新消息改由"文本变化 或 未读数增加"精确识别。

    empty_count = 0
    com_error_count = 0
    scan_fail = 0        # v0.3.9：连续扫不到会话的轮数（None 与 [] 合并计数）
    reset_cycle = 0
    MAX_EMPTY_BEFORE_RESET = 50   # 【v0.3.9 起不再使用】空列表已并入 scan_fail 统一计数
    MAX_COM_ERRORS = 15           # v0.3.9：5 → 15。失联约 16 秒（5 轮×2s 重试）才复核、
                                  # 约 48 秒（15 轮）才 reset，避免偶发抖动触发重置
    _UIA_RECHECK_AT = (5, 10, 15) # 连败到这些轮数各 force 复核一次 gate

    # ── 方案A 驱动源: 目录事件 → 去抖 → 扫描 ──
    _last_scan_ts  = [0.0]
    _burst_left    = [0]
    _backoff_until = [0.0]
    # 【已删除·兜底逻辑】_last_wd_ts / _last_wd_check（看门狗扫描计时与自检计时）已删。
    #   原文备份：backup\removed_watchdog_20261209.py（段2）
    _watchers = []

    def _start_watchers(storage):
        """按 db_storage 建 session/message 两个监听线程；返回真正起来的个数。

        旧代码这段是内联写死在启动处的，重定位要复用同一套重建动作，抽成函数。
        先停掉现有线程再重建，防止换了库还留着监听旧目录的僵尸句柄。
        """
        for _w in list(_watchers):
            try:
                _w.stop()
            except Exception as e:
                _note_err("唤醒.start_watchers.stop", e)
        _watchers.clear()
        if not storage:
            return 0
        storage = Path(storage)
        for _sub in ("session", "message"):
            _d = storage / _sub
            try:
                if _d.is_dir():
                    _w = _FileWatcher(_d)
                    _w.start()
                    _watchers.append(_w)
            except Exception as e:
                _note_err(f"唤醒.start_watchers.{_sub}", e)
        return len(_watchers)

    _db_storage = _find_db_storage()
    _n_watchers = _start_watchers(_db_storage)
    # 启动阶段的定位属于轻量路径：成与不成都不写 error.log。
    # 真扫不到会由后面的故障触发链路深扫一次，深扫也失败才落盘。
    if _n_watchers:
        logd(f"[唤醒] 监听根目录 {_db_storage} ｜ 子目录 {[Path(w.path).name for w in _watchers]}")
    else:
        logd("[唤醒] 未找到 db_storage，监听未启动（不兜底，等故障触发的深扫重定位）")

    # ── v0.3.9b：故障触发的深扫重定位 ────────────────────────────────
    #   明确不走定时兜底，也不是周期复核：唯一触发条件是「轻量扫描连不住会话」。
    #   平时一次都不扫盘；真扫不到了才在后台深扫一次库位置，命中就重建监听，
    #   仍然命中不了就把结论写进 error.log。一次故障周期只做一次。
    _reloc = {"state": "idle", "tries": 0, "ts": 0.0, "root": None, "reason": "", "fatal": 0}
    RELOC_MIN_GAP = 120.0    # 两次深扫最小间隔（秒），防止连续失联时反复扫盘拖慢机器
    RELOC_AT = 5             # 连败到第几轮触发深扫：5 轮 × FAIL_RETRY_MS(2s) ≈ 10s 后深扫一次
    NO_WATCH_POLL_MS = 5000  # 一个监听都没建起来时，仅用于"发现扫不到"的低频探测间隔

    def _reloc_apply(new_root, reason):
        """主线程：落到深扫结论。只有深扫也没兜住才落盘，成功一律静默。"""
        nonlocal _db_storage
        _reloc["state"] = "done"
        if not new_root:
            _reloc["tries"] += 1
            logd(f"[重定位] 深扫仍未找到 db_storage（{reason}）")
            # 同一次运行里只落盘第一条：真故障会每 RELOC_MIN_GAP 反复深扫，
            # 重复写同一结论只会把 error.log 变成噪声。
            if not _reloc["fatal"]:
                _reloc["fatal"] = 1
                _wd_log(f"重定位失败：{reason}；已在后台完整深扫仍未找到 db_storage，"
                        f"监听无法建立（可在设置里手动指定微信库目录）", force=True)
            return
        old = str(_db_storage) if _db_storage else ""
        new = str(Path(new_root))
        _db_storage = Path(new_root)
        n = _start_watchers(_db_storage)
        if old and old.lower() == new.lower():
            logd(f"[重定位] 库路径未变 {new}，已重建 {n} 个监听")
        else:
            logd(f"[重定位] 库路径变更 {old or '(未定位)'} → {new}，已重建 {n} 个监听")

    def _reloc_worker(reason):
        """后台线程：真深扫。最坏约 5s（扫盘预算），绝不能放主线程，否则弹窗/退出检测全停。

        只把结果写进 _reloc 字典，不碰任何 Tk 对象 —— 跨线程调 root.after 不安全，
        由主线程的 _reloc_pump 统一取走应用。
        """
        got = None
        try:
            got = _find_db_storage(skip_cache=True)
        except Exception as e:
            _note_err("唤醒.relocate.scan", e)
        _reloc["root"] = got
        _reloc["reason"] = reason
        _reloc["state"] = "ready"

    def _reloc_pump():
        """主线程：把后台深扫结果落到运行时。每轮 _wait_next / _poll 都会来问一次。"""
        if _reloc["state"] != "ready":
            return
        got, reason = _reloc["root"], _reloc["reason"]
        _reloc["root"] = None
        _reloc["reason"] = ""
        _reloc_apply(got, reason)

    def _reloc_kick(reason):
        """主线程：深扫触发入口。一次故障周期只做一次，且两次之间至少隔 RELOC_MIN_GAP。"""
        now = time.time()
        if _reloc["state"] in ("running", "ready"):
            return
        if _reloc["state"] == "done" and now - _reloc["ts"] < RELOC_MIN_GAP:
            return
        _reloc["state"] = "running"
        _reloc["ts"] = now
        logd(f"[重定位] 触发后台深扫（{reason}）")
        try:
            threading.Thread(target=lambda: _reloc_worker(reason), daemon=True,
                             name="relocate:db").start()
        except Exception as e:
            _reloc["state"] = "done"
            _note_err("唤醒.relocate.thread", e)

    # 【已删除·兜底逻辑】_watchers_ok() / _watchdog_due()（看门狗健康判定与兜底扫描放行）
    #   已整段删除。现在没有"监听挂了自动补扫"这条路径，监听异常只能靠重启程序恢复。
    #   原文备份：backup\removed_watchdog_20261209.py（段3）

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

    _chain_seq = [0]

    def _chain_after(ms, fn):
        """单链代次门：每次排下一轮序号 +1，只有最新代次的回调才真正执行。
        若并发投递的两轮扫描先后回投 _finish_poll，旧分支的排程会被新分支作废，
        保证 _wait_next/_poll 永远严格只有一条自排程链，不会因 UIA 异步化分叉叠加。"""
        _chain_seq[0] += 1
        gen = _chain_seq[0]
        def _fire():
            if gen != _chain_seq[0]:
                return
            fn()
        return root.after(ms, _fire)

    def _wait_next():
        """空闲等待: 有事件→扫; 事件后跟进 burst; 其余时间纯空转，不做兜底扫描"""
        now = time.time()
        # v0.3.9b：先取走后台深扫结论（可能刚重建好监听）
        _reloc_pump()
        if now < _backoff_until[0]:
            _chain_after(int((_backoff_until[0] - now) * 1000) + 10, _wait_next)
            return
        # v0.3.9：成功态的周期复核（旧 A）与事件复核（旧 B1）已删除。
        # 这里只保留纯内存的"该不该扫"判断，不再为 gate 取窗口、读字节。
        if _consume_wake():
            _burst_left[0] = BURST_SCANS
            _chain_after(0, _poll)
            return
        if _burst_left[0] > 0:
            _burst_left[0] -= 1
            _chain_after(BURST_GAP_MS, _poll)
            return
        # 【已删除·兜底逻辑】原"监听不健康 → 健康兜底扫描"分支已删除（_watchdog_due 整段移除）。
        #   现只保留事件驱动：无事件就一直按 IDLE_TICK_MS 空转检查，不做任何定时全量扫。
        #   原文备份：backup\removed_watchdog_20261209.py（段4）
        #
        # v0.3.9b：唯一例外 —— 一个监听都没建起来时，没有任何人/任何事件能通知程序"出事了"，
        #   连"扫不到"都发现不了，深扫永远不会被触发。所以这里只做低频探测，把 scan_fail
        #   攒起来交给 _poll 的深扫分支；监听一旦建好，本条立即失效，不构成常驻兜底扫描。
        if not _watchers and now - _last_scan_ts[0] >= NO_WATCH_POLL_MS / 1000.0:
            logd("[唤醒] 无任何监听，低频探测一次（仅用于发现扫不到，非兜底）")
            _chain_after(0, _poll)
            return
        if FALLBACK_SCAN_ENABLED and now - _last_scan_ts[0] >= FALLBACK_SCAN_SEC:
            logd("[唤醒] 长时间无事件，执行兜底扫描（FALLBACK_SCAN_ENABLED=True）")
            _chain_after(0, _poll)
            return
        _chain_after(IDLE_TICK_MS, _wait_next)

    def _check_exit():
        try:
            # v0.3.5a：改走 load_settings_raw（容错解析）+ save_settings（原子替换）。
            # 旧写法直接 json.loads 原文再 write_text 整份覆盖：既非原子，
            # 又在用户手写改坏 JSON 时静默失联（退出标记永远读不到，托盘退出无效）。
            s = _load_settings_polled(raw=True)
            if s.get("exit_requested"):
                s.pop("exit_requested", None)
                if save_settings(s):
                    log("[开关] 收到退出请求，已复位 exit_requested")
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
        nonlocal empty_count, com_error_count, reset_cycle, scan_fail

        # v0.3.9b：取走后台深扫结论（retry 路径不经过 _wait_next，这里补一次 pump）
        _reloc_pump()

        # ── 窗口预检: FindWindowW ~0ms ──
        wechat_hwnd = _wechat_window_handle()
        if not wechat_hwnd:
            _last_scan_ts[0] = time.time()
            _burst_left[0] = 0
            _chain_after(NO_WECHAT_GAP_MS, _wait_next)   # 微信未运行: 低频探测，不空转
            return

        # ── v0.2.8: 抓到 weixin.exe 就判定 gate（后台线程，非阻塞）──
        # 值已是 1 则什么都不做；不为 1 才走修改流程。判定不影响本轮抓取节奏。
        _kick_uia_gate(wechat_hwnd)

        # 主线程不执行 UIA 扫描：投递给 UIA 专用串行线程，完成后 root.after 回主线程处理。
        # 若已有排队中的 poll 被合并，由那个 poll 的结果统一触发 _finish_poll 排下一轮。
        _uia_submit_poll(root, wechat_hwnd, _finish_poll)

    def _finish_poll(wechat_hwnd, sessions, scan_err, scan_cost, cache_hit):
        nonlocal empty_count, com_error_count, reset_cycle, scan_fail
        # 本轮结束后的调度方式: normal(等下一次文件事件) / immediate(立即重扫) / backoff(COM 退避)
        next_action = "normal"
        try:
            if scan_err is not None:
                raise scan_err
            if scan_cost >= 1.0:
                logd("[慢轮] read_sessions %.2fs | 缓存: %s"
                     % (scan_cost, "命中" if cache_hit else "未命中(完整深搜)"))
            if not sessions:
                # v0.3.9：None（COM 读不到）与 []（读不到会话）统一算一次「连续扫不到」，
                # 不再分两套计数器——用户视角是同一个现象：弹不出通知。
                scan_fail += 1
                logd(f"[扫描] 连续 {scan_fail} 轮扫不到会话"
                     f"（{'COM 无结果' if sessions is None else '会话列表为空'}）")
                if scan_fail in _UIA_RECHECK_AT:
                    # 只在连败到门槛才复核 gate。微信被风控重登会把 QAccessible 的
                    # active 字节复位，表现就是控件树一直读不到，这里补一次重写。
                    _kick_uia_gate(wechat_hwnd, force=True)
                    logd(f"[gate] 连败 {scan_fail} 轮，强制复核一次")
                if scan_fail == RELOC_AT:
                    # v0.3.9b：轻量扫连不住 = 库可能被搬到别处（旧库残留/换盘/换账号目录）。
                    # 只在这一刻、只在后台深扫一次，不当兜底、不做周期复核。
                    _reloc_kick(f"连续 {scan_fail} 轮扫不到会话")
                next_action = "retry"      # 失败后 2s 重扫（单轮深搜约 1.35s，5 轮≈16s）
                if scan_fail >= MAX_COM_ERRORS:
                    reset_cycle += 1
                    _uia_submit_reset(f"连续 {scan_fail} 轮扫不到会话，第 {reset_cycle} 次重置")
                    scan_fail = 0
                    if reset_cycle >= 3:
                        # 原为 time.sleep(5) 阻塞主线程（弹窗/退出检测全停），改非阻塞退避
                        next_action = "backoff"
                        logd(f"[COM] 连续 {reset_cycle} 次重置，退避 {RESET_BACKOFF_MS}ms 后重试")
            else:
                reset_cycle = 0
                empty_count = 0
                com_error_count = 0
                scan_fail = 0
                # v0.3.9b：扫描恢复 → 重定位状态回 idle，下次故障还能再深扫一次
                if _reloc["state"] != "idle":
                    _reloc["state"] = "idle"
                    logd("[重定位] 扫描已恢复正常，重定位状态复位")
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

                    # 红包通道独立判定：红包文案与上次记录不同也算新。
                    # 微信的未读标签可能被同步/已读清空（unread=''），这时 _is_new_msg 恒为
                    # False；若红包也只靠未读数判定就会永远不弹——这是红包漏弹的真因。
                    _prev = records.get(user)
                    _prev_m = _prev.get("m") if isinstance(_prev, dict) else None
                    is_new_rp = _is_redpacket(msg) and (msg != _prev_m or is_new)

                    # 无论是否弹窗都刷新为最新状态，保证下一轮比较基准正确
                    records[user] = {"m": msg, "u": cur_u}

                    if not is_new and not is_new_rp:
                        continue
                    if user in BLACK_LIST:
                        continue

                    # ── 红包通道：消息含 "[微信红包]" 即弹红包样式 ──
                    # 完全解耦于抑制逻辑：不受未读数量限制、不受免打扰静默限制、无任何时间窗；
                    # 同文案红包靠"未读数增加"识别，重复内容同样不漏。
                    if is_new_rp:
                        un = s["unread"].replace("条未读", "")
                        title = f"{user}({un})" if un.isdigit() else user
                        try:
                            _show_redpacket_toast(root, title, msg)
                        except Exception as e:
                            # 红包弹窗渲染失败＝功能不可用，进 error.log 可追溯
                            _note_err(f"弹窗失败.红包 {title}", e)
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
                    except Exception as e:
                        # 普通弹窗渲染失败＝功能不可用，进 error.log 可追溯
                        _note_err(f"弹窗失败.普通 {title}", e)
                # 写盘节流：内容与上次落盘相同则跳过；有变化只打脏标记，
                # 由 _flush_records 合并写盘（每会话一行，便于人工核对弹窗）
                _buf = _dump_records(records)
                if _buf != _last_saved[0]:
                    _mark_records_dirty(_buf)
        except Exception as e:
            logd(f"[_poll] 未捕获异常: {e!r}")
        _last_scan_ts[0] = time.time()
        if next_action == "backoff":
            _backoff_until[0] = time.time() + RESET_BACKOFF_MS / 1000.0
        try:
            if next_action == "retry":
                _chain_after(FAIL_RETRY_MS, _poll)
            else:
                _chain_after(0, _poll if next_action == "immediate" else _wait_next)
        except Exception:
            pass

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
                # 0.3.8 失败可见：后台进程启动后同样核对上一次自动更新结果
                try:
                    root.after(1500, lambda: _report_update_result(root))
                except Exception as e:
                    _note_err("run_background.report_update_result", e)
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

    # v0.3.5b：「请勿关闭微信窗口」常驻提醒。只在首次双击 exe 启动时弹（want_hint）。
    # E3：底图已不抓屏，延时仅用于避开启动瞬间的托盘图标/字体加载竞争。
    if want_hint:
        root.after(700, lambda: _show_hint_toast(root))

    if hwnd_console:
        ctypes.windll.user32.ShowWindow(hwnd_console, 0)

    _uia_exec_ensure()          # 提前建好 UIA 专用线程并完成其 CoInitialize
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
            # 源码模式：镜像名是 python.exe / pythonw.exe，无法据此区分"本程序"和
            # "任何其它 Python 进程"。若只按 python 放过，PID 一旦被别的 python 进程
            # 复用就会误判"后台已在运行"，表现为双击图标后面板永不出现。
            # 这里再用后台互斥体确认一次：有互斥体才是本程序的后台在跑。
            if not name.startswith("python"):
                return False
            try:
                _km = ctypes.WinDLL("kernel32", use_last_error=True)
                _km.OpenMutexW.restype = ctypes.c_void_p
                _km.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_wchar_p]
                _km.CloseHandle.argtypes = [ctypes.c_void_p]
                _hm = _km.OpenMutexW(SYNCHRONIZE, False, MUTEX_NAME)
            except Exception as e:
                _note_err("_pid_alive.open_mutex", e)
                _hm = None
            if _hm:
                try:
                    _km.CloseHandle(ctypes.c_void_p(_hm))
                except Exception:
                    pass
                return True
            return False
        finally:
            k32.CloseHandle(h)
    except Exception:
        return False


def launch_background(show_panel=False, want_hint=False):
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
    if want_hint:
        args.append("--hint")                # 修复⑧：仅首次双击启动才带上常驻提醒
    if not getattr(sys, "frozen", False):
        args = [exe, str(Path(__file__).resolve()), "--background"]
        if show_panel:
            args.append("--show-panel")
        if want_hint:
            args.append("--hint")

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
    except Exception:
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


def run_db_status():
    """诊断入口（--db-status）：只读打印配置与库定位过程，除诊断报告外不写任何文件。

    排查「settings.json 里写了 wechat_db_root 但没生效」时先跑这个：
    能看到原值、清洗值、是否解析失败、候选数与最终命中的 db_storage。
    v0.3.5a：打包后的 exe 是窗口程序（console=False），标准输出会被系统丢弃，
    所以同一份内容再落一份 data\\db-status.txt，双击带参数运行也能拿到结果。
    """
    _lines = []

    def _p(msg):
        _lines.append(msg)
        print(msg)

    _p("  通知器版本    : %s" % ver_text())
    _p("  配置文件      : %s" % SETTINGS_FILE)
    _p("  文件存在      : %s" % ("是" if SETTINGS_FILE.exists() else "否"))
    if SETTINGS_FILE.exists():
        try:
            _txt = SETTINGS_FILE.read_text(encoding="utf-8-sig")
            _obj, _fix = _parse_settings_text(_txt)
            _p("  解析结果      : %s" % ("成功（含非法转义，已可自动修复）" if _fix and _obj is not None
                                          else ("成功" if _obj is not None else "失败——本次启动不会覆盖该文件")))
        except Exception as e:
            _p("  解析结果      : 读取失败 %r" % e)
        try:
            _baks = sorted(SETTINGS_FILE.parent.glob("settings.json.*.bak"))
            if _baks:
                _p("  自动备份      : %d 个（最近: %s）" % (len(_baks), _baks[-1].name))
        except Exception:
            pass
    raw = load_settings_raw()
    _p("  已写字段      : %s" % (", ".join(sorted(raw)) if raw else "（空）"))
    _p("  wechat_db_root: %r" % raw.get("wechat_db_root"))
    _p("  ---- 以下为只读定位，不修改任何字节 ----")
    got = _find_db_storage()
    for line in _db_probe_report:
        _p("  %s" % line)
    _p("  最终 db_storage: %s" % (got if got else "未定位到"))
    if got:
        for sub in ("session", "message"):
            _p("    %-8s: %s" % (sub, "有" if (got / sub).is_dir() else "无"))
    try:
        (DATA_DIR / "db-status.txt").write_text(
            "WeChatNotifier 诊断报告  " + datetime.now().strftime("%Y-%m-%d %H:%M:%S") + "\r\n"
            + "\r\n".join(_lines) + "\r\n",
            encoding="utf-8-sig",
        )
    except Exception:
        pass
    return 0


def _run_wxlogin(argv):
    """微信开机自动登录分支（原独立 WeChatAutoLogin.exe 已并入主程序）。

    实现在 wxlogin_core（旧 wxlogin_main.py）：单实例互斥、COM 初始化、UIA 抓取、
    计划任务安装都在里面自理。这里只做两件事：转交参数、用 os._exit 收尾，
    避免主程序残留的托盘线程/COM 影响退出码。
    """
    rest = [a for a in argv if a != "--wxlogin"]
    code = 1
    try:
        import wxlogin_core
        code = wxlogin_core.main(["WeChatNotifier"] + rest)
    except Exception as e:
        _note_err("main.wxlogin", e)
        code = 1
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    os._exit(code if isinstance(code, int) else 1)


def main():
    """入口：默认纯 GUI（不再进控制台菜单）；诊断入口保留，需显式传参。"""
    argv = sys.argv[1:]
    if "--gate-status" in argv or "--db-status" in argv:
        _attach_parent_console()      # 修复⑥：GUI 子系统需手动挂回终端才能打印
    _guard_stdio()
    # v0.3.5beta1：先恢复主题，再让任何窗口绘制
    #   （颜色常量是全局的，晚一步就会先画出一帧旧配色再被覆盖，闪一下）
    _init_theme_from_settings()

    # ── 微信开机自动登录：必须放在单实例/面板逻辑之前，否则会被"已在运行"挡掉 ──
    if "--wxlogin" in argv:
        return _run_wxlogin(argv)

    # ── 诊断入口（保留可用，不参与默认启动流程）──
    if "--background" in argv:
        run_background("--show-panel" in argv, "--hint" in argv)   # 修复⑦：单进程下可选同时亮出面板；v0.3.5b 透传首次提醒
        return
    if "--prerender" in argv:
        i = argv.index("--prerender")
        out_dir = None
        if len(argv) > i + 1 and not argv[i + 1].startswith("-"):
            out_dir = argv[i + 1]
        _made, _bad = run_prerender(out_dir)
        sys.exit(1 if _bad else 0)
    if "--restore-autostart" in argv:
        # 卸载器删 data 之前调用：把当初移走的微信自身自启项原样回写（缺的不补、不新建）
        try:
            _res, _bad = restore_wechat_selfstart()
            log("[卸载] 回写微信自身自启 %d 项 / 失败 %d 项" % (len(_res), len(_bad)))
        except Exception as e:
            _note_err("main.restore_autostart", e)
        return 0

    if "--demo-toast" in argv:
        run_demo_toast()
        return
    if "--gate-status" in argv:
        sys.exit(run_gate_status())
    if "--db-status" in argv:
        sys.exit(run_db_status())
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
    _want_hint = False
    try:
        _want_hint = not bool(load_settings().get("hint_shown", False))
    except Exception as e:
        _note_err("main.hint_flag", e)
    if launch_background(show_panel=PANEL_SINGLE_PROCESS, want_hint=_want_hint):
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
