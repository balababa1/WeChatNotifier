//! 与原 `wxlogin_core.py` 逐字对齐的常量。
//!
//! 改这里之前先确认运维侧含义：任务名、按钮名、窗口类名、延迟默认值都有外部依赖
//! （老版本升级要命中同一个计划任务、微信换版要重新核对类名）。

/// 计划任务名。合并后主程序本体沿用该名字，老版本升级才不会留残留任务。
pub const APP_NAME: &str = "WeChatAutoLogin";
pub const VERSION: &str = "3.0.0";
pub const TASK_NAME: &str = "WeChatAutoLogin";
pub const TASK_ARGS: &str = "--wxlogin --delay-run";

pub const RUN_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";

/// 主循环轮询间隔（秒）。
pub const POLL_INTERVAL: f64 = 0.3;
/// 整体超时（秒），从进入 `run()` 起算。
pub const TOTAL_TIMEOUT: f64 = 150.0;
/// 点击后等待进入主窗口的上限（秒）。
pub const POST_CLICK_WAIT: f64 = 8.0;
pub const DEFAULT_DELAY: i32 = 10;
/// 旧版配置文件里出现过的延迟值，读到时回退 [`DEFAULT_DELAY`]。
pub const LEGACY_DELAY: i32 = 20;
/// 连续这么多秒「窗口在却认不出」才动进程内存。
pub const GATE_FALLBACK_AFTER: f64 = 3.0;
/// 同一 pid 最多改写 gate 几次。
pub const GATE_MAX_ATTEMPTS: u32 = 3;

pub const BTN_NAME: &str = "进入微信";

pub const MAIN_CLASSES: &[&str] = &[
    "mmui::MainWindow",
    "WeChatMainWndForPC",
    "mmui::MainWindowView",
];
pub const LOGIN_CLASSES: &[&str] = &[
    "mmui::LoginWindow",
    "WeChatLoginWndForPC",
    "mmui::LoginWindowView",
];
/// 登录窗口客户区面积上限；超过即视为已登录（兜底判定）。
pub const LOGIN_MAX_AREA: i64 = 800 * 600;

pub const WEIXIN_NAMES: &[&str] = &["weixin.exe", "wechat.exe"];
pub const EXE_CANDIDATES: &[&str] = &["Weixin.exe", "WeChat.exe"];

pub const PROCESS_QUERY_LIMITED_INFORMATION: u32 = 0x1000;
pub const PROCESS_SET_INFORMATION: u32 = 0x0200;
pub const MAX_PATH_LONG: usize = 32768;

/// `MEMORY_PRIORITY_NORMAL`。注意 `PROCESS_INFORMATION_CLASS` 里
/// `ProcessMemoryPriority` 是 0，不是 5（5 是保留项）。
pub const MEMORY_PRIORITY_NORMAL: u32 = 5;
pub const PROCESS_MEMORY_PRIORITY_INFORMATION: i32 = 0;
/// 等微信自己初始化完再设内存优先级，避免被它启动期自设覆盖。
pub const MEMORY_PRIORITY_DELAY: f64 = 3.0;
pub const NORMAL_PRIORITY_CLASS: u32 = 0x0000_0020;

/// UIA 按钮控件类型 ID。
pub const UIA_BUTTON_CONTROL_TYPE: u32 = 50000;
