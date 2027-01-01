//! 计划任务与注册表启动项。
//!
//! 这里严格区分 Python 里的两套入口，不混用：
//! 1. `--wxlogin --install` / `--uninstall`：对齐 `wxlogin_core.py` 的 `register_task`（XML 带触发延迟，
//!    失败回退 `/TR /DELAY`）与 `unregister_all`（允许 Run 键兜底）；
//! 2. 主程序面板的微信自动登录开关：对齐 `wechat_notifier.py` 的 `set_wechat_autologin` /
//!    `get_wechat_autologin` / `heal_wechat_autologin`——计划任务 `\WeChatAutoLogin` 用
//!    `schtasks /sc ONLOGON /tr "\"exe\" --wxlogin --delay-run" /f`（**无任务延迟**，由进程内
//!    `--delay-run` 睡眠实现），开关真值源只有任务本身，并主动清理 Run 键避免重复拉起。
//!
//! 任务属性修正（Priority/Hidden/电池策略）一律走本进程 `ITaskService` COM 接口，不拉起 PowerShell。

use crate::consts::{APP_NAME, RUN_KEY, TASK_ARGS, TASK_NAME};
use crate::raw::{self, to_wide};
use std::os::windows::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant};

use windows::core::BSTR;
use windows::Win32::Foundation::VARIANT_BOOL;
use windows::Win32::System::Com::{
    CoCreateInstance, CoInitializeEx, CoUninitialize, CLSCTX_INPROC_SERVER, COINIT_MULTITHREADED,
};
use windows::Win32::System::TaskScheduler::{
    ITaskService, ITaskSettings, TaskScheduler, TASK_CREATE_OR_UPDATE, TASK_LOGON_INTERACTIVE_TOKEN,
};
use windows::Win32::System::Variant::VARIANT;

const CREATE_NO_WINDOW: u32 = 0x0800_0000;
static TMP_SEQ: AtomicU32 = AtomicU32::new(1);

#[link(name = "kernel32")]
extern "system" {
    fn MultiByteToWideChar(cp: u32, flags: u32, src: *const u8, srclen: i32, dst: *mut u16, dstlen: i32) -> i32;
}

/// Python `wxlogin_core._schtasks()`：`%SystemRoot%\System32\schtasks.exe`。
pub fn schtasks_exe() -> PathBuf {
    let root = std::env::var("SystemRoot").unwrap_or_else(|_| r"C:\Windows".to_string());
    Path::new(&root).join(r"System32\schtasks.exe")
}

fn run_exit_code(program: &Path, args: &[String], timeout_sec: u64) -> Option<i32> {
    let mut cmd = Command::new(program);
    cmd.args(args)
        .creation_flags(CREATE_NO_WINDOW)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    let mut child = cmd.spawn().ok()?;
    let deadline = Instant::now() + Duration::from_secs(timeout_sec);
    loop {
        match child.try_wait() {
            Ok(Some(status)) => return status.code(),
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return None;
                }
                std::thread::sleep(Duration::from_millis(40));
            }
            Err(_) => return None,
        }
    }
}

/// 运行外部命令并把 stdout 收到临时文件，避免管道缓冲写满导致子进程死锁；带超时杀进程。
fn run_capture(program: &Path, args: &[String], timeout_sec: u64) -> (Option<i32>, Vec<u8>) {
    let seq = TMP_SEQ.fetch_add(1, Ordering::Relaxed);
    let out_path = std::env::temp_dir().join(format!("wxal_out_{}_{seq}.tmp", std::process::id()));
    let Ok(out_file) = std::fs::File::create(&out_path) else {
        return run_exit_code(program, args, timeout_sec).map(|c| (Some(c), Vec::new())).unwrap_or((None, Vec::new()));
    };
    let mut cmd = Command::new(program);
    cmd.args(args)
        .creation_flags(CREATE_NO_WINDOW)
        .stdin(Stdio::null())
        .stdout(Stdio::from(out_file))
        .stderr(Stdio::null());
    let Ok(mut child) = cmd.spawn() else {
        let _ = std::fs::remove_file(&out_path);
        return (None, Vec::new());
    };
    let deadline = Instant::now() + Duration::from_secs(timeout_sec);
    let code = loop {
        match child.try_wait() {
            Ok(Some(status)) => break status.code(),
            Ok(None) => {
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    break None;
                }
                std::thread::sleep(Duration::from_millis(40));
            }
            Err(_) => break None,
        }
    };
    let bytes = std::fs::read(&out_path).unwrap_or_default();
    let _ = std::fs::remove_file(&out_path);
    (code, bytes)
}

/// 通过 `ITaskService` COM 读取并改写任务 `Settings`，写回 `RegisterTaskDefinition` 覆盖更新。
/// 全程在当前线程内执行，不起 PowerShell/pwsh 子进程。失败仅返回 false，不抛异常。
fn with_task_settings<F: Fn(&ITaskSettings)>(name: &str, f: &F) -> bool {
    unsafe {
        let owns_com = CoInitializeEx(None, COINIT_MULTITHREADED).is_ok();
        let res = run_with_task_service(name, f);
        if owns_com {
            CoUninitialize();
        }
        res.is_ok()
    }
}

unsafe fn run_with_task_service<F: Fn(&ITaskSettings)>(name: &str, f: &F) -> windows::core::Result<()> {
    let svc: ITaskService = CoCreateInstance(&TaskScheduler, None, CLSCTX_INPROC_SERVER)?;
    let empty = VARIANT::default();
    svc.Connect(&empty, &empty, &empty, &empty)?;
    let folder = svc.GetFolder(&BSTR::from("\\"))?;
    let task = folder.GetTask(&BSTR::from(name))?;
    let def = task.Definition()?;
    let settings = def.Settings()?;
    f(&settings);
    folder.RegisterTaskDefinition(
        &BSTR::from(name),
        &def,
        TASK_CREATE_OR_UPDATE.0,
        &empty,
        &empty,
        TASK_LOGON_INTERACTIVE_TOKEN,
        &empty,
    )?;
    Ok(())
}

/// 设置任务 Priority 与 Hidden（对应 Python `_apply_task_priority(name, priority=5, hidden=True)`）。
pub fn apply_task_priority(name: &str, priority: i32, hidden: bool) -> bool {
    let hb = VARIANT_BOOL(if hidden { -1 } else { 0 });
    with_task_settings(name, &|s| {
        let _ = unsafe { s.SetPriority(priority) };
        let _ = unsafe { s.SetHidden(hb) };
    })
}

fn task_priority(name: &str) -> Option<i32> {
    unsafe {
        let owns_com = CoInitializeEx(None, COINIT_MULTITHREADED).is_ok();
        let res: windows::core::Result<i32> = (|| {
            let svc: ITaskService = CoCreateInstance(&TaskScheduler, None, CLSCTX_INPROC_SERVER)?;
            let empty = VARIANT::default();
            svc.Connect(&empty, &empty, &empty, &empty)?;
            let folder = svc.GetFolder(&BSTR::from("\\"))?;
            let task = folder.GetTask(&BSTR::from(name))?;
            let def = task.Definition()?;
            let settings = def.Settings()?;
            let mut p: i32 = 0;
            settings.Priority(&mut p)?;
            Ok(p)
        })();
        if owns_com {
            CoUninitialize();
        }
        res.ok()
    }
}

fn ensure_task_priority(name: &str, target: i32) -> bool {
    if task_priority(name) == Some(target) {
        return true;
    }
    apply_task_priority(name, target, true)
}

/// 命令行 `/TR` 建任务后电池策略与运行时限的修正（等价 Python 回退路径的 Settings 修改，走 COM）。
fn fix_fallback_task_settings(name: &str) {
    let vfalse = VARIANT_BOOL(0);
    with_task_settings(name, &|s| {
        let _ = unsafe { s.SetDisallowStartIfOnBatteries(vfalse) };
        let _ = unsafe { s.SetStopIfGoingOnBatteries(vfalse) };
        let _ = unsafe { s.SetExecutionTimeLimit(&BSTR::from("PT10M")) };
        let _ = unsafe { s.SetStartWhenAvailable(VARIANT_BOOL(-1)) };
    });
}

fn task_user() -> String {
    format_task_user(
        &std::env::var("USERDOMAIN").unwrap_or_default(),
        &std::env::var("USERNAME").unwrap_or_default(),
    )
}

fn format_task_user(domain: &str, user: &str) -> String {
    if !domain.is_empty() {
        format!("{domain}\\{user}")
    } else {
        user.to_string()
    }
}

fn xml_escape(s: &str) -> String {
    // 与 Python `_task_xml` 的 esc 一致：只转义 & < >。
    s.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
}

fn xml_unescape(s: &str) -> String {
    s.replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&apos;", "'")
        .replace("&amp;", "&")
}

/// Python `wxlogin_core.TASK_XML` 原文模板（CRLF 由写文件前统一转换）。
const TASK_XML_TEMPLATE: &str = r#"<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Author>{user}</Author>
    <Description>开机登录后自动拉起微信并点击进入微信</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{user}</UserId>
      <Delay>PT{delay}S</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT10M</ExecutionTimeLimit>
    <Priority>5</Priority>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{exe}</Command>{args}
    </Exec>
  </Actions>
</Task>
"#;

fn task_xml_for_user(exe: &str, delay: i32, args: &str, user: &str) -> String {
    let args_xml = if args.is_empty() {
        String::new()
    } else {
        format!("\n      <Arguments>{}</Arguments>", xml_escape(args))
    };
    TASK_XML_TEMPLATE
        .replace("\r\n", "\n")
        .replace("{user}", &xml_escape(user))
        .replace("{delay}", &delay.max(0).to_string())
        .replace("{exe}", &xml_escape(exe))
        .replace("{args}", &args_xml)
}

/// 生成供 `schtasks /XML` 读取的 UTF-16LE（带 BOM）文件字节。
///
/// Python `open(path, "w", encoding="utf-16")` 会写入 `FF FE` BOM，并把 `\n` 转成 `\r\n`。
fn task_xml_utf16le_bom(exe: &str, delay: i32, args: &str, user: &str) -> Vec<u8> {
    let xml = task_xml_for_user(exe, delay, args, user).replace("\r\n", "\n").replace('\n', "\r\n");
    let mut out = Vec::with_capacity(2 + xml.len() * 2);
    out.push(0xFF);
    out.push(0xFE);
    for u in xml.encode_utf16() {
        out.extend_from_slice(&u.to_le_bytes());
    }
    out
}

/// `--wxlogin --install` 用：XML 导入计划任务，失败回退 `/TR /SC ONLOGON /DELAY /RL LIMITED`。
pub fn register_task(exe: &str, delay_sec: i32, args: &str) -> bool {
    let sch = schtasks_exe();
    if !sch.is_file() {
        return false;
    }

    // 与 Python 一致：文件名带 PID，finally 清理。
    let xml_path = std::env::temp_dir().join(format!("wxal_task_{}.xml", std::process::id()));
    let bytes = task_xml_utf16le_bom(exe, delay_sec, args, &task_user());
    if std::fs::write(&xml_path, &bytes).is_ok() {
        let code = run_exit_code(
            &sch,
            &[
                "/Create".into(),
                "/F".into(),
                "/TN".into(),
                TASK_NAME.into(),
                "/XML".into(),
                xml_path.to_string_lossy().to_string(),
            ],
            60,
        );
        let _ = std::fs::remove_file(&xml_path);
        if code == Some(0) {
            return true;
        }
    } else {
        let _ = std::fs::remove_file(&xml_path);
    }

    // 回退：命令行建任务。args 为空时不带多余空格（同 Python `tr`）。
    let tr = if args.is_empty() { format!("\"{exe}\"") } else { format!("\"{exe}\" {args}") };
    let d = delay_sec.max(0);
    let delay_arg = format!("{:04}:{:02}", d / 60, d % 60);
    let code = run_exit_code(
        &sch,
        &[
            "/Create".into(),
            "/F".into(),
            "/TN".into(),
            TASK_NAME.into(),
            "/TR".into(),
            tr,
            "/SC".into(),
            "ONLOGON".into(),
            "/DELAY".into(),
            delay_arg,
            "/RL".into(),
            "LIMITED".into(),
        ],
        60,
    );
    if code != Some(0) {
        return false;
    }
    fix_fallback_task_settings(TASK_NAME);
    true
}

pub fn delete_task() -> bool {
    let sch = schtasks_exe();
    if !sch.is_file() {
        return false;
    }
    run_exit_code(
        &sch,
        &["/Delete".into(), "/F".into(), "/TN".into(), TASK_NAME.into()],
        60,
    ) == Some(0)
}

fn task_exists_named(name: &str) -> bool {
    let sch = schtasks_exe();
    if !sch.is_file() {
        return false;
    }
    run_exit_code(&sch, &["/query".into(), "/tn".into(), name.into()], 6) == Some(0)
}

pub fn task_exists() -> bool {
    task_exists_named(TASK_NAME)
}

/// 读计划任务 XML 并解出 `(Command, Arguments)`（对齐 Python `_task_exec`）。
pub fn task_exec_named(name: &str) -> (Option<String>, String) {
    let sch = schtasks_exe();
    if !sch.is_file() {
        return (None, String::new());
    }
    let (code, bytes) = run_capture(
        &sch,
        &["/query".into(), "/tn".into(), name.into(), "/xml".into(), "ONE".into()],
        10,
    );
    if code != Some(0) || bytes.is_empty() {
        return (None, String::new());
    }
    let Some(text) = decode_task_xml_bytes(&bytes) else {
        return (None, String::new());
    };
    let cmd = extract_tag(&text, "Command")
        .map(|s| unquote_cmd(&s))
        .filter(|s| !s.is_empty());
    let args = extract_tag(&text, "Arguments").unwrap_or_default().trim().to_string();
    (cmd, args)
}

fn extract_tag(xml: &str, tag: &str) -> Option<String> {
    let open = format!("<{tag}>");
    let close = format!("</{tag}>");
    let s = xml.find(&open)? + open.len();
    let e = xml[s..].find(&close)? + s;
    Some(xml_unescape(xml[s..e].trim()))
}

fn unquote_cmd(s: &str) -> String {
    s.trim().trim_matches('"').trim().to_string()
}

fn decode_utf16(data: &[u8], be: bool) -> String {
    let units: Vec<u16> = data
        .chunks_exact(2)
        .map(|c| if be { u16::from_be_bytes([c[0], c[1]]) } else { u16::from_le_bytes([c[0], c[1]]) })
        .collect();
    String::from_utf16_lossy(&units)
}

fn decode_task_xml_bytes(bytes: &[u8]) -> Option<String> {
    // Python 依次尝试 utf-16 / utf-8-sig / utf-8 / gbk，且要求解码结果含 "<Task"。
    if bytes.starts_with(&[0xFF, 0xFE]) {
        let s = decode_utf16(&bytes[2..], false);
        if s.contains("<Task") {
            return Some(s);
        }
    } else if bytes.starts_with(&[0xFE, 0xFF]) {
        let s = decode_utf16(&bytes[2..], true);
        if s.contains("<Task") {
            return Some(s);
        }
    }
    if let Ok(mut s) = std::str::from_utf8(bytes).map(|x| x.to_string()) {
        if s.starts_with('\u{FEFF}') {
            s.remove(0);
        }
        if s.contains("<Task") {
            return Some(s);
        }
    }
    // GBK / 系统 ANSI 代码页（CP_ACP=0）兜底。
    unsafe {
        let n = MultiByteToWideChar(0, 0, bytes.as_ptr(), bytes.len() as i32, std::ptr::null_mut(), 0);
        if n > 0 {
            let mut buf = vec![0u16; n as usize];
            let m = MultiByteToWideChar(0, 0, bytes.as_ptr(), bytes.len() as i32, buf.as_mut_ptr(), n);
            if m > 0 {
                let s = String::from_utf16_lossy(&buf[..m as usize]);
                if s.contains("<Task") {
                    return Some(s);
                }
            }
        }
    }
    None
}

/// 写 `HKCU\...\Run`（仅 `--wxlogin --install` 回退路径使用）。
pub fn register_run_key(exe: &str) -> bool {
    let sub = to_wide(RUN_KEY);
    let mut hkey: isize = 0;
    unsafe {
        if raw::RegOpenKeyExW(raw::HKEY_CURRENT_USER, sub.as_ptr(), 0, raw::KEY_WRITE, &mut hkey) != raw::ERROR_SUCCESS {
            return false;
        }
        let name = to_wide(APP_NAME);
        let data = to_wide(&format!("\"{exe}\" {TASK_ARGS}"));
        let bytes = std::slice::from_raw_parts(data.as_ptr() as *const u8, data.len() * 2);
        let ok = raw::RegSetValueExW(hkey, name.as_ptr(), 0, raw::REG_SZ, bytes.as_ptr(), bytes.len() as u32) == raw::ERROR_SUCCESS;
        raw::RegCloseKey(hkey);
        ok
    }
}

pub fn delete_run_key() -> bool {
    unsafe {
        let sub = to_wide(RUN_KEY);
        let mut hkey: isize = 0;
        if raw::RegOpenKeyExW(raw::HKEY_CURRENT_USER, sub.as_ptr(), 0, raw::KEY_WRITE, &mut hkey) != raw::ERROR_SUCCESS {
            return false;
        }
        let name = to_wide(APP_NAME);
        let rc = raw::RegDeleteValueW(hkey, name.as_ptr());
        raw::RegCloseKey(hkey);
        rc == raw::ERROR_SUCCESS
    }
}

/// 对齐 Python `unregister_all()`：删任务 + 删 Run 键，返回已清除项中文标签列表。
pub fn unregister_all() -> Vec<String> {
    let mut done = Vec::new();
    if delete_task() {
        done.push("计划任务".to_string());
    }
    if delete_run_key() {
        done.push("注册表启动项".to_string());
    }
    done
}

/// 是否已通过任务或 Run 键登记自启（`--diagnose` 展示用）。
pub fn is_installed() -> bool {
    if task_exists() {
        return true;
    }
    unsafe {
        let sub = to_wide(RUN_KEY);
        let mut hkey: isize = 0;
        if raw::RegOpenKeyExW(raw::HKEY_CURRENT_USER, sub.as_ptr(), 0, raw::KEY_READ, &mut hkey) != raw::ERROR_SUCCESS {
            return false;
        }
        let name = to_wide(APP_NAME);
        let mut len: u32 = 0;
        let rc = raw::RegQueryValueExW(
            hkey,
            name.as_ptr(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            &mut len,
        );
        raw::RegCloseKey(hkey);
        rc == raw::ERROR_SUCCESS
    }
}

// ─────────────────────────────────────────────────────────────────────────
// 以下为 v0.4.1 `wechat_notifier.py` 内置开关专用（面板/自启自愈调用，非 --install 命令行）。
// ─────────────────────────────────────────────────────────────────────────

/// 清掉旧外部部署留下的 Run 键，避免「任务 + 注册表」重复拉起（对应 `_drop_wx_login_run_key`）。
pub fn drop_wx_login_run_key() {
    let _ = delete_run_key();
}

/// Python `_task_cmd_head`：从 `<Command>` 里剥出可执行文件路径（兼容 /TR 把参数一起写进 Command）。
fn task_cmd_head(cmd: &str) -> String {
    let c = cmd.trim();
    if let Some(rest) = c.strip_prefix('"') {
        return match rest.find('"') {
            Some(end) => rest[..end].to_string(),
            None => c.trim_matches('"').to_string(),
        };
    }
    match c.split_once(' ') {
        Some((head, _)) => head.to_string(),
        None => c.to_string(),
    }
}

fn normalize_path_key(p: &str) -> String {
    let cleaned = unquote_cmd(p);
    let path = Path::new(&cleaned);
    let abs = if path.is_absolute() {
        path.to_path_buf()
    } else {
        std::env::current_dir().unwrap_or_default().join(path)
    };
    abs.to_string_lossy().replace('/', "\\").to_ascii_lowercase()
}

fn same_path(a: &str, b: &str) -> bool {
    normalize_path_key(a) == normalize_path_key(b)
}

fn wx_login_ok_inner(exe: &str, cmd: Option<&str>, arg: &str) -> bool {
    let Some(cmd) = cmd else { return false };
    if cmd.is_empty() {
        return false;
    }
    let blob = format!("{cmd} {arg}");
    if !blob.contains("--wxlogin") {
        return false;
    }
    same_path(&task_cmd_head(cmd), exe)
}

/// 开关状态：任务指向当前主程序本体且带 `--wxlogin`（对应 `_wx_login_ok` / `get_wechat_autologin`）。
pub fn get_wechat_autologin() -> bool {
    let Ok(exe) = std::env::current_exe() else { return false };
    if !exe.is_file() {
        return false;
    }
    let (cmd, arg) = task_exec_named(TASK_NAME);
    wx_login_ok_inner(&exe.to_string_lossy(), cmd.as_deref(), &arg)
}

/// 面板开关入口（对应 `set_wechat_autologin(enable)`）：全程静默，无 PowerShell。
/// - 开启：先删旧 Run 键，`schtasks /create /tn WeChatAutoLogin /tr "\"exe\" --wxlogin --delay-run" /sc ONLOGON /f`
///   （任务不带 `/DELAY`，延迟由程序内 `--delay-run` 睡眠），成功后把任务 Priority 设为 5、Hidden 设为 true。
/// - 关闭：删任务并清 Run 键，返回 `schtasks /delete` 是否成功。
pub fn set_wechat_autologin(enable: bool) -> bool {
    let sch = schtasks_exe();
    if !sch.is_file() {
        return false;
    }
    if enable {
        let exe = std::env::current_exe().map(|p| p.to_string_lossy().to_string()).unwrap_or_default();
        if exe.is_empty() || !Path::new(&exe).is_file() {
            return false;
        }
        drop_wx_login_run_key();
        let tr = format!("\"{exe}\" {TASK_ARGS}");
        let rc = run_exit_code(
            &sch,
            &[
                "/create".into(),
                "/tn".into(),
                TASK_NAME.into(),
                "/tr".into(),
                tr,
                "/sc".into(),
                "ONLOGON".into(),
                "/f".into(),
            ],
            30,
        );
        if rc != Some(0) {
            return false;
        }
        let _ = apply_task_priority(TASK_NAME, 5, true);
        return true;
    }
    let rc = run_exit_code(
        &sch,
        &["/delete".into(), "/tn".into(), TASK_NAME.into(), "/f".into()],
        15,
    );
    drop_wx_login_run_key();
    rc == Some(0)
}

/// 自启自愈（对应 `heal_wechat_autologin`）：任务存在时，若已指向当前 exe 则清 Run 键并校正优先级，
/// 否则迁移为指向当前主程序本体。
pub fn heal_wechat_autologin() -> bool {
    if !task_exists_named(TASK_NAME) {
        return false;
    }
    if get_wechat_autologin() {
        drop_wx_login_run_key();
        let _ = ensure_task_priority(TASK_NAME, 5);
        return true;
    }
    set_wechat_autologin(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn xml_matches_python_structure_and_args_param() {
        let xml = task_xml_for_user(
            r"D:\Tools\WeChat & Co\WeChatNotifier.exe",
            10,
            "--wxlogin --delay-run",
            r"DESKTOP-ABC\Mi",
        );
        assert!(xml.contains("<Author>DESKTOP-ABC\\Mi</Author>"));
        assert!(xml.contains("<UserId>DESKTOP-ABC\\Mi</UserId>"));
        assert!(xml.contains("<Delay>PT10S</Delay>"));
        assert!(xml.contains("<ExecutionTimeLimit>PT10M</ExecutionTimeLimit>"));
        assert!(xml.contains("<Priority>5</Priority>"));
        assert!(xml.contains("<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"));
        assert!(xml.contains("<Command>D:\\Tools\\WeChat &amp; Co\\WeChatNotifier.exe</Command>\n      <Arguments>--wxlogin --delay-run</Arguments>"));
        assert!(!xml.contains("PT0S"));
    }

    #[test]
    fn xml_empty_args_omits_arguments_tag() {
        let xml = task_xml_for_user(r"C:\App\WeChatNotifier.exe", 5, "", "U");
        assert!(xml.contains("<Command>C:\\App\\WeChatNotifier.exe</Command>\n    </Exec>"));
        assert!(!xml.contains("<Arguments>"));
    }

    #[test]
    fn utf16le_file_bytes_have_bom_and_roundtrip() {
        let raw = task_xml_utf16le_bom(r"C:\a\WeChatNotifier.exe", 10, TASK_ARGS, "D\\u");
        assert_eq!(&raw[..2], &[0xFF, 0xFE]);
        assert_eq!(raw.len() % 2, 0);
        let units: Vec<u16> = raw[2..].chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]])).collect();
        let text = String::from_utf16(&units).unwrap();
        assert!(text.starts_with("<?xml version=\"1.0\" encoding=\"UTF-16\"?>\r\n"));
        assert!(text.contains("<Arguments>--wxlogin --delay-run</Arguments>"));
    }

    #[test]
    fn decode_schtasks_output_handles_utf16_and_utf8() {
        let xml = task_xml_for_user(r"C:\x.exe", 10, TASK_ARGS, "U");
        let wide: Vec<u8> = std::iter::once(0xFFu8)
            .chain(std::iter::once(0xFEu8))
            .chain(xml.encode_utf16().flat_map(|u| u.to_le_bytes()))
            .collect();
        let (cmd, arg) = (
            extract_tag(&decode_task_xml_bytes(&wide).unwrap(), "Command").unwrap(),
            extract_tag(&decode_task_xml_bytes(&wide).unwrap(), "Arguments").unwrap(),
        );
        assert_eq!(cmd, r"C:\x.exe");
        assert_eq!(arg, TASK_ARGS);

        let utf8 = format!("\u{FEFF}{xml}").into_bytes();
        assert!(decode_task_xml_bytes(&utf8).unwrap().contains("<Task"));
    }

    #[test]
    fn task_cmd_head_handles_quoted_and_combined_tr() {
        assert_eq!(task_cmd_head(r#""C:\Program Files\WeChatNotifier.exe" --wxlogin"#), r"C:\Program Files\WeChatNotifier.exe");
        assert_eq!(task_cmd_head(r"C:\App\WeChatNotifier.exe --wxlogin"), r"C:\App\WeChatNotifier.exe");
        assert_eq!(task_cmd_head(r#""C:\App\a.exe"#), r"C:\App\a.exe");
    }

    #[test]
    fn wx_login_ok_requires_wxlogin_arg_and_matching_exe() {
        let exe = r"C:\App\WeChatNotifier.exe";
        assert!(wx_login_ok_inner(exe, Some(exe), "--wxlogin --delay-run"));
        assert!(wx_login_ok_inner(exe, Some(r#""C:\App\WeChatNotifier.exe" --wxlogin"#), ""));
        assert!(!wx_login_ok_inner(exe, Some(exe), "--delay-run"));
        assert!(!wx_login_ok_inner(exe, Some(r"C:\Other\Old.exe"), "--wxlogin"));
        assert!(!wx_login_ok_inner(exe, None, ""));
    }

    #[test]
    fn task_user_domain_format() {
        assert_eq!(format_task_user("DOM", "u"), r"DOM\u");
        assert_eq!(format_task_user("", "u"), "u");
    }
}
