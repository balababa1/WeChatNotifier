//! 微信主窗口 HWND 定位。
//!
//! 移植 `_wechat_window_handle`。核心约束（踩过的坑，勿改）：
//! - 微信 4.x 的 Win32 层类名是 `Qt5xxxxQWindowIcon`，标题是当前聊天对象名，**动态变化**，
//!   不能按标题定位。
//! - 4.2.x 进程里同时存在多个标题为 "Weixin" 的隐藏辅助窗口（如
//!   `Qt51514QWindowToolSaveBits` 394x70），按标题命中的正是它们，`ElementFromHandle`
//!   之后拿到的是子级为 0 的 QLabel，表现为「静默读不到会话」。
//! - 故改为按进程名枚举全部顶层窗口，按特征打分取最高分，辅助/消息/输入法窗口直接剔除。
//! - 尺寸只加分、绝不作过滤条件：主窗口最小化时 rect 会缩成 160x28 且 IsIconic=True。

use std::sync::atomic::{AtomicIsize, Ordering};
use windows::core::{BOOL, PCWSTR, PWSTR};
use windows::Win32::Foundation::{CloseHandle, HWND, LPARAM, RECT};
use windows::Win32::System::Threading::{
    OpenProcess, QueryFullProcessImageNameW, PROCESS_NAME_WIN32, PROCESS_QUERY_LIMITED_INFORMATION,
};
use windows::Win32::UI::WindowsAndMessaging::{
    EnumWindows, FindWindowW, GetClassNameW, GetWindowRect, GetWindowTextW,
    GetWindowThreadProcessId, IsIconic, IsWindow, IsWindowVisible,
};

/// 微信进程名（小写，带前导反斜杠）判定后缀。
const WECHAT_EXE_SUFFIX: [&str; 2] = ["\\weixin.exe", "\\wechat.exe"];

/// 这些窗口的标题同样是 "Weixin"，必须靠类名剔除。
const BAD_CLASS: [&str; 6] = [
    "ToolSaveBits",
    "TrayIcon",
    "SystemMessage",
    "PowerMessage",
    "IME",
    "MSCTF",
];

/// 微信未重启时 HWND 不变，进程内缓存一份，命中约 0ms。
static HWND_CACHE: AtomicIsize = AtomicIsize::new(0);

/// 清空缓存（微信重启 / 读会话连续失败时调用）。
pub fn forget_window() {
    HWND_CACHE.store(0, Ordering::Release);
}

/// 快速嗅探微信主窗口 HWND，返回 `None` 表示未找到。
pub fn wechat_window_handle() -> Option<HWND> {
    // 0) 缓存命中
    let cached = HWND_CACHE.load(Ordering::Acquire);
    if cached != 0 {
        let h = HWND(cached as *mut _);
        if unsafe { IsWindow(Some(h)) }.as_bool() {
            return Some(h);
        }
        HWND_CACHE.store(0, Ordering::Release);
    }

    let mut ctx = Ctx {
        found: Vec::with_capacity(8),
    };
    unsafe {
        let _ = EnumWindows(Some(enum_cb), LPARAM(&mut ctx as *mut Ctx as isize));
    }

    if !ctx.found.is_empty() {
        // 稳定排序 + 取首个：与 Python max() 在同分时取先枚举者一致
        ctx.found.sort_by_key(|x| std::cmp::Reverse(x.0));
        let best = ctx.found[0].1;
        HWND_CACHE.store(best, Ordering::Release);
        return Some(HWND(best as *mut _));
    }

    // 兜底：旧版微信 3.x 只有一个标题为 Weixin / 微信 的主窗口，此时标题匹配才安全。
    for title in ["Weixin\0", "微信\0"] {
        let wide: Vec<u16> = title.encode_utf16().collect();
        let h = unsafe { FindWindowW(None, PCWSTR(wide.as_ptr())) };
        if let Ok(h) = h {
            if !h.0.is_null() {
                HWND_CACHE.store(h.0 as isize, Ordering::Release);
                return Some(h);
            }
        }
    }
    None
}

struct Ctx {
    found: Vec<(i32, isize)>,
}

unsafe extern "system" fn enum_cb(hwnd: HWND, lparam: LPARAM) -> BOOL {
    let ctx = &mut *(lparam.0 as *mut Ctx);

    let mut pid = 0u32;
    GetWindowThreadProcessId(hwnd, Some(&mut pid));
    if pid == 0 {
        return BOOL(1);
    }

    let Ok(proc) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else {
        return BOOL(1);
    };
    let is_wechat = {
        let mut buf = [0u16; 1024];
        let mut size = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(
            proc,
            PROCESS_NAME_WIN32,
            PWSTR(buf.as_mut_ptr()),
            &mut size,
        )
        .is_ok();
        if !ok {
            false
        } else {
            let name = String::from_utf16_lossy(&buf[..size as usize]).to_lowercase();
            WECHAT_EXE_SUFFIX.iter().any(|s| name.ends_with(s))
        }
    };
    let _ = CloseHandle(proc);
    if !is_wechat {
        return BOOL(1);
    }

    let cls = class_of(hwnd);
    if !cls.is_empty() && BAD_CLASS.iter().any(|x| cls.contains(x)) {
        return BOOL(1); // 辅助 / 消息 / 输入法窗口，直接排除
    }

    let mut score = 0i32;
    if !cls.is_empty() {
        if cls.ends_with("QWindowIcon") {
            score += 100; // 微信 4.x 主窗口
        }
        if cls.starts_with("Qt") {
            score += 20;
        }
    }
    if IsWindowVisible(hwnd).as_bool() {
        score += 50;
    }
    if !IsIconic(hwnd).as_bool() {
        score += 30;
    }
    let mut r = RECT::default();
    if GetWindowRect(hwnd, &mut r).is_ok() && (r.right - r.left) >= 300 && (r.bottom - r.top) >= 300 {
        score += 20;
    }
    let title = text_of(hwnd);
    if title == "Weixin" || title == "微信" {
        score += 10;
    }

    ctx.found.push((score, hwnd.0 as isize));
    BOOL(1)
}

fn class_of(hwnd: HWND) -> String {
    let mut buf = [0u16; 256];
    let n = unsafe { GetClassNameW(hwnd, &mut buf) };
    if n <= 0 {
        String::new()
    } else {
        String::from_utf16_lossy(&buf[..n as usize])
    }
}

fn text_of(hwnd: HWND) -> String {
    let mut buf = [0u16; 256];
    let n = unsafe { GetWindowTextW(hwnd, &mut buf) };
    if n <= 0 {
        String::new()
    } else {
        String::from_utf16_lossy(&buf[..n as usize])
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 只验证调用链不崩，不校验是否真的找到微信（CI 上大概率没装）。
    #[test]
    fn handle_lookup_does_not_panic() {
        let _ = wechat_window_handle();
        forget_window();
    }

    #[test]
    fn class_filter_matches_python_rules() {
        assert!(BAD_CLASS.iter().any(|x| "Qt51514QWindowToolSaveBits".contains(x)));
        assert!(BAD_CLASS.iter().any(|x| "Qt51514QWindowTrayIcon".contains(x)));
        assert!(!BAD_CLASS
            .iter()
            .any(|x| "Qt51514QWindowIcon".contains(x)));
    }
}
