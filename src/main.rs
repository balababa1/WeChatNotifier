//! WeChatNotifier 主程序（Rust 版），对齐原版 v0.4.1 `main()` 的参数路由顺序：
//! 主题初始化 → `--wxlogin` 最先分流 → `--background` → `--prerender` → `--restore-autostart`
//! → `--demo-toast` → `--gate-status` → `--db-status` → `--panel` → 无参数启动器/后台接管。

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
#![allow(dead_code)]

mod app_paths;
mod autostart;
mod background;
mod color_picker;
mod db;
mod dialogs;
mod draw;
mod panel;
mod resources;
mod settings;
mod sys;
mod toast;
mod uia_mon;
mod update;

use std::io::Write;
use std::path::PathBuf;
use std::time::{Duration, Instant};

#[derive(Debug, Clone, PartialEq, Eq)]
enum LaunchMode {
    /// 进入微信自动登录，携带剥离 `--wxlogin` 后的其余参数。
    WxLogin(Vec<String>),
    /// 非 wxlogin 普通启动（具体子命令在 main 里继续分流）。
    Tray,
}

/// 对齐 Python `main` 中的 `if "--wxlogin" in argv: return _run_wxlogin(argv)`：
/// 路由判定精确匹配 `--wxlogin`，剥离时也按精确匹配去掉全部同名参数。
fn parse_launch_mode(args: &[String]) -> LaunchMode {
    if args.iter().any(|a| a == "--wxlogin") {
        let rest = args.iter().filter(|a| a.as_str() != "--wxlogin").cloned().collect();
        LaunchMode::WxLogin(rest)
    } else {
        LaunchMode::Tray
    }
}

#[link(name = "kernel32")]
extern "system" {
    #[link_name = "AttachConsole"]
    fn k32_attach_console(pid: u32) -> i32;
}

fn attach_parent_console() {
    unsafe {
        let _ = k32_attach_console(0xFFFF_FFFF);
    }
}

fn flush_stdout() {
    let _ = std::io::stdout().flush();
    let _ = std::io::stderr().flush();
}

fn run_demo_toast() -> i32 {
    background::set_dpi_awareness();
    let mut toasts = toast::ToastManager::default();
    let t0 = Instant::now();
    let total_ms = (settings::get_duration_ms() + 3000).max(6000);
    let mut did_rp = false;
    let mut did_normal = false;
    while t0.elapsed().as_millis() < total_ms as u128 {
        sys::pump_messages_nonblocking();
        let evs = sys::take_window_events();
        toasts.pump_with(&evs);
        if !did_rp && t0.elapsed() >= Duration::from_millis(300) {
            toasts.show_redpacket("无畏契约", "精灵:[微信红包]恭喜发财大吉大利");
            did_rp = true;
        }
        if !did_normal && t0.elapsed() >= Duration::from_millis(1200) {
            toasts.show_normal("文件传输助手", "这是一条普通消息弹窗测试");
            did_normal = true;
        }
        std::thread::sleep(Duration::from_millis(8));
    }
    toasts.close_all();
    0
}

fn run_gate_status() -> i32 {
    background::set_dpi_awareness();
    let hwnd = uia_mon::wechat_hwnd();
    if hwnd == 0 {
        println!("  微信未运行：找不到 weixin.exe 主窗口");
        return 2;
    }
    let pid = uia_mon::window_pid(hwnd);
    println!("  通知器版本    : {}", settings::ver_text());
    println!("  微信 PID      : {}", pid);
    let Some((base, path)) = wc_gate::proc::weixin_dll(pid) else {
        println!("  读不到 Weixin.dll 模块基址（权限不足？不要用管理员身份运行）");
        return 4;
    };
    println!("  Weixin.dll    : {}", path);
    println!("  模块基址      : 0x{:X}", base);
    println!("  ---- 以下为只读判定，不修改任何字节 ----");
    let logger = |m: &str| println!("  {}", m);
    let res = wc_gate::check_and_activate(pid, Some(&logger), false, None, None, None, true);
    println!("  判定状态      : {}", res.state);
    match res.value {
        Some(v) => println!("  gate 当前值   : {}", v),
        None => println!("  gate 当前值   : None"),
    }
    match res.rva {
        Some(r) => println!("  命中 RVA      : 0x{:X}", r),
        None => println!("  命中 RVA      : —"),
    }
    println!("  结论          : {}", res.msg);
    if res.state == wc_gate::ST_ALREADY {
        println!("  -> 值为 1：通知器启动时会跳过修改，直接走原有抓取流程");
    } else if res.state == wc_gate::ST_READONLY {
        println!("  -> 值不为 1：通知器启动时会先把该字节写成 1，再走原有抓取流程");
    } else {
        println!("  -> 判定未生效，通知器会照常抓取，只是拿不到这层保险");
    }
    0
}

fn local_datetime_now() -> String {
    #[repr(C)]
    #[derive(Default)]
    struct SysTime {
        y: u16, m: u16, dow: u16, d: u16,
        hh: u16, mm: u16, ss: u16, ms: u16,
    }
    #[link(name = "kernel32")]
    extern "system" {
        fn GetLocalTime(out: *mut SysTime);
    }
    unsafe {
        let mut t = SysTime::default();
        GetLocalTime(&mut t);
        format!("{:04}-{:02}-{:02} {:02}:{:02}:{:02}", t.y, t.m, t.d, t.hh, t.mm, t.ss)
    }
}

fn run_db_status() -> i32 {
    let mut lines: Vec<String> = Vec::new();
    let mut p = |s: String| {
        println!("{}", s);
        lines.push(s);
    };
    let sf = settings::settings_file();
    p(format!("  通知器版本    : {}", settings::ver_text()));
    p(format!("  配置文件      : {}", sf.display()));
    let exists = sf.exists();
    p(format!("  文件存在      : {}", if exists { "是" } else { "否" }));
    if exists {
        if let Ok(txt) = std::fs::read_to_string(&sf) {
            let clean = txt.trim_start_matches('\u{feff}');
            let ok = serde_json::from_str::<serde_json::Value>(clean).is_ok();
            p(format!("  解析结果      : {}", if ok { "成功" } else { "失败——本次启动不会覆盖该文件" }));
        }
        if let Some(parent) = sf.parent() {
            if let Ok(rd) = std::fs::read_dir(parent) {
                let mut baks: Vec<String> = rd.filter_map(|e| e.ok())
                    .map(|e| e.file_name().to_string_lossy().to_string())
                    .filter(|n| n.starts_with("settings.json.") && n.ends_with(".bak"))
                    .collect();
                baks.sort();
                if !baks.is_empty() {
                    p(format!("  自动备份      : {} 个（最近: {}）", baks.len(), baks.last().unwrap()));
                }
            }
        }
    }
    let raw = settings::load_settings_raw();
    let mut keys: Vec<&str> = raw.keys().map(|s| s.as_str()).collect();
    keys.sort();
    p(format!("  已写字段      : {}", if keys.is_empty() { "（空）".into() } else { keys.join(", ") }));
    p(format!("  wechat_db_root: {:?}", raw.get("wechat_db_root")));
    p("  ---- 以下为只读定位，不修改任何字节 ----".into());
    let got = db::find_db_storage(false);
    for line in db::take_probe_report() {
        p(format!("  {}", line));
    }
    p(format!("  最终 db_storage: {}", got.as_ref().map(|p| p.to_string_lossy().to_string()).unwrap_or_else(|| "未定位到".into())));
    if let Some(g) = got {
        for sub in ["session", "message"] {
            p(format!("    {:<8}: {}", sub, if g.join(sub).is_dir() { "有" } else { "无" }));
        }
    }
    let report = format!("\u{feff}WeChatNotifier 诊断报告  {}\r\n{}\r\n", local_datetime_now(), lines.join("\r\n"));
    let _ = std::fs::create_dir_all(app_paths::data_dir());
    let _ = std::fs::write(app_paths::data_dir().join("db-status.txt"), report.as_bytes());
    0
}

fn run_panel_cli() -> i32 {
    if background::bg_alive() {
        background::wake_existing_panel();
    } else {
        background::launch_background(true, false);
    }
    0
}

fn run_launcher() -> i32 {
    background::set_dpi_awareness();
    if background::bg_alive() {
        background::wake_existing_panel();
        return 0;
    }
    let want_hint = !settings::get_bool(&settings::load_settings(), "hint_shown", false);
    if background::launch_background(true, want_hint) {
        for _ in 0..60 {
            if background::bg_alive() {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
    }
    if background::bg_alive() {
        return 0;
    }
    // 拉起失败兜底：本进程直接接管后台监听。
    background::run_background(true, want_hint)
}

fn main() {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let has = |flag: &str| argv.iter().any(|a| a == flag);

    if has("--gate-status") || has("--db-status") || has("--prerender") {
        attach_parent_console();
    }

    // 最先恢复主题，避免首帧旧配色闪烁（原版顺序）。
    settings::init_theme_from_settings();

    if let LaunchMode::WxLogin(rest) = parse_launch_mode(&argv) {
        let code = wc_login::cli_main(&rest);
        flush_stdout();
        std::process::exit(code);
    }

    let code = if has("--background") {
        background::run_background(has("--show-panel"), has("--hint"))
    } else if has("--prerender") {
        let mut out_dir: Option<PathBuf> = None;
        if let Some(i) = argv.iter().position(|a| a == "--prerender") {
            if let Some(next) = argv.get(i + 1) {
                if !next.starts_with('-') {
                    out_dir = Some(PathBuf::from(next));
                }
            }
        }
        let (logs, ok) = panel::run_prerender(out_dir.as_deref());
        for l in logs {
            println!("{}", l);
        }
        flush_stdout();
        if ok { 0 } else { 1 }
    } else if has("--restore-autostart") {
        let (res, bad) = autostart::restore_wechat_selfstart();
        println!("[卸载] 回写微信自身自启 {} 项 / 失败 {} 项", res.len(), bad.len());
        flush_stdout();
        0
    } else if has("--demo-toast") {
        run_demo_toast()
    } else if has("--gate-status") {
        let c = run_gate_status();
        flush_stdout();
        c
    } else if has("--db-status") {
        let c = run_db_status();
        flush_stdout();
        c
    } else if has("--panel") {
        run_panel_cli()
    } else {
        run_launcher()
    };

    flush_stdout();
    std::process::exit(code);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn strings(items: &[&str]) -> Vec<String> {
        items.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn no_wxlogin_routes_to_tray() {
        assert_eq!(parse_launch_mode(&[]), LaunchMode::Tray);
        assert_eq!(parse_launch_mode(&strings(&["--panel"])), LaunchMode::Tray);
        assert_eq!(parse_launch_mode(&strings(&["--background"])), LaunchMode::Tray);
        assert_eq!(parse_launch_mode(&strings(&["--WXLOGIN"])), LaunchMode::Tray);
    }

    #[test]
    fn wxlogin_strips_all_exact_markers_and_keeps_rest_order() {
        assert_eq!(
            parse_launch_mode(&strings(&["--wxlogin", "--diagnose"])),
            LaunchMode::WxLogin(strings(&["--diagnose"]))
        );
        assert_eq!(
            parse_launch_mode(&strings(&["--delay-run", "--wxlogin", "--no-gate", "--wxlogin"])),
            LaunchMode::WxLogin(strings(&["--delay-run", "--no-gate"]))
        );
    }
}
