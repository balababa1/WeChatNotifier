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
import os, sys, re, json, math, time, traceback, ctypes, subprocess, threading, shutil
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
VERSION = "0.3.5"
GITHUB_URL   = "https://github.com/balababa1/WeChatNotifier"
UPDATE_PAGE  = "https://pan.quark.cn/s/14de3441a9de"
# 远端版本清单：beta11 起只走 api.github.com（raw.githubusercontent.com 国内基本不通，
# 先试 raw 只是白白多等一个超时）。失败直接按「无法访问 GitHub」处理，不再回落网盘。
UPDATE_VER_URLS = (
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

# ── 落盘白名单 ──
# 用户要求：日志只记录「功能开关切换」与「弹窗内容」，其余一律不落盘。
# 这里做统一出口过滤，而不是逐个调用点去删：既保证以后新增的 log() 不会把噪音
# 重新写进文件，也避免漏改。带这三个前缀的调用才是"值得留档"的事件。
_LOG_KEEP_PREFIX = ("[开关]", "[弹窗]", "[弹窗失败]")


def log(msg):
    """写入 data/debug.log：仅白名单标签（开关切换 / 弹窗内容）落盘，其余静默丢弃。"""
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
    """唤醒快捷键已下线（v0.3.5-beta2）：显示微信窗口走点击直接置前，恒返回 HOTKEY_OFF。"""
    return HOTKEY_OFF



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
                _hidden_run(
                    ["schtasks", "/change", "/tn", TASK_NAME, "/settings", "HIDDEN"],
                    timeout=10
                )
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
WX_LOGIN_SUBDIR = Path("_internal") / "wxlogin"
WX_LOGIN_EXE_NAME = "WeChatAutoLogin.exe"   # 仅用于识别旧版残留
# 自动登录已并入主程序本体：计划任务执行 "WeChatNotifier.exe --wxlogin --delay-run"
WX_LOGIN_ARGS = "--wxlogin --delay-run"
# 兜底：源码调试或旧部署仍在用外部程序时，回退到旧位置
WX_LOGIN_EXE_LEGACY = r"D:\MarvisApps\WeChatAutoLogin\WeChatAutoLogin\WeChatAutoLogin.exe"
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
            _hidden_run(
                ["schtasks", "/change", "/tn", WX_LOGIN_TASK, "/settings", "HIDDEN"],
                timeout=15
            )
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
                      _ellipsize(probe, title[:30], f_t, max_w),
                      f_t, NT_TEXT_MAIN, "la"))
    if f_b is not None:
        bt = body[:60] + ("..." if len(body) > 60 else "")
        items.append((px, P * S + int(56 * s) * S,
                      _ellipsize(probe, bt, f_b, max_w),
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
    if len(_text_cache) > _TEXT_CACHE_MAX:
        _text_cache.clear()
    _text_cache[key] = img
    return img


# 检测更新弹窗的固定面板色：不抓屏、不随桌面壁纸变化，取原玻璃底实测均值作基调
PANEL_SOLID = (20, 20, 22)
# v0.3.5：控制面板底色改为灰黑（不抓屏、不带壁纸色），带一点透明度让桌面微微透出
# 曾把 alpha 拉满 255 = 面板完全不透明（240/250 时桌面会透出来，观感发虚）；
#        圆角与阴影靠 mask 边缘抗锯齿保留，不会变成硬边方块。
PANEL_DARK = (0, 0, 0)
PANEL_DARK_A = 240
# 用户反馈「面板太透明」，底板由 (20,20,22) 压到 (13,13,15)，
#         alpha 保持 255（底板本来就全不透明），透感实际来自外圈阴影与内高光，
#         故同时把 GS_SHADOW 不透明度 0.05 → 0.02、GS_HA 56 → 40。


def _render_toast_bg_solid(w, h, s, color=None, alpha=255):
    """固定色面板底（不抓屏）：竖直微渐变 + 同一套阴影/描边/高光。返回 (canvas, P)。"""
    from PIL import Image
    base = PANEL_SOLID if color is None else tuple(color)
    shadow, overlay, mask = _toast_static(w, h, s)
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
    w_btn = _panel_ink_w(s, True, P_FONT["btn"], "退出通知器", ss)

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
# v0.3.0 修复⑤：普通按钮（发送一条测试弹窗）改绿色语义色，纯色填充、不加渐变不加发光
P_GREEN = (63, 122, 92, 255)
P_GREEN_INK = (247, 243, 234, 255)
P_GREEN_LINE = (255, 255, 255, 34)
# v0.3.0 修复④：Ctrl / Alt 点亮态 —— 橙底 #E0582B + 米白字 + 内上高光；未点亮透明底 + 灰墨字
P_TRACK_HI = (255, 255, 255, 40)
P_LINE = (255, 255, 255, 44)
P_INK = (22, 24, 27, 255)
P_AUTHOR = "By 不理笨笨"

P_M = 26                               # 左右安全边（E0：24→26）
P_Y_TITLE, P_Y_STATUS = 36, 74
P_Y_ROW2 = 156
# v0.3.5：行2 上移 8，在其下方新增「微信自动登录」行（与行1/行2 同属无分组区）
P_Y_ROW_LOGIN = 196
P_Y_G2, P_Y_ROW3, P_Y_ROW4 = 232, 268, 308
P_Y_GHOST, P_Y_PRIMARY = 362, 430
P_GHOST_H, P_PRIMARY_H = 40, 48
# v0.3.0 修复④：快捷键行改为「外层胶囊圈住 Ctrl / Alt 两枚可点亮小胶囊
#                 + 单字符可编辑胶囊 + 原有开关」，自右向左排布。
P_FIELD_H = 34
P_UNIT_W = 18                          # 「秒」字槽宽
P_UNIT_GAP = 6                         # 胶囊右缘 → 「秒」字槽的间距（逻辑像素）
P_SW_W, P_SW_H = 52, 30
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
P_DUR_OPTS = (3, 5, 8, 10, 12, 15)   # 六个可选停留秒数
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
P_POWER_S, P_POWER_STROKE = 14, 1.25   # 电源图标外框 / 描边
P_POWER_GAP = 8                        # 电源图标与「退出通知器」文字间距
# ── v0.3.0 修复②：问号图标整体删除，气泡改由行标签文本区悬停触发 ──
P_LABEL_HOVER_MS = 100                 # v0.3.1：悬停满 100ms 即显示气泡（原 500ms）
P_LABEL_LEAVE_MS = 100                 # v0.3.1：移开 100ms 后气泡消失（原 500ms，兼作 <Leave> 去抖窗口）
P_LABEL_HIT_PAD_X, P_LABEL_HIT_PAD_Y = 4, 6   # 文本命中区外扩（比墨迹略宽，便于命中）
# 悬停真值源：定时读 GetCursorPos，命中名变化才重绘（Tk 事件在分层窗口上不可靠）
P_HOVER_POLL_MS = 60
# 参与悬停高亮的命中名（渲染层按名字取 *_HOT 配色）
P_HOVERABLE = ("close", "gh_btn", "upd_btn", "field")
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
    fw = _panel_field_width()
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
    fw = float(P_DUR_CAP_W)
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
        "sw_tray": sw3,
        "sw_auto": sw4,
        "sw_login": sw_login,
        "field": fld,
        "ctrlbar": ctrlbar,
        "close": close_box,
        "gh_btn": gh_btn,
        "upd_btn": upd_btn,
        "ghost": (P_M, P_Y_GHOST, PANEL_W - 2 * P_M, P_GHOST_H),
        "primary": (P_M, P_Y_PRIMARY, PANEL_W - 2 * P_M, P_PRIMARY_H),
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
    return (ROW_TEXT2, ROW_TEXT3, P_MARK_CHAR, "系统", "托盘图标", "开机自启",
            "发送一条测试弹窗", "退出通知器",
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

    mx3_, my3_ = L["mark_login"]
    items = [
        (P_M, P_Y_TITLE, "WeChatNotifier", ft_title, P_CREAM, "lm"),
        (P_M + tw_title + 10, P_Y_TITLE + 1, ver_text(), ft_ver, P_C3, "lm"),
        (right, P_Y_STATUS, P_AUTHOR, ft_author, P_C3, "rm"),
        (L["row_x2"], P_Y_ROW2, ROW_TEXT2, ft_row, P_CREAM, "lm"),
        (L["row_x3"], P_Y_ROW_LOGIN, ROW_TEXT3, ft_row, P_CREAM, "lm"),
        (P_M, P_Y_G2, "系统", ft_group, P_C3, "lm"),
        (P_M, P_Y_ROW3, "托盘图标", ft_row, P_CREAM, "lm"),
        (P_M, P_Y_ROW4, "开机自启", ft_row, P_CREAM, "lm"),
        (PANEL_W / 2.0, P_Y_GHOST + P_GHOST_H / 2.0, "发送一条测试弹窗",
         ft_ghost, P_GREEN_INK, "mm"),
        (btn_txt_x, btn_cy, btn_txt, ft_btn, P_INK, "lm"),
        (mx3_, my3_, P_MARK_CHAR, ft_mark, P_MARK_COLOR, "lt"),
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
SW_STRETCH_MAX = 13.0           # 旋钮横向最大拉伸量（逻辑像素）
SW_TAIL_MAX = 11.0              # 果冻尾巴最大长度（逻辑像素）
SW_HOLD_STRETCH = 0.10          # 生效等待期保持的长胶囊拉伸比例
SW_WOBBLE_HZ = 4.2              # 等待期尾部抖动频率（Hz）
SW_WOBBLE_A = 1.6               # 等待期尾部抖动幅度（逻辑像素）
SW_TAIL_NEUTRAL = (255, 255, 255, 122)   # 尾巴未生效色（中性白）
SW_TAIL_ACCENT = (232, 168, 92, 210)     # 尾巴生效后补的强调色（P_ACC）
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


def _ease_out_back(p, over=1.7):
    """回到位的过冲缓动（Flyout 张开的味道）：p=1 → 1.0。"""
    p = _clamp01(p)
    q = p - 1.0
    return 1.0 + q * q * ((over + 1.0) * q + over)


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
    editing = bool(st.get("editing"))
    hov = st.get("cap_hover") or ""

    # ── 形状层：三枚开关（动效态由 st["sw_anim"] 注入，静态时 a=None 原样绘制）──
    _anim = st.get("sw_anim") or {}
    for key_, on in (("sw_login", bool(st.get("login_on"))),
                     ("sw_tray", bool(st.get("tray_on"))),
                     ("sw_auto", bool(st.get("auto_on")))):
        x, y, tw, th = L[key_]
        _sw_draw(d, px, rr, x, y, tw, th, on, _anim.get(key_))

    # ── v0.3.5-beta4：停留时间 = 正圆（30×30，直径同开关高）+ 右侧「秒」字 ──
    fx_, fy_, fw_, fh_ = L["field"]
    _dmenu = st.get("dur_menu") or {}
    _mp = max(0.0, min(1.0, float(_dmenu.get("p", 0.0) or 0.0)))
    cap_hot = (hov == "field") or _mp > 0.5
    cap_fill = _sw_mix(P_ACC, (255, 255, 255, 255), 0.08 if cap_hot else 0.0)
    rr(fx_, fy_, fw_, fh_, fh_ / 2.0, fill=cap_fill,
       outline=(255, 255, 255, 86 if cap_hot else 46), width=1.0)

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
        _MBG = (23, 25, 29)

        def _mblend(alpha, c=(255, 255, 255)):
            """把 c 按 alpha(0~255) 预混到菜单底色上，返回 alpha=255 的不透明实色。"""
            return (int(round(_MBG[0] + (c[0] - _MBG[0]) * alpha / 255.0)),
                    int(round(_MBG[1] + (c[1] - _MBG[1]) * alpha / 255.0)),
                    int(round(_MBG[2] + (c[2] - _MBG[2]) * alpha / 255.0)), 255)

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
                    fill=P_ACC if _is_cur else P_CREAM, anchor="mm")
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
    return re.match(r"^(?:v|V)?beta\d+$", str(v or "").strip()) is not None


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
    if _is_beta_tag(VERSION):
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
    """读仓库根 version.json → (完整 info dict, 失败原因)；多源依次回退，全败返回 ({}, 原因)。"""
    import base64
    last = "未知错误"
    agent = "WeChatNotifier/" + ver_plain()
    for url in UPDATE_VER_URLS:
        try:
            raw = winhttp_get.http_get(
                url,
                headers={"User-Agent": agent, "Accept": "application/json"},
                timeout=timeout,
                agent=agent,
            ).decode("utf-8", "replace")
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
                 note=None, sign="", preview=None):
        self.root = root
        self._rects = []          # [(x0, y0, x1, y1, action)] 物理坐标；action 为 URL 串或可调用对象
        self._toast = None
        self._preview_img = None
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
            bg, Pc = _render_toast_bg_solid(Wp, Hp, s, color=PANEL_SOLID, alpha=255)
            img = _compose(bg, layer)
            if preview:
                # 预览模式：走完全相同的绘制路径，但不建窗口，只把成图存成 PNG
                self._preview_img = img
                try:
                    img.save(str(preview), "PNG")
                    log("[更新] 预览已保存：%s" % preview)
                except Exception as e:
                    _note_err("_UpdateDialog.preview", e)
                return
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
            bg, Pc = _render_toast_bg_solid(Wp, Hp, s, color=PANEL_SOLID, alpha=255)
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
        self.editing = False
        self.label_hover = False    # False / "login"（微信自动登录行说明气泡）
        # v0.3.5-beta2：气泡只剩「微信自动登录」行，"login" → L["bubble_login"]
        self.cap_hover = ""         # 悬停中的控件名：close / gh_btn / upd_btn（见 P_HOVERABLE）
        # v0.3.1：悬停改由系统光标轮询驱动（_hover_poll），Tk 事件只用于拖拽
        self._closed = False        # 面板已销毁：所有 after 计时自行停摆
        self._leave_timer = None    # 兼容旧清理点（新逻辑不再使用）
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
        self.bg, _p = _render_toast_bg_solid(W, H, self.s, color=PANEL_SOLID, alpha=PANEL_DARK_A)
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
        try:
            gc.collect()
        except Exception:
            pass

    def _rebuild(self):
        """隐藏期窗口已释放：按需重建底板 + 控件层 + 分层窗口，并做一次全量重绘。"""
        t0 = time.time()
        W = max(1, self.CW - 2 * self.P)
        H = max(1, self.CH - 2 * self.P)
        try:
            self.bg, _p = _render_toast_bg_solid(W, H, self.s, color=PANEL_SOLID,
                                                 alpha=PANEL_DARK_A)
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
            "sw_anim": self._sw_anim,
            "dur_menu": {"p": self._dmenu_p, "hover": self._dmenu_hover,
                         "cur": int(self.dur_text or DUR_DEFAULT)},
        }

    def _render(self):
        return _panel_render_controls(self.s, self._state())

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
            if not self._sw_anim:
                self._sw_base = img
            _layer_set_image(self.win, img)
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
        name = self._hit(ev.x, ev.y)
        _lx = ev.x / self.s - GLASS_PAD
        _ly = ev.y / self.s - GLASS_PAD
        if name == "dur_item":
            idx = self._dmenu_hit(_lx, _ly)
            if idx >= 0:
                self._pick_duration(P_DUR_OPTS[idx])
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
            self._quit_all()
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
        if _is_beta_tag(local_version()):
            # 本地测试版（betaN）未上传云端，不参与线上版本比对，避免误报「有新版本」
            _UpdateDialog(self.root, "检测更新",
                          "本地测试版 %s" % ver_text(),
                          "未上传云端，按测试版运行", (), life_ms=6000)
            return
        if not isinstance(info, dict) or not info:
            # beta11：检测更新只走 api.github.com，拿不到就等于 GitHub 不通。
            # 按定稿文案提示，并给两条路：夸克网盘（直接开）/ 稍后再试（点一下关掉弹窗）。
            log("[更新] 远端不可达：%s" % str(why)[:80])
            _UpdateDialog(self.root, "当前无法访问 GitHub",
                          "请自行核对网盘内版本号或稍后再试",
                          "",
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
            s = load_settings()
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
            tray_on = not bool(s.get("hide_tray", False))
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
        for attr in ("_caret_timer", "_leave_timer", "_hover_timer",
                     "_label_timer", "_bubble_timer"):
            tid = getattr(self, attr, None)
            if tid is not None:
                try:
                    self.root.after_cancel(tid)
                except Exception:
                    pass
                setattr(self, attr, None)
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
                            log(f"[弹窗] 红包 {title} -> {msg[:50]}")
                        except Exception as e:
                            log(f"[弹窗失败] 红包 {title} -> {e!r}")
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
                        log(f"[弹窗] 消息 {title} -> {body}")
                    except Exception as e:
                        log(f"[弹窗失败] 普通 {title} -> {e!r}")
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
    if "--gate-status" in argv:
        _attach_parent_console()      # 修复⑥：GUI 子系统需手动挂回终端才能打印
    _guard_stdio()

    # ── 微信开机自动登录：必须放在单实例/面板逻辑之前，否则会被"已在运行"挡掉 ──
    if "--wxlogin" in argv:
        return _run_wxlogin(argv)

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
