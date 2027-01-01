//! 后台常驻监听进程：单实例、目录事件唤醒 + burst 扫描、连败 gate 复核与深扫重定位、
//! 会话判重记录落盘、红包/普通弹窗、系统托盘与内嵌控制面板、退出与更新安装收尾。
//! 所有 UI 对象只在主 UI 消息泵线程操作；扫描在 `UiaExecutor` 单线程执行器里串行执行。

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use serde_json::{json, Map, Value};
use wc_tray::{TrayConfig, TrayEvent, TrayIcon};
use wc_uia::session::Session;

use crate::app_paths;
use crate::autostart;
use crate::dialogs::{ChoiceOpts, DialogAction, DialogButton, DialogHub, UiCmd};
use crate::draw;
use crate::panel::Panel;
use crate::resources;
use crate::settings;
use crate::sys;
use crate::toast::{self, ToastManager};
use crate::update;
use crate::uia_mon::{self, GateMonitor, UiaExecutor};

const MUTEX_NAME: &str = "Global\\WeChatNotifier_BG_v4";
const DEBOUNCE_SEC: f64 = 0.3;
const BURST_SCANS: i32 = 3;
const BURST_GAP_MS: u64 = 300;
const IDLE_TICK_MS: u64 = 100;
const FAIL_RETRY_MS: u64 = 2000;
const NO_WECHAT_GAP_MS: u64 = 2000;
const RESET_BACKOFF_MS: f64 = 30000.0;
const MAX_COM_ERRORS: i32 = 15;
const UIA_RECHECK_AT: [i32; 3] = [5, 10, 15];
const RELOC_AT: i32 = 5;
const RELOC_MIN_GAP: f64 = 120.0;
const NO_WATCH_POLL_SEC: f64 = 5.0;
const REC_SAVE_MIN_GAP: Duration = Duration::from_millis(5000);

#[link(name = "kernel32")]
extern "system" {
    #[link_name = "OpenProcess"]
    fn wcn_open_process(access: u32, inherit: i32, pid: u32) -> isize;
    #[link_name = "CloseHandle"]
    fn wcn_close_handle(h: isize) -> i32;
    #[link_name = "WaitForSingleObject"]
    fn wcn_wait_single(h: isize, ms: u32) -> u32;
    #[link_name = "QueryFullProcessImageNameW"]
    fn wcn_query_proc_image(h: isize, flags: u32, buf: *mut u16, size: *mut u32) -> i32;
    #[link_name = "FreeConsole"]
    fn wcn_free_console() -> i32;
    #[link_name = "MoveFileExW"]
    fn wcn_move_file_ex(from: *const u16, to: *const u16, flags: u32) -> i32;
}
#[link(name = "user32")]
extern "system" {
    #[link_name = "GetConsoleWindow"]
    fn wcn_get_console_window() -> isize;
}
#[link(name = "winmm")]
extern "system" {
    #[link_name = "timeBeginPeriod"]
    fn wcn_time_begin_period(period: u32) -> u32;
}

pub fn set_dpi_awareness() {
    unsafe {
        #[link(name = "user32")]
        extern "system" {
            #[link_name = "SetProcessDPIAware"]
            fn set_dpi_aware() -> i32;
        }
        let _ = set_dpi_aware();
    }
}

pub fn hide_and_free_console() {
    unsafe {
        let h = wcn_get_console_window();
        if h != 0 {
            sys::ShowWindow(h, 0);
        }
        wcn_free_console();
    }
}

pub fn pid_alive(pid: u32) -> bool {
    if pid == 0 {
        return false;
    }
    unsafe {
        let h = wcn_open_process(0x0010_0000 | 0x1000, 0, pid);
        if h == 0 {
            return false;
        }
        let alive = wcn_wait_single(h, 0) == 0x0000_0102;
        if alive {
            let mut buf = [0u16; 260];
            let mut sz = 260u32;
            if wcn_query_proc_image(h, 0, buf.as_mut_ptr(), &mut sz) != 0 {
                let s = String::from_utf16_lossy(&buf[..sz as usize]);
                let base = s.rsplit(['\\', '/']).next().unwrap_or(&s).to_lowercase();
                if !base.starts_with("wechatnotifier") && !base.starts_with("wechat_notifier") {
                    wcn_close_handle(h);
                    return false;
                }
            }
        }
        wcn_close_handle(h);
        alive
    }
}

pub fn pid_file() -> PathBuf {
    app_paths::data_dir().join("bg_pid.txt")
}

pub fn bg_alive() -> bool {
    fs::read_to_string(pid_file())
        .ok()
        .and_then(|s| s.trim().parse::<u32>().ok())
        .map(pid_alive)
        .unwrap_or(false)
}

pub fn current_exe_path() -> PathBuf {
    std::env::current_exe().unwrap_or_else(|_| PathBuf::from("WeChatNotifier.exe"))
}

pub fn launch_background(show_panel: bool, want_hint: bool) -> bool {
    let exe = current_exe_path();
    use std::os::windows::process::CommandExt;
    // Python launch_background：优先 CREATE_BREAKAWAY_FROM_JOB(0x01000000)，失败回落不带 breakaway。
    let build = |flags: u32| {
        let mut c = Command::new(&exe);
        c.arg("--background");
        if show_panel { c.arg("--show-panel"); }
        if want_hint { c.arg("--hint"); }
        c.creation_flags(flags)
            .stdin(std::process::Stdio::null())
            .stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
        c
    };
    build(0x0000_0008 | 0x0000_0200 | 0x0100_0000).spawn().is_ok()
        || build(0x0000_0008 | 0x0000_0200).spawn().is_ok()
}

pub fn wake_existing_panel() -> bool {
    let wname = sys::to_wide(crate::panel::PANEL_WIN_TITLE);
    let hwnd = unsafe { sys::FindWindowW(std::ptr::null(), wname.as_ptr()) };
    if hwnd != 0 {
        unsafe {
            sys::ShowWindow(hwnd, sys::SW_RESTORE);
            sys::SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0040);
            sys::SetForegroundWindow(hwnd);
        }
    }
    settings::patch_one("wake_panel", Value::Bool(true));
    true
}

pub fn records_file() -> PathBuf {
    app_paths::data_dir().join("chat-records.json")
}

fn atomic_write_text(path: &Path, content: &str) -> bool {
    let tmp = path.with_file_name(format!(
        "{}.tmp",
        path.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_else(|| "tmp".into())
    ));
    if fs::write(&tmp, content.as_bytes()).is_err() {
        return false;
    }
    let from = sys::to_wide(&tmp.to_string_lossy());
    let to = sys::to_wide(&path.to_string_lossy());
    unsafe { wcn_move_file_ex(from.as_ptr(), to.as_ptr(), 0x1) != 0 }
}

fn dump_records(recs: &BTreeMap<String, Map<String, Value>>) -> String {
    if recs.is_empty() {
        return "{}".to_string();
    }
    let lines: Vec<String> = recs
        .iter()
        .map(|(k, v)| {
            let ks = serde_json::to_string(k).unwrap_or_default();
            let vs = serde_json::to_string(v).unwrap_or_default();
            format!("  {}: {}", ks, vs)
        })
        .collect();
    format!("{{\n{}\n}}", lines.join(",\n"))
}

fn load_records(path: &Path) -> (BTreeMap<String, Map<String, Value>>, String) {
    let mut out = BTreeMap::new();
    let raw_text = fs::read_to_string(path).unwrap_or_default();
    if let Ok(Value::Object(m)) = serde_json::from_str::<Value>(&raw_text) {
        for (k, v) in m {
            if let Value::Object(mut vo) = v {
                if !vo.contains_key("m") {
                    vo.insert("m".into(), Value::String(String::new()));
                }
                if !vo.contains_key("u") {
                    vo.insert("u".into(), Value::Null);
                }
                out.insert(k, vo);
            } else if let Value::String(s) = v {
                let mut text = s.clone();
                if let Some((head, tail)) = s.split_once('|') {
                    if head.contains(':') || head.chars().count() <= 6 {
                        text = tail.to_string();
                    }
                }
                let mut vo = Map::new();
                vo.insert("m".into(), Value::String(text));
                vo.insert("u".into(), Value::Null);
                out.insert(k, vo);
            }
        }
    }
    (out, raw_text)
}

struct RecSaver {
    last_saved: String,
    pending: Option<String>,
    since: Option<Instant>,
    path: PathBuf,
}

impl RecSaver {
    fn mark(&mut self, buf: String) {
        if buf == self.last_saved {
            return;
        }
        self.pending = Some(buf);
        if self.since.is_none() {
            self.since = Some(Instant::now());
        }
    }

    fn flush(&mut self) {
        if let Some(buf) = self.pending.take() {
            if buf != self.last_saved && atomic_write_text(&self.path, &buf) {
                self.last_saved = buf;
            }
        }
        self.since = None;
    }

    fn pump(&mut self) {
        if let Some(t0) = self.since {
            if t0.elapsed() >= REC_SAVE_MIN_GAP {
                self.flush();
            }
        }
    }

    fn flush_bounded(self) {
        let Some(buf) = self.pending else { return };
        if buf == self.last_saved {
            return;
        }
        let path = self.path;
        let (tx, rx) = mpsc::channel();
        thread::spawn(move || {
            let _ = tx.send(atomic_write_text(&path, &buf));
        });
        let _ = rx.recv_timeout(Duration::from_millis(1500));
    }
}

fn start_watchers(storage: Option<&Path>, old: &mut Vec<crate::db::DirWatcher>) -> Vec<crate::db::DirWatcher> {
    for w in old.iter() {
        w.stop();
    }
    old.clear();
    let mut out = Vec::new();
    if let Some(ds) = storage {
        for sub in ["session", "message"] {
            let d = ds.join(sub);
            if d.is_dir() {
                out.push(crate::db::DirWatcher::start(d));
            }
        }
    }
    out
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum ChainStep { Poll, WaitNext }

struct ScannerState {
    scan_fail: i32,
    reset_cycle: i32,
    last_scan_ts: f64,
    burst_left: i32,
    backoff_until: f64,
    step: ChainStep,
    due: Instant,
    waiting_outcome: bool,
    storage: Option<PathBuf>,
    watchers: Vec<crate::db::DirWatcher>,
    reloc_running: bool,
    reloc_last_ts: f64,
    reloc_tx: mpsc::Sender<Option<PathBuf>>,
    reloc_rx: mpsc::Receiver<Option<PathBuf>>,
    records: BTreeMap<String, Map<String, Value>>,
    rec_saver: RecSaver,
}

impl ScannerState {
    fn schedule(&mut self, step: ChainStep, after_ms: u64) {
        self.step = step;
        self.due = Instant::now() + Duration::from_millis(after_ms);
        self.waiting_outcome = false;
    }

    fn on_uia_restarted(&mut self) {
        self.scan_fail = 0;
        self.schedule(ChainStep::Poll, 200);
    }

    fn tick(&mut self, now: Instant, gate: &GateMonitor, exec: &UiaExecutor, toasts: &mut ToastManager) {
        while let Ok(root) = self.reloc_rx.try_recv() {
            self.reloc_running = false;
            if let Some(new_root) = root {
                self.storage = Some(new_root.clone());
                let mut old_v = std::mem::take(&mut self.watchers);
                self.watchers = start_watchers(Some(&new_root), &mut old_v);
            }
        }

        while let Ok(out) = exec.receiver().try_recv() {
            self.finish_poll(out, gate, exec, toasts);
        }

        if self.waiting_outcome {
            if now >= self.due {
                self.schedule(ChainStep::Poll, 0);
            }
            return;
        }
        if now < self.due {
            return;
        }
        let now_epoch = sys::now_unix();
        match self.step {
            ChainStep::Poll => {
                let hwnd = uia_mon::wechat_hwnd();
                if hwnd == 0 {
                    self.last_scan_ts = now_epoch;
                    self.burst_left = 0;
                    self.schedule(ChainStep::WaitNext, NO_WECHAT_GAP_MS);
                    return;
                }
                gate.kick(hwnd, false, false);
                let submitted = exec.submit_poll(hwnd);
                if !submitted && !exec.is_alive() {
                    self.schedule(ChainStep::Poll, 500);
                    return;
                }
                self.waiting_outcome = true;
                self.due = now + Duration::from_millis(15000);
            }
            ChainStep::WaitNext => {
                if now_epoch < self.backoff_until {
                    let ms = ((self.backoff_until - now_epoch) * 1000.0).max(10.0) as u64 + 10;
                    self.schedule(ChainStep::WaitNext, ms);
                    return;
                }
                if crate::db::consume_wake_if_debounced(now_epoch, DEBOUNCE_SEC) {
                    self.burst_left = BURST_SCANS;
                    self.schedule(ChainStep::Poll, 0);
                    return;
                }
                if self.burst_left > 0 {
                    self.burst_left -= 1;
                    self.schedule(ChainStep::Poll, BURST_GAP_MS);
                    return;
                }
                if self.watchers.is_empty() && now_epoch - self.last_scan_ts >= NO_WATCH_POLL_SEC {
                    self.schedule(ChainStep::Poll, 0);
                    return;
                }
                self.schedule(ChainStep::WaitNext, IDLE_TICK_MS);
            }
        }
    }

    fn kick_reloc(&mut self, _reason: &str) {
        let now_epoch = sys::now_unix();
        if self.reloc_running {
            return;
        }
        if self.reloc_last_ts > 0.0 && now_epoch - self.reloc_last_ts < RELOC_MIN_GAP {
            return;
        }
        self.reloc_running = true;
        self.reloc_last_ts = now_epoch;
        let tx = self.reloc_tx.clone();
        thread::spawn(move || {
            let got = crate::db::find_db_storage(true);
            let _ = tx.send(got);
        });
    }

    fn finish_poll(&mut self, out: uia_mon::PollOutcome, gate: &GateMonitor, exec: &UiaExecutor, toasts: &mut ToastManager) {
        let hwnd = out.hwnd;
        let sessions_opt = out.sessions;
        let bad_round = match &sessions_opt {
            None => true,
            Some(v) => v.is_empty(),
        };
        let mut next_retry = false;
        let mut next_backoff = false;
        if bad_round {
            self.scan_fail += 1;
            if UIA_RECHECK_AT.contains(&self.scan_fail) {
                gate.kick(hwnd, false, true);
            }
            if self.scan_fail == RELOC_AT {
                self.kick_reloc(&format!("连续 {} 轮扫不到会话", self.scan_fail));
            }
            next_retry = true;
            if self.scan_fail >= MAX_COM_ERRORS {
                self.reset_cycle += 1;
                exec.submit_reset(format!("连续扫不到会话，第 {} 次重置", self.reset_cycle));
                self.scan_fail = 0;
                if self.reset_cycle >= 3 {
                    next_backoff = true;
                }
            }
        } else if let Some(sessions) = sessions_opt {
            self.reset_cycle = 0;
            self.scan_fail = 0;
            gate.kick(hwnd, true, false);
            gate.confirm(hwnd);
            self.apply_sessions(&sessions, toasts);
        }

        self.last_scan_ts = sys::now_unix();
        if next_backoff {
            self.backoff_until = sys::now_unix() + RESET_BACKOFF_MS / 1000.0;
        }
        if next_retry {
            self.schedule(ChainStep::Poll, FAIL_RETRY_MS);
        } else {
            self.schedule(ChainStep::WaitNext, 0);
        }
    }

    fn apply_sessions(&mut self, sessions: &[Session], toasts: &mut ToastManager) {
        for s in sessions {
            let user = s.user.as_str();
            let msg = s.msg.as_str();
            let cur_u = uia_mon::unread_num(&s.unread);
            let prev = self.records.get(user);
            let prev_u = prev.and_then(|m| m.get("u")).and_then(|v| v.as_i64());
            let prev_m = prev.and_then(|m| m.get("m")).and_then(|v| v.as_str());
            let is_new = uia_mon::is_new_msg(prev_u, cur_u);
            let is_rp = toast::is_redpacket(msg) && (prev_m.map(|pm| pm != msg).unwrap_or(true) || is_new);

            let mut entry = Map::new();
            entry.insert("m".into(), Value::String(msg.to_string()));
            entry.insert("u".into(), json!(cur_u));
            self.records.insert(user.to_string(), entry);

            if !is_new && !is_rp {
                continue;
            }
            if uia_mon::BLACK_LIST.contains(&user) {
                continue;
            }
            if is_rp {
                let un = s.unread.replace("条未读", "");
                let title = if un.chars().all(|c| c.is_ascii_digit()) && !un.is_empty() {
                    format!("{}({})", user, un)
                } else {
                    user.to_string()
                };
                toasts.show_redpacket(&title, msg);
                continue;
            }
            if s.raw.contains("免打扰") || s.unread.is_empty() {
                continue;
            }
            let un = s.unread.replace("条未读", "");
            let title = if un.chars().all(|c| c.is_ascii_digit()) && !un.is_empty() {
                format!("{}({})", user, un)
            } else {
                user.to_string()
            };
            let body: String = if msg.chars().count() > 50 {
                format!("{}...", msg.chars().take(50).collect::<String>())
            } else {
                msg.to_string()
            };
            toasts.show_normal(&title, &body);
        }
        let buf = dump_records(&self.records);
        self.rec_saver.mark(buf);
    }
}

fn ensure_panel(panel: &mut Option<Panel>, show: bool, ui_tx: &mpsc::Sender<UiCmd>, gate: &GateMonitor) {
    if panel.is_none() {
        *panel = Some(Panel::new(ui_tx.clone(), gate.clone()));
    }
    if show {
        if let Some(p) = panel.as_mut() {
            p.show();
        }
    }
}

pub fn run_background(show_panel: bool, want_hint: bool) -> i32 {
    set_dpi_awareness();
    hide_and_free_console();
    unsafe {
        let _ = wcn_time_begin_period(1);
    }

    // 单实例互斥体：CreateMutexW 返回非空也可能是已存在的同名互斥体，必须查 ERROR_ALREADY_EXISTS(183)。
    let h_mutex = unsafe {
        sys::CreateMutexW(std::ptr::null_mut(), 0, sys::to_wide(MUTEX_NAME).as_ptr())
    };
    if h_mutex == 0 {
        return 1;
    }
    if unsafe { sys::GetLastError() } == 183 {
        unsafe { wcn_close_handle(h_mutex); }
        return 0;
    }

    let _ = fs::create_dir_all(app_paths::data_dir());
    let pid_path = pid_file();
    let _ = fs::write(&pid_path, std::process::id().to_string().as_bytes());

    // 清理旧安装包 + 20s 后再清一轮
    update::cleanup_installed_setups();
    update::cleanup_installed_setups_later(20);

    // 自启自愈（禁止系统写时跳过）
    if app_paths::sys_writes_allowed() {
        thread::spawn(|| {
            autostart::heal_auto_start();
            wc_login::task::heal_wechat_autologin();
        });
    }

    settings::init_theme_from_settings();
    let mut flags0 = Map::new();
    flags0.insert("exit_requested".into(), Value::Bool(false));
    flags0.insert("panel_quit".into(), Value::Bool(false));
    settings::patch_settings(&flags0);

    // 预热一次弹窗底图缓存
    let s_scale = draw::display_scale();
    let _ = toast::render_normal_full("WeChatNotifier", "预热", None, None, s_scale);

    // 判重记录与定时合并落盘
    let (records, raw_saved) = load_records(&records_file());
    let rec_saver = RecSaver { last_saved: raw_saved, pending: None, since: None, path: records_file() };

    let (reloc_tx, reloc_rx) = mpsc::channel();
    let initial_ds = crate::db::find_db_storage(false);
    let mut empty_watchers: Vec<crate::db::DirWatcher> = Vec::new();
    let watchers = start_watchers(initial_ds.as_deref(), &mut empty_watchers);
    let mut scan = ScannerState {
        scan_fail: 0, reset_cycle: 0, last_scan_ts: 0.0, burst_left: 0, backoff_until: 0.0,
        step: ChainStep::Poll, due: Instant::now(), waiting_outcome: false,
        storage: initial_ds, watchers,
        reloc_running: false, reloc_last_ts: 0.0, reloc_tx, reloc_rx,
        records, rec_saver,
    };

    // 门禁监控：正常模式真改 gate 内存；隔离禁写模式只 dry_run 探测不改内存。
    let gate = GateMonitor::new(!app_paths::sys_writes_allowed());
    let mut uia_exec = UiaExecutor::start();

    // 托盘
    resources::ensure_extracted();
    let icon_path = resources::resolve_icon();
    let hide_tray0 = settings::load_settings().get("hide_tray").and_then(|v| v.as_bool()).unwrap_or(false);
    let mut last_hide_tray = hide_tray0;
    let (mut tray_opt, tray_rx): (Option<TrayIcon>, Option<mpsc::Receiver<TrayEvent>>) = match TrayIcon::start(TrayConfig {
        icon: icon_path,
        tooltip: format!("WeChatNotifier {}", settings::ver_text()).chars().take(127).collect::<String>(),
        hidden: hide_tray0,
        ..Default::default()
    }) {
        Ok((t, rx)) => (Some(t), Some(rx)),
        Err(_) => (None, None),
    };

    let mut toasts = ToastManager::default();
    let mut hub = DialogHub::new();
    let (ui_tx, ui_rx) = mpsc::channel::<UiCmd>();
    let mut panel: Option<Panel> = None;
    if show_panel {
        ensure_panel(&mut panel, true, &ui_tx, &gate);
    }

    let mut hint_due = if want_hint { Some(Instant::now() + Duration::from_millis(700)) } else { None };
    let mut last_exit_check = Instant::now() - Duration::from_millis(1500);
    let mut last_wake_check = Instant::now();
    let mut last_tray_sync = Instant::now();
    let mut last_uia_check = Instant::now();
    let mut uia_next_restart = Instant::now();
    let mut quit = false;
    let mut install_launched = false;

    while !quit {
        sys::pump_messages_nonblocking();
        let events = sys::take_window_events();

        for ev in &events {
            if let Some(p) = panel.as_mut() {
                p.handle_event(ev, &mut hub);
            }
        }
        toasts.pump_with(&events);
        hub.dispatch(&events);

        // 面板/取色窗投递的高层命令
        while let Ok(cmd) = ui_rx.try_recv() {
            match cmd {
                UiCmd::HidePanel => {
                    if let Some(p) = panel.as_mut() {
                        p.hide();
                    }
                }
                UiCmd::QuitAll => {
                    let mut m = Map::new();
                    m.insert("exit_requested".into(), Value::Bool(true));
                    m.insert("panel_quit".into(), Value::Bool(true));
                    settings::patch_settings(&m);
                    quit = true;
                }
                UiCmd::ApplyColor { rgb, alpha } => {
                    let mut d = settings::theme_custom_clean(&Value::Object(settings::get_theme_custom()));
                    d.insert("toast".into(), json!([rgb.0, rgb.1, rgb.2]));
                    d.insert("toast_a".into(), json!(alpha));
                    settings::patch_one("theme_custom", Value::Object(d.clone()));
                    settings::apply_theme(None, Some(d));
                }
                UiCmd::ResetColor => {
                    settings::patch_one("theme_custom", json!({}));
                    settings::apply_theme(None, Some(Map::new()));
                }
                UiCmd::StartUpdate { urls, sha, size, ver } => {
                    ensure_panel(&mut panel, false, &ui_tx, &gate);
                    if let Some(p) = panel.as_mut() {
                        p.start_download(urls, sha, size, ver, &mut hub);
                    }
                }
                UiCmd::InstallNow { path } => {
                    let fname = path.file_name().map(|s| s.to_string_lossy().to_string()).unwrap_or_default();
                    let target = update::parse_setup_version(&fname);
                    let _ = update::mark_update_pending(&target, &path);
                    if update::spawn_updater_installer(&path) {
                        install_launched = true;
                        quit = true;
                    } else {
                        let dir = path.parent().map(|p| p.to_path_buf()).unwrap_or_else(update::update_temp_dir);
                        hub.show_card(
                            ChoiceOpts::new("无法开始安装", "静默安装器未能启动", "可直接打开安装包手动安装")
                                .life(15000).close_btn(false)
                                .with_buttons(vec![
                                    DialogButton::new("打开安装包路径", DialogAction::call(move || {
                                        let _ = update::open_dir(&dir.to_string_lossy());
                                    }), true),
                                    DialogButton::noop("知道了", false),
                                ]),
                        );
                    }
                }
                UiCmd::ColorTestPopup { rgb, alpha } => {
                    toasts.show_test("WeChatNotifier", "这是一条测试弹窗", Some(rgb), Some(alpha));
                }
            }
        }

        // 托盘事件
        if let Some(rx) = tray_rx.as_ref() {
            while let Ok(ev) = rx.try_recv() {
                match ev {
                    TrayEvent::OpenPanel => ensure_panel(&mut panel, true, &ui_tx, &gate),
                    TrayEvent::HiddenChanged(hide) => {
                        // 面板开关锁定期间发出的异步 set_hidden 回声不能回写 settings，
                        // 否则会覆盖开关刚写入的最新目标值。仅托盘右键菜单触发的非锁定变更才落盘。
                        let panel_switch_locked = panel.as_ref().map(|p| p.sw_locked("sw_tray")).unwrap_or(false);
                        if !panel_switch_locked {
                            settings::patch_one("hide_tray", Value::Bool(hide));
                        }
                        last_hide_tray = hide;
                        if let Some(t) = tray_opt.as_ref() {
                            t.set_hidden(hide);
                        }
                    }
                    TrayEvent::Exit => {
                        let mut m = Map::new();
                        m.insert("exit_requested".into(), Value::Bool(true));
                        m.insert("panel_quit".into(), Value::Bool(true));
                        settings::patch_settings(&m);
                        quit = true;
                    }
                }
            }
        }

        let now = Instant::now();
        // 面板未创建时由后台代收 wake_panel；面板已建时由 panel.tick 的 _poll_flags 处理
        if now.duration_since(last_wake_check).as_millis() >= 300 {
            last_wake_check = now;
            if panel.is_none() {
                let s = settings::load_settings_polled();
                if s.get("wake_panel").and_then(|v| v.as_bool()).unwrap_or(false) {
                    settings::patch_one("wake_panel", Value::Bool(false));
                    ensure_panel(&mut panel, true, &ui_tx, &gate);
                }
            }
        }
        // 每轮同步托盘图标真实可见性，供托盘开关 worker 实时等待「图标真正生效或消失」。
        if let Some(t) = tray_opt.as_ref() {
            crate::panel::TRAY_ICON_LIVE.store(t.icon_visible(), std::sync::atomic::Ordering::Release);
            crate::panel::TRAY_ICON_LIVE_KNOWN.store(true, std::sync::atomic::Ordering::Release);
        }
        // 面板切换托盘开关后同步到托盘图标；并回写 tray_actual_on（80ms 快同步，替代原 500ms 慢轮询）
        if now.duration_since(last_tray_sync).as_millis() >= 80 {
            last_tray_sync = now;
            let s = settings::load_settings_polled();
            let hide = s.get("hide_tray").and_then(|v| v.as_bool()).unwrap_or(false);
            if hide != last_hide_tray {
                last_hide_tray = hide;
                if let Some(t) = tray_opt.as_ref() {
                    t.set_hidden(hide);
                }
            }
            if let Some(p) = panel.as_mut() {
                // 开关真实状态只认托盘里图标真实在不在，不认意图值。
                p.tray_actual_on = match tray_opt.as_ref() {
                    Some(t) if t.hwnd() != 0 => Some(t.icon_visible()),
                    _ => None,
                };
            }
        }

        // UIA 工作线程存活监督：COM 初始化失败/线程退出时自动重建（冷却 30s 防死循环重建）。
        if now.duration_since(last_uia_check).as_secs() >= 2 {
            last_uia_check = now;
            if !uia_exec.is_alive() {
                if now >= uia_next_restart {
                    app_paths::log_info("[UIA] 检测到 UIA 工作线程已退出，自动重建执行器");
                    uia_exec = UiaExecutor::start();
                    uia_next_restart = now + Duration::from_secs(30);
                    if uia_exec.is_alive() {
                        scan.on_uia_restarted();
                    }
                }
            } else {
                uia_next_restart = now;
            }
        }

        // _check_exit（每 1~2s 轮询 exit_requested 标志）
        if now.duration_since(last_exit_check).as_millis() >= 2000 {
            last_exit_check = now;
            let raw = settings::load_settings_raw();
            if raw.get("exit_requested").and_then(|v| v.as_bool()).unwrap_or(false) {
                let _ = settings::patch_one("exit_requested", Value::Bool(false));
                quit = true;
            }
        }

        if let Some(due) = hint_due {
            if now >= due {
                toasts.show_hint();
                hint_due = None;
            }
        }

        if let Some(p) = panel.as_mut() {
            p.tick(&mut hub, &mut toasts);
        }
        scan.tick(now, &gate, &uia_exec, &mut toasts);
        scan.rec_saver.pump();

        // 有可见面板/弹窗/卡片/取色窗或待发提醒时保持 4ms 满帧节拍；
        // 纯后台静默期放宽到 16ms（UI 事件泵仍照常轮询，扫描按绝对 Instant 截止时间调度不受影响），
        // 减少常驻后台无界面时的空转唤醒。
        let ui_active = panel.as_ref().map(|p| p.is_visible()).unwrap_or(false)
            || toasts.active_count() > 0
            || hint_due.is_some()
            || hub.has_card()
            || hub.has_picker()
            || hub.progress.as_ref().map(|c| c.surf.is_alive()).unwrap_or(false);
        thread::sleep(Duration::from_millis(if ui_active { 4 } else { 16 }));
    }

    // ── 退出收尾 ──
    if install_launched {
        // 安装器已拉起：立即清理 UI 与托盘并结束进程，释放 exe 文件锁供覆盖安装；
        // 退出前同样落盘缓冲聊天记录（对齐原版 _install_now 先 rec.stop() 再退出）。
        hub.close_all();
        toasts.close_all();
        if let Some(p) = panel.as_mut() {
            p.close_all_surf();
        }
        if let Some(mut t) = tray_opt.take() {
            t.stop();
        }
        let mut m = Map::new();
        m.insert("panel_quit".into(), Value::Bool(true));
        m.insert("exit_requested".into(), Value::Bool(false));
        settings::patch_settings(&m);
        for w in scan.watchers.iter() {
            w.stop();
        }
        let _ = fs::remove_file(&pid_path);
        scan.rec_saver.flush_bounded();
        unsafe {
            wcn_close_handle(h_mutex);
        }
        std::process::exit(0);
    }

    hub.close_all();
    toasts.close_all();
    if let Some(p) = panel.as_mut() {
        p.close_all_surf();
    }
    if let Some(mut t) = tray_opt.take() {
        t.stop();
    }
    let mut m_end = Map::new();
    m_end.insert("panel_quit".into(), Value::Bool(true));
    m_end.insert("exit_requested".into(), Value::Bool(false));
    settings::patch_settings(&m_end);
    for w in scan.watchers.iter() {
        w.stop();
    }
    let _ = fs::remove_file(&pid_path);
    scan.rec_saver.flush_bounded();
    unsafe {
        wcn_close_handle(h_mutex);
    }
    std::process::exit(0);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dump_records_compact_and_roundtrip() {
        let mut recs = BTreeMap::new();
        let mut m = Map::new();
        m.insert("m".into(), Value::String("hi".into()));
        m.insert("u".into(), json!(2));
        recs.insert("张三".into(), m);
        let s = dump_records(&recs);
        assert!(s.starts_with("{\n  \"张三\": {\"m\":\"hi\",\"u\":2}"));
        assert!(serde_json::from_str::<Value>(&s).is_ok());
    }
}
