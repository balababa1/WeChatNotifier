//! 路径解析：程序目录、配置文件、旧版遗留目录、微信可执行文件定位。

use crate::consts::{APP_NAME, EXE_CANDIDATES, WEIXIN_NAMES};
use crate::raw::{self, from_wide, to_wide};
use std::path::{Path, PathBuf};

/// 程序所在目录（原版 `base_dir()` 的 frozen 分支）。
///
/// 优先 `<exe>\   _internal\wxlogin`（PyInstaller 目录包布局），否则 exe 同级。
/// Rust 单文件后前者基本不存在，但保留兼容，方便把老目录包原地升级。
pub fn base_dir() -> PathBuf {
    let exe = self_exe_path();
    let dir = Path::new(&exe)
        .parent()
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| PathBuf::from("."));
    let nested = dir.join("_internal").join("wxlogin");
    if nested.is_dir() {
        nested
    } else {
        dir
    }
}

pub fn self_exe_path() -> String {
    std::env::current_exe()
        .map(|p| p.to_string_lossy().to_string())
        .unwrap_or_default()
}

pub fn config_path() -> PathBuf {
    base_dir().join("config.ini")
}

pub fn runtime_log_path() -> PathBuf {
    base_dir().join("runtime.log")
}

/// 旧版把程序本体复制到 `%LOCALAPPDATA%\WeChatAutoLogin`，迁移时清掉这份残留。
pub fn legacy_dir() -> PathBuf {
    let base = std::env::var("LOCALAPPDATA").unwrap_or_else(|_| {
        let home = std::env::var("USERPROFILE").unwrap_or_default();
        format!("{home}\\AppData\\Local")
    });
    Path::new(&base).join(APP_NAME)
}

fn env_dir(key: &str) -> Option<PathBuf> {
    std::env::var(key).ok().filter(|v| !v.is_empty()).map(PathBuf::from)
}

fn probe_reg_path(hive: isize, subkey: &str, value: &str) -> Option<String> {
    let sub = to_wide(subkey);
    let mut hkey: isize = 0;
    unsafe {
        if raw::RegOpenKeyExW(hive, sub.as_ptr(), 0, raw::KEY_READ, &mut hkey) != raw::ERROR_SUCCESS {
            return None;
        }
    }
    let val = to_wide(value);
    let mut data = vec![0u8; 4096];
    let mut len = data.len() as u32;
    let mut ty: u32 = 0;
    let rc = unsafe {
        raw::RegQueryValueExW(
            hkey,
            val.as_ptr(),
            std::ptr::null_mut(),
            &mut ty,
            data.as_mut_ptr(),
            &mut len,
        )
    };
    unsafe {
        raw::RegCloseKey(hkey);
    }
    if rc != raw::ERROR_SUCCESS || ty != raw::REG_SZ || len < 2 {
        return None;
    }
    let units = (len as usize) / 2;
    let chars: Vec<u16> = (0..units)
        .map(|i| u16::from_le_bytes([data[i * 2], data[i * 2 + 1]]))
        .collect();
    let s = from_wide(&chars).trim().to_string();
    if s.is_empty() {
        None
    } else {
        Some(s)
    }
}

/// 从 `.lnk` 里捞出可执行文件路径（快捷方式内路径以 UTF-16 明文存放）。
fn lnk_targets(path: &Path) -> Vec<String> {
    let Ok(bytes) = std::fs::read(path) else {
        return Vec::new();
    };
    let units: Vec<u16> = bytes
        .chunks_exact(2)
        .map(|c| u16::from_le_bytes([c[0], c[1]]))
        .collect();
    let text = String::from_utf16_lossy(&units);
    let lower = text.to_ascii_lowercase();
    let mut out = Vec::new();
    for name in WEIXIN_NAMES {
        let mut from = 0usize;
        while let Some(pos) = lower[from..].find(name) {
            let end = from + pos + name.len();
            // 往前回溯到盘符起点，得到完整路径。
            let head = &text[..end];
            if let Some(start) = head.rfind(|c: char| c == '\u{0}' || c == '\u{ffff}' || c == '\n') {
                let candidate = head[start + 1..].trim().to_string();
                if candidate.len() > 8 && Path::new(&candidate).is_file() {
                    out.push(candidate);
                }
            }
            from = end;
            if from >= lower.len() {
                break;
            }
        }
    }
    out
}

fn scan_shortcut_dirs(candidates: &mut Vec<String>) {
    let mut dirs: Vec<PathBuf> = Vec::new();
    if let Some(p) = env_dir("APPDATA") {
        dirs.push(p.join(r"Microsoft\Windows\Start Menu\Programs"));
        dirs.push(p.join(r"Microsoft\Windows\Start Menu\Programs\Startup"));
    }
    if let Some(p) = env_dir("PUBLIC") {
        dirs.push(p.join("Desktop"));
    }
    if let Some(p) = env_dir("USERPROFILE") {
        dirs.push(p.join("Desktop"));
    }
    for dir in dirs {
        collect_lnk(&dir, candidates, 0);
    }
}

fn collect_lnk(dir: &Path, candidates: &mut Vec<String>, depth: u32) {
    if depth > 3 {
        return;
    }
    let Ok(rd) = std::fs::read_dir(dir) else {
        return;
    };
    for entry in rd.flatten() {
        let p = entry.path();
        if p.is_dir() {
            collect_lnk(&p, candidates, depth + 1);
        } else if p
            .extension()
            .map(|e| e.eq_ignore_ascii_case("lnk"))
            .unwrap_or(false)
        {
            candidates.extend(lnk_targets(&p));
        }
    }
}

/// 定位微信可执行文件。顺序：配置文件 → 运行中进程 → App Paths → 常见安装目录 → 快捷方式。
pub fn resolve_weixin_exe(configured: &str) -> Option<String> {
    // 对齐 Python `_accept`：支持带引号的 exe 路径，或直接填微信安装目录。
    let cand = configured.trim().trim_matches('"').trim();
    if !cand.is_empty() {
        let p = Path::new(cand);
        if cand.to_ascii_lowercase().ends_with(".exe") && p.is_file() {
            return Some(p.to_string_lossy().replace('/', "\\"));
        }
        if p.is_dir() {
            for name in EXE_CANDIDATES {
                let full = p.join(name);
                if full.is_file() {
                    return Some(full.to_string_lossy().replace('/', "\\"));
                }
            }
        }
    }
    if let Some(p) = crate::proc::running_weixin_path() {
        set_configured_path(&p);
        return Some(p);
    }

    let mut candidates: Vec<String> = Vec::new();

    for name in EXE_CANDIDATES {
        for hive in [raw::HKEY_CURRENT_USER, raw::HKEY_LOCAL_MACHINE] {
            for sub in [
                format!(r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}"),
                format!(r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\App Paths\{name}"),
            ] {
                if let Some(v) = probe_reg_path(hive, &sub, "") {
                    candidates.push(v);
                }
            }
        }
    }

    for hive in [raw::HKEY_CURRENT_USER, raw::HKEY_LOCAL_MACHINE] {
        for sub in [
            r"SOFTWARE\Tencent\WeChat",
            r"SOFTWARE\WOW6432Node\Tencent\WeChat",
            r"SOFTWARE\Tencent\Weixin",
            r"SOFTWARE\WOW6432Node\Tencent\Weixin",
        ] {
            for value in ["InstallPath", "InstallDir", "FileSavePath"] {
                if let Some(v) = probe_reg_path(hive, sub, value) {
                    candidates.push(v);
                }
            }
        }
    }

    for env_key in ["ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"] {
        if let Some(base) = env_dir(env_key) {
            for tail in [
                r"Tencent\Weixin\Weixin.exe",
                r"Tencent\WeChat\WeChat.exe",
                r"Tencent\Weixin\WeChat.exe",
            ] {
                candidates.push(base.join(tail).to_string_lossy().to_string());
            }
        }
    }
    for env_key in ["LOCALAPPDATA", "APPDATA"] {
        if let Some(base) = env_dir(env_key) {
            for tail in [
                r"Tencent\Weixin\Weixin.exe",
                r"Tencent\WeChat\WeChat.exe",
            ] {
                candidates.push(base.join(tail).to_string_lossy().to_string());
            }
        }
    }
    for drive in ['C', 'D', 'E', 'F'] {
        candidates.push(format!(r"{drive}:\Program Files\Tencent\Weixin\Weixin.exe"));
        candidates.push(format!(r"{drive}:\Program Files (x86)\Tencent\WeChat\WeChat.exe"));
    }

    scan_shortcut_dirs(&mut candidates);

    for c in candidates {
        let p = Path::new(c.trim_matches('"'));
        if p.is_file() {
            let hit = p.to_string_lossy().to_string();
            set_configured_path(&hit);
            return Some(hit);
        }
    }
    None
}

/// 探测到路径后回写配置文件，下次启动可直接命中。
pub fn set_configured_path(exe: &str) {
    let path = config_path();
    let mut cfg = crate::ini::read_config(&path);
    if cfg.weixin == exe {
        return;
    }
    cfg.weixin = exe.to_string();
    crate::ini::write_config(&path, &cfg);
}
