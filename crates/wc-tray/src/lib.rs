//! wc-tray —— 模块 5：系统托盘与隐藏消息窗口。
//!
//! 对应原 Python 版 `wechat_notifier.py` L11306-11555 的 `_TrayIcon`：
//! `_loop` L11341、`_load_icon` L11403、`_add_icon` L11440、`_sync` L11471、
//! `_wndproc` L11490、`_show_menu` L11520。
//!
//! Rust 版行为对齐要点：
//! - 自建隐藏窗口 + `WM_TRAYICON`(0x0415) 回调，不用 Shell 的 balloon；
//! - 注册 `TaskbarCreated` 广播消息，explorer 重启后自动重新添加图标；
//! - `NIM_ADD` 失败时退化为 `NIM_MODIFY`，避免重启竞态；
//! - 右键菜单三项：打开面板 / 隐藏或显示 / 退出，`TPM_RETURNCMD` 取值后自行处理。
//!
//! 与 Python 版的差异（有意为之）：
//! - 不再用 `ctypes` 手工定义结构体，直接用 `windows` crate 的绑定；
//! - 线程用 `std::thread`，命令走 `mpsc`，不再依赖互斥体 + 定时轮询；
//! - 图标加载失败时退到系统默认图标，并给出 WARN 日志（原版静默）。

use std::cell::RefCell;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicIsize, Ordering};
use std::sync::mpsc::{channel, Receiver, Sender};
use std::sync::Arc;
use std::thread::JoinHandle;

use windows::core::PCWSTR;
use windows::Win32::Foundation::{
    GetLastError, SetLastError, HINSTANCE, HWND, LPARAM, LRESULT, POINT, WPARAM,
};
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
use windows::Win32::UI::Shell::{
    Shell_NotifyIconW, NIF_ICON, NIF_MESSAGE, NIF_TIP, NIM_ADD, NIM_DELETE, NIM_MODIFY,
    NOTIFYICONDATAW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    AppendMenuW, CreatePopupMenu, CreateWindowExW, DefWindowProcW, DestroyIcon, DestroyWindow,
    DispatchMessageW, GetCursorPos, GetSystemMetrics, LoadIconW, LoadImageW, MsgWaitForMultipleObjects,
    PeekMessageW, PostMessageW, PostQuitMessage, RegisterClassExW, RegisterWindowMessageW,
    SetForegroundWindow,
    TrackPopupMenu, TranslateMessage, UnregisterClassW, HICON, IDC_ARROW, IDI_APPLICATION,
    IMAGE_ICON, LR_LOADFROMFILE, MF_SEPARATOR, MF_STRING, MSG, PM_REMOVE, QS_ALLINPUT, SM_CXSMICON,
    TPM_NONOTIFY, TPM_RETURNCMD, TPM_RIGHTBUTTON, WM_CONTEXTMENU, WM_DESTROY, WM_LBUTTONDBLCLK,
    WM_QUIT, WM_RBUTTONUP, WNDCLASSEXW, WINDOW_EX_STYLE, WINDOW_STYLE,
};

use wc_common::{log_debug, log_error, log_info, log_warn, wide};

/// 托盘回调消息号：`WM_APP + 0x15`，与原 Python 版一致（0x0415）。
pub const WM_TRAYICON: u32 = 0x0400 + 21;

pub const ID_TRAY_OPEN: u32 = 1;
pub const ID_TRAY_HIDE: u32 = 2;
pub const ID_TRAY_EXIT: u32 = 3;

const TRAY_WIN_CLASS: &str = "WeChatNotifierTrayWnd";
const TRAY_WIN_TITLE: &str = "WeChatNotifier";
const TRAY_UID: u32 = 1;

/// 托盘上报给上层的事件。
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TrayEvent {
    /// 双击托盘图标，请求打开面板。
    OpenPanel,
    /// 通过菜单切换了隐藏状态，参数是新的 `hide_tray` 值。
    HiddenChanged(bool),
    /// 菜单点了退出。
    Exit,
}

/// 托盘初始化参数。
#[derive(Debug, Clone)]
pub struct TrayConfig {
    pub icon: Option<PathBuf>,
    pub tooltip: String,
    pub hidden: bool,
    pub label_open: String,
    pub label_hide: String,
    pub label_show: String,
    pub label_exit: String,
}

impl Default for TrayConfig {
    fn default() -> Self {
        Self {
            icon: None,
            tooltip: "WeChatNotifier".to_string(),
            hidden: false,
            label_open: "打开 WeChatNotifier".to_string(),
            label_hide: "隐藏托盘图标".to_string(),
            label_show: "隐藏托盘图标".to_string(),
            label_exit: "退出 WeChatNotifier".to_string(),
        }
    }
}

enum Cmd {
    SetHidden(bool),
    Stop,
}

thread_local! {
    static CTX: RefCell<Option<TrayCtx>> = const { RefCell::new(None) };
}

struct TrayCtx {
    hwnd: HWND,
    hicon: HICON,
    hidden: bool,
    icon_visible: bool,
    icon_visible_shared: Arc<std::sync::atomic::AtomicBool>,
    tooltip: [u16; 128],
    evt_tx: Sender<TrayEvent>,
    label_open: String,
    label_hide: String,
    label_exit: String,
    taskbar_created: u32,
}

impl TrayCtx {
    fn build_nid(&self) -> NOTIFYICONDATAW {
        NOTIFYICONDATAW {
            cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: self.hwnd,
            uID: TRAY_UID,
            uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP,
            uCallbackMessage: WM_TRAYICON,
            hIcon: self.hicon,
            szTip: self.tooltip,
            ..Default::default()
        }
    }

    fn add_icon(&mut self) {
        let nid = self.build_nid();
        unsafe { SetLastError(windows::Win32::Foundation::WIN32_ERROR(0)) };
        let ok = unsafe { Shell_NotifyIconW(NIM_ADD, &nid) }.as_bool();
        let err_add = unsafe { GetLastError() }.0;
        let ok = if ok {
            true
        } else {
            // explorer 重启时序里 NIM_ADD 可能失败，退化走 NIM_MODIFY。
            unsafe { SetLastError(windows::Win32::Foundation::WIN32_ERROR(0)) };
            let ok2 = unsafe { Shell_NotifyIconW(NIM_MODIFY, &nid) }.as_bool();
            let err_mod = unsafe { GetLastError() }.0;
            if !ok2 {
                log_warn!(
                    "托盘图标添加失败（NIM_ADD / NIM_MODIFY 均失败）cbSize={} hwnd={:?} hIcon={:?} uid={} flags={} errAdd={} errMod={}",
                    nid.cbSize,
                    nid.hWnd,
                    nid.hIcon.0,
                    nid.uID,
                    nid.uFlags.0,
                    err_add,
                    err_mod
                );
            }
            ok2
        };
        self.icon_visible = ok;
        self.icon_visible_shared.store(ok, Ordering::Release);
    }

    fn remove_icon(&mut self) {
        if !self.icon_visible {
            return;
        }
        let mut nid = self.build_nid();
        nid.uFlags = NIF_MESSAGE;
        let ok = unsafe { Shell_NotifyIconW(NIM_DELETE, &nid) }.as_bool();
        if !ok {
            log_debug!("托盘图标删除返回失败（通常可忽略）");
        }
        self.icon_visible = false;
        self.icon_visible_shared.store(false, Ordering::Release);
    }

    fn sync(&mut self) {
        match (self.hidden, self.icon_visible) {
            (true, true) => self.remove_icon(),
            (false, false) => self.add_icon(),
            _ => {}
        }
    }

    fn set_hidden(&mut self, hidden: bool) {
        if self.hidden == hidden {
            return;
        }
        self.hidden = hidden;
        self.sync();
        let _ = self.evt_tx.send(TrayEvent::HiddenChanged(hidden));
    }

    fn show_menu(&mut self) {
        let menu = match unsafe { CreatePopupMenu() } {
            Ok(m) => m,
            Err(e) => {
                log_warn!("创建托盘菜单失败: {}", e);
                return;
            }
        };
        // 原版菜单文案固定为「隐藏托盘图标」（图标隐藏后菜单本就不可点）。
        let w_open = wide::to_wide(&self.label_open);
        let w_hide = wide::to_wide(&self.label_hide);
        let w_exit = wide::to_wide(&self.label_exit);
        unsafe {
            let _ = AppendMenuW(menu, MF_STRING, ID_TRAY_OPEN as usize, PCWSTR(w_open.as_ptr()));
            let _ = AppendMenuW(menu, MF_STRING, ID_TRAY_HIDE as usize, PCWSTR(w_hide.as_ptr()));
            let _ = AppendMenuW(menu, MF_SEPARATOR, 0, PCWSTR::null());
            let _ = AppendMenuW(menu, MF_STRING, ID_TRAY_EXIT as usize, PCWSTR(w_exit.as_ptr()));
        }

        let mut pt = POINT::default();
        if unsafe { GetCursorPos(&mut pt) }.is_err() {
            pt = POINT { x: 0, y: 0 };
        }
        // 弹菜单前必须置前景，否则点空白处不消失。
        let _ = unsafe { SetForegroundWindow(self.hwnd) };
        let cmd = unsafe {
            TrackPopupMenu(
                menu,
                TPM_RETURNCMD | TPM_RIGHTBUTTON | TPM_NONOTIFY,
                pt.x,
                pt.y,
                None,
                self.hwnd,
                None,
            )
        };
        // 官方推荐的收尾动作，确保菜单正确关闭。
        let _ = unsafe { PostMessageW(Some(self.hwnd), 0 /* WM_NULL */, WPARAM(0), LPARAM(0)) };
        let _ = unsafe { windows::Win32::UI::WindowsAndMessaging::DestroyMenu(menu) };

        match cmd.0 as u32 {
            ID_TRAY_OPEN => {
                log_debug!("托盘菜单：打开面板");
                let _ = self.evt_tx.send(TrayEvent::OpenPanel);
            }
            ID_TRAY_HIDE => {
                log_debug!("托盘菜单：切换隐藏状态");
                self.set_hidden(!self.hidden);
            }
            ID_TRAY_EXIT => {
                log_info!("托盘菜单：退出");
                let _ = self.evt_tx.send(TrayEvent::Exit);
            }
            _ => {}
        }
    }

    fn on_message(&mut self, hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> Option<LRESULT> {
        if self.taskbar_created != 0 && msg == self.taskbar_created {
            log_info!("收到 TaskbarCreated，重新添加托盘图标");
            self.icon_visible = false;
            self.icon_visible_shared.store(false, Ordering::Release);
            self.sync();
            return Some(LRESULT(0));
        }
        match msg {
            WM_TRAYICON => {
                let ev = (lparam.0 as u32) & 0xFFFF;
                match ev {
                    WM_RBUTTONUP | WM_CONTEXTMENU => self.show_menu(),
                    // 原版仅双击打开面板；单击 WM_LBUTTONUP 不触发，
                    // 否则一次双击会先触发 UP 再触发 DBLCLK 导致开两次。
                    m => {
                        if let Some(ev) = tray_click_event(m) {
                            let _ = self.evt_tx.send(ev);
                        }
                    }
                }
                Some(LRESULT(0))
            }
            WM_DESTROY => {
                self.remove_icon();
                // 没有这句消息循环不会退出，进程会挂成僵尸。
                unsafe { PostQuitMessage(0) };
                Some(LRESULT(0))
            }
            _ => {
                let _ = (hwnd, wparam);
                None
            }
        }
    }
}

/// 托盘左键消息分流：仅双击打开面板（单击留给双击序列自然消化）。
fn tray_click_event(mouse_msg: u32) -> Option<TrayEvent> {
    (mouse_msg == WM_LBUTTONDBLCLK).then_some(TrayEvent::OpenPanel)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_labels_match_python_menu() {
        let cfg = TrayConfig::default();
        assert_eq!(cfg.label_open, "打开 WeChatNotifier");
        assert_eq!(cfg.label_hide, "隐藏托盘图标");
        assert_eq!(cfg.label_exit, "退出 WeChatNotifier");
        assert_eq!(WM_TRAYICON, 0x0415);
    }

    #[test]
    fn single_click_does_not_open_panel_and_double_click_does() {
        assert_eq!(tray_click_event(0x0202), None); // WM_LBUTTONUP
        assert_eq!(tray_click_event(WM_LBUTTONDBLCLK), Some(TrayEvent::OpenPanel));
    }
}

unsafe extern "system" fn tray_wndproc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    let handled = CTX.with(|cell| match cell.try_borrow_mut() {
        Ok(mut guard) => guard
            .as_mut()
            .and_then(|ctx| ctx.on_message(hwnd, msg, wparam, lparam)),
        Err(_) => None,
    });
    match handled {
        Some(lr) => lr,
        None => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
    }
}

fn load_tray_icon(path: Option<&Path>) -> HICON {
    let cx = unsafe { GetSystemMetrics(SM_CXSMICON) };
    let cx = if cx > 0 { cx } else { 16 };
    if let Some(p) = path {
        if p.is_file() {
            let w = wide::to_wide(&p.to_string_lossy());
            match unsafe {
                LoadImageW(None, PCWSTR(w.as_ptr()), IMAGE_ICON, cx, cx, LR_LOADFROMFILE)
            } {
                Ok(h) if !h.0.is_null() => return HICON(h.0),
                Ok(_) => log_warn!("托盘图标加载返回空句柄: {}", p.display()),
                Err(e) => log_warn!("托盘图标加载失败({}): {}", p.display(), e),
            }
        } else {
            log_debug!("托盘图标文件不存在: {}", p.display());
        }
    }
    // 兜底：系统默认应用图标，保证托盘不会空着。
    match unsafe { LoadIconW(None, IDI_APPLICATION) } {
        Ok(h) => {
            log_info!("托盘图标：系统默认图标 hIcon={:?}", h.0);
            h
        }
        Err(e) => {
            log_error!("连系统默认图标都加载失败: {}", e);
            HICON::default()
        }
    }
}

/// 托盘实例句柄。Drop 时会通知线程退出。
pub struct TrayIcon {
    cmd_tx: Sender<Cmd>,
    join: Option<JoinHandle<()>>,
    hwnd: Arc<AtomicIsize>,
    hidden: bool,
    icon_visible: Arc<std::sync::atomic::AtomicBool>,
}

impl TrayIcon {
    /// 启动托盘线程，返回句柄与事件接收端。
    pub fn start(cfg: TrayConfig) -> std::io::Result<(Self, Receiver<TrayEvent>)> {
        let (cmd_tx, cmd_rx) = channel::<Cmd>();
        let (evt_tx, evt_rx) = channel::<TrayEvent>();
        let hwnd_slot = Arc::new(AtomicIsize::new(0));
        let slot = Arc::clone(&hwnd_slot);
        let vis_slot = Arc::new(std::sync::atomic::AtomicBool::new(false));
        let vis2 = Arc::clone(&vis_slot);
        let hidden = cfg.hidden;

        let join = std::thread::Builder::new()
            .name("tray".to_string())
            .spawn(move || run_tray(cfg, cmd_rx, evt_tx, slot, vis2))?;

        // 等窗口创建完成（最多 2s），保证调用方拿到 hwnd 就能用。
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(2);
        while hwnd_slot.load(Ordering::Acquire) == 0 && std::time::Instant::now() < deadline {
            std::thread::sleep(std::time::Duration::from_millis(5));
        }

        Ok((
            Self {
                cmd_tx,
                join: Some(join),
                hwnd: hwnd_slot,
                hidden,
                icon_visible: vis_slot,
            },
            evt_rx,
        ))
    }

    /// 原生窗口句柄（0 表示尚未就绪或已销毁）。
    pub fn hwnd(&self) -> isize {
        self.hwnd.load(Ordering::Acquire)
    }

    pub fn hidden(&self) -> bool {
        self.hidden
    }

    /// 托盘图标当前是否真实存在于 Shell 通知区（NIM_ADD 成功且未删除）。
    pub fn icon_visible(&self) -> bool {
        self.icon_visible.load(Ordering::Acquire)
    }

    /// 请求切换隐藏状态（异步，最终以 `TrayEvent::HiddenChanged` 为准）。
    pub fn set_hidden(&self, hidden: bool) {
        let _ = self.cmd_tx.send(Cmd::SetHidden(hidden));
    }

    /// 主动停止并等待托盘线程退出。
    pub fn stop(&mut self) {
        let _ = self.cmd_tx.send(Cmd::Stop);
        if let Some(handle) = self.join.take() {
            let _ = handle.join();
        }
        self.icon_visible.store(false, Ordering::Release);
    }
}

impl Drop for TrayIcon {
    fn drop(&mut self) {
        self.stop();
    }
}

fn run_tray(
    cfg: TrayConfig,
    cmd_rx: Receiver<Cmd>,
    evt_tx: Sender<TrayEvent>,
    hwnd_slot: Arc<AtomicIsize>,
    icon_visible_slot: Arc<std::sync::atomic::AtomicBool>,
) {
    let hicon = load_tray_icon(cfg.icon.as_deref());
    let hinst = unsafe { GetModuleHandleW(None) }
        .map(|h| HINSTANCE(h.0))
        .unwrap_or_default();

    let class_name = wide::to_wide(TRAY_WIN_CLASS);
    let title = wide::to_wide(TRAY_WIN_TITLE);

    let wc = WNDCLASSEXW {
        cbSize: std::mem::size_of::<WNDCLASSEXW>() as u32,
        style: Default::default(),
        lpfnWndProc: Some(tray_wndproc),
        cbClsExtra: 0,
        cbWndExtra: 0,
        hInstance: hinst,
        hIcon: hicon,
        hCursor: unsafe { windows::Win32::UI::WindowsAndMessaging::LoadCursorW(None, IDC_ARROW) }
            .unwrap_or_default(),
        hbrBackground: Default::default(),
        lpszMenuName: PCWSTR::null(),
        lpszClassName: PCWSTR(class_name.as_ptr()),
        hIconSm: hicon,
    };
    // 已注册过（同进程二次启动）时返回 0，不算错误。
    unsafe { RegisterClassExW(&wc) };

    let hwnd = match unsafe {
        CreateWindowExW(
            WINDOW_EX_STYLE(0),
            PCWSTR(class_name.as_ptr()),
            PCWSTR(title.as_ptr()),
            WINDOW_STYLE(0),
            0,
            0,
            0,
            0,
            None,
            None,
            Some(hinst),
            None,
        )
    } {
        Ok(h) if !h.0.is_null() => h,
        Ok(_) => {
            log_error!("托盘消息窗口创建返回空句柄");
            return;
        }
        Err(e) => {
            log_error!("托盘消息窗口创建失败: {}", e);
            if !hicon.0.is_null() {
                let _ = unsafe { DestroyIcon(hicon) };
            }
            return;
        }
    };
    hwnd_slot.store(hwnd.0 as isize, Ordering::Release);

    let taskbar_created = {
        let w = wide::to_wide("TaskbarCreated");
        unsafe { RegisterWindowMessageW(PCWSTR(w.as_ptr())) }
    };

    let mut tooltip = [0u16; 128];
    wide::write_wide_fixed(&mut tooltip, &cfg.tooltip);

    let ctx = TrayCtx {
        hwnd,
        hicon,
        hidden: cfg.hidden,
        icon_visible: false,
        icon_visible_shared: icon_visible_slot,
        tooltip,
        evt_tx,
        label_open: cfg.label_open,
        label_hide: cfg.label_hide,
        label_exit: cfg.label_exit,
        taskbar_created,
    };
    CTX.with(|cell| *cell.borrow_mut() = Some(ctx));

    if cfg.hidden {
        log_info!("托盘图标以隐藏状态启动（hide_tray=true）");
    } else {
        CTX.with(|cell| {
            if let Some(c) = cell.borrow_mut().as_mut() {
                c.add_icon();
            }
        });
    }
    log_info!("托盘已就绪 hwnd=0x{:X}", hwnd.0 as usize);

    let mut stop = false;
    while !stop {
        // 1) 抽干命令
        loop {
            match cmd_rx.try_recv() {
                Ok(Cmd::SetHidden(h)) => {
                    CTX.with(|cell| {
                        if let Some(c) = cell.borrow_mut().as_mut() {
                            c.set_hidden(h);
                        }
                    });
                }
                Ok(Cmd::Stop) => {
                    stop = true;
                    break;
                }
                Err(std::sync::mpsc::TryRecvError::Empty) => break,
                Err(std::sync::mpsc::TryRecvError::Disconnected) => {
                    stop = true;
                    break;
                }
            }
        }
        if stop {
            break;
        }

        // 2) 派发消息
        let mut msg = MSG::default();
        while unsafe { PeekMessageW(&mut msg, None, 0, 0, PM_REMOVE) }.as_bool() {
            if msg.message == WM_QUIT {
                stop = true;
                break;
            }
            unsafe {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }

        // 3) 同步图标状态 + 等到有输入或 500ms 超时
        CTX.with(|cell| {
            if let Some(c) = cell.borrow_mut().as_mut() {
                c.sync();
            }
        });
        unsafe { MsgWaitForMultipleObjects(None, false, 500, QS_ALLINPUT) };
    }

    CTX.with(|cell| {
        if let Some(mut c) = cell.borrow_mut().take() {
            c.remove_icon();
            if !c.hicon.0.is_null() {
                let _ = unsafe { DestroyIcon(c.hicon) };
            }
        }
    });
    let _ = unsafe { DestroyWindow(hwnd) };
    let _ = unsafe { UnregisterClassW(PCWSTR(class_name.as_ptr()), Some(hinst)) };
    hwnd_slot.store(0, Ordering::Release);
    log_info!("托盘线程已退出");
}
