//! 微信自动登录器（Rust 版）。
//!
//! 对外 CLI（`WeChatNotifier.exe --wxlogin ...` 剥离 `--wxlogin` 后调用 [`cli_main`]）与
//! Python `wxlogin_core.main` 逐条对齐：`--install` / `--uninstall` / `--diagnose` /
//! `--no-gate` / `--delay-run`。
//! 面板开关与自启自愈使用 [`task::set_wechat_autologin`] / [`task::get_wechat_autologin`] /
//! [`task::heal_wechat_autologin`]（对应 v0.4.1 `wechat_notifier.py`）。

pub mod consts;
pub mod files;
pub mod ini;
pub mod login;
pub mod proc;
pub mod raw;
pub mod task;
pub mod uia_login;
pub mod win;

use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};

/// `--no-gate` 时置位：只读控件树，不往微信进程内存写字节。
pub static NO_GATE: AtomicBool = AtomicBool::new(false);

/// 诊断/日志出口（写 stderr 可选，由 `WXAL_LOG` 指定时追加落盘）。
pub fn log_line(msg: &str) {
    if let Ok(path) = std::env::var("WXAL_LOG") {
        if !path.trim().is_empty() {
            use std::io::Write;
            if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&path) {
                let _ = writeln!(f, "{} {}", win::now_string(), msg);
            }
        }
    }
}

/// 对应 `cleanup_legacy_copy(current_exe)`：清理 `%LOCALAPPDATA%\WeChatAutoLogin` 旧副本，
/// 返回已删除的完整路径字符串列表（若清空了目录，末尾再附上目录路径本身）。
fn cleanup_legacy_copy(current_exe: &str) -> Vec<String> {
    let mut removed = Vec::new();
    let dir = files::legacy_dir();
    if !dir.is_dir() {
        return removed;
    }
    let dir_key = dir.to_string_lossy().replace('/', "\\").to_ascii_lowercase();
    let cur_dir_key = Path::new(current_exe)
        .parent()
        .map(|p| p.to_string_lossy().replace('/', "\\").to_ascii_lowercase())
        .unwrap_or_default();
    if !cur_dir_key.is_empty() && cur_dir_key == dir_key {
        return removed;
    }
    let self_norm = current_exe.replace('/', "\\").to_ascii_lowercase();
    for name in [format!("{}.exe", consts::APP_NAME), "config.ini".into(), "runtime.log".into()] {
        let p = dir.join(&name);
        if p.is_file() && p.to_string_lossy().replace('/', "\\").to_ascii_lowercase() != self_norm {
            if std::fs::remove_file(&p).is_ok() {
                removed.push(p.to_string_lossy().to_string());
            }
        }
    }
    if dir.is_dir() && std::fs::read_dir(&dir).map(|mut it| it.next().is_none()).unwrap_or(false) {
        if std::fs::remove_dir(&dir).is_ok() {
            removed.push(dir.to_string_lossy().to_string());
        }
    }
    removed
}

fn same_path_str(a: &Path, b: &str) -> bool {
    a.to_string_lossy().replace('/', "\\").eq_ignore_ascii_case(&b.replace('/', "\\"))
}

/// `--wxlogin --install`：对齐 Python `wxlogin_core.cmd_install`，返回 0 成功 / 1 失败。
pub fn cmd_install() -> i32 {
    let cfg = ini::read_config(&files::config_path());
    let delay = if cfg.delay != 0 { cfg.delay } else { consts::DEFAULT_DELAY };
    let run_exe = files::self_exe_path();
    let _ = std::fs::create_dir_all(files::base_dir());

    let weixin = files::resolve_weixin_exe(&cfg.weixin);
    let write_cfg = ini::Config {
        weixin: weixin.clone().unwrap_or_default(),
        delay,
        timeout: consts::TOTAL_TIMEOUT,
    };
    ini::write_config(&files::config_path(), &write_cfg);

    let ok_task = run_exe.to_ascii_lowercase().ends_with(".exe")
        && task::register_task(&run_exe, delay, consts::TASK_ARGS);
    let ok_run = if !ok_task { task::register_run_key(&run_exe) } else { false };

    let moved = cleanup_legacy_copy(&run_exe);

    let mut lines = vec!["微信自动登录 已安装完成。".to_string(), String::new()];
    lines.push(format!("程序位置：{run_exe}"));
    match &weixin {
        Some(w) if !w.is_empty() => lines.push(format!("微信路径：{w}")),
        _ => lines.push("微信路径：未找到（程序会在每次启动时重新探测）".to_string()),
    }
    if ok_task {
        lines.push(format!("开机自启：已注册计划任务（登录后 {delay} 秒执行）"));
    } else if ok_run {
        lines.push("开机自启：已写入注册表启动项".to_string());
    } else {
        lines.push("开机自启：注册失败（请尝试右键以管理员身份运行）".to_string());
    }
    if !moved.is_empty() {
        lines.push(format!("已清理旧版副本：{}", moved.join("、")));
    }
    lines.push(String::new());
    lines.push("程序就地运行，不再复制到其他目录。".to_string());
    lines.push("请勿移动或删除该文件夹；若移动了，重新运行「一键部署.bat」即可更新开机启动路径。".to_string());
    win::report(&lines.join("\n"), "微信自动登录");
    if ok_task || ok_run { 0 } else { 1 }
}

/// `--wxlogin --uninstall`：对齐 Python `wxlogin_core.cmd_uninstall`，保留主程序本体。
pub fn cmd_uninstall() -> i32 {
    let done = task::unregister_all();
    let mut removed: Vec<String> = Vec::new();
    let exe = files::self_exe_path();
    for dir in [files::base_dir(), files::legacy_dir()] {
        if !dir.is_dir() {
            continue;
        }
        for name in [format!("{}.exe", consts::APP_NAME), "config.ini".into(), "runtime.log".into()] {
            let p = dir.join(&name);
            if p.is_file() && !same_path_str(&p, &exe) && std::fs::remove_file(&p).is_ok() {
                removed.push(p.to_string_lossy().to_string());
            }
        }
        if std::fs::read_dir(&dir).map(|mut it| it.next().is_none()).unwrap_or(false) {
            let _ = std::fs::remove_dir(&dir);
        }
    }
    let mut all = done;
    all.extend(removed);
    let joined = if all.is_empty() { "无".to_string() } else { all.join("、") };
    let lines = [
        "已卸载微信自动登录。".to_string(),
        String::new(),
        format!("清除项：{joined}"),
        String::new(),
        "主程序本体不受影响，微信自动登录已完全解除。".to_string(),
    ];
    win::report(&lines.join("\n"), "微信自动登录");
    0
}

/// `--wxlogin --diagnose`：对齐 Python `cmd_diagnose`（`WXAL_DIAG_OUT` 指定时写文件，否则汇报）。
pub fn cmd_diagnose() -> i32 {
    let text = login::diagnose_text();
    if let Ok(out) = std::env::var("WXAL_DIAG_OUT") {
        if !out.is_empty() {
            if std::fs::write(&out, text.as_bytes()).is_ok() {
                return 0;
            }
        }
    }
    win::report(&text, "微信自动登录 - 诊断");
    0
}

/// 入口（`args` 为剥离 `--wxlogin` 之后的参数列表）。返回进程退出码。
pub fn cli_main(args: &[String]) -> i32 {
    win::set_dpi_awareness();
    let has = |flag: &str| args.iter().any(|a| a.eq_ignore_ascii_case(flag));

    if has("--install") || has("--uninstall") || has("--diagnose") {
        // GUI 子系统 exe 从终端手动带这些诊断参数运行时，把父控制台挂回来以便直接看输出。
        win::attach_parent_console();
    }

    if has("--no-gate") {
        NO_GATE.store(true, Ordering::Relaxed);
    }
    if has("--install") {
        return cmd_install();
    }
    if has("--uninstall") {
        return cmd_uninstall();
    }
    if has("--diagnose") {
        return cmd_diagnose();
    }

    let cfg = ini::read_config(&files::config_path());
    if has("--delay-run") {
        let secs = cfg.delay.max(0) as u64;
        if secs > 0 {
            std::thread::sleep(std::time::Duration::from_secs(secs));
        }
    }

    login::run(cfg.timeout)
}

#[cfg(test)]
mod tests {
    #[test]
    fn cli_flag_matching_is_case_insensitive_and_exact() {
        let args = vec!["--WXLOGIN".to_string(), "--No-Gate".to_string()];
        let has = |flag: &str| args.iter().any(|a| a.eq_ignore_ascii_case(flag));
        assert!(has("--wxlogin"));
        assert!(has("--no-gate"));
        assert!(!has("--install"));
    }
}
