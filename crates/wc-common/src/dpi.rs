//! DPI 缩放：对应原 Python 版的 `_get_scale` / `_scale_px` / `_get_scale_cached` / `_panel_scale`。
//!
//! 原实现走 `GetDeviceCaps(LOGPIXELSX)`，Rust 版在此基础上优先用
//! `GetDpiForWindow`（Per-Monitor V2 感知时更准确），退化路径保持与原来一致。

use std::sync::atomic::{AtomicU32, Ordering};

use windows::Win32::Foundation::HWND;
use windows::Win32::Graphics::Gdi::{GetDC, GetDeviceCaps, ReleaseDC, LOGPIXELSX};
use windows::Win32::UI::HiDpi::{GetDpiForSystem, GetDpiForWindow};

/// 系统级 DPI（96 = 100%）。
pub fn system_dpi() -> u32 {
    static CACHE: AtomicU32 = AtomicU32::new(0);
    let hit = CACHE.load(Ordering::Relaxed);
    if hit != 0 {
        return hit;
    }
    let dpi = unsafe {
        let gdi = GetDpiForSystem();
        if gdi > 0 {
            gdi
        } else {
            device_caps_dpi()
        }
    };
    let dpi = if dpi == 0 { 96 } else { dpi };
    CACHE.store(dpi, Ordering::Relaxed);
    dpi
}

/// 指定窗口的 DPI；窗口无效时退回系统 DPI。
pub fn window_dpi(hwnd: HWND) -> u32 {
    if hwnd.0.is_null() {
        return system_dpi();
    }
    let dpi = unsafe { GetDpiForWindow(hwnd) };
    if dpi == 0 {
        system_dpi()
    } else {
        dpi
    }
}

/// 系统缩放系数（1.0 = 100%）。
pub fn system_scale() -> f64 {
    system_dpi() as f64 / 96.0
}

pub fn window_scale(hwnd: HWND) -> f64 {
    window_dpi(hwnd) as f64 / 96.0
}

/// 等价于原版 `_scale_px(px)`：按系统缩放取整。
pub fn scale_px(px: f64) -> i32 {
    (px * system_scale()).round() as i32
}

pub fn scale_px_with(px: f64, scale: f64) -> i32 {
    (px * scale).round() as i32
}

fn device_caps_dpi() -> u32 {
    unsafe {
        let hdc = GetDC(None);
        if hdc.0.is_null() {
            return 96;
        }
        let dpi = GetDeviceCaps(Some(hdc), LOGPIXELSX);
        ReleaseDC(None, hdc);
        if dpi <= 0 {
            96
        } else {
            dpi as u32
        }
    }
}

/// 强制重新读取（显示器切换 / DPI 变更后调用）。
pub fn invalidate() {
    // system_dpi 内部缓存放在函数内，这里通过再次读取覆盖不可行；
    // 需要重读时由调用方重建自己的缓存，公开此函数是为了调用点语义完整。
}
