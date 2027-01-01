//! 自动登录主流程：逐行为对齐 Python `wxlogin_core.py` 的 `run` / `classify_ex` /
//! `_start_warm` / `_warm_gate_worker` / `_gate_fallback`。
//!
//! 关键语义（此前版本有偏差，现已按原版修正）：
//! - 先拿单实例互斥体 `Local\WeChatAutoLogin.SingleInstance`，已有实例在跑直接返回 `0`；
//! - 找微信路径失败或拉起失败返回 `2`；点击前超时返回 `4`；点击后 8 秒未进主窗口返回 `3`；
//! - 点击走 `win::post_click`（WM_MOUSEMOVE/LBUTTONDOWN/LBUTTONUP 消息 + 60ms 间隔），**不走 UIA Invoke**；
//! - 门控兜底只在「窗口存在但 UIA 既认不出类名也找不到按钮」的连续盲区满 3s 后触发；
//!   候选 RVA 由独立预热线程提前只读扫描（不写进程内存、不碰 UIA），主循环绝不现场阻塞扫 198MB DLL；
//! - 成功激活（`ST_PATCHED`）调用 `wc_gate::mark_verified` 固化 RVA，并清 `blind_since` 给 UIA 重判机会。

use crate::consts::*;
use crate::log_line;
use crate::uia_login::Probe;
use std::collections::HashMap;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum State {
    Noproc,
    Loggedin,
    Login,
    Unknown,
}

impl State {
    pub fn code(self) -> &'static str {
        match self {
            State::Noproc => "noproc",
            State::Loggedin => "loggedin",
            State::Login => "login",
            State::Unknown => "unknown",
        }
    }

    pub fn label_cn(self) -> &'static str {
        match self {
            State::Noproc => "未运行",
            State::Loggedin => "已登录",
            State::Login => "登录窗口",
            State::Unknown => "未识别",
        }
    }
}

/// 纯数据窗口快照，用于可单测的分类决策。
#[derive(Debug, Clone)]
pub struct WinClassFact {
    pub hwnd: isize,
    pub uia_class: Option<String>,
}

/// 第一段纯判定（对应 `classify_ex` 前 4 步）：无进程 / 无窗口 / 主窗口类名 / 登录窗口类名。
/// 返回 `None` 表示类名都没认出，需要继续查按钮。
pub fn classify_by_class(
    pids: &[u32],
    wins: &[WinClassFact],
) -> Option<(State, Option<isize>, bool)> {
    if pids.is_empty() {
        return Some((State::Noproc, None, false));
    }
    if wins.is_empty() {
        return Some((State::Unknown, None, false));
    }
    for w in wins {
        if let Some(cls) = w.uia_class.as_deref() {
            if MAIN_CLASSES.iter().any(|c| *c == cls) {
                return Some((State::Loggedin, Some(w.hwnd), false));
            }
        }
    }
    for w in wins {
        if let Some(cls) = w.uia_class.as_deref() {
            if LOGIN_CLASSES.iter().any(|c| *c == cls) {
                return Some((State::Login, Some(w.hwnd), false));
            }
        }
    }
    None
}

/// 第二段纯判定（对应 `classify_ex` 找按钮之后的大面积兜底与 blind 判定）。
/// `btn_win` 为已发现「进入微信」按钮的首个窗口 hwnd（若有）；`areas` 为各窗口客户区面积。
pub fn classify_fallback(
    areas: &[(isize, i64)],
    btn_win: Option<isize>,
) -> (State, Option<isize>, bool) {
    if let Some(h) = btn_win {
        return (State::Login, Some(h), false);
    }
    let mut best: Option<(isize, i64)> = None;
    for &(h, a) in areas {
        if best.map(|(_, ba)| a > ba).unwrap_or(true) {
            best = Some((h, a));
        }
    }
    if let Some((h, a)) = best {
        if a > LOGIN_MAX_AREA {
            return (State::Loggedin, Some(h), false);
        }
        return (State::Unknown, Some(h), true);
    }
    (State::Unknown, None, true)
}

fn classify_ex(probe: &mut Option<Probe>, pids: &[u32]) -> (State, Option<isize>, bool) {
    if pids.is_empty() {
        return (State::Noproc, None, false);
    }
    let wins = crate::win::visible_windows_of(pids);
    if wins.is_empty() {
        return (State::Unknown, None, false);
    }
    if probe.is_none() {
        *probe = Probe::new();
    }
    let facts: Vec<WinClassFact> = wins
        .iter()
        .map(|&h| WinClassFact {
            hwnd: h,
            uia_class: probe.as_ref().and_then(|p| p.uia_class(h)),
        })
        .collect();
    if let Some(res) = classify_by_class(pids, &facts) {
        return res;
    }

    // 类名不认，查「进入微信」按钮（找到第一个即返回，与 Python 循环一致）。
    let mut btn_win: Option<isize> = None;
    if let Some(p) = probe.as_ref() {
        for &h in &wins {
            if p.find_login_button(h).is_some() {
                btn_win = Some(h);
                break;
            }
        }
    }
    let areas: Vec<(isize, i64)> = wins.iter().map(|&h| (h, crate::win::window_area(h) as i64)).collect();
    classify_fallback(&areas, btn_win)
}

// ── 门控预热（只读 DLL 扫描，独立线程，绝不阻塞 UIA 主循环） ─────────────────

#[derive(Default, Clone)]
struct WarmSlot {
    pid: Option<u32>,
    rvas: Vec<u32>,
}

struct GateWarm {
    enabled: bool,
    slot: Arc<Mutex<WarmSlot>>,
    stop: Arc<AtomicBool>,
    handle: Option<JoinHandle<()>>,
}

impl GateWarm {
    fn new(enabled: bool) -> Self {
        Self {
            enabled,
            slot: Arc::new(Mutex::new(WarmSlot::default())),
            stop: Arc::new(AtomicBool::new(true)),
            handle: None,
        }
    }

    /// 对应 `_start_warm`：停掉旧线程的循环标志（不 join 等它扫完，避免主线程卡顿），起新预热线程。
    fn start(&mut self) {
        if !self.enabled {
            return;
        }
        self.stop.store(true, Ordering::SeqCst);
        self.handle = None;
        let stop = Arc::new(AtomicBool::new(false));
        self.stop = stop.clone();
        let slot = Arc::clone(&self.slot);
        self.handle = std::thread::Builder::new()
            .name("wx-gate-warm".into())
            .spawn(move || warm_worker(stop, slot))
            .ok();
    }

    fn thread_alive(&self) -> bool {
        self.handle.as_ref().map(|h| !h.is_finished()).unwrap_or(false)
    }

    fn clear_slot(&self) {
        if let Ok(mut s) = self.slot.lock() {
            s.pid = None;
            s.rvas.clear();
        }
    }

    fn stop_now(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
    }
}

fn warm_worker(stop: Arc<AtomicBool>, slot: Arc<Mutex<WarmSlot>>) {
    while !stop.load(Ordering::SeqCst) {
        for pid in crate::proc::weixin_pids() {
            if stop.load(Ordering::SeqCst) {
                return;
            }
            let got = wc_gate::prepare(pid, None, None);
            if !got.rvas.is_empty() {
                if let Ok(mut s) = slot.lock() {
                    s.pid = Some(pid);
                    s.rvas = got.rvas;
                }
                return;
            }
        }
        // 0.5s 休眠，分片检查停止标志保证线程尽快退出。
        for _ in 0..10 {
            if stop.load(Ordering::SeqCst) {
                return;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
    }
}

/// 对应 `_gate_fallback(ctx, blind_since, now, pids)`：
/// 返回新的 `blind_since`（Some 表示仍在累计计时，None 表示清零重计）。
fn gate_fallback(
    warm: &mut GateWarm,
    blind_since: Option<Instant>,
    now: Instant,
    pids: &[u32],
    tried: &mut HashMap<u32, u32>,
) -> Option<Instant> {
    if !warm.enabled {
        return None;
    }
    let Some(bs) = blind_since else { return Some(now) };
    if now.duration_since(bs).as_secs_f64() < GATE_FALLBACK_AFTER {
        return Some(bs);
    }

    let (slot_pid, rvas) = warm
        .slot
        .lock()
        .map(|s| (s.pid, s.rvas.clone()))
        .unwrap_or((None, Vec::new()));

    // 微信重启后旧 PID 失效：清空候选、重开预热。
    if let Some(pid) = slot_pid {
        if !pids.contains(&pid) {
            warm.clear_slot();
            tried.clear();
            warm.start();
            return None;
        }
    }

    if rvas.is_empty() {
        if warm.thread_alive() {
            // 候选还在后台扫，绝不在主循环里阻塞等待。
            return Some(bs);
        }
        warm.start();
        return None;
    }

    let Some(pid) = slot_pid else { return None };
    if tried.get(&pid).copied().unwrap_or(0) >= GATE_MAX_ATTEMPTS {
        return None;
    }
    *tried.entry(pid).or_insert(0) += 1;

    let r = wc_gate::ensure(pid, Some(rvas.as_slice()), None, false, None);
    log_line(&format!("[登录] gate ensure → {}：{}", r.state, r.msg));
    if r.state == wc_gate::ST_NO_PROC {
        // 主进程刚退出或 Weixin.dll 还没加载完：清候选，等预热重扫。
        warm.clear_slot();
        warm.start();
        return None;
    }
    if r.state == wc_gate::ST_PATCHED {
        if let Some(rva) = r.rva {
            if !r.dll.is_empty() {
                wc_gate::mark_verified(Path::new(&r.dll), rva, None);
            }
        }
    }
    None
}

/// 失败留痕：覆盖写 `runtime.log`，格式 `"%Y-%m-%d %H:%M:%S  {code}\n"`，恒定只有一行。
pub fn note_fail(code: i32) {
    let path = crate::files::runtime_log_path();
    let now = crate::win::now_string();
    let _ = std::fs::write(path, format!("{now}  {code}\n"));
}

fn fail(code: i32) -> i32 {
    note_fail(code);
    code
}

/// 自动登录主流程（对齐 `wxlogin_core.run`）。
pub fn run(timeout_sec: f64) -> i32 {
    crate::win::set_dpi_awareness();
    if !crate::proc::acquire_single_instance() {
        log_line("[登录] 已有自动登录实例在运行，本次直接退出");
        return 0;
    }

    let cfg = crate::ini::read_config(&crate::files::config_path());
    let timeout = if cfg.timeout > 0.0 {
        cfg.timeout
    } else if timeout_sec > 0.0 {
        timeout_sec
    } else {
        TOTAL_TIMEOUT
    };

    let Some(exe) = crate::files::resolve_weixin_exe(&cfg.weixin) else {
        log_line("[登录] 没有找到微信安装位置");
        return fail(2);
    };
    if crate::proc::weixin_pids().is_empty() {
        log_line(&format!("[登录] 拉起微信: {exe}"));
        if !crate::proc::launch_weixin(&exe) {
            log_line("[登录] 拉起微信失败");
            return fail(2);
        }
    }

    let gate_enabled = !crate::NO_GATE.load(Ordering::Relaxed);
    let mut warm = GateWarm::new(gate_enabled);
    warm.start();

    let start = Instant::now();
    let mut clicked = false;
    let mut clicked_at = Instant::now();
    let mut blind_since: Option<Instant> = None;
    let mut tried: HashMap<u32, u32> = HashMap::new();
    let mut probe: Option<Probe> = None;

    loop {
        let now = Instant::now();
        if !clicked && now.duration_since(start).as_secs_f64() >= timeout {
            warm.stop_now();
            log_line(&format!("[登录] 超时 {timeout:.0}s 未找到登录入口"));
            return fail(4);
        }
        if clicked && now.duration_since(clicked_at).as_secs_f64() >= POST_CLICK_WAIT {
            warm.stop_now();
            log_line("[登录] 点击后 8 秒仍未进入主窗口");
            return fail(3);
        }

        let pids = crate::proc::weixin_pids();
        let (state, hwnd, blind) = classify_ex(&mut probe, &pids);

        if state == State::Loggedin {
            warm.stop_now();
            log_line("[登录] 已进入主界面，结束");
            return 0;
        }

        if state == State::Login && !clicked {
            if let (Some(h), Some(p)) = (hwnd, probe.as_ref()) {
                if let Some(info) = p.find_login_button(h) {
                    let r = &info.rect;
                    log_line(&format!(
                        "[登录] 投递点击按钮矩形=({},{},{},{}) 屏幕中心=({},{})",
                        r.0, r.1, r.2, r.3, info.center.0, info.center.1
                    ));
                    crate::win::post_click(h, info.center);
                    clicked = true;
                    clicked_at = now;
                }
            }
        }

        if blind && !clicked {
            blind_since = gate_fallback(&mut warm, blind_since, now, &pids, &mut tried);
        } else {
            blind_since = None;
        }

        std::thread::sleep(Duration::from_secs_f64(POLL_INTERVAL));
    }
}

/// 诊断文本：格式逐行对齐 Python `cmd_diagnose`。
/// 门控检查全程使用 `dry_run = true`，绝不往微信进程内存写字节。
pub fn diagnose_text() -> String {
    crate::win::set_dpi_awareness();
    let cfg = crate::ini::read_config(&crate::files::config_path());
    let exe = crate::files::resolve_weixin_exe(&cfg.weixin);
    let mut pids = crate::proc::weixin_pids();
    pids.sort_unstable();

    let mut probe: Option<Probe> = None;
    let (state, hwnd, _) = if !pids.is_empty() {
        classify_ex(&mut probe, &pids)
    } else {
        (State::Noproc, None, false)
    };

    let mut lines: Vec<String> = vec!["诊断信息".into(), String::new()];
    lines.push(format!("DPI 模式：{}", crate::win::dpi_mode()));
    lines.push(format!("微信路径：{}", exe.as_deref().unwrap_or("未找到")));
    lines.push(format!("微信进程数：{}", pids.len()));
    lines.push(format!("当前状态：{}", state.label_cn()));

    if let Some(h) = hwnd {
        let (cw, ch) = crate::win::client_size(h);
        let ucls = probe
            .as_ref()
            .and_then(|p| p.uia_class(h))
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "-".into());
        lines.push(format!("窗口类名：{}", crate::win::class_name(h)));
        lines.push(format!("界面类名：{ucls}"));
        lines.push(format!("客户区：{cw} x {ch}"));
        if state == State::Login {
            if let Some(btn) = probe.as_ref().and_then(|p| p.find_login_button(h)) {
                let r = btn.rect;
                lines.push(format!("按钮矩形：({},{})-({},{})", r.0, r.1, r.2, r.3));
                lines.push(format!("按钮尺寸：{} x {}", r.2 - r.0, r.3 - r.1));
            }
        }
    }

    lines.push(String::new());
    if !pids.is_empty() {
        let mut got: Option<wc_gate::GateResult> = None;
        let mut hit_pid = 0u32;
        for &pid in &pids {
            let cur = wc_gate::ensure(pid, None, None, true, None);
            if cur.state != wc_gate::ST_NO_PROC {
                got = Some(cur);
                hit_pid = pid;
                break;
            }
        }
        match got {
            None => lines.push(format!("控件树 gate：{} 个微信进程都还没加载 Weixin.dll", pids.len())),
            Some(g) => {
                let val = g.value.map(|v| v.to_string()).unwrap_or_else(|| "None".into());
                let rva = g.rva.map(|v| format!("0x{v:X}")).unwrap_or_else(|| "-".into());
                lines.push(format!("控件树 gate：{} / 值={} / RVA={}", g.state, val, rva));
                let msg = if g.msg.is_empty() { "-" } else { g.msg.as_str() };
                lines.push(format!("控件树 gate 说明（pid {hit_pid}）：{msg}"));
            }
        }
    } else {
        lines.push("控件树 gate：未运行，无从判定".into());
    }
    lines.push(format!("屏幕缩放：{}", crate::win::scale_text()));
    lines.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn noproc_and_no_window_not_blind() {
        assert_eq!(classify_by_class(&[], &[]), Some((State::Noproc, None, false)));
        assert_eq!(classify_by_class(&[10], &[]), Some((State::Unknown, None, false)));
    }

    #[test]
    fn logged_class_wins_over_login_class() {
        let wins = vec![
            WinClassFact { hwnd: 1, uia_class: Some("mmui::LoginWindow".into()) },
            WinClassFact { hwnd: 2, uia_class: Some("mmui::MainWindow".into()) },
        ];
        assert_eq!(classify_by_class(&[1], &wins), Some((State::Loggedin, Some(2), false)));
    }

    #[test]
    fn fallback_button_area_and_blind_rules() {
        assert_eq!(classify_fallback(&[(1, 200 * 200)], Some(1)), (State::Login, Some(1), false));
        // 面积超过 800x600 视为已登录，不算 blind
        assert_eq!(classify_fallback(&[(3, 900 * 700)], None), (State::Loggedin, Some(3), false));
        // 小窗且认不出 → unknown + blind=true，hwnd 取面积最大者（Python 取 wins[0]，同为唯一候选）
        assert_eq!(classify_fallback(&[(4, 300 * 400)], None), (State::Unknown, Some(4), true));
        assert_eq!(classify_fallback(&[], None), (State::Unknown, None, true));
    }

    #[test]
    fn fallback_area_tie_picks_first() {
        let r = classify_fallback(&[(10, 500 * 500), (11, 500 * 500)], None);
        assert_eq!(r.1, Some(10));
    }

    #[test]
    fn state_labels_match_python() {
        assert_eq!(State::Noproc.label_cn(), "未运行");
        assert_eq!(State::Loggedin.code(), "loggedin");
        assert_eq!(State::Login.label_cn(), "登录窗口");
        assert_eq!(State::Unknown.label_cn(), "未识别");
    }
}
