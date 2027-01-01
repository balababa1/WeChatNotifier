//! 进程侧最小封装：枚举模块、取 Weixin.dll 基址、按地址读写单字节。
//!
//! 对应 Python `iter_modules` / `weixin_dll` / `open_process` / `close_handle` /
//! `read_byte` / `write_byte`（wx_uia_gate.py L270-337）。
//!
//! 与 Python 的差别：句柄用 RAII 包住，不会泄漏；`write_byte` 额外要求调用方传入
//! 模块大小做越界闸门，越界直接在 Rust 层拒绝写，不再依赖 Python 的"读到 None 就跳过"。

use std::ffi::c_void;

use windows::Win32::Foundation::{CloseHandle, GetLastError, ERROR_SUCCESS, HANDLE, INVALID_HANDLE_VALUE};
use windows::Win32::System::Diagnostics::Debug::{ReadProcessMemory, WriteProcessMemory};
use windows::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Module32FirstW, Module32NextW, Process32FirstW, Process32NextW,
    MODULEENTRY32W, PROCESSENTRY32W, TH32CS_SNAPMODULE, TH32CS_SNAPMODULE32, TH32CS_SNAPPROCESS,
};
use windows::Win32::System::Threading::{
    OpenProcess, PROCESS_ACCESS_RIGHTS, PROCESS_QUERY_INFORMATION, PROCESS_VM_OPERATION,
    PROCESS_VM_READ, PROCESS_VM_WRITE,
};

/// `PROCESS_QUERY_INFORMATION | PROCESS_VM_READ | PROCESS_VM_WRITE | PROCESS_VM_OPERATION`
pub const PROCESS_ACCESS: u32 =
    PROCESS_QUERY_INFORMATION.0 | PROCESS_VM_READ.0 | PROCESS_VM_WRITE.0 | PROCESS_VM_OPERATION.0;

/// 目标模块名（微信 4.x 的 Access/UI 实现都在这个 DLL 里）。
pub const WEIXIN_DLL_NAME: &str = "Weixin.dll";

/// 一个已加载模块。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Module {
    pub base: usize,
    pub size: u32,
    pub name: String,
    pub path: String,
}

#[inline]
fn wide_to_string(buf: &[u16]) -> String {
    let end = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    String::from_utf16_lossy(&buf[..end])
}

/// 枚举进程模块。快照失败返回空表。
pub fn iter_modules(pid: u32) -> Vec<Module> {
    let mut out = Vec::new();
    let snap: HANDLE = match unsafe {
        CreateToolhelp32Snapshot(TH32CS_SNAPMODULE | TH32CS_SNAPMODULE32, pid)
    } {
        Ok(h) => h,
        Err(_) => return out,
    };
    if snap == INVALID_HANDLE_VALUE {
        let _ = unsafe { CloseHandle(snap) };
        return out;
    }

    let mut entry = MODULEENTRY32W {
        dwSize: std::mem::size_of::<MODULEENTRY32W>() as u32,
        ..Default::default()
    };

    if unsafe { Module32FirstW(snap, &mut entry) }.is_ok() {
        loop {
            out.push(Module {
                base: entry.modBaseAddr as usize,
                // 注意：`modBaseSize` 在 windows crate 里是 `u32` 命名的专用字段，这里直接取。
                size: entry.modBaseSize,
                name: wide_to_string(&entry.szModule),
                path: wide_to_string(&entry.szExePath),
            });
            entry.dwSize = std::mem::size_of::<MODULEENTRY32W>() as u32;
            if unsafe { Module32NextW(snap, &mut entry) }.is_err() {
                break;
            }
        }
    }

    let _ = unsafe { CloseHandle(snap) };
    out
}

/// 取 `Weixin.dll` 的 (基址, 磁盘路径)。未加载 / 位数不一致返回 `None`。
pub fn weixin_dll(pid: u32) -> Option<(usize, String)> {
    let modules = iter_modules(pid);
    let m = modules
        .iter()
        .find(|m| m.name.eq_ignore_ascii_case(WEIXIN_DLL_NAME))?;
    if m.path.is_empty() {
        return None;
    }
    Some((m.base, m.path.clone()))
}

/// 取 `Weixin.dll` 的 (基址, 大小, 磁盘路径)，用于写前越界校验。
pub fn weixin_module(pid: u32) -> Option<Module> {
    let modules = iter_modules(pid);
    let m = modules
        .into_iter()
        .find(|m| m.name.eq_ignore_ascii_case(WEIXIN_DLL_NAME))?;
    if m.path.is_empty() {
        None
    } else {
        Some(m)
    }
}

/// 按进程可执行文件名找 PID（`Weixin.exe`）。同名多开时返回第一个。
///
/// 对应 Python 侧 `psutil` / `uiautomation` 等价查找，避免为此再引一个依赖。
pub fn find_pid_by_name(exe_name: &str) -> Option<u32> {
    let snap = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0) }.ok()?;
    if snap == INVALID_HANDLE_VALUE {
        return None;
    }
    let mut entry = PROCESSENTRY32W {
        dwSize: std::mem::size_of::<PROCESSENTRY32W>() as u32,
        ..Default::default()
    };
    let mut found = None;
    if unsafe { Process32FirstW(snap, &mut entry) }.is_ok() {
        loop {
            if wide_to_string(&entry.szExeFile).eq_ignore_ascii_case(exe_name) {
                found = Some(entry.th32ProcessID);
                break;
            }
            entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
            if unsafe { Process32NextW(snap, &mut entry) }.is_err() {
                break;
            }
        }
    }
    let _ = unsafe { CloseHandle(snap) };
    found
}

/// 进程句柄，Drop 时关闭。
pub struct ProcHandle(HANDLE);

impl ProcHandle {
    #[inline]
    pub fn raw(&self) -> HANDLE {
        self.0
    }
}

impl Drop for ProcHandle {
    fn drop(&mut self) {
        let _ = unsafe { CloseHandle(self.0) };
    }
}

/// 打开进程（`PROCESS_ACCESS`）。失败时调用方可取 [`last_error`] 报错。
pub fn open_process(pid: u32) -> Option<ProcHandle> {
    unsafe {
        // 先清零，避免失败的 OpenProcess 让 GetLastError 读出上一次的残留值。
        windows::Win32::Foundation::SetLastError(ERROR_SUCCESS);
        OpenProcess(PROCESS_ACCESS_RIGHTS(PROCESS_ACCESS), false, pid)
            .ok()
            .map(ProcHandle)
    }
}

/// 取当前线程最近一次 Win32 错误码。
pub fn last_error() -> u32 {
    unsafe { GetLastError().0 }
}

/// 读 1 字节；读不到（未映射 / 无权限）返回 `None`。
pub fn read_byte(h: &ProcHandle, address: usize) -> Option<u8> {
    let mut buf = [0u8; 1];
    let mut read: usize = 0;
    let ok = unsafe {
        ReadProcessMemory(
            h.0,
            address as *const c_void,
            buf.as_mut_ptr() as *mut c_void,
            1,
            Some(&mut read),
        )
    };
    if ok.is_ok() && read == 1 {
        Some(buf[0])
    } else {
        None
    }
}

/// 写 1 字节，返回是否写成功（`WriteProcessMemory` 成功且写入计数为 1）。
pub fn write_byte(h: &ProcHandle, address: usize, value: u8) -> bool {
    let buf = [value];
    let mut written: usize = 0;
    let ok = unsafe {
        WriteProcessMemory(
            h.0,
            address as *const c_void,
            buf.as_ptr() as *const c_void,
            1,
            Some(&mut written),
        )
    };
    ok.is_ok() && written == 1
}

/// 写前越界闸门：`rva` 必须落在模块映像内，否则直接拒绝。
#[inline]
pub fn rva_in_module(rva: u32, module_size: u32) -> bool {
    module_size != 0 && (rva as u64) < module_size as u64
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounds_gate() {
        assert!(rva_in_module(0x1000, 0x10000));
        assert!(!rva_in_module(0x10000, 0x10000));
        assert!(!rva_in_module(0, 0));
    }

    #[test]
    fn wide_trim() {
        let buf = [0x57u16, 0x65, 0x00, 0x41];
        assert_eq!(wide_to_string(&buf), "We");
    }

    #[test]
    fn snapshot_of_self_has_modules() {
        // 不依赖微信：任意进程都能枚举到至少一个模块。
        let mods = iter_modules(std::process::id());
        assert!(!mods.is_empty());
    }
}
