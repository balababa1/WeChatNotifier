//! wc-common —— WeChatNotifier Rust 重写的共享基础层。
//!
//! 提供：宽字符转换、日志、配置读写、DPI 缩放、路径解析。
//! 不依赖 Python 运行时，不依赖任何 Python 生态 crate。

pub mod config;
pub mod dpi;
pub mod log;
pub mod paths;
pub mod wide;

pub use config::{DbStorageCache, Settings};
pub use paths::{app_dir, data_dir, ensure_dir};
