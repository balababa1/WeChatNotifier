//! 版本检测与安装包更新：对齐 Python `_fetch_remote_version` / `_installer_urls` /
//! `_download_installer` / `_cleanup_installed_setups` / `_mark_update_pending` /
//! `_resolve_update_pending` / `_spawn_updater_installer`。

use serde_json::{json, Map, Value};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;
use wc_http::{open_stream, FetchOptions};
use windows::core::PCWSTR;
use windows::Win32::UI::Shell::ShellExecuteW;
use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;

use crate::{settings, sys};

pub const GITHUB_URL: &str = "https://github.com/balababa1/WeChatNotifier";
pub const UPDATE_PAGE: &str = "https://pan.quark.cn/s/14de3441a9de";
pub const GITEE_VER_URL: &str = "https://gitee.com/bulibenben/WeChatNotifier/raw/main/version.json";
pub const GITHUB_VER_URL: &str = "https://api.github.com/repos/balababa1/WeChatNotifier/contents/version.json";
pub const UPDATE_VER_URLS: [&str; 2] = [GITEE_VER_URL, GITHUB_VER_URL];


#[repr(C)]
struct SysTime {
    w_year: u16, w_month: u16, w_day_of_week: u16, w_day: u16,
    w_hour: u16, w_minute: u16, w_second: u16, w_milliseconds: u16,
}
#[link(name = "kernel32")]
extern "system" {
    fn GetLocalTime(lp_system_time: *mut SysTime);
}
fn stamp_now() -> String {
    unsafe {
        let mut st: SysTime = std::mem::zeroed();
        GetLocalTime(&mut st);
        format!("{:04}-{:02}-{:02} {:02}:{:02}:{:02}", st.w_year, st.w_month, st.w_day, st.w_hour, st.w_minute, st.w_second)
    }
}

fn sys_write_forbidden() -> bool {
    std::env::var("WCNOTIFIER_NO_SYSTEM_WRITE").map(|v| v == "1").unwrap_or(false)
}

fn fetch_opts(agent: &str, timeout_secs: f64, max_bytes: usize) -> FetchOptions {
    FetchOptions {
        headers: vec![
            ("User-Agent".into(), agent.into()),
            ("Accept".into(), "application/json".into()),
        ],
        timeout: Duration::from_secs_f64(timeout_secs.max(0.5)),
        agent: agent.into(),
        chunk: 262144,
        max_bytes,
    }
}

fn host_of(url: &str) -> &str {
    url.split('/').nth(2).unwrap_or(url)
}

/// 依次读 Gitee raw → GitHub contents base64；成功返回 `(info, "")`，全败返回 `({}, why)`。
pub fn fetch_remote_version(timeout_secs: f64) -> (Map<String, Value>, String) {
    let agent = format!("WeChatNotifier/{}", settings::ver_plain());
    let mut tried = Vec::new();
    let mut last = "未知错误".to_string();
    for url in UPDATE_VER_URLS {
        let host = host_of(url);
        let raw_bytes = match wc_http::http_get(url, &fetch_opts(&agent, timeout_secs, 4 * 1024 * 1024)) {
            Ok(b) => b,
            Err(_) => {
                tried.push(host);
                last = format!("{host} 连接失败");
                continue;
            }
        };
        let raw_txt = String::from_utf8_lossy(&raw_bytes).to_string();
        let raw_json = if url.contains("api.github.com") {
            let outer: Value = serde_json::from_str(&raw_txt).unwrap_or(Value::Null);
            let b64 = outer.get("content").and_then(|v| v.as_str()).unwrap_or("");
            crate::draw::b64_decode(b64).ok().and_then(|v| String::from_utf8(v).ok())
                .map(|s| s.trim_start_matches('\u{feff}').to_string())
                .unwrap_or_default()
        } else {
            raw_txt.trim_start_matches('\u{feff}').to_string()
        };
        if let Ok(mut info) = serde_json::from_str::<Value>(&raw_json) {
            if let Some(map) = info.as_object_mut() {
                let ver = map.get("version").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
                if settings::ver_tuple(&ver) != (0, 0, 0) {
                    map.insert("version".into(), Value::String(ver));
                    return (map.clone(), String::new());
                }
                last = format!("{host} 的 version.json 缺少 version 字段");
                continue;
            }
        }
        last = format!("{host} 的 version.json 解析失败");
    }
    if !tried.is_empty() {
        last = format!("Gitee / GitHub 均连接失败（{}）", tried.join("、"));
    }
    (Map::new(), last)
}

pub fn installer_urls(info: &Map<String, Value>) -> Vec<String> {
    let mut cands: Vec<String> = Vec::new();
    match info.get("installers") {
        Some(Value::String(s)) => cands.push(s.clone()),
        Some(Value::Array(arr)) => {
            for v in arr {
                if let Some(s) = v.as_str() {
                    cands.push(s.to_string());
                }
            }
        }
        _ => {}
    }
    if let Some(s) = info.get("installer").and_then(|v| v.as_str()) {
        cands.push(s.to_string());
    }
    let mut out: Vec<String> = Vec::new();
    for u in cands {
        let u = u.trim().to_string();
        let low = u.to_lowercase();
        if !(low.starts_with("http://") || low.starts_with("https://")) || out.contains(&u) {
            continue;
        }
        out.push(u);
    }
    out
}

pub fn installer_filename(urls: &[String], ver: &str) -> String {
    for u in urls {
        let name = u.split('?').next().unwrap_or(u).trim_end_matches('/').rsplit('/').next().unwrap_or("");
        if name.to_lowercase().ends_with(".exe") && name.len() < 120 {
            return name.to_string();
        }
    }
    format!("WeChatNotifier_Setup_v{}.exe", ver.trim_start_matches(['v', 'V']))
}

pub fn update_temp_dir() -> PathBuf {
    let d = std::env::temp_dir().join("WeChatNotifier_Update");
    let _ = std::fs::create_dir_all(&d);
    d
}

pub fn parse_setup_version(path: &str) -> String {
    let base = Path::new(path).file_name().and_then(|s| s.to_str()).unwrap_or("");
    let bytes = base.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i].is_ascii_digit() {
            let start = i;
            let mut dots = 0;
            while i < bytes.len() && (bytes[i].is_ascii_digit() || (bytes[i] == b'.' && dots < 3)) {
                if bytes[i] == b'.' {
                    if i + 1 < bytes.len() && bytes[i + 1].is_ascii_digit() {
                        dots += 1;
                        i += 1;
                        continue;
                    } else {
                        break;
                    }
                }
                i += 1;
            }
            return base[start..i].to_string();
        }
        i += 1;
    }
    String::new()
}

/// 启动时清理「已经装上或旧于当前版本」的安装包（`.part` 与版本号 <= 当前的 `.exe`）。
pub fn cleanup_installed_setups() -> usize {
    if sys_write_forbidden() {
        return 0;
    }
    let d = update_temp_dir();
    if !d.is_dir() {
        return 0;
    }
    let cur = settings::ver_tuple(&settings::local_version());
    let mut done = 0;
    if let Ok(rd) = std::fs::read_dir(&d) {
        for e in rd.flatten() {
            let name = e.file_name().to_string_lossy().to_string();
            let low = name.to_lowercase();
            if !(low.ends_with(".exe") || low.ends_with(".part")) {
                continue;
            }
            if !low.ends_with(".part") {
                // 找 [_vV] 后第一段数字版本
                let chars: Vec<char> = name.chars().collect();
                let mut ver_found: Option<String> = None;
                let mut j = 0;
                while j + 1 < chars.len() {
                    if (chars[j] == '_' || chars[j] == 'v' || chars[j] == 'V') && chars[j + 1].is_ascii_digit() {
                        let mut k = j + 1;
                        while k < chars.len() && (chars[k].is_ascii_digit() || chars[k] == '.') {
                            k += 1;
                        }
                        ver_found = Some(chars[j + 1..k].iter().collect());
                        break;
                    }
                    j += 1;
                }
                match ver_found {
                    Some(v) if settings::ver_tuple(&v) <= cur => {}
                    _ => continue,
                }
            }
            if std::fs::remove_file(e.path()).is_ok() {
                done += 1;
            }
        }
    }
    done
}

pub fn cleanup_installed_setups_later(delay_secs: u64) {
    if sys_write_forbidden() {
        return;
    }
    std::thread::spawn(move || {
        std::thread::sleep(Duration::from_secs(delay_secs));
        cleanup_installed_setups();
    });
}

/// 多源依次流式下载到 `<target>.part`，边写边算 sha256，首个校验通过的源落盘成功。
/// 返回 `(Ok(路径, 来源URL), Err(原因))`；on_tick(got, total, idx, cnt)。
pub fn download_installer<F: Fn(u64, u64, usize, usize)>(
    urls: &[String],
    filename: &str,
    sha256_hex: &str,
    size: u64,
    on_tick: F,
) -> Result<(PathBuf, String), String> {
    let agent = format!("WeChatNotifier/{}", settings::ver_plain());
    let sha_expect = sha256_hex.trim().to_lowercase();
    let target = update_temp_dir().join(filename);
    let part = PathBuf::from(format!("{}.part", target.display()));
    let mut last = "没有可用的下载地址".to_string();

    for (i, url) in urls.iter().enumerate() {
        let idx = i + 1;
        let cnt = urls.len();
        let attempt = || -> Result<(), String> {
            let stream = open_stream(url, &fetch_opts(&agent, 20.0, 2 * 1024 * 1024 * 1024))
                .map_err(|e| format!("{e}"))?;
            if stream.status() != 200 {
                return Err(format!("HTTP {}", stream.status()));
            }
            let total = stream.content_length().filter(|v| *v > 0).unwrap_or(size);
            let mut stream = stream;
            let mut fp = std::fs::File::create(&part).map_err(|e| format!("写入临时文件失败: {e}"))?;
            let mut hasher = sys::Sha256::new().ok_or("无法初始化 SHA256")?;
            let mut got: u64 = 0;
            let mut buf = vec![0u8; 262144];
            loop {
                let n = stream.read(&mut buf).map_err(|e| format!("{e}"))?;
                if n == 0 {
                    break;
                }
                fp.write_all(&buf[..n]).map_err(|e| format!("写盘失败: {e}"))?;
                hasher.update(&buf[..n]);
                got += n as u64;
                on_tick(got, total, idx, cnt);
            }
            fp.sync_all().ok();
            drop(fp);
            if got < 65536 {
                return Err(format!("文件过小（{got} 字节）"));
            }
            if size > 0 && got != size {
                return Err(format!("大小不符（{got}/{size}）"));
            }
            if !sha_expect.is_empty() && hasher.finish_hex().to_lowercase() != sha_expect {
                return Err("sha256 校验失败".to_string());
            } else {
                // sha 为空时 finish_hex 未被消费，无需处理（Drop 释放句柄）
            }
            if target.exists() {
                let _ = std::fs::remove_file(&target);
            }
            std::fs::rename(&part, &target).map_err(|e| format!("替换安装包失败: {e}"))?;
            Ok(())
        };
        match attempt() {
            Ok(()) => return Ok((target.clone(), url.clone())),
            Err(e) => {
                let _ = std::fs::remove_file(&part);
                last = format!("{} 失败（{}）", host_of(url), e);
            }
        }
    }
    Err(last)
}

fn pending_path() -> PathBuf {
    let p = settings::update_pending_path();
    if let Some(parent) = p.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    p
}

pub fn mark_update_pending(target_ver: &str, setup_path: &Path) -> bool {
    if sys_write_forbidden() {
        return false;
    }
    let data = json!({
        "target": target_ver,
        "from": settings::VERSION,
        "setup": setup_path.to_string_lossy(),
        "ts": stamp_now(),
    });
    std::fs::write(pending_path(), serde_json::to_string_pretty(&data).unwrap_or_default()).is_ok()
}

fn read_update_pending() -> Option<Map<String, Value>> {
    let txt = std::fs::read_to_string(pending_path()).ok()?;
    let v: Value = serde_json::from_str(&txt).ok()?;
    let m = v.as_object()?;
    if m.get("settled").and_then(|b| b.as_bool()).unwrap_or(false) {
        return None;
    }
    Some(m.clone())
}

fn settle_update_pending(state: &str, info: &Map<String, Value>) -> bool {
    if sys_write_forbidden() {
        return false;
    }
    let data = json!({
        "target": info.get("target").and_then(|v| v.as_str()).unwrap_or(""),
        "from": info.get("from").and_then(|v| v.as_str()).unwrap_or(""),
        "current": info.get("current").and_then(|v| v.as_str()).unwrap_or(settings::VERSION),
        "result": state,
        "settled": true,
        "ts": stamp_now(),
    });
    std::fs::write(pending_path(), serde_json::to_string_pretty(&data).unwrap_or_default()).is_ok()
}

/// 启动后核对上次自动更新结果；只在尚未提示过时返回一次 `(是否成功, 详情Map)`，并把标记置为 settled。
pub fn consume_update_report() -> Option<(bool, Map<String, Value>)> {
    let data = read_update_pending()?;
    let target = data.get("target").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let cur = settings::local_version();
    let mut info = Map::new();
    info.insert("from".into(), json!(data.get("from").and_then(|v| v.as_str()).unwrap_or("")));
    info.insert("target".into(), json!(target));
    info.insert("current".into(), json!(cur));
    info.insert("setup".into(), json!(data.get("setup").and_then(|v| v.as_str()).unwrap_or("")));
    info.insert("ts".into(), json!(data.get("ts").and_then(|v| v.as_str()).unwrap_or("")));
    if !target.is_empty() && settings::ver_tuple(&cur) >= settings::ver_tuple(&target) {
        settle_update_pending("ok", &info);
        return Some((true, info));
    }
    settle_update_pending("failed", &info);
    Some((false, info))
}

/// 拉起安装包（全静默更新参数，脱离进程立即返回，不等安装器退出）。
pub fn spawn_updater_installer(setup_path: &Path) -> bool {
    if sys_write_forbidden() {
        return false;
    }
    let exe = match std::fs::canonicalize(setup_path) {
        Ok(p) if p.extension().and_then(|s| s.to_str()).map(|s| s.eq_ignore_ascii_case("exe")).unwrap_or(false) && p.is_file() => p,
        _ => return false,
    };
    use std::os::windows::process::CommandExt;
    Command::new(&exe)
        .args(["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/AUTOSTART=1", "/DESKTOPICON=0", "/UPDATING=1"])
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .creation_flags(0x00000008 | 0x00000200) // DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        .spawn()
        .is_ok()
}

pub fn open_url(url: &str) -> bool {
    if url.is_empty() {
        return false;
    }
    let verb = sys::to_wide("open");
    let target = sys::to_wide(url);
    unsafe {
        let r = ShellExecuteW(None, PCWSTR(verb.as_ptr()), PCWSTR(target.as_ptr()), None, None, SW_SHOWNORMAL);
        if (r.0 as usize) > 32 {
            return true;
        }
    }
    use std::os::windows::process::CommandExt;
    Command::new("cmd")
        .args(["/c", "start", "", url])
        .creation_flags(0x08000000) // CREATE_NO_WINDOW
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .spawn()
        .is_ok()
}

pub fn open_dir(path: &str) -> bool {
    let mut p = PathBuf::from(path);
    if !p.is_dir() {
        if let Some(parent) = p.parent() {
            p = parent.to_path_buf();
        }
    }
    use std::os::windows::process::CommandExt;
    Command::new("explorer.exe")
        .arg(&p)
        .creation_flags(0x08000000)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .spawn()
        .is_ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn installer_urls_dedup_and_http_only() {
        let m: Map<String, Value> = serde_json::from_str(
            r#"{"installers":["https://a/WeChatNotifier_Setup_v0.4.2.exe","ftp://x/y.exe","https://a/WeChatNotifier_Setup_v0.4.2.exe"],"installer":"https://b/s.exe"}"#,
        ).unwrap();
        let u = installer_urls(&m);
        assert_eq!(u.len(), 2);
        assert_eq!(installer_filename(&u, "0.4.2"), "WeChatNotifier_Setup_v0.4.2.exe");
        assert_eq!(installer_filename(&[], "v0.5.0"), "WeChatNotifier_Setup_v0.5.0.exe");
    }

    #[test]
    fn parse_setup_version_matches_regex_shape() {
        assert_eq!(parse_setup_version(r"C:\tmp\WeChatNotifier_Setup_v0.3.8.exe"), "0.3.8");
        assert_eq!(parse_setup_version("WeChatNotifier_Setup_v0.4.1.exe"), "0.4.1");
    }
}
