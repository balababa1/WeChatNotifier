//! 微信 UIA 探针（模块 2）的公共底座。
//!
//! 拆分为：
//! - [`com`]：COM/UIA 上下文持有与断连判定
//! - [`elem`]：元素属性读取（Name / ClassName / ControlType / 原生 HWND）
//! - [`find`]：带预算与耗时的树搜索
//! - [`window`]：微信主窗口 HWND 定位
//! - [`session`]：会话项 Name 解析（纯字符串，可单测）
//!
//! 上层 `wc-notifier` 只依赖本 crate，不再直接碰 `windows::Win32::UI::Accessibility`。

pub mod com;
pub mod elem;
pub mod find;
pub mod session;
pub mod window;

pub use com::{is_com_disconnected, Uia};
pub use elem::{class_name, control_type, control_type_name, exists, name, native_window_handle, process_id};
pub use find::{children_of, collect_children, find_first, Budget, SearchStat};
pub use session::{is_new_msg, is_time_line, legacy_msg_text, parse_session, unread_num, Session};
pub use window::{forget_window, wechat_window_handle};

/// 微信 4.x 主窗口的 UIA 类名（与 Win32 层 `Qt5xxxxQWindowIcon` 不同）。
pub const MAIN_WINDOW_CLASS: &str = "mmui::MainWindow";

/// 会话列表控件类名。
pub const SESSION_TABLE_CLASS: &str = "mmui::XTableView";

/// 会话项控件类名。
pub const SESSION_CELL_CLASS: &str = "mmui::ChatSessionCell";

/// UIA 全局搜索超时（毫秒）。对应 Python `auto.SetGlobalSearchTimeout(1)`。
pub const GLOBAL_SEARCH_TIMEOUT_MS: u32 = 1000;

/// 门控确认超时（秒）。对应 Python `15.0`。
pub const GATE_TIMEOUT_SECS: f64 = 15.0;

/// 门控轮询间隔（秒）。对应 Python `1.5`。
pub const GATE_POLL_INTERVAL_SECS: f64 = 1.5;

/// COM 连续错误上限。对应 Python `MAX_COM_ERRORS`。
pub const MAX_COM_ERRORS: u32 = 5;

/// COM 失败后的退避（毫秒）。对应 Python `RESET_BACKOFF_MS`。
pub const RESET_BACKOFF_MS: u64 = 30_000;

#[cfg(test)]
mod tests {
    #[test]
    fn class_names_are_non_empty() {
        assert_eq!(super::MAIN_WINDOW_CLASS, "mmui::MainWindow");
        assert_eq!(super::SESSION_TABLE_CLASS, "mmui::XTableView");
        assert_eq!(super::SESSION_CELL_CLASS, "mmui::ChatSessionCell");
        assert_eq!(super::GATE_TIMEOUT_SECS, 15.0);
        assert_eq!(super::GATE_POLL_INTERVAL_SECS, 1.5);
    }
}
