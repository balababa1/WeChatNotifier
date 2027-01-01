//! 微信 Accessibility gate 的定位与读写，替代 `wechat_uia.py` 的内存部分与
//! `wx_uia_gate.py` 全篇。
//!
//! # 这套东西在干嘛
//!
//! 微信 4.x 的会话列表走 Qt 无障碍树。树默认是"关着"的——微信只在检测到
//! 有读屏软件时才把控件树物化出来。微信内部用一个单字节开关控制这件事，
//! 这个开关就是 gate：`Weixin.dll` 里某个可写数据段上的 1 字节，值为 1 时
//! 控件树可用。所以本 crate 做三件事：
//!
//! 1. 找到那个字节在哪（[`scan`]：特征码 + RIP 相对 xref 排序 + 版本兜底表）；
//! 2. 读它，不为 1 就写 1 并回读确认（[`check_and_activate`] / [`ensure`]）；
//! 3. 把"哪个版本的哪个地址真的管用"记进缓存，下次毫秒级直达（[`cache`]）。
//!
//! # 上层调用契约
//!
//! - UIA 主循环每轮先读会话列表；读到了就传 `tree_ready = true`，
//!   本 crate 直接返回 `skipped`，**不碰进程内存**（正常路径零开销）。
//! - 读不到才传 `tree_ready = false`，此时才可能触发一次 198MB 的 DLL 扫描，
//!   扫描结果落缓存，同一版本永不再扫。
//! - 主线程确认控件树真的可用后，调 [`mark_verified`] 把生效地址固化。
//!
//! # 与 Python 版的行为差异
//!
//! | 项 | Python | 本 crate |
//! |---|---|---|
//! | gate 字节越界 | 读到 `None` 就跳过 | 写前用模块大小显式拒绝并告警 |
//! | 句柄释放 | `try/finally` | RAII，panic 也不泄漏 |
//! | xref 识别 | 正则猜 ModRM | `iced-x86` 真解码 |
//! | 扫描 | 单线程 | `rayon` 分块并行 |
//!
//! 状态字符串、消息文案、缓存文件格式与 Python 版保持字节级兼容，便于老版本
//! 升级后直接复用已有 `gate_cache.json`。

pub mod cache;
pub mod pe;
pub mod proc;
pub mod scan;

use std::path::Path;
use std::sync::Mutex;

pub use cache::{default_cache_path, GateCache, VersionEntry};
pub use scan::{ACTIVE_RVA_BY_VERSION, QACCESSIBLE_CORE_STRING};

/// `prepare` 成功，候选已就绪。
pub const ST_OK: &str = "ok";
/// gate 值本来就是 1，跳过修改。
pub const ST_ALREADY: &str = "already";
/// gate 值不是 1，已写入 1 并回读确认。
pub const ST_PATCHED: &str = "patched";
/// 只读模式：值不为 1 但没有写入。
pub const ST_READONLY: &str = "readonly";
/// 该版本 DLL 找不到 gate 字节。
pub const ST_NO_GATE: &str = "no_gate";
/// 读不到微信进程 / 没有 Weixin.dll / 权限不足。
pub const ST_NO_PROC: &str = "no_proc";
/// 写失败或回读不为 1。
pub const ST_FAILED: &str = "failed";
/// 控件树已可用，未读取字节（省掉 198MB 扫描）。
pub const ST_SKIPPED: &str = "skipped";

/// 日志回调。传 `None` 表示静默。
pub type Logger<'a> = Option<&'a dyn Fn(&str)>;

#[inline]
fn log(logger: Logger<'_>, line: &str) {
    if let Some(f) = logger {
        f(line);
    }
}

/// 门控结果。字段与 Python 返回的 dict 一一对应。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GateResult {
    pub state: &'static str,
    pub value: Option<u8>,
    pub rva: Option<u32>,
    pub dll: String,
    pub msg: String,
}

impl GateResult {
    fn new(state: &'static str) -> Self {
        Self {
            state,
            value: None,
            rva: None,
            dll: String::new(),
            msg: String::new(),
        }
    }

    fn with_msg(mut self, msg: impl Into<String>) -> Self {
        self.msg = msg.into();
        self
    }

    /// 是否属于"控件树本就可用 / 已为 1"，调用方可以继续读控件树。
    pub fn is_ready(&self) -> bool {
        matches!(self.state, ST_ALREADY | ST_PATCHED | ST_SKIPPED)
    }
}

/// `prepare` 的结果。`state == ST_OK` 才可进入 [`ensure`]。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PrepareResult {
    pub state: &'static str,
    pub base: usize,
    pub dll: String,
    pub rvas: Vec<u32>,
    pub msg: String,
}

/// `peek_gate` 返回的轻量状态。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PeekResult {
    /// `on` / `off` / `stale` / `no_proc` / `unknown`
    pub state: &'static str,
    pub value: Option<u8>,
    pub rva: Option<u32>,
    pub dll: String,
    pub msg: String,
}

// ---------------------------------------------------------------- 模块缓存

#[derive(Debug, Clone)]
struct CachedModule {
    pid: u32,
    base: usize,
    size: u32,
    dll: String,
    rvas: Vec<u32>,
}

const MAX_MODULE_CACHE: usize = 8;

static MODULE_CACHE: Mutex<Vec<CachedModule>> = Mutex::new(Vec::new());

fn cached_module(pid: u32) -> Option<CachedModule> {
    MODULE_CACHE
        .lock()
        .ok()
        .and_then(|c| c.iter().find(|m| m.pid == pid).cloned())
}

fn remember_module(module: CachedModule) {
    if let Ok(mut list) = MODULE_CACHE.lock() {
        list.retain(|m| m.pid != module.pid);
        if list.len() >= MAX_MODULE_CACHE {
            list.clear();
        }
        list.push(module);
    }
}

/// 忘掉某个进程的缓存（微信重启 / 切号后调用）。
pub fn forget_pid(pid: u32) {
    if let Ok(mut list) = MODULE_CACHE.lock() {
        list.retain(|m| m.pid != pid);
    }
}

/// 取微信模块信息，命中缓存直接返回。
fn module_of(pid: u32, cache_path: Option<&Path>) -> Option<CachedModule> {
    if let Some(m) = cached_module(pid) {
        return Some(m);
    }
    let module = proc::weixin_module(pid)?;
    let rvas = scan::candidates_for(Path::new(&module.path), cache_path);
    let cached = CachedModule {
        pid,
        base: module.base,
        size: module.size,
        dll: module.path.clone(),
        rvas,
    };
    remember_module(cached.clone());
    Some(cached)
}

// ---------------------------------------------------------------- 入口

/// 读 gate 字节，只读不改，给上层做状态展示 / 排障用。
pub fn peek_gate(pid: u32, cache_path: Option<&Path>) -> PeekResult {
    let mut out = PeekResult {
        state: "unknown",
        value: None,
        rva: None,
        dll: String::new(),
        msg: String::new(),
    };
    let Some(module) = module_of(pid, cache_path) else {
        out.state = "stale";
        out.msg = "微信进程里没有 Weixin.dll".into();
        return out;
    };
    out.dll = module.dll.clone();
    if module.rvas.is_empty() {
        forget_pid(pid);
        out.state = "unknown";
        out.msg = "无 gate 候选地址".into();
        return out;
    }
    let Some(handle) = proc::open_process(pid) else {
        forget_pid(pid);
        out.state = "no_proc";
        out.msg = format!(
            "OpenProcess 失败（err={}）：与微信权限/完整性级别不一致，不要以管理员身份运行",
            proc::last_error()
        );
        return out;
    };
    for rva in &module.rvas {
        if !proc::rva_in_module(*rva, module.size) {
            continue;
        }
        if let Some(value) = proc::read_byte(&handle, module.base + *rva as usize) {
            out.value = Some(value);
            out.rva = Some(*rva);
            out.state = if value == 1 { "on" } else { "off" };
            out.msg = format!("gate 值={value}");
            return out;
        }
    }
    out.state = "unknown";
    out.msg = "所有候选都读不到".into();
    out
}

/// 主判定：控件树已可用就直接跳过；否则读 gate，不为 1 则写 1 并回读。
///
/// 参数语义与 Python 版 `check_and_activate` 完全一致：
///
/// - `tree_ready`：调用方当前**已经能读到** mmui 会话列表吗？`true` 时只报告不改写，
///   并省掉 198MB 扫描（正常路径零开销）。
/// - `tree_ready_probe`：本地无缓存候选时，扫描之前再问一次"控件树可用了吗"，
///   可用就跳过首次扫描。
/// - `cancel`：返回 `true` 则尽快收工（微信已退出 / 切号）。每轮候选前后都会检查。
/// - `cache_path`：缓存文件覆盖（测试用）。
/// - `dry_run`：只读模式，值不为 1 也不写。
pub fn check_and_activate(
    pid: u32,
    logger: Logger<'_>,
    tree_ready: bool,
    tree_ready_probe: Option<&dyn Fn() -> bool>,
    cancel: Option<&dyn Fn() -> bool>,
    cache_path: Option<&Path>,
    dry_run: bool,
) -> GateResult {
    let cancelled = || cancel.map(|f| f()).unwrap_or(false);

    if cancelled() {
        return GateResult::new(ST_FAILED).with_msg("已取消");
    }

    // 先走缓存路径：命中缓存就完全不碰扫描。
    let cached_hit = cached_module(pid).filter(|m| !m.rvas.is_empty());

    let module = match cached_hit {
        Some(m) => m,
        None => {
            let Some(raw) = proc::weixin_module(pid) else {
                return GateResult::new(ST_NO_PROC)
                    .with_msg("微信进程里没有 Weixin.dll（未登录 / 位数不一致）");
            };
            let dll_path = raw.path.clone();

            if tree_ready {
                // 主线程已经能读到会话列表 = 控件树本就物化，无需碰进程内存，
                // 也不必为"读值"去扫 198MB 的 Weixin.dll
                return GateResult::new(ST_SKIPPED)
                    .with_msg("控件树已可用，跳过判定与修改");
            }

            let identity = cache::dll_identity(Path::new(&dll_path));
            let cache = cache::load(
                cache_path
                    .map(Path::to_path_buf)
                    .unwrap_or_else(default_cache_path)
                    .as_path(),
            );
            let has_cache = cache
                .get(&identity)
                .and_then(|e| e.candidates.as_ref())
                .map(|v| !v.is_empty())
                .unwrap_or(false);

            if !has_cache {
                if let Some(probe) = tree_ready_probe {
                    let ready = std::panic::catch_unwind(std::panic::AssertUnwindSafe(probe))
                        .unwrap_or(false);
                    if ready {
                        return GateResult::new(ST_SKIPPED)
                            .with_msg("控件树已可用，跳过判定与扫描");
                    }
                }
            }

            let rvas = scan::candidates_for(Path::new(&dll_path), cache_path);
            if rvas.is_empty() {
                return GateResult::new(ST_NO_GATE)
                    .with_msg("该版本 Weixin.dll 未匹配到 gate 特征，也无版本兜底");
            }
            let cached = CachedModule {
                pid,
                base: raw.base,
                size: raw.size,
                dll: dll_path,
                rvas,
            };
            remember_module(cached.clone());
            cached
        }
    };

    // 缓存命中时仍要尊重 tree_ready（上层已经读到了就不用再动内存）。
    if tree_ready {
        return GateResult::new(ST_SKIPPED).with_msg("控件树已可用，跳过判定与修改");
    }

    let Some(handle) = proc::open_process(pid) else {
        return GateResult::new(ST_NO_PROC).with_msg(format!(
            "OpenProcess 失败（err={}）：脚本与微信权限/完整性级别不一致，不要以管理员身份运行",
            proc::last_error()
        ));
    };

    let mut result = GateResult::new(ST_FAILED);
    result.dll = module.dll.clone();

    for rva in &module.rvas {
        if cancelled() {
            result.msg = "已取消".into();
            return result;
        }
        if !proc::rva_in_module(*rva, module.size) {
            log(
                logger,
                &format!("[UIA] gate 候选 0x{rva:X} 越界（模块大小 0x{:X}），拒绝读写", module.size),
            );
            continue;
        }
        let address = module.base + *rva as usize;
        let current = proc::read_byte(&handle, address);
        log(
            logger,
            &format!(
                "[UIA] gate 候选 0x{rva:X} 当前值={}",
                current.map(|v| v.to_string()).unwrap_or_else(|| "读不到".into())
            ),
        );
        let Some(current) = current else {
            continue;
        };
        result.value = Some(current);
        result.rva = Some(*rva);

        if current == 1 {
            result.state = ST_ALREADY;
            result.msg = "gate 已为 1，跳过修改".into();
            return result;
        }
        if dry_run {
            log(
                logger,
                &format!("[UIA] 只读模式：gate 值={current}，按流程本应写入 1，本次不写"),
            );
            result.state = ST_READONLY;
            result.msg = format!("只读模式：gate 值={current}，未修改");
            return result;
        }
        if !proc::write_byte(&handle, address, 1) {
            log(logger, &format!("[UIA] gate 0x{rva:X} 写入失败（内存保护？）"));
            continue;
        }
        let back = proc::read_byte(&handle, address);
        if back == Some(1) {
            result.state = ST_PATCHED;
            result.msg = format!("gate {current} -> 1 写入成功");
            return result;
        }
        log(
            logger,
            &format!(
                "[UIA] gate 0x{rva:X} 回读={}，未生效，尝试下一个候选",
                back.map(|v| v.to_string()).unwrap_or_else(|| "读不到".into())
            ),
        );
    }

    result.msg = "所有候选均未写入成功".into();
    result
}

/// 两段式第一步：只读准备，拿到 DLL 路径与排好序的候选 RVA，不写进程内存。
pub fn prepare(pid: u32, cache_path: Option<&Path>, logger: Logger<'_>) -> PrepareResult {
    let mut out = PrepareResult {
        state: ST_NO_PROC,
        base: 0,
        dll: String::new(),
        rvas: Vec::new(),
        msg: String::new(),
    };
    let Some(module) = proc::weixin_module(pid) else {
        out.msg = "进程里没有 Weixin.dll（未登录 / 未加载 / 位数不一致）".into();
        return out;
    };
    out.base = module.base;
    out.dll = module.path.clone();

    let rvas = scan::candidates_for(Path::new(&module.path), cache_path);
    if rvas.is_empty() {
        out.state = ST_NO_GATE;
        out.msg = "该版本 Weixin.dll 未匹配到 gate 特征，也无版本兜底".into();
        return out;
    }
    out.state = ST_OK;
    out.rvas = rvas.clone();
    remember_module(CachedModule {
        pid,
        base: module.base,
        size: module.size,
        dll: module.path,
        rvas,
    });
    if let Some(version) = Path::new(&out.dll)
        .parent()
        .and_then(|p| p.file_name())
        .map(|n| n.to_string_lossy().into_owned())
    {
        log(
            logger,
            &format!("[UIA] {version} 版本候选就绪，共 {} 个", out.rvas.len()),
        );
    }
    out
}

/// 两段式第二步：读 gate 字节，为 1 跳过，不为 1 则写 1 并回读确认。
///
/// `rvas` 不传则本函数自行定位（可能触发一次扫描）。
pub fn ensure(
    pid: u32,
    rvas: Option<&[u32]>,
    cache_path: Option<&Path>,
    dry_run: bool,
    logger: Logger<'_>,
) -> GateResult {
    let module = match proc::weixin_module(pid) {
        Some(m) => m,
        None => {
            return GateResult::new(ST_NO_PROC)
                .with_msg("进程里没有 Weixin.dll（未登录 / 未加载 / 位数不一致）");
        }
    };
    let owned;
    let rvas: &[u32] = match rvas {
        Some(list) if !list.is_empty() => list,
        _ => {
            owned = scan::candidates_for(Path::new(&module.path), cache_path);
            if owned.is_empty() {
                return GateResult::new(ST_NO_GATE)
                    .with_msg("该版本 Weixin.dll 未匹配到 gate 特征，也无版本兜底");
            }
            &owned
        }
    };

    let Some(handle) = proc::open_process(pid) else {
        return GateResult::new(ST_NO_PROC).with_msg(format!(
            "OpenProcess 失败（err={}）：与微信权限/完整性级别不一致，不要以管理员身份运行",
            proc::last_error()
        ));
    };

    let mut result = GateResult::new(ST_FAILED);
    result.dll = module.path.clone();

    for rva in rvas {
        if !proc::rva_in_module(*rva, module.size) {
            log(
                logger,
                &format!("[UIA] gate 候选 0x{rva:X} 越界（模块大小 0x{:X}），拒绝读写", module.size),
            );
            continue;
        }
        let address = module.base + *rva as usize;
        let current = proc::read_byte(&handle, address);
        log(
            logger,
            &format!(
                "[UIA] gate 候选 0x{rva:X} 当前值={}",
                current.map(|v| v.to_string()).unwrap_or_else(|| "读不到".into())
            ),
        );
        let Some(current) = current else {
            continue;
        };
        result.value = Some(current);
        result.rva = Some(*rva);
        if current == 1 {
            result.state = ST_ALREADY;
            result.msg = "gate 已为 1，跳过修改".into();
            return result;
        }
        if dry_run {
            result.state = ST_READONLY;
            result.msg = format!("只读模式：gate 值={current}，未修改");
            return result;
        }
        if !proc::write_byte(&handle, address, 1) {
            log(logger, &format!("[UIA] gate 0x{rva:X} 写入失败（内存保护？）"));
            continue;
        }
        let back = proc::read_byte(&handle, address);
        if back == Some(1) {
            result.state = ST_PATCHED;
            result.msg = format!("gate {current} -> 1 写入成功");
            return result;
        }
        log(
            logger,
            &format!(
                "[UIA] gate 0x{rva:X} 回读={}，未生效，尝试下一个候选",
                back.map(|v| v.to_string()).unwrap_or_else(|| "读不到".into())
            ),
        );
    }

    result.msg = "所有候选均未写入成功".into();
    result
}

/// 把 gate 写回 0（收起控件树）。仅用于手动排障，正常流程不调用。
///
/// 返回 `"off"`（改到了）/ `"idle"`（本来就是 0 或读不到）/ [`ST_NO_PROC`]。
pub fn restore_off(pid: u32, cache_path: Option<&Path>, logger: Logger<'_>) -> &'static str {
    let Some(module) = proc::weixin_module(pid) else {
        return ST_NO_PROC;
    };
    let Some(handle) = proc::open_process(pid) else {
        return ST_NO_PROC;
    };
    for rva in scan::candidates_for(Path::new(&module.path), cache_path) {
        if !proc::rva_in_module(rva, module.size) {
            continue;
        }
        let address = module.base + rva as usize;
        if proc::read_byte(&handle, address) == Some(1) {
            proc::write_byte(&handle, address, 0);
            log(logger, &format!("[UIA] gate 0x{rva:X}: 1 -> 0"));
            return "off";
        }
    }
    "idle"
}

/// 主线程确认控件树真的可用后固化生效地址，下次优先命中它。
pub fn mark_verified(dll_path: &Path, rva: u32, cache_path: Option<&Path>) {
    scan::mark_verified(dll_path, rva, cache_path);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ready_states() {
        for st in [ST_ALREADY, ST_PATCHED, ST_SKIPPED] {
            assert!(GateResult::new(st).is_ready(), "{st}");
        }
        for st in [ST_FAILED, ST_NO_PROC, ST_NO_GATE, ST_READONLY] {
            assert!(!GateResult::new(st).is_ready(), "{st}");
        }
    }

    #[test]
    fn missing_pid_reports_no_proc() {
        // PID 0 不可能是微信：必须返回 no_proc 而不是 panic。
        let r = check_and_activate(0, None, false, None, None, None, true);
        assert_eq!(r.state, ST_NO_PROC);
        assert!(!r.is_ready());
    }

    #[test]
    fn cancel_wins_before_probe() {
        let r = check_and_activate(0, None, false, None, Some(&|| true), None, false);
        assert_eq!(r.msg, "已取消");
    }

    #[test]
    fn prepare_missing_pid() {
        let p = prepare(0, None, None);
        assert_eq!(p.state, ST_NO_PROC);
        assert!(p.rvas.is_empty());
    }

    #[test]
    fn forget_is_idempotent() {
        forget_pid(424242);
        forget_pid(424242);
        assert!(cached_module(424242).is_none());
    }
}
