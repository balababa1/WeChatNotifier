#![allow(non_snake_case)]
//! 底层 Win32 封装：分层窗 + DIB、消息队列转发、注册表、无窗命令执行、SHA256、剪贴板等。

#![allow(dead_code)]

use std::cell::RefCell;
use std::collections::HashSet;
use std::ffi::c_void;
use std::path::{Path, PathBuf};
use std::ptr;
use std::time::{Duration, Instant};

pub use wc_common::wide::{from_wide_buf, to_wide};
use wc_render::Canvas;

pub const HWND_TOPMOST: isize = -1;
pub const HWND_NOTOPMOST: isize = -2;
pub const SWP_NOSIZE: u32 = 0x0001;
pub const SWP_NOMOVE: u32 = 0x0002;
pub const SWP_NOACTIVATE: u32 = 0x0010;
pub const SWP_SHOWWINDOW: u32 = 0x0040;
pub const SWP_HIDEWINDOW: u32 = 0x0080;
pub const SWP_FRAMECHANGED: u32 = 0x0020;

pub const WS_POPUP: u32 = 0x8000_0000;
pub const WS_EX_LAYERED: u32 = 0x0008_0000;
pub const WS_EX_NOACTIVATE: u32 = 0x0800_0000;
pub const WS_EX_TOPMOST: u32 = 0x0000_0008;
pub const WS_EX_TOOLWINDOW: u32 = 0x0000_0080;
pub const GWL_EXSTYLE: i32 = -20;

pub const ULW_ALPHA: u32 = 0x0000_0002;

pub const WM_NULL: u32 = 0x0000;
pub const WM_DESTROY: u32 = 0x0002;
pub const WM_CLOSE: u32 = 0x0010;
pub const WM_TIMER: u32 = 0x0113;
pub const WM_KEYDOWN: u32 = 0x0100;
pub const WM_CHAR: u32 = 0x0102;
pub const WM_LBUTTONDOWN: u32 = 0x0201;
pub const WM_LBUTTONUP: u32 = 0x0202;
pub const WM_LBUTTONDBLCLK: u32 = 0x0203;
pub const WM_MOUSEMOVE: u32 = 0x0200;
pub const WM_ERASEBKGND: u32 = 0x0014;
pub const WM_KILLFOCUS: u32 = 0x0008;
pub const WM_SETFOCUS: u32 = 0x0007;
pub const WM_NCHITTEST: u32 = 0x0084;

pub const VK_ESCAPE: usize = 0x1B;
pub const VK_RETURN: usize = 0x0D;
pub const VK_BACK: usize = 0x08;
pub const VK_TAB: usize = 0x09;
pub const VK_SHIFT: usize = 0x10;
pub const VK_CONTROL: usize = 0x11;
pub const VK_MENU: usize = 0x12;
pub const VK_CAPITAL: usize = 0x14;
pub const VK_SPACE: usize = 0x20;
pub const VK_LEFT: usize = 0x25;
pub const VK_UP: usize = 0x26;
pub const VK_RIGHT: usize = 0x27;
pub const VK_DOWN: usize = 0x28;
pub const VK_HOME: usize = 0x24;
pub const VK_END: usize = 0x23;
pub const VK_PRIOR: usize = 0x21;
pub const VK_NEXT: usize = 0x22;
pub const VK_INSERT: usize = 0x2D;
pub const VK_DELETE: usize = 0x2E;

pub const PM_REMOVE: u32 = 0x0001;
pub const SW_RESTORE: i32 = 9;
pub const SW_SHOW: i32 = 5;
pub const SW_HIDE: i32 = 0;

pub const HKEY_CURRENT_USER: isize = 0x8000_0001u32 as i32 as isize;
pub const HKEY_LOCAL_MACHINE: isize = 0x8000_0002u32 as i32 as isize;
pub const KEY_QUERY_VALUE: u32 = 0x0001;
pub const KEY_SET_VALUE: u32 = 0x0002;
pub const KEY_CREATE_SUB_KEY: u32 = 0x0004;
pub const KEY_ENUMERATE_SUB_KEYS: u32 = 0x0008;
pub const KEY_READ: u32 = KEY_QUERY_VALUE | KEY_ENUMERATE_SUB_KEYS | 0x0010 | 0x0008_0000;
pub const REG_SZ: u32 = 1;
pub const REG_EXPAND_SZ: u32 = 2;

pub const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;
pub const STILL_ACTIVE: u32 = 259;
pub const CREATE_NO_WINDOW: u32 = 0x0800_0000;
pub const DETACHED_PROCESS: u32 = 0x0000_0008;
pub const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
pub const CREATE_UNICODE_ENVIRONMENT: u32 = 0x0000_0400;
pub const STARTF_USESHOWWINDOW: u32 = 0x0000_0001;
pub const STARTF_USESTDHANDLES: u32 = 0x0000_0100;
pub const GENERIC_READ: u32 = 0x8000_0000;
pub const GENERIC_WRITE: u32 = 0x4000_0000;
pub const FILE_SHARE_READ: u32 = 0x1;
pub const FILE_SHARE_WRITE: u32 = 0x2;
pub const OPEN_EXISTING: u32 = 3;
pub const INVALID_HANDLE_VALUE: isize = -1;
pub const FILE_LIST_DIRECTORY: u32 = 0x0001;
pub const FILE_FLAG_BACKUP_SEMANTICS: u32 = 0x0200_0000;
pub const FILE_NOTIFY_CHANGE_FILE_NAME: u32 = 0x0001;
pub const FILE_NOTIFY_CHANGE_DIR_NAME: u32 = 0x0002;
pub const FILE_NOTIFY_CHANGE_LAST_WRITE: u32 = 0x0010;
pub const FILE_NOTIFY_CHANGE_SIZE: u32 = 0x0008;

pub const SND_ASYNC: u32 = 0x0001;
pub const SND_NODEFAULT: u32 = 0x0002;
pub const SND_FILENAME: u32 = 0x20000;

pub const CF_UNICODETEXT: u32 = 13;

pub const DRIVE_FIXED: u32 = 3;

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct POINT {
    pub x: i32,
    pub y: i32,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct RECT {
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct SIZE {
    pub cx: i32,
    pub cy: i32,
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct MSG {
    pub hwnd: isize,
    pub message: u32,
    pub wParam: usize,
    pub lParam: isize,
    pub time: u32,
    pub pt: POINT,
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct BITMAPINFOHEADER {
    pub biSize: u32,
    pub biWidth: i32,
    pub biHeight: i32,
    pub biPlanes: u16,
    pub biBitCount: u16,
    pub biCompression: u32,
    pub biSizeImage: u32,
    pub biXPelsPerMeter: i32,
    pub biYPelsPerMeter: i32,
    pub biClrUsed: u32,
    pub biClrImportant: u32,
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct BITMAPINFO {
    pub bmiHeader: BITMAPINFOHEADER,
    pub bmiColors: [u32; 1],
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct BLENDFUNCTION {
    pub BlendOp: u8,
    pub BlendFlags: u8,
    pub SourceConstantAlpha: u8,
    pub AlphaFormat: u8,
}

#[repr(C)]
pub struct WNDCLASSW {
    pub style: u32,
    pub lpfnWndProc: Option<unsafe extern "system" fn(isize, u32, usize, isize) -> isize>,
    pub cbClsExtra: i32,
    pub cbWndExtra: i32,
    pub hInstance: isize,
    pub hIcon: isize,
    pub hCursor: isize,
    pub hbrBackground: isize,
    pub lpszMenuName: *const u16,
    pub lpszClassName: *const u16,
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct STARTUPINFOW {
    pub cb: u32,
    pub lpReserved: *mut u16,
    pub lpDesktop: *mut u16,
    pub lpTitle: *mut u16,
    pub dwX: u32,
    pub dwY: u32,
    pub dwXSize: u32,
    pub dwYSize: u32,
    pub dwXCountChars: u32,
    pub dwYCountChars: u32,
    pub dwFillAttribute: u32,
    pub dwFlags: u32,
    pub wShowWindow: u16,
    pub cbReserved2: u16,
    pub lpReserved2: *mut u8,
    pub hStdInput: isize,
    pub hStdOutput: isize,
    pub hStdError: isize,
}

impl Default for STARTUPINFOW {
    fn default() -> Self {
        unsafe { std::mem::zeroed() }
    }
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct PROCESS_INFORMATION {
    pub hProcess: isize,
    pub hThread: isize,
    pub dwProcessId: u32,
    pub dwThreadId: u32,
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct FILETIME {
    pub dwLowDateTime: u32,
    pub dwHighDateTime: u32,
}

#[repr(C)]
pub struct OVERLAPPED {
    pub Internal: usize,
    pub InternalHigh: usize,
    pub Offset: u32,
    pub OffsetHigh: u32,
    pub hEvent: isize,
}

#[link(name = "user32")]
extern "system" {
    pub fn RegisterClassW(lpWndClass: *const WNDCLASSW) -> u16;
    pub fn CreateWindowExW(dwExStyle: u32, lpClassName: *const u16, lpWindowName: *const u16, dwStyle: u32, x: i32, y: i32, nWidth: i32, nHeight: i32, hWndParent: isize, hMenu: isize, hInstance: isize, lpParam: *mut c_void) -> isize;
    pub fn DefWindowProcW(hWnd: isize, msg: u32, wParam: usize, lParam: isize) -> isize;
    pub fn DestroyWindow(hWnd: isize) -> i32;
    pub fn IsWindow(hWnd: isize) -> i32;
    pub fn IsWindowVisible(hWnd: isize) -> i32;
    pub fn ShowWindow(hWnd: isize, nCmdShow: i32) -> i32;
    pub fn UpdateWindow(hWnd: isize) -> i32;
    pub fn SetWindowTextW(hWnd: isize, lpString: *const u16) -> i32;
    pub fn GetWindowTextW(hWnd: isize, lpString: *mut u16, nMaxCount: i32) -> i32;
    pub fn SetWindowPos(hWnd: isize, hWndInsertAfter: isize, X: i32, Y: i32, cx: i32, cy: i32, uFlags: u32) -> i32;
    pub fn GetWindowRect(hWnd: isize, lpRect: *mut RECT) -> i32;
    pub fn ScreenToClient(hWnd: isize, lpPoint: *mut POINT) -> i32;
    pub fn ClientToScreen(hWnd: isize, lpPoint: *mut POINT) -> i32;
    pub fn UpdateLayeredWindow(hWnd: isize, hdcDst: isize, pptDst: *const POINT, psize: *const SIZE, hdcSrc: isize, pptSrc: *const POINT, crKey: u32, pblend: *const BLENDFUNCTION, dwFlags: u32) -> i32;
    pub fn GetWindowLongPtrW(hWnd: isize, nIndex: i32) -> isize;
    pub fn SetWindowLongPtrW(hWnd: isize, nIndex: i32, dwNewLong: isize) -> isize;
    pub fn SetWindowLongW(hWnd: isize, nIndex: i32, dwNewLong: i32) -> i32;
    pub fn SetForegroundWindow(hWnd: isize) -> i32;
    pub fn BringWindowToTop(hWnd: isize) -> i32;
    pub fn SetFocus(hWnd: isize) -> isize;
    pub fn GetForegroundWindow() -> isize;
    pub fn GetCursorPos(lpPoint: *mut POINT) -> i32;
    pub fn SetCursorPos(x: i32, y: i32) -> i32;
    pub fn GetDC(hWnd: isize) -> isize;
    pub fn ReleaseDC(hWnd: isize, hDC: isize) -> i32;
    pub fn PeekMessageW(lpMsg: *mut MSG, hWnd: isize, wMsgFilterMin: u32, wMsgFilterMax: u32, wRemoveMsg: u32) -> i32;
    pub fn GetMessageW(lpMsg: *mut MSG, hWnd: isize, wMsgFilterMin: u32, wMsgFilterMax: u32) -> i32;
    pub fn TranslateMessage(lpMsg: *const MSG) -> i32;
    pub fn DispatchMessageW(lpMsg: *const MSG) -> isize;
    pub fn PostMessageW(hWnd: isize, msg: u32, wParam: usize, lParam: isize) -> i32;
    pub fn PostThreadMessageW(idThread: u32, msg: u32, wParam: usize, lParam: isize) -> i32;
    pub fn PostQuitMessage(nExitCode: i32);
    pub fn SetTimer(hWnd: isize, nIDEvent: usize, uElapse: u32, lpTimerFunc: usize) -> usize;
    pub fn KillTimer(hWnd: isize, uIDEvent: usize) -> i32;
    pub fn GetSystemMetrics(nIndex: i32) -> i32;
    pub fn LoadCursorW(hInstance: isize, lpCursorName: *const u16) -> isize;
    pub fn MessageBoxW(hWnd: isize, lpText: *const u16, lpCaption: *const u16, uType: u32) -> i32;
    pub fn AttachThreadInput(idAttach: u32, idAttachTo: u32, fAttach: i32) -> i32;
    pub fn GetWindowThreadProcessId(hWnd: isize, lpdwProcessId: *mut u32) -> u32;
    pub fn OpenClipboard(hWndNewOwner: isize) -> i32;
    pub fn CloseClipboard() -> i32;
    pub fn EmptyClipboard() -> i32;
    pub fn GetClipboardData(uFormat: u32) -> isize;
    pub fn IsClipboardFormatAvailable(format: u32) -> i32;
    pub fn FindWindowW(lpClassName: *const u16, lpWindowName: *const u16) -> isize;
}

#[link(name = "kernel32")]
extern "system" {
    pub fn GetModuleHandleW(lpModuleName: *const u16) -> isize;
    pub fn GetCurrentThreadId() -> u32;
    pub fn GetCurrentProcessId() -> u32;
    pub fn CloseHandle(hObject: isize) -> i32;
    pub fn GetLastError() -> u32;
    pub fn CreateMutexW(lpMutexAttributes: *mut c_void, bInitialOwner: i32, lpName: *const u16) -> isize;
    pub fn OpenProcess(dwDesiredAccess: u32, bInheritHandle: i32, dwProcessId: u32) -> isize;
    pub fn GetExitCodeProcess(hProcess: isize, lpExitCode: *mut u32) -> i32;
    pub fn CreateFileW(lpFileName: *const u16, dwDesiredAccess: u32, dwShareMode: u32, lpSecurityAttributes: *mut c_void, dwCreationDisposition: u32, dwFlagsAndAttributes: u32, hTemplateFile: isize) -> isize;
    pub fn ReadFile(hFile: isize, lpBuffer: *mut c_void, nNumberOfBytesToRead: u32, lpNumberOfBytesRead: *mut u32, lpOverlapped: *mut c_void) -> i32;
    pub fn WriteFile(hFile: isize, lpBuffer: *const c_void, nNumberOfBytesToWrite: u32, lpNumberOfBytesWritten: *mut u32, lpOverlapped: *mut c_void) -> i32;
    pub fn ReadDirectoryChangesW(hDirectory: isize, lpBuffer: *mut c_void, nBufferLength: u32, bWatchSubtree: i32, dwNotifyFilter: u32, lpBytesReturned: *mut u32, lpOverlapped: *mut c_void, lpCompletionRoutine: *mut c_void) -> i32;
    pub fn CancelIoEx(hFile: isize, lpOverlapped: *mut c_void) -> i32;
    pub fn CreateProcessW(lpApplicationName: *const u16, lpCommandLine: *mut u16, lpProcessAttributes: *mut c_void, lpThreadAttributes: *mut c_void, bInheritHandles: i32, dwCreationFlags: u32, lpEnvironment: *mut c_void, lpCurrentDirectory: *const u16, lpStartupInfo: *mut STARTUPINFOW, lpProcessInformation: *mut PROCESS_INFORMATION) -> i32;
    pub fn WaitForSingleObject(hHandle: isize, dwMilliseconds: u32) -> u32;
    pub fn TerminateProcess(hProcess: isize, uExitCode: u32) -> i32;
    pub fn CreatePipe(hReadPipe: *mut isize, hWritePipe: *mut isize, lpPipeAttributes: *mut SECURITY_ATTRIBUTES, nSize: u32) -> i32;
    pub fn PeekNamedPipe(hNamedPipe: isize, lpBuffer: *mut c_void, nBufferSize: u32, lpBytesRead: *mut u32, lpTotalBytesAvail: *mut u32, lpBytesLeftThisMessage: *mut u32) -> i32;
    pub fn GetConsoleWindow() -> isize;
    pub fn AttachConsole(dwProcessId: u32) -> i32;
    pub fn FreeConsole() -> i32;
    pub fn ShowWindowConsole(hWnd: isize, nCmdShow: i32) -> i32;
    pub fn SetConsoleTitleW(lpConsoleTitle: *const u16) -> i32;
    pub fn SetStdHandle(nStdHandle: u32, hHandle: isize) -> i32;
    pub fn GetStdHandle(nStdHandle: u32) -> isize;
    pub fn GetDriveTypeW(lpRootPathName: *const u16) -> u32;
    pub fn GetLogicalDrives() -> u32;
    pub fn QueryFullProcessImageNameW(hProcess: isize, dwFlags: u32, lpExeName: *mut u16, lpdwSize: *mut u32) -> i32;
    pub fn GlobalLock(hMem: isize) -> *mut c_void;
    pub fn GlobalUnlock(hMem: isize) -> i32;
    pub fn MultiByteToWideChar(CodePage: u32, dwFlags: u32, lpMultiByteStr: *const u8, cbMultiByte: i32, lpWideCharStr: *mut u16, cchWideChar: i32) -> i32;
    pub fn SetProcessDPIAware() -> i32;
    pub fn Sleep(dwMilliseconds: u32);
}

#[repr(C)]
pub struct SECURITY_ATTRIBUTES {
    pub nLength: u32,
    pub lpSecurityDescriptor: *mut c_void,
    pub bInheritHandle: i32,
}

#[link(name = "advapi32")]
extern "system" {
    pub fn RegOpenKeyExW(hKey: isize, lpSubKey: *const u16, ulOptions: u32, samDesired: u32, phkResult: *mut isize) -> i32;
    pub fn RegCreateKeyExW(hKey: isize, lpSubKey: *const u16, Reserved: u32, lpClass: *mut u16, dwOptions: u32, samDesired: u32, lpSecurityAttributes: *mut c_void, phkResult: *mut isize, lpdwDisposition: *mut u32) -> i32;
    pub fn RegCloseKey(hKey: isize) -> i32;
    pub fn RegQueryValueExW(hKey: isize, lpValueName: *const u16, lpReserved: *mut u32, lpType: *mut u32, lpData: *mut u8, lpcbData: *mut u32) -> i32;
    pub fn RegSetValueExW(hKey: isize, lpValueName: *const u16, Reserved: u32, dwType: u32, lpData: *const u8, cbData: u32) -> i32;
    pub fn RegDeleteValueW(hKey: isize, lpValueName: *const u16) -> i32;
    pub fn RegEnumValueW(hKey: isize, dwIndex: u32, lpValueName: *mut u16, lpcchValueName: *mut u32, lpReserved: *mut u32, lpType: *mut u32, lpData: *mut u8, lpcbData: *mut u32) -> i32;
}

#[link(name = "gdi32")]
extern "system" {
    pub fn CreateCompatibleDC(hdc: isize) -> isize;
    pub fn DeleteDC(hdc: isize) -> i32;
    pub fn CreateDIBSection(hdc: isize, pbmi: *const BITMAPINFO, usage: u32, ppvBits: *mut *mut c_void, hSection: isize, offset: u32) -> isize;
    pub fn SelectObject(hdc: isize, h: isize) -> isize;
    pub fn DeleteObject(ho: isize) -> i32;
    pub fn GetDeviceCaps(hdc: isize, index: i32) -> i32;
}

#[link(name = "bcrypt")]
extern "system" {
    fn BCryptOpenAlgorithmProvider(phAlgorithm: *mut isize, pszAlgId: *const u16, pszImplementation: *const u16, dwFlags: u32) -> i32;
    fn BCryptCreateHash(hAlgorithm: isize, phHash: *mut isize, pbHashObject: *mut u8, cbHashObject: u32, pbSecret: *mut u8, cbSecret: u32, dwFlags: u32) -> i32;
    fn BCryptHashData(hHash: isize, pbInput: *const u8, cbInput: u32, dwFlags: u32) -> i32;
    fn BCryptFinishHash(hHash: isize, pbOutput: *mut u8, cbOutput: u32, dwFlags: u32) -> i32;
    fn BCryptDestroyHash(hHash: isize) -> i32;
    fn BCryptCloseAlgorithmProvider(hAlgorithm: isize, dwFlags: u32) -> i32;
}

#[link(name = "winmm")]
extern "system" {
    pub fn PlaySoundW(pszSound: *const u16, hmod: isize, fdwSound: u32) -> i32;
    pub fn timeBeginPeriod(uPeriod: u32) -> u32;
}

#[link(name = "shcore")]
extern "system" {
    pub fn SetProcessDpiAwareness(value: i32) -> i32;
}

#[link(name = "shell32")]
extern "system" {
    pub fn ShellExecuteW(hwnd: isize, lpOperation: *const u16, lpFile: *const u16, lpParameters: *const u16, lpDirectory: *const u16, nShowCmd: i32) -> isize;
    pub fn CommandLineToArgvW(lpCmdLine: *const u16, pNumArgs: *mut i32) -> *mut *mut u16;
}

#[link(name = "version")]
extern "system" {
    pub fn GetFileVersionInfoSizeW(lptstrFilename: *const u16, lpdwHandle: *mut u32) -> u32;
    pub fn GetFileVersionInfoW(lptstrFilename: *const u16, dwHandle: u32, dwLen: u32, lpData: *mut u8) -> i32;
    pub fn VerQueryValueW(pBlock: *const c_void, lpSubBlock: *const u16, lplpBuffer: *mut *mut c_void, puLen: *mut u32) -> i32;
}

// ---------------- 窗口事件队列 ----------------

#[derive(Debug, Clone, Copy)]
pub struct WinEvent {
    pub hwnd: isize,
    pub msg: u32,
    pub wparam: usize,
    pub lparam: isize,
}

thread_local! {
    static WND_EVENTS: RefCell<Vec<WinEvent>> = const { RefCell::new(Vec::new()) };
    static DESTROYED: RefCell<HashSet<isize>> = RefCell::new(HashSet::new());
    static CLASS_REGISTERED: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

pub const LAYER_CLASS_NAME: &str = "WeChatNotifierLayeredWin";

unsafe extern "system" fn layered_wndproc(hwnd: isize, msg: u32, wparam: usize, lparam: isize) -> isize {
    match msg {
        WM_CLOSE => {
            unsafe { DestroyWindow(hwnd) };
            return 0;
        }
        WM_DESTROY => {
            DESTROYED.with(|d| d.borrow_mut().insert(hwnd));
            WND_EVENTS.with(|q| q.borrow_mut().push(WinEvent { hwnd, msg, wparam, lparam }));
            return 0;
        }
        WM_ERASEBKGND => return 1,
        WM_LBUTTONDOWN | WM_LBUTTONUP | WM_MOUSEMOVE | WM_KEYDOWN | WM_CHAR | WM_KILLFOCUS | WM_SETFOCUS => {
            WND_EVENTS.with(|q| q.borrow_mut().push(WinEvent { hwnd, msg, wparam, lparam }));
            if msg == WM_LBUTTONDOWN {
                return 0;
            }
            return unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) };
        }
        _ => {}
    }
    unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) }
}

pub fn ensure_window_class() {
    if CLASS_REGISTERED.with(|c| c.get()) {
        return;
    }
    unsafe {
        let hinst = GetModuleHandleW(ptr::null());
        let cur = LoadCursorW(0, 32512usize as *const u16); // IDC_ARROW
        let name = to_wide(LAYER_CLASS_NAME);
        let wc = WNDCLASSW {
            style: 0,
            lpfnWndProc: Some(layered_wndproc),
            cbClsExtra: 0,
            cbWndExtra: 0,
            hInstance: hinst,
            hIcon: 0,
            hCursor: cur,
            hbrBackground: 0,
            lpszMenuName: ptr::null(),
            lpszClassName: name.as_ptr(),
        };
        RegisterClassW(&wc);
    }
    CLASS_REGISTERED.with(|c| c.set(true));
}

pub fn take_window_events() -> Vec<WinEvent> {
    WND_EVENTS.with(|q| std::mem::take(&mut *q.borrow_mut()))
}

// ---------------- 分层窗口 ----------------

pub struct LayeredSurface {
    pub hwnd: isize,
    pub x: i32,
    pub y: i32,
    pub w: i32,
    pub h: i32,
    pub const_alpha: u8,
    pub no_activate: bool,
    pub topmost: bool,
    hdc_mem: isize,
    hbmp: isize,
    old_bmp: isize,
    bits: *mut u8,
    alive: bool,
}

impl LayeredSurface {
    pub fn new(x: i32, y: i32, w: i32, h: i32, no_activate: bool, topmost: bool, title: &str) -> Option<Self> {
        ensure_window_class();
        unsafe {
            let hinst = GetModuleHandleW(ptr::null());
            let cls = to_wide(LAYER_CLASS_NAME);
            let t = to_wide(title);
            let mut ex = WS_EX_LAYERED | WS_EX_TOOLWINDOW;
            if no_activate {
                ex |= WS_EX_NOACTIVATE;
            }
            if topmost {
                ex |= WS_EX_TOPMOST;
            }
            let hwnd = CreateWindowExW(ex, cls.as_ptr(), t.as_ptr(), WS_POPUP, x, y, w, h, 0, 0, hinst, ptr::null_mut());
            if hwnd == 0 || hwnd == -1 {
                return None;
            }
            let screen_dc = GetDC(0);
            let hdc_mem = CreateCompatibleDC(screen_dc);
            if screen_dc != 0 {
                ReleaseDC(0, screen_dc);
            }
            if hdc_mem == 0 {
                DestroyWindow(hwnd);
                return None;
            }
            let mut s = Self {
                hwnd, x, y, w, h, const_alpha: 255, no_activate, topmost,
                hdc_mem, hbmp: 0, old_bmp: 0, bits: ptr::null_mut(), alive: true,
            };
            if !s.alloc_dib(w, h) {
                return None;
            }
            ShowWindow(hwnd, SW_SHOW);
            Some(s)
        }
    }

    fn alloc_dib(&mut self, w: i32, h: i32) -> bool {
        unsafe {
            if self.hbmp != 0 {
                if self.old_bmp != 0 {
                    SelectObject(self.hdc_mem, self.old_bmp);
                    self.old_bmp = 0;
                }
                DeleteObject(self.hbmp);
                self.hbmp = 0;
                self.bits = ptr::null_mut();
            }
            let bmi = BITMAPINFO {
                bmiHeader: BITMAPINFOHEADER {
                    biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                    biWidth: w.max(1),
                    biHeight: -(h.max(1)),
                    biPlanes: 1,
                    biBitCount: 32,
                    biCompression: 0,
                    biSizeImage: (w.max(1) as u32) * (h.max(1) as u32) * 4,
                    biXPelsPerMeter: 0,
                    biYPelsPerMeter: 0,
                    biClrUsed: 0,
                    biClrImportant: 0,
                },
                bmiColors: [0],
            };
            let mut bits: *mut c_void = ptr::null_mut();
            let hbmp = CreateDIBSection(self.hdc_mem, &bmi, 0, &mut bits, 0, 0);
            if hbmp == 0 || bits.is_null() {
                return false;
            }
            self.old_bmp = SelectObject(self.hdc_mem, hbmp);
            self.hbmp = hbmp;
            self.bits = bits as *mut u8;
            self.w = w.max(1);
            self.h = h.max(1);
            true
        }
    }

    pub fn is_alive(&self) -> bool {
        self.alive && unsafe { IsWindow(self.hwnd) != 0 }
    }

    pub fn present(&mut self, canvas: &Canvas, screen_x: i32, screen_y: i32) -> bool {
        if !self.is_alive() {
            return false;
        }
        let cw = canvas.width as i32;
        let ch = canvas.height as i32;
        if cw != self.w || ch != self.h || self.hbmp == 0 {
            if !self.alloc_dib(cw, ch) {
                return false;
            }
        }
        unsafe {
            let n = (self.w as usize) * (self.h as usize);
            for i in 0..n {
                let s = i * 4;
                let a = canvas.data[s + 3] as u32;
                let r = (canvas.data[s] as u32 * a + 127) / 255;
                let g = (canvas.data[s + 1] as u32 * a + 127) / 255;
                let b = (canvas.data[s + 2] as u32 * a + 127) / 255;
                let d = i * 4;
                *self.bits.add(d) = b.min(255) as u8;
                *self.bits.add(d + 1) = g.min(255) as u8;
                *self.bits.add(d + 2) = r.min(255) as u8;
                *self.bits.add(d + 3) = a as u8;
            }
            self.x = screen_x;
            self.y = screen_y;
            let pt_dst = POINT { x: screen_x, y: screen_y };
            let sz = SIZE { cx: self.w, cy: self.h };
            let pt_src = POINT { x: 0, y: 0 };
            let bf = BLENDFUNCTION { BlendOp: 0, BlendFlags: 0, SourceConstantAlpha: self.const_alpha, AlphaFormat: 1 };
            // 对齐原版 _LayeredToast.blit：只走一次 UpdateLayeredWindow 原子提交位置+位图，绝不动 Z 序。
            // （原先每次重绘都调 SetWindowPos(HWND_TOPMOST) 会把面板重新插到置顶带顶端，
            //  导致面板周期性盖到取色窗、截图窗口和新弹窗上面。）
            UpdateLayeredWindow(self.hwnd, 0, &pt_dst, &sz, self.hdc_mem, &pt_src, 0, &bf, ULW_ALPHA) != 0
        }
    }

    pub fn move_to(&mut self, screen_x: i32, screen_y: i32) {
        self.x = screen_x;
        self.y = screen_y;
        if self.is_alive() {
            unsafe {
                // 纯位移：SWP_NOZORDER(0x0004) 保持当前 Z 序，不附带 SWP_SHOWWINDOW 避免重排/重显闪烁。
                SetWindowPos(self.hwnd, 0, screen_x, screen_y, 0, 0, SWP_NOSIZE | SWP_NOACTIVATE | 0x0004);
            }
        }
    }

    pub fn topmost(&mut self, on: bool) {
        self.topmost = on;
        if self.is_alive() {
            unsafe {
                SetWindowPos(self.hwnd, if on { HWND_TOPMOST } else { HWND_NOTOPMOST }, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE);
            }
        }
    }

    pub fn grab_focus(&mut self) {
        if !self.is_alive() {
            return;
        }
        unsafe {
            let ex = GetWindowLongPtrW(self.hwnd, GWL_EXSTYLE);
            if ex & (WS_EX_NOACTIVATE as isize) != 0 {
                SetWindowLongPtrW(self.hwnd, GWL_EXSTYLE, ex & !(WS_EX_NOACTIVATE as isize));
                SetWindowPos(self.hwnd, HWND_TOPMOST, self.x, self.y, self.w, self.h, SWP_FRAMECHANGED);
            }
            ShowWindow(self.hwnd, SW_RESTORE);
            SetForegroundWindow(self.hwnd);
            BringWindowToTop(self.hwnd);
            SetFocus(self.hwnd);
        }
        self.no_activate = false;
    }

    pub fn cursor_rel(&self) -> Option<(i32, i32)> {
        if !self.is_alive() {
            return None;
        }
        unsafe {
            let mut pt = POINT { x: 0, y: 0 };
            if GetCursorPos(&mut pt) == 0 {
                return None;
            }
            if ScreenToClient(self.hwnd, &mut pt) == 0 {
                return None;
            }
            Some((pt.x, pt.y))
        }
    }

    pub fn close(&mut self) {
        if self.alive && unsafe { IsWindow(self.hwnd) != 0 } {
            unsafe { DestroyWindow(self.hwnd) };
        }
        self.alive = false;
    }
}

impl Drop for LayeredSurface {
    fn drop(&mut self) {
        unsafe {
            if self.alive && IsWindow(self.hwnd) != 0 {
                DestroyWindow(self.hwnd);
            }
            if self.hbmp != 0 {
                if self.old_bmp != 0 {
                    SelectObject(self.hdc_mem, self.old_bmp);
                }
                DeleteObject(self.hbmp);
            }
            if self.hdc_mem != 0 {
                DeleteDC(self.hdc_mem);
            }
        }
    }
}

// ---------------- 窗口泵 ----------------

pub fn pump_messages_nonblocking() {
    unsafe {
        let mut msg: MSG = std::mem::zeroed();
        while PeekMessageW(&mut msg, 0, 0, 0, PM_REMOVE) != 0 {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
}

pub fn pump_messages_wait(timeout_ms: u32) {
    unsafe {
        if timeout_ms == 0 {
            pump_messages_nonblocking();
            return;
        }
        let mut msg: MSG = std::mem::zeroed();
        // 限时 GetMessage：用 MsgWaitForMultipleObjects 或 Peek + sleep 更直观。
        let deadline = Instant::now() + Duration::from_millis(timeout_ms as u64);
        loop {
            while PeekMessageW(&mut msg, 0, 0, 0, PM_REMOVE) != 0 {
                if msg.message == 0x0012 {
                    return; // WM_QUIT
                }
                TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
            let rem = deadline.saturating_duration_since(Instant::now()).as_millis();
            if rem == 0 {
                break;
            }
            Sleep((rem as u32).min(8).max(1));
        }
    }
}

// ---------------- 鼠标/键盘 ----------------

pub fn cursor_pos() -> (i32, i32) {
    unsafe {
        let mut p = POINT { x: 0, y: 0 };
        GetCursorPos(&mut p);
        (p.x, p.y)
    }
}

pub fn left_button_down() -> bool {
    extern "system" {
        fn GetAsyncKeyState(vKey: i32) -> i16;
    }
    unsafe { GetAsyncKeyState(0x01) < 0 }
}

pub fn ctrl_down() -> bool {
    extern "system" {
        fn GetAsyncKeyState(vKey: i32) -> i16;
    }
    unsafe { GetAsyncKeyState(VK_CONTROL as i32) < 0 }
}

pub fn shift_down() -> bool {
    extern "system" {
        fn GetAsyncKeyState(vKey: i32) -> i16;
    }
    unsafe { GetAsyncKeyState(VK_SHIFT as i32) < 0 }
}

pub fn screen_size() -> (i32, i32) {
    unsafe { (GetSystemMetrics(0), GetSystemMetrics(1)) }
}

pub fn system_dpi() -> u32 {
    unsafe {
        let hdc = GetDC(0);
        if hdc == 0 {
            return 96;
        }
        let dpi = GetDeviceCaps(hdc, 88);
        ReleaseDC(0, hdc);
        if dpi <= 0 { 96 } else { dpi as u32 }
    }
}

pub fn enable_dpi_awareness() {
    unsafe {
        if SetProcessDpiAwareness(2) == 0 {
            return;
        }
        SetProcessDPIAware();
    }
}

// ---------------- 注册表 ----------------

pub struct RegKey(pub isize);

impl Drop for RegKey {
    fn drop(&mut self) {
        if self.0 != 0 {
            unsafe { RegCloseKey(self.0) };
            self.0 = 0;
        }
    }
}

pub fn reg_open(hive: isize, subkey: &str, access: u32) -> Option<RegKey> {
    let w = to_wide(subkey);
    let mut h = 0isize;
    let rc = unsafe { RegOpenKeyExW(hive, w.as_ptr(), 0, access, &mut h) };
    if rc == 0 && h != 0 { Some(RegKey(h)) } else { None }
}

pub fn reg_create(hive: isize, subkey: &str, access: u32) -> Option<RegKey> {
    let w = to_wide(subkey);
    let mut h = 0isize;
    let mut disp = 0u32;
    let rc = unsafe { RegCreateKeyExW(hive, w.as_ptr(), 0, ptr::null_mut(), 0, access, ptr::null_mut(), &mut h, &mut disp) };
    if rc == 0 && h != 0 { Some(RegKey(h)) } else { None }
}

pub fn reg_query_value(k: &RegKey, name: &str) -> Option<(u32, Vec<u8>)> {
    let wn = to_wide(name);
    let mut ty = 0u32;
    let mut sz = 0u32;
    let rc = unsafe { RegQueryValueExW(k.0, wn.as_ptr(), ptr::null_mut(), &mut ty, ptr::null_mut(), &mut sz) };
    if rc != 0 {
        return None;
    }
    let mut buf = vec![0u8; sz.max(2) as usize];
    let rc = unsafe { RegQueryValueExW(k.0, wn.as_ptr(), ptr::null_mut(), &mut ty, buf.as_mut_ptr(), &mut sz) };
    if rc != 0 {
        return None;
    }
    buf.truncate(sz as usize);
    Some((ty, buf))
}

pub fn reg_query_str(k: &RegKey, name: &str) -> Option<String> {
    let (ty, buf) = reg_query_value(k, name)?;
    if ty == REG_SZ || ty == REG_EXPAND_SZ {
        let u16s: Vec<u16> = buf.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
        Some(from_wide_buf(&u16s))
    } else {
        None
    }
}

pub fn reg_set_str(k: &RegKey, name: &str, val: &str, ty: u32) -> bool {
    let wn = to_wide(name);
    let mut wv = to_wide(val);
    wv.push(0);
    let bytes = unsafe {
        std::slice::from_raw_parts(wv.as_ptr() as *const u8, wv.len() * 2)
    };
    unsafe { RegSetValueExW(k.0, wn.as_ptr(), 0, ty, bytes.as_ptr(), bytes.len() as u32) == 0 }
}

pub fn reg_delete_value(k: &RegKey, name: &str) -> bool {
    let wn = to_wide(name);
    unsafe { RegDeleteValueW(k.0, wn.as_ptr()) == 0 }
}

/// 枚举 Run 键下全部值：`(name, value_as_str, typ)`（仅返回字符串型值，非字符串也原样转 UTF-16 容错）。
pub fn reg_enum_values(k: &RegKey) -> Vec<(String, String, u32, Vec<u8>)> {
    let mut out = Vec::new();
    let mut idx = 0u32;
    loop {
        let mut name_buf = [0u16; 1024];
        let mut name_len = name_buf.len() as u32;
        let mut ty = 0u32;
        let mut data = vec![0u8; 8192];
        let mut data_len = data.len() as u32;
        let rc = unsafe {
            RegEnumValueW(k.0, idx, name_buf.as_mut_ptr(), &mut name_len, ptr::null_mut(), &mut ty, data.as_mut_ptr(), &mut data_len)
        };
        if rc != 0 {
            break;
        }
        let name = from_wide_buf(&name_buf[..name_len.min(name_buf.len() as u32) as usize]);
        data.truncate(data_len.min(8192) as usize);
        let s = if ty == REG_SZ || ty == REG_EXPAND_SZ {
            let u: Vec<u16> = data.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
            from_wide_buf(&u)
        } else {
            String::new()
        };
        out.push((name, s, ty, data));
        idx += 1;
        if idx > 10000 {
            break;
        }
    }
    out
}

pub fn reg_hklm_or_hkcu_run_read(tag: &str, subkey: &str) -> Option<RegKey> {
    let hive = if tag == "HKCU" { HKEY_CURRENT_USER } else { HKEY_LOCAL_MACHINE };
    let _ = subkey;
    reg_open(hive, if tag == "HKCU" { subkey } else { subkey }, KEY_READ)
}

// ---------------- 无窗命令与进程 ----------------

/// MS CommandLineToArgvW 兼容的参数转义。
pub fn quote_arg(arg: &str) -> String {
    if !arg.is_empty() && !arg.chars().any(|c| c == ' ' || c == '\t' || c == '\n' || c == '"') {
        return arg.to_string();
    }
    let mut out = String::from("\"");
    let chars: Vec<char> = arg.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        if chars[i] == '\\' {
            let start = i;
            while i < chars.len() && chars[i] == '\\' {
                i += 1;
            }
            let count = i - start;
            if i == chars.len() {
                // 紧贴闭合引号的尾部反斜杠必须翻倍（list2cmdline 语义）
                for _ in 0..(count * 2) { out.push('\\'); }
            } else if chars[i] == '"' {
                for _ in 0..(count * 2 + 1) { out.push('\\'); }
                out.push('"');
                i += 1;
            } else {
                for _ in 0..count { out.push('\\'); }
            }
        } else if chars[i] == '"' {
            out.push('\\');
            out.push('"');
            i += 1;
        } else {
            out.push(chars[i]);
            i += 1;
        }
    }
    out.push('"');
    out
}

pub fn build_cmdline(exe: &str, args: &[String]) -> String {
    let mut parts = Vec::with_capacity(args.len() + 1);
    parts.push(quote_arg(exe));
    for a in args {
        parts.push(quote_arg(a));
    }
    parts.join(" ")
}

pub fn open_nul_handles() -> (isize, isize) {
    unsafe {
        let wnul = to_wide("NUL");
        let h = CreateFileW(wnul.as_ptr(), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, ptr::null_mut(), OPEN_EXISTING, 0, 0);
        if h == INVALID_HANDLE_VALUE || h == 0 { (0, 0) } else { (h, h) }
    }
}

/// 拉起子进程并立即返回（不等待退出）。返回新进程 PID。
pub fn spawn_process(exe: &str, args: &[String], flags: u32, hidden_window: bool) -> Option<u32> {
    unsafe {
        let (hnul, hnul2) = open_nul_handles();
        let mut si = STARTUPINFOW {
            cb: std::mem::size_of::<STARTUPINFOW>() as u32,
            dwFlags: STARTF_USESHOWWINDOW | STARTF_USESTDHANDLES,
            wShowWindow: if hidden_window { 0 } else { 5 },
            hStdInput: hnul,
            hStdOutput: hnul2,
            hStdError: hnul2,
            ..Default::default()
        };
        let mut pi = PROCESS_INFORMATION::default();
        let cmdline = build_cmdline(exe, args);
        let mut wcmd = to_wide(&cmdline);
        let wexe = to_wide(exe);
        let ok = CreateProcessW(
            wexe.as_ptr(),
            wcmd.as_mut_ptr(),
            ptr::null_mut(),
            ptr::null_mut(),
            1,
            flags | CREATE_UNICODE_ENVIRONMENT,
            ptr::null_mut(),
            ptr::null(),
            &mut si,
            &mut pi,
        );
        if hnul != 0 {
            CloseHandle(hnul);
        }
        if ok == 0 {
            return None;
        }
        if pi.hThread != 0 {
            CloseHandle(pi.hThread);
        }
        let pid = pi.dwProcessId;
        if pi.hProcess != 0 {
            CloseHandle(pi.hProcess);
        }
        Some(pid)
    }
}

/// 执行命令并捕获 stdout（GBK/ANSI 或 UTF-8 原始字节），带墙钟超时。
pub fn run_capture(exe: &str, args: &[String], timeout_ms: u32, _decode_ansi: bool) -> (Option<u32>, Vec<u8>) {
    unsafe {
        let mut sa = SECURITY_ATTRIBUTES {
            nLength: std::mem::size_of::<SECURITY_ATTRIBUTES>() as u32,
            lpSecurityDescriptor: ptr::null_mut(),
            bInheritHandle: 1,
        };
        let mut r_pipe = 0isize;
        let mut w_pipe = 0isize;
        if CreatePipe(&mut r_pipe, &mut w_pipe, &mut sa, 0) == 0 {
            return (None, Vec::new());
        }
        // 确保读端不被子进程继承
        extern "system" { fn SetHandleInformation(hObject: isize, dwMask: u32, dwFlags: u32) -> i32; }
        SetHandleInformation(r_pipe, 1, 0);

        let mut si = STARTUPINFOW {
            cb: std::mem::size_of::<STARTUPINFOW>() as u32,
            dwFlags: STARTF_USESHOWWINDOW | STARTF_USESTDHANDLES,
            wShowWindow: 0,
            hStdInput: r_pipe,
            hStdOutput: w_pipe,
            hStdError: w_pipe,
            ..Default::default()
        };
        // stdin 用 NUL 避免子进程等待管道 EOF
        let wnul = to_wide("NUL");
        let hnul = CreateFileW(wnul.as_ptr(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, ptr::null_mut(), OPEN_EXISTING, 0, 0);
        if hnul != 0 && hnul != INVALID_HANDLE_VALUE {
            si.hStdInput = hnul;
        }

        let mut pi = PROCESS_INFORMATION::default();
        let mut wcmd = to_wide(&build_cmdline(exe, args));
        let wexe = to_wide(exe);
        let ok = CreateProcessW(wexe.as_ptr(), wcmd.as_mut_ptr(), ptr::null_mut(), ptr::null_mut(), 1, CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT, ptr::null_mut(), ptr::null(), &mut si, &mut pi);
        CloseHandle(w_pipe);
        if hnul != 0 && hnul != INVALID_HANDLE_VALUE {
            CloseHandle(hnul);
        }
        if ok == 0 {
            CloseHandle(r_pipe);
            return (None, Vec::new());
        }

        let mut out = Vec::new();
        let start = Instant::now();
        let mut exited = false;
        loop {
            let mut avail = 0u32;
            while PeekNamedPipe(r_pipe, ptr::null_mut(), 0, ptr::null_mut(), &mut avail, ptr::null_mut()) != 0 && avail > 0 {
                let to_read = avail.min(65536);
                let mut buf = vec![0u8; to_read as usize];
                let mut got = 0u32;
                if ReadFile(r_pipe, buf.as_mut_ptr() as *mut c_void, to_read, &mut got, ptr::null_mut()) == 0 || got == 0 {
                    break;
                }
                buf.truncate(got as usize);
                out.extend_from_slice(&buf);
            }
            let wr = WaitForSingleObject(pi.hProcess, 10);
            if wr == 0 {
                exited = true;
                // 收尾读剩余数据
                loop {
                    let mut avail2 = 0u32;
                    if PeekNamedPipe(r_pipe, ptr::null_mut(), 0, ptr::null_mut(), &mut avail2, ptr::null_mut()) == 0 || avail2 == 0 {
                        break;
                    }
                    let mut buf = vec![0u8; avail2.min(65536) as usize];
                    let mut got = 0u32;
                    if ReadFile(r_pipe, buf.as_mut_ptr() as *mut c_void, avail2.min(65536), &mut got, ptr::null_mut()) == 0 || got == 0 {
                        break;
                    }
                    buf.truncate(got as usize);
                    out.extend_from_slice(&buf);
                    if got < avail2 { break; }
                }
                break;
            }
            if start.elapsed().as_millis() as u32 > timeout_ms {
                TerminateProcess(pi.hProcess, 1);
                WaitForSingleObject(pi.hProcess, 500);
                break;
            }
        }
        let mut code = 0u32;
        if exited {
            GetExitCodeProcess(pi.hProcess, &mut code);
        }
        CloseHandle(pi.hProcess);
        CloseHandle(pi.hThread);
        CloseHandle(r_pipe);
        let _ = &mut out;
        (if exited { Some(code) } else { None }, out)
    }
}

pub fn run_hidden_status(exe: &str, args: &[String], timeout_ms: u32) -> Option<u32> {
    let (code, _) = run_capture(exe, args, timeout_ms, false);
    code
}

pub fn decode_ansi(bytes: &[u8]) -> String {
    if bytes.is_empty() {
        return String::new();
    }
    // 先尝试 UTF-8（含 BOM）
    if bytes.starts_with(&[0xEF, 0xBB, 0xBF]) {
        return String::from_utf8_lossy(&bytes[3..]).into_owned();
    }
    if let Ok(s) = std::str::from_utf8(bytes) {
        if !s.contains('\u{FFFD}') {
            return s.to_string();
        }
    }
    unsafe {
        let n = MultiByteToWideChar(936, 0, bytes.as_ptr(), bytes.len() as i32, ptr::null_mut(), 0);
        if n > 0 {
            let mut w = vec![0u16; n as usize];
            MultiByteToWideChar(936, 0, bytes.as_ptr(), bytes.len() as i32, w.as_mut_ptr(), n);
            return from_wide_buf(&w);
        }
    }
    String::from_utf8_lossy(bytes).into_owned()
}

pub fn schtasks_exe() -> String {
    let sysroot = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".into());
    format!(r"{sysroot}\System32\schtasks.exe")
}

// ---------------- 进程与互斥体 ----------------

pub fn pid_alive(pid: u32) -> bool {
    if pid == 0 {
        return false;
    }
    unsafe {
        let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if h == 0 {
            return false;
        }
        let mut code = 0u32;
        let ok = GetExitCodeProcess(h, &mut code);
        CloseHandle(h);
        ok != 0 && code == STILL_ACTIVE
    }
}

pub fn pid_exe_path(pid: u32) -> Option<PathBuf> {
    unsafe {
        let h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if h == 0 {
            return None;
        }
        let mut buf = vec![0u16; 32768];
        let mut len = buf.len() as u32;
        let ok = QueryFullProcessImageNameW(h, 0, buf.as_mut_ptr(), &mut len);
        CloseHandle(h);
        if ok == 0 || len == 0 {
            return None;
        }
        buf.truncate(len as usize);
        Some(PathBuf::from(from_wide_buf(&buf)))
    }
}

pub fn create_mutex(name: &str) -> (isize, bool) {
    unsafe {
        let wn = to_wide(name);
        let h = CreateMutexW(ptr::null_mut(), 0, wn.as_ptr());
        let already = GetLastError() == 183;
        (h, already)
    }
}

pub fn wechat_pid_of(hwnd: isize) -> u32 {
    if hwnd == 0 {
        return 0;
    }
    unsafe {
        let mut pid = 0u32;
        GetWindowThreadProcessId(hwnd, &mut pid);
        pid
    }
}

// ---------------- SHA256 ----------------

pub struct Sha256 {
    h_alg: isize,
    h_hash: isize,
}

impl Sha256 {
    pub fn new() -> Option<Self> {
        unsafe {
            let mut h_alg = 0isize;
            let alg = to_wide("SHA256");
            if BCryptOpenAlgorithmProvider(&mut h_alg, alg.as_ptr(), ptr::null(), 0) != 0 {
                return None;
            }
            let mut h_hash = 0isize;
            if BCryptCreateHash(h_alg, &mut h_hash, ptr::null_mut(), 0, ptr::null_mut(), 0, 0) != 0 {
                BCryptCloseAlgorithmProvider(h_alg, 0);
                return None;
            }
            Some(Self { h_alg, h_hash })
        }
    }

    pub fn update(&mut self, data: &[u8]) {
        if data.is_empty() {
            return;
        }
        unsafe {
            BCryptHashData(self.h_hash, data.as_ptr(), data.len().min(u32::MAX as usize) as u32, 0);
        }
    }

    pub fn finish_hex(self) -> String {
        unsafe {
            let mut out = [0u8; 32];
            BCryptFinishHash(self.h_hash, out.as_mut_ptr(), 32, 0);
            BCryptDestroyHash(self.h_hash);
            BCryptCloseAlgorithmProvider(self.h_alg, 0);
            out.iter().map(|b| format!("{b:02x}")).collect()
        }
    }
}

// ---------------- 其他小工具 ----------------

pub fn play_sound_file(path: &Path) {
    if !path.is_file() {
        return;
    }
    let wp = to_wide(&path.to_string_lossy());
    unsafe {
        PlaySoundW(wp.as_ptr(), 0, SND_FILENAME | SND_ASYNC | SND_NODEFAULT);
    }
}

pub fn shell_open(path_or_url: &str) -> bool {
    unsafe {
        let op = to_wide("open");
        let target = to_wide(path_or_url);
        let r = ShellExecuteW(0, op.as_ptr(), target.as_ptr(), ptr::null(), ptr::null(), 5);
        if r > 32 {
            return true;
        }
    }
    let args = vec!["/c".to_string(), "start".to_string(), "".to_string(), path_or_url.to_string()];
    spawn_process("cmd.exe", &args, CREATE_NO_WINDOW, true).is_some()
}

pub fn open_dir(path: &str) -> bool {
    let mut p = PathBuf::from(path);
    if !p.is_dir() {
        if let Some(parent) = p.parent() {
            if !parent.as_os_str().is_empty() {
                p = parent.to_path_buf();
            }
        }
    }
    let s = p.to_string_lossy().into_owned();
    unsafe {
        let op = to_wide("open");
        let target = to_wide(&s);
        let r = ShellExecuteW(0, op.as_ptr(), target.as_ptr(), ptr::null(), ptr::null(), 5);
        if r > 32 {
            return true;
        }
    }
    spawn_process("explorer.exe", &[s], CREATE_NO_WINDOW, false).is_some()
}

pub fn clipboard_text() -> Option<String> {
    unsafe {
        if IsClipboardFormatAvailable(CF_UNICODETEXT) == 0 {
            return None;
        }
        if OpenClipboard(0) == 0 {
            return None;
        }
        let h = GetClipboardData(CF_UNICODETEXT);
        if h == 0 {
            CloseClipboard();
            return None;
        }
        let ptr = GlobalLock(h) as *const u16;
        if ptr.is_null() {
            CloseClipboard();
            return None;
        }
        let mut len = 0usize;
        while len < 65536 && *ptr.add(len) != 0 {
            len += 1;
        }
        let s = String::from_utf16_lossy(std::slice::from_raw_parts(ptr, len));
        GlobalUnlock(h);
        CloseClipboard();
        Some(s)
    }
}

pub fn read_exe_version_info(exe: &Path) -> Option<(u32, u32, u32, u32)> {
    unsafe {
        let w = to_wide(&exe.to_string_lossy());
        let mut handle = 0u32;
        let size = GetFileVersionInfoSizeW(w.as_ptr(), &mut handle);
        if size == 0 {
            return None;
        }
        let mut buf = vec![0u8; size as usize];
        if GetFileVersionInfoW(w.as_ptr(), 0, size, buf.as_mut_ptr()) == 0 {
            return None;
        }
        let sub = to_wide(r"\");
        let mut out_ptr: *mut c_void = ptr::null_mut();
        let mut out_len = 0u32;
        if VerQueryValueW(buf.as_ptr() as *const c_void, sub.as_ptr(), &mut out_ptr, &mut out_len) == 0 || out_ptr.is_null() {
            return None;
        }
        // VS_FIXEDFILEINFO: dwSignature(4), dwStrucVersion(4), dwFileVersionMS(4), dwFileVersionLS(4)
        let ms = u32::from_le_bytes([
            *out_ptr.cast::<u8>().add(8),
            *out_ptr.cast::<u8>().add(9),
            *out_ptr.cast::<u8>().add(10),
            *out_ptr.cast::<u8>().add(11),
        ]);
        let ls = u32::from_le_bytes([
            *out_ptr.cast::<u8>().add(12),
            *out_ptr.cast::<u8>().add(13),
            *out_ptr.cast::<u8>().add(14),
            *out_ptr.cast::<u8>().add(15),
        ]);
        Some((ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF))
    }
}

pub fn attach_parent_console() -> bool {
    unsafe {
        if GetConsoleWindow() != 0 {
            return true;
        }
        if AttachConsole(0xFFFF_FFFF) == 0 {
            return false;
        }
        // 把 CONOUT$ 重定向到标准输出/错误，printf 与 WriteFile 均可见
        let wcon = to_wide("CONOUT$");
        let h = CreateFileW(wcon.as_ptr(), GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, ptr::null_mut(), OPEN_EXISTING, 0, 0);
        if h != 0 && h != INVALID_HANDLE_VALUE {
            SetStdHandle(0xFFFF_FFF5, h); // STD_OUTPUT_HANDLE = -11
            SetStdHandle(0xFFFF_FFF4, h); // STD_ERROR_HANDLE = -12
        }
        true
    }
}

pub fn write_stdout(text: &str) {
    use std::io::Write;
    let mut so = std::io::stdout();
    let _ = so.write_all(text.as_bytes());
    let _ = so.flush();
}

pub fn now_unix() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

pub fn path_norm_low(p: &Path) -> String {
    let s = p.to_string_lossy().replace('/', "\\");
    s.trim_end_matches('\\').to_lowercase()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn present_and_move_do_not_steal_zorder() {
        #[link(name = "user32")]
        extern "system" {
            fn GetWindow(hwnd: *mut c_void, ucmd: u32) -> *mut c_void;
        }
        const GW_HWNDPREV: u32 = 3;
        fn above(a: isize, b: isize) -> bool {
            // 沿 Z 序向更高处走，能在抵达顶端前找到 b 即表示 b 在 a 上方。
            unsafe {
                let mut cur = GetWindow(a as *mut c_void, GW_HWNDPREV);
                for _ in 0..200 {
                    if cur.is_null() { return false; }
                    if cur as isize == b { return true; }
                    cur = GetWindow(cur, GW_HWNDPREV);
                }
                false
            }
        }

        pump_messages_nonblocking();
        let mut s1 = LayeredSurface::new(0, 0, 60, 40, true, true, "WCNTestZ1").unwrap();
        let mut s2 = LayeredSurface::new(0, 0, 60, 40, true, true, "WCNTestZ2").unwrap();
        let img = Canvas::new(60, 40);
        s1.present(&img, 0, 0);
        s2.present(&img, 0, 0);
        s2.topmost(true); // 模拟后创建的弹窗/取色窗在 s1 上方
        assert!(above(s1.hwnd, s2.hwnd), "s2 must start above s1");

        // s1 连续重绘与移动后，s2 必须仍在 s1 上方（不被抢置顶）
        for _ in 0..5 {
            assert!(s1.present(&img, 10, 20));
            s1.move_to(15, 25);
        }
        assert!(above(s1.hwnd, s2.hwnd), "present/move_to must not raise s1 above s2");

        // 显式 topmost(true) 时才允许把 s1 提到 s2 上方
        s1.topmost(true);
        assert!(above(s2.hwnd, s1.hwnd), "explicit topmost(true) should raise s1 above s2");

        s1.close();
        s2.close();
    }

    #[test]
    fn quote_arg_roundtrips_via_command_line_to_argv() {
        let cases = vec![
            r#""C:\Program Files\WeChatNotifier\WeChatNotifier.exe" --background"#.to_string(),
            r#"C:\a\b\c.exe"#.to_string(),
            "plain".to_string(),
            "ends with slash\\".to_string(),
            r#"has "quote" inside"#.to_string(),
        ];
        for c in &cases {
            let cmdline = build_cmdline("prog.exe", std::slice::from_ref(c));
            let w = to_wide(&cmdline);
            let mut n = 0i32;
            unsafe {
                let argv = CommandLineToArgvW(w.as_ptr(), &mut n);
                assert_eq!(n, 2, "cmdline: {cmdline}");
                let got = from_wide_buf({
                    let p = *argv.add(1);
                    let mut len = 0;
                    while *p.add(len) != 0 { len += 1; }
                    std::slice::from_raw_parts(p, len)
                });
                assert_eq!(&got, c, "roundtrip failed for {c:?} via {cmdline}");
                // LocalFree 不必要在测试高频调用，进程内一次性测试退出即回收；用 GlobalFree 亦可
            }
        }
    }

    #[test]
    fn sha256_known_vector() {
        let mut h = Sha256::new().unwrap();
        h.update(b"abc");
        assert_eq!(h.finish_hex(), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    }

    #[test]
    fn decode_gbk_text() {
        // "中文" 的 GBK 编码 D6 D0 CE C4
        assert_eq!(decode_ansi(&[0xD6, 0xD0, 0xCE, 0xC4]), "中文");
    }
}
