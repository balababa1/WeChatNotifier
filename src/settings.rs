//! 配置读写与主题 token：对齐 Python `_SETTINGS_DEFAULTS` / `_patch_settings` / `_theme_*`。

#![allow(dead_code)]

use std::fs;
use std::path::PathBuf;
use std::sync::{Mutex, OnceLock, RwLock};

use serde_json::{Map, Value};
use wc_render::Rgba;

use crate::sys;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");
pub const DUR_DEFAULT: i64 = 6;
pub const DUR_MIN: i64 = 1;
pub const DUR_MAX: i64 = 60;

static SETTINGS_LOCK: Mutex<()> = Mutex::new(());
static SAVE_LOCK: Mutex<()> = Mutex::new(());
static BROKEN_MEM: Mutex<Option<Map<String, Value>>> = Mutex::new(None);

fn lock_unpoison<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

pub fn settings_file() -> PathBuf {
    crate::app_paths::data_dir().join("settings.json")
}

pub fn load_settings_raw() -> Map<String, Value> {
    let raw = load_raw_checked().0;
    raw
}

fn repair_json_backslashes(text: &str) -> (String, bool) {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::with_capacity(text.len());
    let mut changed = false;
    let mut in_str = false;
    let mut i = 0;
    while i < chars.len() {
        let ch = chars[i];
        if !in_str {
            if ch == '"' { in_str = true; }
            out.push(ch);
            i += 1;
            continue;
        }
        if ch == '\\' {
            let nxt = if i + 1 < chars.len() { chars[i + 1] } else { '\0' };
            if matches!(nxt, '"' | '\\' | '/' | 'b' | 'f' | 'n' | 'r' | 't' | 'u') {
                out.push(ch);
                out.push(nxt);
                i += 2;
            } else {
                out.push('\\');
                out.push('\\');
                changed = true;
                i += 1;
            }
            continue;
        }
        if ch == '"' {
            in_str = false;
        }
        out.push(ch);
        i += 1;
    }
    (out, changed)
}

fn strip_trailing_commas(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let chars: Vec<char> = text.chars().collect();
    let mut in_str = false;
    let mut i = 0;
    while i < chars.len() {
        let c = chars[i];
        if c == '\\' && in_str && i + 1 < chars.len() {
            out.push(c);
            out.push(chars[i + 1]);
            i += 2;
            continue;
        }
        if c == '"' {
            in_str = !in_str;
            out.push(c);
            i += 1;
            continue;
        }
        if c == ',' && !in_str {
            let mut j = i + 1;
            while j < chars.len() && chars[j].is_whitespace() { j += 1; }
            if j < chars.len() && (chars[j] == '}' || chars[j] == ']') {
                i += 1;
                continue;
            }
        }
        out.push(c);
        i += 1;
    }
    out
}

fn parse_map(text: &str) -> Option<(Map<String, Value>, bool)> {
    let t = text.trim_start_matches('\u{FEFF}');
    if let Ok(Value::Object(m)) = serde_json::from_str::<Value>(t) {
        return Some((m, false));
    }
    let (fixed, mut changed) = repair_json_backslashes(t);
    if let Ok(Value::Object(m)) = serde_json::from_str::<Value>(&fixed) {
        return Some((m, changed));
    }
    let fixed2 = strip_trailing_commas(&fixed);
    if fixed2 != fixed { changed = true; }
    if let Ok(Value::Object(m)) = serde_json::from_str::<Value>(&fixed2) {
        return Some((m, changed));
    }
    None
}

fn load_raw_checked() -> (Map<String, Value>, bool) {
    let p = settings_file();
    let txt = match fs::read_to_string(&p) {
        Ok(t) => t,
        Err(e) => {
            // 文件不存在属正常首跑；文件存在但读取失败（外部独占锁/瞬态占用）必须按损坏态保护，
            // 否则下一次 patch_one 会拿空 Map 基线把用户的 settings.json 覆盖成单个键。
            if p.exists() {
                let mut bm = lock_unpoison(&BROKEN_MEM);
                let first = bm.is_none();
                let mem = bm.clone().unwrap_or_default();
                *bm = Some(mem.clone());
                if first {
                    crate::app_paths::note_err("load_settings_raw.read", &e.to_string());
                }
                return (mem, true);
            }
            return (Map::new(), false);
        }
    };
    if let Some((m, _)) = parse_map(&txt) {
        lock_unpoison(&BROKEN_MEM).take();
        return (m, false);
    }
    // 解析失败：备份一次（同名时间戳不存在才写），内存态保留已生效的内存修改，绝不以空基线覆盖磁盘。
    {
        let bm = lock_unpoison(&BROKEN_MEM);
        if bm.is_some() {
            return (bm.clone().unwrap(), true);
        }
    }
    // 尽量把 JSON 解析失败的磁盘内容不丢掉：备份
    let bak = p.with_file_name(format!(
        "settings.json.{}.bak",
        sys::now_unix() as u64
    ));
    let _ = fs::copy(&p, &bak);
    let prev = Map::new();
    *lock_unpoison(&BROKEN_MEM) = Some(prev.clone());
    (prev, true)
}

pub fn save_raw(map: &Map<String, Value>) -> bool {
    // 任意分支退出（含内存态保存/早退）都递增代际，保证并发轮询缓存绝不写入过期条目
    let _epoch = SaveEpochGuard;
    {
        let mut bm = lock_unpoison(&BROKEN_MEM);
        if bm.is_some() {
            // 磁盘文件处于损坏/不可读状态：只在内存生效，不落盘（Python _SETTINGS_BROKEN 同口径）
            *bm = Some(map.clone());
            return true;
        }
    }
    let dir = crate::app_paths::data_dir();
    if let Err(e) = fs::create_dir_all(&dir) {
        crate::app_paths::note_err("_patch_settings.save_raw.mkdir", &e.to_string());
        return false;
    }
    let body = match serde_json::to_string_pretty(&Value::Object(map.clone())) {
        Ok(s) => s,
        Err(e) => {
            crate::app_paths::note_err("_patch_settings.save_raw.json", &e.to_string());
            return false;
        }
    };
    // 串行化所有 tmp 写入+替换与兜底直写（独立锁，patch_settings 持 SETTINGS_LOCK 调用也不会死锁）。
    let _save_guard = lock_unpoison(&SAVE_LOCK);
    // 拿锁后再确认一次 BROKEN_MEM，避免等锁期间另一线程判定磁盘损坏后又覆盖写盘。
    if lock_unpoison(&BROKEN_MEM).is_some() {
        return false;
    }
    let tmp = dir.join("settings.json.tmp");
    for _ in 0..5 {
        if fs::write(&tmp, body.as_bytes()).is_ok() {
            if fs::rename(&tmp, settings_file()).is_ok() {
                return true;
            }
        }
        std::thread::sleep(std::time::Duration::from_millis(30));
    }
    if let Err(e) = fs::write(settings_file(), body.as_bytes()) {
        crate::app_paths::note_err("_patch_settings.save_raw.write", &e.to_string());
        return false;
    }
    true
}

pub fn load_settings() -> Map<String, Value> {
    let (mut m, _) = load_raw_checked();
    let defaults = default_settings();
    for (k, v) in defaults {
        m.entry(k).or_insert(v);
    }
    m
}

pub fn default_settings() -> Map<String, Value> {
    let mut m = Map::new();
    m.insert("auto_start".into(), Value::Bool(false));
    m.insert("duration_sec".into(), Value::from(DUR_DEFAULT));
    m.insert("hide_tray".into(), Value::Bool(false));
    m.insert("hint_shown".into(), Value::Bool(false));
    m.insert("db_storage_cache".into(), Value::Object(Map::new()));
    m.insert("theme".into(), Value::String("dark".into()));
    m.insert("theme_custom".into(), Value::Object(Map::new()));
    m
}

pub fn patch_settings(patch: &Map<String, Value>) -> bool {
    let _guard = lock_unpoison(&SETTINGS_LOCK);
    let mut cur = load_settings_raw();
    for (k, v) in patch {
        cur.insert(k.clone(), v.clone());
    }
    save_raw(&cur)
}

pub fn patch_one(key: &str, val: Value) -> bool {
    let mut m = Map::new();
    m.insert(key.to_string(), val);
    patch_settings(&m)
}

struct PollCache {
    mtime: std::time::SystemTime,
    len: u64,
    gen: u64,
    val: Map<String, Value>,
}

static SAVE_GEN: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
static POLL_CACHE: Mutex<Option<PollCache>> = Mutex::new(None);

struct SaveEpochGuard;
impl Drop for SaveEpochGuard {
    fn drop(&mut self) {
        SAVE_GEN.fetch_add(1, std::sync::atomic::Ordering::AcqRel);
    }
}

/// 供主循环 80ms 轮询使用的 settings 缓存：仅做文件 metadata（mtime+size）探测，
/// 文件未变且本进程无写入（SAVE_GEN 不变）时直接克隆内存 Map，省去每 80ms 读盘+解析 JSON。
/// 外部进程改写文件会改变 mtime/size；本进程写盘由 SaveEpochGuard 递增 SAVE_GEN 并伴随锁内校验，
/// 因此不会返回过期值，任何异常/损坏态一律回退直读。
pub fn load_settings_polled() -> Map<String, Value> {
    if lock_unpoison(&BROKEN_MEM).is_some() {
        return load_settings();
    }
    let path = settings_file();
    let (mtime, len) = match fs::metadata(&path).and_then(|m| Ok((m.modified()?, m.len()))) {
        Ok(v) => v,
        Err(_) => return load_settings(),
    };
    let gen_before = SAVE_GEN.load(std::sync::atomic::Ordering::Acquire);
    {
        let guard = lock_unpoison(&POLL_CACHE);
        if let Some(c) = guard.as_ref() {
            if c.gen == gen_before && c.mtime == mtime && c.len == len {
                return c.val.clone();
            }
        }
    }
    let val = load_settings();
    let gen_after = SAVE_GEN.load(std::sync::atomic::Ordering::Acquire);
    let meta_after = fs::metadata(&path).and_then(|m| Ok((m.modified()?, m.len()))).ok();
    let still_clean = meta_after == Some((mtime, len)) && lock_unpoison(&BROKEN_MEM).is_none();
    if gen_before == gen_after && still_clean {
        *lock_unpoison(&POLL_CACHE) = Some(PollCache { mtime, len, gen: gen_after, val: val.clone() });
    }
    val
}

pub fn get_bool(m: &Map<String, Value>, key: &str, dflt: bool) -> bool {
    match m.get(key) {
        Some(Value::Bool(b)) => *b,
        Some(Value::Number(n)) => n.as_i64().unwrap_or(if dflt { 1 } else { 0 }) != 0,
        _ => dflt,
    }
}

pub fn get_str(m: &Map<String, Value>, key: &str) -> String {
    match m.get(key) {
        Some(Value::String(s)) => s.clone(),
        _ => String::new(),
    }
}

pub fn parse_i64_loose(v: &Value) -> Option<i64> {
    match v {
        Value::Number(n) => n.as_i64().or_else(|| n.as_f64().map(|f| f as i64)),
        Value::String(s) => s.trim().parse::<f64>().ok().map(|f| f as i64),
        _ => None,
    }
}

pub fn get_duration_sec() -> i64 {
    let s = load_settings();
    get_duration_sec_from(&s)
}

/// Python `int(str(v).strip())`：只接受严格整数字符串（不接受小数点/指数/空白以外的字符）。
fn parse_strict_int(v: &Value) -> Option<i64> {
    match v {
        Value::Number(n) => n.as_i64(),
        Value::String(s) => s.trim().parse::<i64>().ok(),
        _ => None,
    }
}

pub fn get_duration_sec_from(s: &Map<String, Value>) -> i64 {
    // Python L569-572：int 失败回默认 DUR_DEFAULT；合法整数（含 ≤0）统一夹取 [DUR_MIN, DUR_MAX]。
    match s.get("duration_sec").and_then(parse_strict_int) {
        Some(v) => v.clamp(DUR_MIN, DUR_MAX),
        None => DUR_DEFAULT,
    }
}

pub fn get_duration_ms() -> u64 {
    (get_duration_sec() * 1000) as u64
}

pub fn dur_text_from_settings(_s: &Map<String, Value>) -> String {
    // Python L612-634：忽略入参读 load_settings_raw()，避免默认值把占位态补掉。
    let s = load_settings_raw();
    let Some(v) = s.get("duration_sec") else { return String::new() };
    if v.is_null() {
        return String::new();
    }
    let t = match v {
        Value::String(st) => st.trim().to_string(),
        Value::Number(n) => n.to_string(),
        _ => return String::new(),
    };
    if t.is_empty() {
        return String::new();
    }
    // Python `int(float(t))`：先按 float 解析再向零截断
    let Ok(f) = t.parse::<f64>() else { return String::new() };
    if !f.is_finite() {
        return String::new();
    }
    let i = f as i64;
    if i <= 0 {
        return String::new();
    }
    i.clamp(DUR_MIN, DUR_MAX).to_string()
}

// ---------------- 主题 ----------------

pub fn rgba(r: u8, g: u8, b: u8, a: u8) -> Rgba { Rgba::new(r, g, b, a) }

#[derive(Clone, Debug)]
pub struct ThemeTokens {
    pub mode: String,
    pub panel: (u8, u8, u8),
    pub panel_a: u8,
    pub toast: (u8, u8, u8),
    pub toast_a: u8,
    pub ink: Rgba,
    pub ink2: Rgba,
    pub ink3: Rgba,
    pub ink4: Rgba,
    pub mark: Rgba,
    pub bc: (u8, u8, u8),
    pub bc_a: u8,
    pub bc_w: f32,
    pub hi: i32,
    pub shadow: (f64, f64, f64),
    pub line: Rgba,
    pub track_off: Rgba,
    pub acc: Rgba,
    pub acc_dim: Rgba,
    pub acc_ink: Rgba,
    pub close_fill: Rgba,
    pub close_line: Rgba,
    pub close_ink: Rgba,
    pub foot_fill: Rgba,
    pub foot_line: Rgba,
    pub foot_ink: Rgba,
    pub foot_fill_hot: Rgba,
    pub foot_line_hot: Rgba,
    pub foot_ink_hot: Rgba,
    pub nt_main: Rgba,
    pub nt_tag: Rgba,
    pub nt_sub: Rgba,
    pub seg_track: Rgba,
    pub seg_on: Rgba,
    pub seg_on_line: Rgba,
    pub seg_ink: Rgba,
    pub seg_ink_on: Rgba,
    pub seg_hover: Rgba,
    pub btn2_fill: Rgba,
    pub btn2_line: Rgba,
    pub btn2_ink: Rgba,
    pub bar_track: Rgba,
    pub menu_bg: (u8, u8, u8),
    pub menu_hi: (u8, u8, u8),
    pub menu_cur: (u8, u8, u8),
}

fn norm_rgb(v: &Value, dflt: (u8, u8, u8)) -> (u8, u8, u8) {
    if let Value::Array(arr) = v {
        if arr.len() >= 3 {
            let mut out = [dflt.0, dflt.1, dflt.2];
            for (i, x) in arr.iter().take(3).enumerate() {
                let n = match x {
                    Value::Number(n) => n.as_f64().unwrap_or(0.0),
                    Value::String(s) => s.trim().parse::<f64>().unwrap_or(0.0),
                    _ => return dflt,
                };
                out[i] = n.round().clamp(0.0, 255.0) as u8;
            }
            return (out[0], out[1], out[2]);
        }
    }
    dflt
}

pub fn theme_custom_clean(v: &Value) -> Map<String, Value> {
    let mut out = Map::new();
    let Value::Object(d) = v else { return out };
    if let Some(toast) = d.get("toast") {
        if let Value::Array(arr) = toast {
            if arr.len() >= 3 {
                let rgb = norm_rgb(toast, (0, 0, 0));
                out.insert("toast".into(), Value::Array(vec![
                    Value::from(rgb.0), Value::from(rgb.1), Value::from(rgb.2),
                ]));
                if let Some(ta) = d.get("toast_a") {
                    if let Some(tai) = parse_i64_loose(ta) {
                        out.insert("toast_a".into(), Value::from(tai.clamp(0, 255)));
                    }
                }
            }
        }
    }
    out
}

pub fn theme_tokens(mode: &str, custom: &Map<String, Value>) -> ThemeTokens {
    let light = mode == "light";
    let mut tk = if light {
        ThemeTokens {
            mode: "light".into(),
            panel: (246, 246, 248), panel_a: 246, toast: (246, 246, 248), toast_a: 244,
            ink: rgba(28, 30, 34, 255), ink2: rgba(28, 30, 34, 158), ink3: rgba(28, 30, 34, 132), ink4: rgba(28, 30, 34, 140), mark: rgba(28, 30, 34, 132),
            bc: (0, 0, 0), bc_a: 110, bc_w: 1.0, hi: 160, shadow: (6.0, 14.0, 0.10),
            line: rgba(0, 0, 0, 28), track_off: rgba(0, 0, 0, 30),
            acc: rgba(76, 175, 80, 255), acc_dim: rgba(76, 175, 80, 90), acc_ink: rgba(14, 30, 12, 255),
            close_fill: rgba(0, 0, 0, 14), close_line: rgba(0, 0, 0, 44), close_ink: rgba(28, 30, 34, 235),
            foot_fill: rgba(0, 0, 0, 14), foot_line: rgba(0, 0, 0, 44), foot_ink: rgba(28, 30, 34, 200),
            foot_fill_hot: rgba(0, 0, 0, 26), foot_line_hot: rgba(0, 0, 0, 74), foot_ink_hot: rgba(28, 30, 34, 255),
            nt_main: rgba(28, 30, 34, 255), nt_tag: rgba(28, 30, 34, 172), nt_sub: rgba(28, 30, 34, 205),
            seg_track: rgba(0, 0, 0, 16), seg_on: rgba(76, 175, 80, 255), seg_on_line: rgba(0, 0, 0, 0),
            seg_ink: rgba(28, 30, 34, 150), seg_ink_on: rgba(14, 30, 12, 255), seg_hover: rgba(0, 0, 0, 46),
            btn2_fill: rgba(255, 255, 255, 255), btn2_line: rgba(0, 0, 0, 34), btn2_ink: rgba(28, 30, 34, 255),
            bar_track: rgba(0, 0, 0, 26),
            menu_bg: (255, 255, 255), menu_hi: (0, 0, 0), menu_cur: (46, 125, 74),
        }
    } else {
        ThemeTokens {
            mode: "dark".into(),
            panel: (20, 20, 22), panel_a: 240, toast: (20, 20, 22), toast_a: 232,
            ink: rgba(242, 237, 228, 255), ink2: rgba(242, 237, 228, 170), ink3: rgba(242, 237, 228, 96), ink4: rgba(242, 237, 228, 110), mark: rgba(242, 237, 228, 150),
            bc: (232, 234, 238), bc_a: 255, bc_w: 1.0, hi: 56, shadow: (6.0, 10.0, 0.05),
            line: rgba(255, 255, 255, 44), track_off: rgba(255, 255, 255, 34),
            acc: rgba(232, 168, 92, 255), acc_dim: rgba(232, 168, 92, 90), acc_ink: rgba(24, 18, 10, 255),
            close_fill: rgba(255, 255, 255, 26), close_line: rgba(255, 255, 255, 66), close_ink: rgba(242, 237, 228, 235),
            foot_fill: rgba(255, 255, 255, 26), foot_line: rgba(255, 255, 255, 66), foot_ink: rgba(242, 237, 228, 200),
            foot_fill_hot: rgba(255, 255, 255, 46), foot_line_hot: rgba(255, 255, 255, 110), foot_ink_hot: rgba(242, 237, 228, 255),
            nt_main: rgba(255, 255, 255, 255), nt_tag: rgba(242, 237, 228, 172), nt_sub: rgba(242, 237, 228, 205),
            seg_track: rgba(255, 255, 255, 18), seg_on: rgba(232, 168, 92, 255), seg_on_line: rgba(0, 0, 0, 0),
            seg_ink: rgba(242, 237, 228, 170), seg_ink_on: rgba(24, 18, 10, 255), seg_hover: rgba(255, 255, 255, 72),
            btn2_fill: rgba(255, 255, 255, 243), btn2_line: rgba(255, 255, 255, 255), btn2_ink: rgba(30, 26, 22, 255),
            bar_track: rgba(255, 255, 255, 30),
            menu_bg: (23, 25, 29), menu_hi: (255, 255, 255), menu_cur: (232, 168, 92),
        }
    };
    if let Some(t) = custom.get("toast") {
        tk.toast = norm_rgb(t, tk.panel);
    }
    if let Some(ta) = custom.get("toast_a").and_then(parse_i64_loose) {
        tk.toast_a = ta.clamp(0, 255) as u8;
    }
    tk
}

struct ThemeState {
    mode: String,
    custom: Map<String, Value>,
    tokens: ThemeTokens,
}

static THEME_STATE: OnceLock<RwLock<ThemeState>> = OnceLock::new();

fn theme_cell() -> &'static RwLock<ThemeState> {
    THEME_STATE.get_or_init(|| {
        let s = load_settings();
        let mode = match get_str(&s, "theme").as_str() {
            "light" => "light".to_string(),
            _ => "dark".to_string(),
        };
        let custom = theme_custom_clean(s.get("theme_custom").unwrap_or(&Value::Null));
        let tokens = theme_tokens(&mode, &custom);
        RwLock::new(ThemeState { mode, custom, tokens })
    })
}

pub fn init_theme_from_settings() {
    let s = load_settings();
    let raw = s.get("theme_custom").cloned().unwrap_or(Value::Object(Map::new()));
    let clean = theme_custom_clean(&raw);
    let mode_str = get_str(&s, "theme");
    let mode = if mode_str == "light" { "light" } else { "dark" };
    apply_theme(Some(mode), Some(clean.clone()));
    if raw != Value::Object(clean.clone()) {
        patch_one("theme_custom", Value::Object(clean));
    }
}

pub fn apply_theme(mode: Option<&str>, custom: Option<Map<String, Value>>) -> ThemeTokens {
    let mut guard = theme_cell().write().unwrap_or_else(|e| e.into_inner());
    if let Some(m) = mode {
        if m == "dark" || m == "light" {
            guard.mode = m.to_string();
        }
    }
    if let Some(c) = custom {
        guard.custom = theme_custom_clean(&Value::Object(c));
    }
    guard.tokens = theme_tokens(&guard.mode, &guard.custom);
    guard.tokens.clone()
}

/// 面板缩放比 = DPI 缩放 × 1.0，按可用屏幕尺寸夹紧后再夹 [0.8, 4.0]（对齐 _panel_scale）。
pub fn panel_scale() -> f32 {
    let mut s = crate::draw::display_scale() * 1.0;
    let (sw, sh) = crate::draw::screen_size();
    if sw > 0 && sh > 0 {
        s = s.min((sh as f32 - 64.0) / 532.0).min((sw as f32 - 64.0) / 440.0);
    }
    s.clamp(0.8, 4.0)
}

pub fn current_theme() -> ThemeTokens {
    theme_cell().read().unwrap_or_else(|e| e.into_inner()).tokens.clone()
}

pub fn current_mode() -> String {
    theme_cell().read().unwrap_or_else(|e| e.into_inner()).mode.clone()
}

pub fn get_theme_custom() -> Map<String, Value> {
    theme_cell().read().unwrap_or_else(|e| e.into_inner()).custom.clone()
}

// ---------------- 色彩与版本 ----------------

pub fn blend_rgba(fill: Rgba, bg: (u8, u8, u8)) -> (u8, u8, u8) {
    let a = (fill.a as f64 / 255.0).clamp(0.0, 1.0);
    let f = |x: u8, y: u8| -> u8 { (x as f64 * a + y as f64 * (1.0 - a)).round() as u8 };
    (f(fill.r, bg.0), f(fill.g, bg.1), f(fill.b, bg.2))
}

pub fn luma709(rgb: (u8, u8, u8)) -> f64 {
    0.299 * rgb.0 as f64 + 0.587 * rgb.1 as f64 + 0.114 * rgb.2 as f64
}

pub fn foot_ink_dark() -> Rgba { rgba(26, 26, 28, 255) }

pub fn toast_ink_set(toast_rgb: (u8, u8, u8), toast_a: u8) -> (Rgba, Rgba, Rgba) {
    let bg = blend_rgba(rgba(toast_rgb.0, toast_rgb.1, toast_rgb.2, toast_a), (128, 128, 128));
    if luma709(bg) > 140.0 {
        (rgba(28, 30, 34, 172), rgba(28, 30, 34, 255), rgba(28, 30, 34, 205))
    } else {
        (rgba(242, 237, 228, 172), rgba(255, 255, 255, 255), rgba(242, 237, 228, 205))
    }
}

pub fn is_beta_tag(v: &str) -> bool {
    let s = v.trim();
    let body = s.strip_prefix(['v', 'V']).unwrap_or(s);
    if let Some(rest) = body.strip_prefix("beta") {
        return !rest.is_empty() && rest.chars().all(|c| c.is_ascii_digit());
    }
    if let Some(pos) = body.find("beta") {
        let prefix = &body[..pos];
        let suffix = &body[pos + 4..];
        let pre_ok = !prefix.is_empty() && prefix.split('.').all(|seg| !seg.is_empty() && seg.chars().all(|c| c.is_ascii_digit()));
        let suf_ok = suffix.chars().all(|c| c.is_ascii_digit());
        return pre_ok && suf_ok;
    }
    false
}

pub fn is_tagged_ver(v: &str) -> bool {
    is_beta_tag(v) || v.chars().any(|c| c.is_ascii_alphabetic())
}

pub fn local_version() -> String {
    if is_tagged_ver(VERSION) {
        return VERSION.trim().trim_start_matches(['v', 'V']).to_string();
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some((a, b, c, d)) = sys::read_exe_version_info(&exe) {
            if (a, b, c, d) != (0, 0, 0, 0) {
                return format!("{a}.{b}.{c}.{d}");
            }
        }
    }
    VERSION.to_string()
}

pub fn disp_ver(v: &str) -> String {
    let t = v.trim();
    if t.is_empty() {
        return String::new();
    }
    if is_beta_tag(t) {
        return t.trim_start_matches(['v', 'V']).to_string();
    }
    let core = t.trim_start_matches(['v', 'V']);
    let segs: Vec<&str> = core.split(['.', '-', '_']).collect();
    let first3: Vec<&str> = segs.into_iter().take(3).collect();
    if first3.is_empty() { String::new() } else { format!("v{}", first3.join(".")) }
}

pub fn ver_text() -> String {
    disp_ver(&local_version())
}

pub fn ver_plain() -> String {
    ver_text().trim_start_matches(['v', 'V']).to_string()
}

pub fn ver_tuple(v: &str) -> (u32, u32, u32) {
    let mut nums = Vec::new();
    let mut cur = String::new();
    for ch in v.chars() {
        if ch.is_ascii_digit() {
            cur.push(ch);
        } else if !cur.is_empty() {
            nums.push(cur.parse::<u32>().unwrap_or(0));
            cur.clear();
        }
    }
    if !cur.is_empty() { nums.push(cur.parse::<u32>().unwrap_or(0)); }
    (
        nums.first().copied().unwrap_or(0),
        nums.get(1).copied().unwrap_or(0),
        nums.get(2).copied().unwrap_or(0),
    )
}

pub fn update_pending_path() -> PathBuf {
    crate::app_paths::app_dir().join("update_pending.json")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ver_helpers_match_python() {
        assert_eq!(ver_tuple("v0.4.1.2"), (0, 4, 1));
        assert_eq!(disp_ver("0.4.1.0"), "v0.4.1");
        assert_eq!(disp_ver("beta12"), "beta12");
        assert!(is_beta_tag("v0.3.5beta3"));
        assert!(!is_beta_tag("0.4.1"));
    }

    #[test]
    fn duration_parsing_matches_python() {
        use serde_json::json;
        let m = |v: Value| {
            let mut m = Map::new();
            m.insert("duration_sec".into(), v);
            m
        };
        assert_eq!(get_duration_sec_from(&m(json!(5))), 5);
        assert_eq!(get_duration_sec_from(&m(json!(0))), 1);
        assert_eq!(get_duration_sec_from(&m(json!(-3))), 1);
        assert_eq!(get_duration_sec_from(&m(json!(99))), 60);
        assert_eq!(get_duration_sec_from(&m(json!(" 12 "))), 12);
        assert_eq!(get_duration_sec_from(&m(json!("5.5"))), DUR_DEFAULT);
        assert_eq!(get_duration_sec_from(&m(json!(5.5))), DUR_DEFAULT);
        assert_eq!(get_duration_sec_from(&m(json!("abc"))), DUR_DEFAULT);
    }

    #[test]
    fn custom_clean_drops_orphans() {
        let bad = serde_json::json!({"panel": [1,2,3], "toast_a": 200});
        assert!(theme_custom_clean(&bad).is_empty());
        let ok = serde_json::json!({"toast": [300, -1, 40], "toast_a": 999, "panel_a": 1});
        let c = theme_custom_clean(&ok);
        assert_eq!(c.get("toast").unwrap(), &serde_json::json!([255, 0, 40]));
        assert_eq!(c.get("toast_a").unwrap(), &serde_json::json!(255));
        assert!(c.get("panel_a").is_none());
    }
}
