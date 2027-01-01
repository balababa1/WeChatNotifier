//! 微信 db_storage 定位、缓存、受限 BFS 扫盘与 WAL 目录文件监听。

#![allow(dead_code)]

use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicIsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Instant, UNIX_EPOCH};

use serde_json::{json, Value};

use crate::app_paths;
use crate::settings;
use crate::sys;

const WAL_STALE_SEC: f64 = 3.0 * 86400.0;

static PROBE_REPORT: Mutex<Vec<String>> = Mutex::new(Vec::new());

fn lock_unpoison<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

fn rec(msg: String) {
    app_paths::log_info(&format!("[定位] {msg}"));
    lock_unpoison(&PROBE_REPORT).push(msg);
}

pub fn take_probe_report() -> Vec<String> {
    std::mem::take(&mut *lock_unpoison(&PROBE_REPORT))
}

pub fn probe_report() -> Vec<String> {
    lock_unpoison(&PROBE_REPORT).clone()
}

fn home_dir() -> PathBuf {
    std::env::var("USERPROFILE").ok().map(PathBuf::from).or_else(|| {
        let hd = std::env::var("HOMEDRIVE").unwrap_or_default();
        let hp = std::env::var("HOMEPATH").unwrap_or_default();
        if !hd.is_empty() || !hp.is_empty() { Some(PathBuf::from(format!("{hd}{hp}"))) } else { None }
    }).unwrap_or_else(|| PathBuf::from("."))
}

fn expand_vars(s: &str) -> String {
    let mut out = String::new();
    let mut rest = s;
    while let Some(start) = rest.find('%') {
        out.push_str(&rest[..start]);
        let after = &rest[start + 1..];
        if let Some(end) = after.find('%') {
            let key = &after[..end];
            if let Ok(val) = std::env::var(key) {
                out.push_str(&val);
            } else {
                out.push('%');
                out.push_str(key);
                out.push('%');
            }
            rest = &after[end + 1..];
        } else {
            out.push('%');
            rest = after;
        }
    }
    out.push_str(rest);
    out
}

fn normpath(s: &str) -> String {
    let s = s.replace('/', "\\");
    let (prefix, tail) = if s.starts_with("\\\\") {
        // UNC \\server\share
        let rest = &s[2..];
        let mut parts = rest.splitn(3, '\\');
        let server = parts.next().unwrap_or("");
        let share = parts.next().unwrap_or("");
        let t = parts.next().unwrap_or("");
        (format!("\\\\{server}\\{share}"), t.to_string())
    } else if s.len() >= 2 && s.as_bytes()[1] == b':' {
        (format!("{}:", &s[..1]), s[2..].trim_start_matches('\\').to_string())
    } else {
        (String::new(), s.trim_start_matches('\\').to_string())
    };
    let rooted = s.starts_with('\\');
    let mut stack: Vec<&str> = Vec::new();
    for seg in tail.split('\\') {
        if seg.is_empty() || seg == "." { continue; }
        if seg == ".." {
            if !stack.is_empty() && stack.last() != Some(&"..") {
                stack.pop();
            } else if !rooted {
                stack.push("..");
            }
        } else {
            stack.push(seg);
        }
    }
    let joined = stack.join("\\");
    if prefix.starts_with("\\\\") {
        if joined.is_empty() { format!("{prefix}\\") } else { format!("{prefix}\\{joined}") }
    } else if prefix.ends_with(':') {
        if joined.is_empty() { format!("{prefix}\\") } else { format!("{prefix}\\{joined}") }
    } else if rooted {
        format!("\\{joined}")
    } else {
        if joined.is_empty() { ".".into() } else { joined }
    }
}

pub fn clean_db_root(v: &Value) -> String {
    let mut s = match v {
        Value::String(s) => s.trim().to_string(),
        _ => String::new(),
    };
    loop {
        let chs: Vec<char> = s.chars().collect();
        if chs.len() >= 2 && chs[0] == *chs.last().unwrap() && (chs[0] == '"' || chs[0] == '\'') {
            let inner: String = chs[1..chs.len() - 1].iter().collect();
            s = inner.trim().to_string();
        } else {
            break;
        }
    }
    if s.is_empty() {
        return String::new();
    }
    if s.starts_with('~') {
        let rest = s[1..].trim_start_matches(['\\', '/']);
        let home = home_dir();
        s = if rest.is_empty() { home.to_string_lossy().into_owned() } else { home.join(rest).to_string_lossy().into_owned() };
    }
    normpath(&expand_vars(&s))
}

pub fn ds_wal_newest(ds: &Path) -> f64 {
    let mut newest = 0.0f64;
    for sub in ["message", "session"] {
        if let Ok(rd) = fs::read_dir(ds.join(sub)) {
            for e in rd.filter_map(|x| x.ok()) {
                let name = e.file_name().to_string_lossy().to_lowercase();
                if !name.ends_with(".db-wal") { continue; }
                if let Ok(meta) = e.metadata() {
                    if let Ok(m) = meta.modified() {
                        if let Ok(d) = m.duration_since(UNIX_EPOCH) {
                            let ts = d.as_secs_f64();
                            if ts > newest { newest = ts; }
                        }
                    }
                }
            }
        }
    }
    newest
}

pub fn has_db_file(d: &Path, depth: i32) -> bool {
    let mut subs = Vec::new();
    if let Ok(rd) = fs::read_dir(d) {
        for e in rd.filter_map(|x| x.ok()) {
            let p = e.path();
            if p.is_file() && e.file_name().to_string_lossy().to_lowercase().ends_with(".db") {
                return true;
            }
            if depth > 0 && p.is_dir() {
                subs.push(p);
            }
        }
    }
    for p in subs.into_iter().take(40) {
        if has_db_file(&p, depth - 1) { return true; }
    }
    false
}

pub fn db_storage_candidates(base: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    if !base.is_dir() { return out; }
    if let Ok(rd) = fs::read_dir(base) {
        for e in rd.filter_map(|x| x.ok()) {
            let d = e.path();
            if !d.is_dir() { continue; }
            let ds = d.join("db_storage");
            if !ds.is_dir() { continue; }
            if ds.join("session").is_dir() && ds.join("message").is_dir() {
                out.push(d);
            } else if has_db_file(&ds, 1) {
                out.push(d);
            }
        }
    }
    out
}

fn ds_fresh(wxid_dir: &Path) -> (i32, f64) {
    let ds = wxid_dir.join("db_storage");
    let m = ds_wal_newest(&ds);
    if m > 0.0 {
        return (1, m);
    }
    let dm = fs::metadata(&ds).and_then(|m| m.modified()).ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok()).map(|d| d.as_secs_f64()).unwrap_or(0.0);
    (0, dm)
}

pub fn resolve_db_storage(p: &Path) -> Option<PathBuf> {
    if !p.is_dir() { return None; }
    if p.join("session").is_dir() && p.join("message").is_dir() {
        return Some(p.to_path_buf());
    }
    if p.join("db_storage").is_dir() {
        return Some(p.join("db_storage"));
    }
    let mut cs = db_storage_candidates(p);
    if !cs.is_empty() {
        cs.sort_by(|a, b| {
            let fa = ds_fresh(a);
            let fb = ds_fresh(b);
            fb.0.cmp(&fa.0).then(fb.1.partial_cmp(&fa.1).unwrap_or(std::cmp::Ordering::Equal))
        });
        return Some(cs[0].join("db_storage"));
    }
    None
}

fn load_db_cache() -> (Option<PathBuf>, f64, f64) {
    let raw = settings::load_settings_raw();
    let Some(Value::Object(c)) = raw.get("db_storage_cache") else { return (None, 0.0, 0.0) };
    let p = clean_db_root(c.get("path").unwrap_or(&Value::Null));
    if p.is_empty() {
        return (None, 0.0, 0.0);
    }
    let ts = settings::parse_i64_loose(c.get("ts").unwrap_or(&Value::Null)).map(|v| v as f64).unwrap_or_else(|| {
        c.get("ts").and_then(|v| v.as_f64()).unwrap_or(0.0)
    });
    let wal = c.get("wal").and_then(|v| v.as_f64()).unwrap_or(0.0);
    (Some(PathBuf::from(p)), ts, wal)
}

fn save_db_cache(ds_path: &Path, wal_ts: f64) {
    let (old, old_ts, _) = load_db_cache();
    if let Some(o) = old {
        if o == ds_path && (sys::now_unix() - old_ts) < 3600.0 {
            return;
        }
    }
    let obj = json!({
        "path": ds_path.to_string_lossy(),
        "ts": (sys::now_unix() * 1000.0).round() / 1000.0,
        "wal": (wal_ts * 1000.0).round() / 1000.0,
    });
    settings::patch_one("db_storage_cache", obj);
}

const SCAN_SKIP: &[&str] = &[
    "windows", "program files", "program files (x86)", "programdata",
    "appdata", "$recycle.bin", "system volume information", "recovery",
    "node_modules", ".git", ".svn", "$windows.~bt", "$windows.~ws",
    "perflogs", "msocache",
];

fn list_scan_drives(deep: bool) -> Vec<String> {
    let mut out = Vec::new();
    for ch in 'A'..='Z' {
        let r = format!("{ch}:\\");
        let w = sys::to_wide(&r);
        if !Path::new(&r).is_dir() { continue; }
        if deep {
            let dt = unsafe { sys::GetDriveTypeW(w.as_ptr()) };
            if dt != sys::DRIVE_FIXED { continue; }
        }
        out.push(r);
    }
    if deep {
        let sysd = format!("{}\\", std::env::var("SystemDrive").unwrap_or_else(|_| "C:".into()).trim_end_matches('\\').to_uppercase());
        out.sort_by(|a, b| {
            let ka = if a.to_uppercase() == sysd { 1 } else { 0 };
            let kb = if b.to_uppercase() == sysd { 1 } else { 0 };
            ka.cmp(&kb).then(a.cmp(b))
        });
    }
    out
}

fn bfs_one_drive(drv: &str, max_depth: i32, per_drv: usize, deadline_at: Instant, dir_names: &[&str], limit: usize, sink: &Arc<Mutex<Vec<PathBuf>>>) {
    let mut queue = VecDeque::new();
    queue.push_back((PathBuf::from(drv), 0i32));
    let mut seen = 0usize;
    let mut stop = false;
    while let Some((cur, depth)) = queue.pop_front() {
        if stop { break; }
        if limit > 0 && lock_unpoison(&sink).len() >= limit { break; }
        if depth > max_depth { continue; }
        let rd = match fs::read_dir(&cur) {
            Ok(r) => r,
            Err(_) => continue,
        };
        for entry in rd.filter_map(|x| x.ok()) {
            seen += 1;
            if seen > per_drv || Instant::now() > deadline_at {
                stop = true;
                break;
            }
            let p = entry.path();
            if !p.is_dir() { continue; }
            let name = entry.file_name().to_string_lossy().to_lowercase();
            if dir_names.contains(&name.as_str()) {
                let mut guard = lock_unpoison(&sink);
                if limit > 0 && guard.len() >= limit {
                    stop = true;
                    break;
                }
                if !guard.contains(&p) {
                    guard.push(p);
                }
                continue;
            }
            if SCAN_SKIP.contains(&name.as_str()) { continue; }
            if depth + 1 <= max_depth {
                queue.push_back((p, depth + 1));
            }
        }
    }
}

use std::collections::VecDeque;

fn scan_xwechat_roots(max_depth: i32, max_dirs: usize, budget_sec: f64, limit: usize, per_drv_budget: Option<f64>, parallel: bool, deep: bool) -> Vec<PathBuf> {
    let names: &[&str] = if deep { &["xwechat_files", "wechat_files", "wechat files", "weixin_files"] } else { &["xwechat_files"] };
    let found = Arc::new(Mutex::new(Vec::new()));
    let t0 = Instant::now();
    let drives = list_scan_drives(deep);
    if drives.is_empty() { return Vec::new(); }
    let per_drv = (max_dirs / drives.len().max(1)).max(8000);
    let per_budget = per_drv_budget.unwrap_or(budget_sec);
    if parallel && drives.len() > 1 {
        let mut handles = Vec::new();
        for d in drives {
            let sink = Arc::clone(&found);
            let d2 = d.clone();
            let names_vec: Vec<String> = names.iter().map(|s| s.to_string()).collect();
            handles.push(std::thread::spawn(move || {
                let refs: Vec<&str> = names_vec.iter().map(|s| s.as_str()).collect();
                bfs_one_drive(&d2, max_depth, per_drv, Instant::now() + std::time::Duration::from_secs_f64(per_budget), &refs, limit, &sink);
            }));
        }
        // 对齐 Python th.join(timeout=per_budget + 1.0)：超时句柄脱离不阻塞，
        // 后续只读取 Arc<Mutex> 内快照，后台线程继续 append 也不影响本次返回值。
        for h in handles {
            let deadline = Instant::now() + std::time::Duration::from_secs_f64(per_budget + 1.0);
            loop {
                if h.is_finished() {
                    let _ = h.join();
                    break;
                }
                if Instant::now() >= deadline {
                    break;
                }
                std::thread::sleep(std::time::Duration::from_millis(10));
            }
        }
    } else {
        for d in drives {
            if t0.elapsed().as_secs_f64() > budget_sec { break; }
            let deadline = Instant::now() + std::time::Duration::from_secs_f64(per_budget);
            bfs_one_drive(&d, max_depth, per_drv, deadline, names, limit, &found);
            if limit > 0 && lock_unpoison(&found).len() >= limit { break; }
        }
    }
    let out = lock_unpoison(&found).clone();
    out
}

pub fn find_db_storage(skip_cache: bool) -> Option<PathBuf> {
    lock_unpoison(&PROBE_REPORT).clear();
    let home = home_dir();
    let mut roots: Vec<PathBuf> = Vec::new();

    let raw_manual = settings::load_settings_raw().get("wechat_db_root").cloned().unwrap_or(Value::Null);
    let manual = clean_db_root(&raw_manual);
    if !raw_manual.is_null() && raw_manual != Value::String(String::new()) {
        rec(format!("settings.wechat_db_root 原值={raw_manual:?} → 清洗后={manual:?}"));
    }
    if !manual.is_empty() {
        if let Some(got) = resolve_db_storage(Path::new(&manual)) {
            rec(format!("使用手动指定路径: {}", got.display()));
            return Some(got);
        }
        rec(format!("手动指定路径无效（目录不存在或不像微信库）: {manual}"));
        roots.push(PathBuf::from(&manual));
    }

    let (mut cache_path, _cache_ts, cache_wal) = load_db_cache();
    if skip_cache {
        cache_path = None;
        rec("【重定位】跳过缓存快路径，强制完整探测 + 扫盘".into());
    }
    if let Some(cp) = cache_path {
        let cdir_ok = cp.is_dir() && ((cp.join("session").is_dir() && cp.join("message").is_dir()) || has_db_file(&cp, 1));
        if cdir_ok {
            let wal_now = ds_wal_newest(&cp);
            let newest = wal_now.max(cache_wal);
            let age = if newest > 0.0 { sys::now_unix() - newest } else { -1.0 };
            if newest > 0.0 && age <= WAL_STALE_SEC {
                rec(format!("复用上次定位结果: {}（库最近写入 {} 分钟前）", cp.display(), (age / 60.0) as i64));
                return Some(cp);
            }
            rec(format!("上次定位的库已 {:.1} 天无写入，重新探测: {}", age / 86400.0, cp.display()));
        } else {
            rec(format!("上次定位的目录已不存在或不再是微信库，重新探测: {}", cp.display()));
        }
    }

    roots.push(home.join("Documents").join("xwechat_files"));
    roots.push(home.join("OneDrive").join("Documents").join("xwechat_files"));

    if let Some(k) = sys::reg_open(sys::HKEY_CURRENT_USER, r"Software\Tencent\WeChat", sys::KEY_READ) {
        if let Some(p) = sys::reg_query_str(&k, "FileSavePath") {
            let p = p.trim().to_string();
            if !p.is_empty() && Path::new(&p).is_dir() {
                let pp = PathBuf::from(&p);
                let last = pp.file_name().map(|n| n.to_string_lossy().to_lowercase()).unwrap_or_default();
                roots.push(if last == "xwechat_files" { pp } else { pp.join("xwechat_files") });
                rec(format!("注册表 FileSavePath={p}"));
            }
        }
    }

    let mut cands: Vec<PathBuf> = Vec::new();
    let mut tried: Vec<String> = Vec::new();
    for base in &roots {
        if base.is_dir() {
            tried.push(base.to_string_lossy().into_owned());
            cands.extend(db_storage_candidates(base));
        }
    }

    let mut need_scan = cands.is_empty() || skip_cache;
    if !need_scan {
        let mut wal_keys: Vec<f64> = cands.iter().map(|d| ds_fresh(d)).filter(|k| k.0 == 1).map(|k| k.1).collect();
        let newest_wal = wal_keys.pop().map(|m| wal_keys.into_iter().fold(m, |a, b| a.max(b))).unwrap_or(0.0);
        if newest_wal <= 0.0 || (sys::now_unix() - newest_wal) > WAL_STALE_SEC {
            need_scan = true;
            if newest_wal > 0.0 {
                rec(format!("已有候选库最晚写入 {:.1} 天前，补做扫盘", (sys::now_unix() - newest_wal) / 86400.0));
            } else {
                rec("已有候选库无 WAL 可判，补做扫盘".into());
            }
        }
    } else if skip_cache && !cands.is_empty() {
        rec(format!("【重定位】已有 {} 个候选，仍按深扫要求全盘再找一遍", cands.len()));
    }

    if need_scan {
        let mut seen: HashSet<String> = cands.iter().map(|d| canonical_or_abs_low(d)).collect();
        let mut seeds = if skip_cache {
            scan_xwechat_roots(6, 400000, 5.0, 8, Some(5.0), true, true)
        } else {
            scan_xwechat_roots(4, 200000, 5.0, 8, None, false, false)
        };
        if skip_cache {
            for env in ["LOCALAPPDATA", "APPDATA"] {
                if let Ok(base) = std::env::var(env) {
                    let bp = PathBuf::from(&base);
                    if !bp.is_dir() { continue; }
                    if let Ok(rd) = fs::read_dir(&bp) {
                        for e in rd.filter_map(|x| x.ok()) {
                            let p = e.path();
                            if !p.is_dir() { continue; }
                            for nm in ["xwechat_files", "wechat_files", "wechat files", "weixin_files"] {
                                let cd = p.join(nm);
                                if cd.is_dir() {
                                    rec(format!("AppData 定点命中 {}", cd.display()));
                                    seeds.push(cd);
                                }
                            }
                        }
                    }
                }
            }
        }
        for xr in seeds {
            let cs = db_storage_candidates(&xr);
            rec(format!("兜底扫描命中 {}（候选 {} 个）", xr.display(), cs.len()));
            for d in cs {
                let k = canonical_or_abs_low(&d);
                if seen.insert(k) {
                    cands.push(d);
                }
            }
        }
    }

    if cands.is_empty() {
        let t = if tried.is_empty() { "无".into() } else { format!("[{}]", tried.join(", ")) };
        rec(format!("未找到 xwechat_files（已试: {t}）"));
        return None;
    }

    cands.sort_by(|a, b| {
        let fa = ds_fresh(a);
        let fb = ds_fresh(b);
        fb.0.cmp(&fa.0).then(fb.1.partial_cmp(&fa.1).unwrap_or(std::cmp::Ordering::Equal))
    });
    let best = cands[0].join("db_storage");
    rec(format!("定位 db_storage: {}（候选 {} 个）", best.display(), cands.len()));
    save_db_cache(&best, ds_wal_newest(&best));
    Some(best)
}

fn canonical_or_abs_low(p: &Path) -> String {
    match fs::canonicalize(p) {
        Ok(c) => {
            let s = c.to_string_lossy().replace(r"\\?\", "");
            s.to_lowercase()
        }
        Err(_) => p.to_string_lossy().to_lowercase(),
    }
}

pub fn probe_db_ready() -> (Option<PathBuf>, &'static str) {
    let (ds, _, _) = load_db_cache();
    if let Some(d) = ds {
        if let Some(got) = resolve_db_storage(&d) {
            return (Some(got), "cache");
        }
    }
    let Some(ds) = find_db_storage(false) else {
        return (None, "miss");
    };
    match resolve_db_storage(&ds) {
        Some(got) => (Some(got), "scan"),
        None => (None, "miss"),
    }
}

// ---------------- 目录监听（ReadDirectoryChangesW） ----------------

static WAKE_TS: Mutex<f64> = Mutex::new(0.0);

pub fn consume_wake_if_debounced(now: f64, debounce: f64) -> bool {
    let mut g = lock_unpoison(&WAKE_TS);
    if *g > 0.0 && now - *g >= debounce {
        *g = 0.0;
        return true;
    }
    false
}

pub fn clear_wake() {
    *lock_unpoison(&WAKE_TS) = 0.0;
}

fn mark_wake(names: &[String]) {
    for n in names {
        let low = n.to_lowercase();
        if low.ends_with(".db-wal") && low.contains("message") {
            *lock_unpoison(&WAKE_TS) = sys::now_unix();
            return;
        }
    }
}

fn parse_notify_names(buf: &[u8]) -> Vec<String> {
    let mut out = Vec::new();
    let mut offset = 0usize;
    while offset + 12 <= buf.len() {
        let nxt = u32::from_le_bytes([buf[offset], buf[offset + 1], buf[offset + 2], buf[offset + 3]]) as usize;
        let nlen = u32::from_le_bytes([buf[offset + 8], buf[offset + 9], buf[offset + 10], buf[offset + 11]]) as usize;
        if offset + 12 + nlen <= buf.len() && nlen > 0 {
            let raw = &buf[offset + 12..offset + 12 + nlen];
            let u: Vec<u16> = raw.chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
            out.push(String::from_utf16_lossy(&u));
        }
        if nxt == 0 { break; }
        offset += nxt;
    }
    out
}

pub struct DirWatcher {
    pub path: PathBuf,
    alive: Arc<AtomicBool>,
    handle: Arc<AtomicIsize>,
}

impl DirWatcher {
    pub fn start(path: PathBuf) -> Self {
        let alive = Arc::new(AtomicBool::new(true));
        let handle = Arc::new(AtomicIsize::new(0));
        let alive_t = Arc::clone(&alive);
        let handle_t = Arc::clone(&handle);
        let p2 = path.clone();
        std::thread::Builder::new().name(format!("watch:{}", p2.file_name().map(|s| s.to_string_lossy()).unwrap_or_default())).spawn(move || {
            let wpath = sys::to_wide(&p2.to_string_lossy());
            while alive_t.load(Ordering::Acquire) {
                unsafe {
                    let h = sys::CreateFileW(wpath.as_ptr(), sys::FILE_LIST_DIRECTORY, sys::FILE_SHARE_READ | sys::FILE_SHARE_WRITE | 4, std::ptr::null_mut(), sys::OPEN_EXISTING, sys::FILE_FLAG_BACKUP_SEMANTICS, 0);
                    if h == 0 || h == sys::INVALID_HANDLE_VALUE {
                        handle_t.store(0, Ordering::Release);
                        std::thread::sleep(std::time::Duration::from_secs(5));
                        continue;
                    }
                    handle_t.store(h, Ordering::Release);
                    let mut buf = vec![0u8; 64 * 1024];
                    let mut returned = 0u32;
                    while alive_t.load(Ordering::Acquire) {
                        let ok = sys::ReadDirectoryChangesW(h, buf.as_mut_ptr() as *mut _, 65536, 1, sys::FILE_NOTIFY_CHANGE_FILE_NAME | sys::FILE_NOTIFY_CHANGE_DIR_NAME | sys::FILE_NOTIFY_CHANGE_LAST_WRITE | sys::FILE_NOTIFY_CHANGE_SIZE, &mut returned, std::ptr::null_mut(), std::ptr::null_mut());
                        if ok == 0 || !alive_t.load(Ordering::Acquire) {
                            break;
                        }
                        let size = returned.min(65536) as usize;
                        let names = parse_notify_names(&buf[..size]);
                        if !names.is_empty() {
                            mark_wake(&names);
                        }
                    }
                    handle_t.store(0, Ordering::Release);
                    sys::CloseHandle(h);
                    if alive_t.load(Ordering::Acquire) {
                        std::thread::sleep(std::time::Duration::from_secs(1));
                    }
                }
            }
        }).ok();
        Self { path, alive, handle }
    }

    pub fn stop(&self) {
        self.alive.store(false, Ordering::Release);
        let h = self.handle.load(Ordering::Acquire);
        if h != 0 {
            unsafe { sys::CancelIoEx(h, std::ptr::null_mut()); }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn clean_db_root_handles_quotes_and_env() {
        std::env::set_var("WC_TEST_X", r"D:\abc");
        assert_eq!(clean_db_root(&json!("\"%WC_TEST_X%\\xwechat_files\\\"")), r"D:\abc\xwechat_files");
    }

    #[test]
    fn normpath_collapses_dotdot() {
        assert_eq!(normpath(r"D:\a\b\..\c"), r"D:\a\c");
    }
}
