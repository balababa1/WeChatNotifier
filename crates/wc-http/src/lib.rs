//! wc-http —— 模块 6：WinHTTP 客户端，逐行为对齐 `winhttp_get.py`。
//!
//! 原文件 269 行，本身就是纯 `ctypes` 直调 `winhttp.dll`（不是 pywin32 封装）。
//! 这里用 `windows` crate 的 WinHTTP 绑定重写，保持语义一致：
//!
//! | Python | Rust |
//! |---|---|
//! | `WinHttpError` | [`WinHttpError`] |
//! | `_proxy_from_inet_settings()` | [`proxy_config`]（每次实时读注册表，不跨请求缓存） |
//! | `_split(url)` | [`split_url`] → [`Url`] |
//! | `_Stream(url, headers, timeout, agent, chunk)` | [`open_stream`] → [`HttpStream`] |
//! | `http_get(url, ...)` | [`http_get`] |
//!
//! 行为对齐点：
//! - 代理读 `HKCU\...\Internet Settings` 的 `ProxyEnable` / `ProxyServer` / `ProxyOverride`，
//!   `ProxyEnable=0` 或 `ProxyServer` 为空时走 `AUTOMATIC_PROXY`（不拿残留的 ProxyServer 误连）；
//! - 代理或直连会话创建失败时再回退一次 `WINHTTP_ACCESS_TYPE_DEFAULT_PROXY`（同 Python）；
//! - TLS1.2 + TLS1.3；默认 10s 超时（最小 1ms）、`chunk=256KiB`；
//! - `http_get` 先读完整正文，再判非 200（`"HTTP {status}"`）与超限（`"响应过大（N 字节）"`）；
//! - 另外提供 [`download_to_file`]：进度回调 + 临时文件原子改名，供安装包下载器复用。

use std::ffi::c_void;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::Duration;

use windows::core::PCWSTR;
use windows::Win32::Foundation::{GetLastError, ERROR_SUCCESS};
use windows::Win32::Networking::WinHttp::{
    WinHttpCloseHandle, WinHttpConnect, WinHttpOpen, WinHttpOpenRequest, WinHttpQueryHeaders,
    WinHttpReadData, WinHttpReceiveResponse, WinHttpSendRequest, WinHttpSetOption, WinHttpSetTimeouts,
    WINHTTP_ACCESS_TYPE, WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY, WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
    WINHTTP_ACCESS_TYPE_NAMED_PROXY, WINHTTP_FLAG_SECURE, WINHTTP_FLAG_SECURE_PROTOCOL_TLS1_2,
    WINHTTP_FLAG_SECURE_PROTOCOL_TLS1_3, WINHTTP_OPEN_REQUEST_FLAGS, WINHTTP_OPTION_SECURE_PROTOCOLS,
    WINHTTP_QUERY_CONTENT_LENGTH, WINHTTP_QUERY_FLAG_NUMBER, WINHTTP_QUERY_STATUS_CODE,
};

use wc_common::wide;

pub const DEFAULT_AGENT: &str = "WeChatNotifier";
/// 原 Python 默认 `timeout=10.0`。
pub const DEFAULT_TIMEOUT_SECS: u64 = 10;
/// 原 Python 默认 `chunk=262144`。
pub const DEFAULT_CHUNK: usize = 262144;
/// 原 Python 默认 `max_bytes=8<<20`。
pub const DEFAULT_MAX_BYTES: usize = 8 << 20;

type Handle = *mut c_void;

const INTERNET_SETTINGS_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings";
const KEY_READ: u32 = 0x0002_0019;
const REG_SZ: u32 = 1;
const REG_EXPAND_SZ: u32 = 2;

#[link(name = "advapi32")]
extern "system" {
    fn RegOpenKeyExW(hkey: isize, subkey: *const u16, options: u32, sam: u32, out: *mut isize) -> i32;
    fn RegQueryValueExW(
        hkey: isize,
        name: *const u16,
        reserved: *mut u32,
        ty: *mut u32,
        data: *mut u8,
        len: *mut u32,
    ) -> i32;
    fn RegCloseKey(hkey: isize) -> i32;
}

/// WinHTTP 调用错误。`status` 仅在对端返回非 200 时有值。
#[derive(Debug, Clone)]
pub struct WinHttpError {
    message: String,
    status: Option<u32>,
}

impl WinHttpError {
    fn msg(message: impl Into<String>) -> Self {
        Self { message: message.into(), status: None }
    }

    fn status(code: u32) -> Self {
        Self { message: format!("HTTP {code}"), status: Some(code) }
    }

    /// 对端返回的 HTTP 状态码。
    pub fn http_status(&self) -> Option<u32> {
        self.status
    }
}

impl std::fmt::Display for WinHttpError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.message)
    }
}

impl std::error::Error for WinHttpError {}

/// 解析后的请求目标。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Url {
    pub secure: bool,
    pub host: String,
    pub port: u16,
    /// 包含 query 的路径，至少为 `/`。
    pub target: String,
}

/// 与 Python `urlsplit` + `_split(url)` 等价：只认 http/https，必须有主机名，忽略 `#fragment`。
pub fn split_url(url: &str) -> Result<Url, WinHttpError> {
    let cleaned: String = url
        .trim_matches(|c: char| c.is_ascii_whitespace() || (c as u32) < 0x20)
        .chars()
        .filter(|c| !matches!(c, '\r' | '\n' | '\t'))
        .collect();
    let s = cleaned.as_str();

    let mut scheme = String::new();
    let after_scheme = if let Some(colon) = s.find(':') {
        let boundary = s.find(['/', '?', '#']).unwrap_or(s.len());
        if colon < boundary {
            scheme = s[..colon].to_ascii_lowercase();
            &s[colon + 1..]
        } else {
            s
        }
    } else {
        s
    };
    if scheme != "http" && scheme != "https" {
        return Err(WinHttpError::msg(format!("不支持的协议：{scheme}")));
    }
    let secure = scheme == "https";

    let Some(after_slashes) = after_scheme.strip_prefix("//") else {
        return Err(WinHttpError::msg("URL 缺少主机名"));
    };
    let auth_end = after_slashes.find(['/', '?', '#']).unwrap_or(after_slashes.len());
    let authority = &after_slashes[..auth_end];
    let tail = &after_slashes[auth_end..];

    let hostport = match authority.rsplit_once('@') {
        Some((_, hp)) => hp,
        None => authority,
    };

    let (host_raw, port_str): (&str, Option<&str>) = if hostport.starts_with('[') {
        match hostport.find(']') {
            Some(end) => {
                let rest = &hostport[end + 1..];
                let p = rest.strip_prefix(':').filter(|v| !v.is_empty());
                (&hostport[..end + 1], p)
            }
            None => (hostport, None),
        }
    } else {
        match hostport.rsplit_once(':') {
            Some((h, p)) if !p.is_empty() => (h, Some(p)),
            _ => (hostport, None),
        }
    };

    let host = host_raw.trim_start_matches('[').trim_end_matches(']').to_ascii_lowercase();
    if host.is_empty() {
        return Err(WinHttpError::msg("URL 缺少主机名"));
    }

    let default_port = if secure { 443 } else { 80 };
    let port = match port_str {
        Some(ps) => {
            if ps.is_empty() || !ps.bytes().all(|b| b.is_ascii_digit()) {
                return Err(WinHttpError::msg(format!("端口非法: {ps}")));
            }
            match ps.parse::<u32>() {
                Ok(0) => default_port,
                Ok(p) if p <= 65535 => p as u16,
                _ => return Err(WinHttpError::msg(format!("端口越界: {ps}"))),
            }
        }
        None => default_port,
    };

    let without_frag = tail.split('#').next().unwrap_or("");
    let (raw_path, query) = match without_frag.find('?') {
        Some(q) => (&without_frag[..q], &without_frag[q + 1..]),
        None => (without_frag, ""),
    };
    let mut target = if raw_path.is_empty() { "/".to_string() } else { raw_path.to_string() };
    if !query.is_empty() {
        target.push('?');
        target.push_str(query);
    }

    Ok(Url { secure, host, port, target })
}

/// WinINET 代理配置（对齐 Python `_proxy_from_inet_settings()` 返回值）。
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ProxyConfig {
    /// `WINHTTP_ACCESS_TYPE` 的原始值。
    pub access_type: u32,
    pub proxy: Option<String>,
    pub bypass: Option<String>,
}

fn read_reg_dword(hkey: isize, name: &str) -> Option<u32> {
    let wname = wide::to_wide(name);
    let mut ty: u32 = 0;
    let mut val: u32 = 0;
    let mut len: u32 = 4;
    let rc = unsafe {
        RegQueryValueExW(
            hkey,
            wname.as_ptr(),
            std::ptr::null_mut(),
            &mut ty,
            &mut val as *mut u32 as *mut u8,
            &mut len,
        )
    };
    if rc == ERROR_SUCCESS.0 as i32 { Some(val) } else { None }
}

fn read_reg_string(hkey: isize, name: &str) -> Option<String> {
    let wname = wide::to_wide(name);
    let mut ty: u32 = 0;
    let mut len: u32 = 0;
    let rc = unsafe {
        RegQueryValueExW(hkey, wname.as_ptr(), std::ptr::null_mut(), &mut ty, std::ptr::null_mut(), &mut len)
    };
    if rc != ERROR_SUCCESS.0 as i32 || len == 0 || (ty != REG_SZ && ty != REG_EXPAND_SZ) {
        return None;
    }
    let mut buf = vec![0u8; len as usize + 2];
    let mut real_len = len;
    let rc2 = unsafe {
        RegQueryValueExW(
            hkey,
            wname.as_ptr(),
            std::ptr::null_mut(),
            &mut ty,
            buf.as_mut_ptr(),
            &mut real_len,
        )
    };
    if rc2 != ERROR_SUCCESS.0 as i32 {
        return None;
    }
    let units: Vec<u16> = buf[..real_len as usize]
        .chunks_exact(2)
        .map(|c| u16::from_le_bytes([c[0], c[1]]))
        .collect();
    let end = units.iter().position(|&u| u == 0).unwrap_or(units.len());
    Some(String::from_utf16_lossy(&units[..end]))
}

/// 从 `ProxyServer` 值挑出代理地址：支持 `host:port` 或 `http=h:p;https=h:p;...`。
fn pick_proxy_server(server: &str) -> Option<String> {
    let server = server.trim();
    if server.is_empty() {
        return None;
    }
    if server.contains('=') {
        let mut pick: Option<String> = None;
        for part in server.split(';') {
            let Some((proto, val)) = part.split_once('=') else { continue };
            let proto = proto.trim().to_ascii_lowercase();
            let val = val.trim();
            if (proto == "https" || proto == "http") && !val.is_empty() {
                pick = Some(val.to_string());
                if proto == "https" {
                    break;
                }
            }
        }
        pick
    } else {
        Some(server.to_string())
    }
}

fn proxy_config_from_values(enabled: i64, server: &str, bypass: &str) -> ProxyConfig {
    if enabled == 0 {
        return ProxyConfig { access_type: WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY.0, proxy: None, bypass: None };
    }
    match pick_proxy_server(server) {
        Some(p) => ProxyConfig {
            access_type: WINHTTP_ACCESS_TYPE_NAMED_PROXY.0,
            proxy: Some(p),
            bypass: if bypass.trim().is_empty() { None } else { Some(bypass.trim().to_string()) },
        },
        None => ProxyConfig {
            access_type: WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY.0,
            proxy: None,
            bypass: None,
        },
    }
}

/// 每次实时读注册表 IE 代理设置（与 Python `_proxy_from_inet_settings()` 一致，不缓存）。
pub fn proxy_config() -> ProxyConfig {
    let sub = wide::to_wide(INTERNET_SETTINGS_KEY);
    let mut hkey: isize = 0;
    let rc = unsafe { RegOpenKeyExW(0x8000_0001u32 as isize, sub.as_ptr(), 0, KEY_READ, &mut hkey) };
    if rc != ERROR_SUCCESS.0 as i32 {
        return proxy_config_from_values(0, "", "");
    }
    let enabled = read_reg_dword(hkey, "ProxyEnable").unwrap_or(0) as i64;
    let server = read_reg_string(hkey, "ProxyServer").unwrap_or_default();
    let bypass = read_reg_string(hkey, "ProxyOverride").unwrap_or_default();
    unsafe { RegCloseKey(hkey) };
    proxy_config_from_values(enabled, &server, &bypass)
}

/// 请求参数，字段顺序与 Python 版 `_Stream(...)` 的关键字参数一一对应。
#[derive(Debug, Clone)]
pub struct FetchOptions {
    pub headers: Vec<(String, String)>,
    pub timeout: Duration,
    pub agent: String,
    pub chunk: usize,
    pub max_bytes: usize,
}

impl Default for FetchOptions {
    fn default() -> Self {
        Self {
            headers: Vec::new(),
            timeout: Duration::from_secs(DEFAULT_TIMEOUT_SECS),
            agent: DEFAULT_AGENT.to_string(),
            chunk: DEFAULT_CHUNK,
            max_bytes: DEFAULT_MAX_BYTES,
        }
    }
}

impl FetchOptions {
    pub fn with_header(mut self, name: impl Into<String>, value: impl Into<String>) -> Self {
        self.headers.push((name.into(), value.into()));
        self
    }

    pub fn with_timeout(mut self, timeout: Duration) -> Self {
        self.timeout = timeout;
        self
    }
}

/// 已建立的响应流。Drop 时按 req → conn → session 顺序关闭。
pub struct HttpStream {
    session: Handle,
    conn: Handle,
    req: Handle,
    status: u32,
    content_length: Option<u64>,
    chunk: usize,
}

unsafe impl Send for HttpStream {}

impl HttpStream {
    pub fn status(&self) -> u32 {
        self.status
    }

    pub fn content_length(&self) -> Option<u64> {
        self.content_length
    }

    /// 读一块，返回 0 表示响应体结束。
    pub fn read(&mut self, buf: &mut [u8]) -> Result<usize, WinHttpError> {
        if buf.is_empty() {
            return Ok(0);
        }
        let mut got: u32 = 0;
        let r = unsafe {
            WinHttpReadData(
                self.req,
                buf.as_mut_ptr() as *mut c_void,
                buf.len().min(u32::MAX as usize) as u32,
                &mut got,
            )
        };
        if r.is_err() {
            let err = unsafe { GetLastError() }.0;
            return Err(WinHttpError::msg(format!("WinHttpReadData 失败（{err}）")));
        }
        Ok(got as usize)
    }

    /// 读到结束（对齐 Python `_Stream.read()`，不在此层卡上限；上限由 `http_get` 读后统一判）。
    pub fn read_to_end(&mut self) -> Result<Vec<u8>, WinHttpError> {
        let chunk = self.chunk.max(1024);
        let mut buf = vec![0u8; chunk];
        let mut out: Vec<u8> = Vec::new();
        loop {
            let n = self.read(&mut buf)?;
            if n == 0 {
                break;
            }
            out.extend_from_slice(&buf[..n]);
        }
        Ok(out)
    }
}

impl Drop for HttpStream {
    fn drop(&mut self) {
        unsafe {
            if !self.req.is_null() {
                let _ = WinHttpCloseHandle(self.req);
            }
            if !self.conn.is_null() {
                let _ = WinHttpCloseHandle(self.conn);
            }
            if !self.session.is_null() {
                let _ = WinHttpCloseHandle(self.session);
            }
        }
    }
}

fn query_u32(req: Handle, level: u32) -> Option<u32> {
    let mut value: u32 = 0;
    let mut len: u32 = std::mem::size_of::<u32>() as u32;
    let mut index: u32 = 0;
    let ok = unsafe {
        WinHttpQueryHeaders(
            req,
            level | WINHTTP_QUERY_FLAG_NUMBER,
            PCWSTR::null(),
            Some(&mut value as *mut u32 as *mut c_void),
            &mut len,
            &mut index,
        )
    }
    .is_ok();
    if ok { Some(value) } else { None }
}

fn open_session(agent_w: &[u16], proxy: &ProxyConfig) -> (Handle, u32) {
    let proxy_w = proxy.proxy.as_ref().map(|p| wide::to_wide(p));
    let bypass_w = proxy.bypass.as_ref().map(|b| wide::to_wide(b));
    let proxy_ptr = proxy_w.as_ref().map_or(PCWSTR::null(), |w| PCWSTR(w.as_ptr()));
    let bypass_ptr = if proxy.proxy.is_some() {
        bypass_w.as_ref().map_or(PCWSTR::null(), |w| PCWSTR(w.as_ptr()))
    } else {
        PCWSTR::null()
    };
    let mut sess = unsafe {
        WinHttpOpen(
            PCWSTR(agent_w.as_ptr()),
            WINHTTP_ACCESS_TYPE(proxy.access_type),
            proxy_ptr,
            bypass_ptr,
            0,
        )
    };
    if sess.is_null() {
        sess = unsafe {
            WinHttpOpen(
                PCWSTR(agent_w.as_ptr()),
                WINHTTP_ACCESS_TYPE_DEFAULT_PROXY,
                PCWSTR::null(),
                PCWSTR::null(),
                0,
            )
        };
    }
    (sess, unsafe { GetLastError() }.0)
}

/// 建立请求并读到响应头，等价 Python 版 `_Stream.__init__`。
pub fn open_stream(url: &str, opts: &FetchOptions) -> Result<HttpStream, WinHttpError> {
    let target = split_url(url)?;
    let proxy = proxy_config();

    let agent_w = wide::to_wide(&opts.agent);
    let (session, open_err) = open_session(&agent_w, &proxy);
    if session.is_null() {
        return Err(WinHttpError::msg(format!("WinHttpOpen 失败（{open_err}）")));
    }

    let ms = opts.timeout.as_millis().min(i32::MAX as u128).max(1) as i32;
    unsafe {
        let _ = WinHttpSetTimeouts(session, ms, ms, ms, ms);
    }
    let protocols: u32 = WINHTTP_FLAG_SECURE_PROTOCOL_TLS1_2 | WINHTTP_FLAG_SECURE_PROTOCOL_TLS1_3;
    unsafe {
        let _ = WinHttpSetOption(
            Some(session as *const c_void),
            WINHTTP_OPTION_SECURE_PROTOCOLS,
            Some(&protocols.to_ne_bytes()),
        );
    }

    let host_w = wide::to_wide(&target.host);
    let conn = unsafe { WinHttpConnect(session, PCWSTR(host_w.as_ptr()), target.port, 0) };
    if conn.is_null() {
        let err = unsafe { GetLastError() }.0;
        unsafe { let _ = WinHttpCloseHandle(session); };
        return Err(WinHttpError::msg(format!("WinHttpConnect 失败（{err}）")));
    }

    let verb = wide::to_wide("GET");
    let path = wide::to_wide(&target.target);
    let flags = if target.secure { WINHTTP_FLAG_SECURE } else { WINHTTP_OPEN_REQUEST_FLAGS(0) };
    let req = unsafe {
        WinHttpOpenRequest(
            conn,
            PCWSTR(verb.as_ptr()),
            PCWSTR(path.as_ptr()),
            PCWSTR::null(),
            PCWSTR::null(),
            std::ptr::null(),
            flags,
        )
    };
    if req.is_null() {
        let err = unsafe { GetLastError() }.0;
        unsafe {
            let _ = WinHttpCloseHandle(conn);
            let _ = WinHttpCloseHandle(session);
        }
        return Err(WinHttpError::msg(format!("WinHttpOpenRequest 失败（{err}）")));
    }

    // 与 Python 一致：所有请求头拼成一个 UTF-16 块交给 WinHttpSendRequest。
    let mut hdr = String::new();
    for (name, value) in &opts.headers {
        hdr.push_str(&format!("{name}: {value}\r\n"));
    }
    let hdr_wide: Vec<u16> = hdr.encode_utf16().collect();
    let hdr_slice = if hdr_wide.is_empty() { None } else { Some(&hdr_wide[..]) };

    let sent = unsafe { WinHttpSendRequest(req, hdr_slice, None, 0, 0, 0) };
    if sent.is_err() {
        let err = unsafe { GetLastError() }.0;
        unsafe {
            let _ = WinHttpCloseHandle(req);
            let _ = WinHttpCloseHandle(conn);
            let _ = WinHttpCloseHandle(session);
        }
        return Err(WinHttpError::msg(format!("WinHttpSendRequest 失败（{err}）")));
    }
    let recv = unsafe { WinHttpReceiveResponse(req, std::ptr::null_mut()) };
    if recv.is_err() {
        let err = unsafe { GetLastError() }.0;
        unsafe {
            let _ = WinHttpCloseHandle(req);
            let _ = WinHttpCloseHandle(conn);
            let _ = WinHttpCloseHandle(session);
        }
        return Err(WinHttpError::msg(format!("WinHttpReceiveResponse 失败（{err}）")));
    }

    let status = query_u32(req, WINHTTP_QUERY_STATUS_CODE).unwrap_or(0);
    let content_length = query_u32(req, WINHTTP_QUERY_CONTENT_LENGTH).map(|v| v as u64);

    Ok(HttpStream {
        session,
        conn,
        req,
        status,
        content_length,
        chunk: opts.chunk.max(1024),
    })
}

/// 整块取回响应体，顺序与 Python `http_get()` 一致：先读完正文，再判非 200，再判超限。
pub fn http_get(url: &str, opts: &FetchOptions) -> Result<Vec<u8>, WinHttpError> {
    let mut stream = open_stream(url, opts)?;
    let status = stream.status();
    let data = stream.read_to_end()?;
    if status != 200 {
        return Err(WinHttpError::status(status));
    }
    if opts.max_bytes > 0 && data.len() > opts.max_bytes {
        return Err(WinHttpError::msg(format!("响应过大（{} 字节）", data.len())));
    }
    Ok(data)
}

/// 默认参数取整块。
pub fn http_get_default(url: &str) -> Result<Vec<u8>, WinHttpError> {
    http_get(url, &FetchOptions::default())
}

/// 下载到本地文件（带增量进度回调、临时文件落盘后原子改名）。
///
/// - `progress(received, total)` 在开始时回调 `(0, total)`，随后每读满一块回调一次。
/// - 非 200 在创建任何文件之前报错；写入或读取中途失败会清理临时文件，不留半截包。
/// - 调用方应按安装包大小设置 `opts.max_bytes`（默认 8MiB 仅够版本信息请求）。
pub fn download_to_file(
    url: &str,
    dest: &Path,
    opts: &FetchOptions,
    mut progress: impl FnMut(u64, Option<u64>),
) -> Result<u64, WinHttpError> {
    let mut stream = open_stream(url, opts)?;
    if stream.status() != 200 {
        return Err(WinHttpError::status(stream.status()));
    }
    let total = stream.content_length().filter(|&t| t > 0);

    if let Some(parent) = dest.parent() {
        std::fs::create_dir_all(parent)
            .map_err(|e| WinHttpError::msg(format!("创建下载目录失败: {e}")))?;
    }
    let tmp = temp_download_path(dest);
    let write_result = (|| -> Result<u64, WinHttpError> {
        let mut file = std::fs::File::create(&tmp)
            .map_err(|e| WinHttpError::msg(format!("创建下载文件失败: {e}")))?;
        let mut buf = vec![0u8; opts.chunk.max(16 * 1024)];
        let mut received: u64 = 0;
        progress(0, total);
        loop {
            let n = stream.read(&mut buf)?;
            if n == 0 {
                break;
            }
            file.write_all(&buf[..n])
                .map_err(|e| WinHttpError::msg(format!("写入下载文件失败: {e}")))?;
            received += n as u64;
            progress(received, total);
        }
        file.flush()
            .map_err(|e| WinHttpError::msg(format!("刷新下载文件失败: {e}")))?;
        Ok(received)
    })();

    match write_result {
        Ok(size) => {
            if dest.exists() {
                let _ = std::fs::remove_file(dest);
            }
            std::fs::rename(&tmp, dest)
                .map_err(|e| WinHttpError::msg(format!("下载文件改名失败: {e}")))?;
            Ok(size)
        }
        Err(e) => {
            let _ = std::fs::remove_file(&tmp);
            Err(e)
        }
    }
}

fn temp_download_path(dest: &Path) -> PathBuf {
    let file = dest.file_name().map(|s| s.to_string_lossy().into_owned()).unwrap_or_else(|| "pkg.bin".into());
    let pid = std::process::id();
    dest.with_file_name(format!(".{file}.{pid}.part"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn split_https_default_and_query() {
        let u = split_url("https://GitHub.com:8443/a/b?q=1#frag").unwrap();
        assert!(u.secure);
        assert_eq!(u.host, "github.com");
        assert_eq!(u.port, 8443);
        assert_eq!(u.target, "/a/b?q=1");
    }

    #[test]
    fn split_root_with_query_only() {
        let u = split_url("http://example.com?x=2").unwrap();
        assert_eq!(u.host, "example.com");
        assert_eq!(u.port, 80);
        assert_eq!(u.target, "/?x=2");
    }

    #[test]
    fn split_strips_userinfo_and_handles_ipv6() {
        let u = split_url("http://user:pass@[::1]:8080/p").unwrap();
        assert_eq!(u.host, "::1");
        assert_eq!(u.port, 8080);
        assert_eq!(u.target, "/p");
    }

    #[test]
    fn split_rejects_bad_scheme_and_missing_host() {
        let e = split_url("ftp://example.com/x").unwrap_err();
        assert_eq!(e.to_string(), "不支持的协议：ftp");
        let e = split_url("not-a-url").unwrap_err();
        assert_eq!(e.to_string(), "不支持的协议：");
        let e = split_url("http:///x").unwrap_err();
        assert_eq!(e.to_string(), "URL 缺少主机名");
        let e = split_url("http:foo").unwrap_err();
        assert_eq!(e.to_string(), "URL 缺少主机名");
    }

    #[test]
    fn proxy_disabled_never_uses_stale_server() {
        let cfg = proxy_config_from_values(0, "127.0.0.1:7890", "<local>");
        assert_eq!(cfg.access_type, WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY.0);
        assert!(cfg.proxy.is_none());
        assert!(cfg.bypass.is_none());
    }

    #[test]
    fn proxy_per_protocol_prefers_https() {
        let p = pick_proxy_server("http=10.0.0.1:80;https=10.0.0.2:443;socks=10.0.0.3:1080").unwrap();
        assert_eq!(p, "10.0.0.2:443");
        let p2 = pick_proxy_server("http=10.0.0.1:8080;socks=10.0.0.3:1080").unwrap();
        assert_eq!(p2, "10.0.0.1:8080");
        assert!(pick_proxy_server("").is_none());
    }

    #[test]
    fn temp_part_name_is_local_and_non_conflicting_suffix() {
        let d = Path::new("C:\\dl\\setup.exe");
        let t = temp_download_path(d);
        assert_eq!(t.parent(), d.parent());
        assert!(t.file_name().unwrap().to_string_lossy().ends_with(".part"));
    }

    #[test]
    fn winhttp_error_keeps_http_status() {
        let e = WinHttpError::status(404);
        assert_eq!(e.to_string(), "HTTP 404");
        assert_eq!(e.http_status(), Some(404));
    }
}
