//! 最小范围内联的 Win32 原始声明。
//!
//! 这里刻意只声明用到的函数，避免为了几个 API 把 `windows` crate 的大批 feature
//! 拉进编译。句柄统一用 `isize`，指针用 `*mut core::ffi::c_void`。

#![allow(non_snake_case, non_camel_case_types, dead_code)]

use core::ffi::c_void;

pub const INVALID_HANDLE_VALUE: isize = -1;

// kernel32
pub const TH32CS_SNAPPROCESS: u32 = 0x0000_0002;
pub const ERROR_ALREADY_EXISTS: u32 = 183;
pub const CREATE_NO_WINDOW: u32 = 0x0800_0000;
pub const INFINITE: u32 = 0xFFFF_FFFF;

#[repr(C)]
pub struct PROCESSENTRY32W {
    pub dwSize: u32,
    pub cntUsage: u32,
    pub th32ProcessID: u32,
    pub th32DefaultHeapID: usize,
    pub th32ModuleID: u32,
    pub cntThreads: u32,
    pub th32ParentProcessID: u32,
    pub pcPriClassBase: i32,
    pub dwFlags: u32,
    pub szExeFile: [u16; 260],
}

#[repr(C)]
#[derive(Default)]
pub struct MEMORY_PRIORITY_INFORMATION {
    pub MemoryPriority: u32,
}

#[repr(C)]
#[derive(Default)]
pub struct POINT {
    pub x: i32,
    pub y: i32,
}

#[repr(C)]
#[derive(Default)]
pub struct RECT {
    pub left: i32,
    pub top: i32,
    pub right: i32,
    pub bottom: i32,
}

/// `GetLocalTime` 输出结构（SYSTEMTIME）。
#[repr(C)]
#[derive(Default, Clone, Copy)]
pub struct SYSTEMTIME {
    pub wYear: u16,
    pub wMonth: u16,
    pub wDayOfWeek: u16,
    pub wDay: u16,
    pub wHour: u16,
    pub wMinute: u16,
    pub wSecond: u16,
    pub wMilliseconds: u16,
}

// user32
pub const MB_OK: u32 = 0x0000_0000;
pub const MB_ICONINFORMATION: u32 = 0x0000_0040;
pub const MB_SYSTEMMODAL: u32 = 0x0000_1000;
pub const WM_KEYDOWN: u32 = 0x0100;
pub const WM_KEYUP: u32 = 0x0101;
pub const VK_RETURN: usize = 0x0D;
pub const WM_MOUSEMOVE: u32 = 0x0200;
pub const WM_LBUTTONDOWN: u32 = 0x0201;
pub const WM_LBUTTONUP: u32 = 0x0202;
pub const MK_LBUTTON: usize = 0x0001;
pub const ATTACH_PARENT_PROCESS: u32 = 0xFFFF_FFFF;
pub const LOGPIXELSX: i32 = 88;

pub type WNDENUMPROC = unsafe extern "system" fn(isize, isize) -> i32;

extern "system" {
    // ---- kernel32
    pub fn CreateToolhelp32Snapshot(dwFlags: u32, th32ProcessID: u32) -> isize;
    pub fn Process32FirstW(hSnapshot: isize, lppe: *mut PROCESSENTRY32W) -> i32;
    pub fn Process32NextW(hSnapshot: isize, lppe: *mut PROCESSENTRY32W) -> i32;
    pub fn OpenProcess(dwDesiredAccess: u32, bInheritHandle: i32, dwProcessId: u32) -> isize;
    pub fn CloseHandle(hObject: isize) -> i32;
    pub fn QueryFullProcessImageNameW(
        hProcess: isize,
        dwFlags: u32,
        lpExeName: *mut u16,
        lpdwSize: *mut u32,
    ) -> i32;
    pub fn SetPriorityClass(hProcess: isize, dwPriorityClass: u32) -> i32;
    pub fn SetProcessInformation(
        hProcess: isize,
        ProcessInformationClass: i32,
        ProcessInformation: *mut c_void,
        ProcessInformationSize: u32,
    ) -> i32;
    pub fn CreateMutexW(
        lpMutexAttributes: *mut c_void,
        bInitialOwner: i32,
        lpName: *const u16,
    ) -> isize;
    pub fn GetConsoleWindow() -> isize;
    pub fn GetLastError() -> u32;
    pub fn GetLocalTime(lpSystemTime: *mut SYSTEMTIME);

    // ---- user32
    pub fn EnumWindows(lpEnumFunc: WNDENUMPROC, lParam: isize) -> i32;
    pub fn GetWindowThreadProcessId(hWnd: isize, lpdwProcessId: *mut u32) -> u32;
    pub fn IsWindowVisible(hWnd: isize) -> i32;
    pub fn IsIconic(hWnd: isize) -> i32;
    pub fn GetClassNameW(hWnd: isize, lpClassName: *mut u16, nMaxCount: i32) -> i32;
    pub fn GetClientRect(hWnd: isize, lpRect: *mut RECT) -> i32;
    pub fn GetWindowRect(hWnd: isize, lpRect: *mut RECT) -> i32;
    pub fn PostMessageW(hWnd: isize, Msg: u32, wParam: usize, lParam: isize) -> i32;
    pub fn ClientToScreen(hWnd: isize, lpPoint: *mut POINT) -> i32;
    pub fn AttachConsole(dwProcessId: u32) -> i32;
    pub fn MessageBoxW(hWnd: isize, lpText: *const u16, lpCaption: *const u16, uType: u32) -> i32;
    pub fn GetDpiForSystem() -> u32;
    pub fn GetDC(hWnd: isize) -> isize;
    pub fn ReleaseDC(hWnd: isize, hDC: isize) -> i32;
    pub fn GetSystemMetrics(nIndex: i32) -> i32;

    // ---- gdi32
    pub fn GetDeviceCaps(hdc: isize, nIndex: i32) -> i32;

}

#[link(name = "advapi32")]
extern "system" {
    // ---- advapi32（注册表启动项）
    pub fn RegOpenKeyExW(
        hKey: isize,
        lpSubKey: *const u16,
        ulOptions: u32,
        samDesired: u32,
        phkResult: *mut isize,
    ) -> i32;
    pub fn RegCloseKey(hKey: isize) -> i32;
    pub fn RegQueryValueExW(
        hKey: isize,
        lpValueName: *const u16,
        lpReserved: *mut u32,
        lpType: *mut u32,
        lpData: *mut u8,
        lpcbData: *mut u32,
    ) -> i32;
    pub fn RegSetValueExW(
        hKey: isize,
        lpValueName: *const u16,
        Reserved: u32,
        dwType: u32,
        lpData: *const u8,
        cbData: u32,
    ) -> i32;
    pub fn RegDeleteValueW(hKey: isize, lpValueName: *const u16) -> i32;
    pub fn RegEnumKeyExW(
        hKey: isize,
        dwIndex: u32,
        lpName: *mut u16,
        lpcchName: *mut u32,
        lpReserved: *mut u32,
        lpClass: *mut u16,
        lpcchClass: *mut u32,
        lpftLastWriteTime: *mut c_void,
    ) -> i32;
}

pub const HKEY_CURRENT_USER: isize = 0x8000_0001u32 as isize;
pub const HKEY_LOCAL_MACHINE: isize = 0x8000_0002u32 as isize;
pub const KEY_READ: u32 = 0x0002_0019;
pub const KEY_WRITE: u32 = 0x0002_0006;
pub const REG_SZ: u32 = 1;
pub const ERROR_SUCCESS: i32 = 0;
pub const ERROR_MORE_DATA: i32 = 234;
pub const ERROR_NO_MORE_ITEMS: i32 = 259;

/// UTF-16 零结尾静音（NUL 结尾）缓冲。
pub fn to_wide(s: &str) -> Vec<u16> {
    let mut v: Vec<u16> = s.encode_utf16().collect();
    v.push(0);
    v
}

/// 从定长 UTF-16 缓冲读出有效部分。
pub fn from_wide(buf: &[u16]) -> String {
    let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    String::from_utf16_lossy(&buf[..len])
}
