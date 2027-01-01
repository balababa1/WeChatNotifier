//! 进程相关：枚举、镜像路径、单实例互斥体、启动微信、优先级修复。

use crate::consts::*;
use crate::raw::{self, to_wide};
use std::path::Path;

/// 枚举全部进程 pid（`EnumProcesses` 的 Toolhelp 替代，无需 psapi）。
pub fn list_pids() -> Vec<u32> {
    let mut out = Vec::new();
    unsafe {
        let snap = raw::CreateToolhelp32Snapshot(raw::TH32CS_SNAPPROCESS, 0);
        if snap == raw::INVALID_HANDLE_VALUE || snap == 0 {
            return out;
        }
        let mut pe: raw::PROCESSENTRY32W = std::mem::zeroed();
        pe.dwSize = std::mem::size_of::<raw::PROCESSENTRY32W>() as u32;
        let mut ok = raw::Process32FirstW(snap, &mut pe) != 0;
        while ok {
            if pe.th32ProcessID != 0 {
                out.push(pe.th32ProcessID);
            }
            pe.dwSize = std::mem::size_of::<raw::PROCESSENTRY32W>() as u32;
            ok = raw::Process32NextW(snap, &mut pe) != 0;
        }
        raw::CloseHandle(snap);
    }
    out
}

/// 进程完整镜像路径；权限不足或进程已退出返回 `None`。
pub fn image_path(pid: u32) -> Option<String> {
    unsafe {
        let h = raw::OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if h == 0 {
            return None;
        }
        let mut buf = vec![0u16; MAX_PATH_LONG];
        let mut size = MAX_PATH_LONG as u32;
        let ok = raw::QueryFullProcessImageNameW(h, 0, buf.as_mut_ptr(), &mut size);
        raw::CloseHandle(h);
        if ok == 0 || size == 0 {
            return None;
        }
        Some(String::from_utf16_lossy(&buf[..size as usize]))
    }
}

pub fn exe_name_lower(pid: u32) -> Option<String> {
    image_path(pid).and_then(|p| {
        Path::new(&p)
            .file_name()
            .map(|n| n.to_string_lossy().to_ascii_lowercase())
    })
}

/// 当前所有微信进程（按名字过滤），升序。
pub fn weixin_pids() -> Vec<u32> {
    let mut v: Vec<u32> = list_pids()
        .into_iter()
        .filter(|&pid| {
            exe_name_lower(pid)
                .map(|n| WEIXIN_NAMES.contains(&n.as_str()))
                .unwrap_or(false)
        })
        .collect();
    v.sort_unstable();
    v
}

pub fn is_weixin_pid(pid: u32) -> bool {
    exe_name_lower(pid)
        .map(|n| WEIXIN_NAMES.contains(&n.as_str()))
        .unwrap_or(false)
}

/// 已运行微信的可执行文件路径（取第一个微信进程）。
pub fn running_weixin_path() -> Option<String> {
    for pid in weixin_pids() {
        if let Some(p) = image_path(pid) {
            return Some(p);
        }
    }
    None
}

/// 把刚拉起的进程提回 `NORMAL_PRIORITY_CLASS`。
///
/// 计划任务已显式写 `<Priority>5`，正常不会降级；这里只兜「拉起那一刻被外部工具
/// 或电量策略调低」的情况。只操作传入的这一个主进程句柄，不遍历 `Weixin.exe`——
/// 微信给渲染子进程设 `BelowNormal` 是它自己的调度策略，不能动。
pub fn force_normal_priority(pid: u32) -> bool {
    unsafe {
        let h = raw::OpenProcess(PROCESS_SET_INFORMATION, 0, pid);
        if h == 0 {
            return false;
        }
        let ok = raw::SetPriorityClass(h, NORMAL_PRIORITY_CLASS) != 0;
        raw::CloseHandle(h);
        ok
    }
}

/// 内存优先级设回「正常」。进程重启即失效，所以只在拉起微信这一条路上设一次。
pub fn set_memory_priority(pid: u32, priority: u32) -> bool {
    unsafe {
        let h = raw::OpenProcess(
            PROCESS_SET_INFORMATION | PROCESS_QUERY_LIMITED_INFORMATION,
            0,
            pid,
        );
        if h == 0 {
            return false;
        }
        let mut info = raw::MEMORY_PRIORITY_INFORMATION {
            MemoryPriority: priority,
        };
        let ok = raw::SetProcessInformation(
            h,
            PROCESS_MEMORY_PRIORITY_INFORMATION,
            &mut info as *mut _ as *mut core::ffi::c_void,
            std::mem::size_of::<raw::MEMORY_PRIORITY_INFORMATION>() as u32,
        ) != 0;
        raw::CloseHandle(h);
        ok
    }
}

/// 拉起微信后延迟一次把内存优先级设回正常，只设一次、不复查、不轮询。
///
/// `Popen` 返回的 pid 一般不用于判断归属：先校验它仍是微信进程，若不是（微信启动器
/// 自我重启换了 pid），回落到当前唯一的 `weixin.exe` 实例。
pub fn deferred_memory_priority(pid: u32, delay: f64) {
    std::thread::Builder::new()
        .name("wx-mem-priority".into())
        .spawn(move || {
            std::thread::sleep(std::time::Duration::from_secs_f64(delay.max(0.0)));
            let mut target = pid;
            if !is_weixin_pid(target) {
                target = weixin_pids().first().copied().unwrap_or(0);
            }
            if target != 0 {
                set_memory_priority(target, MEMORY_PRIORITY_NORMAL);
            }
        })
        .ok();
}

/// 启动微信。工作目录设为 exe 所在目录，不继承任何控制台。
pub fn launch_weixin(exe: &str) -> bool {
    if exe.is_empty() || !Path::new(exe).is_file() {
        return false;
    }
    use std::os::windows::process::CommandExt;
    let dir = Path::new(exe).parent().map(|p| p.to_path_buf());
    let mut cmd = std::process::Command::new(exe);
    cmd.stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .creation_flags(raw::CREATE_NO_WINDOW);
    if let Some(d) = dir {
        cmd.current_dir(d);
    }
    match cmd.spawn() {
        Ok(child) => {
            let pid = child.id();
            force_normal_priority(pid); // 失败无所谓，任务级 Priority 才是主线
            deferred_memory_priority(pid, MEMORY_PRIORITY_DELAY);
            true
        }
        Err(_) => false,
    }
}

/// 同一时刻只允许一个实例执行点击，避免重复触发。
///
/// 互斥体句柄故意不关闭：进程退出时由系统回收，Python 原版同样持有到进程结束。
pub fn acquire_single_instance() -> bool {
    use std::sync::atomic::{AtomicBool, AtomicIsize, Ordering};
    static MUTEX_HANDLE: AtomicIsize = AtomicIsize::new(0);
    static ACQUIRED: AtomicBool = AtomicBool::new(true);
    static INIT: std::sync::Once = std::sync::Once::new();
    unsafe {
        INIT.call_once(|| {
            let name = to_wide(r"Local\WeChatAutoLogin.SingleInstance");
            let h = raw::CreateMutexW(std::ptr::null_mut(), 0, name.as_ptr());
            if h == 0 {
                return; // 建不出来就放行，与原版一致
            }
            if raw::GetLastError() == raw::ERROR_ALREADY_EXISTS {
                ACQUIRED.store(false, Ordering::SeqCst);
                return;
            }
            MUTEX_HANDLE.store(h, Ordering::SeqCst);
        });
        ACQUIRED.load(Ordering::SeqCst)
    }
}
