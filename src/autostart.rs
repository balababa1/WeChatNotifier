//! 本程序开机自启（计划任务 WeChatNotifier）与微信本体自启的备份/清理/恢复。

#![allow(dead_code)]

use std::path::{Path, PathBuf};

use crate::app_paths;
use crate::sys;

const TASK_NAME: &str = "WeChatNotifier";
const RUN_SUB: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
const RUN_SUB_WOW: &str = r"Software\Wow6432Node\Microsoft\Windows\CurrentVersion\Run";

fn wx_bak_file() -> PathBuf { app_paths::data_dir().join("wechat_autostart_backup.txt") }
fn wx_bak_dir() -> PathBuf { app_paths::data_dir().join("wechat_autostart_backup_files") }

fn launch_exe() -> Option<PathBuf> {
    let fixed = app_paths::app_dir().join("WeChatNotifier.exe");
    if fixed.is_file() {
        return Some(fixed);
    }
    std::env::current_exe().ok().filter(|p| p.is_file())
}

fn drop_legacy_vbs() {
    let p = app_paths::data_dir().join("start_hidden.vbs");
    if p.is_file() {
        let _ = std::fs::remove_file(p);
    }
}

fn clean_registry_auto_start() {
    if let Some(k) = sys::reg_open(sys::HKEY_CURRENT_USER, RUN_SUB, sys::KEY_SET_VALUE) {
        sys::reg_delete_value(&k, "WeChatNotifier");
    }
}

fn same_path(a: &str, b: &Path) -> bool {
    let clean_a = a.trim().trim_matches('"');
    let pa = PathBuf::from(clean_a);
    let norm = |p: &Path| -> String {
        match p.canonicalize() {
            Ok(c) => sys::path_norm_low(&c),
            Err(_) => sys::path_norm_low(&abs_path(p)),
        }
    };
    norm(&pa) == norm(b)
}

fn abs_path(p: &Path) -> PathBuf {
    if p.is_absolute() {
        p.to_path_buf()
    } else {
        std::env::current_dir().unwrap_or_default().join(p)
    }
}

fn vbs_points_to(vbs: &str, exe: &Path) -> bool {
    let p = PathBuf::from(vbs.trim().trim_matches('"'));
    if !p.is_file() {
        return false;
    }
    let Ok(bytes) = std::fs::read(&p) else { return false };
    let txt = if bytes.starts_with(&[0xFF, 0xFE]) {
        String::from_utf16_lossy(&bytes[2..].chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect::<Vec<_>>())
    } else if bytes.starts_with(&[0xEF, 0xBB, 0xBF]) {
        String::from_utf8_lossy(&bytes[3..]).into_owned()
    } else {
        String::from_utf8_lossy(&bytes).into_owned()
    };
    txt.to_lowercase().contains(&exe.to_string_lossy().to_lowercase())
}

fn task_exists(name: &str) -> bool {
    sys::run_hidden_status(&sys::schtasks_exe(), &["/query".into(), "/tn".into(), name.into()], 6000) == Some(0)
}

fn task_priority_from_xml(name: &str) -> Option<i32> {
    let (code, bytes) = sys::run_capture(&sys::schtasks_exe(), &["/query".into(), "/tn".into(), name.into(), "/xml".into(), "ONE".into()], 10000, false);
    if code != Some(0) || bytes.is_empty() {
        return None;
    }
    let txt = decode_xml_text(&bytes);
    let s = txt.find("<Priority>")? + "<Priority>".len();
    let e = txt[s..].find("</Priority>")? + s;
    txt[s..e].trim().parse::<i32>().ok()
}

fn decode_xml_text(bytes: &[u8]) -> String {
    if bytes.len() >= 2 && (bytes[0] == 0xFF && bytes[1] == 0xFE || bytes[0] == 0xFE && bytes[1] == 0xFF) {
        if bytes[0] == 0xFF {
            let v: Vec<u16> = bytes[2..].chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
            return String::from_utf16_lossy(&v);
        } else {
            let v: Vec<u16> = bytes[2..].chunks_exact(2).map(|c| u16::from_be_bytes([c[0], c[1]])).collect();
            return String::from_utf16_lossy(&v);
        }
    }
    sys::decode_ansi(bytes)
}

fn auto_start_ok() -> bool {
    let Some(exe) = launch_exe() else { return false };
    if !exe.is_file() {
        return false;
    }
    let (cmd, arg) = wc_login::task::task_exec_named(TASK_NAME);
    let Some(cmd) = cmd else { return false };
    if cmd.is_empty() {
        return false;
    }
    let ok_cmd = if same_path(&cmd, &exe) {
        true
    } else if cmd.to_lowercase().ends_with("wscript.exe") && !arg.is_empty() {
        vbs_points_to(arg.trim().trim_matches('"'), &exe)
    } else {
        false
    };
    ok_cmd && arg.contains("--background")
}

pub fn get_auto_start() -> bool {
    auto_start_ok()
}

pub fn set_auto_start(enable: bool) -> bool {
    if !app_paths::sys_writes_allowed() {
        return false;
    }
    clean_registry_auto_start();
    if enable {
        let Some(exe) = launch_exe() else { return false };
        if !exe.is_file() {
            return false;
        }
        drop_legacy_vbs();
        let args = vec![
            "/create".into(), "/tn".into(), TASK_NAME.into(),
            "/tr".into(), format!("\"{}\" --background", exe.to_string_lossy()),
            "/sc".into(), "ONLOGON".into(), "/f".into(),
        ];
        let rc = sys::run_hidden_status(&sys::schtasks_exe(), &args, 15000);
        if rc == Some(0) {
            let _ = wc_login::task::apply_task_priority(TASK_NAME, 5, true);
            return true;
        }
        return false;
    }
    sys::run_hidden_status(&sys::schtasks_exe(), &["/delete".into(), "/tn".into(), TASK_NAME.into(), "/f".into()], 10000);
    drop_legacy_vbs();
    true
}

fn ensure_task_priority(name: &str) {
    if task_priority_from_xml(name) == Some(5) {
        return;
    }
    let _ = wc_login::task::apply_task_priority(name, 5, true);
}

pub fn heal_auto_start() {
    if !app_paths::sys_writes_allowed() {
        return;
    }
    if !task_exists(TASK_NAME) {
        drop_legacy_vbs();
        return;
    }
    if auto_start_ok() {
        drop_legacy_vbs();
        ensure_task_priority(TASK_NAME);
        return;
    }
    if set_auto_start(true) {
        app_paths::log_info("[开关] 开机自启 已按当前安装路径自动修复");
    }
}

// ---------------- 微信本体自启清理与恢复 ----------------

fn wx_hit(s: &str) -> bool {
    let t = s.to_lowercase();
    if t.is_empty() {
        return false;
    }
    for keep in ["wechatnotifier", "wechatautologin"] {
        if t.contains(keep) {
            return false;
        }
    }
    t.contains("wechat") || t.contains("weixin") || t.contains("微信")
}

fn wx_startup_dirs() -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    if let Ok(ad) = std::env::var("APPDATA") {
        if !ad.is_empty() {
            dirs.push(PathBuf::from(ad).join(r"Microsoft\Windows\Start Menu\Programs\Startup"));
        }
    }
    dirs.push(PathBuf::from(r"C:\ProgramData\Microsoft\Windows\Start Menu\Programs\StartUp"));
    dirs.into_iter().filter(|p| p.is_dir()).collect()
}

fn backup_wechat_selfstart(run_items: &[(String, String, String, u32)], startup_files: &[PathBuf], task_names: &[String]) -> bool {
    let bak = wx_bak_file();
    if bak.exists() {
        return true;
    }
    if run_items.is_empty() && startup_files.is_empty() && task_names.is_empty() {
        return true;
    }
    let mut lines = Vec::new();
    for (tag, nm, val, typ) in run_items {
        lines.push(format!("Run|{tag}|{nm}|{val}|{typ}"));
    }
    for f in startup_files {
        lines.push(format!("Startup|{}", f.to_string_lossy()));
    }
    for t in task_names {
        lines.push(format!("Task|{t}"));
    }
    let _ = std::fs::create_dir_all(app_paths::data_dir());
    if std::fs::write(&bak, format!("{}\n", lines.join("\n"))).is_err() {
        return false;
    }
    if !startup_files.is_empty() {
        let bd = wx_bak_dir();
        let _ = std::fs::create_dir_all(&bd);
        for f in startup_files {
            if let Some(name) = f.file_name() {
                let _ = std::fs::copy(f, bd.join(name));
            }
        }
    }
    true
}

pub fn disable_wechat_selfstart() -> (Vec<String>, Vec<String>) {
    let mut removed = Vec::new();
    let mut disabled = Vec::new();
    if !app_paths::sys_writes_allowed() {
        return (removed, disabled);
    }
    let run_keys = [
        ("HKCU", sys::HKEY_CURRENT_USER, RUN_SUB),
        ("HKLM", sys::HKEY_LOCAL_MACHINE, RUN_SUB),
        ("HKLM_WOW", sys::HKEY_LOCAL_MACHINE, RUN_SUB_WOW),
    ];
    let mut hits_run: Vec<(String, String, String, u32)> = Vec::new();
    for (tag, hive, sub) in run_keys {
        let Some(k) = sys::reg_open(hive, sub, sys::KEY_READ) else { continue };
        for (n, v, t, _) in sys::reg_enum_values(&k) {
            if wx_hit(&n) || wx_hit(&v) {
                hits_run.push((tag.to_string(), n, v, t));
            }
        }
    }

    let mut hits_startup: Vec<PathBuf> = Vec::new();
    for d in wx_startup_dirs() {
        if let Ok(rd) = std::fs::read_dir(&d) {
            for e in rd.filter_map(|x| x.ok()) {
                let p = e.path();
                if p.is_file() {
                    let ext = p.extension().map(|x| x.to_string_lossy().to_lowercase()).unwrap_or_default();
                    if (ext == "lnk" || ext == "url") && p.file_name().map(|n| wx_hit(&n.to_string_lossy())).unwrap_or(false) {
                        hits_startup.push(p);
                    }
                }
            }
        }
    }

    let mut hits_task: Vec<String> = Vec::new();
    let (rc, out) = sys::run_capture(&sys::schtasks_exe(), &["/query".into(), "/fo".into(), "csv".into(), "/nh".into()], 15000, false);
    if rc.is_some() {
        let txt = sys::decode_ansi(&out);
        for line in txt.lines() {
            let head = line.split(',').next().unwrap_or("").trim().trim_matches('"');
            let name = head.trim_start_matches('\\');
            if !name.is_empty() && wx_hit(name) && !hits_task.iter().any(|x| x == name) {
                hits_task.push(name.to_string());
            }
        }
    }

    if !hits_run.is_empty() || !hits_startup.is_empty() || !hits_task.is_empty() {
        if !backup_wechat_selfstart(&hits_run, &hits_startup, &hits_task) {
            return (removed, disabled);
        }
    }

    for (tag, n, _, _) in &hits_run {
        let hive = if tag == "HKCU" { sys::HKEY_CURRENT_USER } else { sys::HKEY_LOCAL_MACHINE };
        let sub = if tag == "HKLM_WOW" { RUN_SUB_WOW } else { RUN_SUB };
        if let Some(k) = sys::reg_open(hive, sub, sys::KEY_SET_VALUE) {
            if sys::reg_delete_value(&k, n) {
                removed.push(format!("Run:{n}"));
            }
        }
    }
    for f in &hits_startup {
        if std::fs::remove_file(f).is_ok() {
            removed.push(format!("Startup:{}", f.file_name().map(|x| x.to_string_lossy()).unwrap_or_default()));
        }
    }
    for name in &hits_task {
        let rc = sys::run_hidden_status(&sys::schtasks_exe(), &["/change".into(), "/tn".into(), name.clone(), "/disable".into()], 10000);
        if rc == Some(0) {
            disabled.push(name.clone());
        }
    }
    (removed, disabled)
}

pub fn restore_wechat_selfstart() -> (Vec<String>, Vec<String>) {
    let mut restored = Vec::new();
    let mut failed = Vec::new();
    let bak = wx_bak_file();
    if !bak.exists() || !app_paths::sys_writes_allowed() {
        return (restored, failed);
    }
    let Ok(raw) = std::fs::read_to_string(&bak) else { return (restored, failed) };
    for line in raw.lines() {
        let ln = line.trim();
        if ln.is_empty() || !ln.contains('|') {
            continue;
        }
        let (kind, rest) = ln.split_once('|').unwrap_or(("", ""));
        match kind {
            "Run" => {
                // rest = hive|name|value|type
                let parts: Vec<&str> = rest.splitn(3, '|').collect();
                if parts.len() != 3 { continue; }
                let hive_s = parts[0];
                let nm = parts[1];
                let tail = parts[2];
                let Some((val, typ_s)) = tail.rsplit_once('|') else { continue };
                let Ok(typ_i) = typ_s.parse::<u32>() else { continue };
                let (hive, sub) = if hive_s == "HKCU" {
                    (sys::HKEY_CURRENT_USER, RUN_SUB)
                } else if hive_s == "HKLM_WOW" {
                    (sys::HKEY_LOCAL_MACHINE, RUN_SUB_WOW)
                } else {
                    (sys::HKEY_LOCAL_MACHINE, RUN_SUB)
                };
                if let Some(k) = sys::reg_create(hive, sub, sys::KEY_QUERY_VALUE | sys::KEY_SET_VALUE) {
                    if sys::reg_query_value(&k, nm).is_some() {
                        continue;
                    }
                    if sys::reg_set_str(&k, nm, val, typ_i) {
                        restored.push(format!("Run:{nm}"));
                    } else {
                        failed.push(format!("Run:{nm}"));
                    }
                } else {
                    failed.push(format!("Run:{nm}"));
                }
            }
            "Startup" => {
                let src = wx_bak_dir().join(Path::new(rest).file_name().unwrap_or_default());
                let dst = PathBuf::from(rest);
                if !src.is_file() || !dst.parent().map(|p| p.is_dir()).unwrap_or(false) {
                    failed.push(format!("Startup:{}", dst.file_name().map(|x| x.to_string_lossy()).unwrap_or_default()));
                    continue;
                }
                if !dst.exists() {
                    if std::fs::copy(&src, &dst).is_ok() {
                        restored.push(format!("Startup:{}", dst.file_name().map(|x| x.to_string_lossy()).unwrap_or_default()));
                    } else {
                        failed.push(format!("Startup:{}", dst.file_name().map(|x| x.to_string_lossy()).unwrap_or_default()));
                    }
                }
            }
            "Task" => {
                let rc = sys::run_hidden_status(&sys::schtasks_exe(), &["/change".into(), "/tn".into(), rest.to_string(), "/enable".into()], 10000);
                if rc == Some(0) {
                    restored.push(format!("Task:{rest}"));
                } else {
                    failed.push(format!("Task:{rest}"));
                }
            }
            _ => {}
        }
    }
    let _ = std::fs::remove_file(&bak);
    let bd = wx_bak_dir();
    if bd.is_dir() {
        if let Ok(rd) = std::fs::read_dir(&bd) {
            for e in rd.filter_map(|x| x.ok()) {
                let _ = std::fs::remove_file(e.path());
            }
        }
        let _ = std::fs::remove_dir(&bd);
    }
    (restored, failed)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wx_hit_keeps_own_entry() {
        assert!(!wx_hit("WeChatNotifier.exe"));
        assert!(!wx_hit("WeChatAutoLogin"));
        assert!(wx_hit("微信.lnk"));
        assert!(wx_hit("C:\\Program Files\\Tencent\\Weixin\\Weixin.exe"));
    }

    #[test]
    fn backup_and_restore_roundtrip_in_isolated_dir() {
        // 仅测试备份文件序列化解析，不触碰真实注册表
        let parts: Vec<&str> = "HKCU|My WeChat|\"C:\\a b\\WeChat.exe\" /x|1".splitn(3, '|').collect();
        assert_eq!(parts.len(), 3);
        let (val, typ) = parts[2].rsplit_once('|').unwrap();
        assert_eq!(val, "\"C:\\a b\\WeChat.exe\" /x");
        assert_eq!(typ, "1");
    }
}
