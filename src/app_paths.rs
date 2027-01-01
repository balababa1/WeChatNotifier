//! 路径与日志辅助；支持 WCNOTIFIER_DATA_DIR 隔离测试目录与 WCNOTIFIER_NO_SYSTEM_WRITE 保护。

#![allow(dead_code)]

use std::path::PathBuf;
use std::sync::OnceLock;

pub fn app_dir() -> PathBuf {
    wc_common::paths::app_dir()
}

pub fn data_dir() -> PathBuf {
    static OVERRIDE: OnceLock<Option<PathBuf>> = OnceLock::new();
    let ov = OVERRIDE.get_or_init(|| {
        std::env::var("WCNOTIFIER_DATA_DIR").ok().filter(|s| !s.trim().is_empty()).map(PathBuf::from)
    });
    if let Some(p) = ov {
        return p.clone();
    }
    app_dir().join("data")
}

pub fn bg_pid_file() -> PathBuf {
    data_dir().join("bg_pid.txt")
}

pub fn sys_writes_allowed() -> bool {
    std::env::var("WCNOTIFIER_NO_SYSTEM_WRITE").map(|v| v != "1").unwrap_or(true)
}

pub fn log_info(msg: &str) {
    if std::env::var("WCNOTIFIER_DEBUG").ok().as_deref() == Some("1") {
        append_line(&data_dir().join("debug.log"), msg);
    }
}

/// 与 Python `_ERR_SILENT_PREFIX`（wechat_notifier.py L157-187）逐项一致的前缀黑名单。
const ERR_SILENT_PREFIX: &[&str] = &[
    "_fetch_remote_version", "_check_update", "_download_installer",
    "_UpdateDialog", "_UpdateProgressDialog", "_start_update",
    "_spawn_updater_installer", "_cleanup_installed_setups", "_update_temp_dir",
    "_open_url", "local_version", "ver_text", "_file_version",
    "_write_log", "_rotate_log", "logd", "log", "_app_dir_log_path",
    "_backup_settings", "load_settings", "_save_db_cache", "_load_db_cache",
    "_find_db_storage.",
    "disable_wechat_selfstart", "restore_wechat_selfstart",
    "set_auto_start", "get_auto_start", "heal_auto_start",
    "set_wechat_autologin", "get_wechat_autologin", "heal_wechat_autologin",
    "_backup_wechat_selfstart", "_clean_registry_auto_start",
    "_drop_legacy_vbs", "_drop_wx_login_run_key",
    "main.restore_autostart", "main.wxlogin",
    "_TrayIcon", "_tray_ico_path",
    "_ControlPanel.", "hint.on_click.",
    "_layer_hwnds", "_layer_set_image", "_tag_window",
    "_panel_scale", "_get_scale", "_hidden_si", "_attach_parent_console",
    "_boost_timer_resolution", "_panel_mutex_acquire", "_pid_alive",
    "_process_image_path", "_cleanup_stray_processes", "_task_exists",
    "_task_xml_text", "_vbs_points_to", "_activate_wechat_focus", "_wake_existing_panel",
    "read_sessions", "run_background", "run_prerender", "_check_exit", "_flush_records",
    "_mark_records_dirty", "_on_tray_event", "main.hint_flag",
];

pub fn note_err(where_: &str, msg: &str) {
    // Python `str(where).startswith(_ERR_SILENT_PREFIX)`：前缀匹配，非包含匹配。
    if ERR_SILENT_PREFIX.iter().any(|p| where_.starts_with(p)) {
        log_info(&format!("[err:minor] {where_}: {msg}"));
        return;
    }
    append_line(&data_dir().join("error.log"), &format!("{where_}: {msg}"));
    log_info(&format!("[error] {where_}: {msg}"));
}

fn append_line(path: &PathBuf, msg: &str) {
    use std::io::Write;
    let _ = std::fs::create_dir_all(path.parent().unwrap_or(path.as_path()));
    if let Ok(meta) = std::fs::metadata(path) {
        if meta.len() >= 1024 * 1024 {
            let bak = path.with_extension("log.1");
            if bak.exists() {
                let _ = std::fs::remove_file(&bak);
            }
            let _ = std::fs::rename(path, bak);
        }
    }
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let ts = wc_common::log::timestamp();
        let _ = writeln!(f, "{ts} {msg}");
    }
}
