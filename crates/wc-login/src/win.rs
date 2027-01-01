//! 窗口与 DPI：顶层窗口枚举、类名、客户区、坐标换算、消息输出、弹窗报告。

use crate::raw::{self, to_wide, POINT, RECT};

#[link(name = "user32")]
extern "system" {
    fn SetProcessDpiAwarenessContext(ctx: isize) -> i32;
    fn SetProcessDPIAware() -> i32;
    fn GetThreadDpiAwarenessContext() -> isize;
    fn AreDpiAwarenessContextsEqual(a: isize, b: isize) -> i32;
    fn GetAwarenessFromDpiAwarenessContext(ctx: isize) -> i32;
}

#[link(name = "shcore")]
extern "system" {
    fn SetProcessDpiAwareness(value: i32) -> i32;
}

/// 对齐 Python `_dpi_mode_name()`：查询线程真实 DPI 上下文，不凭 SetProcess 返回值猜。
fn query_dpi_mode_name() -> &'static str {
    unsafe {
        let ctx = GetThreadDpiAwarenessContext();
        if AreDpiAwarenessContextsEqual(ctx, -4) != 0 {
            return "per-monitor-v2";
        }
        match GetAwarenessFromDpiAwarenessContext(ctx) {
            0 => "unaware",
            1 => "system-dpi",
            2 | 3 => "per-monitor",
            _ => "unknown",
        }
    }
}

/// 与 Python `enable_dpi_awareness()` 一致的降级顺序：PerMonitorV2 → PerMonitor → System，
/// 最后返回实测 `_dpi_mode_name()`（若宿主清单已预设 DPI 模式，如实返回实际生效值）。
pub fn set_dpi_awareness() -> &'static str {
    unsafe {
        if SetProcessDpiAwarenessContext(-4) == 0 {
            let _ = SetProcessDpiAwareness(2);
            let _ = SetProcessDPIAware();
        }
    }
    query_dpi_mode_name()
}

/// 当前 DPI 模式（同 Python `DPI_MODE` 诊断展示口径）。
pub fn dpi_mode() -> &'static str {
    query_dpi_mode_name()
}

/// 集合里是否有该 pid 的可见顶层窗口。
struct Ctx<'a> {
    pids: &'a [u32],
    out: Vec<isize>,
}

unsafe extern "system" fn enum_cb(hwnd: isize, lparam: isize) -> i32 {
    let ctx = &mut *(lparam as *mut Ctx);
    if raw::IsWindowVisible(hwnd) == 0 {
        return 1;
    }
    let mut pid: u32 = 0;
    raw::GetWindowThreadProcessId(hwnd, &mut pid);
    if pid != 0 && ctx.pids.contains(&pid) {
        ctx.out.push(hwnd);
    }
    1
}

/// 枚举这些 pid 的可见顶层窗口（`EnumWindows` 顺序即 Z 序）。
pub fn visible_windows_of(pids: &[u32]) -> Vec<isize> {
    if pids.is_empty() {
        return Vec::new();
    }
    let mut ctx = Ctx {
        pids,
        out: Vec::new(),
    };
    unsafe {
        raw::EnumWindows(enum_cb, &mut ctx as *mut Ctx as isize);
    }
    ctx.out
}

pub fn class_name(hwnd: isize) -> String {
    let mut buf = [0u16; 512];
    let n = unsafe { raw::GetClassNameW(hwnd, buf.as_mut_ptr(), buf.len() as i32) };
    if n <= 0 {
        return String::new();
    }
    String::from_utf16_lossy(&buf[..n as usize])
}

pub fn client_size(hwnd: isize) -> (i32, i32) {
    let mut rc = RECT::default();
    let ok = unsafe { raw::GetClientRect(hwnd, &mut rc) };
    if ok == 0 {
        return (0, 0);
    }
    (rc.right - rc.left, rc.bottom - rc.top)
}

/// 客户区面积（像素）。用于「窗口够大即视为已登录」的兜底判定。
pub fn window_area(hwnd: isize) -> i64 {
    let mut rc = RECT::default();
    let ok = unsafe { raw::GetClientRect(hwnd, &mut rc) };
    if ok == 0 {
        return 0;
    }
    let w = (rc.right - rc.left) as i64;
    let h = (rc.bottom - rc.top) as i64;
    if w <= 0 || h <= 0 {
        return 0;
    }
    w * h
}

pub fn is_iconic(hwnd: isize) -> bool {
    unsafe { raw::IsIconic(hwnd) != 0 }
}

/// 原版坐标点击：UIA 屏幕中心坐标减去 `ClientToScreen(hwnd, (0,0))` 原点，
/// 依次投递 `WM_MOUSEMOVE`(0) → 60ms → `WM_LBUTTONDOWN`(MK_LBUTTON) → 60ms → `WM_LBUTTONUP`(0)。
/// 不发 VK_RETURN、不动真实光标、不抢焦点（与 `wxlogin_core.post_click` 逐条一致）。
pub fn post_click(hwnd: isize, screen_center: (i32, i32)) -> (i32, i32, isize) {
    let mut pt = POINT { x: 0, y: 0 };
    unsafe { raw::ClientToScreen(hwnd, &mut pt) };
    let cx = screen_center.0 - pt.x;
    let cy = screen_center.1 - pt.y;
    let lp: isize = (((cy & 0xFFFF) as isize) << 16) | ((cx & 0xFFFF) as isize);
    unsafe { raw::PostMessageW(hwnd, raw::WM_MOUSEMOVE, 0, lp) };
    std::thread::sleep(std::time::Duration::from_millis(60));
    unsafe { raw::PostMessageW(hwnd, raw::WM_LBUTTONDOWN, raw::MK_LBUTTON, lp) };
    std::thread::sleep(std::time::Duration::from_millis(60));
    unsafe { raw::PostMessageW(hwnd, raw::WM_LBUTTONUP, 0, lp) };
    (cx, cy, lp)
}

/// 让无控制台的 GUI 子进程挂回父终端，便于诊断命令行直接打印结果。
pub fn attach_parent_console() {
    if unsafe { raw::GetConsoleWindow() } == 0 {
        unsafe { raw::AttachConsole(raw::ATTACH_PARENT_PROCESS) };
    }
}

/// 是否处于有控制台的会话（决定用 stdout 还是弹窗汇报）。
pub fn has_console() -> bool {
    unsafe { raw::GetConsoleWindow() != 0 }
}

/// 统一汇报出口：有控制台就打印，没有就弹模态对话框。
///
/// 自动登录走计划任务，没有控制台，必须弹窗，否则用户看不到任何结果。
pub fn report(text: &str, title: &str) {
    if has_console() {
        // Python 文本 stdout 在 Windows 下会把 \n 翻译为 \r\n，这里保持一致。
        let crlf = text.replace("\r\n", "\n").replace('\n', "\r\n");
        print!("{crlf}\r\n");
        use std::io::Write;
        let _ = std::io::stdout().flush();
        return;
    }
    let t = to_wide(text);
    let c = to_wide(title);
    unsafe {
        raw::MessageBoxW(0, t.as_ptr(), c.as_ptr(), raw::MB_OK | raw::MB_ICONINFORMATION);
    }
}

/// 屏幕缩放文字，如 `150% (DPI 144)`。
pub fn scale_text() -> String {
    let mut dpi = unsafe { raw::GetDpiForSystem() };
    if dpi == 0 {
        let hdc = unsafe { raw::GetDC(0) };
        if hdc != 0 {
            dpi = unsafe { raw::GetDeviceCaps(hdc, raw::LOGPIXELSX) } as u32;
            unsafe {
                raw::ReleaseDC(0, hdc);
            }
        }
    }
    if dpi == 0 {
        return "未知".into();
    }
    format!("{}% (DPI {})", ((dpi as f64) / 96.0 * 100.0).round() as i32, dpi)
}

/// 屏幕逻辑宽度（像素），用于日志与排障。
pub fn screen_width() -> i32 {
    unsafe { raw::GetSystemMetrics(0) }
}

#[allow(dead_code)]
pub fn point(x: i32, y: i32) -> POINT {
    POINT { x, y }
}

/// 本地时间字符串 `YYYY-MM-DD HH:MM:SS`，与 Python `time.strftime("%Y-%m-%d %H:%M:%S")` 逐位一致。
///
/// 直接取 `GetLocalTime`，不引入 `chrono`/`windows` 的 Time feature。
pub fn now_string() -> String {
    let mut st: raw::SYSTEMTIME = unsafe { std::mem::zeroed() };
    unsafe { raw::GetLocalTime(&mut st) };
    format!(
        "{:04}-{:02}-{:02} {:02}:{:02}:{:02}",
        st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute, st.wSecond
    )
}
