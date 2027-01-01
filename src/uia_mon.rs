//! UIA 会话读取、gate 判定状态机与专用 UIA 线程执行器。
//!
//! 对齐 Python v0.4.1 `wechat_notifier.py` 的 `read_sessions` / `_uia_gate_*` /
//! `_uia_exec_*` / `_probe_uia_ready`。所有 UIA COM 对象只在 `UiaExecutor` 线程内创建和使用，
//! 主线程与后台调度通过消息传递交互，不跨线程传 COM 指针。

use std::collections::{HashMap, VecDeque};
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use wc_gate::{self, GateResult, PeekResult};
use wc_uia::com::Uia;
use wc_uia::elem;
use wc_uia::find::{children_of, find_first, Budget};
use wc_uia::session::{parse_session, Session};
use windows::Win32::UI::Accessibility::IUIAutomationElement;

pub const BLACK_LIST: [&str; 6] = ["服务号", "公众号", "文件传输助手", "折叠的聊天", "服务通知", "微信团队"];

#[link(name = "user32")]
extern "system" {
    fn GetWindowThreadProcessId(hwnd: isize, lpdwprocessid: *mut u32) -> u32;
}

pub fn window_pid(hwnd: isize) -> u32 {
    if hwnd == 0 {
        return 0;
    }
    let mut pid = 0u32;
    unsafe { GetWindowThreadProcessId(hwnd, &mut pid) };
    pid
}

pub fn wechat_hwnd() -> isize {
    wc_uia::window::wechat_window_handle().map(|h| h.0 as isize).unwrap_or(0)
}

fn hms_now() -> String {
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() + 8 * 3600)
        .unwrap_or(0) % 86400;
    format!("{:02}:{:02}:{:02}", secs / 3600, (secs % 3600) / 60, secs % 60)
}

pub fn unread_num(unread_text: &str) -> i64 {
    // UTF-8 多字节字符不会含 ASCII 数字字节，按字节扫数字零分配；
    // 数字间空白仍按 Unicode char::is_whitespace 判定，与原 Vec<char> 口径完全一致。
    if unread_text.is_empty() {
        return -1;
    }
    let bytes = unread_text.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i].is_ascii_digit() {
            let mut n: i64 = 0;
            while i < bytes.len() && bytes[i].is_ascii_digit() {
                n = n.saturating_mul(10).saturating_add((bytes[i] - b'0') as i64);
                i += 1;
            }
            let mut rest = &unread_text[i..];
            while let Some(c) = rest.chars().next() {
                if c.is_whitespace() {
                    rest = &rest[c.len_utf8()..];
                } else {
                    break;
                }
            }
            if rest.starts_with('条') {
                return n;
            }
        } else {
            i += 1;
        }
    }
    -1
}

/// 对齐原版 `_is_new_msg`：prev_u 为 None 时看当前未读 >= 1，否则仅认未读数增加。
pub fn is_new_msg(prev_u: Option<i64>, cur_u: i64) -> bool {
    match prev_u {
        None => cur_u >= 1,
        Some(p) => cur_u > p,
    }
}

/// 线程私有的 UIA 扫描器（缓存会话表 COM 指针，禁止跨线程使用）。
pub struct UiaScanner {
    uia: Uia,
    cached_table: Option<IUIAutomationElement>,
    pub empty_streak: usize,
    pub empty_trace: VecDeque<(String, String)>,
    pub last_cache_hit: bool,
}

impl UiaScanner {
    pub fn new() -> Result<Self, String> {
        let uia = Uia::new().map_err(|e| format!("UIA 初始化失败: {e}"))?;
        Ok(Self {
            uia,
            cached_table: None,
            empty_streak: 0,
            empty_trace: VecDeque::with_capacity(50),
            last_cache_hit: false,
        })
    }

    pub fn reset(&mut self, reason: &str) {
        self.cached_table = None;
        wc_common::log_info!("[COM] 重建 UIA 连接 | {reason}");
        if let Ok(u) = Uia::new() {
            self.uia = u;
        }
    }

    fn note_empty(&mut self, reason: &str) {
        self.empty_streak += 1;
        if self.empty_trace.len() >= 50 {
            self.empty_trace.pop_front();
        }
        self.empty_trace.push_back((hms_now(), reason.to_string()));
    }

    fn enum_cells(&self, table: &IUIAutomationElement) -> Vec<Session> {
        let mut out = Vec::new();
        for c in children_of(self.uia.raw(), table) {
            // 同一元素只查一次 ControlType，少一次 UIA COM 往返
            let is_item = match elem::control_type(&c) {
                Ok(t) => t.0 == 50007 || elem::control_type_name(t) == "ListItemControl",
                Err(_) => false,
            };
            if !is_item {
                continue;
            }
            if elem::class_name(&c).unwrap_or_default() != "mmui::ChatSessionCell" {
                continue;
            }
            if let Ok(name) = elem::name(&c) {
                if let Some(p) = parse_session(&name) {
                    out.push(p);
                }
            }
        }
        out
    }

    fn find_table(&self, parent: &IUIAutomationElement) -> Option<IUIAutomationElement> {
        let budget = Budget::new(20, 1000);
        let (t1, _) = find_first(self.uia.raw(), parent, budget, |el| {
            elem::name(el).map(|n| n == "会话").unwrap_or(false)
                && elem::class_name(el).map(|c| c == "mmui::XTableView").unwrap_or(false)
        });
        if let Some(t) = t1 {
            if elem::exists(&t) {
                return Some(t);
            }
        }
        let (t2, _) = find_first(self.uia.raw(), parent, budget, |el| {
            elem::name(el).map(|n| n == "会话").unwrap_or(false)
        });
        if let Some(t) = t2 {
            if elem::exists(&t) {
                return Some(t);
            }
        }
        None
    }

    /// 对齐原版 `read_sessions`：缓存快路径 → HWND 直连 → 根控件兜底。
    /// `None` = COM 层异常/无结果，`Some(vec![])` = 会话列表为空。
    pub fn read_sessions(&mut self, hwnd: isize) -> Option<Vec<Session>> {
        self.last_cache_hit = false;

        if let Some(t) = self.cached_table.clone() {
            // Python L3300-3315：Exists 为 False 直接 break（不睡 20ms 重试、不清 _cached_table）；
            // 枚举正常返回空列表同样立即 break 转后续流程，只有 COM 异常才重试/丢缓存。
            if elem::exists(&t) && elem::control_type(&t).is_ok() {
                let ss = self.enum_cells(&t);
                if !ss.is_empty() {
                    self.last_cache_hit = true;
                    self.empty_streak = 0;
                    return Some(ss);
                }
            }
        }

        if hwnd != 0 {
            if let Ok(mw) = self.uia.element_from_handle(hwnd) {
                let mcls = elem::class_name(&mw).unwrap_or_default();
                if mcls == "mmui::MainWindow" {
                    if let Some(t) = self.find_table_named_only(&mw) {
                        let ss = self.enum_cells(&t);
                        if !ss.is_empty() {
                            self.cached_table = Some(t);
                            self.empty_streak = 0;
                            return Some(ss);
                        }
                        self.note_empty("直连会话表存在但无会话项");
                    } else {
                        self.note_empty("直连未找到会话表 mmui::XTableView");
                    }
                } else {
                    self.note_empty(&format!("HWND 直连类名不是 mmui::MainWindow: {mcls:?}"));
                }
            }
        }

        let root = match self.uia.root_element() {
            Ok(r) if elem::exists(&r) => r,
            _ => return None,
        };
        let mut mainwin = None;
        let walker = unsafe { self.uia.raw().ControlViewWalker() };
        let kids: Vec<IUIAutomationElement> = match &walker {
            Ok(w) => wc_uia::find::collect_children(w, &root),
            Err(_) => Vec::new(),
        };
        for c in kids {
            if elem::class_name(&c).unwrap_or_default() == "mmui::MainWindow" {
                mainwin = Some(c);
                break;
            }
        }
        let mainwin = match mainwin {
            Some(m) => m,
            None => {
                // Python L3355-3376：仅当 GetChildren 枚举异常时才回退 HWND 直连；
                // 枚举正常但没找到 mmui::MainWindow 直接返回 None。
                if walker.is_err() && hwnd != 0 {
                    match self.uia.element_from_handle(hwnd) {
                        Ok(h) if elem::exists(&h) => h,
                        _ => {
                            self.note_empty("根控件下未找到 mmui::MainWindow");
                            return None;
                        }
                    }
                } else {
                    self.note_empty("根控件下未找到 mmui::MainWindow");
                    return None;
                }
            }
        };
        if !elem::exists(&mainwin) {
            self.note_empty("主窗口句柄已失效");
            return None;
        }
        // 重新取一次可写绑定避免上面的 mut 告警
        let mw_ref = &mainwin;

        let table = match self.find_table(mw_ref) {
            Some(t) => t,
            None => {
                self.note_empty("主窗口下未找到会话列表控件");
                return Some(Vec::new());
            }
        };
        let sessions = self.enum_cells(&table);
        self.cached_table = Some(table);
        if sessions.is_empty() {
            self.note_empty("会话表枚举结果为空");
        } else {
            self.empty_streak = 0;
        }
        Some(sessions)
    }

    fn find_table_named_only(&self, mw: &IUIAutomationElement) -> Option<IUIAutomationElement> {
        self.find_table(mw)
    }
}

// ---------------- gate 判定状态机 ----------------

const GATE_RETRY_SECS: f64 = 3600.0;
const GATE_RECHECK_TIMEOUT: Duration = Duration::from_secs(30);
const GATE_PENDING_TIMEOUT: Duration = Duration::from_secs(30);
const RETRYABLE_STATES: [&str; 3] = ["failed", "no_gate", "no_proc"];
const STABLE_STATES: [&str; 3] = ["already", "patched", "skipped"];

#[derive(Debug, Clone)]
pub struct GateRec {
    pub state: String,
    pub value: Option<u8>,
    pub rva: Option<u32>,
    pub dll: String,
    pub msg: String,
    pub ts: Instant,
    pub checked_ts: Option<Instant>,
    pub tree_ready: bool,
    pub confirmed: bool,
    pub rechecking: bool,
    pub rechecking_ts: Option<Instant>,
}

#[derive(Clone)]
pub struct GateMonitor {
    inner: Arc<Mutex<HashMap<u32, GateRec>>>,
    dry_run: bool,
}

impl GateMonitor {
    pub fn new(dry_run: bool) -> Self {
        Self { inner: Arc::new(Mutex::new(HashMap::new())), dry_run }
    }

    pub fn snapshot(&self, pid: u32) -> Option<GateRec> {
        self.inner.lock().ok()?.get(&pid).cloned()
    }

    pub fn tree_ready(&self, pid: u32) -> bool {
        self.inner.lock().ok().and_then(|m| m.get(&pid).map(|r| r.tree_ready)).unwrap_or(false)
    }

    pub fn kick(&self, hwnd: isize, tree_ready: bool, force: bool) {
        let pid = window_pid(hwnd);
        if pid == 0 {
            return;
        }
        let mut spawn = false;
        let mut spawn_recheck = false;
        {
            let mut map = match self.inner.lock() {
                Ok(m) => m,
                Err(_) => return,
            };
            if map.len() > 4 {
                let others: Vec<u32> = map.keys().filter(|&&p| p != pid).copied().collect();
                for p in others {
                    map.remove(&p);
                }
            }
            let now = Instant::now();
            match map.get_mut(&pid) {
                None => {
                    map.insert(pid, GateRec {
                        state: "pending".into(), value: None, rva: None, dll: String::new(),
                        msg: String::new(), ts: now, checked_ts: None,
                        tree_ready, confirmed: false, rechecking: false, rechecking_ts: None,
                    });
                    spawn = true;
                }
                Some(rec) => {
                    if tree_ready {
                        rec.tree_ready = true;
                    }
                    let state = rec.state.clone();
                    if state == "pending" {
                        // worker 线程启动失败或中途异常退出时不能把 pending 永久卡死：30s 超时后允许重拉。
                        if now.saturating_duration_since(rec.ts) < GATE_PENDING_TIMEOUT {
                            return;
                        }
                        rec.ts = now;
                        spawn = true;
                    } else {
                        if rec.rechecking {
                            if let Some(rt) = rec.rechecking_ts {
                                if now.saturating_duration_since(rt) < GATE_RECHECK_TIMEOUT {
                                    return;
                                }
                            }
                            rec.rechecking = false;
                        }
                        if RETRYABLE_STATES.contains(&state.as_str()) && now.saturating_duration_since(rec.ts).as_secs_f64() > GATE_RETRY_SECS {
                            rec.state = "pending".into();
                            rec.ts = now;
                            spawn = true;
                        } else if STABLE_STATES.contains(&state.as_str()) && force {
                            rec.rechecking = true;
                            rec.rechecking_ts = Some(now);
                            spawn_recheck = true;
                        }
                    }
                }
            }
        }
        if spawn {
            self.spawn_worker(pid);
        } else if spawn_recheck {
            self.spawn_recheck(pid);
        }
    }

    fn spawn_worker(&self, pid: u32) {
        let me = self.clone();
        thread::Builder::new().name(format!("gate-{pid}")).spawn(move || {
            let tree_ready = me.tree_ready(pid);
            let probe = |pid_ref: &u32| -> bool {
                me.inner.lock().ok().and_then(|m| m.get(pid_ref).map(|r| r.tree_ready)).unwrap_or(false)
            };
            let logger = |m: &str| wc_common::log_info!("{m}");
            let p2 = pid;
            let probe_closure = move || probe(&p2);
            let res: GateResult = wc_gate::check_and_activate(
                pid,
                Some(&logger),
                tree_ready,
                Some(&probe_closure),
                None,
                None,
                me.dry_run,
            );
            if let Ok(mut map) = me.inner.lock() {
                let prev = map.get(&pid).cloned();
                map.insert(pid, GateRec {
                    state: res.state.to_string(),
                    value: res.value,
                    rva: res.rva,
                    dll: res.dll,
                    msg: res.msg,
                    ts: Instant::now(),
                    checked_ts: Some(Instant::now()),
                    tree_ready: prev.as_ref().map(|r| r.tree_ready).unwrap_or(false),
                    confirmed: prev.as_ref().map(|r| r.confirmed).unwrap_or(false),
                    rechecking: false,
                    rechecking_ts: None,
                });
            }
        }).ok();
    }

    fn spawn_recheck(&self, pid: u32) {
        let me = self.clone();
        thread::Builder::new().name(format!("gate-recheck-{pid}")).spawn(move || {
            let res: PeekResult = wc_gate::peek_gate(pid, None);
            let st = res.state;
            if st == "off" || st == "unknown" {
                if let Ok(mut map) = me.inner.lock() {
                    if let Some(rec) = map.get_mut(&pid) {
                        rec.state = "pending".into();
                        rec.ts = Instant::now();
                        rec.rechecking = false;
                        rec.tree_ready = false;
                    }
                }
                me.spawn_worker(pid);
                return;
            }
            if let Ok(mut map) = me.inner.lock() {
                if let Some(rec) = map.get_mut(&pid) {
                    rec.rechecking = false;
                    rec.checked_ts = Some(Instant::now());
                    if st == "on" {
                        rec.value = Some(1);
                        if res.rva.is_some() {
                            rec.rva = res.rva;
                            rec.dll = res.dll.clone();
                        }
                    } else {
                        map.remove(&pid);
                    }
                }
            }
        }).ok();
    }

    /// 控件树读到会话后把生效地址固化到缓存（对齐 `_uia_gate_confirm`）。
    pub fn confirm(&self, hwnd: isize) {
        let pid = window_pid(hwnd);
        if pid == 0 {
            return;
        }
        let to_mark = {
            let mut map = match self.inner.lock() {
                Ok(m) => m,
                Err(_) => return,
            };
            match map.get_mut(&pid) {
                Some(rec) if rec.state == "patched" && !rec.confirmed && rec.rva.is_some() && !rec.dll.is_empty() => {
                    rec.confirmed = true;
                    (Path::new(&rec.dll).to_path_buf(), rec.rva.unwrap())
                }
                _ => return,
            }
        };
        wc_gate::mark_verified(&to_mark.0, to_mark.1, None);
    }

    pub fn gate_dir_note(&self) -> &'static str {
        if self.dry_run { "只读 dry_run" } else { "生产读写" }
    }
}

// ---------------- 专用 UIA 单线程执行器 ----------------

pub struct PollOutcome {
    pub hwnd: isize,
    pub sessions: Option<Vec<Session>>,
    pub cost_secs: f64,
    pub cache_hit: bool,
}

enum UiaJob {
    Poll { hwnd: isize },
    Reset(String),
    Probe { hwnd: isize, reply: mpsc::SyncSender<Option<Vec<Session>>> },
}

struct UiaExecShared {
    tx: mpsc::Sender<UiaJob>,
    rx_results: mpsc::Receiver<PollOutcome>,
    poll_busy: Arc<AtomicBool>,
    alive: Arc<AtomicBool>,
}

/// 线程退出（含 unwind）时自动清除 alive 标志，供主循环监督重启。
struct UiaAliveGuard(Arc<AtomicBool>);
impl Drop for UiaAliveGuard {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Release);
    }
}

pub struct UiaExecutor {
    shared: Arc<UiaExecShared>,
}

impl UiaExecutor {
    pub fn start() -> Arc<Self> {
        let (tx, rx) = mpsc::channel::<UiaJob>();
        let (tx_results, rx_results) = mpsc::channel::<PollOutcome>();
        let tx_results_t = tx_results.clone();
        let poll_busy = Arc::new(AtomicBool::new(false));
        let poll_busy_t = Arc::clone(&poll_busy);
        let alive = Arc::new(AtomicBool::new(true));
        let alive_t = Arc::clone(&alive);
        let spawned = thread::Builder::new().name("uia-exec".into()).spawn(move || {
            let _alive_guard = UiaAliveGuard(alive_t);
            let mut scanner = match UiaScanner::new() {
                Ok(s) => s,
                Err(e) => {
                    wc_common::log_error!("UIA 线程初始化失败: {e}");
                    return;
                }
            };
            let mut pending: VecDeque<UiaJob> = VecDeque::new();
            loop {
                let job = if let Some(j) = pending.pop_front() {
                    j
                } else {
                    match rx.recv() {
                        Ok(j) => j,
                        Err(_) => break,
                    }
                };
                match job {
                    UiaJob::Poll { hwnd } => {
                        // 只在等待控制消息之前合并积压 Poll，其余顺序严格先进先出
                        let mut latest_hwnd = hwnd;
                        let mut extra_ctrl = VecDeque::new();
                        while let Ok(j) = rx.try_recv() {
                            match j {
                                UiaJob::Poll { hwnd: h2 } => latest_hwnd = h2,
                                other => extra_ctrl.push_back(other),
                            }
                        }
                        // 先处理控制消息，再做最新一次会话读取，保证 Probe 排在 Poll 后语义可预期
                        for j in extra_ctrl {
                            pending.push_back(j);
                        }
                        poll_busy_t.store(false, Ordering::Release);
                        let t0 = Instant::now();
                        // 单轮异常不能拖死整个 UIA 线程：捕获 unwind 后按失败轮走既有退避/重置逻辑。
                        let (sessions, cache_hit) = match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                            let s = scanner.read_sessions(latest_hwnd);
                            (s, scanner.last_cache_hit)
                        })) {
                            Ok(v) => v,
                            Err(_) => {
                                scanner.last_cache_hit = false;
                                scanner.cached_table = None;
                                wc_common::log_error!("[UIA] 单轮会话读取发生 panic，已隔离并回退失败轮");
                                (None, false)
                            }
                        };
                        let cost = t0.elapsed().as_secs_f64();
                        let _ = tx_results_t.send(PollOutcome {
                            hwnd: latest_hwnd, sessions, cost_secs: cost, cache_hit,
                        });
                    }
                    other => {
                        if std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                            handle_control(&mut scanner, other);
                        })).is_err() {
                            wc_common::log_error!("[UIA] 控制消息处理发生 panic，已隔离");
                        }
                    }
                }
            }
        });
        if let Err(e) = spawned {
            alive.store(false, Ordering::Release);
            wc_common::log_error!("UIA 线程创建失败: {e}");
        }
        Arc::new(Self {
            shared: Arc::new(UiaExecShared { tx, rx_results, poll_busy, alive }),
        })
    }

    /// 工作线程是否存活（启动初始化失败、意外退出、panic 退出均为 false）。
    pub fn is_alive(&self) -> bool {
        self.shared.alive.load(Ordering::Acquire)
    }

    pub fn receiver(&self) -> &mpsc::Receiver<PollOutcome> {
        &self.shared.rx_results
    }

    /// 已有排队/在跑的 Poll 时合并本次请求（返回 false）。
    pub fn submit_poll(&self, hwnd: isize) -> bool {
        if self.shared.poll_busy.load(Ordering::Acquire) {
            return false;
        }
        self.shared.poll_busy.store(true, Ordering::Release);
        if self.shared.tx.send(UiaJob::Poll { hwnd }).is_err() {
            self.shared.poll_busy.store(false, Ordering::Release);
            return false;
        }
        true
    }

    pub fn submit_reset(&self, reason: impl Into<String>) {
        let _ = self.shared.tx.send(UiaJob::Reset(reason.into()));
    }

    pub fn probe_once(&self, hwnd: isize, timeout: Duration) -> Option<Vec<Session>> {
        let (rtx, rrx) = mpsc::sync_channel(1);
        if self.shared.tx.send(UiaJob::Probe { hwnd, reply: rtx }).is_err() {
            return None;
        }
        rrx.recv_timeout(timeout).unwrap_or(None)
    }

    /// 对齐 `_probe_uia_ready`：返回 `(状态码, 说明)`。
    pub fn probe_ready(&self, gate: &GateMonitor, hwnd: isize) -> (&'static str, String) {
        if hwnd == 0 {
            return ("no_wechat", "窗口句柄为空".into());
        }
        let pid = window_pid(hwnd);
        if pid != 0 && gate.tree_ready(pid) {
            return ("ok", "gate 就绪".into());
        }
        let mut last = "实探返回空".to_string();
        for (i, gap_ms) in [0u64, 400, 500].iter().enumerate() {
            if *gap_ms > 0 {
                thread::sleep(Duration::from_millis(*gap_ms));
            }
            if let Some(s) = self.probe_once(hwnd, Duration::from_secs(5)) {
                if !s.is_empty() {
                    return ("ok", format!("实探非空（第 {} 次）", i + 1));
                }
                last = "实探返回空".into();
            } else {
                last = "实探超时".into();
            }
        }
        ("no_uia", last)
    }
}

fn handle_control(scanner: &mut UiaScanner, job: UiaJob) {
    match job {
        UiaJob::Reset(_) => scanner.reset("执行器收到重建请求"),
        UiaJob::Probe { hwnd, reply } => {
            let s = scanner.read_sessions(hwnd);
            let _ = reply.send(s);
        }
        UiaJob::Poll { .. } => {}
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unread_num_parsing() {
        assert_eq!(unread_num(""), -1);
        assert_eq!(unread_num("3条未读"), 3);
        assert_eq!(unread_num("[12条] 某人"), 12);
        assert_eq!(unread_num("[10 条]"), 10);
        assert_eq!(unread_num("免打扰"), -1);
        assert_eq!(unread_num("2026-3条未读"), 3);
        assert_eq!(unread_num("99"), -1);
        assert_eq!(unread_num("\u{3000}15\u{00A0}条"), 15);
        assert_eq!(unread_num(&format!("{}条", "9".repeat(40))), i64::MAX);
    }

    #[test]
    fn new_msg_rules_match_python() {
        assert!(is_new_msg(None, 1));
        assert!(!is_new_msg(None, 0));
        assert!(!is_new_msg(None, -1));
        assert!(is_new_msg(Some(2), 3));
        assert!(!is_new_msg(Some(2), 2));
        assert!(!is_new_msg(Some(2), 1));
    }
}
